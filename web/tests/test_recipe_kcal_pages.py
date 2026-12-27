"""레시피의 재료별 칼로리: 목록·레시피 화면·고치기 서랍·비교 화면·기록 화면."""

from collections.abc import Sequence
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client

from config.tests.support import at_home
from stock import records
from stock.models import Change
from web.tests.test_recipe_edit import Form, batches, held, old_form, open_form, press
from web.tests.test_record_pages import LOG, batch_html, save
from web.tests.test_stock_pages import page, signed_in, undo_url

pytestmark = pytest.mark.django_db

NAME, AMOUNT, KCAL, READ = (
    "ingredient_name",
    "ingredient_amount",
    "ingredient_kcal",
    "ingredient_read",
)
RANGE = "0 이상 50000 이하 정수로 적어 주세요."
THREE = [("간장", "2큰술", 20), ("두부", "1모", 180), ("물", "1컵", 0)]

type Held = Sequence[tuple[str, str, int | None]]


def add(user: User, lines: Held, servings: int = 2) -> int:
    ingredients = [records.Ingredient(*line) for line in lines]
    recipe = records.AddRecipe("조림", servings, ingredients, ["썬다."])
    return int(save(user, recipe).changes[0].id)


def lines_of(user: User, number: int) -> Held:
    return [
        (line["name"], line["amount"], line.get("kcal")) for line in held(user, number).ingredients
    ]


def edit_lines(user: User, number: int, lines: Held, **fields: Any) -> None:
    """가족의 저장."""
    ingredients = [records.Ingredient(*line) for line in lines]
    version = held(user, number).version
    change = records.UpdateRecipe(str(number), version, ingredients=ingredients, **fields)
    save(user, change)


def save_url(number: int) -> str:
    return f"/recipes/{number}/save/"


# ── 읽는 화면 ────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kcals", "said"),
    [
        ((1000, 40), "2인분 · 1인분 약 520kcal"),
        ((960, None), "2인분 · 1인분 약 480kcal 이상"),
        ((0, 0), "2인분 · 1인분 약 0kcal"),
        ((None, None), "2인분"),
        ((), "2인분"),
    ],
)
def test_the_list_and_the_recipe_head_show_the_serving(
    kcals: tuple[int | None, ...], said: str
) -> None:
    web, user = signed_in()
    number = add(user, [(f"재료{n}", "1", kcal) for n, kcal in enumerate(kcals)])

    assert f'<span class="sc-list-meta">{said}</span>' in page(web.get("/recipes/"))
    assert f'<p class="sc-page-head-sub">{said}</p>' in page(web.get(f"/recipes/{number}/"))


def test_each_ingredient_line_shows_its_calories_next_to_the_amount() -> None:
    web, user = signed_in()
    number = add(user, [("간장", "2큰술", 120), ("물", "1컵", 0), ("파", "1대", None)])

    html = page(web.get(f"/recipes/{number}/"))

    listed = html.split('<ul class="sc-list pt-ingredients">')[1].split("</ul>")[0]
    assert [line.split("</li>")[0] for line in listed.split('<li class="pt-ingredient">')[1:]] == [
        "<span>간장</span><span>2큰술</span><span>120kcal</span>",
        "<span>물</span><span>1컵</span><span>0kcal</span>",
        "<span>파</span><span>1대</span><span></span>",
    ]


# ── 고치기 서랍 ──────────────────────────────────────────────────────────────


def test_the_drawer_has_a_calorie_field_on_each_line() -> None:
    web, user = signed_in()
    number = add(user, [("간장", "2큰술", 20), ("파", "1대", None)])

    form = open_form(web, number)

    assert "1인분 칼로리" not in form.html and "kcal_per_serving" not in form.html
    assert (form.all(KCAL), len(form.all(READ))) == (["20", ""], 2)
    assert 'aria-label="간장 칼로리(kcal)"' in form.html
    assert 'type="number" name="ingredient_kcal"' not in form.html
    assert f'name="{KCAL}" value="20" inputmode="numeric"' in form.html
    # 스크립트가 더하는 줄의 틀에도 같은 칸이 있다.
    template = form.html.split("<template data-row-template>")[1].split("</template>")[0]
    for name in (NAME, AMOUNT, KCAL, READ):
        assert f'name="{name}"' in template
    assert 'aria-label="재료 칼로리(kcal)"' in template
    added = press(web, form, add_row="1")
    assert 'aria-label="재료 칼로리(kcal)"' in added.html


@pytest.mark.parametrize("stored", [THREE, [("간장", "2큰술", None), ("파\n채", "", None)]])
def test_saving_the_opened_form_as_it_is_changes_nothing(stored: Held) -> None:
    web, user = signed_in()
    number = add(user, stored)
    before = batches(user)

    assert open_form(web, number).submit(web).status_code == 302

    assert (batches(user), held(user, number).version) == (before, 1)


def test_calories_are_written_and_cleared_on_each_line() -> None:
    web, user = signed_in()
    number = add(user, [("간장", "2큰술", None), ("두부", "1모", 180)])
    form = open_form(web, number)
    form.put(KCAL, "0", at=0)
    form.put(KCAL, "", at=1)

    assert form.submit(web).status_code == 302

    assert lines_of(user, number) == [("간장", "2큰술", 0), ("두부", "1모", None)]
    assert "kcal" not in held(user, number).ingredients[1]


def test_changing_the_servings_changes_the_serving_and_keeps_the_lines() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put("servings", "4")

    assert form.submit(web).status_code == 302

    assert lines_of(user, number) == THREE
    assert "4인분 · 1인분 약 50kcal" in page(web.get(f"/recipes/{number}/"))


@pytest.mark.parametrize(
    ("before", "kcal", "after", "then"),
    [
        ("200g", 160, "400g", 320),
        ("200g", 160, "50g", 40),
        ("1/4포기", 30, "1/2포기", 60),
        ("1 1/2컵", 300, "1컵", 200),
        ("1.5 L", 90, "0.5L", 30),
        ("2", 140, "3", 210),
        ("200g", 160, "0g", 0),
        ("200g", 160, "1kg", None),
        ("200g", 160, "조금", None),
        ("2개", 140, "2~3개", None),
        ("0g", 0, "100g", None),
        ("1g", 50000, "2g", None),
        ("200g", None, "400g", None),
    ],
)
def test_a_changed_amount_recounts_only_that_line(
    before: str, kcal: int | None, after: str, then: int | None
) -> None:
    web, user = signed_in()
    number = add(user, [("재료", before, kcal), *THREE[1:]])
    form = open_form(web, number)
    form.put(AMOUNT, after)

    assert form.submit(web).status_code == 302

    assert lines_of(user, number) == [("재료", after, then), *THREE[1:]]


@pytest.mark.parametrize("changes", [[(NAME, "진간장")], [(NAME, "진간장"), (AMOUNT, "4큰술")]])
def test_a_changed_name_clears_only_that_line(changes: list[tuple[str, str]]) -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    for field, value in changes:
        form.put(field, value)

    assert form.submit(web).status_code == 302

    assert [kcal for _, _, kcal in lines_of(user, number)] == [None, 180, 0]


@pytest.mark.parametrize("button", [{"add_row": "1"}, {"add_step": "1"}])
def test_drawing_the_drawer_again_does_not_recount_twice(button: dict[str, str]) -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put(AMOUNT, "4큰술")

    form = press(web, press(web, form, **button), **button)
    assert form.all(KCAL)[0] == "20"
    form.put(KCAL, "많이", at=1)
    again = Form(page(form.submit(web)))
    assert again.all(KCAL)[:2] == ["20", "많이"]
    again.put(KCAL, "180", at=1)
    assert again.submit(web).status_code == 302

    assert lines_of(user, number)[0] == ("간장", "4큰술", 40)


def test_a_changed_amount_with_changed_calories_takes_what_was_typed() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put(AMOUNT, "3큰술")
    form.put(KCAL, "30")

    assert form.submit(web).status_code == 302

    assert lines_of(user, number)[0] == ("간장", "3큰술", 30)


def test_spaces_around_a_name_or_amount_are_not_a_change() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put(NAME, " 간장 ")
    form.put(AMOUNT, "2큰술 ")
    form.put(KCAL, " 20 ")

    assert form.submit(web).status_code == 302

    assert (lines_of(user, number), held(user, number).version) == (THREE, 1)


def test_the_lines_keep_their_read_values_when_lines_are_removed_and_added() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put(AMOUNT, "2모", at=1)

    form = press(web, form, del_row="1")
    form = press(web, form, add_row="1")
    assert form.focused == [f"{NAME}="]
    form.put(NAME, "참기름", at=2)
    form.put(KCAL, "120", at=2)
    assert form.submit(web).status_code == 302

    assert lines_of(user, number) == [("두부", "2모", 360), ("물", "1컵", 0), ("참기름", "", 120)]


def test_an_emptied_line_is_dropped_and_calories_without_a_name_are_refused() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put(NAME, "")
    form.put(AMOUNT, "")

    assert form.submit(web).status_code == 302
    assert lines_of(user, number) == THREE[1:]

    form = press(web, open_form(web, number), add_row="1")
    form.put(KCAL, "50", at=2)
    wrong = form.submit(web)
    assert wrong.status_code == 400
    assert "재료 이름을 적거나 그 줄을 빼 주세요." in page(wrong)
    assert lines_of(user, number) == THREE[1:]


@pytest.mark.parametrize("value", ["-1", "50001", "1.5", "많이"])
def test_a_wrong_value_stays_in_its_line_with_the_reason_and_the_focus(value: str) -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put(KCAL, value, at=1)

    wrong = form.submit(web)

    assert wrong.status_code == 400
    again = Form(page(wrong))
    assert (again.invalid, again.focused) == ([KCAL], [f"{KCAL}={value}"])
    assert again.all(KCAL) == ["20", value, "0"]
    assert f'id="e-kcal-2" role="alert">{RANGE}<' in again.html
    assert 'aria-describedby="e-kcal-2"' in again.html
    assert (lines_of(user, number), held(user, number).version) == (THREE, 1)
    again.put(KCAL, "200", at=1)
    assert again.submit(web).status_code == 302
    assert lines_of(user, number)[1] == ("두부", "1모", 200)


def test_a_wrong_servings_comes_first_and_the_typed_calories_stay() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put("servings", "x")
    form.put(KCAL, "많이")

    again = Form(page(form.submit(web)))

    assert again.focused == ["f-servings"]
    assert again.all(KCAL) == ["많이", "180", "0"]


# ── 배포 전에 연 화면 ────────────────────────────────────────────────────────


def old_lines(*lines: tuple[str, str], **values: Any) -> dict[str, Any]:
    """칼로리 칸이 생기기 전 화면이 보내는 칸."""
    names, amounts = [name for name, _ in lines], [amount for _, amount in lines]
    return old_form(ingredient_name=names, ingredient_amount=amounts, **values)


AS_READ = [(name, amount) for name, amount, _ in THREE]


@pytest.mark.parametrize("url", ["save", "edit"])
def test_the_old_form_keeps_the_calories_of_unchanged_lines(url: str) -> None:
    web, user = signed_in()
    number = add(user, THREE)
    sent = old_lines(("간장", "3큰술"), ("두부", "1모"), ("물", "1컵"), kcal_per_serving="999")

    assert web.post(f"/recipes/{number}/{url}/", sent).status_code == 302

    changed = [("간장", "3큰술", None), *THREE[1:]]
    assert lines_of(user, number) == changed


@pytest.mark.parametrize(
    ("sent", "kept"),
    [
        # 그대로.
        ([("설탕", "1"), ("파", "1"), ("설탕", "1")], [48, 5, 96]),
        # 앞 줄을 뺐다. 남은 「설탕」은 뒤의 것이다.
        ([("파", "1"), ("설탕", "1")], [5, 96]),
        # 가운데를 바꿨다.
        ([("설탕", "1"), ("마늘", "1"), ("설탕", "1")], [48, None, 96]),
        # 앞 「설탕」의 양을 바꿨다. 뒤의 것이 앞의 값을 받지 않는다.
        ([("설탕", "2"), ("파", "1"), ("설탕", "1")], [None, 5, 96]),
        # 차례를 바꿔 적었다.
        ([("파", "1"), ("설탕", "1"), ("설탕", "1")], [5, 48, 96]),
    ],
)
def test_the_old_form_does_not_swap_the_calories_of_twin_lines(
    sent: list[tuple[str, str]], kept: list[int | None]
) -> None:
    web, user = signed_in()
    number = add(user, [("설탕", "1", 48), ("파", "1", 5), ("설탕", "1", 96)])

    assert web.post(save_url(number), old_lines(*sent)).status_code in (200, 302)

    assert [kcal for _, _, kcal in lines_of(user, number)] == kept


@pytest.mark.parametrize(
    ("sent", "status"),
    [({"add_row": "1"}, 200), ({"del_row": "3"}, 200), ({"servings": "0"}, 400)],
)
def test_the_drawer_drawn_again_from_the_old_form_keeps_the_calories(
    sent: dict[str, str], status: int
) -> None:
    web, user = signed_in()
    number = add(user, THREE)

    drawn = web.post(save_url(number), old_lines(*AS_READ, **sent))

    assert drawn.status_code == status
    again = Form(page(drawn))
    assert again.action == f"/recipes/{number}/save-lines/"
    assert again.all(KCAL)[:2] == ["20", "180"]
    again.put("servings", "4")
    again.put(AMOUNT, "2모", at=1)
    assert again.submit(web).status_code == 302
    kept = [kcal for _, _, kcal in lines_of(user, number)]
    assert kept == [20, 360] + ([] if sent.get("del_row") else [0])


def test_the_old_form_meets_a_later_save_and_keeps_the_stored_calories() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    edit_lines(user, number, [("간장", "2큰술", 30), *THREE[1:]])

    clash = web.post(save_url(number), old_lines(*AS_READ, servings="4"))

    assert clash.status_code == 409
    shown = Form(page(clash))
    assert shown.action == f"/recipes/{number}/save-lines/"
    assert shown.all(KCAL) == []
    assert "<dt>재료</dt>" not in shown.html
    assert "<dt>1인분 칼로리</dt><dd>가족: 약 105kcal</dd><dd>내 값: 약 53kcal</dd>" in shown.html
    assert shown.submit(web, keep="mine").status_code == 302
    assert held(user, number).servings == 4
    assert [kcal for _, _, kcal in lines_of(user, number)] == [30, 180, 0]


# ── 비교 화면 ────────────────────────────────────────────────────────────────


def test_the_comparison_shows_what_will_be_saved_and_saves_it() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    edit_lines(user, number, [("간장", "2큰술", 30), *THREE[1:]])
    form.put(AMOUNT, "2모", at=1)

    clash = form.submit(web)

    assert clash.status_code == 409
    shown = Form(page(clash))
    assert (
        "<dt>1인분 칼로리</dt><dd>가족: 약 105kcal</dd><dd>내 값: 약 190kcal</dd>"
    ) in shown.html
    assert (
        "<dt>재료</dt><dd>가족: 간장 2큰술 30kcal, 두부 1모 180kcal, 물 1컵 0kcal</dd>"
        "<dd>내 값: 간장 2큰술 20kcal, 두부 2모 360kcal, 물 1컵 0kcal</dd>"
    ) in shown.html
    assert shown.submit(web, keep="theirs").status_code == 302
    assert lines_of(user, number)[0] == ("간장", "2큰술", 30)
    assert shown.submit(web, keep="mine").status_code == 302
    mine = [THREE[0], ("두부", "2모", 360), THREE[2]]
    assert lines_of(user, number) == mine


def test_a_wrong_value_comes_before_the_comparison() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    edit_lines(user, number, [("간장", "2큰술", 30), *THREE[1:]])
    form.put(KCAL, "-1")

    assert form.submit(web).status_code == 400


# ── 기록 화면 ────────────────────────────────────────────────────────────────


def change_html(web: Client, after: Any) -> tuple[str, str]:
    """저장 뒤 알림의 되돌리기 주소와 기록 화면의 그 묶음."""
    undo = undo_url(page(web.get(after["Location"])))
    return undo, batch_html(page(web.get(LOG)), int(undo.split("/")[2]))


def test_the_log_shows_the_calories_of_each_line_and_the_serving() -> None:
    web, user = signed_in()
    number = add(user, [("간장", "2큰술", None), ("두부", "1모", 180)])
    form = open_form(web, number)
    form.put(KCAL, "20", at=0)

    undo, shown = change_html(web, form.submit(web))

    for words in ("1인분 약 90kcal 이상", "1인분 약 100kcal", "재료 고침", "간장 칼로리 없음"):
        assert words in shown
    assert "두부" not in shown
    web.post(undo, {"next": LOG})
    assert lines_of(user, number)[0] == ("간장", "2큰술", None)


def test_the_log_shows_the_serving_when_only_the_servings_changed() -> None:
    web, user = signed_in()
    number = add(user, THREE)
    form = open_form(web, number)
    form.put("servings", "4")

    _, shown = change_html(web, form.submit(web))

    assert "1인분 약 100kcal" in shown and "1인분 약 50kcal" in shown
    assert "재료 고침" not in shown


@pytest.mark.parametrize("values", [(520, 520), (520, 480)])
def test_a_batch_of_the_old_image_is_shown_and_undone(values: tuple[int, int]) -> None:
    web, user = signed_in()
    number = add(user, [("간장", "2큰술", None)])
    old = save(user, records.UpdateRecipe(str(number), 1, name="두부조림")).batch
    assert old is not None
    with at_home(user):
        change = Change.objects.get(batch_id=old)
        assert change.before is not None and change.after is not None
        change.before["kcal_per_serving"], change.after["kcal_per_serving"] = values
        change.save()

    shown = batch_html(page(web.get(LOG)), old)

    assert "두부조림" in shown and "kcal" not in shown and "칼로리" not in shown
    web.post(f"/undo/{old}/", {"next": LOG})
    assert held(user, number).name == "조림"
