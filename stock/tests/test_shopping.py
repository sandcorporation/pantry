"""장보기: 더하기·고치기·빼기, 체크, 「장보기 끝」, 되돌리기. 서비스 함수로 부른다."""

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, at_home, call, result
from stock import services
from stock.batches import UndoBlocked
from stock.models import Batch

pytestmark = pytest.mark.django_db


@pytest.fixture
def user(idp: Idp) -> User:
    person = idp.login(Client(), "sub-1")
    create_home(person, "우리 집", 2)
    return person


@pytest.fixture
def me(user: User) -> Iterator[Principal]:
    with at_home(user) as principal:
        yield principal


def _add(me: Principal, name: str, count: int | None = None, **fields: Any) -> None:
    if count is not None:
        fields |= {"amount": "count", "count": Decimal(count)}
    services.apply_changes(me, [services.AddShopping(name, **fields)])


def _list(me: Principal) -> dict[str, dict[str, Any]]:
    rows: list[dict[str, Any]] = [services.shopping_row(i) for i in services.list_shopping(me)]
    return {row["name"]: row for row in rows}


def _stock(me: Principal) -> dict[str, dict[str, Any]]:
    rows: list[dict[str, Any]] = [services.stock_row(i) for i in services.list_stock(me)]
    return {row["name"]: row for row in rows}


def _check(me: Principal, *names: str) -> None:
    rows = _list(me)
    for name in names:
        services.check_shopping(me, rows[name]["id"], True)


def _batches() -> int:
    return Batch.objects.count()


@contextmanager
def _conflict() -> Iterator[list[str]]:
    """겹침 거절의 까닭을 담아 준다."""
    reasons: list[str] = []
    with pytest.raises(services.ChangesConflict) as raised:
        yield reasons
    reasons.extend(problem.reason for problem in raised.value.problems)


# ── 적기 ─────────────────────────────────────────────────────────────────────


def test_adding_a_name_again_replaces_the_amount_of_its_line(me: Principal) -> None:
    _add(me, "두부", 2, unit="모", place="냉장", keep_days=5)
    _check(me, "두부")

    _add(me, " 두부 ", 3, unit="모")

    row = _list(me)["두부"]
    assert list(_list(me)) == ["두부"]
    assert row["amount"] == {"kind": "count", "count": 3.0, "unit": "모"}
    # 보내지 않은 칸과 체크는 그대로다.
    assert (row["place"], row["keep_days"], row["checked"]) == ("냉장", 5, True)
    before = _batches()
    _add(me, "두부")
    assert _batches() == before and _list(me)["두부"] == row


def test_adding_only_a_new_line_leaves_the_line_of_that_name(me: Principal) -> None:
    services.apply_changes(me, [services.AddShopping("두부", amount="count", count=Decimal(2))])

    with pytest.raises(services.ChangesConflict) as refused:
        services.apply_changes(me, [services.AddShopping("두부", food=False, only_new=True)])

    assert [problem.field for problem in refused.value.problems] == ["name"]
    assert _list(me)["두부"]["food"] is True
    assert _list(me)["두부"]["amount"]["count"] == 2


def test_a_line_is_edited_and_removed_but_never_onto_another_name(me: Principal) -> None:
    _add(me, "두부")
    _add(me, "우유", place="냉장", keep_days=7)
    milk = _list(me)["우유"]

    with _conflict() as reasons:
        services.apply_changes(me, [services.UpdateShopping(milk["id"], milk["version"], "두부")])
    assert reasons == ["같은 이름이 이미 있습니다."]

    saved = services.apply_changes(
        me, [services.UpdateShopping(milk["id"], milk["version"], "키친타월", food=False)]
    )
    towel = _list(me)["키친타월"]
    assert saved.batch is not None
    assert (towel["food"], towel["place"], towel["keep_days"]) == (False, "안 정함", None)
    with _conflict() as reasons:
        services.apply_changes(me, [services.RemoveShopping(milk["id"], milk["version"])])
    assert reasons == ["다른 사람이 먼저 고쳤습니다."]
    services.apply_changes(me, [services.RemoveShopping(towel["id"], towel["version"])])
    assert list(_list(me)) == ["두부"]


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (services.AddShopping(" "), "name"),
        (services.AddShopping("쌀", amount="none"), "amount"),
        (services.AddShopping("쌀", amount="count"), "count"),
        (services.AddShopping("쌀", keep_days=0), "keep_days"),
        (services.AddShopping("쌀", place="창고"), "place"),
    ],
)
def test_a_wrong_line_saves_nothing(
    me: Principal, change: services.AddShopping, field: str
) -> None:
    with pytest.raises(services.ChangesRejected) as raised:
        services.apply_changes(me, [services.AddShopping("두부"), change])

    assert [(p.index, p.field) for p in raised.value.problems] == [(1, field)]
    assert _list(me) == {} and _batches() == 0


# ── 체크 ─────────────────────────────────────────────────────────────────────


def test_a_check_keeps_the_value_sent_and_is_not_a_batch(me: Principal) -> None:
    _add(me, "두부")
    row = _list(me)["두부"]
    before = _batches()

    services.check_shopping(me, row["id"], True)
    again = services.check_shopping(me, row["id"], True)

    assert again == {**row, "checked": True}
    assert services.check_shopping(me, row["id"], False) == row
    assert _batches() == before


def test_writing_needs_the_scope_and_stays_in_the_home(idp: Idp, me: Principal) -> None:
    _add(me, "두부")
    row = _list(me)["두부"]
    reader = replace(me, scopes=frozenset({"pantry.read"}))
    for write in (
        lambda: services.check_shopping(reader, row["id"], True),
        lambda: services.finish_shopping(reader),
        lambda: services.apply_changes(reader, [services.AddShopping("우유")]),
    ):
        with pytest.raises(NotPermitted):
            write()

    other = idp.login(Client(), "sub-2")
    create_home(other, "남의 집", 1)
    with at_home(other) as stranger:
        for item_id in (row["id"], "0", "x", "9" * 30):
            with pytest.raises(NotFound):
                services.check_shopping(stranger, item_id, True)
        with pytest.raises(services.ChangesRejected, match=r"그 줄이 없습니다\."):
            services.apply_changes(stranger, [services.RemoveShopping(row["id"], row["version"])])
        assert services.finish_shopping(stranger).batch is None


# ── 장보기 끝 ────────────────────────────────────────────────────────────────


def _shopped(me: Principal) -> None:
    """체크: 두부(다 적음)·우유(빈 칸)·키친타월(식재료 아님). 계란은 안 함."""
    _add(me, "두부", 2, unit="모", place="냉장", keep_days=5)
    _add(me, "우유")
    _add(me, "키친타월", food=False)
    _add(me, "계란", 10)
    _check(me, "두부", "우유", "키친타월")


def test_finishing_moves_checked_food_into_stock_as_one_batch(me: Principal) -> None:
    services.apply_changes(me, [services.AddStock("우유", amount="none")])
    _shopped(me)
    before = _batches()

    done = services.finish_shopping(me)

    today = localdate(clock.now())
    assert done.batch is not None and _batches() == before + 1
    assert [row["name"] for row in done.stocked] == ["두부", "우유"]
    assert [row["name"] for row in done.dropped] == ["키친타월"]
    assert list(_list(me)) == ["계란"]
    stock = _stock(me)
    assert sorted(stock) == ["두부", "우유"]
    two = {"kind": "count", "count": 2.0, "unit": "모"}
    assert (stock["두부"]["amount"], stock["두부"]["arrived"]) == (two, two)
    assert stock["두부"]["place"] == "냉장"
    assert stock["두부"]["bought_on"] == today.isoformat()
    assert stock["두부"]["expires"] == {
        "date": (today + timedelta(days=5)).isoformat(),
        "estimated": True,
    }
    # 빈 칸. 「없음」 줄은 새 줄이 대신한다.
    assert stock["우유"]["amount"]["kind"] == "unknown"
    assert (stock["우유"]["place"], stock["우유"]["expires"]) == ("안 정함", None)


def test_finishing_again_saves_nothing(me: Principal) -> None:
    _shopped(me)
    services.finish_shopping(me)
    before = _batches()

    again = services.finish_shopping(me)

    assert again == services.Finished(None, (), ())
    assert _batches() == before and sorted(_stock(me)) == ["두부", "우유"]


def test_undoing_a_finish_brings_both_back(idp: Idp, user: User) -> None:
    with at_home(user) as me:
        _shopped(me)
        listed = _list(me)
        batch = services.finish_shopping(me).batch
    token = idp.token("sub-1")

    undone = result(call(token, "undo_change", {"batch": batch}))

    assert sorted(c["before"]["name"] for c in undone["changes"] if c["target"] == "stock") == [
        "두부",
        "우유",
    ]
    with at_home(user) as me:
        assert _stock(me) == {}
        back = _list(me)
        assert {name: {**row, "version": 0} for name, row in back.items()} == {
            name: {**row, "version": 0} for name, row in listed.items()
        }
    result(call(token, "undo_change", {"batch": undone["batch"]}))
    with at_home(user) as me:
        assert sorted(_stock(me)) == ["두부", "우유"]
        assert list(_list(me)) == ["계란"]


def test_undoing_keeps_a_line_that_took_the_name_meanwhile(me: Principal) -> None:
    _shopped(me)
    batch = services.finish_shopping(me).batch
    assert batch is not None
    _add(me, "두부", 4)
    mine = _list(me)["두부"]

    undone = services.undo(me, batch)

    assert undone.kept == ("두부",)
    assert _list(me)["두부"] == mine
    assert sorted(_list(me)) == ["계란", "두부", "우유", "키친타월"]
    assert _stock(me) == {}


def test_a_check_after_a_batch_does_not_block_its_undo(me: Principal) -> None:
    saved = services.apply_changes(me, [services.AddShopping("두부")])
    assert saved.batch is not None
    _check(me, "두부")

    services.undo(me, saved.batch)

    assert _list(me) == {}


def test_undoing_an_edit_keeps_the_check_made_after_it(me: Principal) -> None:
    _add(me, "두부", 1)
    row = _list(me)["두부"]
    saved = services.apply_changes(
        me, [services.UpdateShopping(row["id"], row["version"], "순두부")]
    )
    assert saved.batch is not None
    _check(me, "순두부")

    services.undo(me, saved.batch)

    assert _list(me)["두부"]["checked"] is True


def test_undo_swaps_names_back_and_refuses_one_taken_by_another_line(me: Principal) -> None:
    _add(me, "두부")
    _add(me, "우유")
    rows = _list(me)
    tofu, milk = rows["두부"], rows["우유"]

    def rename(row: dict[str, Any], name: str, version: int) -> services.UpdateShopping:
        return services.UpdateShopping(row["id"], version, name)

    swapped = services.apply_changes(
        me,
        [
            rename(tofu, "잠깐", tofu["version"]),
            rename(milk, "두부", milk["version"]),
            rename(tofu, "우유", tofu["version"]),
        ],
    )
    assert swapped.batch is not None
    services.undo(me, swapped.batch)
    assert {name: row["id"] for name, row in _list(me).items()} == {
        "두부": tofu["id"],
        "우유": milk["id"],
    }

    row = _list(me)["두부"]
    renamed = services.apply_changes(me, [rename(row, "순두부", row["version"])])
    assert renamed.batch is not None
    _add(me, "두부")
    before = _list(me)

    with pytest.raises(UndoBlocked):
        services.undo(me, renamed.batch)

    assert _list(me) == before
