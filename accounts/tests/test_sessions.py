"""만료된 웹 세션은 날마다 지운다."""

from datetime import timedelta

import pytest
from django.contrib.sessions.models import Session
from sandcorp_kit.core.clock import now
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.jobs.runner import run_now

from config.tests.support import Idp, open_home

JOB = "accounts.sessions.purge"


@pytest.mark.django_db
def test_expired_sessions_are_removed_and_live_ones_stay_signed_in(idp: Idp) -> None:
    _, live = open_home(idp, "live", "우리 집")
    _, stale = open_home(idp, "stale", "남의 집")
    expired = Session.objects.filter(session_key=stale.session.session_key)
    expired.update(expire_date=now() - timedelta(seconds=1))

    first = run_now(JOB, "test")

    assert first.status == "ok"
    assert [s.session_key for s in Session.objects.all()] == [live.session.session_key]
    assert "우리 집" in live.get("/").content.decode()

    JobRun.objects.filter(key=JOB).delete()  # 다음 날의 회차
    again = run_now(JOB, "test")

    assert again.status == "ok"
    assert Session.objects.count() == 1
    assert "우리 집" in live.get("/").content.decode()
