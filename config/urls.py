"""URL. 키트 HTTP(django-ninja)는 상태 점검·웹 로그인·MCP·보호 자원 메타데이터만 연다."""

from django.urls import URLPattern, URLResolver, include, path
from ninja import NinjaAPI
from sandcorp_kit.auth.http import resource_router, social_router
from sandcorp_kit.core.api import install
from sandcorp_kit.core.http import health_router
from sandcorp_kit.mcp.http import router as mcp_router

api = NinjaAPI(title="pantry", docs_url=None, openapi_url=None)
install(api)
api.add_router("", health_router())
api.add_router("", resource_router())
api.add_router("", mcp_router())
# 사람 로그인은 OIDC 하나뿐이다. 시작·콜백만 열고 신원 연결(link)은 받지 않는다.
api.add_router("kit/auth/", social_router(link=False))

urlpatterns: list[URLPattern | URLResolver] = [
    path("", include("web.urls")),
    path("", api.urls),
]
