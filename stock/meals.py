"""식단 요리: 변경의 꼴, 규칙, 읽기.

쓰기는 `stock.services.apply_changes` 가 이 모듈의 `apply` 를 불러 다른 변경과 한 묶음으로 저장한다.
인분 비례와 쓸 재고의 셈은 `stock.portion`. 완료는 여기서 하지 않는다."""

import hashlib
import json
from collections import defaultdict, deque
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require

from stock import portion, shortage
from stock.batches import MEAL, RECIPE, Draft, Values
from stock.kcal import per_serving
from stock.models import Amount, HomeInfo, Meal, Recipe, StockItem
from stock.records import (
    MAX_PEOPLE,
    Ingredient,
    Wrong,
    bounded_number,
    check_content,
    find_row,
    required_text,
    same_version,
    save_changed,
)
from stock.values import (
    MAX_NAME,
    MIN_COUNT,
    count_value,
    keep_days_value,
    place_value,
    unit_value,
)

# 집마다 남음 상태 요리의 수.
MAX_LEFT = 100
# 레시피 내용의 지문을 요리에 남기는 수.
MAX_SEEN = 20
FULL = f"식단에는 요리를 {MAX_LEFT}개까지 넣을 수 있습니다."
DONE = "이미 완료한 요리입니다."
NO_MEAL = "그 요리가 없습니다."
NO_RECIPE = "그 레시피가 없습니다."
MOVED_RECIPE = "고른 사이 레시피가 바뀌었습니다. 다시 확인해 주세요."
CHANGED_RECIPE = (
    "식단에 넣은 뒤 이 레시피가 바뀌었습니다. 바꾸면 지금 레시피의 내용이 이 요리의 내용이 됩니다."
)
NO_DATE = "날짜 없이 끼니만 정할 수 없습니다."
BAD_SLOT = "끼니는 아침, 점심, 저녁 중 하나로 적어 주세요."
DATE_WITH_ANYTIME = "언제든으로 옮길 때는 날짜를 적지 않습니다."
UNFIT = (
    "재고와 단위가 다르거나 「조금」으로만 있습니다. 지금 재고의 단위로 적거나 상태로 적어 주세요."
)
# 상태로 적는 「쓰고 난 상태」.
STATES = (Amount.PLENTY, Amount.LITTLE, Amount.NONE)
SLOT_ORDER = (Meal.Slot.BREAKFAST, Meal.Slot.LUNCH, Meal.Slot.DINNER, Meal.Slot.UNSET)
NOT_USED = {"type": "none"}


# ── 변경의 꼴 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class CountUse:
    """재고 `name` 에서 개수를 줄인다."""

    name: str
    count: Decimal
    unit: str = ""
    # 살 때 쓸 보관할 곳과 보관 일수.
    place: str = ""
    keep_days: int | None = None
    # 화면에서 개수를 따로 고쳤다 — 재료의 양이 바뀌어도 따라가지 않는다. 저장하지 않는다.
    own: bool = False


@dataclass(frozen=True, slots=True)
class StateUse:
    """재고 `name` 을 쓰고 난 상태 `left` 로."""

    name: str
    left: str
    buy: bool = False
    place: str = ""
    keep_days: int | None = None


@dataclass(frozen=True, slots=True)
class NoUse:
    """줄이지 않음."""


type Use = CountUse | StateUse | NoUse


@dataclass(frozen=True, slots=True)
class MealIngredient:
    """재료 줄. 고치기와 가져오기에서는 이름이 같은 앞 줄과 짝짓는다."""

    name: str
    # None 은 짝지은 줄(가져온 레시피나 지금 요리)의 양과 칼로리를 그대로 둔다.
    amount: str | None = None
    kcal: int | None = None
    no_kcal: bool = False
    # None 은 짝지은 줄의 것. 새 줄이면 화면의 저장은 처음 값(규칙 3), AI 는 줄이지 않음.
    use: Use | None = None
    # 화면이 셈에 쓴 바탕: 칸(`amount`·`kcal`·`count`) → [직접 적은 인분, 값]. 인분이 저장하는
    # 인분이거나 비례하지 못하는 양이면 바탕을 버린다. 안 보낸 칸은 서비스가 앞 줄에서 잇는다.
    typed: Mapping[str, Sequence[object]] | None = None


@dataclass(frozen=True, slots=True)
class AddMeal:
    """식단에 넣는다. `recipe_id` 를 보내면 그 레시피를 복사하고, 보낸 칸은 그 위에 덮는다.

    보낸 재료의 양과 쓸 재고는 `servings` 기준이다. 안 보낸 양만 서버가 비례한다."""

    recipe_id: int | None = None
    name: str | None = None
    # 비면 집 인원.
    servings: int | None = None
    ingredients: Sequence[MealIngredient] | None = None
    steps: Sequence[object] | None = None
    # 비면 「언제든」.
    planned_on: date | None = None
    slot: str = ""
    by_ai: bool = False
    # 화면이 고를 때 본 레시피의 지문(`recipe_digest`). 지금과 다르면 넣지 않는다.
    seen: str = ""


@dataclass(frozen=True, slots=True)
class UpdateMeal:
    """보낸 칸만 고친다. 재료와 순서는 목록 전체를 바꾸고, 안 보내면 `servings` 에 비례한다."""

    item_id: str
    version: int
    name: str | None = None
    servings: int | None = None
    ingredients: Sequence[MealIngredient] | None = None
    steps: Sequence[object] | None = None
    planned_on: date | None = None
    slot: str | None = None
    # 「언제든」으로 옮긴다 — 날짜와 끼니를 비운다.
    anytime: bool = False
    by_ai: bool = False
    # 화면이 셈에 쓴 순서의 바탕: 넣는 것에 `typed` 가 붙은 순서 객체들.
    step_bases: Sequence[Mapping[str, object]] | None = None


@dataclass(frozen=True, slots=True)
class RemoveMeal:
    item_id: str
    version: int


@dataclass(frozen=True, slots=True)
class SaveMealRecipe:
    """요리의 이름·인분·재료·순서를 레시피로 저장한다. 완료한 요리도 된다.

    `overwrite` 는 가져온 레시피를 바꾸고, 아니면 새 레시피가 된다. 가져온 뒤 그 레시피가 바뀌었으면
    충돌로 지금 값을 주고, 그 버전을 `confirmed_version` 으로 보내면 바꾼다."""

    item_id: str
    version: int
    overwrite: bool
    name: str | None = None
    confirmed_version: int | None = None


type MealChange = AddMeal | UpdateMeal | RemoveMeal | SaveMealRecipe


# ── 값 다듬기 ────────────────────────────────────────────────────────────────


def _use_value(line: str, use: Use, wrong: dict[str, str]) -> dict[str, Any]:
    """저장할 꼴. 틀린 칸은 `wrong["ingredients"]` 에 재료 이름과 함께 적는다."""
    if isinstance(use, NoUse):
        return dict(NOT_USED)
    said: dict[str, str] = {}
    name = use.name.strip()
    if not name:
        said["name"] = "재고 이름을 적어 주세요."
    elif len(name) > MAX_NAME:
        said["name"] = f"재고 이름은 {MAX_NAME}자까지입니다."
    value: dict[str, Any]
    if isinstance(use, CountUse):
        count = count_value(use.count, MIN_COUNT, said)
        unit = unit_value(use.unit, said)
        text = "" if "count" in said or count is None else portion.number_text(count)
        value = {"type": "count", "name": name, "count": text, "unit": unit}
    else:
        if use.left not in STATES:
            said["left"] = "쓰고 난 상태는 넉넉함, 조금, 없음 중 하나입니다."
        value = {"type": "state", "name": name, "left": use.left, "buy": use.buy}
    if use.place:
        value["place"] = place_value(use.place, said)
    if use.keep_days is not None:
        value["keep_days"] = keep_days_value(use.keep_days, said)
    if said:
        reason = f"「{line}」의 쓸 재고: {' '.join(said.values())}"
        wrong["ingredients"] = " ".join(filter(None, (wrong.get("ingredients"), reason)))
    return value


def _first_use(stock: Sequence[StockItem], name: str, amount: str) -> dict[str, Any]:
    found = portion.first_use(stock, name, amount)
    if found is None:
        return dict(NOT_USED)
    count, unit = found
    return {"type": "count", "name": name, "count": portion.number_text(count), "unit": unit}


def _same_count(left: Mapping[str, Any], right: Mapping[str, Any]) -> bool:
    return left["type"] == right["type"] == "count" and all(
        left[key] == right[key] for key in ("name", "count", "unit")
    )


def _use_of(
    sent: Use | None,
    old: Mapping[str, Any] | None,
    line: Mapping[str, Any],
    stock: Sequence[StockItem],
    *,
    by_ai: bool,
    wrong: dict[str, str],
) -> tuple[dict[str, Any], list[Any] | None]:
    """재료 줄의 쓸 재고와, 그 개수를 직접 적은 인분(지금 인분이면 None)."""
    before = old["use"] if old else None
    typed = old.get("typed", {}).get("count") if old else None
    if sent is None:
        if before is None:
            use = dict(NOT_USED) if by_ai else _first_use(stock, line["name"], line["amount"])
            return use, None
        use, untouched = before, True
    else:
        use = _use_value(line["name"], sent, wrong)
        own = isinstance(sent, CountUse) and sent.own
        # AI 가 적어 보낸 개수는 그대로 둔다.
        untouched = before is not None and _same_count(use, before) and not (by_ai or own)
    if old and untouched and use["type"] == "count" and line["amount"] != old["amount"]:
        followed = portion.followed_count(
            Decimal(use["count"]), use["unit"], old["amount"], line["amount"]
        )
        if followed is not None:
            return {**use, "count": portion.number_text(followed)}, None
    same = before is not None and use["type"] == "count" and _same_count(use, before)
    return use, typed if same else None


def _with_typed(steps: Sequence[object], previous: Sequence[object]) -> list[object]:
    """넣는 것의 이름과 양이 앞과 같은 줄은 직접 적은 인분을 잇는다."""
    held: defaultdict[tuple[str, str], deque[object]] = defaultdict(deque)
    for step in previous:
        if isinstance(step, dict):
            for line in step.get("ingredients", []):
                held[line["name"], line["amount"]].append(line.get("typed"))

    def kept(line: Mapping[str, Any]) -> Mapping[str, Any]:
        queue = held[line["name"], line["amount"]]
        typed = queue.popleft() if queue else None
        return {**line, "typed": typed} if typed else line

    return [
        {**step, "ingredients": [kept(line) for line in step["ingredients"]]}
        if isinstance(step, dict) and "ingredients" in step
        else step
        for step in steps
    ]


def _rebased(
    typed: Mapping[str, object],
    bases: Mapping[str, Sequence[object]],
    current: Mapping[str, Any],
    servings: int,
) -> dict[str, object]:
    """화면이 보낸 바탕을 덮은 `typed`. 지금 값이 셈에서 나오지 않는 바탕은 버린다."""
    out = dict(typed)
    for cell, basis in bases.items():
        if cell not in current or len(basis) != 2:
            continue
        written, value = basis
        if not isinstance(written, int) or not 0 < written <= MAX_PEOPLE:
            continue
        unread = cell == "amount" and portion.scaled_amount(str(value), written, servings) is None
        # 비례하지 못한 양은 저장하면 그 인분의 것이 된다.
        if written == servings or unread:
            out.pop(cell, None)
        elif portion.at(cell, written, str(value), servings) == str(current[cell]):
            out[cell] = [written, int(str(value)) if isinstance(current[cell], int) else str(value)]
    return out


def _cells(line: Mapping[str, Any]) -> dict[str, object]:
    cells = {key: line[key] for key in ("amount", "kcal") if line.get(key) is not None}
    if (use := line.get("use")) and use["type"] == "count":
        cells["count"] = use["count"]
    return cells


def _step_bases(bases: Sequence[object], servings: int) -> list[object]:
    """`bases` 의 바탕 가운데 지금 양이 셈에서 나오는 것만 남긴다."""

    def checked(line: Mapping[str, Any]) -> Mapping[str, Any]:
        typed = _rebased({}, line.get("typed", {}), _cells(line), servings)
        return {**line, "typed": typed}

    return [
        {**step, "ingredients": [checked(line) for line in step["ingredients"]]}
        if isinstance(step, dict) and "ingredients" in step
        else step
        for step in bases
    ]


def _content(
    sent_lines: Sequence[MealIngredient] | None,
    sent_steps: Sequence[object] | None,
    previous_lines: Sequence[Mapping[str, Any]],
    previous_steps: Sequence[object] | None,
    stock: Sequence[StockItem],
    *,
    servings: int,
    step_bases: Sequence[object] | None = None,
    by_ai: bool,
    wrong: dict[str, str],
    told: list[tuple[str, Mapping[str, Any]]],
) -> tuple[list[Any], list[Any]]:
    """저장할 재료 줄과 순서. `previous_*` 는 지금 인분으로 맞춘 앞 내용이다(새로 적는 요리의
    순서는 None). 안 보낸 쪽은 앞 내용 그대로다. `told` 에는 AI 가 새로 적은 개수의 쓸 재고를
    (재료 이름, 쓸 재고)로 담는다."""
    queues: defaultdict[str, deque[Mapping[str, Any]]] = defaultdict(deque)
    for line in previous_lines:
        queues[line["name"]].append(line)
    matched: list[Mapping[str, Any] | None] = []
    resolved: list[Ingredient] | None = None
    if sent_lines is not None:
        resolved = []
        for sent in sent_lines:
            queue = queues[sent.name.strip()]
            old = queue.popleft() if queue else None
            matched.append(old)
            amount, kcal, no_kcal = sent.amount, sent.kcal, sent.no_kcal
            if amount is None:
                amount = old["amount"] if old else ""
                if old and kcal is None and not no_kcal:
                    kcal = old.get("kcal")
                    no_kcal = kcal is None
            resolved.append(Ingredient(sent.name, amount, kcal, no_kcal))

    held_lines = portion.bare_lines(previous_lines)
    held_steps = None if previous_steps is None else portion.bare_steps(previous_steps)
    names = [line["name"] for line in held_lines]
    values = check_content(
        resolved,
        sent_steps,
        by_ai=by_ai,
        held_ingredients=held_lines,
        held_steps=held_steps,
        wrong=wrong,
        # 저장된 내용을 복사하고 새 이름을 보내지 않았으면 새 검사를 하지 않는다.
        compare=sent_steps is not None
        or resolved is None
        or [line.name.strip() for line in resolved] != names,
    )
    bases = previous_steps or []
    if step_bases is not None:
        bases = _step_bases(step_bases, servings)
    steps = _with_typed(values.get("steps", held_steps or []), bases)
    if sent_lines is None:
        return [dict(line) for line in previous_lines], steps

    lines = []
    for stored, sent, old in zip(values["ingredients"], sent_lines, matched, strict=True):
        typed = {
            cell: value
            for cell, value in (old.get("typed", {}) if old else {}).items()
            if cell != "count" and stored.get(cell) == old.get(cell)  # type: ignore[union-attr]
        }
        use, count_typed = _use_of(sent.use, old, stored, stock, by_ai=by_ai, wrong=wrong)
        if count_typed:
            typed["count"] = count_typed
        if sent.typed:
            typed = _rebased(typed, sent.typed, _cells({**stored, "use": use}), servings)
        if by_ai and isinstance(sent.use, CountUse):
            before = old["use"] if old else None
            if not (before and _same_count(use, before)):
                told.append((stored["name"], use))
        lines.append({**stored, "use": use, **({"typed": typed} if typed else {})})
    return lines, steps


def _refuse_unfit(told: Sequence[tuple[str, Mapping[str, Any]]]) -> None:
    """AI 가 적은 개수가 재고의 단위와 맞지 않으면 저장하지 않고 지금 재고 줄을 알려 준다(규칙 7).

    재고에 없거나 「없음」·0개뿐인 재료는 막지 않는다."""
    if not told:
        return
    names = {use["name"] for _, use in told}
    held: defaultdict[str, list[StockItem]] = defaultdict(list)
    for item in StockItem.objects.filter(name__in=names).order_by("pk"):
        held[item.name].append(item)
    unfit = [
        (line, use["name"])
        for line, use in told
        if shortage.mismatched(held[use["name"]], use["unit"])
    ]
    if unfit:
        reason = " ".join(f"「{line}」의 쓸 재고: {UNFIT}" for line, _ in unfit)
        found = dict.fromkeys(name for _, name in unfit)
        rows = shortage.live(item for name in found for item in held[name])
        raise Wrong({"ingredients": reason}, rows, True)


def _when(planned_on: date | None, slot: str, wrong: dict[str, str]) -> None:
    if slot not in Meal.Slot.values:
        wrong["slot"] = BAD_SLOT
    elif slot and planned_on is None:
        wrong["slot"] = NO_DATE


# ── 레시피와의 이음 ──────────────────────────────────────────────────────────


def _recipe(recipe_id: int | None) -> Recipe | None:
    """이 집의 레시피. 지웠거나 다른 집의 번호면 None."""
    if recipe_id is None or not 0 < recipe_id < 2**63:
        return None
    return Recipe.objects.filter(pk=recipe_id).first()


def recipe_digest(recipe: Recipe) -> str:
    """레시피 내용의 지문."""
    content = [recipe.name, recipe.servings, recipe.ingredients, recipe.steps]
    text = json.dumps(content, sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(text.encode()).hexdigest()


def _changed_since(meal: Meal, recipe: Recipe) -> bool:
    """버전이 올랐어도 내용이 이 요리가 본 것과 같으면 바뀐 것이 아니다(되돌린 레시피)."""
    return recipe.version != meal.recipe_version and recipe_digest(recipe) not in meal.recipe_seen


# ── 변경 하나 ────────────────────────────────────────────────────────────────


def from_recipe(
    recipe: Recipe, stock: Sequence[StockItem], servings: int, *, by_ai: bool = False
) -> tuple[list[dict[str, Any]], list[object]]:
    """레시피를 복사한 `servings` 인분의 재료 줄과 순서. 화면의 사람이 넣으면 쓸 재고의 처음 값을
    레시피의 양에서 정한다(규칙 3)."""
    copied = [
        {
            **line,
            "use": dict(NOT_USED) if by_ai else _first_use(stock, line["name"], line["amount"]),
        }
        for line in recipe.ingredients
    ]
    return portion.rescaled(copied, recipe.steps, recipe.servings, servings)


def _stock(by_ai: bool) -> list[StockItem]:
    """쓸 재고의 처음 값을 정할 때 보는 재고. AI 의 저장에는 정하지 않는다."""
    return [] if by_ai else list(StockItem.objects.all())


def _add(draft: Draft, change: AddMeal) -> None:
    source = _recipe(change.recipe_id)
    if change.recipe_id is not None and source is None:
        raise Wrong({"recipe_id": NO_RECIPE})
    if source is not None and change.seen and change.seen != recipe_digest(source):
        raise Wrong({"recipe_id": MOVED_RECIPE}, [source], True, RECIPE)
    if Meal.objects.filter(status=Meal.Status.LEFT).count() >= MAX_LEFT:
        raise Wrong({"meal": FULL})
    wrong: dict[str, str] = {}
    name = change.name
    if name is None:
        name = source.name if source else ""
    name = required_text(name, "name", "이름을", wrong)
    servings = change.servings
    if servings is None:
        servings = HomeInfo.objects.values_list("people", flat=True).get()
    servings = bounded_number(servings, "servings", wrong)
    _when(change.planned_on, change.slot, wrong)

    stock = _stock(change.by_ai)
    sent_lines, sent_steps = change.ingredients, change.steps
    previous_lines: list[dict[str, Any]] = []
    previous_steps: list[object] | None = None
    # 비례한 인분. 틀린 인분이면 레시피의 것이다.
    target = servings
    if source is None:
        sent_lines = () if sent_lines is None else sent_lines
        sent_steps = () if sent_steps is None else sent_steps
    else:
        target = source.servings if "servings" in wrong else servings
        previous_lines, previous_steps = from_recipe(source, stock, target, by_ai=change.by_ai)
    told: list[tuple[str, Mapping[str, Any]]] = []
    lines, steps = _content(
        sent_lines,
        sent_steps,
        previous_lines,
        previous_steps,
        stock,
        servings=target,
        by_ai=change.by_ai,
        wrong=wrong,
        told=told,
    )
    if wrong:
        raise Wrong(wrong)
    _refuse_unfit(told)
    meal = Meal(
        planned_on=change.planned_on,
        slot=change.slot,
        name=name,
        servings=servings,
        ingredients=lines,
        steps=steps,
    )
    if source is not None:
        meal.recipe_id, meal.recipe_version = source.pk, source.version
        meal.recipe_seen = [recipe_digest(source)]
    draft.create(MEAL, meal)


def left_meal(draft: Draft, item_id: str, version: int) -> Meal:
    """고치거나 지울 수 있는 요리. 상태를 먼저 본다 — 완료한 것은 버전도 올라 있다."""
    meal = find_row(draft, MEAL, Meal, item_id, None)
    if meal.status != Meal.Status.LEFT:
        raise Wrong({"status": DONE}, [meal], True, MEAL)
    same_version(draft, MEAL, meal, version)
    return meal


def _update(draft: Draft, change: UpdateMeal) -> None:
    meal = left_meal(draft, change.item_id, change.version)
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.name is not None:
        values["name"] = required_text(change.name, "name", "이름을", wrong)
    servings = meal.servings
    if change.servings is not None:
        servings = bounded_number(change.servings, "servings", wrong)
        values["servings"] = servings
    if change.anytime:
        if change.planned_on is not None:
            wrong["planned_on"] = DATE_WITH_ANYTIME
        planned_on, slot = None, change.slot or ""
    else:
        planned_on = change.planned_on or meal.planned_on
        slot = meal.slot if change.slot is None else change.slot
    _when(planned_on, slot, wrong)
    values |= {"planned_on": planned_on, "slot": slot}

    target = meal.servings if "servings" in wrong else servings
    previous = portion.rescaled(meal.ingredients, meal.steps, meal.servings, target)
    told: list[tuple[str, Mapping[str, Any]]] = []
    values["ingredients"], values["steps"] = _content(
        change.ingredients,
        change.steps,
        *previous,
        _stock(change.by_ai),
        servings=target,
        step_bases=change.step_bases,
        by_ai=change.by_ai,
        wrong=wrong,
        told=told,
    )
    if wrong:
        raise Wrong(wrong)
    _refuse_unfit(told)
    save_changed(draft, MEAL, meal, values)


def _save_recipe(draft: Draft, change: SaveMealRecipe) -> None:
    meal = find_row(draft, MEAL, Meal, change.item_id, change.version)
    wrong: dict[str, str] = {}
    name = meal.name if change.name is None else change.name
    values: Values = {
        "name": required_text(name, "name", "이름을", wrong),
        "servings": meal.servings,
        "ingredients": portion.bare_lines(meal.ingredients),
        "steps": portion.bare_steps(meal.steps),
    }
    if wrong:
        raise Wrong(wrong)
    if not change.overwrite:
        draft.create(RECIPE, Recipe(**values))
        return
    recipe = _recipe(meal.recipe_id)
    if recipe is None:
        raise Wrong({"recipe": NO_RECIPE}, conflict=True)
    if _changed_since(meal, recipe) and change.confirmed_version != recipe.version:
        raise Wrong({"recipe": CHANGED_RECIPE}, [recipe], True, RECIPE)
    save_changed(draft, RECIPE, recipe, values)
    if (seen := recipe_digest(recipe)) not in meal.recipe_seen:
        # 묶음 밖에서 쓴다(`MEAL.loose`) — 버전이 오르지 않고, 되돌려도 남는다.
        Meal.objects.filter(pk=meal.pk).update(recipe_seen=[*meal.recipe_seen, seen][-MAX_SEEN:])


def apply(draft: Draft, change: MealChange) -> None:
    match change:
        case AddMeal():
            _add(draft, change)
        case UpdateMeal():
            _update(draft, change)
        case RemoveMeal():
            draft.delete(MEAL, left_meal(draft, change.item_id, change.version))
        case SaveMealRecipe():
            _save_recipe(draft, change)


# ── 줄의 모양 ────────────────────────────────────────────────────────────────


def meal_data(row_id: str, values: Values) -> dict[str, object]:
    """요리의 모양 — 「바뀐 것」과 MCP 가 같이 쓴다. `typed` 는 싣지 않는다.

    `recipe_id` 는 저장된 번호다. 그 레시피가 남아 있는지는 `source_recipe` 가 본다."""
    lines = values["ingredients"]
    total = per_serving(lines, values["servings"])
    return {
        "id": row_id,
        "version": values["version"],
        "planned_on": values["planned_on"],
        "slot": values["slot"] or str(Meal.Slot.UNSET.label),
        "name": values["name"],
        "servings": values["servings"],
        "ingredients": [
            {**bare, "kcal": bare.get("kcal"), "use": line.get("use", NOT_USED)}
            for bare, line in zip(portion.bare_lines(lines), lines, strict=True)
        ],
        "steps": portion.bare_steps(values["steps"]),
        "recipe_id": values["recipe_id"],
        "status": values["status"],
        "kcal_per_serving": total.kcal,
        "kcal_incomplete": total.incomplete,
    }


# ── 읽기 ─────────────────────────────────────────────────────────────────────


def list_meals(principal: Principal) -> list[Meal]:
    """남음 상태 요리: 지난 것부터 날짜 차례, 날짜 안에서 끼니 차례, 끝에 「언제든」."""
    require(principal, "pantry.read")
    return sorted(
        Meal.objects.filter(status=Meal.Status.LEFT),
        key=lambda meal: (
            meal.planned_on is None,
            meal.planned_on or date.min,
            SLOT_ORDER.index(Meal.Slot(meal.slot)),
            meal.pk,
        ),
    )


def get_meal(principal: Principal, meal_id: int) -> Meal:
    """요리 하나. 완료한 것도 읽는다."""
    require(principal, "pantry.read")
    found = Meal.objects.filter(pk=meal_id).first() if 0 < meal_id < 2**63 else None
    if found is None:
        raise NotFound(NO_MEAL)
    return found


def source_recipe(principal: Principal, meal: Meal) -> Recipe | None:
    """가져온 레시피. 지웠으면 None."""
    require(principal, "pantry.read")
    return _recipe(meal.recipe_id)
