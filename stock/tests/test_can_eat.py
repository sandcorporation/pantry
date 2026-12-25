"""사람별 「먹어도 되는 것」: 저장 꼴, 안 보냄과 빈 목록, 겹침, 옛 행·옛 묶음, MCP."""

import json
import logging
from typing import Any

import pytest
from django.conf import settings
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import clock
from sandcorp_kit.core.principal import Principal

from config.tests.support import call, result, rpc
from stock import history, services
from stock.batches import HOME
from stock.models import Batch, Change, HomeInfo
from stock.tests.test_diners import _save, owner, owner_user, token

__all__ = ["owner", "owner_user", "token"]

pytestmark = pytest.mark.django_db

# 거절 문구·로그·감사 기록에서 값으로 찾는 표지.
OKAY = "괜찮은표지7q"
# 이 칸이 없던 때 저장한 꼴.
OLD = {"nickname": "콩이", "cannot_eat": ["멸치육수"], "dislikes": ["가지"]}


def _info() -> HomeInfo:
    """이 시험의 집은 하나뿐이다. 요청 밖에서 읽는다."""
    return HomeInfo._base_manager.get()


def _stored() -> list[dict[str, Any]]:
    held: list[dict[str, Any]] = _info().diners
    return held


def _old_row() -> None:
    HomeInfo._base_manager.update(diners=[OLD])


def _kong(can_eat: list[str] | None = None, cannot_eat: str = "멸치육수") -> services.Diner:
    return services.Diner("콩이", [cannot_eat], ["가지"], can_eat)


def _sent(nickname: str = "콩이", cannot_eat: str = "멸치육수", **more: object) -> dict[str, Any]:
    """이 칸이 없던 때의 도구 입력 꼴. `more` 로 `can_eat` 을 더한다."""
    return {"nickname": nickname, "cannot_eat": [cannot_eat], "dislikes": ["가지"], **more}


def _update(token: str, *diners: dict[str, Any]) -> Any:
    version = _info().version
    return call(token, "update_home", {"version": version, "diners": list(diners)})


def _diners_of(token: str) -> list[dict[str, Any]]:
    held: list[dict[str, Any]] = result(call(token, "get_pantry"))["home"]["diners"]
    return held


# ── 저장 꼴 ──────────────────────────────────────────────────────────────────


def test_can_eat_is_trimmed_and_an_empty_one_is_not_written(owner: Principal) -> None:
    _save(owner, services.AddDiner(_kong([" 어묵 ", "", "어묵"])))
    assert _stored()[0]["can_eat"] == ["어묵"]

    _save(owner, services.UpdateDiner(_kong(["어묵"]), _kong([])))

    assert _stored() == [OLD]


@pytest.mark.parametrize(
    ("can_eat", "said"),
    [
        ([OKAY * 9], "1번째 사람의 먹어도 되는 것: 한 줄은 50자까지"),
        ([f"{OKAY}{n}" for n in range(51)], "1번째 사람의 먹어도 되는 것: 50개까지"),
    ],
    ids=["long", "many"],
)
def test_can_eat_has_the_limits_of_cannot_eat(
    owner: Principal, can_eat: list[str], said: str
) -> None:
    with pytest.raises(services.ChangesRejected) as caught:
        services.apply_changes(owner, [services.UpdateHome(1, diners=[_kong(can_eat)])])

    [problem] = caught.value.problems
    assert problem.field == "diners.0.can_eat" and said in problem.reason
    assert OKAY not in f"{caught.value} {caught.value.fields} {caught.value.extra}"


def test_fifty_lines_of_fifty_characters_are_accepted(owner: Principal) -> None:
    lines = [f"{n:02}" + "가" * 48 for n in range(50)]

    _save(owner, services.AddDiner(services.Diner("콩이", can_eat=lines)))

    assert _stored()[0]["can_eat"] == lines


# ── 두 칸의 겹침 ─────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("change", "field"),
    [
        (services.AddDiner(services.Diner("첫째", [OKAY], can_eat=[f" {OKAY} "])), "can_eat"),
        (services.UpdateDiner(_kong([OKAY]), _kong([OKAY], OKAY)), "can_eat"),
        # 안 보내서 채운 값과 겹친다.
        (services.UpdateDiner(_kong(), _kong(None, OKAY)), "cannot_eat"),
        (services.UpdateHome(2, diners=[_kong(None, OKAY)]), "diners.0.cannot_eat"),
        (services.UpdateHome(2, diners=[_kong([OKAY], OKAY)]), "diners.0.can_eat"),
    ],
    ids=["add", "update", "update-filled", "list-filled", "list"],
)
def test_the_same_text_in_both_lists_of_one_person_is_refused_on_the_sent_list(
    owner: Principal,
    caplog: pytest.LogCaptureFixture,
    change: services.AnyChange,
    field: str,
) -> None:
    _save(owner, services.AddDiner(_kong([OKAY])))
    held = _stored()
    caplog.set_level(logging.DEBUG)

    with pytest.raises(services.ChangesRejected) as caught:
        services.apply_changes(owner, [change])

    error = caught.value
    [problem] = error.problems
    assert problem.field == field
    assert "같은 글" in problem.reason and ("남겨" in problem.reason or "지워" in problem.reason)
    answered = f"{error} {error.fields} {error.extra}"
    audited = str(list(AuditEvent._base_manager.values()))
    assert OKAY not in answered and OKAY not in audited and OKAY not in caplog.text
    assert _stored() == held


def test_the_shared_list_may_hold_what_a_person_can_eat(owner: Principal) -> None:
    _save(owner, services.UpdateHome(1, cannot_eat=["어묵"]))

    _save(owner, services.AddDiner(_kong(["어묵"])))

    assert _stored()[0]["can_eat"] == ["어묵"]


# ── 칸이 없던 행과 묶음 ─────────────────────────────────────────────────────


@pytest.mark.parametrize(
    "change",
    [
        services.UpdateDiner(_kong(), _kong()),
        services.UpdateDiner(_kong([]), _kong([])),
        services.UpdateHome(1, diners=[_kong()]),
        services.UpdateHome(1, diners=[_kong([])]),
    ],
    ids=["old-form", "new-form", "old-call", "empty-list"],
)
def test_saving_an_old_row_unchanged_makes_no_batch(
    owner: Principal, change: services.AnyChange
) -> None:
    _old_row()

    saved = services.apply_changes(owner, [change])

    assert saved.batch is None
    assert (_stored(), _info().version, Batch.objects.count()) == ([OLD], 1, 0)


@pytest.mark.parametrize("can_eat", [None, []], ids=["unsent", "empty"])
def test_an_old_row_is_edited_and_removed(owner: Principal, can_eat: list[str] | None) -> None:
    _old_row()

    _save(owner, services.UpdateDiner(_kong(can_eat), _kong(can_eat, "게")))
    assert _stored() == [{**OLD, "cannot_eat": ["게"]}]

    _save(owner, services.RemoveDiner(_kong(can_eat, "게")))
    assert _stored() == []


def test_a_batch_from_before_the_column_is_read_and_undone(owner: Principal) -> None:
    after = {**OLD, "cannot_eat": ["게"]}
    info = _info()
    values = {
        "name": "우리 집",
        "people": 2,
        "cannot_eat": [],
        "dislikes": [],
        "tools": [],
        "diners": [OLD],
        "version": 1,
    }
    HomeInfo._base_manager.update(diners=[after], version=2)
    assert owner.user_id is not None
    batch = Batch.objects.create(created_at=clock.now(), actor_id=int(owner.user_id), via="web")
    Change.objects.create(
        batch=batch,
        target=HOME.key,
        target_id=str(info.pk),
        before=values,
        after={**values, "diners": [after], "version": 2},
    )

    [entry] = history.list_changes(owner)

    assert entry.undoable
    [change] = entry.changes
    assert change.before is not None and change.before["diners"] == [{**OLD, "can_eat": []}]
    undone = services.undo(owner, batch.pk)
    assert _stored() == [OLD]
    assert undone.batch is not None
    services.undo(owner, undone.batch)
    assert _stored() == [after]


# ── MCP ──────────────────────────────────────────────────────────────────────


def test_get_pantry_always_gives_can_eat_and_the_shared_lists_have_none(token: str) -> None:
    _old_row()

    home = result(call(token, "get_pantry"))["home"]

    assert home["diners"] == [{**OLD, "can_eat": []}]
    assert "can_eat" not in home


@pytest.mark.parametrize("unsent", [{}, {"can_eat": None}], ids=["old-schema", "null"])
def test_a_call_without_can_eat_keeps_the_stored_value(
    token: str, unsent: dict[str, object]
) -> None:
    result(_update(token, _sent(can_eat=["어묵"])))

    edited, added = {**_sent(cannot_eat="게"), **unsent}, {**_sent("첫째"), **unsent}

    saved = result(_update(token, edited, added))

    assert [(d["nickname"], d["can_eat"]) for d in _diners_of(token)] == [
        ("콩이", ["어묵"]),
        ("첫째", []),
    ]
    assert saved["changes"][0]["after"]["diners"][0]["can_eat"] == ["어묵"]


def test_an_old_call_that_changes_nothing_makes_no_batch(token: str) -> None:
    result(_update(token, _sent(can_eat=["어묵"])))

    assert result(_update(token, _sent()))["batch"] is None


def test_a_renamed_person_starts_empty_and_an_empty_list_clears(token: str) -> None:
    result(_update(token, _sent(can_eat=["어묵"])))

    result(_update(token, _sent("둘째")))
    assert _diners_of(token)[0]["can_eat"] == []

    result(_update(token, _sent(can_eat=["어묵"])))
    result(_update(token, _sent(can_eat=[])))
    assert _diners_of(token)[0]["can_eat"] == []


@pytest.mark.parametrize(
    ("diner", "field"),
    [
        (_sent(cannot_eat=OKAY), "diners.0.cannot_eat"),
        (_sent(cannot_eat=OKAY, can_eat=[OKAY]), "diners.0.can_eat"),
        (_sent(can_eat=[OKAY * 9]), "diners.0.can_eat"),
        (_sent(can_eat=OKAY), "diners.0.can_eat"),
    ],
    ids=["filled", "both-sent", "long", "not-a-list"],
)
def test_mcp_refuses_on_the_field_without_values(
    token: str, caplog: pytest.LogCaptureFixture, diner: dict[str, Any], field: str
) -> None:
    result(_update(token, _sent(can_eat=[OKAY])))
    caplog.set_level(logging.DEBUG)

    refused = _update(token, diner).json()

    answered = json.dumps(refused, ensure_ascii=False)
    assert "error" in refused or refused["result"]["isError"]
    assert field in answered
    audited = str(list(AuditEvent._base_manager.values()))
    assert "update_home" in audited
    assert OKAY not in answered and OKAY not in audited and OKAY not in caplog.text
    assert _diners_of(token)[0]["can_eat"] == [OKAY]


def test_mcp_takes_the_old_shape_and_says_the_rules(token: str) -> None:
    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    tools = {tool["name"]: tool for tool in listed}
    schema = tools["update_home"]["inputSchema"]
    diner = schema["$defs"]["DinerInput"]

    assert set(diner["required"]) == {"nickname", "cannot_eat", "dislikes"}
    assert "can_eat" not in schema["properties"]
    said = " ".join(diner["properties"]["can_eat"]["description"].split())
    update = " ".join(tools["update_home"]["description"].split())
    for text in (said, update):
        assert "같은 별명의 저장된 값을 그대로 두고" in text or "저장된 값을 그대로 둔다" in text
        assert "빈 목록" in text
    assert "비우려면 []" in said and "`[]` 를 보내면 비운다" in update
    assert "`can_eat`" in tools["get_pantry"]["description"]


def test_the_instructions_say_how_to_read_can_eat() -> None:
    said = " ".join(settings.SANDCORP_KIT["MCP"]["INSTRUCTIONS"].split())

    for rule in (
        "못 먹는 것은 적힌 뜻으로 읽고",
        "can_eat(먹어도 되는 것)은 그 사람의 cannot_eat 보다 먼저다",
        "다른 사람이나 모두의 못 먹는 것에는 영향이 없다",
        "이렇게 읽은 못 먹는 것은 반드시 빼고",
        "애매하면 알레르기일 수 있으니 마음대로 넣거나 빼지 않고 여쭙는다",
        "추측으로 can_eat 에 저장하지 않는다",
        "그 사람의 can_eat 에 저장하고 바뀐 것을 짧게 보인다",
        "말하는 사람의 별명을 모르면 여쭙는다",
    ):
        assert rule in said


def test_can_eat_values_stay_out_of_the_audit_log_on_success(
    token: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)

    result(_update(token, _sent(can_eat=[OKAY])))
    result(call(token, "get_pantry"))
    result(call(token, "list_changes"))

    audited = str(list(AuditEvent._base_manager.values()))
    assert OKAY not in audited and OKAY not in caplog.text
