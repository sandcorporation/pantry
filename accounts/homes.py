"""집 = 키트 `Tenant`. 한 사람은 활성 멤버십이 하나뿐이다(migrations/0001 의 부분 유일 색인).

멤버십이 `active` 가 되는 길(집 만들기, 초대 받기)은 판단 전에 `lock_user` 로 그 사람을 잠근다.
"""

from collections.abc import Iterable
from contextlib import suppress
from dataclasses import dataclass

from django.contrib.auth.models import User
from django.db import models, transaction
from django.http import HttpRequest
from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import deny
from sandcorp_kit.core.context import current_tenant, with_tenant
from sandcorp_kit.core.errors import InvalidArgs, NotFound, NotPermitted
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.core.tenancy import TenantCandidate, session_principal
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.invites import lock_user
from sandcorp_kit.perm.models import Role, RoleAssignment
from sandcorp_kit.perm.roles import (
    assign_role,
    disable_membership,
    role_keys,
    unassign_role,
)

from accounts.legal import record_consent
from stock.models import HomeInfo

OWNER = "owner"


class Access(models.TextChoices):
    """집주인이 아닌 구성원의 권한. 값은 역할 키이고 구성원마다 둘 중 하나만 갖는다."""

    EDIT = "family", "고치기까지"
    READ = "reader", "읽기만"


def access_from(role_keys: Iterable[str]) -> Access:
    """역할로 본 권한. 집주인은 고치기까지다."""
    return Access.EDIT if {OWNER, Access.EDIT} & set(role_keys) else Access.READ


def access_of(membership_id: int | None) -> Access:
    if membership_id is None:
        return Access.READ
    rows = RoleAssignment.objects.filter(membership_id=membership_id)
    return access_from(rows.values_list("role__key", flat=True))


def check_access(value: str) -> None:
    if value not in Access.values:
        said = "권한은 「고치기까지」와 「읽기만」 가운데 하나입니다."
        raise InvalidArgs(said, fields={"access": [said]})


def active_membership(user_pk: int | str) -> Membership | None:
    """그 사람의 지금 집. 정지된 집도 한 자리를 차지한다(DB 제약과 같은 기준)."""
    return (
        Membership.objects.select_related("tenant")
        .filter(user_id=user_pk, status=Membership.Status.ACTIVE)
        .first()
    )


def is_owner(membership: Membership) -> bool:
    return OWNER in role_keys(membership)


def lock_home(tenant_id: str) -> None:
    """트랜잭션 끝까지 그 집의 다른 쓰기를 세운다. 집 자료를 바꾸는 쪽은 이것을 맨 먼저 잡는다.

    `FOR NO KEY UPDATE` 라 집을 가리키는 새 행(감사 기록 등)은 막지 않는다."""
    if Tenant.objects.select_for_update(no_key=True).filter(pk=tenant_id).first() is None:
        raise NotFound("집이 없다")


def from_membership(request: HttpRequest) -> TenantCandidate | None:
    """키트 테넌트 해석기. 로그인한 사람(세션·토큰)의 활성 멤버십만 본다."""
    principal = session_principal(request)
    if principal is None or principal.user_id is None:
        return None
    membership = active_membership(principal.user_id)
    if membership is None or membership.tenant.status != Tenant.Status.ACTIVE:
        return None
    return TenantCandidate("membership", membership.tenant.slug)


def create_home(user: User, name: str, people: int) -> Tenant:
    """집을 만들고 집주인이 된다. 이미 집이 있으면 그 집을 돌려준다(두 번 눌러도 하나)."""
    with transaction.atomic():
        lock_user(user.pk)
        if (held := active_membership(user.pk)) is not None:
            return held.tenant
        tenant = Tenant.objects.create(slug=new_ulid().lower(), name=name)
        with with_tenant(tenant):
            HomeInfo.objects.create(people=people)
        membership = Membership.objects.create(
            tenant=tenant, user=user, status=Membership.Status.ACTIVE
        )
        owner = Role.objects.get(tenant=None, key=OWNER)
        RoleAssignment.objects.create(membership=membership, role=owner, granted_by=user)
        record_consent(user.pk)
        record_change(
            "home.created",
            target_type="membership",
            target_id=membership.pk,
            changes={},
            tenant_id=tenant.pk,
        )
    return tenant


@dataclass(frozen=True, slots=True)
class Member:
    membership_id: int
    user: User
    is_owner: bool
    access: Access


def members(principal: Principal) -> list[Member]:
    """지금 집의 구성원. 집주인이 맨 앞, 그다음은 들어온 차례."""
    require(principal, "pantry.read")
    rows = list(
        Membership.objects.select_related("user")
        .filter(tenant=current_tenant(), status=Membership.Status.ACTIVE)
        .order_by("pk")
    )
    held: dict[int, set[str]] = {row.pk: set() for row in rows}
    assigned = RoleAssignment.objects.filter(membership__in=rows)
    for membership_id, key in assigned.values_list("membership_id", "role__key"):
        held[membership_id].add(key)
    found = [
        Member(row.pk, row.user, OWNER in held[row.pk], access_from(held[row.pk])) for row in rows
    ]
    return sorted(found, key=lambda member: not member.is_owner)


def set_access(principal: Principal, membership_id: int, access: str) -> None:
    """집주인이 구성원의 권한을 바꾼다(`member.manage`). 웹 세션에서만 — AI 연결로는 안 된다.

    집 잠금을 잡고 바꾼다. 다음 요청부터, 그리고 그 잠금을 기다리던 저장부터 새 권한이다.
    집주인(자기 자신)의 권한은 바꿀 수 없고, 다른 집의 번호와 나간 사람은 404 다."""
    if principal.iss != SESSION_ISSUER or principal.membership_id is None:
        raise NotPermitted("권한 바꾸기는 로그인한 웹에서만 됩니다.")
    require(principal, "member.manage")
    check_access(access)
    tenant = current_tenant()
    with transaction.atomic():
        # 잠그는 차례는 사람, 집(`accounts/departure.py`).
        target = Membership.objects.filter(pk=membership_id, tenant=tenant)
        if (user_id := target.values_list("user_id", flat=True).first()) is not None:
            with suppress(User.DoesNotExist):
                lock_user(user_id)
        lock_home(tenant.pk)
        # 기다리는 사이 집주인이 탈퇴해 넘어갔을 수 있다.
        if not has_scope(membership_scopes(principal.membership_id), "member.manage"):
            raise deny("member.manage")
        member = target.filter(status=Membership.Status.ACTIVE).first()
        if member is None:
            raise NotFound("멤버십이 없다")
        if is_owner(member):
            raise NotPermitted("집주인의 권한은 바꿀 수 없습니다.")
        assign_role(principal, member.pk, access)
        for other in Access:
            if other != access:
                unassign_role(principal, member.pk, other)


def remove_member(principal: Principal, membership_id: int) -> Membership:
    """가족을 내보낸다(`member.manage`). 다음 요청부터 막히고, 전에 만든 초대로는 못 돌아온다.

    자기 자신은 못 내보내고, 다른 집의 번호는 404 — 키트의 규칙이다.
    """
    with transaction.atomic():
        # 그 사람을 잠근 뒤에 판단한다 — 탈퇴가 그 가족에게 집주인을 넘기는 것과 겹치지 않게.
        target = Membership.objects.filter(pk=membership_id, tenant=current_tenant())
        if (user_id := target.values_list("user_id", flat=True).first()) is not None:
            with suppress(User.DoesNotExist):
                lock_user(user_id)
        return disable_membership(principal, membership_id)


def leave_home(principal: Principal) -> None:
    """가족이 스스로 나간다. 본인의 웹 세션에서만. 집주인은 못 나간다."""
    if principal.iss != SESSION_ISSUER or principal.user_id is None:
        raise NotPermitted("집에서 나가기는 로그인한 웹에서만 됩니다.")
    tenant = current_tenant()
    with transaction.atomic():
        lock_user(principal.user_id)
        membership = (
            Membership.objects.select_for_update()
            .filter(tenant=tenant, user_id=principal.user_id, status=Membership.Status.ACTIVE)
            .first()
        )
        if membership is None:
            raise NotFound("멤버십이 없다")
        if OWNER in role_keys(membership):
            raise NotPermitted("집주인은 집에서 나갈 수 없습니다.")
        # 키트는 자기 멤버십을 끄지 못하게 한다 — 본인 확인을 마쳤으니 system 주체로 끈다.
        system = Principal(
            iss="kit:system",
            sub="pantry.leave",
            kind="system",
            via="web",
            tenant_id=tenant.pk,
            scopes=frozenset({"member.manage"}),
        )
        # 감사 기록의 행위자는 나간 사람이다.
        with audit_context(principal, inherit=current_audit_context()):
            disable_membership(system, membership.pk)
            record_change(
                "home.left", target_type="membership", target_id=membership.pk, changes={}
            )
