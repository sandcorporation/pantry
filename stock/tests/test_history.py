"""「바뀐 것」을 읽는 함수: 묶음의 모양, 되돌릴 수 있는지, 질의 수."""

from collections.abc import Iterator
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test.utils import CaptureQueriesContext
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from accounts.identity import find_or_create_user
from config.tests.support import Idp, at_home, join
from stock import history, records, services
from stock.batches import Saved
from stock.models import Amount, Batch

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner_user(idp: Idp) -> User:
    user = find_or_create_user(idp.web.issuer, "sub-1", "owner@example.com")
    create_home(user, "우리 집", 2)
    return user


@pytest.fixture
def owner(owner_user: User) -> Iterator[Principal]:
    with at_home(owner_user) as principal:
        yield principal


def save(principal: Principal, *changes: services.AnyChange) -> Saved:
    return services.apply_changes(principal, list(changes))


def add_tofu(principal: Principal, count: int = 2) -> Saved:
    return save(
        principal, services.AddStock("두부", amount=Amount.COUNT, count=Decimal(count), unit="모")
    )


def entries(principal: Principal) -> dict[int, history.Entry]:
    return {entry.id: entry for entry in history.list_changes(principal)}


def test_a_batch_tells_when_who_how_and_the_rows_before_and_after(owner: Principal) -> None:
    saved = add_tofu(owner)
    assert saved.batch is not None
    services.undo(owner, saved.batch)

    undo, added = history.list_changes(owner)

    assert added.id == saved.batch
    assert (added.who, added.mine, added.via) == ("owner@example.com", True, "web")
    assert added.at == Batch.objects.get(pk=added.id).created_at
    assert added.undone and not added.undoable
    change = added.changes[0]
    assert change.before is None and change.after is not None
    assert change.after["name"] == "두부"
    assert change.after["amount"] == {"kind": "count", "count": 2.0, "unit": "모"}
    assert undo.undoes == added.id and undo.undoable and undo.changes[0].after is None


def test_a_later_change_blocks_and_names_what_to_undo_first(owner: Principal) -> None:
    saved = add_tofu(owner)
    assert saved.batch is not None
    row = saved.changes[0].id
    later = save(owner, services.UpdateStock(row, 1, name="순두부"))
    assert later.batch is not None

    blocked = entries(owner)[saved.batch]

    assert not blocked.undoable
    assert blocked.reason == "뒤에 같은 것을 고쳐 되돌릴 수 없습니다."
    assert blocked.first == (later.batch,)
    assert entries(owner)[later.batch].undoable
    services.undo(owner, later.batch)
    assert entries(owner)[saved.batch].undoable


def test_a_rename_whose_old_name_another_line_took_gives_the_reason(owner: Principal) -> None:
    first = save(owner, services.AddShopping("우유"))
    renamed = save(owner, services.UpdateShopping(first.changes[0].id, 1, name="두유"))
    save(owner, services.AddShopping("우유"))
    assert renamed.batch is not None

    entry = entries(owner)[renamed.batch]

    assert entry.reason == "같은 이름의 줄이 이미 있어 되돌릴 수 없습니다: 우유"
    assert entry.first == ()


def test_family_sees_a_home_batch_as_not_undoable(owner_user: User, idp: Idp) -> None:
    with at_home(owner_user) as principal:
        saved = save(principal, records.UpdateHome(1, people=3))
    family = find_or_create_user(idp.web.issuer, "sub-2")
    with at_home(owner_user) as principal:
        join(family, records.home_info(principal).tenant, "family")

    with at_home(family) as principal:
        entry = entries(principal)[saved.batch or 0]
        assert entry.reason == "집주인만 되돌릴 수 있습니다."
        assert not entry.mine
    with at_home(owner_user) as principal:
        assert entries(principal)[saved.batch or 0].undoable


def test_a_withdrawn_member_is_shown_without_a_name(owner: Principal) -> None:
    add_tofu(owner)
    Batch.objects.update(actor=None)

    assert history.list_changes(owner)[0].who == "탈퇴한 구성원"
    assert not history.list_changes(owner)[0].mine


def _queries(principal: Principal) -> int:
    with CaptureQueriesContext(connection) as captured:
        history.list_changes(principal)
    return len(captured)


def _some_history(principal: Principal, round_: int) -> None:
    """대상 종류를 모두 건드리고, 막힌 묶음과 되돌린 묶음을 남긴다."""
    tofu = add_tofu(principal)
    save(principal, services.UpdateStock(tofu.changes[0].id, 1, place="냉장"))
    save(principal, services.AddShopping(f"우유{round_}"))
    save(principal, records.AddRecipe(f"국{round_}", 2), records.AddCook("국"))
    version = records.home_info(principal).version
    saved = save(principal, records.UpdateHome(version, people=round_ + 3))
    assert saved.batch is not None
    services.undo(principal, saved.batch)


def test_queries_do_not_grow_with_the_number_of_batches(owner: Principal) -> None:
    _some_history(owner, 1)
    few = _queries(owner)
    _some_history(owner, 2)
    _some_history(owner, 3)

    assert _queries(owner) == few
