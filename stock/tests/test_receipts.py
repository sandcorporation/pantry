"""산 것이 두 번 들어오지 않기: 최근 같은 이름 거절, 들어온 양 맞추기, 장보기 줄 빼기.

MCP 로 들어온 요청은 키트가 주체의 `via` 를 `mcp` 로 바꾼 것이다."""

from collections.abc import Iterator
from dataclasses import replace
from datetime import datetime, timedelta
from decimal import Decimal
from typing import Any
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core import clock
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, add_args, at_home, call, result
from stock import services
from stock.models import Batch, StockItem

pytestmark = pytest.mark.django_db

SEOUL = ZoneInfo("Asia/Seoul")


@pytest.fixture
def web() -> Client:
    return Client()


@pytest.fixture
def user(idp: Idp, web: Client) -> User:
    person = idp.login(web, "sub-1")
    create_home(person, "우리 집", 2)
    return person


@pytest.fixture
def me(user: User) -> Iterator[Principal]:
    """웹에서 온 요청."""
    with at_home(user) as principal:
        yield principal


@pytest.fixture
def ai(me: Principal) -> Principal:
    """같은 사람이 MCP 로 온 요청."""
    return replace(me, via="mcp")


def _bought(name: str, count: int | None = None, unit: str = "개", **fields: Any) -> Any:
    if count is not None:
        fields |= {"amount": "count", "count": Decimal(count), "unit": unit}
    return services.AddStock(name, **fields)


def _add(who: Principal, name: str, count: int | None = None, **fields: Any) -> int | None:
    return services.apply_changes(who, [_bought(name, count, **fields)]).batch


def _rows(name: str) -> list[dict[str, Any]]:
    """다 쓴 줄까지."""
    return [services.stock_row(item) for item in StockItem.objects.filter(name=name).order_by("pk")]


def _row(name: str) -> dict[str, Any]:
    (row,) = _rows(name)
    return row


def _amounts(name: str) -> tuple[Any, Any]:
    """(남은 양, 들어온 양) — 개수면 숫자, 아니면 상태."""
    row = _row(name)
    left, arrived = (
        row[key]["kind"] if row[key]["count"] is None else row[key]["count"]
        for key in ("amount", "arrived")
    )
    return left, arrived


def _use(who: Principal, name: str, **fields: Any) -> int | None:
    return services.apply_changes(who, [services.UseStock(name=name, **fields)]).batch


def _match(who: Principal, name: str, **fields: Any) -> int | None:
    """영수증의 양(`arrived_*`)을 그 줄에 맞춘다."""
    row = _row(name)
    change = services.UpdateStock(row["id"], row["version"], **fields)
    return services.apply_changes(who, [change]).batch


def _counted(count: int, **fields: Any) -> dict[str, Any]:
    return {"arrived_amount": "count", "arrived_count": Decimal(count), **fields}


def _refused(who: Principal, *changes: Any) -> tuple[services.Problem, ...]:
    before = Batch.objects.count()
    with pytest.raises((services.ChangesConflict, services.ChangesRejected)) as raised:
        services.apply_changes(who, list(changes))
    assert Batch.objects.count() == before
    error = raised.value
    assert isinstance(error, services.ChangesConflict | services.ChangesRejected)
    return error.problems


def _listed(me: Principal) -> list[str]:
    return [line.name for line in services.list_shopping(me)]


# ── 겹침 ─────────────────────────────────────────────────────────────────────


@pytest.mark.parametrize("way", ["web", "mcp", "finish"])
def test_a_recent_name_however_it_came_in_is_refused_with_its_row(
    me: Principal, ai: Principal, way: str
) -> None:
    if way == "finish":
        services.apply_changes(
            me, [services.AddShopping("두부", amount="count", count=Decimal(2), unit="모")]
        )
        services.check_shopping(me, str(services.list_shopping(me)[0].pk), True)
        services.finish_shopping(me)
    else:
        _add(me if way == "web" else ai, "두부", 2, unit="모")
    there = _row("두부")

    with pytest.raises(services.ChangesConflict) as raised:
        services.apply_changes(ai, [_bought(" 두부 ", 2, unit="모"), _bought("우유")])

    (problem,) = raised.value.problems
    assert (problem.index, problem.field, list(problem.rows)) == (0, "separate", [there])
    # 문장만 읽어도 고칠 줄과 들어온 양을 알고, 따로 산 것으로 다시 보낼 수 있다.
    message = str(raised.value)
    assert f"[id {there['id']}, version {there['version']}] 두부 2모" in message
    assert "들어온 양 2모" in message and "separate" in message
    assert _rows("우유") == []

    services.apply_changes(ai, [_bought("두부", 2, unit="모", separate=True), _bought("우유")])

    assert [row["amount"]["count"] for row in _rows("두부")] == [2, 2]


def test_a_used_up_row_is_still_a_candidate(me: Principal, ai: Principal) -> None:
    _add(me, "두부", 1)
    _use(me, "두부", count=Decimal(1))

    (problem,) = _refused(ai, _bought("두부", 1))

    rows: tuple[Any, ...] = problem.rows
    assert [(row["amount"]["count"], row["arrived"]["count"]) for row in rows] == [(0, 1)]


def test_an_out_row_is_refused_when_recent_and_replaced_only_when_saved(
    me: Principal, ai: Principal
) -> None:
    _add(me, "간장", amount="none")
    out = _row("간장")

    (problem,) = _refused(ai, _bought("간장", amount="plenty"))

    # 거절하면 「없음」 줄은 그대로다.
    assert list(problem.rows) == _rows("간장") == [out]

    batch = _add(ai, "간장", amount="plenty", separate=True)

    assert _row("간장")["id"] != out["id"]
    assert batch is not None
    services.undo(me, batch)
    assert _row("간장")["id"] == out["id"]
    # 되살아난 줄은 처음 들어온 때를 그대로 가져 다시 후보다.
    _refused(ai, _bought("간장", amount="plenty"))


def test_an_undone_add_is_not_a_candidate_until_it_is_brought_back(
    me: Principal, ai: Principal
) -> None:
    batch = _add(me, "두부")
    assert batch is not None
    undone = services.undo(me, batch).batch
    assert undone is not None

    again = _add(ai, "두부")

    assert again is not None
    services.undo(me, again)
    services.undo(me, undone)
    (problem,) = _refused(ai, _bought("두부"))
    assert len(problem.rows) == 1


@pytest.mark.parametrize(("days", "refused"), [(3, True), (4, False)])
def test_recent_means_the_last_three_days_in_korea(user: User, days: int, refused: bool) -> None:
    def at(moment: datetime, separate: bool = False) -> None:
        with clock.use_clock(clock.FixedClock(moment)), at_home(user) as principal:
            _add(replace(principal, via="mcp"), "두부", separate=separate)

    # 한국 날짜로는 12월 1일, UTC 로는 11월 30일.
    at(datetime(2026, 12, 1, 0, 30, tzinfo=SEOUL))
    later = datetime(2026, 12, 1, 23, 59, tzinfo=SEOUL) + timedelta(days=days)

    if refused:
        with pytest.raises(services.ChangesConflict):
            at(later)
    else:
        at(later)


def test_lines_of_one_request_are_not_compared_with_each_other(ai: Principal) -> None:
    services.apply_changes(ai, [_bought("우유", 1), _bought("우유", 2)])

    assert [row["amount"]["count"] for row in _rows("우유")] == [1, 2]


def test_the_web_adds_the_same_name_as_before(web: Client, user: User) -> None:
    with at_home(user) as me:
        services.apply_changes(me, [services.AddShopping("두부")])
    form = {"name": "두부", "amt": "count", "count": "1", "unit": "모", "place": "", "due": ""}

    assert [web.post("/add/", form).status_code for _ in range(2)] == [302, 302]

    with at_home(user) as me:
        assert len(_rows("두부")) == 2
        assert _listed(me) == ["두부"]


def test_a_resent_request_key_gives_the_first_result_instead_of_a_refusal(
    idp: Idp, user: User
) -> None:
    token = idp.token("sub-1")
    args = {**add_args("두부"), "request_key": "k-1"}

    first = result(call(token, "apply_changes", args))

    assert result(call(token, "apply_changes", args)) == first
    refused = call(token, "apply_changes", add_args("두부")).json()["result"]
    assert refused["isError"] and refused["structuredContent"]["error"] == "conflict"


def test_recent_rows_include_the_used_up_ones(me: Principal, ai: Principal) -> None:
    with clock.use_clock(clock.FixedClock(clock.now() - timedelta(days=4))):
        _add(me, "쌀")
    _add(me, "두부", 1)
    _use(me, "두부", count=Decimal(1))

    assert [item.name for item in services.list_recent_stock(ai)] == ["두부"]


# ── 들어온 양 맞추기 (시나리오 9) ────────────────────────────────────────────


def test_matching_the_arrived_count_keeps_what_was_used(me: Principal, ai: Principal) -> None:
    _add(ai, "두부", 2, unit="모")
    _use(me, "두부", count=Decimal(1))

    # 영수증이 같으면 바뀌는 것이 없다.
    assert _match(ai, "두부", **_counted(2)) is None
    assert _amounts("두부") == (1, 2)

    batch = _match(ai, "두부", **_counted(4), bought_on=datetime(2026, 1, 2).date())

    assert _amounts("두부") == (3, 4)
    assert str(_row("두부")["bought_on"]) == "2026-01-02"
    assert batch is not None
    services.undo(me, batch)
    assert _amounts("두부") == (1, 2)


def test_the_amount_left_never_goes_below_zero(me: Principal, ai: Principal) -> None:
    _add(ai, "계란", 10)
    _use(me, "계란", count=Decimal(8))

    _match(ai, "계란", **_counted(6))

    assert _amounts("계란") == (0, 6)


def test_a_counted_difference_does_not_take_an_amount_left(ai: Principal) -> None:
    _add(ai, "두부", 2, unit="모")
    row = _row("두부")
    change = services.UpdateStock(
        row["id"], row["version"], amount="count", count=Decimal(2), unit="모", **_counted(2)
    )

    (problem,) = _refused(ai, change)

    assert problem.field == "amount"
    assert _amounts("두부") == (2, 2)


@pytest.mark.parametrize("arrived", ["plenty", "little", "unknown"])
def test_an_unused_row_without_a_count_takes_the_receipt_amount(
    ai: Principal, arrived: str
) -> None:
    _add(ai, "간장", amount=arrived)

    _match(ai, "간장", **_counted(2, arrived_unit="병"))

    assert _amounts("간장") == (2, 2)
    assert _row("간장")["amount"]["unit"] == "병"


@pytest.mark.parametrize(
    ("arrived", "left"),
    # 상태가 그대로인 「쓰기」(넉넉함 → 넉넉함)도 쓴 것이다.
    [("plenty", "plenty"), ("plenty", "little"), ("unknown", "little")],
)
def test_a_used_row_without_a_count_is_saved_only_with_the_amount_left(
    me: Principal, ai: Principal, arrived: str, left: str
) -> None:
    _add(ai, "간장", amount=arrived)
    _use(me, "간장", left=left)
    there = _row("간장")
    bare = services.UpdateStock(there["id"], there["version"], **_counted(1, arrived_unit="병"))

    (problem,) = _refused(ai, bare)

    assert (problem.field, list(problem.rows)) == ("amount", [there])

    _match(ai, "간장", amount="little", **_counted(1, arrived_unit="병"))

    assert _amounts("간장") == ("little", 1)


def test_a_remaining_amount_edited_by_hand_counts_as_used(me: Principal, ai: Principal) -> None:
    _add(ai, "간장", amount="plenty")
    _match(me, "간장", amount="little")
    row = _row("간장")

    _refused(ai, services.UpdateStock(row["id"], row["version"], **_counted(1)))


def test_undoing_a_use_makes_the_row_unused_again(me: Principal, ai: Principal) -> None:
    _add(ai, "간장", amount="plenty")
    batch = _use(me, "간장", left="plenty")
    assert batch is not None
    services.undo(me, batch)

    _match(ai, "간장", **_counted(1))

    assert _amounts("간장") == (1, 1)


def test_another_unit_is_not_a_difference_and_a_blank_unit_is_the_rows(ai: Principal) -> None:
    _add(ai, "두부", 2, unit="모")

    _match(ai, "두부", **_counted(3))

    assert (_amounts("두부"), _row("두부")["amount"]["unit"]) == ((3, 3), "모")

    _match(ai, "두부", **_counted(1, arrived_unit="팩"))

    assert (_amounts("두부"), _row("두부")["amount"]["unit"]) == ((1, 1), "팩")


@pytest.mark.parametrize(
    "fields",
    [
        {"arrived_amount": "none"},
        {"arrived_amount": "count"},
        {"arrived_amount": "count", "arrived_count": Decimal(0)},
        {"arrived_amount": "한 봉"},
    ],
)
def test_a_wrong_arrived_amount_saves_nothing(ai: Principal, fields: dict[str, Any]) -> None:
    _add(ai, "두부", 2)
    row = _row("두부")

    (problem,) = _refused(ai, services.UpdateStock(row["id"], row["version"], **fields))

    assert problem.field == "arrived"
    assert _row("두부") == row


# ── 장보기 줄 ────────────────────────────────────────────────────────────────


def test_what_the_ai_saves_leaves_shopping_in_the_same_batch(me: Principal, ai: Principal) -> None:
    services.apply_changes(
        me, [services.AddShopping("두부"), services.AddShopping("세제", food=False)]
    )
    line = services.list_shopping(me)[0]

    # 빠질 줄을 함께 빼 달라고 보내도 된다.
    saved = services.apply_changes(
        ai, [_bought("두부"), services.RemoveShopping(str(line.pk), line.version)]
    )
    assert _listed(me) == ["세제"]
    assert saved.batch is not None
    services.undo(me, saved.batch)
    assert (_listed(me), _rows("두부")) == (["두부", "세제"], [])

    batch = _add(ai, "두부")

    assert _listed(me) == ["세제"]
    assert batch is not None
    services.undo(me, batch)
    assert (_listed(me), _rows("두부")) == (["두부", "세제"], [])


def test_a_line_the_same_request_writes_stays_on_the_list(me: Principal, ai: Principal) -> None:
    services.apply_changes(me, [services.AddShopping("두부"), services.AddShopping("우유")])
    milk = services.list_shopping(me)[1]

    services.apply_changes(
        ai,
        [
            _bought("두부"),
            _bought("우유"),
            _bought("계란"),
            services.AddShopping("두부"),
            services.UpdateShopping(str(milk.pk), milk.version, amount="plenty"),
            services.AddShopping("계란"),
        ],
    )

    assert _listed(me) == ["두부", "우유", "계란"]


def test_a_refused_request_leaves_the_shopping_list(me: Principal, ai: Principal) -> None:
    _add(me, "두부")
    services.apply_changes(me, [services.AddShopping("두부"), services.AddShopping("우유")])

    _refused(ai, _bought("우유"), _bought("두부"))

    assert _listed(me) == ["두부", "우유"]
