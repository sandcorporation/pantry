"""권한 「고치기까지」·「읽기만」: 바꾸기, 초대, 집주인 넘기기, 겹침(명세의 권한 표 7)."""

from collections.abc import Callable
from dataclasses import replace
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import transaction
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, InvalidArgs, NotFound, NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm import invites as kit
from sandcorp_kit.perm.models import RoleAssignment

from accounts import departure, homes, invites
from accounts.deletion import delete_home
from accounts.homes import Access
from config.tests.support import (
    Idp,
    add_args,
    at_home,
    call,
    notify,
    open_home,
    overlap,
    result,
    rpc,
    web_principal,
)
from stock import services
from stock.models import Batch

pytestmark = pytest.mark.django_db


def _join(idp: Idp, owner: User, sub: str, access: str | None = None) -> User:
    """초대를 받아 들어온다. `access` 를 안 주면 권한 없이 만든 초대다."""
    with at_home(owner) as principal:
        made = invites.create(principal) if access is None else invites.create(principal, access)
    user = idp.login(Client(), sub)
    invites.accept(web_principal(user), made.token)
    return user


@pytest.fixture
def owner(idp: Idp) -> User:
    user, _ = open_home(idp, "owner", "우리 집")
    return user


def _member(user: User) -> Membership:
    return Membership.objects.get(user=user, status=Membership.Status.ACTIVE)


def _roles(user: User) -> set[str]:
    rows = RoleAssignment.objects.filter(membership=_member(user))
    return set(rows.values_list("role__key", flat=True))


def _change(owner: User, target: User, access: str) -> None:
    with at_home(owner) as principal:
        homes.set_access(principal, _member(target).pk, access)


def _batches() -> int:
    with with_tenant(Tenant.objects.get()):
        return Batch.objects.count()


def test_the_next_save_with_the_same_token_follows_the_permission(idp: Idp, owner: User) -> None:
    family = _join(idp, owner, "family")
    token = idp.token("family", "pantry.read pantry.write")
    result(call(token, "apply_changes", add_args("두부")))

    _change(owner, family, Access.READ)
    refused = call(token, "apply_changes", add_args("계란"))
    assert refused.json()["result"]["isError"], refused.content
    assert _batches() == 1

    _change(owner, family, Access.EDIT)
    result(call(token, "apply_changes", add_args("계란")))
    assert _batches() == 2


def test_the_change_applies_to_an_open_web_session(idp: Idp, owner: User) -> None:
    family = _join(idp, owner, "family")
    with at_home(family) as opened:
        pass
    _change(owner, family, Access.READ)

    with with_tenant(Tenant.objects.get()), pytest.raises(InsufficientScope):
        services.apply_changes(opened, [services.AddStock("두부")])
    assert _batches() == 0


def test_a_member_has_one_of_the_two_permissions(idp: Idp, owner: User) -> None:
    family = _join(idp, owner, "family")
    reader = _join(idp, owner, "reader", Access.READ)

    assert (_roles(family), _roles(reader)) == ({"family"}, {"reader"})
    with at_home(owner) as principal:
        listed = [(m.user, m.access.label) for m in homes.members(principal)]
    assert listed == [(owner, "고치기까지"), (family, "고치기까지"), (reader, "읽기만")]

    _change(owner, family, Access.READ)
    _change(owner, reader, Access.EDIT)
    assert (_roles(family), _roles(reader)) == ({"reader"}, {"family"})


def test_choosing_the_same_permission_changes_nothing(idp: Idp, owner: User) -> None:
    family = _join(idp, owner, "family")
    before = AuditEvent.objects.count()

    _change(owner, family, Access.EDIT)

    assert AuditEvent.objects.count() == before
    assert _roles(family) == {"family"}


@pytest.mark.parametrize("who", ["family", "reader"])
@pytest.mark.parametrize(
    "act",
    [
        lambda p, pk: homes.set_access(p, pk, Access.READ),
        lambda p, _: invites.create(p),
        lambda p, pk: homes.remove_member(p, pk),
        lambda p, _: delete_home(p, "우리 집"),
    ],
    ids=["권한 바꾸기", "초대", "내보내기", "집 지우기"],
)
def test_only_the_owner_manages_the_home(
    idp: Idp, owner: User, who: str, act: Callable[[Principal, int], object]
) -> None:
    users = {"family": _join(idp, owner, "family")}
    users["reader"] = _join(idp, owner, "reader", Access.READ)
    other = _member(_join(idp, owner, "other"))

    with at_home(users[who]) as principal, pytest.raises(InsufficientScope):
        act(principal, other.pk)

    assert _roles(other.user) == {"family"}


def test_the_owner_cannot_change_these(idp: Idp, owner: User) -> None:
    gone = _join(idp, owner, "gone")
    gone_number = _member(gone).pk
    stranger, _ = open_home(idp, "stranger", "다른 집")
    with at_home(owner) as principal:
        homes.remove_member(principal, gone_number)

        with pytest.raises(NotPermitted, match="집주인의 권한"):
            homes.set_access(principal, _member(owner).pk, Access.READ)
        for number in (_member(stranger).pk, gone_number, 10**9):
            with pytest.raises(NotFound):
                homes.set_access(principal, number, Access.READ)

    assert _roles(owner) == _roles(stranger) == {"owner"}


def test_the_permission_is_changed_on_the_web_only_with_a_known_value(
    idp: Idp, owner: User
) -> None:
    family = _join(idp, owner, "family")
    number = _member(family).pk
    with at_home(owner) as principal:
        as_token = replace(principal, iss="https://auth.example.test/", via="mcp")
        with pytest.raises(NotPermitted, match="웹에서만"):
            homes.set_access(as_token, number, Access.READ)
        for unknown in ("owner", "admin", ""):
            with pytest.raises(InvalidArgs):
                homes.set_access(principal, number, unknown)

    assert _roles(family) == {"family"}
    token = idp.token("owner")
    names = {t["name"] for t in rpc("tools/list", token=token).json()["result"]["tools"]}
    assert len(names) == 8


# ── 초대 ─────────────────────────────────────────────────────────────────────


def test_an_invite_carries_its_permission(idp: Idp, owner: User) -> None:
    with at_home(owner) as principal:
        read = invites.create(principal, Access.READ)
        invites.create(principal)
        # 권한이 생기기 전에 만든 초대도 이 모양이다.
        old = kit.create_invite(principal, "family")
        pending = [invite.access for invite in invites.pending(principal)]
        with pytest.raises(InvalidArgs):
            invites.create(principal, "owner")

    assert pending == [Access.EDIT, Access.EDIT, Access.READ]
    assert invites.peek(read.token).access == Access.READ
    assert invites.peek(old.token).access == Access.EDIT


def test_a_member_who_takes_another_invite_keeps_the_permission(idp: Idp, owner: User) -> None:
    reader = _join(idp, owner, "reader", Access.READ)
    with at_home(owner) as principal:
        again = invites.create(principal)

    invites.accept(web_principal(reader), again.token)

    assert _roles(reader) == {"reader"}


def test_a_removed_member_returns_with_the_new_invite_only(idp: Idp, owner: User) -> None:
    reader = _join(idp, owner, "reader", Access.READ)
    with at_home(owner) as principal:
        homes.remove_member(principal, _member(reader).pk)
        again = invites.create(principal)

    invites.accept(web_principal(reader), again.token)

    assert _roles(reader) == {"family"}


# ── 집주인 넘기기 ────────────────────────────────────────────────────────────


def test_a_reader_who_inherits_the_home_may_do_everything(idp: Idp, owner: User) -> None:
    reader = _join(idp, owner, "reader", Access.READ)

    assert notify("user.deleted", sub="owner") == 204

    assert _roles(reader) == {"owner"}
    with at_home(reader) as principal:
        services.apply_changes(principal, [services.AddStock("두부")])
        invites.create(principal)


# ── 겹침 ─────────────────────────────────────────────────────────────────────


def _lowering(owner: Principal, number: int) -> Callable[[], Any]:
    return lambda: homes.set_access(owner, number, Access.READ)


# 새 역할을 주고 옛 역할을 뺀 뒤, 커밋 전.
_CHANGING = (homes, "unassign_role")


@pytest.mark.django_db(transaction=True)
def test_a_save_that_waits_while_the_permission_drops_is_refused(
    idp: Idp, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    family = _join(idp, owner, "family")
    with at_home(family) as opened:
        pass

    with at_home(owner) as principal:
        _, saved = overlap(
            monkeypatch,
            _CHANGING,
            _lowering(principal, _member(family).pk),
            lambda: services.apply_changes(opened, [services.AddStock("두부")]),
        )

    assert isinstance(saved, InsufficientScope)
    assert _batches() == 0


@pytest.mark.django_db(transaction=True)
def test_a_save_that_waits_while_the_member_is_removed_is_refused(
    idp: Idp, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    family = _join(idp, owner, "family")
    number = _member(family).pk
    with at_home(family) as opened:
        pass

    with at_home(owner) as principal:

        def remove() -> None:
            # 내보내기는 집을 잠그지 않는다 — 저장이 기다리는 사이에 끝나게 잠금을 대신 쥔다.
            with transaction.atomic():
                homes.lock_home(Tenant.objects.get().pk)
                homes.remove_member(principal, number)

        _, saved = overlap(
            monkeypatch,
            (homes, "disable_membership"),
            remove,
            lambda: services.apply_changes(opened, [services.AddStock("두부")]),
        )

    assert isinstance(saved, InsufficientScope)
    assert _batches() == 0


@pytest.mark.django_db(transaction=True)
def test_an_owner_who_leaves_during_a_change_is_not_followed_by_a_reader(
    idp: Idp, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    family = _join(idp, owner, "family")

    with at_home(owner) as principal:
        changed, told = overlap(
            monkeypatch,
            _CHANGING,
            _lowering(principal, _member(family).pk),
            lambda: notify("user.deleted", sub="owner"),
        )

    assert (changed, told) == (None, 204)
    assert _roles(family) == {"owner"}


@pytest.mark.django_db(transaction=True)
def test_a_change_that_waits_for_the_owner_to_leave_is_refused(
    idp: Idp, owner: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    family = _join(idp, owner, "family")
    number = _member(family).pk

    with at_home(owner) as principal:
        told, changed = overlap(
            monkeypatch,
            (departure, "lock_households"),
            lambda: notify("user.deleted", sub="owner"),
            _lowering(principal, number),
        )

    assert told == 204
    assert isinstance(changed, InsufficientScope), changed
    assert _roles(family) == {"owner"}
