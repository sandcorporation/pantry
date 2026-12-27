"""읽기만인 사람의 웹: 고치는 것을 그릴지(`can_edit`), 막혔을 때의 화면.

판단은 `stock.access` 와 서비스가 한다."""

from collections.abc import Callable
from functools import wraps
from typing import Concatenate

from django.http import HttpRequest, HttpResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils.functional import SimpleLazyObject
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import InsufficientScope, http_answer
from sandcorp_kit.perm.check import current_principal

from stock import access
from web import nav

# 스크립트의 저장이 CSRF 거절 같은 다른 403 과 가른다.
HEADER = "X-Pantry-Refused"


def context(request: HttpRequest) -> dict[str, object]:
    """템플릿이 읽을 때만 본다."""
    return {"can_edit": SimpleLazyObject(lambda: access.can_edit(current_principal(request)))}


def edit_screen[**P](
    view: Callable[Concatenate[HttpRequest, P], HttpResponse],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """고치는 화면의 주소. 고칠 수 없으면 폼을 보이지 않는다. `login_required` 안에 둔다."""

    @wraps(view)
    def wrapped(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if current_tenant_or_none() is not None:
            access.require_now(current_principal(request), access.WRITE)
        return view(request, *args, **kwargs)

    return wrapped


def refused(error: Exception) -> bool:
    """권한이 없어 저장하지 않은 것인가. 집주인만 하는 일의 거절은 아니다."""
    return isinstance(error, InsufficientScope) and str(error) == access.REFUSED


def _section(path: str) -> nav.Item:
    """돌아갈 화면. 주소가 그 화면 아래가 아니면 재고."""
    stock, *others = nav.ITEMS
    return next((item for item in others if path.startswith(reverse(item.url_name))), stock)


class RefusalMiddleware:
    """어느 뷰에서 올라왔든 권한 거절은 앱 화면의 403 으로 답한다."""

    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        return self.get_response(request)

    def process_exception(self, request: HttpRequest, error: Exception) -> HttpResponse | None:
        if not isinstance(error, InsufficientScope) or not refused(error):
            return None
        # 키트의 답은 버리지만 보안 기록은 이 길에서 남는다.
        http_answer(request, error)
        section = _section(request.path)
        context = {
            "current": section.key,
            "home": current_tenant(),
            "section": section,
            "refusal": str(error),
        }
        response = render(request, "web/refused.html", context, status=error.status)
        response[HEADER] = "1"
        return response
