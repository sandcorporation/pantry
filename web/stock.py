"""재고 화면: 목록, 더하기·고치기·빼기 서랍, 겹친 고침.

쓰기는 모두 `stock.services.apply_changes` 를 부른다. 서랍은 목록 위에 뜨는 `<dialog>` 이고 주소가
따로 있어 스크립트 없이도 된다."""

from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Decimal
from typing import Any
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.timezone import localdate
from django.views.decorators.http import require_http_methods
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.perm.check import current_principal

from stock import services
from stock.batches import Saved
from stock.models import Amount, StockItem, amount_text
from web.forms import StockForm, renew_key
from web.notices import SAVE_FAILED, tell
from web.refusal import edit_screen
from web.words import with_eul

SHELVES = [
    (StockItem.Place.FRIDGE, "냉장"),
    (StockItem.Place.FREEZER, "냉동"),
    (StockItem.Place.ROOM, "실온"),
    (StockItem.Place.UNSET, "보관할 곳 안 정함"),
]
# 「먼저 먹을 것」에 드는 기한: 지났거나 오늘부터 이 날수 뒤까지.
FIRST_DAYS = 7
SOON = ["오늘까지", "내일까지", "2일 남음", "3일 남음"]
AMOUNTS = [
    (Amount.COUNT, "개수"),
    (Amount.PLENTY, "넉넉함"),
    (Amount.LITTLE, "조금"),
    (Amount.NONE, "없음"),
    (Amount.UNKNOWN, "안 적음"),
]
PLACES = [("냉장", "냉장"), ("냉동", "냉동"), ("실온", "실온"), ("", "안 정함")]
DUES = [("print", "포장에 적힌 날짜"), ("est", "예상한 날짜"), ("", "안 정함")]
ADD_BUTTON = "add-stock"


def short_date(day: date, today: date) -> str:
    text = f"{day.month}/{day.day}"
    return f"{day.year}/{text}" if abs((day - today).days) > 300 else text


@dataclass(frozen=True)
class Row:
    item: StockItem
    due: str
    flag: str
    tone: str

    @property
    def anchor(self) -> str:
        return f"st-{self.item.pk}"

    @property
    def place(self) -> str:
        return dict(SHELVES)[StockItem.Place(self.item.place)]

    @classmethod
    def of(cls, item: StockItem, today: date) -> Row:
        due, flag, tone = "", "", ""
        if item.expires_on is not None:
            days = (item.expires_on - today).days
            due = short_date(item.expires_on, today)
            if item.amount != Amount.NONE:
                if days < 0:
                    flag, tone = f"{-days}일 지남", "danger"
                elif days < len(SOON):
                    flag, tone = SOON[days], "warning"
        return cls(item, due, flag, tone)


def _eat_first(item: StockItem, today: date) -> bool:
    if item.expires_on is None or item.amount == Amount.NONE:
        return False
    return (item.expires_on - today).days <= FIRST_DAYS


def _shelf(title: str, rows: list[Row], *, show_place: bool = False) -> dict[str, Any]:
    return {
        "title": title,
        "rows": rows,
        "show_place": show_place,
        "past": sum(row.tone == "danger" for row in rows),
        "soon": sum(row.tone == "warning" for row in rows),
    }


def _shelves(rows: list[Row], today: date) -> list[dict[str, Any]]:
    """위에서부터 「먼저 먹을 것」, 장소별. 한 줄은 한 구역에만, 빈 구역은 뺀다.

    구역 안의 차례는 `list_stock` 그대로(기한 이른 순)다."""
    first = [row for row in rows if _eat_first(row.item, today)]
    rest = [row for row in rows if not _eat_first(row.item, today)]
    shelves = [_shelf("먼저 먹을 것", first, show_place=True)]
    for place, title in SHELVES:
        shelves.append(_shelf(title, [row for row in rest if row.item.place == place]))
    return [shelf for shelf in shelves if shelf["rows"]]


def page(
    request: HttpRequest,
    home: Tenant,
    drawer: Mapping[str, object] | None = None,
    *,
    status: int = 200,
) -> HttpResponse:
    today = localdate(now())
    rows = [Row.of(item, today) for item in services.list_stock(current_principal(request))]
    context = {
        "current": "stock",
        "home": home,
        "shelves": _shelves(rows, today),
        "total": len(rows),
        "drawer": drawer,
    }
    return render(request, "web/stock.html", context, status=status)


def _drawer(
    form: StockForm, *, item: StockItem | None = None, failure: str = ""
) -> dict[str, object]:
    arrived = ""
    if item is not None and item.arrived_amount != Amount.UNKNOWN:
        before = amount_text(item.arrived_amount, item.arrived_count, item.arrived_unit)
        if before != item.amount_text:
            arrived = before
    used_unit = item.unit if item is not None and item.amount == Amount.COUNT else ""
    return {
        "body": "web/_stock_form.html",
        # 새 줄은 이름, 틀린 칸이 있으면 그 칸에 초점을 준다.
        "focus_title": item is not None and not form.first_error,
        "title": "식재료 더하기" if item is None else "식재료 고치기",
        "close": f"/#{ADD_BUTTON if item is None else f'st-{item.pk}'}",
        "form": form,
        "item": item,
        "arrived": arrived,
        "used_unit": used_unit,
        "failure": failure or " ".join(str(reason) for reason in form.non_field_errors()),
        "amounts": AMOUNTS,
        "places": PLACES,
        "dues": DUES,
    }


def _expiry(data: Mapping[str, Any]) -> tuple[date | None, bool]:
    return (data["date"] if data["due"] else None, data["due"] == "est")


def _reject(form: StockForm, error: InvalidArgs | Conflict) -> None:
    """서비스가 거절한 까닭을 그 칸에 붙인다."""
    renew_key(form, error)
    if not error.fields:
        form.add_error(None, str(error))
        return
    names = {"amount": "amt", "expires": "date"}
    for field, reasons in error.fields.items():
        name = field.rsplit(".", 1)[-1]
        name = names.get(name, name)
        form.add_error(name if name in form.fields else None, reasons[0])


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def add(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    home = current_tenant()
    if request.method == "GET":
        initial = {
            "amt": Amount.COUNT,
            "count": 1,
            "unit": "개",
            "place": "냉장",
            "due": "",
            "date": localdate(now()) + timedelta(days=7),
            "request_key": uuid4().hex,
        }
        return page(request, home, _drawer(StockForm(initial=initial)))
    form = StockForm(request.POST)
    status = 400
    if form.is_valid():
        data = form.cleaned_data
        expires_on, estimated = _expiry(data)
        change = services.AddStock(
            name=data["name"],
            place=data["place"],
            amount=data["amt"],
            count=data["count"],
            unit=data["unit"],
            expires_on=expires_on,
            expires_estimated=estimated,
        )
        try:
            saved = services.apply_changes(
                current_principal(request), [change], request_key=data["request_key"]
            )
        except (InvalidArgs, Conflict) as error:
            _reject(form, error)
        except DatabaseError:
            form.add_error(None, SAVE_FAILED)
            status = 503
        else:
            added = next(row for row in saved.changes if row.before is None)
            assert added.after is not None
            tell(
                request,
                f"{with_eul(added.after['name'])} 더했습니다.",
                undo=saved.batch,
                focus=f"st-{added.id}",
            )
            return redirect("home")
    return page(request, home, _drawer(form), status=status)


def _done(request: HttpRequest, saved: Saved, item_id: int) -> HttpResponse:
    """저장한 결과를 말한다. 문장은 저장된 전·후로 만든다."""
    focus = f"st-{item_id}"
    if saved.batch is None:
        tell(request, "바뀐 것이 없습니다.", focus=focus)
        return redirect("home")
    change = next(row for row in saved.changes if row.id == str(item_id))
    before, after = change.before, change.after
    assert before is not None
    if after is None:
        text = f"{with_eul(before['name'])} 목록에서 지웠습니다."
        focus = ADD_BUTTON
    else:
        name = with_eul(after["name"])
        if after["count"] is not None and Decimal(after["count"]) == 0:
            text = f"{name} 다 썼습니다. 목록에서 빠졌습니다."
            focus = ADD_BUTTON
        elif after["amount"] == Amount.NONE and before["amount"] != Amount.NONE:
            text = f"{name} 다 썼습니다. 「없음」으로 남습니다."
        else:
            text = f"{name} 고쳤습니다."
    tell(request, text, undo=saved.batch, focus=focus)
    return redirect("home")


def _change(
    item_id: int, intent: str, data: Mapping[str, Any], used_unit: str
) -> services.StockChange:
    version = data["version"] or 0
    if intent == "remove":
        return services.RemoveStock(str(item_id), version)
    if intent == "used":
        # 개수로 적힌 줄은 0개, 상태로 적힌 줄은 「없음」.
        if used_unit:
            return services.UpdateStock(
                str(item_id), version, amount=Amount.COUNT, count=Decimal(0), unit=used_unit
            )
        return services.UpdateStock(str(item_id), version, amount=Amount.NONE)
    expires_on, estimated = _expiry(data)
    return services.UpdateStock(
        str(item_id),
        version,
        name=data["name"],
        place=data["place"],
        amount=data["amt"],
        count=data["count"],
        unit=data["unit"],
        expires_on=expires_on,
        expires_estimated=estimated,
        clear_expires=expires_on is None,
    )


def _amount_shown(kind: str, count: object, unit: str) -> str:
    if count is not None and Decimal(str(count)) == 0:
        return "다 씀"
    return amount_text(kind, None if count is None else Decimal(str(count)), unit)


def _due_shown(day: object, estimated: bool) -> str:
    if not day:
        return "안 정함"
    shown = short_date(date.fromisoformat(str(day)), localdate(now()))
    return f"{shown} {'예상' if estimated else '적힌 날짜'}"


def _differences(
    row: Mapping[str, Any], intent: str, data: Mapping[str, Any]
) -> list[tuple[str, str, str]]:
    """(칸, 지금 값, 내 값) 가운데 다른 것."""
    held = row["amount"]
    amount = _amount_shown(held["kind"], held["count"], held["unit"])
    if intent != "save":
        return [("양", amount, "목록에서 지우기" if intent == "remove" else "다 씀")]
    expires = row["expires"] or {}
    expires_on, estimated = _expiry(data)
    count = data["count"] if data["amt"] == Amount.COUNT else None
    mine_amount = data["amt"] if data["amt"] in Amount.values else Amount.UNKNOWN
    pairs = [
        ("이름", row["name"], data["name"]),
        ("양", amount, _amount_shown(mine_amount, count, data["unit"] or "개")),
        ("보관할 곳", row["place"], data["place"] or services.UNSET_PLACE),
        (
            "기한",
            _due_shown(expires.get("date"), expires.get("estimated", False)),
            _due_shown(expires_on, estimated),
        ),
    ]
    return [pair for pair in pairs if pair[1] != pair[2]]


def _clash(
    request: HttpRequest,
    item_id: int,
    intent: str,
    data: Mapping[str, Any],
    error: services.ChangesConflict,
) -> HttpResponse:
    row: dict[str, Any] = error.problems[0].rows[0]
    differences = _differences(row, intent, data)
    if not differences:
        tell(request, "바뀐 것이 없습니다.", focus=f"st-{item_id}")
        return redirect("home")
    held = row["amount"]
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다.
    carried = {
        name: request.POST.get(name, "")
        for name in ("name", "amt", "count", "unit", "place", "due", "date")
    }
    carried |= {
        "intent": intent,
        "version": str(row["version"]),
        "used_unit": held["unit"] if held["kind"] == Amount.COUNT else "",
        "request_key": uuid4().hex,
    }
    drawer = {
        "body": "web/_stock_clash.html",
        "focus_title": True,
        "title": "다른 사람이 먼저 고쳤습니다",
        "close": f"/#st-{item_id}",
        "item_name": row["name"],
        "differences": differences,
        "carried": list(carried.items()),
    }
    return page(request, current_tenant(), drawer, status=409)


def _gone(request: HttpRequest) -> HttpResponse:
    tell(request, "그 식재료가 없습니다.", error=True)
    return page(request, current_tenant(), status=404)


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def edit(request: HttpRequest, item_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    home = current_tenant()
    principal = current_principal(request)
    if request.method == "GET":
        try:
            item = services.get_stock(principal, item_id)
        except NotFound:
            return _gone(request)
        if item.count == 0:
            return _gone(request)
        initial = {
            "name": item.name,
            "amt": item.amount,
            "count": "1" if item.count is None else f"{item.count.normalize():f}",
            "unit": item.unit or "개",
            "place": item.place,
            "due": "" if item.expires_on is None else "est" if item.expires_estimated else "print",
            "date": item.expires_on or localdate(now()) + timedelta(days=7),
            "version": item.version,
            "request_key": uuid4().hex,
        }
        return page(request, home, _drawer(StockForm(initial=initial), item=item))

    if request.POST.get("keep") == "theirs":
        tell(request, "가족이 고친 값을 그대로 뒀습니다.", focus=f"st-{item_id}")
        return redirect("home")
    intent = request.POST.get("intent", "save")
    if intent not in ("save", "used", "remove"):
        intent = "save"
    form = StockForm(request.POST)
    status = 400
    # 빼기와 다 씀은 칸의 값을 쓰지 않는다.
    if form.is_valid() or (intent != "save" and "version" not in form.errors):
        data = form.cleaned_data
        change = _change(item_id, intent, data, request.POST.get("used_unit", ""))
        try:
            saved = services.apply_changes(
                principal, [change], request_key=data.get("request_key", "")
            )
        except services.ChangesConflict as error:
            fields = {problem.field for problem in error.problems}
            if "version" in fields:
                return _clash(request, item_id, intent, data, error)
            _reject(form, error)
            status = 409
        except services.ChangesRejected as error:
            if any(problem.field == "id" for problem in error.problems):
                return _gone(request)
            _reject(form, error)
        except Conflict as error:
            _reject(form, error)
            status = 409
        except DatabaseError:
            form.add_error(None, SAVE_FAILED)
            status = 503
        else:
            return _done(request, saved, item_id)
    try:
        item = services.get_stock(principal, item_id)
    except NotFound:
        return _gone(request)
    return page(request, home, _drawer(form, item=item), status=status)
