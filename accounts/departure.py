"""계정이 사라질 때(탈퇴·합치기)의 잠금과 집 정리. 모두 트랜잭션 안에서 부른다.

잠금 차례는 초대 받기·나가기·내보내기와 같다: 초대 → 사용자(번호 순) → 집.
"""

from contextlib import suppress
from datetime import UTC, datetime

from django.contrib.auth import SESSION_KEY
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.db import connection, transaction
from django.db.models import Max
from django.utils.crypto import salted_hmac
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.invites import lock_user
from sandcorp_kit.perm.models import Invite
from sandcorp_kit.perm.roles import assign_role, role_keys, unassign_role

from accounts.homes import OWNER, Access, active_membership, lock_home
from accounts.models import Departed

# 가입한 때의 기록이 없는 사람은 맨 뒤.
_LAST = datetime.max.replace(tzinfo=UTC)


def system_principal(tenant_id: str | None = None) -> Principal:
    """알림을 처리하는 주체. 감사 기록의 행위자가 된다."""
    return Principal(
        iss="kit:system",
        sub="pantry.account",
        kind="system",
        via="job",
        tenant_id=tenant_id,
        scopes=frozenset({"*"}),
        display="pantry.account",
    )


def one_at_a_time() -> None:
    """탈퇴·합치기는 서로 차례대로 돈다 — 아직 없는 계정을 두고 겹치면 잠글 행이 없다."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock(hashtext('pantry.accounts'))")


def hold_off() -> None:
    """도는 탈퇴·합치기가 끝나기를 기다리고 트랜잭션 끝까지 새로 못 돌게 한다. 이것끼리는 겹친다."""
    with connection.cursor() as cursor:
        cursor.execute("SELECT pg_advisory_xact_lock_shared(hashtext('pantry.accounts'))")


# ── 잠금 ─────────────────────────────────────────────────────────────────────


class _Moved(Exception):
    """잠그는 사이에 집이나 구성원이 달라졌다."""


def _homes_of(user_ids: tuple[int, ...]) -> dict[str, Tenant]:
    held = (active_membership(user_id) for user_id in user_ids)
    return {m.tenant_id: m.tenant for m in held if m is not None}


def _members_of(homes: dict[str, Tenant]) -> set[int]:
    rows = Membership.objects.filter(tenant_id__in=list(homes), status=Membership.Status.ACTIVE)
    return set(rows.values_list("user_id", flat=True))


def _lock_invites(homes: dict[str, Tenant]) -> None:
    for tenant_id in sorted(homes):
        with with_tenant(homes[tenant_id]):
            list(Invite.objects.select_for_update().order_by("pk").values_list("pk", flat=True))


def lock_households(*user_ids: int) -> None:
    """이 사람들과 그 집을 트랜잭션 끝까지 잠근다. 집에 함께 사는 사람도 잠근다."""
    while True:
        # 저장점까지 되돌리면 그 안에서 잡은 잠금도 풀린다 — 처음 차례부터 다시 잡는다.
        with suppress(_Moved), transaction.atomic():
            homes = _homes_of(user_ids)
            _lock_invites(homes)
            people = set(user_ids) | _members_of(homes)
            for user_id in sorted(people):
                with suppress(User.DoesNotExist):
                    lock_user(user_id)
            try:
                for tenant_id in sorted(homes):
                    lock_home(tenant_id)
            except NotFound:
                raise _Moved from None
            _lock_invites(homes)  # 집을 잠그기 전에 생긴 초대
            if _homes_of(user_ids).keys() != homes.keys() or _members_of(homes) - people:
                raise _Moved
            return


# ── 집 ───────────────────────────────────────────────────────────────────────


def is_owner(membership: Membership) -> bool:
    return OWNER in role_keys(membership)


def others_in(membership: Membership) -> list[Membership]:
    """같은 집의 다른 지금 구성원."""
    rows = Membership.objects.filter(
        tenant_id=membership.tenant_id, status=Membership.Status.ACTIVE
    ).exclude(pk=membership.pk)
    return list(rows)


def make_owner(membership: Membership) -> None:
    """구성원을 집주인으로. 그 집의 문맥 안에서 부른다."""
    principal = system_principal(membership.tenant_id)
    assign_role(principal, membership.pk, OWNER)
    for access in Access:
        unassign_role(principal, membership.pk, access)


def let_edit(membership: Membership) -> None:
    """집주인이 아닌 구성원을 「고치기까지」로. 그 집의 문맥 안에서 부른다."""
    principal = system_principal(membership.tenant_id)
    assign_role(principal, membership.pk, Access.EDIT)
    unassign_role(principal, membership.pk, Access.READ)


def hand_over(family: list[Membership]) -> None:
    """가장 먼저 들어온 가족에게 집주인을 넘긴다. 그 집의 문맥 안에서 부른다.

    들어온 때는 지금 멤버십이 활성이 된 때 — 그 사람이 마지막으로 초대를 받은 때다."""
    rows = Invite.objects.filter(used_by_id__in=[m.user_id for m in family])
    joined = dict(rows.values_list("used_by_id").annotate(at=Max("used_at")))
    make_owner(min(family, key=lambda m: (joined.get(m.user_id) or _LAST, m.pk)))


def drop_membership(membership: Membership) -> None:
    """멤버십을 지운다. 그 사람이 걸어 둔 초대는 거둔다.

    초대는 만든 멤버십을 따라 지워지므로(남이 들어온 때의 기록까지) 먼저 끊는다."""
    with with_tenant(membership.tenant):
        made = Invite.objects.filter(inviter=membership)
        made.filter(used_at=None, canceled_at=None).update(canceled_at=now())
        made.update(inviter=None)
        record_change(
            "home.membership_removed",
            target_type="membership",
            target_id=membership.pk,
            changes={},
        )
        membership.delete()


# ── 계정 ─────────────────────────────────────────────────────────────────────


def _end_sessions(user_id: int) -> None:
    """웹 세션을 지운다 — 안에 ID 토큰이 있다."""
    for session in Session.objects.iterator():
        if session.get_decoded().get(SESSION_KEY) == str(user_id):
            session.delete()


def erase(user: User) -> None:
    """사용자와 신원 연결·메일·세션을 지운다. 남긴 기록의 「누가」는 비거나 그대로 남는다.

    집주인 넘기기 같은 집의 정리는 부르는 쪽이 먼저 한다."""
    for membership in Membership.objects.select_related("tenant").filter(user=user):
        drop_membership(membership)
    _end_sessions(user.pk)
    user.delete()


def _key(username: str) -> str:
    return salted_hmac("accounts.departed", username, algorithm="sha256").hexdigest()


def departed(username: str) -> Departed | None:
    return Departed.objects.filter(account=_key(username)).first()


def remember(username: str, *, heir: str = "", home: str = "") -> None:
    """처음 안 것이 남는다."""
    Departed.objects.get_or_create(
        account=_key(username), defaults={"heir": heir, "home": home, "departed_at": now()}
    )
