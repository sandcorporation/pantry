"""식단 넣기와 요리 고치기: 레시피 골라 넣기, 레시피 상세의 「식단에 넣기」, 겹친 고침.

쓰기는 `stock.services.apply_changes` 를 부른다. 재료 줄은 `web/meal_lines.py`, 순서 줄은 레시피
고치기와 같은 `web/step_rows.py` 다. 보낸 폼은 먼저 적은 인분에 맞추고(`meal_lines.rescaled`)
읽는다.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from itertools import zip_longest
from typing import Any, cast
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import redirect
from django.urls import reverse
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET, require_http_methods
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import current_principal

from stock import meals, portion, records, services, steps
from stock.models import Amount, Meal, Recipe
from web import meal_lines, recipes, step_rows
from web import meals as pages
from web.forms import DATE_MISSING, key_after
from web.notices import NOTICE, SAVE_FAILED, tell
from web.refusal import edit_screen
from web.words import with_eul

EDIT_BUTTON = "edit-meal"
ADD_BUTTON = "add-meal"
PLAN_BUTTON = "plan-recipe"
GONE = "그 요리는 이미 해 먹었거나 지워졌습니다. 저장하지 않았습니다."
SLOTS = [(slot.value, slot.label) for slot in meals.SLOT_ORDER]
# 화면에 놓인 차례. 첫 틀린 칸에 초점을 둔다.
_ORDER = ("name", "planned_on", "slot", "servings")


@dataclass(slots=True)
class Form:
    """줄 밖의 칸. 적은 글 그대로다."""

    servings: str
    # 폼의 값이 몇 인분의 것인가.
    shown: str
    request_key: str
    when: str = "day"
    planned_on: str = ""
    slot: str = ""
    name: str = ""
    version: str = ""
    # 고를 때 본 레시피의 지문.
    seen: str = ""
    errors: dict[str, str] = field(default_factory=dict)
    failure: str = ""

    @property
    def first_error(self) -> str:
        return next((name for name in _ORDER if name in self.errors), "")


def _posted(post: QueryDict) -> Form:
    return Form(
        servings=post.get("servings", ""),
        shown=post.get("shown", ""),
        request_key=post.get("request_key", ""),
        when="any" if post.get("when") == "any" else "day",
        planned_on=post.get("date", ""),
        slot=post.get("slot", ""),
        name=post.get("name", ""),
        version=post.get("version", ""),
        seen=post.get("seen", ""),
    )


def _today() -> date:
    return localdate(now())


def _values(form: Form) -> tuple[int, date | None, str]:
    """(인분, 날짜, 끼니). 틀린 칸은 `form.errors` 에 적는다. 「언제든」은 날짜와 끼니를 비운다."""
    servings = meal_lines.servings_of(form.servings)
    if servings is None:
        sent = form.servings.strip()
        many = sent.isascii() and sent.isdigit() and sent.strip("0") != ""
        records.bounded_number(records.MAX_PEOPLE + 1 if many else 0, "servings", form.errors)
        servings = meal_lines.servings_of(form.shown) or 1
    if form.when == "any":
        return servings, None, ""
    try:
        planned_on = date.fromisoformat(form.planned_on)
    except ValueError:
        planned_on = None
        form.errors["planned_on"] = DATE_MISSING
    return servings, planned_on, form.slot


def _drawer(
    principal: Principal,
    form: Form,
    lines: list[meal_lines.Line],
    rows: list[step_rows.Row] | None,
    *,
    title: str,
    close: str,
    other: str = "",
    focus: str = "",
    step_faults: Sequence[str] = (),
    dirty: bool = False,
) -> dict[str, object]:
    """`rows` 가 None 이면 넣는 화면이다 — 재료와 순서를 고치지 않는다."""
    stock = services.list_stock(principal)
    servings = meal_lines.servings_of(form.servings) or meal_lines.servings_of(form.shown) or 1
    meal_lines.describe(lines, meal_lines.shelf_of(stock), servings)
    if rows is not None:
        meal_lines.notes(lines, rows, servings)
    data = {
        "rows": [
            [item.name, item.amount, None if item.count is None else str(item.count), item.unit]
            for item in stock
        ],
        "labels": {amount.value: str(amount.label) for amount in Amount},
    }
    bad = form.first_error
    in_lines = any(line.focus for line in lines)
    in_rows = any(row.focus for row in rows or ())
    return {
        "body": "web/_meal_form.html",
        "over_menu": True,
        "title": title,
        "close": close,
        "other": other,
        "focus_title": not (bad or focus or in_lines or in_rows),
        "bad": bad,
        "failure": form.failure,
        "form": form,
        "lines": lines,
        "editing": rows is not None,
        "new_line": meal_lines.Line("__key__", fresh=True, open=True),
        "rows": rows,
        "new_row": step_rows.Row("__key__"),
        "methods": steps.METHODS.values(),
        "method_names": list(steps.METHODS),
        "heats": steps.HEATS,
        "slots": SLOTS,
        "focus": focus,
        "step_faults": step_faults,
        "stock_names": sorted({item.name for item in stock}),
        "stock": data,
        "dirty": dirty,
    }


def _problems(form: Form, problems: Sequence[services.Problem]) -> None:
    for problem in problems:
        key = problem.field.split(".")[0]
        if key in (*_ORDER, "ingredients", "steps"):
            form.errors[key] = problem.reason
        else:
            form.failure = problem.reason


# ── 레시피 골라 넣기 ─────────────────────────────────────────────────────────


def _pick(
    request: HttpRequest, principal: Principal, *, failure: str = "", status: int = 200
) -> HttpResponse:
    drawer = {
        "body": "web/_meal_add_list.html",
        "over_menu": True,
        "focus_title": True,
        "title": "레시피 골라 넣기",
        "close": f"{reverse('meals')}#{ADD_BUTTON}",
        "recipes": records.list_recipes(principal),
        "failure": failure,
    }
    return _meals_page(request, principal, drawer, status)


def _meals_page(
    request: HttpRequest, principal: Principal, drawer: Mapping[str, object], status: int
) -> HttpResponse:
    context = {**pages._listed(principal), "drawer": drawer}
    return pages._render(request, "web/meals.html", context, status)


@login_required
@edit_screen
@require_GET
def add_list(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    return _pick(request, current_principal(request))


def _recipe_lines(principal: Principal, recipe: Recipe, servings: int) -> list[meal_lines.Line]:
    copied, _ = meals.from_recipe(recipe, services.list_stock(principal), servings)
    for line in copied:
        # 비례하지 못한 양도 레시피의 인분으로 적은 것이다. 이 바탕을 보고 화면이 확인을 청한다.
        line.setdefault("typed", {}).setdefault("amount", [recipe.servings, line["amount"]])
    return [meal_lines.from_stored(line, servings, str(at)) for at, line in enumerate(copied, 1)]


def _keep_choices(lines: list[meal_lines.Line], sent: Sequence[meal_lines.Line]) -> None:
    """바뀐 레시피에서 이름과 양의 바탕이 그대로인 줄은 고른 쓸 재고를 잇는다."""

    held = {_origin(line.read): line for line in sent}
    for line in lines:
        if (mine := held.get(_origin(line.read))) is None:
            continue
        for name in ("use_type", "use_name", "count", "unit", "left", "buy", "place", "keep_days"):
            setattr(line, name, getattr(mine, name))
        line.own = mine.own
        if "count" in mine.basis:
            line.basis["count"] = mine.basis["count"]


def _origin(read: str) -> str:
    """읽은 때의 이름과 양의 바탕."""
    try:
        name, amount, _ = json.loads(read)
    except ValueError, TypeError:
        return read
    return json.dumps([name, amount], ensure_ascii=False)


def _add_drawer(
    principal: Principal,
    recipe: Recipe,
    form: Form,
    lines: list[meal_lines.Line],
    *,
    from_recipe: bool,
    dirty: bool = False,
) -> dict[str, object]:
    close = (
        f"{reverse('recipe', args=[recipe.pk])}#{PLAN_BUTTON}"
        if from_recipe
        else f"{reverse('meals')}#{ADD_BUTTON}"
    )
    return _drawer(
        principal,
        form,
        lines,
        None,
        title=f"{recipe.name} 식단에 넣기",
        close=close,
        other=reverse("add-meal"),
        dirty=dirty,
    )


def _add(request: HttpRequest, recipe_id: int, *, from_recipe: bool) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        recipe = records.get_recipe(principal, recipe_id)
    except NotFound:
        if request.method == "POST":
            return _pick(request, principal, failure=meals.NO_RECIPE, status=409)
        if from_recipe:
            return recipes._gone(request)
        return _pick(request, principal, failure=meals.NO_RECIPE, status=404)

    def page(drawer: Mapping[str, object], status: int = 200) -> HttpResponse:
        if from_recipe:
            return recipes._page(request, recipe, drawer, status)
        return _meals_page(request, principal, drawer, status)

    if request.method == "GET":
        people = records.home_info(principal).people
        form = Form(
            servings=str(people),
            shown=str(people),
            request_key=uuid4().hex,
            planned_on=_today().isoformat(),
            seen=meals.recipe_digest(recipe),
        )
        lines = _recipe_lines(principal, recipe, people)
        return page(_add_drawer(principal, recipe, form, lines, from_recipe=from_recipe))

    post = meal_lines.rescaled(request.POST)
    form = _posted(post)
    servings, planned_on, slot = _values(form)
    lines = meal_lines.read(post)
    used = meal_lines.check(lines, servings)
    status = 400
    if not form.errors and not any(line.errors for line in lines):
        change = meals.AddMeal(
            recipe_id=recipe.pk,
            servings=servings,
            ingredients=[
                meals.MealIngredient(line.name.strip(), use=use, typed=meal_lines.typed(line))
                for line, use in used
            ],
            planned_on=planned_on,
            slot=slot,
            seen=form.seen,
        )
        try:
            saved = services.apply_changes(principal, [change], request_key=form.request_key)
        except services.ChangesConflict as error:
            status = 409
            if any(problem.field == "recipe_id" for problem in error.problems):
                try:
                    recipe = records.get_recipe(principal, recipe_id)
                except NotFound:
                    return _pick(request, principal, failure=meals.NO_RECIPE, status=409)
                fresh = _recipe_lines(principal, recipe, servings)
                _keep_choices(fresh, lines)
                lines = fresh
                form.shown = str(servings)
                form.seen = meals.recipe_digest(recipe)
                form.failure = meals.MOVED_RECIPE
            else:
                _problems(form, error.problems)
        except services.ChangesRejected as error:
            if any(problem.reason == meals.NO_RECIPE for problem in error.problems):
                return _pick(request, principal, failure=meals.NO_RECIPE, status=409)
            _problems(form, error.problems)
        except Conflict as error:
            form.failure, status = str(error), 409
            form.request_key = key_after(error, form.request_key)
        except DatabaseError:
            form.failure, status = SAVE_FAILED, 503
        else:
            meal = meals.get_meal(principal, int(str(saved.changes[0].id)))
            said = f"{with_eul(meal.name)} 식단에 넣었습니다. {pages._when_text(meal, _today())}"
            tell(request, said, undo=saved.batch, focus=NOTICE)
            return redirect("meals")
    drawer = _add_drawer(principal, recipe, form, lines, from_recipe=from_recipe, dirty=True)
    return page(drawer, status)


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def add(request: HttpRequest, recipe_id: int) -> HttpResponse:
    return _add(request, recipe_id, from_recipe=False)


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def plan(request: HttpRequest, recipe_id: int) -> HttpResponse:
    """레시피 상세의 「식단에 넣기」."""
    return _add(request, recipe_id, from_recipe=True)


# ── 요리 고치기 ──────────────────────────────────────────────────────────────


def _bare(held: Sequence[object]) -> list[steps.Stored]:
    """저장된 순서에서 `typed` 를 뺀 레시피의 순서 꼴."""
    return cast("list[steps.Stored]", portion.bare_steps(held))


def _step_rows(meal: Meal) -> list[step_rows.Row]:
    rows = step_rows.from_steps(_bare(meal.steps))
    for row, step in zip(rows, meal.steps, strict=True):
        held = step.get("ingredients", []) if isinstance(step, dict) else []
        row.bases = [
            json.dumps(
                line.get("typed", {}).get("amount") or [meal.servings, line["amount"]],
                ensure_ascii=False,
            )
            for line in held
        ]
    return rows


def _bases(rows: Sequence[step_rows.Row]) -> list[dict[str, object]]:
    """넣는 것마다 화면이 셈에 쓴 바탕(`UpdateMeal.step_bases`)."""
    said: list[dict[str, object]] = []
    for row in rows:
        lines: list[dict[str, object]] = []
        for name, amount, sent, _ in row.noted:
            if name.strip() and (basis := meal_lines.step_basis(sent)):
                typed = {"amount": basis}
                lines.append({"name": name.strip(), "amount": amount.strip(), "typed": typed})
        said.append({"ingredients": lines})
    return said


def _edit_drawer(
    principal: Principal,
    meal_id: int,
    form: Form,
    lines: list[meal_lines.Line],
    rows: list[step_rows.Row],
    **more: Any,
) -> dict[str, object]:
    return _drawer(
        principal,
        form,
        lines,
        rows,
        title="요리 고치기",
        close=f"{reverse('meal', args=[meal_id])}#{EDIT_BUTTON}",
        **more,
    )


def _use_text(line: Mapping[str, Any]) -> str:
    use = line.get("use") or meals.NOT_USED
    if use["type"] == "none":
        return f"{line['name']} 그대로"
    other = "" if use["name"] == line["name"] else f"({use['name']})"
    if use["type"] == "count":
        said = f"{use['count']}{use['unit']}"
    else:
        said = f"→ {Amount(use['left']).label}{' 사야 함' if use['buy'] else ''}"
    days = use.get("keep_days")
    kept = [use.get("place"), None if days is None else f"보관 {days}일"]
    return " · ".join(filter(None, [f"{line['name']}{other} {said}", *kept]))


def _mine_use(line: meal_lines.Line, use: meals.Use | None) -> dict[str, Any]:
    """비교 화면에 쓸 저장할 꼴. 처음 값을 서비스가 정할 줄은 「줄이지 않음」으로 보인다."""
    said: dict[str, Any] = {"type": "none"}
    if isinstance(use, meals.CountUse):
        count = portion.number_text(use.count)
        said = {"type": "count", "name": use.name, "count": count, "unit": use.unit}
    elif isinstance(use, meals.StateUse):
        said = {"type": "state", "name": use.name, "left": use.left, "buy": use.buy}
    if isinstance(use, meals.CountUse | meals.StateUse):
        said |= {"place": use.place, "keep_days": use.keep_days}
    return {"name": line.name.strip(), "use": said}


def _clash(
    request: HttpRequest,
    principal: Principal,
    meal: Meal,
    post: QueryDict,
    mine: meals.UpdateMeal,
    used: Sequence[tuple[meal_lines.Line, meals.Use | None]],
) -> HttpResponse:
    today = _today()
    sent = Meal(planned_on=mine.planned_on, slot=mine.slot or "")
    ingredients = [
        {"name": line.name.strip(), "amount": line.amount.strip(), "kcal": line.value}
        for line, _ in used
    ]
    pairs = [
        ("이름", meal.name, str(mine.name).strip()),
        ("날짜", pages._when_text(meal, today), pages._when_text(sent, today)),
        ("인분", f"{meal.servings}인분", f"{mine.servings}인분"),
        (
            "재료",
            recipes._ingredients_text(meal.ingredients),
            recipes._ingredients_text(ingredients),
        ),
        (
            "쓸 재고",
            ", ".join(map(_use_text, meal.ingredients)) or "없음",
            ", ".join(_use_text(_mine_use(line, use)) for line, use in used) or "없음",
        ),
    ]
    differences = [pair for pair in pairs if pair[1] != pair[2]]
    held = _bare(meal.steps)
    mine_steps = cast("Sequence[steps.Stored]", mine.steps or ())
    for number, (theirs, ours) in enumerate(zip_longest(held, mine_steps), 1):
        if theirs != ours:
            said = (recipes._step_text(theirs), recipes._step_text(ours))
            differences.append((f"{number}번째 순서", *said))
    if not differences:
        tell(request, "바뀐 것이 없습니다.", focus=NOTICE)
        return redirect("meal", meal.pk)
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다.
    carried = [
        (name, value)
        for name, values in post.lists()
        if name not in ("csrfmiddlewaretoken", "version", "request_key", "keep")
        for value in values
    ]
    carried += [("version", str(meal.version)), ("request_key", uuid4().hex)]
    drawer = {
        "body": "web/_stock_clash.html",
        "over_menu": True,
        "ask": True,
        "focus_title": True,
        "title": "다른 사람이 먼저 고쳤습니다",
        "close": f"{reverse('meal', args=[meal.pk])}#{EDIT_BUTTON}",
        "item_name": meal.name,
        "differences": differences,
        "carried": carried,
    }
    return pages._page(request, principal, meal, drawer, 409)


def _not_saved(request: HttpRequest) -> HttpResponse:
    tell(request, GONE, error=True)
    return redirect("meals")


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def edit(request: HttpRequest, meal_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        meal = meals.get_meal(principal, meal_id)
    except NotFound:
        return pages._gone(request) if request.method == "GET" else _not_saved(request)
    if request.method == "GET":
        if meal.status != Meal.Status.LEFT:
            tell(request, meals.DONE, error=True)
            return redirect("meal", meal.pk)
        form = Form(
            servings=str(meal.servings),
            shown=str(meal.servings),
            request_key=uuid4().hex,
            when="day" if meal.planned_on else "any",
            planned_on=(meal.planned_on or _today()).isoformat(),
            slot=meal.slot,
            name=meal.name,
            version=str(meal.version),
        )
        lines = [
            meal_lines.from_stored(line, meal.servings, str(at))
            for at, line in enumerate(meal.ingredients, 1)
        ]
        drawer = _edit_drawer(principal, meal.pk, form, lines, _step_rows(meal))
        return pages._page(request, principal, meal, drawer)

    if request.POST.get("keep") == "theirs":
        tell(request, "가족이 고친 값을 그대로 뒀습니다.", focus=NOTICE)
        return redirect("meal", meal.pk)
    post = meal_lines.rescaled(request.POST)
    form = _posted(post)
    # 지금 요리를 내 인분으로 맞춘 것. 손대지 않은 순서를 가르고, 줄바꿈만 다른 글을 되돌린다.
    at = meal_lines.servings_of(form.servings) or meal.servings
    held_lines, held_steps = portion.rescaled(meal.ingredients, meal.steps, meal.servings, at)
    bare = _bare(held_steps)
    lines = meal_lines.read(post)
    rows, sent = step_rows.read(post, bare)

    # 스크립트 없이 줄을 더하고 빼고 옮긴다. 저장하지 않는다.
    pressed = meal_lines.press(post, lines)
    if pressed is None:
        pressed = step_rows.press(post, rows)
    if pressed is not None:
        drawer = _edit_drawer(principal, meal.pk, form, lines, rows, focus=pressed, dirty=True)
        return pages._page(request, principal, meal, drawer)

    servings, planned_on, slot = _values(form)
    name = records.required_text(form.name, "name", "이름을", form.errors)
    used = meal_lines.check(lines, servings)
    kept: Sequence[object] | None = sent
    faults: list[steps.Fault] = []
    if sent is not None and sent != bare:
        checked = steps.check(sent, by_ai=False)
        faults = checked.faults
        kept = sent if faults else checked.steps
    bad_line = any(line.errors for line in lines)
    status = 400
    if not form.errors and not bad_line:
        ingredients = []
        for number, (line, use) in enumerate(used):
            old: Mapping[str, Any] = held_lines[number] if number < len(held_lines) else {}
            ingredients.append(
                meals.MealIngredient(
                    recipes._as_held(line.name.strip(), str(old.get("name", ""))),
                    recipes._as_held(line.amount.strip(), str(old.get("amount", ""))),
                    kcal=line.value,
                    no_kcal=line.value is None,
                    use=use,
                    typed=meal_lines.typed(line),
                )
            )
        change = meals.UpdateMeal(
            str(meal.pk),
            int(form.version) if form.version.isdecimal() and len(form.version) < 19 else 0,
            name=recipes._as_held(name, meal.name),
            servings=servings,
            ingredients=ingredients,
            steps=kept,
            planned_on=planned_on,
            slot=slot,
            anytime=planned_on is None,
            step_bases=_bases(rows),
        )
        try:
            saved = services.apply_changes(principal, [change], request_key=form.request_key)
        except services.ChangesConflict as error:
            moved = {problem.field for problem in error.problems}
            if "status" in moved:
                return _not_saved(request)
            status = 409
            if "version" in moved:
                # 틀린 칸이 있으면 그것부터 고친다. 다시 저장할 때 견준다.
                if not faults:
                    try:
                        meal = meals.get_meal(principal, meal_id)
                    except NotFound:
                        return _not_saved(request)
                    return _clash(request, principal, meal, post, change, used)
                status = 400
            else:
                _problems(form, error.problems)
        except services.ChangesRejected as error:
            if any(problem.field == "id" for problem in error.problems):
                return _not_saved(request)
            _problems(form, error.problems)
        except Conflict as error:
            form.failure, status = str(error), 409
            form.request_key = key_after(error, form.request_key)
        except DatabaseError:
            form.failure, status = SAVE_FAILED, 503
        else:
            if saved.batch is None:
                tell(request, "바뀐 것이 없습니다.", focus=NOTICE)
            else:
                said = f"{change.name} 식단을 고쳤습니다."
                tell(request, said, undo=saved.batch, focus=NOTICE)
            return redirect("meal", meal.pk)
    rest = step_rows.mark(rows, faults, focus=not (form.first_error or bad_line))
    drawer = _edit_drawer(principal, meal.pk, form, lines, rows, step_faults=rest, dirty=True)
    return pages._page(request, principal, meal, drawer, status)
