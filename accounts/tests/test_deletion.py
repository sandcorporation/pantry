"""집 지우기: 그 집의 자료만 모두 지우고 감사 기록은 남는다."""

from dataclasses import replace
from decimal import Decimal

import pytest
from django.apps import apps
from django.contrib.auth.models import User
from django.db import models
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs, NotFound, NotPermitted
from sandcorp_kit.core.models import Membership, Outbox, SlotBinding, Tenant
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.perm.effective import delegated_scopes
from sandcorp_kit.perm.models import Invite, Role, RoleAssignment

from accounts import homes, invites
from accounts.deletion import HOME_TABLES, KEPT_TABLES, delete_home
from accounts.models import Consent
from config.tests.support import (
    ALL_SCOPES,
    Idp,
    add_args,
    at_home,
    call,
    result,
    web_principal,
)
from stock import services


def _home_with_everything(idp: Idp, sub: str, name: str) -> tuple[User, User]:
    """표마다 행이 있는 집(집주인, 가족)."""
    owner = idp.login(Client(), sub)
    tenant = homes.create_home(owner, name, 2)
    result(call(idp.token(sub), "apply_changes", add_args(f"{name} 두부")))
    family = idp.login(Client(), f"{sub}-family")
    with at_home(owner) as principal:
        records: list[services.AnyChange] = [
            services.AddShopping("우유"),
            services.AddCook(menu="찌개"),
            services.AddRecipe(name="찌개", servings=2),
            services.AddMeal(
                name="찌개",
                ingredients=[
                    services.MealIngredient("무", "1개", use=services.CountUse("무", Decimal(1)))
                ],
            ),
        ]
        services.apply_changes(principal, records)
        services.check_meal_line(principal, "무", "개", Decimal(1))
        invites.accept(web_principal(family), invites.create(principal).token)
        invites.create(principal)
        custom = Role.objects.create(tenant=tenant, key="helper", name="도우미")
        membership = Membership.objects.get(user=family)
        RoleAssignment.objects.create(membership=membership, role=custom)
        SlotBinding.objects.create(slot="mail", key="k", account="a", updated_at=now())
    Outbox.objects.create(
        tenant=tenant, topic="t", idempotency_key=sub, due_at=now(), created_at=now()
    )
    JobRun.objects.create(key="test", tenant=tenant, run_slot=sub, scheduled_for=now())
    return owner, family


def _rows(tenant: Tenant) -> dict[str, int]:
    return {
        model._meta.label: model._base_manager.filter(**{path: tenant}).count()
        for model, path in HOME_TABLES
    }


@pytest.mark.django_db
def test_deleting_a_home_removes_only_its_rows(idp: Idp) -> None:
    owner, family = _home_with_everything(idp, "owner", "우리 집")
    _home_with_everything(idp, "other", "남의 집")
    mine = Tenant.objects.get(name="우리 집")
    theirs = Tenant.objects.get(name="남의 집")
    kept = _rows(theirs)
    audited = AuditEvent.objects.filter(tenant_id=mine.pk).count()
    web = Client()
    web.force_login(family)

    with at_home(owner) as principal:
        delete_home(principal, "우리 집")

    assert not Tenant.objects.filter(pk=mine.pk).exists()
    assert set(_rows(mine).values()) == {0}
    filled = ["StockItem", "ShoppingItem", "CookLog", "Recipe", "Meal", "HomeInfo"]
    filled += ["MealCheck"]
    filled += ["Batch", "Change"]
    assert _rows(theirs) == kept and kept["kit_perm.Invite"]
    assert all(kept[f"stock.{name}"] for name in filled)
    for person in (owner, family):
        assert homes.active_membership(person.pk) is None
    assert "집 만들기" in web.get("/").content.decode()
    assert call(idp.token("owner"), "get_pantry").status_code == 403
    assert AuditEvent.objects.filter(tenant_id=mine.pk).count() > audited
    assert AuditEvent.objects.filter(tenant_id=mine.pk, action="home.deleted").count() == 1
    # 사람의 동의 기록은 집과 함께 지우지 않는다.
    assert Consent.objects.filter(user=owner).exists()


@pytest.mark.django_db
def test_only_the_owner_deletes_and_only_with_the_right_name(idp: Idp) -> None:
    owner, family = _home_with_everything(idp, "owner", "우리 집")
    tenant = Tenant.objects.get(name="우리 집")
    before = _rows(tenant)

    with at_home(owner) as principal:
        for wrong in ("", "우리집", "남의 집"):
            with pytest.raises(InvalidArgs):
                delete_home(principal, wrong)
    with at_home(family) as principal, pytest.raises(NotPermitted):
        delete_home(principal, "우리 집")

    assert _rows(tenant) == before


@pytest.mark.django_db
def test_a_principal_of_another_home_deletes_nothing(idp: Idp) -> None:
    owner, _ = _home_with_everything(idp, "owner", "우리 집")
    other, _ = _home_with_everything(idp, "other", "남의 집")

    with at_home(other) as theirs:
        pass
    with at_home(owner), pytest.raises(NotFound):
        delete_home(theirs, "우리 집")

    assert Tenant.objects.count() == 2


@pytest.mark.django_db
def test_an_old_invite_to_a_deleted_home_is_unknown(idp: Idp) -> None:
    owner, _ = _home_with_everything(idp, "owner", "우리 집")
    with at_home(owner) as principal:
        token = invites.create(principal).token
        delete_home(principal, "우리 집")

    with pytest.raises(NotFound):
        invites.accept(web_principal(idp.login(Client(), "guest")), token)
    assert not Invite.unscoped(reason="시험: 남은 초대").exists()


@pytest.mark.django_db
def test_an_owners_token_cannot_delete_invite_or_remove(idp: Idp) -> None:
    owner, family = _home_with_everything(idp, "owner", "우리 집")
    mine = Membership.objects.get(user=owner)
    theirs = Membership.objects.get(user=family)

    with at_home(owner) as principal:
        token = replace(principal, via="mcp", scopes=delegated_scopes(ALL_SCOPES.split(), mine.pk))
        for attempt in (
            lambda: delete_home(token, "우리 집"),
            lambda: invites.create(token),
            lambda: homes.remove_member(token, theirs.pk),
        ):
            with pytest.raises(NotPermitted):
                attempt()

    assert Membership.objects.filter(status=Membership.Status.ACTIVE).count() == 2


def _points_at(model: type[models.Model]) -> list[type[models.Model]]:
    return [
        field.related_model
        for field in model._meta.concrete_fields
        if isinstance(field, models.ForeignKey) and isinstance(field.related_model, type)
    ]


def _tables_of_a_home() -> set[type[models.Model]]:
    """`Tenant` 를 직접, 또는 다른 집 표를 거쳐 가리키는 모든 표."""
    every = apps.get_models(include_auto_created=True)
    found: set[type[models.Model]] = {Tenant}
    while more := {m for m in every if m not in found and found & set(_points_at(m))}:
        found |= more
    return found - {Tenant}


def test_every_table_of_a_home_is_listed_for_deletion() -> None:
    listed = {model for model, _ in HOME_TABLES} | set(KEPT_TABLES)

    missing = sorted(m._meta.label for m in _tables_of_a_home() - listed)
    assert not missing, f"accounts/deletion.py 의 HOME_TABLES 에 더한다: {missing}"


def test_tables_are_deleted_before_what_they_point_at() -> None:
    order = [model for model, _ in HOME_TABLES]
    for index, model in enumerate(order):
        for target in _points_at(model):
            if target in order and target is not model:
                assert order.index(target) > index, f"{model._meta.label} → {target._meta.label}"
