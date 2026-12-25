"""`/mcp` 가 받는 액세스 토큰 — 헤더의 `typ` 과 `aud`."""

import pytest
from django.conf import settings

from config.tests.support import Idp, rpc

SUB = "subject-1"


@pytest.mark.django_db
@pytest.mark.parametrize("typ", ["JWT", "at+jwt"])
def test_mcp_accepts_both_access_token_types(idp: Idp, typ: str) -> None:
    response = rpc("tools/list", token=idp.token(SUB, typ=typ))

    assert response.status_code == 200, response.content


@pytest.mark.django_db
def test_mcp_rejects_a_token_for_another_resource(idp: Idp) -> None:
    token = idp.token(SUB, typ="JWT", aud="https://other.example.test/mcp")

    response = rpc("tools/list", token=token)

    assert response.status_code == 401, response.content
    assert 'error="invalid_token"' in response["WWW-Authenticate"]


@pytest.mark.django_db
def test_mcp_rejects_an_id_token(idp: Idp) -> None:
    """ID 토큰은 `typ` 이 같은 `JWT` 라도 `aud` 가 로그인 클라이언트 id 다."""
    client_id = settings.SANDCORP_KIT["AUTH"]["PROVIDERS"]["sandcorp"]["client_id"]
    token = idp.mcp.token(SUB, typ="JWT", aud=client_id, nonce="n-1")

    response = rpc("tools/list", token=token)

    assert response.status_code == 401, response.content
    assert 'error="invalid_token"' in response["WWW-Authenticate"]
