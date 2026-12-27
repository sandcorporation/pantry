"""고치기 폼의 재료 줄: 저장된 재료와 폼의 칸 사이, 적은 칼로리의 검사.

줄마다 이름·양·칼로리와 읽은 때의 값(`ingredient_read`)을 함께 싣는다. 칼로리를 그대로 두고
저장하면, 이름을 바꾼 줄은 비우고 양만 바꾼 줄은 양에 비례해 다시 계산한다. 계산은 저장할 때 읽은
값에서 하므로 서랍을 다시 그리거나 비교 화면을 거쳐도 한 번이다.
"""

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from difflib import SequenceMatcher

from django import forms
from django.core.exceptions import ValidationError
from django.http import QueryDict

from stock import records
from stock.kcal import KCAL_RANGE, MAX_KCAL, MIN_KCAL, scaled
from web.step_rows import one_line

_KCAL = forms.IntegerField(required=False, min_value=MIN_KCAL, max_value=MAX_KCAL)

# 저장된 재료 `{"name", "amount", "kcal"?}`.
type Stored = Mapping[str, object]


@dataclass(slots=True)
class Line:
    """폼의 재료 한 줄. 칸은 적은 글 그대로다."""

    name: str = ""
    amount: str = ""
    kcal: str = ""
    # 읽은 때의 `[이름, 양, 칼로리]`. 새 줄은 비어 있다.
    read: str = ""
    # `check` 가 정한 저장할 칼로리와 틀린 까닭.
    value: int | None = None
    error: str = ""


def of_stored(stored: Stored) -> Line:
    name, amount = str(stored["name"]), str(stored["amount"])
    kcal = "" if stored.get("kcal") is None else str(stored["kcal"])
    return Line(name, amount, kcal, json.dumps([name, amount, kcal], ensure_ascii=False))


def read(post: QueryDict, stored: Sequence[Stored]) -> list[Line]:
    names = post.getlist("ingredient_name")
    sent = list(zip(names, post.getlist("ingredient_amount"), strict=False))
    if "ingredient_kcal" not in post:
        return _without_kcal(sent, stored)
    rest = zip(post.getlist("ingredient_kcal"), post.getlist("ingredient_read"), strict=False)
    return [Line(*line, *more) for line, more in zip(sent, rest, strict=False)]


def _key(name: str, amount: str) -> tuple[str, str]:
    """입력 칸이 지운 줄바꿈이나 앞뒤 빈칸만 다른 것은 같은 값이다."""
    return one_line(name), one_line(amount)


def _without_kcal(sent: Sequence[tuple[str, str]], stored: Sequence[Stored]) -> list[Line]:
    """칼로리 칸이 생기기 전에 연 화면. 이름과 양이 저장된 줄과 같으면 그 줄을 읽은 것으로 보고,
    달라진 줄은 새 줄이다. 같은 이름·양의 줄이 여럿이면 값이 서로 바뀌지 않게, 줄 수가 같으면
    같은 자리끼리, 줄을 빼거나 더했으면 앞뒤 줄의 차례에 맞춰 짝짓는다."""
    held = [_key(str(line["name"]), str(line["amount"])) for line in stored]
    keys = [_key(*line) for line in sent]
    matched: dict[int, int] = {}
    if len(held) == len(keys):
        matched = {at: at for at, key in enumerate(keys) if held[at] == key}
    else:
        for at, to, size in SequenceMatcher(None, held, keys, autojunk=False).get_matching_blocks():
            matched.update((to + offset, at + offset) for offset in range(size))
    # 남은 줄은 이름·양이 같은 것을 차례대로 — 차례를 바꿔 적은 줄이다.
    left = [at for at in range(len(held)) if at not in matched.values()]
    for to, key in enumerate(keys):
        found = next((at for at in left if held[at] == key), None)
        if to not in matched and found is not None:
            matched[to] = found
            left.remove(found)
    lines = []
    for to, (name, amount) in enumerate(sent):
        line = of_stored(stored[matched[to]]) if to in matched else Line()
        line.name, line.amount = name, amount
        lines.append(line)
    return lines


def _settled(line: Line) -> int | None:
    """저장할 칼로리. 읽은 그대로 둔 칼로리는 이름이 바뀌었으면 버리고, 양만 바뀌었으면 비례해 다시
    계산한다. 적은 값이 다르면 적은 값이다."""
    try:
        name, amount, kcal = json.loads(line.read)
        if line.value is None or str(line.value) != kcal:
            return line.value
        if one_line(line.name) != one_line(name):
            return None
        if one_line(line.amount) != one_line(amount):
            return scaled(line.value, one_line(amount), one_line(line.amount))
    except ValueError, TypeError, AttributeError:
        # 새 줄(빈 글)이거나 화면이 보내지 않은 꼴.
        pass
    return line.value


def check(lines: Sequence[Line]) -> int:
    """줄마다 저장할 칼로리를 정하고 틀린 칸에 까닭을 붙인다. 첫 틀린 줄의 번호(없으면 0)."""
    first = 0
    for number, line in enumerate(lines, 1):
        try:
            line.value = _KCAL.clean(line.kcal.strip())
        except ValidationError:
            line.error = KCAL_RANGE
            first = first or number
            continue
        line.value = _settled(line)
    return first


def filled(lines: Sequence[Line], stored: Sequence[Stored]) -> list[records.Ingredient]:
    """`check` 한 줄을 저장할 재료로. 이름·양·칼로리가 다 빈 줄은 뺀다. 입력 칸이 지운 줄바꿈만
    다르면 저장된 이름과 양이다."""
    kept = [(line.name.strip(), line.amount.strip(), line.value) for line in lines]
    kept = [line for line in kept if line[0] or line[1] or line[2] is not None]
    held = [(str(line["name"]), str(line["amount"])) for line in stored]
    if [_key(name, amount) for name, amount, _ in kept] == [_key(*line) for line in held]:
        kept = [(*line, value) for line, (_, _, value) in zip(held, kept, strict=True)]
    return [records.Ingredient(*line) for line in kept]
