"""식단에서 모자란 재료의 셈(명세 규칙 5~10). DB 를 읽지 않는 순수 함수다.

`tally` 하나가 장보기의 식단 줄과, 요리의 재료 줄마다의 상태를 함께 낸다. 직접 넣은 줄과 체크해 둔
식단 줄은 식단 줄에서만 빼고, 요리마다 나누는 셈에는 넣지 않는다."""

from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from enum import StrEnum
from typing import Any, Protocol

from stock.models import Amount
from stock.portion import Held, number_text

# 새 「넉넉함」 줄이 대신하는 줄(상태로 적은 재료를 사서 들일 때).
REPLACED = (Amount.LITTLE, Amount.NONE)


class Shelved(Held, Protocol):
    """보관할 곳까지 보는 재고 줄."""

    @property
    def place(self) -> str: ...


class Dish(Protocol):
    """남음 상태 요리에서 보는 칸."""

    @property
    def pk(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def ingredients(self) -> Sequence[Mapping[str, Any]]: ...  # Any: 저장된 재료 줄


class Checked(Protocol):
    """체크해 둔 식단 줄. `need_unit` 은 처음 필요했던 단위이고 상태의 줄은 빈 글, `need` 는 그
    체크가 채운 필요다. `amount`·`count`·`unit`·`place`·`keep_days` 는 실제로 산 값이다."""

    @property
    def pk(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def need_unit(self) -> str: ...
    @property
    def need(self) -> Decimal | None: ...
    @property
    def amount(self) -> str: ...
    @property
    def count(self) -> Decimal | None: ...
    @property
    def unit(self) -> str: ...
    @property
    def place(self) -> str | None: ...
    @property
    def keep_days(self) -> int | None: ...
    @property
    def meal_ids(self) -> Sequence[int]: ...


class State(StrEnum):
    """요리의 재료 줄 하나."""

    # 「줄이지 않음」.
    UNUSED = "unused"
    FINE = "fine"
    # 개수가 모자란다.
    SHORT = "short"
    # 상태로 적었고 사야 하는데 재고가 넉넉하지 않다.
    TO_BUY = "to_buy"
    # 「개수를 셀 수 없음」.
    UNCOUNTABLE = "uncountable"
    # 「확인」: 다른 단위나 「조금」으로만 있다.
    CHECK = "check"


# 요리의 모자란 재료 수에 세는 것.
MISSING = (State.SHORT, State.TO_BUY)


@dataclass(frozen=True, slots=True)
class Holding:
    """지금 재고의 한 몫: 단위마다의 개수 합이나 상태 하나."""

    amount: str
    count: Decimal | None = None
    unit: str = ""


@dataclass(frozen=True, slots=True)
class Planned:
    """먼저 쓰는 요리와 그 양(「두부찌개에 1모 쓸 예정」)."""

    meal_id: int
    meal: str
    count: Decimal


@dataclass(frozen=True, slots=True)
class Usage:
    state: State
    # 재고 이름. 「줄이지 않음」이면 재료 이름.
    name: str
    held: tuple[Holding, ...]
    # 모자란 개수(`SHORT`).
    short: Decimal | None = None
    unit: str = ""
    # 이 줄보다 먼저 같은 재고를 쓰는 몫. 요리마다 하나로 합친다.
    before: tuple[Planned, ...] = ()


@dataclass(frozen=True, slots=True)
class MealRef:
    id: int
    name: str


@dataclass(frozen=True, slots=True)
class Line:
    """장보기의 식단 줄. (`name`, `need_unit`, `checked`) 가 줄을 가리킨다."""

    name: str
    need_unit: str
    checked: bool
    # 재고에 들어갈 양. 상태의 줄은 「넉넉함」(체크한 뒤 개수로 고칠 수 있다).
    amount: str
    count: Decimal | None
    unit: str
    # 안 산 줄은 모자란 요리, 체크한 줄은 체크할 때의 요리 가운데 남은 것. 비면 화면은 「식단」.
    meals: tuple[MealRef, ...]
    # 「2팩 있음 · 1개 필요」「조금 있음」.
    note: str = ""
    # 살 때의 보관할 곳과 보관 일수.
    place: str = ""
    keep_days: int | None = None
    # 체크한 줄의 번호. 이름을 주소에 싣지 않고 그 줄을 가리킨다.
    id: int | None = None


@dataclass(frozen=True, slots=True)
class Tally:
    lines: tuple[Line, ...]
    # 요리 번호 → 재료 줄 차례대로.
    meals: Mapping[int, tuple[Usage, ...]]

    def missing(self, meal_id: int) -> int:
        """요리의 모자란 재료 수."""
        return sum(usage.state in MISSING for usage in self.meals.get(meal_id, ()))


# ── 재고 보기 ────────────────────────────────────────────────────────────────


def live[H: Held](stock: Iterable[H]) -> list[H]:
    """「없음」과 0개인 줄은 재고가 없는 것으로 본다(규칙 6)."""
    return [
        held
        for held in stock
        if held.amount != Amount.NONE and (held.count is None or held.count > 0)
    ]


def _uncountable(rows: Sequence[Held]) -> bool:
    return any(held.amount in (Amount.PLENTY, Amount.UNKNOWN) for held in rows)


def mismatched(stock: Iterable[Held], unit: str) -> bool:
    """한 이름의 재고가 다른 단위나 「조금」으로만 있는가(규칙 7)."""
    rows = live(stock)
    if not rows or _uncountable(rows):
        return False
    return not any(held.amount == Amount.COUNT and held.unit == unit for held in rows)


def _enough(rows: Sequence[Held]) -> bool:
    """상태로 적은 재료를 사지 않아도 되는 재고(규칙 8)."""
    return _uncountable(rows) or any(held.count is not None and held.count >= 1 for held in rows)


def _sum(rows: Iterable[Held], unit: str) -> Decimal:
    return sum(
        (held.count for held in rows if held.count is not None and held.unit == unit), Decimal(0)
    )


def holdings(rows: Sequence[Held]) -> tuple[Holding, ...]:
    """살아 있는 줄(`live`)의 몫: 단위마다의 개수, 그 뒤 상태."""
    units = dict.fromkeys(held.unit for held in rows if held.count is not None)
    states = dict.fromkeys(held.amount for held in rows if held.count is None)
    return (
        *(Holding(Amount.COUNT, _sum(rows, unit), unit) for unit in units),
        *(Holding(state) for state in states),
    )


def held_text(held: Sequence[Holding]) -> str:
    """「2모 · 조금」. 재고가 없으면 「없음」."""
    words = [
        str(Amount(x.amount).label) if x.count is None else f"{number_text(x.count)}{x.unit}"
        for x in held
    ]
    return " · ".join(words) or str(Amount.NONE.label)


def followed_place(stock: Iterable[Shelved], name: str, *, replacing: bool) -> str:
    """사서 들일 때 따르는 같은 이름의 재고의 보관할 곳(규칙 8·11). `stock` 은 들어온 차례다.

    `replacing` 이면 새 줄이 대신할 「조금」·「없음」 줄의 것을 먼저 본다."""
    rows = [held for held in stock if held.name == name and held.place]
    if replacing:
        rows = [held for held in rows if held.amount in REPLACED] or rows
    return rows[-1].place if rows else ""


# ── 셈 ───────────────────────────────────────────────────────────────────────


@dataclass(slots=True)
class _Need:
    """(재고 이름, 단위) 하나의 필요."""

    total: Decimal = Decimal(0)
    # 이것이 필요한 요리와, 그 가운데 나눔에서 모자란 요리.
    meals: dict[int, MealRef] = field(default_factory=dict)
    short: dict[int, MealRef] = field(default_factory=dict)
    place: str = ""
    keep_days: int | None = None

    def add(self, meal: Dish, use: Mapping[str, Any], count: Decimal) -> MealRef:
        """보관할 곳과 일수는 먼저 해 먹을 요리의 값이다."""
        self.total += count
        self.place = self.place or use.get("place", "")
        if self.keep_days is None:
            self.keep_days = use.get("keep_days")
        return self.meals.setdefault(meal.pk, MealRef(meal.pk, meal.name))


class _Split:
    """요리를 차례대로 지나며 재고를 나눈다."""

    def __init__(self, stock: Sequence[Held]) -> None:
        self.rows: defaultdict[str, list[Held]] = defaultdict(list)
        for held in live(stock):
            self.rows[held.name].append(held)
        # (이름, 단위) → 필요. 상태의 줄은 단위가 빈 글이다.
        self.needs: dict[tuple[str, str], _Need] = {}
        self._pool: dict[tuple[str, str], Decimal] = {}
        self._users: defaultdict[tuple[str, str], dict[int, Planned]] = defaultdict(dict)

    def usage(self, meal: Dish, line: Mapping[str, Any]) -> Usage:
        use = line.get("use")
        if not use or use["type"] == "none":
            return Usage(State.UNUSED, line["name"], holdings(self.rows[line["name"]]))
        name = use["name"]
        rows = self.rows[name]
        held = holdings(rows)
        if use["type"] == "state":
            if not use["buy"]:
                return Usage(State.FINE, name, held)
            self.needs.setdefault((name, ""), _Need()).add(meal, use, Decimal(0))
            return Usage(State.FINE if _enough(rows) else State.TO_BUY, name, held)

        unit, count = use["unit"], Decimal(use["count"])
        key = (name, unit)
        need = self.needs.setdefault(key, _Need())
        ref = need.add(meal, use, count)
        before = tuple(self._users[key].values())
        if _uncountable(rows):
            return Usage(State.UNCOUNTABLE, name, held, unit=unit, before=before)
        if mismatched(rows, unit):
            need.short[meal.pk] = ref
            return Usage(State.CHECK, name, held, unit=unit, before=before)
        left = self._pool.get(key)
        if left is None:
            left = _sum(rows, unit)
        take = min(left, count)
        self._pool[key] = left - take
        if take > 0:
            mine = self._users[key].get(meal.pk)
            total = take if mine is None else mine.count + take
            self._users[key][meal.pk] = Planned(meal.pk, meal.name, total)
        if take == count:
            return Usage(State.FINE, name, held, unit=unit, before=before)
        need.short[meal.pk] = ref
        return Usage(State.SHORT, name, held, count - take, unit, before)


def checked_line(check: Checked, meals: Sequence[Dish], stock: Sequence[Shelved]) -> Line:
    ids = set(check.meal_ids)
    place = check.place
    if place is None:
        replacing = not check.need_unit and check.amount == Amount.PLENTY
        place = followed_place(stock, check.name, replacing=replacing)
    return Line(
        check.name,
        check.need_unit,
        True,
        check.amount,
        check.count,
        check.unit,
        tuple(MealRef(meal.pk, meal.name) for meal in meals if meal.pk in ids),
        place=place,
        keep_days=check.keep_days,
        id=check.pk,
    )


def _covered(check: Checked) -> Decimal:
    """담은 줄이 채운 필요. 같은 단위로 샀으면 산 만큼이고, 산 단위를 바꿨으면 담을 때의 필요다."""
    bought = check.count if check.unit == check.need_unit else check.need
    return bought or Decimal(0)


def _count_line(
    name: str,
    unit: str,
    need: _Need,
    rows: Sequence[Held],
    direct: Sequence[Held],
    check: Checked | None,
) -> Line | None:
    """아직 안 산 개수의 줄. 직접 넣은 줄이 양 없이 적혀 있으면 그 줄로 충분하다."""
    if _uncountable(rows) or any(line.amount != Amount.COUNT for line in direct):
        return None
    miss = need.total - _sum(rows, unit) - _sum(direct, unit) - (_covered(check) if check else 0)
    if miss <= 0:
        return None
    note = ""
    if mismatched(rows, unit):
        note = f"{held_text(holdings(rows))} 있음 · {number_text(need.total)}{unit} 필요"
    meals = tuple(need.short.values())
    return Line(
        name, unit, False, Amount.COUNT, miss, unit, meals, note, need.place, need.keep_days
    )


def tally(
    meals: Sequence[Dish],
    stock: Sequence[Shelved],
    direct: Sequence[Held],
    checks: Sequence[Checked],
) -> Tally:
    """`meals` 는 남음 상태 요리를 재고를 먼저 쓰는 차례로, `stock` 은 들어온 차례로 받는다."""
    split = _Split(stock)
    usages = {
        meal.pk: tuple(split.usage(meal, line) for line in meal.ingredients) for meal in meals
    }
    listed: defaultdict[str, list[Held]] = defaultdict(list)
    for line in direct:
        listed[line.name].append(line)
    held = {(check.name, check.need_unit): check for check in checks}

    lines: list[Line] = []
    for key in dict.fromkeys([*split.needs, *held]):
        name, unit = key
        check = held.get(key)
        if check is not None:
            lines.append(checked_line(check, meals, stock))
        if unit and (need := split.needs.get(key)):
            found = _count_line(name, unit, need, split.rows[name], listed[name], check)
            if found is not None:
                lines.append(found)

    # 상태의 줄은 맨 뒤 — 같은 이름의 다른 식단 줄이 있으면 나오지 않는다.
    for (name, unit), need in split.needs.items():
        rows = split.rows[name]
        if unit or _enough(rows) or listed[name] or any(line.name == name for line in lines):
            continue
        note = f"{held_text(holdings(rows))} 있음" if rows else ""
        meals_of = tuple(need.meals.values())
        lines.append(
            Line(
                name, "", False, Amount.PLENTY, None, "", meals_of, note, need.place, need.keep_days
            )
        )
    return Tally(tuple(lines), usages)
