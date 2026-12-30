"""「바뀐 것」이 식단 요리의 변경을 읽는 말. 규칙 자체는 `stock/tests` 가 본다."""

from datetime import date

import pytest

from stock import services
from web.tests.test_record_pages import LOG, batch_html, save
from web.tests.test_stock_pages import page, signed_in

pytestmark = pytest.mark.django_db

# 지난 해의 날이라 해가 붙는다.
DAY = date(2020, 1, 4)
WHEN = "2020년 1월 4일 (토) 저녁"


def test_meal_changes_are_told_in_the_change_log() -> None:
    web, user = signed_in()
    two = save(user, services.AddMeal(name="찌개"), services.AddMeal(name="카레"))
    added = save(
        user,
        services.AddMeal(
            name="비빔밥",
            ingredients=[services.MealIngredient("밥", "2공기")],
            planned_on=DAY,
            slot="저녁",
        ),
    )
    meal = added.changes[0].id
    edited = save(user, services.UpdateMeal(meal, 1, servings=4))
    moved = save(user, services.UpdateMeal(meal, 2, anytime=True))
    removed = save(user, services.RemoveMeal(meal, 3))

    html = page(web.get(LOG))

    assert "<h3>식단에 요리 2개 넣음</h3>" in batch_html(html, two.batch)
    first = batch_html(html, added.batch)
    assert "<h3>비빔밥 식단에 넣음</h3>" in first and f"식단 넣음 · {WHEN}" in first
    change = batch_html(html, edited.batch)
    assert "<h3>비빔밥 식단 고침</h3>" in change
    assert "2인분" in change and "4인분" in change and "재료 고침" in change
    anytime = batch_html(html, moved.batch)
    assert "<h3>비빔밥 언제든으로 옮김</h3>" in anytime
    assert WHEN in anytime and "언제든" in anytime
    gone = batch_html(html, removed.batch)
    assert "<h3>비빔밥 식단에서 지움</h3>" in gone and "지움" in gone

    back = web.post(f"/undo/{removed.batch}/", {"next": LOG}, follow=True)

    assert back.status_code == 200
    undone = page(back)
    assert "되돌림: 비빔밥 식단에서 지움" in undone and "다시 넣음 · 언제든" in undone
