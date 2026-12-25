"""로그인 콜백의 실패·취소를 JSON 대신 로그인 화면으로 보낸다."""

from collections.abc import Callable

from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import reverse

CANCELLED = "cancelled"
FAILED = "failed"


class LoginFailureMiddleware:
    """주소에는 까닭의 갈래만 싣는다 — 콜백의 코드·오류 원문은 넘기지 않는다."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        response = self.get_response(request)
        match = request.resolver_match
        if (
            response.status_code < 400
            or match is None
            or match.url_name != "kit-auth-social-callback"
        ):
            return response
        why = CANCELLED if request.GET.get("error") == "access_denied" else FAILED
        redirected = HttpResponseRedirect(f"{reverse('home')}?login={why}", status=303)
        redirected["Cache-Control"] = "no-store"
        return redirected
