"""transactional 시험의 뒤처리: 이 앱의 보통 쓰기가 쓴 표만 비우는 길로 끝난다."""

import pytest
from sandcorp_kit.core.db_testing import assert_fast_teardown
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.perm.models import Role

from config.tests.support import Idp, at_home, open_home
from stock import services

pytestmark = pytest.mark.django_db(transaction=True)


def test_making_a_home_and_stocking_it_ends_in_the_fast_teardown(idp: Idp) -> None:
    # 행이 있는 전역 역할 표가 집 표를 외래 키로 가리킨다. 이 행이 없으면 `TRUNCATE … CASCADE` 로
    # 비워도 시험이 알아채지 못한다. 마이그레이션만 넣는 행(전역 운영 설정)은 앞 시험의 전체
    # flush 뒤에 되살아나지 않아 전제로 삼지 않는다.
    assert Role._meta.get_field("tenant").related_model is Tenant
    assert Role.objects.filter(tenant=None).exists()

    with assert_fast_teardown():
        # 로그인, 집·멤버십·집주인 역할, 재고 한 줄.
        owner, _ = open_home(idp, "owner", "우리 집")
        with at_home(owner) as principal:
            services.apply_changes(principal, [services.AddStock("두부")])
