"""고치기 폼의 순서 줄: 저장된 순서와 폼의 칸 사이, 줄 더하기·빼기·차례 바꾸기, 틀린 칸.

순서마다 표지 하나(`step`)가 있고 그 순서의 칸은 `s-<표지>-<칸>` 이다. 순서는 `step` 이 온
차례라서, 비운 칸이나 화면에서 뺀 줄이 있어도 값이 다른 순서로 밀리지 않는다. 검사와 글은
`stock.steps` 가 본다.
"""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field

from django.http import QueryDict

from stock import steps

# 순서 칸을 가진 폼이라는 표시. 순서를 모두 빼도 남는다.
MARK = "has_steps"
BUTTONS = ("add_step", "del_step", "up_step", "down_step", "add_in", "del_in")
_KEY = re.compile(r"[0-9a-z]{1,12}")
# 화면에 놓인 차례. 첫 틀린 칸을 고른다.
_ORDER = (
    "method",
    "heat",
    "celsius",
    "watts",
    "seconds",
    "seconds_to",
    "ingredients",
    "text",
    "until",
)
_PLAIN = ("text", "method", "heat", "celsius", "watts", "until")

type Line = tuple[str, str]


@dataclass(slots=True)
class Row:
    """폼의 순서 한 줄. 칸은 적은 글 그대로다."""

    key: str
    method: str = ""
    heat: str = ""
    celsius: str = ""
    watts: str = ""
    minutes: str = ""
    seconds: str = ""
    to_minutes: str = ""
    to_seconds: str = ""
    lines: list[Line] = field(default_factory=list)
    # 식단 폼이 넣는 것마다 싣는 바탕과 아래의 말(`meal_lines.notes`). 레시피 폼은 비어 있다.
    bases: list[str] = field(default_factory=list)
    notes: list[object] = field(default_factory=list)
    text: str = ""
    until: str = ""
    errors: dict[str, list[str]] = field(default_factory=dict)
    # 초점을 받을 칸이나 단추. `line` 은 넣는 것의 몇 번째(1부터).
    focus: str = ""
    line: int = 0

    @property
    def noted(self) -> list[tuple[str, str, str, object]]:
        """넣는 것의 (이름, 양, 바탕, 말)."""
        return [
            (
                name,
                amount,
                self.bases[at] if at < len(self.bases) else "",
                self.notes[at] if at < len(self.notes) else None,
            )
            for at, (name, amount) in enumerate(self.lines)
        ]

    def sent(self) -> dict[str, object]:
        """`steps.check` 가 읽는 꼴. 비운 칸은 싣지 않는다."""
        sent: dict[str, object] = {
            name: value for name in _PLAIN if (value := getattr(self, name)).strip()
        }
        if lines := [
            {"name": name, "amount": amount}
            for name, amount in self.lines
            if name.strip() or amount.strip()
        ]:
            sent["ingredients"] = lines
        if (seconds := _total(self.minutes, self.seconds)) is not None:
            sent["seconds"] = seconds
        if (end := _total(self.to_minutes, self.to_seconds)) is not None:
            sent["seconds_to"] = end
        return sent


def _total(minutes: str, seconds: str) -> int | str | None:
    """분과 초를 초로. 숫자가 아니면 그 글을 넘겨 검사가 까닭을 말하게 한다."""
    parts = [minutes.strip(), seconds.strip()]
    if not any(parts):
        return None
    for part in parts:
        if part and not (part.isascii() and part.isdigit() and len(part) <= 9):
            return part
    return int(parts[0] or 0) * 60 + int(parts[1] or 0)


def _split(total: int | None) -> Line:
    if total is None:
        return "", ""
    minutes, seconds = divmod(total, 60)
    return str(minutes or ""), str(seconds or "")


def from_step(step: steps.Stored, key: str) -> Row:
    if isinstance(step, str):
        return Row(key, text=step)
    minutes, seconds = _split(step.get("seconds"))
    to_minutes, to_seconds = _split(step.get("seconds_to"))
    celsius, watts = step.get("celsius"), step.get("watts")
    return Row(
        key,
        method=step.get("method", ""),
        heat=step.get("heat", ""),
        celsius="" if celsius is None else str(celsius),
        watts="" if watts is None else str(watts),
        minutes=minutes,
        seconds=seconds,
        to_minutes=to_minutes,
        to_seconds=to_seconds,
        lines=[(line["name"], line["amount"]) for line in step.get("ingredients", [])],
        text=step.get("text", ""),
        until=step.get("until", ""),
    )


def from_steps(stored: Sequence[steps.Stored]) -> list[Row]:
    return [from_step(step, str(number)) for number, step in enumerate(stored, 1)]


def one_line(value: str) -> str:
    """한 줄 입력 칸을 지나온 글. 브라우저는 줄바꿈을 지운다."""
    return value.replace("\r", "").replace("\n", "").strip()


def _text(value: str) -> str:
    """여러 줄 칸을 지나온 글. 브라우저는 줄바꿈을 CRLF 로 보낸다."""
    return value.replace("\r\n", "\n").replace("\r", "\n").strip()


def _seen(row: Row) -> tuple[object, ...]:
    """폼을 거쳐도 같은 값."""
    single = (row.method, row.heat, row.celsius, row.watts)
    times = (row.minutes, row.seconds, row.to_minutes, row.to_seconds)
    lines = [(one_line(name), one_line(amount)) for name, amount in row.lines]
    return (
        *map(one_line, single + times),
        tuple(line for line in lines if any(line)),
        _text(row.text),
        _text(row.until),
    )


def _posted(post: QueryDict) -> list[Row]:
    rows = []
    for key in dict.fromkeys(post.getlist("step")):
        if not _KEY.fullmatch(key):
            continue
        row = Row(key)
        for name in (*_PLAIN, "minutes", "seconds", "to_minutes", "to_seconds"):
            setattr(row, name, post.get(f"s-{key}-{name}", ""))
        names = post.getlist(f"s-{key}-in_name")
        amounts = post.getlist(f"s-{key}-in_amount")
        row.lines = list(zip(names, amounts, strict=False))
        row.bases = post.getlist(f"s-{key}-in_basis")
        rows.append(row)
    return rows


def read(post: QueryDict, stored: Sequence[steps.Stored]) -> tuple[list[Row], list[object] | None]:
    """보낸 폼의 순서 줄과 보낸 순서. 배포 전에 연 폼은 순서를 `steps` 글 하나로 보낸다.

    둘 다 없는 요청은 순서가 None 이라 바꾸지 않는다."""
    if MARK in post:
        rows = _posted(post)
        seen = [(step, _seen(from_step(step, ""))) for step in stored]
        sent: list[object] = []
        for row in rows:
            mine = _seen(row)
            # 손대지 않은 줄은 저장된 값 그대로 넣는다.
            sent.append(next((step for step, theirs in seen if theirs == mine), row.sent()))
    elif "steps" in post:
        text = str(post["steps"])
        texts = [step for step in stored if isinstance(step, str)]
        if len(texts) == len(stored) and _text(text) == _text("\n".join(texts)):
            return from_steps(stored), list(stored)
        lines = [line.strip() for line in text.splitlines() if line.strip()]
        rows = [Row(str(number), text=line) for number, line in enumerate(lines, 1)]
        sent = [row.sent() for row in rows]
    else:
        return from_steps(stored), None
    return rows, sent


def _new_key(rows: Sequence[Row]) -> str:
    return str(max((int(row.key) for row in rows if row.key.isdigit()), default=0) + 1)


def press(post: QueryDict, rows: list[Row]) -> str | None:
    """스크립트 없이 누른 줄 단추를 따른다. 저장하지 않는다.

    순서 단추가 아니면 None. 돌려주는 글은 줄이 아닌 곳에 둘 초점이다."""
    button = next((name for name in BUTTONS if name in post), None)
    if button is None:
        return None
    if button == "add_step":
        rows.append(Row(_new_key(rows), focus="method"))
        return ""
    key, _, number = str(post[button]).partition(":")
    at = next((index for index, row in enumerate(rows) if row.key == key), None)
    if at is None:
        return ""
    row = rows[at]
    if button == "del_step":
        del rows[at]
        if not rows:
            return "add_step"
        rows[min(at, len(rows) - 1)].focus = "del"
    elif button in ("up_step", "down_step"):
        to = at - 1 if button == "up_step" else at + 1
        if 0 <= to < len(rows):
            rows[at], rows[to] = rows[to], rows[at]
        row.focus = "up" if button == "up_step" else "down"
    elif button == "add_in":
        row.lines.append(("", ""))
        row.focus, row.line = "in_name", len(row.lines)
    else:
        row.lines = [line for index, line in enumerate(row.lines, 1) if str(index) != number]
        row.bases = [basis for index, basis in enumerate(row.bases, 1) if str(index) != number]
        row.focus, row.line = "add_in", 0
        if row.lines and number.isdigit():
            row.focus, row.line = "del_in", min(int(number), len(row.lines))
    return ""


def _bad_line(row: Row) -> tuple[str, int]:
    """넣는 것의 첫 틀린 칸."""
    for number, (name, amount) in enumerate(row.lines, 1):
        if len(name.strip()) > steps.MAX_NAME or (amount.strip() and not name.strip()):
            return "in_name", number
        if len(amount.strip()) > steps.MAX_INGREDIENT_AMOUNT:
            return "in_amount", number
    return "in_name", 1


def mark(rows: Sequence[Row], faults: Sequence[steps.Fault], *, focus: bool) -> list[str]:
    """틀린 칸에 까닭을 붙이고 첫 칸에 초점을 둔다. 어느 줄도 아닌 까닭을 돌려준다."""
    rest = []
    for fault in faults:
        if fault.index is None or fault.field not in _ORDER:
            rest.append(fault.said)
            continue
        said = rows[fault.index].errors.setdefault(fault.field, [""])
        said[0] = f"{said[0]} {fault.said}".strip()
    if focus and (row := next((row for row in rows if row.errors), None)):
        row.focus = next(name for name in _ORDER if name in row.errors)
        if row.focus == "ingredients":
            row.focus, row.line = _bad_line(row)
    return rest
