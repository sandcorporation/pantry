"""장보기 화면: 목록과 체크, 빠른 더하기, 고치기·빼기 서랍, 「장보기 끝」.

목록을 바꾸는 일은 `stock.services` 를 부른다. 「장보기 끝」의 결과는 닫거나 되돌릴 때까지
세션에 둔다."""

from collections.abc import Mapping
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from uuid import uuid4

from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.timezone import localdate
from django.views.decorators.http import require_http_methods, require_POST
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.perm.check import current_principal

from stock import meal_shopping, services, shortage
from stock.access import REFUSED, can_edit
from stock.models import Amount, ShoppingItem, StockItem, amount_text
from web.forms import BoughtForm, ShoppingForm, renew_key
from web.meal_rows import meal_rows, refusal_text
from web.notices import SAVE_FAILED, tell
from web.refusal import edit_screen
from web.stock import PLACES, SHELVES, short_date
from web.words import with_eul, with_eun

AMOUNTS = [
    (Amount.UNKNOWN, "안 적음"),
    (Amount.COUNT, "개수"),
    (Amount.PLENTY, "넉넉함"),
    (Amount.LITTLE, "조금"),
]
NOT_FOOD = "식재료 아님"
QUICK_INPUT = "quick-name"
DONE = "shopping_done"


def _quantity(item: ShoppingItem) -> str:
    return "" if item.amount == Amount.UNKNOWN else amount_text(item.amount, item.count, item.unit)


def _groups(items: list[ShoppingItem]) -> list[dict[str, Any]]:
    """식재료는 넣을 곳별, 아닌 것은 맨 뒤. 안에서는 적은 차례."""
    groups = [
        (title, [i for i in items if i.food and i.place == place]) for place, title in SHELVES
    ]
    groups.append((NOT_FOOD, [i for i in items if not i.food]))
    return [
        {
            "title": title,
            "rows": [{"item": i, "quantity": _quantity(i), "anchor": f"sh-{i.pk}"} for i in held],
        }
        for title, held in groups
        if held
    ]


def _stocked_line(row: Mapping[str, Any]) -> dict[str, str]:
    held, expires = row["amount"], row["expires"]
    count = None if held["count"] is None else Decimal(str(held["count"]))
    due = "기한 안 정함"
    if expires:
        shown = short_date(date.fromisoformat(expires["date"]), localdate(now()))
        due = f"예상 {shown}" if expires["estimated"] else shown
    place = row["place"]
    return {
        "name": row["name"],
        "quantity": amount_text(held["kind"], count, held["unit"]),
        "where": "보관할 곳 안 정함" if place == services.UNSET_PLACE else place,
        "due": due,
    }


def _done_panel(request: HttpRequest) -> dict[str, Any] | None:
    done = request.session.get(DONE)
    if done is None:
        return None
    if not services.stands(current_principal(request), done["batch"]):
        del request.session[DONE]
        return None
    stocked = [_stocked_line(row) for row in done["stocked"]]
    say = ""
    # 끝낸 바로 뒤 한 번만 읽어 주고 초점을 준다.
    fresh = done.pop("fresh", False)
    if fresh:
        request.session.modified = True
        names = ", ".join(line["name"] for line in stocked)
        say = f"재고에 {len(stocked)}가지를 넣었습니다: {names}" if names else "목록에서 뺐습니다."
    return {
        "batch": done["batch"],
        "undo": services.may_undo(current_principal(request), done["batch"]),
        "stocked": stocked,
        "dropped": ", ".join(row["name"] for row in done["dropped"]),
        "fresh": fresh,
        "say": say,
    }


def _summary(items: list[ShoppingItem], lines: tuple[shortage.Line, ...]) -> dict[str, object]:
    """담은 수. 식단 줄은 늘 식재료다."""
    checked = [item for item in items if item.checked]
    bought = sum(line.checked for line in lines)
    count = len(checked) + bought
    note = ""
    if count:
        food = bought or any(item.food for item in checked)
        note = " · 식재료는 재고로" if food else " · 목록에서만 빠짐"
    return {"count": count, "note": note}


def _meal_lines(request: HttpRequest) -> tuple[shortage.Line, ...]:
    return meal_shopping.tally(current_principal(request)).lines


def page(
    request: HttpRequest,
    home: Tenant,
    drawer: Mapping[str, object] | None = None,
    *,
    quick: Mapping[str, object] | None = None,
    status: int = 200,
) -> HttpResponse:
    items = services.list_shopping(current_principal(request))
    lines = _meal_lines(request)
    total = len(items) + len(lines)
    context = {
        "current": "shopping",
        "home": home,
        "groups": _groups(items),
        "meal_rows": meal_rows(lines),
        "total": total,
        "finish": (
            _summary(items, lines) if total and can_edit(current_principal(request)) else None
        ),
        "done": _done_panel(request),
        "refused_text": REFUSED,
        "quick": {"request_key": uuid4().hex, **(quick or {})},
        "drawer": drawer,
    }
    return render(request, "web/shopping.html", context, status=status)


def _add(request: HttpRequest, home: Tenant) -> HttpResponse:
    name = request.POST.get("name", "").strip()
    food = not request.POST.get("non")
    quick: dict[str, object] = {"name": name, "non": not food}
    change = services.AddShopping(name=name, food=food, only_new=True)
    try:
        saved = services.apply_changes(
            current_principal(request),
            [change],
            request_key=request.POST.get("request_key", ""),
        )
    except services.ChangesConflict:
        tell(request, f"{with_eun(name)} 이미 있습니다.", error=True)
        return page(request, home, quick=quick, status=409)
    except services.ChangesRejected as error:
        quick["errors"] = [error.problems[0].reason]
        return page(request, home, quick=quick, status=400)
    except Conflict as error:
        tell(request, str(error), error=True)
        return page(request, home, quick=quick, status=409)
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True)
        return page(request, home, quick=quick, status=503)
    tell(request, f"{with_eul(name)} 더했습니다.", undo=saved.batch, focus=QUICK_INPUT)
    return redirect("shopping")


@require_http_methods(["GET", "POST"])
@login_required
def index(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    home = current_tenant()
    return _add(request, home) if request.method == "POST" else page(request, home)


@require_POST
@login_required
def check(request: HttpRequest, item_id: int) -> HttpResponse:
    """뒤집지 않고 보낸 값을 남긴다. 스크립트가 부르면 상태 코드만 답한다."""
    if current_tenant_or_none() is None:
        return redirect("home")
    scripted = request.headers.get("X-Requested-With") == "fetch"
    checked = request.POST.get("checked") == "1"
    try:
        services.check_shopping(current_principal(request), str(item_id), checked)
    except NotFound:
        status = 404
    except DatabaseError:
        status = 503
    else:
        return HttpResponse(status=204) if scripted else redirect("shopping")
    if scripted:
        return HttpResponse(status=status)
    tell(request, SAVE_FAILED, error=True)
    return redirect("shopping")


def _meal_fragment(request: HttpRequest, status: int = 200, refused: str = "") -> HttpResponse:
    """스크립트가 식단 줄 구역을 갈아 끼운다. `total` 은 직접 넣은 줄까지 센다."""
    lines = _meal_lines(request)
    total = len(services.list_shopping(current_principal(request))) + len(lines)
    context = {"meal_rows": meal_rows(lines), "total": total, "refused": refused}
    return render(request, "web/_meal_lines.html", context, status=status)


@require_POST
@login_required
def check_meal(request: HttpRequest) -> HttpResponse:
    """식단 줄을 담거나 푼다. 이름과 단위는 본문으로 받는다. `was` 는 화면이 보이던 상태라,
    같으면(스크립트 없이 그대로 「저장」) 아무것도 하지 않는다."""
    if current_tenant_or_none() is None:
        return redirect("home")
    scripted = request.headers.get("X-Requested-With") == "fetch"
    name = request.POST.get("name", "")
    need_unit = request.POST.get("need_unit", "")
    checked = request.POST.get("checked") == "1"
    try:
        seen = Decimal(request.POST["seen"]) if request.POST.get("seen") else None
    except InvalidOperation:
        return HttpResponse(status=400)
    try:
        if checked != (request.POST.get("was") == "1"):
            if checked:
                services.check_meal_line(current_principal(request), name, need_unit, seen)
            else:
                services.uncheck_meal_line(current_principal(request), name, need_unit)
    except services.ChangesConflict as error:
        refused = refusal_text(error.problems[0])
        if scripted:
            return _meal_fragment(request, 409, refused)
        tell(request, refused, error=True)
        return redirect("shopping")
    except DatabaseError:
        if scripted:
            return HttpResponse(status=503)
        tell(request, SAVE_FAILED, error=True)
        return redirect("shopping")
    return _meal_fragment(request) if scripted else redirect("shopping")


def _checked_line(request: HttpRequest, check_id: int) -> shortage.Line | None:
    """이 집의 담은 줄. 다른 집의 번호는 없는 번호와 같다."""
    return next((line for line in _meal_lines(request) if line.id == check_id), None)


def _bought_gone(request: HttpRequest) -> HttpResponse:
    text = "담은 줄이 없습니다. 그사이 풀었거나 장보기를 끝냈습니다."
    tell(request, text, error=True)
    return page(request, current_tenant(), status=404)


def _bought_drawer(
    form: BoughtForm, line: shortage.Line, *, failure: str = ""
) -> dict[str, object]:
    return {
        "body": "web/_bought_form.html",
        "over_menu": True,
        "focus_title": not form.first_error,
        "title": f"{line.name} 산 양",
        "close": f"/shopping/#bt-{line.id}",
        "form": form,
        "failure": failure or " ".join(str(reason) for reason in form.non_field_errors()),
        # 상태로 적은 재료만 「넉넉함」을 고를 수 있다.
        "amounts": [] if line.need_unit else [(Amount.PLENTY, "넉넉함"), (Amount.COUNT, "개수")],
        "places": PLACES,
    }


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def edit_meal(request: HttpRequest, check_id: int) -> HttpResponse:
    """담은 식단 줄의 실제로 산 양·단위·보관할 곳·보관 일수."""
    if current_tenant_or_none() is None:
        return redirect("home")
    home = current_tenant()
    line = _checked_line(request, check_id)
    if line is None:
        return _bought_gone(request)
    if request.method == "GET":
        initial = {
            "amt": line.amount,
            "count": "1" if line.count is None else f"{line.count.normalize():f}",
            "unit": line.unit or "개",
            "place": line.place,
            "keep_days": line.keep_days,
        }
        return page(request, home, _bought_drawer(BoughtForm(initial=initial), line))

    form = BoughtForm(request.POST)
    status = 400
    if form.is_valid():
        data = form.cleaned_data
        bought = meal_shopping.Bought(
            amount=data["amt"],
            count=data["count"] if data["amt"] == Amount.COUNT else None,
            unit=data["unit"],
            place=data["place"],
            keep_days=data["keep_days"],
        )
        try:
            services.edit_meal_check(current_principal(request), line.name, line.need_unit, bought)
        except services.ChangesRejected as error:
            _reject(form, error)
        except NotFound:
            return _bought_gone(request)
        except DatabaseError:
            form.add_error(None, SAVE_FAILED)
            status = 503
        else:
            tell(request, f"{line.name} 산 양을 고쳤습니다.", focus=f"bt-{check_id}")
            return redirect("shopping")
    return page(request, home, _bought_drawer(form, line), status=status)


@require_POST
@login_required
def finish(request: HttpRequest) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    try:
        finished = services.finish_shopping(current_principal(request))
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True)
        return redirect("shopping")
    if finished.batch is None:
        tell(request, "넣을 것이 없습니다.")
    else:
        request.session[DONE] = {
            "batch": finished.batch,
            "stocked": list(finished.stocked),
            "dropped": list(finished.dropped),
            "fresh": True,
        }
    return redirect("shopping")


@require_POST
@login_required
def close_done(request: HttpRequest) -> HttpResponse:
    request.session.pop(DONE, None)
    return redirect("shopping")


def _drawer(form: ShoppingForm, item_id: int, *, failure: str = "") -> dict[str, object]:
    return {
        "body": "web/_shopping_form.html",
        "focus_title": not form.first_error,
        "title": "살 것 고치기",
        "close": f"/shopping/#sh-{item_id}",
        "form": form,
        "failure": failure or " ".join(str(reason) for reason in form.non_field_errors()),
        "amounts": AMOUNTS,
        "places": PLACES,
    }


def _line(request: HttpRequest, item_id: int) -> ShoppingItem | None:
    lines = services.list_shopping(current_principal(request))
    return next((line for line in lines if line.pk == item_id), None)


def _gone(request: HttpRequest) -> HttpResponse:
    tell(request, "그 살 것이 없습니다.", error=True)
    return page(request, current_tenant(), status=404)


def _reject(form: ShoppingForm | BoughtForm, error: InvalidArgs | Conflict) -> None:
    """서비스가 거절한 까닭을 그 칸에 붙인다."""
    renew_key(form, error)
    if not error.fields:
        form.add_error(None, str(error))
        return
    names = {"amount": "amt"}
    for field, reasons in error.fields.items():
        name = field.rsplit(".", 1)[-1]
        name = names.get(name, name)
        form.add_error(name if name in form.fields else None, reasons[0])


def _change(item_id: int, intent: str, data: Mapping[str, Any]) -> services.ShoppingChange:
    version = data["version"] or 0
    if intent == "remove":
        return services.RemoveShopping(str(item_id), version)
    food = not data["non"]
    return services.UpdateShopping(
        str(item_id),
        version,
        name=data["name"],
        food=food,
        amount=data["amt"],
        count=data["count"],
        unit=data["unit"],
        place=data["place"] if food else None,
        keep_days=data["keep_days"],
        clear_keep_days=food and data["keep_days"] is None,
    )


def _days(days: object) -> str:
    return "없음" if days is None else f"{days}일"


def _differences(
    row: Mapping[str, Any], intent: str, data: Mapping[str, Any]
) -> list[tuple[str, str, str]]:
    """(칸, 지금 값, 내 값) 가운데 다른 것."""
    held = row["amount"]
    count = None if held["count"] is None else Decimal(str(held["count"]))
    amount = amount_text(held["kind"], count, held["unit"])
    if intent == "remove":
        return [("양", amount, "목록에서 빼기")]
    mine = data["amt"] if data["amt"] in Amount.values else Amount.UNKNOWN
    mine_count = data["count"] if mine == Amount.COUNT else None
    food = not data["non"]
    pairs = [
        ("이름", row["name"], data["name"]),
        ("종류", "식재료" if row["food"] else NOT_FOOD, "식재료" if food else NOT_FOOD),
        ("양", amount, amount_text(mine, mine_count, data["unit"] or "개")),
    ]
    if food:
        pairs += [
            ("보관할 곳", row["place"], data["place"] or StockItem.Place.UNSET.label),
            ("예상 보관 일수", _days(row["keep_days"]), _days(data["keep_days"])),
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
        tell(request, "바뀐 것이 없습니다.", focus=f"sh-{item_id}")
        return redirect("shopping")
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다.
    carried = {
        name: request.POST.get(name, "")
        for name in ("name", "non", "amt", "count", "unit", "place", "keep_days")
    }
    carried |= {"intent": intent, "version": str(row["version"]), "request_key": uuid4().hex}
    drawer = {
        "body": "web/_stock_clash.html",
        "focus_title": True,
        "title": "다른 사람이 먼저 고쳤습니다",
        "close": f"/shopping/#sh-{item_id}",
        "item_name": row["name"],
        "differences": differences,
        "carried": list(carried.items()),
    }
    return page(request, current_tenant(), drawer, status=409)


@require_http_methods(["GET", "POST"])
@login_required
@edit_screen
def edit(request: HttpRequest, item_id: int) -> HttpResponse:
    if current_tenant_or_none() is None:
        return redirect("home")
    home = current_tenant()
    if request.method == "GET":
        line = _line(request, item_id)
        if line is None:
            return _gone(request)
        initial = {
            "name": line.name,
            "non": not line.food,
            "amt": line.amount,
            "count": "1" if line.count is None else f"{line.count.normalize():f}",
            "unit": line.unit or "개",
            "place": line.place,
            "keep_days": line.keep_days,
            "version": line.version,
            "request_key": uuid4().hex,
        }
        return page(request, home, _drawer(ShoppingForm(initial=initial), item_id))

    focus = f"sh-{item_id}"
    if request.POST.get("keep") == "theirs":
        tell(request, "가족이 고친 값을 그대로 뒀습니다.", focus=focus)
        return redirect("shopping")
    intent = "remove" if request.POST.get("intent") == "remove" else "save"
    form = ShoppingForm(request.POST)
    status = 400
    # 빼기는 칸의 값을 쓰지 않는다.
    if form.is_valid() or (intent == "remove" and "version" not in form.errors):
        data = form.cleaned_data
        try:
            saved = services.apply_changes(
                current_principal(request),
                [_change(item_id, intent, data)],
                request_key=data.get("request_key", ""),
            )
        except services.ChangesConflict as error:
            if any(problem.field == "version" for problem in error.problems):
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
            if saved.batch is None:
                tell(request, "바뀐 것이 없습니다.", focus=focus)
                return redirect("shopping")
            change = saved.changes[0]
            if change.after is None:
                assert change.before is not None
                text, focus = f"{with_eul(change.before['name'])} 뺐습니다.", QUICK_INPUT
            else:
                text = f"{with_eul(change.after['name'])} 고쳤습니다."
            tell(request, text, undo=saved.batch, focus=focus)
            return redirect("shopping")
    if _line(request, item_id) is None:
        return _gone(request)
    return page(request, home, _drawer(form, item_id), status=status)
