"""레시피의 재료별 칼로리: 1인분 계산, MCP 의 거절과 읽기, 옛 행·묶음."""

from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection

from config.tests.support import Idp, at_home, call, open_home, result, rpc
from stock import batches, services
from stock.kcal import PerServing, per_serving, scaled
from stock.models import Batch, Change, Recipe

pytestmark = pytest.mark.django_db

OLD = "kcal_per_serving"
RICE = {"name": "쌀", "amount": "1컵"}
OIL = {"name": "참기름", "amount": "1큰술"}
WATER = {"name": "물", "amount": "1L"}
WASH = {"method": "손질", "text": "씻는다", "ingredients": [RICE, OIL, WATER]}


@pytest.fixture
def owner(idp: Idp) -> User:
    return open_home(idp, "owner", "우리 집")[0]


@pytest.fixture
def token(idp: Idp, owner: User) -> str:
    return idp.token("owner")


def _held(owner: User) -> Recipe:
    with at_home(owner):
        return Recipe.objects.get()


def _lines(*kcals: int | None) -> list[dict[str, object]]:
    return [{**line, "kcal": kcal} for line, kcal in zip((RICE, OIL, WATER), kcals, strict=False)]


def _add(**fields: Any) -> dict[str, Any]:
    # AI 의 저장은 모든 재료를 어느 순서엔가 넣어야 한다.
    if lines := fields.get("ingredients"):
        put_in = [{"name": line["name"], "amount": line["amount"]} for line in lines]
        fields.setdefault("steps", [{**WASH, "ingredients": put_in}])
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


def _read(token: str) -> tuple[dict[str, Any], dict[str, Any]]:
    """`get_pantry` 목록의 그 레시피와 `get_recipe`."""
    (listed,) = result(call(token, "get_pantry"))["recipes"]
    return listed, result(call(token, "get_recipe", {"id": listed["id"]}))


# ── 1인분 값 ─────────────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("kcals", "servings", "total"),
    [
        ((100, 120, 0), 1, PerServing(220)),
        # 딱 0.5 는 올린다. `round` 는 0.5 를 0, 2.5 를 2 로 보낸다.
        ((1,), 2, PerServing(1)),
        ((2, 3), 2, PerServing(3)),
        ((4, 4), 3, PerServing(3)),
        ((3, 4), 3, PerServing(2)),
        ((100, None, 60), 2, PerServing(80, incomplete=True)),
        ((0, None), 2, PerServing(0, incomplete=True)),
        ((0, 0), 2, PerServing(0)),
        ((None, None), 2, PerServing()),
        ((), 2, PerServing()),
        ((100,), 0, PerServing()),
    ],
)
def test_the_serving_is_the_sum_over_the_servings_rounded_half_up(
    kcals: tuple[int | None, ...], servings: int, total: PerServing
) -> None:
    lines = [{"name": "가"} if kcal is None else {"name": "가", "kcal": kcal} for kcal in kcals]

    assert per_serving(lines, servings) == total


@pytest.mark.parametrize(
    ("total", "said"),
    [
        (PerServing(520), "약 520kcal"),
        (PerServing(480, incomplete=True), "약 480kcal 이상"),
        (PerServing(0), "약 0kcal"),
        (PerServing(), ""),
    ],
)
def test_the_serving_is_said_the_same_everywhere(total: PerServing, said: str) -> None:
    assert total.said == said


@pytest.mark.parametrize(
    ("kcals", "per", "incomplete"),
    [
        ((300, 120, 0), 210, False),
        ((300, None, 0), 150, True),
        ((None, None, None), None, False),
        ((), None, False),
        ((0, 0, 0), 0, False),
    ],
)
def test_reading_gives_each_ingredient_and_the_serving(
    owner: User, token: str, kcals: tuple[int | None, ...], per: int | None, incomplete: bool
) -> None:
    saved = _apply(token, _add(ingredients=_lines(*kcals)))

    listed, recipe = _read(token)

    total = {OLD: per, "kcal_incomplete": incomplete}
    assert listed == {"id": listed["id"], "name": "죽", **total}
    assert recipe["ingredients"] == _lines(*kcals)
    assert {key: recipe[key] for key in total} == total
    after = saved["changes"][0]["after"]
    assert {key: after[key] for key in total} == total
    # 빈 값은 적지 않는다 — 칸이 없던 때의 행과 꼴이 같다. 0 은 적는다.
    assert [line.get("kcal", "빈") for line in _held(owner).ingredients] == [
        "빈" if kcal is None else kcal for kcal in kcals
    ]


def test_the_serving_follows_the_servings_and_the_ingredients(owner: User, token: str) -> None:
    _apply(token, _add(ingredients=_lines(300, 120, 0)))
    assert _read(token)[1][OLD] == 210

    _apply(token, _update(owner, servings=4))
    assert _read(token)[1][OLD] == 105

    _apply(token, _update(owner, ingredients=_lines(300, None, 0)))
    recipe = _read(token)[1]
    assert (recipe[OLD], recipe["kcal_incomplete"]) == (75, True)
    assert "kcal" not in _held(owner).ingredients[1]


@pytest.mark.parametrize(
    ("kcal", "before", "after", "then"),
    [
        (160, "200g", "400g", 320),
        (160, "200g", "300 g", 240),
        (100, "1컵", "1/3컵", 33),
        # 딱 0.5 는 올린다.
        (5, "2개", "1개", 3),
        (30, "1/4포기", "1 / 2 포기", 60),
        (300, "1 1/2컵", "2컵", 400),
        (90, "1.5L", "0.5L", 30),
        (90, "300㎖", "100㎖", 30),
        (90, "3", "1", 30),
        (90, "3", "1개", None),
        (90, "200g", "1kg", None),
        (90, "조금", "2개", None),
        (90, "2개", "조금", None),
        (90, "2개", "", None),
        (90, "2~3개", "4~6개", None),
        (90, "200g(2개)", "400g(4개)", None),
        (90, "1모 반", "2모 반", None),
        (90, "1모반", "2모반", None),
        (90, "1개반정도", "2개반정도", None),
        (90, "1,000g", "2,000g", None),
        (90, "1/0컵", "1컵", None),
        (90, "1컵", "1/0컵", None),
        (90, "1 3/2컵", "1컵", None),
        (90, "0g", "1g", None),
        (25000, "1g", "2g", 50000),
        (25001, "1g", "2g", None),
    ],
)
def test_the_calories_follow_the_amount_only_when_both_read_as_one_number(
    kcal: int, before: str, after: str, then: int | None
) -> None:
    assert scaled(kcal, before, after) == then


def test_the_calories_are_not_recounted_for_the_ai(owner: User, token: str) -> None:
    _apply(token, _add(ingredients=_lines(300)))

    _apply(token, _update(owner, ingredients=[{"name": "쌀", "amount": "2컵", "kcal": 300}]))

    assert _held(owner).ingredients[0]["kcal"] == 300


# ── 빠지면 거절 ──────────────────────────────────────────────────────────────


def test_every_ingredient_without_calories_is_named_with_the_other_faults(token: str) -> None:
    said, fields = _refused(
        token,
        _add(name=" ", servings=0, ingredients=[RICE, {**OIL, "kcal": 120}, WATER]),
    )

    assert set(fields) == {"changes.0.name", "changes.0.servings", "changes.0.ingredients"}
    reason = fields["changes.0.ingredients"]
    for words in (
        "kcal 이 빠진 재료: 「쌀」, 「물」.",
        "적은 양 전체의 열량",
        "0 이상 50000 이하 정수",
        "null",
        "도구 설명이 옛것이면 새 대화에서 다시 저장해 주세요.",
    ):
        assert words in reason
    assert "「참기름」" not in said


def test_new_ingredients_need_the_calories_even_when_they_are_unchanged(
    owner: User, token: str
) -> None:
    _apply(token, _add(ingredients=_lines(300, 120, 0), steps=[WASH]))

    _, fields = _refused(token, _update(owner, ingredients=[RICE, OIL, WATER]))

    assert "「쌀」, 「참기름」, 「물」" in fields["changes.0.ingredients"]


@pytest.mark.parametrize(
    "sent",
    [{"name": "흰죽"}, {"servings": 4}, {"steps": [{**WASH, "text": "헹군다"}]}],
)
def test_a_name_servings_or_steps_edit_sends_no_calories(
    owner: User, token: str, sent: dict[str, Any]
) -> None:
    _apply(token, _add(ingredients=_lines(300, 120, 0)))

    _apply(token, _update(owner, **sent))

    assert [line["kcal"] for line in _held(owner).ingredients] == [300, 120, 0]


@pytest.mark.parametrize("value", [520, None, "많이"])
@pytest.mark.parametrize("edit", [False, True])
def test_the_old_per_serving_field_is_refused_and_says_what_to_send(
    owner: User, token: str, value: object, edit: bool
) -> None:
    """고칠 때는 칼로리만 고치려던 호출이다."""
    if edit:
        _apply(token, _add(ingredients=_lines(300)))
        change = _update(owner, kcal_per_serving=value)
    else:
        change = _add(kcal_per_serving=value)

    said, fields = _refused(token, change)

    assert list(fields) == [f"changes.0.{OLD}"]
    for words in (
        "kcal_per_serving 은 이제 받지 않습니다",
        "재료(ingredients)를 보내 주세요",
        "재료마다 kcal",
        "도구 설명이 옛것이면 새 대화에서 다시 저장해 주세요.",
    ):
        assert words in said
    assert "없는 칸" not in said


def test_the_old_field_and_the_missing_calories_are_said_at_once(token: str) -> None:
    _, fields = _refused(token, _add(kcal_per_serving=520, ingredients=[RICE]))

    assert set(fields) == {f"changes.0.{OLD}", "changes.0.ingredients"}


@pytest.mark.parametrize("value", [-1, 50001])
def test_calories_outside_the_range_name_the_ingredient(token: str, value: int) -> None:
    _, fields = _refused(token, _add(ingredients=_lines(300, value, 0)))

    assert fields == {
        "changes.0.ingredients": (
            "칼로리가 범위를 벗어난 재료: 「참기름」. 0 이상 50000 이하 정수로 적어 주세요."
        )
    }


def test_calories_that_are_not_whole_point_at_the_ingredient(token: str) -> None:
    _, fields = _refused(token, _add(ingredients=[{**RICE, "kcal": 1.5}]))

    assert fields == {"changes.0.ingredients.0.kcal": "정수를 보내 주세요."}


def test_the_ends_of_the_range_are_taken(owner: User, token: str) -> None:
    _apply(token, _add(ingredients=_lines(50000, 0)))

    assert [line["kcal"] for line in _held(owner).ingredients] == [50000, 0]


def test_the_steps_keep_names_and_amounts_only(owner: User, token: str) -> None:
    _apply(token, _add(ingredients=_lines(300, 120, 0), steps=[WASH]))

    assert _held(owner).steps == [WASH]
    boxed = {**WASH, "ingredients": [{**RICE, "kcal": 300}, OIL, WATER]}
    _, fields = _refused(token, _update(owner, steps=[boxed]))
    assert fields == {"changes.0.steps.0": fields["changes.0.steps.0"]}
    assert '{"name","amount"} 객체의 목록' in fields["changes.0.steps.0"]


# ── 도구 설명 ────────────────────────────────────────────────────────────────


def test_the_tools_and_the_server_say_how_to_give_the_calories(token: str) -> None:
    listed = {t["name"]: t for t in rpc("tools/list", token=token).json()["result"]["tools"]}
    definitions = listed["apply_changes"]["inputSchema"]["$defs"]
    line = definitions["RecipeIngredient"]
    assert line["required"] == ["name", "kcal"]
    said = line["properties"]["kcal"]["description"]
    assert said.startswith("적은 양 전체의 열량(kcal). 재료와 양으로 어림한다")
    for words in ("100g 기준이 아니다", "기름·설탕", "null", "0 을 적는다"):
        assert words in said
    assert "default" not in line["properties"]["kcal"]
    for model in ("RecipeAdd", "RecipeUpdate"):
        properties = definitions[model]["properties"]
        assert OLD not in properties
        assert "RecipeIngredient" in str(properties["ingredients"])
    # 순서의 「넣는 것」은 그대로다.
    assert list(definitions["Ingredient"]["properties"]) == ["name", "amount"]
    assert definitions["Ingredient"]["required"] == ["name"]
    assert definitions["StepInput"]["properties"]["ingredients"]["items"] == {
        "$ref": "#/$defs/Ingredient"
    }
    for tool in ("get_pantry", "get_recipe"):
        for words in (OLD, "kcal_incomplete", "이상", "false"):
            assert words in listed[tool]["description"]
    instructions = " ".join(settings.SANDCORP_KIT["MCP"]["INSTRUCTIONS"].split())
    for words in (
        "재료마다 적은 양 전체의 칼로리(kcal)를 재료와 양으로 어림한다",
        "100g 기준이 아니다",
        "기름·설탕",
        "어림이라고 알리고",
        "칼로리는 그 재료의 kcal 을 고친다",
    ):
        assert words in instructions


# ── 칸이 없던 때의 레시피와 묶음 ─────────────────────────────────────────────


def test_a_recipe_without_calories_is_read_and_sent_back_without_a_batch(
    owner: User, token: str
) -> None:
    _person_save(
        owner, services.AddRecipe("죽", 2, [services.Ingredient("쌀", "1컵")], ["씻는다."])
    )

    listed, recipe = _read(token)

    assert (listed[OLD], listed["kcal_incomplete"]) == (None, False)
    assert recipe["ingredients"] == [{**RICE, "kcal": None}]
    saved = _apply(token, _update(owner, ingredients=recipe["ingredients"]))
    assert (saved["batch"], _held(owner).version) == (None, 1)


def _undo(token: str, batch: int) -> dict[str, Any]:
    return result(call(token, "undo_change", {"batch": batch}))


def _listed(token: str, batch: int) -> dict[str, Any]:
    listed: list[dict[str, Any]] = result(call(token, "list_changes", {"limit": 50}))["batches"]
    return next(entry for entry in listed if entry["batch"] == batch)


def test_changes_of_the_calories_are_undone_and_redone(owner: User, token: str) -> None:
    added = _apply(token, _add(ingredients=_lines(300, 120)))["batch"]
    changed = _apply(token, _update(owner, ingredients=_lines(310, None)))["batch"]

    undone = _undo(token, changed)["batch"]
    assert [line.get("kcal") for line in _held(owner).ingredients] == [300, 120]
    _undo(token, undone)
    assert [line.get("kcal") for line in _held(owner).ingredients] == [310, None]

    held = _held(owner)
    removed = _person_save(owner, services.RemoveRecipe(str(held.pk), held.version))
    _undo(token, removed)
    assert [line.get("kcal") for line in _held(owner).ingredients] == [310, None]
    assert not _listed(token, added)["undoable"]


def _column(owner: User, value: int | None) -> None:
    """모델에는 없는 `kcal_per_serving` 열. 앞 이미지가 쓰던 값이다."""
    pk = _held(owner).pk
    with connection.cursor() as cursor:
        cursor.execute("update stock_recipe set kcal_per_serving = %s where id = %s", [value, pk])


def _as_the_old_image(owner: User, batch: int, before: int | None, after: int | None) -> None:
    """`kcal_per_serving` 을 알던 이미지가 남긴 묶음: 전·후에 그 칸이 있다."""
    with at_home(owner):
        for change in Change.objects.filter(batch_id=batch):
            for side, value in ((change.before, before), (change.after, after)):
                if side is not None:
                    side[OLD] = value
            change.save()


@pytest.mark.parametrize("old_image", [True, False])
def test_old_batches_are_listed_and_undone(owner: User, token: str, old_image: bool) -> None:
    """`old_image` 면 `kcal_per_serving` 이 든 묶음이고, 아니면 그 칸도 없던 때의 묶음이다."""
    rice = [services.Ingredient("쌀", "1컵")]
    added = _person_save(owner, services.AddRecipe("죽", 2, rice))
    pk = str(_held(owner).pk)
    edited = _person_save(owner, services.UpdateRecipe(pk, 1, name="흰죽"))
    removed = _person_save(owner, services.RemoveRecipe(pk, 2))
    if old_image:
        for batch in (added, edited, removed):
            _as_the_old_image(owner, batch, 520, 520)

    entry = _listed(token, removed)
    assert entry["undoable"]
    assert entry["changes"][0]["before"]["ingredients"] == [{**RICE, "kcal": None}]
    _undo(token, removed)
    assert _held(owner).ingredients == [RICE]
    _undo(token, edited)
    assert _held(owner).name == "죽"
    with at_home(owner):
        assert Recipe.objects.get().version == 4


@pytest.mark.parametrize("old_image", [True, False])
def test_an_old_addition_is_undone_and_redone(owner: User, token: str, old_image: bool) -> None:
    added = _person_save(owner, services.AddRecipe("죽", 2, [services.Ingredient("쌀", "1컵")]))
    if old_image:
        _as_the_old_image(owner, added, None, 520)

    undone = _undo(token, added)["batch"]
    with at_home(owner):
        assert not Recipe.objects.exists()
    _undo(token, undone)
    assert _held(owner).ingredients == [RICE]


def test_a_batch_that_only_changed_the_old_column_is_undone(owner: User, token: str) -> None:
    _person_save(owner, services.AddRecipe("죽", 2, [services.Ingredient("쌀", "1컵")]))
    only = _person_save(owner, services.UpdateRecipe(str(_held(owner).pk), 1, name="흰죽"))
    with at_home(owner):
        change = Change.objects.get(batch_id=only)
        assert change.before is not None
        change.before["name"] = "흰죽"
        change.save()
    _as_the_old_image(owner, only, 520, 480)
    _column(owner, 480)

    assert _listed(token, only)["undoable"]
    undone = _undo(token, only)["batch"]

    assert undone is not None
    assert _listed(token, only)["undone"]
    assert (_held(owner).name, _held(owner).version) == ("흰죽", 3)
    with connection.cursor() as cursor:
        cursor.execute("select kcal_per_serving from stock_recipe")
        assert cursor.fetchone() == (480,)


# ── 배포가 겹칠 때 ───────────────────────────────────────────────────────────


def test_a_request_without_calories_keeps_the_fingerprint_of_the_old_image() -> None:
    # 값은 칼로리 칸이 없던 코드(fea7001)로 셈했다. a33d4ed 도 안 보낸 칸은 뺀다.
    add = services.AddRecipe("조림", 2, [services.Ingredient("두부", "1모")], ["썬다."], by_ai=True)
    assert batches.digest([add]) == (
        "be283e606f5b126998e2f61cd59d3077494ed7f2810765fb2b277f4ac35ef41c"
    )
    assert batches.digest([services.UpdateRecipe("1", 1, name="조림", servings=3)]) == (
        "c4b16f9ae35764ae9e19940e6438f7455a8af1a93959ac290aa899bf74a30efa"
    )
    sent = [
        services.UpdateRecipe("1", 1, ingredients=[services.Ingredient("두부", kcal=0)]),
        services.UpdateRecipe("1", 1, ingredients=[services.Ingredient("두부", kcal=1)]),
        services.UpdateRecipe("1", 1, ingredients=[services.Ingredient("두부", no_kcal=True)]),
        services.UpdateRecipe("1", 1, ingredients=[services.Ingredient("두부")]),
        services.UpdateRecipe("1", 1, old_kcal_sent=True),
        services.UpdateRecipe("1", 1),
    ]
    assert len({batches.digest([change]) for change in sent}) == len(sent)
