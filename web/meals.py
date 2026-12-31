"""식단 화면: 목록, 요리 하나, 지우기, 언제든으로 옮기기, 레시피에도 저장.

쓰기는 `stock.services.apply_changes` 를 부른다.
요리와 모자란 재료의 셈은 `stock.meal_shopping` 에서 한 번에 읽는다.
"""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal
from itertools import groupby
from typing import Any
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import current_principal

from stock import completion, meal_shopping, meals, records, services, shortage, steps
from stock.batches import Saved
from stock.models import Amount, Meal
from stock.portion import number_text
from web.notices import SAVE_FAILED, tell
from web.refusal import edit_screen
from web.words import with_eul

SAVE_BUTTON = "save-recipe"
CHANGED_ELSEWHERE = "다른 사람이 먼저 고쳤습니다. 다시 확인해 주세요."
# 시안의 말. 서비스의 거절은 AI 에게도 하는 말이라 화면에는 이 글을 쓴다.
CONFIRM_RECIPE = (
    "식단에 넣은 뒤 이 레시피가 바뀌었습니다. 바꾸면 지금 레시피의 내용이 이 요리의 내용이 됩니다."
)
WEEKDAYS = "월화수목금토일"
# 말을 붙이지 않는 「줄이지 않음」 재료.
SILENT = "물"


def _render(
    request: HttpRequest, template: str, context: Mapping[str, object], status: int = 200
) -> HttpResponse:
    shared = {"current": "meals", "home": current_tenant()}
    return render(request, template, {**shared, **context}, status=status)


def _gone(request: HttpRequest) -> HttpResponse:
    """없는 번호와 다른 집의 번호는 같은 답이다."""
    return _render(request, "web/meal.html", {"meal": None}, 404)


# ── 날짜의 글 ────────────────────────────────────────────────────────────────


def _day_text(day: date, today: date) -> str:
    """「1월 4일 (월)」. 올해가 아니면 연도를 붙인다."""
    year = "" if day.year == today.year else f"{day.year}년 "
    return f"{year}{day.month}월 {day.day}일 ({WEEKDAYS[day.weekday()]})"


def _when_text(meal: Meal, today: date) -> str:
    if meal.planned_on is None:
        return "언제든"
    return " ".join(part for part in (_day_text(meal.planned_on, today), meal.slot) if part)


# ── 목록 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Row:
    meal: Meal
    missing: int
    checking: int
    when: str
    # 폼마다 다른 요청 키.
    later_key: str = field(default_factory=lambda: uuid4().hex)
    delete_key: str = field(default_factory=lambda: uuid4().hex)

    @property
    def anchor(self) -> str:
        return f"meal-{self.meal.pk}"


@dataclass(frozen=True)
class Slot:
    name: str
    rows: Sequence[Row]


@dataclass(frozen=True)
class Day:
    title: str
    count: int
    slots: Sequence[Slot]


def _day(day: date, rows: Sequence[Row], today: date) -> Day:
    near = {today: "오늘 · ", today + timedelta(days=1): "내일 · "}.get(day, "")
    slots = [Slot(slot, list(held)) for slot, held in groupby(rows, lambda row: row.meal.slot)]
    return Day(near + _day_text(day, today), len(rows), slots)


def _listed(principal: Principal) -> dict[str, object]:
    listed, tally = meal_shopping.left_with_tally(principal)
    if not listed:
        return {"total": 0, "has_recipes": bool(records.list_recipes(principal))}
    today = localdate(now())
    past: list[Row] = []
    anytime: list[Row] = []
    dated: list[Row] = []
    for meal in listed:
        row = Row(
            meal,
            tally.missing(meal.pk),
            sum(usage.state == shortage.State.CHECK for usage in tally.meals[meal.pk]),
            _when_text(meal, today),
        )
        if meal.planned_on is None:
            anytime.append(row)
        else:
            (past if meal.planned_on < today else dated).append(row)
    days = [
        _day(day, list(rows), today)
        for day, rows in groupby(dated, lambda row: row.meal.planned_on)
        if day is not None
    ]
    return {"total": len(listed), "past": past, "days": days, "anytime": anytime}


@require_GET
@login_required
def index(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    return _render(request, "web/meals.html", _listed(current_principal(request)))


# ── 요리 하나 ────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Stocked:
    """재료 아래 한 줄: 쓸 재고, 지금 재고, 먼저 쓸 요리, 표시."""

    name: str = ""
    count: str = ""
    left: str = ""
    now: str = ""
    before: str = ""
    marks: Sequence[tuple[str, str]] = ()


@dataclass(frozen=True)
class Line:
    name: str
    amount: str
    kcal: int | None
    stocked: Stocked | None = None


def _before(usage: shortage.Usage) -> str:
    """「두부찌개에 1모 쓸 예정」. 셋부터는 「외 N개」."""
    if not usage.before:
        return ""
    said = [f"{x.meal}에 {number_text(x.count)}{usage.unit}" for x in usage.before[:2]]
    more = f" 외 {len(usage.before) - 2}개" if len(usage.before) > 2 else ""
    return f"{', '.join(said)}{more} 쓸 예정"


def _stocked(line: Mapping[str, Any], usage: shortage.Usage) -> Stocked | None:
    held = shortage.held_text(usage.held)
    use = line.get("use")
    if usage.state == shortage.State.UNUSED:
        if line["name"] == SILENT:
            return None
        said = f"재고 {held} · 그대로 둠" if usage.held else "재고에 없음 · 장보기에 안 넣음"
        return Stocked(now=said)
    assert use is not None
    counted = use["type"] == "count"
    count = f"{number_text(Decimal(use['count']))}{use['unit']}" if counted else ""
    left = "" if counted else str(Amount(use["left"]).label)
    if usage.state == shortage.State.CHECK:
        now_text = f"{held} 있음 · {count} 필요"
    elif usage.held:
        now_text = f"지금 {held}"
    else:
        keeps = not counted and not use["buy"]
        now_text = "재고에 없음 · 장보기에 안 넣음" if keeps else "재고에 없음"
    marks: list[tuple[str, str]] = []
    if usage.state == shortage.State.UNCOUNTABLE:
        marks.append(("neutral", "개수를 셀 수 없음"))
    elif usage.state == shortage.State.CHECK:
        marks.append(("neutral", "확인"))
    elif usage.state == shortage.State.SHORT:
        assert usage.short is not None
        marks.append(("warning", f"모자람 {number_text(usage.short)}{usage.unit}"))
    elif usage.state == shortage.State.TO_BUY:
        marks.append(("warning", "사야 함"))
    return Stocked(usage.name, count, left, now_text, _before(usage), marks)


def _lines(meal: Meal, usages: Sequence[shortage.Usage] | None = None) -> list[Line]:
    """`usages` 는 `meal` 과 같은 읽기에서 낸 것. 없으면(완료한 요리) 지금 재고의 말이 없다."""
    said: Sequence[shortage.Usage | None] = usages or [None] * len(meal.ingredients)
    return [
        Line(
            line["name"],
            line["amount"],
            line.get("kcal"),
            None if usage is None else _stocked(line, usage),
        )
        for line, usage in zip(meal.ingredients, said, strict=True)
    ]


def _page(
    request: HttpRequest,
    principal: Principal,
    meal: Meal,
    drawer: Mapping[str, object] | None = None,
    status: int = 200,
) -> HttpResponse:
    # 화면은 셈과 같은 읽기의 요리를 쓴다 — 받은 요리는 그사이 바뀌었거나 지워졌을 수 있다.
    try:
        meal, usages = meal_shopping.meal_with_usages(principal, meal.pk)
    except NotFound:
        return _gone(request)
    context = {
        "meal": meal,
        "left": meal.status == Meal.Status.LEFT,
        "when": _when_text(meal, localdate(now())),
        "recipe": meals.source_recipe(principal, meal),
        "lines": _lines(meal, usages),
        "steps": [steps.shown(step) for step in meal.steps],
        "drawer": drawer,
        "request_key": uuid4().hex,
        "cook": completion.cooks_of_meals(principal, [meal]).get(meal.pk),
    }
    return _render(request, "web/meal.html", context, status)


@require_GET
@login_required
def detail(request: HttpRequest, meal_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        meal = meals.get_meal(principal, meal_id)
    except NotFound:
        return _gone(request)
    return _page(request, principal, meal)


# ── 지우기 · 언제든으로 ──────────────────────────────────────────────────────


def _version(request: HttpRequest, key: str = "version") -> int:
    sent = request.POST.get(key, "")
    return int(sent) if sent.isascii() and sent.isdigit() and len(sent) < 19 else 0


def _missing(error: services.ChangesRejected) -> bool:
    return any(problem.field == "id" for problem in error.problems)


def _change_left(
    request: HttpRequest, meal_id: int, change: meals.RemoveMeal | meals.UpdateMeal
) -> Saved | HttpResponse:
    """남음 상태 요리의 저장. 못 했으면 까닭을 알리고 지금 것으로 보낸다."""
    try:
        return services.apply_changes(
            current_principal(request), [change], request_key=request.POST.get("request_key", "")
        )
    except services.ChangesConflict as error:
        done = any(problem.field == "status" for problem in error.problems)
        tell(request, meals.DONE if done else CHANGED_ELSEWHERE, error=True)
    except services.ChangesRejected as error:
        if _missing(error):
            return _gone(request)
        tell(request, str(error), error=True)
    except Conflict as error:
        tell(request, str(error), error=True)
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True)
    return redirect("meal", meal_id)


@require_POST
@login_required
@edit_screen
def delete(request: HttpRequest, meal_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    saved = _change_left(request, meal_id, meals.RemoveMeal(str(meal_id), _version(request)))
    if isinstance(saved, HttpResponse):
        return saved
    removed = saved.changes[0].before
    assert removed is not None
    tell(request, f"{with_eul(str(removed['name']))} 식단에서 지웠습니다.", undo=saved.batch)
    return redirect("meals")


@require_POST
@login_required
@edit_screen
def anytime(request: HttpRequest, meal_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    change = meals.UpdateMeal(str(meal_id), _version(request), anytime=True)
    saved = _change_left(request, meal_id, change)
    if isinstance(saved, HttpResponse):
        return saved
    if saved.batch is None:
        tell(request, "바뀐 것이 없습니다.")
    else:
        moved = saved.changes[0].after
        assert moved is not None
        text = f"{with_eul(str(moved['name']))} 언제든으로 옮겼습니다."
        tell(request, text, undo=saved.batch, focus=f"meal-{meal_id}")
    return redirect("meals")


# ── 레시피에도 저장 ──────────────────────────────────────────────────────────


@dataclass(frozen=True)
class SaveForm:
    name: str
    version: int
    # 바뀐 레시피를 보고 다시 누를 때 보내는 그 레시피의 버전.
    confirmed: int | None = None
    name_error: str = ""
    failure: str = ""


@dataclass(frozen=True)
class Under:
    """「레시피로 저장」 서랍 아래의 화면. 닫거나 저장하면 `url` 의 저장 단추로 간다."""

    url: str
    show: Callable[[Mapping[str, object], int], HttpResponse]


def _save_drawer(
    request: HttpRequest,
    principal: Principal,
    meal: Meal,
    under: Under,
    form: SaveForm,
    status: int = 200,
) -> HttpResponse:
    done = meal.status != Meal.Status.LEFT
    drawer = {
        "body": "web/_save_recipe.html",
        "over_menu": True,
        "focus_title": not (form.name_error or form.failure or form.confirmed),
        "title": "레시피로 저장" if done else "레시피에도 저장",
        "action": request.path,
        "close": f"{under.url}#{SAVE_BUTTON}",
        "form": form,
        "source": meals.source_recipe(principal, meal),
    }
    return under.show(drawer, status)


def _confirmed_version(problems: Sequence[services.Problem]) -> int | None:
    """가져온 뒤 레시피가 바뀌었다는 충돌이면 그 지금 버전."""
    for problem in problems:
        if problem.field == "recipe" and problem.rows:
            version = problem.rows[0]["version"]
            assert isinstance(version, int)
            return version
    return None


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def save_recipe(request: HttpRequest, meal_id: int) -> HttpResponse:
    """남음과 완료한 요리 모두."""
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        meal = meals.get_meal(principal, meal_id)
    except NotFound:
        return _gone(request)
    under = Under(
        reverse("meal", args=[meal.pk]),
        lambda drawer, status: _page(request, principal, meal, drawer, status),
    )
    return save_as_recipe(request, principal, meal, under)


def save_as_recipe(
    request: HttpRequest, principal: Principal, meal: Meal, under: Under
) -> HttpResponse:
    """요리 상세와 「만든 법」에서 같이 쓴다."""
    to = request.POST.get("to", "")
    name = request.POST.get("name", meal.name)
    if request.method == "GET" or to not in ("old", "new"):
        return _save_drawer(request, principal, meal, under, SaveForm(name, meal.version))

    confirmed = _version(request, "confirmed_version") or None
    version = _version(request)
    change = meals.SaveMealRecipe(
        str(meal.pk), version, to == "old", name=name, confirmed_version=confirmed
    )
    try:
        saved = services.apply_changes(
            principal, [change], request_key=request.POST.get("request_key", "")
        )
    except services.ChangesConflict as error:
        if any(problem.field == "version" for problem in error.problems):
            tell(request, CHANGED_ELSEWHERE, error=True)
            return redirect(under.url)
        newest = _confirmed_version(error.problems)
        failure = CONFIRM_RECIPE if newest else error.problems[0].reason
        form = SaveForm(name, version, newest, failure=failure)
        return _save_drawer(request, principal, meal, under, form, 409)
    except services.ChangesRejected as error:
        if _missing(error):
            return _gone(request)
        reason = error.problems[0].reason
        named = error.problems[0].field == "name"
        form = SaveForm(
            name, version, name_error=reason if named else "", failure="" if named else reason
        )
        return _save_drawer(request, principal, meal, under, form, 400)
    except Conflict as error:
        form = SaveForm(name, version, failure=str(error))
        return _save_drawer(request, principal, meal, under, form, 409)
    except DatabaseError:
        form = SaveForm(name, version, confirmed, failure=SAVE_FAILED)
        return _save_drawer(request, principal, meal, under, form, 503)
    if saved.batch is None:
        tell(request, "바뀐 것이 없습니다.", focus=SAVE_BUTTON)
    else:
        recipe = next(change.after for change in saved.changes if change.after is not None)
        said = "바꿨습니다" if to == "old" else "저장했습니다"
        tell(request, f"{recipe['name']} 레시피를 {said}.", undo=saved.batch, focus=SAVE_BUTTON)
    return redirect(under.url)
