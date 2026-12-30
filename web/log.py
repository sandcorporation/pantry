"""기록 화면: 「해 먹은 것」과 「바뀐 것」. 읽기는 `stock.records`·`stock.history`."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from itertools import groupby
from typing import Any

from django.contrib.auth.decorators import login_required
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.timezone import localdate, localtime
from django.views.decorators.http import require_GET
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.perm.check import current_principal

from stock import access, completion, history, records
from stock.batches import COOK, HOME, MEAL, RECIPE, SHOPPING, STOCK, RowChange
from stock.history import Entry
from stock.kcal import PerServing
from stock.models import Amount, Meal, amount_text
from stock.services import UNSET_PLACE

PAGE = 50
# 묶음에서 바로 보이는 줄 수.
SHOWN = 5
WEEKDAYS = "월화수목금토일"
HOME_LABELS = [
    ("name", "이름"),
    ("people", "인원"),
    ("cannot_eat", "모두 · 못 먹는 것"),
    ("dislikes", "모두 · 싫어하는 것"),
    ("tools", "조리 도구"),
]
DINER_LABELS = [
    ("cannot_eat", "못 먹는 것"),
    ("can_eat", "먹어도 되는 것"),
    ("dislikes", "싫어하는 것"),
]

type Row = dict[str, Any]
# (이전, 이후). 이전이 None 이면 이후만 적는다.
type Part = tuple[str | None, str]


def day_name(day: date) -> str:
    today = localdate(now())
    if day == today:
        return "오늘"
    if (today - day).days == 1:
        return "어제"
    text = f"{day.month}월 {day.day}일"
    return text if day.year == today.year else f"{day.year}년 {text}"


def _when(meal: Row) -> str:
    """요리의 「언제」: 「1월 3일 (일) 저녁」. 날짜가 없으면 「언제든」."""
    if meal["planned_on"] is None:
        return "언제든"
    day = date.fromisoformat(meal["planned_on"])
    text = f"{day.month}월 {day.day}일 ({WEEKDAYS[day.weekday()]})"
    if day.year != localdate(now()).year:
        text = f"{day.year}년 {text}"
    return text if meal["slot"] == Meal.Slot.UNSET.label else f"{text} {meal['slot']}"


# ── 품목의 전후 ──────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Line:
    label: str
    prefix: str
    parts: tuple[Part, ...]


def _amount(held: Row) -> str:
    count = None if held["count"] is None else Decimal(str(held["count"]))
    if count is not None and count == 0:
        return "다 씀"
    return amount_text(held["kind"], count, held["unit"])


def _place(place: str) -> str:
    return "보관할 곳 안 정함" if place == UNSET_PLACE else place


def _date(text: str) -> str:
    day = date.fromisoformat(text)
    shown = f"{day.month}/{day.day}"
    return shown if abs((day - localdate(now())).days) <= 300 else f"{day.year}/{shown}"


def _due(expires: Row | None) -> str:
    if not expires:
        return "기한 안 정함"
    return f"{'예상 ' if expires['estimated'] else ''}{_date(expires['date'])}"


def _keep(days: int | None) -> str:
    return "보관 일수 없음" if days is None else f"보관 {days}일"


def _added(target: str, after: Row, undo: bool) -> list[str]:
    word = "다시 넣음" if undo else "더함"
    if target == STOCK.key:
        words = [word, _amount(after["amount"]), _place(after["place"]), _due(after["expires"])]
    else:
        known = after["amount"]["kind"] != Amount.UNKNOWN
        words = [word, _amount(after["amount"]) if known else ""]
        words.append("" if after["food"] else "식재료 아님")
    return [word for word in words if word]


def _kcal(recipe: Row) -> str:
    said = PerServing(recipe["kcal_per_serving"], recipe["kcal_incomplete"]).said
    return f"1인분 {said}" if said else "칼로리 없음"


def _line_kcal(kcal: int | None) -> str:
    return "칼로리 없음" if kcal is None else f"{kcal}kcal"


def _kcal_parts(before: list[Row], after: list[Row]) -> list[Part]:
    """이름이 같은 재료의 칼로리 전후. 같은 이름이 여럿이면 그대로인 줄을 빼고 차례로 짝짓는다."""
    old, new = list(before), []
    for line in after:
        if line in old:
            old.remove(line)
        else:
            new.append(line)
    parts: list[Part] = []
    for line in new:
        name = line["name"]
        was = next((held for held in old if held["name"] == name), None)
        if was is None:
            continue
        old.remove(was)
        if was["kcal"] != line["kcal"]:
            parts.append((f"{name} {_line_kcal(was['kcal'])}", _line_kcal(line["kcal"])))
    return parts


def _edited(target: str, before: Row, after: Row) -> list[Part]:
    pairs: list[tuple[str, str]] = []
    parts: list[Part] = []
    if target == RECIPE.key:
        pairs.append((before["name"], after["name"]))
        pairs.append((f"{before['servings']}인분", f"{after['servings']}인분"))
        pairs.append((_kcal(before), _kcal(after)))
        if before["ingredients"] != after["ingredients"]:
            parts.append((None, "재료 고침"))
            parts += _kcal_parts(before["ingredients"], after["ingredients"])
        if before["steps"] != after["steps"]:
            parts.append((None, "순서 고침"))
    elif target == MEAL.key:
        if before["status"] != after["status"]:
            done = after["status"] == Meal.Status.DONE
            parts.append((None, "식단 완료" if done else "식단으로 돌아옴"))
        pairs.append((before["name"], after["name"]))
        pairs.append((_when(before), _when(after)))
        pairs.append((f"{before['servings']}인분", f"{after['servings']}인분"))
        if before["ingredients"] != after["ingredients"]:
            parts.append((None, "재료 고침"))
        if before["steps"] != after["steps"]:
            parts.append((None, "순서 고침"))
    elif target == COOK.key:
        pairs.append((before["menu"], after["menu"]))
        pairs.append((before["note"] or "평 없음", after["note"] or "평 없음"))
        pairs.append((_date(before["cooked_on"]), _date(after["cooked_on"])))
    else:
        pairs.append((before["name"], after["name"]))
        pairs.append((_amount(before["amount"]), _amount(after["amount"])))
        pairs.append((_place(before["place"]), _place(after["place"])))
        if target == STOCK.key:
            pairs.append((_due(before["expires"]), _due(after["expires"])))
            arrived = (_amount(before["arrived"]), _amount(after["arrived"]))
            if arrived[0] != arrived[1]:
                parts.append((f"처음 {arrived[0]}", arrived[1]))
            if before["bought_on"] != after["bought_on"]:
                parts.append((f"산 날 {_date(before['bought_on'])}", _date(after["bought_on"])))
        else:
            pairs.append((_keep(before["keep_days"]), _keep(after["keep_days"])))
            if before["food"] != after["food"]:
                parts.append((None, "식재료로 바꿈" if after["food"] else "식재료 아님"))
    said = [pair for pair in pairs if pair[0] != pair[1]] + parts
    # 이제 안 쓰는 칸만 고친 옛 레시피 묶음에는 보일 전후가 없다.
    return said or ([(None, "고침")] if target in (RECIPE.key, MEAL.key) else said)


def _joined(values: list[str]) -> str:
    return ", ".join(values) or "없음"


def _diner_lines(before: list[Row], after: list[Row]) -> list[Line]:
    """별명이 같으면 같은 사람으로 본다."""
    old = {diner["nickname"]: diner for diner in before}
    new = {diner["nickname"]: diner for diner in after}
    lines: list[Line] = []
    # 같은 자리에서 별명만 바뀐 사람.
    for left, right in zip(before, after, strict=False):
        first, then = left["nickname"], right["nickname"]
        same = all(left[key] == right[key] for key, _ in DINER_LABELS)
        if same and first != then and first not in new and then not in old:
            lines.append(Line("사람 · 별명", "", ((first, then),)))
            del old[first], new[then]
    for name in {**new, **old}:
        was, is_ = old.get(name), new.get(name)
        if was is not None and is_ is not None:
            lines += [
                Line(f"{name} · {label}", "", ((_joined(was[key]), _joined(is_[key])),))
                for key, label in DINER_LABELS
                if was[key] != is_[key]
            ]
            continue
        held = is_ or was
        assert held is not None
        words = ["더함" if was is None else "뺌"]
        words += [f"{label} {_joined(held[key])}" for key, label in DINER_LABELS]
        lines.append(Line(f"사람 · {name}", "", tuple((None, word) for word in words)))
    return lines or [Line("사람별", "", ((None, "순서 바꿈"),))]


def _home_lines(before: Row, after: Row) -> list[Line]:
    def shown(key: str, value: Any) -> str:
        if isinstance(value, list):
            return _joined(value)
        return f"{value}명" if key == "people" else str(value)

    # 사람 목록이 생기기 전의 묶음에는 `diners` 가 없다.
    lines = [
        Line(label, "", ((shown(key, before[key]), shown(key, after[key])),))
        for key, label in HOME_LABELS
        if before[key] != after[key]
    ]
    if before.get("diners") != after.get("diners"):
        lines += _diner_lines(before.get("diners", []), after.get("diners", []))
    return lines


def _lines(change: RowChange, undo: bool, replaced: set[str]) -> list[Line]:
    target, before, after = change.target, change.before, change.after
    row = after or before
    assert row is not None
    if target == HOME.key:
        assert before is not None and after is not None
        return _home_lines(before, after)
    label = row.get("name") or row.get("menu") or ""
    prefix = {SHOPPING.key: "장보기 ", RECIPE.key: "레시피 "}.get(target, "")
    words: Sequence[Part]
    if after is None:
        assert before is not None
        if target == STOCK.key and label in replaced and before["amount"]["kind"] == Amount.NONE:
            prefix, words = "", [(None, "「없음」 줄을 새 줄이 대신함")]
        else:
            words = [(None, "뺌" if target in (STOCK.key, SHOPPING.key) else "지움")]
    elif before is None:
        if target == COOK.key:
            words = [(None, "해 먹음")]
        elif target == RECIPE.key:
            words = [(None, "다시 넣음" if undo else "저장")]
        elif target == MEAL.key:
            words = [(None, f"{'다시 넣음' if undo else '식단 넣음'} · {_when(after)}")]
        else:
            words = [(None, " · ".join(_added(target, after, undo)))]
    else:
        words = _edited(target, before, after)
    return [Line(label, prefix, tuple(words))]


def _moved_to_anytime(change: RowChange) -> bool:
    """날짜를 비우기만 했다."""
    before, after = change.before, change.after
    if before is None or after is None:
        return False
    if before["planned_on"] is None or after["planned_on"] is not None:
        return False
    moved = {"planned_on", "slot", "version"}
    return all(before[key] == after[key] for key in before.keys() - moved)


def _status_changed(change: RowChange) -> bool:
    before, after = change.before, change.after
    return before is not None and after is not None and before["status"] != after["status"]


def _meals_title(changes: Sequence[RowChange]) -> str:
    """식단 요리만 바꾼 묶음."""
    first = changes[0]
    row = first.after or first.before
    assert row is not None
    verbs = {"넣음" if c.before is None else "지움" if c.after is None else "고침" for c in changes}
    if len(changes) > 1:
        if verbs == {"넣음"}:
            return f"식단에 요리 {len(changes)}개 넣음"
        said = verbs.pop() if len(verbs) == 1 else "고침"
        return f"{row['name']} 외 {len(changes) - 1}개 {said}"
    if first.before is None:
        return f"{row['name']} 식단에 넣음"
    if first.after is None:
        return f"{row['name']} 식단에서 지움"
    return f"{row['name']} {'언제든으로 옮김' if _moved_to_anytime(first) else '식단 고침'}"


def _title(changes: Sequence[RowChange]) -> str:
    """묶음에 이름을 붙인다. 저장된 전·후로만 만든다."""

    def named(change: RowChange) -> str:
        row = change.after or change.before
        assert row is not None
        return str(row.get("name") or row.get("menu") or "")

    def verb(change: RowChange, added: str, edited: str, removed: str) -> str:
        return added if change.before is None else removed if change.after is None else edited

    if not changes:  # 모르는 대상만 든 묶음
        return "볼 수 없는 변경"
    if any(change.target == HOME.key for change in changes):
        return "집 정보 고침"
    cooks = [change for change in changes if change.target == COOK.key]
    if cooks:
        return f"{named(cooks[0])} {verb(cooks[0], '해 먹음', '기록 고침', '기록 지움')}"
    if all(change.target == MEAL.key for change in changes):
        return _meals_title(changes)
    stocked = [c for c in changes if c.target == STOCK.key and c.before is None]
    bought = any(c.target == SHOPPING.key and c.after is None for c in changes)
    if stocked and (len(stocked) > 1 or bought):
        return f"장 본 것 {len(stocked)}가지"
    # 새 줄이 대신한 「없음」 줄은 이름에 넣지 않는다.
    main = stocked or list(changes)
    first = main[0]
    if len(main) > 1:
        # 모두 더했거나 모두 뺐을 때만 그렇게 부른다.
        verbs = {verb(change, "더함", "고침", "뺌") for change in main}
        return f"{named(first)} 외 {len(main) - 1}개 {verbs.pop() if len(verbs) == 1 else '고침'}"
    if first.target == RECIPE.key:
        return f"{named(first)} 레시피 {verb(first, '저장', '고침', '지움')}"
    prefix = "장보기 " if first.target == SHOPPING.key else ""
    return f"{prefix}{named(first)} {verb(first, '더함', '고침', '뺌')}"


@dataclass(frozen=True)
class Item:
    """화면의 묶음 하나."""

    entry: Entry
    time: str
    title: str
    lines: tuple[Line, ...]
    first: Item | None

    @property
    def shown(self) -> tuple[Line, ...]:
        return self.lines[:SHOWN]

    @property
    def hidden(self) -> tuple[Line, ...]:
        return self.lines[SHOWN:]

    @property
    def blocked(self) -> str:
        """되돌릴 수 없는 까닭. 권한 때문인 것은 묶음마다 되풀이하지 않는다."""
        return "" if self.entry.reason == access.NO_UNDO else self.entry.reason

    @property
    def who(self) -> str:
        return "나" if self.entry.mine else self.entry.who

    @property
    def via(self) -> str:
        return "웹" if self.entry.via == "web" else "AI"

    @property
    def day(self) -> str:
        return day_name(localdate(self.entry.at))

    @property
    def others(self) -> int:
        return len(self.entry.first) - 1


def _item(entry: Entry, later: dict[int, Item]) -> Item:
    undo = entry.undoes is not None
    changes = entry.changes
    # 되돌리기의 이름은 되돌린 일을 말한다.
    named = [RowChange(c.target, c.id, c.after, c.before) for c in changes] if undo else changes
    title = _title(named)
    replaced = {
        str(c.after["name"])
        for c in changes
        if c.target == STOCK.key and c.before is None and c.after is not None
    }
    lines = [line for change in changes for line in _lines(change, undo, replaced)]
    if any(c.target == MEAL.key and _status_changed(c) for c in changes):
        # 양이 그대로인 재고는 「쓴 적 있음」만 바뀌어 보일 전후가 없다.
        lines = [line for line in lines if line.parts]
    return Item(
        entry=entry,
        time=localtime(entry.at).strftime("%H:%M"),
        title=f"되돌림: {title}" if undo else title,
        lines=tuple(lines),
        first=later.get(entry.first[0]) if entry.first else None,
    )


def _page(request: HttpRequest, template: str, context: dict[str, object]) -> HttpResponse:
    return render(request, template, {"current": "log", "home": current_tenant(), **context})


@require_GET
@login_required
def cooked(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    cooked_rows = records.list_cooked(principal)
    # 식단에서 온 기록만 「만든 법」이 있다.
    planned = completion.meals_of_cooks(principal, [row.pk for row in cooked_rows])
    rows = [(row, day_name(row.cooked_on), row.pk in planned) for row in cooked_rows]
    return _page(request, "web/log_cooked.html", {"tab": "cooked", "rows": rows})


@require_GET
@login_required
def changes(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    wanted = request.GET.get("n", "")
    limit = int(wanted) if wanted.isdecimal() and len(wanted) < 4 else PAGE
    entries = history.list_changes(current_principal(request), limit=limit)
    items: dict[int, Item] = {}
    # 최근 것부터라 먼저 되돌릴 묶음은 늘 앞에 만들어져 있다.
    for entry in entries:
        items[entry.id] = _item(entry, items)
    days = [(day, list(group)) for day, group in groupby(items.values(), key=lambda i: i.day)]
    more = len(entries) == limit and limit < history.MAX_BATCHES
    context = {"tab": "changes", "days": days, "more": limit + PAGE if more else 0}
    return _page(request, "web/log_changes.html", context)
