"""화면에 보일 사람 이름. 기록의 「누가」와 구성원 목록은 이 함수를 지난다."""

from django.contrib.auth.models import User

GONE = "탈퇴한 구성원"


def member_name(user: User | None) -> str:
    """탈퇴한 사람의 기록은 「누가」가 비어 있다. 같은 집 사람에게만 보이는 이름이다(메일 포함)."""
    if user is None:
        return GONE
    return user.get_full_name().strip() or user.email or "구성원"
