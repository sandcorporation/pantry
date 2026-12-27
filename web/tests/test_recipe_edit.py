"""레시피 고치기 폼. 브라우저가 보낼 칸을 화면에서 읽어 그대로 보낸다."""

from html.parser import HTMLParser
from typing import Any

import pytest
from django.contrib.auth.models import User
from django.test import Client

from config.tests.support import at_home
from stock import records
from stock.models import Batch, Recipe
from web.tests.test_record_pages import LOG, batch_html, recipe, save
from web.tests.test_stock_pages import page, signed_in, undo_url

pytestmark = pytest.mark.django_db


class Form(HTMLParser):
    """서랍의 폼이 보낼 것. 브라우저처럼 `<template>` 은 빼고, 한 줄 칸의 줄바꿈은 지우고,
    여러 줄 칸의 줄바꿈은 CRLF 로 보낸다."""

    def __init__(self, html: str) -> None:
        super().__init__()
        self.action = ""
        self.fields: list[list[str]] = []
        self.invalid: list[str] = []
        self.focused: list[str] = []
        self.html = html
        self._inside = self._template = False
        self._area: list[str] | None = None
        self._select: str | None = None
        self._options: list[tuple[str | None, bool]] = []
        self._option: list[str] | None = None
        self.feed(html.replace("\r\n", "\n").replace("\r", "\n"))

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        held = dict(attrs)
        if tag == "dialog":
            self._inside = True
        if not self._inside:
            return
        if tag == "template":
            self._template = True
        if self._template:
            return
        name = held.get("name")
        if "autofocus" in held:
            self.focused.append(held.get("id") or f"{name}={held.get('value')}")
        if held.get("aria-invalid") == "true":
            self.invalid.append(name or "")
        if tag == "form":
            self.action = held.get("action") or ""
        elif tag == "input" and name and name != "csrfmiddlewaretoken":
            value = held.get("value") or ""
            # hidden 칸은 줄바꿈을 그대로 두고 CRLF 로 보낸다.
            keep = held.get("type") == "hidden"
            self.fields.append([name, value.replace("\n", "\r\n" if keep else "")])
        elif tag == "textarea":
            self._area = [name or "", ""]
        elif tag == "select":
            self._select, self._options = name or "", []
        elif tag == "option":
            self._option = [held.get("value") or "", "value" in held, "selected" in held]  # type: ignore[list-item]

    def handle_data(self, data: str) -> None:
        if self._area is not None:
            self._area[1] += data
        if self._option is not None and not self._option[1]:
            self._option[0] += data

    def handle_endtag(self, tag: str) -> None:
        if tag == "template":
            self._template = False
        elif tag == "dialog":
            self._inside = False
        elif tag == "textarea" and self._area is not None:
            name, value = self._area
            self.fields.append([name, value.removeprefix("\n").replace("\n", "\r\n")])
            self._area = None
        elif tag == "option" and self._option is not None:
            self._options.append((self._option[0], bool(self._option[2])))
            self._option = None
        elif tag == "select" and self._select is not None:
            chosen = next((value for value, on in self._options if on), self._options[0][0])
            self.fields.append([self._select, chosen or ""])
            self._select = None

    def keys(self) -> list[str]:
        return self.all("step")

    def all(self, name: str) -> list[str]:
        return [value for held, value in self.fields if held == name]

    def step(self, number: int, field: str) -> str:
        """`number` 번째 순서의 칸 이름(1부터)."""
        return f"s-{self.keys()[number - 1]}-{field}"

    def put(self, name: str, value: str, at: int = 0) -> None:
        [field for field in self.fields if field[0] == name][at][1] = value

    def data(self, **extra: str) -> dict[str, list[str]]:
        sent: dict[str, list[str]] = {}
        for name, value in self.fields:
            sent.setdefault(name, []).append(value)
        return sent | {name: [value] for name, value in extra.items()}

    def submit(self, web: Client, **button: str) -> Any:
        return web.post(self.action, self.data(**button))


def open_form(web: Client, number: int) -> Form:
    return Form(page(web.get(f"/recipes/{number}/edit/")))


def press(web: Client, form: Form, **button: str) -> Form:
    response = form.submit(web, **button)
    assert response.status_code == 200
    return Form(page(response))


def batches(user: User) -> int:
    with at_home(user):
        return Batch.objects.count()


def held(user: User, number: int) -> Recipe:
    found = recipe(user, number)
    assert found is not None
    return found


def add(user: User, steps: list[object], *ingredients: records.Ingredient) -> int:
    saved = save(user, records.AddRecipe("조림", 2, list(ingredients), steps))
    return int(saved.changes[0].id)


def fill(*names: str) -> list[records.Ingredient]:
    return [records.Ingredient(name, "1") for name in names]


def cook(text: str, **fields: object) -> dict[str, object]:
    return {"text": text, **fields}


EVERY_VALUE: list[object] = [
    "두부를 썬다.",
    "첫 줄\n둘째 줄\r\n셋째 줄",
    cook(
        "조린다\n\n뒤집는다",
        method="조리기",
        heat="중약불",
        seconds=180,
        seconds_to=240,
        until="국물이\n자작해질 때까지",
        ingredients=[{"name": "간장", "amount": "2큰술"}, {"name": "물", "amount": ""}],
    ),
    cook("한 번 더", ingredients=[{"name": "간장", "amount": "1작은술 (마지막에)"}]),
    cook("데친다", seconds=90),
    cook("삭힌다", method="재우기", seconds=3605),
    cook("절인다", seconds=604800),
    cook("30초만", seconds=30),
    cook("조리법 없이 불만", heat="약불"),
    cook("조리법 없이 온도와 전력", celsius=180, watts=700),
    cook("밥", method="밥솥", seconds=1800, seconds_to=2400),
]


def test_saving_the_opened_form_as_it_is_changes_nothing() -> None:
    web, user = signed_in()
    number = add(
        user,
        EVERY_VALUE,
        records.Ingredient("간장", "3\n큰술"),
        records.Ingredient("물", " 한 컵  반"),
    )
    before, made = held(user, number), batches(user)
    form = open_form(web, number)
    assert form.action == f"/recipes/{number}/save-lines/"

    after = form.submit(web)

    assert after.status_code == 302
    assert "바뀐 것이 없습니다." in page(web.get(after["Location"]))
    now = held(user, number)
    assert (now.steps, now.ingredients, now.version) == (before.steps, before.ingredients, 1)
    assert batches(user) == made


def test_the_time_is_shown_in_minutes_and_seconds() -> None:
    web, user = signed_in()
    number = add(user, [cook("데친다", seconds=90, seconds_to=3605)])

    form = open_form(web, number)

    values = [form.all(form.step(1, name))[0] for name in ("minutes", "seconds")]
    ends = [form.all(form.step(1, name))[0] for name in ("to_minutes", "to_seconds")]
    assert (values, ends) == (["1", "30"], ["60", "5"])


def test_values_a_new_save_would_refuse_stay_when_untouched() -> None:
    """되돌리기로 돌아온 값은 지금 검사에 걸려도 손대지 않으면 그대로 둔다."""
    web, user = signed_in()
    number = add(user, ["썬다."])
    odd = [cook("굽는다", method="옛 조리법", heat="센 불", celsius=1)]
    with at_home(user):
        Recipe.objects.filter(pk=number).update(steps=odd)

    form = open_form(web, number)
    form.put("servings", "4")

    assert form.submit(web).status_code == 302
    assert (held(user, number).steps, held(user, number).servings) == (odd, 4)


def test_fifty_steps_with_ingredients_fit_in_one_form() -> None:
    web, user = signed_in()
    names = [f"재료{n}" for n in range(5)]
    lines = [{"name": name, "amount": "1"} for name in names]
    number = add(user, [cook(f"{n}번", ingredients=lines) for n in range(50)], *fill(*names))

    assert open_form(web, number).submit(web).status_code == 302
    assert held(user, number).version == 1


def test_texts_and_fields_of_a_mixed_recipe_are_edited() -> None:
    web, user = signed_in()
    number = add(user, ["두부를 썬다.", cook("조린다", method="조리기", heat="중불"), "담는다."])
    form = open_form(web, number)

    form.put(form.step(1, "method"), "손질")
    form.put(form.step(1, "minutes"), "2")
    form.put(form.step(2, "heat"), "약불")
    form.put(form.step(2, "seconds"), "45")
    form.put(form.step(2, "until"), "윤이 날 때까지")
    form.put(form.step(3, "text"), "그릇에 담는다.")
    after = form.submit(web)

    assert after.status_code == 302
    assert held(user, number).steps == [
        cook("두부를 썬다.", method="손질", seconds=120),
        cook("조린다", method="조리기", heat="약불", seconds=45, until="윤이 날 때까지"),
        "그릇에 담는다.",
    ]
    undo = undo_url(page(web.get(after["Location"])))
    assert "순서 고침" in page(web.get(LOG))
    web.post(undo, {"next": LOG})
    assert held(user, number).steps[0] == "두부를 썬다."


def test_steps_are_added_removed_and_reordered_without_script() -> None:
    web, user = signed_in()
    number = add(user, ["하나", "둘", cook("셋", method="담기")])
    form = open_form(web, number)

    form = press(web, form, down_step=form.keys()[0])
    assert form.all(form.step(2, "text")) == ["하나"]
    assert form.focused == [f"down_step={form.keys()[1]}"]
    form = press(web, form, up_step=form.keys()[2])
    assert form.focused == [f"up_step={form.keys()[1]}"]
    form = press(web, form, del_step=form.keys()[2])
    assert form.focused == [f"del_step={form.keys()[1]}"]
    form = press(web, form, add_step="1")
    assert form.focused == [f"f-s-{form.keys()[2]}-method"]
    form.put(form.step(3, "text"), "넷")

    assert held(user, number).version == 1
    assert form.submit(web).status_code == 302
    assert held(user, number).steps == ["둘", cook("셋", method="담기"), "넷"]


def test_the_ends_of_the_list_do_not_move_and_the_last_removal_points_to_add() -> None:
    web, user = signed_in()
    number = add(user, ["하나"])
    form = open_form(web, number)

    form = press(web, form, up_step=form.keys()[0])
    assert form.focused == [f"up_step={form.keys()[0]}"]
    form = press(web, form, del_step=form.keys()[0])
    assert form.keys() == [] and form.focused == ["add_step=1"]

    assert form.submit(web).status_code == 302
    assert held(user, number).steps == []


def test_step_ingredients_stay_with_their_step() -> None:
    web, user = signed_in()
    number = add(
        user,
        [
            cook("가", ingredients=[{"name": "간장", "amount": "1큰술"}]),
            cook("나", ingredients=[{"name": "물", "amount": "1컵"}]),
            cook("다"),
        ],
        *fill("간장", "물", "파"),
    )
    form = open_form(web, number)
    first, second, third = form.keys()

    form = press(web, form, add_in=third)
    assert form.focused == ["s-3-in_name="]
    form.put(form.step(3, "in_name"), "파")
    form = press(web, form, add_in=first)
    form = press(web, form, del_in=f"{second}:1")
    assert form.focused == [f"add_in={second}"]
    form = press(web, form, down_step=first)
    # 비운 줄과 뺀 줄이 다른 순서의 값을 밀지 않는다.
    form.put(form.step(1, "text"), "")

    assert form.submit(web).status_code == 302
    assert held(user, number).steps == [
        cook("가", ingredients=[{"name": "간장", "amount": "1큰술"}]),
        cook("다", ingredients=[{"name": "파", "amount": ""}]),
    ]


def test_removing_a_step_ingredient_points_to_the_next_one() -> None:
    web, user = signed_in()
    lines = [{"name": "간장", "amount": ""}, {"name": "물", "amount": ""}]
    number = add(user, [cook("가", ingredients=lines)], *fill("간장", "물"))
    form = open_form(web, number)

    form = press(web, form, del_in=f"{form.keys()[0]}:1")

    assert form.focused == [f"del_in={form.keys()[0]}:1"]
    assert form.all(form.step(1, "in_name")) == ["물"]


def test_recipe_ingredient_rows_keep_the_steps_and_point_to_what_is_next() -> None:
    web, user = signed_in()
    number = add(user, [cook("조린다", method="조리기", seconds=90)], *fill("간장", "물"))
    form = open_form(web, number)

    added = press(web, form, add_row="1")
    removed = press(web, added, del_row="1")
    emptied = press(web, press(web, removed, del_row="2"), del_row="1")

    assert added.focused == ["ingredient_name="]
    assert removed.focused == ["del_row=1"]
    assert emptied.focused == ["add-ingr"]
    assert emptied.submit(web).status_code == 302
    assert held(user, number).steps == [cook("조린다", method="조리기", seconds=90)]


def test_only_the_text_is_needed_and_empty_steps_are_dropped() -> None:
    web, user = signed_in()
    number = add(user, [])
    form = open_form(web, number)
    form = press(web, press(web, form, add_step="1"), add_step="1")
    form = press(web, form, add_in=form.keys()[1])

    form.put(form.step(1, "text"), "담는다.")

    assert form.submit(web).status_code == 302
    assert held(user, number).steps == ["담는다."]


def test_wrong_fields_say_why_on_their_step_and_keep_the_values() -> None:
    web, user = signed_in()
    number = add(user, ["하나", "둘"])
    form = open_form(web, number)
    form.put(form.step(1, "minutes"), "한참")
    form.put(form.step(1, "celsius"), "1000")
    form.put(form.step(2, "text"), "")
    form.put(form.step(2, "to_minutes"), "3")
    form.put(form.step(2, "until"), "가" * 201)

    response = form.submit(web)

    assert response.status_code == 400
    html = page(response)
    shown = Form(html)
    first, second = shown.keys()
    for key, field, reason in (
        (first, "celsius", "30℃부터 300℃까지입니다."),
        (first, "seconds", "정수로 적어 주세요."),
        (second, "seconds_to", "범위의 처음인 시간을 함께 적어 주세요."),
        (second, "text", "할 일이 빠졌습니다."),
        (second, "until", "200자까지입니다."),
    ):
        assert f'id="e-s-{key}-{field}" role="alert">{reason}</span>' in html
    assert shown.focused == [f"f-s-{first}-celsius"]
    assert set(shown.invalid) == {
        f"s-{first}-celsius",
        f"s-{first}-minutes",
        f"s-{first}-seconds",
        f"s-{second}-to_minutes",
        f"s-{second}-to_seconds",
        f"s-{second}-text",
        f"s-{second}-until",
    }
    assert shown.all(f"s-{first}-minutes") == ["한참"]
    assert shown.all(f"s-{first}-celsius") == ["1000"]
    assert shown.all(f"s-{second}-until") == ["가" * 201]
    assert "seconds)" not in html and "보내 주세요" not in html
    assert held(user, number).version == 1


def test_a_wrong_name_takes_the_focus_before_a_wrong_step() -> None:
    web, user = signed_in()
    number = add(user, ["하나"])
    form = open_form(web, number)
    form.put("name", "")
    form.put(form.step(1, "seconds"), "0")

    shown = Form(page(form.submit(web)))

    assert shown.focused == ["f-name"]
    assert "1초부터 168시간까지입니다." in shown.html


def test_too_long_step_ingredients_and_too_many_steps_are_said() -> None:
    web, user = signed_in()
    number = add(user, ["하나"], *fill("간장"))
    form = open_form(web, number)
    form = press(web, form, add_in=form.keys()[0])
    form.put(form.step(1, "in_amount"), "가" * 31)

    named = Form(page(form.submit(web)))
    assert "이름을 적거나 그 줄을 빼 주세요." in named.html
    assert named.focused == [f"s-{named.keys()[0]}-in_name="]

    many = open_form(web, number).data()
    many["step"] = [str(n) for n in range(1, 52)]
    many.update({f"s-{n}-text": [f"{n}번"] for n in range(1, 52)})
    response = web.post(form.action, many)
    assert response.status_code == 400
    assert "50개까지입니다." in page(response)


def test_a_temperature_left_after_changing_the_method_is_shown_and_said() -> None:
    web, user = signed_in()
    number = add(user, [cook("굽는다", method="오븐", celsius=180, seconds=600)])
    form = open_form(web, number)
    form.put(form.step(1, "method"), "볶기")

    response = form.submit(web)

    assert response.status_code == 400
    html = page(response)
    key = form.keys()[0]
    assert f'id="e-s-{key}-celsius" role="alert">볶기에는 적지 않습니다. 비워 주세요.<' in html
    shown = Form(html)
    assert shown.all(f"s-{key}-celsius") == ["180"]
    assert shown.focused == [f"f-s-{key}-celsius"]
    assert "pt-level-celsius is-wrong" in html
    assert held(user, number).version == 1
    shown.put(shown.step(1, "celsius"), "")
    assert shown.submit(web).status_code == 302
    assert held(user, number).steps == [cook("굽는다", method="볶기", seconds=600)]


def old_form(**values: Any) -> dict[str, Any]:
    """배포 전 화면이 보내는 칸."""
    form = {
        "name": "조림",
        "servings": "2",
        "ingredient_name": ["간장"],
        "ingredient_amount": ["1"],
        "steps": "썬다.\r\n조린다.",
        "version": "1",
        "request_key": "",
    }
    return form | values


def test_the_form_opened_before_the_deploy_saves_without_touching_unchanged_steps() -> None:
    web, user = signed_in()
    stored: list[object] = ["썬다.\n\n얇게", "조린다."]
    number = add(user, stored, *fill("간장"))
    url = f"/recipes/{number}/edit/"

    web.post(url, old_form(steps="썬다.\r\n\r\n얇게\r\n조린다.", servings="3"))

    assert (held(user, number).steps, held(user, number).servings) == (stored, 3)


def test_the_form_opened_before_the_deploy_saves_changed_steps_as_lines() -> None:
    web, user = signed_in()
    number = add(user, ["썬다.", "조린다."], *fill("간장"))

    web.post(f"/recipes/{number}/edit/", old_form(steps="썬다.\r\n\r\n 끓인다. "))

    assert held(user, number).steps == ["썬다.", "끓인다."]


def test_a_request_without_steps_leaves_them() -> None:
    web, user = signed_in()
    number = add(user, [cook("조린다", method="조리기")], *fill("간장"))
    form = old_form(servings="5")
    del form["steps"]

    web.post(f"/recipes/{number}/edit/", form)

    now = held(user, number)
    assert (now.steps, now.servings) == ([cook("조린다", method="조리기")], 5)


def test_rows_of_the_old_form_become_the_new_form_with_the_steps() -> None:
    web, user = signed_in()
    stored: list[object] = ["썬다.\n얇게", "조린다."]
    number = add(user, stored, *fill("간장"))
    url = f"/recipes/{number}/edit/"

    same = Form(page(web.post(url, old_form(steps="썬다.\r\n얇게\r\n조린다.", add_row="1"))))
    assert same.action == f"/recipes/{number}/save-lines/"
    assert same.all("ingredient_name") == ["간장", ""]
    assert same.all(same.step(1, "text")) == ["썬다.\r\n얇게"]
    assert same.submit(web).status_code == 302
    assert held(user, number).steps == stored

    typed = Form(page(web.post(url, old_form(steps="썬다.\r\n끓인다.", del_row="1"))))
    assert [typed.all(typed.step(n, "text"))[0] for n in (1, 2)] == ["썬다.", "끓인다."]


def test_the_old_form_meets_steps_that_became_fields_and_keeps_either() -> None:
    web, user = signed_in()
    number = add(user, ["썬다.", "조린다."], *fill("간장"))
    boxed = [cook("조린다", method="조리기", heat="중불", seconds=90)]
    save(user, records.UpdateRecipe(str(number), 1, steps=boxed))

    clash = web.post(f"/recipes/{number}/edit/", old_form())

    assert clash.status_code == 409
    shown = Form(page(clash))
    assert shown.action == f"/recipes/{number}/save-lines/"
    assert "가족: 조리기 · 중불 · 1분 30초\n조린다" in shown.html
    assert "내 값: 썬다." in shown.html
    assert shown.submit(web, keep="theirs").status_code == 302
    assert held(user, number).steps == boxed
    assert shown.submit(web, keep="mine").status_code == 302
    assert held(user, number).steps == ["썬다.", "조린다."]


def test_two_edits_of_boxed_steps_are_compared_line_by_line() -> None:
    web, user = signed_in()
    base = cook("조린다", method="조리기", heat="중불", seconds=180)
    number = add(user, ["썬다.", base], *fill("간장", "물"))
    form = open_form(web, number)
    theirs = ["썬다.", {**base, "heat": "약불"}]
    save(user, records.UpdateRecipe(str(number), 1, steps=theirs))

    form.put(form.step(2, "seconds"), "30")
    form.put(form.step(2, "until"), "윤이 날 때까지")
    form = press(web, form, add_in=form.keys()[1])
    form.put(form.step(2, "in_name"), "간장")
    form.put(form.step(2, "in_amount"), "2큰술")
    form = press(web, form, add_step="1")
    form.put(form.step(3, "text"), "담는다.")
    clash = form.submit(web)

    assert clash.status_code == 409
    shown = Form(page(clash))
    assert "1번째 순서" not in shown.html
    assert "가족: 조리기 · 약불 · 3분\n조린다</dd>" in shown.html
    mine = "내 값: 조리기 · 중불 · 3분 30초\n넣는 것: 간장 2큰술\n조린다\n끝낼 상태: 윤이 날 때까지"
    assert mine in shown.html
    assert "가족: 없음" in shown.html and "내 값: 담는다." in shown.html
    assert shown.submit(web, keep="theirs").status_code == 302
    assert held(user, number).steps == theirs

    assert shown.submit(web, keep="mine").status_code == 302
    assert held(user, number).steps == [
        "썬다.",
        cook(
            "조린다",
            method="조리기",
            heat="중불",
            seconds=210,
            until="윤이 날 때까지",
            ingredients=[{"name": "간장", "amount": "2큰술"}],
        ),
        "담는다.",
    ]


def test_wrong_fields_come_before_the_comparison() -> None:
    web, user = signed_in()
    number = add(user, ["썬다."])
    form = open_form(web, number)
    save(user, records.UpdateRecipe(str(number), 1, servings=4))
    form.put(form.step(1, "minutes"), "잠깐")

    wrong = form.submit(web)
    assert wrong.status_code == 400
    fixed = Form(page(wrong))
    fixed.put(fixed.step(1, "minutes"), "1")

    assert fixed.submit(web).status_code == 409


def test_a_change_saved_on_the_web_is_shown_and_undone() -> None:
    web, user = signed_in()
    number = add(user, [cook("조린다", method="조리기", heat="중불")])
    form = open_form(web, number)
    form.put(form.step(1, "heat"), "약불")

    after = form.submit(web)

    undo = undo_url(page(web.get(after["Location"])))
    assert "순서 고침" in batch_html(page(web.get(LOG)), int(undo.split("/")[2]))
    web.post(undo, {"next": LOG})
    assert held(user, number).steps == [cook("조린다", method="조리기", heat="중불")]


def test_pressing_save_twice_saves_once() -> None:
    web, user = signed_in()
    number = add(user, ["썬다.", cook("조린다", method="조리기")], *fill("간장"))
    form = open_form(web, number)
    form.put("request_key", "once")
    form.put("name", " 새 이름 ")
    form.put("ingredient_amount", " 2 ")
    form.put(form.step(1, "minutes"), "02")
    form = press(web, form, add_step="1")
    made = batches(user)

    for _ in range(2):
        after = form.submit(web)
        assert after.status_code == 302
        assert "새 이름 레시피를 고쳤습니다." in page(web.get(after["Location"]))
    assert (batches(user), held(user, number).version) == (made + 1, 2)


def test_pressing_save_twice_on_the_old_form_saves_once() -> None:
    web, user = signed_in()
    number = add(user, ["썬다.", "조린다."], *fill("간장"))
    made = batches(user)

    for _ in range(2):
        form = old_form(steps="썬다.\r\n끓인다.", request_key="once")
        assert web.post(f"/recipes/{number}/edit/", form).status_code == 302
    assert (batches(user), held(user, number).version) == (made + 1, 2)
