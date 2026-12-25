"""집 화면의 사람별 못 먹는 것·싫어하는 것: 보기, 고치기, 비교, 기록."""

from typing import Any

import pytest
from django.contrib.auth.models import User

from config.tests.support import at_home
from stock import services
from web.tests.test_house_pages import edit_fields, household, info, page

pytestmark = pytest.mark.django_db


def rows(*diners: tuple[str, str, str], **values: str) -> dict[str, Any]:
    """서랍이 보내는 꼴: 사람마다 같은 이름의 칸이 한 벌씩."""
    return edit_fields(**values) | {
        "diners": "1",
        "diner_nickname": [nickname for nickname, _, _ in diners],
        "diner_cannot_eat": [cannot_eat for _, cannot_eat, _ in diners],
        "diner_dislikes": [dislikes for _, _, dislikes in diners],
    }


def save(user: User, version: int, **changes: Any) -> None:
    with at_home(user) as principal:
        services.apply_changes(principal, [services.UpdateHome(version, **changes)])


def held(user: User) -> list[tuple[str, list[str], list[str]]]:
    return [(d["nickname"], d["cannot_eat"], d["dislikes"]) for d in info(user).diners]


def test_the_owner_adds_edits_and_removes_diners() -> None:
    boss, owner, _, _, _ = household()

    added = page(
        boss.post(
            "/house/edit/",
            rows((" 나 ", "땅콩", ""), ("", " ", ""), ("짝", "새우, 게", "가지")),
            follow=True,
        )
    )
    assert "집 정보를 고쳤습니다." in added
    assert held(owner) == [("나", ["땅콩"], []), ("짝", ["새우", "게"], ["가지"])]

    form = page(boss.get("/house/edit/"))
    assert 'name="diner_nickname" value="짝"' in form and 'value="새우, 게"' in form
    assert 'name="del_diner" value="2"' in form and 'aria-label="짝 빼기"' in form

    boss.post("/house/edit/", rows(("짝", "새우", "오이"), version="2"))
    assert held(owner) == [("짝", ["새우"], ["오이"])]

    boss.post("/house/edit/", rows(version="3"))
    assert held(owner) == []


def test_the_page_tells_the_shared_lists_from_each_diner() -> None:
    boss, owner, kin, _, _ = household()
    save(owner, 1, cannot_eat=["우유"], dislikes=["오이"])
    before = page(boss.get("/house/"))
    assert "모두</h3>" in before and "우유" in before and "사람별</h3>" not in before

    save(owner, 2, diners=[services.Diner("짝", ["새우"], [])])

    for web in (boss, kin):
        shown = page(web.get("/house/"))
        shared, each = shown.split("사람별</h3>")
        assert "모두</h3>" in shared and "우유" in shared and "새우" not in shared
        assert "<dt>짝</dt>" in each and "새우" in each and "우유" not in each.split("</dl>")[0]


def test_family_only_reads_diners() -> None:
    _, owner, kin, _, _ = household()
    save(owner, 1, diners=[services.Diner("나")])

    assert 'id="edit-home"' not in page(kin.get("/house/"))
    assert kin.get("/house/edit/").status_code == 403
    assert kin.post("/house/edit/", rows(version="2")).status_code == 403
    for button in ("add_diner", "del_diner"):
        assert kin.post("/house/edit/", rows(version="2") | {button: "1"}).status_code == 403
    assert held(owner) == [("나", [], [])]


def test_a_refused_diner_is_marked_on_its_own_row_and_keeps_the_input() -> None:
    boss, owner, _, _, _ = household()

    refused = boss.post("/house/edit/", rows(("나", "땅콩", ""), ("나", "", "가지")))

    shown = page(refused)
    assert refused.status_code == 400
    assert 'id="e-diner-2-nickname" role="alert">2번째 사람의 별명이 1번째 사람과' in shown
    assert "e-diner-1-nickname" not in shown
    assert 'value="가지"' in shown and 'value="땅콩"' in shown
    second = shown.split('name="diner_nickname"')[2]
    assert "autofocus" in second.split(">")[0]

    long = page(boss.post("/house/edit/", rows(("", "가" * 51, ""))))
    assert "1번째 사람의 별명을 적어 주세요." in long
    assert "1번째 사람의 못 먹는 것: 한 줄은 50자까지입니다." in long
    assert 'id="e-cannot_eat"' not in long

    many = page(boss.post("/house/edit/", rows(*[(str(n), "", "") for n in range(51)])))
    assert "사람은 50명까지입니다." in many
    assert info(owner).version == 1


def test_rows_are_added_and_removed_without_saving_when_there_is_no_script() -> None:
    boss, owner, _, _, _ = household()

    added = page(boss.post("/house/edit/", rows(("나", "", "")) | {"add_diner": "1"}))
    assert 'name="del_diner" value="2"' in added
    assert "autofocus" in added.split('name="diner_nickname"')[2].split(">")[0]

    removed = page(
        boss.post("/house/edit/", rows(("나", "", ""), ("짝", "", "")) | {"del_diner": "1"})
    )
    assert 'value="짝"' in removed and 'value="나"' not in removed
    assert "data-add-row autofocus" in removed
    assert info(owner).version == 1


def test_a_form_opened_before_diners_leaves_them_alone() -> None:
    boss, owner, _, _, _ = household()
    save(owner, 1, diners=[services.Diner("나")])

    boss.post("/house/edit/", edit_fields(people="3", version="2"))

    assert (info(owner).people, held(owner)) == (3, [("나", [], [])])


def test_changed_first_shows_each_diner_and_keeps_mine() -> None:
    boss, owner, _, _, _ = household()
    save(owner, 1, diners=[services.Diner("나", ["땅콩"]), services.Diner("손님")])
    mine = (("나", "땅콩", ""), ("짝", "새우", "가지"))

    refused = boss.post("/house/edit/", rows(*mine))

    asked = page(refused)
    assert refused.status_code == 409
    assert (
        "<dt>사람 · 손님</dt><dd>지금: 못 먹는 것 없음 · 싫어하는 것 없음</dd>"
        "<dd>내 값: 이 사람 없음</dd>" in asked
    )
    assert (
        "<dt>사람 · 짝</dt><dd>지금: 이 사람 없음</dd>"
        "<dd>내 값: 못 먹는 것 새우 · 싫어하는 것 가지</dd>" in asked
    )
    assert "<dt>사람 · 나</dt>" not in asked
    assert 'name="diners" value="1"' in asked and 'name="diner_nickname" value="짝"' in asked

    boss.post("/house/edit/", rows(*mine, version="2") | {"keep": "mine"})

    assert held(owner) == [("나", ["땅콩"], []), ("짝", ["새우"], ["가지"])]


def test_the_log_shows_what_changed_for_whom_and_undoes_it() -> None:
    boss, owner, _, _, _ = household()
    save(owner, 1, diners=[services.Diner("나", ["땅콩"]), services.Diner("손님")])
    save(
        owner,
        2,
        cannot_eat=["우유"],
        diners=[services.Diner("나", ["땅콩", "게"]), services.Diner("짝", [], ["가지"])],
    )

    log = page(boss.get("/log/changes/"))

    latest = log.split('<li class="pt-batch')[1]
    for text in ("모두 · 못 먹는 것", "나 · 못 먹는 것", "사람 · 짝", "사람 · 손님"):
        assert f"<span>{text}</span>" in latest
    assert "땅콩, 게" in latest and "싫어하는 것 가지" in latest
    assert "더함" in latest and "뺌" in latest
    assert "나 · 싫어하는 것" not in latest

    number = latest.split('action="/undo/')[1].split("/")[0]
    boss.post(f"/undo/{number}/", {"next": "/log/changes/"})

    assert held(owner) == [("나", ["땅콩"], []), ("손님", [], [])]


def test_the_log_says_when_only_the_order_changed() -> None:
    boss, owner, _, _, _ = household()
    save(owner, 1, diners=[services.Diner("나"), services.Diner("짝")])
    save(owner, 2, diners=[services.Diner("짝"), services.Diner("나")])

    latest = page(boss.get("/log/changes/")).split('<li class="pt-batch')[1]

    assert "순서 바꿈" in latest
