"""재고·장보기의 읽기와 모든 쓰기·되돌리기. 웹과 MCP 가 같은 함수를 지난다.

해 먹은 기록·레시피·집 정보의 변경과 읽기는 `stock.records` 에 있다."""

import json
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from django.db.models import QuerySet
from django.utils.timezone import localdate
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.perm.check import require

from stock import access, batches, completion, cuts, meal_shopping, meals, shortage
from stock.batches import MEAL, SHOPPING, STOCK, TARGETS, Draft, Saved, Target, Values
from stock.completion import CompleteMeal as CompleteMeal

# 다른 종류의 변경도 호출하는 쪽은 여기서 가져간다.
from stock.cuts import ExtraUsed as ExtraUsed
from stock.cuts import LineUsed as LineUsed
from stock.meals import AddMeal as AddMeal
from stock.meals import CountUse as CountUse
from stock.meals import MealChange
from stock.meals import MealIngredient as MealIngredient
from stock.meals import NoUse as NoUse
from stock.meals import RemoveMeal as RemoveMeal
from stock.meals import SaveMealRecipe as SaveMealRecipe
from stock.meals import StateUse as StateUse
from stock.meals import UpdateMeal as UpdateMeal
from stock.meals import Use as Use
from stock.models import Amount, Batch, Change, ShoppingItem, StockItem, amount_text
from stock.records import AddCook as AddCook
from stock.records import AddDiner as AddDiner
from stock.records import AddRecipe as AddRecipe
from stock.records import Diner as Diner
from stock.records import Ingredient as Ingredient
from stock.records import RecordChange, find_row, record_data
from stock.records import RemoveCook as RemoveCook
from stock.records import RemoveDiner as RemoveDiner
from stock.records import RemoveRecipe as RemoveRecipe
from stock.records import UpdateCook as UpdateCook
from stock.records import UpdateDiner as UpdateDiner
from stock.records import UpdateHome as UpdateHome
from stock.records import UpdateRecipe as UpdateRecipe
from stock.records import Wrong as _Wrong
from stock.records import apply as apply_record
from stock.values import (
    MAX_COUNT,
    MIN_COUNT,
    count_value,
    keep_days_value,
    place_value,
    unit_value,
)
from stock.values import MAX_NAME as MAX_NAME
from stock.values import MAX_UNIT as MAX_UNIT

MAX_REQUEST_KEY = 100
# MCP 의 더하기가 겹침으로 보는 「최근에 들어온」 날수(한국 날짜).
RECENT_DAYS = 3
UNSET_PLACE = "안 정함"
# 새 상태로 쓰는 줄(`UseStock.left`).
STATES = (Amount.PLENTY, Amount.LITTLE, Amount.NONE)


@dataclass(frozen=True, slots=True)
class AddStock:
    name: str
    place: str = StockItem.Place.UNSET
    amount: str = Amount.UNKNOWN
    count: Decimal | None = None
    unit: str = ""
    expires_on: date | None = None
    expires_estimated: bool = False
    # 비면 오늘(한국 날짜).
    bought_on: date | None = None
    # 「따로 산 것」. 최근에 들어온 같은 이름이 있어도 새 줄로 더한다(MCP 만 견준다).
    separate: bool = False


@dataclass(frozen=True, slots=True)
class UseStock:
    """쓴 것. `count`(개수) 나 `left`(새 상태) 중 하나를 보낸다.

    `item_id` 가 없으면 이름이 같은 줄 가운데 기한 이른 것부터(기한 없는 줄은 맨 뒤) 쓴다."""

    name: str = ""
    item_id: str | None = None
    version: int | None = None
    count: Decimal | None = None
    unit: str = ""
    left: str | None = None


@dataclass(frozen=True, slots=True)
class UpdateStock:
    """보낸 칸만 고친다. `version` 은 고치기 전에 읽은 줄의 값이다.

    `arrived_*` 는 들어온 양을 영수증에 맞춘다. 남은 양은 개수끼리(같은 단위)면 그 차이만큼 바뀌고
    `amount` 를 함께 보낼 수 없다. 그 밖에는 쓴 적이 없으면 들어온 양과 같아지고, 쓴 적이 있으면
    `amount`(남은 양)를 함께 보내야 한다. `arrived_unit` 이 비면 그 줄의 단위다."""

    item_id: str
    version: int
    name: str | None = None
    place: str | None = None
    amount: str | None = None
    count: Decimal | None = None
    unit: str = ""
    expires_on: date | None = None
    expires_estimated: bool = False
    clear_expires: bool = False
    bought_on: date | None = None
    arrived_amount: str | None = None
    arrived_count: Decimal | None = None
    arrived_unit: str = ""


@dataclass(frozen=True, slots=True)
class RemoveStock:
    item_id: str
    version: int


type StockChange = AddStock | UseStock | UpdateStock | RemoveStock


@dataclass(frozen=True, slots=True)
class AddShopping:
    """장보기에 넣는다. 같은 이름의 줄이 있으면 보낸 칸이 그 줄의 새 값이 된다(더하지 않는다).

    None 은 보내지 않은 칸이다. 새 줄에서는 식재료·「양 안 적음」·「안 정함」이 된다."""

    name: str
    food: bool | None = None
    amount: str | None = None
    count: Decimal | None = None
    unit: str = ""
    place: str | None = None
    keep_days: int | None = None
    # 새 줄일 때만 넣는다. 같은 이름이 있으면 그 줄을 바꾸지 않고 거절한다.
    only_new: bool = False


@dataclass(frozen=True, slots=True)
class UpdateShopping:
    """보낸 칸만 고친다. `version` 은 고치기 전에 읽은 줄의 값이다."""

    item_id: str
    version: int
    name: str | None = None
    food: bool | None = None
    amount: str | None = None
    count: Decimal | None = None
    unit: str = ""
    place: str | None = None
    keep_days: int | None = None
    clear_keep_days: bool = False


@dataclass(frozen=True, slots=True)
class RemoveShopping:
    item_id: str
    version: int


type ShoppingChange = AddShopping | UpdateShopping | RemoveShopping
type AnyChange = StockChange | ShoppingChange | RecordChange | MealChange | CompleteMeal


def _amount_data(values: Values, prefix: str = "") -> dict[str, object]:
    count = values[f"{prefix}count"]
    return {
        "kind": values[f"{prefix}amount"],
        "count": None if count is None else float(count),
        "unit": values[f"{prefix}unit"],
    }


def row_data(row_id: str, values: Values) -> dict[str, object]:
    """줄의 모양 — 화면과 MCP 가 같이 쓴다. `version` 을 고치기·빼기에 그대로 보낸다."""

    expires = values["expires_on"]
    return {
        "id": row_id,
        "version": values["version"],
        "name": values["name"],
        "place": values["place"] or UNSET_PLACE,
        "amount": _amount_data(values),
        "arrived": _amount_data(values, "arrived_"),
        "bought_on": values["bought_on"],
        "expires": None
        if expires is None
        else {"date": expires, "estimated": values["expires_estimated"]},
    }


def stock_row(item: StockItem) -> dict[str, object]:
    return row_data(str(item.pk), STOCK.snapshot(item))


def shopping_data(row_id: str, values: Values) -> dict[str, object]:
    """장보기 줄의 모양."""
    return {
        "id": row_id,
        "version": values["version"],
        "name": values["name"],
        "food": values["food"],
        "amount": _amount_data(values),
        "place": values["place"] or UNSET_PLACE,
        "keep_days": values["keep_days"],
        "checked": values["checked"],
    }


def shopping_row(item: ShoppingItem) -> dict[str, object]:
    return shopping_data(str(item.pk), SHOPPING.snapshot(item))


def data_of(target: str, row_id: str, values: Values) -> dict[str, object]:
    """묶음의 변경(`RowChange`) 한쪽의 줄 모양."""
    if target == STOCK.key:
        return row_data(row_id, values)
    if target == SHOPPING.key:
        return shopping_data(row_id, values)
    if target == MEAL.key:
        return meals.meal_data(row_id, values)
    return record_data(TARGETS[target], row_id, values)


# ── 거절 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class Problem:
    """몇 번째(0부터) 변경의 어느 칸이 왜 틀렸는지와, 판단에 쓸 지금 줄들."""

    index: int
    name: str
    field: str
    reason: str
    rows: tuple[dict[str, object], ...] = ()


class _Problems:
    problems: tuple[Problem, ...]


class ChangesRejected(InvalidArgs, _Problems):
    """입력이 틀렸다."""


class ChangesConflict(Conflict, _Problems):
    """지금 재고로는 못 한다(남이 먼저 고침·모자람·단위 다름)."""


def _row_line(row: dict[str, Any]) -> str:
    if "meal_ids" in row:  # 식단 줄
        count = row["count"]
        said = "" if count is None else f" {Decimal(str(count)).normalize():f}{row['unit']}"
        return f"{row['name']}{said}"
    if "amount" not in row:
        # 값은 `.problems` 의 `rows` 에만 싣는다 — 문장에는 「못 먹는 것」이 들지 않는다.
        return f"[id {row['id']}, version {row['version']}] {row.get('name') or row.get('menu')}"
    amount = row["amount"]
    count = None if amount["count"] is None else Decimal(str(amount["count"]))
    if "expires" not in row:  # 장보기 줄
        return (
            f"[id {row['id']}, version {row['version']}] {row['name']} "
            f"{amount_text(amount['kind'], count, amount['unit'])}, {row['place']}"
        )
    due = row["expires"]["date"] if row["expires"] else "없음"
    arrived = row["arrived"]
    brought = None if arrived["count"] is None else Decimal(str(arrived["count"]))
    return (
        f"[id {row['id']}, version {row['version']}] {row['name']} "
        f"{amount_text(amount['kind'], count, amount['unit'])}, {row['place']}, 기한 {due}, "
        f"들어온 양 {amount_text(arrived['kind'], brought, arrived['unit'])}, "
        f"산 날 {row['bought_on']}"
    )


def _rejection(problems: Sequence[Problem], *, conflict: bool) -> InvalidArgs | Conflict:
    sentences = []
    for problem in problems:
        sentence = f"{problem.index + 1}번째({problem.name[:MAX_NAME]}): {problem.reason}"
        if problem.rows:
            sentence += " 지금 값: " + "; ".join(_row_line(row) for row in problem.rows)
        sentences.append(sentence)
    body = [
        {"index": p.index, "field": p.field, "reason": p.reason, "rows": list(p.rows)}
        for p in problems
    ]
    kind = ChangesConflict if conflict else ChangesRejected
    error = kind(
        "아무것도 저장하지 않았습니다. " + " / ".join(sentences),
        fields={f"changes.{p.index}.{p.field}": [p.reason] for p in problems},
        extra={"problems": json.dumps(body, ensure_ascii=False)},
    )
    error.problems = tuple(problems)
    return error


# ── 값 다듬기 ────────────────────────────────────────────────────────────────


def _name(name: str, wrong: dict[str, str]) -> str:
    name = name.strip()
    if not name:
        wrong["name"] = "이름을 적어 주세요."
    elif len(name) > MAX_NAME:
        wrong["name"] = f"이름은 {MAX_NAME}자까지입니다."
    return name


def _amount(
    amount: str, count: Decimal | None, unit: str, minimum: Decimal, wrong: dict[str, str]
) -> tuple[Decimal | None, str]:
    """개수가 아니면 개수와 단위를 비운다."""
    if amount not in Amount.values:
        wrong["amount"] = "양이 틀렸습니다."
    if amount != Amount.COUNT:
        return None, ""
    return count_value(count, minimum, wrong), unit_value(unit, wrong)


# ── 줄 찾기 ──────────────────────────────────────────────────────────────────


def _was_used_up(draft: Draft, item: StockItem) -> bool:
    """이 묶음 전부터 다 쓴 줄. 이 묶음이 다 쓴 줄은 거절할 때 지금 값을 알려 줘야 해 남긴다."""
    stored = draft.stored(STOCK, item)
    return stored is not None and stored["count"] is not None and Decimal(stored["count"]) == 0


def _item(draft: Draft, item_id: str, version: int | None) -> StockItem:
    return find_row(draft, STOCK, StockItem, item_id, version)


def _line(draft: Draft, item_id: str, version: int | None) -> ShoppingItem:
    return find_row(draft, SHOPPING, ShoppingItem, item_id, version)


def _set(draft: Draft, target: Target, row: TenantScoped, values: dict[str, object]) -> None:
    """달라지는 것이 있을 때만 쓴다."""
    if any(getattr(row, name) != value for name, value in values.items()):
        draft.change(target, row, **values)


# ── 변경 하나 ────────────────────────────────────────────────────────────────


def _add(draft: Draft, change: AddStock) -> StockItem:
    wrong: dict[str, str] = {}
    name = _name(change.name, wrong)
    place = place_value(change.place, wrong)
    if change.expires_on is None and change.expires_estimated:
        wrong["expires"] = "날짜를 골라 주세요."
    count, unit = _amount(change.amount, change.count, change.unit, MIN_COUNT, wrong)
    if wrong:
        raise _Wrong(wrong)
    # 새로 들이면 같은 이름의 「없음」 줄을 대신한다.
    for out in StockItem.objects.filter(name=name, amount=Amount.NONE):
        draft.delete(STOCK, out)
    added_at = now()
    item = StockItem(
        name=name,
        place=place,
        amount=change.amount,
        count=count,
        unit=unit,
        arrived_amount=change.amount,
        arrived_count=count,
        arrived_unit=unit,
        bought_on=change.bought_on or localdate(added_at),
        expires_on=change.expires_on,
        expires_estimated=change.expires_estimated,
        added_at=added_at,
    )
    draft.create(STOCK, item)
    return item


def _use(draft: Draft, change: UseStock) -> None:
    if (change.count is None) == (change.left is None):
        raise _Wrong({"count": "쓴 개수와 남은 상태 중 하나를 보내 주세요."})
    if change.item_id is None:
        wrong: dict[str, str] = {}
        name = _name(change.name, wrong)
        if wrong:
            raise _Wrong(wrong)
        rows = StockItem.objects.filter(name=name).exclude(amount=Amount.NONE)
        held = sorted((item for item in rows if not _was_used_up(draft, item)), key=cuts.use_order)
        if not held:
            raise _Wrong({"name": "재고에 없습니다."}, conflict=True)
    else:
        held = [_item(draft, change.item_id, change.version)]
    if change.left is None:
        _use_count(draft, change, held)
    else:
        _use_state(draft, change.left, held)


def _use_count(draft: Draft, change: UseStock, held: list[StockItem]) -> None:
    wrong: dict[str, str] = {}
    wanted = count_value(change.count, MIN_COUNT, wrong)
    if wrong or wanted is None:
        raise _Wrong(wrong)
    counted = [item for item in held if item.count is not None]
    if not counted:
        raise _Wrong({"count": "개수로 적힌 줄이 아닙니다. 남은 상태를 보내 주세요."}, held, True)
    unit = change.unit.strip()
    usable = [item for item in counted if not unit or item.unit == unit]
    if len({item.unit for item in usable}) != 1:
        raise _Wrong({"unit": "단위가 다릅니다."}, held, True)
    left = sum((item.count for item in usable if item.count is not None), Decimal(0))
    if wanted > left:
        shown = amount_text(Amount.COUNT, left, usable[0].unit)
        raise _Wrong({"count": f"남은 양은 {shown}입니다."}, held, True)
    for item in usable:
        assert item.count is not None
        taken = min(item.count, wanted)
        if taken > 0:
            draft.change(STOCK, item, count=item.count - taken, used=True)
        wanted -= taken


def _use_state(draft: Draft, left: str, held: list[StockItem]) -> None:
    if left not in STATES:
        raise _Wrong({"left": "상태가 틀렸습니다."})
    stated = [item for item in held if item.count is None]
    if not stated:
        raise _Wrong({"left": "개수로 적힌 줄입니다. 쓴 개수를 보내 주세요."}, held, True)
    draft.change(STOCK, stated[0], amount=left, used=True)


def _update(draft: Draft, change: UpdateStock) -> None:
    item = _item(draft, change.item_id, change.version)
    wrong: dict[str, str] = {}
    values: dict[str, object] = {}
    if change.name is not None:
        values["name"] = _name(change.name, wrong)
    if change.place is not None:
        values["place"] = place_value(change.place, wrong)
    if change.amount is not None:
        count, unit = _amount(change.amount, change.count, change.unit, Decimal(0), wrong)
        values |= {"amount": change.amount, "count": count, "unit": unit}
        if item.arrived_amount == Amount.UNKNOWN:
            values |= {"arrived_amount": change.amount, "arrived_count": count}
            values["arrived_unit"] = unit
    if change.clear_expires:
        values |= {"expires_on": None, "expires_estimated": False}
    elif change.expires_on is not None:
        values |= {"expires_on": change.expires_on, "expires_estimated": change.expires_estimated}
    if change.bought_on is not None:
        values["bought_on"] = change.bought_on
    if wrong:
        raise _Wrong(wrong)
    if change.arrived_amount is not None:
        _match_arrived(item, change, change.arrived_amount, values)
    _set(draft, STOCK, item, values)


def _was_used(item: StockItem) -> bool:
    """쓴 적이 있는 줄: 「쓰기」가 남긴 표시가 있거나, 남은 양이 들어온 양과 다르다(손으로 고침)."""
    remaining = (item.amount, item.count, item.unit)
    return item.used or remaining != (item.arrived_amount, item.arrived_count, item.arrived_unit)


def _match_arrived(
    item: StockItem, change: UpdateStock, kind: str, values: dict[str, object]
) -> None:
    """들어온 양을 영수증에 맞추고 남은 양을 `values` 에 다시 셈한다. 이미 쓴 만큼은 그대로다."""
    if kind == Amount.NONE:
        raise _Wrong({"arrived": "들어온 양에는 「없음」을 쓸 수 없습니다."})
    wrong: dict[str, str] = {}
    sent_unit = change.arrived_unit.strip() or item.arrived_unit
    count, unit = _amount(kind, change.arrived_count, sent_unit, MIN_COUNT, wrong)
    if wrong:
        raise _Wrong({"arrived": " ".join(wrong.values())})
    if (
        count is not None
        and item.count is not None
        and item.arrived_count is not None
        and unit == item.unit == item.arrived_unit
    ):
        if change.amount is not None:
            reason = "남은 양은 들어온 양의 차이로 셈합니다. 남은 양은 빼고 보내 주세요."
            raise _Wrong({"amount": reason})
        left = item.count + count - item.arrived_count
        values["count"] = min(max(left, Decimal(0)), MAX_COUNT)
    elif change.amount is None:
        if _was_used(item):
            reason = "이미 쓴 줄입니다. 남은 양을 여쭤 함께 보내 주세요."
            raise _Wrong({"amount": reason}, [item], True)
        values |= {"amount": kind, "count": count, "unit": unit}
    values |= {"arrived_amount": kind, "arrived_count": count, "arrived_unit": unit}


def _shopping_values(
    change: AddShopping | UpdateShopping, wrong: dict[str, str]
) -> dict[str, object]:
    """보낸 칸만."""
    values: dict[str, object] = {}
    if change.food is not None:
        values["food"] = change.food
    if change.amount == Amount.NONE:
        wrong["amount"] = "살 양에는 「없음」을 쓸 수 없습니다."
    elif change.amount is not None:
        count, unit = _amount(change.amount, change.count, change.unit, MIN_COUNT, wrong)
        values |= {"amount": change.amount, "count": count, "unit": unit}
    if change.place is not None:
        values["place"] = place_value(change.place, wrong)
    if change.keep_days is not None:
        values["keep_days"] = keep_days_value(change.keep_days, wrong)
    return values


def _stored_as(values: dict[str, object], food: object) -> dict[str, object]:
    """식재료가 아니면 재고에 넣을 칸을 비운다."""
    return values if food else values | {"place": "", "keep_days": None}


def _add_shopping(draft: Draft, change: AddShopping) -> None:
    wrong: dict[str, str] = {}
    name = _name(change.name, wrong)
    values = _shopping_values(change, wrong)
    if wrong:
        raise _Wrong(wrong)
    line = ShoppingItem.objects.filter(name=name).first()
    if line is None:
        values = _stored_as(values, values.get("food", True))
        draft.create(SHOPPING, ShoppingItem(name=name, **values))
    elif change.only_new:
        raise _Wrong({"name": "같은 이름이 이미 있습니다."}, [line], True, SHOPPING)
    else:
        _set(draft, SHOPPING, line, _stored_as(values, values.get("food", line.food)))


def _update_shopping(draft: Draft, change: UpdateShopping) -> None:
    line = _line(draft, change.item_id, change.version)
    wrong: dict[str, str] = {}
    values = _shopping_values(change, wrong)
    if change.clear_keep_days:
        values["keep_days"] = None
    name = None if change.name is None else _name(change.name, wrong)
    if wrong:
        raise _Wrong(wrong)
    if name is not None:
        other = ShoppingItem.objects.filter(name=name).exclude(pk=line.pk).first()
        if other is not None:
            raise _Wrong({"name": "같은 이름이 이미 있습니다."}, [other], True, SHOPPING)
        values["name"] = name
    _set(draft, SHOPPING, line, _stored_as(values, values.get("food", line.food)))


def _complete(draft: Draft, change: CompleteMeal) -> None:
    """남은 음식은 냉장의 새 줄이다(명세 규칙 16). 산 것이 아니라 장보기는 그대로다."""
    if left := completion.apply(draft, change):
        food = AddStock(
            name=left.name,
            place=StockItem.Place.FRIDGE,
            amount=Amount.COUNT,
            count=left.servings,
            unit="인분",
            bought_on=left.cooked_on,
        )
        _add(draft, food)


def _apply(draft: Draft, change: AnyChange) -> None:
    match change:
        case AddStock():
            _add(draft, change)
        case UseStock():
            _use(draft, change)
        case UpdateStock():
            _update(draft, change)
        case RemoveStock():
            draft.delete(STOCK, _item(draft, change.item_id, change.version))
        case AddShopping():
            _add_shopping(draft, change)
        case UpdateShopping():
            _update_shopping(draft, change)
        case RemoveShopping():
            draft.delete(SHOPPING, _line(draft, change.item_id, change.version))
        case AddMeal() | UpdateMeal() | RemoveMeal() | SaveMealRecipe():
            meals.apply(draft, change)
        case CompleteMeal():
            _complete(draft, change)
        case _:
            apply_record(draft, change)


def _label(change: AnyChange) -> str:
    """거절 문장에 적을 이름."""
    if isinstance(change, UpdateHome):
        return "집 정보"
    # 별명은 거절 문장에 싣지 않는다.
    if isinstance(change, AddDiner | UpdateDiner | RemoveDiner):
        return "사람"
    if name := getattr(change, "name", None) or getattr(change, "menu", None):
        return str(name).strip()
    item_id = getattr(change, "item_id", None)
    if isinstance(change, AddMeal):
        return "식단"
    return f"id {item_id}" if item_id else ""


# ── 산 것 (MCP 로 들어온 더하기) ─────────────────────────────────────────────


def _received_recently() -> QuerySet[StockItem]:
    """최근에 들어온 줄. 다 쓴 줄과 「없음」 줄도 든다. 되돌려서 없어진 줄은 행이 없다."""
    since = localdate(now()) - timedelta(days=RECENT_DAYS)
    return StockItem.objects.filter(added_at__date__gte=since).order_by("added_at", "pk")


def _refuse_received(change: AddStock, recent: Sequence[StockItem]) -> None:
    """같은 장보기를 두 번 들이지 않게, 최근에 들어온 같은 이름이 있으면 그 줄들을 알려 준다."""
    name = change.name.strip()
    if rows := [item for item in recent if item.name == name]:
        reason = (
            "최근에 들어온 같은 이름이 있습니다. 같은 것이면 그 줄의 들어온 양을 맞추고, "
            "「따로 산 것」(separate)이면 그렇게 밝혀 다시 보내 주세요."
        )
        raise _Wrong({"separate": reason}, rows, True)


def _take_off_shopping(draft: Draft, changes: Sequence[AnyChange]) -> None:
    """산 것과 같은 이름의 장보기 줄을 같은 묶음에서 뺀다. 이 요청이 적거나 고치는 줄은 둔다."""
    bought = {change.name.strip() for change in changes if isinstance(change, AddStock)}
    asked = {change.name.strip() for change in changes if isinstance(change, AddShopping)}
    edited = {change.item_id for change in changes if isinstance(change, UpdateShopping)}
    for line in ShoppingItem.objects.filter(name__in=bought - asked):
        if str(line.pk) not in edited:
            draft.delete(SHOPPING, line)
    meal_shopping.drop(bought)


# ── 쓰기와 읽기 ──────────────────────────────────────────────────────────────


def _only_diners(change: AnyChange) -> bool:
    if isinstance(change, AddDiner | UpdateDiner | RemoveDiner):
        return True
    if not isinstance(change, UpdateHome) or change.diners is None:
        return False
    others = (f.name for f in fields(change) if f.name not in ("version", "diners"))
    return all(getattr(change, name) is None for name in others)


def _needed(changes: Sequence[AnyChange]) -> str:
    """이 변경 목록에 필요한 권한. 사람별만 바꾸면 `access.DINERS`."""
    if changes and all(map(_only_diners, changes)):
        return access.DINERS
    return access.WRITE


def apply_changes(
    principal: Principal, changes: Sequence[AnyChange], *, request_key: str = ""
) -> Saved:
    """변경 목록을 한 묶음으로 저장한다. 하나라도 틀리면 전부 저장하지 않는다.

    같은 `request_key` 가 다시 오면 저장하지 않고 처음 결과를 준다. 그 묶음을 되돌렸으면
    `batches.RequestUndone` 으로 거절한다.

    MCP 로 들어온 `AddStock` 은 산 것이다: 최근에 들어온 같은 이름이 있으면 거절하고(`separate` 면
    더한다), 저장할 때 장보기의 같은 이름 줄을 뺀다. 웹의 더하기는 사람이 목록을 보고 하므로 둘 다
    하지 않는다."""
    if len(request_key) > MAX_REQUEST_KEY:
        raise InvalidArgs(
            f"요청 키는 {MAX_REQUEST_KEY}자까지입니다.", fields={"request_key": ["too_long"]}
        )
    request_digest = batches.digest(changes) if request_key else ""
    with batches.writing(principal, _needed(changes)) as draft:
        if (first := batches.replay(principal, request_key, request_digest)) is not None:
            return first
        problems: list[Problem] = []
        conflict = False
        by_ai = principal.via == "mcp"
        # 이 묶음이 손대기 전의 줄에서 찾는다 — 변경의 차례에 따라 답이 달라지지 않는다.
        names = {
            change.name.strip()
            for change in changes
            if by_ai and isinstance(change, AddStock) and not change.separate
        }
        recent = list(_received_recently().filter(name__in=names)) if names else []
        for index, change in enumerate(changes):
            try:
                if isinstance(change, AddStock) and not change.separate:
                    _refuse_received(change, recent)
                _apply(draft, change)
            except _Wrong as wrong:
                # 거절하면 다 되돌아가므로 앞 변경이 고치기 전의 값을 알려 준다.
                rows = tuple(
                    data_of(wrong.target.key, str(row.pk), stored)
                    for row in wrong.rows
                    if (stored := draft.stored(wrong.target, row)) is not None
                )
                conflict = conflict or wrong.conflict
                for name, reason in wrong.fields.items():
                    problems.append(Problem(index, _label(change), name, reason, rows))
        if problems:
            raise _rejection(problems, conflict=conflict)
        if by_ai:
            _take_off_shopping(draft, changes)
        return draft.commit(request_key=request_key, request_digest=request_digest)


def _batch(batch_id: int) -> Batch | None:
    """이 집의 묶음. 다른 집의 번호는 없는 번호와 같다."""
    return Batch.objects.filter(pk=batch_id).first() if 0 < batch_id < 2**63 else None


def _undo_needs(batch: Batch) -> str:
    return batches.undo_scope(list(Change.objects.filter(batch=batch)))


def may_undo(principal: Principal, batch_id: int) -> bool:
    """이 사람에게 「되돌리기」 를 내놓을 묶음인가: 권한이 있고 모르는 대상이 없다. 뒤에 고쳐 막힌
    것은 `history` 가 본다."""
    require(principal, "pantry.read")
    batch = _batch(batch_id)
    if batch is None:
        return False
    changes = list(Change.objects.filter(batch=batch))
    return all(map(batches.known, changes)) and has_scope(
        principal.scopes, batches.undo_scope(changes)
    )


def undo(principal: Principal, batch_id: int) -> Saved:
    """묶음 하나를 되돌린다. 되돌리기도 묶음이라 다시 되돌릴 수 있다."""
    batch = _batch(batch_id)
    if batch is None:
        raise NotFound("그 묶음이 없습니다.")
    # 묶음의 변경은 저장한 뒤 바뀌지 않는다 — 필요한 권한은 잠그기 전에 정해도 같다.
    with batches.writing(principal, _undo_needs(batch)) as draft:
        batches.revert(draft, batch)
        return draft.commit(undoes=batch)


# ── 장보기 ───────────────────────────────────────────────────────────────────


def list_shopping(principal: Principal) -> list[ShoppingItem]:
    """적은 차례."""
    require(principal, "pantry.read")
    return list(ShoppingItem.objects.order_by("pk"))


def stands(principal: Principal, batch_id: int) -> bool:
    """이 집의 묶음이고 아직 되돌려지지 않았는가."""
    require(principal, "pantry.read")
    batch = Batch.objects.filter(pk=batch_id).first()
    return batch is not None and batches.undone_by(batch) is None


def check_shopping(principal: Principal, item_id: str, checked: bool) -> dict[str, object]:
    """체크하거나 해제한다. 뒤집지 않고 받은 값을 남긴다. 묶음이 아니고 버전도 그대로다."""
    with batches.writing(principal, access.WRITE) as draft:
        try:
            line = _line(draft, item_id, None)
        except _Wrong:
            raise NotFound("그 줄이 없습니다.") from None
        line.checked = checked
        line.save(update_fields=["checked"])
        return shopping_row(line)


@dataclass(frozen=True, slots=True)
class Finished:
    """「장보기 끝」의 답. 체크한 줄이 없으면 `batch` 가 None 이고 나머지는 비어 있다."""

    batch: int | None
    # 재고에 들어간 줄(`stock_row` 모양).
    stocked: tuple[dict[str, object], ...]
    # 식재료가 아니라 목록에서만 빠진 줄(`shopping_row` 모양).
    dropped: tuple[dict[str, object], ...]
    # `stocked` 가운데 식단 줄에서 들어간 줄의 id.
    planned: tuple[str, ...] = ()


def _bought(line: ShoppingItem | meal_shopping.Purchase, today: date) -> AddStock:
    """산 줄을 재고에 들이는 꼴. 보관 일수가 있으면 기한을 어림한다."""
    days = line.keep_days
    return AddStock(
        name=line.name,
        place=line.place,
        amount=line.amount,
        count=line.count,
        unit=line.unit,
        expires_on=None if days is None else today + timedelta(days=days),
        expires_estimated=days is not None,
        bought_on=today,
    )


def finish_shopping(principal: Principal) -> Finished:
    """체크한 줄(식단 줄 포함)을 한 묶음으로 옮긴다. 식재료는 재고에 들이고, 모두 목록에서 뺀다."""
    with batches.writing(principal, access.WRITE) as draft:
        lines = ShoppingItem.objects.select_for_update().filter(checked=True).order_by("pk")
        today = localdate(now())
        stocked = [_add(draft, _bought(line, today)) for line in meal_shopping.take(draft)]
        planned = tuple(str(item.pk) for item in stocked)
        dropped: list[dict[str, object]] = []
        for line in lines:
            if line.food:
                stocked.append(_add(draft, _bought(line, today)))
            else:
                dropped.append(shopping_row(line))
            draft.delete(SHOPPING, line)
        saved = draft.commit()
    rows = tuple(stock_row(item) for item in stocked)
    return Finished(saved.batch, rows, tuple(dropped), planned)


# ── 식단 줄 ──────────────────────────────────────────────────────────────────
# 셈과 읽기는 `stock.meal_shopping`. 체크·풀기·산 값 고치기는 `check_shopping` 처럼 묶음이 아니다.


def check_meal_line(
    principal: Principal, name: str, need_unit: str, seen: Decimal | None
) -> shortage.Line:
    """식단 줄을 담는다. `seen` 은 화면이 보고 있던 양(상태의 줄은 None)이고, 지금 셈과 다르면
    저장하지 않고 지금 줄을 `ChangesConflict` 로 알려 준다."""
    with batches.writing(principal, access.WRITE):
        try:
            return meal_shopping.check(principal, name, need_unit, seen)
        except meal_shopping.Changed as changed:
            rows = tuple(map(meal_shopping.line_data, changed.lines))
            problem = Problem(0, name, "count", meal_shopping.CHANGED, rows)
            raise _rejection([problem], conflict=True) from None


def uncheck_meal_line(principal: Principal, name: str, need_unit: str) -> None:
    with batches.writing(principal, access.WRITE):
        meal_shopping.uncheck(name, need_unit)


def edit_meal_check(
    principal: Principal, name: str, need_unit: str, bought: meal_shopping.Bought
) -> shortage.Line:
    """담은 식단 줄의 실제로 산 양·단위·보관할 곳·보관 일수를 바꾼다."""
    with batches.writing(principal, access.WRITE):
        try:
            return meal_shopping.edit(principal, name, need_unit, bought)
        except _Wrong as wrong:
            problems = [Problem(0, name, key, reason) for key, reason in wrong.fields.items()]
            raise _rejection(problems, conflict=False) from None


# ── 재고 ─────────────────────────────────────────────────────────────────────
def get_stock(principal: Principal, item_id: int) -> StockItem:
    """이 집의 줄 하나(다 쓴 줄 포함). 다른 집의 번호는 없는 번호와 같다."""
    require(principal, "pantry.read")
    item = StockItem.objects.filter(pk=item_id).first() if 0 < item_id < 2**63 else None
    if item is None:
        raise NotFound("그 줄이 없습니다.")
    return item


def list_recent_stock(principal: Principal) -> list[StockItem]:
    """최근에 들어온 줄(다 쓴 줄 포함, 들어온 차례). 이름이 조금 다른 겹침은 AI 가 이것을 보고
    맞춘다."""
    require(principal, "pantry.read")
    return list(_received_recently())


def list_stock(principal: Principal) -> list[StockItem]:
    """다 쓴 줄(개수 0)은 뺀다. 「없음」은 뒤로, 그 앞은 기한 이른 순(기한 없는 줄은 뒤), 이름순."""
    require(principal, "pantry.read")
    return sorted(
        StockItem.objects.exclude(count=0),
        key=lambda item: (
            item.amount == Amount.NONE,
            item.expires_on is None,
            item.expires_on or date.max,
            item.name,
            item.pk,
        ),
    )
