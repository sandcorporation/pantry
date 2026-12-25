"""사람별 못 먹는 것·싫어하는 것: 저장 규칙, MCP, 되돌리기, 삭제."""

import json
import logging
from collections.abc import Iterator
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core import clock
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from accounts.deletion import delete_home
from accounts.homes import create_home
from config.tests.support import Idp, at_home, call, join, notify, result, rpc
from stock import history, records, services
from stock.batches import HOME, UndoBlocked
from stock.models import Batch, Change, HomeInfo

pytestmark = pytest.mark.django_db

# 거절 문구·로그·감사 기록에서 값으로 찾는 표지.
NICK = "별명표지7q"
AVOID = "못먹는표지7q"
HATE = "싫어하는표지7q"
ME = services.Diner("나", ["땅콩"], ["가지"])
MATE = services.Diner("짝", ["새우"], [])


@pytest.fixture
def owner_user(idp: Idp) -> User:
    user = idp.login(Client(), "owner")
    create_home(user, "우리 집", 2)
    return user


@pytest.fixture
def owner(owner_user: User) -> Iterator[Principal]:
    with at_home(owner_user) as principal:
        yield principal


def _save(principal: Principal, *changes: services.AnyChange) -> int:
    saved = services.apply_changes(principal, changes)
    assert saved.batch is not None
    return saved.batch


def _diners() -> list[dict[str, Any]]:
    held: list[dict[str, Any]] = HomeInfo.objects.get().diners
    return held


def _names() -> list[str]:
    return [diner["nickname"] for diner in _diners()]


# ── 저장 규칙 ────────────────────────────────────────────────────────────────


def test_diners_are_trimmed_and_not_matched_to_the_head_count(owner: Principal) -> None:
    _save(
        owner,
        services.UpdateHome(
            1,
            diners=[
                services.Diner(" 나 ", [" 땅콩 ", "", "땅콩"], ["가지"]),
                MATE,
                services.Diner("손님"),
            ],
        ),
    )

    assert _diners() == [
        {"nickname": "나", "cannot_eat": ["땅콩"], "dislikes": ["가지"]},
        {"nickname": "짝", "cannot_eat": ["새우"], "dislikes": []},
        {"nickname": "손님", "cannot_eat": [], "dislikes": []},
    ]
    assert HomeInfo.objects.get().people == 2


def test_the_shared_lists_stay_and_an_unsent_diner_list_is_left_alone(owner: Principal) -> None:
    _save(owner, services.UpdateHome(1, cannot_eat=["우유"], dislikes=["오이"]))
    _save(owner, services.UpdateHome(2, diners=[ME]))
    _save(owner, services.UpdateHome(3, people=3))

    info = HomeInfo.objects.get()
    assert (info.cannot_eat, info.dislikes, _names()) == (["우유"], ["오이"], ["나"])

    _save(owner, services.UpdateHome(4, diners=[]))
    assert _diners() == []


@pytest.mark.parametrize(
    ("diners", "field", "said"),
    [
        ([ME, services.Diner("  ", [AVOID])], "diners.1.nickname", "2번째 사람의 별명을 적어"),
        (
            [services.Diner(NICK * 9)],
            "diners.0.nickname",
            "1번째 사람의 별명은 50자까지",
        ),
        (
            [services.Diner(NICK), ME, services.Diner(f"  {NICK} ")],
            "diners.2.nickname",
            "3번째 사람의 별명이 1번째 사람과 겹칩니다",
        ),
        (
            [ME, services.Diner(NICK, [AVOID * 9])],
            "diners.1.cannot_eat",
            "2번째 사람의 못 먹는 것: 한 줄은 50자까지",
        ),
        (
            [services.Diner(NICK, [], [f"{HATE}{n}" for n in range(51)])],
            "diners.0.dislikes",
            "1번째 사람의 싫어하는 것: 50개까지",
        ),
        (
            [services.Diner(f"{NICK}{n}") for n in range(51)],
            "diners",
            "사람은 50명까지",
        ),
    ],
)
def test_a_wrong_diner_is_named_by_position_and_field_without_values(
    owner: Principal,
    caplog: pytest.LogCaptureFixture,
    diners: list[services.Diner],
    field: str,
    said: str,
) -> None:
    caplog.set_level(logging.DEBUG)

    with pytest.raises(services.ChangesRejected) as caught:
        services.apply_changes(owner, [services.UpdateHome(1, diners=diners)])

    error = caught.value
    assert [problem.field for problem in error.problems] == [field]
    assert said in error.problems[0].reason
    answered = f"{error} {error.fields} {error.extra}"
    audited = str(list(AuditEvent._base_manager.values()))
    for value in (NICK, AVOID, HATE):
        assert value not in answered
        assert value not in audited
        assert value not in caplog.text
    assert _diners() == []


def test_fifty_diners_with_fifty_characters_are_accepted(owner: Principal) -> None:
    diners = [services.Diner(f"{n:02}" + "가" * 48, ["나" * 50]) for n in range(50)]

    _save(owner, services.UpdateHome(1, diners=diners))

    assert len(_diners()) == 50


def test_family_reads_diners_but_does_not_change_them(idp: Idp, owner_user: User) -> None:
    with at_home(owner_user) as owner:
        _save(owner, services.UpdateHome(1, diners=[ME]))
    family_user = idp.login(Client(), "family")
    join(family_user, Tenant.objects.get(), "family")

    with at_home(family_user) as family:
        assert records.home_info(family).diners[0]["nickname"] == "나"
        with pytest.raises(NotPermitted, match="집주인만 고칩니다"):
            services.apply_changes(family, [services.UpdateHome(2, diners=[])])
        assert _names() == ["나"]


# ── 되돌리기 ─────────────────────────────────────────────────────────────────


def test_a_diner_change_is_undone_and_redone(owner: Principal) -> None:
    _save(owner, services.UpdateHome(1, diners=[ME]))
    changed = _save(owner, services.UpdateHome(2, diners=[ME, MATE]))

    undone = services.undo(owner, changed)
    assert _names() == ["나"]

    assert undone.batch is not None
    services.undo(owner, undone.batch)
    assert _names() == ["나", "짝"]


def test_a_diner_change_after_a_batch_blocks_its_undo(owner: Principal) -> None:
    people = _save(owner, services.UpdateHome(1, people=3))
    diners = _save(owner, services.UpdateHome(2, diners=[ME]))

    with pytest.raises(UndoBlocked) as caught:
        services.undo(owner, people)

    assert caught.value.batches == [diners]
    assert _names() == ["나"]


def _old_batch(principal: Principal) -> int:
    """사람 목록 칸이 없던 때의 묶음(인원 2 → 3). 전·후에 `diners` 가 없다."""
    info = HomeInfo.objects.get()
    before = {
        "name": "우리 집",
        "people": 2,
        "cannot_eat": [],
        "dislikes": [],
        "tools": [],
        "version": 1,
    }
    HomeInfo.objects.filter(pk=info.pk).update(people=3, version=2)
    assert principal.user_id is not None
    batch = Batch.objects.create(created_at=clock.now(), actor_id=int(principal.user_id), via="web")
    Change.objects.create(
        batch=batch,
        target=HOME.key,
        target_id=str(info.pk),
        before=before,
        after={**before, "people": 3, "version": 2},
    )
    return batch.pk


def test_a_batch_from_before_diners_is_read_and_undone(owner: Principal) -> None:
    old = _old_batch(owner)

    [entry] = history.list_changes(owner)
    assert entry.undoable
    assert "diners" not in (entry.changes[0].before or {})

    undone = services.undo(owner, old)
    assert (HomeInfo.objects.get().people, _diners()) == (2, [])
    assert undone.batch is not None
    services.undo(owner, undone.batch)
    assert (HomeInfo.objects.get().people, _diners()) == (3, [])


def test_undoing_a_batch_from_before_diners_keeps_diners_added_later(owner: Principal) -> None:
    old = _old_batch(owner)
    _save(owner, services.UpdateHome(2, diners=[ME, MATE]))

    assert history.list_changes(owner)[-1].undoable
    undone = services.undo(owner, old)

    assert (HomeInfo.objects.get().people, _names()) == (2, ["나", "짝"])
    assert undone.batch is not None
    services.undo(owner, undone.batch)
    assert (HomeInfo.objects.get().people, _names()) == (3, ["나", "짝"])


def test_a_batch_from_before_diners_is_blocked_by_a_later_change_to_its_columns(
    owner: Principal,
) -> None:
    old = _old_batch(owner)
    later = _save(owner, services.UpdateHome(2, people=4, diners=[ME]))

    with pytest.raises(UndoBlocked) as caught:
        services.undo(owner, old)

    assert caught.value.batches == [later]
    assert _names() == ["나"]


def test_code_that_does_not_know_the_column_can_still_add_a_home() -> None:
    tenant = Tenant.objects.create(name="옛 코드의 집")

    with connection.cursor() as cursor:
        cursor.execute(
            "INSERT INTO stock_homeinfo (tenant_id, people, cannot_eat, dislikes, tools, version) "
            "VALUES (%s, 2, '[]', '[]', '[]', 1) RETURNING diners::text",
            [tenant.pk],
        )
        assert cursor.fetchone() == ("[]",)


# ── MCP ──────────────────────────────────────────────────────────────────────


@pytest.fixture
def token(idp: Idp, owner_user: User) -> str:
    return idp.token("owner")


def _home(token: str) -> dict[str, Any]:
    home: dict[str, Any] = result(call(token, "get_pantry"))["home"]
    return home


def _sent(nickname: str, cannot_eat: list[str], dislikes: list[str]) -> dict[str, Any]:
    return {"nickname": nickname, "cannot_eat": cannot_eat, "dislikes": dislikes}


def test_mcp_reads_and_replaces_the_diner_list(token: str) -> None:
    both = [_sent("나", ["땅콩"], ["가지"]), _sent("짝", ["새우"], [])]
    result(call(token, "update_home", {"version": 1, "cannot_eat": ["우유"], "diners": both}))

    home = _home(token)
    assert (home["diners"], home["cannot_eat"], home["dislikes"]) == (both, ["우유"], [])

    result(call(token, "update_home", {"version": 2, "people": 3}))
    assert _home(token)["diners"] == both

    saved = result(call(token, "update_home", {"version": 3, "diners": both[:1]}))
    assert saved["changes"][0]["after"]["diners"] == both[:1]
    batches = result(call(token, "list_changes"))["batches"]
    assert batches[0]["changes"][0]["before"]["diners"] == both

    result(call(token, "undo_change", {"batch": saved["batch"]}))
    assert _home(token)["diners"] == both


@pytest.mark.parametrize(
    "diners",
    [
        [{"nickname": NICK, "dislikes": [HATE]}],
        [{"nickname": NICK, "cannot_eat": AVOID, "dislikes": [HATE]}],
        [{NICK: {"cannot_eat": [AVOID]}, "cannot_eat": [], "dislikes": []}],
        [_sent(NICK, [AVOID], [HATE]), _sent(NICK, [], [])],
        [_sent(NICK, [AVOID * 9], [])],
        NICK,
    ],
    ids=["missing-list", "not-a-list", "nickname-as-key", "same-nickname", "too-long", "a-string"],
)
def test_mcp_refusals_and_records_carry_no_values(
    token: str, caplog: pytest.LogCaptureFixture, diners: object
) -> None:
    caplog.set_level(logging.DEBUG)

    refused = call(token, "update_home", {"version": 1, "diners": diners})

    body = refused.json()
    assert "error" in body or body["result"]["isError"]
    audited = str(list(AuditEvent._base_manager.values()))
    assert "update_home" in audited
    answered = json.dumps(body, ensure_ascii=False)
    for value in (NICK, AVOID, HATE):
        assert value not in answered
        assert value not in audited
        assert value not in caplog.text
    assert _home(token)["diners"] == []


def test_mcp_descriptions_say_how_the_list_is_replaced_and_read(token: str) -> None:
    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    tools = {tool["name"]: tool for tool in listed}

    update = " ".join(tools["update_home"]["description"].split())
    assert "보내지 않은 사람은 지워진다" in update
    assert "home.diners 를 먼저 읽고, 고친 것을 합쳐 모든 사람을 보낸다" in update
    assert "아예 보내지 않으면 바꾸지 않는다" in update
    assert "`kept`" in tools["undo_change"]["description"]
    schema = tools["update_home"]["inputSchema"]
    assert "diners" not in schema.get("required", [])
    said = " ".join(settings.SANDCORP_KIT["MCP"]["INSTRUCTIONS"].split())
    for rule in (
        "누가 먹는지 말하면 모두의 것",
        "diners 의 그 사람들 것만",
        "말이 없으면 모두의 것과 diners 전원의 것",
        "못 먹는 것은 반드시 빼고, 싫어하는 것은 되도록 피한다",
    ):
        assert rule in said


# ── 집과 함께 지워진다 ───────────────────────────────────────────────────────


@pytest.mark.parametrize("way", ["delete", "withdraw"])
def test_diners_go_with_the_home(owner_user: User, way: str) -> None:
    with at_home(owner_user) as owner:
        _save(owner, services.UpdateHome(1, diners=[ME]))
        if way == "delete":
            delete_home(owner, "우리 집")
    if way == "withdraw":
        assert notify("user.deleted", sub="owner") == 204

    assert not HomeInfo._base_manager.exists()
    assert not Change._base_manager.exists()
