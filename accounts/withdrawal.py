"""계정 탈퇴. 남긴 재고·묶음은 집에 남는다."""

from django.contrib.auth.models import User
from django.db import transaction
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership

from accounts import departure
from accounts.deletion import delete_home
from accounts.homes import active_membership
from accounts.identity import username_for


def withdraw(issuer: str, sub: str) -> None:
    retire(username_for(issuer, sub))


def _leave_for_good(membership: Membership) -> None:
    """집주인이면 넘기고, 혼자였으면 집을 지운다."""
    with with_tenant(membership.tenant):
        others = departure.others_in(membership)
        if not others:
            principal = departure.system_principal(membership.tenant_id)
            delete_home(principal, membership.tenant.name)
            return
        if departure.is_owner(membership):
            departure.hand_over(others)
        departure.drop_membership(membership)


def retire(username: str) -> None:
    with transaction.atomic():
        departure.one_at_a_time()
        home = ""
        user = User.objects.filter(username=username).first()
        if user is not None:
            departure.lock_households(user.pk)
            if (held := active_membership(user.pk)) is not None:
                home = held.tenant_id
                _leave_for_good(held)
            record_change(
                "account.deleted",
                target_type="user",
                target_id=user.pk,
                changes={},
                global_row=True,
            )
            departure.erase(user)
        departure.remember(username, home=home)
