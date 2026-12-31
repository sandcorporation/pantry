"""묶음: 여러 줄 바꾸기, 요청 키, 되돌리기, 집 경계. MCP 로 부른다."""

import json
from datetime import timedelta
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.models import Tenant

from accounts.homes import create_home
from config.tests.support import Idp, call, join, result
from stock.models import Batch, StockItem


@pytest.fixture
def home(idp: Idp) -> Tenant:
    return create_home(idp.login(Client(), "sub-1"), "우리 집", 2)


@pytest.fixture
def token(idp: Idp, home: Tenant) -> str:
    return idp.token("sub-1")


def _day(offset: int) -> str:
    return (localdate(clock.now()) + timedelta(days=offset)).isoformat()


def _add(name: str, count: float | None = None, unit: str = "개", **fields: Any) -> dict[str, Any]:
    change = {"op": "add", "target": "stock", "name": name, **fields}
    if count is not None:
        change["amount"] = {"kind": "count", "count": count, "unit": unit}
    return change


def _due(offset: int) -> dict[str, Any]:
    return {"date": _day(offset), "estimated": False}


def _on(op: str, row: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """읽은 줄을 그 버전으로 고치거나 뺀다."""
    return {"op": op, "target": "stock", "id": row["id"], "version": row["version"], **fields}


def _use(**fields: Any) -> dict[str, Any]:
    return {"op": "use", "target": "stock", **fields}


def _apply(token: str, *changes: dict[str, Any], **args: Any) -> dict[str, Any]:
    return result(call(token, "apply_changes", {"changes": list(changes), **args}))


def _undo(token: str, batch: int) -> dict[str, Any]:
    return result(call(token, "undo_change", {"batch": batch}))


def _refused(token: str, *changes: dict[str, Any], **args: Any) -> dict[str, Any]:
    return _error(call(token, "apply_changes", {"changes": list(changes), **args}))


def _undo_refused(token: str, batch: int) -> dict[str, Any]:
    return _error(call(token, "undo_change", {"batch": batch}))


def _error(response: Any) -> dict[str, Any]:
    outcome = response.json()["result"]
    assert outcome["isError"], outcome
    value: dict[str, Any] = outcome["structuredContent"]
    return value


def _stock(token: str) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = result(call(token, "get_pantry"))["stock"]
    return rows


def _values(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """버전을 뺀 줄 — 되돌리면 값은 같고 버전은 오른다."""
    values = [{key: row[key] for key in row if key != "version"} for row in rows]
    return sorted(values, key=lambda row: int(row["id"]))


def _counts(token: str) -> list[tuple[str, float | None, str]]:
    return [(row["name"], row["amount"]["count"], row["amount"]["unit"]) for row in _stock(token)]


def _batches() -> int:
    return Batch.unscoped(reason="시험: 묶음 세기").count()


def _long_ago() -> None:
    """지금 있는 줄을 최근에 들어온 것이 아니게 한다 — 같은 이름을 다시 더해도 겹침이 아니다."""
    rows = StockItem.unscoped(reason="시험: 들어온 때")
    rows.update(added_at=clock.now() - timedelta(days=4))


# ── 쓰기 (시나리오 5) ────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_use_takes_the_earliest_due_of_the_same_unit_first_and_undated_last(token: str) -> None:
    _apply(
        token,
        _add("우유", 2, "팩"),
        _add("우유", 1, "팩", expires=_due(5)),
        _add("우유", 1, "팩", expires=_due(1)),
        _add("우유", 3, "병", expires=_due(0)),
    )

    saved = _apply(token, _use(name="우유", count=3, unit="팩"))

    used = [
        (c["before"]["amount"]["count"], c["after"]["amount"]["count"]) for c in saved["changes"]
    ]
    assert used == [(1.0, 0.0), (1.0, 0.0), (2.0, 1.0)]
    assert [c["before"]["expires"] for c in saved["changes"]] == [_due(1), _due(5), None]
    assert _counts(token) == [("우유", 3.0, "병"), ("우유", 1.0, "팩")]


@pytest.mark.django_db
def test_use_of_more_than_held_or_of_another_unit_saves_nothing_and_shows_the_rows(
    token: str,
) -> None:
    _apply(token, _add("두부", 2, "모"), _add("두부", 1, "모"))
    before = _stock(token)

    short = _refused(token, _use(name="두부", count=4, unit="모"))
    other = _refused(token, _use(name="두부", count=1, unit="팩"))

    # 앞 변경이 쓴 몫은 저장되지 않으므로 지금 값은 그대로다.
    twice = _refused(token, *[_use(name="두부", count=2, unit="모")] * 2)

    assert "1번째(두부): 남은 양은 3모입니다." in short["message"]
    assert "2번째(두부): 남은 양은 1모입니다." in twice["message"]
    assert "1번째(두부): 단위가 다릅니다." in other["message"]
    for error in (short, other, twice):
        (problem,) = json.loads(error["problems"])
        assert sorted(problem["rows"], key=lambda row: row["id"]) == sorted(
            before, key=lambda row: row["id"]
        )
        assert "2모" in error["message"]
    assert _stock(token) == before
    assert _batches() == 1


@pytest.mark.django_db
def test_use_of_an_uncounted_row_records_the_new_state(token: str) -> None:
    _apply(token, _add("간장", amount={"kind": "plenty"}))

    _apply(token, _use(name="간장", left="little"))

    (row,) = _stock(token)
    assert (row["amount"]["kind"], row["arrived"]["kind"]) == ("little", "plenty")
    assert "남은 상태를 보내 주세요." in _refused(token, _use(name="간장", count=1))["message"]


# ── 하나라도 틀리면 ──────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_every_wrong_change_is_named_and_nothing_is_saved(token: str) -> None:
    _apply(token, _add("두부", 2, "모"))
    (tofu,) = _stock(token)

    error = _refused(
        token,
        _add("계란", 10),
        _on("update", tofu, place="냉장"),
        _use(name="우유", count=1),
        _add(" "),
        {"op": "remove", "target": "stock", "id": "999999", "version": 1},
    )

    assert error["fields"] == {
        "changes.2.name": ["재고에 없습니다."],
        "changes.3.name": ["이름을 적어 주세요."],
        "changes.4.id": ["그 줄이 없습니다."],
    }
    for sentence in ("3번째(우유): 재고에 없습니다.", "4번째(): 이름", "5번째(id 999999)"):
        assert sentence in error["message"]
    assert _stock(token) == [tofu]
    assert _batches() == 1


# ── 요청 키 ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_a_resent_request_key_saves_once_and_gives_the_first_result(token: str) -> None:
    first = _apply(token, _add("두부", 2, "모"), request_key="k-1")
    again = _apply(token, _add("두부", 2, "모"), request_key="k-1")

    assert again == first
    assert _counts(token) == [("두부", 2.0, "모")]
    other = _refused(token, _add("우유"), request_key="k-1")
    assert other["error"] == "conflict"
    assert "다른 내용" in other["message"]
    assert _batches() == 1


@pytest.mark.django_db
def test_the_key_of_an_undone_request_is_a_tool_error(token: str) -> None:
    first = _apply(token, _add("두부", 2, "모"), request_key="k-1")
    _undo(token, first["batch"])

    again = _refused(token, _add("두부", 2, "모"), request_key="k-1")
    other = _refused(token, _add("우유"), request_key="k-1")

    said = "이 요청으로 저장한 것은 되돌렸습니다. 아무것도 저장하지 않았습니다."
    assert (again["error"], again["message"]) == ("conflict", said)
    assert other["message"] == said
    assert _counts(token) == []
    assert _batches() == 2


@pytest.mark.django_db
def test_a_request_whose_undo_was_undone_gives_the_first_result(token: str) -> None:
    first = _apply(token, _add("두부", 2, "모"), request_key="k-1")
    undone = _undo(token, first["batch"])
    _undo(token, undone["batch"])

    again = _apply(token, _add("두부", 2, "모"), request_key="k-1")

    assert again == first
    assert _counts(token) == [("두부", 2.0, "모")]
    assert _batches() == 3


@pytest.mark.django_db
def test_the_key_of_a_failed_request_is_not_remembered(token: str) -> None:
    _refused(token, _use(name="두부", count=1), request_key="k-1")

    saved = _apply(token, _add("두부", 1, "모"), request_key="k-1")

    assert saved["batch"] is not None
    assert _counts(token) == [("두부", 1.0, "모")]


@pytest.mark.django_db
def test_a_request_key_belongs_to_one_person(idp: Idp, home: Tenant, token: str) -> None:
    join(idp.login(Client(), "sub-2"), home, "family")

    _apply(token, _add("두부"), request_key="k-1")
    _apply(idp.token("sub-2"), _add("우유"), request_key="k-1")

    assert [row["name"] for row in _stock(token)] == ["두부", "우유"]


# ── 되돌리기 (시나리오 10·11) ────────────────────────────────────────────────


@pytest.mark.django_db
def test_undo_returns_the_whole_batch_and_can_itself_be_undone(token: str) -> None:
    _apply(
        token,
        _add("두부", 2, "모", expires=_due(2)),
        _add("간장", amount={"kind": "none"}),
        _add("우유", 1, "팩"),
    )
    _long_ago()
    before = _stock(token)
    tofu, milk = (next(r for r in before if r["name"] == name) for name in ("두부", "우유"))
    saved = _apply(
        token,
        _use(name="두부", count=2),
        _on("remove", milk),
        _add("간장", amount={"kind": "plenty"}),
        _add("계란", 10),
    )
    after = _stock(token)
    assert [row["name"] for row in after] == ["간장", "계란"]

    undone = _undo(token, saved["batch"])

    assert _values(_stock(token)) == _values(before)
    assert next(r for r in _stock(token) if r["id"] == tofu["id"])["version"] > tofu["version"]

    redone = _undo(token, undone["batch"])

    assert _values(_stock(token)) == _values(after)
    _undo(token, redone["batch"])
    assert _values(_stock(token)) == _values(before)


@pytest.mark.django_db
def test_undo_stops_at_a_later_change_of_the_same_row_and_names_it(token: str) -> None:
    a = _apply(token, _add("두부", 3, "모"), _add("우유", 1, "팩"))
    b = _apply(token, _use(name="두부", count=1))
    c = _apply(token, _use(name="두부", count=1))
    before = _stock(token)

    blocked = _undo_refused(token, a["batch"])

    assert json.loads(blocked["batches"]) == [c["batch"], b["batch"]]
    assert f"먼저 되돌릴 묶음 번호: {c['batch']}, {b['batch']}" in blocked["message"]
    assert _stock(token) == before
    assert _batches() == 3

    _undo(token, c["batch"])
    _undo(token, b["batch"])
    _undo(token, a["batch"])

    assert _stock(token) == []


@pytest.mark.django_db
def test_an_undone_batch_points_at_the_batch_that_undid_it(token: str) -> None:
    saved = _apply(token, _add("두부"))
    undone = _undo(token, saved["batch"])

    again = _undo_refused(token, saved["batch"])

    assert json.loads(again["batches"]) == [undone["batch"]]
    assert "이미 되돌렸습니다." in again["message"]


@pytest.mark.django_db
def test_a_web_add_is_a_batch_that_mcp_can_undo(idp: Idp, home: Tenant, token: str) -> None:
    web = Client()
    idp.login(web, "sub-1")
    web.post("/add/", {"name": "두부", "amt": "count", "count": "1", "unit": "모"})
    batch = Batch.unscoped(reason="시험: 웹 묶음").get()
    assert batch.via == "web"

    _undo(token, batch.pk)

    assert _stock(token) == []


# ── 0 개와 「없음」 ──────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_used_up_rows_leave_the_list_and_none_rows_are_replaced_by_a_new_add(token: str) -> None:
    _apply(token, _add("두부", 1, "모"), _add("간장", amount={"kind": "little"}))
    _apply(token, _use(name="두부", count=1), _use(name="간장", left="none"))

    (soy,) = _stock(token)
    assert (soy["name"], soy["amount"]["kind"]) == ("간장", "none")
    # 다 쓴 줄은 목록에서만 빠진다.
    assert StockItem.unscoped(reason="시험: 다 쓴 줄").get(name="두부").count == 0
    _long_ago()

    saved = _apply(token, _add("간장", amount={"kind": "plenty"}))

    (new,) = _stock(token)
    assert new["id"] != soy["id"]
    assert [(c["before"] is None, c["after"] is None) for c in saved["changes"]] == [
        (False, True),
        (True, False),
    ]


# ── 옛 값으로 고치기 ─────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_a_change_made_from_an_old_version_is_refused_with_the_current_row(token: str) -> None:
    _apply(token, _add("두부", 3, "모"))
    (old,) = _stock(token)
    _apply(token, _on("update", old, place="냉장"))
    (now,) = _stock(token)

    for change in (
        _on("update", old, place="냉동"),
        _on("remove", old),
        _use(id=old["id"], version=old["version"], count=1),
    ):
        error = _refused(token, change)

        assert error["error"] == "conflict"
        assert "다른 사람이 먼저 고쳤습니다." in error["message"]
        assert f"version {now['version']}" in error["message"]
        assert json.loads(error["problems"])[0]["rows"] == [now]
    assert _stock(token) == [now]


@pytest.mark.django_db
def test_one_batch_may_change_a_row_twice_with_the_version_it_read(token: str) -> None:
    _apply(token, _add("두부", 3, "모", expires=_due(3)))
    (row,) = _stock(token)

    saved = _apply(token, _on("update", row, place="냉장"), _on("update", row, expires=None))

    (change,) = saved["changes"]
    assert (change["before"], change["after"]["version"]) == (row, row["version"] + 1)
    assert (change["after"]["place"], change["after"]["expires"]) == ("냉장", None)


# ── 다른 집 ──────────────────────────────────────────────────────────────────


@pytest.mark.django_db
def test_rows_and_batches_of_another_home_do_not_exist(idp: Idp, token: str) -> None:
    saved = _apply(token, _add("두부", 2, "모"), request_key="k-1")
    (row,) = _stock(token)
    other_user: User = idp.login(Client(), "sub-2")
    create_home(other_user, "옆 집", 1)
    other = idp.token("sub-2")

    for change in (
        _on("update", row, place="냉장"),
        _on("remove", row),
        _use(id=row["id"], count=1),
    ):
        assert _refused(other, change)["fields"] == {"changes.0.id": ["그 줄이 없습니다."]}
    assert _refused(other, _use(name="두부", count=1))["fields"]["changes.0.name"]
    assert _undo_refused(other, saved["batch"]) == _undo_refused(other, 999999)
    _apply(other, _add("우유"), request_key="k-1")

    assert _stock(token) == [row]
    assert [item["name"] for item in _stock(other)] == ["우유"]
