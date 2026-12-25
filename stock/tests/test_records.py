"""해 먹은 기록·레시피·집 정보: 재고와 같은 묶음으로 저장하고 되돌린다."""

from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from django.contrib.auth.models import User
from django.test import Client
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.errors import NotPermitted
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, at_home, call, join, result
from stock import records, services
from stock.batches import HOME, RECIPE, UndoBlocked
from stock.models import Batch, CookLog, Recipe, StockItem

pytestmark = pytest.mark.django_db

AVOID = "못먹는것7q"


@pytest.fixture
def owner_user(idp: Idp) -> User:
    user = idp.login(Client(), "owner")
    create_home(user, "우리 집", 2)
    return user


@pytest.fixture
def family_user(idp: Idp, owner_user: User) -> User:
    user = idp.login(Client(), "family")
    join(user, Tenant.objects.get(), "family")
    return user


@pytest.fixture
def owner(owner_user: User) -> Iterator[Principal]:
    with at_home(owner_user) as principal:
        yield principal


def _save(principal: Principal, *changes: services.AnyChange) -> int:
    saved = services.apply_changes(principal, changes)
    assert saved.batch is not None
    return saved.batch


def _tofu() -> StockItem:
    return StockItem.objects.get(name="두부")


def _home(principal: Principal) -> dict[str, object]:
    return records.row_of(HOME, records.home_info(principal))


def _rejected(principal: Principal, *changes: services.AnyChange) -> list[tuple[str, str]]:
    with pytest.raises(services.ChangesRejected) as caught:
        services.apply_changes(principal, changes)
    return [(problem.name, problem.field) for problem in caught.value.problems]


def test_cooking_saves_the_record_and_the_used_stock_in_one_batch(owner: Principal) -> None:
    _save(owner, services.AddStock(name="두부", amount="count", count=Decimal(2), unit="모"))
    batches = Batch.objects.count()

    cooked = _save(
        owner,
        services.AddCook(menu=" 김치찌개 ", note="맛있었다"),
        services.UseStock(name="두부", count=Decimal(1)),
    )

    assert Batch.objects.count() == batches + 1
    log = CookLog.objects.get()
    assert (log.menu, log.note) == ("김치찌개", "맛있었다")
    assert log.cooked_on == localdate(clock.now())
    assert _tofu().count == 1
    services.undo(owner, cooked)
    assert not CookLog.objects.exists() and _tofu().count == 2


def test_the_day_of_a_record_is_the_korean_date(owner: Principal) -> None:
    # 한국 시간 12-02 00:30 = UTC 12-01 15:30.
    with clock.use_clock(clock.FixedClock(datetime(2026, 12, 1, 15, 30, tzinfo=UTC))):
        _save(owner, services.AddCook(menu="죽"))

    assert CookLog.objects.get().cooked_on.isoformat() == "2026-12-02"


def test_a_refused_use_saves_no_record(owner: Principal) -> None:
    with pytest.raises(services.ChangesConflict):
        services.apply_changes(
            owner, [services.AddCook(menu="찌개"), services.UseStock(name="두부", count=Decimal(1))]
        )

    assert not CookLog.objects.exists()


def test_a_record_is_edited_removed_and_listed_newest_first(owner: Principal) -> None:
    today = localdate(clock.now())
    _save(owner, services.AddCook(menu="된장찌개", cooked_on=today.replace(day=1)))
    _save(owner, services.AddCook(menu="죽"))
    assert [c.menu for c in records.list_cooked(owner)] == ["죽", "된장찌개"]
    assert [c.menu for c in records.list_cooked(owner, since=today)] == ["죽"]
    log = CookLog.objects.get(menu="죽")

    edited = _save(owner, services.UpdateCook(str(log.pk), 1, note="싱거웠다"))
    _save(owner, services.RemoveCook(str(log.pk), 2))

    assert [c.menu for c in records.list_cooked(owner)] == ["된장찌개"]
    with pytest.raises(UndoBlocked):
        services.undo(owner, edited)


def test_a_recipe_keeps_the_order_and_is_edited_and_removed(owner: Principal) -> None:
    kimchi = services.Ingredient("김치", "1/4포기")
    tofu = services.Ingredient("두부", "1모")
    _save(owner, services.AddRecipe("김치찌개", 2, [kimchi, tofu], ["볶는다", " ", "끓인다"]))
    recipe = records.list_recipes(owner)[0]
    assert records.get_recipe(owner, recipe.pk).steps == ["볶는다", "끓인다"]
    assert [line["name"] for line in recipe.ingredients] == ["김치", "두부"]

    _save(owner, services.UpdateRecipe(str(recipe.pk), 1, servings=3, ingredients=[tofu, kimchi]))
    removed = _save(owner, services.RemoveRecipe(str(recipe.pk), 2))
    assert not Recipe.objects.exists()

    services.undo(owner, removed)
    restored = Recipe.objects.get()
    assert (restored.pk, restored.servings) == (recipe.pk, 3)
    assert [line["name"] for line in restored.ingredients] == ["두부", "김치"]
    assert restored.steps == ["볶는다", "끓인다"]


def test_an_edit_of_an_old_recipe_is_refused_with_the_current_one(owner: Principal) -> None:
    _save(owner, services.AddRecipe("찌개", 2, steps=["끓인다"]))
    recipe = Recipe.objects.get()
    _save(owner, services.UpdateRecipe(str(recipe.pk), 1, name="두부찌개"))

    with pytest.raises(services.ChangesConflict) as caught:
        services.apply_changes(owner, [services.UpdateRecipe(str(recipe.pk), 1, servings=4)])

    (problem,) = caught.value.problems
    assert problem.field == "version"
    assert problem.rows == (records.row_of(RECIPE, Recipe.objects.get()),)
    assert Recipe.objects.get().servings == 2


def test_the_same_values_change_nothing(owner: Principal) -> None:
    _save(owner, services.AddRecipe("찌개", 2))
    recipe = Recipe.objects.get()

    saved = services.apply_changes(
        owner,
        [services.UpdateRecipe(str(recipe.pk), 1, name="찌개"), services.UpdateHome(1, people=2)],
    )

    assert saved.batch is None and Recipe.objects.get().version == 1


def test_wrong_values_are_refused_without_quoting_them(owner: Principal) -> None:
    assert _rejected(
        owner,
        services.AddCook(menu=" "),
        services.AddRecipe("", 0, [services.Ingredient("")]),
    ) == [("", "menu"), ("", "name"), ("", "servings"), ("", "ingredients")]

    with pytest.raises(services.ChangesRejected) as caught:
        services.apply_changes(owner, [services.UpdateHome(1, cannot_eat=[AVOID * 10])])
    assert AVOID not in f"{caught.value} {caught.value.fields}"


def test_the_owner_changes_the_home_and_undoes_it(owner: Principal) -> None:
    before = _home(owner)

    batch = _save(
        owner,
        services.UpdateHome(
            1,
            name="새 집",
            people=3,
            cannot_eat=["새우", " ", "새우"],
            dislikes=["가지"],
            tools=["인덕션"],
        ),
    )

    after = _home(owner)
    assert (after["name"], after["people"], after["cannot_eat"]) == ("새 집", 3, ["새우"])
    assert Tenant.objects.get().name == "새 집"
    assert "people" not in Tenant.objects.get().settings
    services.undo(owner, batch)
    assert _home(owner) == {**before, "version": 3}
    assert Tenant.objects.get().name == "우리 집"


def test_family_reads_but_neither_changes_nor_undoes_the_home(
    owner_user: User, family_user: User, caplog: pytest.LogCaptureFixture
) -> None:
    with at_home(owner_user) as owner:
        batch = _save(
            owner, services.UpdateHome(1, cannot_eat=[AVOID]), services.AddCook(menu="죽")
        )

    with at_home(family_user) as family:
        assert records.home_info(family).cannot_eat == [AVOID]
        with pytest.raises(NotPermitted, match="집주인만 고칩니다"):
            services.apply_changes(family, [services.UpdateHome(2, people=5)])
        with pytest.raises(NotPermitted, match="집주인만 되돌립니다"):
            services.undo(family, batch)
        assert records.home_info(family).cannot_eat == [AVOID]
        assert records.home_info(family).people == 2
        assert CookLog.objects.exists()
        assert Batch.objects.count() == 1

    with at_home(owner_user) as owner, pytest.raises(services.ChangesConflict):
        services.apply_changes(owner, [services.UpdateHome(1, cannot_eat=["x"])])
    assert AVOID not in caplog.text


def test_mcp_undoes_a_batch_with_records_and_keeps_family_off_the_home(
    idp: Idp, owner_user: User, family_user: User
) -> None:
    with at_home(owner_user) as owner:
        cooked = _save(owner, services.AddCook(menu="죽"), services.AddRecipe("죽", 1))
        home = _save(owner, services.UpdateHome(1, people=4))

    refused = call(idp.token("family"), "undo_change", {"batch": home}).json()["result"]
    undone = result(call(idp.token("family"), "undo_change", {"batch": cooked}))

    assert refused["isError"] and "집주인만" in refused["content"][0]["text"]
    assert sorted(change["target"] for change in undone["changes"]) == ["cook", "recipe"]
    seen = result(call(idp.token("owner"), "get_pantry"))["home"]
    assert (seen["name"], seen["people"]) == ("우리 집", 4)
