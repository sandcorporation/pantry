"""식단 요리의 완료(명세 규칙 13–17, S6–S9, S11, S16, S24). 셈의 조합은 `test_cuts.py`."""

from collections.abc import Iterator
from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils.timezone import localdate
from pytest_django import DjangoAssertNumQueries
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InsufficientScope, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, at_home, join
from stock import completion, services
from stock.batches import COOK, MEAL, RECIPE, Saved, UndoBlocked
from stock.cuts import ExtraUsed, Lacked, LineUsed
from stock.models import Batch, CookLog, Meal, Recipe, StockItem

pytestmark = pytest.mark.django_db


@pytest.fixture
def owner_user(idp: Idp) -> User:
    user = idp.login(Client(), "owner")
    create_home(user, "우리 집", 2)
    return user


@pytest.fixture
def owner(owner_user: User) -> Iterator[Principal]:
    with at_home(owner_user) as principal:
        yield principal


def _save(principal: Principal, *changes: services.AnyChange) -> Saved:
    saved = services.apply_changes(principal, changes)
    assert saved.batch is not None
    return saved


def _id(saved: Saved, target: str = MEAL.key) -> str:
    return str(next(change.id for change in saved.changes if change.target == target))


def _refused(principal: Principal, *changes: services.AnyChange) -> list[tuple[str, str]]:
    with pytest.raises((services.ChangesRejected, services.ChangesConflict)) as caught:
        services.apply_changes(principal, changes)
    error = caught.value
    assert isinstance(error, services.ChangesRejected | services.ChangesConflict)
    return [(problem.field, problem.reason) for problem in error.problems]


def _counted(name: str, count: int, unit: str) -> services.AddStock:
    return services.AddStock(name, amount="count", count=Decimal(count), unit=unit)


def _meal(principal: Principal, name: str, *uses: Any, **kwargs: Any) -> str:
    lines = [services.MealIngredient(use.name, "", use=use) for use in uses]
    return _id(_save(principal, services.AddMeal(name=name, ingredients=lines, **kwargs)))


def _tofu(count: int = 1) -> services.CountUse:
    return services.CountUse("두부", Decimal(count), "모")


def _complete(meal_id: str, **kwargs: Any) -> services.CompleteMeal:
    version = Meal.objects.get(pk=meal_id).version
    return services.CompleteMeal(meal_id, version, **kwargs)


def _held() -> list[tuple[str, str]]:
    return sorted((item.name, item.amount_text) for item in StockItem.objects.all())


def _state(meal_id: str) -> tuple[str, list[str]]:
    return Meal.objects.get(pk=meal_id).status, [cook.menu for cook in CookLog.objects.all()]


def _stew(principal: Principal) -> str:
    """S6 의 재고와 「두부찌개」."""
    _save(
        principal,
        _counted("두부", 2, "모"),
        services.AddStock("대파", amount="plenty"),
        _counted("계란", 10, "개"),
    )
    return _meal(principal, "두부찌개", _tofu(), services.StateUse("대파", "little"))


BEFORE = [("계란", "10개"), ("대파", "넉넉함"), ("두부", "2모")]
AFTER = [("계란", "10개"), ("대파", "조금"), ("두부", "1모")]


def _linked(principal: Principal, meal_id: str) -> None:
    """요리에서 기록을, 기록에서 요리를 찾는다."""
    meal = Meal.objects.get(pk=meal_id)
    cook = completion.cooks_of_meals(principal, [meal])[meal.pk]
    assert completion.meals_of_cooks(principal, [cook.pk]) == {cook.pk: meal}


def test_completing_cuts_the_stock_records_once_and_undoes_at_once(owner: Principal) -> None:
    meal_id = _stew(owner)
    other = _meal(owner, "계란말이", services.CountUse("계란", Decimal(3), "개"))

    done = _save(owner, _complete(meal_id))

    assert _held() == AFTER
    assert _state(meal_id) == ("done", ["두부찌개"])
    assert Meal.objects.get(pk=other).status == "left"
    assert done.lacked == ()
    assert all(item.used for item in StockItem.objects.exclude(name="계란"))
    _linked(owner, meal_id)

    undone = services.undo(owner, done.batch or 0)

    assert _held() == BEFORE
    assert _state(meal_id) == ("left", [])
    assert Meal.objects.get(pk=meal_id).cook_id is None

    redone = services.undo(owner, undone.batch or 0)
    assert _held() == AFTER
    assert _state(meal_id) == ("done", ["두부찌개"])
    _linked(owner, meal_id)

    services.undo(owner, redone.batch or 0)
    _save(owner, _complete(meal_id))
    assert _held() == AFTER
    assert _state(meal_id) == ("done", ["두부찌개"])
    _linked(owner, meal_id)


def test_using_all_of_it_records_once(owner: Principal) -> None:
    _save(owner, _counted("두부", 2, "모"))
    meal_id = _meal(owner, "두부조림", _tofu())

    _save(owner, _complete(meal_id, uses=[LineUsed(0, count=Decimal(2))]))

    assert _held() == [("두부", "0모")]
    assert _state(meal_id) == ("done", ["두부조림"])


def test_what_is_not_in_stock_is_named_and_does_not_block(owner: Principal) -> None:
    _save(owner, services.AddStock("두부", amount="none"))
    meal_id = _meal(owner, "두부찌개", _tofu())
    change = _complete(meal_id, extra=[ExtraUsed("파", count=Decimal(1))])

    first = services.apply_changes(owner, [change], request_key="k1")
    again = services.apply_changes(owner, [change], request_key="k1")

    lacked = (Lacked("두부", "absent"), Lacked("파", "absent"))
    assert (first.lacked, again.lacked, again.batch) == (lacked, lacked, first.batch)
    assert [line.reason for line in first.lacked] == ["재고에 없음", "재고에 없음"]
    assert completion.lacked_of(Meal.objects.get(pk=meal_id)) == list(lacked)
    assert _state(meal_id) == ("done", ["두부찌개"])
    assert services.undo(owner, first.batch or 0).lacked == ()


def test_leftovers_become_a_new_stock_row(owner: Principal) -> None:
    _save(owner, services.AddStock("카레", amount="none"))
    meal_id = _meal(owner, "카레", servings=4)

    done = _save(owner, _complete(meal_id, leftover=Decimal(2), note=" 맛있다 "))

    (left,) = StockItem.objects.all()
    assert (left.name, left.amount_text, left.place) == ("카레", "2인분", "냉장")
    assert (left.expires_on, left.bought_on) == (None, localdate(now()))
    assert CookLog.objects.get().note == "맛있다"

    services.undo(owner, done.batch or 0)
    assert _held() == [("카레", "없음")]


def test_the_stock_seen_at_confirming_must_still_be_there(owner: Principal) -> None:
    meal_id = _stew(owner)
    batches = Batch.objects.count()
    shown = completion.confirmation(owner, int(meal_id))
    assert [(cut.name, cut.before, cut.after) for cut in shown.cuts] == [
        ("두부", Decimal(2), Decimal(1)),
        ("대파", "plenty", "little"),
    ]
    assert (_held(), Batch.objects.count()) == (BEFORE, batches)

    _save(owner, services.UseStock("계란", count=Decimal(1)))
    assert completion.confirmation(owner, int(meal_id)).seen == shown.seen

    _save(owner, services.UseStock("두부", count=Decimal(1)))
    batches = Batch.objects.count()
    assert _refused(owner, _complete(meal_id, seen=shown.seen)) == [
        ("seen", "그사이 재고가 바뀌어 저장하지 않았습니다. 새 목록을 확인해 주세요.")
    ]
    assert (_state(meal_id), Batch.objects.count()) == (("left", []), batches)

    fresh = completion.confirmation(owner, int(meal_id))
    _save(owner, _complete(meal_id, seen=fresh.seen))
    # 이미 완료한 요리면 재고가 바뀐 것보다 그 답이 먼저다.
    assert _refused(owner, _complete(meal_id, seen=shown.seen)) == [
        ("status", "이미 완료한 요리입니다.")
    ]


def test_a_state_row_stays_one_row(owner: Principal) -> None:
    _save(owner, services.AddStock("대파", amount="plenty"))
    meal_id = _meal(owner, "파무침", services.StateUse("대파", "little"))

    _save(owner, _complete(meal_id))

    assert _held() == [("대파", "조금")]


@pytest.mark.parametrize(("planned", "cooked"), [(-3, -3), (0, 0), (3, 0), (None, 0)])
def test_the_cooked_day_is_the_past_meals_day_or_today(
    owner: Principal, planned: int | None, cooked: int
) -> None:
    today = localdate(now())
    day = None if planned is None else today + timedelta(days=planned)
    meal_id = _meal(owner, "국", planned_on=day)

    assert completion.confirmation(owner, int(meal_id)).cooked_on == today + timedelta(cooked)
    _save(owner, _complete(meal_id))

    assert CookLog.objects.get().cooked_on == today + timedelta(cooked)


def test_wrong_values_save_nothing(owner: Principal) -> None:
    _save(owner, _counted("두부", 2, "모"))
    meal_id = _meal(owner, "국", _tofu(), servings=2)
    change = _complete(
        meal_id,
        cooked_on=localdate(now()) + timedelta(1),
        leftover=Decimal(3),
        uses=[LineUsed(0, count=Decimal(-1)), LineUsed(1, count=Decimal(1))],
        extra=[ExtraUsed("파"), ExtraUsed("무", count=Decimal(1), left="none")],
    )

    assert _refused(owner, change) == [
        ("uses.0", "0 이상 적어 주세요."),
        ("uses.1", "그 줄의 재료가 없습니다."),
        ("extra.0", "쓴 개수나 남은 상태를 적어 주세요."),
        ("extra.1", "쓴 개수와 남은 상태 중 하나만 적어 주세요."),
        ("cooked_on", "오늘까지만 고를 수 있습니다."),
        ("leftover", "2인분 이하로 적어 주세요."),
    ]
    twice = [LineUsed(0, count=Decimal(1)), LineUsed(0, count=Decimal(1))]
    assert _refused(owner, _complete(meal_id, uses=twice)) == [
        ("uses.0", "같은 재료를 두 번 적었습니다.")
    ]
    assert (_held(), _state(meal_id)) == ([("두부", "2모")], ("left", []))


def test_undo_waits_for_a_later_change_of_the_same_stock(owner: Principal) -> None:
    meal_id = _stew(owner)
    done = _save(owner, _complete(meal_id))
    later = _save(owner, services.UseStock("두부", count=Decimal(1)))

    with pytest.raises(UndoBlocked) as caught:
        services.undo(owner, done.batch or 0)

    assert caught.value.batches == [later.batch]
    assert _state(meal_id) == ("done", ["두부찌개"])


def test_removing_the_record_removes_the_meal_with_it(owner: Principal) -> None:
    meal_id = _stew(owner)
    cook_id = _id(_save(owner, _complete(meal_id)), COOK.key)

    removed = _save(owner, services.RemoveCook(cook_id, 1))

    assert not Meal.objects.exists() and not CookLog.objects.exists()
    assert _held() == AFTER

    services.undo(owner, removed.batch or 0)
    assert _state(meal_id) == ("done", ["두부찌개"])
    _linked(owner, meal_id)


def test_a_completed_meal_is_saved_as_a_recipe(owner: Principal) -> None:
    meal_id = _stew(owner)
    _save(owner, _complete(meal_id))
    version = Meal.objects.get(pk=meal_id).version

    saved = _save(owner, services.SaveMealRecipe(meal_id, version, overwrite=False))

    recipe = Recipe.objects.get(pk=_id(saved, RECIPE.key))
    assert [line["name"] for line in recipe.ingredients] == ["두부", "대파"]


def test_finding_the_links_does_not_ask_per_row(
    owner: Principal, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for name in ("국", "탕"):
        _save(owner, _complete(_meal(owner, name)))
    done = list(Meal.objects.all())

    with django_assert_num_queries(2):
        cooks = completion.cooks_of_meals(owner, done)
        found = completion.meals_of_cooks(owner, [cook.pk for cook in cooks.values()])

    assert sorted(meal.name for meal in found.values()) == ["국", "탕"]


def test_a_reader_confirms_and_does_not_complete(idp: Idp, owner_user: User) -> None:
    reader = idp.login(Client(), "reader")
    join(reader, Tenant.objects.get(), "reader")
    with at_home(owner_user) as principal:
        meal_id = _meal(principal, "국")

    with at_home(reader) as principal:
        assert completion.confirmation(principal, int(meal_id)).cuts == ()
        with pytest.raises(InsufficientScope):
            services.apply_changes(principal, [services.CompleteMeal(meal_id, 1)])


def test_another_homes_meal_is_the_same_as_no_meal(idp: Idp, owner_user: User) -> None:
    with at_home(owner_user) as principal:
        meal_id = _meal(principal, "국")
        cook_id = int(_id(_save(principal, _complete(meal_id)), COOK.key))
    other = idp.login(Client(), "other")
    create_home(other, "남의 집", 2)

    with at_home(other) as principal:
        with pytest.raises(NotFound):
            completion.confirmation(principal, int(meal_id))
        assert completion.meals_of_cooks(principal, [cook_id]) == {}
        assert _refused(principal, services.CompleteMeal(meal_id, 1)) == [
            ("id", "그 줄이 없습니다.")
        ]
