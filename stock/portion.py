"""식단 요리의 셈: 인분 비례, 쓸 재고의 처음 값, 재료의 양을 따라가는 개수. 모두 순수 함수다.

양은 「마지막으로 직접 적은 인분과 값」에서 계산한다. 그 둘이 지금 값과 다른 칸만 줄의
`typed[칸] = [인분, 값]` 에 남긴다 — 처음 인분으로 돌아오면 적은 그대로가 된다. 입력과 답의 표는
`stock/tests/portion_cases.json`."""

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from decimal import Decimal
from fractions import Fraction
from math import floor
from typing import Any, Protocol

from stock.kcal import MAX_KCAL, quantity
from stock.models import Amount
from stock.steps import MAX_INGREDIENT_AMOUNT
from stock.values import MAX_COUNT, MAX_UNIT

DEFAULT_UNIT = "개"
# 재고에 없으면 줄이지 않는 것으로 보는 단위와 이름.
SPOONS = frozenset({"큰술", "작은술", "컵", "꼬집"})
WATER = "물"
_KCAL = re.compile(r"[0-9]{1,9}")
_COUNT = re.compile(r"[0-9]{1,9}(\.[0-9]{1,9})?")

type Line = dict[str, Any]


class Held(Protocol):
    """재고 한 줄에서 보는 칸."""

    @property
    def name(self) -> str: ...
    @property
    def amount(self) -> str: ...
    @property
    def count(self) -> Decimal | None: ...
    @property
    def unit(self) -> str: ...


def _two_places(value: Fraction) -> Decimal:
    """둘째 자리까지. 딱 절반은 올리고, 0 보다 큰 값은 0 이 되지 않는다."""
    hundredths = floor(value * 100 + Fraction(1, 2))
    if value > 0:
        hundredths = max(hundredths, 1)
    return Decimal(hundredths).scaleb(-2)


def number_text(value: Decimal) -> str:
    """「2」「0.5」. 저장하는 개수의 꼴이다."""
    return f"{value.normalize():f}"


def scaled_amount(amount: str, written: int, servings: int) -> str | None:
    """`written` 인분에 적은 양의 `servings` 인분 값. 「숫자 하나 + 단위」로 읽히지 않으면 None."""
    read = quantity(amount)
    if read is None:
        return None
    if written == servings:
        return amount
    value, unit = read
    head = amount.strip().removesuffix(unit)
    number = number_text(_two_places(value * servings / written))
    said = f"{number}{head[len(head.rstrip()) :]}{unit}"
    return said if len(said) <= MAX_INGREDIENT_AMOUNT else None


def scaled_kcal(kcal: int, written: int, servings: int) -> int:
    return min(floor(Fraction(kcal * servings, written) + Fraction(1, 2)), MAX_KCAL)


def scaled_count(count: Decimal, written: int, servings: int) -> Decimal:
    return min(_two_places(Fraction(count) * servings / written), MAX_COUNT)


def at(cell: str, written: int, value: str, servings: int) -> str:
    """`written` 인분에 적은 칸(`amount`·`kcal`·`count`)의 글을 `servings` 인분으로. 셀 수 없는 글은
    그대로다. 화면의 칸이 이 셈이다."""
    if written == servings:
        return value
    if cell == "amount":
        moved = scaled_amount(value, written, servings)
        return value if moved is None else moved
    if cell == "kcal":
        if not _KCAL.fullmatch(value):
            return value
        return str(scaled_kcal(int(value), written, servings))
    if not _COUNT.fullmatch(value):
        return value
    return number_text(scaled_count(Decimal(value), written, servings))


def first_use(stock: Iterable[Held], name: str, amount: str) -> tuple[Decimal, str] | None:
    """쓸 재고의 처음 값(개수, 단위). None 은 「줄이지 않음」(규칙 3).

    「없음」과 0개인 줄은 재고가 없는 것으로 본다."""
    read = quantity(amount)
    if read is None:
        return None
    value, unit = read[0], read[1] or DEFAULT_UNIT
    if not 0 < value <= MAX_COUNT or len(unit) > MAX_UNIT:
        return None
    live = [
        held
        for held in stock
        if held.name == name
        and held.amount != Amount.NONE
        and (held.count is None or held.count > 0)
    ]
    if live:
        if not any(held.amount == Amount.COUNT and held.unit == unit for held in live):
            return None
    elif name == WATER or unit in SPOONS:
        return None
    return _two_places(value), unit


def followed_count(count: Decimal, unit: str, before: str, after: str) -> Decimal | None:
    """재료의 양이 `before` 에서 `after` 가 될 때의 개수(규칙 4). 개수가 옛 양과 같고 단위가 셋 다
    같을 때만이고, 아니면 None."""
    old, new = quantity(before), quantity(after)
    if old is None or new is None:
        return None
    if (old[1] or DEFAULT_UNIT) != unit or (new[1] or DEFAULT_UNIT) != unit:
        return None
    if _two_places(old[0]) != count or not 0 < new[0] <= MAX_COUNT:
        return None
    return _two_places(new[0])


def rescaled_line(line: Mapping[str, Any], before: int, after: int) -> Line:
    """`before` 인분의 재료 줄(순서의 넣는 것도)을 `after` 인분으로. 읽히지 않는 양은 그대로다."""
    out = dict(line)
    typed = dict(out.pop("typed", {}))

    def move(cell: str, current: Any, scale: Callable[[Any, int], Any]) -> Any:
        written, value = typed.pop(cell, (before, current))
        if written == after:
            return value
        moved = scale(value, written)
        if moved is None:
            return current
        typed[cell] = [written, value]
        return moved

    if "amount" in out:
        out["amount"] = move("amount", out["amount"], lambda v, w: scaled_amount(v, w, after))
    if "kcal" in out:
        out["kcal"] = move("kcal", out["kcal"], lambda v, w: scaled_kcal(v, w, after))
    if (use := out.get("use")) and use["type"] == "count":
        count = move(
            "count",
            use["count"],
            lambda v, w: number_text(scaled_count(Decimal(v), w, after)),
        )
        out["use"] = {**use, "count": count}
    if typed:
        out["typed"] = typed
    return out


def rescaled(
    ingredients: Sequence[Mapping[str, Any]], steps: Sequence[object], before: int, after: int
) -> tuple[list[Line], list[object]]:
    """재료 줄과 순서를 `after` 인분으로. 글로 된 순서는 그대로다."""
    lines = [rescaled_line(line, before, after) for line in ingredients]
    moved: list[object] = [
        {**step, "ingredients": [rescaled_line(x, before, after) for x in step["ingredients"]]}
        if isinstance(step, dict) and "ingredients" in step
        else step
        for step in steps
    ]
    return lines, moved


def bare_lines(ingredients: Sequence[Mapping[str, Any]]) -> list[Line]:
    """레시피의 재료 줄 꼴 — 쓸 재고와 `typed` 를 뺀다."""
    return [
        {key: line[key] for key in ("name", "amount", "kcal") if key in line}
        for line in ingredients
    ]


def bare_steps(steps: Sequence[object]) -> list[object]:
    """레시피의 순서 꼴 — 넣는 것의 `typed` 를 뺀다."""
    return [
        {**step, "ingredients": bare_lines(step["ingredients"])}
        if isinstance(step, dict) and "ingredients" in step
        else step
        for step in steps
    ]
