"""식단 요리: 넣기·고치기·지우기·레시피로 저장(명세 규칙 1~4, 18, 19)."""

from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client
from pytest_django import DjangoAssertNumQueries
from sandcorp_kit.core.errors import InsufficientScope, NotFound
from sandcorp_kit.core.models import Tenant
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home
from config.tests.support import Idp, at_home, join
from stock import history, meals, services
from stock.batches import MEAL, RECIPE, Saved, UndoBlocked
from stock.models import Batch, Meal, Recipe

pytestmark = pytest.mark.django_db

DAY = date(2026, 1, 4)
CHANGED_RECIPE = (
    "식단에 넣은 뒤 이 레시피가 바뀌었습니다. 바꾸면 지금 레시피의 내용이 이 요리의 내용이 됩니다."
)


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


def _id(saved: Saved, target: str = "meal") -> str:
    return str(next(change.id for change in saved.changes if change.target == target))


def _meal(meal_id: str) -> Meal:
    return Meal.objects.get(pk=meal_id)


def _refused(principal: Principal, *changes: services.AnyChange) -> list[tuple[str, str]]:
    with pytest.raises((services.ChangesRejected, services.ChangesConflict)) as caught:
        services.apply_changes(principal, changes)
    error = caught.value
    assert isinstance(error, services.ChangesRejected | services.ChangesConflict)
    return [(problem.field, problem.reason) for problem in error.problems]


def _line(name: str, amount: str, use: services.Use | None = None, **kwargs: Any) -> Any:
    return services.MealIngredient(name, amount, use=use, **kwargs)


def _tofu(count: str = "1", unit: str = "모") -> services.CountUse:
    return services.CountUse("두부", Decimal(count), unit)


def _uses(meal: Meal) -> list[dict[str, object]]:
    return [line["use"] for line in meal.ingredients]


def _amounts(meal: Meal) -> list[str]:
    return [line["amount"] for line in meal.ingredients]


def _recipe(principal: Principal, **kwargs: Any) -> Recipe:
    values: dict[str, Any] = {
        "name": "두부찌개",
        "servings": 3,
        "ingredients": [
            services.Ingredient("두부", "1모", kcal=240),
            services.Ingredient("소금", "약간"),
        ],
        "steps": [
            {"text": "썬다", "ingredients": [{"name": "두부", "amount": "1모"}]},
            {"text": "간한다", "ingredients": [{"name": "소금", "amount": "약간"}]},
        ],
        **kwargs,
    }
    return Recipe.objects.get(pk=_id(_save(principal, services.AddRecipe(**values)), RECIPE.key))


# ── 넣기 ─────────────────────────────────────────────────────────────────────


def test_importing_a_recipe_copies_it_and_the_two_then_go_their_own_way(
    owner: Principal,
) -> None:
    recipe = _recipe(owner, servings=2, steps=["글로 된 옛 순서"])

    meal_id = _id(_save(owner, services.AddMeal(recipe_id=recipe.pk)))

    meal = _meal(meal_id)
    assert (meal.name, meal.servings, meal.status) == ("두부찌개", 2, "left")
    assert (meal.recipe_id, meal.recipe_version) == (recipe.pk, 1)
    assert meal.steps == ["글로 된 옛 순서"]
    assert _amounts(meal) == ["1모", "약간"]
    assert [line.get("kcal") for line in meal.ingredients] == [240, None]

    _save(owner, services.UpdateRecipe(str(recipe.pk), 1, name="순두부찌개", steps=["새 순서"]))
    assert (_meal(meal_id).name, _meal(meal_id).steps) == ("두부찌개", ["글로 된 옛 순서"])
    _save(owner, services.UpdateMeal(meal_id, 1, name="국", ingredients=[_line("무", "1개")]))
    stored = Recipe.objects.get(pk=recipe.pk)
    assert (stored.name, [line["name"] for line in stored.ingredients]) == (
        "순두부찌개",
        ["두부", "소금"],
    )


def test_an_ai_imports_a_recipe_with_old_text_steps_and_sends_only_the_uses(
    owner: Principal,
) -> None:
    recipe = _recipe(owner, servings=2, steps=["글로 된 옛 순서"])
    sent = [
        services.MealIngredient("두부", use=_tofu("2")),
        services.MealIngredient("소금", use=services.NoUse()),
    ]

    saved = _save(
        owner, services.AddMeal(recipe_id=recipe.pk, servings=4, ingredients=sent, by_ai=True)
    )

    meal = _meal(_id(saved))
    assert _amounts(meal) == ["2모", "약간"]
    assert meal.ingredients[0]["kcal"] == 480
    assert _uses(meal) == [
        {"type": "count", "name": "두부", "count": "2", "unit": "모"},
        {"type": "none"},
    ]
    assert meal.steps == ["글로 된 옛 순서"]


def test_the_servings_start_at_the_people_of_the_home(owner: Principal) -> None:
    recipe = _recipe(owner)

    meal = _meal(_id(_save(owner, services.AddMeal(recipe_id=recipe.pk))))

    assert meal.servings == 2
    assert _amounts(meal) == ["0.67모", "약간"]
    assert meal.ingredients[0]["use"]["count"] == "0.67"


def test_importing_without_uses_takes_the_first_use_from_the_stock(owner: Principal) -> None:
    _save(owner, services.AddStock("두부", amount="count", count=Decimal(2), unit="팩"))
    recipe = _recipe(
        owner,
        servings=2,
        ingredients=[
            services.Ingredient("두부", "1모"),
            services.Ingredient("대파", "1대"),
            services.Ingredient("물", "500ml"),
        ],
        steps=[],
    )

    meal = _meal(_id(_save(owner, services.AddMeal(recipe_id=recipe.pk))))

    assert _uses(meal) == [
        {"type": "none"},
        {"type": "count", "name": "대파", "count": "1", "unit": "대"},
        {"type": "none"},
    ]


def test_an_ai_is_given_no_first_use(owner: Principal) -> None:
    saved = _save(
        owner,
        services.AddMeal(
            name="국",
            ingredients=[_line("두부", "1모", kcal=80)],
            steps=[{"text": "썬다", "method": "손질", "ingredients": [{"name": "두부"}]}],
            by_ai=True,
        ),
    )

    assert _uses(_meal(_id(saved))) == [{"type": "none"}]


def test_new_content_from_an_ai_is_checked_like_a_recipe(owner: Principal) -> None:
    change = services.AddMeal(
        name="국", ingredients=[_line("두부", "1모")], steps=["끓인다"], by_ai=True
    )

    fields = [field for field, _ in _refused(owner, change)]

    assert fields == ["ingredients", "steps"]
    assert not Meal.objects.exists()


def test_wrong_fields_of_a_new_meal_are_all_reported(owner: Principal) -> None:
    change = services.AddMeal(
        name=" ",
        servings=0,
        slot="야식",
        ingredients=[
            _line("두부", "1모", services.CountUse("두부", Decimal(0), "모")),
            _line("대파", "1대", services.StateUse("대파", "count")),
        ],
    )

    assert {field for field, _ in _refused(owner, change)} == {
        "name",
        "servings",
        "slot",
        "ingredients",
    }


def test_a_state_use_keeps_what_is_needed_to_buy_it(owner: Principal) -> None:
    use = services.StateUse(" 대파 ", "little", buy=True, place="냉장", keep_days=7)

    saved = _save(owner, services.AddMeal(name="국", ingredients=[_line("대파", "1대", use)]))

    assert _uses(_meal(_id(saved))) == [
        {
            "type": "state",
            "name": "대파",
            "left": "little",
            "buy": True,
            "place": "냉장",
            "keep_days": 7,
        }
    ]


# ── 인분 ─────────────────────────────────────────────────────────────────────


def test_servings_three_one_three_returns_the_first_values(owner: Principal) -> None:
    recipe = _recipe(owner)
    meal_id = _id(_save(owner, services.AddMeal(recipe_id=recipe.pk, servings=3)))
    first = _meal(meal_id)

    _save(owner, services.UpdateMeal(meal_id, 1, servings=1))

    small = _meal(meal_id)
    assert _amounts(small) == ["0.33모", "약간"]
    assert small.ingredients[0]["kcal"] == 80
    assert small.ingredients[0]["use"]["count"] == "0.33"
    assert small.steps[0]["ingredients"][0]["amount"] == "0.33모"

    _save(owner, services.UpdateMeal(meal_id, 2, servings=3))

    back = _meal(meal_id)
    assert (back.ingredients, back.steps) == (first.ingredients, first.steps)


def test_the_screen_sending_scaled_lines_keeps_what_was_written(owner: Principal) -> None:
    recipe = _recipe(owner)
    meal_id = _id(_save(owner, services.AddMeal(recipe_id=recipe.pk, servings=3)))
    first = _meal(meal_id)

    for version, servings, amount, count, kcal in (
        (1, 1, "0.33모", "0.33", 80),
        (2, 3, "1모", "1", 240),
    ):
        ingredients = [
            _line("두부", amount, _tofu(count), kcal=kcal),
            _line("소금", "약간", services.NoUse()),
        ]
        steps: list[object] = [
            {"text": "썬다", "ingredients": [{"name": "두부", "amount": amount}]},
            first.steps[1] | {"ingredients": [{"name": "소금", "amount": "약간"}]},
        ]
        _save(
            owner,
            services.UpdateMeal(
                meal_id, version, servings=servings, ingredients=ingredients, steps=steps
            ),
        )

    back = _meal(meal_id)
    assert (back.ingredients, back.steps) == (first.ingredients, first.steps)


def test_a_hand_edit_after_scaling_is_written_at_the_new_servings(owner: Principal) -> None:
    recipe = _recipe(owner)
    meal_id = _id(_save(owner, services.AddMeal(recipe_id=recipe.pk, servings=3)))

    _save(
        owner,
        services.UpdateMeal(meal_id, 1, servings=1, ingredients=[_line("두부", "1모", _tofu())]),
    )
    _save(owner, services.UpdateMeal(meal_id, 2, servings=3))

    meal = _meal(meal_id)
    assert _amounts(meal) == ["3모"]
    assert meal.ingredients[0]["use"]["count"] == "3"


# ── 양을 따라가는 개수 ────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("first", "sent", "expected"),
    [
        # 따로 고친 적이 없고 단위가 같다.
        (_tofu("1"), None, "2"),
        (_tofu("1"), _tofu("1"), "2"),
        # 이번에 따로 고쳤다.
        (_tofu("1"), _tofu("5"), "5"),
        (_tofu("1"), services.CountUse("두부", Decimal(1), "모", own=True), "1"),
        # 전에 따로 고쳤다.
        (_tofu("3"), None, "3"),
        (_tofu("3"), _tofu("3"), "3"),
        # 단위가 다르다.
        (_tofu("1", "팩"), None, "1"),
    ],
)
def test_changing_the_amount_moves_only_an_untouched_count(
    owner: Principal, first: services.CountUse, sent: services.CountUse | None, expected: str
) -> None:
    meal_id = _id(
        _save(owner, services.AddMeal(name="국", ingredients=[_line("두부", "1모", first)]))
    )

    _save(owner, services.UpdateMeal(meal_id, 1, ingredients=[_line("두부", "2모", sent)]))

    assert _meal(meal_id).ingredients[0]["use"]["count"] == expected


def test_a_count_an_ai_sends_is_kept(owner: Principal) -> None:
    meal_id = _id(
        _save(owner, services.AddMeal(name="국", ingredients=[_line("두부", "1모", _tofu())]))
    )

    _save(
        owner,
        services.UpdateMeal(
            meal_id,
            1,
            ingredients=[_line("두부", "2모", _tofu(), kcal=80)],
            steps=[{"text": "썬다", "method": "손질", "ingredients": [{"name": "두부"}]}],
            by_ai=True,
        ),
    )

    assert _meal(meal_id).ingredients[0]["use"]["count"] == "1"


# ── 날짜와 끼니, 100개 ────────────────────────────────────────────────────────


def test_a_slot_needs_a_date_and_anytime_clears_both(owner: Principal) -> None:
    assert [f for f, _ in _refused(owner, services.AddMeal(name="국", slot="저녁"))] == ["slot"]

    meal_id = _id(_save(owner, services.AddMeal(name="국", planned_on=DAY, slot="저녁")))
    assert [
        f for f, _ in _refused(owner, services.UpdateMeal(meal_id, 1, anytime=True, planned_on=DAY))
    ] == ["planned_on"]

    _save(owner, services.UpdateMeal(meal_id, 1, anytime=True))

    meal = _meal(meal_id)
    assert (meal.planned_on, meal.slot) == (None, "")
    assert [f for f, _ in _refused(owner, services.UpdateMeal(meal_id, 2, slot="점심"))] == ["slot"]


def test_a_home_keeps_at_most_a_hundred_meals_left(owner: Principal) -> None:
    for number in range(99):
        Meal.objects.create(name=f"국{number}", servings=2)
    Meal.objects.create(name="해 먹음", servings=2, status="done")
    _save(owner, services.AddMeal(name="백 번째"))

    assert _refused(owner, services.AddMeal(name="백한 번째")) == [
        ("meal", "식단에는 요리를 100개까지 넣을 수 있습니다.")
    ]


def test_a_done_meal_is_neither_edited_nor_removed(owner: Principal) -> None:
    meal = Meal.objects.create(name="국", servings=2, status="done")
    reason = [("status", "이미 완료한 요리입니다.")]

    assert _refused(owner, services.UpdateMeal(str(meal.pk), 1, name="탕")) == reason
    assert _refused(owner, services.RemoveMeal(str(meal.pk), 1)) == reason


# ── 레시피로 저장 ─────────────────────────────────────────────────────────────


def _imported(owner: Principal) -> tuple[Recipe, str]:
    recipe = _recipe(owner, servings=2)
    return recipe, _id(_save(owner, services.AddMeal(recipe_id=recipe.pk)))


def _content(recipe_id: int) -> tuple[str, int, list[Any], list[Any]]:
    recipe = Recipe.objects.get(pk=recipe_id)
    return recipe.name, recipe.servings, recipe.ingredients, recipe.steps


def test_saving_as_a_new_recipe_leaves_the_uses_behind(owner: Principal) -> None:
    recipe, meal_id = _imported(owner)
    _save(owner, services.UpdateMeal(meal_id, 1, servings=4))

    saved = _save(owner, services.SaveMealRecipe(meal_id, 2, overwrite=False, name="두부국"))

    new = int(_id(saved, RECIPE.key))
    assert new != recipe.pk
    assert _content(new) == (
        "두부국",
        4,
        [{"name": "두부", "amount": "2모", "kcal": 480}, {"name": "소금", "amount": "약간"}],
        [
            {"text": "썬다", "ingredients": [{"name": "두부", "amount": "2모"}]},
            {"text": "간한다", "ingredients": [{"name": "소금", "amount": "약간"}]},
        ],
    )
    assert _meal(meal_id).recipe_id == recipe.pk
    assert [change.target for change in saved.changes] == ["recipe"]


def test_overwriting_the_source_recipe_saves_the_meal_content(owner: Principal) -> None:
    recipe, meal_id = _imported(owner)
    _save(owner, services.UpdateMeal(meal_id, 1, servings=4))

    saved = _save(owner, services.SaveMealRecipe(meal_id, 2, overwrite=True))

    assert _content(recipe.pk)[1] == 4
    assert [change.target for change in saved.changes] == ["recipe"]
    services.undo(owner, saved.batch or 0)
    assert _content(recipe.pk)[1] == 2


def test_overwriting_a_recipe_changed_since_needs_a_confirmation(owner: Principal) -> None:
    recipe, meal_id = _imported(owner)
    _save(owner, services.UpdateRecipe(str(recipe.pk), 1, name="순두부찌개"))
    change = services.SaveMealRecipe(meal_id, 1, overwrite=True)

    with pytest.raises(services.ChangesConflict) as caught:
        services.apply_changes(owner, [change])

    problem = caught.value.problems[0]
    assert (problem.field, problem.reason) == ("recipe", CHANGED_RECIPE)
    assert [(row["name"], row["version"]) for row in problem.rows] == [("순두부찌개", 2)]
    assert _content(recipe.pk)[0] == "순두부찌개"
    # 확인한 뒤 또 바뀌면 다시 알린다.
    _save(owner, services.UpdateRecipe(str(recipe.pk), 2, name="맑은 찌개"))
    assert _refused(owner, services.SaveMealRecipe(meal_id, 1, True, confirmed_version=2))
    _save(owner, services.SaveMealRecipe(meal_id, 1, True, confirmed_version=3))
    assert _content(recipe.pk)[0] == "두부찌개"


def test_a_recipe_back_to_what_was_seen_is_not_called_changed(owner: Principal) -> None:
    recipe, meal_id = _imported(owner)
    edited = _save(owner, services.UpdateRecipe(str(recipe.pk), 1, name="순두부찌개"))
    services.undo(owner, edited.batch or 0)
    _save(owner, services.UpdateMeal(meal_id, 1, servings=4))
    _save(owner, services.SaveMealRecipe(meal_id, 2, overwrite=True))
    # 이 요리가 바꾼 것은 「바뀐」 것이 아니고, 그것을 되돌린 것도 아니다.
    _save(owner, services.UpdateMeal(meal_id, 2, servings=6))
    again = _save(owner, services.SaveMealRecipe(meal_id, 3, overwrite=True))
    services.undo(owner, again.batch or 0)

    _save(owner, services.SaveMealRecipe(meal_id, 3, overwrite=True))

    assert _content(recipe.pk)[1] == 6


def test_a_deleted_source_recipe_is_as_if_there_were_none(owner: Principal) -> None:
    recipe, meal_id = _imported(owner)
    gone = _save(owner, services.RemoveRecipe(str(recipe.pk), 1))

    assert meals.source_recipe(owner, _meal(meal_id)) is None
    assert _refused(owner, services.SaveMealRecipe(meal_id, 1, overwrite=True)) == [
        ("recipe", "그 레시피가 없습니다.")
    ]
    services.undo(owner, gone.batch or 0)
    found = meals.source_recipe(owner, _meal(meal_id))
    assert found is not None and found.pk == recipe.pk


def test_a_done_meal_can_still_be_saved_as_a_recipe(owner: Principal) -> None:
    meal = Meal.objects.create(name="국", servings=2, status="done")

    saved = _save(owner, services.SaveMealRecipe(str(meal.pk), 1, overwrite=False))

    assert _content(int(_id(saved, RECIPE.key)))[0] == "국"


# ── 묶음 ─────────────────────────────────────────────────────────────────────


def test_adding_editing_and_removing_are_batches_that_undo(owner: Principal) -> None:
    added = _save(owner, services.AddMeal(name="국", planned_on=DAY, slot="점심"))
    meal_id = _id(added)
    edited = _save(owner, services.UpdateMeal(meal_id, 1, name="탕"))
    removed = _save(owner, services.RemoveMeal(meal_id, 2))

    newest = history.list_changes(owner)[0].changes[0]
    assert newest.target == MEAL.key and newest.after is None and newest.before is not None
    assert (newest.before["name"], newest.before["planned_on"]) == ("탕", "2026-01-04")

    services.undo(owner, removed.batch or 0)
    assert (_meal(meal_id).name, _meal(meal_id).planned_on) == ("탕", DAY)
    with pytest.raises(UndoBlocked):
        services.undo(owner, added.batch or 0)
    services.undo(owner, edited.batch or 0)
    assert _meal(meal_id).name == "국"


def test_an_edit_that_changes_nothing_makes_no_batch(owner: Principal) -> None:
    _, meal_id = _imported(owner)
    _save(owner, services.UpdateMeal(meal_id, 1, servings=4))
    meal = _meal(meal_id)
    count = Batch.objects.count()

    saved = services.apply_changes(
        owner, [services.UpdateMeal(meal_id, 2, name=meal.name, servings=4)]
    )

    assert saved.batch is None and Batch.objects.count() == count


def test_meals_go_in_one_batch_with_other_changes(owner: Principal) -> None:
    saved = _save(
        owner,
        services.AddMeal(name="국"),
        services.AddShopping("우유"),
        services.AddMeal(name="전"),
    )

    assert [change.target for change in saved.changes] == ["meal", "shopping", "meal"]


def test_an_older_version_is_refused_with_the_values_now(owner: Principal) -> None:
    meal_id = _id(_save(owner, services.AddMeal(name="국")))
    _save(owner, services.UpdateMeal(meal_id, 1, name="탕"))

    for change in (
        services.UpdateMeal(meal_id, 1, name="찜"),
        services.RemoveMeal(meal_id, 1),
        services.SaveMealRecipe(meal_id, 1, overwrite=False),
    ):
        with pytest.raises(services.ChangesConflict) as caught:
            services.apply_changes(owner, [change])
        row = caught.value.problems[0].rows[0]
        assert (row["name"], row["version"], row["slot"]) == ("탕", 2, "안 정함")
        assert "탕" in str(caught.value)


def test_the_same_request_key_saves_once(owner: Principal) -> None:
    change = services.AddMeal(name="국", ingredients=[_line("두부", "1모", _tofu())])

    first = services.apply_changes(owner, [change], request_key="one")
    again = services.apply_changes(owner, [change], request_key="one")

    assert again.batch == first.batch and Meal.objects.count() == 1


# ── 권한과 집 ────────────────────────────────────────────────────────────────


def test_a_reader_reads_and_does_not_save(idp: Idp, owner_user: User) -> None:
    reader = idp.login(Client(), "reader")
    join(reader, Tenant.objects.get(), "reader")
    with at_home(owner_user) as principal:
        meal_id = _id(_save(principal, services.AddMeal(name="국")))

    with at_home(reader) as principal:
        assert [meal.name for meal in meals.list_meals(principal)] == ["국"]
        for change in (
            services.AddMeal(name="탕"),
            services.UpdateMeal(meal_id, 1, name="탕"),
            services.RemoveMeal(meal_id, 1),
            services.SaveMealRecipe(meal_id, 1, overwrite=False),
        ):
            with pytest.raises(InsufficientScope):
                services.apply_changes(principal, [change])


def test_another_homes_meal_is_the_same_as_no_meal(idp: Idp, owner_user: User) -> None:
    with at_home(owner_user) as principal:
        recipe = _recipe(principal)
        meal_id = _id(_save(principal, services.AddMeal(name="국")))
    other = idp.login(Client(), "other")
    create_home(other, "남의 집", 2)

    with at_home(other) as principal:
        for number in (meal_id, "999999"):
            assert _refused(principal, services.RemoveMeal(number, 1)) == [
                ("id", "그 줄이 없습니다.")
            ]
            with pytest.raises(NotFound, match="그 요리가 없습니다"):
                meals.get_meal(principal, int(number))
        assert _refused(principal, services.AddMeal(recipe_id=recipe.pk)) == [
            ("recipe_id", "그 레시피가 없습니다.")
        ]
        assert meals.list_meals(principal) == []


# ── 읽기 ─────────────────────────────────────────────────────────────────────


def test_left_meals_are_listed_past_first_by_date_and_slot_then_anytime(
    owner: Principal, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    for name, day, slot, status in (
        ("언제든", None, "", "left"),
        ("저녁", DAY, "저녁", "left"),
        ("안 정함", DAY, "", "left"),
        ("아침", DAY, "아침", "left"),
        ("지난", date(2025, 1, 1), "저녁", "left"),
        ("점심", DAY, "점심", "left"),
        ("해 먹음", DAY, "아침", "done"),
    ):
        Meal.objects.create(name=name, servings=2, planned_on=day, slot=slot, status=status)

    with django_assert_num_queries(1):
        found = meals.list_meals(owner)

    assert [meal.name for meal in found] == ["지난", "아침", "점심", "저녁", "안 정함", "언제든"]
    with django_assert_num_queries(1):
        assert meals.get_meal(owner, found[0].pk).name == "지난"
