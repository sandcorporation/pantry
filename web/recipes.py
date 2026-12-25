"""레시피 화면: 목록, 하나, 고치기 서랍, 겹친 고침, 지우기.

쓰기는 `stock.services.apply_changes` 를 부른다. 규칙은 서비스가 본다."""

from collections.abc import Mapping, Sequence
from typing import Any
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.perm.check import current_principal

from stock import records, services, steps
from stock.models import Recipe
from web.forms import RecipeForm
from web.notices import SAVE_FAILED, tell

EDIT_BUTTON = "edit-recipe"
type Lines = list[tuple[str, str]]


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
    recipe_id: int, form: RecipeForm, lines: Lines, *, focus: str = ""
) -> dict[str, object]:
    bad = form.first_error
    return {
        "body": "web/_recipe_form.html",
        "focus_title": not bad and not focus,
        "title": "레시피 고치기",
        "close": f"{reverse('recipe', args=[recipe_id])}#{EDIT_BUTTON}",
        "form": form,
        "lines": lines,
        "focus_line": focus,
        "failure": " ".join(str(reason) for reason in form.non_field_errors()),
    }


def _reject(form: RecipeForm, error: Conflict | services.ChangesRejected) -> None:
    if not error.fields:
        form.add_error(None, str(error))
        return
    for field, reasons in error.fields.items():
        name = field.rsplit(".", 1)[-1]
        form.add_error(name if name in form.fields else None, reasons[0])


def _steps(text: str) -> list[str]:
    return [line.strip() for line in text.splitlines() if line.strip()]


def _amounts_text(lines: Sequence[tuple[str, str]]) -> str:
    return ", ".join(f"{name} {amount}".strip() for name, amount in lines) or "없음"


def _clash(
    request: HttpRequest, recipe: Recipe, data: Mapping[str, Any], lines: Lines
) -> HttpResponse:
    theirs = [(line["name"], line["amount"]) for line in recipe.ingredients]
    mine = [(name.strip(), amount.strip()) for name, amount in lines]
    pairs = [
        ("이름", recipe.name, data["name"]),
        ("인분", f"{recipe.servings}인분", f"{data['servings']}인분"),
        ("재료", _amounts_text(theirs), _amounts_text(mine)),
        ("순서", " / ".join(recipe.steps) or "없음", " / ".join(_steps(data["steps"])) or "없음"),
    ]
    differences = [pair for pair in pairs if pair[1] != pair[2]]
    if not differences:
        tell(request, "바뀐 것이 없습니다.", focus=EDIT_BUTTON)
        return redirect("recipe", recipe.pk)
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다.
    carried = [
        (name, value)
        for name in ("name", "servings", "steps", "ingredient_name", "ingredient_amount")
        for value in request.POST.getlist(name)
    ]
    carried += [("version", str(recipe.version)), ("request_key", uuid4().hex)]
    drawer = {
        "body": "web/_stock_clash.html",
        "focus_title": True,
        "title": "다른 사람이 먼저 고쳤습니다",
        "close": f"{reverse('recipe', args=[recipe.pk])}#{EDIT_BUTTON}",
        "item_name": recipe.name,
        "differences": differences,
        "carried": carried,
    }
    return _page(request, recipe, drawer, 409)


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
            "steps": "\n".join(recipe.steps),
            "version": recipe.version,
            "request_key": uuid4().hex,
        }
        lines = [(line["name"], line["amount"]) for line in recipe.ingredients]
        return _page(request, recipe, _drawer(recipe.pk, RecipeForm(initial=initial), lines))

    if request.POST.get("keep") == "theirs":
        tell(request, "가족이 고친 값을 그대로 뒀습니다.", focus=EDIT_BUTTON)
        return redirect("recipe", recipe.pk)
    lines = _lines(request)
    # 스크립트 없이 재료 줄을 더하고 뺀다. 저장하지 않는다.
    if "add_row" in request.POST or "del_row" in request.POST:
        focus = ""
        if "add_row" in request.POST:
            lines.append(("", ""))
            focus = str(len(lines))
        else:
            index = request.POST["del_row"]
            lines = [line for number, line in enumerate(lines, 1) if str(number) != index]
        form = RecipeForm(initial=request.POST.dict())
        return _page(request, recipe, _drawer(recipe.pk, form, lines, focus=focus))

    form = RecipeForm(request.POST)
    status = 400
    if form.is_valid():
        data = form.cleaned_data
        change = records.UpdateRecipe(
            str(recipe.pk),
            data["version"] or 0,
            name=data["name"],
            servings=data["servings"],
            # 두 칸이 다 빈 줄은 뺀다.
            ingredients=[
                records.Ingredient(name, amount)
                for name, amount in lines
                if name.strip() or amount.strip()
            ],
            steps=_steps(data["steps"]),
        )
        try:
            saved = services.apply_changes(principal, [change], request_key=data["request_key"])
        except services.ChangesConflict as error:
            if any(problem.field == "version" for problem in error.problems):
                recipe = records.get_recipe(principal, recipe_id)
                return _clash(request, recipe, data, lines)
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
    return _page(request, recipe, _drawer(recipe.pk, form, lines), status)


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
