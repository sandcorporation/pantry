"""집 = 키트 `Tenant`. 한 사람은 활성 멤버십이 하나뿐이다(migrations/0001 의 부분 유일 색인)."""

from django.contrib.auth.models import User
from django.db import IntegrityError, transaction
from django.http import HttpRequest
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.tenancy import TenantCandidate, session_principal
from sandcorp_kit.perm.models import Role, RoleAssignment


def _active(user_pk: int | str) -> Membership | None:
    return (
        Membership.objects.select_related("tenant")
        .filter(
            user_id=user_pk,
            status=Membership.Status.ACTIVE,
            tenant__status=Tenant.Status.ACTIVE,
        )
        .first()
    )


def from_membership(request: HttpRequest) -> TenantCandidate | None:
    """키트 테넌트 해석기. 로그인한 사람(세션·토큰)의 활성 멤버십만 본다."""
    principal = session_principal(request)
    if principal is None or principal.user_id is None:
        return None
    membership = _active(principal.user_id)
    return None if membership is None else TenantCandidate("membership", membership.tenant.slug)


def create_home(user: User, name: str, people: int) -> Tenant:
    """집을 만들고 집주인이 된다. 이미 집이 있으면 그 집을 돌려준다(두 번 눌러도 하나)."""
    if (held := _active(user.pk)) is not None:
        return held.tenant
    try:
        with transaction.atomic():
            tenant = Tenant.objects.create(
                slug=new_ulid().lower(), name=name, settings={"people": people}
            )
            membership = Membership.objects.create(
                tenant=tenant, user=user, status=Membership.Status.ACTIVE
            )
            owner = Role.objects.get(tenant=None, key="owner")
            RoleAssignment.objects.create(membership=membership, role=owner, granted_by=user)
    except IntegrityError:
        # 겹친 요청이 먼저 만들었다 — 이 트랜잭션은 통째로 되돌아갔다.
        if (held := _active(user.pk)) is None:
            raise
        return held.tenant
    return tenant
