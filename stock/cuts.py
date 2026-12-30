"""완료 때 줄일 양(명세 규칙 14). DB 를 읽지 않는 순수 함수다 — 완료 확인의 「지금 → 바뀔 양」과
저장이 `plan` 하나를 쓴다."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from functools import partial
from typing import Any, Protocol

from django.db.models import TextChoices

from stock.models import Amount

# 개수에 단위를 안 적었고 재고의 단위도 모를 때.
DEFAULT_UNIT = "개"
# 「쓰고 난 상태」로 고를 수 있는 것. 뒤로 갈수록 적다.
STATES = (Amount.PLENTY, Amount.LITTLE, Amount.NONE)
# 상태 줄의 많고 적음. 「양 안 적음」은 가장 많은 것으로 보아 어느 상태로든 바꾼다.
_RANK = {Amount.NONE: 0, Amount.LITTLE: 1, Amount.PLENTY: 2, Amount.UNKNOWN: 3}


class Result(TextChoices):
    CUT = "cut", "줄임"
    SHORT = "short", "모자람"
    ABSENT = "absent", "재고에 없음"
    MISMATCH = "mismatch", "단위나 적는 방식이 다름"
    # 재고가 있는데 그대로다: 줄이지 않는 재료이거나, 고른 상태가 지금보다 적지 않다.
    KEPT = "kept", "그대로 둠"
    # 줄이지 않기로 했다(확인에서 고름, 또는 재고에 없는 「줄이지 않음」 재료).
    SKIPPED = "skipped", "줄이지 않음"


# 저장한 뒤의 답에 이름을 싣는 결과.
MISSED = (Result.SHORT, Result.ABSENT, Result.MISMATCH)


class Held(Protocol):
    """재고 한 줄에서 보는 칸."""

    @property
    def pk(self) -> int: ...
    @property
    def name(self) -> str: ...
    @property
    def amount(self) -> str: ...
    @property
    def count(self) -> Decimal | None: ...
    @property
    def unit(self) -> str: ...
    @property
    def expires_on(self) -> date | None: ...
    @property
    def bought_on(self) -> date: ...


@dataclass(frozen=True, slots=True)
class LineUsed:
    """확인에서 고친 쓴 양. `line` 은 재료의 줄 차례(0부터). `count`(과 `unit`)나 `left` 중 하나를
    보내고, 둘 다 없거나 개수가 0 이면 줄이지 않는다. `unit` 이 비면 지금 재고의 단위다."""

    line: int
    count: Decimal | None = None
    unit: str = ""
    left: str | None = None


@dataclass(frozen=True, slots=True)
class ExtraUsed:
    """재료 목록에 없던 것. 꼴은 `LineUsed` 와 같다."""

    name: str
    count: Decimal | None = None
    unit: str = ""
    left: str | None = None


@dataclass(frozen=True, slots=True)
class RowCut:
    """「쓰기」가 닿는 재고 줄과 그 줄의 남는 양. 상태를 그대로 두고 쓴 줄도 든다."""

    pk: int
    amount: str
    count: Decimal | None


@dataclass(frozen=True, slots=True)
class Cut:
    """재료 하나(`line` 이 None 이면 목록에 없던 것)를 지금 재고에서 어떻게 줄이는지."""

    line: int | None
    # 재고 이름.
    name: str
    result: Result
    # 확인에서 적을 칸: "count"(개수, `unit`) 나 "state"(`options`). 재고에 없으면 None.
    mode: str | None = None
    unit: str = ""
    # 쓰려는 개수나 쓰고 난 상태.
    count: Decimal | None = None
    left: str | None = None
    # 지금 → 바뀔 양. 개수면 그 단위의 합, 상태면 가장 많은 줄의 상태. 재고에 없으면 None.
    before: Decimal | str | None = None
    after: Decimal | str | None = None
    options: tuple[str, ...] = ()
    # 모자란 개수.
    short: Decimal | None = None
    rows: tuple[RowCut, ...] = ()


@dataclass(frozen=True, slots=True)
class Lacked:
    """저장한 뒤의 답: 모자라거나 줄이지 못한 재료."""

    name: str
    # `MISSED` 중 하나.
    result: str
    # 모자란 개수와 그 단위. 모자람일 때만.
    short: str = ""
    unit: str = ""

    @property
    def reason(self) -> str:
        return str(Result(self.result).label)


@dataclass(frozen=True, slots=True)
class _Want:
    """쓰려는 양. 둘 다 None 이면 줄이지 않는다."""

    count: Decimal | None = None
    unit: str = ""
    left: str | None = None

    @property
    def nothing(self) -> bool:
        return self.count is None and self.left is None


@dataclass(slots=True)
class _Row:
    """앞 재료가 줄인 뒤의 양을 들고 있는 재고 줄."""

    pk: int
    name: str
    amount: str
    count: Decimal | None
    unit: str


def use_order(held: Held) -> tuple[bool, date, date, int]:
    """기한 이른 것부터, 기한 없는 줄은 맨 뒤."""
    return (held.expires_on is None, held.expires_on or date.max, held.bought_on, held.pk)


def live(held: Held) -> bool:
    """「없음」과 0개인 줄은 재고가 없는 것이다(규칙 6)."""
    return held.amount != Amount.NONE and (held.count is None or held.count > 0)


def stock_name(line: Mapping[str, Any]) -> str:
    """재료 줄이 보는 재고 이름."""
    use = line.get("use")
    return str(use["name"] if use and use["type"] != "none" else line["name"])


def _written(line: Mapping[str, Any]) -> _Want:
    use = line.get("use")
    if not use or use["type"] == "none":
        return _Want()
    if use["type"] == "count":
        return _Want(Decimal(use["count"]), use["unit"])
    return _Want(left=use["left"])


def _offer(written: _Want, rows: Sequence[_Row]) -> tuple[str, str]:
    """적어 둔 대로 못 줄일 때까지 쳐서, 지금 재고를 줄이려면 적을 방식과 단위."""
    counted = [row for row in rows if row.count is not None]
    stated = [row for row in rows if row.count is None]
    state = ("state", "")
    if written.count is not None:
        if any(row.unit == written.unit for row in counted):
            return "count", written.unit
        # 셀 수 없는 줄이 있으면 남은 정도를 고른다.
        if any(row.amount in (Amount.PLENTY, Amount.UNKNOWN) for row in stated):
            return state
    elif written.left is not None and stated:
        return state
    return ("count", counted[0].unit) if counted else state


def _edited(used: LineUsed | ExtraUsed, unit: str) -> _Want:
    if used.left is not None:
        return _Want(left=used.left)
    if used.count is None or used.count == 0:
        return _Want()
    return _Want(used.count, used.unit.strip() or unit)


def _cut(
    line: int | None,
    name: str,
    written: _Want,
    used: LineUsed | ExtraUsed | None,
    rows: Sequence[_Row],
) -> Cut:
    mode, unit = _offer(written, rows) if rows else (None, "")
    want = written if used is None else _edited(used, unit or written.unit or DEFAULT_UNIT)
    cut = partial(Cut, line=line, name=name, count=want.count, left=want.left)
    if mode is None:
        result = Result.SKIPPED if want.nothing else Result.ABSENT
        return cut(result=result, unit=want.unit)

    counted = [row for row in rows if row.count is not None]
    stated = [row for row in rows if row.count is None]
    matching: list[_Row] = []
    if want.count is not None and (matching := [r for r in counted if r.unit == want.unit]):
        mode, unit = "count", want.unit
    elif want.left is not None and (matching := stated):
        mode, unit = "state", ""

    before: Decimal | str
    after: Decimal | str
    options: tuple[str, ...] = ()
    short: Decimal | None = None
    changed: list[RowCut] = []
    # 줄일 줄이 있으면 아래에서 바뀐다.
    unmatched = Result.KEPT if used is None else Result.SKIPPED
    result = unmatched if want.nothing else Result.MISMATCH

    if mode == "count":
        held = [row for row in counted if row.unit == unit]
        before = sum((row.count or Decimal(0) for row in held), Decimal(0))
        if want.count is not None and matching:
            rest = want.count
            for row in matching:
                assert row.count is not None
                if (taken := min(row.count, rest)) > 0:
                    row.count -= taken
                    rest -= taken
                    changed.append(RowCut(row.pk, row.amount, row.count))
            result, short = (Result.SHORT, rest) if rest > 0 else (Result.CUT, None)
        after = sum((row.count or Decimal(0) for row in held), Decimal(0))
    else:
        # 가장 많은 줄. 같으면 먼저 쓸 줄이다.
        top = max(stated, key=lambda row: _RANK[Amount(row.amount)])
        before = top.amount
        options = tuple(s for s in STATES if _RANK[s] <= _RANK[Amount(top.amount)])
        if want.left is not None and matching:
            # 지금보다 많은 쪽으로는 바꾸지 않는다. 쓴 줄이라는 표시는 남는다.
            if _RANK[Amount(want.left)] < _RANK[Amount(top.amount)]:
                top.amount, result = want.left, Result.CUT
            else:
                result = Result.KEPT
            changed.append(RowCut(top.pk, top.amount, None))
        after = top.amount
    return cut(
        result=result,
        mode=mode,
        unit=unit,
        before=before,
        after=after,
        options=options,
        short=short,
        rows=tuple(changed),
    )


def plan(
    ingredients: Sequence[Mapping[str, Any]],
    stock: Sequence[Held],
    uses: Sequence[LineUsed] = (),
    extra: Sequence[ExtraUsed] = (),
) -> tuple[Cut, ...]:
    """재료 줄의 차례대로, 그 뒤에 목록에 없던 것. 같은 재고를 쓰면 앞이 줄인 뒤의 양에서 센다.

    `uses` 에 없는 줄은 적어 둔 대로 줄인다. 값의 검사는 부르는 쪽이 한다."""
    # 있고 없음은 이 요리가 손대기 전으로 본다 — 앞 재료가 다 쓴 뒤의 재료는 「모자람」이다.
    rows = [
        _Row(held.pk, held.name, held.amount, held.count, held.unit)
        for held in sorted(stock, key=use_order)
        if live(held)
    ]
    edited = {used.line: used for used in uses}
    cuts = []
    for index, line in enumerate(ingredients):
        name = stock_name(line)
        mine = [row for row in rows if row.name == name]
        cuts.append(_cut(index, name, _written(line), edited.get(index), mine))
    for used in extra:
        mine = [row for row in rows if row.name == used.name]
        cuts.append(_cut(None, used.name, _Want(), used, mine))
    return tuple(cuts)


def missed(cuts: Sequence[Cut]) -> list[dict[str, str]]:
    """모자라거나 줄이지 못한 것. 저장해 두는 꼴이고 `Lacked` 의 칸이다."""
    return [
        {
            "name": cut.name,
            "result": str(cut.result),
            "short": "" if cut.short is None else f"{cut.short.normalize():f}",
            "unit": "" if cut.short is None else cut.unit,
        }
        for cut in cuts
        if cut.result in MISSED
    ]
