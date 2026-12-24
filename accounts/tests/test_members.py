"""내보내기와 나가기."""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.invites import InviteUnusable

from accounts import homes, invites
from config.tests.support import Idp, add_args, at_home, call, result, rpc, web_principal


def _make_home(idp: Idp, sub: str, name: str) -> tuple[User, Client]:
    client = Client()
    user = idp.login(client, sub)
    homes.create_home(user, name, 2)
    return user, client


def _join(idp: Idp, owner: User, sub: str) -> tuple[User, Client]:
    with at_home(owner) as principal:
        token = invites.create(principal).token
    client = Client()
    user = idp.login(client, sub)
    invites.accept(web_principal(user), token)
    return user, client


def _membership(user: User, name: str = "우리 집") -> Membership:
    return Membership.objects.get(user=user, tenant__name=name)


@pytest.mark.django_db
def test_a_removed_member_is_shut_out_and_their_records_stay(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    family, web = _join(idp, owner, "family")
    token = idp.token("family")
    result(call(token, "apply_changes", add_args("두부")))
    assert "두부" in web.get("/").content.decode()

    with at_home(owner) as principal:
        homes.remove_member(principal, _membership(family).pk)

    page = web.get("/").content.decode()
    assert "집 만들기" in page and "두부" not in page
    assert rpc("tools/list", token=token).json()["result"]["tools"] == []
    for response in (
        call(token, "get_pantry"),
        call(token, "apply_changes", add_args("우유")),
    ):
        assert response.status_code == 403, response.content
    assert web.get("/add/")["Location"] == "/"
    seen = result(call(idp.token("owner"), "get_pantry"))
    assert [row["name"] for row in seen["stock"]] == ["두부"]


@pytest.mark.django_db
def test_a_removed_member_comes_back_only_with_a_new_invite(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    family, _ = _join(idp, owner, "family")
    with at_home(owner) as principal:
        before = invites.create(principal).token
        homes.remove_member(principal, _membership(family).pk)

    with pytest.raises(InviteUnusable) as refused:
        invites.accept(web_principal(family), before)
    assert refused.value.extra["reason"] == "removed"
    with at_home(owner) as principal:
        after = invites.create(principal).token
    invites.accept(web_principal(family), after)

    assert _membership(family).status == Membership.Status.ACTIVE


@pytest.mark.django_db
def test_who_may_remove_whom(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    family, _ = _join(idp, owner, "family")
    other, _ = _make_home(idp, "other", "남의 집")

    with at_home(family) as principal:
        for target in (owner, family):
            with pytest.raises(NotPermitted):
                homes.remove_member(principal, _membership(target).pk)
    with at_home(owner) as principal:
        with pytest.raises(NotPermitted):
            homes.remove_member(principal, _membership(owner).pk)
        with pytest.raises(NotFound):
            homes.remove_member(principal, _membership(other, "남의 집").pk)

    assert Membership.objects.filter(status=Membership.Status.ACTIVE).count() == 3


@pytest.mark.django_db
def test_family_leaves_and_may_start_over(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    family, web = _join(idp, owner, "family")
    with at_home(owner) as principal:
        old = invites.create(principal).token

    with at_home(family) as principal:
        homes.leave_home(principal)

    assert "집 만들기" in web.get("/").content.decode()
    assert call(idp.token("family"), "get_pantry").status_code == 403
    with pytest.raises(InviteUnusable):
        invites.accept(web_principal(family), old)
    assert web.post("/home/", {"name": "새 집", "people": "1"}).status_code == 302
    assert homes.active_membership(family.pk).tenant.name == "새 집"  # type: ignore[union-attr]


@pytest.mark.django_db
def test_after_leaving_another_invite_works(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    other, _ = _make_home(idp, "other", "다른 집")
    family, _ = _join(idp, owner, "family")

    with at_home(family) as principal:
        homes.leave_home(principal)
    with at_home(other) as principal:
        token = invites.create(principal).token
    invites.accept(web_principal(family), token)

    assert homes.active_membership(family.pk).tenant.name == "다른 집"  # type: ignore[union-attr]


@pytest.mark.django_db
def test_the_audit_says_the_person_left_by_themselves(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    family, _ = _join(idp, owner, "family")
    membership = _membership(family)

    with at_home(family) as principal:
        homes.leave_home(principal)

    rows = AuditEvent.objects.filter(target_type="membership", target_id=str(membership.pk))
    for action in ("home.left", "perm.membership.disabled"):
        row = rows.get(action=action)
        assert (row.actor_kind, row.actor_sub, row.via) == ("user", str(family.pk), "web")
        assert row.tenant_id == Tenant.objects.get(name="우리 집").pk


@pytest.mark.django_db
def test_the_owner_and_a_token_cannot_leave(idp: Idp) -> None:
    owner, _ = _make_home(idp, "owner", "우리 집")
    family, _ = _join(idp, owner, "family")
    with at_home(owner) as principal, pytest.raises(NotPermitted):
        homes.leave_home(principal)
    with at_home(family) as principal:
        token = type(principal)(
            iss="https://idp.example.test/",
            sub="x",
            kind="user",
            via="mcp",
            user_id=principal.user_id,
            tenant_id=principal.tenant_id,
            membership_id=principal.membership_id,
            scopes=principal.scopes,
        )
        with pytest.raises(NotPermitted):
            homes.leave_home(token)

    assert Membership.objects.filter(status=Membership.Status.ACTIVE).count() == 2
