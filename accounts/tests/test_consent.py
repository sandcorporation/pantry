"""동의한 때와 두 문서의 게시일. 저장하지 못하면 집도 멤버십도 없다."""

from collections.abc import Generator
from datetime import date

import pytest
from django.apps import apps
from django.core.exceptions import ImproperlyConfigured
from django.db.models.signals import pre_save
from django.test import Client, override_settings
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.models import Membership, Tenant

from accounts import homes, invites
from accounts.identity import find_or_create_user
from accounts.models import Consent
from config.tests.support import at_home, web_principal

ISSUER = "https://idp.example.test/"


@pytest.mark.django_db
def test_making_a_home_and_accepting_store_the_consent_of_each_person() -> None:
    clock = FixedClock(now())
    owner, guest = (find_or_create_user(ISSUER, sub) for sub in ("owner", "guest"))
    web = Client()
    with use_clock(clock):
        web.force_login(owner)
        web.post("/home/", {"name": "우리 집", "people": "2"})
        with at_home(owner) as principal:
            token = invites.create(principal).token
        with override_settings(TERMS_DATE="2026-02-01"):
            invites.accept(web_principal(guest), token)

    rows = [
        (c.user_id, c.agreed_at, c.terms_published_on, c.privacy_published_on)
        for c in Consent.objects.order_by("pk")
    ]
    assert rows == [
        (owner.pk, clock.now(), date(2026, 1, 3), date(2026, 1, 2)),
        (guest.pk, clock.now(), date(2026, 2, 1), date(2026, 1, 2)),
    ]


@pytest.fixture
def consent_cannot_be_saved() -> Generator[None]:
    def fail(**_: object) -> None:
        raise RuntimeError("동의를 저장하지 못한다")

    pre_save.connect(fail, sender=Consent, weak=False, dispatch_uid="no-consent")
    yield
    pre_save.disconnect(sender=Consent, dispatch_uid="no-consent")


@pytest.mark.django_db
def test_without_consent_there_is_no_home(consent_cannot_be_saved: None) -> None:
    user = find_or_create_user(ISSUER, "owner")

    with pytest.raises(RuntimeError):
        homes.create_home(user, "우리 집", 2)

    assert not Tenant.objects.exists() and not Membership.objects.exists()


@pytest.mark.django_db
def test_without_consent_there_is_no_membership(request: pytest.FixtureRequest) -> None:
    owner, guest = (find_or_create_user(ISSUER, sub) for sub in ("owner", "guest"))
    homes.create_home(owner, "우리 집", 2)
    with at_home(owner) as principal:
        token = invites.create(principal).token
    request.getfixturevalue("consent_cannot_be_saved")

    with pytest.raises(RuntimeError):
        invites.accept(web_principal(guest), token)

    assert not Membership.objects.filter(user=guest).exists()
    with at_home(owner) as principal:
        assert len(invites.pending(principal)) == 1


@pytest.mark.parametrize(
    ("name", "value"),
    [
        ("TERMS_URL", ""),
        ("PRIVACY_URL", ""),
        ("TERMS_DATE", ""),
        ("PRIVACY_DATE", "2026.01.02"),
        ("PRIVACY_DATE", "20260102"),
        ("TERMS_DATE", "2026-02-30"),
    ],
)
def test_the_app_does_not_start_without_the_documents(name: str, value: str) -> None:
    with override_settings(**{name: value}), pytest.raises(ImproperlyConfigured, match=name):
        apps.get_app_config("accounts").ready()
