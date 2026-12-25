"""이용약관·개인정보처리방침의 주소와 게시일, 그리고 동의 저장."""

import re
from datetime import date

from django.conf import settings
from django.core.exceptions import ImproperlyConfigured
from sandcorp_kit.core.clock import now

_DATE = re.compile(r"\d{4}-\d{2}-\d{2}")


def _published_on(name: str) -> date:
    value = str(getattr(settings, name))
    if _DATE.fullmatch(value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ImproperlyConfigured(f"{name}: 문서 게시일을 YYYY-MM-DD 로 적는다")


def check() -> None:
    """시작할 때 부른다. 주소가 비었거나 게시일이 날짜가 아니면 설정 오류."""
    for name in ("TERMS_URL", "PRIVACY_URL"):
        if not getattr(settings, name):
            raise ImproperlyConfigured(f"{name}: 문서 주소가 비었다")
    for name in ("TERMS_DATE", "PRIVACY_DATE"):
        _published_on(name)


def record_consent(user_id: int | str) -> None:
    """지금 게시된 두 문서에 동의했다. 동의를 받는 일(집 만들기·초대 받기)과 같은 트랜잭션에서."""
    from accounts.models import Consent

    Consent.objects.create(
        user_id=user_id,
        agreed_at=now(),
        terms_published_on=_published_on("TERMS_DATE"),
        privacy_published_on=_published_on("PRIVACY_DATE"),
    )
