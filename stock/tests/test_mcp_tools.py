"""MCP 도구 여덟: 목록·스코프, 한 번에 읽기, 거절 답만 읽고 고쳐 보내기, 집 밖의 토큰.

감사 기록과 로그에 값이 남지 않는지는 `accounts/tests/test_audit.py` 가 등록부를 돌며 본다."""

import json
import re
from datetime import timedelta
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership
from sandcorp_kit.mcp.registry import all_tools

from accounts.homes import remove_member
from config.tests.support import (
    Idp,
    add_args,
    at_home,
    call,
    invite_in,
    notify,
    open_home,
    result,
    rpc,
)
from stock import services
from stock.models import StockItem

pytestmark = pytest.mark.django_db

OWNER_EMAIL = "owner-person@example.test"
FAMILY_EMAIL = "family-person@example.test"
TOOLS = {
    "get_pantry": ("pantry.read", True),
    "get_recipe": ("pantry.read", True),
    "get_meal": ("pantry.read", True),
    "list_changes": ("pantry.read", True),
    "apply_changes": ("pantry.write", False),
    "finish_shopping": ("pantry.write", False),
    "undo_change": ("pantry.diners", False),
    "update_home": ("pantry.diners", False),
}
# 도구마다 스키마를 지나는 인자.
VALID: dict[str, dict[str, object]] = {
    "get_pantry": {},
    "get_recipe": {"id": "1"},
    "get_meal": {"id": "1"},
    "list_changes": {},
    "apply_changes": add_args("우유"),
    "finish_shopping": {},
    "undo_change": {"batch": 1},
    "update_home": {"version": 1, "people": 3},
}


WASH = {"method": "손질", "text": "씻는다", "ingredients": [{"name": "쌀"}]}


@pytest.fixture
def owner(idp: Idp) -> User:
    return open_home(idp, "owner", "우리 집", OWNER_EMAIL)[0]


@pytest.fixture
def token(idp: Idp, owner: User) -> str:
    return idp.token("owner")


@pytest.fixture
def family(idp: Idp, owner: User) -> User:
    return invite_in(idp, owner, "family", FAMILY_EMAIL)[0]


def _apply(token: str, *changes: dict[str, Any]) -> dict[str, Any]:
    return result(call(token, "apply_changes", {"changes": list(changes)}))


def _add(target: str, **fields: Any) -> dict[str, Any]:
    return {"op": "add", "target": target, **fields}


def _on(op: str, target: str, row: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"op": op, "target": target, "id": row["id"], "version": row["version"], **fields}


def _count(count: float, unit: str = "개") -> dict[str, Any]:
    return {"kind": "count", "count": count, "unit": unit}


def _pantry(token: str) -> dict[str, Any]:
    return result(call(token, "get_pantry"))


def _refused(token: str, name: str, arguments: dict[str, object]) -> dict[str, Any]:
    """거절 답. 키트가 먼저 거르는 인자(모르는 맨 위 칸)는 JSON-RPC 오류다."""
    body = call(token, name, arguments).json()
    if "error" in body:
        data: dict[str, Any] = body["error"]["data"]
        return data
    assert body["result"]["isError"], body
    value: dict[str, Any] = body["result"]["structuredContent"]
    return value


def _rows(refused: dict[str, Any], index: int = 0) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = json.loads(refused["problems"])[index]["rows"]
    return rows


# ── 목록과 권한 ──────────────────────────────────────────────────────────────


def test_the_eight_tools_their_scopes_and_whether_they_only_read() -> None:
    assert {tool.name: (tool.scope, tool.read_only) for tool in all_tools()} == TOOLS


@pytest.mark.parametrize(
    ("who", "scope", "shown"),
    [
        ("owner", "pantry.read pantry.write pantry.manage", set(TOOLS)),
        ("family", "pantry.read pantry.write pantry.manage", set(TOOLS)),
        ("family", "pantry.read pantry.write", set(TOOLS)),
        ("owner", "pantry.read", {"get_pantry", "get_recipe", "get_meal", "list_changes"}),
        (
            "family",
            "pantry.read pantry.manage",
            {"get_pantry", "get_recipe", "get_meal", "list_changes"},
        ),
    ],
)
def test_each_token_sees_and_calls_the_tools_of_its_scopes(
    idp: Idp, family: User, who: str, scope: str, shown: set[str]
) -> None:
    token = idp.token(who, scope)

    listed = rpc("tools/list", token=token).json()["result"]["tools"]

    assert {tool["name"] for tool in listed} == shown
    for name, arguments in VALID.items():
        assert call(token, name, arguments).status_code == (200 if name in shown else 403), name


def test_the_tool_list_says_how_to_write_units_names_and_weights(token: str) -> None:
    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    (schema,) = [t["inputSchema"] for t in listed if t["name"] == "apply_changes"]
    told = {
        ("Amount", "unit"): ("g·kg·ml·L", "환산하지 않", "같은 단위", "arrived 에서는"),
        ("Amount", "count"): ("9999",),
        ("StockAdd", None): ("합치지 않", "최근 3일", "거절", "새 줄", "「없음」"),
        ("StockAdd", "name"): ("규격", "「두부」", "300 g", "1 모"),
        ("StockAdd", "amount"): ("낱개 수를 알면",),
        ("StockUse", "count"): ("양파", "use 하지 말고", "update 의 amount", "어림했다고"),
        ("StockUse", "unit"): ("환산", "비우면 그 줄의 단위"),
        ("StockUpdate", "amount"): ("unit 도 함께", "「개」"),
        ("ShoppingAdd", None): ("새 값", "더하지 않는다"),
        ("ShoppingAdd", "name"): ("규격",),
    }

    for (model, field), words in told.items():
        found = schema["$defs"][model]
        said = (found if field is None else found["properties"][field])["description"]
        assert all(word in said for word in words), (model, field, said)


def test_the_server_tells_the_five_rules(token: str) -> None:
    said = rpc("initialize", token=token).json()["result"]["instructions"]

    for rule in (
        "확신이 없는 품목만 여쭙",
        "바뀐 것을 짧게 보인다",
        "어림이면 「예상」",
        "상했는지는 판단하지 않는다",
        "물어볼 때만 추천",
    ):
        assert rule in said


@pytest.mark.parametrize(
    "scope", ["pantry.read pantry.write", "pantry.read pantry.write pantry.manage"]
)
def test_family_changes_and_undoes_the_home(idp: Idp, family: User, token: str, scope: str) -> None:
    theirs = idp.token("family", scope)

    changed = result(call(theirs, "update_home", {"version": 1, "cannot_eat": ["땅콩"]}))
    seen = _pantry(token)["home"]
    result(call(theirs, "undo_change", {"batch": changed["batch"]}))

    assert (seen["cannot_eat"], seen["version"]) == (["땅콩"], 2)
    home = _pantry(token)["home"]
    assert (home["cannot_eat"], home["version"]) == ([], 3)


def test_a_token_without_the_write_scope_leaves_the_home(idp: Idp, token: str) -> None:
    reader = idp.token("owner", "pantry.read pantry.manage")

    refused = call(reader, "update_home", {"version": 1, "people": 9})

    assert refused.status_code == 403
    assert _pantry(token)["home"]["people"] == 2


def test_the_readme_table_names_the_tools_of_each_scope() -> None:
    readme = (settings.BASE_DIR / "README.md").read_text()
    table = dict(re.findall(r"^\| `(pantry\.\w+)` \| (.+?) \|$", readme, re.MULTILINE))

    # 로그인 서버의 `pantry.write` 토큰이 앱 안의 `pantry.diners` 를 함께 갖는다.
    issued = {"pantry.diners": "pantry.write"}
    for scope in ("pantry.read", "pantry.write", "pantry.manage"):
        named = set(re.findall(r"`(\w+)`", table[scope]))
        assert named == {
            name for name, (held, _) in TOOLS.items() if issued.get(held, held) == scope
        }, scope


def test_a_home_changed_first_is_refused_with_the_latest_version(token: str) -> None:
    result(call(token, "update_home", {"version": 1, "people": 3}))

    refused = _refused(token, "update_home", {"version": 1, "people": 4})

    assert refused["fields"] == {"version": ["다른 사람이 먼저 고쳤습니다."]}
    assert "다른 사람이 먼저 고쳤습니다. 지금 version: 2" in refused["message"]
    assert _pantry(token)["home"]["people"] == 3


# ── 한 번에 읽기 ─────────────────────────────────────────────────────────────


def test_get_pantry_gives_everything_at_once(token: str) -> None:
    today = localdate(clock.now())
    result(
        call(
            token,
            "update_home",
            {"version": 1, "cannot_eat": ["땅콩"], "dislikes": ["가지"], "tools": ["오븐"]},
        )
    )
    _apply(
        token,
        _add("stock", name="두부", amount=_count(1, "모")),
        _add("shopping", name="세제", food=False),
        _add("cook", menu="김치찌개", note="맛있었다"),
        _add("cook", menu="오래전", cooked_on=(today - timedelta(days=31)).isoformat()),
        _add("cook", menu="한 달 전", cooked_on=(today - timedelta(days=30)).isoformat()),
        _add(
            "recipe",
            name="죽",
            servings=2,
            ingredients=[{"name": "쌀", "amount": "1컵", "kcal": None}],
            steps=[WASH],
        ),
    )
    _apply(token, {"op": "use", "target": "stock", "name": "두부", "count": 1})

    seen = _pantry(token)

    assert seen["stock"] == []
    assert [(row["name"], row["amount"]["count"]) for row in seen["recent"]] == [("두부", 0)]
    assert [(row["name"], row["food"]) for row in seen["shopping"]] == [("세제", False)]
    assert [row["menu"] for row in seen["cooked"]] == ["김치찌개", "한 달 전"]
    assert [row["name"] for row in seen["recipes"]] == ["죽"]
    assert seen["home"] == {
        "version": 2,
        "name": "우리 집",
        "people": 2,
        "cannot_eat": ["땅콩"],
        "dislikes": ["가지"],
        "tools": ["오븐"],
        "diners": [],
    }
    recipe = result(call(token, "get_recipe", {"id": seen["recipes"][0]["id"]}))
    assert recipe["ingredients"] == [{"name": "쌀", "amount": "1컵", "kcal": None}]
    assert (recipe["servings"], recipe["version"]) == (2, 1)


def test_get_pantry_asks_the_database_the_same_however_many_rows(token: str) -> None:
    def fill(*numbers: int) -> None:
        for n in numbers:
            _apply(
                token,
                _add("stock", name=f"재고{n}"),
                _add("shopping", name=f"살것{n}"),
                _add("cook", menu=f"메뉴{n}"),
                _add("recipe", name=f"레시피{n}", servings=1),
            )

    def queries() -> int:
        with CaptureQueriesContext(connection) as seen:
            _pantry(token)
        return len(seen)

    fill(1)
    one = queries()
    fill(2, 3, 4, 5)

    assert queries() == one


def test_list_changes_says_who_without_names_and_whether_it_can_be_undone(
    idp: Idp, owner: User, family: User, token: str
) -> None:
    first = _apply(token, _add("stock", name="두부"))
    row = first["changes"][0]["after"]
    second = _apply(idp.token("family"), _on("update", "stock", row, place="냉장"))
    result(call(token, "update_home", {"version": 1, "people": 3}))

    home, later, earlier = result(call(token, "list_changes"))["batches"]
    theirs = result(call(idp.token("family"), "list_changes", {"limit": 2}))["batches"]

    assert [entry["who"] for entry in (home, later, earlier)] == ["나", "가족", "나"]
    assert (later["batch"], later["undoable"], later["via"]) == (second["batch"], True, "ai")
    assert (earlier["undoable"], earlier["first"]) == (False, [second["batch"]])
    assert earlier["reason"] and earlier["changes"][0]["after"]["name"] == "두부"
    assert [entry["who"] for entry in theirs] == ["가족", "나"]
    assert (theirs[0]["undoable"], theirs[0]["reason"]) == (True, "")

    assert notify("user.deleted", sub="family") == 204
    assert result(call(token, "list_changes"))["batches"][1]["who"] == "탈퇴한 구성원"


def test_no_answer_of_any_tool_carries_an_email(idp: Idp, family: User, token: str) -> None:
    _apply(idp.token("family"), _add("stock", name="두부"), _add("recipe", name="죽", servings=1))

    answers = [call(token, name, arguments).content.decode() for name, arguments in VALID.items()]

    for answer in answers:
        assert OWNER_EMAIL not in answer and FAMILY_EMAIL not in answer


# ── 거절 답만 읽고 고쳐 다시 보내기 ──────────────────────────────────────────


@pytest.mark.parametrize("name", ["get_pantry", "finish_shopping"])
def test_a_tool_without_input_names_the_unknown_field(token: str, name: str) -> None:
    sent: dict[str, object] = {"limit": 1}

    refused = _refused(token, name, sent)
    for field in refused["fields"]:
        del sent[field]

    result(call(token, name, sent))


def test_get_recipe_is_resent_with_an_id_from_get_pantry(token: str) -> None:
    _apply(token, _add("recipe", name="죽", servings=1))

    refused = _refused(token, "get_recipe", {"id": "죽"})
    ((field, (reason,)),) = refused["fields"].items()

    assert field == "id" and "recipes" in reason
    assert result(call(token, "get_recipe", {field: _pantry(token)["recipes"][0]["id"]}))


def test_list_changes_is_resent_with_the_limit_it_was_told(token: str) -> None:
    refused = _refused(token, "list_changes", {"limit": 500})

    assert refused["fields"] == {"limit": ["50 이하를 보내 주세요."]}
    assert result(call(token, "list_changes", {"limit": 50})) == {"batches": []}


def test_apply_changes_names_each_wrong_field_of_its_shape(token: str) -> None:
    wrong = [
        _add("stock", place="선반", amount={"kind": "count", "count": "두 개"}),
        {"op": "use", "target": "shopping", "name": "두부"},
        _add("recipe", name="죽", servings=1, color="흰"),
    ]

    refused = _refused(token, "apply_changes", {"changes": wrong})

    assert set(refused["fields"]) == {
        "changes.0.name",
        "changes.0.place",
        "changes.0.amount.count",
        "changes.1",
        "changes.2.color",
    }
    assert "냉장" in refused["fields"]["changes.0.place"][0]
    assert "shopping·cook·recipe" in refused["fields"]["changes.1"][0]
    assert "선반" not in json.dumps(refused, ensure_ascii=False)
    assert _pantry(token)["stock"] == []
    _apply(
        token,
        _add("stock", name="두부", place="냉장", amount=_count(2)),
        _add("shopping", name="두부"),
        _add("recipe", name="죽", servings=1),
    )


def test_apply_changes_amounts_are_named_as_the_input_has_them(token: str) -> None:
    add = _add("stock", name="두부", amount={"kind": "count"})

    refused = _refused(token, "apply_changes", {"changes": [add]})

    assert list(refused["fields"]) == ["changes.0.amount.count"]
    add["amount"]["count"] = 2
    _apply(token, add)

    use = {"op": "use", "target": "stock", "name": "두부", "count": 0}
    refused = _refused(token, "apply_changes", {"changes": [use]})

    assert list(refused["fields"]) == ["changes.0.count"]
    _apply(token, {**use, "count": 1})


def test_a_bought_thing_is_resent_as_the_row_it_already_is(token: str) -> None:
    """영수증: 「separate」 거절 → 그 줄의 들어온 양 → 「amount」 거절 → 남은 양."""
    _apply(token, _add("stock", name="우유", amount={"kind": "plenty"}))
    _apply(token, {"op": "use", "target": "stock", "name": "우유", "left": "little"})
    bought = _add("stock", name="우유", amount=_count(2, "팩"))

    refused = _refused(token, "apply_changes", {"changes": [bought]})

    assert list(refused["fields"]) == ["changes.0.separate"]
    (row,) = _rows(refused)
    update = _on("update", "stock", row, arrived=bought["amount"])
    refused = _refused(token, "apply_changes", {"changes": [update]})

    assert list(refused["fields"]) == ["changes.0.amount"]
    saved = _apply(token, {**update, "amount": _count(1, "팩")})

    after = saved["changes"][0]["after"]
    assert (after["arrived"]["count"], after["amount"]["count"]) == (2, 1)
    _apply(token, {**bought, "separate": True})


def test_a_stale_version_is_resent_with_the_current_one(token: str) -> None:
    (added,) = _apply(token, _add("shopping", name="계란", keep_days=7))["changes"]
    old = added["after"]
    _apply(token, _on("update", "shopping", old, place="냉장"))

    refused = _refused(
        token, "apply_changes", {"changes": [_on("update", "shopping", old, keep_days=None)]}
    )

    assert list(refused["fields"]) == ["changes.0.version"]
    (row,) = _rows(refused)
    (saved,) = _apply(token, _on("update", "shopping", row, keep_days=None))["changes"]
    assert (saved["after"]["keep_days"], saved["after"]["place"]) == (None, "냉장")


def test_every_kind_of_row_is_updated_and_removed(token: str) -> None:
    added = _apply(
        token,
        _add("shopping", name="파", amount=_count(1, "단")),
        _add("cook", menu="죽"),
        _add(
            "recipe",
            name="죽",
            servings=1,
            ingredients=[{"name": "쌀", "kcal": None}],
            steps=[WASH],
        ),
    )
    rows = {change["target"]: change["after"] for change in added["changes"]}

    updated = _apply(
        token,
        _on("update", "shopping", rows["shopping"], amount=_count(2, "단")),
        _on("update", "cook", rows["cook"], note="좋다"),
        _on(
            "update",
            "recipe",
            rows["recipe"],
            ingredients=[{"name": "쌀", "amount": "1컵", "kcal": None}],
        ),
    )
    rows = {change["target"]: change["after"] for change in updated["changes"]}

    assert rows["shopping"]["amount"]["count"] == 2
    assert (rows["cook"]["menu"], rows["cook"]["note"]) == ("죽", "좋다")
    assert rows["recipe"]["ingredients"] == [{"name": "쌀", "amount": "1컵", "kcal": None}]
    assert rows["recipe"]["steps"] == [{**WASH, "ingredients": [{"name": "쌀", "amount": ""}]}]
    _apply(token, *(_on("remove", target, row) for target, row in rows.items()))
    seen = _pantry(token)
    assert seen["shopping"] == seen["cooked"] == seen["recipes"] == []


def test_finish_shopping_moves_the_checked_lines_into_stock(owner: User, token: str) -> None:
    assert result(call(token, "finish_shopping"))["batch"] is None
    _apply(token, _add("shopping", name="두부"), _add("shopping", name="세제", food=False))
    with at_home(owner) as principal:
        for line in services.list_shopping(principal):
            services.check_shopping(principal, str(line.pk), True)

    done = result(call(token, "finish_shopping"))

    assert done["batch"]
    assert [row["name"] for row in done["stocked"]] == ["두부"]
    assert [row["name"] for row in done["dropped"]] == ["세제"]


def test_undo_change_is_resent_with_the_batch_it_was_told_to_undo_first(token: str) -> None:
    first = _apply(token, _add("stock", name="두부"))
    second = _apply(token, _on("update", "stock", first["changes"][0]["after"], place="냉장"))

    unknown = _refused(token, "undo_change", {"batch": 999999})
    blocked = _refused(token, "undo_change", {"batch": first["batch"]})

    assert list(unknown["fields"]) == list(blocked["fields"]) == ["batch"]
    (number,) = json.loads(blocked["batches"])
    assert number == second["batch"]
    result(call(token, "undo_change", {"batch": number}))
    result(call(token, "undo_change", {"batch": first["batch"]}))


def test_update_home_is_resent_with_the_named_field_and_version(token: str) -> None:
    refused = _refused(token, "update_home", {"version": 1, "people": 0, "name": ""})

    assert set(refused["fields"]) == {"name", "people"}
    saved = result(call(token, "update_home", {"version": 1, "people": 3, "name": "새 집"}))

    refused = _refused(token, "update_home", {"version": 1, "people": 4})

    assert list(refused["fields"]) == ["version"]
    version = saved["changes"][0]["after"]["version"]
    assert f"지금 version: {version}" in refused["message"]
    result(call(token, "update_home", {"version": version, "people": 4}))


# ── 집 밖의 토큰 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize("left", ["never", "removed", "withdrawn"])
def test_a_token_outside_the_home_gets_no_data_from_any_tool(
    idp: Idp, owner: User, family: User, token: str, left: str
) -> None:
    _apply(token, _add("stock", name="비밀두부"), _add("recipe", name="비밀죽", servings=1))
    sub = "stranger" if left == "never" else "family"
    theirs = idp.token(sub)
    if left == "removed":
        membership = Membership.objects.get(user=family)
        with at_home(owner) as principal:
            remove_member(principal, membership.pk)
    if left == "withdrawn":
        assert notify("user.deleted", sub=sub) == 204

    listed = rpc("tools/list", token=theirs)
    if left == "withdrawn":  # 사라진 계정의 토큰은 누구도 아니다
        assert listed.status_code == 401
    else:
        assert listed.json()["result"]["tools"] == []
    for name, arguments in VALID.items():
        response = call(theirs, name, arguments)
        assert response.status_code == (401 if left == "withdrawn" else 403), name
        assert "비밀" not in response.content.decode()
    with with_tenant(Membership.objects.get(user=owner).tenant):
        assert [item.name for item in StockItem.objects.all()] == ["비밀두부"]
