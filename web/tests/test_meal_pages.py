"""식단 화면과 요리 상세."""

import pytest
from django.contrib.auth.models import User
from django.test import Client

from accounts import homes
from config.tests.support import at_home
from stock import meals, services

pytestmark = pytest.mark.django_db


@pytest.fixture
def web(owner: User) -> Client:
    client = Client()
    client.force_login(owner)
    return client


@pytest.fixture
def owner() -> User:
    user = User.objects.create(username="owner")
    homes.create_home(user, "우리 집", 2)
    return user


def add_meal(owner: User, name: str) -> int:
    with at_home(owner) as principal:
        saved = services.apply_changes(
            principal, [meals.AddMeal(name=name, ingredients=[], steps=[])]
        )
    return int(saved.changes[0].id)


def test_another_homes_meal_answers_like_a_missing_one(owner: User, web: Client) -> None:
    other = User.objects.create(username="other")
    homes.create_home(other, "이웃 집", 2)
    theirs = add_meal(other, "카레")

    found = web.get(f"/meals/{theirs}/")
    missing = web.get("/meals/999999/")

    assert found.status_code == missing.status_code == 404
    assert "카레" not in found.content.decode()
