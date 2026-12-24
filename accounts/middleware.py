"""토큰 주체의 `sub` 를 내부 사용자 id 로 바꾼다.

키트는 감사 행의 `actor_sub` 에 주체의 `sub` 를 그대로 적고 이를 끄는 설정이 없다. 권한은
`user_id` 로 정하므로 바꿔도 달라지지 않는다. 신원 연결((발급자, `sub`) → 사용자)은 앞의
`BearerMiddleware` 에서 이미 끝났다.
"""

from collections.abc import Callable
from dataclasses import replace

from django.http import HttpRequest, HttpResponse
from sandcorp_kit.core.tenancy import request_principal, set_request_principal


class OpaqueSubjectMiddleware:
    def __init__(self, get_response: Callable[[HttpRequest], HttpResponse]) -> None:
        self.get_response = get_response

    def __call__(self, request: HttpRequest) -> HttpResponse:
        principal = request_principal(request)
        if principal is not None and principal.kind == "user" and principal.user_id is not None:
            set_request_principal(request, replace(principal, sub=principal.user_id))
        return self.get_response(request)
