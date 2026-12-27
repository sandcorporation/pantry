"""초대 링크 — 키트 `perm.invites` 에 Pantry 의 규칙(집주인 아닌 권한, 한 사람 한 집, 동의)을
얹는다.

링크 주소와 토큰을 나르는 길은 `web/invites.py`.
"""

from dataclasses import dataclass
from datetime import datetime

from django.contrib.auth.base_user import AbstractBaseUser
from django.contrib.auth.models import User
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm import invites as kit
from sandcorp_kit.perm.check import require
from sandcorp_kit.perm.models import Invite

from accounts.homes import (
    Access,
    access_from,
    active_membership,
    check_access,
    lock_home,
)
from accounts.legal import record_consent


class OtherHome(Conflict):
    """지금 다른 집에 속한 사람."""

    code = "other_home"


@dataclass(frozen=True, slots=True)
class PendingInvite:
    id: int
    created_at: datetime
    expires_at: datetime
    expired: bool
    access: Access


@dataclass(frozen=True, slots=True)
class Preview:
    home_name: str
    expires_at: datetime
    # 살펴본 사람이 이미 그 집의 구성원.
    member: bool
    # 이 초대로 처음 들어오면 받는 권한.
    access: Access


def refuse_other_home(invite: Invite, user: AbstractBaseUser) -> None:
    """`PERM["INVITE_CHECK"]` — 받기 트랜잭션 안, 사용자 행을 잠근 뒤에 불린다."""
    held = active_membership(user.pk)
    if held is not None and held.tenant_id != invite.tenant_id:
        raise OtherHome("이미 다른 집에 들어가 있습니다.")


@sensitive_variables()
def create(principal: Principal, access: str = Access.EDIT) -> kit.CreatedInvite:
    """초대 한 장(`member.manage`). `access` 는 받는 사람의 권한. `token` 은 이 반환값에만 있다."""
    check_access(access)
    with transaction.atomic():
        # 집주인 탈퇴가 집을 정리하는 동안에는 새 초대가 생기지 않는다.
        lock_home(current_tenant().pk)
        return kit.create_invite(principal, access)


def cancel(principal: Principal, invite_id: int) -> None:
    """초대를 거둔다(`member.manage`). 다른 집의 번호는 404, 이미 쓴 것은 409."""
    kit.cancel_invite(principal, invite_id)


def pending(principal: Principal) -> list[PendingInvite]:
    """지금 집의 걸린 초대(안 썼고 안 거둔 것, 기한이 지난 것 포함). 새것부터."""
    require(principal, "member.manage")
    rows = (
        Invite.objects.select_related("role")
        .filter(used_at=None, canceled_at=None)
        .order_by("-created_at", "-pk")
    )
    at = now()
    return [
        PendingInvite(
            row.pk,
            row.created_at,
            row.expires_at,
            row.expires_at <= at,
            access_from([row.role.key]),
        )
        for row in rows
    ]


@sensitive_variables("token")
def peek(token: str, user: User | None = None) -> Preview:
    """받기 전에 보는 것. 쓸 수 없으면 `NotFound`·`InviteUnusable`, 다른 집 사람이면 `OtherHome`."""
    found = kit.peek_invite(token)
    held = None if user is None else active_membership(user.pk)
    if held is not None and held.tenant_id != found.tenant.pk:
        raise OtherHome("이미 다른 집에 들어가 있습니다.")
    return Preview(
        found.tenant.name, found.expires_at, held is not None, access_from([found.role.key])
    )


@sensitive_variables("token")
def accept(principal: Principal, token: str) -> kit.AcceptedInvite:
    """로그인한 사람의 웹 세션이 초대를 받는다. 동의를 저장하지 못하면 가입도 없다."""
    with transaction.atomic():
        accepted = kit.accept_invite(principal, token)
        if accepted.joined:
            record_consent(accepted.membership.user_id)
    return accepted
