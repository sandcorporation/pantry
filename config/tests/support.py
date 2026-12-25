"""시험 도우미: 가짜 인증 서버 하나(웹 로그인과 MCP 토큰)와 MCP 호출."""

import hashlib
import hmac
import json
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.auth.testing import FakeIssuer, FakeOidcIssuer
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.ids import new_ulid
from sandcorp_kit.core.principal import SESSION_ISSUER, Principal
from sandcorp_kit.perm.effective import membership_scopes
from sandcorp_kit.perm.models import Role, RoleAssignment

from accounts import invites
from accounts.homes import create_home

ALL_SCOPES = "pantry.read pantry.write pantry.manage"


class Idp:
    """발급자 문자열은 끝 `/` 까지 설정값 그대로다."""

    def __init__(self) -> None:
        self.web = FakeOidcIssuer(
            settings.TEST_ISSUER, "test-client", "test-only-client-secret", id_token_alg="EdDSA"
        )
        self.mcp = FakeIssuer(
            settings.TEST_ISSUER,
            f"{settings.TEST_ISSUER}jwks",
            audience=settings.MCP_RESOURCE,
            net=self.web.net,
        )

    def callback_query(self, client: Client, sub: str, email: str = "") -> dict[str, str]:
        """로그인을 시작하고 인증 서버가 돌려줄 콜백 질의를 만든다."""
        start = client.get("/kit/auth/social/sandcorp/start/", {"next": "/"})
        assert start.status_code == 302, start.content
        return self.web.authorize(str(start["Location"]), sub=sub, email=email)

    def login(self, client: Client, sub: str, email: str = "") -> User:
        response = client.get(
            "/kit/auth/social/sandcorp/callback/", self.callback_query(client, sub, email)
        )
        assert response.status_code == 302, response.content
        return User.objects.get(pk=client.session["_auth_user_id"])

    def token(self, sub: str, scope: str = ALL_SCOPES, typ: str = "JWT", **claims: Any) -> str:
        """`typ` 기본값은 로그인 서버가 액세스 토큰에 넣는 값이다."""
        return self.mcp.token(sub, scope=scope, typ=typ, **claims)


def rpc(
    method: str,
    params: dict[str, object] | None = None,
    *,
    token: str | None,
    headers: dict[str, str] | None = None,
    path: str = "/mcp",
) -> Any:
    sent = {"MCP-Protocol-Version": "2025-11-25", **(headers or {})}
    if token is not None:
        sent["Authorization"] = f"Bearer {token}"
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}}
    return Client().post(path, json.dumps(body), content_type="application/json", headers=sent)


def call(token: str, name: str, arguments: dict[str, object] | None = None, **kw: Any) -> Any:
    return rpc("tools/call", {"name": name, "arguments": arguments or {}}, token=token, **kw)


def result(response: Any) -> dict[str, Any]:
    """성공한 도구 호출의 값."""
    assert response.status_code == 200, response.content
    outcome = response.json()["result"]
    assert not outcome.get("isError"), outcome
    value: dict[str, Any] = json.loads(outcome["content"][0]["text"])
    return value


def join(user: User, tenant: Tenant, role: str) -> Membership:
    membership = Membership.objects.create(
        tenant=tenant, user=user, status=Membership.Status.ACTIVE
    )
    RoleAssignment.objects.create(
        membership=membership, role=Role.objects.get(tenant=None, key=role), granted_by=user
    )
    return membership


def signature(body: bytes, *, at: int | None = None, secret: str | None = None) -> str:
    sent = int(now().timestamp()) if at is None else at
    key = settings.AUTH_WEBHOOK_SECRET if secret is None else secret
    mac = hmac.new(key.encode(), f"{sent}.".encode() + body, hashlib.sha256)
    return f"t={sent},v1={mac.hexdigest()}"


def post_notice(body: bytes, signed: str | None) -> Any:
    headers = {} if signed is None else {"X-Sandcorp-Signature": signed}
    return Client(enforce_csrf_checks=True).post(
        "/webhooks/auth/", body, content_type="application/json", headers=headers
    )


def notify(kind: str, *, event_id: str = "", **fields: str) -> int:
    """인증 서버가 보내는 것과 같은 알림. 답의 상태 코드."""
    body = json.dumps({"id": event_id or new_ulid(), "type": kind, **fields}).encode()
    response = post_notice(body, signature(body))
    assert response.content == b""
    return int(response.status_code)


def open_home(idp: Idp, sub: str, name: str, email: str = "") -> tuple[User, Client]:
    """로그인해 집을 만든다."""
    client = Client()
    user = idp.login(client, sub, email)
    create_home(user, name, 2)
    return user, client


def invite_in(idp: Idp, owner: User, sub: str, email: str = "") -> tuple[User, Client]:
    """로그인해 `owner` 의 집에 초대로 들어간다."""
    with at_home(owner) as principal:
        token = invites.create(principal).token
    client = Client()
    user = idp.login(client, sub, email)
    invites.accept(web_principal(user), token)
    return user, client


def add_args(*names: str) -> dict[str, object]:
    return {"changes": [{"op": "add", "target": "stock", "name": name} for name in names]}


@contextmanager
def at_home(user: User) -> Iterator[Principal]:
    """웹 요청 안처럼: 그 사람의 집 문맥과 세션 주체."""
    membership = Membership.objects.select_related("tenant").get(
        user=user, status=Membership.Status.ACTIVE
    )
    with with_tenant(membership.tenant):
        yield web_principal(user, membership)


def web_principal(user: User, membership: Membership | None = None) -> Principal:
    return Principal(
        iss=SESSION_ISSUER,
        sub=str(user.pk),
        kind="user",
        via="web",
        user_id=str(user.pk),
        tenant_id=None if membership is None else membership.tenant_id,
        membership_id=None if membership is None else membership.pk,
        scopes=frozenset() if membership is None else membership_scopes(membership.pk),
        display=user.get_username(),
    )
