"""화면이 저장에 싣는 것: 셈의 바탕(직접 적은 인분과 값)과 본 레시피의 지문."""

from decimal import Decimal

import pytest
from sandcorp_kit.core.principal import Principal

from stock import meals, services
from stock.tests.test_meals import (
    _amounts,
    _id,
    _line,
    _meal,
    _recipe,
    _refused,
    _save,
    _tofu,
    owner,
    owner_user,
)

pytestmark = pytest.mark.django_db
__all__ = ["owner", "owner_user"]


def test_the_basis_from_the_screen_returns_the_written_values(owner: Principal) -> None:
    """3인분에 「1모」를 적고 1인분으로 바꿔 저장한 요리를 3인분으로 돌리면 「1모」다."""
    meal_id = _id(_save(owner, services.AddMeal(name="국", servings=2)))
    basis: dict[str, tuple[int, object]] = {
        "amount": (3, "1모"),
        "kcal": (3, 240),
        "count": (3, "1"),
    }
    line = _line("두부", "0.33모", _tofu("0.33"), kcal=80, typed=basis)
    step = {"text": "썬다", "ingredients": [{"name": "두부", "amount": "0.33모"}]}
    bases = [
        {"ingredients": [{"name": "두부", "amount": "0.33모", "typed": {"amount": (3, "1모")}}]}
    ]

    _save(
        owner,
        services.UpdateMeal(
            meal_id, 1, servings=1, ingredients=[line], steps=[step], step_bases=bases
        ),
    )
    _save(owner, services.UpdateMeal(meal_id, 2, servings=3))

    meal = _meal(meal_id)
    assert _amounts(meal) == ["1모"]
    assert meal.ingredients[0]["kcal"] == 240
    assert meal.ingredients[0]["use"]["count"] == "1"
    assert meal.steps[0]["ingredients"][0]["amount"] == "1모"


def test_a_basis_that_does_not_give_the_saved_value_is_dropped(owner: Principal) -> None:
    meal_id = _id(_save(owner, services.AddMeal(name="국", servings=2)))
    line = _line("두부", "5모", _tofu("5"), typed={"amount": (4, "1모"), "count": (200, "1")})

    _save(owner, services.UpdateMeal(meal_id, 1, ingredients=[line]))

    assert "typed" not in _meal(meal_id).ingredients[0]


def test_no_basis_is_kept_for_an_amount_that_cannot_be_scaled(owner: Principal) -> None:
    """저장하면 그 양은 저장한 인분의 것이다."""
    meal_id = _id(_save(owner, services.AddMeal(name="국", servings=4)))
    basis: dict[str, tuple[int, object]] = {"amount": (2, "약간")}
    line = _line("소금", "약간", services.NoUse(), typed=basis)
    step = {"text": "뿌린다", "ingredients": [{"name": "소금", "amount": "약간"}]}
    bases = [{"ingredients": [{"name": "소금", "amount": "약간", "typed": basis}]}]

    _save(
        owner,
        services.UpdateMeal(meal_id, 1, ingredients=[line], steps=[step], step_bases=bases),
    )

    meal = _meal(meal_id)
    assert "typed" not in meal.ingredients[0]
    assert "typed" not in meal.steps[0]["ingredients"][0]


def test_a_recipe_changed_after_it_was_picked_is_not_added(owner: Principal) -> None:
    recipe = _recipe(owner)
    seen = meals.recipe_digest(recipe)
    _save(owner, services.UpdateRecipe(str(recipe.pk), recipe.version, name="순두부찌개"))

    refused = _refused(owner, services.AddMeal(recipe_id=recipe.pk, seen=seen))

    assert refused == [("recipe_id", meals.MOVED_RECIPE)]


def test_a_count_with_a_basis_is_scaled_from_it(owner: Principal) -> None:
    recipe = _recipe(owner)
    line = services.MealIngredient(
        "두부",
        use=services.CountUse("두부", Decimal("4"), "모", own=True),
        typed={"count": (6, "4")},
    )

    meal_id = _id(
        _save(owner, services.AddMeal(recipe_id=recipe.pk, servings=6, ingredients=[line]))
    )
    meal = _meal(meal_id)
    assert meal.ingredients[0]["amount"] == "2모"
    _save(owner, services.UpdateMeal(meal_id, 1, servings=3))

    assert _meal(meal_id).ingredients[0]["use"]["count"] == "2"
