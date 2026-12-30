"""화면: 로그인, 집 만들기, 되돌리기, 정적 파일. 재고는 `web.stock`."""

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse, HttpResponseBase
from django.shortcuts import redirect, render
from django.urls import reverse
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_GET, require_POST
from django.views.static import serve
from sandcorp_kit.auth.session import logout as end_session
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.core.errors import InsufficientScope, NotFound, NotPermitted
from sandcorp_kit.core.reverse import kit_reverse
from sandcorp_kit.perm.check import current_principal

from accounts import homes
from stock import services
from stock.batches import STOCK, UndoBlocked
from web import stock
from web.forms import HomeForm
from web.middleware import CANCELLED, FAILED
from web.notices import NOTICE, SAVE_FAILED, tell
from web.words import with_eul, with_eun

STATIC_ROOT = settings.BASE_DIR / "web" / "static"
LOGIN_ERRORS = {
    CANCELLED: "로그인을 취소했습니다.",
    FAILED: "로그인하지 못했습니다. 다시 눌러 주세요.",
}


def _user(request: HttpRequest) -> User:
    assert isinstance(request.user, User)
    return request.user


def _legal() -> dict[str, str]:
    return {"privacy_url": settings.PRIVACY_URL, "terms_url": settings.TERMS_URL}


def _new_home(request: HttpRequest, form: HomeForm, status: int = 200) -> HttpResponse:
    return render(request, "web/home_new.html", {"form": form, **_legal()}, status=status)


@require_GET
def home(request: HttpRequest) -> HttpResponse:
    if not request.user.is_authenticated:
        start = kit_reverse("kit-auth-social-start", args=["sandcorp"], request=request)
        context = {
            "login_url": f"{start}?next=/",
            "login_error": LOGIN_ERRORS.get(request.GET.get("login", ""), ""),
            **_legal(),
        }
        return render(request, "web/login.html", context)
    tenant = current_tenant_or_none()
    if tenant is None:
        return _new_home(request, HomeForm(initial={"people": 2}))
    return stock.page(request, tenant)


@require_POST
@login_required
def create_home(request: HttpRequest) -> HttpResponse:
    form = HomeForm(request.POST)
    if not form.is_valid():
        return _new_home(request, form, 400)
    try:
        tenant = homes.create_home(
            _user(request), form.cleaned_data["name"], form.cleaned_data["people"]
        )
    except DatabaseError:
        form.add_error(None, SAVE_FAILED)
        return _new_home(request, form, 503)
    tell(request, f"{with_eul(tenant.name)} 만들었습니다.")
    return redirect("home")


@require_POST
@login_required
def undo(request: HttpRequest, batch_id: int) -> HttpResponse:
    """알림과 기록의 「되돌리기」. `next` 는 돌아갈 이 사이트의 주소."""
    target = request.POST.get("next", "")
    if not url_has_allowed_host_and_scheme(target, allowed_hosts=None):
        target = "/"
    if current_tenant_or_none() is None:
        return redirect("home")
    try:
        saved = services.undo(current_principal(request), batch_id)
    except UndoBlocked as error:
        # 먼저 되돌릴 묶음이 있으면 번호 대신 기록 화면이 보여 준다. 그 밖의 까닭은 그대로.
        text = "뒤에 같은 항목이 바뀌어 되돌리지 못했습니다." if error.batches else str(error)
        tell(request, text, error=True)
    except InsufficientScope:
        raise  # `RefusalMiddleware`
    except NotPermitted as error:
        tell(request, str(error), error=True)
    except NotFound:
        return HttpResponse("그 변경이 없습니다.", status=404, content_type="text/plain")
    except DatabaseError:
        tell(
            request,
            "되돌리지 못했습니다. 다시 눌러 주세요.",
            undo=batch_id,
            error=True,
        )
    else:
        text = "되돌렸습니다."
        if saved.kept:
            names = with_eun(", ".join(saved.kept))
            text += f" {names} 장보기에 이미 있어 그대로 뒀습니다."
        # 식재료가 다른 구역으로 돌아가도 재고 화면은 그 줄에 초점을 준다.
        restored = (row.id for row in saved.changes if row.target == STOCK.key and row.after)
        item_id = next(restored, None)
        focus = "" if item_id is None else f"st-{item_id}"
        # 식단 화면에서는 저장처럼 결과 알림이 초점을 받는다(S18).
        if target.startswith(reverse("meals")):
            focus = NOTICE
        tell(request, text, focus=focus)
    # 기록에서 눌렀으면 그 묶음으로 돌아간다 — 초점도 거기에 간다.
    if target == reverse("log-changes"):
        target += f"#batch-{batch_id}"
    return redirect(target)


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
