"""설정. 운영 값은 모두 환경 변수로 받는다(키 목록은 `.env.example`)."""

from pathlib import Path
from typing import Any

from config import env

BASE_DIR = Path(__file__).resolve().parent.parent

DEBUG = env.flag("DJANGO_DEBUG")
SECRET_KEY = env.text("DJANGO_SECRET_KEY")
ALLOWED_HOSTS = env.items("DJANGO_ALLOWED_HOSTS")
CSRF_TRUSTED_ORIGINS = env.items("DJANGO_CSRF_TRUSTED_ORIGINS")
SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
SESSION_COOKIE_SECURE = not DEBUG
CSRF_COOKIE_SECURE = not DEBUG
SECURE_HSTS_SECONDS = int(env.text("SECURE_HSTS_SECONDS") or "0")
# 레시피 고치기 폼은 순서 50줄에 넣는 것 50개씩까지 칸으로 보낸다(기본값 1000).
DATA_UPLOAD_MAX_NUMBER_FIELDS = 6000

INSTALLED_APPS = [
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "sandcorp_kit.core",
    "sandcorp_kit.audit",
    # 날마다 도는 일(`kit_worker`). 감사 기록의 보관 기간 파기를 여기서 돌린다.
    "sandcorp_kit.jobs",
    "sandcorp_kit.perm",
    "sandcorp_kit.auth",
    "sandcorp_kit.mcp",
    "web",
    "accounts",
    "stock",
]

MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "web.middleware.LoginFailureMiddleware",
    "sandcorp_kit.auth.middleware.CredentialBoundary",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    # MCP 의 Bearer 토큰(보호 경로 `/mcp`). 테넌트 해석 앞.
    "sandcorp_kit.auth.resource.BearerMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
    "sandcorp_kit.audit.middleware.AuditMiddleware",
    "sandcorp_kit.core.middleware.TenantMiddleware",
    "sandcorp_kit.perm.effective.ScopeMiddleware",
    # 감사 기록의 행위자에 인증 서버의 `sub` 원문이 남지 않게 한다 — 주체가 다 만들어진 뒤.
    "accounts.middleware.OpaqueSubjectMiddleware",
    # 권한 거절의 화면. 맨 뒤라 키트의 오류 답보다 먼저 받는다.
    "web.refusal.RefusalMiddleware",
]

ROOT_URLCONF = "config.urls"
WSGI_APPLICATION = "config.wsgi.application"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "web.nav.context",
                "web.notices.context",
                "web.refusal.context",
            ]
        },
    }
]

DATABASES = {
    "default": {
        "ENGINE": "django.db.backends.postgresql",
        "NAME": env.text("DB_NAME") or "pantry",
        "USER": env.text("DB_USER") or "pantry",
        "PASSWORD": env.text("DB_PASSWORD"),
        "HOST": env.text("DB_HOST") or "127.0.0.1",
        "PORT": env.text("DB_PORT") or "5432",
    }
}
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
USE_TZ = True
TIME_ZONE = "Asia/Seoul"
LANGUAGE_CODE = "ko-kr"
EMAIL_BACKEND = "sandcorp_kit.core.mail.GuardedBackend"

# 동의하는 두 문서. 주소나 게시일이 비었거나 날짜 꼴이 아니면 시작하지 않는다(accounts.legal).
PRIVACY_URL = env.text("PRIVACY_URL")
TERMS_URL = env.text("TERMS_URL")
PRIVACY_DATE = env.text("PRIVACY_DATE")
TERMS_DATE = env.text("TERMS_DATE")

# ── 로그인: OIDC 발급자 하나 ─────────────────────────────────────────────────
# 웹 로그인과 MCP 토큰의 발급자는 같은 문자열(`OIDC_ISSUER`)이어야 같은 사람이 같은 사용자가 된다.
LOGIN_URL = "/"
SCOPES = ["pantry.read", "pantry.write", "pantry.manage"]
_ISSUER = OIDC_ISSUER = env.text("OIDC_ISSUER")
# 인증 서버의 탈퇴·합치기 알림 서명 비밀값. 비면 알림을 모두 503 으로 거절한다.
AUTH_WEBHOOK_SECRET = env.text("AUTH_WEBHOOK_SECRET")
_CLIENT_ID = env.text("OIDC_CLIENT_ID")
_CLIENT_SECRET = env.text("OIDC_CLIENT_SECRET")
_REDIRECT_URI = env.text("OIDC_REDIRECT_URI")
_POST_LOGOUT = env.text("OIDC_POST_LOGOUT_REDIRECT_URI")
_JWKS_URI = env.text("OIDC_JWKS_URI")
MCP_RESOURCE = env.text("MCP_RESOURCE")

_PROVIDERS: dict[str, Any] = {}
if _ISSUER and _CLIENT_ID and _CLIENT_SECRET:
    _PROVIDERS["sandcorp"] = {
        "type": "oidc",
        "issuer": _ISSUER,
        "client_id": _CLIENT_ID,
        "client_secret": _CLIENT_SECRET,
        "scope": "openid email",
        "id_token_alg": env.text("OIDC_ID_TOKEN_ALG") or "EdDSA",
        **({"redirect_uri": _REDIRECT_URI} if _REDIRECT_URI else {}),
        **({"post_logout_redirect_uri": _POST_LOGOUT} if _POST_LOGOUT else {}),
    }


def trusted_issuer(iss: str, jwks_uri: str, audience: str) -> dict[str, Any]:
    """`/mcp` 토큰 발급자 항목. 시험 설정도 이것으로 만든다."""
    return {
        "iss": iss,
        "jwks_uri": jwks_uri,
        "audience": audience,
        # 로그인 서버는 액세스 토큰 헤더에 `JWT` 를 넣는다. `at+jwt` 는 RFC 9068 의 값이다.
        "typ": ["at+jwt", "JWT"],
        "scopes_supported": SCOPES,
        # 로그인 서버는 `pantry.diners` 를 모른다 — 쓰기 토큰이 사람별 권한을 함께 갖는다.
        "scope_map": {"pantry.write": ["pantry.write", "pantry.diners"]},
    }


_TRUSTED_ISSUERS: list[dict[str, Any]] = []
if _ISSUER and _JWKS_URI and MCP_RESOURCE:
    _TRUSTED_ISSUERS.append(trusted_issuer(_ISSUER, _JWKS_URI, MCP_RESOURCE))

SANDCORP_KIT: dict[str, Any] = {
    "TENANCY": "multi",
    # 집은 활성 멤버십으로만 정한다 — 머리말·서브도메인·토큰 클레임으로 고를 수 없다.
    "TENANT_RESOLVERS": ["accounts.homes.from_membership"],
    "PERM": {
        "ROLES": {
            "owner": {"name": "집주인"},
            # 「고치기까지」와 「읽기만」. `pantry.diners` 는 집 정보의 사람별만 고치는 권한이다.
            "family": {
                "name": "가족",
                "scopes": ["pantry.read", "pantry.write", "pantry.diners"],
            },
            "reader": {"name": "읽기만", "scopes": ["pantry.read", "pantry.diners"]},
        },
        # 지금 다른 집에 속한 사람은 초대를 받지 못한다.
        "INVITE_CHECK": "accounts.invites.refuse_other_home",
    },
    "AUDIT": {"TRUSTED_PROXIES": env.items("TRUSTED_PROXIES"), "RETENTION": "365d"},
    "AUTH": {
        "MODES": ["session", "resource_server"],
        "TRUSTED_ISSUERS": _TRUSTED_ISSUERS,
        "PROTECTED_PATHS": ["/mcp"],
        # `/mcp` 가 받는 토큰의 `aud`.
        "RESOURCES": [MCP_RESOURCE] if MCP_RESOURCE else [],
        "PROVIDERS": _PROVIDERS,
        "ON_FIRST_SOCIAL_LOGIN": "accounts.identity.on_first_social_login",
        "ON_FIRST_FEDERATED_LOGIN": "accounts.identity.on_first_federated_login",
        # 감사 기록은 고칠 수 없다 — 메일·`sub` 원문을 남기지 않는다.
        "LOGIN_ID_IN_AUDIT": "omit",
    },
    "MCP": {
        "RESOURCE": MCP_RESOURCE,
        "SERVER_NAME": "Pantry",
        "INSTRUCTIONS": (
            "집에 있는 식재료를 읽고 고친다. 확신이 없는 품목만 여쭙고, 저장한 뒤에는 바뀐 것을 "
            "짧게 보인다. 기한이 어림이면 「예상」으로 저장한다. 상했는지는 판단하지 않는다. "
            "메뉴와 장보기는 물어볼 때만 추천한다. 누가 먹는지 말하면 모두의 것(home 의 "
            "cannot_eat·dislikes)과 diners 의 그 사람들 것만 보고, 말이 없으면 모두의 것과 diners "
            "전원의 것을 본다. 못 먹는 것은 적힌 뜻으로 읽고, 한 사람의 can_eat(먹어도 되는 것)은 "
            "그 사람의 cannot_eat 보다 먼저다. 다른 사람이나 모두의 못 먹는 것에는 영향이 없다. "
            "이렇게 읽은 못 먹는 것은 반드시 빼고, 싫어하는 것은 되도록 피한다. "
            "못 먹는 것에 드는지 애매하면 알레르기일 수 있으니 마음대로 넣거나 빼지 않고 여쭙는다. "
            "추측으로 can_eat 에 저장하지 않는다. 사용자가 「그건 괜찮다」고 바로잡으면 그 사람의 "
            "can_eat 에 저장하고 바뀐 것을 짧게 보인다. "
            "말하는 사람의 별명을 모르면 여쭙는다. 「나」나 「짝」처럼 말하는 사람에 따라 달라지는 "
            "말은 별명으로 저장하지 않는다. 두 사람이 각자 AI 를 쓰면 누구인지 알 수 없기 "
            "때문이다. "
            "이미 그렇게 적힌 별명은 시키지 않으면 바꾸지 않는다. "
            "레시피를 저장할 때는 집의 조리 도구(home 의 tools)에 맞추고, 재료마다 적은 양 "
            "전체의 칼로리(kcal)를 재료와 양으로 어림한다. 100g 기준이 아니다. 기름·설탕처럼 "
            "양에 따라 크게 달라지는 것도 빠뜨리지 않는다. 1인분 값은 서버가 계산한다. "
            "칼로리와, 출처 없이 정한 시간·불·온도는 저장한 뒤 어림이라고 알리고, 사람이 "
            "바로잡아 주면 그 값으로 레시피를 고친다(칼로리는 그 재료의 kcal 을 고친다). "
            "권한이 「읽기만」인 사람(get_pantry 의 access.permission)이 재고·장보기·식단·레시피·"
            "해 먹은 기록·집 정보를 고쳐 달라고 하면 저장하지 못했다고 말하고, 집주인이 Pantry "
            "웹의 집 화면에서 권한을 바꿀 수 있다고 알린다. 사람별(home 의 diners)은 「읽기만」도 "
            "update_home 으로 고친다. "
            "도구가 하나도 없으면 Pantry 웹에서 집을 먼저 만들라고 알린다."
        ),
        "ALLOWED_ORIGINS": env.items("MCP_ALLOWED_ORIGINS"),
        # 감사 기록에 도구 인자의 값을 남기지 않는다(길이만).
        "AUDIT_ARGS": {"*": []},
    },
    "OUTBOUND": {"ALLOW": env.items("OUTBOUND_ALLOW")},
    "BACKUP": {
        "STATUS_FILE": env.text("BACKUP_STATUS_FILE"),
        "DESTINATION": env.text("BACKUP_DESTINATION"),
    },
}
