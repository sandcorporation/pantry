"""식단 넣기·고치기 폼의 재료 줄: 저장된 줄과 폼의 칸 사이, 인분 비례, 접힌 줄의 말.

칸(`amount`·`kcal`·`count`)마다 바탕 `[직접 적은 인분, 값]` 을 함께 싣는다. 폼의 값은 `shown`
인분의 것이라, 받은 값이 바탕에서 나오지 않으면 사람이 친 값이고 그 값이 새 인분의 양이다. 그래서
스크립트가 이미 비례한 값을 다시 비례하지 않고, 스크립트가 없어도 같은 값이 된다.

접힌 줄의 말과 셈은 `static/app/portion.js` 와 같다(`tests/meal_says_cases.json`)."""

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from fractions import Fraction
from typing import Any

from django.http import QueryDict

from stock import meals, portion, shortage
from stock.kcal import quantity
from stock.models import Amount
from stock.records import MAX_PEOPLE
from stock.steps import MAX_INGREDIENT_AMOUNT
from stock.values import MAX_NAME, MIN_COUNT, count_value, unit_value
from web import ingredient_rows, step_rows

CHECK_AMOUNT = "양을 확인해 주세요"
NAME_MISSING = "재료 이름을 적거나 그 줄을 빼 주세요."
NEW_LINE = "새 재료"
# 칸과 그 칸을 싣는 폼의 이름.
CELLS = {"amount": "ingredient_amount", "kcal": "ingredient_kcal", "count": "use_count"}
# 화면에 놓인 차례. 줄의 첫 틀린 칸을 고른다.
_ORDER = ("name", "amount", "kcal", "count", "unit")

type Basis = list[Any]  # [인분, 값]


@dataclass(slots=True)
class Line:
    """폼의 재료 한 줄. 칸은 적은 글 그대로다."""

    key: str
    name: str = ""
    amount: str = ""
    kcal: str = ""
    # 읽은 때의 [이름, 양의 바탕, 칼로리의 바탕]. 새 줄은 빈 글이다.
    read: str = ""
    basis: dict[str, Basis] = field(default_factory=dict)
    use_type: str = "count"
    use_name: str = ""
    count: str = ""
    unit: str = ""
    left: str = Amount.LITTLE
    buy: bool = False
    place: str = ""
    keep_days: int | None = None
    # 개수를 따로 고쳤다.
    own: bool = False
    # 이 화면에서 더한 줄.
    fresh: bool = False
    # 그리기와 저장에 쓰는 것.
    value: int | None = None
    errors: dict[str, str] = field(default_factory=dict)
    focus: str = ""
    open: bool = False
    says: str = ""
    badge: str = ""
    look: bool = False

    @property
    def title(self) -> str:
        return self.name.strip() or NEW_LINE

    @property
    def state(self) -> str:
        """화면에 칸이 없는 값."""
        held = {
            "basis": self.basis,
            "place": self.place,
            "keep_days": self.keep_days,
            "own": self.own,
            "fresh": self.fresh,
        }
        return json.dumps(held, ensure_ascii=False)

    @property
    def blank(self) -> bool:
        said = (self.name, self.amount, self.kcal, self.count, self.use_name)
        return not any(value.strip() for value in said)


def from_stored(stored: Mapping[str, Any], servings: int, key: str) -> Line:
    """`servings` 인분의 저장된 재료 줄(`typed` 가 직접 적은 인분)."""
    typed = stored.get("typed", {})
    use: Mapping[str, Any] = stored.get("use") or meals.NOT_USED
    kcal = "" if stored.get("kcal") is None else str(stored["kcal"])
    line = Line(key, str(stored["name"]), str(stored["amount"]), kcal, use_type=use["type"])
    if use["type"] != "none":
        line.use_name = use["name"]
        line.place = use.get("place", "")
        line.keep_days = use.get("keep_days")
    if use["type"] == "count":
        line.count, line.unit = use["count"], use["unit"]
    elif use["type"] == "state":
        line.left, line.buy = use["left"], use["buy"]
    cells = {"amount": line.amount, "kcal": line.kcal, "count": line.count}
    line.basis = {
        cell: list(typed.get(cell) or [servings, value]) for cell, value in cells.items() if value
    }
    line.read = json.dumps(
        [line.name, line.basis.get("amount"), line.basis.get("kcal")], ensure_ascii=False
    )
    return line


def new_line(key: str) -> Line:
    return Line(key, fresh=True)


# ── 폼 읽기 ──────────────────────────────────────────────────────────────────


def _basis(sent: object) -> Basis | None:
    match sent:
        case [int(written), str(value) | int(value)] if 0 < written <= MAX_PEOPLE:
            return [written, value]
    return None


def _state(line: Line, sent: str) -> None:
    """화면이 보낸 꼴이 아니면 그 값은 없는 것이다."""
    try:
        held = json.loads(sent)
    except ValueError:
        return
    if not isinstance(held, dict):
        return
    bases = held.get("basis")
    if isinstance(bases, dict):
        line.basis = {
            cell: basis for cell in CELLS if (basis := _basis(bases.get(cell))) is not None
        }
    if isinstance(place := held.get("place"), str):
        line.place = place
    if isinstance(keep_days := held.get("keep_days"), int):
        line.keep_days = keep_days
    line.own = held.get("own") is True
    line.fresh = held.get("fresh") is True


def read(post: QueryDict) -> list[Line]:
    columns = (
        "ingredient_name",
        "ingredient_amount",
        "ingredient_kcal",
        "ingredient_read",
        "ingredient_state",
        "use_type",
        "use_name",
        "use_count",
        "use_unit",
        "use_left",
    )
    lines = []
    bought = set(post.getlist("use_buy"))
    rows = zip(post.getlist("line"), *(post.getlist(name) for name in columns), strict=False)
    for key, name, amount, kcal, read_, state, kind, use_name, count, unit, left in rows:
        line = Line(key, name, amount, kcal, read_)
        line.use_type = kind if kind in ("count", "state", "none") else "none"
        line.use_name, line.count, line.unit = use_name, count, unit
        line.left, line.buy = left, key in bought
        _state(line, state)
        lines.append(line)
    return lines


# ── 인분 ─────────────────────────────────────────────────────────────────────


def moved(
    cell: str, current: str, basis: Sequence[Any] | None, shown: int, servings: int
) -> tuple[str, Basis]:
    """`shown` 인분의 칸에 적힌 `current` 를 `servings` 인분으로. 바탕도 함께 돌려준다."""
    written, value = basis or (shown, current)
    if current != portion.at(cell, written, str(value), shown):
        written, value = servings, current
    return portion.at(cell, written, str(value), servings), [written, value]


def servings_of(sent: str) -> int | None:
    """셈에 쓸 수 있는 인분. 비웠거나 틀린 수를 치는 중이면 None."""
    sent = sent.strip()
    if not (sent.isascii() and sent.isdigit() and len(sent) < 9):
        return None
    return int(sent) if 0 < int(sent) <= MAX_PEOPLE else None


def rescaled(post: QueryDict) -> QueryDict:
    """`shown` 인분의 값을 적은 인분으로 맞춘 폼. 인분이 틀렸으면 그대로다.

    쓰지 않는 방식의 개수도 함께 맞춘다 — 방식을 되돌리면 그 인분의 값이 있어야 한다."""
    post = post.copy()
    servings = servings_of(post.get("servings", ""))
    shown = servings_of(post.get("shown", ""))
    if servings is None or shown is None:
        return post
    lines = read(post)
    for line in lines:
        for cell in CELLS:
            current = str(getattr(line, cell))
            said, line.basis[cell] = moved(cell, current, line.basis.get(cell), shown, servings)
            setattr(line, cell, said)
    for cell, name in CELLS.items():
        post.setlist(name, [getattr(line, cell) for line in lines])
    post.setlist("ingredient_state", [line.state for line in lines])
    for key in post.getlist("step"):
        amounts = post.getlist(f"s-{key}-in_amount")
        sent = post.getlist(f"s-{key}-in_basis")
        said_amounts, bases = [], []
        for at, amount in enumerate(amounts):
            held = step_basis(sent[at]) if at < len(sent) else None
            said, basis = moved("amount", amount, held, shown, servings)
            said_amounts.append(said)
            bases.append(json.dumps(basis, ensure_ascii=False))
        if amounts:
            post.setlist(f"s-{key}-in_amount", said_amounts)
            post.setlist(f"s-{key}-in_basis", bases)
    post["shown"] = str(servings)
    return post


def press(post: QueryDict, lines: list[Line]) -> str | None:
    """스크립트 없이 재료 줄을 더하고 뺀다. 줄 밖에 둘 초점, 누른 것이 없으면 None."""
    if "add_row" in post:
        used = {line.key for line in lines}
        key = next(str(n) for n in range(1, len(used) + 2) if str(n) not in used)
        lines.append(new_line(key))
        lines[-1].open, lines[-1].focus = True, "name"
        return ""
    if "del_row" not in post:
        return None
    at = next((i for i, line in enumerate(lines) if line.key == post["del_row"]), None)
    if at is None:
        return ""
    del lines[at]
    if not lines:
        return "add_row"
    lines[min(at, len(lines) - 1)].focus = "row"
    return ""


# ── 저장할 값 ────────────────────────────────────────────────────────────────


def _decimal(value: Fraction) -> Decimal:
    return Decimal(value.numerator) / value.denominator


def _derived(line: Line) -> tuple[str, str]:
    """개수를 비운 줄의 개수와 단위. 재료의 양에서 읽는다."""
    found = quantity(line.amount)
    if found is None:
        return "", line.unit
    number = portion.number_text(_decimal(found[0]).quantize(MIN_COUNT, ROUND_HALF_UP))
    return number, line.unit.strip() or found[1] or portion.DEFAULT_UNIT


def use_of(line: Line) -> meals.Use | None:
    """저장할 쓸 재고. 틀린 칸은 `line.errors` 에 적는다. None 은 서비스가 정하는 처음 값."""
    name = line.use_name.strip() or line.name.strip()
    if line.use_type == "state":
        return meals.StateUse(name, line.left, line.buy, line.place, line.keep_days)
    if line.use_type != "count":
        return meals.NoUse()
    count, unit = line.count.strip(), line.unit
    if not count:
        if line.fresh and not (line.use_name.strip() or unit.strip()):
            return None
        count, unit = _derived(line)
    said: dict[str, str] = {}
    try:
        number: Decimal | None = Decimal(count) if count else None
    except InvalidOperation:
        number = None
    number = count_value(number, MIN_COUNT, said)
    unit = unit_value(unit, said)
    line.errors |= said
    if said or number is None:
        return meals.NoUse()
    return meals.CountUse(name, number, unit, line.place, line.keep_days, own=line.own)


def _read_kcal(line: Line, servings: int) -> ingredient_rows.Line:
    """칼로리의 규칙(`ingredient_rows`)이 보는 꼴. 읽은 값은 지금 인분의 것이다."""
    held = ""
    try:
        name, amount, kcal = json.loads(line.read)
        said = [name]
        for cell, basis in (("amount", amount), ("kcal", kcal)):
            checked = _basis(basis)
            said.append(
                "" if checked is None else portion.at(cell, checked[0], str(checked[1]), servings)
            )
        held = json.dumps(said, ensure_ascii=False)
    except ValueError, TypeError:
        # 새 줄이거나 화면이 보내지 않은 꼴.
        pass
    return ingredient_rows.Line(line.name, line.amount, line.kcal, held)


def check(lines: Sequence[Line], servings: int) -> list[tuple[Line, meals.Use | None]]:
    """저장할 줄과 그 쓸 재고. 다 빈 줄은 뺀다. 틀린 줄은 펼치고 첫 칸에 초점을 둔다."""
    kept = [line for line in lines if not line.blank]
    for line in kept:
        name = line.name.strip()
        if not name:
            line.errors["name"] = NAME_MISSING
        elif len(name) > MAX_NAME:
            line.errors["name"] = f"재료 이름은 {MAX_NAME}자까지입니다."
        if len(line.amount.strip()) > MAX_INGREDIENT_AMOUNT:
            line.errors["amount"] = f"재료 양은 {MAX_INGREDIENT_AMOUNT}자까지입니다."
        kcal = _read_kcal(line, servings)
        if ingredient_rows.check([kcal]):
            line.errors["kcal"] = kcal.error
        line.value = kcal.value
    used = [(line, use_of(line)) for line in kept]
    focused = False
    for line in kept:
        if line.errors:
            line.open = True
            line.focus = "" if focused else next(name for name in _ORDER if name in line.errors)
            focused = True
    return used


def typed(line: Line) -> dict[str, list[Any]]:
    return {cell: list(basis) for cell, basis in line.basis.items() if str(basis[1])}


# ── 접힌 줄의 말 ─────────────────────────────────────────────────────────────


def unread(amount: str, basis: Sequence[Any] | None, servings: int) -> bool:
    """직접 적은 인분이 아닌데 읽히지 않아 그대로 둔 양."""
    if not amount.strip() or basis is None or basis[0] == servings:
        return False
    return portion.scaled_amount(str(basis[1]), basis[0], servings) is None


def _say(line: Line, shelf: Mapping[str, Sequence[portion.Held]]) -> tuple[list[str], str]:
    name = line.use_name.strip() or line.name.strip()
    rows = shelf.get(name, ())
    held = shortage.held_text(shortage.holdings(rows))
    now = f"지금 {held}" if rows else "재고에 없음"
    amount = line.amount.strip()
    other = f"{name} " if name != line.name.strip() else ""
    if line.use_type == "none":
        rows = shelf.get(line.name.strip(), ())
        if line.name.strip() == portion.WATER:
            return [amount], ""
        if not rows:
            return [amount, "재고에 없음 · 장보기에 안 넣음"], ""
        return [amount, f"재고 {shortage.held_text(shortage.holdings(rows))} · 그대로 둠"], ""
    if line.use_type == "state":
        left = Amount(line.left).label if line.left in meals.STATES else ""
        bought = "사야 함" if line.buy else "" if rows else "장보기에 안 넣음"
        return [amount, f"{other}쓰고 나면 {left}", now, bought], ""
    count, unit = line.count.strip(), line.unit.strip() or portion.DEFAULT_UNIT
    if not count:
        return [amount, now], ""
    said = f"{count}{unit}"
    parts = [amount if said != amount else "", f"{other}{said} 씀"]
    if shortage.mismatched(rows, unit):
        return [*parts, f"{held} 있음 · {said} 필요"], "확인"
    uncountable = any(row.amount in (Amount.PLENTY, Amount.UNKNOWN) for row in rows)
    return [*parts, now, "개수를 셀 수 없음" if uncountable else ""], ""


def shelf_of(stock: Iterable[portion.Held]) -> dict[str, list[portion.Held]]:
    """이름마다의 살아 있는 재고 줄."""
    shelf: dict[str, list[portion.Held]] = {}
    for held in shortage.live(stock):
        shelf.setdefault(held.name, []).append(held)
    return shelf


def describe(
    lines: Sequence[Line], shelf: Mapping[str, Sequence[portion.Held]], servings: int
) -> None:
    for line in lines:
        parts, line.badge = _say(line, shelf)
        line.says = " · ".join(part for part in parts if part)
        line.look = unread(line.amount, line.basis.get("amount"), servings)


# ── 순서의 넣는 것 ───────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Note:
    """순서의 넣는 것 한 줄 아래의 말."""

    look: bool = False
    differs: str = ""


def _total(amounts: Sequence[str], unit: str) -> Fraction | None:
    total = Fraction(0)
    for amount in amounts:
        found = quantity(amount)
        if found is None or found[1] != unit:
            return None
        total += found[0]
    return total


def differs(
    name: str, ingredients: Sequence[tuple[str, str]], used: Sequence[tuple[str, str]]
) -> str:
    """순서의 양(여러 순서에 나눠 적었으면 합)이 재료와 다르면 「재료는 2모」."""
    name = name.strip()
    have = [amount for other, amount in ingredients if name and other.strip() == name]
    if not have or (first := quantity(have[0])) is None:
        return ""
    total = _total(have, first[1])
    sum_used = _total([amount for other, amount in used if other.strip() == name], first[1])
    if total is None or sum_used is None or abs(total - sum_used) <= Fraction(1, 50):
        return ""
    number = portion.number_text(_decimal(total).quantize(Decimal("0.01")))
    return f"재료는 {number}{first[1]}"


def notes(
    lines: Sequence[Line],
    rows: Sequence[step_rows.Row],
    servings: int,
) -> None:
    """순서 줄의 넣는 것마다 아래의 말을 단다."""
    ingredients = [(line.name, line.amount) for line in lines]
    used = [pair for row in rows for pair in row.lines]
    for row in rows:
        row.notes = []
        for at, (name, amount) in enumerate(row.lines):
            basis = step_basis(row.bases[at]) if at < len(row.bases) else None
            look = unread(amount, basis, servings)
            row.notes.append(Note(look, differs(name, ingredients, used)))


def step_basis(sent: str) -> Basis | None:
    try:
        return _basis(json.loads(sent))
    except ValueError:
        return None
