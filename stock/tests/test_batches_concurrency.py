"""PostgreSQL 두 연결: 첫 요청이 묶음을 만드는 중에 둘째 요청이 온다."""

import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection, connections
from django.test import Client

from accounts.homes import create_home
from config.tests.support import Idp, add_args, at_home, call, result
from stock import services
from stock.batches import Draft
from stock.models import Batch, Recipe, StockItem

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def token(idp: Idp) -> str:
    create_home(idp.login(Client(), "sub-1"), "우리 집", 2)
    return idp.token("sub-1")


def _someone_waits_for_a_lock() -> bool:
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT EXISTS (SELECT 1 FROM pg_stat_activity"
            " WHERE datname = current_database() AND wait_event_type = 'Lock')"
        )
        return bool(cursor.fetchone()[0])


def _overlap(
    monkeypatch: pytest.MonkeyPatch,
    pause_after: str,
    first: Callable[[], Any],
    second: Callable[[], Any],
) -> tuple[Any, Any]:
    """`first` 를 `Draft.<pause_after>` 를 처음 지난 자리에 세우고, `second` 가 DB 잠금을
    기다리기 시작한 것을 본 뒤 푼다."""
    paused, release = threading.Event(), threading.Event()
    original = getattr(Draft, pause_after)

    def pausing(*args: Any, **kwargs: Any) -> Any:
        value = original(*args, **kwargs)
        if not paused.is_set():
            paused.set()
            assert release.wait(5)
        return value

    def run(request: Callable[[], Any]) -> Any:
        try:
            return request()
        finally:
            connections.close_all()

    monkeypatch.setattr(Draft, pause_after, pausing)
    with ThreadPoolExecutor(2) as pool:
        # 가짜 인증 서버는 contextvar 에 꽂혀 있다.
        one = pool.submit(contextvars.copy_context().run, run, first)
        try:
            assert paused.wait(5)
            two = pool.submit(contextvars.copy_context().run, run, second)
            while not two.done() and not _someone_waits_for_a_lock():
                pass
            assert not two.done(), two.result()
        finally:
            release.set()
        return one.result(), two.result()


def _rows() -> dict[str, StockItem]:
    return {item.name: item for item in StockItem.unscoped(reason="시험: 저장된 줄")}


def test_the_same_request_key_at_once_saves_once_and_answers_alike(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def send() -> Any:
        args = {**add_args("두부"), "request_key": "k-1"}
        return result(call(token, "apply_changes", args))

    first, second = _overlap(monkeypatch, "create", send, send)

    assert first == second
    assert list(_rows()) == ["두부"]
    assert Batch.unscoped(reason="시험: 묶음 세기").count() == 1


def test_batches_taking_rows_in_opposite_order_do_not_deadlock(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    changes = add_args("두부", "우유")["changes"]
    assert isinstance(changes, list)
    for change in changes:
        change["amount"] = {"kind": "count", "count": 5}
    result(call(token, "apply_changes", {"changes": changes}))
    ids = {name: str(item.pk) for name, item in _rows().items()}

    def use(*names: str) -> Callable[[], Any]:
        used = [{"op": "use", "target": "stock", "id": ids[n], "count": 1} for n in names]
        return lambda: result(call(token, "apply_changes", {"changes": used}))

    _overlap(monkeypatch, "change", use("두부", "우유"), use("우유", "두부"))

    assert [item.count for item in _rows().values()] == [3, 3]


def test_the_later_of_two_edits_of_one_version_is_refused(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    result(call(token, "apply_changes", add_args("두부")))
    item = _rows()["두부"]

    def move(place: str) -> Callable[[], Any]:
        change = {"op": "update", "target": "stock", "id": str(item.pk), "version": 1}
        args: dict[str, object] = {"changes": [{**change, "place": place}]}
        return lambda: call(token, "apply_changes", args).json()["result"]

    first, second = _overlap(monkeypatch, "change", move("냉장"), move("냉동"))

    assert not first.get("isError")
    assert second["structuredContent"]["error"] == "conflict"
    assert _rows()["두부"].place == "냉장"


def test_the_later_of_two_recipe_edits_of_one_version_is_refused(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    owner = User.objects.get()
    with at_home(owner) as principal:
        services.apply_changes(principal, [services.AddRecipe("찌개", 2)])
        recipe_id = str(Recipe.objects.get().pk)

    def serve(servings: int) -> Callable[[], str]:
        def request() -> str:
            with at_home(owner) as principal:
                change = services.UpdateRecipe(recipe_id, 1, servings=servings)
                try:
                    services.apply_changes(principal, [change])
                except services.ChangesConflict:
                    return "conflict"
                return "saved"

        return request

    assert _overlap(monkeypatch, "change", serve(3), serve(4)) == ("saved", "conflict")
    assert Recipe.unscoped(reason="시험: 저장된 레시피").get().servings == 3
