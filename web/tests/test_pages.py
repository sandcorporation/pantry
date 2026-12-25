"""로그인 화면·로그아웃·정적 파일·MCP 안내."""

import hashlib
import os
import re
from pathlib import Path

import pytest
from django.conf import settings
from django.test import Client

from accounts.identity import find_or_create_user
from config.tests.support import rpc
from web.templatetags import assets
from web.views import STATIC_ROOT
from web.words import with_eul

METADATA_PATH = "/.well-known/oauth-protected-resource/mcp"


@pytest.mark.django_db
def test_login_page_links_privacy_and_terms() -> None:
    page = Client().get("/").content.decode()
    assert f'href="{settings.PRIVACY_URL}"' in page
    assert f'href="{settings.TERMS_URL}"' in page
    assert 'href="/kit/auth/social/sandcorp/start/?next=/"' in page


@pytest.mark.django_db
def test_logout_ends_the_session() -> None:
    web = Client()
    web.force_login(find_or_create_user("https://idp.example.test/", "sub-1"))

    assert web.get("/logout/").status_code == 405
    assert web.post("/logout/").status_code == 302
    assert "_auth_user_id" not in web.session


@pytest.mark.django_db
def test_mcp_without_a_token_points_to_the_login() -> None:
    response = rpc("tools/list", token=None)

    assert response.status_code == 401
    challenge = response["WWW-Authenticate"]
    assert challenge.startswith("Bearer ")
    assert f'resource_metadata="https://pantry.example.test{METADATA_PATH}"' in challenge
    metadata = Client().get(METADATA_PATH).json()
    assert metadata["resource"] == settings.MCP_RESOURCE
    assert metadata["authorization_servers"] == [settings.TEST_ISSUER]
    assert set(metadata["scopes_supported"]) == {"pantry.read", "pantry.write", "pantry.manage"}


def test_static_files_are_served() -> None:
    web = Client()
    design = web.get("/assets/design/v0.8.0/sandcorp.css")
    assert design.status_code == 200
    assert "immutable" in design["Cache-Control"]
    own = web.get("/assets/app/app.css")
    assert own.status_code == 200
    # 파일 응답은 끝까지 읽어야 닫힌다(안 닫힌 파일은 pytest 를 실패로 끝낸다).
    for response in (design, own):
        assert response.getvalue()
    assert web.get("/assets/../views.py").status_code == 400


@pytest.mark.django_db
def test_pages_link_own_files_by_a_version_of_their_content() -> None:
    web = Client()

    linked = re.findall(r'(?:href|src)="(/assets/app/[^"]+)"', web.get("/").content.decode())

    assert [url.split("?")[0] for url in linked] == ["/assets/app/app.css", "/assets/app/app.js"]
    for url in linked:
        file = STATIC_ROOT / url.split("?")[0].removeprefix("/assets/")
        assert url.endswith("?v=" + hashlib.sha256(file.read_bytes()).hexdigest()[:12])
        assert web.get(url).getvalue() == file.read_bytes()


def test_a_changed_file_gets_another_address(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(assets, "STATIC_ROOT", tmp_path)
    (tmp_path / "app.css").write_text("a { color: red; }")
    os.utime(tmp_path / "app.css", ns=(1, 1))
    before = assets.asset("app.css")

    (tmp_path / "app.css").write_text("a { color: blue; }")
    os.utime(tmp_path / "app.css", ns=(2, 2))

    assert assets.asset("app.css") != before


@pytest.mark.parametrize(
    ("word", "expected"), [("두부", "두부를"), ("계란", "계란을"), ("milk", "milk을(를)")]
)
def test_object_particle(word: str, expected: str) -> None:
    assert with_eul(word) == expected
