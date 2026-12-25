"""합치기로 사람 없이 남은 집은 30일 뒤에 자료째 지운다."""

from datetime import datetime, timedelta

import pytest
from django.contrib.auth.models import User
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.jobs.models import JobRun
from sandcorp_kit.jobs.runner import run_now

from accounts import deletion, homes
from accounts.models import EmptyHome
from accounts.tests.test_deletion import _home_with_everything, _rows
from config.tests.support import Idp, at_home, join, notify, open_home

JOB = "accounts.homes.purge_empty"
DAY = timedelta(days=1)


def _leave_empty(idp: Idp, sub: str, name: str) -> Tenant:
    """표마다 행이 있는 집을 만든 뒤, 집주인이 다른 집의 계정으로 합쳐진다."""
    owner, family = _home_with_everything(idp, sub, name)
    with at_home(owner) as principal:
        homes.remove_member(principal, Membership.objects.get(user=family).pk)
    open_home(idp, f"{sub}-heir", f"{name} 다음")
    assert notify("user.merged", from_sub=sub, to_sub=f"{sub}-heir") == 204
    return Tenant.objects.get(name=name)


def _work(at: datetime) -> JobRun:
    with use_clock(FixedClock(at)):
        return run_now(JOB, "test")


def _exists(tenant: Tenant) -> bool:
    return Tenant.objects.filter(pk=tenant.pk).exists()


@pytest.mark.django_db
def test_an_empty_home_is_removed_with_its_data_after_thirty_days(idp: Idp) -> None:
    start = now()
    gone = _leave_empty(idp, "old", "옛 집")
    _home_with_everything(idp, "other", "남의 집")
    theirs = Tenant.objects.get(name="남의 집")
    kept = _rows(theirs)
    filled = _rows(gone)
    audited = AuditEvent.objects.filter(tenant_id=gone.pk).count()

    early = _work(start + 29 * DAY)

    assert (early.status, early.output) == ("ok", "purged=0")
    assert _rows(gone) == filled and filled["stock.StockItem"] and filled["stock.Change"]

    due = _work(now() + 30 * DAY)

    assert (due.status, due.output) == ("ok", "purged=1")
    assert not _exists(gone)
    assert set(_rows(gone).values()) == {0}
    assert _rows(theirs) == kept
    assert AuditEvent.objects.filter(tenant_id=gone.pk).count() > audited
    assert AuditEvent.objects.filter(tenant_id=gone.pk, action="home.deleted").count() == 1

    again = _work(now() + 31 * DAY)

    assert (again.status, again.output) == ("ok", "purged=0")
    assert _rows(theirs) == kept


@pytest.mark.django_db
def test_a_home_with_a_member_is_kept_and_no_longer_marked(idp: Idp) -> None:
    home = _leave_empty(idp, "old", "옛 집")
    newcomer = User.objects.create(username="newcomer")
    with with_tenant(home):
        join(newcomer, home, "owner")
    before = _rows(home)

    run = _work(now() + 31 * DAY)

    assert (run.status, run.output) == ("ok", "purged=0")
    assert _rows(home) == {**before, "accounts.EmptyHome": 0}


@pytest.mark.django_db
def test_an_unmarked_home_without_members_is_left_alone() -> None:
    home = Tenant.objects.create(slug="nobody", name="빈 집")

    run = _work(now() + 365 * DAY)

    assert (run.status, run.output) == ("ok", "purged=0")
    assert _exists(home)


@pytest.mark.django_db
def test_one_home_that_fails_does_not_stop_the_others_and_fails_the_job(
    idp: Idp, monkeypatch: pytest.MonkeyPatch
) -> None:
    stuck = _leave_empty(idp, "old", "안 지워지는 집")
    gone = _leave_empty(idp, "second", "지워지는 집")
    before = _rows(stuck)
    delete = deletion.delete_home

    def _fail_late(principal: Principal, name: str) -> None:
        delete(principal, name)
        if name == stuck.name:
            raise RuntimeError("지우다 끊김")

    monkeypatch.setattr(deletion, "delete_home", _fail_late)

    run = _work(now() + 31 * DAY)

    assert run.status == "failed"
    assert stuck.pk in run.error and gone.pk not in run.error
    assert not _exists(gone)
    assert _exists(stuck) and _rows(stuck) == before
    assert list(EmptyHome.objects.values_list("tenant_id", flat=True)) == [stuck.pk]
