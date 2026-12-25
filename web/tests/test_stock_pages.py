"""집 만들기와 재고 화면. 규칙 자체는 `stock/tests` 가 본다."""

import re
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError
from django.test import Client
from django.utils.timezone import localdate, make_aware
from sandcorp_kit.core.clock import FixedClock, now, use_clock

from accounts import homes
from accounts.identity import find_or_create_user
from config.tests.support import Idp, at_home, rpc
from stock import services
from stock.models import Amount, StockItem

pytestmark = pytest.mark.django_db

FAILED = "저장하지 못했습니다. 다시 눌러 주세요."


def signed_in(sub: str = "sub-1", home: str | None = "우리 집") -> tuple[Client, User]:
    user = find_or_create_user(settings.TEST_ISSUER, sub)
    if home:
        homes.create_home(user, home, 2)
    web = Client()
    web.force_login(user)
    return web, user


def put(user: User, name: str, days: int | None = None, **values: Any) -> str:
    expires_on = None if days is None else localdate(now()) + timedelta(days=days)
    with at_home(user) as principal:
        saved = services.apply_changes(
            principal, [services.AddStock(name=name, expires_on=expires_on, **values)]
        )
    return saved.changes[0].id


def held(user: User, item_id: str) -> StockItem:
    with at_home(user):
        return StockItem.objects.get(pk=item_id)


def fields(**values: str) -> dict[str, str]:
    form = {
        "name": "두부",
        "amt": "count",
        "count": "2",
        "unit": "모",
        "place": "냉장",
        "due": "",
        "date": "",
        "version": "1",
        "intent": "save",
    }
    return form | values


def page(response: Any) -> str:
    return str(response.content.decode())


def undo_url(html: str) -> str:
    return "/undo/" + html.split('action="/undo/')[1].split('"')[0]


def test_create_home_shows_consent_and_lands_on_the_empty_stock() -> None:
    web, _ = signed_in(home=None)
    form = page(web.get("/"))
    assert "계속하면" in form and "동의합니다" in form
    assert f'href="{settings.TERMS_URL}"' in form
    assert f'href="{settings.PRIVACY_URL}"' in form
    assert "초대 링크가 있으면 그 링크를 여세요" in form

    wrong = web.post("/home/", {"name": "", "people": "0"})
    assert wrong.status_code == 400
    assert "집 이름을 적어 주세요." in page(wrong)
    assert "1 이상 적어 주세요." in page(wrong)

    stock = page(web.post("/home/", {"name": "바다집", "people": "3"}, follow=True))
    assert "바다집을 만들었습니다." in stock
    assert "아직 식재료가 없습니다" in stock
    assert 'href="/add/"' in stock
    assert 'aria-label="주 메뉴"' in stock


def test_a_failed_home_save_keeps_the_input(monkeypatch: pytest.MonkeyPatch) -> None:
    web, _ = signed_in(home=None)

    def fail(*args: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(homes, "create_home", fail)
    response = web.post("/home/", {"name": "바다집", "people": "3"})

    assert response.status_code == 503
    assert FAILED in page(response)
    assert 'value="바다집"' in page(response)


def shelves(html: str) -> list[tuple[str, int, list[str]]]:
    """화면의 (구역 이름, 적힌 개수, 식재료 이름) 을 읽는 차례대로."""
    return [
        (
            title,
            int(body.split('class="pt-count">')[1].split("<")[0]),
            re.findall(r'data-name="([^"]*)"', body),
        )
        for title, body in re.findall(
            r'<section class="pt-shelf" aria-label="([^"]*)">(.*?)</section>', html, re.S
        )
    ]


def line(html: str, name: str) -> str:
    return html.split(f'data-name="{name}"')[1].split("</li>")[0]


@pytest.fixture
def christmas() -> Any:
    with use_clock(FixedClock(make_aware(datetime(2026, 12, 25, 12)))):
        yield


@pytest.mark.usefixtures("christmas")
def test_shelves_stack_with_the_ones_to_eat_first_on_top() -> None:
    web, user = signed_in()
    put(user, "어딘가김", amount=Amount.LITTLE)
    put(user, "감자", place="실온")
    put(user, "얼린만두", 30, place="냉동")
    put(user, "여드레우유", 8, place="냉장")
    put(user, "이레햄", 7, place="냉장", expires_estimated=True)  # 1/1
    put(user, "오늘김치", 0, place="냉동")
    put(user, "지난빵", -2)
    put(user, "없는간장", -5, place="실온", amount=Amount.NONE)
    put(user, "기한없는쌀", place="냉장")

    html = page(web.get("/"))

    assert shelves(html) == [
        ("먼저 먹을 것", 3, ["지난빵", "오늘김치", "이레햄"]),
        ("냉장", 2, ["여드레우유", "기한없는쌀"]),
        ("냉동", 1, ["얼린만두"]),
        ("실온", 2, ["감자", "없는간장"]),
        ("보관할 곳 안 정함", 1, ["어딘가김"]),
    ]
    assert "우리 집 · 9가지" in html
    ids = re.findall(r'id="(st-\d+)"', html)
    assert len(ids) == len(set(ids)) == 9


@pytest.mark.usefixtures("christmas")
def test_only_the_first_shelf_says_where_and_flags_count_what_it_shows() -> None:
    web, user = signed_in()
    put(user, "지난빵", -2)
    put(user, "내일두부", 1, place="냉장", expires_estimated=True)
    put(user, "이레햄", 7, place="실온")
    put(user, "없는간장", -5, place="실온", amount=Amount.NONE)

    html = page(web.get("/"))

    for name, place in [("지난빵", "보관할 곳 안 정함"), ("내일두부", "냉장"), ("이레햄", "실온")]:
        assert f'class="pt-row-place">{place}</span>' in line(html, name)
    assert html.count("pt-row-place") == 3
    assert "2일 지남" in line(html, "지난빵")
    assert "내일까지" in line(html, "내일두부") and "<small>예상</small>" in line(html, "내일두부")
    assert "sc-badge" not in line(html, "이레햄") + line(html, "없는간장")
    assert html.count("지남 1") == 1 and html.count("임박 1") == 1


@pytest.mark.usefixtures("christmas")
def test_empty_shelves_are_left_out() -> None:
    web, user = signed_in()
    put(user, "감자", place="실온")

    assert shelves(page(web.get("/"))) == [("실온", 1, ["감자"])]


@pytest.mark.usefixtures("christmas")
def test_a_line_that_moves_shelves_keeps_the_focus_after_save_and_undo() -> None:
    web, user = signed_in()
    item_id = put(user, "햄", 30, place="냉장")
    focused = f'id="st-{item_id}" href="/stock/{item_id}/" autofocus'
    soon = (localdate(now()) + timedelta(days=2)).isoformat()

    form = fields(name="햄", due="print", date=soon)
    saved = page(web.post(f"/stock/{item_id}/", form, follow=True))
    assert shelves(saved) == [("먼저 먹을 것", 1, ["햄"])]
    assert focused in saved

    undone = page(web.post(undo_url(saved), {"next": "/"}, follow=True))
    assert shelves(undone) == [("냉장", 1, ["햄"])]
    assert focused in undone


def test_add_edit_use_and_remove_from_the_drawer() -> None:
    web, user = signed_in()
    drawer = page(web.get("/add/"))
    assert "식재료 더하기" in drawer and 'name="request_key"' in drawer

    form = fields(version="", request_key="once")
    added = page(web.post("/add/", form, follow=True))
    web.post("/add/", form)  # 두 번 눌러도 한 줄
    with at_home(user):
        item = StockItem.objects.get()
    assert (item.name, item.count, item.unit, item.place) == ("두부", Decimal(2), "모", "냉장")
    assert "두부를 더했습니다." in added
    assert "되돌리기" in added

    url = f"/stock/{item.pk}/"
    item_id = str(item.pk)
    assert "식재료 고치기" in page(web.get(url))
    day = (localdate(now()) + timedelta(days=5)).isoformat()
    fixed = web.post(url, fields(count="3", due="est", date=day), follow=True)
    assert "두부를 고쳤습니다." in page(fixed)
    item = held(user, item_id)
    assert (item.count, item.expires_estimated, str(item.expires_on)) == (Decimal(3), True, day)

    same = web.post(url, fields(count="3", due="est", date=day, version="2"), follow=True)
    assert "바뀐 것이 없습니다." in page(same)

    used = web.post(url, {"intent": "used", "version": "2", "used_unit": "모"}, follow=True)
    assert "두부를 다 썼습니다. 목록에서 빠졌습니다." in page(used)
    assert 'data-name="두부"' not in page(used)

    milk = put(user, "우유", amount=Amount.PLENTY)
    out = web.post(f"/stock/{milk}/", {"intent": "used", "version": "1"}, follow=True)
    assert "우유를 다 썼습니다. 「없음」으로 남습니다." in page(out)
    gone = web.post(f"/stock/{milk}/", {"intent": "remove", "version": "2"}, follow=True)
    assert "우유를 목록에서 지웠습니다." in page(gone)
    with at_home(user):
        assert not StockItem.objects.filter(pk=milk).exists()


def test_the_notice_undoes_the_change() -> None:
    web, _ = signed_in()
    web.post("/add/", fields(version=""))
    action = undo_url(page(web.get("/")))

    undone = web.post(action, {"next": "https://evil.example.com/"})

    assert undone["Location"] == "/"
    html = page(web.get("/"))
    assert "되돌렸습니다." in html
    assert "아직 식재료가 없습니다" in html
    assert web.post("/undo/999999/").status_code == 404


def test_an_undo_blocked_by_a_later_change_says_so() -> None:
    web, user = signed_in()
    web.post("/add/", fields(version=""))
    first = undo_url(page(web.get("/")))
    with at_home(user):
        item_id = str(StockItem.objects.get().pk)
    web.post(f"/stock/{item_id}/", fields(count="5"))

    web.post(first)

    assert "되돌리지 못했습니다." in page(web.get("/"))
    assert held(user, item_id).count == 5


@pytest.mark.parametrize(
    ("values", "message"),
    [
        ({"name": " "}, "이름을 적어 주세요."),
        ({"count": ""}, "개수를 적어 주세요."),
        ({"count": "0"}, "1 이상 적어 주세요."),
        ({"due": "print"}, "날짜를 골라 주세요."),
    ],
)
def test_form_errors_stay_in_the_drawer(values: dict[str, str], message: str) -> None:
    web, user = signed_in()

    response = web.post("/add/", fields(version="", **values))

    assert response.status_code == 400
    assert message in page(response)
    assert 'aria-invalid="true"' in page(response)
    with at_home(user):
        assert not StockItem.objects.exists()


@pytest.mark.parametrize("url", ["/add/", "/stock/{}/"])
def test_a_failed_save_keeps_the_input(url: str, monkeypatch: pytest.MonkeyPatch) -> None:
    web, user = signed_in()
    item_id = put(user, "우유")

    def fail(*args: object, **kwargs: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(services, "apply_changes", fail)
    response = web.post(url.format(item_id), fields(name="새 이름"))

    assert response.status_code == 503
    assert FAILED in page(response)
    assert 'value="새 이름"' in page(response)


def test_someone_else_fixed_it_first_then_choose() -> None:
    web, user = signed_in()
    item_id = put(user, "두부", amount=Amount.COUNT, count=Decimal(1), unit="모", place="냉장")
    url = f"/stock/{item_id}/"
    web.get(url)
    with at_home(user) as principal:  # 가족이 먼저 고친다
        services.apply_changes(
            principal,
            [services.UpdateStock(item_id, 1, amount=Amount.COUNT, count=Decimal(4), unit="모")],
        )

    clash = web.post(url, fields(count="2"))

    assert clash.status_code == 409
    html = page(clash)
    assert "다른 사람이 먼저 고쳤습니다" in html
    assert "가족: 4모" in html and "내 값: 2모" in html
    assert "가족: 냉장" not in html  # 같은 칸은 안 보인다
    assert "내 값으로 바꾸기" in html and "가족 값 그대로 두기" in html

    kept = web.post(url, fields(count="2", version="2", keep="theirs"), follow=True)
    assert "가족이 고친 값을 그대로 뒀습니다." in page(kept)
    assert held(user, item_id).count == 4

    mine = web.post(url, fields(count="2", version="2", keep="mine"), follow=True)
    assert "두부를 고쳤습니다." in page(mine)
    assert held(user, item_id).count == 2


def test_removing_a_line_someone_changed_asks_first() -> None:
    web, user = signed_in()
    item_id = put(user, "두부")
    web.post(f"/stock/{item_id}/", fields(count="3"))

    clash = web.post(f"/stock/{item_id}/", {"intent": "remove", "version": "1"})

    assert clash.status_code == 409
    assert "내 값: 목록에서 지우기" in page(clash)
    assert held(user, item_id).count == 3


def test_another_homes_line_is_not_found() -> None:
    _, other = signed_in("sub-2", "옆 집")
    item_id = put(other, "남의우유")
    web, _ = signed_in()

    for response in (
        web.get(f"/stock/{item_id}/"),
        web.post(f"/stock/{item_id}/", fields()),
        web.post(f"/stock/{item_id}/", {"intent": "remove", "version": "1"}),
        web.get("/stock/99999999999999999999/"),
    ):
        assert response.status_code == 404
        assert "남의우유" not in page(response)
    assert held(other, item_id).name == "남의우유"


def test_without_a_home_the_web_offers_to_create_one_and_mcp_gives_nothing(idp: Idp) -> None:
    web, _ = signed_in(home=None)

    assert web.get("/add/")["Location"] == "/"
    assert web.get("/stock/1/")["Location"] == "/"
    assert "집 만들기" in page(web.get("/"))
    listed = rpc("tools/list", token=idp.token("sub-1"))
    assert listed.json()["result"]["tools"] == []


@pytest.mark.parametrize(
    ("answer", "message"),
    [
        ({"error": "access_denied"}, "로그인을 취소했습니다."),
        ({"error": "server_error"}, "로그인하지 못했습니다. 다시 눌러 주세요."),
    ],
)
def test_a_failed_login_returns_to_the_login_page(
    idp: Idp, answer: dict[str, str], message: str
) -> None:
    web = Client()
    state = idp.callback_query(web, "sub-1")["state"]

    response = web.get("/kit/auth/social/sandcorp/callback/", {"state": state, **answer})

    assert response.status_code == 303
    assert state not in response["Location"] and "error" not in response["Location"]
    assert message in page(web.get(response["Location"]))
