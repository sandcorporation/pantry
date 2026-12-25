"""알림 받기: 서명·시각·비밀값, 한 번만 처리, 실패하면 다시 받기, 기록 보관."""

import json
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth.models import User
from django.core.management import call_command
from django.test import Client
from django.test.utils import override_settings
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.jobs.models import JobRun

from accounts import departure
from accounts.identity import find_or_create_user, username_for
from accounts.models import Departed, WebhookReceipt
from config.tests.support import Idp, notify, open_home, post_notice, signature

SUB = "subject-raw-9b41e7"
EMAIL = "leaving-person-4k@example.test"
AT = datetime(2026, 6, 10, 4, 0, tzinfo=ZoneInfo("Asia/Seoul"))
SENT = int(AT.timestamp())
BODY = json.dumps({"id": "01NOTICE", "type": "user.deleted", "sub": SUB}).encode()


def _known(sub: str = SUB) -> bool:
    return User.objects.filter(username=username_for("https://idp.example.test/", sub)).exists()


@pytest.fixture
def person(idp: Idp) -> Client:
    return open_home(idp, SUB, "우리 집", EMAIL)[1]


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("body", "signed", "status"),
    [
        (BODY, signature(BODY, at=SENT, secret="another-secret"), 401),
        (BODY.replace(b"01NOTICE", b"01OTHER!"), signature(BODY, at=SENT), 401),
        (BODY, f"t={SENT},v1=서명", 401),
        (BODY, signature(BODY, at=SENT - 301), 400),
        (BODY, signature(BODY, at=SENT + 301), 400),
        (BODY, None, 400),
        (BODY, f"t=지금,v1={'0' * 64}", 400),
        (BODY, f"t={'9' * 5000},v1={'0' * 64}", 400),
    ],
)
def test_a_bad_signature_or_an_old_notice_changes_nothing(
    person: Client, body: bytes, signed: str | None, status: int
) -> None:
    with use_clock(FixedClock(AT)):
        response = post_notice(body, signed)

    assert (response.status_code, response.content) == (status, b"")
    assert _known() and not WebhookReceipt.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("age", [-300, 0, 300])
def test_a_notice_within_five_minutes_is_taken(person: Client, age: int) -> None:
    with use_clock(FixedClock(AT)):
        response = post_notice(BODY, signature(BODY, at=SENT - age))

    assert response.status_code == 204
    assert not _known()


@pytest.mark.django_db
def test_without_a_secret_every_notice_is_refused(person: Client) -> None:
    with override_settings(AUTH_WEBHOOK_SECRET=""):
        unsigned = post_notice(BODY, None)
        empty_key = post_notice(BODY, signature(BODY, secret=""))
        junk = post_notice(b"junk", "junk")

    assert [r.status_code for r in (unsigned, empty_key, junk)] == [503, 503, 503]
    assert _known() and not WebhookReceipt.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b"\xff\xfe",
        b"[]",
        b'{"type": "user.deleted"}',
        b'{"id": "1"}',
        b'{"id": "1", "type": "user.deleted"}',
        b'{"id": "1", "type": "user.merged", "from_sub": "a"}',
        json.dumps({"id": "x" * 101, "type": "user.deleted", "sub": "a"}).encode(),
    ],
)
def test_a_signed_notice_that_is_not_an_event_is_refused(person: Client, body: bytes) -> None:
    assert post_notice(body, signature(body)).status_code == 400
    assert _known() and not WebhookReceipt.objects.exists()


@pytest.mark.django_db
def test_an_unknown_person_or_kind_succeeds_and_changes_nothing(person: Client) -> None:
    before = (User.objects.count(), Tenant.objects.count(), Membership.objects.count())

    assert notify("user.deleted", sub="nobody") == 204
    assert notify("user.renamed", sub=SUB) == 204
    assert notify("user.merged", from_sub="nobody", to_sub=SUB) == 204

    assert (User.objects.count(), Tenant.objects.count(), Membership.objects.count()) == before
    assert _known()


@pytest.mark.django_db
def test_the_same_notice_again_is_handled_once(person: Client) -> None:
    assert notify("user.deleted", event_id="01SAME", sub=SUB) == 204
    # 그 뒤에 같은 이름의 사용자가 있어도 같은 번호는 다시 처리하지 않는다.
    find_or_create_user("https://idp.example.test/", SUB)

    assert notify("user.deleted", event_id="01SAME", sub=SUB) == 204

    assert _known()
    assert WebhookReceipt.objects.count() == 1


@pytest.mark.django_db
def test_the_same_withdrawal_under_another_number_ends_the_same(person: Client) -> None:
    assert notify("user.deleted", sub=SUB) == 204
    after = (User.objects.count(), Tenant.objects.count(), Departed.objects.get().home)

    assert notify("user.deleted", sub=SUB) == 204

    assert (User.objects.count(), Tenant.objects.count(), Departed.objects.get().home) == after


@pytest.mark.django_db
def test_a_failed_notice_leaves_no_receipt_and_is_handled_when_sent_again(
    person: Client, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(user: User) -> None:
        raise RuntimeError(f"{SUB} {EMAIL}")

    homes = Tenant.objects.count()
    monkeypatch.setattr(departure, "erase", broken)
    assert notify("user.deleted", event_id="01RETRY", sub=SUB) == 500

    assert _known() and Tenant.objects.count() == homes
    assert not WebhookReceipt.objects.exists() and not Departed.objects.exists()
    assert "RuntimeError" in caplog.text
    assert SUB not in caplog.text and EMAIL not in caplog.text

    monkeypatch.undo()
    assert notify("user.deleted", event_id="01RETRY", sub=SUB) == 204
    assert not _known()


@pytest.mark.django_db
def test_notices_leave_no_address_or_subject_behind(
    person: Client, caplog: pytest.LogCaptureFixture
) -> None:
    assert notify("user.merged", from_sub=SUB, to_sub="subject-raw-survivor") == 204
    assert notify("user.deleted", sub="subject-raw-survivor") == 204

    kept = [
        *AuditEvent.objects.values(),
        *Departed.objects.values(),
        *WebhookReceipt.objects.values(),
    ]
    text = json.dumps(kept, default=str, ensure_ascii=False) + caplog.text
    for secret in (SUB, "subject-raw-survivor", EMAIL):
        assert secret not in text


def _work(at: datetime) -> None:
    with use_clock(FixedClock(at)):
        call_command("kit_worker", "--once", verbosity=0)


@pytest.mark.django_db(transaction=True)
def test_worker_forgets_notices_after_a_week(capsys: pytest.CaptureFixture[str]) -> None:
    week = timedelta(days=7)
    for name, age in (("old", week + timedelta(hours=1)), ("new", week - timedelta(hours=1))):
        WebhookReceipt.objects.create(event_id=name, received_at=AT - age)
        Departed.objects.create(account=name, departed_at=AT - age)

    _work(AT)

    assert list(WebhookReceipt.objects.values_list("event_id", flat=True)) == ["new"]
    assert list(Departed.objects.values_list("account", flat=True)) == ["new"]
    run = JobRun.objects.get(key="accounts.webhooks.purge")
    assert (run.status, run.output) == ("ok", "purged=2")
