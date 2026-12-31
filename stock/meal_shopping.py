"""식단 때문에 사는 줄: 지금 재고와 식단에서 셈해 읽고, 체크한 것만 저장한다.

셈은 `stock.shortage`. 여기의 쓰기 함수는 `writing()` 의 집 잠금 안에서만 부른다 — 바깥에서 부르는
문은 `stock.services` 다. 체크 표는 묶음의 대상이 아니라 변경 줄이 남지 않고, 되돌려도 풀린 채다."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from decimal import Decimal

from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal

from stock import meals, shortage
from stock.batches import STOCK, Draft
from stock.models import Amount, Meal, MealCheck, ShoppingItem, StockItem
from stock.records import Wrong
from stock.values import MAX_COUNT, MIN_COUNT, count_value, keep_days_value, place_value, unit_value

CHANGED = "그사이 살 것이 바뀌어 담지 않았습니다."
NO_LINE = "그 줄이 없습니다."
BAD_AMOUNT = "산 양이 틀렸습니다."


@dataclass(frozen=True, slots=True)
class Bought:
    """체크한 줄의 실제로 산 값. 상태의 줄만 `amount` 에 「넉넉함」을 쓸 수 있다."""

    amount: str = Amount.COUNT
    count: Decimal | None = None
    unit: str = ""
    place: str = ""
    keep_days: int | None = None


@dataclass(frozen=True, slots=True)
class Purchase:
    """「장보기 끝」에 재고로 들일 식단 줄 하나."""

    name: str
    amount: str
    count: Decimal | None
    unit: str
    place: str
    keep_days: int | None


class Changed(Exception):
    """본 양과 지금 셈한 양이 다르다. `lines` 는 지금의 안 산 줄(없으면 비어 있다)."""

    def __init__(self, lines: Sequence[shortage.Line]) -> None:
        super().__init__(CHANGED)
        self.lines = tuple(lines)


def line_data(line: shortage.Line) -> dict[str, object]:
    """식단 줄의 모양. 상태의 줄은 `count` 가 없다."""
    return {
        "name": line.name,
        "count": None if line.count is None else float(line.count),
        "unit": line.unit,
        "checked": line.checked,
        "meal_ids": [meal.id for meal in line.meals],
    }


# ── 읽기 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class _Now:
    meals: list[Meal]
    stock: list[StockItem]
    tally: shortage.Tally


def _named_stock(names: Collection[str]) -> list[StockItem]:
    """들어온 차례. 다 쓴 줄과 「없음」 줄은 보관할 곳을 따를 때 본다."""
    return list(StockItem.objects.filter(name__in=names).order_by("added_at", "pk"))


def _now(principal: Principal) -> _Now:
    """질의 수는 요리와 줄의 수에 따라 늘지 않는다."""
    left = meals.list_meals(principal)
    checks = list(MealCheck.objects.order_by("pk"))
    names = {check.name for check in checks}
    for meal in left:
        for line in meal.ingredients:
            names |= {line["name"], line.get("use", {}).get("name", line["name"])}
    stock = _named_stock(names)
    direct = list(ShoppingItem.objects.order_by("pk"))
    return _Now(left, stock, shortage.tally(left, stock, direct, checks))


def tally(principal: Principal) -> shortage.Tally:
    """장보기의 식단 줄과 남음 상태 요리마다의 재료 상태."""
    return _now(principal).tally


def left_with_tally(principal: Principal) -> tuple[Sequence[Meal], shortage.Tally]:
    """남음 상태 요리와 그 요리들로 낸 셈. 따로 읽으면 그사이 바뀐 요리와 어긋난다."""
    now = _now(principal)
    return now.meals, now.tally


def meal_with_usages(
    principal: Principal, meal_id: int
) -> tuple[Meal, Sequence[shortage.Usage] | None]:
    """요리 하나와 재료마다의 상태를 같은 읽기에서. 완료한 요리는 상태가 None, 없으면 NotFound."""
    left, found = left_with_tally(principal)
    for meal in left:
        if meal.pk == meal_id:
            return meal, found.meals[meal_id]
    return meals.get_meal(principal, meal_id), None


# ── 쓰기 ─────────────────────────────────────────────────────────────────────


def _row(name: str, need_unit: str) -> MealCheck | None:
    return MealCheck.objects.filter(name=name, need_unit=need_unit).first()


def check(principal: Principal, name: str, need_unit: str, seen: Decimal | None) -> shortage.Line:
    """안 산 줄을 그때의 양으로 담는다. 이미 담은 줄이 있으면 합친다.

    `seen` 은 화면이 보고 있던 양이다. 안 산 줄이 이미 없고 담은 줄이 있으면 두 번 누른 것이라
    그대로 둔다."""
    now = _now(principal)
    new = next(
        (
            line
            for line in now.tally.lines
            if not line.checked and (line.name, line.need_unit) == (name, need_unit)
        ),
        None,
    )
    row = _row(name, need_unit)
    if new is None:
        if row is None:
            raise Changed([])
        return shortage.checked_line(row, now.meals, now.stock)
    if new.count != seen:
        raise Changed([new])
    ids = [meal.id for meal in new.meals]
    if row is None:
        row = MealCheck.objects.create(
            name=name,
            need_unit=need_unit,
            need=new.count,
            amount=new.amount,
            count=None if new.count is None else min(new.count, MAX_COUNT),
            unit=new.unit,
            place=new.place or None,
            keep_days=new.keep_days,
            meal_ids=ids,
        )
    elif new.count is not None:
        row.need = (row.need or 0) + new.count
        # 산 단위를 바꿨으면 산 양은 사람이 적은 대로 둔다.
        if row.count is not None and row.unit == new.unit:
            row.count = min(row.count + new.count, MAX_COUNT)
        row.meal_ids = list(dict.fromkeys([*row.meal_ids, *ids]))
        row.save()
    return shortage.checked_line(row, now.meals, now.stock)


def uncheck(name: str, need_unit: str) -> None:
    """담은 줄 하나를 통째로 푼다. 이미 풀었으면 아무 일도 없다."""
    MealCheck.objects.filter(name=name, need_unit=need_unit).delete()


def edit(principal: Principal, name: str, need_unit: str, bought: Bought) -> shortage.Line:
    """담은 줄의 실제로 산 값을 바꾼다. 채운 필요는 그대로다."""
    row = _row(name, need_unit)
    if row is None:
        raise NotFound(NO_LINE)
    wrong: dict[str, str] = {}
    if bought.amount not in ([Amount.COUNT] if need_unit else [Amount.COUNT, Amount.PLENTY]):
        wrong["amount"] = BAD_AMOUNT
    count, unit = None, ""
    if bought.amount == Amount.COUNT:
        count = count_value(bought.count, MIN_COUNT, wrong)
        unit = unit_value(bought.unit, wrong)
    place = place_value(bought.place, wrong)
    if bought.keep_days is not None:
        keep_days_value(bought.keep_days, wrong)
    if wrong:
        raise Wrong(wrong)
    row.amount, row.count, row.unit = bought.amount, count, unit
    row.place, row.keep_days = place, bought.keep_days
    row.save()
    return shortage.checked_line(row, meals.list_meals(principal), _named_stock({name}))


def take(draft: Draft) -> list[Purchase]:
    """「장보기 끝」: 담은 식단 줄을 지우고 들일 것을 준다.

    상태의 줄을 「넉넉함」으로 들이면 같은 이름의 「조금」·「없음」 줄은 새 줄이 대신한다 — 그
    빼기는 묶음에 남아 되돌리면 돌아온다."""
    checks = list(MealCheck.objects.order_by("pk"))
    if not checks:
        return []
    stock = _named_stock({row.name for row in checks})
    bought = []
    for row in checks:
        replacing = not row.need_unit and row.amount == Amount.PLENTY
        place = row.place
        if place is None:
            place = shortage.followed_place(stock, row.name, replacing=replacing)
        if replacing:
            for old in StockItem.objects.filter(name=row.name, amount__in=shortage.REPLACED):
                draft.delete(STOCK, old)
        bought.append(Purchase(row.name, row.amount, row.count, row.unit, place, row.keep_days))
    MealCheck.objects.filter(pk__in=[row.pk for row in checks]).delete()
    return bought


def drop(names: Collection[str]) -> None:
    """AI 가 산 것과 같은 이름의 담은 식단 줄을 뺀다(규칙 12)."""
    MealCheck.objects.filter(name__in=names).delete()
