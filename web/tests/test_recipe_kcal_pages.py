"""레시피의 1인분 칼로리: 목록·레시피 화면·고치기 서랍·비교 화면·기록 화면."""

from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client

from config.tests.support import at_home
from stock import records
from stock.models import Change
from web.tests.test_recipe_edit import Form, held, old_form, open_form, press
from web.tests.test_record_pages import LOG, batch_html, save
from web.tests.test_stock_pages import page, signed_in, undo_url

pytestmark = pytest.mark.django_db

KCAL = "kcal_per_serving"
RANGE = "1 이상 5000 이하 정수로 적어 주세요."


def add(user: User, kcal: int | None) -> int:
    recipe = records.AddRecipe(
        "조림", 2, [records.Ingredient("간장", "1")], ["썬다."], kcal_per_serving=kcal
    )
    return int(save(user, recipe).changes[0].id)


def kcal_of(user: User, number: int) -> int | None:
    return held(user, number).kcal_per_serving


def shown_kcal(web: Client, number: int) -> str:
    (value,) = open_form(web, number).all(KCAL)
    return value


@pytest.mark.parametrize(("kcal", "said"), [(520, "2인분 · 1인분 약 520kcal"), (None, "2인분")])
def test_the_list_and_the_recipe_show_the_calories_next_to_the_servings(
    kcal: int | None, said: str
) -> None:
    web, user = signed_in()
    number = add(user, kcal)

    assert f'<span class="sc-list-meta">{said}</span>' in page(web.get("/recipes/"))
    assert f'<p class="sc-page-head-sub">{said}</p>' in page(web.get(f"/recipes/{number}/"))


def test_the_drawer_has_the_calories_under_the_servings_and_saves_or_clears_them() -> None:
    web, user = signed_in()
    number = add(user, None)
    form = open_form(web, number)
    names = [name for name, _ in form.fields]
    assert names[names.index("servings") + 1] == KCAL
    assert "1인분 칼로리" in form.html

    form.put(KCAL, "520")
    assert form.submit(web).status_code == 302
    assert (kcal_of(user, number), shown_kcal(web, number)) == (520, "520")

    form = open_form(web, number)
    form.put(KCAL, "")
    assert form.submit(web).status_code == 302
    assert kcal_of(user, number) is None


@pytest.mark.parametrize(("field", "value"), [("servings", "3"), ("ingredient_amount", "2")])
def test_editing_only_the_servings_or_ingredients_keeps_the_calories(
    field: str, value: str
) -> None:
    web, user = signed_in()
    number = add(user, 520)
    form = open_form(web, number)
    form.put(field, value)

    assert form.submit(web).status_code == 302

    assert (kcal_of(user, number), held(user, number).version) == (520, 2)


@pytest.mark.parametrize("value", ["0", "5001", "-3", "520.5", "많이"])
def test_a_wrong_value_stays_in_its_field_with_the_reason(value: str) -> None:
    web, user = signed_in()
    number = add(user, 520)
    form = open_form(web, number)
    form.put(KCAL, value)

    wrong = form.submit(web)

    assert wrong.status_code == 400
    again = Form(page(wrong))
    assert (again.invalid, again.focused, again.all(KCAL)) == ([KCAL], ["f-kcal"], [value])
    assert RANGE in again.html
    assert (kcal_of(user, number), held(user, number).version) == (520, 1)


# ── 배포 전에 연 화면 ────────────────────────────────────────────────────────


def test_the_form_without_the_calories_keeps_them() -> None:
    web, user = signed_in()
    number = add(user, 520)

    assert web.post(f"/recipes/{number}/save/", old_form(servings="3")).status_code == 302

    assert (held(user, number).servings, kcal_of(user, number)) == (3, 520)


def test_the_comparison_without_the_calories_keeps_the_stored_ones() -> None:
    web, user = signed_in()
    number = add(user, 520)
    save(user, records.UpdateRecipe(str(number), 1, kcal_per_serving=600))
    url = f"/recipes/{number}/save/"

    clash = web.post(url, old_form(servings="3"))

    assert clash.status_code == 409
    shown = Form(page(clash))
    assert shown.all(KCAL) == [] and "1인분 칼로리" not in shown.html
    assert shown.submit(web, keep="mine").status_code == 302
    assert (held(user, number).servings, kcal_of(user, number)) == (3, 600)


@pytest.mark.parametrize(
    ("sent", "status"),
    [({"add_row": "1"}, 200), ({"del_row": "1"}, 200), ({"servings": "0"}, 400)],
)
def test_the_drawer_drawn_again_from_an_old_form_keeps_the_calories(
    sent: dict[str, str], status: int
) -> None:
    web, user = signed_in()
    number = add(user, 520)

    drawn = web.post(f"/recipes/{number}/save/", old_form(**sent))

    assert drawn.status_code == status
    again = Form(page(drawn))
    assert again.all(KCAL) == ["520"]
    again.put("servings", "4")
    assert again.submit(web).status_code == 302
    assert (held(user, number).servings, kcal_of(user, number)) == (4, 520)


@pytest.mark.parametrize("typed", ["610", ""])
def test_drawing_the_drawer_again_keeps_what_was_typed(typed: str) -> None:
    web, user = signed_in()
    number = add(user, 520)
    form = open_form(web, number)
    form.put(KCAL, typed)

    form = press(web, form, add_row="1")
    form = press(web, form, add_step="1")
    assert form.all(KCAL) == [typed]
    assert form.submit(web).status_code == 302

    assert kcal_of(user, number) == (int(typed) if typed else None)


# ── 비교 화면 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("typed", "mine", "kept"), [("480", "약 480kcal", 480), ("", "없음", None)]
)
def test_two_edits_of_only_the_calories_are_compared(
    typed: str, mine: str, kept: int | None
) -> None:
    web, user = signed_in()
    number = add(user, 520)
    form = open_form(web, number)
    save(user, records.UpdateRecipe(str(number), 1, kcal_per_serving=600))
    form.put(KCAL, typed)

    clash = form.submit(web)

    assert clash.status_code == 409
    shown = Form(page(clash))
    assert "<dt>1인분 칼로리</dt><dd>가족: 약 600kcal</dd><dd>내 값: " + mine in shown.html
    assert shown.html.count("<dt>") == 1
    assert shown.submit(web, keep="theirs").status_code == 302
    assert kcal_of(user, number) == 600
    assert shown.submit(web, keep="mine").status_code == 302
    assert kcal_of(user, number) == kept


def test_a_wrong_value_comes_before_the_comparison() -> None:
    web, user = signed_in()
    number = add(user, 520)
    form = open_form(web, number)
    save(user, records.UpdateRecipe(str(number), 1, kcal_per_serving=600))
    form.put(KCAL, "0")

    assert form.submit(web).status_code == 400


# ── 기록 화면 ────────────────────────────────────────────────────────────────


def change_html(web: Client, after: Any) -> tuple[str, str]:
    """저장 뒤 알림의 되돌리기 주소와 기록 화면의 그 묶음."""
    undo = undo_url(page(web.get(after["Location"])))
    return undo, batch_html(page(web.get(LOG)), int(undo.split("/")[2]))


def test_the_log_shows_the_calories_and_the_change_is_undone() -> None:
    web, user = signed_in()
    number = add(user, None)
    form = open_form(web, number)
    form.put(KCAL, "520")

    undo, shown = change_html(web, form.submit(web))

    assert "칼로리 없음" in shown and "1인분 약 520kcal" in shown
    web.post(undo, {"next": LOG})
    assert kcal_of(user, number) is None


def test_a_batch_from_before_the_calories_is_shown_and_undone_keeping_them() -> None:
    web, user = signed_in()
    number = add(user, 520)
    old = save(user, records.UpdateRecipe(str(number), 1, name="두부조림")).batch
    assert old is not None
    with at_home(user):
        for change in Change.objects.filter(batch_id=old):
            assert change.before is not None and change.after is not None
            del change.before[KCAL], change.after[KCAL]
            change.save()

    shown = batch_html(page(web.get(LOG)), old)

    assert "두부조림" in shown and "kcal" not in shown and "칼로리" not in shown
    web.post(f"/undo/{old}/", {"next": LOG})
    assert (held(user, number).name, kcal_of(user, number)) == ("조림", 520)
