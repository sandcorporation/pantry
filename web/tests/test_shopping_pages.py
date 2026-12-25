"""장보기 화면. 규칙 자체는 `stock/tests` 가 본다."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import DatabaseError
from django.test import Client
from django.utils.timezone import localdate
from sandcorp_kit.core.clock import now

from config.tests.support import at_home
from stock import services
from stock.models import ShoppingItem, StockItem
from web.tests.test_stock_pages import FAILED, page, signed_in, undo_url

pytestmark = pytest.mark.django_db

SCRIPT = {"X-Requested-With": "fetch"}


def put(user: User, name: str, **values: Any) -> str:
    with at_home(user) as principal:
        saved = services.apply_changes(principal, [services.AddShopping(name, **values)])
    return saved.changes[0].id


def line(user: User, name: str) -> ShoppingItem:
    with at_home(user):
        return ShoppingItem.objects.get(name=name)


def names(user: User) -> list[str]:
    with at_home(user):
        return list(ShoppingItem.objects.order_by("pk").values_list("name", flat=True))


def press(web: Client, item_id: str, checked: str) -> Any:
    return web.post(f"/shopping/{item_id}/check/", {"checked": checked}, headers=SCRIPT)


def test_empty_list_has_no_finish_button_and_is_in_the_menu() -> None:
    web, _ = signed_in()
    html = page(web.get("/shopping/"))
    assert "살 것이 없습니다" in html
    assert "장보기 끝" not in html
    assert 'href="/shopping/" aria-current="page"' in html


def test_shopping_on_a_phone_checks_finishes_and_undoes() -> None:
    web, user = signed_in()
    tofu = put(user, "두부", amount="count", count=Decimal(2), unit="모", place="냉장", keep_days=7)
    towel = put(user, "키친타월", food=False)
    put(user, "버터")

    before = page(web.get("/shopping/"))
    assert 'id="finish-btn" disabled' in before
    titles = ['aria-label="냉장"', 'aria-label="보관할 곳 안 정함"', 'aria-label="식재료 아님"']
    positions = [before.index(title) for title in titles]
    assert positions == sorted(positions)

    assert press(web, tofu, "1").status_code == 204
    assert press(web, towel, "1").status_code == 204
    checked = page(web.get("/shopping/"))
    assert 'id="finish-btn">' in checked
    assert '<b id="finish-count">2</b>' in checked
    assert "식재료는 재고로" in checked

    done = page(web.post("/shopping/finish/", follow=True))
    assert "재고에 1가지 넣음" in done
    due = localdate(now()) + timedelta(days=7)
    assert f"냉장 · 예상 {due.month}/{due.day}" in done
    assert "목록에서만 뺌: 키친타월" in done
    assert "재고에 1가지를 넣었습니다: 두부" in done
    assert names(user) == ["버터"]
    # 닫거나 되돌릴 때까지 남고, 낭독은 한 번이다.
    again = page(web.get("/shopping/"))
    assert "재고에 1가지 넣음" in again and "넣었습니다" not in again

    undone = page(web.post(undo_url(done), {"next": "/shopping/"}, follow=True))
    assert "되돌렸습니다." in undone
    assert "재고에 1가지 넣음" not in undone
    assert names(user) == ["두부", "키친타월", "버터"]
    assert line(user, "두부").checked
    with at_home(user):
        assert not StockItem.objects.exists()


def test_the_done_panel_closes() -> None:
    web, user = signed_in()
    press(web, put(user, "두부"), "1")
    web.post("/shopping/finish/")

    html = page(web.post("/shopping/done/close/", follow=True))

    assert "가지 넣음" not in html


def test_finishing_after_someone_else_did_says_there_is_nothing() -> None:
    web, user = signed_in()
    press(web, put(user, "두부"), "1")
    with at_home(user) as principal:
        services.finish_shopping(principal)

    html = page(web.post("/shopping/finish/", follow=True))

    assert "넣을 것이 없습니다." in html
    assert "가지 넣음" not in html


def test_a_check_keeps_the_value_pressed_not_a_toggle() -> None:
    web, user = signed_in()
    item = put(user, "두부")

    press(web, item, "1")
    press(web, item, "1")
    assert line(user, "두부").checked
    press(web, item, "0")
    assert not line(user, "두부").checked


def test_a_failed_check_answers_with_an_error(monkeypatch: pytest.MonkeyPatch) -> None:
    web, user = signed_in()
    item = put(user, "두부")
    html = page(web.get("/shopping/"))
    assert 'id="check-failed"' in html and "/assets/app/shopping.js" in html

    def fail(*args: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(services, "check_shopping", fail)

    assert press(web, item, "1").status_code == 503
    plain = web.post(f"/shopping/{item}/check/", {"checked": "1"}, follow=True)
    assert FAILED in page(plain)
    assert not line(user, "두부").checked


def test_a_quick_add_takes_not_food_and_never_overwrites_a_name() -> None:
    web, user = signed_in()

    added = page(web.post("/shopping/", {"name": "랩", "non": "1"}, follow=True))
    assert "랩을 더했습니다." in added
    assert "식재료 아님" in added
    assert not line(user, "랩").food

    again = web.post("/shopping/", {"name": "랩"})
    assert again.status_code == 409
    assert "랩은 이미 있습니다." in page(again)
    assert 'value="랩"' in page(again)
    assert not line(user, "랩").food

    empty = web.post("/shopping/", {"name": " "})
    assert empty.status_code == 400
    assert "이름을 적어 주세요." in page(empty)

    web.post(undo_url(added), {"next": "/shopping/"})
    assert names(user) == []


def test_pressing_add_twice_adds_once() -> None:
    web, user = signed_in()
    sent = {"name": "두부", "request_key": "k-1"}

    web.post("/shopping/", sent)
    assert web.post("/shopping/", sent).status_code == 302
    assert names(user) == ["두부"]


def fields(**values: str) -> dict[str, str]:
    form = {
        "name": "두부",
        "amt": "count",
        "count": "3",
        "unit": "모",
        "place": "냉장",
        "keep_days": "5",
        "version": "1",
        "intent": "save",
    }
    return form | values


def test_a_line_is_edited_and_removed() -> None:
    web, user = signed_in()
    item = put(user, "두부")
    put(user, "우유")
    assert "살 것 고치기" in page(web.get(f"/shopping/{item}/"))

    taken = web.post(f"/shopping/{item}/", fields(name="우유"))
    assert taken.status_code == 409
    assert "같은 이름이 이미 있습니다." in page(taken)

    wrong = web.post(f"/shopping/{item}/", fields(count="0", keep_days="0"))
    assert wrong.status_code == 400
    assert "1 이상 적어 주세요." in page(wrong)

    saved = page(web.post(f"/shopping/{item}/", fields(), follow=True))
    assert "두부를 고쳤습니다." in saved
    assert line(user, "두부").keep_days == 5

    # 식재료가 아니면 보이지 않는 칸은 버린다.
    web.post(f"/shopping/{item}/", fields(non="1", keep_days="x", version="2"))
    assert not line(user, "두부").food
    assert line(user, "두부").place == ""

    removed = page(
        web.post(f"/shopping/{item}/", fields(intent="remove", version="3"), follow=True)
    )
    assert "두부를 뺐습니다." in removed
    assert names(user) == ["우유"]
    assert web.get(f"/shopping/{item}/").status_code == 404


def test_an_edit_over_someone_elses_change_asks_which_to_keep() -> None:
    web, user = signed_in()
    item = put(user, "두부")
    put(user, "두부", amount="little")

    clash = web.post(f"/shopping/{item}/", fields())
    assert clash.status_code == 409
    assert "다른 사람이 먼저 고쳤습니다" in page(clash)
    assert "가족: 조금" in page(clash) and "내 값: 3모" in page(clash)

    web.post(f"/shopping/{item}/", fields(version="2", keep="theirs"))
    assert line(user, "두부").amount == "little"
    web.post(f"/shopping/{item}/", fields(version="2", keep="mine"))
    assert line(user, "두부").count == 3


def test_a_failed_edit_keeps_the_input(monkeypatch: pytest.MonkeyPatch) -> None:
    web, user = signed_in()
    item = put(user, "두부")

    def fail(*args: object, **kwargs: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(services, "apply_changes", fail)

    response = web.post(f"/shopping/{item}/", fields(name="순두부"))
    assert response.status_code == 503
    assert FAILED in page(response)
    assert 'value="순두부"' in page(response)
    quick = web.post("/shopping/", {"name": "랩"})
    assert quick.status_code == 503
    assert 'value="랩"' in page(quick)


def test_undo_says_which_line_was_left_because_the_name_is_taken() -> None:
    web, user = signed_in()
    press(web, put(user, "우유"), "1")
    done = page(web.post("/shopping/finish/", follow=True))
    put(user, "우유")

    html = page(web.post(undo_url(done), {"next": "/shopping/"}, follow=True))

    assert "되돌렸습니다. 우유는 장보기에 이미 있어 그대로 뒀습니다." in html


def test_another_home_cannot_see_or_press_a_line() -> None:
    _, owner = signed_in()
    item = put(owner, "두부")
    other, _ = signed_in("sub-2", "남의 집")

    assert press(other, item, "1").status_code == 404
    assert other.get(f"/shopping/{item}/").status_code == 404
    assert not line(owner, "두부").checked
