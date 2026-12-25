"""집 화면의 「먹어도 되는 것」: 서랍, 집 화면, 비교, 기록, 이 칸이 없던 때 연 화면."""

import logging
import re
from typing import Any
from urllib.parse import quote

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent

from stock import services
from stock.models import HomeInfo
from web.tests.test_diner_pages import (
    MOVED,
    NEW,
    Form,
    at,
    followed,
    opened,
    press,
    save,
    sent_by,
    typed,
)
from web.tests.test_house_pages import household, info, page

pytestmark = pytest.mark.django_db

# 주소·감사 기록·로그에서 값으로 찾는 표지.
OKAY = "괜찮은표지7q"


def can(user: User) -> list[list[str]]:
    return [diner.get("can_eat", []) for diner in info(user).diners]


def old_screen(form: Form) -> Form:
    """이 칸이 없던 때 연 서랍·비교 화면이 보내는 칸."""
    return {name: value for name, value in form.items() if name not in ("can_eat", "was_can_eat")}


def drawer(response: Any) -> str:
    return page(response).split('id="drawer"')[1]


def person(web: Client) -> str:
    """집 화면의 사람 줄."""
    return page(web.get("/house/")).split("사람별</h3>")[1].split("</ul>")[0]


def with_kong(*can_eat: str) -> tuple[Client, User, Client]:
    boss, owner, kin, _, _ = household()
    diner = services.Diner("콩이", ["멸치육수"], ["가지"], list(can_eat))
    save(owner, services.AddDiner(diner))
    return boss, owner, kin


def test_the_family_writes_edits_and_clears_it_right_under_cannot_eat() -> None:
    boss, owner, kin, _, _ = household()
    asked = page(kin.get(NEW))
    order = [asked.index(f'id="f-{name}"') for name in ("cannot_eat", "can_eat", "dislikes")]
    assert order == sorted(order)
    assert "못 먹는 것과 헷갈리지만 괜찮은 것 · 쉼표로 나눕니다" in asked

    form = typed(opened(kin, NEW), nickname="콩이", cannot_eat="멸치육수")
    followed(kin, press(kin, NEW, typed(form, can_eat="어묵, 소시지, 어묵"), intent="save"))

    assert can(owner) == [["어묵", "소시지"]]
    shown = person(boss)
    assert shown.index("못 먹는 것") < shown.index("먹어도 되는 것") < shown.index("싫어하는 것")
    assert "어묵, 소시지" in shown

    edit = opened(kin, at(1))
    assert edit["can_eat"] == ["어묵, 소시지"]
    assert edit["was_can_eat"] == ["", "어묵", "소시지"]
    followed(kin, press(kin, at(1), typed(edit, can_eat="햄"), intent="save"))
    assert can(owner) == [["햄"]]

    followed(kin, press(kin, at(1), typed(opened(kin, at(1)), can_eat=""), intent="save"))

    assert "can_eat" not in info(owner).diners[0]
    assert "먹어도 되는 것" not in person(boss)


def test_a_row_without_the_column_is_shown_edited_logged_and_removed() -> None:
    boss, owner, kin, _, _ = household()
    old = {"nickname": "콩이", "cannot_eat": ["멸치육수"], "dislikes": []}
    HomeInfo._base_manager.update(diners=[old])

    assert "먹어도 되는 것" not in person(kin)
    edit = opened(kin, at(1))
    assert (edit["can_eat"], edit["was_can_eat"]) == ([""], [""])
    same = followed(kin, press(kin, at(1), edit, intent="save"))
    assert "바뀐 것이 없습니다." in same and info(owner).diners == [old]
    assert info(owner).version == 1

    followed(kin, press(kin, at(1), typed(opened(kin, at(1)), dislikes="가지"), intent="save"))
    log = page(boss.get("/log/changes/"))
    assert "<span>콩이 · 싫어하는 것</span>" in log and "<span>콩이 · 먹어도" not in log

    followed(kin, press(kin, at(1), opened(kin, at(1)), intent="remove"))
    assert info(owner).diners == []


def test_the_log_shows_it_and_the_change_is_undone() -> None:
    boss, owner, kin = with_kong()

    def latest() -> str:
        return page(boss.get("/log/changes/")).split('<li class="pt-batch')[1]

    assert "먹어도 되는 것 없음" in latest()
    press(kin, at(1), typed(opened(kin, at(1)), can_eat="어묵"), intent="save")
    assert "<span>콩이 · 먹어도 되는 것</span>" in latest() and "어묵" in latest()

    number = latest().split('action="/undo/')[1].split("/")[0]
    boss.post(f"/undo/{number}/", {"next": "/log/changes/"})

    assert can(owner) == [[]]


def clashed(*, old: bool = False) -> tuple[Client, User, Client, Any]:
    """둘이 같은 사람의 「먹어도 되는 것」을 고쳤다. 집주인이 먼저 저장했다."""
    boss, owner, kin = with_kong("어묵")
    mine = typed(opened(kin, at(1)), can_eat="햄")
    if old:
        mine = typed(old_screen(mine), dislikes="오이")
    theirs = typed(opened(boss, at(1)), can_eat="소시지")
    if old:
        theirs = typed(theirs, cannot_eat="게")
    press(boss, at(1), theirs, intent="save")
    return boss, owner, kin, press(kin, at(1), mine, intent="save")


@pytest.mark.parametrize(("keep", "left"), [("mine", ["햄"]), ("theirs", ["소시지"])])
def test_two_people_editing_it_compare_and_choose(keep: str, left: list[str]) -> None:
    _, owner, kin, refused = clashed()

    asked = drawer(refused)

    assert refused.status_code == 409 and MOVED in page(refused)
    assert "<dt>먹어도 되는 것</dt><dd>가족: 소시지</dd><dd>내 값: 햄</dd>" in asked
    assert "<dt>못 먹는 것</dt>" not in asked
    followed(kin, press(kin, at(1), sent_by(page(refused)), keep=keep))
    assert can(owner) == [left]


# ── 이 칸이 없던 때 연 화면 ──────────────────────────────────────────────────


def test_an_old_drawer_saves_around_the_stored_value() -> None:
    _, owner, kin = with_kong("어묵")
    form = old_screen(typed(opened(kin, at(1)), nickname="첫째", dislikes="오이"))

    followed(kin, press(kin, at(1), form, intent="save"))

    assert [d["nickname"] for d in info(owner).diners] == ["첫째"]
    assert can(owner) == [["어묵"]]


@pytest.mark.parametrize("keep", ["mine", "theirs"])
def test_an_old_drawer_keeps_it_unsent_through_the_comparison(keep: str) -> None:
    _, owner, kin, refused = clashed(old=True)

    asked = drawer(refused)
    carried = sent_by(page(refused))

    assert refused.status_code == 409
    assert "먹어도 되는 것" not in asked
    assert "can_eat" not in carried and "was_can_eat" not in carried
    followed(kin, press(kin, at(1), carried, keep=keep))
    assert can(owner) == [["소시지"]]
    assert info(owner).diners[0]["dislikes"] == (["오이"] if keep == "mine" else ["가지"])


def test_an_old_comparison_screen_keeps_it_too() -> None:
    _, owner, kin, refused = clashed()

    press(kin, at(1), old_screen(sent_by(page(refused))), keep="mine")

    assert can(owner) == [["소시지"]]


def test_an_old_drawer_refused_over_the_stored_value_does_not_clear_it() -> None:
    _, owner, kin = with_kong("어묵")
    form = old_screen(typed(opened(kin, at(1)), cannot_eat="어묵"))

    refused = press(kin, at(1), form, intent="save")

    assert refused.status_code == 400
    assert 'id="e-cannot_eat" role="alert">저장해 둔 먹어도 되는 것에 같은 글' in page(refused)
    again = sent_by(page(refused))
    assert "can_eat" not in again and "was_can_eat" not in again
    followed(kin, press(kin, at(1), typed(again, cannot_eat="게"), intent="save"))
    assert can(owner) == [["어묵"]]


@pytest.mark.parametrize(("keep", "names"), [("mine", []), ("theirs", ["콩이"])])
def test_an_old_drawer_removing_asks_when_there_is_something_unseen(
    keep: str, names: list[str]
) -> None:
    _, owner, kin = with_kong("어묵")
    form = old_screen(opened(kin, at(1)))

    refused = press(kin, at(1), form, intent="remove")

    assert refused.status_code == 409
    assert "먹어도 되는 것 어묵" in drawer(refused)
    assert [d["nickname"] for d in info(owner).diners] == ["콩이"]
    followed(kin, press(kin, at(1), sent_by(page(refused)), keep=keep))
    assert [d["nickname"] for d in info(owner).diners] == names


def test_an_old_drawer_removes_at_once_when_nothing_is_unseen() -> None:
    _, owner, kin = with_kong()

    answer = press(kin, at(1), old_screen(opened(kin, at(1))), intent="remove")

    assert answer.status_code == 302 and info(owner).diners == []


# ── 겹침과 값이 남지 않는 곳 ─────────────────────────────────────────────────


def test_the_same_text_in_both_is_marked_on_can_eat_and_kept_in_the_drawer() -> None:
    _, owner, kin = with_kong("어묵")

    refused = press(kin, at(1), typed(opened(kin, at(1)), can_eat="멸치육수"), intent="save")

    shown = page(refused)
    assert refused.status_code == 400
    assert 'id="e-can_eat" role="alert">못 먹는 것에도 같은 글이 있습니다.' in shown
    assert re.search(r'name="can_eat"[^>]*aria-invalid="true" autofocus', shown)
    assert sent_by(shown)["can_eat"] == ["멸치육수"]
    assert can(owner) == [["어묵"]]


def test_can_eat_stays_out_of_addresses_audit_logs_and_refusals(
    caplog: pytest.LogCaptureFixture,
) -> None:
    boss, _, kin = with_kong(OKAY)
    caplog.set_level(logging.DEBUG)
    mine = typed(opened(kin, at(1)), dislikes="오이")
    answers = [press(boss, at(1), typed(opened(boss, at(1)), dislikes=""), intent="save")]
    answers.append(press(kin, at(1), mine, intent="save"))  # 비교 화면
    answers.append(press(kin, at(1), sent_by(page(answers[-1])), keep="mine"))
    clash = typed(opened(kin, at(1)), cannot_eat=OKAY)
    answers.append(press(kin, at(1), clash, intent="save"))  # 겹침 거절
    answers.append(press(kin, at(1), old_screen(opened(kin, at(1))), intent="remove"))  # 비교 화면
    answers.append(press(kin, at(1), opened(kin, at(1)), intent="remove"))
    answers += [kin.get("/house/"), kin.get("/log/changes/")]

    assert [a.status_code for a in answers] == [302, 409, 302, 400, 409, 302, 200, 200]
    addresses = [answer.get("Location", "") for answer in answers]
    for answer in answers:
        addresses += re.findall(r'(?:href|action|data-close)="([^"]*)"', page(answer))
    assert not [url for url in addresses if OKAY in url or quote(OKAY) in url]
    assert OKAY not in str(list(AuditEvent._base_manager.values()))
    assert OKAY not in caplog.text
    alerts = [said for a in answers for said in re.findall(r'role="alert">([^<]*)<', page(a))]
    assert alerts and not [said for said in alerts if OKAY in said]
