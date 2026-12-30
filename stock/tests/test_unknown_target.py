"""`TARGETS` 에 없는 대상이 든 묶음: 읽기는 되고, 되돌리기는 통째로 거절하고, 쓰기는 오류다."""

import json
from collections.abc import Iterator
from dataclasses import replace
from datetime import date
from typing import Any

import pytest
from django.contrib.auth.models import User
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.principal import Principal

from config.tests.support import Idp, add_args, at_home, call, open_home, result
from stock import access, batches, history, records, services
from stock.batches import COOK, Saved, UndoBlocked
from stock.models import Batch, Change, CookLog, StockItem

pytestmark = pytest.mark.django_db

# 모르는 대상의 전·후에만 있는 글. 답 어디에도 나오면 안 된다.
HIDDEN = "hidden-value"
UNKNOWN = "여기서 볼 수 없는 변경이 있어 되돌릴 수 없습니다."


@pytest.fixture
def owner_user(idp: Idp) -> User:
    return open_home(idp, "owner", "우리 집")[0]


@pytest.fixture
def owner(owner_user: User) -> Iterator[Principal]:
    with at_home(owner_user) as principal:
        yield principal


def add_unknown(batch: int | None, target_id: str = "1") -> None:
    """뒤 버전이 저장한 것처럼 묶음에 모르는 대상의 줄을 넣는다. 집 문맥 안에서 부른다."""
    assert batch is not None
    Change.objects.create(
        batch_id=batch,
        target="later",
        target_id=target_id,
        before={"word": HIDDEN, "version": 1},
        after={"word": HIDDEN, "version": 2},
    )


def unknown_batch(user: User) -> int:
    """모르는 대상만 든 묶음."""
    batch = Batch.objects.create(created_at=now(), actor=user, via="web")
    add_unknown(batch.pk)
    return batch.pk


def add(principal: Principal, name: str) -> Saved:
    return services.apply_changes(principal, [services.AddStock(name)])


def mixed_batch(principal: Principal, name: str) -> Saved:
    saved = add(principal, name)
    add_unknown(saved.batch)
    return saved


def entries(principal: Principal) -> dict[int, history.Entry]:
    return {entry.id: entry for entry in history.list_changes(principal)}


def names() -> set[str]:
    return set(StockItem.objects.values_list("name", flat=True))


def test_a_batch_with_an_unknown_target_is_read_and_not_undoable(
    owner_user: User, owner: Principal
) -> None:
    mixed = mixed_batch(owner, "두부")
    alone = unknown_batch(owner_user)
    assert mixed.batch is not None

    found = entries(owner)

    for number in (mixed.batch, alone):
        entry = found[number]
        assert (entry.undoable, entry.undone, entry.reason, entry.first) == (
            False,
            False,
            UNKNOWN,
            (),
        )
        assert not services.may_undo(owner, number)
    assert [change.target for change in found[mixed.batch].changes] == ["stock"]
    assert found[alone].changes == ()


@pytest.mark.parametrize("kind", ["mixed", "alone"])
def test_undoing_it_changes_nothing(owner_user: User, owner: Principal, kind: str) -> None:
    saved = add(owner, "두부")
    if kind == "mixed":
        add_unknown(saved.batch)
        number = saved.batch
    else:
        number = unknown_batch(owner_user)
    assert number is not None
    count = Batch.objects.count()

    with pytest.raises(UndoBlocked) as refused:
        services.undo(owner, number)

    assert (str(refused.value), refused.value.batches) == (UNKNOWN, [])
    assert names() == {"두부"} and Batch.objects.count() == count


def test_other_batches_keep_their_undo_and_what_to_undo_first(owner: Principal) -> None:
    first = add(owner, "두부")
    row = first.changes[0].id
    renamed = services.apply_changes(owner, [services.UpdateStock(row, 1, name="순두부")])
    add_unknown(renamed.batch, target_id=row)
    other = add(owner, "우유")
    assert first.batch is not None and renamed.batch is not None and other.batch is not None

    found = entries(owner)

    assert found[first.batch].first == (renamed.batch,)
    assert found[first.batch].reason == history.LATER_CHANGED
    # 뒤에 고친 것이 없어도 있어도 모르는 대상이 든 묶음의 까닭은 같다.
    assert found[renamed.batch].reason == UNKNOWN
    with pytest.raises(UndoBlocked) as refused:
        services.undo(owner, first.batch)
    assert refused.value.batches == [renamed.batch]
    assert found[other.batch].undoable
    services.undo(owner, other.batch)
    assert names() == {"순두부"}


def test_writing_an_unknown_target_is_still_an_error(owner: Principal) -> None:
    later = replace(COOK, key="later")

    with pytest.raises(KeyError), batches.writing(owner, access.WRITE) as draft:
        draft.create(later, CookLog(cooked_on=date(2026, 1, 1), menu="국", note=""))
        draft.commit()

    assert not CookLog.objects.exists() and not Batch.objects.exists()


def _tool(token: str, name: str, arguments: dict[str, object] | None = None) -> tuple[Any, str]:
    response = call(token, name, arguments)
    return result(response), response.content.decode()


def test_the_tools_answer_without_the_unknown_values(idp: Idp, owner_user: User) -> None:
    token = idp.token("owner")
    request: dict[str, object] = {**add_args("두부"), "request_key": "one"}
    saved = result(call(token, "apply_changes", request))
    with at_home(owner_user) as principal:
        add_unknown(saved["batch"])
        alone = unknown_batch(owner_user)
        records.list_recipes(principal)

    pantry, said = _tool(token, "get_pantry")
    assert [row["name"] for row in pantry["stock"]] == ["두부"] and HIDDEN not in said

    listed, said = _tool(token, "list_changes")
    found = {entry["batch"]: entry for entry in listed["batches"]}
    for number in (saved["batch"], alone):
        assert (found[number]["undoable"], found[number]["reason"]) == (False, UNKNOWN)
    assert [c["target"] for c in found[saved["batch"]]["changes"]] == ["stock"]
    assert found[alone]["changes"] == [] and HIDDEN not in said

    # 같은 요청 키를 다시 보낸다.
    again, said = _tool(token, "apply_changes", request)
    assert again == saved and HIDDEN not in said

    for number in (saved["batch"], alone):
        response = call(token, "undo_change", {"batch": number})
        outcome = response.json()["result"]
        assert outcome["isError"], outcome
        assert UNKNOWN in json.dumps(outcome, ensure_ascii=False)
        assert HIDDEN not in response.content.decode()
    with at_home(owner_user):
        assert names() == {"두부"}
