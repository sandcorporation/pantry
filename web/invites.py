"""초대 링크의 주소와 받기 화면.

토큰은 경로·질의에 두지 않는다 — 접근 로그에 남는다. 링크는 `/invite/#<토큰>` 이고(`#` 뒤는 서버에
오지 않는다), 화면의 스크립트가 본문으로 보내면 HttpOnly 쿠키에 담아 `/invite/` 로 다시 연다.
로그인하고 돌아오는 `next` 도 `/invite/` 뿐이다. 토큰을 세션(DB)에는 담지 않는다.
"""

import re

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse
from django.views.decorators.debug import sensitive_post_parameters, sensitive_variables
from django.views.decorators.http import require_http_methods, require_POST
from sandcorp_kit.core.errors import KitError, NotFound, TenantForbidden
from sandcorp_kit.core.reverse import kit_reverse
from sandcorp_kit.perm.check import current_principal
from sandcorp_kit.perm.invites import InviteUnusable

from accounts import homes, invites
from web.notices import tell

COOKIE = "pantry_invite"
# 로그인·가입을 마치고 돌아올 만큼만 들고 있는다.
COOKIE_SECONDS = 3600
_TOKEN = re.compile(r"[A-Za-z0-9_-]{1,200}")

ASK_AGAIN = "집주인에게 새 링크를 받으세요."
REASONS = {
    "expired": "기한이 지난 링크입니다.",
    "canceled": "취소된 링크입니다.",
    "used": "이미 쓴 링크입니다.",
    "removed": "내보내기 전에 만든 링크입니다.",
}


@sensitive_variables("token")
def link(request: HttpRequest, token: str) -> str:
    """집주인에게 한 번 보여 줄 초대 링크."""
    return f"{request.build_absolute_uri(reverse('invite'))}#{token}"


def why(error: KitError, *, owner: bool = False) -> tuple[str, str]:
    """쓸 수 없는 까닭과 그 설명. `owner` 는 보는 사람이 지금 집의 집주인인가."""
    if isinstance(error, invites.OtherHome):
        way = (
            "지금 집을 지우면 들어올 수 있습니다. 집을 지우면 그 집의 자료가 사라집니다."
            if owner
            else "지금 집에서 나가면 들어올 수 있습니다."
        )
        return "이미 다른 집에 들어가 있습니다.", f"한 사람은 집 하나에만 들어갈 수 있습니다. {way}"
    if isinstance(error, InviteUnusable):
        return REASONS[str(error.extra["reason"])], ASK_AGAIN
    return "쓸 수 없는 링크입니다.", ASK_AGAIN


@sensitive_variables("token")
def _held(request: HttpRequest) -> str:
    token = request.COOKIES.get(COOKIE, "")
    return token if _TOKEN.fullmatch(token) else ""


def _forget(response: HttpResponse) -> HttpResponse:
    response.delete_cookie(COOKIE, path=reverse("invite"), samesite="Lax")
    return response


def _page(request: HttpRequest, context: dict[str, object], status: int = 200) -> HttpResponse:
    return render(
        request,
        "web/invite.html",
        {"privacy_url": settings.PRIVACY_URL, "terms_url": settings.TERMS_URL, **context},
        status=status,
    )


def _refused(request: HttpRequest, error: KitError) -> HttpResponse:
    user = request.user
    held = homes.active_membership(user.pk) if isinstance(user, User) else None
    title, detail = why(error, owner=held is not None and homes.is_owner(held))
    context: dict[str, object] = {"refused": title, "detail": detail, "has_home": held is not None}
    return _page(request, context, error.status)


@sensitive_post_parameters("token")
@sensitive_variables("token")
@require_http_methods(["GET", "POST"])
def invite(request: HttpRequest) -> HttpResponse:
    if request.method == "POST":
        token = request.POST.get("token", "")
        response = redirect("invite")
        response.status_code = 303
        if not _TOKEN.fullmatch(token):
            return _forget(response)
        response.set_cookie(
            COOKIE,
            token,
            max_age=COOKIE_SECONDS,
            path=reverse("invite"),
            secure=settings.SESSION_COOKIE_SECURE,
            httponly=True,
            samesite="Lax",
        )
        return response
    token = _held(request)
    if not token:
        return _page(request, {})
    user = request.user if isinstance(request.user, User) else None
    try:
        preview = invites.peek(token, user)
    except (NotFound, InviteUnusable, TenantForbidden, invites.OtherHome) as error:
        return _refused(request, error)
    if preview.member:
        return _forget(redirect("home"))
    start = kit_reverse("kit-auth-social-start", args=["sandcorp"], request=request)
    return _page(request, {"preview": preview, "login_url": f"{start}?next={reverse('invite')}"})


@sensitive_variables("token")
@require_POST
@login_required
def accept(request: HttpRequest) -> HttpResponse:
    token = _held(request)
    if not token:
        return redirect("invite")
    try:
        accepted = invites.accept(current_principal(request), token)
    except (NotFound, InviteUnusable, TenantForbidden, invites.OtherHome) as error:
        return _refused(request, error)
    if accepted.joined:
        tell(request, f"{accepted.tenant.name}에 들어왔습니다.")
    return _forget(redirect("home"))
