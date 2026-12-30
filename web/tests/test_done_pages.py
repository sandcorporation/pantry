"""완료 확인 화면(명세 5절, 규칙 13–17, S6·S7·S9·S11·S15·S16·S20).

폼은 스크립트 없는 브라우저처럼 보낸다. 적는 동안의 셈은 `preview` 로 같은 뷰를 부른다."""

from datetime import timedelta
from decimal import Decimal
from html.parser import HTMLParser
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from config.tests.support import join
from stock import meals, records, services
from web.tests.test_meal_pages import (
    apply,
    count,
    have,
    login,
    main,
    me,
    meal,
    owner,
    page,
    today,
    web,
    words,
)
from web.tests.test_stock_pages import undo_url

pytestmark = pytest.mark.django_db
__all__ = ["me", "owner", "web"]


class Form(HTMLParser):
    """서랍의 폼을 손대지 않고 보낼 때의 값."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.data: dict[str, str] = {}
        self.area = ""
        self.feed(html.split("<dialog")[1].split("</dialog>")[0])

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        held = dict(attrs)
        name = held.get("name")
        if tag == "textarea" and name:
            self.area = name
            self.data[name] = ""
        elif tag == "input" and name and name != "csrfmiddlewaretoken":
            if held.get("type") in ("radio", "checkbox") and "checked" not in held:
                return
            self.data[name] = held.get("value") or ""

    def handle_data(self, data: str) -> None:
        if self.area:
            self.data[self.area] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "textarea":
            self.area = ""


def url(number: int) -> str:
    return f"/meals/{number}/done/"


def opened(web: Client, number: int) -> dict[str, str]:
    return Form(page(web, url(number))).data


def drawer(html: str) -> str:
    return words(html.split("<dialog")[1].split(">", 1)[1].split("</dialog>")[0])


def said(html: str) -> list[str]:
    """낭독기가 줄마다 읽는 글."""
    return [
        part.split(">", 1)[1].split("<")[0]
        for part in html.split('class="sc-visually-hidden" id="cut-')[1:]
    ]


def stock(me: Principal) -> dict[str, str]:
    found: dict[str, str] = {}
    for item in services.list_stock(me):
        held = item.amount if item.count is None else f"{item.count.normalize():f}{item.unit}"
        found[item.name] = held
    return found


def stew(me: Principal, **sent: Any) -> int:
    """두부 2모, 대파 넉넉함에서 두부찌개(두부 1모, 대파 조금 남김, 물)."""
    have(me, "두부", much="2", unit="모")
    have(me, "대파", "plenty")
    return meal(me, "두부찌개", count("두부"), meals.StateUse("대파", "plenty"), **sent)


def test_s6_the_screen_shows_now_and_after_and_saves_the_changed_state(
    me: Principal, web: Client
) -> None:
    number = stew(me)
    rest = meal(me, "계란말이")

    html = page(web, url(number))

    assert "두부찌개 해 먹음" in drawer(html)
    assert said(html) == ["두부, 지금 2모, 1모로", "대파, 지금 넉넉함, 줄이지 않음"]
    assert "기록하고 재고 줄이기" in drawer(html)
    sent = Form(html).data | {"left.1": "little"}
    after = web.post(url(number), sent, follow=True)

    assert after.redirect_chain == [("/meals/", 302)]
    assert "두부찌개 해 먹음 · 남은 재고 두부 1모, 대파 조금" in after.content.decode()
    assert stock(me) == {"두부": "1모", "대파": "little"}
    assert [found.pk for found in meals.list_meals(me)] == [rest]
    assert [row.menu for row in records.list_cooked(me)] == ["두부찌개"]


def test_s7_undo_from_the_result_brings_the_meal_back(me: Principal, web: Client) -> None:
    number = stew(me)
    done = web.post(url(number), opened(web, number), follow=True).content.decode()

    web.post(undo_url(done), {"next": "/meals/"})

    assert 'data-say="live" tabindex="-1" autofocus' in page(web, "/meals/")
    assert stock(me) == {"두부": "2모", "대파": "plenty"}
    assert [found.pk for found in meals.list_meals(me)] == [number]
    assert records.list_cooked(me) == []


def test_the_result_notice_takes_the_focus(me: Principal, web: Client) -> None:
    number = stew(me)

    done = web.post(url(number), opened(web, number), follow=True).content.decode()

    assert 'data-say="live" tabindex="-1" autofocus' in done


def test_s9_a_used_up_ingredient_is_said_to_be_missing_from_stock(
    me: Principal, web: Client
) -> None:
    have(me, "두부", much="1", unit="모")
    services.apply_changes(me, [services.UseStock("두부", count=Decimal(1))])
    number = meal(me, "두부조림", count("두부"))

    html = page(web, url(number))
    done = web.post(url(number), Form(html).data, follow=True).content.decode()

    assert said(html) == ["두부, 지금 없음, 줄이지 않음, 재고에 없음"]
    assert "두부가 재고에 없었음" in done


def test_a_short_amount_is_said_on_the_row_and_in_the_result(me: Principal, web: Client) -> None:
    have(me, "두부", much="1", unit="모")
    number = meal(me, "두부조림", count("두부", "2"))

    html = page(web, url(number))
    done = web.post(url(number), Form(html).data, follow=True).content.decode()

    assert said(html) == ["두부, 지금 1모, 0모로, 1모 모자람"]
    assert "두부 1모 모자랐음" in done


def test_s9_an_ingredient_not_in_stock_is_listed_and_said_in_the_result(
    me: Principal, web: Client
) -> None:
    lines = [
        meals.MealIngredient("두부", "1모", use=count("두부")),
        meals.MealIngredient("참깨", "약간", use=meals.NoUse()),
        meals.MealIngredient("물", "1컵", use=meals.NoUse()),
    ]
    number = int(apply(me, meals.AddMeal(name="두부조림", ingredients=lines)))

    html = page(web, url(number))
    done = web.post(url(number), Form(html).data, follow=True).content.decode()

    assert "재고에 없음 · 장보기에 안 넣음: 참깨" in drawer(html)
    assert said(html) == ["두부, 지금 없음, 줄이지 않음, 재고에 없음"]
    assert "두부가 재고에 없었음" in done


def test_a_line_that_is_not_cut_says_the_stock_is_left_as_it_is(me: Principal, web: Client) -> None:
    have(me, "간장", "plenty")
    have(me, "참기름", much="1", unit="병")
    have(me, "두부", much="2", unit="모")
    lines = [
        meals.MealIngredient("간장", "2큰술", use=meals.NoUse()),
        meals.MealIngredient("참기름", "1큰술", use=meals.NoUse()),
        meals.MealIngredient("두부", "1모", use=count("두부")),
    ]
    number = int(apply(me, meals.AddMeal(name="두부조림", ingredients=lines)))

    html = page(web, url(number))

    assert said(html) == [
        "두부, 지금 2모, 1모로",
        "간장, 재고 넉넉함, 그대로 둠",
        "참기름, 재고 1병, 그대로 둠",
    ]
    assert "간장 재고 넉넉함 · 그대로 둠" in drawer(html)
    assert "참기름 재고 1병 · 그대로 둠" in drawer(html)

    # 쓴 양을 적으면 앞뒤 값이 보이고, 사람이 「줄이지 않기」를 켠 줄은 「그대로」다.
    sent = opened(web, number) | {"count.1": "1", "off.2": "1", "js": "1", "preview": "1"}
    del sent["off.1"]
    shown = words(web.post(url(number), sent).content.decode())
    assert "참기름, 지금 1병, 0병으로" in shown and "1병 → 0병" in shown
    assert "두부, 지금 2모, 줄이지 않음" in shown and "2모 그대로" in shown


def test_s11_leftover_servings_become_fridge_stock(me: Principal, web: Client) -> None:
    number = meal(me, "카레", servings=4)

    done = web.post(url(number), opened(web, number) | {"leftover": "2"}, follow=True)

    assert "카레 2인분 냉장" in done.content.decode()
    (item,) = services.list_stock(me)
    assert (item.name, item.count, item.unit, item.place) == ("카레", Decimal(2), "인분", "냉장")


def test_s15_the_second_person_is_told_and_stock_drops_once(
    me: Principal, web: Client, owner: User
) -> None:
    number = stew(me)
    family = User.objects.create(username="family")
    join(family, Tenant.objects.get(), "family")
    other = login(family)
    first, second = opened(web, number), opened(other, number)
    web.post(url(number), first)

    late = other.post(url(number), second, follow=True)

    assert "이미 완료한 요리입니다. 재고는 바꾸지 않았습니다." in late.content.decode()
    assert stock(me)["두부"] == "1모"
    assert len(records.list_cooked(me)) == 1


def test_a_double_press_saves_once_and_answers_the_same(me: Principal, web: Client) -> None:
    number = stew(me)
    sent = opened(web, number)

    first = web.post(url(number), sent, follow=True).content.decode()
    again = web.post(url(number), sent, follow=True).content.decode()

    assert main(again) == main(first)
    assert "두부찌개 해 먹음 · 남은 재고 두부 1모" in again
    assert stock(me)["두부"] == "1모"


def test_s16_changed_stock_is_not_saved_and_the_typed_values_stay(
    me: Principal, web: Client
) -> None:
    number = stew(me)
    sent = opened(web, number) | {"count.0": "0.5", "note": "싱거움", "leftover": "1"}
    (tofu,) = [item for item in services.list_stock(me) if item.name == "두부"]
    services.apply_changes(
        me,
        [
            services.UpdateStock(
                str(tofu.pk), tofu.version, amount="count", count=Decimal(1), unit="모"
            )
        ],
    )

    response = web.post(url(number), sent)
    html = response.content.decode()

    assert response.status_code == 409
    assert "그사이 재고가 바뀌어 저장하지 않았습니다. 새 목록을 확인해 주세요." in html
    assert said(html)[0] == "두부, 지금 1모, 0.5모로, 바뀜 · 전에는 2모"
    again = Form(html).data
    assert (again["count.0"], again["note"], again["leftover"]) == ("0.5", "싱거움", "1")
    assert again["request_key"] == sent["request_key"]
    assert stock(me)["두부"] == "1모"
    web.post(url(number), again)
    assert stock(me)["두부"] == "0.5모"


def test_s16_a_typed_count_is_dropped_when_the_stock_is_written_another_way(
    me: Principal, web: Client
) -> None:
    number = stew(me)
    sent = opened(web, number) | {"count.0": "2"}
    (tofu,) = [item for item in services.list_stock(me) if item.name == "두부"]
    services.apply_changes(me, [services.UpdateStock(str(tofu.pk), tofu.version, amount="plenty")])

    html = web.post(url(number), sent).content.decode()

    assert "적는 방식이 바뀌어 고친 값을 지웠습니다" in html
    assert "count.0" not in Form(html).data
    assert stock(me)["두부"] == "plenty"


def test_two_lines_on_one_stock_show_what_is_saved(me: Principal, web: Client) -> None:
    have(me, "두부", much="3", unit="모")
    number = meal(me, "두부전골", count("두부"), count("두부"))
    sent = opened(web, number) | {"count.1": "1.5"}

    shown = web.post(url(number), sent | {"preview": "1"}).content.decode()
    web.post(url(number), sent)

    assert "두부, 지금 3모, 2모로" in shown
    assert "두부, 지금 2모, 0.5모로" in shown
    assert stock(me) == {"두부": "0.5모"}


@pytest.mark.parametrize(
    ("changed", "stocked"),
    [
        pytest.param({"off.0": "1"}, "2모", id="not-reduced"),
        pytest.param({"count.0": "2"}, "0모", id="typed-count"),
        pytest.param({"count.0": ""}, "2모", id="blank"),
    ],
)
def test_without_a_script_the_edited_amount_is_saved(
    me: Principal, web: Client, changed: dict[str, str], stocked: str
) -> None:
    number = stew(me)

    web.post(url(number), opened(web, number) | changed)

    assert stock(me).get("두부", "0모") == stocked


def test_another_unit_can_be_written_in_the_stock_way(me: Principal, web: Client) -> None:
    have(me, "두부", much="2", unit="모")
    number = meal(me, "두부조림", meals.CountUse("두부", Decimal(300), "g"))

    html = page(web, url(number))
    sent = Form(html).data

    assert said(html) == ["두부, 지금 2모, 줄이지 않음, 2모 있음 · 300g 필요"]
    assert (sent["count.0"], sent["off.0"]) == ("0", "1")
    web.post(url(number), sent | {"count.0": "1"})
    assert stock(me) == {"두부": "1모"}


def test_the_preview_is_a_piece_and_does_not_save(me: Principal, web: Client) -> None:
    number = stew(me)
    sent = opened(web, number) | {"count.0": "2", "leftover": "1", "preview": "1"}

    shown = words(web.post(url(number), sent).content.decode())

    assert "두부, 지금 2모, 0모로" in shown
    assert "재고에 두부찌개 1인분 · 냉장" in shown
    assert stock(me)["두부"] == "2모"


def test_a_past_meal_starts_on_its_day(me: Principal, web: Client) -> None:
    number = stew(me, day=-2)

    listed = page(web, "/meals/")
    sent = opened(web, number)

    assert f'href="{url(number)}?from=list"' in listed
    assert sent["cooked_on"] == (today() - timedelta(days=2)).isoformat()


@pytest.mark.parametrize(
    ("field", "value", "reason"),
    [
        pytest.param("cooked_on", "2999-01-01", "오늘까지만 고를 수 있습니다.", id="future"),
        pytest.param("cooked_on", "", "날짜를 골라 주세요.", id="no-day"),
        pytest.param("leftover", "3", "2인분 이하로 적어 주세요.", id="too-many"),
        pytest.param("count.0", "-1", "0 이상", id="negative-count"),
    ],
)
def test_a_wrong_value_stays_in_its_field_with_the_reason(
    me: Principal, web: Client, field: str, value: str, reason: str
) -> None:
    number = stew(me)

    response = web.post(url(number), opened(web, number) | {field: value})
    html = response.content.decode()

    assert response.status_code == 400
    assert reason in drawer(html)
    assert Form(html).data[field] == value
    assert stock(me)["두부"] == "2모"


def test_a_completed_or_missing_meal_has_no_confirmation(me: Principal, web: Client) -> None:
    number = stew(me)
    web.post(url(number), opened(web, number))

    again = web.get(url(number), follow=True)

    assert "이미 완료한 요리입니다. 재고는 바꾸지 않았습니다." in again.content.decode()
    assert web.get(url(number + 1000)).status_code == 404


def test_the_meal_screens_lead_to_the_confirmation(me: Principal, web: Client) -> None:
    number = stew(me)

    listed = page(web, "/meals/")
    detail = page(web, f"/meals/{number}/")
    under_list = page(web, f"{url(number)}?from=list")

    assert 'aria-label="두부찌개 해 먹음"' in listed
    assert f'href="{url(number)}"' in detail
    assert f'data-close="/meals/#done-{number}"' in under_list
