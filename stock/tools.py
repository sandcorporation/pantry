"""MCP 도구 여덟(명세 「MCP」).

도구는 서비스 함수를 부르기만 한다 — 권한과 집 경계는 거기서 지킨다."""

import inspect
import json
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from datetime import timedelta
from typing import cast

from django.utils.timezone import localdate, localtime
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.mcp.registry import ToolContext, tool

from accounts.homes import access_of
from accounts.names import GONE
from stock import access, history, meal_shopping, meals, records, services, shortage
from stock import steps as recipe_steps
from stock.batches import COOK, HOME, MEAL, RECIPE, Saved, UndoBlocked
from stock.models import Meal
from stock.tool_inputs import (
    ApplyChangesArgs,
    GetMealArgs,
    GetRecipeArgs,
    ListChangesArgs,
    NoArgs,
    UndoChangeArgs,
    UpdateHomeArgs,
    input_field,
    require_uses,
    row_number,
    to_change,
)

# `get_pantry` 가 주는 해 먹은 기록의 날수.
COOKED_DAYS = 30

type Rejection = services.ChangesRejected | services.ChangesConflict


def _saved(saved: Saved) -> dict[str, object]:
    return {
        "batch": saved.batch,
        "kept": list(saved.kept),
        "changes": [
            {
                "target": change.target,
                "before": None
                if change.before is None
                else services.data_of(change.target, change.id, change.before),
                "after": None
                if change.after is None
                else services.data_of(change.target, change.id, change.after),
            }
            for change in saved.changes
        ],
    }


def _name_fields(error: Rejection, problems: Sequence[services.Problem], prefix: str) -> None:
    """거절의 칸 이름을 도구 입력의 이름으로 바꾼다. `prefix` 의 `{}` 는 변경의 차례다."""
    error.fields = {f"{prefix.format(p.index)}{p.field}": [p.reason] for p in problems}
    body = [{key: value for key, value in asdict(p).items() if key != "name"} for p in problems]
    error.extra["problems"] = json.dumps(body, ensure_ascii=False)


def _missing(meal: Meal, tally: shortage.Tally) -> list[dict[str, object]]:
    """요리의 모자란 재료. 개수를 셀 수 있으면 `short` 가 모자란 수다."""
    return [
        {
            "name": line["name"],
            "amount": line["amount"],
            "stock": usage.name,
            "short": None if usage.short is None else float(usage.short),
            "unit": usage.unit if usage.short is not None else "",
        }
        # 셈과 목록은 따로 읽는다 — 그사이 생기거나 바뀐 요리에서 멈추지 않는다.
        for line, usage in zip(meal.ingredients, tally.meals.get(meal.pk, ()), strict=False)
        if usage.state in shortage.MISSING
    ]


def _meal_row(meal: Meal, tally: shortage.Tally) -> dict[str, object]:
    return {
        "id": str(meal.pk),
        "version": meal.version,
        "planned_on": None if meal.planned_on is None else meal.planned_on.isoformat(),
        "slot": Meal.Slot(meal.slot).label,
        "name": meal.name,
        "servings": meal.servings,
        "missing": _missing(meal, tally),
    }


@tool(name="get_pantry", scope="pantry.read", args=NoArgs, read_only=True)
def get_pantry(context: ToolContext, args: NoArgs) -> dict[str, object]:
    """집의 자료를 한 번에 읽는다.

    stock=재고, recent=최근 3일에 들어온 줄(다 쓴 것 포함. 산 것을 저장하기 전에 이름이
    조금 다른 겹침을 여기서 맞춘다), shopping=장보기 목록, home=집 정보(인원·모두의 못 먹는 것과
    싫어하는 것·사람별 diners·조리 도구), cooked=최근 30일 해 먹은 것,
    recipes=저장한 레시피의 이름과 서버가 계산한 1인분 열량. kcal_per_serving 은 재료 kcal 의 합을
    인분으로 나눈 값(반올림)이고 재료가 없거나 모두 비었으면 null 이다. kcal_incomplete 가 true 면
    빈 재료가 섞여 아는 것만 더한 값이라 실제는 그 이상이다(kcal_per_serving 이 null 이면 false).
    meals=식단에 남은 요리(지난 날짜 것도). missing 은 모자란 재료다. 요리 전체는 get_meal.
    meal_shopping=식단 때문에 사는 줄(shopping 과 따로다). 재고와 식단에서 서버가 셈하므로 여기의
    것을 shopping 에 따로 넣지 않는다. 고치려면 요리를 고치고, 체크는 웹에서만 한다.
    diners 의 사람마다 `can_eat`(먹어도 되는 것)이 늘 있고, 그 사람의 cannot_eat 보다 먼저다.
    `today` 는 한국 날짜다.

    access 는 말하는 사람의 권한이다. `permission` 은 「고치기까지」 또는 「읽기만」,
    `can_edit` 은 이 연결로 재고·장보기·식단·레시피·해 먹은 기록·집 정보를 고칠 수 있는지,
    `can_edit_diners` 는 이 연결로 home.diners(사람별)를 고칠 수 있는지다.
    permission 이 「고치기까지」인데 can_edit 이 false 거나 can_edit_diners 가 false 면 이 AI 연결이
    읽기만 받은 것이다 — 집주인에게 부탁하라고 하지 말고 Pantry 를 쓰기까지 허락해 다시
    연결하라고 알린다."""
    args.checked()
    who = context.principal
    today = localdate(now())
    home = records.row_of(HOME, records.home_info(who))
    del home["id"]
    cooked = records.list_cooked(who, since=today - timedelta(days=COOKED_DAYS))
    tally = meal_shopping.tally(who)
    return {
        "today": today.isoformat(),
        "access": {
            "permission": access_of(who.membership_id).label,
            "can_edit": access.can_edit(who),
            "can_edit_diners": access.can_edit_diners(who),
        },
        "home": home,
        "stock": [services.stock_row(item) for item in services.list_stock(who)],
        "recent": [services.stock_row(item) for item in services.list_recent_stock(who)],
        "shopping": [services.shopping_row(line) for line in services.list_shopping(who)],
        "meals": [_meal_row(meal, tally) for meal in meals.list_meals(who)],
        "meal_shopping": [
            {
                **meal_shopping.line_data(line),
                "meal_ids": [str(meal.id) for meal in line.meals],
            }
            for line in tally.lines
        ],
        "cooked": [records.row_of(COOK, row) for row in cooked],
        "recipes": [
            {
                "id": str(row.pk),
                "name": row.name,
                "kcal_per_serving": row.kcal.kcal,
                "kcal_incomplete": row.kcal.incomplete,
            }
            for row in records.list_recipes(who)
        ],
    }


@tool(name="get_recipe", scope="pantry.read", args=GetRecipeArgs, read_only=True)
def get_recipe(context: ToolContext, args: GetRecipeArgs) -> dict[str, object]:
    """저장한 레시피 하나(인분·1인분 칼로리·재료·순서)를 읽는다.

    ingredients 의 kcal 은 적은 양 전체의 열량이고 비었으면 null 이다. kcal_per_serving 은 서버가
    재료 kcal 의 합을 인분으로 나눠 계산한 값(반올림)이고 재료가 없거나 모두 비었으면 null 이다.
    kcal_incomplete 가 true 면 빈 재료가 섞여 아는 것만 더한 값이라 실제는 그 이상이다
    (kcal_per_serving 이 null 이면 false)."""
    args.checked()
    try:
        found = records.get_recipe(context.principal, row_number(args.id))
    except NotFound as error:
        reason = "그 레시피가 없습니다. get_pantry 의 recipes 에 있는 id 를 보내 주세요."
        raise NotFound(reason, fields={"id": [reason]}) from error
    return records.row_of(RECIPE, found)


@tool(name="get_meal", scope="pantry.read", args=GetMealArgs, read_only=True)
def get_meal(context: ToolContext, args: GetMealArgs) -> dict[str, object]:
    """식단의 요리 하나 전체(날짜·끼니·인분·재료와 쓸 재고·순서·상태)를 읽는다.

    ingredients 의 `line` 은 0부터인 줄 차례다. 완료(apply_changes 의 meal complete)의 uses 가 이
    번호로 재료를 가리킨다. `use` 는 쓸 재고이고 고칠 때 그대로 다시 보낼 수 있다(`line` 은 빼고
    보낸다). `recipe_id` 는 가져온 레시피의 번호이며, 가져온 것이 아니거나 그 레시피를 지웠으면
    null 이다."""
    args.checked()
    who = context.principal
    try:
        meal = meals.get_meal(who, row_number(args.id))
    except NotFound as error:
        reason = "그 요리가 없습니다. get_pantry 의 meals 에 있는 id 를 보내 주세요."
        raise NotFound(reason, fields={"id": [reason]}) from error
    data = meals.meal_data(str(meal.pk), MEAL.snapshot(meal))
    source = meals.source_recipe(who, meal)
    lines = cast(list[dict[str, object]], data["ingredients"])
    return {
        **data,
        "recipe_id": None if source is None else str(source.pk),
        "ingredients": [{"line": number, **line} for number, line in enumerate(lines)],
    }


def _who(entry: history.Entry) -> str:
    """이름 대신 셋 중 하나 — 이름이 없는 사람은 메일이라 MCP 답에 싣지 않는다."""
    if entry.mine:
        return "나"
    return GONE if entry.who == GONE else "가족"


@tool(name="list_changes", scope="pantry.read", args=ListChangesArgs, read_only=True)
def list_changes(context: ToolContext, args: ListChangesArgs) -> dict[str, object]:
    """최근 묶음(한 번에 저장된 변경)을 최근 것부터 읽는다.

    `undoable` 이면 undo_change 로 되돌릴 수 있다. 아니면 `reason` 이 까닭이고 `first` 는 먼저
    되돌릴 묶음 번호다. `undone` 은 이미 되돌린 묶음, `undoes` 는 그 묶음이 되돌린 묶음이다.
    `undoable` 은 되돌릴 권한까지 본 값이다 — 「읽기만」은 사람별만 바뀐 묶음만 되돌린다."""
    args.checked()
    return {
        "batches": [
            {
                "batch": entry.id,
                "at": localtime(entry.at).isoformat(timespec="seconds"),
                "who": _who(entry),
                "via": entry.via,
                "undoes": entry.undoes,
                "undone": entry.undone,
                "undoable": entry.undoable,
                "reason": entry.reason,
                "first": list(entry.first),
                "changes": [
                    {"target": c.target, "before": c.before, "after": c.after}
                    for c in entry.changes
                ],
            }
            for entry in history.list_changes(context.principal, limit=args.limit)
        ]
    }


def _with_recipe_rules[F: Callable[..., object]](handler: F) -> F:
    """도구 설명(docstring) 끝에 조리법마다의 필수 칸을 붙인다."""
    handler.__doc__ = f"{inspect.getdoc(handler)}\n\n{recipe_steps.required_fields()}"
    return handler


@tool(name="apply_changes", scope="pantry.write", args=ApplyChangesArgs)
@_with_recipe_rules
def apply_changes(context: ToolContext, args: ApplyChangesArgs) -> dict[str, object]:
    """재고·장보기·식단·해 먹은 기록·레시피의 더하기·쓰기·고치기·빼기 목록을 한 묶음으로
    저장한다.

    하나라도 틀리면 전부 저장하지 않고 어느 것이 왜 틀렸는지 답한다. 답의 `batch` 는 되돌릴 때 쓰는
    묶음 번호, `changes` 는 바뀐 줄의 전·후다.

    영수증을 받았을 때 이미 들어간 품목(get_pantry 의 recent)은 새로 더하지 않고 그 줄을 update 해
    arrived 와 bought_on 을 맞춘다.

    식단(target meal)
    - 먼저 저장된 레시피(get_pantry 의 recipes)와 지금 재고를 보고 짠다.
    - 재료를 보낼 때는 재료마다 쓸 재고(use)를 꼭 보낸다. 줄이지 않는 재료도 {"type": "none"} 으로
      보낸다. 재료 양과 use 는 함께 보낸 servings 기준이다.
    - 식단에 있는 요리를 해 먹었다고 하면 cook add 가 아니라 meal complete 를 쓴다. 이름이 비슷한
      요리가 둘이면 여쭙는다.
    - 개수로 센 재고를 「다 썼다」고 하면 uses 에 left 가 아니라 지금 개수를 count 로 보낸다(left 를
      보내면 적는 방식이 달라 줄지 않는다).
    - 모자란 재료는 서버가 장보기에 보이므로 따로 넣지 않는다.

    답의 `lacked` 는 완료하면서 모자라거나 줄이지 못한 재료다."""
    args.checked()
    who = context.principal

    def recipe_names(recipe_id: int) -> list[str]:
        try:
            found = records.get_recipe(who, recipe_id)
        except NotFound:
            return []
        return [line["name"] for line in found.ingredients]

    require_uses(args.changes, recipe_names)
    changes = [to_change(change) for change in args.changes]
    try:
        saved = services.apply_changes(who, changes, request_key=args.request_key)
    except (services.ChangesRejected, services.ChangesConflict) as error:
        problems = [replace(p, field=input_field(args.changes[p.index], p)) for p in error.problems]
        _name_fields(error, problems, "changes.{}.")
        raise
    lacked = [{**asdict(line), "reason": line.reason} for line in saved.lacked]
    return {**_saved(saved), "lacked": lacked}


@tool(name="finish_shopping", scope="pantry.write", args=NoArgs)
def finish_shopping(context: ToolContext, args: NoArgs) -> dict[str, object]:
    """「장보기 끝」: 체크한 줄을 한 묶음으로 저장한다.

    체크한 식단 줄(get_pantry 의 meal_shopping)도 든다. 식단 줄의 체크는 웹에서만 한다.

    식재료는 재고에 들어가고, 체크한 줄은 모두 장보기 목록에서 빠진다.

    답의 `stocked` 는 재고에 들어간 줄, `dropped` 는 식재료가 아니라 목록에서만 빠진 줄이다.
    체크한 줄이 없으면 `batch` 가 null 이다."""
    args.checked()
    done = services.finish_shopping(context.principal)
    return {"batch": done.batch, "stocked": list(done.stocked), "dropped": list(done.dropped)}


@tool(name="undo_change", scope=access.DINERS, args=UndoChangeArgs)
def undo_change(context: ToolContext, args: UndoChangeArgs) -> dict[str, object]:
    """묶음 하나를 되돌린다. 뒤에 같은 줄을 고친 묶음이 있으면 먼저 되돌릴 번호를 알려 준다.

    권한이 「읽기만」인 사람은 사람별(home.diners)만 바뀐 묶음만 되돌릴 수 있다.

    답의 `kept` 는 같은 이름의 장보기 줄이 이미 있어 되살리지 않고 있는 줄을 둔 이름이다(다른 도구의
    답에서는 늘 비어 있다)."""
    args.checked()
    try:
        saved = services.undo(context.principal, args.batch)
    except (NotFound, UndoBlocked) as error:
        error.fields = {"batch": [str(error)]}
        raise
    return _saved(saved)


@tool(name="update_home", scope=access.DINERS, args=UpdateHomeArgs)
def update_home(context: ToolContext, args: UpdateHomeArgs) -> dict[str, object]:
    """집 정보를 고친다. 보낸 칸만 바뀌고 목록은 전체를 바꾼다.

    권한이 「읽기만」인 사람은 `version` 과 `diners` 만 보낸다. 다른 칸이 하나라도 있으면 아무것도
    저장하지 않는다.

    `cannot_eat`·`dislikes` 는 모두의 것, `diners` 는 사람별(별명·못 먹는 것·먹어도 되는 것·싫어하는
    것)이다.
    `diners` 를 보내면 보내지 않은 사람은 지워진다. 한 사람만 고칠 때도 get_pantry 의 home.diners 를
    먼저 읽고, 고친 것을 합쳐 모든 사람을 보낸다. `diners` 를 아예 보내지 않으면 바꾸지 않는다.

    사람의 `can_eat` 을 보내지 않으면(null 도) 같은 별명의 저장된 값을 그대로 둔다. 같은 별명이
    없으면(새 사람, 별명을 바꾼 사람) 빈 목록이니, 별명을 바꿀 때는 `can_eat` 을 함께 보낸다.
    `[]` 를 보내면 비운다. 한 사람의 cannot_eat 과 can_eat 에 같은 글이 있으면 저장하지 않는다.

    말하는 사람의 별명을 모르면 여쭙는다. 「나」나 「짝」처럼 말하는 사람에 따라 달라지는 말은
    별명으로 저장하지 않는다 — 두 사람이 각자 AI 를 쓰면 누구인지 알 수 없다. 이미 그렇게 적힌
    별명은 시키지 않으면 바꾸지 않는다."""
    args.checked()
    diners = None
    if args.diners is not None:
        diners = [
            services.Diner(d.nickname, d.cannot_eat, d.dislikes, d.can_eat) for d in args.diners
        ]
    change = services.UpdateHome(
        args.version, args.name, args.people, args.cannot_eat, args.dislikes, args.tools, diners
    )
    try:
        saved = services.apply_changes(context.principal, [change])
    except (services.ChangesRejected, services.ChangesConflict) as error:
        _name_fields(error, error.problems, "")
        said = " / ".join(f"{p.field}: {p.reason}" for p in error.problems)
        for row in error.problems[0].rows:
            said += f" 지금 version: {row['version']}"
        error.args = (f"아무것도 저장하지 않았습니다. {said}",)
        raise
    return _saved(saved)
