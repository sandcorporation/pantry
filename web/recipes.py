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
from stock.kcal import per_serving
from stock.models import Recipe
from web import ingredient_rows, step_rows
from web.forms import RecipeForm, renew_key
from web.notices import SAVE_FAILED, tell
from web.refusal import edit_screen

EDIT_BUTTON = "edit-recipe"
type Lines = list[ingredient_rows.Line]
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
        "new_line": ingredient_rows.Line(),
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
    renew_key(form, error)
    if not error.fields:
        form.add_error(None, str(error))
        return
    for field, reasons in error.fields.items():
        # 순서의 틀린 곳은 줄의 칸에 붙인다(`step_rows.mark`).
        if "steps" in field.split("."):
            continue
        name = field.rsplit(".", 1)[-1]
        form.add_error(name if name in form.fields else None, reasons[0])


def _ingredients_text(lines: Sequence[ingredient_rows.Stored]) -> str:
    said = []
    for line in lines:
        kcal = "" if line.get("kcal") is None else f"{line['kcal']}kcal"
        said.append(" ".join(str(part) for part in (line["name"], line["amount"], kcal) if part))
    return ", ".join(said) or "없음"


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


def _clash(
    request: HttpRequest,
    recipe: Recipe,
    data: Mapping[str, Any],
    ingredients: Sequence[records.Ingredient],
    mine_steps: Sequence[steps.Stored],
) -> HttpResponse:
    # 저장하면 될 값(바꾼 줄의 옛 칼로리를 비운 뒤)으로 견준다.
    mine = [{"name": i.name, "amount": i.amount, "kcal": i.kcal} for i in ingredients]
    total = per_serving(mine, data["servings"])
    pairs = [
        ("이름", recipe.name, data["name"]),
        ("인분", f"{recipe.servings}인분", f"{data['servings']}인분"),
        ("1인분 칼로리", recipe.kcal.said or "없음", total.said or "없음"),
        ("재료", _ingredients_text(recipe.ingredients), _ingredients_text(mine)),
    ]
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


def _press_ingredient(post: QueryDict, lines: Lines) -> tuple[str, Focus] | None:
    """스크립트 없이 재료 줄을 더하고 뺀다. (줄 밖의 초점, 줄의 초점)."""
    if "add_row" in post:
        lines.append(ingredient_rows.Line())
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
@edit_screen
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
            "version": recipe.version,
            "request_key": uuid4().hex,
        }
        lines = [ingredient_rows.of_stored(line) for line in recipe.ingredients]
        rows = step_rows.from_steps(recipe.steps)
        return _page(request, recipe, _drawer(recipe.pk, RecipeForm(initial=initial), lines, rows))

    if request.POST.get("keep") == "theirs":
        tell(request, "가족이 고친 값을 그대로 뒀습니다.", focus=EDIT_BUTTON)
        return redirect("recipe", recipe.pk)
    lines = ingredient_rows.read(request.POST, recipe.ingredients)
    rows, sent = step_rows.read(request.POST, recipe.steps)
    # 스크립트 없이 줄을 더하고 빼고 옮긴다. 저장하지 않는다.
    pressed = _press_ingredient(request.POST, lines)
    if pressed is None and (focus := step_rows.press(request.POST, rows)) is not None:
        pressed = focus, ("", 0)
    if pressed is not None:
        form = RecipeForm(initial=request.POST.dict())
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
    form = RecipeForm(request.POST)
    bad_line = ingredient_rows.check(lines)
    status = 400
    if form.is_valid() and not bad_line:
        data = form.cleaned_data
        # 요청 키는 변경의 내용을 견주므로, 저장한 뒤 다시 보내도 같은 변경이어야 한다.
        ingredients = ingredient_rows.filled(lines, recipe.ingredients)
        change = records.UpdateRecipe(
            str(recipe.pk),
            data["version"] or 0,
            name=_as_held(data["name"], recipe.name),
            servings=data["servings"],
            ingredients=ingredients,
            steps=kept,
        )
        try:
            saved = services.apply_changes(principal, [change], request_key=data["request_key"])
        except services.ChangesConflict as error:
            if any(problem.field == "version" for problem in error.problems):
                # 틀린 칸이 있으면 그것부터 고친다. 다시 저장할 때 견준다.
                if not faults:
                    recipe = records.get_recipe(principal, recipe_id)
                    return _clash(request, recipe, data, ingredients, mine)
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
    # 재료는 순서보다 위라, 틀린 칼로리가 있으면 순서의 칸은 초점을 받지 않는다.
    rest = step_rows.mark(rows, faults, focus=not (form.first_error or bad_line))
    at = ("kcal", bad_line) if bad_line and not form.first_error else ("", 0)
    drawer = _drawer(recipe.pk, form, lines, rows, ingredient=at, step_faults=rest)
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
    except Conflict as error:
        tell(request, str(error), error=True)
        return redirect("recipe", recipe_id)
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True)
        return redirect("recipe", recipe_id)
    removed = saved.changes[0].before
    assert removed is not None
    tell(request, f"{removed['name']} 레시피를 지웠습니다.", undo=saved.batch)
    return redirect("recipes")
