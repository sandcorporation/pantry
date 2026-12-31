"""화면이 요리를 읽은 뒤 셈을 읽기 전에 그 요리가 바뀐다 — 지금 상태의 화면을 낸다(#57).

바뀜은 화면의 요리 조회가 끝난 바로 뒤에 끼운다. 기다리지 않고 늘 같은 차례다."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from typing import Any

import pytest
from django.db import connection
from django.test import Client
from sandcorp_kit.core.principal import Principal

from stock import meals, services
from stock.models import Meal
from web.tests.test_meal_form_pages import body, sheet
from web.tests.test_meal_pages import apply, count, have, me, meal, owner, web

pytestmark = pytest.mark.django_db
__all__ = ["me", "owner", "web"]

GONE = "없는 요리입니다"
COMPLETED = "이미 완료한 요리입니다"
ALREADY = "이미 완료한 요리입니다. 재고는 바꾸지 않았습니다."

type Change = Callable[[Principal, int], None]
# (보낼 주소, POST 값 — GET 이면 None)
type Request = tuple[str, dict[str, Any] | None]
type Screen = Callable[[Client, int], Request]


@contextmanager
def after_meal_read(change: Callable[[], None], *, at: int = 1) -> Iterator[None]:
    """`at` 번째 요리 조회의 바로 뒤에 `change` 를 끼운다."""
    reads = 0

    def watch(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        nonlocal reads
        result = execute(sql, params, many, context)
        if sql.startswith("SELECT") and 'FROM "stock_meal"' in sql:
            reads += 1
            if reads == at:
                change()
        return result

    with connection.execute_wrapper(watch):
        yield
    assert reads >= at


# ── 바뀜 ─────────────────────────────────────────────────────────────────────


def completed(me: Principal, number: int) -> None:
    apply(me, services.CompleteMeal(str(number), Meal.objects.get(pk=number).version))


def deleted(me: Principal, number: int) -> None:
    apply(me, meals.RemoveMeal(str(number), Meal.objects.get(pk=number).version))


def one_more_line(me: Principal, number: int) -> None:
    lines = [meals.MealIngredient(name, "1모", use=count(name)) for name in ("두부", "마늘")]
    version = Meal.objects.get(pk=number).version
    apply(me, meals.UpdateMeal(str(number), version, ingredients=lines))


CHANGES: list[Change] = [completed, deleted, one_more_line]


# ── 화면 ─────────────────────────────────────────────────────────────────────


def _filled(web: Client, url: str, pressed: dict[str, str], **typed: str) -> Request:
    form = sheet(web, url)
    for name, value in typed.items():
        form.set(name, value)
    return form.action, form.data(**pressed)


def detail(web: Client, number: int) -> Request:
    return f"/meals/{number}/", None


def edit(web: Client, number: int) -> Request:
    return f"/meals/{number}/edit/", None


def done(web: Client, number: int) -> Request:
    return f"/meals/{number}/done/", None


def done_from_list(web: Client, number: int) -> Request:
    return f"/meals/{number}/done/?from=list", None


def save_recipe(web: Client, number: int) -> Request:
    return f"/meals/{number}/save-recipe/", None


def edit_refused(web: Client, number: int) -> Request:
    return _filled(web, f"/meals/{number}/edit/", {}, name="")


def done_refused(web: Client, number: int) -> Request:
    return _filled(web, f"/meals/{number}/done/", {}, cooked_on="")


def done_refused_with_uses(web: Client, number: int) -> Request:
    return _filled(web, f"/meals/{number}/done/", {}, cooked_on="", **{"count.0": "1"})


def done_preview(web: Client, number: int) -> Request:
    return _filled(web, f"/meals/{number}/done/", {"preview": "1"}, **{"count.0": "1"})


def save_recipe_refused(web: Client, number: int) -> Request:
    return _filled(web, f"/meals/{number}/save-recipe/", {"to": "new"}, name="")


SCREENS: list[Screen] = [
    detail,
    edit,
    done,
    done_from_list,
    save_recipe,
    edit_refused,
    done_refused,
    done_refused_with_uses,
    done_preview,
    save_recipe_refused,
]


def _stew(me: Principal) -> int:
    have(me, "두부", much="2", unit="모")
    return meal(me, "두부찌개", count("두부", "3"), day=0)


def _opened(
    me: Principal, web: Client, screen: Screen, change: Change, *, at: int = 1
) -> tuple[int, str]:
    number = _stew(me)
    url, data = screen(web, number)

    with after_meal_read(lambda: change(me, number), at=at):
        response = web.get(url, follow=True) if data is None else web.post(url, data, follow=True)

    assert response["Content-Type"].startswith("text/html")
    return response.status_code, body(response)


@pytest.mark.parametrize("screen", SCREENS)
def test_a_meal_deleted_while_the_screen_opens_is_the_missing_meal_screen(
    me: Principal, web: Client, screen: Screen
) -> None:
    status, shown = _opened(me, web, screen, deleted)

    assert status == 404
    assert GONE in shown


@pytest.mark.parametrize("screen", SCREENS)
def test_a_meal_completed_while_the_screen_opens_is_shown_as_completed(
    me: Principal, web: Client, screen: Screen
) -> None:
    status, shown = _opened(me, web, screen, completed)

    assert status < 500
    if screen is done_preview:
        return  # 서랍 안의 조각만 돌려준다.
    assert (ALREADY if screen in (done, done_from_list) else COMPLETED) in shown


@pytest.mark.parametrize("screen", SCREENS)
def test_an_ingredient_added_while_the_screen_opens_is_on_the_screen(
    me: Principal, web: Client, screen: Screen
) -> None:
    status, shown = _opened(me, web, screen, one_more_line)

    assert status in (200, 400)
    assert "마늘" in shown or screen is done_preview


@pytest.mark.parametrize("change", CHANGES)
@pytest.mark.parametrize("screen", [done, done_refused, done_refused_with_uses])
def test_a_change_between_the_done_drawer_and_the_page_under_it(
    me: Principal, web: Client, screen: Screen, change: Change
) -> None:
    """두 번째 조회 뒤 — 서랍의 셈을 읽고 아래 화면을 읽기 전."""
    status, shown = _opened(me, web, screen, change, at=2)

    if change is deleted:
        assert status == 404 and GONE in shown
    else:
        assert status in (200, 400)
        assert (COMPLETED if change is completed else "마늘") in shown


@pytest.mark.parametrize("change", [completed, deleted])
def test_the_list_counts_what_is_missing_from_the_meals_it_lists(
    me: Principal, web: Client, change: Change
) -> None:
    number = _stew(me)

    with after_meal_read(lambda: change(me, number)):
        response = web.get("/meals/")

    assert "두부찌개" in body(response)
    assert "모자란 재료 1개" in body(response)
