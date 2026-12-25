"""집 화면의 사람별 못 먹는 것·싫어하는 것: 보기, 한 사람씩 저장, 비교, 기록."""

import logging
import re
from html.parser import HTMLParser
from typing import Any
from urllib.parse import quote

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent

from config.tests.support import at_home
from stock import services
from web.tests.test_house_pages import edit_fields, household, info, page

pytestmark = pytest.mark.django_db

NEW = "/house/diners/new/"
NOT_SAVED = "사람별 내용은 저장되지 않았습니다."
MOVED = "다른 사람이 먼저 고쳤습니다"
# 주소·감사 기록·로그에서 값으로 찾는 표지.
NICK = "별명표지7q"
AVOID = "못먹는표지7q"
HATE = "싫어하는표지7q"

type Form = dict[str, list[str]]


class _Drawer(HTMLParser):
    """서랍의 폼이 그대로 보낼 칸(숨은 칸과 글 칸)."""

    def __init__(self) -> None:
        super().__init__()
        self.sent: Form = {}
        self._inside = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        found = dict(attrs)
        if tag == "dialog":
            self._inside = found.get("id") == "drawer"
        name = found.get("name")
        if self._inside and tag == "input" and name and name != "csrfmiddlewaretoken":
            self.sent.setdefault(name, []).append(found.get("value") or "")

    def handle_endtag(self, tag: str) -> None:
        if tag == "dialog":
            self._inside = False


def sent_by(html: str) -> Form:
    drawer = _Drawer()
    drawer.feed(html)
    return drawer.sent


def opened(web: Client, url: str) -> Form:
    response = web.get(url)
    assert response.status_code == 200
    return sent_by(page(response))


def typed(form: Form, **values: str) -> Form:
    return form | {name: [value] for name, value in values.items()}


def press(web: Client, url: str, form: Form, **button: str) -> Any:
    return web.post(url, typed(form, **button))


def added(web: Client, nickname: str, cannot_eat: str = "", dislikes: str = "") -> Any:
    form = opened(web, NEW)
    form = typed(form, nickname=nickname, cannot_eat=cannot_eat, dislikes=dislikes)
    return press(web, NEW, form, intent="save")


def at(number: int) -> str:
    return f"/house/diners/{number}/"


def save(user: User, *changes: services.AnyChange) -> None:
    with at_home(user) as principal:
        services.apply_changes(principal, changes)


def held(user: User) -> list[tuple[str, list[str], list[str]]]:
    return [(d["nickname"], d["cannot_eat"], d["dislikes"]) for d in info(user).diners]


def followed(web: Client, response: Any) -> str:
    assert response.status_code == 302, page(response)
    return page(web.get(response["Location"]))


def test_the_family_adds_edits_and_removes_a_diner_one_at_a_time() -> None:
    boss, owner, kin, _, _ = household()

    form = opened(kin, NEW)
    assert set(form) == {"request_key", "nickname", "cannot_eat", "can_eat", "dislikes"}
    assert "「나」나 실명 대신 부르는 별명을 적어 주세요" in page(kin.get(NEW))
    shown = followed(kin, added(kin, " 콩이 ", "땅콩", "가지, 오이, 가지"))

    assert "콩이를 더했습니다." in shown and 'action="/undo/' in shown
    assert re.search(r'id="diner-1"[^>]*autofocus', shown)
    assert held(owner) == [("콩이", ["땅콩"], ["가지", "오이"])]
    assert "콩이" in page(boss.get("/house/"))

    edit = opened(kin, at(1))
    assert edit["was_nickname"] == ["콩이"] and edit["was_dislikes"] == ["가지", "오이"]
    assert edit["dislikes"] == ["가지, 오이"]
    changed = followed(
        kin, press(kin, at(1), typed(edit, nickname="첫째", dislikes="게"), intent="save")
    )

    assert "첫째를 고쳤습니다." in changed
    assert held(owner) == [("첫째", ["땅콩"], ["게"])]

    removed = followed(kin, press(kin, at(1), opened(kin, at(1)), intent="remove"))

    assert "첫째를 뺐습니다." in removed
    assert re.search(r'id="add-diner"[^>]*autofocus', removed)
    assert held(owner) == []
    undo = "/undo/" + removed.split('action="/undo/')[1].split('"')[0]
    kin.post(undo, {"next": "/house/"})
    assert held(owner) == [("첫째", ["땅콩"], ["게"])]


def test_both_see_the_buttons_and_the_section_even_when_nobody_is_written() -> None:
    boss, owner, kin, _, _ = household()

    for web in (boss, kin):
        shown = page(web.get("/house/"))
        assert 'href="/house/edit/"' in shown and f'href="{NEW}"' in shown
        assert "사람별</h3>" in shown and "적은 사람이 없습니다" in shown

    shrimp = services.Diner("짝", ["새우"])
    save(owner, services.UpdateHome(1, cannot_eat=["우유"], diners=[shrimp]))

    for web in (boss, kin):
        shared, each = page(web.get("/house/")).split("사람별</h3>")
        assert "모두</h3>" in shared and "우유" in shared and "새우" not in shared
        people = each.split("</ul>")[0]
        assert "새우" in people and "우유" not in people
        assert f'href="{at(1)}"' in people and 'aria-label="짝 고치기"' in people


def test_the_home_form_neither_sends_nor_changes_the_people() -> None:
    _, owner, kin, _, _ = household()
    save(owner, services.AddDiner(services.Diner("콩이", ["땅콩"])))

    form = opened(kin, "/house/edit/")
    assert set(form) == {"version", "name", "people", "cannot_eat", "dislikes", "tools"}
    assert "콩이" not in page(kin.get("/house/edit/")).split('id="drawer"')[1]
    saved = followed(kin, press(kin, "/house/edit/", typed(form, people="3")))

    assert NOT_SAVED not in saved
    assert (info(owner).people, held(owner)) == (3, [("콩이", ["땅콩"], [])])


@pytest.mark.parametrize("second", ["add", "edit", "remove"])
def test_two_open_forms_for_different_people_both_save(second: str) -> None:
    boss, owner, kin, _, _ = household()
    save(owner, services.UpdateHome(1, diners=[services.Diner("콩이"), services.Diner("첫째")]))
    mine = typed(opened(boss, NEW if second == "add" else at(1)), dislikes="오이")
    theirs = opened(kin, NEW if second == "add" else at(2))
    expected: list[tuple[str, list[str], list[str]]]

    if second == "add":
        press(boss, NEW, typed(mine, nickname="둘째"), intent="save")
        answer = press(kin, NEW, typed(theirs, nickname="셋째"), intent="save")
        expected = [
            ("콩이", [], []),
            ("첫째", [], []),
            ("둘째", [], ["오이"]),
            ("셋째", [], []),
        ]
    else:
        press(boss, at(1), mine, intent="save")
        answer = press(
            kin,
            at(2),
            typed(theirs, cannot_eat="게"),
            intent="remove" if second == "remove" else "save",
        )
        expected = [("콩이", [], ["오이"]), ("첫째", ["게"], [])]
        expected = expected[:1] if second == "remove" else expected

    assert answer.status_code == 302
    assert held(owner) == expected


def clashed() -> tuple[Client, User, Client, Any]:
    """둘이 같은 사람의 폼을 열고, 집주인이 먼저 저장했다."""
    boss, owner, kin, _, _ = household()
    save(
        owner,
        services.UpdateHome(
            1, diners=[services.Diner("콩이", ["땅콩"], ["가지"]), services.Diner("첫째", ["게"])]
        ),
    )
    mine = typed(opened(kin, at(1)), dislikes="오이")
    press(boss, at(1), typed(opened(boss, at(1)), cannot_eat="새우"), intent="save")
    return boss, owner, kin, press(kin, at(1), mine, intent="save")


def test_the_same_person_changed_first_shows_only_that_person() -> None:
    _, owner, _, refused = clashed()

    asked = page(refused)

    assert refused.status_code == 409 and MOVED in asked
    drawer = asked.split('id="drawer"')[1]
    assert "<dt>못 먹는 것</dt><dd>가족: 새우</dd><dd>내 값: 땅콩</dd>" in drawer
    assert "<dt>싫어하는 것</dt><dd>가족: 가지</dd><dd>내 값: 오이</dd>" in drawer
    assert "<dt>별명</dt>" not in drawer and "첫째" not in drawer and "게" not in drawer
    assert 'value="mine">내 값으로 바꾸기</button>' in drawer
    assert 'value="theirs">가족 값 그대로 두기</button>' in drawer
    assert held(owner)[0] == ("콩이", ["새우"], ["가지"])


@pytest.mark.parametrize(
    ("keep", "first"),
    [("mine", ("콩이", ["땅콩"], ["오이"])), ("theirs", ("콩이", ["새우"], ["가지"]))],
)
def test_either_button_leaves_the_others_alone(
    keep: str, first: tuple[str, list[str], list[str]]
) -> None:
    _, owner, kin, refused = clashed()

    answer = press(kin, at(1), sent_by(page(refused)), keep=keep)

    shown = followed(kin, answer)
    assert ("가족이 고친 값을 그대로 뒀습니다." in shown) is (keep == "theirs")
    assert re.search(r'id="diner-1"[^>]*autofocus', shown)
    assert held(owner) == [first, ("첫째", ["게"], [])]


def test_someone_added_while_comparing_stays() -> None:
    boss, owner, kin, refused = clashed()
    added(boss, "둘째")

    press(kin, at(1), sent_by(page(refused)), keep="mine")

    assert [name for name, _, _ in held(owner)] == ["콩이", "첫째", "둘째"]
    assert held(owner)[0] == ("콩이", ["땅콩"], ["오이"])


def test_changed_again_while_comparing_asks_again() -> None:
    _, owner, kin, refused = clashed()
    save(
        owner,
        services.UpdateDiner(
            services.Diner("콩이", ["새우"], ["가지"]), services.Diner("콩이", ["우유"], ["가지"])
        ),
    )

    again = press(kin, at(1), sent_by(page(refused)), keep="mine")

    assert again.status_code == 409 and "가족: 우유" in page(again)
    assert held(owner)[0] == ("콩이", ["우유"], ["가지"])


def removed_first() -> tuple[Client, User, Client, Any]:
    boss, owner, kin, _, _ = household()
    save(owner, services.UpdateHome(1, diners=[services.Diner("콩이"), services.Diner("첫째")]))
    mine = typed(opened(kin, at(1)), dislikes="오이")
    press(boss, at(1), opened(boss, at(1)), intent="remove")
    return boss, owner, kin, press(kin, at(1), mine, intent="save")


def test_a_person_removed_first_is_added_again_only_when_asked_to() -> None:
    _, owner, kin, refused = removed_first()

    asked = page(refused)

    assert refused.status_code == 409
    assert "<dd>가족: 뺐거나 별명을 바꿨습니다</dd>" in asked
    assert "<dd>내 값: 못 먹는 것 없음 · 먹어도 되는 것 없음 · 싫어하는 것 오이</dd>" in asked
    assert 'value="mine">다시 더하기</button>' in asked
    assert held(owner) == [("첫째", [], [])]

    left = followed(kin, press(kin, at(1), sent_by(asked), keep="theirs"))
    assert re.search(r'id="add-diner"[^>]*autofocus', left)
    assert held(owner) == [("첫째", [], [])]

    saved = followed(kin, press(kin, at(1), sent_by(asked), keep="mine"))
    assert "콩이를 더했습니다." in saved
    assert held(owner) == [("첫째", [], []), ("콩이", [], ["오이"])]


def test_a_person_back_while_comparing_is_compared_again() -> None:
    boss, owner, kin, refused = removed_first()
    added(boss, "콩이", "게")

    again = press(kin, at(1), sent_by(page(refused)), keep="mine")

    assert again.status_code == 409 and "가족: 게" in page(again)
    assert held(owner) == [("첫째", [], []), ("콩이", ["게"], [])]

    press(kin, at(1), sent_by(page(again)), keep="mine")
    assert held(owner) == [("첫째", [], []), ("콩이", [], ["오이"])]


def test_removing_a_person_changed_first_asks() -> None:
    boss, owner, kin, _, _ = household()
    save(owner, services.UpdateHome(1, diners=[services.Diner("콩이"), services.Diner("첫째")]))
    mine = opened(kin, at(1))
    press(boss, at(1), typed(opened(boss, at(1)), cannot_eat="새우"), intent="save")

    refused = press(kin, at(1), mine, intent="remove")

    asked = page(refused)
    assert refused.status_code == 409
    was = "못 먹는 것 새우 · 먹어도 되는 것 없음 · 싫어하는 것 없음"
    assert f"<dd>가족: {was}</dd><dd>내 값: 뺌</dd>" in asked
    assert 'value="mine">빼기</button>' in asked
    assert [name for name, _, _ in held(owner)] == ["콩이", "첫째"]

    press(kin, at(1), sent_by(asked), keep="mine")
    assert held(owner) == [("첫째", [], [])]


def test_the_same_change_or_removal_by_both_asks_nothing() -> None:
    boss, owner, kin, _, _ = household()
    save(owner, services.UpdateHome(1, diners=[services.Diner("콩이"), services.Diner("첫째")]))
    one, other = opened(boss, at(1)), opened(kin, at(1))
    press(boss, at(1), typed(one, nickname="둘째"), intent="save")

    same = followed(kin, press(kin, at(1), typed(other, nickname="둘째"), intent="save"))
    assert "바뀐 것이 없습니다." in same

    one, other = opened(boss, at(2)), opened(kin, at(2))
    press(boss, at(2), one, intent="remove")
    gone = followed(kin, press(kin, at(2), other, intent="remove"))
    assert "이미 뺐거나 별명이 바뀐 사람입니다." in gone
    assert held(owner) == [("둘째", [], [])]


def test_a_taken_or_wrong_value_is_marked_on_its_field_and_kept() -> None:
    boss, owner, kin, _, _ = household()
    added(boss, "콩이")

    refused = added(kin, "콩이", "게", "가지")

    shown = page(refused)
    assert refused.status_code == 400
    assert 'id="e-nickname" role="alert">이미 있는 별명입니다.' in shown
    assert re.search(r'name="nickname"[^>]*aria-invalid="true" autofocus', shown)
    assert 'value="게"' in shown and 'value="가지"' in shown

    long = page(added(kin, "", "가" * 51))
    assert "별명을 적어 주세요." in long
    assert 'id="e-cannot_eat" role="alert">한 줄은 50자까지입니다.' in long
    assert held(owner) == [("콩이", [], [])]

    added(boss, "첫째")
    rename = press(kin, at(2), typed(opened(kin, at(2)), nickname="콩이"), intent="save")
    assert rename.status_code == 400 and "이미 있는 별명입니다." in page(rename)
    assert sent_by(page(rename))["was_nickname"] == ["첫째"]


def test_pressing_twice_saves_once() -> None:
    _, owner, kin, _, _ = household()
    form = typed(opened(kin, NEW), nickname="콩이")

    first, second = (press(kin, NEW, form, intent="save") for _ in range(2))

    assert (first.status_code, second.status_code) == (302, 302)
    assert held(owner) == [("콩이", [], [])]


def test_items_with_commas_or_line_breaks_are_not_taken_for_a_change() -> None:
    _, owner, kin, _, _ = household()
    save(owner, services.AddDiner(services.Diner("콩이", ["간장, 된장", "들깨\n가루"])))

    answer = press(kin, at(1), typed(opened(kin, at(1)), dislikes="오이"), intent="save")

    assert answer.status_code == 302
    assert held(owner)[0][2] == ["오이"]


def test_a_place_that_no_longer_exists_says_so() -> None:
    _, _, kin, _, _ = household()

    response = kin.get(at(1))

    assert response.status_code == 404 and "그 사람이 없습니다." in page(response)


def old_form(**values: str) -> dict[str, Any]:
    """사람 칸이 집 정보 폼에 있던 때 연 화면이 보내는 꼴."""
    return edit_fields(**values) | {
        "diners": "1",
        "diner_nickname": ["둘째"],
        "diner_cannot_eat": ["게"],
        "diner_dislikes": [""],
    }


def test_a_form_opened_before_the_deploy_says_the_people_were_not_saved() -> None:
    boss, owner, _, _, _ = household()
    save(owner, services.AddDiner(services.Diner("콩이")))

    saved = followed(boss, boss.post("/house/edit/", old_form(people="3", version="2")))
    assert "집 정보를 고쳤습니다." in saved and NOT_SAVED in saved
    assert (info(owner).people, held(owner)) == (3, [("콩이", [], [])])

    same = followed(boss, boss.post("/house/edit/", old_form(people="3", version="3")))
    assert "바뀐 것이 없습니다." in same and NOT_SAVED in same

    wrong = boss.post("/house/edit/", old_form(name="", version="3"))
    assert wrong.status_code == 400 and NOT_SAVED in page(wrong)

    for button in ("add_diner", "del_diner"):
        answer = boss.post("/house/edit/", old_form(people="9", version="3") | {button: "1"})
        assert answer.status_code == 200 and NOT_SAVED in page(answer)
    assert (info(owner).people, held(owner)) == (3, [("콩이", [], [])])


def test_a_form_opened_before_the_deploy_says_so_through_the_comparison() -> None:
    boss, owner, _, _, _ = household()
    save(owner, services.AddDiner(services.Diner("콩이")))

    refused = boss.post("/house/edit/", old_form(people="4"))

    asked = page(refused)
    assert refused.status_code == 409 and NOT_SAVED in asked
    assert "게" not in asked.split('id="drawer"')[1]
    carried = sent_by(asked)
    for keep in ("theirs", "mine"):
        shown = followed(boss, press(boss, "/house/edit/", carried, keep=keep))
        assert NOT_SAVED in shown
    assert (info(owner).people, held(owner)) == (4, [("콩이", [], [])])


def test_values_stay_out_of_addresses_audit_and_logs(caplog: pytest.LogCaptureFixture) -> None:
    boss, _, kin, _, _ = household()
    caplog.set_level(logging.DEBUG)
    answers = [added(kin, NICK, AVOID, HATE)]
    answers.append(added(boss, NICK, AVOID))  # 겹친 별명
    mine = opened(kin, at(1))
    answers.append(press(boss, at(1), typed(opened(boss, at(1)), dislikes=""), intent="save"))
    answers.append(press(kin, at(1), mine, intent="save"))  # 비교 화면
    answers.append(press(kin, at(1), sent_by(page(answers[-1])), keep="mine"))
    answers.append(press(kin, at(1), opened(kin, at(1)), intent="remove"))
    answers += [kin.get("/house/"), kin.get("/log/changes/")]

    assert [answer.status_code for answer in answers] == [302, 400, 302, 409, 302, 302, 200, 200]
    addresses = [answer.get("Location", "") for answer in answers]
    for answer in answers:
        addresses += re.findall(r'(?:href|action|data-close)="([^"]*)"', page(answer))
    audited = str(list(AuditEvent._base_manager.values()))
    for value in (NICK, AVOID, HATE):
        assert not [url for url in addresses if value in url or quote(value) in url]
        assert value not in audited
        assert value not in caplog.text


def test_the_log_shows_what_changed_for_whom_and_the_family_undoes_it() -> None:
    boss, owner, kin, _, _ = household()

    def latest() -> str:
        return page(kin.get("/log/changes/")).split('<li class="pt-batch')[1]

    added(boss, "콩이", "땅콩")
    assert "<span>사람 · 콩이</span>" in latest()
    assert "더함" in latest() and "못 먹는 것 땅콩" in latest()

    press(boss, at(1), typed(opened(boss, at(1)), dislikes="가지"), intent="save")
    assert "<span>콩이 · 싫어하는 것</span>" in latest() and "가지" in latest()

    press(boss, at(1), typed(opened(boss, at(1)), nickname="첫째"), intent="save")
    assert "<span>사람 · 별명</span>" in latest()
    assert re.search(r"콩이 <span[^>]*>→</span>.*?첫째", latest())
    assert "뺌" not in latest()

    press(boss, at(1), opened(boss, at(1)), intent="remove")
    assert "<span>사람 · 첫째</span>" in latest() and "뺌" in latest()

    number = latest().split('action="/undo/')[1].split("/")[0]
    kin.post(f"/undo/{number}/", {"next": "/log/changes/"})

    assert held(owner) == [("첫째", ["땅콩"], ["가지"])]


def test_the_log_says_when_only_the_order_changed() -> None:
    boss, owner, _, _, _ = household()
    save(owner, services.UpdateHome(1, diners=[services.Diner("콩이"), services.Diner("첫째")]))
    save(owner, services.UpdateHome(2, diners=[services.Diner("첫째"), services.Diner("콩이")]))

    latest = page(boss.get("/log/changes/")).split('<li class="pt-batch')[1]

    assert "순서 바꿈" in latest
