"""PostgreSQL 두 연결: 첫 요청이 묶음을 만드는 중에 둘째 요청이 온다."""

import contextvars
import threading
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import IntegrityError, connection, connections, transaction
from django.test import Client
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, add_args, at_home, call, result
from stock import meal_shopping, services
from stock.batches import Draft
from stock.models import Batch, MealCheck, Recipe, ShoppingItem, StockItem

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
    owner: type = Draft,
) -> tuple[Any, Any]:
    """`first` 를 `<owner>.<pause_after>`(기본 `Draft`)를 처음 지난 자리에 세우고,
    `second` 가 DB 잠금을 기다리기 시작한 것을 본 뒤 푼다."""
    paused, release = threading.Event(), threading.Event()
    original = getattr(owner, pause_after)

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

    monkeypatch.setattr(owner, pause_after, pausing)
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


@pytest.fixture
def user(token: str) -> User:
    return User.objects.get()


def _as[T](user: User, service: Callable[[Principal], T]) -> Callable[[], T]:
    def run() -> T:
        with at_home(user) as principal:
            return service(principal)

    return run


def _listed() -> list[ShoppingItem]:
    return list(ShoppingItem.unscoped(reason="시험: 장보기 줄"))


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


def test_the_same_purchase_sent_twice_at_once_is_stocked_once(
    token: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    def send() -> Any:
        return call(token, "apply_changes", add_args("두부")).json()["result"]

    first, second = _overlap(monkeypatch, "create", send, send)

    assert not first.get("isError")
    assert second["structuredContent"]["error"] == "conflict"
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


def test_two_people_finishing_shopping_at_once_stock_it_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at_home(user) as me:
        services.apply_changes(me, [services.AddShopping("두부"), services.AddShopping("우유")])
        for item in services.list_shopping(me):
            services.check_shopping(me, str(item.pk), True)
    finish = _as(user, services.finish_shopping)

    first, second = _overlap(monkeypatch, "create", finish, finish)

    assert [row["name"] for row in first.stocked] == ["두부", "우유"]
    assert second == services.Finished(None, (), ())
    assert sorted(_rows()) == ["두부", "우유"] and _listed() == []
    # 더하기 하나, 장보기 끝 하나.
    assert Batch.unscoped(reason="시험: 묶음 세기").count() == 2


def _short_of_tofu(me: Principal) -> None:
    use = services.CountUse("두부", Decimal(1), "모")
    lines = [services.MealIngredient("두부", "1모", use=use)]
    services.apply_changes(me, [services.AddMeal(name="두부조림", ingredients=lines)])


def _press_meal_line(me: Principal) -> Any:
    return services.check_meal_line(me, "두부", "모", Decimal(1))


def test_two_people_finishing_shopping_at_once_stock_a_meal_line_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at_home(user) as me:
        _short_of_tofu(me)
        _press_meal_line(me)
    finish = _as(user, services.finish_shopping)

    first, second = _overlap(monkeypatch, "create", finish, finish)

    assert [row["name"] for row in first.stocked] == ["두부"]
    assert second == services.Finished(None, (), ())
    assert sorted(_rows()) == ["두부"]


def test_two_people_checking_one_meal_line_at_once_do_not_double_it(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    with at_home(user) as me:
        _short_of_tofu(me)
    press = _as(user, _press_meal_line)

    first, second = _overlap(monkeypatch, "save", press, press, owner=MealCheck)

    assert first == second and first.count == Decimal(1)
    with at_home(user) as me:
        assert [line.checked for line in meal_shopping.tally(me).lines] == [True]


@pytest.mark.parametrize("checked", [True, False])
def test_two_people_pressing_one_line_at_once_leave_the_value_they_pressed(
    user: User, monkeypatch: pytest.MonkeyPatch, checked: bool
) -> None:
    with at_home(user) as me:
        services.apply_changes(me, [services.AddShopping("두부")])
        item_id = str(services.list_shopping(me)[0].pk)
        services.check_shopping(me, item_id, not checked)
    press = _as(user, lambda me: services.check_shopping(me, item_id, checked))

    first, second = _overlap(monkeypatch, "save", press, press, owner=ShoppingItem)

    assert first == second
    assert [item.checked for item in _listed()] == [checked]


def test_two_people_adding_one_name_at_once_leave_one_line(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add(count: int) -> Callable[[], Any]:
        change = services.AddShopping("두부", amount="count", count=Decimal(count))
        return _as(user, lambda me: services.apply_changes(me, [change]))

    _overlap(monkeypatch, "create", add(1), add(2))

    assert [(item.name, item.count) for item in _listed()] == [("두부", Decimal(2))]


def test_only_new_refuses_the_name_being_added_at_once(
    user: User, monkeypatch: pytest.MonkeyPatch
) -> None:
    def add(*, only_new: bool) -> Callable[[], Any]:
        def run(me: Principal) -> str:
            change = services.AddShopping("두부", only_new=only_new)
            try:
                services.apply_changes(me, [change])
            except services.ChangesConflict:
                return "refused"
            return "saved"

        return _as(user, run)

    outcomes = _overlap(monkeypatch, "create", add(only_new=False), add(only_new=True))

    assert outcomes == ("saved", "refused")
    assert [item.name for item in _listed()] == ["두부"]


def test_the_database_refuses_a_second_line_of_the_same_name(user: User) -> None:
    with (
        at_home(user),
        pytest.raises(IntegrityError, match="stock_shopping_name_once"),
        transaction.atomic(),
    ):
        ShoppingItem.objects.create(name="두부")
        ShoppingItem.objects.create(name="두부")

    assert _listed() == []
