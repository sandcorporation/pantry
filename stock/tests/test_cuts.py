"""완료 때 줄일 양의 셈(명세 규칙 14). DB 없는 표 시험이다."""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Any

import pytest

from stock import cuts
from stock.cuts import ExtraUsed, LineUsed, Result, RowCut


@dataclass(frozen=True)
class Held:
    pk: int
    name: str
    amount: str
    count: Decimal | None = None
    unit: str = ""
    expires_on: date | None = None
    bought_on: date = date(2026, 1, 1)


def _counted(pk: int, count: str, unit: str = "모", name: str = "두부", **kwargs: Any) -> Held:
    return Held(pk, name, "count", Decimal(count), unit, **kwargs)


def _stated(pk: int, amount: str, name: str = "두부", **kwargs: Any) -> Held:
    return Held(pk, name, amount, **kwargs)


def _line(use: dict[str, Any] | None = None, name: str = "두부") -> dict[str, Any]:
    used = {"type": "none"} if use is None else {"name": name, **use}
    return {"name": name, "amount": "", "use": used}


def _count(count: str, unit: str = "모") -> dict[str, Any]:
    return _line({"type": "count", "count": count, "unit": unit})


def _left(state: str) -> dict[str, Any]:
    return _line({"type": "state", "left": state, "buy": False})


def _sum(value: str) -> Decimal:
    return Decimal(value)


def _row(pk: int, count: str | None, amount: str = "count") -> RowCut:
    return RowCut(pk, amount, None if count is None else Decimal(count))


# 이름: (재고, 재료 줄, 고친 값, (결과, 방식, 지금, 바뀔, 닿는 줄))
CASES: dict[str, tuple[list[Held], dict[str, Any], LineUsed | None, tuple[Any, ...]]] = {
    "개수가 넉넉하면 줄인다": (
        [_counted(1, "2")],
        _count("1"),
        None,
        (Result.CUT, "count", _sum("2"), _sum("1"), (_row(1, "1"),)),
    ),
    "모자라면 있는 만큼 줄인다": (
        [_counted(1, "1")],
        _count("2"),
        None,
        (Result.SHORT, "count", _sum("1"), _sum("0"), (_row(1, "0"),)),
    ),
    "재고에 없다": ([], _count("1"), None, (Result.ABSENT, None, None, None, ())),
    "「없음」 줄은 없는 것": (
        [_stated(1, "none")],
        _left("little"),
        None,
        (Result.ABSENT, None, None, None, ()),
    ),
    "0개인 줄은 없는 것": (
        [_counted(1, "0")],
        _count("1"),
        None,
        (Result.ABSENT, None, None, None, ()),
    ),
    "단위가 다르다": (
        [_counted(1, "1", "팩")],
        _count("1"),
        None,
        (Result.MISMATCH, "count", _sum("1"), _sum("1"), ()),
    ),
    "개수로 적었는데 재고는 상태": (
        [_stated(1, "plenty")],
        _count("1"),
        None,
        (Result.MISMATCH, "state", "plenty", "plenty", ()),
    ),
    "상태로 적었는데 재고는 개수": (
        [_counted(1, "2")],
        _left("little"),
        None,
        (Result.MISMATCH, "count", _sum("2"), _sum("2"), ()),
    ),
    "넉넉함에서 조금으로": (
        [_stated(1, "plenty")],
        _left("little"),
        None,
        (Result.CUT, "state", "plenty", "little", (_row(1, None, "little"),)),
    ),
    "많은 쪽으로는 안 바꾼다": (
        [_stated(1, "little")],
        _left("plenty"),
        None,
        (Result.KEPT, "state", "little", "little", (_row(1, None, "little"),)),
    ),
    "「양 안 적음」은 어느 상태로든": (
        [_stated(1, "unknown")],
        _left("plenty"),
        None,
        (Result.CUT, "state", "unknown", "plenty", (_row(1, None, "plenty"),)),
    ),
    "상태 줄이 여럿이면 가장 많은 줄": (
        [_stated(1, "little"), _stated(2, "unknown"), _stated(3, "plenty")],
        _left("none"),
        None,
        (Result.CUT, "state", "unknown", "none", (_row(2, None, "none"),)),
    ),
    "같은 상태면 기한 이른 줄": (
        [_stated(1, "plenty"), _stated(2, "plenty", expires_on=date(2026, 2, 1))],
        _left("little"),
        None,
        (Result.CUT, "state", "plenty", "little", (_row(2, None, "little"),)),
    ),
    "개수 줄은 기한 이른 것부터, 기한 없는 줄은 뒤": (
        [
            _counted(1, "2"),
            _counted(2, "1", expires_on=date(2026, 3, 1)),
            _counted(3, "1", expires_on=date(2026, 2, 1)),
        ],
        _count("3"),
        None,
        (
            Result.CUT,
            "count",
            _sum("4"),
            _sum("1"),
            (_row(3, "0"), _row(2, "0"), _row(1, "1")),
        ),
    ),
    "줄이지 않는 재료": (
        [_counted(1, "2")],
        _line(),
        None,
        (Result.KEPT, "count", _sum("2"), _sum("2"), ()),
    ),
    "줄이지 않고 재고도 없다": ([], _line(), None, (Result.SKIPPED, None, None, None, ())),
    "줄이지 않음에 쓴 개수를 적는다": (
        [_counted(1, "2")],
        _line(),
        LineUsed(0, count=Decimal(1)),
        (Result.CUT, "count", _sum("2"), _sum("1"), (_row(1, "1"),)),
    ),
    "줄이지 않음에 남은 상태를 적는다": (
        [_stated(1, "plenty")],
        _line(),
        LineUsed(0, left="none"),
        (Result.CUT, "state", "plenty", "none", (_row(1, None, "none"),)),
    ),
    "다른 단위에 지금 재고의 단위로 적는다": (
        [_counted(1, "2", "팩")],
        _count("1"),
        LineUsed(0, count=Decimal(1), unit="팩"),
        (Result.CUT, "count", _sum("2"), _sum("1"), (_row(1, "1"),)),
    ),
    "0개로 고치면 줄이지 않는다": (
        [_counted(1, "2")],
        _count("1"),
        LineUsed(0, count=Decimal(0)),
        (Result.SKIPPED, "count", _sum("2"), _sum("2"), ()),
    ),
    "아무것도 안 고르면 줄이지 않는다": (
        [_stated(1, "plenty")],
        _left("little"),
        LineUsed(0),
        (Result.SKIPPED, "state", "plenty", "plenty", ()),
    ),
    "없는 재고에 적어도 없다": (
        [],
        _line(),
        LineUsed(0, count=Decimal(1)),
        (Result.ABSENT, None, None, None, ()),
    ),
}


@pytest.mark.parametrize("case", CASES)
def test_one_ingredient(case: str) -> None:
    stock, line, used, expected = CASES[case]

    (cut,) = cuts.plan([line], stock, [] if used is None else [used])

    assert (cut.result, cut.mode, cut.before, cut.after, cut.rows) == expected


@pytest.mark.parametrize(
    ("amount", "options"),
    [
        ("unknown", ("plenty", "little", "none")),
        ("plenty", ("plenty", "little", "none")),
        ("little", ("little", "none")),
    ],
)
def test_the_states_to_choose_are_never_more_than_now(
    amount: str, options: tuple[str, ...]
) -> None:
    (cut,) = cuts.plan([_line()], [_stated(1, amount)])

    assert cut.options == options


@pytest.mark.parametrize(
    ("stock", "results", "shorts"),
    [
        ("2", [Result.CUT, Result.SHORT], [None, Decimal(1)]),
        # 앞 재료가 다 쓴 뒤의 재료는 「없음」이 아니라 모자람이다.
        ("1", [Result.CUT, Result.SHORT], [None, Decimal(2)]),
    ],
)
def test_two_ingredients_of_one_stock_count_on_from_each_other(
    stock: str, results: list[Result], shorts: list[Decimal | None]
) -> None:
    planned = cuts.plan([_count("1"), _count("2")], [_counted(1, stock)])

    assert [cut.result for cut in planned] == results
    assert [cut.short for cut in planned] == shorts
    assert planned[1].before == Decimal(stock) - 1


def test_extras_follow_the_ingredients_and_the_missed_ones_are_named() -> None:
    planned = cuts.plan(
        [_count("2"), _left("little")],
        [_counted(1, "1.5"), _counted(2, "3", "개", name="계란")],
        extra=[ExtraUsed("계란", count=Decimal(1)), ExtraUsed("파", count=Decimal(1))],
    )

    assert [(cut.line, cut.name, cut.result) for cut in planned] == [
        (0, "두부", Result.SHORT),
        (1, "두부", Result.MISMATCH),
        (None, "계란", Result.CUT),
        (None, "파", Result.ABSENT),
    ]
    assert cuts.missed(planned) == [
        {"name": "두부", "result": "short", "short": "0.5", "unit": "모"},
        {"name": "두부", "result": "mismatch", "short": "", "unit": ""},
        {"name": "파", "result": "absent", "short": "", "unit": ""},
    ]
