"""시험 설정. 값은 모두 가짜다."""

import os

from config import env
from config.settings import *

DEBUG = False
SECRET_KEY = "test-only-secret-key-not-used-anywhere-else-0123456789"
ALLOWED_HOSTS = ["testserver"]
SESSION_COOKIE_SECURE = False
CSRF_COOKIE_SECURE = False
# 시험에서만 가벼운 해시. 운영 설정이 그대로인지는 config/tests/test_settings.py 가 지킨다.
PASSWORD_HASHERS = ["django.contrib.auth.hashers.MD5PasswordHasher"]

TEST_ISSUER = "https://idp.example.test/"
MCP_RESOURCE = "https://pantry.example.test/mcp"
PRIVACY_URL = "https://example.test/privacy"
TERMS_URL = "https://example.test/terms"
PRIVACY_DATE = "2026-01-02"
TERMS_DATE = "2026-01-03"

SANDCORP_KIT = {
    **SANDCORP_KIT,
    "TESTING": True,
    "AUTH": {
        **SANDCORP_KIT["AUTH"],
        "TRUSTED_ISSUERS": [
            {
                "iss": TEST_ISSUER,
                "jwks_uri": f"{TEST_ISSUER}jwks",
                "audience": MCP_RESOURCE,
                "scopes_supported": SCOPES,
            }
        ],
        "RESOURCES": [MCP_RESOURCE],
        "PROVIDERS": {
            "sandcorp": {
                "type": "oidc",
                "issuer": TEST_ISSUER,
                "client_id": "test-client",
                "client_secret": "test-only-client-secret",
                "scope": "openid email",
                "id_token_alg": "EdDSA",
            }
        },
    },
    "MCP": {**SANDCORP_KIT["MCP"], "RESOURCE": MCP_RESOURCE},
    "OUTBOUND": {"ALLOW": []},
}

# 변수 없이 친 pytest 도 `make db` 의 DB 에 붙는다(Makefile 과 같은 값). 환경 변수가 이긴다.
globals()["DATABASES"]["default"].update(
    PORT=env.text("DB_PORT") or os.environ.get("DEV_DB_PORT") or "25432",
    PASSWORD=env.text("DB_PASSWORD", "local-only"),
)

# CI 가 마이그레이션 적용본을 되살려 둔 템플릿 DB 이름. 있으면 시험 DB 를 그것에서 복제한다.
if template := os.environ.get("TEST_DB_TEMPLATE"):
    globals()["DATABASES"]["default"]["TEST"] = {"TEMPLATE": template}
