"""식단 넣기와 요리 고치기 화면(명세 5절, 규칙 2–4, S10·S18·S19). 여기의 폼 보내기는 스크립트가 없는
브라우저가 보내는 것과 같다."""

import re
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from accounts import homes
from accounts.homes import Access
from config.tests.support import at_home, join
from stock import completion, meals, records
from stock.models import Meal
from web.tests.test_meal_pages import apply, count, have, login, main, meal, page, today, words
from web.tests.test_recipe_edit import Form, cook
from web.tests.test_stock_pages import undo_url

pytestmark = pytest.mark.django_db


class Sheet(Form):
    """서랍의 폼이 보낼 것. 고르지 않은 라디오와 체크는 보내지 않는다."""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        held = dict(attrs)
        unpicked = held.get("type") in ("radio", "checkbox") and "checked" not in held
        if not (tag == "input" and unpicked):
            super().handle_starttag(tag, attrs)

    def one(self, name: str) -> str:
        (value,) = self.all(name)
        return value

    def set(self, name: str, value: str, at: int = 0) -> None:
        [field for field in self.fields if field[0] == name][at][1] = value

    def send(self, web: Client, *pressed: tuple[str, str]) -> Any:
        data: dict[str, list[str]] = {}
        for name, value in [*self.fields, *pressed]:
            data.setdefault(name, []).append(value)
        return web.post(self.action, data)


@pytest.fixture
def owner() -> User:
    user = User.objects.create(username="owner")
    homes.create_home(user, "우리 집", 2)
    return user


@pytest.fixture
def web(owner: User) -> Client:
    return login(owner)


@pytest.fixture
def me(owner: User) -> Iterator[Principal]:
    with at_home(owner) as principal:
        yield principal


def stew(me: Principal, name: str = "두부찌개") -> int:
    lines = [records.Ingredient("두부", "1모", kcal=240), records.Ingredient("소금", "약간")]
    steps = [{"method": "손질", "ingredients": [{"name": "두부", "amount": "1모"}], "text": "썬다"}]
    return int(apply(me, records.AddRecipe(name, 2, lines, steps)))


def parsed(response: Any) -> Sheet:
    """속성 안의 따옴표가 살아 있게 풀지 않은 HTML 을 읽는다."""
    return Sheet(response.content.decode())


def sheet(web: Client, url: str) -> Sheet:
    response = web.get(url)
    assert response.status_code == 200, url
    return parsed(response)


def body(response: Any) -> str:
    from html import unescape

    return unescape(str(response.content.decode()))


def only_meal(me: Principal) -> Meal:
    (found,) = meals.list_meals(me)
    return found


def uses(found: Meal) -> list[tuple[str, str, str]]:
    """(재료, 양, 쓸 재고)."""
    said = []
    for line in found.ingredients:
        use = line["use"]
        held = {
            "none": "-",
            "count": f"{use.get('name')} {use.get('count')}{use.get('unit')}",
            "state": f"{use.get('name')} →{use.get('left')}",
        }
        said.append((line["name"], line["amount"], held[use["type"]]))
    return said


# ── 골라 넣기 ────────────────────────────────────────────────────────────────


def test_a_picked_recipe_is_added_for_four(me: Principal, web: Client) -> None:
    """S10."""
    recipe = stew(me)
    listed = page(web, "/meals/")
    assert 'id="add-meal" href="/meals/add/"' in listed
    assert f'href="/meals/add/{recipe}/"' in page(web, "/meals/add/")

    form = sheet(web, f"/meals/add/{recipe}/")
    assert (form.one("servings"), form.one("when"), form.one("date"), form.one("slot")) == (
        "2",
        "day",
        today().isoformat(),
        "",
    )
    shown = words(page(web, f"/meals/add/{recipe}/"))
    assert "두부 1모 씀 · 재고에 없음" in shown
    assert "소금 약간 · 재고에 없음 · 장보기에 안 넣음" in shown

    # 날짜를 비우고 인분을 바꿔 보낸다 — 다시 그린 폼이 비례한 값을 보인다.
    form.set("servings", "4")
    form.set("date", "")
    response = form.send(web)
    assert response.status_code == 400
    again = parsed(response)
    assert again.all("ingredient_amount") == ["2모", "약간"]
    assert again.all("use_count") == ["2", ""]
    assert body(response).count('<span class="sc-tone-warning" data-look>') == 1
    assert "소금 약간 · 재고에 없음 · 장보기에 안 넣음 양을 확인해 주세요" in words(body(response))

    # 비례한 값을 다시 비례하지 않는다.
    again.set("date", today().isoformat())
    assert again.send(web).status_code == 302
    assert uses(only_meal(me)) == [("두부", "2모", "두부 2모"), ("소금", "약간", "-")]
    assert "두부 2모" in main(page(web, "/shopping/"))
    assert records.get_recipe(me, recipe).ingredients[0]["amount"] == "1모"


def test_changing_the_servings_without_a_script_scales_once(me: Principal, web: Client) -> None:
    recipe = stew(me)
    form = sheet(web, f"/meals/add/{recipe}/")
    form.set("servings", "4")

    assert form.send(web).status_code == 302

    found = only_meal(me)
    assert uses(found) == [("두부", "2모", "두부 2모"), ("소금", "약간", "-")]
    assert found.ingredients[0]["kcal"] == 480
    assert found.steps[0]["ingredients"][0]["amount"] == "2모"


def redrawn(web: Client, form: Sheet, servings: str) -> Sheet:
    """저장하지 못하게 날짜를 비우고 인분을 바꾼 뒤 다시 그린 폼."""
    form.set("servings", servings)
    form.set("date", "")
    response = form.send(web)
    assert response.status_code == 400
    return parsed(response)


def test_scaling_down_and_back_returns_the_written_amounts(me: Principal, web: Client) -> None:
    recipe = stew(me)
    form = redrawn(web, sheet(web, f"/meals/add/{recipe}/"), "3")
    first = form.all("ingredient_amount"), form.all("use_count"), form.all("ingredient_kcal")

    form = redrawn(web, redrawn(web, form, "1"), "3")

    assert (form.all("ingredient_amount"), form.all("use_count"), form.all("ingredient_kcal")) == (
        first
    )


def marks(html: str) -> int:
    """보이는 「양을 확인해 주세요」의 수."""
    return html.count('<span class="sc-tone-warning" data-look>')


def seasoned(me: Principal, servings: int) -> int:
    """읽히지 않는 양이 재료에 둘, 순서에 하나인 레시피."""
    lines = [
        records.Ingredient("두부", "1모 반"),
        records.Ingredient("대파", "2대"),
        records.Ingredient("소금", "약간"),
    ]
    salt = {"name": "소금", "amount": "약간"}
    steps = [{"method": "손질", "ingredients": [salt], "text": "썬다"}]
    return int(apply(me, records.AddRecipe(f"{servings}인분 국", servings, lines, steps)))


def test_unread_amounts_are_marked_from_the_first_screen(me: Principal, web: Client) -> None:
    """레시피는 4인분, 집은 2인."""
    recipe = seasoned(me, 4)
    assert marks(page(web, f"/meals/add/{recipe}/")) == 2
    assert marks(page(web, f"/recipes/{recipe}/add-meal/")) == 2
    assert marks(page(web, f"/meals/add/{seasoned(me, 2)}/")) == 0

    form = sheet(web, f"/meals/add/{recipe}/")
    form.set("date", "")
    form.set("servings", "4")
    response = form.send(web)
    assert marks(body(response)) == 0
    form = parsed(response)
    form.set("servings", "3")
    assert marks(body(form.send(web))) == 2


def test_the_mark_is_gone_once_the_meal_is_saved(me: Principal, web: Client) -> None:
    form = sheet(web, f"/meals/add/{seasoned(me, 2)}/")
    form.set("servings", "4")
    assert form.send(web).status_code == 302
    number = only_meal(me).pk
    assert marks(page(web, f"/meals/{number}/edit/")) == 0

    form = sheet(web, f"/meals/{number}/edit/")
    form.set("servings", "6")
    form.set("name", "")
    response = form.send(web)
    # 저장하기 전에는 재료와 순서에 보인다.
    assert marks(body(response)) == 3
    form = parsed(response)
    form.set("name", "국")
    assert form.send(web).status_code == 302
    assert marks(page(web, f"/meals/{number}/edit/")) == 0

    version = meals.get_meal(me, number).version
    apply(me, meals.UpdateMeal(str(number), version, servings=3, by_ai=True))
    assert marks(page(web, f"/meals/{number}/edit/")) == 0


def test_an_unfinished_number_of_servings_leaves_the_ingredients(
    me: Principal, web: Client
) -> None:
    recipe = stew(me)
    for sent in ("", "0", "100", "두"):
        form = sheet(web, f"/meals/add/{recipe}/")
        form.set("servings", sent)
        response = form.send(web)

        assert response.status_code == 400, sent
        assert parsed(response).all("ingredient_amount") == ["1모", "약간"]
    assert not meals.list_meals(me)


def test_anytime_saves_no_date_and_the_choices_survive_a_redraw(me: Principal, web: Client) -> None:
    have(me, "소금", "plenty")
    recipe = stew(me)
    form = sheet(web, f"/meals/add/{recipe}/")
    form.set("use_type", "state", 1)
    form.set("use_left", "none", 1)
    form.set("slot", "저녁")
    form.fields.append(["use_buy", "2"])
    form = redrawn(web, form, "2")
    assert (form.all("use_type"), form.all("use_left")[1], form.one("use_buy")) == (
        ["count", "state"],
        "none",
        "2",
    )
    assert form.one("slot") == "저녁"

    form.set("when", "any")
    assert form.send(web).status_code == 302

    found = only_meal(me)
    assert (found.planned_on, found.slot) == (None, "")
    assert found.ingredients[1]["use"] == {
        "type": "state",
        "name": "소금",
        "left": "none",
        "buy": True,
    }


def test_the_notice_after_adding_undoes_and_a_double_send_adds_once(
    me: Principal, web: Client
) -> None:
    recipe = stew(me)
    form = sheet(web, f"/meals/add/{recipe}/")

    assert form.send(web).status_code == 302
    assert form.send(web).status_code == 302

    found = only_meal(me)
    shown = page(web, "/meals/")
    assert "두부찌개를 식단에 넣었습니다." in shown
    assert f'id="meal-{found.pk}"' in shown


def test_the_focus_goes_to_the_result_after_adding_editing_and_undoing(  # S18
    me: Principal, web: Client
) -> None:
    on_notice = 'data-say="live" tabindex="-1" autofocus'
    recipe = stew(me)
    sheet(web, f"/meals/add/{recipe}/").send(web)
    added = page(web, "/meals/")
    number = only_meal(me).pk

    form = sheet(web, f"/meals/{number}/edit/")
    form.set("name", "얼큰 두부찌개")
    form.send(web)
    edited = page(web, f"/meals/{number}/")
    web.post(undo_url(edited), {"next": f"/meals/{number}/"})
    undone = page(web, f"/meals/{number}/")

    assert on_notice in added and on_notice in edited and on_notice in undone
    assert "되돌렸습니다." in undone


def test_the_recipe_page_opens_the_form_with_that_recipe(me: Principal, web: Client) -> None:
    recipe = stew(me)
    assert f'id="plan-recipe" href="/recipes/{recipe}/add-meal/"' in page(
        web, f"/recipes/{recipe}/"
    )

    html = page(web, f"/recipes/{recipe}/add-meal/")

    assert "두부찌개 식단에 넣기" in html
    assert f'data-close="/recipes/{recipe}/#plan-recipe"' in html
    # `ask.js` 는 고친 것이 있으면 이 링크도 닫기처럼 묻는다.
    assert 'href="/meals/add/" data-leaves>다른 레시피</a>' in html
    assert Sheet(html).send(web).status_code == 302


def test_a_recipe_deleted_while_picked_leads_back_to_the_list(me: Principal, web: Client) -> None:
    recipe = stew(me)
    stew(me, "순두부찌개")
    form = sheet(web, f"/meals/add/{recipe}/")
    apply(me, records.RemoveRecipe(str(recipe), records.get_recipe(me, recipe).version))

    response = form.send(web)

    assert response.status_code == 409
    assert meals.NO_RECIPE in body(response)
    assert "순두부찌개" in body(response)
    assert web.get(f"/meals/add/{recipe}/").status_code == 404
    assert web.get(f"/recipes/{recipe}/add-meal/").status_code == 404
    assert not meals.list_meals(me)


def test_a_recipe_changed_while_picked_is_shown_again(me: Principal, web: Client) -> None:
    recipe = stew(me)
    form = sheet(web, f"/meals/add/{recipe}/")
    form.set("use_type", "none", 0)
    form.set("servings", "4")
    held = records.get_recipe(me, recipe)
    lines = [records.Ingredient("두부", "1모", kcal=240), records.Ingredient("대파", "1대")]
    apply(me, records.UpdateRecipe(str(recipe), held.version, ingredients=lines))

    response = form.send(web)

    assert response.status_code == 409
    assert meals.MOVED_RECIPE in body(response)
    again = parsed(response)
    assert again.all("ingredient_name") == ["두부", "대파"]
    assert again.all("ingredient_amount") == ["2모", "2대"]
    # 그대로인 줄은 고른 것을 잇는다.
    assert again.all("use_type") == ["none", "count"]
    assert not meals.list_meals(me)
    assert again.send(web).status_code == 302
    assert uses(only_meal(me)) == [("두부", "2모", "-"), ("대파", "2대", "대파 2대")]


# ── 요리 고치기 ──────────────────────────────────────────────────────────────


def planned(me: Principal) -> int:
    have(me, "두부", much="3", unit="모")
    have(me, "대파", "plenty")
    lines = [
        meals.MealIngredient("두부", "1모", kcal=240, use=count("두부")),
        meals.MealIngredient("대파", "1대", use=meals.StateUse("대파", "little", False, "냉장", 7)),
        meals.MealIngredient("소금", "약간", use=meals.NoUse()),
    ]
    steps = [{"method": "손질", "ingredients": [{"name": "두부", "amount": "1모"}], "text": "썬다"}]
    return int(
        apply(
            me,
            meals.AddMeal(
                name="두부찌개",
                servings=2,
                ingredients=lines,
                steps=steps,
                planned_on=today(),
                slot="저녁",
            ),
        )
    )


def test_saving_an_untouched_meal_changes_nothing(me: Principal, web: Client) -> None:
    number = planned(me)
    assert f'id="edit-meal" href="/meals/{number}/edit/"' in page(web, f"/meals/{number}/")
    form = sheet(web, f"/meals/{number}/edit/")

    response = form.send(web)

    assert (response.status_code, response["Location"]) == (302, f"/meals/{number}/")
    assert "바뀐 것이 없습니다." in page(web, f"/meals/{number}/")
    assert meals.get_meal(me, number).version == 1


def test_editing_keeps_the_place_and_keeping_days_the_form_has_no_field_for(
    me: Principal, web: Client
) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("name", "얼큰 두부찌개")

    assert form.send(web).status_code == 302

    found = meals.get_meal(me, number)
    assert found.name == "얼큰 두부찌개"
    assert found.ingredients[1]["use"] == {
        "type": "state",
        "name": "대파",
        "left": "little",
        "buy": False,
        "place": "냉장",
        "keep_days": 7,
    }
    assert "얼큰 두부찌개 식단을 고쳤습니다." in page(web, f"/meals/{number}/")


def test_the_count_follows_the_amount_until_it_is_typed(me: Principal, web: Client) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("ingredient_amount", "2모", 0)
    assert form.send(web).status_code == 302
    assert uses(meals.get_meal(me, number))[0] == ("두부", "2모", "두부 2모")
    # 순서의 양은 그대로라 재료와 다르다고 보인다.
    assert "재료는 2모" in words(page(web, f"/meals/{number}/edit/"))

    form = sheet(web, f"/meals/{number}/edit/")
    form.set("use_count", "1", 0)
    assert form.send(web).status_code == 302
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("ingredient_amount", "3모", 0)
    assert form.send(web).status_code == 302

    assert uses(meals.get_meal(me, number))[0] == ("두부", "3모", "두부 1모")


def test_a_value_fixed_after_the_servings_changed_is_the_new_amount(
    me: Principal, web: Client
) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("servings", "4")
    form.set("name", "")
    response = form.send(web)
    assert response.status_code == 400
    form = parsed(response)
    assert form.all("ingredient_amount") == ["2모", "2대", "약간"]
    assert form.all("s-1-in_amount") == ["2모"]

    form.set("ingredient_amount", "3모", 0)
    form.set("name", "두부찌개")
    form.set("servings", "2")
    assert form.send(web).status_code == 302

    # 3모는 4인분의 양이 아니라 저장하는 폼에서 친 2인분의 양이다(스크립트가 없으면 함께 보낸다).
    assert uses(meals.get_meal(me, number))[0][1] == "3모"


def test_a_value_fixed_on_the_redrawn_form_scales_from_there(me: Principal, web: Client) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("servings", "4")
    form.set("name", "")
    form = parsed(form.send(web))
    form.set("ingredient_amount", "3모", 0)
    form = parsed(form.send(web))
    assert form.all("ingredient_amount")[0] == "3모"

    form.set("servings", "2")
    form.set("name", "두부찌개")
    assert form.send(web).status_code == 302

    assert uses(meals.get_meal(me, number))[0][1] == "1.5모"


def test_a_wrong_line_opens_and_takes_the_focus(me: Principal, web: Client) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("ingredient_name", "", 1)

    response = form.send(web)

    assert response.status_code == 400
    html = body(response)
    assert '<details class="pt-fold" data-line="2" open>' in html
    assert '<details class="pt-fold" data-line="1">' in html
    again = Sheet(html)
    assert again.focused == ["ingredient_name="]
    assert again.invalid == ["ingredient_name"]


def test_lines_are_added_and_removed_without_a_script(me: Principal, web: Client) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")

    response = form.send(web, ("add_row", "1"))
    assert response.status_code == 200
    form = parsed(response)
    assert form.all("ingredient_name") == ["두부", "대파", "소금", ""]
    form.set("ingredient_name", "양파", 3)
    form.set("ingredient_amount", "2개", 3)
    form = Sheet(body(form.send(web, ("del_row", "3"))))
    assert form.all("ingredient_name") == ["두부", "대파", "양파"]
    assert meals.get_meal(me, number).version == 1

    assert form.send(web).status_code == 302
    assert uses(meals.get_meal(me, number))[2] == ("양파", "2개", "양파 2개")


def test_a_text_step_and_old_values_survive_an_untouched_save(me: Principal, web: Client) -> None:
    lines = [meals.MealIngredient("두부", "1모", use=meals.NoUse())]
    number = int(apply(me, meals.AddMeal(name="두부", ingredients=lines, steps=["데친다"])))
    old = ["데친다\n\n간장을 곁들인다", cook("굽는다", method="옛 조리법", heat="센 불", celsius=1)]
    Meal.objects.filter(pk=number).update(steps=old)

    form = sheet(web, f"/meals/{number}/edit/")
    form.set("name", "데친 두부")
    assert form.send(web).status_code == 302

    found = meals.get_meal(me, number)
    assert (found.name, found.steps) == ("데친 두부", old)


def test_meal_drawers_stay_over_the_bottom_menu(me: Principal, web: Client) -> None:
    """스크립트가 없으면 서랍이 최상위 층이 아니다. `data-over-menu` 가 없으면 아래 메뉴가 맨 아래
    단추를 덮는다."""
    recipe = stew(me)
    number = planned(me)
    meal(me, "두부조림", count("양파"))
    data = {"name": "양파", "need_unit": "모", "seen": "1", "checked": "1", "was": "0"}
    web.post("/shopping/meals/check/", data)
    (bought,) = re.findall(r'href="(/shopping/meals/\d+/)"', page(web, "/shopping/"))

    for url in (
        "/meals/add/",
        f"/meals/add/{recipe}/",
        f"/meals/{number}/edit/",
        f"/meals/{number}/done/",
        f"/meals/{number}/save-recipe/",
        bought,
    ):
        assert " data-over-menu open>" in page(web, url), url


def test_another_persons_edit_is_compared_with_mine(me: Principal, web: Client) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("use_count", "2", 0)
    form.set("slot", "점심")
    form.set("date", (today() + timedelta(days=1)).isoformat())
    apply(me, meals.UpdateMeal(str(number), 1, name="두부전골"))

    response = form.send(web)

    assert response.status_code == 409
    # 견주는 화면을 닫으면 내 값이 사라지니 닫을 때 묻는다.
    assert "data-ask data-dirty>" in body(response) and "app/ask.js" in body(response)
    assert " data-over-menu open>" in body(response)
    shown = words(body(response))
    assert "이름 가족: 두부전골 내 값: 두부찌개" in shown
    assert "저녁 내 값:" in shown and "점심" in shown
    kept = "대파 → 조금 · 냉장 · 보관 7일, 소금 그대로"
    assert f"두부 1모, {kept} 내 값: 두부 2모, {kept}" in shown
    clash = parsed(response)
    assert clash.send(web, ("keep", "mine")).status_code == 302
    found = meals.get_meal(me, number)
    assert (found.name, found.slot, uses(found)[0][2]) == ("두부찌개", "점심", "두부 2모")


@pytest.mark.parametrize("name", ["두부찌개", "두부전골"], ids=["untouched", "renamed"])
def test_the_comparison_shows_where_and_how_long_to_keep(
    me: Principal, web: Client, name: str
) -> None:
    """보관할 곳과 보관 일수만 달라도 다른 것이다."""
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("name", name)
    lines = [
        meals.MealIngredient("두부", use=meals.CountUse("두부", Decimal(1), "모", "냉동", 30)),
        meals.MealIngredient("대파"),
        meals.MealIngredient("소금"),
    ]
    apply(me, meals.UpdateMeal(str(number), 1, ingredients=lines, by_ai=True))

    response = form.send(web)

    assert response.status_code == 409
    kept = "대파 → 조금 · 냉장 · 보관 7일, 소금 그대로"
    said = f"쓸 재고 가족: 두부 1모 · 냉동 · 보관 30일, {kept} 내 값: 두부 1모, {kept}"
    assert said in words(body(response))


def test_keeping_their_values_saves_nothing(me: Principal, web: Client) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("slot", "점심")
    apply(me, meals.UpdateMeal(str(number), 1, name="두부전골"))
    clash = parsed(form.send(web))

    assert clash.send(web, ("keep", "theirs")).status_code == 302

    assert (meals.get_meal(me, number).slot, meals.get_meal(me, number).version) == ("저녁", 2)


@pytest.mark.parametrize("gone", ["done", "deleted"])
def test_a_meal_finished_or_deleted_meanwhile_is_not_saved(
    me: Principal, web: Client, gone: str
) -> None:
    number = planned(me)
    form = sheet(web, f"/meals/{number}/edit/")
    form.set("name", "두부전골")
    change = completion.CompleteMeal if gone == "done" else meals.RemoveMeal
    apply(me, change(str(number), 1))

    response = form.send(web)

    assert (response.status_code, response["Location"]) == (302, "/meals/")
    assert "그 요리는 이미 해 먹었거나 지워졌습니다. 저장하지 않았습니다." in page(web, "/meals/")


def test_a_finished_meal_has_no_edit_form(me: Principal, web: Client) -> None:
    number = planned(me)
    apply(me, completion.CompleteMeal(str(number), 1))

    assert "edit-meal" not in page(web, f"/meals/{number}/")
    assert web.get(f"/meals/{number}/edit/")["Location"] == f"/meals/{number}/"


def test_more_than_a_hundred_left_meals_is_said_on_the_form(
    me: Principal, web: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    recipe = stew(me)
    meal(me, "카레")
    monkeypatch.setattr(meals, "MAX_LEFT", 1)

    response = sheet(web, f"/meals/add/{recipe}/").send(web)

    assert response.status_code == 400
    assert meals.FULL in body(response)


def test_readers_have_no_way_in(me: Principal, web: Client) -> None:
    number, recipe = planned(me), stew(me)
    reader = User.objects.create(username="reader")
    join(reader, Tenant.objects.get(name="우리 집"), Access.READ)
    other = login(reader)

    for url, gone in (
        ("/meals/", "add-meal"),
        (f"/meals/{number}/", "edit-meal"),
        (f"/recipes/{recipe}/", "plan-recipe"),
    ):
        assert gone not in page(other, url)
    for url in (
        "/meals/add/",
        f"/meals/add/{recipe}/",
        f"/recipes/{recipe}/add-meal/",
        f"/meals/{number}/edit/",
    ):
        assert other.get(url).status_code == 403, url
        assert other.post(url, {}).status_code == 403, url


def test_another_homes_meal_and_recipe_answer_like_missing_ones(owner: User, web: Client) -> None:
    other = User.objects.create(username="other")
    homes.create_home(other, "이웃 집", 2)
    with at_home(other) as theirs:
        number, recipe = planned(theirs), stew(theirs, "이웃 찌개")

    for url, held in (
        ("/meals/add/{}/", recipe),
        ("/recipes/{}/add-meal/", recipe),
        ("/meals/{}/edit/", number),
    ):
        for send in (web.get, web.post):
            found, missing = send(url.format(held)), send(url.format(999999))
            assert (found.status_code, found.get("Location")) == (
                missing.status_code,
                missing.get("Location"),
            ), url
            assert "이웃 찌개" not in found.content.decode()
            assert "두부찌개" not in found.content.decode()


def test_the_done_drawer_asks_before_closing_only_after_a_refusal(
    me: Principal, web: Client
) -> None:
    """닫을 때 묻기(`ask.js`)는 `data-ask` 에 붙고, `data-dirty` 면 고치지 않아도 묻는다."""
    number = planned(me)
    opened = page(web, f"/meals/{number}/done/")
    assert "data-ask>" in opened and "app/ask.js" in opened

    form = sheet(web, f"/meals/{number}/done/")
    form.set("cooked_on", "")
    refused = body(form.send(web))

    assert "data-ask data-dirty>" in refused
