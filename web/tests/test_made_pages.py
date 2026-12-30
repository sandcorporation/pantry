"""기록의 「만든 법」과 완료한 요리(명세 S13), 「바뀐 것」의 식단 말."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from config.tests.support import at_home, join
from stock import meals, records, services
from web.tests.test_meal_pages import count, have, login, main, me, meal, owner, page, web
from web.tests.test_record_pages import LOG, batch_html
from web.tests.test_stock_pages import signed_in

pytestmark = pytest.mark.django_db
__all__ = ["me", "owner", "web"]


def complete(me: Principal, number: int, **sent: object) -> int | None:
    version = meals.get_meal(me, number).version
    change = services.CompleteMeal(str(number), version, **sent)  # type: ignore[arg-type]
    return services.apply_changes(me, [change]).batch


def cooked(me: Principal, name: str = "두부찌개", **sent: object) -> tuple[int, int]:
    """(요리 번호, 기록 번호)."""
    number = meal(me, name, count("두부"))
    complete(me, number, **sent)
    return number, records.list_cooked(me)[0].pk


def test_s13_the_log_opens_how_it_was_made_and_saves_it_as_a_recipe(
    me: Principal, web: Client
) -> None:
    have(me, "두부", much="2", unit="모")
    number, cook = cooked(me, note="싱거움")

    listed = page(web, "/log/")
    shown = page(web, f"/log/{cook}/")

    assert f'href="/log/{cook}/"' in listed
    assert "두부찌개 오늘 해 먹음 · 2인분 · 1인분 약 50kcal 레시피로 저장 싱거움" in main(shown)
    assert "두부 1모 100kcal 순서 끓인다" in main(shown)
    assert records.list_recipes(me) == []
    drawer = page(web, f"/log/{cook}/save-recipe/")
    assert f'data-close="/log/{cook}/#save-recipe"' in drawer
    assert " data-over-menu open>" in drawer
    assert "data-ask>" in drawer and "app/ask.js" in drawer
    version = str(meals.get_meal(me, number).version)
    sent = {"to": "new", "name": "두부찌개", "version": version, "request_key": "k"}
    done = web.post(f"/log/{cook}/save-recipe/", sent)
    assert done.headers["Location"] == f"/log/{cook}/"
    assert [found.name for found in records.list_recipes(me)] == ["두부찌개"]


def test_only_records_from_meals_have_how_it_was_made(me: Principal, web: Client) -> None:
    services.apply_changes(me, [services.AddCook("라면")])
    direct = records.list_cooked(me)[0].pk

    assert "만든 법" not in page(web, "/log/")
    response = web.get(f"/log/{direct}/")
    assert response.status_code == 404
    assert "없는 기록입니다" in response.content.decode()


def test_the_log_asks_no_more_for_more_rows(me: Principal, web: Client) -> None:
    def queries() -> int:
        with CaptureQueriesContext(connection) as seen:
            web.get("/log/")
        return len(seen)

    cooked(me)
    one = queries()
    cooked(me, "카레")
    cooked(me, "국")

    assert queries() == one


def test_another_home_gets_the_same_answer_as_a_missing_number(owner: User) -> None:
    with at_home(owner) as principal:
        number, cook = cooked(principal)
    stranger, _ = signed_in("stranger", "남의 집")

    for address in (f"/log/{cook}/", f"/log/{cook}/save-recipe/", f"/meals/{number}/done/"):
        assert stranger.get(address).status_code == 404


def test_a_reader_sees_how_it_was_made_without_controls(me: Principal, owner: User) -> None:
    number, cook = cooked(me)
    reader = User.objects.create(username="reader")
    join(reader, Tenant.objects.get(), "reader")
    web = login(reader)

    shown = page(web, f"/log/{cook}/")

    assert "순서 끓인다" in main(shown)
    assert "레시피로 저장" not in shown
    assert "해 먹음</a>" not in page(web, f"/meals/{number}/")


def test_a_completed_meal_points_to_how_it_was_made(me: Principal, web: Client) -> None:
    number, cook = cooked(me)

    shown = page(web, f"/meals/{number}/")

    assert "이미 완료한 요리입니다" in main(shown)
    assert f'href="/log/{cook}/"' in shown


def test_the_change_log_reads_every_meal_change(me: Principal, web: Client, owner: User) -> None:
    have(me, "두부", much="2", unit="모")
    have(me, "대파", "plenty")
    lines = [meals.MealIngredient("대파", "1대", use=meals.StateUse("대파", "plenty"))]
    added = services.apply_changes(me, [meals.AddMeal(name="두부찌개", ingredients=lines)])
    number = int(added.changes[0].id)
    edited = services.apply_changes(me, [meals.UpdateMeal(str(number), 1, servings=3)]).batch
    done = complete(me, number, leftover=Decimal(1))
    removed_one = meal(me, "카레")
    removed = services.apply_changes(me, [meals.RemoveMeal(str(removed_one), 1)]).batch
    with at_home(owner):
        html = page(web, LOG)

    assert "식단 넣음" in batch_html(html, added.batch)
    assert "식단 고침" in batch_html(html, edited)
    said = main(f"<main>{batch_html(html, done)}</main>")
    assert "두부찌개 해 먹음" in said
    assert "식단 완료" in said
    # 양이 그대로인 재고는 줄이 없다.
    assert "대파" not in said
    assert "카레 식단에서 지움" in batch_html(html, removed)
