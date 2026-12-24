"""화면: 로그인, 집 만들기, 재고 목록과 더하기."""

from dataclasses import dataclass
from datetime import date
from itertools import groupby
from typing import Any

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import redirect, render
from django.utils.timezone import localdate
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from django.views.static import serve
from sandcorp_kit.auth.session import logout as end_session
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.reverse import kit_reverse
from sandcorp_kit.perm.check import current_principal

from accounts import homes
from stock import services
from stock.models import StockItem
from web.forms import AddForm, HomeForm

STATIC_ROOT = settings.BASE_DIR / "web" / "static"
NOTICE = "notice"
SHELVES = [
    (StockItem.Place.FRIDGE, "냉장"),
    (StockItem.Place.FREEZER, "냉동"),
    (StockItem.Place.ROOM, "실온"),
    (StockItem.Place.UNSET, "보관할 곳 안 정함"),
]
SOON = ["오늘까지", "내일까지", "2일 남음", "3일 남음"]


def _user(request: HttpRequest) -> User:
    assert isinstance(request.user, User)
    return request.user


def with_eul(word: str) -> str:
    """「두부를」「계란을」. 한글로 끝나지 않으면 「을(를)」."""
    code = ord(word[-1]) - 0xAC00 if word else -1
    if not 0 <= code <= 0xD7A3 - 0xAC00:
        return f"{word}을(를)"
    return word + ("을" if code % 28 else "를")


@dataclass(frozen=True)
class Row:
    item: StockItem
    due: str
    flag: str
    tone: str

    @classmethod
    def of(cls, item: StockItem, today: date) -> Row:
        due, flag, tone = "", "", ""
        if item.expires_on is not None:
            days = (item.expires_on - today).days
            day = item.expires_on
            due = f"{day.month}/{day.day}"
            if abs(days) > 300:
                due = f"{day.year}/{due}"
            if item.amount != StockItem.Amount.NONE:
                if days < 0:
                    flag, tone = f"{-days}일 지남", "danger"
                elif days < len(SOON):
                    flag, tone = SOON[days], "warning"
        return cls(item, due, flag, tone)


def _shelves(rows: list[Row]) -> list[dict[str, Any]]:
    order = [place for place, _ in SHELVES]
    # 안정 정렬이라 장소 안의 차례(`list_stock`)는 그대로다.
    by_place = sorted(rows, key=lambda row: order.index(StockItem.Place(row.item.place)))
    titles = dict(SHELVES)
    shelves = []
    for place, group in groupby(by_place, key=lambda row: StockItem.Place(row.item.place)):
        held = list(group)
        shelves.append(
            {
                "title": titles[place],
                "rows": held,
                "past": sum(row.tone == "danger" for row in held),
                "soon": sum(row.tone == "warning" for row in held),
            }
        )
    return shelves


def _legal() -> dict[str, str]:
    return {"privacy_url": settings.PRIVACY_URL, "terms_url": settings.TERMS_URL}


def _new_home(request: HttpRequest, form: HomeForm, status: int = 200) -> HttpResponse:
    return render(request, "web/home_new.html", {"form": form, **_legal()}, status=status)


@require_GET
def home(request: HttpRequest) -> HttpResponse:
    if not request.user.is_authenticated:
        start = kit_reverse("kit-auth-social-start", args=["sandcorp"], request=request)
        return render(request, "web/login.html", {"login_url": f"{start}?next=/", **_legal()})
    tenant = current_tenant_or_none()
    if tenant is None:
        return _new_home(request, HomeForm(initial={"people": 2}))
    today = localdate(now())
    rows = [Row.of(item, today) for item in services.list_stock(current_principal(request))]
    return render(
        request,
        "web/stock.html",
        {
            "home": tenant,
            "shelves": _shelves(rows),
            "total": len(rows),
            "notice": request.session.pop(NOTICE, ""),
        },
    )


@require_POST
@login_required
def create_home(request: HttpRequest) -> HttpResponse:
    form = HomeForm(request.POST)
    if not form.is_valid():
        return _new_home(request, form, 400)
    tenant = homes.create_home(
        _user(request), form.cleaned_data["name"], form.cleaned_data["people"]
    )
    request.session[NOTICE] = f"{with_eul(tenant.name)} 만들었습니다."
    return redirect("home")


@require_http_methods(["GET", "POST"])
@login_required
def add(request: HttpRequest) -> HttpResponse:
    tenant = current_tenant_or_none()
    if tenant is None:
        return redirect("home")
    today = localdate(now())
    if request.method == "GET":
        initial = {"amt": "count", "count": 1, "unit": "개", "place": "", "due": ""}
        form = AddForm(initial={**initial, "date": date.fromordinal(today.toordinal() + 7)})
        return render(request, "web/add.html", {"form": form, "home": tenant})
    form = AddForm(request.POST)
    if form.is_valid():
        data = form.cleaned_data
        change = services.AddStock(
            name=data["name"],
            place=data["place"],
            amount=data["amt"],
            count=data["count"],
            unit=data["unit"],
            expires_on=data["date"] if data["due"] else None,
            expires_estimated=data["due"] == "est",
        )
        try:
            added = services.apply_changes(current_principal(request), [change])
        except InvalidArgs as error:
            for field, reasons in (error.fields or {}).items():
                name = field.rsplit(".", 1)[-1]
                form.add_error(name if name in form.fields else None, reasons[0])
        else:
            request.session[NOTICE] = f"{with_eul(added[0].name)} 더했습니다."
            return redirect("home")
    return render(request, "web/add.html", {"form": form, "home": tenant}, status=400)


@require_POST
def logout(request: HttpRequest) -> HttpResponse:
    # 인증 서버에도 세션이 남는다 — end-session 주소가 있으면 거기를 거친다.
    return redirect(end_session(request) or "/")


@require_GET
def static(request: HttpRequest, path: str) -> HttpResponseBase:
    response = serve(request, path, document_root=str(STATIC_ROOT))
    if path.startswith("design/"):  # 경로에 판 번호가 있다
        response["Cache-Control"] = "public, max-age=31536000, immutable"
    return response
