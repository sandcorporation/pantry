"""식단 화면과 요리 상세(명세 5절, 규칙 5·7·9·18·19)."""

import re
from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from html import unescape
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.principal import Principal

from accounts import homes
from config.tests.support import at_home, join
from stock import meal_shopping, meals, records, services

pytestmark = pytest.mark.django_db

WEEKDAYS = "월화수목금토일"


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


def login(user: User) -> Client:
    client = Client()
    client.force_login(user)
    return client


def today() -> Any:
    return localdate(clock.now())


def count(name: str, much: str = "1", unit: str = "모") -> meals.CountUse:
    return meals.CountUse(name, Decimal(much), unit)


def apply(me: Principal, *changes: services.AnyChange) -> str:
    return str(services.apply_changes(me, list(changes)).changes[-1].id)


def meal(me: Principal, name: str, *uses: meals.Use, day: int | None = None, **sent: Any) -> int:
    """`day` 는 오늘에서 며칠 뒤. 비면 「언제든」."""
    lines = [
        meals.MealIngredient(getattr(use, "name", "물"), "1모", kcal=100, use=use) for use in uses
    ]
    planned_on = None if day is None else today() + timedelta(days=day)
    slot = "" if day is None else "저녁"
    fields: dict[str, Any] = {"ingredients": lines, "steps": ["끓인다"], "slot": slot} | sent
    return int(apply(me, meals.AddMeal(name=name, planned_on=planned_on, **fields)))


def have(me: Principal, name: str, amount: str = "count", much: str = "", unit: str = "") -> None:
    fields: dict[str, Any] = {"amount": amount}
    if much:
        fields |= {"count": Decimal(much), "unit": unit}
    apply(me, services.AddStock(name, **fields))


def recipe(me: Principal, name: str) -> int:
    lines = [records.Ingredient("두부", "1모", kcal=240)]
    return int(apply(me, records.AddRecipe(name, 2, lines, ["끓인다"])))


def page(web: Client, url: str) -> str:
    response = web.get(url)
    assert response.status_code == 200, url
    return unescape(str(response.content.decode()))


def words(html: str) -> str:
    """태그를 뺀 글."""
    return " ".join(re.sub(r"<[^>]+>", " ", html).split())


def main(html: str) -> str:
    return words(html.split("<main")[1].split(">", 1)[1].split("</main>")[0])


def hidden(html: str, action: str) -> dict[str, str]:
    """그 주소로 보내는 폼의 숨은 칸."""
    form = html.split(f'action="{action}"')[1].split("</form>")[0]
    return dict(re.findall(r'type="hidden" name="(\w+)" value="([^"]*)"', form))


def day_text(days: int) -> str:
    day = today() + timedelta(days=days)
    year = "" if day.year == today().year else f"{day.year}년 "
    return f"{year}{day.month}월 {day.day}일 ({WEEKDAYS[day.weekday()]})"


def left(me: Principal) -> list[str]:
    return [found.name for found in meals.list_meals(me)]


# ── 목록 ─────────────────────────────────────────────────────────────────────


def test_the_list_groups_past_then_days_by_slot_then_anytime(me: Principal, web: Client) -> None:
    have(me, "두부", much="1", unit="모")
    have(me, "애호박", much="2", unit="팩")
    meal(me, "카레", day=-1)
    meal(me, "두부찌개", count("두부"), day=0)
    meal(me, "계란말이", day=0, slot="")
    meal(me, "두부조림", count("두부"), day=1)
    meal(me, "애호박전", count("애호박", unit="개"))

    shown = main(page(web, "/meals/"))

    assert shown == (
        "식단 5개 레시피 골라 넣기 지난 식단 1 카레 2인분 "
        f"{day_text(-1)} 저녁 해 먹음 언제든으로 옮기기 지우기 "
        f"오늘 · {day_text(0)} 2 저녁 두부찌개 2인분 해 먹음 끼니 안 정함 계란말이 2인분 해 먹음 "
        f"내일 · {day_text(1)} 1 저녁 두부조림 2인분 모자란 재료 1개 해 먹음 "
        "언제든 1 애호박전 2인분 확인 1개 해 먹음"
    )


def test_the_menu_has_six_items_on_the_meal_screens(web: Client) -> None:  # S19
    html = page(web, "/meals/")
    menu = html.split('aria-label="주 메뉴">')[1].split("</nav>")[0]

    assert words(menu).split() == ["재고", "식단", "장보기", "레시피", "기록", "집"]


def test_an_empty_list_with_recipes_offers_to_pick_one(me: Principal, web: Client) -> None:
    recipe(me, "된장찌개")

    assert main(page(web, "/meals/")) == "식단 식단이 없습니다 레시피 골라 넣기"


def test_an_empty_list_without_recipes_gives_words_for_the_ai(web: Client) -> None:
    assert main(page(web, "/meals/")) == (
        "식단 식단이 없습니다 AI에게 「집에 있는 걸로 이번 주 저녁 세 번 짜 줘」라고 하세요"
    )


# ── 언제든으로 옮기기 · 지우기 ───────────────────────────────────────────────


def test_a_past_meal_moves_to_anytime_and_back(me: Principal, web: Client) -> None:  # S12
    have(me, "두부", much="2", unit="모")
    number = meal(me, "카레", count("두부"), day=-1)
    url = f"/meals/{number}/anytime/"
    before = page(web, "/meals/")
    sent = hidden(before, url)
    assert "지난 식단 1 카레" in main(before)

    web.post(url, sent)
    web.post(url, sent)
    shown = page(web, "/meals/")

    # 날짜가 지난 것도, 옮긴 것도 재고를 건드리지 않는다.
    assert [(item.name, item.count) for item in services.list_stock(me)] == [("두부", Decimal(2))]

    moved = meals.get_meal(me, number)
    assert (moved.planned_on, moved.slot, moved.version) == (None, "", 2)
    assert "카레를 언제든으로 옮겼습니다." in shown and "지난 식단" not in shown
    assert re.search(rf'id="meal-{number}"[^>]* autofocus', shown)

    web.post(re.findall(r'action="(/undo/\d+/)"', shown)[0])

    assert meals.get_meal(me, number).planned_on == today() - timedelta(days=1)


def test_removing_a_meal_removes_its_shortage_and_undo_brings_it_back(
    me: Principal, web: Client
) -> None:
    number = meal(me, "두부조림", count("두부", "2"), day=-1)
    assert [line.name for line in meal_shopping.tally(me).lines] == ["두부"]
    url = f"/meals/{number}/delete/"
    sent = hidden(page(web, "/meals/"), url)

    assert web.post(url, sent)["Location"] == "/meals/"
    shown = page(web, "/meals/")

    assert left(me) == [] and "두부조림을 식단에서 지웠습니다." in shown
    assert not meal_shopping.tally(me).lines

    web.post(re.findall(r'action="(/undo/\d+/)"', shown)[0])

    assert left(me) == ["두부조림"]


def test_a_meal_changed_meanwhile_is_not_removed(me: Principal, web: Client) -> None:
    number = meal(me, "카레")
    apply(me, meals.UpdateMeal(str(number), 1, name="짜장"))

    response = web.post(f"/meals/{number}/delete/", {"version": "1", "request_key": "k"})

    assert response["Location"] == f"/meals/{number}/"
    assert "다른 사람이 먼저 고쳤습니다. 다시 확인해 주세요." in page(web, response["Location"])
    assert left(me) == ["짜장"]


@pytest.mark.parametrize("action", ["delete", "anytime"])
def test_a_completed_meal_is_shown_but_not_changed(me: Principal, web: Client, action: str) -> None:
    have(me, "두부", much="2", unit="모")
    number = meal(me, "두부찌개", count("두부"), day=0)
    apply(me, services.CompleteMeal(str(number), 1))

    response = web.post(f"/meals/{number}/{action}/", {"version": "1", "request_key": "k"})
    shown = page(web, response["Location"])

    assert meals.get_meal(me, number).planned_on == today()
    assert "이미 완료한 요리입니다." in shown
    assert "두부 1모 100kcal 순서 끓인다" in main(shown)
    assert "쓸 재고" not in shown and "지우기" not in shown and "레시피로 저장" in shown


def test_another_homes_meal_answers_like_a_missing_one(owner: User, web: Client) -> None:
    other = User.objects.create(username="other")
    homes.create_home(other, "이웃 집", 2)
    with at_home(other) as theirs:
        number = meal(theirs, "카레")
    data = {"version": "1", "request_key": "k", "to": "new"}

    for path in ("", "delete/", "anytime/", "save-recipe/"):
        send = web.get if not path else web.post
        found = send(f"/meals/{number}/{path}", data)
        missing = send(f"/meals/999999/{path}", data)

        assert found.status_code == missing.status_code == 404, path
        assert "카레" not in found.content.decode()
    with at_home(other) as theirs:
        assert left(theirs) == ["카레"] and records.list_recipes(theirs) == []


# ── 요리 상세 ────────────────────────────────────────────────────────────────


def test_each_ingredient_shows_its_stock_the_meals_before_and_the_shortage(
    me: Principal, web: Client
) -> None:
    have(me, "두부", much="2", unit="모")
    have(me, "대파", "plenty")
    have(me, "애호박", much="2", unit="팩")
    have(me, "간장", "plenty")
    meal(me, "두부찌개", count("두부"), day=0)
    uses: list[meals.CountUse | meals.StateUse] = [
        count("두부", "2"),
        meals.StateUse("대파", "little", buy=True),
        count("애호박", unit="개"),
        meals.StateUse("마늘", "little", buy=True),
        meals.StateUse("파슬리", "none", buy=False),
    ]
    lines = [meals.MealIngredient(use.name, "약간", use=use) for use in uses]
    lines += [meals.MealIngredient(name, "약간") for name in ("간장", "부침가루", "물")]
    number = meal(me, "두부조림", day=1, ingredients=lines)

    shown = main(page(web, f"/meals/{number}/"))

    assert f"{day_text(1)} 저녁 · 2인분" in shown
    listed = shown.split("재료 ")[1].split(" 순서")[0]
    assert listed == (
        "두부 약간 쓸 재고 두부 2모 지금 2모 두부찌개에 1모 쓸 예정 모자람 1모 "
        "대파 약간 쓸 재고 대파 → 쓰고 나면 조금 지금 넉넉함 "
        "애호박 약간 쓸 재고 애호박 1개 2팩 있음 · 1개 필요 확인 "
        "마늘 약간 쓸 재고 마늘 → 쓰고 나면 조금 재고에 없음 사야 함 "
        "파슬리 약간 쓸 재고 파슬리 → 쓰고 나면 없음 재고에 없음 · 장보기에 안 넣음 "
        "간장 약간 재고 넉넉함 · 그대로 둠 "
        "부침가루 약간 재고에 없음 · 장보기에 안 넣음 "
        "물 약간"
    )


def test_an_uncountable_stock_and_the_third_meal_before_are_said(
    me: Principal, web: Client
) -> None:
    have(me, "계란", much="10", unit="개")
    have(me, "쌀", "plenty")
    for name in ("계란말이", "계란찜", "계란국"):
        meal(me, name, count("계란", "3", "개"), day=0)
    number = meal(me, "볶음밥", count("계란", "1", "개"), count("쌀", "1", "컵"), day=1)

    shown = main(page(web, f"/meals/{number}/"))

    assert "계란말이에 3개, 계란찜에 3개 외 1개 쓸 예정" in shown
    assert "쌀 1컵 지금 넉넉함 개수를 셀 수 없음" in shown


def test_the_detail_shows_kcal_and_the_source_recipe(me: Principal, web: Client) -> None:
    source = recipe(me, "된장찌개")
    number = int(apply(me, meals.AddMeal(recipe_id=source)))

    shown = page(web, f"/meals/{number}/")

    assert "언제든 · 2인분 · 1인분 약 120kcal · 레시피 된장찌개" in main(shown)
    assert f'href="/recipes/{source}/"' in shown


# ── 레시피에도 저장 ──────────────────────────────────────────────────────────


def from_recipe(me: Principal) -> tuple[int, int]:
    """레시피에서 가져와 재료를 고친 요리."""
    source = recipe(me, "된장찌개")
    number = int(apply(me, meals.AddMeal(recipe_id=source)))
    lines = [meals.MealIngredient("두부", "2모", kcal=480)]
    apply(me, meals.UpdateMeal(str(number), 1, ingredients=lines))
    return number, source


def press(web: Client, number: int, to: str, **sent: str) -> Any:
    url = f"/meals/{number}/save-recipe/"
    data = hidden(page(web, url), url) | {"name": "된장찌개", "to": to}
    return web.post(url, data | sent)


def test_saving_offers_both_and_neither_is_the_default(me: Principal, web: Client) -> None:
    number, _ = from_recipe(me)
    url = f"/meals/{number}/save-recipe/"

    shown = page(web, url)
    form = shown.split(f'action="{url}"')[1].split("</form>")[0]

    assert re.findall(r"<button[^>]*>", form)[0] == "<button disabled hidden>"
    assert 'value="old">원래 레시피 바꾸기' in form and 'value="new">새 레시피로 저장' in form
    assert form.count('class="sc-btn sc-btn--secondary"') == 2
    # 단추를 누르지 않고 보낸 폼은 저장하지 않는다.
    assert web.post(url, hidden(shown, url) | {"name": "된장찌개"}).status_code == 200
    assert len(records.list_recipes(me)) == 1


def test_overwriting_the_source_recipe_can_be_undone(me: Principal, web: Client) -> None:
    number, source = from_recipe(me)

    response = press(web, number, "old")
    shown = page(web, response["Location"])

    assert records.get_recipe(me, source).ingredients[0]["amount"] == "2모"
    assert "된장찌개 레시피를 바꿨습니다." in shown
    assert re.search(r'id="save-recipe"[^>]* autofocus', shown)

    web.post(re.findall(r'action="(/undo/\d+/)"', shown)[0])

    assert records.get_recipe(me, source).ingredients[0]["amount"] == "1모"


def test_a_recipe_changed_since_is_overwritten_only_after_asking_again(
    me: Principal, web: Client
) -> None:
    number, source = from_recipe(me)
    apply(me, records.UpdateRecipe(str(source), 1, name="시골 된장찌개"))

    asked = press(web, number, "old")
    shown = unescape(asked.content.decode())

    assert asked.status_code == 409
    assert records.get_recipe(me, source).name == "시골 된장찌개"
    assert "식단에 넣은 뒤 이 레시피가 바뀌었습니다." in shown and "그래도 바꾸기" in shown
    assert "원래 레시피 시골 된장찌개" in words(shown)
    assert "data-ask data-dirty>" in shown

    url = f"/meals/{number}/save-recipe/"
    again = web.post(url, hidden(shown, url) | {"name": "된장찌개", "to": "old"})

    assert again.status_code == 302
    assert records.get_recipe(me, source).name == "된장찌개"


def test_saving_as_a_new_recipe_once_however_often_it_is_sent(me: Principal, web: Client) -> None:
    number = meal(me, "두부조림", count("두부"))
    url = f"/meals/{number}/save-recipe/"
    shown = page(web, url)
    data = hidden(shown, url) | {"name": "두부조림", "to": "new"}
    assert "원래 레시피" not in shown and "disabled hidden" not in shown

    web.post(url, data)
    web.post(url, data)

    assert [found.name for found in records.list_recipes(me)] == ["두부조림"]


def test_a_completed_meal_is_saved_as_a_recipe(me: Principal, web: Client) -> None:
    number = meal(me, "두부조림")
    apply(me, services.CompleteMeal(str(number), 1))

    assert '<h2 class="sc-drawer-title"' in page(web, f"/meals/{number}/save-recipe/")
    assert press(web, number, "new", name="두부조림").status_code == 302
    assert [found.name for found in records.list_recipes(me)] == ["두부조림"]


def test_the_save_recipe_drawer_asks_before_closing(me: Principal, web: Client) -> None:
    """닫을 때 묻기(`ask.js`)는 `data-ask` 에 붙고, `data-dirty` 면 고치지 않아도 묻는다."""
    number = meal(me, "두부조림")
    url = f"/meals/{number}/save-recipe/"

    shown = page(web, url)
    assert "data-ask>" in shown and "app/ask.js" in shown

    refused = web.post(url, hidden(shown, url) | {"to": "new", "name": " "})
    assert "data-ask data-dirty>" in refused.content.decode()


def test_a_blank_name_and_a_stale_meal_save_nothing(me: Principal, web: Client) -> None:
    number = meal(me, "두부조림")
    url = f"/meals/{number}/save-recipe/"
    data = hidden(page(web, url), url) | {"to": "new"}

    blank = web.post(url, data | {"name": " "})

    assert blank.status_code == 400 and "이름을 적어 주세요." in unescape(blank.content.decode())

    apply(me, meals.UpdateMeal(str(number), 1, name="두부부침"))
    stale = web.post(url, data | {"name": "두부조림"})

    assert stale["Location"] == f"/meals/{number}/"
    assert "다른 사람이 먼저 고쳤습니다." in page(web, stale["Location"])
    assert records.list_recipes(me) == []


# ── 읽기만 ───────────────────────────────────────────────────────────────────


def test_a_reader_sees_the_meals_without_controls(owner: User, me: Principal) -> None:
    number = meal(me, "카레", day=-1)
    reader = User.objects.create(username="reader")
    join(reader, homes.active_membership(owner.pk).tenant, "reader")  # type: ignore[union-attr]
    web = login(reader)

    listed, shown = page(web, "/meals/"), page(web, f"/meals/{number}/")

    assert "카레" in listed and "카레" in shown
    for html in (listed, shown):
        assert "<form" not in html.split("<main")[1].split("</main>")[0]
        assert "save-recipe" not in html and "지우기" not in html
    assert web.get(f"/meals/{number}/save-recipe/").status_code == 403
