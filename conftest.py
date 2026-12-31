"""시험 공통.

- 시험 본문(call)의 CPU 시간 한도: `TEST_CPU_LIMIT`(초, 기본 1.0, 0 이면 끔). CI 는 1.5.
  junit 속성 `cpu_seconds` 를 남긴다. 넘으면 한도를 올리지 말고 원인을 줄인다.
- 시험 마감: `TEST_DEADLINE`(에폭 초)이 지나면 남은 시험을 돌리지 않고 끝낸다 — 잡 한도에 잘리기
  전에 junit 을 남긴다.
- 시험은 바깥 네트워크에 나가지 않는다.
"""

import os
import resource
import time
from collections.abc import Generator
from typing import Any, cast

import pytest
from pytest_django import DjangoDbBlocker

from config.test_db_template import existing_template

# `transaction=True` 시험의 뒤처리는 키트가 한다 — 쓴 표만 비우고, 못 하면 전체 flush.
pytest_plugins = ["sandcorp_kit.core.db_testing"]

_CPU_LIMIT_SECONDS = float(os.environ.get("TEST_CPU_LIMIT", "1.0"))
_DEADLINE = float(os.environ.get("TEST_DEADLINE", "0"))
_spent_key = pytest.StashKey[float]()
_security_writes_seen = 0


def _cpu_seconds() -> float:
    children = resource.getrusage(resource.RUSAGE_CHILDREN)
    return time.process_time() + children.ru_utime + children.ru_stime


def pytest_runtest_setup(item: pytest.Item) -> None:
    if _DEADLINE and time.time() > _DEADLINE:  # noqa: TID251 — 벽시계 마감
        pytest.exit("시험 마감(TEST_DEADLINE)을 넘겼다 — 느린 시험을 줄인다", returncode=1)


@pytest.hookimpl(wrapper=True)
def pytest_runtest_call(item: pytest.Item) -> Generator[None]:
    started = _cpu_seconds()
    try:
        return (yield)
    finally:
        item.stash[_spent_key] = _cpu_seconds() - started


@pytest.hookimpl(wrapper=True)
def pytest_runtest_makereport(
    item: pytest.Item, call: pytest.CallInfo[None]
) -> Generator[None, pytest.TestReport, pytest.TestReport]:
    report = yield
    spent = item.stash.get(_spent_key, None)
    if report.when == "call" and spent is not None:
        item.user_properties.append(("cpu_seconds", round(spent, 3)))
        report.user_properties.append(("cpu_seconds", round(spent, 3)))
        if _CPU_LIMIT_SECONDS > 0 and spent > _CPU_LIMIT_SECONDS and report.passed:
            report.outcome = "failed"
            report.longrepr = (
                f"시험 본문이 CPU {spent:.2f}초를 썼다 — 한도 {_CPU_LIMIT_SECONDS:g}초"
                " (TEST_CPU_LIMIT). 원인을 찾아 줄인다; 한도를 늘리지 않는다."
            )
    return report


@pytest.fixture(scope="session", autouse=True)
def _preload_urlconf() -> None:
    """첫 요청의 URLconf·스키마 구성 비용을 어느 시험도 혼자 내지 않게 미리 치른다."""
    from django.urls import get_resolver

    _ = get_resolver().url_patterns


def _no_outside(host: str, port: int) -> list[str]:
    raise OSError(f"시험은 바깥에 나가지 않는다: {host}:{port}")


@pytest.fixture(scope="session", autouse=True)
def _offline() -> Generator[None]:
    import functools

    from sandcorp_kit.core.outbound import transport
    from sandcorp_kit.core.outbound.wire import Network

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(transport, "Network", functools.partial(Network, resolver=_no_outside))
        yield


@pytest.fixture(autouse=True)
def _isolated_kit() -> Generator[None]:
    """시험마다 키트 등록부·어댑터(메모리 저장소 포함)를 새로 만든다."""
    from sandcorp_kit.core.ext.testing import isolated

    with isolated():
        yield


@pytest.fixture(autouse=True)
def _forget_security_log(django_db_blocker: DjangoDbBlocker) -> Generator[None]:
    """보안 기록은 별도 연결로 커밋돼 롤백 뒤에도 남는다 — 쓴 시험이 끝날 때 지운다.
    다음 시험의 준비에서 지우면 그 삭제가 다음 transactional 시험의 쓰기로 잡힌다."""
    global _security_writes_seen
    from sandcorp_kit.audit.security import separate_writes
    from sandcorp_kit.audit.testing import forget_committed_security_log

    yield
    if separate_writes() == _security_writes_seen:
        return
    with django_db_blocker.unblock():
        forget_committed_security_log()
    _security_writes_seen = separate_writes()


@pytest.fixture(scope="session")
def django_db_modify_db_settings(django_db_modify_db_settings_parallel_suffix: None) -> None:
    """`make db` 가 만든 템플릿이 있으면 시험 DB 를 복제한다. CI 는 `TEST_DB_TEMPLATE` 로 준다.
    시험 DB 를 만들기 직전에만 불려, DB 를 안 쓰는 시험은 DB 에 붙지 않는다."""
    from django.conf import settings

    if os.environ.get("TEST_DB_TEMPLATE") or os.environ.get("CI"):
        return
    database = cast("dict[str, Any]", settings.DATABASES["default"])
    if template := existing_template(database):
        database.setdefault("TEST", {})["TEMPLATE"] = template


@pytest.fixture
def idp() -> Generator[Any]:
    """가짜 인증 서버를 바깥 호출 자리에 꽂는다."""
    from sandcorp_kit.auth.discovery import clear_discovery_cache
    from sandcorp_kit.auth.jwks import clear_jwks_caches
    from sandcorp_kit.auth.outbound import use_network

    from config.tests.support import Idp

    clear_jwks_caches()
    clear_discovery_cache()
    fake = Idp()
    with use_network(fake.web.network):
        yield fake
    clear_jwks_caches()
    clear_discovery_cache()
