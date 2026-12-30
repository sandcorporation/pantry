"""식단에서 모자란 재료의 셈(명세 규칙 5~10): 식단 줄과 요리의 재료 상태. DB 를 쓰지 않는다."""

import re
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

import pytest

from stock import shortage
from stock.models import Amount
from stock.shortage import Holding, Planned, State

LABELS = {str(label): value for value, label in Amount.choices}


@dataclass(frozen=True)
class Row:
    name: str
    amount: str
    count: Decimal | None = None
    unit: str = ""
    place: str = ""


@dataclass(frozen=True)
class Dish:
    pk: int
    name: str
    ingredients: list[dict[str, Any]]


@dataclass(frozen=True)
class Check:
    name: str
    need_unit: str
    need: Decimal | None = None
    amount: str = Amount.COUNT
    count: Decimal | None = None
    unit: str = ""
    place: str | None = None
    keep_days: int | None = None
    meal_ids: Sequence[int] = ()
    pk: int = 1


def row(text: str, place: str = "") -> Row:
    """「두부 2모」「대파 넉넉함」「두부」(양 안 적음)."""
    name, _, said = text.partition(" ")
    if found := re.fullmatch(r"([\d.]+)(.+)", said):
        return Row(name, Amount.COUNT, Decimal(found[1]), found[2], place)
    return Row(name, LABELS[said] if said else Amount.UNKNOWN, place=place)


def count(name: str, number: str, unit: str, **bought: Any) -> dict[str, Any]:
    use = {"type": "count", "name": name, "count": number, "unit": unit, **bought}
    return {"name": name, "use": use}


def state(name: str, *, buy: bool = True, **bought: Any) -> dict[str, Any]:
    use = {"type": "state", "name": name, "left": "little", "buy": buy, **bought}
    return {"name": name, "use": use}


def unused(name: str) -> dict[str, Any]:
    return {"name": name, "use": {"type": "none"}}


def dish(pk: int, *lines: dict[str, Any], name: str = "") -> Dish:
    return Dish(pk, name or f"요리{pk}", list(lines))


def checked(text: str, **kwargs: Any) -> Check:
    """담아 둔 줄. 필요를 채운 양과 산 양이 같은 흔한 꼴."""
    bought = row(text)
    if bought.amount != Amount.COUNT:
        return Check(bought.name, "", amount=Amount.PLENTY, **kwargs)
    values: dict[str, Any] = {"need": bought.count, "count": bought.count, "unit": bought.unit}
    return Check(bought.name, bought.unit, **values | kwargs)


def said(line: shortage.Line) -> str:
    amount = "" if line.count is None else f" {line.count.normalize():f}{line.unit}"
    note = f" ({line.note})" if line.note else ""
    return f"{'✓' if line.checked else ''}{line.name}{amount}{note}"


def lines(
    meals: Sequence[Dish] = (),
    stock: Sequence[Row] = (),
    direct: Sequence[Row] = (),
    checks: Sequence[Check] = (),
) -> list[str]:
    return [said(line) for line in shortage.tally(meals, stock, direct, checks).lines]


TOFU = dish(1, count("두부", "1", "모"))
TWO_TOFU = dish(2, count("두부", "2", "모"))
GREEN = dish(3, state("대파"))


def test_only_the_shortage_over_all_meals_is_a_line() -> None:  # S1
    stew = dish(1, count("두부", "1", "모"), state("대파", buy=False))
    roll = dish(2, count("계란", "3", "개"))
    braise = dish(3, count("두부", "2", "모"))

    stock = [row("두부 2모"), row("대파 넉넉함"), row("계란 10개")]
    found = shortage.tally([stew, roll, braise], stock, [], [])

    assert [said(line) for line in found.lines] == ["두부 1모"]
    assert [meal.name for meal in found.lines[0].meals] == ["요리3"]


@pytest.mark.parametrize(
    ("stock", "direct", "checks", "expected"),
    [
        pytest.param([], [], [], ["두부 2모"], id="재고 없음"),
        pytest.param(["두부 1모"], [], [], ["두부 1모"], id="있는 만큼 뺀다"),
        pytest.param(["두부 1모", "두부 1모"], [], [], [], id="같은 단위의 줄은 합친다"),
        pytest.param(["두부 0모"], [], [], ["두부 2모"], id="0개는 재고가 없는 것"),
        pytest.param(["두부 0팩"], [], [], ["두부 2모"], id="다른 단위의 0개도"),  # S23
        pytest.param(["두부 없음"], [], [], ["두부 2모"], id="없음"),
        pytest.param(["두부 넉넉함"], [], [], [], id="넉넉함은 셀 수 없다"),
        pytest.param(["두부"], [], [], [], id="양 안 적음은 셀 수 없다"),
        pytest.param(["두부 1모", "두부 넉넉함"], [], [], [], id="한 줄이라도 셀 수 없으면"),
        pytest.param(
            ["두부 2팩"], [], [], ["두부 2모 (2팩 있음 · 2모 필요)"], id="다른 단위로만 있음"
        ),
        pytest.param(["두부 조금"], [], [], ["두부 2모 (조금 있음 · 2모 필요)"], id="조금뿐"),
        pytest.param(
            ["두부 2팩", "두부 조금"],
            [],
            [],
            ["두부 2모 (2팩 · 조금 있음 · 2모 필요)"],
            id="다른 단위와 조금",
        ),
        pytest.param(
            ["두부 1모", "두부 2팩"], [], [], ["두부 1모"], id="같은 단위가 있으면 그것만"
        ),
        pytest.param([], ["두부 2모"], [], [], id="직접 넣은 줄이 같거나"),
        pytest.param([], ["두부 3모"], [], [], id="더 많으면 그 줄만"),  # S25
        pytest.param([], ["두부 1모"], [], ["두부 1모"], id="직접 넣은 만큼 뺀다"),
        pytest.param(["두부 1모"], ["두부 1모"], [], [], id="재고와 직접 넣은 줄"),  # S3
        pytest.param([], ["두부"], [], [], id="양 없이 적은 줄로 충분"),
        pytest.param([], ["두부 넉넉함"], [], [], id="상태로 적은 줄로 충분"),
        pytest.param([], ["두부 1팩"], [], ["두부 2모"], id="직접 넣은 줄의 단위가 다름"),
        pytest.param([], [], ["두부 2모"], ["✓두부 2모"], id="체크가 다 채움"),
        pytest.param([], [], ["두부 1모"], ["✓두부 1모", "두부 1모"], id="더 모자람"),
        pytest.param(["두부 2모"], [], ["두부 1모"], ["✓두부 1모"], id="필요가 없어도 남는다"),
        pytest.param([], ["두부 1모"], ["두부 1모"], ["✓두부 1모"], id="직접 넣은 줄과 체크"),
        pytest.param(["두부 넉넉함"], [], ["두부 1모"], ["✓두부 1모"], id="셀 수 없어도 체크는"),
    ],
)
def test_count_lines(
    stock: list[str], direct: list[str], checks: list[str], expected: list[str]
) -> None:
    found = lines(
        [TWO_TOFU],
        [row(text) for text in stock],
        [row(text) for text in direct],
        [checked(text) for text in checks],
    )

    assert found == expected


@pytest.mark.parametrize(
    ("stock", "direct", "checks", "expected"),
    [
        pytest.param([], [], [], ["대파"], id="재고 없음"),
        pytest.param(["대파 조금"], [], [], ["대파 (조금 있음)"], id="조금"),  # S21
        pytest.param(["대파 없음"], [], [], ["대파"], id="없음"),
        pytest.param(["대파 0대"], [], [], ["대파"], id="0개"),
        pytest.param(["대파 0.5대"], [], [], ["대파 (0.5대 있음)"], id="한 개가 안 됨"),
        pytest.param(["대파 1대"], [], [], [], id="한 개 이상"),
        pytest.param(["대파 넉넉함"], [], [], [], id="넉넉함"),
        pytest.param(["대파"], [], [], [], id="양 안 적음"),
        pytest.param(["대파 조금"], ["대파"], [], [], id="직접 넣은 줄"),
        pytest.param([], ["대파 1단"], [], [], id="직접 넣은 개수의 줄"),
        pytest.param([], [], ["대파"], ["✓대파"], id="담은 상태의 줄"),
        pytest.param([], [], ["대파 1대"], ["✓대파 1대"], id="다른 식단 줄이 담겨 있음"),
    ],
)
def test_state_lines(
    stock: list[str], direct: list[str], checks: list[str], expected: list[str]
) -> None:
    found = lines(
        [GREEN],
        [row(text) for text in stock],
        [row(text) for text in direct],
        [checked(text) for text in checks],
    )

    assert found == expected


def test_a_state_line_is_left_out_when_the_name_has_a_count_line() -> None:
    both = [dish(1, state("대파")), dish(2, count("대파", "2", "대"))]

    assert lines(both) == ["대파 2대"]
    assert lines([GREEN, dish(4, state("대파", buy=False))], [row("대파 조금")]) == [
        "대파 (조금 있음)"
    ]
    assert lines([dish(1, state("대파", buy=False))]) == []


def test_units_of_one_name_are_counted_apart() -> None:
    meals = [TOFU, dish(2, count("두부", "1", "팩"))]

    assert lines(meals, [row("두부 1모")]) == ["두부 1팩 (1모 있음 · 1팩 필요)"]
    assert lines(meals) == ["두부 1모", "두부 1팩"]


@pytest.mark.parametrize(
    ("count", "unit", "expected"),
    [
        pytest.param("3", "팩", ["✓두부 3팩"], id="단위를 바꾸면 담을 때의 필요를 채운 것"),
        pytest.param("1", "팩", ["✓두부 1팩"], id="적게 적어도"),
        pytest.param("1", "모", ["✓두부 1모", "두부 1모"], id="같은 단위면 산 만큼"),
    ],
)
def test_what_a_check_covers_after_the_bought_value_changed(
    count: str, unit: str, expected: list[str]
) -> None:
    bought = Check("두부", "모", need=Decimal(2), count=Decimal(count), unit=unit)

    assert lines([TWO_TOFU], checks=[bought]) == expected


def test_a_line_takes_place_and_keep_days_from_the_first_meal_that_has_them() -> None:
    meals = [
        dish(1, count("두부", "1", "모")),
        dish(2, count("두부", "1", "모", place="냉동")),
        dish(3, count("두부", "1", "모", place="냉장", keep_days=5)),
    ]

    (line,) = shortage.tally(meals, [], [], []).lines

    assert (line.count, line.place, line.keep_days) == (Decimal(3), "냉동", 5)


def test_a_checked_line_keeps_the_meals_still_left() -> None:
    check = checked("두부 1모", meal_ids=[2, 1, 9])

    (line,) = shortage.tally([TOFU], [row("두부 1모")], [], [check]).lines
    (gone,) = shortage.tally([], [], [], [check]).lines

    assert [meal.id for meal in line.meals] == [1]
    assert gone.meals == ()


@pytest.mark.parametrize(
    ("place", "check", "expected"),
    [
        pytest.param(None, "두부 1모", "실온", id="정하지 않으면 마지막에 들인 것"),
        pytest.param("", "두부 1모", "", id="안 정함을 고름"),
        pytest.param("냉동", "두부 1모", "냉동", id="고른 곳"),
        pytest.param(None, "두부", "냉장", id="새 줄이 대신할 조금 줄의 곳"),
    ],
)
def test_a_checked_line_follows_the_place_of_the_same_stock(
    place: str | None, check: str, expected: str
) -> None:
    stock = [row("두부 조금", "냉장"), row("두부 1모", "실온"), row("두부 2모")]

    (line,) = shortage.tally([], stock, [], [checked(check, place=place)]).lines

    assert line.place == expected


# ── 요리의 재료 ──────────────────────────────────────────────────────────────


def test_meals_share_the_stock_in_order() -> None:
    stew = dish(1, count("두부", "1", "모"), name="두부찌개")
    braise = dish(2, count("두부", "2", "모"), name="두부조림")

    found = shortage.tally([stew, braise], [row("두부 2모")], [], [])

    (first,), (second,) = found.meals[1], found.meals[2]
    held = (Holding(Amount.COUNT, Decimal(2), "모"),)
    assert (first.state, first.held, first.before) == (State.FINE, held, ())
    assert (second.state, second.short, second.unit) == (State.SHORT, Decimal(1), "모")
    assert second.before == (Planned(1, "두부찌개", Decimal(1)),)
    assert [found.missing(1), found.missing(2)] == [0, 1]


def test_direct_lines_and_checks_do_not_change_the_split() -> None:
    plain = shortage.tally([TWO_TOFU], [], [], [])
    listed = shortage.tally([TWO_TOFU], [], [row("두부 3모")], [checked("두부 2모")])

    assert listed.meals == plain.meals
    assert listed.meals[2][0].short == Decimal(2)


def test_one_meal_using_a_name_twice_is_merged() -> None:
    meal = dish(1, count("두부", "1", "모"), count("두부", "1", "모"), count("두부", "1", "모"))

    found = shortage.tally([meal], [row("두부 2모")], [], [])

    first, second, third = found.meals[1]
    assert [first.state, second.state, third.state] == [State.FINE, State.FINE, State.SHORT]
    assert third.before == (Planned(1, "요리1", Decimal(2)),)


@pytest.mark.parametrize(
    ("line", "stock", "expected", "missing"),
    [
        pytest.param(count("두부", "1", "모"), "두부 넉넉함", State.UNCOUNTABLE, 0),
        pytest.param(count("두부", "1", "모"), "두부", State.UNCOUNTABLE, 0),
        pytest.param(count("두부", "1", "모"), "두부 2팩", State.CHECK, 0),
        pytest.param(count("두부", "1", "모"), "두부 조금", State.CHECK, 0),
        pytest.param(count("두부", "1", "모"), "두부 0모", State.SHORT, 1),
        pytest.param(state("두부"), "두부 조금", State.TO_BUY, 1),
        pytest.param(state("두부"), "두부 2모", State.FINE, 0),
        pytest.param(state("두부", buy=False), "두부 조금", State.FINE, 0),
        pytest.param(unused("두부"), "두부 조금", State.UNUSED, 0),
        pytest.param({"name": "두부"}, "두부 조금", State.UNUSED, 0),
    ],
)
def test_the_state_of_one_ingredient(
    line: dict[str, Any], stock: str, expected: State, missing: int
) -> None:
    found = shortage.tally([dish(1, line)], [row(stock)], [], [])

    (usage,) = found.meals[1]
    assert (usage.state, found.missing(1)) == (expected, missing)


@pytest.mark.parametrize(
    ("stock", "expected"),
    [
        ([], "없음"),
        (["두부 0모", "두부 없음"], "없음"),
        (["두부 1모", "두부 1.5모", "두부 2팩", "두부 조금"], "2.5모 · 2팩 · 조금"),
    ],
)
def test_what_is_held_is_said_by_unit_then_state(stock: list[str], expected: str) -> None:
    found = shortage.tally([TOFU], [row(text) for text in stock], [], [])

    assert shortage.held_text(found.meals[1][0].held) == expected
