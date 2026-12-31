"""식단의 MCP 도구(명세 6절): 도구 호출로 읽고, 넣고, 완료하고, 되돌린다."""

from datetime import timedelta
from decimal import Decimal
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from django.utils.timezone import localdate
from sandcorp_kit.core import clock
from sandcorp_kit.core.models import Tenant

from config.tests.support import Idp, at_home, call, join, open_home, result, rpc
from stock import batches, services
from stock.models import Meal

pytestmark = pytest.mark.django_db

NONE: dict[str, Any] = {"type": "none"}


@pytest.fixture
def owner(idp: Idp) -> User:
    return open_home(idp, "owner", "우리 집")[0]


@pytest.fixture
def token(idp: Idp, owner: User) -> str:
    return idp.token("owner")


def _apply(token: str, *changes: dict[str, Any], **kw: Any) -> dict[str, Any]:
    return result(call(token, "apply_changes", {"changes": list(changes), **kw}))


def _refused(token: str, *changes: dict[str, Any]) -> dict[str, Any]:
    body = call(token, "apply_changes", {"changes": list(changes)}).json()
    assert body["result"]["isError"], body
    value: dict[str, Any] = body["result"]["structuredContent"]
    return value


def _pantry(token: str) -> dict[str, Any]:
    return result(call(token, "get_pantry"))


def _meal(token: str, meal_id: str) -> dict[str, Any]:
    return result(call(token, "get_meal", {"id": meal_id}))


def _day(days: int) -> str:
    return (localdate(clock.now()) + timedelta(days=days)).isoformat()


def _count(name: str, count: int, unit: str) -> dict[str, Any]:
    return {"type": "count", "name": name, "count": count, "unit": unit}


def _line(name: str, use: dict[str, Any], amount: str = "") -> dict[str, Any]:
    return {"name": name, "amount": amount, "kcal": None, "use": use}


def _new(name: str, *lines: dict[str, Any], **fields: Any) -> dict[str, Any]:
    """AI 가 새로 만든 요리 — 재료는 모두 순서에 넣는다."""
    used = [{"name": line["name"]} for line in lines]
    steps = [{"method": "손질", "text": "손질한다", "ingredients": used}]
    change = {"op": "add", "target": "meal", "name": name}
    return {**change, "ingredients": list(lines), "steps": steps, **fields}


def _stock(name: str, amount: dict[str, Any]) -> dict[str, Any]:
    return {"op": "add", "target": "stock", "name": name, "amount": amount}


def _held(count: int, unit: str) -> dict[str, Any]:
    return {"kind": "count", "count": count, "unit": unit}


def _on(op: str, target: str, row: dict[str, Any], **fields: Any) -> dict[str, Any]:
    return {"op": op, "target": target, "id": row["id"], "version": row["version"], **fields}


def _amounts(token: str) -> dict[str, tuple[str, float | None]]:
    return {
        row["name"]: (row["amount"]["kind"], row["amount"]["count"])
        for row in _pantry(token)["stock"]
    }


def _named(token: str, name: str) -> dict[str, Any]:
    meals: list[dict[str, Any]] = _pantry(token)["meals"]
    (found,) = [meal for meal in meals if meal["name"] == name]
    return found


def _week(token: str) -> None:
    """S1 의 재고와 식단."""
    _apply(
        token,
        _stock("두부", _held(2, "모")),
        _stock("대파", {"kind": "plenty"}),
        _stock("계란", _held(10, "개")),
    )
    little = {"type": "state", "name": "대파", "left": "little"}
    monday = {"planned_on": _day(1), "slot": "저녁"}
    _apply(
        token,
        _new("두부찌개", _line("두부", _count("두부", 1, "모")), _line("대파", little), **monday),
        _new("계란말이", _line("계란", _count("계란", 3, "개")), **monday),
        _new(
            "두부조림",
            _line("두부", _count("두부", 2, "모"), "2모"),
            planned_on=_day(3),
            slot="저녁",
        ),
    )


# ── 시나리오 ─────────────────────────────────────────────────────────────────


def test_meals_show_what_is_missing_and_removing_one_clears_its_line(token: str) -> None:
    """S1, S2."""
    _week(token)
    _apply(token, {"op": "add", "target": "shopping", "name": "우유"})

    seen = _pantry(token)

    assert [(m["name"], m["planned_on"], m["slot"]) for m in seen["meals"]] == [
        ("두부찌개", _day(1), "저녁"),
        ("계란말이", _day(1), "저녁"),
        ("두부조림", _day(3), "저녁"),
    ]
    stew = _named(token, "두부조림")
    assert stew["missing"] == [
        {"name": "두부", "amount": "2모", "stock": "두부", "short": 1.0, "unit": "모"}
    ]
    assert seen["meal_shopping"] == [
        {"name": "두부", "count": 1.0, "unit": "모", "checked": False, "meal_ids": [stew["id"]]}
    ]
    assert _amounts(token)["두부"] == ("count", 2.0)

    _apply(token, _on("remove", "meal", stew))

    after = _pantry(token)
    assert after["meal_shopping"] == []
    assert [row["name"] for row in after["shopping"]] == ["우유"]


def test_add_complete_and_undo_one_after_another(token: str) -> None:
    """S8 — 「다 썼다」는 지금 개수를 쓴 양으로 보낸다. 넣기 → 완료 → 되돌리기."""
    _apply(token, _stock("두부", _held(2, "모")))
    added = _apply(token, _new("찌개", _line("두부", _count("두부", 1, "모"))))
    meal = added["changes"][0]["after"]

    done = _apply(
        token,
        _on("complete", "meal", meal, uses=[{"line": 0, "count": 2, "unit": "모"}]),
    )

    seen = _pantry(token)
    # 0개가 된 줄은 재고에 보이지 않는다.
    assert "두부" not in _amounts(token)
    assert [row["menu"] for row in seen["cooked"]] == ["찌개"]
    assert (seen["meals"], done["lacked"]) == ([], [])

    result(call(token, "undo_change", {"batch": done["batch"]}))

    back = _pantry(token)
    assert _amounts(token)["두부"] == ("count", 2.0)
    assert (back["cooked"], [m["name"] for m in back["meals"]]) == ([], ["찌개"])


def test_a_new_dish_becomes_a_recipe_only_when_saved(token: str) -> None:
    """S13."""
    added = _apply(token, _new("비빔국수", _line("소면", NONE, "200g"), servings=2))
    done = _apply(token, _on("complete", "meal", added["changes"][0]["after"]))
    meal = next(c["after"] for c in done["changes"] if c["target"] == "meal")
    assert _pantry(token)["recipes"] == []

    _apply(token, _on("save_recipe", "meal", meal, overwrite=False))

    assert [row["name"] for row in _pantry(token)["recipes"]] == ["비빔국수"]


def test_a_checked_line_bought_through_the_ai_goes_in_once(owner: User, token: str) -> None:
    """S22."""
    _apply(token, _new("찌개", _line("두부", _count("두부", 1, "모"))))
    with at_home(owner) as principal:
        services.check_meal_line(principal, "두부", "모", Decimal(1))
    assert _pantry(token)["meal_shopping"][0]["checked"] is True

    _apply(token, _stock("두부", _held(1, "모")))
    finished = result(call(token, "finish_shopping"))

    assert finished["stocked"] == []
    assert [row["amount"]["count"] for row in _pantry(token)["stock"]] == [1.0]


# ── 쓸 재고 ──────────────────────────────────────────────────────────────────


def test_every_ingredient_needs_a_use_and_the_refusal_names_it(token: str) -> None:
    lines = [_line("두부", NONE), {"name": "대파", "kcal": None}]

    refused = _refused(token, _new("찌개", *lines))

    assert list(refused["fields"]) == ["changes.0.ingredients"]
    assert "「대파」" in refused["message"]
    assert "「두부」" not in refused["message"]
    assert _pantry(token)["meals"] == []


def test_an_imported_recipe_needs_uses_and_scales_the_amounts_not_sent(
    owner: User, token: str
) -> None:
    ingredients = [services.Ingredient("두부", "1모"), services.Ingredient("물", "1컵")]
    with at_home(owner) as principal:
        services.apply_changes(principal, [services.AddRecipe("찌개", 2, ingredients, [])])
    recipe = _pantry(token)["recipes"][0]["id"]
    add = {"op": "add", "target": "meal", "recipe_id": recipe, "servings": 4}

    refused = _refused(token, add)

    assert "「두부」·「물」" in refused["message"]
    assert _pantry(token)["meals"] == []

    uses = [
        {"name": "두부", "use": _count("두부", 2, "모")},
        {"name": "물", "use": NONE},
    ]
    saved = _apply(token, {**add, "ingredients": uses})

    meal = _meal(token, saved["changes"][0]["after"]["id"])
    assert [(x["line"], x["name"], x["amount"], x["use"]) for x in meal["ingredients"]] == [
        (0, "두부", "2모", {"type": "count", "name": "두부", "count": "2", "unit": "모"}),
        (1, "물", "2컵", NONE),
    ]
    assert meal["recipe_id"] == recipe

    # 고치기에서 재료를 안 보내면 쓸 재고는 인분에 맞춰 그대로 둔다.
    _apply(token, _on("update", "meal", meal, servings=2))
    meal = _meal(token, meal["id"])
    assert meal["ingredients"][0]["use"]["count"] == "1"

    # 읽은 쓸 재고를 그대로 다시 보낸다.
    again = [{"name": x["name"], "use": x["use"]} for x in meal["ingredients"]]
    _apply(token, _on("update", "meal", meal, ingredients=again, slot="안 정함"))

    removed = result(call(token, "get_recipe", {"id": recipe}))
    _apply(token, _on("remove", "recipe", removed))
    assert _meal(token, meal["id"])["recipe_id"] is None


def test_a_use_of_an_unknown_type_is_named(token: str) -> None:
    refused = _refused(token, _new("찌개", _line("두부", {"type": "some"})))

    assert refused["fields"] == {
        "changes.0.ingredients.0.use": ["type 에 count·state·none 중 하나를 보내 주세요."]
    }


@pytest.mark.parametrize(
    "amount", [_held(2, "팩"), {"kind": "little"}], ids=["other-unit", "little-only"]
)
def test_a_count_the_stock_cannot_take_is_refused_with_the_rows(
    token: str, amount: dict[str, Any]
) -> None:
    _apply(token, _stock("두부", amount))

    refused = _refused(token, _new("찌개", _line("두부", _count("두부", 1, "모"))))

    assert list(refused["fields"]) == ["changes.0.ingredients"]
    assert "지금 값" in refused["message"]
    assert "두부" in refused["message"].split("지금 값")[1]
    assert _pantry(token)["meals"] == []


# ── 완료 ─────────────────────────────────────────────────────────────────────


def test_completing_with_uses_and_extra_answers_what_lacked_and_saves_once(token: str) -> None:
    _apply(token, _stock("두부", _held(1, "모")), _stock("계란", _held(10, "개")))
    added = _apply(
        token,
        _new(
            "찌개",
            _line("두부", _count("두부", 1, "모")),
            _line("계란", _count("계란", 2, "개")),
        ),
    )
    meal = added["changes"][0]["after"]
    complete = _on(
        "complete",
        "meal",
        meal,
        uses=[{"line": 0, "count": 3}],
        extra=[{"name": "대파", "left": "none"}],
    )

    first = _apply(token, complete, request_key="one")
    second = _apply(token, complete, request_key="one")

    assert first["lacked"] == [
        {"name": "두부", "result": "short", "short": "2", "unit": "모", "reason": "모자람"},
        {"name": "대파", "result": "absent", "short": "", "unit": "", "reason": "재고에 없음"},
    ]
    assert (second["batch"], second["lacked"]) == (first["batch"], first["lacked"])
    assert _amounts(token) == {"계란": ("count", 8.0)}
    assert len(_pantry(token)["cooked"]) == 1


def test_refusals_are_named_as_the_input_has_them(token: str) -> None:
    added = _apply(token, _new("찌개", _line("물", NONE), _line("소금", NONE)))
    meal = added["changes"][0]["after"]

    refused = _refused(
        token,
        _on(
            "complete",
            "meal",
            meal,
            uses=[{"line": 1, "count": 1, "left": "none"}],
            cooked_on=_day(1),
        ),
    )

    assert set(refused["fields"]) == {"changes.0.uses.0", "changes.0.cooked_on"}

    _apply(token, _on("complete", "meal", meal))
    done = _meal(token, meal["id"])

    refused = _refused(token, _on("remove", "meal", done))

    assert list(refused["fields"]) == ["changes.0.id"]


def test_a_changed_recipe_is_overwritten_with_the_version_it_told(owner: User, token: str) -> None:
    with at_home(owner) as principal:
        services.apply_changes(principal, [services.AddRecipe("죽", 2, [], [])])
    recipe = _pantry(token)["recipes"][0]["id"]
    added = _apply(token, {"op": "add", "target": "meal", "recipe_id": recipe})
    meal = added["changes"][0]["after"]
    with at_home(owner) as principal:
        services.apply_changes(principal, [services.UpdateRecipe(recipe, 1, name="흰죽")])
    save = _on("save_recipe", "meal", meal, overwrite=True)

    refused = _refused(token, save)

    assert list(refused["fields"]) == ["changes.0.confirmed_version"]
    assert "version 2" in refused["message"]
    _apply(token, {**save, "confirmed_version": 2})
    assert [row["name"] for row in _pantry(token)["recipes"]] == ["죽"]


# ── 읽기와 권한 ──────────────────────────────────────────────────────────────


def test_get_pantry_asks_the_database_the_same_however_many_meals(token: str) -> None:
    def fill(*numbers: int) -> None:
        for n in numbers:
            _apply(token, _new(f"요리{n}", _line(f"재료{n}", _count(f"재료{n}", 1, "개"))))

    def queries() -> int:
        with CaptureQueriesContext(connection) as seen:
            _pantry(token)
        return len(seen)

    fill(1)
    one = queries()
    fill(2, 3, 4, 5)

    assert queries() == one


def test_get_pantry_reads_the_meals_and_what_they_lack_together(token: str) -> None:
    lines = (_line("물", NONE), _line("두부", _count("두부", 1, "모")))
    _apply(token, _new("국", *lines))
    turned = False

    def turn_after_the_first_read(
        execute: Any, sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal turned
        result = execute(sql, params, many, context)
        if not turned and sql.startswith("SELECT") and 'FROM "stock_meal"' in sql:
            turned = True
            row = Meal.objects.get()
            Meal.objects.filter(pk=row.pk).update(ingredients=row.ingredients[::-1])
        return result

    with connection.execute_wrapper(turn_after_the_first_read):
        meal = _pantry(token)["meals"][0]

    assert turned
    assert [line["name"] for line in meal["missing"]] == ["두부"]


@pytest.mark.parametrize("who", ["read-only-connection", "reader"])
def test_who_only_reads_gets_the_meal_and_is_refused_to_save(
    idp: Idp, token: str, who: str
) -> None:
    added = _apply(token, _new("국", _line("물", NONE)))
    meal = added["changes"][0]["after"]
    if who == "reader":
        join(idp.login(Client(), "reader"), Tenant.objects.get(), "reader")
        theirs = idp.token("reader")
    else:
        theirs = idp.token("owner", "pantry.read")

    assert _meal(theirs, meal["id"])["name"] == "국"
    for change in (_new("죽", _line("쌀", NONE)), _on("complete", "meal", meal)):
        response = call(theirs, "apply_changes", {"changes": [change]})
        # 쓰기 범위가 없는 연결은 문에서, 「읽기만」은 저장에서 거절된다.
        if who == "reader":
            refused = response.json()["result"]["structuredContent"]
            assert refused["error"] == "insufficient_scope"
        else:
            assert response.status_code == 403, response.content
    assert [m["name"] for m in _pantry(token)["meals"]] == ["국"]


def test_another_homes_meal_is_the_same_as_no_meal(idp: Idp, token: str) -> None:
    added = _apply(token, _new("국", _line("물", NONE)))
    meal = added["changes"][0]["after"]
    open_home(idp, "other", "남의 집")
    other = idp.token("other")

    def answers(number: str) -> list[object]:
        read = call(other, "get_meal", {"id": number}).json()["result"]
        saved = _refused(other, _on("complete", "meal", {**meal, "id": number}))
        return [read, saved["fields"]]

    assert answers(meal["id"]) == answers("999999")


def test_the_tools_say_how_to_plan_and_complete(token: str) -> None:
    listed = rpc("tools/list", token=token).json()["result"]["tools"]
    said = {tool["name"]: " ".join(tool["description"].split()) for tool in listed}

    for words in (
        "저장된 레시피",
        "지금 재고",
        "meal complete",
        "여쭙",
        "따로 넣지 않는다",
        "지금 개수를 count 로",
    ):
        assert words in said["apply_changes"], words
    assert "식단 줄" in said["finish_shopping"]
    assert "웹에서만" in said["finish_shopping"]


# ── 배포가 겹칠 때 ───────────────────────────────────────────────────────────


@pytest.mark.parametrize(
    ("change", "fingerprint"),
    [
        (
            services.AddStock("두부", amount="count", count=Decimal(2), unit="모"),
            "08d4ced5f5773a7ac3b42660a5354e31baa3fbb93c95d9d8a0f00f46e2b819cc",
        ),
        (
            services.UseStock(name="두부", count=Decimal(1)),
            "e0746200613061553edc3c88f49c37b89d94d412cd922911b6ec4e59aa581d88",
        ),
        (
            services.AddShopping("우유"),
            "bf712d53878d7dd7449e30954752ae90ded5b413dbb6c8a8a6106005a15aad57",
        ),
        (
            services.AddCook("죽"),
            "fc30779aff1ae137b523f99f6c4d8bd25285c8c501a83b411cdb873d44cc17b9",
        ),
    ],
    ids=["stock-add", "stock-use", "shopping-add", "cook-add"],
)
def test_changes_from_before_meals_keep_their_fingerprint(
    change: services.AnyChange, fingerprint: str
) -> None:
    assert batches.digest([change]) == fingerprint
