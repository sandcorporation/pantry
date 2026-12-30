"""해 먹은 기록·레시피·집 정보: 변경의 꼴, 규칙, 읽기.

쓰기는 `stock.services.apply_changes` 가 이 모듈의 `apply` 를 불러 다른 변경과 한 묶음으로 저장한다.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from typing import Any

from django.utils.timezone import localdate
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require

from stock import steps as recipe_steps
from stock.batches import COOK, HOME, MEAL, RECIPE, STOCK, Draft, Target, Values
from stock.kcal import KCAL_RANGE, MAX_KCAL, MIN_KCAL, per_serving
from stock.models import CookLog, HomeInfo, Meal, Recipe
from stock.steps import MAX_INGREDIENT_AMOUNT, MAX_ITEMS, MAX_NAME

MAX_NOTE = 200
MAX_PEOPLE = 99
HOW_TO_SEND_KCAL = (
    "재료마다 kcal 에 적은 양 전체의 열량을 어림해 "
    f"{MIN_KCAL} 이상 {MAX_KCAL} 이하 정수로 보내 주세요. 어림할 수 없으면 null 을 보내 주세요."
)
# 옛 도구 설명을 든 AI 가 보낸 `kcal_per_serving`.
OLD_KCAL = (
    "kcal_per_serving 은 이제 받지 않습니다. 빼고, 재료(ingredients)를 보내 주세요. "
    f"{HOW_TO_SEND_KCAL} 1인분 값은 서버가 계산합니다. {recipe_steps.OLD_SCHEMA}"
)
HOME_LISTS = ("cannot_eat", "dislikes", "tools")
MOVED = "다른 사람이 먼저 고쳤습니다."
# 한 사람의 「못 먹는 것」과 「먹어도 되는 것」에 같은 글이 있을 때. 뒤의 것은 `can_eat` 을 안 보내
# 저장된 값과 겹칠 때다.
CLASHES = "못 먹는 것에도 같은 글이 있습니다. 한 칸에서만 남겨 주세요."
CLASHES_WITH_STORED = (
    "저장해 둔 먹어도 되는 것에 같은 글이 있습니다. 여기서 빼거나 먹어도 되는 것에서 지워 주세요."
)


@dataclass
class Wrong(Exception):
    """변경 하나가 틀렸다. 묶음 전체를 거절하려고 모은다."""

    fields: dict[str, str]
    rows: Sequence[TenantScoped] = ()
    conflict: bool = False
    # `rows` 의 대상 종류.
    target: Target = STOCK


def find_row[M: TenantScoped](
    draft: Draft, target: Target, model: type[M], row_id: str, version: int | None
) -> M:
    """이 집의 줄. `version` 을 보냈으면 그 값일 때만."""
    digits = len(row_id) <= 19 and row_id.isascii() and row_id.isdigit()
    number = int(row_id) if digits else 0
    row = model.objects.filter(pk=number).first() if 0 < number < 2**63 else None
    if row is None:
        raise Wrong({"id": "그 줄이 없습니다."})
    same_version(draft, target, row, version)
    return row


def same_version(draft: Draft, target: Target, row: TenantScoped, version: int | None) -> None:
    stored = draft.stored(target, row)
    if version is not None and stored is not None and version != stored["version"]:
        raise Wrong({"version": "다른 사람이 먼저 고쳤습니다."}, [row], True, target)


# ── 변경의 꼴 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class AddCook:
    """해 먹은 기록. 쓴 재료는 같은 변경 목록에 `UseStock` 으로 함께 보낸다."""

    menu: str
    note: str = ""
    # 비면 오늘(한국 날짜).
    cooked_on: date | None = None


@dataclass(frozen=True, slots=True)
class UpdateCook:
    item_id: str
    version: int
    menu: str | None = None
    note: str | None = None
    cooked_on: date | None = None


@dataclass(frozen=True, slots=True)
class RemoveCook:
    item_id: str
    version: int


@dataclass(frozen=True, slots=True)
class Ingredient:
    name: str
    # 「300g」「1/4포기」 같은 글. 비어 있을 수 있다.
    amount: str = ""
    # 적은 양 전체의 열량.
    kcal: int | None = None
    # 값 없음(null)을 보냈다. 둘 다 기본값이면 보내지 않은 것이다.
    no_kcal: bool = False


@dataclass(frozen=True, slots=True)
class AddRecipe:
    name: str
    servings: int
    ingredients: Sequence[Ingredient] = ()
    # 줄마다 글이거나 `stock.steps.FIELDS` 칸의 객체.
    steps: Sequence[object] = ()
    # AI 의 저장. 조리법의 필수 칸과 재료 대조를 보고, 재료의 칼로리를 빠뜨리면 거절한다.
    by_ai: bool = False
    # 옛 도구 설명의 `kcal_per_serving` 을 보냈다. 거절한다.
    old_kcal_sent: bool = False


@dataclass(frozen=True, slots=True)
class UpdateRecipe:
    """보낸 칸만 고친다. 재료와 순서는 목록 전체를 바꾼다."""

    item_id: str
    version: int
    name: str | None = None
    servings: int | None = None
    ingredients: Sequence[Ingredient] | None = None
    steps: Sequence[object] | None = None
    by_ai: bool = False
    old_kcal_sent: bool = False


@dataclass(frozen=True, slots=True)
class RemoveRecipe:
    item_id: str
    version: int


@dataclass(frozen=True, slots=True)
class Diner:
    """먹는 사람 하나의 못 먹는 것·먹어도 되는 것·싫어하는 것. 로그인한 구성원과 잇지 않는다."""

    nickname: str
    cannot_eat: Sequence[str] = ()
    dislikes: Sequence[str] = ()
    # None 은 보내지 않은 것이다(빈 목록과 다르다) — 저장된 값을 두고, 견주지도 않는다.
    can_eat: Sequence[str] | None = None


@dataclass(frozen=True, slots=True)
class UpdateHome:
    """집 정보의 보낸 칸만 고친다. 목록은 전체를 바꾼다."""

    version: int
    name: str | None = None
    people: int | None = None
    cannot_eat: Sequence[str] | None = None
    dislikes: Sequence[str] | None = None
    tools: Sequence[str] | None = None
    diners: Sequence[Diner] | None = None


@dataclass(frozen=True, slots=True)
class AddDiner:
    """사람 한 명을 더한다. 사람 셋의 변경은 집 정보의 판을 견주지 않는다.

    `again` 은 뺀 줄 알고 다시 더하는 사람의 별명이다. 그 별명이 도로 있으면 충돌이다."""

    diner: Diner
    again: str = ""


@dataclass(frozen=True, slots=True)
class UpdateDiner:
    """한 사람을 고친다. `read` 는 고치기 전에 읽은 그 사람이고, 별명으로 찾는다."""

    read: Diner
    diner: Diner


@dataclass(frozen=True, slots=True)
class RemoveDiner:
    read: Diner


type DinerChange = AddDiner | UpdateDiner | RemoveDiner
type RecordChange = (
    AddCook
    | UpdateCook
    | RemoveCook
    | AddRecipe
    | UpdateRecipe
    | RemoveRecipe
    | UpdateHome
    | DinerChange
)


# ── 값 다듬기 ────────────────────────────────────────────────────────────────


def required_text(
    value: str, key: str, label: str, wrong: dict[str, str], limit: int = MAX_NAME
) -> str:
    value = value.strip()
    if not value:
        wrong[key] = f"{label} 적어 주세요."
    elif len(value) > limit:
        wrong[key] = f"{limit}자까지입니다."
    return value


def note_value(note: str, wrong: dict[str, str]) -> str:
    note = note.strip()
    if len(note) > MAX_NOTE:
        wrong["note"] = f"한 줄 평은 {MAX_NOTE}자까지입니다."
    return note


def bounded_number(value: int, key: str, wrong: dict[str, str]) -> int:
    if value < 1:
        wrong[key] = "1 이상 적어 주세요."
    elif value > MAX_PEOPLE:
        wrong[key] = f"{MAX_PEOPLE} 이하로 적어 주세요."
    return value


def _lines(lines: Sequence[str], key: str, limit: int, wrong: dict[str, str]) -> list[str]:
    """빈 줄은 뺀다. 거절 까닭에 적힌 값을 싣지 않는다(「못 먹는 것」)."""
    kept = [line.strip() for line in lines if line.strip()]
    if len(kept) > MAX_ITEMS:
        wrong[key] = f"{MAX_ITEMS}개까지입니다."
    elif any(len(line) > limit for line in kept):
        wrong[key] = f"한 줄은 {limit}자까지입니다."
    return kept


def read_diner(held: Mapping[str, Any]) -> dict[str, Any]:
    """저장해 둔 사람을 읽는 꼴. `can_eat` 은 비면 적지 않으므로 없으면 빈 목록이다."""
    return {**held, "can_eat": held.get("can_eat", [])}


def _diner(
    diner: Diner, held: Mapping[str, object] | None = None
) -> tuple[dict[str, object], dict[str, str]]:
    """저장할 꼴과 틀린 칸. 거절 까닭에 별명과 목록의 값을 싣지 않는다.

    `held` 는 지금 저장된 그 사람이다. `can_eat` 을 안 보냈으면 그 값을 둔다."""
    wrong: dict[str, str] = {}
    nickname = diner.nickname.strip()
    if not nickname:
        wrong["nickname"] = "별명을 적어 주세요."
    elif len(nickname) > MAX_NAME:
        wrong["nickname"] = f"별명은 {MAX_NAME}자까지입니다."
    can_eat = diner.can_eat
    if can_eat is None:
        can_eat = read_diner(held)["can_eat"] if held else []
    lists = {
        key: list(dict.fromkeys(_lines(sent, key, MAX_NAME, wrong)))
        for key, sent in (
            ("cannot_eat", diner.cannot_eat),
            ("can_eat", can_eat),
            ("dislikes", diner.dislikes),
        )
    }
    if set(lists["cannot_eat"]) & set(lists["can_eat"]):
        # 까닭은 보낸 칸에 붙인다.
        if diner.can_eat is None:
            wrong.setdefault("cannot_eat", CLASHES_WITH_STORED)
        else:
            wrong.setdefault("can_eat", CLASHES)
    # 비면 적지 않는다 — 칸이 없던 때의 행과 같아, 바꾼 것 없는 저장이 묶음을 만들지 않는다.
    if not lists["can_eat"]:
        del lists["can_eat"]
    return {"nickname": nickname, **lists}, wrong


def _diners(
    diners: Sequence[Diner], stored: Sequence[Mapping[str, object]], wrong: dict[str, str]
) -> list[dict[str, object]]:
    """목록 전체. 거절 까닭은 몇 번째 사람의 어느 칸인지를 말한다.

    `stored` 는 지금 저장된 목록이다. 안 보낸 `can_eat` 은 같은 별명의 값을 둔다."""
    if len(diners) > MAX_ITEMS:
        wrong["diners"] = f"사람은 {MAX_ITEMS}명까지입니다."
        return []
    labels = {
        "cannot_eat": "못 먹는 것: ",
        "can_eat": "먹어도 되는 것: ",
        "dislikes": "싫어하는 것: ",
    }
    held = {one["nickname"]: one for one in stored}
    kept: list[dict[str, object]] = []
    seen: dict[object, int] = {}
    for index, diner in enumerate(diners):
        who, field = f"{index + 1}번째 사람", f"diners.{index}"
        values, said = _diner(diner, held.get(diner.nickname.strip()))
        for key, reason in said.items():
            wrong[f"{field}.{key}"] = f"{who}의 {labels.get(key, '')}{reason}"
        if "nickname" not in said and (first := seen.setdefault(values["nickname"], index)) < index:
            wrong[f"{field}.nickname"] = f"{who}의 별명이 {first + 1}번째 사람과 겹칩니다."
        kept.append(values)
    return kept


def _same_text(value: object) -> object:
    """폼을 거치며 바뀌는 줄바꿈 꼴은 같은 값으로 본다."""
    if isinstance(value, str):
        return value.replace("\r\n", "\n").replace("\r", "\n").strip()
    if isinstance(value, list):
        return [_same_text(item) for item in value]
    return value


def same_diner(held: Mapping[str, object], diner: Diner) -> bool:
    """`diner` 를 저장하면 `held` 와 같아지는가. 안 보낸 `can_eat` 은 견주지 않는다."""
    values, _ = _diner(diner, held)
    was, then = read_diner(held), read_diner(values)
    return all(_same_text(was[key]) == _same_text(then[key]) for key in was)


def _read_position(diners: Sequence[Mapping[str, object]], read: Diner) -> int:
    """읽은 그 사람이 지금도 그대로일 때의 차례. 고쳤거나 뺐으면 충돌이다."""
    nickname = _same_text(read.nickname)
    for index, held in enumerate(diners):
        if _same_text(held["nickname"]) == nickname and same_diner(held, read):
            return index
    raise Wrong({"diner": MOVED}, conflict=True)


def _changed_diners(
    diners: list[dict[str, object]], change: DinerChange
) -> list[dict[str, object]]:
    """지금 목록에서 그 사람만 바꾼 목록."""
    if isinstance(change, RemoveDiner):
        index = _read_position(diners, change.read)
        # 「먹어도 되는 것」을 보지 못한 채 빼지 않는다 — 있으면 견주게 한다.
        if change.read.can_eat is None and diners[index].get("can_eat"):
            raise Wrong({"diner": MOVED}, conflict=True)
        return diners[:index] + diners[index + 1 :]
    values, wrong = _diner(change.diner)
    if wrong:
        raise Wrong(wrong)
    if isinstance(change, AddDiner):
        if change.again and any(held["nickname"] == change.again for held in diners):
            raise Wrong({"diner": MOVED}, conflict=True)
        index = len(diners)
        if index >= MAX_ITEMS:
            raise Wrong({"diners": f"사람은 {MAX_ITEMS}명까지입니다."})
    else:
        index = _read_position(diners, change.read)
        # 안 보낸 칸을 채운 값으로 다시 본다.
        values, wrong = _diner(change.diner, diners[index])
        if wrong:
            raise Wrong(wrong)
    others = diners[:index] + diners[index + 1 :]
    if any(other["nickname"] == values["nickname"] for other in others):
        raise Wrong({"nickname": "이미 있는 별명입니다."})
    return [*diners[:index], values, *diners[index + 1 :]]


def _ingredients(
    ingredients: Sequence[Ingredient], wrong: dict[str, str]
) -> list[dict[str, str | int]]:
    """저장할 꼴. `kcal` 은 비면 적지 않는다 — 칸이 없던 때의 행과 같아, 바꾼 것 없는 저장이
    묶음을 만들지 않는다."""
    kept: list[dict[str, str | int]] = []
    beyond: list[str] = []
    for i in ingredients:
        line: dict[str, str | int] = {"name": i.name.strip(), "amount": i.amount.strip()}
        if i.kcal is not None:
            line["kcal"] = i.kcal
            if not MIN_KCAL <= i.kcal <= MAX_KCAL:
                beyond.append(i.name.strip())
        kept.append(line)
    if len(kept) > MAX_ITEMS:
        wrong["ingredients"] = f"재료는 {MAX_ITEMS}개까지입니다."
    elif not all(line["name"] for line in kept):
        wrong["ingredients"] = "재료 이름을 적거나 그 줄을 빼 주세요."
    elif any(len(str(line["name"])) > MAX_NAME for line in kept):
        wrong["ingredients"] = f"재료 이름은 {MAX_NAME}자까지입니다."
    elif any(len(str(line["amount"])) > MAX_INGREDIENT_AMOUNT for line in kept):
        wrong["ingredients"] = f"재료 양은 {MAX_INGREDIENT_AMOUNT}자까지입니다."
    elif beyond:
        wrong["ingredients"] = f"칼로리가 범위를 벗어난 재료: {_names(beyond)}. {KCAL_RANGE}"
    return kept


def _names(names: Sequence[str]) -> str:
    return ", ".join(f"「{name}」" for name in names)


def _also(wrong: dict[str, str], key: str, reason: str) -> None:
    wrong[key] = f"{wrong[key]} {reason}" if key in wrong else reason


# ── 변경 하나 ────────────────────────────────────────────────────────────────


def save_changed(draft: Draft, target: Target, row: TenantScoped, values: Values) -> None:
    """값이 달라질 때만 고친다 — 같은 값이면 버전도 오르지 않는다."""
    if any(getattr(row, name) != value for name, value in values.items()):
        draft.change(target, row, **values)


def _cook_values(change: AddCook | UpdateCook) -> Values:
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.menu is not None:
        values["menu"] = required_text(change.menu, "menu", "메뉴를", wrong)
    if change.note is not None:
        values["note"] = note_value(change.note, wrong)
    if change.cooked_on is not None:
        values["cooked_on"] = change.cooked_on
    if wrong:
        raise Wrong(wrong)
    return values


def check_content(
    ingredients: Sequence[Ingredient] | None,
    steps: Sequence[object] | None,
    *,
    by_ai: bool,
    held_ingredients: Sequence[Mapping[str, Any]],
    held_steps: Sequence[object] | None,
    wrong: dict[str, str],
    compare: bool = True,
) -> Values:
    """레시피와 식단 요리의 재료·순서 검사. 보낸 쪽만 저장할 꼴로 돌려준다(None 은 안 보낸 것).

    `held_steps` 가 None 이면 새로 만드는 것이다. `compare` 가 아니면 재료와 순서의 이름을 견주지
    않는다(저장된 내용을 복사하고 새 이름을 보내지 않았을 때)."""
    values: Values = {}
    if ingredients is not None:
        values["ingredients"] = _ingredients(ingredients, wrong)
        if by_ai and (
            missing := [i.name.strip() for i in ingredients if i.kcal is None and not i.no_kcal]
        ):
            reason = f"kcal 이 빠진 재료: {_names(missing)}. {HOW_TO_SEND_KCAL}"
            _also(wrong, "ingredients", f"{reason} {recipe_steps.OLD_SCHEMA}")
    faults: list[recipe_steps.Fault] = []
    # 사람이 저장된 순서를 그대로 다시 보내면 지금 검사에 걸리는 옛 값도 그대로 둔다.
    unchanged = not by_ai and held_steps is not None and steps == held_steps
    if steps is not None and not unchanged:
        checked = recipe_steps.check(steps, by_ai=by_ai)
        values["steps"] = checked.steps
        faults += checked.faults
    if by_ai and compare and (steps is not None or ingredients is not None):
        # 보내지 않은 쪽은 저장된 값과 견준다.
        lines = values.get("ingredients", held_ingredients)
        sent = steps if steps is not None else held_steps or []
        faults += recipe_steps.mismatch(
            [line["name"] for line in lines], sent, steps_sent=steps is not None
        )
    for key, reason in recipe_steps.reasons(faults).items():
        _also(wrong, key, reason)
    return values


def _recipe_values(change: AddRecipe | UpdateRecipe, held: Recipe | None = None) -> Values:
    """`held` 는 고치는 레시피의 지금 값이다(집을 잠근 뒤 읽은 것)."""
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.name is not None:
        values["name"] = required_text(change.name, "name", "이름을", wrong)
    if change.servings is not None:
        values["servings"] = bounded_number(change.servings, "servings", wrong)
    if change.old_kcal_sent:
        wrong["kcal_per_serving"] = OLD_KCAL
    values |= check_content(
        change.ingredients,
        change.steps,
        by_ai=change.by_ai,
        held_ingredients=held.ingredients if held else [],
        held_steps=held.steps if held else None,
        wrong=wrong,
    )
    if wrong:
        raise Wrong(wrong)
    return values


def _home_values(change: UpdateHome, stored: Sequence[Mapping[str, object]]) -> Values:
    """`stored` 는 잠근 뒤 읽은 사람 목록이다."""
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.name is not None:
        values["name"] = required_text(change.name, "name", "집 이름을", wrong)
    if change.people is not None:
        values["people"] = bounded_number(change.people, "people", wrong)
    for key in HOME_LISTS:
        if (sent := getattr(change, key)) is not None:
            values[key] = list(dict.fromkeys(_lines(sent, key, MAX_NAME, wrong)))
    if change.diners is not None:
        values["diners"] = _diners(change.diners, stored, wrong)
    if wrong:
        raise Wrong(wrong)
    return values


def _locked_home() -> HomeInfo:
    """지금 집의 정보 행을 잠가 읽는다. 사람 목록은 이 최신 값에서 고친다."""
    return HomeInfo.objects.select_for_update(of=("self",)).select_related("tenant").get()


def apply(draft: Draft, change: RecordChange) -> None:
    match change:
        case AddCook():
            values = _cook_values(change)
            values.setdefault("cooked_on", localdate(now()))
            draft.create(COOK, CookLog(**values))
        case UpdateCook():
            cook = find_row(draft, COOK, CookLog, change.item_id, change.version)
            save_changed(draft, COOK, cook, _cook_values(change))
        case RemoveCook():
            cook = find_row(draft, COOK, CookLog, change.item_id, change.version)
            # 식단에서 온 기록은 그 요리도 함께 지운다(명세 규칙 17).
            for meal in Meal.objects.filter(cook_id=cook.pk):
                draft.delete(MEAL, meal)
            draft.delete(COOK, cook)
        case AddRecipe():
            draft.create(RECIPE, Recipe(**_recipe_values(change)))
        case UpdateRecipe():
            recipe = find_row(draft, RECIPE, Recipe, change.item_id, change.version)
            save_changed(draft, RECIPE, recipe, _recipe_values(change, recipe))
        case RemoveRecipe():
            draft.delete(RECIPE, find_row(draft, RECIPE, Recipe, change.item_id, change.version))
        case UpdateHome():
            info = _locked_home()
            same_version(draft, HOME, info, change.version)
            save_changed(draft, HOME, info, _home_values(change, info.diners))
        case AddDiner() | UpdateDiner() | RemoveDiner():
            info = _locked_home()
            save_changed(draft, HOME, info, {"diners": _changed_diners(info.diners, change)})


# ── 줄의 모양 ────────────────────────────────────────────────────────────────


def record_data(target: Target, row_id: str, values: Values) -> dict[str, object]:
    """줄의 모양 — 화면과 MCP 가 같이 쓴다. `version` 을 고치기·빼기에 그대로 보낸다."""
    data = {
        "id": row_id,
        "version": values["version"],
        **{name: values[name] for name in target.fields if name in values},
    }
    if target.key == RECIPE.key:
        # 칸이 비었거나 생기기 전의 재료에는 `kcal` 이 없다.
        data["ingredients"] = [{**line, "kcal": line.get("kcal")} for line in values["ingredients"]]
        total = per_serving(values["ingredients"], values["servings"])
        data["kcal_per_serving"], data["kcal_incomplete"] = total.kcal, total.incomplete
    if "diners" in data:
        data["diners"] = [read_diner(diner) for diner in data["diners"]]
    return data


def row_of(target: Target, row: TenantScoped) -> dict[str, object]:
    return record_data(target, str(row.pk), target.snapshot(row))


# ── 읽기 ─────────────────────────────────────────────────────────────────────


def home_info(principal: Principal) -> HomeInfo:
    """지금 집의 정보. 이름은 `.name`."""
    require(principal, "pantry.read")
    return HomeInfo.objects.select_related("tenant").get()


def list_cooked(principal: Principal, *, since: date | None = None) -> list[CookLog]:
    """최근 것부터. `since` 를 주면 그 날짜부터."""
    require(principal, "pantry.read")
    rows = CookLog.objects.order_by("-cooked_on", "-pk")
    return list(rows if since is None else rows.filter(cooked_on__gte=since))


def list_recipes(principal: Principal) -> list[Recipe]:
    require(principal, "pantry.read")
    return list(Recipe.objects.order_by("name", "pk"))


def get_recipe(principal: Principal, recipe_id: int) -> Recipe:
    require(principal, "pantry.read")
    found = Recipe.objects.filter(pk=recipe_id).first() if 0 < recipe_id < 2**63 else None
    if found is None:
        raise NotFound("그 레시피가 없습니다.")
    return found
