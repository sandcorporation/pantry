"""집 화면: 시나리오 14–18 의 웹 입구. 권한·집 경계의 규칙은 `accounts`·`stock` 시험이 본다."""

from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import DatabaseError
from django.test import Client
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.models import Invite

from accounts import homes, invites
from accounts.identity import find_or_create_user
from config.tests.support import at_home, join
from stock import records, services

pytestmark = pytest.mark.django_db

FAILED = "저장하지 못했습니다. 다시 눌러 주세요."


def signed_in(sub: str, email: str = "") -> tuple[Client, User]:
    user = find_or_create_user(settings.TEST_ISSUER, sub, email)
    web = Client()
    web.force_login(user)
    return web, user


def household() -> tuple[Client, User, Client, User, Membership]:
    """집주인과 가족 한 사람."""
    boss, owner = signed_in("owner", "owner@example.test")
    tenant = homes.create_home(owner, "우리 집", 2)
    kin, family = signed_in("family", "family@example.test")
    return boss, owner, kin, family, join(family, tenant, "family")


def page(response: Any) -> str:
    return str(response.content.decode())


def info(user: User) -> Any:
    with at_home(user) as principal:
        return records.home_info(principal)


def pending(user: User) -> list[invites.PendingInvite]:
    with at_home(user) as principal:
        return invites.pending(principal)


def in_home(user: User) -> bool:
    return homes.active_membership(user.pk) is not None


def edit_fields(**values: str) -> dict[str, str]:
    form = {
        "name": "우리 집",
        "people": "2",
        "cannot_eat": "",
        "dislikes": "",
        "tools": "",
        "version": "1",
    }
    return form | values


def test_the_owner_sees_every_control_and_the_family_sees_only_leaving() -> None:
    boss, _, kin, _, membership = household()

    owners = page(boss.get("/house/"))
    familys = page(kin.get("/house/"))

    owner_only = [
        'href="/house/edit/"',
        'action="/house/invites/"',
        f'href="/house/members/{membership.pk}/remove/"',
        'href="/house/delete/"',
    ]
    for control in owner_only:
        assert control in owners
        assert control not in familys
    assert 'href="/house/leave/"' in familys and 'href="/house/leave/"' not in owners
    assert "family@example.test" in owners and "owner@example.test" in familys
    for shared in (owners, familys):
        assert f'value="{settings.MCP_RESOURCE}"' in shared
        assert "AI 앱의 커넥터 설정에 이 주소를 붙여 넣으세요." in shared
        assert "재고·장보기·레시피를 읽고 고칩니다." in shared
        assert 'action="/logout/"' in shared
    # 메일과 로그아웃은 재고에서 집으로 옮겼고, 빈 재고의 「AI 연결」은 여기로 온다.
    stock = page(boss.get("/"))
    assert 'action="/logout/"' not in stock and 'href="/house/#ai"' in stock


@pytest.mark.parametrize(
    ("method", "url"),
    [
        ("get", "/house/edit/"),
        ("post", "/house/edit/"),
        ("post", "/house/invites/"),
        ("post", "/house/invites/{invite}/cancel/"),
        ("get", "/house/members/{owner}/remove/"),
        ("post", "/house/members/{owner}/remove/"),
        ("get", "/house/delete/"),
        ("post", "/house/delete/"),
    ],
)
def test_the_family_is_refused_by_address(method: str, url: str) -> None:
    _, owner, kin, family, _ = household()
    with at_home(owner) as principal:
        invite = invites.create(principal).invite.pk
    held = homes.active_membership(owner.pk)
    assert held is not None
    data = edit_fields(name="바뀐 집") if "edit" in url else {"name": "우리 집"}

    response = getattr(kin, method)(
        url.format(invite=invite, owner=held.pk), data if method == "post" else {}
    )

    assert response.status_code == 403
    assert info(owner).name == "우리 집"
    assert [row.id for row in pending(owner)] == [invite]
    assert in_home(owner) and in_home(family)


def test_the_owner_cannot_leave_or_remove_themself() -> None:
    boss, owner, _, _, _ = household()
    held = homes.active_membership(owner.pk)
    assert held is not None

    assert boss.get("/house/leave/").status_code == 403
    assert boss.post("/house/leave/").status_code == 403
    assert boss.get(f"/house/members/{held.pk}/remove/").status_code == 404
    assert boss.post(f"/house/members/{held.pk}/remove/").status_code == 403
    assert in_home(owner)


def test_another_homes_numbers_are_not_found() -> None:
    boss, _, _, _, _ = household()
    _, other = signed_in("other")
    homes.create_home(other, "남의 집", 1)
    theirs = homes.active_membership(other.pk)
    assert theirs is not None
    with at_home(other) as principal:
        invite = invites.create(principal).invite.pk

    assert boss.get(f"/house/members/{theirs.pk}/remove/").status_code == 404
    assert boss.post(f"/house/members/{theirs.pk}/remove/").status_code == 404
    assert boss.post(f"/house/invites/{invite}/cancel/").status_code == 404
    assert in_home(other) and len(pending(other)) == 1


def test_without_a_home_the_house_pages_lead_to_making_one() -> None:
    web, _ = signed_in("nobody")

    for response in (web.get("/house/"), web.post("/house/invites/")):
        assert (response.status_code, response["Location"]) == (302, "/")
    assert Client().get("/house/")["Location"].startswith("/?next=")


def test_the_link_is_shown_only_in_the_answer_that_made_it() -> None:
    boss, _owner, _, _, _ = household()

    made = boss.post("/house/invites/")
    link = page(made).split('id="fresh" readonly value="')[1].split('"')[0]
    token = link.split("#")[1]

    assert link == f"http://testserver/invite/#{token}"
    assert "no-store" in made["Cache-Control"]
    assert 'data-replace="/house/"' in page(made)
    again = page(boss.get("/house/"))
    assert token not in again and 'id="fresh"' not in again and "까지" in again
    assert token not in str(dict(boss.session)) and token not in str(boss.cookies)
    guest, user = signed_in("guest")
    guest.post("/invite/", {"token": token})
    guest.post("/invite/accept/")
    assert in_home(user)


def test_a_pending_link_is_canceled_and_an_old_one_says_expired() -> None:
    clock = FixedClock(now())
    with use_clock(clock):
        boss, owner, _, _, _ = household()
        boss.post("/house/invites/")
        clock.advance(7 * 86400)
        boss.post("/house/invites/")
        fresh, old = pending(owner)
        listed = page(boss.get("/house/"))
        assert "만료" in listed
        assert f"/house/invites/{fresh.id}/cancel/" in listed
        assert f"/house/invites/{old.id}/cancel/" not in listed

        canceled = page(boss.post(f"/house/invites/{fresh.id}/cancel/", follow=True))

    assert "초대 링크를 취소했습니다." in canceled
    assert [row.id for row in pending(owner)] == [old.id]


def test_canceling_a_used_link_says_so() -> None:
    boss, owner, _, _, _ = household()
    boss.post("/house/invites/")
    (row,) = pending(owner)
    Invite.unscoped(reason="시험: 이미 씀").filter(pk=row.id).update(used_at=now())

    answered = boss.post(f"/house/invites/{row.id}/cancel/", follow=True)

    assert "이미 쓴 링크입니다." in page(answered)


def test_removing_a_family_member_asks_first_then_blocks_the_next_request() -> None:
    boss, _, kin, family, membership = household()
    url = f"/house/members/{membership.pk}/remove/"

    asked = page(boss.get(url))
    assert "family@example.test 님을 내보낼까요?" in asked and in_home(family)

    done = page(boss.post(url, follow=True))

    assert "family@example.test 님을 내보냈습니다." in done
    assert not in_home(family)
    assert kin.get("/house/")["Location"] == "/"


def test_the_family_leaves_after_confirming() -> None:
    _, _, kin, family, _ = household()

    asked = page(kin.get("/house/leave/"))
    assert "집에서 나갈까요?" in asked and "「우리 집」에 그대로 있습니다" in asked
    assert in_home(family)

    left = page(kin.post("/house/leave/", follow=True))

    assert "우리 집에서 나왔습니다." in left and "집 만들기" in left
    assert not in_home(family)


def test_deleting_the_home_needs_its_name() -> None:
    boss, owner, _, family, _ = household()

    asked = page(boss.get("/house/delete/"))
    assert "되돌릴 수 없습니다." in asked and "「우리 집」을 입력하세요" in asked
    wrong = boss.post("/house/delete/", {"name": "우리집"})
    assert wrong.status_code == 400 and "집 이름이 다릅니다." in page(wrong)
    assert in_home(owner)

    done = page(boss.post("/house/delete/", {"name": "우리 집"}, follow=True))

    assert "우리 집을 지웠습니다." in done
    assert not in_home(owner) and not in_home(family)
    assert not Tenant.objects.filter(name="우리 집").exists()


def test_the_owner_edits_the_home_and_can_undo_it() -> None:
    boss, owner, _, _, _ = household()

    form = page(boss.get("/house/edit/"))
    assert "피해야 할 식재료 이름만 적어 주세요" in form

    saved = page(
        boss.post(
            "/house/edit/",
            edit_fields(name="새 집", people="3", cannot_eat="새우, 땅콩,, 새우", tools="오븐"),
            follow=True,
        )
    )

    assert "집 정보를 고쳤습니다." in saved and "새우, 땅콩" in saved
    held = info(owner)
    assert (held.name, held.people, held.cannot_eat, held.tools) == (
        "새 집",
        3,
        ["새우", "땅콩"],
        ["오븐"],
    )
    undo = "/undo/" + saved.split('action="/undo/')[1].split('"')[0]
    assert boss.post(undo, {"next": "/house/"})["Location"] == "/house/"
    assert info(owner).name == "우리 집"


def test_saving_the_same_home_info_changes_nothing() -> None:
    boss, _, _, _, _ = household()

    saved = page(boss.post("/house/edit/", edit_fields(), follow=True))

    assert "바뀐 것이 없습니다." in saved and 'action="/undo/' not in saved


def test_a_form_error_keeps_the_input() -> None:
    boss, owner, _, _, _ = household()

    refused = boss.post("/house/edit/", edit_fields(name="", dislikes="가지"))
    long = boss.post("/house/edit/", edit_fields(cannot_eat="가" * 51))

    assert refused.status_code == 400
    assert "집 이름을 적어 주세요." in page(refused) and 'value="가지"' in page(refused)
    assert long.status_code == 400 and "한 줄은 50자까지입니다." in page(long)
    assert info(owner).version == 1


def changed_first() -> tuple[Client, User, Any]:
    """집주인이 서랍을 연 뒤 같은 집주인의 다른 길에서 인원이 바뀌었다."""
    boss, owner, _, _, _ = household()
    with at_home(owner) as principal:
        services.apply_changes(principal, [services.UpdateHome(version=1, people=4)])
    refused = boss.post("/house/edit/", edit_fields(people="5", cannot_eat="새우, 새우"))
    return boss, owner, refused


def test_home_info_changed_first_shows_both_values_and_keeps_mine() -> None:
    boss, owner, refused = changed_first()

    asked = page(refused)

    assert refused.status_code == 409
    assert "먼저 바뀐 내용이 있습니다" in asked
    assert "<dt>인원</dt><dd>지금: 4명</dd><dd>내 값: 5명</dd>" in asked
    assert "<dt>모두 · 못 먹는 것</dt><dd>지금: 없음</dd><dd>내 값: 새우</dd>" in asked
    assert 'value="theirs">지금 값 그대로 두기</button>' in asked
    assert "다른 사람" not in asked and "가족:" not in asked and "가족 값" not in asked
    assert "<dt>집 이름</dt>" not in asked
    assert info(owner).people == 4

    saved = page(
        boss.post(
            "/house/edit/",
            edit_fields(people="5", cannot_eat="새우, 새우", version="2", keep="mine"),
            follow=True,
        )
    )

    assert "집 정보를 고쳤습니다." in saved and 'action="/undo/' in saved
    assert 'name="version" value="2"' in asked and 'name="cannot_eat" value="새우, 새우"' in asked
    assert (info(owner).people, info(owner).cannot_eat) == (5, ["새우"])


def test_home_info_changed_first_may_be_left_as_it_is() -> None:
    boss, owner, _ = changed_first()

    left = page(boss.post("/house/edit/", edit_fields(people="5", keep="theirs"), follow=True))

    assert "지금 값을 그대로 뒀습니다." in left
    assert (info(owner).people, info(owner).cannot_eat) == (4, [])


def test_home_info_changed_to_the_same_values_asks_nothing() -> None:
    boss, owner, _, _, _ = household()
    with at_home(owner) as principal:
        services.apply_changes(principal, [services.UpdateHome(version=1, people=4)])

    same = page(boss.post("/house/edit/", edit_fields(people="4"), follow=True))

    assert "바뀐 것이 없습니다." in same


def test_an_undo_offered_on_a_post_only_address_does_not_go_back_there() -> None:
    boss, _, _, _, _ = household()
    boss.post("/house/edit/", edit_fields(people="3"))

    # 알림이 아직 안 보인 채로 POST 만 받는 주소의 화면이 그려진다.
    made = page(boss.post("/house/invites/"))

    assert '<input type="hidden" name="next" value="">' in made


@pytest.mark.parametrize(
    ("target", "attribute", "url"),
    [
        (services, "apply_changes", "/house/edit/"),
        (homes, "remove_member", "/house/members/{member}/remove/"),
        (homes, "leave_home", "/house/leave/"),
    ],
)
def test_a_failed_save_says_so(
    target: object, attribute: str, url: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    boss, _, kin, family, membership = household()

    def fail(*args: object, **kwargs: object) -> None:
        raise DatabaseError

    monkeypatch.setattr(target, attribute, fail)
    web = kin if "leave" in url else boss

    response = web.post(url.format(member=membership.pk), edit_fields(people="3"))

    assert response.status_code == 503 and FAILED in page(response)
    assert in_home(family)
