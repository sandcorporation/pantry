"""MCP 도구의 입력 모양과 그것을 서비스의 변경으로 바꾸는 일.

키트는 입력 검사에 걸린 칸 이름만 답하고 까닭은 버린다. `ToolArgs` 가 검사 결과를 붙들어 두고,
처리기가 `checked()` 로 칸 이름과 까닭을 함께 답한다."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal
from typing import Annotated, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Discriminator,
    Field,
    ModelWrapValidatorHandler,
    PlainValidator,
    PrivateAttr,
    Tag,
    ValidationError,
    model_validator,
)
from pydantic.config import JsonDict
from pydantic.json_schema import SkipJsonSchema
from pydantic_core import ErrorDetails
from sandcorp_kit.core.errors import InvalidArgs

from stock import services
from stock import steps as recipe_steps
from stock.kcal import MAX_KCAL, MIN_KCAL

Place = Literal["냉장", "냉동", "실온", "안 정함"]
ID = "get_pantry 가 준 줄의 id"
RECIPE_ID = "get_pantry 의 recipes 에 있는 id"
VERSION = "읽은 줄의 version. 그 뒤에 누가 고쳤으면 저장하지 않고 지금 값을 알려 준다"
KCAL = (
    "적은 양 전체의 열량(kcal). 재료와 양으로 어림한다. 100g 기준이 아니다. "
    "기름·설탕처럼 양에 따라 크게 달라지는 것도 빠뜨리지 않는다. "
    f"{MIN_KCAL} 이상 {MAX_KCAL} 이하 정수. 어림할 수 없으면 null, "
    "물·소금처럼 거의 없으면 0 을 적는다"
)


# ── 거절 까닭 ────────────────────────────────────────────────────────────────


_REASONS = {
    "missing": "빠졌습니다. 이 칸을 넣어 주세요.",
    "extra_forbidden": "없는 칸입니다. 빼고 보내 주세요.",
    "int_type": "정수를 보내 주세요.",
    "int_parsing": "정수를 보내 주세요.",
    "int_from_float": "정수를 보내 주세요.",
    "decimal_type": "숫자를 보내 주세요.",
    "decimal_parsing": "숫자를 보내 주세요.",
    "finite_number": "숫자를 보내 주세요.",
    "bool_type": "true 나 false 를 보내 주세요.",
    "bool_parsing": "true 나 false 를 보내 주세요.",
    "string_type": "글을 보내 주세요.",
    "list_type": "목록을 보내 주세요.",
    "model_type": "객체를 보내 주세요.",
    "model_attributes_type": "객체를 보내 주세요.",
    "union_tag_not_found": "op 와 target 을 함께 보내 주세요.",
    "union_tag_invalid": (
        "op 와 target 의 짝이 틀렸습니다. stock 은 add·use·update·remove, "
        "shopping·cook·recipe 는 add·update·remove 입니다."
    ),
}


def _reason(error: ErrorDetails) -> str:
    """보낸 값은 싣지 않는다."""
    kind, context = error["type"], error.get("ctx", {})
    if kind.startswith("date"):
        return "날짜를 YYYY-MM-DD 로 보내 주세요."
    if kind == "literal_error":
        return f"다음 중 하나를 보내 주세요: {context['expected']}"
    if "min_length" in context:
        return f"{context['min_length']}개 이상 보내 주세요."
    if "max_length" in context:
        return f"길이는 {context['max_length']}까지입니다."
    if "ge" in context:
        return f"{context['ge']} 이상을 보내 주세요."
    if "le" in context:
        return f"{context['le']} 이하를 보내 주세요."
    return _REASONS.get(kind, "값의 모양이 틀렸습니다.")


def _field(error: ErrorDetails) -> str:
    location = error["loc"]
    # 별명을 칸 이름으로 적어 보내면 모르는 칸의 이름이 곧 별명이다.
    if location[:1] == ("diners",) and error["type"] == "extra_forbidden":
        location = location[:-1]
    # `stock:add` 같은 갈래 이름은 입력의 칸이 아니다.
    return ".".join(str(part) for part in location if ":" not in str(part))


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ToolArgs(Strict):
    _wrong: list[tuple[str, str]] = PrivateAttr(default_factory=list)

    @model_validator(mode="wrap")
    @classmethod
    def _keep_reasons(cls, data: object, handler: ModelWrapValidatorHandler[Self]) -> Self:
        try:
            return handler(data)
        except ValidationError as failure:
            broken = cls.model_construct()
            broken._wrong = [(_field(e), _reason(e)) for e in failure.errors()]
            return broken

    def checked(self) -> None:
        """입력이 틀렸으면 아무것도 하기 전에 거절한다."""
        if not self._wrong:
            return
        fields: dict[str, list[str]] = {}
        for field, reason in self._wrong:
            fields.setdefault(field, []).append(reason)
        listed = " / ".join(f"{field}: {' '.join(said)}" for field, said in fields.items())
        raise InvalidArgs(f"아무것도 저장하지 않았습니다. {listed}", fields=fields)


# ── apply_changes 의 변경 ────────────────────────────────────────────────────


class Amount(Strict):
    kind: Literal["count", "plenty", "little", "none", "unknown"] = Field(
        description="count=개수로 셈, plenty=넉넉함, little=조금, none=없음, unknown=양 안 적음"
    )
    count: Decimal | None = Field(default=None, description="kind 가 count 일 때의 수(9999까지)")
    unit: str = Field(
        default="",
        description=(
            "개·모·봉·g·kg·ml·L 처럼 적는다. 환산하지 않고 글 그대로 견주므로 같은 품목은 "
            "같은 단위로. 비면 「개」(arrived 에서는 그 줄의 단위)"
        ),
    )


class Expires(Strict):
    date: date
    estimated: bool = Field(description="포장에 적힌 날짜면 false, 어림한 날짜면 true")


class Ingredient(Strict):
    name: str
    amount: str = Field(default="", description="「300g」「1/4포기」 같은 글")


def _no_default(schema: JsonDict) -> None:
    del schema["default"]


class RecipeIngredient(Ingredient):
    # 스키마에는 `kcal` 이 필수다. 빠진 것은 여기서 거르지 않는다 — 서비스가 빠진 재료의 이름을
    # 다른 틀린 곳과 함께 말한다.
    model_config = ConfigDict(json_schema_extra={"required": ["name", "kcal"]})

    kcal: int | None = Field(default=None, description=KCAL, json_schema_extra=_no_default)


class StepInput(Strict):
    """순서 한 줄. 한 줄에 불이나 온도가 두 번 바뀌면 줄을 나눈다. 비우는 칸은 보내지 않는다."""

    text: str = Field(description=f"할 일. {recipe_steps.MAX_TEXT}자까지")
    method: str = Field(
        description="조리법", json_schema_extra={"enum": list(recipe_steps.METHODS)}
    )
    ingredients: list[Ingredient] = Field(
        default_factory=list,
        description=(
            "이 순서에 넣는 것. name 은 레시피 재료의 이름 그대로. 재료는 모두 어느 순서엔가 넣는다"
        ),
    )
    heat: str | None = Field(
        default=None,
        description="불 세기",
        json_schema_extra={
            "anyOf": [{"type": "string", "enum": list(recipe_steps.HEATS)}, {"type": "null"}]
        },
    )
    celsius: int | None = Field(
        default=None,
        description="℃",
        json_schema_extra=dict(zip(("minimum", "maximum"), recipe_steps.CELSIUS, strict=True)),
    )
    watts: int | None = Field(
        default=None,
        description="W",
        json_schema_extra=dict(zip(("minimum", "maximum"), recipe_steps.WATTS, strict=True)),
    )
    seconds: int | None = Field(
        default=None, description="시간(초). 짧아도 초로 적는다: 30초=30, 3분=180"
    )
    seconds_to: int | None = Field(
        default=None, description="시간이 범위일 때의 끝(초). 3–4분은 seconds 180, seconds_to 240"
    )
    until: str | None = Field(
        default=None,
        description=(
            "끝낼 상태. 눈이나 소리로 알 수 있게 적는다. 덜 익으면 위험한 것(닭·돼지·달걀 등)은 "
            "익은 것을 알 수 있는 상태를 적는다"
        ),
    )


# 스키마는 `StepInput` 이지만 여기서 거르지 않는다 — 글 순서·틀린 값·빠진 칸을 서비스가 재료
# 대조와 함께 한 번에 말한다.
StepSent = Annotated[object, PlainValidator(lambda value: value, json_schema_input_type=StepInput)]


class StockAdd(Strict):
    """산 것. 같은 이름끼리 합치지 않는다. 최근 3일에 들어온 같은 이름이 있으면(다 쓴 줄·「없음」
    줄도) 거절하고 그 줄을 알려 준다. 더 오래된 줄은 두고 새 줄을 만든다(「없음」 줄만 새 줄이
    대신한다). 장보기의 같은 이름 줄은 함께 뺀다."""

    op: Literal["add"]
    target: Literal["stock"]
    name: str = Field(
        description=(
            "품목만(「두부」). 규격(300g)은 붙이지 않는다 — 이름이 다르면 같은 품목으로 찾지 "
            "못한다. 무게로 쓸 것이면 amount 를 300 g, 낱개로 쓸 것이면 1 모"
        )
    )
    place: Place = "안 정함"
    amount: Amount = Field(
        default=Amount(kind="unknown"),
        description="낱개로 쓰는 것은 살 때 낱개 수를 알면 낱개로 적는다",
    )
    expires: Expires | None = None
    bought_on: date | None = Field(default=None, description="산 날. 비면 오늘")
    separate: bool = Field(
        default=False, description="최근에 들어온 같은 이름과 따로 산 것일 때만 true"
    )


class StockUse(Strict):
    """쓴 것. count(개수로 적힌 줄)나 left(넉넉함·조금인 줄) 중 하나."""

    op: Literal["use"]
    target: Literal["stock"]
    name: str = Field(default="", description="id 를 비우면 이 이름의 줄을 기한 이른 것부터 쓴다")
    id: str | None = Field(default=None, description=ID)
    version: int | None = Field(default=None, description=VERSION)
    count: Decimal | None = Field(
        default=None,
        description=(
            "쓴 수(줄의 단위로). 무게로 산 것을 낱개로 썼으면(1kg 양파에서 하나) use 하지 말고, "
            "남은 양을 어림해 update 의 amount 로 고치고 어림했다고 사람에게 말한다"
        ),
    )
    unit: str = Field(
        default="",
        description=(
            "줄의 단위와 글이 같아야 한다(g·kg 환산 없음). 비우면 그 줄의 단위로 센다"
            "(1kg 줄에서 1 은 1kg)"
        ),
    )
    left: Literal["plenty", "little", "none"] | None = Field(
        default=None, description="쓰고 난 상태: plenty=넉넉함, little=조금, none=없음"
    )


class StockUpdate(Strict):
    """보낸 칸만 고친다."""

    op: Literal["update"]
    target: Literal["stock"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)
    name: str | None = None
    place: Place | None = None
    amount: Amount | None = Field(
        default=None, description="남은 양. unit 도 함께 보낸다 — 비면 「개」가 된다"
    )
    arrived: Amount | None = Field(
        default=None,
        description=(
            "영수증에 맞춘 들어온 양. 남은 양은 그 차이만큼 바뀐다. "
            "개수가 아니었던 줄을 이미 썼으면 amount 도 함께 보낸다"
        ),
    )
    expires: Expires | None = Field(default=None, description="null 을 보내면 기한을 지운다")
    bought_on: date | None = None


class StockRemove(Strict):
    """줄을 목록에서 지운다."""

    op: Literal["remove"]
    target: Literal["stock"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)


class ShoppingAdd(Strict):
    """같은 이름의 줄이 있으면 보낸 칸이 그 줄의 새 값이 된다(더하지 않는다)."""

    op: Literal["add"]
    target: Literal["shopping"]
    name: str = Field(description="품목만(「두부」). 규격은 붙이지 않는다")
    food: bool | None = Field(default=None, description="식재료가 아니면 false")
    amount: Amount | None = Field(default=None, description="살 양")
    place: Place | None = Field(default=None, description="사서 넣을 곳")
    keep_days: int | None = Field(default=None, description="산 날부터의 예상 보관 일수")


class ShoppingUpdate(Strict):
    """보낸 칸만 고친다."""

    op: Literal["update"]
    target: Literal["shopping"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)
    name: str | None = None
    food: bool | None = None
    amount: Amount | None = None
    place: Place | None = None
    keep_days: int | None = Field(default=None, description="null 을 보내면 지운다")


class ShoppingRemove(Strict):
    op: Literal["remove"]
    target: Literal["shopping"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)


class CookAdd(Strict):
    """해 먹은 기록. 쓴 재료는 같은 changes 에 stock 의 use 로 함께 보낸다."""

    op: Literal["add"]
    target: Literal["cook"]
    menu: str
    note: str = Field(default="", description="한 줄 평")
    cooked_on: date | None = Field(default=None, description="비면 오늘")


class CookUpdate(Strict):
    op: Literal["update"]
    target: Literal["cook"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)
    menu: str | None = None
    note: str | None = None
    cooked_on: date | None = None


class CookRemove(Strict):
    op: Literal["remove"]
    target: Literal["cook"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)


class RecipeAdd(Strict):
    op: Literal["add"]
    target: Literal["recipe"]
    name: str
    servings: int = Field(description="인분")
    # 옛 도구 설명의 칸. 스키마에는 없고, 보내면 서비스가 까닭을 말하며 거절한다.
    kcal_per_serving: SkipJsonSchema[object] = None
    ingredients: list[RecipeIngredient] = Field(default_factory=list)
    steps: list[StepSent] = Field(default_factory=list, description="순서대로 한 줄씩")


class RecipeUpdate(Strict):
    """보낸 칸만 고친다. 재료와 순서는 목록 전체를 바꾼다."""

    op: Literal["update"]
    target: Literal["recipe"]
    id: str = Field(description=RECIPE_ID)
    version: int = Field(description="get_recipe 가 준 version")
    name: str | None = None
    servings: int | None = None
    kcal_per_serving: SkipJsonSchema[object] = None
    ingredients: list[RecipeIngredient] | None = None
    steps: list[StepSent] | None = None


class RecipeRemove(Strict):
    op: Literal["remove"]
    target: Literal["recipe"]
    id: str = Field(description=RECIPE_ID)
    version: int = Field(description="get_recipe 가 준 version")


def _tag(value: object) -> str | None:
    if isinstance(value, Mapping):
        op, target = value.get("op"), value.get("target")
    else:
        op, target = getattr(value, "op", None), getattr(value, "target", None)
    return f"{target}:{op}" if op and target else None


Change = Annotated[
    Annotated[StockAdd, Tag("stock:add")]
    | Annotated[StockUse, Tag("stock:use")]
    | Annotated[StockUpdate, Tag("stock:update")]
    | Annotated[StockRemove, Tag("stock:remove")]
    | Annotated[ShoppingAdd, Tag("shopping:add")]
    | Annotated[ShoppingUpdate, Tag("shopping:update")]
    | Annotated[ShoppingRemove, Tag("shopping:remove")]
    | Annotated[CookAdd, Tag("cook:add")]
    | Annotated[CookUpdate, Tag("cook:update")]
    | Annotated[CookRemove, Tag("cook:remove")]
    | Annotated[RecipeAdd, Tag("recipe:add")]
    | Annotated[RecipeUpdate, Tag("recipe:update")]
    | Annotated[RecipeRemove, Tag("recipe:remove")],
    Discriminator(_tag),
]

type ChangeInput = (
    StockAdd
    | StockUse
    | StockUpdate
    | StockRemove
    | ShoppingAdd
    | ShoppingUpdate
    | ShoppingRemove
    | CookAdd
    | CookUpdate
    | CookRemove
    | RecipeAdd
    | RecipeUpdate
    | RecipeRemove
)


# ── 도구의 입력 ──────────────────────────────────────────────────────────────


class NoArgs(ToolArgs):
    pass


class GetRecipeArgs(ToolArgs):
    id: str = Field(description=RECIPE_ID)


class ListChangesArgs(ToolArgs):
    limit: int = Field(default=10, ge=1, le=50, description="최근 묶음 몇 개")


class ApplyChangesArgs(ToolArgs):
    changes: list[Change] = Field(min_length=1, max_length=100)
    request_key: str = Field(
        default="",
        max_length=services.MAX_REQUEST_KEY,
        description="요청마다 새로 짓는 임의 문자열. 답을 못 받아 다시 보낼 때만 같은 값을 쓴다",
    )


class UndoChangeArgs(ToolArgs):
    batch: int = Field(description="되돌릴 묶음 번호")


class DinerInput(Strict):
    """`cannot_eat`·`dislikes` 는 꼭 받는다 — 빠뜨린 칸이 못 먹는 것을 지우지 않게. `can_eat` 은
    안 보내면 저장된 값을 둔다."""

    nickname: str = Field(
        description="별명. 실명 말고, 누가 말해도 같은 사람을 가리키는 말. 한 집에서 겹치지 않는다"
    )
    cannot_eat: list[str] = Field(description="이 사람이 못 먹는 것. 식재료 이름만. 없으면 []")
    can_eat: list[str] | None = Field(
        default=None,
        description=(
            "이 사람이 먹어도 되는 것(못 먹는 것과 헷갈리지만 괜찮은 것). "
            "그 사람의 cannot_eat 보다 "
            "먼저다. 안 보내거나 null 이면 같은 별명의 저장된 값을 그대로 두고, 같은 별명이 없으면 "
            "빈 목록이다. 비우려면 []. 추측으로 적지 않는다"
        ),
    )
    dislikes: list[str] = Field(description="이 사람이 싫어하는 것. 없으면 []")


class UpdateHomeArgs(ToolArgs):
    """보낸 칸만 고친다. 목록은 전체를 바꾼다."""

    version: int = Field(description="get_pantry 의 home.version")
    name: str | None = Field(default=None, description="집 이름")
    people: int | None = Field(default=None, description="인원")
    cannot_eat: list[str] | None = Field(
        default=None, description="모두가 못 먹는 것. 식재료 이름만"
    )
    dislikes: list[str] | None = Field(default=None, description="모두가 싫어하는 것")
    tools: list[str] | None = Field(default=None, description="조리 도구")
    diners: list[DinerInput] | None = Field(
        default=None,
        description=(
            "사람별 목록 전체. 여기 없는 사람은 지워지므로 get_pantry 의 home.diners 에 고친 것을 "
            "합쳐 모두 보낸다. 바꾸지 않으려면 칸을 보내지 않는다"
        ),
    )


# ── 서비스의 변경으로 ────────────────────────────────────────────────────────


def _place(place: str) -> str:
    return "" if place == services.UNSET_PLACE else place


def _maybe_place(place: str | None) -> str | None:
    return None if place is None else _place(place)


def _ingredients(lines: list[RecipeIngredient]) -> list[services.Ingredient]:
    return [
        services.Ingredient(
            line.name,
            line.amount,
            line.kcal,
            # `null` 을 보냈다. 안 보낸 것과 다르다.
            no_kcal=line.kcal is None and "kcal" in line.model_fields_set,
        )
        for line in lines
    ]


def to_change(change: ChangeInput) -> services.AnyChange:
    match change:
        case StockAdd():
            return services.AddStock(
                name=change.name,
                place=_place(change.place),
                amount=change.amount.kind,
                count=change.amount.count,
                unit=change.amount.unit,
                expires_on=None if change.expires is None else change.expires.date,
                expires_estimated=change.expires is not None and change.expires.estimated,
                bought_on=change.bought_on,
                separate=change.separate,
            )
        case StockUse():
            return services.UseStock(
                name=change.name,
                item_id=change.id,
                version=change.version,
                count=change.count,
                unit=change.unit,
                left=change.left,
            )
        case StockUpdate():
            amount, arrived, expires = change.amount, change.arrived, change.expires
            return services.UpdateStock(
                item_id=change.id,
                version=change.version,
                name=change.name,
                place=_maybe_place(change.place),
                amount=None if amount is None else amount.kind,
                count=None if amount is None else amount.count,
                unit="" if amount is None else amount.unit,
                expires_on=None if expires is None else expires.date,
                expires_estimated=expires is not None and expires.estimated,
                clear_expires=expires is None and "expires" in change.model_fields_set,
                bought_on=change.bought_on,
                arrived_amount=None if arrived is None else arrived.kind,
                arrived_count=None if arrived is None else arrived.count,
                arrived_unit="" if arrived is None else arrived.unit,
            )
        case StockRemove():
            return services.RemoveStock(item_id=change.id, version=change.version)
        case ShoppingAdd():
            amount = change.amount
            return services.AddShopping(
                name=change.name,
                food=change.food,
                amount=None if amount is None else amount.kind,
                count=None if amount is None else amount.count,
                unit="" if amount is None else amount.unit,
                place=_maybe_place(change.place),
                keep_days=change.keep_days,
            )
        case ShoppingUpdate():
            amount = change.amount
            return services.UpdateShopping(
                item_id=change.id,
                version=change.version,
                name=change.name,
                food=change.food,
                amount=None if amount is None else amount.kind,
                count=None if amount is None else amount.count,
                unit="" if amount is None else amount.unit,
                place=_maybe_place(change.place),
                keep_days=change.keep_days,
                clear_keep_days=change.keep_days is None and "keep_days" in change.model_fields_set,
            )
        case ShoppingRemove():
            return services.RemoveShopping(item_id=change.id, version=change.version)
        case CookAdd():
            return services.AddCook(change.menu, change.note, change.cooked_on)
        case CookUpdate():
            return services.UpdateCook(
                change.id, change.version, change.menu, change.note, change.cooked_on
            )
        case CookRemove():
            return services.RemoveCook(change.id, change.version)
        case RecipeAdd():
            return services.AddRecipe(
                change.name,
                change.servings,
                _ingredients(change.ingredients),
                change.steps,
                by_ai=True,
                old_kcal_sent="kcal_per_serving" in change.model_fields_set,
            )
        case RecipeUpdate():
            lines = change.ingredients
            return services.UpdateRecipe(
                change.id,
                change.version,
                change.name,
                change.servings,
                None if lines is None else _ingredients(lines),
                change.steps,
                by_ai=True,
                old_kcal_sent="kcal_per_serving" in change.model_fields_set,
            )
        case RecipeRemove():
            return services.RemoveRecipe(change.id, change.version)


def input_field(change: ChangeInput, field: str) -> str:
    """서비스가 말한 칸 이름을 도구 입력의 이름으로. 개수와 단위는 쓰기에서만 맨 위 칸이다."""
    if field in ("count", "unit") and not isinstance(change, StockUse):
        return f"amount.{field}"
    return field
