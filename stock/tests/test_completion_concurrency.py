"""PostgreSQL 두 연결: 두 사람이 같은 요리를 함께 확인한다(S15)."""

from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, at_home
from stock import services
from stock.batches import MEAL
from stock.models import CookLog, StockItem
from stock.tests.test_batches_concurrency import _as, _overlap, _rows

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def user(idp: Idp) -> User:
    user = idp.login(Client(), "sub-1")
    create_home(user, "우리 집", 2)
    return user


def test_completing_twice_at_once_cuts_once(user: User, monkeypatch: pytest.MonkeyPatch) -> None:
    with at_home(user) as principal:
        food = services.AddStock("두부", amount="count", count=Decimal(2), unit="모")
        use = services.CountUse("두부", Decimal(1), "모")
        line = services.MealIngredient("두부", "", use=use)
        meal = services.AddMeal(name="국", ingredients=[line])
        saved = services.apply_changes(principal, [food, meal])
    meal_id = next(change.id for change in saved.changes if change.target == MEAL.key)

    def complete(principal: Principal) -> list[str]:
        try:
            services.apply_changes(principal, [services.CompleteMeal(meal_id, 1)])
        except services.ChangesConflict as error:
            return [problem.reason for problem in error.problems]
        return []

    first, late = _overlap(monkeypatch, "commit", _as(user, complete), _as(user, complete))

    assert (first, late) == ([], ["이미 완료한 요리입니다."])
    assert _rows()["두부"].count == 1
    assert CookLog.unscoped(reason="시험: 저장된 기록").count() == 1
    assert StockItem.unscoped(reason="시험: 저장된 줄").count() == 1
