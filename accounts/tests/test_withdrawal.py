"""탈퇴(시나리오 19)."""

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.contrib.sessions.models import Session
from django.db import models
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.models import ExternalIdentity, FederatedSubject
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.invites import InviteUnusable
from sandcorp_kit.perm.models import RoleAssignment

from accounts import homes, invites
from accounts.deletion import HOME_TABLES
from accounts.identity import username_for
from accounts.models import Consent
from accounts.names import GONE, member_name
from config.tests.support import (
    Idp,
    add_args,
    at_home,
    call,
    invite_in,
    notify,
    open_home,
    result,
    rpc,
    web_principal,
)
from stock import services
from stock.models import Batch

EMAIL = "gone-person@example.test"


def _roles(tenant_name: str) -> dict[int, list[str]]:
    """지금 구성원의 사용자 번호 → 역할."""
    rows = Membership.objects.filter(tenant__name=tenant_name, status=Membership.Status.ACTIVE)
    return {
        m.user_id: sorted(
            RoleAssignment.objects.filter(membership=m).values_list("role__key", flat=True)
        )
        for m in rows
    }


@pytest.mark.django_db
def test_nothing_of_a_withdrawn_person_is_left(idp: Idp) -> None:
    open_home(idp, "owner", "우리 집")
    owner = User.objects.get()
    family, web = invite_in(idp, owner, "leaver", EMAIL)
    token = idp.token("leaver")
    result(call(token, "apply_changes", add_args("두부")))
    assert ExternalIdentity.objects.filter(provider_sub="leaver").exists()
    assert FederatedSubject.objects.filter(sub="leaver").exists()
    sessions = Session.objects.count()

    assert notify("user.deleted", sub="leaver") == 204

    assert not Membership.objects.filter(user_id=family.pk).exists()
    assert not User.objects.filter(pk=family.pk).exists()
    assert not User.objects.filter(email=EMAIL).exists()
    name = username_for("https://idp.example.test/", "leaver")
    assert not User.objects.filter(username=name).exists()
    assert not ExternalIdentity.objects.filter(provider_sub="leaver").exists()
    assert not FederatedSubject.objects.filter(sub="leaver").exists()
    assert not Consent.objects.filter(user_id=family.pk).exists()
    assert Session.objects.count() == sessions - 1
    page = web.get("/").content.decode()
    assert "두부" not in page and "로그인" in page
    # 남은 토큰은 거절하고, 사용자도 식별자도 다시 만들지 않는다.
    users = User.objects.count()
    assert rpc("tools/list", token=token).status_code == 401
    assert call(token, "get_pantry").status_code == 401
    assert User.objects.count() == users
    assert not FederatedSubject.objects.filter(sub="leaver").exists()


@pytest.mark.django_db
def test_a_withdrawn_person_cannot_log_in_again_and_is_told(idp: Idp) -> None:
    open_home(idp, "leaver", "우리 집", EMAIL)
    assert notify("user.deleted", sub="leaver") == 204
    client = Client()

    query = idp.callback_query(client, "leaver", EMAIL)
    back = client.get("/kit/auth/social/sandcorp/callback/", query)

    assert (back.status_code, back["Location"]) == (303, "/?login=failed")
    assert "로그인하지 못했습니다" in client.get(back["Location"]).content.decode()
    assert "_auth_user_id" not in client.session
    assert not User.objects.exists() and not ExternalIdentity.objects.exists()


@pytest.mark.django_db
def test_their_records_stay_under_a_nameless_member_and_can_be_undone(idp: Idp) -> None:
    owner, _ = open_home(idp, "owner", "우리 집", "owner@example.test")
    family, _ = invite_in(idp, owner, "leaver", EMAIL)
    result(call(idp.token("leaver"), "apply_changes", add_args("두부")))
    with at_home(family) as principal:
        services.apply_changes(principal, [services.AddShopping("우유")])
    assert member_name(family) == EMAIL

    assert notify("user.deleted", sub="leaver") == 204

    batches = list(Batch.unscoped(reason="시험: 남은 묶음").order_by("pk"))
    assert [member_name(batch.actor) for batch in batches] == [GONE, GONE]
    assert member_name(owner) == "owner@example.test"
    with at_home(owner) as principal:
        assert [item.name for item in services.list_stock(principal)] == ["두부"]
        services.undo(principal, batches[0].pk)
        assert services.list_stock(principal) == []


@pytest.mark.django_db
def test_the_earliest_joined_family_becomes_the_owner(idp: Idp) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    removed, _ = invite_in(idp, owner, "removed")
    returned, _ = invite_in(idp, owner, "returned")
    left, _ = invite_in(idp, owner, "left")
    heir, _ = invite_in(idp, owner, "heir")
    later, _ = invite_in(idp, owner, "later")
    with at_home(owner) as principal:
        homes.remove_member(principal, Membership.objects.get(user=removed).pk)
    for person in (returned, left):
        with at_home(person) as principal:
            homes.leave_home(principal)
    # 다시 들어온 사람은 다시 들어온 때로 센다.
    with at_home(owner) as principal:
        token = invites.create(principal).token
        unused = invites.create(principal).token
    invites.accept(web_principal(returned), token)

    assert notify("user.deleted", sub="owner") == 204

    assert _roles("우리 집") == {heir.pk: ["owner"], later.pk: ["family"], returned.pk: ["family"]}
    # 떠난 집주인이 걸어 둔 초대는 쓸 수 없다.
    with pytest.raises(InviteUnusable):
        invites.accept(web_principal(idp.login(Client(), "guest")), unused)
    with at_home(heir) as principal:
        invites.accept(web_principal(left), invites.create(principal).token)
    assert _roles("우리 집")[left.pk] == ["family"]


@pytest.mark.django_db
def test_a_home_left_empty_is_deleted(idp: Idp) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    family, _ = invite_in(idp, owner, "family")
    result(call(idp.token("owner"), "apply_changes", add_args("두부")))
    other, _ = open_home(idp, "other", "남의 집")
    with at_home(family) as principal:
        homes.leave_home(principal)
    tenant = Tenant.objects.get(name="우리 집")

    assert notify("user.deleted", sub="owner") == 204

    assert not Tenant.objects.filter(pk=tenant.pk).exists()
    for model, path in HOME_TABLES:
        assert not model._base_manager.filter(**{path: tenant.pk}).exists(), model._meta.label
    assert AuditEvent.objects.filter(tenant_id=tenant.pk, action="home.deleted").count() == 1
    assert list(_roles("남의 집")) == [other.pk]


@pytest.mark.django_db
def test_a_family_member_who_withdraws_leaves_the_owner_alone(idp: Idp) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    invite_in(idp, owner, "family")

    assert notify("user.deleted", sub="family") == 204

    assert _roles("우리 집") == {owner.pk: ["owner"]}


def test_who_columns_outlive_their_person() -> None:
    """탈퇴해도 남아야 하는 기록이 사용자를 따라 지워지거나 탈퇴를 막지 않는다."""
    for label in ("accounts", "stock"):
        for model in apps.get_app_config(label).get_models():
            for field in model._meta.concrete_fields:
                if isinstance(field, models.ForeignKey) and field.related_model is User:
                    wanted = models.CASCADE if model is Consent else models.SET_NULL
                    assert field.remote_field.on_delete is wanted, model._meta.label
