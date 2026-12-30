"""장보기의 식단 줄 화면(S3~S5, S21, S25, S26). 셈 자체는 `stock/tests` 가 본다."""

import re
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import DatabaseError
from django.test import Client
from sandcorp_kit.core.models import Membership, Tenant

from accounts import homes
from config.tests.support import at_home, join
from stock import meal_shopping, meals, services
from stock.models import MealCheck
from web.tests.test_stock_pages import FAILED, page, signed_in, undo_url

pytestmark = pytest.mark.django_db

SCRIPT = {"X-Requested-With": "fetch"}


def meal(user: User, name: str, use: services.CountUse | services.StateUse) -> int:
    ingredient = services.MealIngredient(use.name, "적당히", kcal=10, use=use)
    with at_home(user) as principal:
        saved = services.apply_changes(
            principal, [services.AddMeal(name=name, ingredients=[ingredient])]
        )
    return int(saved.changes[-1].id)


def tofu(count: str = "1", **bought: Any) -> services.CountUse:
    return services.CountUse("두부", Decimal(count), "모", **bought)


def apply(user: User, change: Any) -> None:
    with at_home(user) as principal:
        services.apply_changes(principal, [change])


def remove(user: User, meal_id: int) -> None:
    with at_home(user) as principal:
        (found,) = [m for m in meals.list_meals(principal) if m.pk == meal_id]
        services.apply_changes(principal, [services.RemoveMeal(str(meal_id), found.version)])


def press(
    web: Client,
    checked: str = "1",
    seen: str = "1",
    *,
    scripted: bool = True,
    name: str = "두부",
    need_unit: str = "모",
) -> Any:
    data = {"name": name, "need_unit": need_unit, "seen": seen, "checked": checked}
    data["was"] = "0" if checked == "1" else "1"
    headers = SCRIPT if scripted else {}
    return web.post("/shopping/meals/check/", data, headers=headers)


def stock_of(user: User) -> list[str]:
    with at_home(user) as principal:
        items = services.list_stock(principal)
    said = []
    for item in items:
        how = f"{float(item.count):g}{item.unit}" if item.count else item.amount
        said.append(f"{item.name} {how}")
    return sorted(said)


def lines(html: str) -> list[str]:
    """식단 구역의 줄: 「두부 1모」, 담은 줄은 앞에 ✓."""
    found = []
    for row in html.split('<li class="pt-buy"')[1:]:
        name, quantity = re.findall(r"<b>(.*?)</b> <span>(.*?)</span>", row)[0]
        mark = "✓" if 'data-checked="1"' in row else ""
        found.append(f"{mark}{name} {quantity}".strip())
    return found


def edit_url(html: str) -> str:
    return str(re.findall(r'href="(/shopping/meals/\d+/)"', html)[0])


def test_a_meal_line_names_its_meal_and_has_no_edit_before_checking() -> None:
    web, user = signed_in()
    meal_id = meal(user, "두부조림", tofu())

    html = page(web.get("/shopping/"))

    assert lines(html) == ["두부 1모"]
    assert f'<a href="/meals/{meal_id}/">두부조림</a>' in html
    assert "산 양 고치기" not in html and "빼기" not in html
    assert '<p class="sc-page-head-sub">1개</p>' in html
    assert 'id="finish-btn" disabled' in html


def test_a_direct_line_leaves_only_itself() -> None:  # S3, S25
    web, user = signed_in()
    meal(user, "두부조림", tofu("2"))
    apply(user, services.AddShopping("두부", amount="count", count=Decimal(3), unit="모"))

    html = page(web.get("/shopping/"))

    assert lines(html) == [] and 'aria-label="식단"' not in html
    assert "3모" in html and '<p class="sc-page-head-sub">1개</p>' in html


def test_a_checked_line_stays_and_finishing_it_can_be_undone() -> None:  # S4, S5
    web, user = signed_in()
    apply(user, services.AddStock("두부", amount="count", count=Decimal(2), unit="모"))
    meal(user, "두부찌개", tofu())
    braise = meal(user, "두부조림", tofu("2"))
    assert press(web).status_code == 200
    remove(user, braise)

    kept = page(web.get("/shopping/"))
    assert lines(kept) == ["✓두부 1모"]
    assert "<span>식단</span>" in kept and "두부조림</a>" not in kept
    assert '<b id="finish-count">1</b>' in kept and "식재료는 재고로" in kept
    assert 'id="finish-btn">' in kept

    done = page(web.post("/shopping/finish/", follow=True))
    assert "재고에 1가지 넣음" in done and "재고에 1가지를 넣었습니다: 두부" in done
    assert stock_of(user) == ["두부 1모", "두부 2모"]
    assert "살 것이 없습니다" in done

    undone = page(web.post(undo_url(done), {"next": "/shopping/"}, follow=True))
    assert stock_of(user) == ["두부 2모"]
    assert lines(undone) == []


def test_a_state_line_is_bought_as_plenty() -> None:  # S21
    web, user = signed_in()
    apply(user, services.AddStock("대파", amount="little"))
    meal(user, "파전", services.StateUse("대파", "little", buy=True))
    html = page(web.get("/shopping/"))
    assert lines(html) == ["대파"] and "조금 있음" in html

    press(web, name="대파", need_unit="", seen="")
    done = page(web.post("/shopping/finish/", follow=True))

    assert stock_of(user) == ["대파 plenty"]
    assert lines(done) == []


def test_a_direct_line_without_amount_ends_the_shortage() -> None:  # S26
    web, user = signed_in()
    meal(user, "두부조림", tofu())
    with at_home(user) as principal:
        saved = services.apply_changes(principal, [services.AddShopping("두부")])
    web.post(f"/shopping/{saved.changes[0].id}/check/", {"checked": "1"})

    done = page(web.post("/shopping/finish/", follow=True))

    assert "재고에 1가지 넣음" in done
    assert lines(done) == [] and "살 것이 없습니다" in done


def test_a_line_that_cannot_be_counted_says_what_is_there() -> None:
    web, user = signed_in()
    apply(user, services.AddStock("두부", amount="count", count=Decimal(2), unit="팩"))
    meal(user, "두부조림", tofu())

    assert "2팩 있음 · 1모 필요" in page(web.get("/shopping/"))


def test_checking_and_unchecking_work_without_the_script() -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu())

    assert press(web, scripted=False).status_code == 302
    assert lines(page(web.get("/shopping/"))) == ["✓두부 1모"]

    assert press(web, "0", scripted=False).status_code == 302
    assert lines(page(web.get("/shopping/"))) == ["두부 1모"]


def test_saving_an_untouched_box_without_the_script_keeps_the_checked_line() -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu())
    press(web)
    meal(user, "두부찌개", tofu())

    # 안 산 줄의 「저장」을 체크하지 않고 눌렀다.
    web.post("/shopping/meals/check/", {"name": "두부", "need_unit": "모", "was": "0"})

    assert lines(page(web.get("/shopping/"))) == ["✓두부 1모", "두부 1모"]


def test_the_script_gets_the_section_as_the_server_counts_it() -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu())
    press(web)
    meal(user, "두부찌개", tofu())

    merged = page(press(web))

    assert lines(merged) == ["✓두부 2모"] and 'data-total="1"' in merged
    empty = page(press(web, "0"))
    assert lines(empty) == ["두부 2모"]


def test_a_changed_amount_is_refused_with_the_reason_and_the_amount_now() -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu("2"))
    said = "두부: 그사이 살 것이 바뀌어 담지 않았습니다. 지금 2모"

    scripted = press(web, seen="1")
    assert scripted.status_code == 409
    assert f'data-refused="{said}"' in page(scripted)
    assert lines(page(scripted)) == ["두부 2모"]

    plain = press(web, seen="1", scripted=False)
    assert said in page(web.get(plain["Location"]))
    with at_home(user):
        assert not MealCheck.objects.exists()


def test_a_failed_save_answers_with_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu())

    def broken(*args: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(services, "check_meal_line", broken)

    assert press(web).status_code == 503
    assert FAILED in page(web.get(press(web, scripted=False)["Location"]))


def test_the_bought_values_of_a_checked_line_are_edited() -> None:
    web, user = signed_in()
    apply(user, services.AddStock("두부", amount="none", place="냉장"))
    meal(user, "두부조림", tofu())
    press(web)
    url = edit_url(page(web.get("/shopping/")))

    form = page(web.get(url))
    assert "두부 산 양</h2>" in form
    # 정한 적이 없으면 따라갈 재고의 곳.
    assert 'value="냉장" checked' in form
    assert "빼기" not in form and 'name="name"' not in form.split('id="drawer"')[1]

    wrong = web.post(url, {"amt": "count", "count": "0", "unit": "팩", "keep_days": "0"})
    assert wrong.status_code == 400 and "aria-invalid" in page(wrong)

    data = {"amt": "count", "count": "2", "unit": "팩", "place": "냉동", "keep_days": "5"}
    saved = page(web.post(url, data, follow=True))
    assert "두부 산 양을 고쳤습니다." in saved
    assert lines(saved) == ["✓두부 2팩"] and "<span>냉동</span>" in saved
    with at_home(user):
        row = MealCheck.objects.get()
    assert (row.count, row.unit, row.place, row.keep_days) == (Decimal(2), "팩", "냉동", 5)


def test_a_bought_state_can_be_counted_instead() -> None:
    web, user = signed_in()
    meal(user, "파전", services.StateUse("대파", "little", buy=True))
    press(web, name="대파", need_unit="", seen="")
    url = edit_url(page(web.get("/shopping/")))
    assert 'value="plenty" checked' in page(web.get(url))

    saved = page(web.post(url, {"amt": "count", "count": "2", "unit": "단"}, follow=True))

    assert lines(saved) == ["✓대파 2단"]


def test_the_bought_drawer_asks_before_closing() -> None:
    """닫을 때 묻기(`ask.js`)는 `data-ask` 에 붙고, `data-dirty` 면 고치지 않아도 묻는다."""
    web, user = signed_in()
    meal(user, "두부조림", tofu())
    press(web)
    url = edit_url(page(web.get("/shopping/")))

    shown = page(web.get(url))
    assert "data-ask>" in shown and "app/ask.js" in shown

    refused = web.post(url, {"amt": "count", "count": "두", "unit": "모"})
    assert "data-ask data-dirty>" in page(refused)


@pytest.mark.parametrize("gone", ["unchecked", "finished"])
def test_editing_a_line_that_is_gone_says_so(gone: str) -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu())
    press(web)
    url = edit_url(page(web.get("/shopping/")))
    if gone == "unchecked":
        press(web, "0")
    else:
        web.post("/shopping/finish/")

    response = web.post(url, {"amt": "count", "count": "2", "unit": "모"})

    assert response.status_code == 404
    assert "그사이 풀었거나 장보기를 끝냈습니다." in page(response)
    with at_home(user):
        assert not MealCheck.objects.exists()


def test_another_home_gets_the_same_answer_as_a_missing_line() -> None:
    web, user = signed_in()
    meal(user, "두부조림", tofu())
    press(web)
    url = edit_url(page(web.get("/shopping/")))
    stranger, _ = signed_in("sub-2", "남의 집")

    theirs, missing = stranger.get(url), stranger.get("/shopping/meals/999999/")

    assert theirs.status_code == missing.status_code == 404
    assert "두부" not in page(theirs)
    stranger.post(url, {"amt": "count", "count": "9", "unit": "모"})
    with at_home(user) as principal:
        assert meal_shopping.tally(principal).lines[0].count == Decimal(1)


def test_a_reader_sees_the_lines_and_the_meal_but_no_controls() -> None:
    web, user = signed_in()
    meal_id = meal(user, "두부조림", tofu())
    press(web)
    meal(user, "두부찌개", tofu())
    reader, reading = signed_in("sub-3", None)
    join(reading, Tenant.objects.get(), "family")
    with at_home(user) as principal:
        membership = Membership.objects.get(user=reading)
        homes.set_access(principal, membership.pk, "reader")

    html = page(reader.get("/shopping/"))

    assert lines(html) == ["✓두부 1모", "두부 1모"]
    assert f'href="/meals/{meal_id}/"' in html
    assert 'type="checkbox"' not in html and "산 양 고치기" not in html
    assert html.count("담음</span>") == 1
