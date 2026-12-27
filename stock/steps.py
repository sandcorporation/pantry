"""레시피 순서 한 줄: 조리법 표, 다듬기와 검사, 재료 대조, 화면의 글.

순서는 글이거나 `FIELDS` 칸의 객체다(저장과 MCP 가 같은 이름). 빈 칸은 저장하지 않고, 할 일만 남은
객체는 글로 저장한다. 조리법의 이름·불과 온도의 갈래·필수 칸은 `METHODS` 에만 있다.

사람의 저장은 할 일만 필수고, AI 의 저장(`by_ai`)은 조리법의 필수 칸과 재료 대조를 함께 본다.
되돌리기는 저장했던 값을 그대로 넣으므로 여기를 지나지 않는다."""

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TypedDict

MAX_NAME = 50
MAX_INGREDIENT_AMOUNT = 30
# 재료·순서·집 정보 목록의 줄 수.
MAX_ITEMS = 50
MAX_TEXT = 500
MAX_UNTIL = 200
HEATS = ("약불", "중약불", "중불", "중강불", "강불")
# 거절 문장의 끝. 이미 열린 대화의 AI 는 새 칸을 모른다.
OLD_SCHEMA = "도구 설명이 옛것이면 새 대화에서 다시 저장해 주세요."
CELSIUS = (30, 300)
WATTS = (100, 3000)
SECONDS = (1, 7 * 24 * 60 * 60)


@dataclass(frozen=True, slots=True)
class Method:
    name: str
    # 불·온도를 적는 칸(`heat`·`celsius`·`watts`). 비면 적지 않는다.
    level: str = ""
    # AI 가 저장할 때 꼭 적는 칸. 할 일과 조리법은 늘 적는다.
    required: tuple[str, ...] = ()


def _cooked(name: str, level: str) -> Method:
    return Method(name, level, (level, "seconds", "until"))


METHODS = {
    method.name: method
    for method in (
        Method("손질"),
        Method("섞기"),
        Method("재우기", required=("seconds",)),
        _cooked("굽기", "heat"),
        _cooked("볶기", "heat"),
        _cooked("끓이기", "heat"),
        _cooked("조리기", "heat"),
        _cooked("찌기", "heat"),
        _cooked("삶기", "heat"),
        _cooked("튀기기", "heat"),
        _cooked("에어프라이어", "celsius"),
        _cooked("전자레인지", "watts"),
        _cooked("오븐", "celsius"),
        Method("밥솥"),
        Method("담기"),
        Method("그 밖"),
    )
}

# 사람이 읽는 칸 이름.
LABELS = {
    "text": "할 일",
    "ingredients": "넣는 것",
    "method": "조리법",
    "heat": "불",
    "celsius": "온도",
    "watts": "전력",
    "seconds": "시간",
    "seconds_to": "끝 시간",
    "until": "끝낼 상태",
}
FIELDS = tuple(LABELS)
LEVELS = ("heat", "celsius", "watts")


class StepIngredient(TypedDict):
    name: str
    amount: str


class StepFields(TypedDict, total=False):
    text: str
    ingredients: list[StepIngredient]
    method: str
    heat: str
    celsius: int
    watts: int
    seconds: int
    seconds_to: int
    until: str


type Stored = str | StepFields


@dataclass(frozen=True, slots=True)
class Fault:
    """틀린 곳 하나. `index` 는 0부터 센 순서이고, None 이면 `field` 는 변경의 칸이다."""

    index: int | None
    field: str
    reason: str
    missing: bool = False
    # 그 순서의 조리법(거절 문장에 적는다).
    method: str = ""
    # 화면에 보일 까닭. `reason` 이 칸 이름이나 AI 에게 하는 말을 담을 때만 따로 둔다.
    screen: str = ""

    @property
    def said(self) -> str:
        return self.screen or self.reason


@dataclass(frozen=True, slots=True)
class Checked:
    steps: list[Stored] = field(default_factory=list)
    faults: list[Fault] = field(default_factory=list)


# ── 글 ───────────────────────────────────────────────────────────────────────


def duration(seconds: int, seconds_to: int | None = None) -> str:
    """「30초」「1분 30초」「3–4분」「2시간」."""

    def parts(total: int) -> list[tuple[int, str]]:
        hours, rest = divmod(total, 3600)
        minutes, left = divmod(rest, 60)
        said = [(hours, "시간"), (minutes, "분"), (left, "초")]
        return [(value, unit) for value, unit in said if value]

    def text(said: list[tuple[int, str]]) -> str:
        return " ".join(f"{value}{unit}" for value, unit in said)

    start = parts(seconds)
    if seconds_to is None:
        return text(start)
    end = parts(seconds_to)
    if len(start) == len(end) == 1 and start[0][1] == end[0][1]:
        return f"{start[0][0]}–{text(end)}"
    return f"{text(start)}–{text(end)}"


def temperature(celsius: int) -> str:
    return f"{celsius}℃"


def power(watts: int) -> str:
    return f"{watts}W"


def heading(step: StepFields) -> str:
    """「조리기 · 중약불 · 3–4분」. 적은 칸만."""
    said = [step.get("method", ""), step.get("heat", "")]
    if (celsius := step.get("celsius")) is not None:
        said.append(temperature(celsius))
    if (watts := step.get("watts")) is not None:
        said.append(power(watts))
    if (seconds := step.get("seconds")) is not None:
        said.append(duration(seconds, step.get("seconds_to")))
    return " · ".join(part for part in said if part)


@dataclass(frozen=True, slots=True)
class Shown:
    """화면의 순서 한 줄. 글 순서는 `plain` 이고 `text` 만 있다."""

    text: str
    plain: bool = False
    heading: str = ""
    ingredients: tuple[str, ...] = ()
    until: str = ""


def shown(step: Stored) -> Shown:
    if isinstance(step, str):
        return Shown(step, plain=True)
    lines = step.get("ingredients", [])
    return Shown(
        step.get("text", ""),
        heading=heading(step),
        ingredients=tuple(f"{line['name']} {line['amount']}".strip() for line in lines),
        until=step.get("until", ""),
    )


def _josa(word: str) -> str:
    """이/가."""
    last = ord(word[-1]) - ord("가")
    return "이" if 0 <= last < 11172 and last % 28 else "가"


def required_fields() -> str:
    """조리법마다 AI 가 꼭 적는 칸. 도구 설명과 거절 문장이 쓴다."""
    groups: dict[tuple[str, ...], list[str]] = {}
    for method in METHODS.values():
        groups.setdefault(method.required, []).append(method.name)
    said = []
    for required, names in groups.items():
        fields = "·".join(f"{LABELS[key]}({key})" for key in required) or "더 없음"
        said.append(f"{'·'.join(names)}: {fields}")
    return (
        "순서마다 할 일(text)과 조리법(method)은 꼭 적고, 조리법에 따라 더 적는다. "
        f"{'. '.join(said)}. 넣는 것(ingredients)은 그 순서에 넣을 것이 있을 때 적는다."
    )


# ── 다듬기와 검사 ────────────────────────────────────────────────────────────


def _blank(value: object) -> bool:
    return value is None or value == [] or (isinstance(value, str) and not value.strip())


class _Line:
    """객체 순서 하나를 읽으며 틀린 칸을 모은다."""

    def __init__(self, index: int, sent: Mapping[str, object]) -> None:
        self.index = index
        self.sent = {key: value for key, value in sent.items() if not _blank(value)}
        self.faults: list[Fault] = []
        name = self.sent.get("method")
        self.method = METHODS.get(name.strip()) if isinstance(name, str) else None

    def wrong(self, key: str, reason: str, screen: str = "") -> None:
        self.faults.append(Fault(self.index, key, reason, method=self._name(), screen=screen))

    def missing(self, key: str) -> None:
        reason = f"{LABELS[key]}{_josa(LABELS[key])} 빠졌습니다."
        self.faults.append(Fault(self.index, key, reason, True, self._name()))

    def _name(self) -> str:
        return "" if self.method is None else self.method.name

    def text(self, key: str, limit: int) -> str:
        value = self.sent.get(key, "")
        if not isinstance(value, str):
            self.wrong(key, "글로 적어 주세요.")
            return ""
        value = value.replace("\r\n", "\n").replace("\r", "\n").strip()
        if len(value) > limit:
            self.wrong(key, f"{limit}자까지입니다.")
        return value

    def number(self, key: str, limits: tuple[int, int], said: str) -> int | None:
        value = self.sent.get(key)
        if value is None:
            return None
        # 폼이 보낸 글과 `180.0` 도 정수로 받는다.
        if isinstance(value, str) and value.strip().isascii() and value.strip().isdigit():
            value = int(value.strip()[:12])
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        if not isinstance(value, int) or isinstance(value, bool):
            self.wrong(key, "정수로 적어 주세요.")
            return None
        if not limits[0] <= value <= limits[1]:
            self.wrong(key, f"{said}까지입니다.")
            return None
        return value

    def choice(self, key: str, choices: Collection[str]) -> str:
        value = self.sent.get(key)
        if value is None:
            return ""
        if not isinstance(value, str) or value.strip() not in choices:
            self.wrong(key, f"다음 중 하나로 적어 주세요: {', '.join(choices)}.")
            return ""
        return value.strip()

    def ingredients(self) -> list[StepIngredient]:
        value = self.sent.get("ingredients", [])
        if not isinstance(value, list | tuple):
            self.wrong("ingredients", '{"name","amount"} 객체의 목록으로 적어 주세요.')
            return []
        if len(value) > MAX_ITEMS:
            self.wrong("ingredients", f"{MAX_ITEMS}개까지입니다.")
            return []
        kept: list[StepIngredient] = []
        said: dict[str, None] = {}
        for item in value:
            line = item if isinstance(item, Mapping) else {}
            name, amount = line.get("name", ""), line.get("amount") or ""
            if (
                not isinstance(item, Mapping)
                or set(item) - {"name", "amount"}
                or not isinstance(name, str)
                or not isinstance(amount, str)
            ):
                said['{"name","amount"} 객체의 목록으로 적어 주세요.'] = None
                continue
            name, amount = name.strip(), amount.strip()
            if not name and not amount:
                continue
            if not name:
                said["이름을 적거나 그 줄을 빼 주세요."] = None
            elif len(name) > MAX_NAME:
                said[f"이름은 {MAX_NAME}자까지입니다."] = None
            if len(amount) > MAX_INGREDIENT_AMOUNT:
                said[f"양은 {MAX_INGREDIENT_AMOUNT}자까지입니다."] = None
            kept.append({"name": name, "amount": amount})
        for reason in said:
            self.wrong("ingredients", reason)
        return kept

    def read(self, *, by_ai: bool) -> Stored | None:
        """저장할 꼴. 아무것도 적지 않은 사람의 줄은 None."""
        if not by_ai and not self.sent:
            return None
        for key in [key for key in self.sent if key not in FIELDS]:
            self.wrong(str(key)[:20], "없는 칸입니다. 빼고 보내 주세요.")
        step: StepFields = {}
        step["text"] = self.text("text", MAX_TEXT)
        if lines := self.ingredients():
            step["ingredients"] = lines
        if method := self.choice("method", METHODS):
            step["method"] = method
        if heat := self.choice("heat", HEATS):
            step["heat"] = heat
        low, high = CELSIUS
        said = f"{temperature(low)}부터 {temperature(high)}"
        if (celsius := self.number("celsius", CELSIUS, said)) is not None:
            step["celsius"] = celsius
        said = f"{power(WATTS[0])}부터 {power(WATTS[1])}"
        if (watts := self.number("watts", WATTS, said)) is not None:
            step["watts"] = watts
        said = f"{duration(SECONDS[0])}부터 {duration(SECONDS[1])}"
        seconds = self.number("seconds", SECONDS, said)
        if seconds is not None:
            step["seconds"] = seconds
        if (end := self.number("seconds_to", SECONDS, said)) is not None:
            step["seconds_to"] = end
            if "seconds" not in self.sent:
                self.wrong(
                    "seconds_to",
                    "범위의 처음인 시간(seconds)을 함께 적어 주세요.",
                    "범위의 처음인 시간을 함께 적어 주세요.",
                )
            elif seconds is not None and end <= seconds:
                self.wrong("seconds_to", f"시간({duration(seconds)})보다 길어야 합니다.")
        if until := self.text("until", MAX_UNTIL):
            step["until"] = until

        required: tuple[str, ...] = ("text", "method") if by_ai else ("text",)
        if by_ai and self.method is not None:
            required += self.method.required
        for key in required:
            if key not in self.sent:
                self.missing(key)
        if self.method is not None:
            for key in LEVELS:
                if key in self.sent and key != self.method.level:
                    said = f"{self.method.name}에는 적지 않습니다."
                    self.wrong(key, f"{said} 빼고 보내 주세요.", f"{said} 비워 주세요.")
        return step["text"] if set(step) == {"text"} else step


def _plain(lines: Sequence[str]) -> Checked:
    """사람이 글로만 보낸 순서. 빈 줄은 뺀다."""
    kept: list[Stored] = [line.strip() for line in lines if line.strip()]
    faults = []
    if len(kept) > MAX_ITEMS:
        faults.append(Fault(None, "steps", f"{MAX_ITEMS}개까지입니다."))
    elif any(len(str(line)) > MAX_TEXT for line in kept):
        faults.append(Fault(None, "steps", f"한 줄은 {MAX_TEXT}자까지입니다."))
    return Checked(kept, faults)


def _refused_text(numbers: Sequence[int]) -> Fault:
    listed = ", ".join(str(number) for number in numbers[:10]) + (" …" if numbers[10:] else "")
    return Fault(
        None,
        "steps",
        f"순서를 글로 보낼 수 없습니다(글로 보낸 순서: {listed}번째). 순서마다 객체로 보내 주세요. "
        f"{required_fields()} 불(heat)은 {'·'.join(HEATS)}, 시간(seconds)은 초입니다. "
        f"{OLD_SCHEMA}",
    )


def check(sent: Sequence[object], *, by_ai: bool) -> Checked:
    """보낸 순서를 저장할 꼴로 바꾸고 틀린 곳을 모두 모은다. 줄은 글이거나 객체다."""
    texts = [line for line in sent if isinstance(line, str)]
    if not by_ai and len(texts) == len(sent):
        return _plain(texts)
    # 칸을 모두 비운 줄은 세지 않는다.
    filled = [
        line
        for line in sent
        if not isinstance(line, Mapping) or not all(map(_blank, line.values()))
    ]
    if len(filled) > MAX_ITEMS:
        return Checked(faults=[Fault(None, "steps", f"{MAX_ITEMS}개까지입니다.")])
    steps: list[Stored] = []
    faults: list[Fault] = []
    refused: list[int] = []
    for index, line in enumerate(sent):
        if isinstance(line, str):
            if by_ai:
                refused.append(index + 1)
                continue
            plain = _plain([line])
            steps += plain.steps
            faults += [Fault(index, "text", fault.reason) for fault in plain.faults]
        elif isinstance(line, Mapping):
            read = _Line(index, line)
            if (step := read.read(by_ai=by_ai)) is not None:
                steps.append(step)
            faults += read.faults
        else:
            faults.append(Fault(index, "", "객체로 보내 주세요."))
    if refused:
        faults.insert(0, _refused_text(refused))
    return Checked(steps, faults)


# ── 재료 대조 ────────────────────────────────────────────────────────────────


def _used(step: object) -> list[str] | None:
    """그 순서에 넣는 것의 이름. 읽을 수 없으면 None."""
    if not isinstance(step, Mapping):
        return None
    lines = step.get("ingredients") or []
    if not isinstance(lines, list | tuple):
        return None
    names = [line.get("name") if isinstance(line, Mapping) else None for line in lines]
    if not all(isinstance(name, str) for name in names):
        return None
    return [name.strip()[:MAX_NAME] for name in names if isinstance(name, str) and name.strip()]


def _quoted(names: Sequence[str]) -> str:
    return ", ".join(f"「{name}」" for name in dict.fromkeys(names))


def mismatch(names: Sequence[str], steps: Sequence[object], *, steps_sent: bool) -> list[Fault]:
    """재료 `names` 와 순서의 「넣는 것」이 어긋난 곳.

    `steps` 를 보내지 않았으면 저장된 순서다. 그때는 글 순서가 하나라도 있거나 순서가 없으면
    견주지 않는다. 보낸 순서의 글은 거절되므로, 객체 순서에 있는 모르는 이름만 함께 말한다."""
    if not steps_sent and (not steps or any(isinstance(step, str) for step in steps)):
        return []
    known = dict.fromkeys(name.strip()[:MAX_NAME] for name in names if name.strip())
    faults = []
    used: set[str] = set()
    readable = True
    for index, step in enumerate(steps):
        held = _used(step)
        if held is None:
            readable = False
            continue
        used.update(held)
        if not (unknown := [name for name in held if name not in known]):
            continue
        if steps_sent:
            method = step.get("method") if isinstance(step, Mapping) else None
            reason = f"재료(ingredients)에 없는 이름입니다: {_quoted(unknown)}."
            name = method if isinstance(method, str) and method in METHODS else ""
            faults.append(Fault(index, "ingredients", reason, method=name))
        else:
            reason = f"{index + 1}번째 순서의 넣는 것이 보낸 재료에 없습니다: {_quoted(unknown)}."
            faults.append(Fault(None, "ingredients", reason))
    if readable and (unused := [name for name in known if name not in used]):
        reason = f"어느 순서의 넣는 것에도 없는 재료입니다: {_quoted(unused)}."
        faults.append(Fault(None, "ingredients", reason))
    if faults and not steps_sent:
        faults.append(Fault(None, "ingredients", "순서(steps)도 함께 고쳐 보내 주세요."))
    return faults


# ── 거절 문장 ────────────────────────────────────────────────────────────────


def _sentence(index: int, faults: Sequence[Fault]) -> str:
    """「3번째 순서(조리기): 불(heat), 시간(seconds)이 빠졌습니다.」"""
    method = next((fault.method for fault in faults if fault.method), "")
    head = f"{index + 1}번째 순서" + (f"({method})" if method else "")
    said = []
    if gone := [fault.field for fault in faults if fault.missing]:
        listed = ", ".join(f"{LABELS[key]}({key})" for key in gone)
        said.append(f"{listed}{_josa(LABELS[gone[-1]])} 빠졌습니다.")
    for fault in faults:
        if fault.missing:
            continue
        label = LABELS.get(fault.field)
        where = f"{label}({fault.field})" if label else fault.field
        said.append(f"{where}: {fault.reason}" if where else fault.reason)
    return f"{head}: {' '.join(said)}"


def reasons(faults: Sequence[Fault]) -> dict[str, str]:
    """거절의 칸(`steps`·`steps.<차례>`·`ingredients`)마다 한 문장."""
    by_field: dict[str, list[Fault]] = {}
    for fault in faults:
        key = fault.field if fault.index is None else f"steps.{fault.index}"
        by_field.setdefault(key, []).append(fault)
    return {
        key: " ".join(fault.reason for fault in held)
        if (index := held[0].index) is None
        else _sentence(index, held)
        for key, held in by_field.items()
    }
