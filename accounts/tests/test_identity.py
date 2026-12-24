"""웹 로그인과 MCP 의 신원이 (발급자, `sub`) 로 같은 사용자가 된다."""

import threading
from collections.abc import Generator

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.db.models.signals import pre_save
from django.test import Client
from sandcorp_kit.auth.models import ExternalIdentity, FederatedSubject

from accounts.identity import find_or_create_user
from config.tests.support import Idp, rpc


def _issuers() -> tuple[str, str]:
    return ExternalIdentity.objects.get().issuer, FederatedSubject.objects.get().iss


@pytest.mark.django_db
def test_web_first_then_mcp_is_the_same_user(idp: Idp) -> None:
    user = idp.login(Client(), "sub-1", "a@example.test")
    assert rpc("tools/list", token=idp.token("sub-1")).status_code == 200
    assert FederatedSubject.objects.get().user == user
    assert User.objects.count() == 1
    # 두 길의 발급자 문자열은 끝 `/` 까지 같다.
    assert _issuers() == (settings.TEST_ISSUER, settings.TEST_ISSUER)


@pytest.mark.django_db
def test_mcp_first_then_web_is_the_same_user(idp: Idp) -> None:
    assert rpc("tools/list", token=idp.token("sub-1")).status_code == 200
    user = idp.login(Client(), "sub-1", "a@example.test")
    assert FederatedSubject.objects.get().user == user
    assert User.objects.count() == 1
    assert user.email == "a@example.test"


@pytest.mark.django_db
def test_same_email_or_same_sub_elsewhere_is_another_person() -> None:
    first = find_or_create_user("https://idp.example.test/", "sub-1", "a@example.test")
    other_sub = find_or_create_user("https://idp.example.test/", "sub-2", "a@example.test")
    other_issuer = find_or_create_user("https://other.example.test/", "sub-1", "a@example.test")
    no_slash = find_or_create_user("https://idp.example.test", "sub-1", "a@example.test")
    assert len({first.pk, other_sub.pk, other_issuer.pk, no_slash.pk}) == 4


@pytest.fixture
def both_creating() -> Generator[None]:
    """두 첫 요청이 모두 「사용자 없음」을 본 뒤에야 만들게 세운다."""
    barrier = threading.Barrier(2)

    def wait(sender: type[User], instance: User, **_: object) -> None:
        if instance.pk is None:
            barrier.wait(timeout=5)

    pre_save.connect(wait, sender=User, weak=False, dispatch_uid="both-creating")
    yield
    pre_save.disconnect(sender=User, dispatch_uid="both-creating")


@pytest.mark.django_db(transaction=True)
def test_simultaneous_first_requests_make_one_user(idp: Idp, both_creating: None) -> None:
    web = Client()
    query = idp.callback_query(web, "sub-1", "a@example.test")
    token = idp.token("sub-1")
    statuses: dict[str, int] = {}

    def run(name: str) -> None:
        try:
            if name == "web":
                response = web.get("/kit/auth/social/sandcorp/callback/", query)
            else:
                response = rpc("tools/list", token=token)
            statuses[name] = response.status_code
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(name,)) for name in ("web", "mcp")]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert statuses == {"web": 302, "mcp": 200}
    user = User.objects.get()
    assert ExternalIdentity.objects.get().user == user
    assert FederatedSubject.objects.get().user == user
