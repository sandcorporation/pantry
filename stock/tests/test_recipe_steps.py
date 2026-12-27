"""레시피 순서의 칸: 조리법의 필수 칸, 재료 대조, 옛 글 순서, 되돌리기, MCP 의 거절."""

from collections.abc import Sequence
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User

from config.tests.support import Idp, at_home, call, open_home, result, rpc
from stock import records, services, steps
from stock.models import Batch, Recipe

pytestmark = pytest.mark.django_db

# 이슈 #26 의 표를 따로 적는다 — 코드의 표를 베끼지 않는다. 할 일과 조리법은 늘 필수다.
HEATED = ("heat", "seconds", "until")
OVEN = ("celsius", "seconds", "until")
REQUIRED: dict[str, tuple[str, ...]] = {
    "손질": (),
    "섞기": (),
    "재우기": ("seconds",),
    "굽기": HEATED,
    "볶기": HEATED,
    "끓이기": HEATED,
    "조리기": HEATED,
    "찌기": HEATED,
    "삶기": HEATED,
    "튀기기": HEATED,
    "에어프라이어": OVEN,
    "전자레인지": ("watts", "seconds", "until"),
    "오븐": OVEN,
    "밥솥": (),
    "담기": (),
    "그 밖": (),
}
FILLED = {
    "heat": "중불",
    "celsius": 180,
    "watts": 700,
    "seconds": 180,
    "until": "노릇해질 때까지",
}
HEAT_NAMES = ["약불", "중약불", "중불", "중강불", "강불"]

TOFU = [{"name": "두부", "amount": "1모"}, {"name": "간장", "amount": "2큰술"}]
CUT: dict[str, Any] = {"method": "손질", "text": "두부를 썬다", "ingredients": [TOFU[0]]}
SIMMER: dict[str, Any] = {
    "method": "조리기",
    "text": "간장을 넣고 조린다",
    "ingredients": [TOFU[1]],
    "heat": "중약불",
    "seconds": 600,
    "seconds_to": 720,
    "until": "국물이 자작해질 때까지",
}
OLD = ["두부를 썬다.", "간장에 조린다."]


def _complete(method: str) -> dict[str, Any]:
    fields = {key: FILLED[key] for key in REQUIRED[method]}
    return {"method": method, "text": "한다", **fields}


def test_the_methods_and_heats_are_those_of_the_issue() -> None:
    assert list(steps.METHODS) == list(REQUIRED)
    assert list(steps.HEATS) == HEAT_NAMES


@pytest.mark.parametrize("method", REQUIRED)
def test_a_step_needs_the_fields_of_its_method(method: str) -> None:
    complete = _complete(method)
    saved = steps.check([complete], by_ai=True)
    # 할 일과 조리법만 있어도 객체다.
    assert (saved.faults, saved.steps) == ([], [complete])

    for key in ("text", "method", *REQUIRED[method]):
        short = {name: value for name, value in complete.items() if name != key}
        faults = steps.check([short], by_ai=True).faults
        assert [(f.field, f.missing) for f in faults] == [(key, True)], key


@pytest.mark.parametrize(
    ("method", "key"),
    [
        ("볶기", "celsius"),
        ("볶기", "watts"),
        ("오븐", "heat"),
        ("전자레인지", "celsius"),
        ("밥솥", "heat"),
        ("손질", "heat"),
    ],
)
@pytest.mark.parametrize("by_ai", [True, False])
def test_a_level_of_another_method_is_refused_from_anyone(
    method: str, key: str, by_ai: bool
) -> None:
    value = {"heat": "강불", "celsius": 180, "watts": 700}[key]

    faults = steps.check([{**_complete(method), key: value}], by_ai=by_ai).faults

    assert [(f.field, f.missing) for f in faults] == [(key, False)]


def test_a_person_needs_only_the_text() -> None:
    sent = [
        {"text": " 볶는다 ", "method": "", "heat": None, "ingredients": []},
        {"text": "굽는다", "heat": "강불", "celsius": "180", "watts": 700.0},
        {"text": "담는다", "method": "담기", "ingredients": [{"name": "", "amount": " "}]},
        {"text": "", "method": "", "until": " "},
        "옛 줄",
    ]

    saved = steps.check(sent, by_ai=False)

    assert saved.faults == []
    assert saved.steps == [
        "볶는다",
        {"text": "굽는다", "heat": "강불", "celsius": 180, "watts": 700},
        {"text": "담는다", "method": "담기"},
        "옛 줄",
    ]
    (fault,) = steps.check([{"method": "볶기"}], by_ai=False).faults
    assert (fault.index, fault.field, fault.missing) == (0, "text", True)


@pytest.mark.parametrize(
    ("key", "value", "ok"),
    [
        ("celsius", 30, True),
        ("celsius", 300, True),
        ("celsius", 29, False),
        ("celsius", 301, False),
        ("watts", 100, True),
        ("watts", 3000, True),
        ("watts", 99, False),
        ("watts", 3001, False),
        ("seconds", 1, True),
        ("seconds", 604800, True),
        ("seconds", 0, False),
        ("seconds", 604801, False),
        ("seconds", 1.5, False),
        ("seconds", True, False),
        ("seconds", "삼 분", False),
        ("heat", "센불", False),
        ("method", "졸이기", False),
        ("text", "가" * 500, True),
        ("text", "가" * 501, False),
        ("until", "가" * 200, True),
        ("until", "가" * 201, False),
        ("ingredients", [{"name": "가" * 50, "amount": "가" * 30}], True),
        ("ingredients", [{"name": "가" * 51}], False),
        ("ingredients", [{"name": "파", "amount": "가" * 31}], False),
        ("ingredients", [{"amount": "1대"}], False),
        ("ingredients", [{"name": "파"}] * 51, False),
        ("ingredients", ["파"], False),
        ("temp", 180, False),
    ],
)
def test_the_limits_of_a_field(key: str, value: object, ok: bool) -> None:
    faults = steps.check([{"text": "한다", key: value}], by_ai=False).faults

    assert [f.field for f in faults] == ([] if ok else [key])


def test_a_range_ends_after_it_starts() -> None:
    for extra in ({"seconds": 60, "seconds_to": 60}, {"seconds_to": 60}):
        (fault,) = steps.check([{"text": "한다", **extra}], by_ai=False).faults
        assert fault.field == "seconds_to"
    assert not steps.check([{"text": "한다", "seconds": 60, "seconds_to": 61}], by_ai=False).faults


def test_fifty_steps_are_the_most() -> None:
    for line in ("한다", {"text": "한다", "method": "담기"}):
        assert not steps.check([line] * 50, by_ai=False).faults
        (fault,) = steps.check([line] * 51, by_ai=False).faults
        assert (fault.index, fault.field) == (None, "steps")


@pytest.mark.parametrize(
    ("seconds", "seconds_to", "said"),
    [
        (30, None, "30초"),
        (90, None, "1분 30초"),
        (180, 240, "3–4분"),
        (7200, None, "2시간"),
        (5400, None, "1시간 30분"),
        (30, 60, "30초–1분"),
        (60, 90, "1분–1분 30초"),
    ],
)
def test_how_a_time_reads(seconds: int, seconds_to: int | None, said: str) -> None:
    assert steps.duration(seconds, seconds_to) == said


def test_the_heading_of_a_step_has_what_was_written() -> None:
    assert steps.heading({"method": "조리기", "heat": "중약불", "seconds": 600}) == (
        "조리기 · 중약불 · 10분"
    )
    assert steps.heading({"method": "오븐", "celsius": 180}) == "오븐 · 180℃"
    assert steps.heading({"watts": 700, "seconds": 30}) == "700W · 30초"
    assert steps.heading({"text": "한다"}) == ""


# ── 서비스와 도구 ────────────────────────────────────────────────────────────


@pytest.fixture
def owner(idp: Idp) -> User:
    return open_home(idp, "owner", "우리 집")[0]


@pytest.fixture
def token(idp: Idp, owner: User) -> str:
    return idp.token("owner")


def _person_save(owner: User, *changes: services.AnyChange) -> int | None:
    with at_home(owner) as principal:
        return services.apply_changes(principal, list(changes)).batch


def _held(owner: User) -> Recipe:
    with at_home(owner):
        return Recipe.objects.get()


def _with_kcal(ingredients: list[dict[str, str]]) -> list[dict[str, str | None]]:
    """레시피의 재료에는 `kcal` 을 보낸다. 순서의 「넣는 것」에는 없다."""
    return [{"kcal": None, **line} for line in ingredients]


def _add(ingredients: list[dict[str, str]], lines: Sequence[object]) -> dict[str, Any]:
    return {
        "op": "add",
        "target": "recipe",
        "name": "두부조림",
        "servings": 2,
        "ingredients": _with_kcal(ingredients),
        "steps": list(lines),
    }


def _update(owner: User, **fields: Any) -> dict[str, Any]:
    held = _held(owner)
    return {
        "op": "update",
        "target": "recipe",
        "id": str(held.pk),
        "version": held.version,
        **fields,
        **({"ingredients": _with_kcal(fields["ingredients"])} if "ingredients" in fields else {}),
    }


def _apply(token: str, change: dict[str, Any]) -> dict[str, Any]:
    return result(call(token, "apply_changes", {"changes": [change]}))


def _refused(token: str, change: dict[str, Any]) -> tuple[str, dict[str, str]]:
    """거절 문장과 칸마다의 까닭."""
    with at_home(User.objects.get()):
        before = Batch.objects.count()
    body = call(token, "apply_changes", {"changes": [change]}).json()["result"]
    assert body["isError"], body
    with at_home(User.objects.get()):
        assert Batch.objects.count() == before
    fields = {key: " ".join(said) for key, said in body["structuredContent"]["fields"].items()}
    return body["content"][0]["text"], fields


def test_the_ai_saves_the_fields_and_reads_them_back(owner: User, token: str) -> None:
    saved = _apply(token, _add(TOFU, [CUT, SIMMER]))

    recipe_id = saved["changes"][0]["after"]["id"]
    read = result(call(token, "get_recipe", {"id": recipe_id}))
    assert read["steps"] == [CUT, SIMMER]
    assert _held(owner).steps == [CUT, SIMMER]


def test_one_answer_says_every_fault(owner: User, token: str) -> None:
    bare = {"method": "조리기", "text": "조린다", "celsius": 180}
    fried = {"method": "볶기", "text": "볶는다", "heat": "센불", "seconds": 0, "until": "익을 때"}
    extra = {"method": "담기", "text": "담는다", "ingredients": [{"name": "대파"}]}

    said, fields = _refused(token, _add(TOFU, [bare, fried, "옛 글", extra]))

    assert list(fields) == [
        "changes.0.steps",
        "changes.0.steps.0",
        "changes.0.steps.1",
        "changes.0.steps.3",
    ]
    assert fields["changes.0.steps.0"] == (
        "1번째 순서(조리기): 불(heat), 시간(seconds), 끝낼 상태(until)가 빠졌습니다. "
        "온도(celsius): 조리기에는 적지 않습니다. 빼고 보내 주세요."
    )
    assert "불(heat): 다음 중 하나로" in fields["changes.0.steps.1"]
    assert "시간(seconds): 1초부터 168시간까지입니다." in fields["changes.0.steps.1"]
    assert "대파" in fields["changes.0.steps.3"]
    assert "3번째" in fields["changes.0.steps"]
    for sentence in fields.values():
        assert sentence in said


def test_missing_wrong_and_unmatched_ingredients_come_together(owner: User, token: str) -> None:
    bare = {"method": "조리기", "text": "조린다", "ingredients": [{"name": "대파"}]}
    hot = {**CUT, "heat": "강불"}

    _, fields = _refused(token, _add(TOFU, [bare, hot]))

    assert list(fields) == ["changes.0.steps.0", "changes.0.steps.1", "changes.0.ingredients"]
    assert "빠졌습니다" in fields["changes.0.steps.0"] and "「대파」" in fields["changes.0.steps.0"]
    assert "손질에는 적지 않습니다" in fields["changes.0.steps.1"]
    assert "「간장」" in fields["changes.0.ingredients"]


def test_the_crosscheck_names_both_sides(owner: User, token: str) -> None:
    leek = {**CUT, "ingredients": [{"name": " 두부 "}, {"name": "대파"}]}

    _, fields = _refused(token, _add(TOFU, [leek]))

    assert fields["changes.0.steps.0"] == (
        "1번째 순서(손질): 넣는 것(ingredients): 재료(ingredients)에 없는 이름입니다: 「대파」."
    )
    assert fields["changes.0.ingredients"] == ("어느 순서의 넣는 것에도 없는 재료입니다: 「간장」.")


@pytest.mark.parametrize("lines", [[], None])
def test_ingredients_without_steps_are_unused(owner: User, token: str, lines: object) -> None:
    change = _add(TOFU, [])
    if lines is None:
        del change["steps"]

    _, fields = _refused(token, change)

    assert "「두부」, 「간장」" in fields["changes.0.ingredients"]


def test_steps_alone_are_checked_against_the_stored_ingredients(owner: User, token: str) -> None:
    _apply(token, _add(TOFU, [CUT, SIMMER]))

    _, fields = _refused(token, _update(owner, steps=[CUT]))
    assert "「간장」" in fields["changes.0.ingredients"]
    # 빈 순서도 재료를 남긴 채로는 안 된다.
    _, fields = _refused(token, _update(owner, steps=[]))
    assert "「두부」, 「간장」" in fields["changes.0.ingredients"]
    _apply(token, _update(owner, steps=[SIMMER, CUT]))


def test_ingredients_alone_are_checked_against_the_stored_steps(owner: User, token: str) -> None:
    _apply(token, _add(TOFU, [CUT, SIMMER]))

    _, fields = _refused(token, _update(owner, ingredients=[TOFU[0], {"name": "설탕"}]))

    said = fields["changes.0.ingredients"]
    assert "2번째 순서의 넣는 것이 보낸 재료에 없습니다: 「간장」." in said
    assert "「설탕」" in said and "순서(steps)도 함께 고쳐 보내 주세요." in said
    _apply(token, _update(owner, ingredients=[{"name": "간장"}, {"name": "두부"}]))


@pytest.mark.parametrize("lines", [OLD, ["두부를 썬다.", {"text": "조린다"}], []])
def test_ingredients_alone_are_not_checked_without_boxed_steps(
    owner: User, token: str, lines: list[object]
) -> None:
    _person_save(owner, services.AddRecipe("두부조림", 2, steps=lines))
    held = _held(owner).steps

    _apply(token, _update(owner, ingredients=TOFU, name="두부", servings=3))

    recipe = _held(owner)
    assert (recipe.name, recipe.servings, recipe.ingredients) == ("두부", 3, TOFU)
    assert recipe.steps == held


def test_name_and_servings_are_edited_over_mismatched_steps(owner: User, token: str) -> None:
    _person_save(owner, services.AddRecipe("조림", 2, steps=[{"text": "한다", "method": "볶기"}]))

    _apply(token, _update(owner, name="두부조림"))

    assert _held(owner).name == "두부조림"


def test_an_old_list_of_texts_is_refused_with_what_to_send(owner: User, token: str) -> None:
    said, fields = _refused(token, _add(TOFU, OLD))

    assert list(fields) == ["changes.0.steps"]
    for words in (
        "글로 보낸 순서: 1, 2번째",
        "조리법(method)",
        "불(heat)·시간(seconds)·끝낼 상태(until)",
        "도구 설명이 옛것이면 새 대화에서 다시 저장해 주세요.",
    ):
        assert words in said
    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    (schema,) = [t["inputSchema"] for t in listed if t["name"] == "apply_changes"]
    for model in ("RecipeAdd", "RecipeUpdate"):
        items = schema["$defs"][model]["properties"]["steps"]
        items = items.get("items") or items["anyOf"][0]["items"]
        assert items == {"$ref": "#/$defs/StepInput"}
    assert schema["$defs"]["StepInput"]["properties"]["method"]["enum"] == list(REQUIRED)


def test_the_tool_and_the_server_say_how_to_write_a_recipe(token: str) -> None:
    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    (tool,) = [t for t in listed if t["name"] == "apply_changes"]
    for words in (
        "손질·섞기·밥솥·담기·그 밖: 더 없음",
        "재우기: 시간(seconds)",
        "전자레인지: 전력(watts)·시간(seconds)·끝낼 상태(until)",
    ):
        assert words in tool["description"]
    found = tool["inputSchema"]["$defs"]["StepInput"]
    assert "두 번 바뀌면 줄을 나눈다" in found["description"]
    assert "초로" in found["properties"]["seconds"]["description"]
    until = found["properties"]["until"]["description"]
    assert "눈이나 소리" in until and "덜 익으면 위험한" in until
    said = " ".join(settings.SANDCORP_KIT["MCP"]["INSTRUCTIONS"].split())
    for words in ("조리 도구", "어림이라고 알리고", "바로잡아 주면 그 값으로 레시피를 고친다"):
        assert words in said


def test_saving_what_was_read_makes_no_batch(owner: User, token: str) -> None:
    _apply(token, _add(TOFU, [CUT, SIMMER]))
    read = result(call(token, "get_recipe", {"id": str(_held(owner).pk)}))

    saved = _apply(token, _update(owner, ingredients=read["ingredients"], steps=read["steps"]))

    assert saved["batch"] is None and _held(owner).version == 1


def test_old_text_steps_come_back_after_undo(owner: User, token: str) -> None:
    _person_save(owner, services.AddRecipe("두부조림", 2, steps=OLD))
    edited = _person_save(
        owner, services.UpdateRecipe(str(_held(owner).pk), 1, steps=[OLD[0], "더 조린다."])
    )

    result(call(token, "undo_change", {"batch": edited}))
    assert _held(owner).steps == OLD

    boxed = _apply(token, _update(owner, ingredients=TOFU, steps=[CUT, SIMMER]))
    undone = result(call(token, "undo_change", {"batch": boxed["batch"]}))
    assert (_held(owner).steps, _held(owner).ingredients) == (OLD, [])
    # 되돌리기를 되돌리면 칸이 그대로 돌아온다.
    result(call(token, "undo_change", {"batch": undone["batch"]}))
    assert _held(owner).steps == [CUT, SIMMER]


def test_undo_keeps_values_that_would_not_pass_a_new_save(owner: User, token: str) -> None:
    loose = [{"text": "볶는다", "method": "볶기"}]
    _person_save(owner, services.AddRecipe("두부조림", 2, [records.Ingredient("두부")], loose))
    changed = _apply(token, _update(owner, ingredients=[TOFU[0]], steps=[CUT]))

    result(call(token, "undo_change", {"batch": changed["batch"]}))

    assert _held(owner).steps == loose
