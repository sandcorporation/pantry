"""인증 서버의 알림(`user.deleted`, `user.merged`) 받기.

`X-Sandcorp-Signature: t=<에폭 초>,v1=<hex HMAC-SHA256(비밀값, "<t>." + 본문)>`.
알림 번호 기록과 처리는 한 트랜잭션이다 — 처리에 실패하면 기록도 없어 다시 보낸 것이 처리된다.
"""

import hashlib
import hmac
import json
from datetime import timedelta
from typing import Any

from django.conf import settings
from django.db import transaction
from django.views.decorators.debug import sensitive_variables
from sandcorp_kit.audit.context import audit_context, current_audit_context
from sandcorp_kit.core.clock import now

from accounts import departure, merge, withdrawal
from accounts.models import Departed, WebhookReceipt

TOLERANCE_SECONDS = 300
# 보내는 쪽의 재시도 기간(이틀 남짓)보다 길게.
RETENTION = timedelta(days=7)


class Rejected(Exception):
    def __init__(self, status: int) -> None:
        super().__init__(status)
        self.status = status


@sensitive_variables()
def _verify(secret: str, body: bytes, signature: str) -> None:
    parts = dict(part.split("=", 1) for part in signature.split(",") if "=" in part)
    sent, given = parts.get("t", ""), parts.get("v1", "")
    if not (sent.isascii() and sent.isdigit() and len(sent) <= 12 and given):
        raise Rejected(400)
    expected = hmac.new(secret.encode(), sent.encode() + b"." + body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected.encode(), given.encode()):
        raise Rejected(401)
    if abs(now().timestamp() - int(sent)) > TOLERANCE_SECONDS:
        raise Rejected(400)


def _field(event: dict[str, Any], name: str) -> str:
    value = event.get(name)
    if not isinstance(value, str) or not value:
        raise Rejected(400)
    return value


@sensitive_variables()
def receive(body: bytes, signature: str) -> None:
    """받지 않으면 `Rejected`. 비밀값이 없으면 모두 503."""
    secret: str = settings.AUTH_WEBHOOK_SECRET
    if not secret:
        raise Rejected(503)
    _verify(secret, body, signature)
    try:
        event = json.loads(body)
    except ValueError:
        raise Rejected(400) from None
    if not isinstance(event, dict):
        raise Rejected(400)
    event_id, kind = _field(event, "id"), _field(event, "type")
    if len(event_id) > WebhookReceipt.ID_LENGTH:
        raise Rejected(400)
    with transaction.atomic():
        # 같은 번호가 겹쳐 오면 뒤의 것은 앞의 트랜잭션이 끝날 때까지 여기서 기다린다.
        _, fresh = WebhookReceipt.objects.get_or_create(
            event_id=event_id, defaults={"received_at": now()}
        )
        if not fresh:
            return
        with audit_context(departure.system_principal(), inherit=current_audit_context()):
            if kind == "user.deleted":
                withdrawal.withdraw(settings.OIDC_ISSUER, _field(event, "sub"))
            elif kind == "user.merged":
                from_sub, to_sub = _field(event, "from_sub"), _field(event, "to_sub")
                if from_sub != to_sub:
                    merge.merge(settings.OIDC_ISSUER, from_sub, to_sub)


def purge() -> int:
    """보관 기간이 지난 알림 번호와 사라진 계정의 흔적을 지운다."""
    before = now() - RETENTION
    receipts, _ = WebhookReceipt.objects.filter(received_at__lt=before).delete()
    accounts, _ = Departed.objects.filter(departed_at__lt=before).delete()
    return receipts + accounts
