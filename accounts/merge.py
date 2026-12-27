"""계정 합치기: 사라지는 계정의 멤버십·역할·기록을 남는 계정으로.

신원 연결(웹·MCP)은 옮기지 않고 지운다 — 사라지는 `sub` 로는 옮긴 집이 열리지 않는다.
감사 기록은 고칠 수 없어 그대로 둔다.
"""

from django.contrib.auth.models import User
from django.db import models, transaction
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.perm.models import Invite

from accounts import departure, withdrawal
from accounts.homes import Access, access_of, active_membership
from accounts.identity import user_named, username_for
from accounts.models import EmptyHome
from stock.models import Batch


def merge(issuer: str, from_sub: str, to_sub: str) -> None:
    gone, heir = username_for(issuer, from_sub), username_for(issuer, to_sub)
    with transaction.atomic():
        departure.one_at_a_time()
        # 알림은 차례가 뒤바뀌어 올 수 있다 — 남는 계정도 이미 합쳐졌으면 끝까지 따라간다.
        seen = {gone}
        while heir not in seen and (note := departure.departed(heir)) and note.heir:
            seen.add(heir)
            heir = note.heir
        if heir in seen:
            return
        withdrawn = departure.departed(heir)
        source = User.objects.filter(username=gone).first()
        if source is not None:
            if withdrawn is None:
                _move(source, user_named(heir))
            else:
                _into_withdrawn(source, withdrawn.home)
        departure.remember(gone, heir=heir)


def _into_withdrawn(source: User, heirs_home: str) -> None:
    """남는 계정이 먼저 탈퇴했다 — 제 차례(합치기 다음 탈퇴)로 온 것과 같게 끝낸다."""
    departure.lock_households(source.pk)
    held = active_membership(source.pk)
    if held is None or heirs_home in ("", held.tenant_id):
        withdrawal.retire(source.username)
        return
    _leave_behind(held)
    departure.erase(source)


def _move(source: User, target: User) -> None:
    departure.lock_households(source.pk, target.pk)
    mine, theirs = active_membership(source.pk), active_membership(target.pk)
    if mine is not None:
        if theirs is None:
            _carry(mine, source, target)
        elif theirs.tenant_id == mine.tenant_id:
            _combine(mine, theirs)
        else:
            _leave_behind(mine)
    # 지난 멤버십(내보낸 것·나간 것). 옮겨야 옛 초대로 다시 들어오지 못한다.
    for past in Membership.objects.select_related("tenant").filter(user=source):
        if Membership.objects.filter(tenant=past.tenant, user=target).exists():
            departure.drop_membership(past)
        else:
            past.user = target
            past.save(update_fields=["user"])
    _rename_records(source, target)
    record_change(
        "account.merged",
        target_type="user",
        target_id=source.pk,
        changes={},
        meta={"into": target.pk},
        global_row=True,
    )
    departure.erase(source)


def _carry(membership: Membership, source: User, target: User) -> None:
    """남는 계정에 집이 없다 — 멤버십을 역할째 옮긴다."""
    with with_tenant(membership.tenant):
        stale = Membership.objects.filter(tenant=membership.tenant, user=target).first()
        if stale is not None:
            departure.drop_membership(stale)
        # 받은 초대는 들어온 때의 기록이다(집주인 넘기기) — 지금 멤버십의 것만 남긴다.
        Invite.objects.filter(used_by=target).update(used_by=None)
        Invite.objects.filter(used_by=source).update(used_by=target)
        membership.user = target
        membership.save(update_fields=["user"])
        record_change(
            "home.membership_moved",
            target_type="membership",
            target_id=membership.pk,
            changes={},
        )


def _combine(mine: Membership, theirs: Membership) -> None:
    """같은 집 — 남는 계정의 멤버십 하나로, 높은 역할로(집주인, 고치기까지, 읽기만 차례).

    `_move` 가 사람과 집을 잠근 뒤라 여기서 읽는 역할은 그사이 바뀌지 않는다."""
    with with_tenant(theirs.tenant):
        if not departure.is_owner(theirs):
            if departure.is_owner(mine):
                departure.make_owner(theirs)
            elif access_of(mine.pk) == Access.EDIT:
                departure.let_edit(theirs)
        Invite.objects.filter(inviter=mine).update(inviter=theirs)
        departure.drop_membership(mine)


def _leave_behind(membership: Membership) -> None:
    """남는 계정은 다른 집에 있다. 가족이 있으면 집주인을 넘기고, 없으면 비게 된 때를 남긴다."""
    with with_tenant(membership.tenant):
        others = departure.others_in(membership)
        if not others:
            EmptyHome.objects.update_or_create(
                tenant=membership.tenant, defaults={"emptied_at": now()}
            )
            record_change(
                "home.abandoned",
                target_type="tenant",
                target_id=membership.tenant_id,
                changes={},
            )
        elif departure.is_owner(membership):
            departure.hand_over(others)
        departure.drop_membership(membership)


def _rename_records(source: User, target: User) -> None:
    """사용자를 가리키는 「누가」 칸을 모두 남는 계정으로. 새 표는 따로 적지 않아도 따라온다."""
    # 두 계정이 같은 요청 키를 썼으면 옮기는 쪽의 키를 버린다(사람마다 한 번).
    used = Batch._base_manager.filter(actor=target).exclude(request_key="")
    for tenant_id, key in used.values_list("tenant_id", "request_key"):
        Batch._base_manager.filter(actor=source, tenant_id=tenant_id, request_key=key).update(
            request_key="", request_digest=""
        )
    for relation in User._meta.get_fields(include_hidden=True):
        if not isinstance(relation, models.ManyToOneRel):
            continue
        model, name = relation.related_model, relation.field.name
        assert isinstance(model, type)
        # 멤버십은 위에서, 로그인 수단(kit_auth)은 지운다. 받은 초대는 `_carry` 가 정한다.
        if model is Membership or model._meta.app_label == "kit_auth":
            continue
        if model is Invite and name == "used_by":
            continue
        model._base_manager.filter(**{name: source}).update(**{name: target})
