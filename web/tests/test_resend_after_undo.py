"""되돌린 뒤 같은 폼을 같은 요청 키로 다시 보낸다 — 저장하지 않고 화면으로 알린다(#56)."""

from collections.abc import Callable
from typing import Any

import pytest
from django.test import Client
from sandcorp_kit.core.principal import Principal

from stock import services
from stock.models import Batch, CookLog, HomeInfo, Meal, Recipe, ShoppingItem, StockItem
from web.tests.test_meal_form_pages import body, parsed, sheet
from web.tests.test_meal_pages import apply, count, have, hidden, me, meal, owner, page, recipe, web

pytestmark = pytest.mark.django_db
__all__ = ["me", "owner", "web"]

UNDONE = "이 요청으로 저장한 것은 되돌렸습니다. 아무것도 저장하지 않았습니다."

type Data = dict[str, Any]
# (보낼 주소, 보낼 값)
type Sending = tuple[str, Data]
type Make = Callable[[Principal, Client], Sending]


def filled(web: Client, url: str, pressed: Data, **typed: str) -> Sending:
    """그 화면의 서랍 폼을 손대고 눌러 보낼 값."""
    form = sheet(web, url)
    for name, value in typed.items():
        form.set(name, value)
    return form.action, form.data(**pressed)


def button(web: Client, url: str, action: str, **sent: str) -> Sending:
    """그 화면의 숨은 칸만 있는 폼."""
    return action, hidden(page(web, url), action) | sent


def held_tofu(me: Principal) -> int:
    have(me, "두부", much="2", unit="모")
    return StockItem.objects.get().pk


def line(me: Principal) -> int:
    return int(apply(me, services.AddShopping(name="랩", food=False)))


def stew(me: Principal) -> int:
    have(me, "두부", much="2", unit="모")
    return meal(me, "두부찌개", count("두부"), day=-1)


def cooked(me: Principal, web: Client) -> int:
    url = f"/meals/{stew(me)}/done/"
    action, data = filled(web, url, {})
    web.post(action, data)
    return CookLog.objects.get().pk


def diner(me: Principal, web: Client) -> str:
    action, data = filled(web, "/house/diners/new/", {"intent": "save"}, nickname="첫째")
    web.post(action, data)
    return "/house/diners/1/"


def stock_add(me: Principal, web: Client) -> Sending:
    return filled(web, "/add/", {}, name="감자")


def stock_edit(me: Principal, web: Client) -> Sending:
    return filled(web, f"/stock/{held_tofu(me)}/", {"intent": "save"}, count="5")


def stock_used(me: Principal, web: Client) -> Sending:
    return filled(web, f"/stock/{held_tofu(me)}/", {"intent": "used"})


def stock_remove(me: Principal, web: Client) -> Sending:
    return filled(web, f"/stock/{held_tofu(me)}/", {"intent": "remove"})


def shopping_add(me: Principal, web: Client) -> Sending:
    return button(web, "/shopping/", "/shopping/", name="랩", non="1")


def shopping_edit(me: Principal, web: Client) -> Sending:
    return filled(web, f"/shopping/{line(me)}/", {"intent": "save"}, name="종이 랩")


def shopping_remove(me: Principal, web: Client) -> Sending:
    return filled(web, f"/shopping/{line(me)}/", {"intent": "remove"})


def recipe_edit(me: Principal, web: Client) -> Sending:
    return filled(web, f"/recipes/{recipe(me, '두부조림')}/edit/", {}, name="매운 두부조림")


def recipe_delete(me: Principal, web: Client) -> Sending:
    number = recipe(me, "두부조림")
    return button(web, f"/recipes/{number}/", f"/recipes/{number}/delete/")


def meal_add(me: Principal, web: Client) -> Sending:
    return filled(web, f"/meals/add/{recipe(me, '두부조림')}/", {})


def meal_plan(me: Principal, web: Client) -> Sending:
    return filled(web, f"/recipes/{recipe(me, '두부조림')}/add-meal/", {})


def meal_edit(me: Principal, web: Client) -> Sending:
    return filled(web, f"/meals/{stew(me)}/edit/", {}, name="매운 두부찌개")


def meal_delete(me: Principal, web: Client) -> Sending:
    number = stew(me)
    return button(web, f"/meals/{number}/", f"/meals/{number}/delete/")


def meal_anytime(me: Principal, web: Client) -> Sending:
    number = stew(me)
    return button(web, "/meals/", f"/meals/{number}/anytime/")


def meal_done(me: Principal, web: Client) -> Sending:
    return filled(web, f"/meals/{stew(me)}/done/", {})


def meal_recipe(me: Principal, web: Client) -> Sending:
    return filled(web, f"/meals/{stew(me)}/save-recipe/", {"to": "new"})


def made_recipe(me: Principal, web: Client) -> Sending:
    return filled(web, f"/log/{cooked(me, web)}/save-recipe/", {"to": "new"})


def diner_add(me: Principal, web: Client) -> Sending:
    return filled(web, "/house/diners/new/", {"intent": "save"}, nickname="첫째")


def diner_edit(me: Principal, web: Client) -> Sending:
    return filled(web, diner(me, web), {"intent": "save"}, nickname="둘째")


def diner_remove(me: Principal, web: Client) -> Sending:
    return filled(web, diner(me, web), {"intent": "remove"})


SITES: list[Make] = [
    stock_add,
    stock_edit,
    stock_used,
    stock_remove,
    shopping_add,
    shopping_edit,
    shopping_remove,
    recipe_edit,
    recipe_delete,
    meal_add,
    meal_plan,
    meal_edit,
    meal_delete,
    meal_anytime,
    meal_done,
    meal_recipe,
    made_recipe,
    diner_add,
    diner_edit,
    diner_remove,
]


def held() -> list[object]:
    """집의 자료와 묶음 수."""
    models = (StockItem, ShoppingItem, Meal, Recipe, CookLog, HomeInfo)
    rows: list[object] = [list(model.objects.order_by("pk").values()) for model in models]
    return [Batch.objects.count(), *rows]


def undo_last(web: Client) -> None:
    number = Batch.objects.order_by("-pk").values_list("pk", flat=True)[0]
    assert web.post(f"/undo/{number}/").status_code == 302


def saved_then_undone(me: Principal, web: Client, make: Make) -> Sending:
    url, data = make(me, web)
    before = Batch.objects.count()
    assert web.post(url, data).status_code == 302
    assert Batch.objects.count() == before + 1
    undo_last(web)
    return url, data


@pytest.mark.parametrize("make", SITES)
def test_a_resent_form_after_undo_says_nothing_was_saved(
    me: Principal, web: Client, make: Make
) -> None:
    url, data = saved_then_undone(me, web, make)
    undone = held()

    response = web.post(url, data, follow=True)

    # 없는 화면(404)도 500 도 아니다. 더하기 폼의 거절은 원래 400 이다.
    assert response.status_code in (200, 400, 409)
    assert response["Content-Type"].startswith("text/html")
    assert UNDONE in body(response)
    assert held() == undone


# 거절한 뒤 폼을 다시 그리는 자리. 나머지는 다른 화면으로 가서 새 폼을 읽는다.
REDRAWN: list[Make] = [
    make for make in SITES if make not in (shopping_add, recipe_delete, meal_delete, meal_anytime)
]


@pytest.mark.parametrize("make", REDRAWN)
def test_the_redrawn_form_carries_a_new_request_key(me: Principal, web: Client, make: Make) -> None:
    url, data = saved_then_undone(me, web, make)

    response = web.post(url, data, follow=True)

    assert parsed(response).one("request_key") not in ("", data["request_key"][0])


@pytest.mark.parametrize(
    ("make", "pressed"),
    [(stock_add, {}), (meal_add, {}), (meal_done, {}), (diner_add, {"intent": "save"})],
)
def test_pressing_the_redrawn_form_again_saves(
    me: Principal, web: Client, make: Make, pressed: Data
) -> None:
    url, data = saved_then_undone(me, web, make)
    again = parsed(web.post(url, data))
    before = Batch.objects.count()

    assert again.send(web, *pressed.items()).status_code == 302
    assert Batch.objects.count() == before + 1


@pytest.mark.parametrize(
    "make",
    [stock_edit, stock_used, stock_remove, shopping_edit, shopping_remove, recipe_edit, meal_edit],
)
def test_an_edit_pressed_again_is_compared_with_the_row_and_then_saves(
    me: Principal, web: Client, make: Make
) -> None:
    """되돌리면 줄의 판이 오른다 — 옛 폼의 판으로는 겹친 고침 서랍을 한 번 지난다."""
    url, data = saved_then_undone(me, web, make)
    redrawn = parsed(web.post(url, data))
    before = Batch.objects.count()

    clash = redrawn.send(web, *[("intent", value) for value in data.get("intent", [])])

    assert clash.status_code == 409 and "다른 사람이 먼저 고쳤습니다" in body(clash)
    assert parsed(clash).send(web).status_code == 302
    assert Batch.objects.count() == before + 1


def test_after_undoing_the_undo_the_resent_form_gets_the_first_result(
    me: Principal, web: Client
) -> None:
    url, data = saved_then_undone(me, web, meal_done)
    undo_last(web)
    redone = held()

    response = web.post(url, data, follow=True)

    assert "두부찌개 해 먹음" in body(response) and UNDONE not in body(response)
    assert held() == redone


def test_a_refusal_that_is_not_about_undo_keeps_the_request_key(me: Principal, web: Client) -> None:
    url, data = meal_add(me, web)
    web.post(url, data)

    response = web.post(url, data | {"servings": ["3"], "shown": ["3"]})

    assert response.status_code == 409
    assert "다른 내용" in body(response)
    assert parsed(response).one("request_key") == data["request_key"][0]
