"""식단 요리의 셈(명세 규칙 2~4). 입력과 답은 `portion_cases.json` 에 있다 — 화면의 스크립트를
보는 시험도 같은 표를 읽는다."""

import json
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from stock import portion

CASES: dict[str, list[Any]] = json.loads(
    (Path(__file__).parent / "portion_cases.json").read_text(encoding="utf-8")
)


@dataclass(frozen=True)
class Held:
    name: str
    amount: str
    count: Decimal | None
    unit: str


@pytest.mark.parametrize(("amount", "written", "servings", "expected"), CASES["amount"])
def test_amounts_scale_from_the_written_servings(
    amount: str, written: int, servings: int, expected: str | None
) -> None:
    assert portion.scaled_amount(amount, written, servings) == expected


@pytest.mark.parametrize(("kcal", "written", "servings", "expected"), CASES["kcal"])
def test_kcal_scales(kcal: int, written: int, servings: int, expected: int) -> None:
    assert portion.scaled_kcal(kcal, written, servings) == expected


@pytest.mark.parametrize(("count", "written", "servings", "expected"), CASES["count"])
def test_counts_scale(count: str, written: int, servings: int, expected: str) -> None:
    scaled = portion.scaled_count(Decimal(count), written, servings)
    assert portion.number_text(scaled) == expected


@pytest.mark.parametrize(("cell", "written", "value", "servings", "expected"), CASES["at"])
def test_the_text_of_a_cell_at_a_number_of_servings(
    cell: str, written: int, value: str, servings: int, expected: str
) -> None:
    assert portion.at(cell, written, value, servings) == expected


@pytest.mark.parametrize("case", CASES["first_use"])
def test_the_first_use_of_an_ingredient(case: dict[str, Any]) -> None:
    stock = [
        Held(name, amount, None if count is None else Decimal(count), unit)
        for name, amount, count, unit in case["stock"]
    ]

    found = portion.first_use(stock, case["name"], case["amount"])

    said = None if found is None else [portion.number_text(found[0]), found[1]]
    assert said == case["use"]


@pytest.mark.parametrize(("count", "unit", "before", "after", "expected"), CASES["followed"])
def test_the_count_follows_the_amount_only_while_they_agree(
    count: str, unit: str, before: str, after: str, expected: str | None
) -> None:
    found = portion.followed_count(Decimal(count), unit, before, after)

    assert (None if found is None else portion.number_text(found)) == expected


def test_a_line_returns_to_what_was_written_after_scaling_back() -> None:
    line = {
        "name": "두부",
        "amount": "1모",
        "kcal": 100,
        "use": {"type": "count", "name": "두부", "count": "1", "unit": "모"},
    }

    small = portion.rescaled_line(line, 3, 1)
    assert (small["amount"], small["kcal"], small["use"]["count"]) == ("0.33모", 33, "0.33")

    assert portion.rescaled_line(small, 1, 3) == line


def test_an_unreadable_amount_stays_and_the_rest_of_the_line_scales() -> None:
    line = {"name": "소금", "amount": "약간", "kcal": 5, "use": {"type": "none"}}

    doubled = portion.rescaled_line(line, 2, 4)

    assert (doubled["amount"], doubled["kcal"]) == ("약간", 10)
    assert portion.rescaled_line(doubled, 4, 2) == line


def test_steps_scale_their_ingredient_amounts_and_keep_text_steps() -> None:
    steps: list[object] = [
        "글로 된 순서",
        {"text": "썬다", "ingredients": [{"name": "두부", "amount": "1모"}]},
    ]
    ingredients = [{"name": "두부", "amount": "1모"}]

    _, small = portion.rescaled(ingredients, steps, 3, 1)

    assert small[0] == "글로 된 순서"
    assert small[1]["ingredients"][0]["amount"] == "0.33모"  # type: ignore[index]
    assert portion.rescaled(ingredients, small, 1, 3)[1] == steps
    assert portion.bare_steps(small) == [
        "글로 된 순서",
        {"text": "썬다", "ingredients": [{"name": "두부", "amount": "0.33모"}]},
    ]
