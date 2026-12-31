"""식단 요리의 완료 확인 화면(명세 5절, 규칙 13–17).

줄일 양의 셈은 `stock.completion.confirmation`, 저장은 `stock.services.apply_changes` 다.
적는 동안의 「지금 → 바뀔 양」도 같은 셈을 서버에서 다시 받는다(`web/static/app/done.js`)."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, QueryDict
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.timezone import localdate
from django.views.decorators.http import require_http_methods
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, NotFound
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import current_principal

from stock import completion, meals, services, shortage
from stock.batches import MEAL, STOCK, Saved
from stock.cuts import Cut, LineUsed, Result, live
from stock.models import Amount, Meal
from stock.portion import number_text
from web.forms import key_after
from web.meals import _gone, _listed, _page, _render, _version
from web.notices import NOTICE, SAVE_FAILED, tell
from web.refusal import edit_screen
from web.words import with_eun, with_i, with_ro

ALREADY = "이미 완료한 요리입니다. 재고는 바꾸지 않았습니다."
CHANGED_ELSEWHERE = "다른 사람이 먼저 고쳤습니다. 다시 확인해 주세요."
NO_NUMBER = "0 이상 적어 주세요."
NO_DAY = "날짜를 골라 주세요."
DROPPED = "적는 방식이 바뀌어 고친 값을 지웠습니다"
UNCOUNTED = "몇 개인지 안 적혀 있음 · 남은 정도를 고르세요"
COUNTED = "개수로 적혀 있음 · 쓴 개수를 적으세요"
# 재고에 없을 때 이름도 적지 않는 「줄이지 않음」 재료.
SILENT = "물"


# ── 적어 둔 것과 고친 것 ─────────────────────────────────────────────────────


@dataclass(frozen=True)
class Typed:
    """폼의 재료 줄 하나. `edited` 는 처음 값과 다르게 고쳤는가."""

    name: str
    mode: str
    unit: str
    value: str
    off: bool
    edited: bool


def _typed(data: QueryDict) -> dict[int, Typed]:
    """줄 차례 → 폼이 보낸 것. 보낸 것만 보고 정한다 — 두 번 눌러도 같은 변경이 된다."""
    scripted = data.get("js") == "1"
    found: dict[int, Typed] = {}
    for key, mode in data.items():
        head, _, index = key.partition(".")
        if head != "mode" or not (index.isascii() and index.isdigit() and len(index) < 6):
            continue
        line = int(index)
        value = str(data.get(f"{'count' if mode == 'count' else 'left'}.{index}", ""))
        off = f"off.{index}" in data
        was, was_off = data.get(f"was.{index}", ""), data.get(f"wasoff.{index}") == "1"
        if scripted:
            edited = off != was_off or (not off and value != was)
        elif off and not was_off:
            edited = True
        else:
            # 스크립트가 없으면 「줄이지 않기」가 켜진 채로도 적은 값이 쓴 양이다.
            edited = value != was
            off = off and not edited
        name, unit = str(data.get(f"name.{index}", "")), str(data.get(f"unit.{index}", ""))
        found[line] = Typed(name, str(mode), unit, value, off, edited)
    return found


def _number(text: str) -> Decimal | None:
    try:
        number = Decimal(text.strip())
    except InvalidOperation:
        return None
    return number if number.is_finite() else None


def _uses(typed: Mapping[int, Typed]) -> tuple[list[LineUsed], dict[str, str]]:
    """고친 줄만. 읽지 못한 값은 그 칸의 까닭으로."""
    uses: list[LineUsed] = []
    wrong: dict[str, str] = {}
    for line, held in sorted(typed.items()):
        if not held.edited:
            continue
        if held.off or (held.mode == "count" and not held.value.strip()):
            uses.append(LineUsed(line))
        elif held.mode == "count":
            number = _number(held.value)
            if number is None:
                wrong[f"uses.{line}"] = NO_NUMBER
            else:
                uses.append(LineUsed(line, count=number, unit=held.unit))
        elif held.value:
            uses.append(LineUsed(line, left=held.value))
    return uses, wrong


# ── 재료 줄 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Row:
    line: int
    name: str
    # 낭독기가 한 번에 읽는 글.
    said: str
    before: str
    after: str
    same: bool
    short: str
    absent: bool
    say: str
    was: str
    dropped: str
    mode: str
    unit: str
    options: Sequence[tuple[str, str]]
    value: str
    off: bool
    default: str
    default_off: bool
    error: str
    # 「줄이지 않음」 재료라 뒤에 둔다.
    keep: bool
    # 그 재료를 그대로 두는 동안의 지금 재고. 아니면 빈 글.
    stays: str


def _text(cut: Cut, value: Decimal | str | None) -> str:
    if value is None:
        return str(Amount.NONE.label)
    if isinstance(value, Decimal):
        return f"{number_text(value)}{cut.unit}"
    return str(Amount(value).label)


def _default(cut: Cut, use: Mapping[str, Any]) -> tuple[str, bool]:
    """처음에 채울 값과 「줄이지 않기」. 적어 둔 대로 못 줄이는 줄은 꺼 둔다."""
    kind = use["type"]
    fits = (kind == "count" and cut.mode == "count" and cut.unit == use["unit"]) or (
        kind == "state" and cut.mode == "state"
    )
    if not fits:
        return ("0" if cut.mode == "count" else ""), True
    if kind == "count":
        return number_text(Decimal(use["count"])), False
    return str(use["left"]), False


def _say(cut: Cut, use: Mapping[str, Any], held: str) -> str:
    """적어 둔 대로 못 줄이는 까닭."""
    if use["type"] == "count" and not (cut.mode == "count" and cut.unit == use["unit"]):
        if cut.mode == "state" and any(word in held for word in ("넉넉함", "양 안 적음")):
            return UNCOUNTED
        return f"{held} 있음 · {number_text(Decimal(use['count']))}{use['unit']} 필요"
    if use["type"] == "state" and cut.mode == "count":
        return COUNTED
    return ""


def _fits(held: Typed, cut: Cut) -> bool:
    """고친 값이 지금도 같은 뜻인가."""
    if held.name != cut.name or held.mode != cut.mode or held.unit != cut.unit:
        return False
    return held.mode == "count" or held.off or not held.value or held.value in cut.options


@dataclass(frozen=True)
class Sheet:
    """완료 확인의 재고 부분."""

    rows: Sequence[Row]
    away: Sequence[str]
    seen: str
    cooked_on: date
    meal: Meal


def _holdings(principal: Principal) -> dict[str, str]:
    held: dict[str, list[shortage.Holding]] = {}
    for item in services.list_stock(principal):
        if live(item):
            holding = shortage.Holding(item.amount, item.count, item.unit)
            held.setdefault(item.name, []).append(holding)
    return {name: shortage.held_text(rows) for name, rows in held.items()}


def _sheet(
    principal: Principal,
    meal_id: int,
    typed: Mapping[int, Typed],
    befores: Mapping[str, str],
    errors: Mapping[str, str],
) -> Sheet:
    """지금 재고의 줄들. 고친 값은 지금도 뜻이 같은 줄에만 남긴다."""
    base = completion.confirmation(principal, meal_id)
    kept = {
        cut.line: typed[cut.line]
        for cut in base.cuts
        if cut.line is not None
        and cut.line in typed
        and typed[cut.line].edited
        and _fits(typed[cut.line], cut)
    }
    uses, _ = _uses(kept)
    shown = base.with_uses(uses) if uses else base
    held = _holdings(principal)
    rows: list[Row] = []
    away: list[str] = []
    for cut, after in zip(base.cuts, shown.cuts, strict=True):
        assert cut.line is not None
        line = cut.line
        use = base.meal.ingredients[line].get("use") or {"type": "none"}
        absent = cut.mode is None
        if absent and use["type"] == "none":
            if cut.name != SILENT:
                away.append(cut.name)
            continue
        default, default_off = ("", True) if absent else _default(cut, use)
        own = kept.get(line)
        value, off = (own.value, own.off) if own else (default, default_off)
        before = _text(cut, after.before)
        said_after = _text(cut, after.after)
        same = before == said_after
        short = "" if after.short is None else f"{number_text(after.short)}{cut.unit}"
        say = "" if absent else _say(cut, use, held.get(cut.name, ""))
        earlier = befores.get(f"before.{line}", "")
        was = earlier if earlier and earlier != before else ""
        dropped = ""
        if line in typed and typed[line].edited and typed[line].name == cut.name and not own:
            dropped = DROPPED
        stays = held[cut.name] if use["type"] == "none" and not absent and off else ""
        change = [f"지금 {before}", "줄이지 않음" if same else with_ro(said_after)]
        said = [
            cut.name,
            *([f"재고 {stays}", "그대로 둠"] if stays else change),
            f"{short} 모자람" if short else "",
            "재고에 없음" if absent else "",
            say,
            f"바뀜 · 전에는 {was}" if was else "",
            dropped,
        ]
        rows.append(
            Row(
                line=line,
                name=cut.name,
                said=", ".join(part for part in said if part),
                before=before,
                after=said_after,
                same=same,
                short=short,
                absent=absent,
                say=say,
                was=was,
                dropped=dropped,
                mode=cut.mode or "",
                unit=cut.unit if not absent else "",
                options=[(option, str(Amount(option).label)) for option in cut.options],
                value=value,
                off=off,
                default=default,
                default_off=default_off,
                error=errors.get(f"uses.{line}", ""),
                keep=use["type"] == "none",
                stays=stays,
            )
        )
    rows.sort(key=lambda row: row.keep)
    return Sheet(rows, away, base.seen, base.cooked_on, base.meal)


def _rest(meal: Meal, text: str) -> str:
    number = _number(text)
    if number is None or number <= 0:
        return ""
    return f"재고에 {meal.name} {number_text(number)}인분 · 냉장"


# ── 화면 ─────────────────────────────────────────────────────────────────────


@dataclass(frozen=True)
class Sent:
    """사람이 적어 둔 칸."""

    cooked_on: str
    leftover: str
    note: str
    request_key: str


def _drawer(
    request: HttpRequest,
    principal: Principal,
    sheet: Sheet,
    sent: Sent,
    errors: Mapping[str, str],
    failure: str = "",
    status: int = 200,
) -> HttpResponse:
    meal = sheet.meal
    listed = request.GET.get("from") == "list"
    under = reverse("meals") if listed else reverse("meal", args=[meal.pk])
    named = ("cooked_on", "leftover", "note")
    bad = next((name for name in named if name in errors), "")
    drawer = {
        "body": "web/_done.html",
        "over_menu": True,
        "title": f"{meal.name} 해 먹음",
        "focus_title": not (errors or failure),
        "action": request.get_full_path(),
        "close": f"{under}#done-{meal.pk}",
        "failure": failure,
        "rows": sheet.rows,
        "away": ", ".join(sheet.away),
        "seen": sheet.seen,
        "meal": meal,
        "sent": sent,
        "today": localdate(now()).isoformat(),
        "errors": errors,
        "bad": bad,
        "rest": _rest(meal, sent.leftover),
    }
    if listed:
        context = {**_listed(principal), "drawer": drawer}
        return _render(request, "web/meals.html", context, status)
    return _page(request, principal, meal, drawer, status)


def _amounts(principal: Principal, saved: Saved) -> list[str]:
    """바뀐 재고 이름마다 「두부 1모」. 개수는 그 단위의 합, 상태는 바뀐 줄의 것."""
    stock = services.list_stock(principal)
    said: dict[tuple[str, str], str] = {}
    for change in saved.changes:
        before, after = change.before, change.after
        if change.target != STOCK.key or before is None or after is None:
            continue
        if all(before[key] == after[key] for key in ("amount", "count", "unit")):
            continue
        name = str(after["name"])
        if after["count"] is None:
            said[name, ""] = f"{name} {Amount(str(after['amount'])).label}"
            continue
        unit = str(after["unit"])
        total = sum(
            (
                item.count
                for item in stock
                if item.name == name and item.unit == unit and item.count is not None
            ),
            Decimal(0),
        )
        said[name, unit] = f"{name} {number_text(total)}{unit}"
    return list(said.values())


def _result(principal: Principal, saved: Saved) -> str:
    """저장 뒤 알림의 말. 저장한 결과에서만 만든다 — 두 번 눌러도 같다."""
    name = next(
        str(change.after["name"])
        for change in saved.changes
        if change.target == MEAL.key and change.after is not None
    )
    words = [f"{name} 해 먹음"]
    if amounts := _amounts(principal, saved):
        words.append(f"남은 재고 {', '.join(amounts)}")
    for lack in saved.lacked:
        if lack.result == Result.SHORT:
            words.append(f"{lack.name} {lack.short}{lack.unit} 모자랐음")
        elif lack.result == Result.ABSENT:
            words.append(f"{with_i(lack.name)} 재고에 없었음")
        else:
            words.append(f"{with_eun(lack.name)} 줄이지 않음")
    for change in saved.changes:
        if change.target == STOCK.key and change.before is None and change.after is not None:
            servings = Decimal(str(change.after["count"]))
            words.append(f"{change.after['name']} {number_text(servings)}인분 냉장")
    return " · ".join(words)


def _already(request: HttpRequest) -> HttpResponse:
    tell(request, ALREADY, error=True)
    return redirect("meals")


def _again(
    request: HttpRequest,
    principal: Principal,
    meal_id: int,
    typed: Mapping[int, Typed],
    sent: Sent,
    errors: Mapping[str, str],
    failure: str,
    status: int,
) -> HttpResponse:
    sheet = _sheet(principal, meal_id, typed, request.POST, errors)
    return _drawer(request, principal, sheet, sent, errors, failure, status)


def _save(request: HttpRequest, principal: Principal, meal: Meal) -> HttpResponse:
    typed = _typed(request.POST)
    sent = Sent(
        request.POST.get("cooked_on", ""),
        request.POST.get("leftover", ""),
        request.POST.get("note", ""),
        request.POST.get("request_key", ""),
    )
    uses, errors = _uses(typed)
    cooked_on: date | None = None
    try:
        cooked_on = date.fromisoformat(sent.cooked_on)
    except ValueError:
        errors["cooked_on"] = NO_DAY
    leftover = _number(sent.leftover) if sent.leftover.strip() else None
    if sent.leftover.strip() and leftover is None:
        errors["leftover"] = NO_NUMBER
    if errors:
        return _again(request, principal, meal.pk, typed, sent, errors, "", 400)

    change = services.CompleteMeal(
        str(meal.pk),
        _version(request),
        uses=uses,
        cooked_on=cooked_on,
        leftover=leftover,
        note=sent.note,
        seen=request.POST.get("seen") or None,
    )
    failure, status = "", 409
    try:
        saved = services.apply_changes(principal, [change], request_key=sent.request_key)
    except services.ChangesConflict as error:
        fields = {problem.field: problem.reason for problem in error.problems}
        if "status" in fields:
            return _already(request)
        failure = CHANGED_ELSEWHERE if "version" in fields else next(iter(fields.values()))
    except services.ChangesRejected as error:
        if any(problem.field == "id" for problem in error.problems):
            return _gone(request)
        errors = {problem.field: problem.reason for problem in error.problems}
        status = 400
        # 칸이 없는 까닭은 위에 적는다.
        placed = {"cooked_on", "leftover", "note"} | {f"uses.{line}" for line in typed}
        failure = " ".join(reason for name, reason in errors.items() if name not in placed)
    except Conflict as error:
        failure = str(error)
        sent = replace(sent, request_key=key_after(error, sent.request_key))
    except DatabaseError:
        failure, status = SAVE_FAILED, 503
    else:
        tell(request, _result(principal, saved), undo=saved.batch, focus=NOTICE)
        return redirect("meals")
    return _again(request, principal, meal.pk, typed, sent, errors, failure, status)


def _preview(request: HttpRequest, principal: Principal, meal_id: int) -> HttpResponse:
    """적는 동안의 셈. 화면은 여기서 바뀐 글만 옮긴다."""
    sheet = _sheet(principal, meal_id, _typed(request.POST), request.POST, {})
    context = {
        "rows": sheet.rows,
        "rest": _rest(sheet.meal, request.POST.get("leftover", "")),
    }
    return render(request, "web/_done_preview.html", context)


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def done(request: HttpRequest, meal_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    principal = current_principal(request)
    try:
        return _done(request, principal, meal_id)
    except NotFound:
        # 처음부터 없는 요리도, 화면을 만드는 사이에 지워진 요리도 같은 답이다.
        return _gone(request)


def _done(request: HttpRequest, principal: Principal, meal_id: int) -> HttpResponse:
    meal = meals.get_meal(principal, meal_id)
    if request.method == "POST":
        if request.POST.get("preview"):
            return _preview(request, principal, meal.pk)
        # 완료한 요리도 보낸다 — 같은 요청 키면 처음 결과가 나온다.
        return _save(request, principal, meal)
    sheet = _sheet(principal, meal.pk, {}, {}, {})
    if sheet.meal.status != Meal.Status.LEFT:
        return _already(request)
    sent = Sent(sheet.cooked_on.isoformat(), "0", "", uuid4().hex)
    return _drawer(request, principal, sheet, sent, {})
