"""식단 요리의 완료(명세 규칙 13–17): 재고 줄이기, 해 먹은 기록, 요리 상태, 남은 음식을 한 묶음에.

저장은 `stock.services.apply_changes` 의 `CompleteMeal` 이고, 남은 음식은 거기서 재고의 새 줄이
된다. 완료 확인은 `confirmation` 으로 읽는다. 줄일 양의 셈은 `stock/cuts.py`."""

import hashlib
import json
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from django.utils.timezone import localdate
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require

from stock import cuts as cutting
from stock.batches import COOK, MEAL, STOCK, Draft
from stock.cuts import Cut, ExtraUsed, Lacked, LineUsed
from stock.meals import get_meal, left_meal
from stock.models import CookLog, Meal, StockItem
from stock.portion import number_text
from stock.records import Wrong, note_value, required_text
from stock.steps import MAX_ITEMS
from stock.values import MAX_UNIT, count_value

NO_MADE = "없는 기록입니다"
STOCK_CHANGED = "그사이 재고가 바뀌어 저장하지 않았습니다. 새 목록을 확인해 주세요."
FUTURE = "오늘까지만 고를 수 있습니다."
NO_LINE = "그 줄의 재료가 없습니다."
LINE_TWICE = "같은 재료를 두 번 적었습니다."
BOTH = "쓴 개수와 남은 상태 중 하나만 적어 주세요."
NEITHER = "쓴 개수나 남은 상태를 적어 주세요."
TOO_MANY_EXTRA = f"목록에 없던 재료는 {MAX_ITEMS}개까지입니다."


@dataclass(frozen=True, slots=True)
class CompleteMeal:
    """요리 완료. 틀린 칸의 이름은 `uses.<줄 차례>`·`extra.<차례>`·`cooked_on`·`leftover`·`note`."""

    item_id: str
    version: int
    # 적어 둔 것과 다르게 줄이는 줄만.
    uses: Sequence[LineUsed] = ()
    extra: Sequence[ExtraUsed] = ()
    # 비면 지난 식단은 그 날짜, 아니면 오늘(한국 날짜).
    cooked_on: date | None = None
    # 남은 인분. 비거나 0 이면 남기지 않는다.
    leftover: Decimal | None = None
    note: str = ""
    # `confirmation` 이 준 표식. 보내면 그 뒤 재료의 재고가 바뀌었을 때 저장하지 않는다.
    seen: str | None = None


@dataclass(frozen=True, slots=True)
class Leftover:
    """재고의 새 줄이 될 남은 음식."""

    name: str
    servings: Decimal
    cooked_on: date


@dataclass(frozen=True, slots=True)
class Confirmation:
    """완료 확인에 보일 것."""

    meal: Meal
    # 재료의 줄 차례대로, 그 뒤에 `extra`.
    cuts: tuple[Cut, ...]
    # `CompleteMeal.seen` 에 그대로 보낸다.
    seen: str
    # 해 먹은 날의 처음 값.
    cooked_on: date
    # `cuts` 를 셈한 재고.
    stock: Sequence[StockItem]

    def with_uses(self, uses: Sequence[LineUsed]) -> Confirmation:
        """같은 때의 요리와 재고에서 고친 값을 넣어 다시 셈한다."""
        return replace(self, cuts=_cuts(self.meal, self.stock, uses, ()))


def _default_day(meal: Meal) -> date:
    today = localdate(now())
    return min(meal.planned_on or today, today)


def _names(meal: Meal) -> set[str]:
    return {cutting.stock_name(line) for line in meal.ingredients}


def _seen(meal: Meal, stock: Sequence[StockItem]) -> str:
    """이 요리의 재료 재고에서 만든 표식. 다른 재고가 바뀌어도 그대로다."""
    names = _names(meal)
    held = sorted(
        (
            item.name,
            item.pk,
            item.amount,
            "" if item.count is None else number_text(item.count),
            item.unit,
        )
        for item in stock
        if item.name in names and cutting.live(item)
    )
    return hashlib.sha256(json.dumps(held, ensure_ascii=False).encode()).hexdigest()


def _used_value[U: (LineUsed, ExtraUsed)](used: U) -> tuple[U, str]:
    """다듬은 값과 틀린 까닭(맞으면 빈 글)."""
    wrong: dict[str, str] = {}
    if used.count is not None and used.left is not None:
        return used, BOTH
    if used.left is not None and used.left not in cutting.STATES:
        return used, "상태가 틀렸습니다."
    if used.count is not None:
        count = count_value(used.count, Decimal(0), wrong)
        used = replace(used, count=count)
    if len(used.unit.strip()) > MAX_UNIT:
        wrong["unit"] = f"단위는 {MAX_UNIT}자까지입니다."
    return used, " ".join(wrong.values())


def _checked(
    meal: Meal, uses: Sequence[LineUsed], extra: Sequence[ExtraUsed], wrong: dict[str, str]
) -> tuple[list[LineUsed], list[ExtraUsed]]:
    """고친 값 가운데 맞는 것. 틀린 것은 `wrong` 에 까닭을 적고 뺀다."""
    lines: list[LineUsed] = []
    given: set[int] = set()
    for used in uses:
        used, reason = _used_value(used)
        if not 0 <= used.line < len(meal.ingredients):
            reason = NO_LINE
        elif used.line in given:
            reason = LINE_TWICE
        given.add(used.line)
        if reason:
            wrong[f"uses.{used.line}"] = reason
        else:
            lines.append(used)
    if len(extra) > MAX_ITEMS:
        wrong["extra"] = TOO_MANY_EXTRA
        return lines, []
    others: list[ExtraUsed] = []
    for index, other in enumerate(extra):
        said: dict[str, str] = {}
        name = required_text(other.name, "name", "이름을", said)
        other, reason = _used_value(replace(other, name=name))
        if other.count is None and other.left is None:
            reason = NEITHER
        if reason := said.get("name", reason):
            wrong[f"extra.{index}"] = reason
        else:
            others.append(other)
    return lines, others


def _cuts(
    meal: Meal,
    stock: Sequence[StockItem],
    uses: Sequence[LineUsed],
    extra: Sequence[ExtraUsed],
) -> tuple[Cut, ...]:
    lines, others = _checked(meal, uses, extra, {})
    return cutting.plan(meal.ingredients, stock, lines, others)


def confirmation(
    principal: Principal,
    meal_id: int,
    uses: Sequence[LineUsed] = (),
    extra: Sequence[ExtraUsed] = (),
) -> Confirmation:
    """지금 재고에서 이 요리를 완료하면 줄어드는 것. 저장하지 않는다.

    틀린 값은 안 보낸 것으로 본다(저장할 때 거절한다). 완료한 요리인지는 `meal.status` 로 본다."""
    meal = get_meal(principal, meal_id)
    stock = list(StockItem.objects.all())
    return Confirmation(
        meal=meal,
        cuts=_cuts(meal, stock, uses, extra),
        seen=_seen(meal, stock),
        cooked_on=_default_day(meal),
        stock=stock,
    )


def apply(draft: Draft, change: CompleteMeal) -> Leftover | None:
    """`writing()` 안에서 부른다. 남은 음식이 있으면 돌려준다."""
    # 이미 완료한 요리는 다른 거절보다 먼저 답한다.
    meal = left_meal(draft, change.item_id, change.version)
    stock = list(StockItem.objects.all())
    if change.seen is not None and change.seen != _seen(meal, stock):
        names = _names(meal)
        now_held = [item for item in stock if item.name in names and cutting.live(item)]
        raise Wrong({"seen": STOCK_CHANGED}, now_held, True, STOCK)

    wrong: dict[str, str] = {}
    lines, others = _checked(meal, change.uses, change.extra, wrong)
    cooked_on = change.cooked_on or _default_day(meal)
    if cooked_on > localdate(now()):
        wrong["cooked_on"] = FUTURE
    leftover = Decimal(0)
    if change.leftover is not None:
        said: dict[str, str] = {}
        leftover = count_value(change.leftover, Decimal(0), said) or Decimal(0)
        if said:
            wrong["leftover"] = said["count"]
        elif leftover > meal.servings:
            wrong["leftover"] = f"{meal.servings}인분 이하로 적어 주세요."
    note = note_value(change.note, wrong)
    if wrong:
        raise Wrong(wrong)

    planned = cutting.plan(meal.ingredients, stock, lines, others)
    rows = {item.pk: item for item in stock}
    for row in (row for cut in planned for row in cut.rows):
        item = rows[row.pk]
        if (item.amount, item.count, item.used) != (row.amount, row.count, True):
            draft.change(STOCK, item, amount=row.amount, count=row.count, used=True)
    cook = CookLog(cooked_on=cooked_on, menu=meal.name, note=note)
    draft.create(COOK, cook)
    draft.change(
        MEAL, meal, status=Meal.Status.DONE, cook_id=cook.pk, lacked=cutting.missed(planned)
    )
    return Leftover(meal.name, leftover, cooked_on) if leftover else None


# ── 읽기 ─────────────────────────────────────────────────────────────────────


def lacked_of(meal: Meal) -> list[Lacked]:
    """완료할 때 모자라거나 줄이지 못한 재료."""
    return [Lacked(**line) for line in meal.lacked]


def made(principal: Principal, cook_id: int) -> tuple[CookLog, Meal]:
    """식단에서 온 기록 하나와 그 요리. 직접 더한 기록·없는 번호·다른 집의 번호는 NotFound."""
    require(principal, "pantry.read")
    cook = meal = None
    if 0 < cook_id < 2**63:
        meal = Meal.objects.filter(status=Meal.Status.DONE, cook_id=cook_id).first()
        cook = CookLog.objects.filter(pk=cook_id).first()
    if cook is None or meal is None:
        raise NotFound(NO_MADE)
    return cook, meal


def meals_of_cooks(principal: Principal, cook_ids: Iterable[int]) -> dict[int, Meal]:
    """기록 번호 → 그 기록을 만든 식단 요리. 식단에서 오지 않은 기록은 없다. 질의 하나."""
    require(principal, "pantry.read")
    found = Meal.objects.filter(status=Meal.Status.DONE, cook_id__in=list(cook_ids))
    return {meal.cook_id: meal for meal in found if meal.cook_id is not None}


def cooks_of_meals(principal: Principal, meals: Iterable[Meal]) -> dict[int, CookLog]:
    """요리 번호 → 그 요리의 해 먹은 기록. 완료하지 않은 요리는 없다. 질의 하나."""
    require(principal, "pantry.read")
    mine = {meal.cook_id: meal.pk for meal in meals if meal.cook_id is not None}
    return {mine[cook.pk]: cook for cook in CookLog.objects.filter(pk__in=mine)}
