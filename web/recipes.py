"""레시피 화면: 목록, 하나, 고치기 서랍, 겹친 고침, 지우기.

쓰기는 `stock.services.apply_changes` 를 부른다. 규칙은 서비스가 본다."""

from collections.abc import Mapping, Sequence
from itertools import zip_longest
from typing import Any
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.perm.check import current_principal

from stock import records, services, steps
from stock.models import Recipe
from web import step_rows
from web.forms import RecipeForm
from web.notices import SAVE_FAILED, tell

EDIT_BUTTON = "edit-recipe"
KCAL = "kcal_per_serving"
type Lines = list[tuple[str, str]]
# 초점을 받을 (칸이나 단추, 몇 번째 줄).
type Focus = tuple[str, int]


def _render(
    request: HttpRequest, template: str, context: Mapping[str, object], status: int = 200
) -> HttpResponse:
    shared = {"current": "recipes", "home": current_tenant()}
    return render(request, template, {**shared, **context}, status=status)


def _gone(request: HttpRequest) -> HttpResponse:
    return _render(request, "web/recipe.html", {"recipe": None}, 404)


def _page(
    request: HttpRequest,
    recipe: Recipe,
    drawer: Mapping[str, object] | None = None,
    status: int = 200,
) -> HttpResponse:
    context = {
        "recipe": recipe,
        "steps": [steps.shown(step) for step in recipe.steps],
        "drawer": drawer,
        "request_key": uuid4().hex,
    }
    return _render(request, "web/recipe.html", context, status)


@require_GET
@login_required
def index(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    recipes = records.list_recipes(current_principal(request))
    return _render(request, "web/recipes.html", {"recipes": recipes})


@require_GET
@login_required
def detail(request: HttpRequest, recipe_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    try:
        recipe = records.get_recipe(current_principal(request), recipe_id)
    except NotFound:
        return _gone(request)
    return _page(request, recipe)


def _lines(request: HttpRequest) -> Lines:
    names = request.POST.getlist("ingredient_name")
    amounts = request.POST.getlist("ingredient_amount")
    return list(zip(names, amounts, strict=False))


def _drawer(
    recipe_id: int,
    form: RecipeForm,
    lines: Lines,
    rows: Sequence[step_rows.Row],
    *,
    focus: str = "",
    ingredient: Focus = ("", 0),
    step_faults: Sequence[str] = (),
) -> dict[str, object]:
    bad = form.first_error
    in_rows = any(row.focus for row in rows)
    return {
        "body": "web/_recipe_form.html",
        "focus_title": not (bad or focus or ingredient[0] or in_rows),
        "title": "레시피 고치기",
        "action": reverse("save-recipe", args=[recipe_id]),
        "close": f"{reverse('recipe', args=[recipe_id])}#{EDIT_BUTTON}",
        "form": form,
        "lines": lines,
        "ingredient_focus": ingredient[0],
        "ingredient_line": ingredient[1],
        "rows": rows,
        "new_row": step_rows.Row("__key__"),
        "methods": steps.METHODS.values(),
        "method_names": list(steps.METHODS),
        "heats": steps.HEATS,
        "focus": focus,
        "step_faults": step_faults,
        "failure": " ".join(str(reason) for reason in form.non_field_errors()),
    }


def _reject(form: RecipeForm, error: Conflict | services.ChangesRejected) -> None:
    if not error.fields:
        form.add_error(None, str(error))
        return
    for field, reasons in error.fields.items():
        # 순서의 틀린 곳은 줄의 칸에 붙인다(`step_rows.mark`).
        if "steps" in field.split("."):
            continue
        name = field.rsplit(".", 1)[-1]
        form.add_error(name if name in form.fields else None, reasons[0])


def _amounts_text(lines: Sequence[tuple[str, str]]) -> str:
    return ", ".join(f"{name} {amount}".strip() for name, amount in lines) or "없음"


def _step_text(step: steps.Stored | None) -> str:
    """비교 화면의 순서 한 줄. 적은 칸을 줄마다."""
    if step is None:
        return "없음"
    shown = steps.shown(step)
    said = [
        shown.heading,
        f"넣는 것: {', '.join(shown.ingredients)}" if shown.ingredients else "",
        shown.text,
        f"끝낼 상태: {shown.until}" if shown.until else "",
    ]
    return "\n".join(line for line in said if line)


def _kcal_text(kcal: int | None) -> str:
    return "없음" if kcal is None else f"약 {kcal}kcal"


def _clash(
    request: HttpRequest,
    recipe: Recipe,
    data: Mapping[str, Any],
    lines: Lines,
    mine_steps: Sequence[steps.Stored],
) -> HttpResponse:
    theirs = [(line["name"], line["amount"]) for line in recipe.ingredients]
    mine = [(name.strip(), amount.strip()) for name, amount in lines]
    pairs = [
        ("이름", recipe.name, data["name"]),
        ("인분", f"{recipe.servings}인분", f"{data['servings']}인분"),
        ("재료", _amounts_text(theirs), _amounts_text(mine)),
    ]
    # 칸이 없던 화면에서 온 저장은 저장된 값을 남기므로 견주지 않는다.
    if KCAL in request.POST:
        held_kcal = _kcal_text(recipe.kcal_per_serving)
        pairs.insert(2, ("1인분 칼로리", held_kcal, _kcal_text(data[KCAL])))
    differences = [pair for pair in pairs if pair[1] != pair[2]]
    for number, (held, sent) in enumerate(zip_longest(recipe.steps, mine_steps), 1):
        if held != sent:
            differences.append((f"{number}번째 순서", _step_text(held), _step_text(sent)))
    if not differences:
        tell(request, "바뀐 것이 없습니다.", focus=EDIT_BUTTON)
        return redirect("recipe", recipe.pk)
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다.
    carried = [
        (name, value)
        for name, values in request.POST.lists()
        if name not in ("csrfmiddlewaretoken", "version", "request_key", "keep")
        for value in values
    ]
    carried += [("version", str(recipe.version)), ("request_key", uuid4().hex)]
    drawer = {
        "body": "web/_stock_clash.html",
        "focus_title": True,
        "title": "다른 사람이 먼저 고쳤습니다",
        "action": reverse("save-recipe", args=[recipe.pk]),
        "close": f"{reverse('recipe', args=[recipe.pk])}#{EDIT_BUTTON}",
        "item_name": recipe.name,
        "differences": differences,
        "carried": carried,
    }
    return _page(request, recipe, drawer, 409)


def _as_held(sent: str, held: str) -> str:
    """입력 칸이 지운 줄바꿈만 다르면 저장된 값이다."""
    return held if step_rows.one_line(sent) == step_rows.one_line(held) else sent


def _ingredients(lines: Lines, recipe: Recipe) -> list[records.Ingredient]:
    held = [(line["name"], line["amount"]) for line in recipe.ingredients]
    if [tuple(map(step_rows.one_line, line)) for line in lines] == [
        tuple(map(step_rows.one_line, line)) for line in held
    ]:
        lines = held
    return [records.Ingredient(*line) for line in lines]


def _press_ingredient(post: QueryDict, lines: Lines) -> tuple[str, Focus] | None:
    """스크립트 없이 재료 줄을 더하고 뺀다. (줄 밖의 초점, 줄의 초점)."""
    if "add_row" in post:
        lines.append(("", ""))
        return "", ("name", len(lines))
    if "del_row" not in post:
        return None
    number = str(post["del_row"])
    lines[:] = [line for index, line in enumerate(lines, 1) if str(index) != number]
    if not lines or not number.isdecimal():
        return "add_row", ("", 0)
    return "", ("del", min(int(number[:4]), len(lines)))


@require_http_methods(["GET", "POST"])
@login_required
def edit(request: HttpRequest, recipe_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        recipe = records.get_recipe(principal, recipe_id)
    except NotFound:
        return _gone(request)
    if request.method == "GET":
        initial = {
            "name": recipe.name,
            "servings": recipe.servings,
            KCAL: recipe.kcal_per_serving,
            "version": recipe.version,
            "request_key": uuid4().hex,
        }
        lines = [(line["name"], line["amount"]) for line in recipe.ingredients]
        rows = step_rows.from_steps(recipe.steps)
        return _page(request, recipe, _drawer(recipe.pk, RecipeForm(initial=initial), lines, rows))

    if request.POST.get("keep") == "theirs":
        tell(request, "가족이 고친 값을 그대로 뒀습니다.", focus=EDIT_BUTTON)
        return redirect("recipe", recipe.pk)
    # 배포 전에 연 화면에는 칼로리 칸이 없다. 그 저장은 저장된 값을 남기고, 다시 그리는 서랍에는
    # 그 값을 채운다 — 빈 칸으로 그리면 다음 저장이 지운다.
    post = request.POST.copy()
    if KCAL not in request.POST:
        post[KCAL] = "" if recipe.kcal_per_serving is None else str(recipe.kcal_per_serving)
    lines = _lines(request)
    rows, sent = step_rows.read(request.POST, recipe.steps)
    # 스크립트 없이 줄을 더하고 빼고 옮긴다. 저장하지 않는다.
    pressed = _press_ingredient(request.POST, lines)
    if pressed is None and (focus := step_rows.press(request.POST, rows)) is not None:
        pressed = focus, ("", 0)
    if pressed is not None:
        form = RecipeForm(initial=post.dict())
        drawer = _drawer(recipe.pk, form, lines, rows, focus=pressed[0], ingredient=pressed[1])
        return _page(request, recipe, drawer)

    # 저장할 순서. 손대지 않은 순서는 지금 검사에 걸리는 옛 값이 있어도 그대로 보낸다.
    kept: Sequence[object] | None = sent
    mine: Sequence[steps.Stored] = recipe.steps
    faults: list[steps.Fault] = []
    if sent is not None and sent != list(recipe.steps):
        checked = steps.check(sent, by_ai=False)
        mine, faults = checked.steps, checked.faults
        kept = sent if faults else mine
    form = RecipeForm(post)
    status = 400
    if form.is_valid():
        data = form.cleaned_data
        # 요청 키는 변경의 내용을 견주므로, 저장한 뒤 다시 보내도 같은 변경이어야 한다.
        # 두 칸이 다 빈 줄은 뺀다.
        filled = [(name.strip(), amount.strip()) for name, amount in lines]
        change = records.UpdateRecipe(
            str(recipe.pk),
            data["version"] or 0,
            name=_as_held(data["name"], recipe.name),
            servings=data["servings"],
            ingredients=_ingredients([line for line in filled if any(line)], recipe),
            steps=kept,
            kcal_per_serving=data[KCAL] if KCAL in request.POST else None,
            no_kcal=KCAL in request.POST and data[KCAL] is None,
        )
        try:
            saved = services.apply_changes(principal, [change], request_key=data["request_key"])
        except services.ChangesConflict as error:
            if any(problem.field == "version" for problem in error.problems):
                # 틀린 칸이 있으면 그것부터 고친다. 다시 저장할 때 견준다.
                if not faults:
                    recipe = records.get_recipe(principal, recipe_id)
                    return _clash(request, recipe, data, lines, mine)
            else:
                _reject(form, error)
                status = 409
        except services.ChangesRejected as error:
            if any(problem.field == "id" for problem in error.problems):
                return _gone(request)
            _reject(form, error)
        except Conflict as error:
            _reject(form, error)
            status = 409
        except DatabaseError:
            form.add_error(None, SAVE_FAILED)
            status = 503
        else:
            if saved.batch is None:
                tell(request, "바뀐 것이 없습니다.", focus=EDIT_BUTTON)
            else:
                name = next(row for row in saved.changes if row.after is not None).after
                assert name is not None
                tell(
                    request,
                    f"{name['name']} 레시피를 고쳤습니다.",
                    undo=saved.batch,
                    focus=EDIT_BUTTON,
                )
            return redirect("recipe", recipe.pk)
    rest = step_rows.mark(rows, faults, focus=not form.first_error)
    drawer = _drawer(recipe.pk, form, lines, rows, step_faults=rest)
    return _page(request, recipe, drawer, status)


@require_POST
@login_required
def delete(request: HttpRequest, recipe_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    version = request.POST.get("version", "")
    change = records.RemoveRecipe(str(recipe_id), int(version) if version.isdecimal() else 0)
    try:
        saved = services.apply_changes(
            current_principal(request), [change], request_key=request.POST.get("request_key", "")
        )
    except services.ChangesConflict:
        tell(request, "다른 사람이 먼저 고쳤습니다. 다시 확인해 주세요.", error=True)
        return redirect("recipe", recipe_id)
    except services.ChangesRejected:
        return _gone(request)
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True)
        return redirect("recipe", recipe_id)
    removed = saved.changes[0].before
    assert removed is not None
    tell(request, f"{removed['name']} 레시피를 지웠습니다.", undo=saved.batch)
    return redirect("recipes")
