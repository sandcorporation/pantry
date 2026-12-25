"""해 먹은 기록·레시피·집 정보: 변경의 꼴, 규칙, 읽기.

쓰기는 `stock.services.apply_changes` 가 이 모듈의 `apply` 를 불러 다른 변경과 한 묶음으로 저장한다.
"""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from django.utils.timezone import localdate
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require

from stock.batches import COOK, HOME, RECIPE, STOCK, Draft, Target, Values
from stock.models import CookLog, HomeInfo, Recipe

MAX_NAME = 50
MAX_NOTE = 200
MAX_INGREDIENT_AMOUNT = 30
MAX_STEP = 500
# 재료·순서·집 정보 목록의 줄 수.
MAX_ITEMS = 50
MAX_PEOPLE = 99
HOME_LISTS = ("cannot_eat", "dislikes", "tools")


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
    _same_version(draft, target, row, version)
    return row


def _same_version(draft: Draft, target: Target, row: TenantScoped, version: int | None) -> None:
    stored = draft.stored(target, row)
    if version is not None and stored is not None and version != stored["version"]:
        # 집 정보는 집주인만 고친다 — 먼저 고친 것이 다른 창의 자기일 수 있다.
        reason = "먼저 바뀐 내용이 있습니다." if target is HOME else "다른 사람이 먼저 고쳤습니다."
        raise Wrong({"version": reason}, [row], True, target)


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


@dataclass(frozen=True, slots=True)
class AddRecipe:
    name: str
    servings: int
    ingredients: Sequence[Ingredient] = ()
    steps: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class UpdateRecipe:
    """보낸 칸만 고친다. 재료와 순서는 목록 전체를 바꾼다."""

    item_id: str
    version: int
    name: str | None = None
    servings: int | None = None
    ingredients: Sequence[Ingredient] | None = None
    steps: Sequence[str] | None = None


@dataclass(frozen=True, slots=True)
class RemoveRecipe:
    item_id: str
    version: int


@dataclass(frozen=True, slots=True)
class Diner:
    """먹는 사람 하나의 못 먹는 것·싫어하는 것. 로그인한 구성원과 잇지 않는다."""

    nickname: str
    cannot_eat: Sequence[str] = ()
    dislikes: Sequence[str] = ()


@dataclass(frozen=True, slots=True)
class UpdateHome:
    """집 정보의 보낸 칸만 고친다(`pantry.manage`). 목록은 전체를 바꾼다."""

    version: int
    name: str | None = None
    people: int | None = None
    cannot_eat: Sequence[str] | None = None
    dislikes: Sequence[str] | None = None
    tools: Sequence[str] | None = None
    diners: Sequence[Diner] | None = None


type RecordChange = (
    AddCook | UpdateCook | RemoveCook | AddRecipe | UpdateRecipe | RemoveRecipe | UpdateHome
)


# ── 값 다듬기 ────────────────────────────────────────────────────────────────


def _required(
    value: str, key: str, label: str, wrong: dict[str, str], limit: int = MAX_NAME
) -> str:
    value = value.strip()
    if not value:
        wrong[key] = f"{label} 적어 주세요."
    elif len(value) > limit:
        wrong[key] = f"{limit}자까지입니다."
    return value


def _note(note: str, wrong: dict[str, str]) -> str:
    note = note.strip()
    if len(note) > MAX_NOTE:
        wrong["note"] = f"한 줄 평은 {MAX_NOTE}자까지입니다."
    return note


def _number(value: int, key: str, wrong: dict[str, str]) -> int:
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


def _diners(diners: Sequence[Diner], wrong: dict[str, str]) -> list[dict[str, object]]:
    """거절 까닭은 몇 번째 사람의 어느 칸인지만 말한다. 별명과 목록의 값은 싣지 않는다."""
    if len(diners) > MAX_ITEMS:
        wrong["diners"] = f"사람은 {MAX_ITEMS}명까지입니다."
        return []
    kept: list[dict[str, object]] = []
    seen: dict[str, int] = {}
    for index, diner in enumerate(diners):
        who, field = f"{index + 1}번째 사람", f"diners.{index}"
        nickname = diner.nickname.strip()
        if not nickname:
            wrong[f"{field}.nickname"] = f"{who}의 별명을 적어 주세요."
        elif len(nickname) > MAX_NAME:
            wrong[f"{field}.nickname"] = f"{who}의 별명은 {MAX_NAME}자까지입니다."
        elif (first := seen.setdefault(nickname, index)) != index:
            wrong[f"{field}.nickname"] = f"{who}의 별명이 {first + 1}번째 사람과 겹칩니다."
        lists: dict[str, list[str]] = {}
        for key, label, sent in (
            ("cannot_eat", "못 먹는 것", diner.cannot_eat),
            ("dislikes", "싫어하는 것", diner.dislikes),
        ):
            said: dict[str, str] = {}
            lists[key] = list(dict.fromkeys(_lines(sent, key, MAX_NAME, said)))
            if said:
                wrong[f"{field}.{key}"] = f"{who}의 {label}: {said[key]}"
        kept.append({"nickname": nickname, **lists})
    return kept


def _ingredients(ingredients: Sequence[Ingredient], wrong: dict[str, str]) -> list[dict[str, str]]:
    kept = [{"name": i.name.strip(), "amount": i.amount.strip()} for i in ingredients]
    if len(kept) > MAX_ITEMS:
        wrong["ingredients"] = f"재료는 {MAX_ITEMS}개까지입니다."
    elif not all(line["name"] for line in kept):
        wrong["ingredients"] = "재료 이름을 적거나 그 줄을 빼 주세요."
    elif any(len(line["name"]) > MAX_NAME for line in kept):
        wrong["ingredients"] = f"재료 이름은 {MAX_NAME}자까지입니다."
    elif any(len(line["amount"]) > MAX_INGREDIENT_AMOUNT for line in kept):
        wrong["ingredients"] = f"재료 양은 {MAX_INGREDIENT_AMOUNT}자까지입니다."
    return kept


# ── 변경 하나 ────────────────────────────────────────────────────────────────


def _save(draft: Draft, target: Target, row: TenantScoped, values: Values) -> None:
    """값이 달라질 때만 고친다 — 같은 값이면 버전도 오르지 않는다."""
    if any(getattr(row, name) != value for name, value in values.items()):
        draft.change(target, row, **values)


def _cook_values(change: AddCook | UpdateCook) -> Values:
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.menu is not None:
        values["menu"] = _required(change.menu, "menu", "메뉴를", wrong)
    if change.note is not None:
        values["note"] = _note(change.note, wrong)
    if change.cooked_on is not None:
        values["cooked_on"] = change.cooked_on
    if wrong:
        raise Wrong(wrong)
    return values


def _recipe_values(change: AddRecipe | UpdateRecipe) -> Values:
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.name is not None:
        values["name"] = _required(change.name, "name", "이름을", wrong)
    if change.servings is not None:
        values["servings"] = _number(change.servings, "servings", wrong)
    if change.ingredients is not None:
        values["ingredients"] = _ingredients(change.ingredients, wrong)
    if change.steps is not None:
        values["steps"] = _lines(change.steps, "steps", MAX_STEP, wrong)
    if wrong:
        raise Wrong(wrong)
    return values


def _home_values(change: UpdateHome) -> Values:
    wrong: dict[str, str] = {}
    values: Values = {}
    if change.name is not None:
        values["name"] = _required(change.name, "name", "집 이름을", wrong)
    if change.people is not None:
        values["people"] = _number(change.people, "people", wrong)
    for key in HOME_LISTS:
        if (sent := getattr(change, key)) is not None:
            values[key] = list(dict.fromkeys(_lines(sent, key, MAX_NAME, wrong)))
    if change.diners is not None:
        values["diners"] = _diners(change.diners, wrong)
    if wrong:
        raise Wrong(wrong)
    return values


def apply(draft: Draft, change: RecordChange) -> None:
    match change:
        case AddCook():
            values = _cook_values(change)
            values.setdefault("cooked_on", localdate(now()))
            draft.create(COOK, CookLog(**values))
        case UpdateCook():
            cook = find_row(draft, COOK, CookLog, change.item_id, change.version)
            _save(draft, COOK, cook, _cook_values(change))
        case RemoveCook():
            draft.delete(COOK, find_row(draft, COOK, CookLog, change.item_id, change.version))
        case AddRecipe():
            draft.create(RECIPE, Recipe(**_recipe_values(change)))
        case UpdateRecipe():
            recipe = find_row(draft, RECIPE, Recipe, change.item_id, change.version)
            _save(draft, RECIPE, recipe, _recipe_values(change))
        case RemoveRecipe():
            draft.delete(RECIPE, find_row(draft, RECIPE, Recipe, change.item_id, change.version))
        case UpdateHome():
            info = HomeInfo.objects.select_related("tenant").get()
            _same_version(draft, HOME, info, change.version)
            _save(draft, HOME, info, _home_values(change))


# ── 줄의 모양 ────────────────────────────────────────────────────────────────


def record_data(target: Target, row_id: str, values: Values) -> dict[str, object]:
    """줄의 모양 — 화면과 MCP 가 같이 쓴다. `version` 을 고치기·빼기에 그대로 보낸다."""
    return {
        "id": row_id,
        "version": values["version"],
        # 칸이 생기기 전의 묶음에는 그 칸이 없다.
        **{name: values[name] for name in target.fields if name in values},
    }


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
