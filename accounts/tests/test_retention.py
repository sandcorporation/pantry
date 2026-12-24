"""감사·보안 기록은 1년만 남는다 — 워커(`kit_worker`)가 날마다 지운다."""

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.core.management import call_command
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.audit.record import record_change
from sandcorp_kit.audit.security import record_security
from sandcorp_kit.core.clock import FixedClock, use_clock
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.jobs.models import JobRun

SEOUL = ZoneInfo("Asia/Seoul")
TODAY = datetime(2026, 6, 10, 4, 0, tzinfo=SEOUL)  # 03:50 회차가 막 지난 때
YEAR = timedelta(days=365)


def _seed(name: str, at: datetime, tenant_id: str | None) -> None:
    """업무 변경 하나와 보안 기록 하나."""
    with use_clock(FixedClock(at)):
        record_change(
            f"{name}.change",
            target_type="seed",
            target_id="1",
            changes={},
            tenant_id=tenant_id,
            global_row=tenant_id is None,
        )
        record_security(
            f"{name}.security",
            "insufficient_scope",
            tenant_id=tenant_id,
            global_row=tenant_id is None,
        )


def _work(at: datetime) -> None:
    with use_clock(FixedClock(at)):
        call_command("kit_worker", "--once", verbosity=0)


def _left() -> set[str]:
    seeded = AuditEvent.objects.filter(action__regex=r"\.(change|security)$")
    return set(seeded.values_list("action", flat=True))


def _both(*names: str) -> set[str]:
    return {f"{name}.{kind}" for name in names for kind in ("change", "security")}


@pytest.mark.django_db(transaction=True)
def test_worker_removes_rows_older_than_a_year(capsys: pytest.CaptureFixture[str]) -> None:
    home = Tenant.objects.create(slug="home", name="우리 집")
    gone = Tenant.objects.create(slug="gone", name="지운 집")
    homes = {"none": None, "home": home.pk, "gone": gone.pk}
    gone.delete()
    for name, tenant_id in homes.items():
        _seed(f"old-{name}", TODAY - YEAR - timedelta(hours=1), tenant_id)
        _seed(f"new-{name}", TODAY - YEAR + timedelta(hours=1), tenant_id)

    _work(TODAY)

    assert _left() == _both("new-none", "new-home", "new-gone")
    run = JobRun.objects.get(key="audit.events.purge")
    assert (run.status, run.output) == ("ok", "purged=6 broken=0")


@pytest.mark.django_db(transaction=True)
def test_worker_catches_up_after_a_missed_day_and_runs_once_a_day(
    capsys: pytest.CaptureFixture[str],
) -> None:
    _seed("day1", TODAY - YEAR + timedelta(hours=12), None)
    _seed("day2", TODAY - YEAR + timedelta(days=1, hours=12), None)
    _seed("young", TODAY, None)

    _work(TODAY)
    _work(TODAY + timedelta(hours=5))  # 배포로 워커가 다시 떠도 같은 날은 다시 돌지 않는다
    assert _left() == _both("day1", "day2", "young")
    assert JobRun.objects.filter(key="audit.events.purge").count() == 1

    _work(TODAY + timedelta(days=2))  # 하루를 건너뛰었다

    assert _left() == _both("young")
    assert JobRun.objects.filter(key="audit.events.purge").count() == 2
