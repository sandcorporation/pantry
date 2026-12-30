"""식단 화면: 목록과 요리 하나.

쓰기는 `stock.services.apply_changes` 를, 셈은 `stock.meal_shopping.tally` 를 부른다."""

from collections.abc import Mapping

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.views.decorators.http import require_GET
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import NotFound
from sandcorp_kit.perm.check import current_principal

from stock import meals


def _render(
    request: HttpRequest, template: str, context: Mapping[str, object], status: int = 200
) -> HttpResponse:
    shared = {"current": "meals", "home": current_tenant()}
    return render(request, template, {**shared, **context}, status=status)


def _gone(request: HttpRequest) -> HttpResponse:
    """없는 번호와 다른 집의 번호는 같은 답이다."""
    return _render(request, "web/meal.html", {"meal": None}, 404)


@require_GET
@login_required
def index(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    listed = meals.list_meals(current_principal(request))
    return _render(request, "web/meals.html", {"meals": listed})


@require_GET
@login_required
def detail(request: HttpRequest, meal_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    try:
        meal = meals.get_meal(current_principal(request), meal_id)
    except NotFound:
        return _gone(request)
    return _render(request, "web/meal.html", {"meal": meal})
