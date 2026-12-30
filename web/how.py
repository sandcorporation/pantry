"""기록의 「만든 법」: 식단에서 온 해 먹은 기록의 요리 내용, 메모, 「레시피로 저장」."""

from collections.abc import Mapping
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.http import require_GET, require_http_methods
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import current_principal

from stock import completion, steps
from stock.models import CookLog, Meal
from web.log import day_name
from web.meals import Under, _lines, save_as_recipe
from web.refusal import edit_screen


def _render(request: HttpRequest, context: Mapping[str, object], status: int) -> HttpResponse:
    shared = {"current": "log", "home": current_tenant()}
    return render(request, "web/made.html", {**shared, **context}, status=status)


def _page(
    request: HttpRequest,
    principal: Principal,
    cook: CookLog,
    meal: Meal,
    drawer: Mapping[str, object] | None = None,
    status: int = 200,
) -> HttpResponse:
    context = {
        "cook": cook,
        "meal": meal,
        "day": day_name(cook.cooked_on),
        "lines": _lines(principal, meal),
        "steps": [steps.shown(step) for step in meal.steps],
        "drawer": drawer,
        # 서랍이 이 키를 보낸다.
        "request_key": uuid4().hex,
    }
    return _render(request, context, status)


@require_GET
@login_required
def made(request: HttpRequest, cook_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        cook, meal = completion.made(principal, cook_id)
    except NotFound:
        return _render(request, {"cook": None}, 404)
    return _page(request, principal, cook, meal)


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def save_recipe(request: HttpRequest, cook_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        cook, meal = completion.made(principal, cook_id)
    except NotFound:
        return _render(request, {"cook": None}, 404)
    under = Under(
        reverse("made", args=[cook.pk]),
        lambda drawer, status: _page(request, principal, cook, meal, drawer, status),
    )
    return save_as_recipe(request, principal, meal, under)
