"""식단 줄: 셈해 읽기, 체크·풀기·산 값 고치기, 「장보기 끝」(명세 규칙 5~12, S1~S5, S21~S26)."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.errors import InsufficientScope, NotFound, NotPermitted
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, at_home
from stock import meal_shopping, meals, services
from stock.models import Batch

pytestmark = pytest.mark.django_db

MONDAY, WEDNESDAY = date(2026, 1, 5), date(2026, 1, 7)


@pytest.fixture
def user(idp: Idp) -> User:
    person = idp.login(Client(), "sub-1")
    create_home(person, "우리 집", 2)
    return person


@pytest.fixture
def me(user: User) -> Iterator[Principal]:
    with at_home(user) as principal:
        yield principal


@pytest.fixture
def ai(me: Principal) -> Principal:
    return replace(me, via="mcp")


def _count(name: str, count: str = "1", unit: str = "모", **bought: Any) -> services.CountUse:
    return services.CountUse(name, Decimal(count), unit, **bought)


def _buy(name: str) -> services.StateUse:
    return services.StateUse(name, "little", buy=True)


def _ingredients(*uses: services.CountUse | services.StateUse) -> list[services.MealIngredient]:
    return [services.MealIngredient(use.name, "적당히", kcal=10, use=use) for use in uses]


def _steps(*names: str) -> list[object]:
    """AI 의 저장은 재료가 순서의 넣는 것에 있어야 한다."""
    used = [{"name": name} for name in names]
    return [{"text": "썬다", "method": "손질", "ingredients": used}]


def _meal(
    me: Principal,
    name: str,
    *uses: services.CountUse | services.StateUse,
    on: date | None = None,
    by_ai: bool = False,
) -> str:
    add = services.AddMeal(
        name=name,
        ingredients=_ingredients(*uses),
        steps=_steps(*(use.name for use in uses)) if by_ai else None,
        planned_on=on,
        slot="저녁" if on else "",
        by_ai=by_ai,
    )
    saved = services.apply_changes(me, [add])
    return str(saved.changes[-1].id)


def _remove_meal(me: Principal, meal_id: str) -> None:
    (meal,) = [meal for meal in meals.list_meals(me) if str(meal.pk) == meal_id]
    services.apply_changes(me, [services.RemoveMeal(meal_id, meal.version)])


def _have(me: Principal, name: str, said: str, place: str = "") -> None:
    """「2모」「넉넉함」. 화면처럼 더한다."""
    states = {"넉넉함": "plenty", "조금": "little", "없음": "none"}
    fields: dict[str, Any] = {"amount": states.get(said, "count"), "place": place}
    if said not in states:
        fields |= {"count": Decimal(said[:-1]), "unit": said[-1]}
    services.apply_changes(me, [services.AddStock(name, **fields)])


def _want(me: Principal, name: str, count: str | None = None) -> None:
    """장보기에 직접 넣는다."""
    fields: dict[str, Any] = {}
    if count:
        fields = {"amount": "count", "count": Decimal(count), "unit": "모"}
    services.apply_changes(me, [services.AddShopping(name, **fields)])


def _rows(me: Principal) -> list[dict[str, Any]]:
    return [dict(services.stock_row(item)) for item in services.list_stock(me)]


def _stock(me: Principal) -> list[str]:
    said = []
    for row in _rows(me):
        amount = row["amount"]
        how = f"{amount['count']:g}{amount['unit']}" if amount["count"] else amount["kind"]
        said.append(f"{row['name']} {how}")
    return sorted(said)


def _lines(me: Principal) -> list[str]:
    return [
        f"{'✓' if line.checked else ''}{line.name}"
        + ("" if line.count is None else f" {line.count.normalize():f}{line.unit}")
        for line in meal_shopping.tally(me).lines
    ]


def _direct(me: Principal) -> list[str]:
    return [item.name for item in services.list_shopping(me)]


def _check(me: Principal, name: str, unit: str = "모", seen: str | None = "1") -> None:
    services.check_meal_line(me, name, unit, None if seen is None else Decimal(seen))


def _first_week(me: Principal, ai: Principal) -> str:
    """S1: 재고를 두고 AI 가 세 요리를 넣는다. 수요일 두부조림의 번호를 준다."""
    _have(me, "두부", "2모")
    _have(me, "대파", "넉넉함")
    _have(me, "계란", "10개")
    leek = services.StateUse("대파", "little")
    _meal(ai, "두부찌개", _count("두부"), leek, on=MONDAY, by_ai=True)
    _meal(ai, "계란말이", _count("계란", "3", "개"), on=MONDAY, by_ai=True)
    return _meal(ai, "두부조림", _count("두부", "2"), on=WEDNESDAY, by_ai=True)


# ── 시나리오 ─────────────────────────────────────────────────────────────────


def test_a_week_of_meals_makes_one_line_and_leaves_the_stock(  # S1
    me: Principal, ai: Principal
) -> None:
    _first_week(me, ai)

    found = meal_shopping.tally(me)

    assert _lines(me) == ["두부 1모"]
    assert [meal.name for meal in found.lines[0].meals] == ["두부조림"]
    assert _stock(me) == ["계란 10개", "대파 plenty", "두부 2모"]


def test_removing_the_meal_removes_its_line_and_keeps_direct_lines(  # S2
    me: Principal, ai: Principal
) -> None:
    braise = _first_week(me, ai)
    _want(me, "우유")

    _remove_meal(me, braise)

    assert _lines(me) == [] and _direct(me) == ["우유"]


def test_a_direct_line_covers_the_shortage(me: Principal, ai: Principal) -> None:  # S3
    _first_week(me, ai)

    _want(me, "두부", "1")

    assert _lines(me) == [] and _direct(me) == ["두부"]


def test_a_checked_line_stays_and_finishing_it_can_be_undone(  # S4, S5
    me: Principal, ai: Principal
) -> None:
    braise = _first_week(me, ai)
    _check(me, "두부")

    _remove_meal(me, braise)

    assert _lines(me) == ["✓두부 1모"]
    assert meal_shopping.tally(me).lines[0].meals == ()

    done = services.finish_shopping(me)

    assert [row["name"] for row in done.stocked] == ["두부"]
    assert done.planned == (done.stocked[0]["id"],)
    assert _stock(me) == ["계란 10개", "대파 plenty", "두부 1모", "두부 2모"]
    assert _lines(me) == []

    assert done.batch is not None
    services.undo(me, done.batch)

    assert _stock(me) == ["계란 10개", "대파 plenty", "두부 2모"]
    assert _lines(me) == []


def test_a_bought_state_replaces_the_little_row_and_takes_its_place(  # S21
    me: Principal,
) -> None:
    _have(me, "대파", "조금", place="냉장")
    _meal(me, "파전", _buy("대파"))
    assert _lines(me) == ["대파"]
    _check(me, "대파", "", None)

    done = services.finish_shopping(me)

    (row,) = _rows(me)
    assert (row["amount"]["kind"], row["place"]) == ("plenty", "냉장")
    assert _lines(me) == []
    assert done.batch is not None
    services.undo(me, done.batch)
    assert _stock(me) == ["대파 little"] and _lines(me) == ["대파"]


def test_the_bought_leek_is_left_little_after_cooking(me: Principal) -> None:  # S24
    _have(me, "대파", "조금")
    meal_id = _meal(me, "파전", _buy("대파"))
    _check(me, "대파", "", None)
    services.finish_shopping(me)
    assert _stock(me) == ["대파 plenty"]
    (meal,) = meals.list_meals(me)

    services.apply_changes(me, [services.CompleteMeal(meal_id, meal.version)])

    assert _stock(me) == ["대파 little"]
    assert meals.list_meals(me) == []


def test_what_the_ai_bought_is_not_stocked_twice(me: Principal, ai: Principal) -> None:  # S22
    _meal(me, "두부조림", _count("두부"))
    _check(me, "두부")

    services.apply_changes(
        ai, [services.AddStock("두부", amount="count", count=Decimal(1), unit="모")]
    )
    done = services.finish_shopping(me)

    assert done == services.Finished(None, (), ())
    assert _stock(me) == ["두부 1모"] and _lines(me) == []


def test_a_bought_row_added_on_the_screen_keeps_the_check(me: Principal) -> None:
    _meal(me, "두부조림", _count("두부", "2"))
    _check(me, "두부", seen="2")

    _have(me, "두부", "1모")

    assert _lines(me) == ["✓두부 2모"]


def test_a_zero_row_is_no_stock(me: Principal) -> None:  # S23
    _have(me, "두부", "1팩")
    services.apply_changes(me, [services.UseStock("두부", count=Decimal(1), unit="팩")])

    _meal(me, "두부조림", _count("두부"))

    assert _lines(me) == ["두부 1모"]


def test_a_larger_direct_line_is_the_only_line(me: Principal) -> None:  # S25
    _meal(me, "두부조림", _count("두부", "2"))
    assert _lines(me) == ["두부 2모"]

    _want(me, "두부", "3")

    assert _lines(me) == [] and _direct(me) == ["두부"]


def test_buying_a_direct_line_without_amount_ends_the_shortage(me: Principal) -> None:  # S26
    _meal(me, "두부조림", _count("두부"))
    _want(me, "두부")
    services.check_shopping(me, str(services.list_shopping(me)[0].pk), True)

    services.finish_shopping(me)

    assert _lines(me) == [] and _direct(me) == []


# ── 체크·풀기 ────────────────────────────────────────────────────────────────


def test_a_check_freezes_the_amount_and_a_second_check_merges(me: Principal) -> None:
    first = _meal(me, "두부찌개", _count("두부"))
    _check(me, "두부")
    second = _meal(me, "두부조림", _count("두부", "2"))
    assert _lines(me) == ["✓두부 1모", "두부 2모"]

    _check(me, "두부", seen="2")

    assert _lines(me) == ["✓두부 3모"]
    assert [meal.id for meal in meal_shopping.tally(me).lines[0].meals] == [int(first), int(second)]

    services.uncheck_meal_line(me, "두부", "모")
    services.uncheck_meal_line(me, "두부", "모")

    assert _lines(me) == ["두부 3모"]


def test_pressing_twice_does_not_double(me: Principal) -> None:
    _meal(me, "두부조림", _count("두부"))

    _check(me, "두부")
    _check(me, "두부")

    assert _lines(me) == ["✓두부 1모"]


def test_a_stale_amount_is_not_saved_and_the_line_is_told(me: Principal) -> None:
    meal = _meal(me, "두부조림", _count("두부", "2"))

    with pytest.raises(services.ChangesConflict) as caught:
        _check(me, "두부", seen="1")

    (problem,) = caught.value.problems
    assert problem.rows == (
        {"name": "두부", "count": 2.0, "unit": "모", "checked": False, "meal_ids": [int(meal)]},
    )
    assert "두부 2모" in str(caught.value)
    assert _lines(me) == ["두부 2모"]


def test_checking_a_line_that_is_gone_is_a_conflict(me: Principal) -> None:
    with pytest.raises(services.ChangesConflict) as caught:
        _check(me, "두부")

    assert caught.value.problems[0].rows == ()


def test_a_reader_cannot_check(me: Principal) -> None:
    _meal(me, "두부조림", _count("두부"))
    reader = replace(me, scopes=frozenset({"pantry.read"}))

    with pytest.raises((InsufficientScope, NotPermitted)):
        _check(reader, "두부")
    with pytest.raises((InsufficientScope, NotPermitted)):
        services.uncheck_meal_line(reader, "두부", "모")

    assert _lines(reader) == ["두부 1모"]


def test_checking_is_not_a_batch(me: Principal) -> None:
    _meal(me, "두부조림", _count("두부"))
    before = Batch.objects.count()

    _check(me, "두부")
    services.uncheck_meal_line(me, "두부", "모")

    assert Batch.objects.count() == before


# ── 산 값 고치기 ─────────────────────────────────────────────────────────────


def test_the_bought_value_of_a_checked_line_is_what_gets_stocked(me: Principal) -> None:
    _have(me, "계란", "1개", place="냉동")
    _meal(me, "두부조림", _count("두부", "2", place="냉장", keep_days=3))
    _check(me, "두부", seen="2")

    bought = meal_shopping.Bought(count=Decimal(3), unit="팩", place="냉동", keep_days=5)
    line = services.edit_meal_check(me, "두부", "모", bought)

    assert (line.count, line.unit, line.place, line.keep_days) == (Decimal(3), "팩", "냉동", 5)
    assert _lines(me) == ["✓두부 3팩"]

    done = services.finish_shopping(me)

    (row,) = done.stocked
    assert row["amount"] == {"kind": "count", "count": 3.0, "unit": "팩"}
    assert row["expires"] == {
        "date": (localdate(clock.now()) + timedelta(days=5)).isoformat(),
        "estimated": True,
    }


def test_a_checked_line_without_keep_days_gets_no_expiry_and_follows_the_place(
    me: Principal,
) -> None:
    _have(me, "두부", "1모", place="냉동")
    _meal(me, "두부조림", _count("두부", "2"))
    _check(me, "두부")

    (row,) = services.finish_shopping(me).stocked

    assert (row["place"], row["expires"]) == ("냉동", None)


def test_a_state_line_can_be_bought_by_count(me: Principal) -> None:
    _have(me, "대파", "조금")
    _meal(me, "파전", _buy("대파"))
    _check(me, "대파", "", None)

    services.edit_meal_check(me, "대파", "", meal_shopping.Bought(count=Decimal(2), unit="대"))
    services.finish_shopping(me)

    assert _stock(me) == ["대파 2대", "대파 little"]


@pytest.mark.parametrize(
    ("bought", "field"),
    [
        (meal_shopping.Bought(count=Decimal(0), unit="모"), "count"),
        (meal_shopping.Bought(count=None, unit="모"), "count"),
        (meal_shopping.Bought(amount="plenty"), "amount"),
        (meal_shopping.Bought(count=Decimal(1), unit="모", place="99"), "place"),
        (meal_shopping.Bought(count=Decimal(1), unit="모", keep_days=-1), "keep_days"),
    ],
)
def test_a_wrong_bought_value_is_refused(
    me: Principal, bought: meal_shopping.Bought, field: str
) -> None:
    _meal(me, "두부조림", _count("두부"))
    _check(me, "두부")

    with pytest.raises(services.ChangesRejected) as caught:
        services.edit_meal_check(me, "두부", "모", bought)

    assert [problem.field for problem in caught.value.problems] == [field]
    assert _lines(me) == ["✓두부 1모"]


def test_a_line_that_is_not_checked_cannot_be_edited(me: Principal) -> None:
    _meal(me, "두부조림", _count("두부"))

    with pytest.raises(NotFound):
        services.edit_meal_check(me, "두부", "모", meal_shopping.Bought(count=Decimal(1)))


# ── 묶음과 되돌리기 ──────────────────────────────────────────────────────────


def test_an_earlier_stock_batch_can_be_undone_after_the_meals_changed(me: Principal) -> None:
    meal = _meal(me, "두부조림", _count("두부", "2"))
    added = services.apply_changes(
        me, [services.AddStock("두부", amount="count", count=Decimal(1), unit="모")]
    )
    _check(me, "두부")

    _remove_meal(me, meal)
    assert added.batch is not None
    services.undo(me, added.batch)

    assert _stock(me) == [] and _lines(me) == ["✓두부 1모"]


# ── AI 의 저장(규칙 7) ───────────────────────────────────────────────────────


@pytest.mark.parametrize("held", ["2팩", "조금"])
def test_the_ai_cannot_count_in_a_unit_the_stock_does_not_have(
    me: Principal, ai: Principal, held: str
) -> None:
    _have(me, "두부", held)

    with pytest.raises(services.ChangesConflict) as caught:
        _meal(ai, "두부조림", _count("두부"), by_ai=True)

    (problem,) = caught.value.problems
    assert problem.field == "ingredients" and "「두부」의 쓸 재고" in problem.reason
    assert [row["name"] for row in problem.rows] == ["두부"]
    assert meals.list_meals(me) == []


@pytest.mark.parametrize("held", [None, "없음", "2모", "넉넉함"])
def test_the_ai_can_count_what_the_stock_does_not_contradict(
    me: Principal, ai: Principal, held: str | None
) -> None:
    if held:
        _have(me, "두부", held)

    _meal(ai, "두부조림", _count("두부"), by_ai=True)

    assert len(meals.list_meals(me)) == 1


def test_the_screen_and_a_line_without_use_are_not_blocked(me: Principal, ai: Principal) -> None:
    _have(me, "두부", "2팩")

    _meal(me, "두부조림", _count("두부"))
    bare = services.AddMeal(
        name="두부찌개",
        ingredients=[services.MealIngredient("두부", "1모", kcal=10)],
        steps=_steps("두부"),
        by_ai=True,
    )
    services.apply_changes(ai, [bare])

    assert len(meals.list_meals(me)) == 2


def test_the_ai_may_send_the_same_use_again_but_not_a_new_count(
    me: Principal, ai: Principal
) -> None:
    meal_id = _meal(me, "두부조림", _count("두부"))
    _have(me, "두부", "2팩")

    def change(count: str, version: int) -> services.UpdateMeal:
        ingredients = _ingredients(_count("두부", count))
        return services.UpdateMeal(meal_id, version, ingredients=ingredients, by_ai=True)

    (meal,) = meals.list_meals(me)
    services.apply_changes(ai, [change("1", meal.version)])
    (meal,) = meals.list_meals(me)

    with pytest.raises(services.ChangesConflict):
        services.apply_changes(ai, [change("2", meal.version)])


# ── 읽기 ─────────────────────────────────────────────────────────────────────


def test_reading_does_not_ask_more_for_more_meals(me: Principal) -> None:
    def asked() -> int:
        with CaptureQueriesContext(connection) as queries:
            meal_shopping.tally(me)
        return len(queries)

    _have(me, "두부", "1모")
    _meal(me, "두부조림", _count("두부", "2"), _buy("대파"))
    _check(me, "두부")
    one = asked()

    for name in ("무", "파", "마늘"):
        _meal(me, f"{name}국", _count(name, "1", "개"))
    _check(me, "무", "개")

    assert asked() == one
