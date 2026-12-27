"""레시피의 1인분 칼로리: MCP 의 거절과 읽기, 칸이 생기기 전 묶음의 되돌리기."""

from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User

from config.tests.support import Idp, at_home, call, open_home, result, rpc
from stock import batches, services
from stock.models import Batch, Change, Recipe

pytestmark = pytest.mark.django_db

KCAL = "kcal_per_serving"
FIELD = f"changes.0.{KCAL}"
RICE = [{"name": "쌀", "amount": "1컵"}]
WASH = {"method": "손질", "text": "쌀을 씻는다", "ingredients": RICE}
RANGE = "1 이상 5000 이하 정수로 적어 주세요."


@pytest.fixture
def owner(idp: Idp) -> User:
    return open_home(idp, "owner", "우리 집")[0]


@pytest.fixture
def token(idp: Idp, owner: User) -> str:
    return idp.token("owner")


def _held(owner: User) -> Recipe:
    with at_home(owner):
        return Recipe.objects.get()


def _add(**fields: Any) -> dict[str, Any]:
    return {"op": "add", "target": "recipe", "name": "죽", "servings": 2, **fields}


def _update(owner: User, **fields: Any) -> dict[str, Any]:
    held = _held(owner)
    return {
        "op": "update",
        "target": "recipe",
        "id": str(held.pk),
        "version": held.version,
        **fields,
    }


def _apply(token: str, change: dict[str, Any], **args: str) -> dict[str, Any]:
    return result(call(token, "apply_changes", {"changes": [change], **args}))


def _refused(token: str, change: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """거절 문장과 칸마다의 까닭. 아무것도 저장되지 않았어야 한다."""
    with at_home(User.objects.get()):
        before = Batch.objects.count()
    body = call(token, "apply_changes", {"changes": [change]}).json()["result"]
    assert body["isError"], body
    with at_home(User.objects.get()):
        assert Batch.objects.count() == before
    fields = {key: " ".join(said) for key, said in body["structuredContent"]["fields"].items()}
    return body["content"][0]["text"], fields


def _person_save(owner: User, *changes: services.AnyChange) -> int:
    with at_home(owner) as principal:
        saved = services.apply_changes(principal, list(changes))
    assert saved.batch is not None
    return saved.batch


def _as_before_the_column(owner: User, batch: int) -> None:
    """이 칸을 모르는 이미지가 남긴 묶음: 전·후에 칸이 없다. 줄의 값은 그대로 둔다."""
    with at_home(owner):
        for change in Change.objects.filter(batch_id=batch):
            for side in (change.before, change.after):
                if side is not None:
                    del side[KCAL]
            change.save()


def _undo(token: str, batch: int) -> dict[str, Any]:
    return result(call(token, "undo_change", {"batch": batch}))


def _listed(token: str, batch: int) -> dict[str, Any]:
    listed: list[dict[str, Any]] = result(call(token, "list_changes", {"limit": 50}))["batches"]
    return next(entry for entry in listed if entry["batch"] == batch)


# ── 빠지면 거절 ──────────────────────────────────────────────────────────────


def test_adding_without_the_calories_is_refused_and_says_what_to_send(token: str) -> None:
    said, fields = _refused(token, _add())

    assert list(fields) == [FIELD]
    for words in (
        KCAL,
        "1 이상 5000 이하 정수",
        "null",
        "도구 설명이 옛것이면 새 대화에서 다시 저장해 주세요.",
    ):
        assert words in said


def test_adding_takes_null_for_calories_that_cannot_be_told(owner: User, token: str) -> None:
    _apply(token, _add(kcal_per_serving=None))

    assert _held(owner).kcal_per_serving is None


@pytest.mark.parametrize("sent", [{"ingredients": RICE}, {"servings": 3}])
@pytest.mark.parametrize("stored_is_sent_again", [True, False])
def test_new_ingredients_or_servings_need_the_calories(
    owner: User, token: str, sent: dict[str, Any], stored_is_sent_again: bool
) -> None:
    _apply(token, _add(kcal_per_serving=520, ingredients=RICE, steps=[WASH]))
    if stored_is_sent_again:
        sent = {key: getattr(_held(owner), key) for key in sent}

    said, fields = _refused(token, _update(owner, **sent))

    assert list(fields) == [FIELD] and KCAL in said
    _apply(token, _update(owner, **sent, kcal_per_serving=610))
    assert _held(owner).kcal_per_serving == 610
    _apply(token, _update(owner, **sent, kcal_per_serving=None))
    assert _held(owner).kcal_per_serving is None


@pytest.mark.parametrize(
    "sent", [{"name": "흰죽"}, {"steps": [{"method": "담기", "text": "담는다"}]}]
)
def test_a_name_or_steps_edit_keeps_the_calories(
    owner: User, token: str, sent: dict[str, Any]
) -> None:
    _apply(token, _add(kcal_per_serving=520))

    _apply(token, _update(owner, **sent))

    assert (_held(owner).kcal_per_serving, _held(owner).version) == (520, 2)


def test_the_calories_alone_are_edited(owner: User, token: str) -> None:
    _apply(token, _add(kcal_per_serving=520))

    saved = _apply(token, _update(owner, kcal_per_serving=480))

    (change,) = saved["changes"]
    assert (change["before"][KCAL], change["after"][KCAL]) == (520, 480)
    _apply(token, _update(owner, kcal_per_serving=None))
    assert _held(owner).kcal_per_serving is None
    assert _apply(token, _update(owner, kcal_per_serving=None))["batch"] is None


# ── 틀린 값 ──────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("value", "reason"), [(0, RANGE), (5001, RANGE), (-1, RANGE), (520.5, "정수를 보내 주세요.")]
)
def test_values_outside_the_range_or_not_whole_are_refused(
    token: str, value: float, reason: str
) -> None:
    _, fields = _refused(token, _add(kcal_per_serving=value))

    assert fields == {FIELD: reason}


@pytest.mark.parametrize(("value", "saved"), [(1, 1), (5000, 5000), ("3", 3), (True, 1)])
def test_values_are_taken_as_servings_are(
    owner: User, token: str, value: object, saved: int
) -> None:
    servings = 2 if value == 5000 else value

    _apply(token, _add(kcal_per_serving=value, servings=servings))

    assert _held(owner).kcal_per_serving == saved


def test_missing_calories_are_said_with_the_other_faults(token: str) -> None:
    _, fields = _refused(token, _add(name=" ", servings=0, steps=["씻는다"]))

    assert set(fields) == {"changes.0.name", "changes.0.servings", FIELD, "changes.0.steps"}


# ── 읽기와 설명 ──────────────────────────────────────────────────────────────


@pytest.mark.parametrize("kcal", [520, None])
def test_get_pantry_and_get_recipe_always_give_the_calories(token: str, kcal: int | None) -> None:
    _apply(token, _add(kcal_per_serving=kcal))

    (listed,) = result(call(token, "get_pantry"))["recipes"]

    assert listed == {"id": listed["id"], "name": "죽", KCAL: kcal}
    assert result(call(token, "get_recipe", {"id": listed["id"]}))[KCAL] == kcal


def test_the_tools_and_the_server_say_how_to_give_the_calories(token: str) -> None:
    listed = {t["name"]: t for t in rpc("tools/list", token=token).json()["result"]["tools"]}
    definitions = listed["apply_changes"]["inputSchema"]["$defs"]
    for model in ("RecipeAdd", "RecipeUpdate"):
        said = definitions[model]["properties"][KCAL]["description"]
        for words in ("1인분 열량(kcal). 재료와 양으로 어림한다", "꼭 보낸다", "null"):
            assert words in said
    assert KCAL in listed["get_pantry"]["description"]
    instructions = " ".join(settings.SANDCORP_KIT["MCP"]["INSTRUCTIONS"].split())
    for words in (
        "1인분 칼로리(kcal_per_serving)는 재료와 양으로 어림한다",
        "어림이라고 알리고",
        "바로잡아 주면 그 값으로 레시피를 고친다",
    ):
        assert words in instructions


# ── 되돌리기 ─────────────────────────────────────────────────────────────────


def test_a_change_of_the_calories_is_undone_and_redone(owner: User, token: str) -> None:
    _apply(token, _add(kcal_per_serving=520))
    changed = _apply(token, _update(owner, kcal_per_serving=None))["batch"]

    undone = _undo(token, changed)["batch"]
    assert _held(owner).kcal_per_serving == 520
    _undo(token, undone)
    assert _held(owner).kcal_per_serving is None


def test_a_removed_recipe_comes_back_with_its_calories(owner: User, token: str) -> None:
    added = _apply(token, _add(kcal_per_serving=520))["batch"]
    undone = _undo(token, added)["batch"]
    _undo(token, undone)
    assert _held(owner).kcal_per_serving == 520

    held = _held(owner)
    removed = _person_save(owner, services.RemoveRecipe(str(held.pk), held.version))
    _undo(token, removed)
    assert _held(owner).kcal_per_serving == 520


def test_an_old_edit_is_undone_without_taking_the_calories(owner: User, token: str) -> None:
    _apply(token, _add(kcal_per_serving=None))
    old = _person_save(owner, services.UpdateRecipe(str(_held(owner).pk), 1, name="흰죽"))
    _as_before_the_column(owner, old)
    _apply(token, _update(owner, kcal_per_serving=520))

    assert _listed(token, old)["undoable"]
    entry = _listed(token, old)["changes"][0]
    assert (entry["before"][KCAL], entry["after"][KCAL]) == (None, None)
    undone = _undo(token, old)["batch"]
    assert (_held(owner).name, _held(owner).kcal_per_serving) == ("죽", 520)
    _undo(token, undone)
    assert (_held(owner).name, _held(owner).kcal_per_serving) == ("흰죽", 520)


def test_an_old_removal_brings_the_recipe_back_without_calories(owner: User, token: str) -> None:
    _apply(token, _add(kcal_per_serving=None))
    removed = _person_save(owner, services.RemoveRecipe(str(_held(owner).pk), 1))
    _as_before_the_column(owner, removed)

    undone = _undo(token, removed)["batch"]
    assert _held(owner).kcal_per_serving is None
    _undo(token, undone)
    with at_home(owner):
        assert not Recipe.objects.exists()


def test_an_old_addition_is_undone_and_redone(owner: User, token: str) -> None:
    added = _apply(token, _add(kcal_per_serving=None))["batch"]
    _as_before_the_column(owner, added)

    undone = _undo(token, added)["batch"]
    with at_home(owner):
        assert not Recipe.objects.exists()
    _undo(token, undone)
    assert _held(owner).kcal_per_serving is None


def test_calories_written_after_an_old_addition_count_as_a_later_change(
    owner: User, token: str
) -> None:
    added = _apply(token, _add(kcal_per_serving=None))["batch"]
    _as_before_the_column(owner, added)
    later = _apply(token, _update(owner, kcal_per_serving=520))["batch"]

    assert _listed(token, added)["first"] == [later]
    body = call(token, "undo_change", {"batch": added}).json()["result"]
    assert body["isError"] and str(later) in body["content"][0]["text"]
    assert _held(owner).kcal_per_serving == 520


# ── 배포가 겹칠 때 ───────────────────────────────────────────────────────────


def test_a_request_without_calories_keeps_the_fingerprint_of_the_old_image() -> None:
    # 값은 이 칸이 없던 코드(fea7001)로 셈했다.
    add = services.AddRecipe("조림", 2, [services.Ingredient("두부", "1모")], ["썬다."], by_ai=True)
    assert batches.digest([add]) == (
        "be283e606f5b126998e2f61cd59d3077494ed7f2810765fb2b277f4ac35ef41c"
    )
    assert batches.digest([services.UpdateRecipe("1", 1, name="조림", servings=3)]) == (
        "c4b16f9ae35764ae9e19940e6438f7455a8af1a93959ac290aa899bf74a30efa"
    )
    sent = [
        services.UpdateRecipe("1", 1, kcal_per_serving=1),
        services.UpdateRecipe("1", 1, no_kcal=True),
        services.UpdateRecipe("1", 1),
    ]
    assert len({batches.digest([change]) for change in sent}) == 3
