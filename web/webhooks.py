"""인증 서버가 부르는 주소. 답과 로그에 본문의 값을 싣지 않는다."""

import logging

from django.http import HttpRequest, HttpResponse
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_POST

from accounts import webhooks

log = logging.getLogger("pantry.webhooks")


# 쿠키를 읽지 않고 본문 서명만 믿는다.
@csrf_exempt
@require_POST
@sensitive_variables()
def auth(request: HttpRequest) -> HttpResponse:
    try:
        webhooks.receive(request.body, request.headers.get("X-Sandcorp-Signature", ""))
    except webhooks.Rejected as refused:
        return HttpResponse(status=refused.status)
    except Exception as error:
        # 예외 문장과 추적에는 행의 값이 섞일 수 있다 — 종류만 남긴다. 보낸 쪽이 다시 보낸다.
        log.error("알림 처리 실패: %s", type(error).__name__)
        return HttpResponse(status=500)
    return HttpResponse(status=204)
