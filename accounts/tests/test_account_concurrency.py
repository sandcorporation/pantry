"""PostgreSQL 두 연결: 탈퇴가 초대 받기·나가기·내보내기와 겹친다.

어느 쪽이 먼저든 집은 주인이 꼭 하나이거나 통째로 없다.
"""

import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import Client
from sandcorp_kit.auth.models import FederatedSubject
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.invites import InviteUnusable
from sandcorp_kit.perm.models import RoleAssignment

from accounts import departure, homes, invites, withdrawal
from accounts.models import WebhookReceipt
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
from stock.batches import Draft
from stock.models import Batch

pytestmark = pytest.mark.django_db(transaction=True)


def _someone_waits_for_a_lock() -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock')"
        )
        return bool(cursor.fetchone()[0])


def _overlap(
    monkeypatch: pytest.MonkeyPatch,
    pause_at: tuple[Any, str],
    first: Callable[[], Any],
    second: Callable[[], Any],
) -> tuple[Any, Any]:
    """`first` 를 `pause_at` 함수가 끝난 자리(트랜잭션 안)에 세우고, `second` 가 DB 잠금을
    기다리기 시작한 것을 본 뒤 푼다. 예외는 값으로 돌려준다."""
    paused, release = threading.Event(), threading.Event()
    owner, name = pause_at
    original = getattr(owner, name)

    def pausing(*args: Any, **kwargs: Any) -> Any:
        value = original(*args, **kwargs)
        if not paused.is_set():
            paused.set()
            assert release.wait(5)
        return value

    def run(request: Callable[[], Any]) -> Any:
        try:
            return request()
        except Exception as error:
            return error
        finally:
            connections.close_all()

    monkeypatch.setattr(owner, name, pausing)
    with ThreadPoolExecutor(2) as pool:
        one = pool.submit(contextvars.copy_context().run, run, first)
        try:
            assert paused.wait(5), one.result(0)
            two = pool.submit(contextvars.copy_context().run, run, second)
            while not two.done() and not _someone_waits_for_a_lock():
                pass
            assert not two.done(), two.result()
        finally:
            release.set()
        return one.result(), two.result()


# 탈퇴가 잠금을 다 잡은 자리.
_WITHDRAWING = (departure, "lock_households")


def _withdraw(sub: str = "owner") -> Callable[[], Any]:
    return lambda: notify("user.deleted", sub=sub)


def _members() -> dict[int, str]:
    rows = RoleAssignment.objects.filter(membership__status=Membership.Status.ACTIVE)
    return {row.membership.user_id: row.role.key for row in rows.select_related("role")}


def test_an_invite_accepted_first_makes_the_newcomer_the_owner(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    with at_home(owner) as principal:
        token = invites.create(principal).token
    guest = idp.login(Client(), "guest")

    _, status = _overlap(
        monkeypatch,
        (invites, "record_consent"),
        lambda: invites.accept(web_principal(guest), token),
        _withdraw(),
    )

    assert status == 204
    assert _members() == {guest.pk: "owner"}


def test_an_invite_accepted_while_the_owner_goes_finds_no_home(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    with at_home(owner) as principal:
        token = invites.create(principal).token
    guest = idp.login(Client(), "guest")

    status, refused = _overlap(
        monkeypatch,
        _WITHDRAWING,
        _withdraw(),
        lambda: invites.accept(web_principal(guest), token),
    )

    assert status == 204
    assert isinstance(refused, NotFound), refused
    assert not Tenant.objects.exists() and _members() == {}


def test_an_old_invite_accepted_while_the_owner_hands_over_is_refused(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    family, _ = invite_in(idp, owner, "family")
    with at_home(owner) as principal:
        token = invites.create(principal).token
    guest = idp.login(Client(), "guest")

    status, refused = _overlap(
        monkeypatch,
        _WITHDRAWING,
        _withdraw(),
        lambda: invites.accept(web_principal(guest), token),
    )

    assert status == 204
    assert isinstance(refused, InviteUnusable), refused
    assert _members() == {family.pk: "owner"}


def test_a_person_joining_a_home_while_withdrawing_is_taken_out_of_it(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    with at_home(owner) as principal:
        token = invites.create(principal).token
    guest = idp.login(Client(), "guest")

    _, status = _overlap(
        monkeypatch,
        (invites, "record_consent"),
        lambda: invites.accept(web_principal(guest), token),
        _withdraw("guest"),
    )

    assert status == 204
    assert _members() == {owner.pk: "owner"}


def _leaving(family_sub: str, idp: Idp) -> tuple[Any, Any, Callable[[], Any]]:
    owner, _ = open_home(idp, "owner", "우리 집")
    family, _ = invite_in(idp, owner, family_sub)

    def leave() -> None:
        with at_home(family) as principal:
            homes.leave_home(principal)

    return owner, family, leave


def test_family_that_left_first_is_not_given_the_home(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, _, leave = _leaving("family", idp)

    left, status = _overlap(monkeypatch, (homes, "disable_membership"), leave, _withdraw())

    assert (left, status) == (None, 204)
    assert not Tenant.objects.exists() and _members() == {}


def test_family_made_owner_first_cannot_leave(idp: Idp, monkeypatch: pytest.MonkeyPatch) -> None:
    _, family, leave = _leaving("family", idp)

    status, refused = _overlap(monkeypatch, _WITHDRAWING, _withdraw(), leave)

    assert status == 204
    assert isinstance(refused, NotPermitted), refused
    assert _members() == {family.pk: "owner"}


def _removing(idp: Idp) -> tuple[Any, Callable[[], Any]]:
    owner, _ = open_home(idp, "owner", "우리 집")
    family, _ = invite_in(idp, owner, "family")
    target = Membership.objects.get(user=family).pk

    def remove() -> None:
        with at_home(owner) as principal:
            homes.remove_member(principal, target)

    return family, remove


def test_family_removed_first_is_not_given_the_home(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, remove = _removing(idp)

    _, status = _overlap(monkeypatch, (homes, "disable_membership"), remove, _withdraw())

    assert status == 204
    assert not Tenant.objects.exists() and _members() == {}


def test_family_made_owner_first_cannot_be_removed(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    family, remove = _removing(idp)

    status, refused = _overlap(monkeypatch, _WITHDRAWING, _withdraw(), remove)

    assert status == 204
    assert isinstance(refused, NotPermitted), refused
    assert _members() == {family.pk: "owner"}


def test_the_owner_and_the_heir_withdrawing_at_once_leave_the_next_one(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    invite_in(idp, owner, "first")
    second, _ = invite_in(idp, owner, "second")

    statuses = _overlap(monkeypatch, _WITHDRAWING, _withdraw(), _withdraw("first"))

    assert statuses == (204, 204)
    assert _members() == {second.pk: "owner"}


def test_the_same_notice_arriving_twice_at_once_is_handled_once(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    family, _ = invite_in(idp, owner, "family")
    handled: list[str] = []
    real = withdrawal.withdraw

    def counted(issuer: str, sub: str) -> None:
        handled.append(sub)
        real(issuer, sub)

    monkeypatch.setattr(withdrawal, "withdraw", counted)

    def send() -> int:
        return notify("user.deleted", event_id="01TWICE", sub="owner")

    statuses = _overlap(monkeypatch, _WITHDRAWING, send, send)

    assert statuses == (204, 204)
    assert handled == ["owner"]
    assert WebhookReceipt.objects.count() == 1
    assert _members() == {family.pk: "owner"}


def test_a_write_in_flight_is_renamed_with_the_rest(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    open_home(idp, "old", "우리 집")
    token = idp.token("old")

    _, status = _overlap(
        monkeypatch,
        (Draft, "create"),
        lambda: result(call(token, "apply_changes", add_args("두부"))),
        lambda: notify("user.merged", from_sub="old", to_sub="new"),
    )

    assert status == 204
    (survivor,) = _members()
    assert [b.actor_id for b in Batch.unscoped(reason="시험: 누가")] == [survivor]


def test_an_invite_cannot_be_made_while_the_home_is_being_deleted(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")

    def invite() -> None:
        with at_home(owner) as principal:
            invites.create(principal)

    status, refused = _overlap(monkeypatch, _WITHDRAWING, _withdraw(), invite)

    assert status == 204
    assert isinstance(refused, NotFound), refused


def test_a_survivor_withdrawing_while_the_merge_runs_takes_the_home_along(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    """남는 계정이 아직 이 앱에 없으면 잠글 행이 없다 — 알림끼리 차례를 선다."""
    open_home(idp, "old", "우리 집")

    statuses = _overlap(
        monkeypatch,
        _WITHDRAWING,
        lambda: notify("user.merged", from_sub="old", to_sub="new"),
        _withdraw("new"),
    )

    assert statuses == (204, 204)
    assert not Tenant.objects.exists() and _members() == {}


def test_a_token_first_used_while_the_person_goes_makes_no_one(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    token = idp.token("leaver")

    status, answer = _overlap(
        monkeypatch,
        (departure, "remember"),  # 사라진 표시를 남기고 아직 커밋하지 않은 자리
        _withdraw("leaver"),
        lambda: rpc("tools/list", token=token),
    )

    assert (status, answer.status_code) == (204, 401)
    assert not User.objects.exists() and not FederatedSubject.objects.exists()
