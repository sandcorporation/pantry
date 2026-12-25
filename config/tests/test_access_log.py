"""접속 로그에는 질의도 참조 주소도 남지 않는다 — 이미지의 CMD 가 읽는 gunicorn 설정 그대로 본다."""

import io
import json
import logging
import re
import sys
from collections.abc import Iterator
from datetime import timedelta
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qs, urlsplit

import pytest
from django.conf import settings
from django.test import Client
from gunicorn.app.wsgiapp import WSGIApplication  # type: ignore[import-untyped]

from accounts import invites
from config.tests.support import Idp, at_home, open_home

REFERRER_SECRET = "referrer-secret-value"


@pytest.fixture
def access_log(monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Dockerfile 의 CMD 로 gunicorn 을 띄운 것처럼 설정을 읽어, 답 하나의 로그 줄을 만든다."""
    found = re.search(r"^CMD (\[.+\])$", (settings.BASE_DIR / "Dockerfile").read_text(), re.M)
    assert found
    monkeypatch.chdir(settings.BASE_DIR)
    monkeypatch.setattr(sys, "argv", json.loads(found[1]))
    config = WSGIApplication("%(prog)s [OPTIONS] [APP_MODULE]").cfg
    logger = config.logger_class(config)
    # gunicorn 이 `--access-logfile -` 에 붙인 핸들러의 출력만 받아 온다.
    [handler] = [h for h in logger.access_log.handlers if getattr(h, "_gunicorn", False)]
    assert isinstance(handler, logging.StreamHandler)
    out = io.StringIO()
    handler.setStream(out)

    def line(response: Any) -> str:
        environ = response.wsgi_request.environ
        uri = f"{environ['PATH_INFO']}?{environ['QUERY_STRING']}"
        sent = {**environ, "RAW_URI": uri, "HTTP_REFERER": f"https://x.test/?t={REFERRER_SECRET}"}
        answer = SimpleNamespace(status=str(response.status_code), sent=12, headers=[])
        headers = [("REFERER", sent["HTTP_REFERER"])]
        start = out.tell()
        logger.access(answer, SimpleNamespace(headers=headers), sent, timedelta(milliseconds=7))
        return out.getvalue()[start:]

    yield line
    logger.access_log.removeHandler(handler)


@pytest.mark.django_db
def test_the_invite_flow_leaves_no_token_query_or_referrer(idp: Idp, access_log: Any) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    with at_home(owner) as principal:
        token = invites.create(principal).token
    guest = Client()
    start_url = "/kit/auth/social/sandcorp/start/"
    callback_url = "/kit/auth/social/sandcorp/callback/"

    lines = [access_log(guest.get("/invite/"))]  # 링크 열기 — `#` 뒤는 서버로 오지 않는다
    lines.append(access_log(guest.post("/invite/", {"token": token})))
    lines.append(access_log(guest.get("/invite/")))
    start = guest.get(start_url, {"next": "/invite/"})
    lines.append(access_log(start))
    sent_back = idp.web.authorize(str(start["Location"]), sub="guest", email="guest@example.test")
    lines.append(access_log(guest.get(callback_url, sent_back)))
    lines.append(access_log(guest.get("/invite/")))
    lines.append(access_log(guest.post("/invite/accept/")))
    lines.append(access_log(guest.get("/")))

    assert [re.sub(r" \d+ms$", "", line.strip()) for line in lines] == [
        "GET /invite/ 200 12",
        "POST /invite/ 303 12",
        "GET /invite/ 200 12",
        f"GET {start_url} 302 12",
        f"GET {callback_url} 302 12",
        "GET /invite/ 200 12",
        "POST /invite/accept/ 302 12",
        "GET / 200 12",
    ]
    written = "".join(lines)
    asked = parse_qs(urlsplit(str(start["Location"])).query)
    secrets = [token, sent_back["code"], sent_back["state"], *asked["nonce"], REFERRER_SECRET]
    for value in (*secrets, "?", "next="):
        assert value not in written, value


@pytest.mark.django_db
def test_a_path_cannot_write_a_line_of_its_own(access_log: Any) -> None:
    written = access_log(Client().get("/a%0Aforged%0D%1B"))

    assert written.count("\n") == 1
    assert written.startswith("GET /a\\nforged\\r\\x1b 404 ")
