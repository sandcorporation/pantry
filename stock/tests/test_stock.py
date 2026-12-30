"""웹과 MCP 가 같은 재고를 본다."""

from datetime import timedelta
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from sandcorp_kit.core import clock

from accounts.homes import create_home
from config.tests.support import Idp, add_args, call, result, rpc
from stock.models import StockItem


def _home(idp: Idp) -> tuple[Client, str]:
    web = Client()
    create_home(idp.login(web, "sub-1", "a@example.test"), "우리 집", 2)
    return web, idp.token("sub-1")


def _add(web: Client, **fields: str) -> Any:
    data = {
        "name": "두부",
        "amt": "count",
        "count": "2",
        "unit": "모",
        "place": "",
        "due": "",
        "date": "",
    }
    return web.post("/add/", {**data, **fields}, follow=True)


def _saved() -> int:
    return StockItem.unscoped(reason="시험: 저장된 줄 세기").count()


@pytest.mark.django_db
def test_stock_added_on_the_web_shows_in_get_pantry(idp: Idp) -> None:
    web, token = _home(idp)
    tomorrow = (timezone.localdate(clock.now()) + timedelta(days=1)).isoformat()

    page = _add(web, place="냉장", due="est", date=tomorrow).content.decode()
    seen = result(call(token, "get_pantry"))

    for text in ("두부를 더했습니다.", "내일까지", "예상", "임박 1"):
        assert text in page
    (row,) = seen["stock"]
    assert row.pop("id")
    tofu = {"kind": "count", "count": 2.0, "unit": "모"}
    assert row == {
        "version": 1,
        "name": "두부",
        "place": "냉장",
        "amount": tofu,
        "arrived": tofu,
        "bought_on": timezone.localdate(clock.now()).isoformat(),
        "expires": {"date": tomorrow, "estimated": True},
    }
    assert seen["home"] == {
        "version": 1,
        "name": "우리 집",
        "people": 2,
        "cannot_eat": [],
        "dislikes": [],
        "tools": [],
        "diners": [],
    }


@pytest.mark.django_db
def test_items_added_through_apply_changes_show_on_the_web(idp: Idp) -> None:
    web, token = _home(idp)
    changes = [
        {
            "op": "add",
            "target": "stock",
            "name": "계란",
            "place": "냉장",
            "amount": {"kind": "count", "count": 10},
        },
        {"op": "add", "target": "stock", "name": "간장", "amount": {"kind": "little"}},
        {"op": "add", "target": "stock", "name": "대파", "place": "냉동"},
    ]

    assert len(result(call(token, "apply_changes", {"changes": changes}))["changes"]) == 3
    page = web.get("/").content.decode()

    for text in ("우리 집 · 3가지", "계란", "10개", "간장", "조금", "대파", "양 안 적음"):
        assert text in page
    assert "보관할 곳 안 정함" in page


@pytest.mark.django_db
def test_one_wrong_change_saves_nothing(idp: Idp) -> None:
    _, token = _home(idp)
    args = add_args("두부", "우유")
    changes = args["changes"]
    assert isinstance(changes, list)
    changes[1]["amount"] = {"kind": "count"}

    response = call(token, "apply_changes", args)

    outcome = response.json()["result"]
    assert outcome["isError"]
    assert "2번째(우유): 개수를 적어 주세요." in outcome["content"][0]["text"]
    assert _saved() == 0


@pytest.mark.django_db
def test_read_only_token_cannot_write(idp: Idp) -> None:
    _home(idp)
    token = idp.token("sub-1", "pantry.read")

    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    response = call(token, "apply_changes", add_args("두부"))

    reads = ["get_meal", "get_pantry", "get_recipe", "list_changes"]
    assert [tool["name"] for tool in listed] == reads
    assert response.status_code == 403
    assert "insufficient_scope" in response["WWW-Authenticate"]
    assert _saved() == 0


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("fields", "message"),
    [
        ({"name": " "}, "이름을 적어 주세요."),
        ({"count": ""}, "개수를 적어 주세요."),
        ({"count": "0"}, "1 이상 적어 주세요."),
        ({"due": "print", "date": ""}, "날짜를 골라 주세요."),
    ],
)
def test_add_form_says_what_is_wrong(idp: Idp, fields: dict[str, str], message: str) -> None:
    web, _ = _home(idp)
    assert "식재료 더하기" in web.get("/add/").content.decode()

    response = _add(web, **fields)

    assert response.status_code == 400
    assert message in response.content.decode()
    assert _saved() == 0
