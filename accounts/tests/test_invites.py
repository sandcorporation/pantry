"""초대 링크: 7일·한 번·취소, 한 사람 한 집, 토큰은 남지 않는다."""

import logging
import threading
from collections.abc import Callable

import pytest
from django.apps import apps
from django.conf import settings
from django.contrib.auth.models import User
from django.db import connection
from django.test import Client
from sandcorp_kit.core.clock import FixedClock, now, use_clock
from sandcorp_kit.core.errors import NotFound, NotPermitted
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm import invites as kit
from sandcorp_kit.perm.models import Invite, RoleAssignment

from accounts import homes, invites
from accounts.identity import find_or_create_user
from config.tests.support import Idp, add_args, at_home, call, result, web_principal

ISSUER = "https://idp.example.test/"


def _person(sub: str, email: str = "") -> tuple[User, Client]:
    user = find_or_create_user(ISSUER, sub, email)
    client = Client()
    client.force_login(user)
    return user, client


def _home(sub: str = "owner", name: str = "우리 집") -> User:
    user = find_or_create_user(ISSUER, sub)
    homes.create_home(user, name, 2)
    return user


def _invite(owner: User) -> tuple[int, str]:
    with at_home(owner) as principal:
        created = invites.create(principal)
    return created.invite.pk, created.token


def _open(client: Client, token: str) -> str:
    """링크를 연 것과 같다: 화면이 `#` 뒤의 토큰을 본문으로 보내고 다시 연다."""
    sent = client.post("/invite/", {"token": token})
    assert (sent.status_code, sent["Location"]) == (303, "/invite/")
    return client.get("/invite/").content.decode()


def _join(client: Client) -> str:
    return client.post("/invite/accept/", follow=True).content.decode()


def _homes_of(user: User) -> list[str]:
    rows = Membership.objects.filter(user=user, status=Membership.Status.ACTIVE)
    return [row.tenant.name for row in rows.select_related("tenant")]


def _roles_of(user: User) -> list[str]:
    rows = RoleAssignment.objects.filter(membership__user=user).select_related("role")
    return [row.role.key for row in rows]


@pytest.mark.django_db
def test_a_family_member_joins_by_the_link_after_logging_in(idp: Idp) -> None:
    owner = _home()
    result(call(idp.token("owner"), "apply_changes", add_args("두부")))
    _, token = _invite(owner)
    guest = Client()

    before = _open(guest, token)
    assert "「우리 집」에 초대받았습니다" in before
    assert "님이" not in before
    assert 'href="/kit/auth/social/sandcorp/start/?next=/invite/"' in before

    start = guest.get("/kit/auth/social/sandcorp/start/", {"next": "/invite/"})
    back = guest.get(
        "/kit/auth/social/sandcorp/callback/",
        idp.web.authorize(str(start["Location"]), sub="guest", email="guest@example.test"),
    )
    assert back["Location"] == "/invite/"
    page = guest.get("/invite/").content.decode()
    assert "들어가기" in page and "에 동의합니다" in page
    assert f'href="{settings.TERMS_URL}"' in page and f'href="{settings.PRIVACY_URL}"' in page

    joined = _join(guest)

    assert "우리 집에 들어왔습니다." in joined and "두부" in joined
    member = User.objects.get(pk=guest.session["_auth_user_id"])
    assert _homes_of(member) == ["우리 집"]
    assert _roles_of(member) == ["family"]
    seen = result(call(idp.token("guest"), "get_pantry"))
    assert [row["name"] for row in seen["stock"]] == ["두부"]
    assert guest.cookies["pantry_invite"].value == ""


def _keep(invite_id: int, owner: User) -> None:
    """손대지 않는다 — 시간만 흐른다."""


def _cancel(invite_id: int, owner: User) -> None:
    with at_home(owner) as principal:
        invites.cancel(principal, invite_id)


def _use(invite_id: int, owner: User) -> None:
    Invite.unscoped(reason="시험: 다른 사람이 먼저 씀").filter(pk=invite_id).update(used_at=now())


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("spoil", "later", "reason"),
    [
        (_keep, 7 * 86400, "기한이 지난 링크입니다."),
        (_cancel, 0, "취소된 링크입니다."),
        (_use, 0, "이미 쓴 링크입니다."),
    ],
)
def test_a_spoiled_link_says_why_and_lets_nobody_in(
    spoil: Callable[[int, User], None], later: int, reason: str
) -> None:
    clock = FixedClock(now())
    with use_clock(clock):
        owner = _home()
        invite_id, token = _invite(owner)
        guest, client = _person("guest")
        assert "들어가기" in _open(client, token)
        spoil(invite_id, owner)
        clock.advance(later)

        page = client.get("/invite/")
        pressed = client.post("/invite/accept/")

    for response in (page, pressed):
        assert response.status_code == 409
        assert reason in response.content.decode()
        assert "새 집 만들기" in response.content.decode()
    assert _homes_of(guest) == []


@pytest.mark.django_db
def test_a_link_works_until_seven_days_have_passed() -> None:
    clock = FixedClock(now())
    with use_clock(clock):
        owner = _home()
        _, token = _invite(owner)
        guest, client = _person("guest")
        _open(client, token)
        clock.advance(7 * 86400 - 1)

        assert "우리 집에 들어왔습니다." in _join(client)

    assert _homes_of(guest) == ["우리 집"]


@pytest.mark.django_db
def test_a_link_lets_one_person_in_once() -> None:
    owner = _home()
    _, token = _invite(owner)
    _, first = _person("first")
    _open(first, token)
    _join(first)
    second_user, second = _person("second")

    assert "이미 쓴 링크입니다." in _open(second, token)
    assert second.post("/invite/accept/").status_code == 409
    assert _homes_of(second_user) == []


@pytest.mark.django_db
def test_the_invite_says_what_is_shared() -> None:
    _, token = _invite(_home())

    page = _open(Client(), token)

    said = "재고·장보기·레시피·기록과 못 먹는 것·먹어도 되는 것·싫어하는 것을 함께 보고 고칩니다."
    assert said in page


@pytest.mark.django_db
def test_someone_in_another_home_is_told_so_and_stays_there() -> None:
    owner = _home()
    _, token = _invite(owner)
    other = _home("other", "다른 집")
    client = Client()
    client.force_login(other)

    page = _open(client, token)
    pressed = client.post("/invite/accept/")

    assert "이미 다른 집에 들어가 있습니다." in page and "내 집으로" in page
    # 이 사람은 지금 집의 집주인이다.
    assert "지금 집을 지우면 들어올 수 있습니다. 집을 지우면 그 집의 자료가 사라집니다." in page
    assert "나가면" not in page
    assert pressed.status_code == 409
    assert "이미 다른 집에 들어가 있습니다." in pressed.content.decode()
    assert _homes_of(other) == ["다른 집"]
    with at_home(owner) as principal:
        assert len(invites.pending(principal)) == 1


@pytest.mark.django_db
def test_family_of_another_home_is_told_to_leave_it_first() -> None:
    _, token = _invite(_home())
    _, theirs = _invite(_home("other", "다른 집"))
    _, client = _person("kin")
    _open(client, theirs)
    _join(client)

    page = _open(client, token)

    assert "지금 집에서 나가면 들어올 수 있습니다." in page
    assert "지우" not in page


@pytest.mark.django_db
def test_a_member_opening_the_link_goes_home_and_the_invite_stays() -> None:
    owner = _home()
    _, token = _invite(owner)
    client = Client()
    client.force_login(owner)
    client.post("/invite/", {"token": token})

    page = client.get("/invite/")

    assert (page.status_code, page["Location"]) == (302, "/")
    assert _roles_of(owner) == ["owner"]
    with at_home(owner) as principal:
        assert len(invites.pending(principal)) == 1


@pytest.mark.django_db
def test_an_unknown_link_and_no_link() -> None:
    _home()
    _, client = _person("guest")

    assert "초대 링크를 여세요" in client.get("/invite/").content.decode()
    assert "쓸 수 없는 링크입니다." in _open(client, "no-such-token")
    assert client.post("/invite/accept/").status_code == 404

    client.post("/invite/", {"token": "틀린 꼴 ;"})
    assert client.cookies["pantry_invite"].value == ""


@pytest.mark.django_db
def test_the_held_token_is_out_of_reach_of_scripts_and_other_paths() -> None:
    client = Client()

    held = client.post("/invite/", {"token": "abc"}).cookies["pantry_invite"]

    assert held["httponly"] and held["samesite"] == "Lax" and held["path"] == "/invite/"
    assert held["max-age"] == 3600


@pytest.mark.django_db
def test_only_the_owner_makes_lists_and_cancels_invites() -> None:
    owner = _home()
    invite_id, token = _invite(owner)
    family, client = _person("family")
    _open(client, token)
    _join(client)
    stranger = _home("stranger", "남의 집")

    with at_home(family) as principal:
        for attempt in (
            lambda: invites.create(principal),
            lambda: invites.pending(principal),
            lambda: invites.cancel(principal, invite_id),
        ):
            with pytest.raises(NotPermitted):
                attempt()
    with at_home(stranger) as principal:
        assert invites.pending(principal) == []
        with pytest.raises(NotFound):
            invites.cancel(principal, invite_id)


@pytest.mark.django_db
def test_pending_invites_show_expired_ones_and_drop_canceled_ones() -> None:
    clock = FixedClock(now())
    with use_clock(clock):
        owner = _home()
        old, _ = _invite(owner)
        clock.advance(7 * 86400)
        dropped, _ = _invite(owner)
        _cancel(dropped, owner)
        new, _ = _invite(owner)

        with at_home(owner) as principal:
            rows = invites.pending(principal)

    assert [(row.id, row.expired) for row in rows] == [(new, False), (old, True)]


@pytest.mark.django_db
def test_only_a_web_session_accepts() -> None:
    owner = _home()
    _, token = _invite(owner)
    guest = find_or_create_user(ISSUER, "guest")
    bearer = Principal(iss=ISSUER, sub="x", kind="user", via="mcp", user_id=str(guest.pk))

    with pytest.raises(NotPermitted):
        invites.accept(bearer, token)

    assert _homes_of(guest) == []


@pytest.mark.django_db
def test_the_preview_shows_only_the_home_name() -> None:
    owner = find_or_create_user(ISSUER, "owner", "owner@example.test")
    homes.create_home(owner, "우리 집", 2)
    _, token = _invite(owner)
    _, client = _person("guest")

    owner.first_name = "집주인이름"
    owner.save(update_fields=["first_name"])

    shown = _open(client, token)

    assert "「우리 집」에 초대받았습니다" in shown
    for hidden in ("집주인이름", "owner@example.test", owner.username):
        assert hidden not in shown


def _every_row() -> str:
    return "\n".join(
        str(row) for model in apps.get_models() for row in model._base_manager.values()
    )


@pytest.mark.django_db
def test_the_token_stays_out_of_the_database_the_logs_and_the_addresses(
    idp: Idp, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    owner = _home()
    _, token = _invite(owner)
    client = Client()
    sent: list[str] = []

    _open(client, token)
    start = client.get("/kit/auth/social/sandcorp/start/", {"next": "/invite/"})
    query = idp.web.authorize(str(start["Location"]), sub="guest", email="")
    back = client.get("/kit/auth/social/sandcorp/callback/", query)
    sent += [str(start["Location"]), str(query), str(back["Location"])]
    _open(client, token)
    _join(client)
    _, late = _person("late")
    _open(late, token)
    late.post("/invite/accept/")

    stored = _every_row()
    assert "perm.invite.accepted" in stored
    assert token not in stored
    assert token not in caplog.text
    assert not [address for address in sent if token in address]


@pytest.fixture
def meeting_at_the_user_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    """두 연결이 모두 사용자 행을 잠그기 직전까지 온 뒤에 겨루게 한다."""
    barrier = threading.Barrier(2)
    lock = kit.lock_user

    def meet(user_id: int | str) -> object:
        barrier.wait(timeout=5)
        return lock(user_id)

    monkeypatch.setattr(kit, "lock_user", meet)
    monkeypatch.setattr("accounts.homes.lock_user", meet)


def _at_once(*jobs: Callable[[], object]) -> list[str]:
    """각각 다른 연결에서 겹쳐 돌린 결과(성공은 「ok」, 실패는 오류 이름)."""
    outcomes: list[str] = []

    def run(job: Callable[[], object]) -> None:
        try:
            job()
            outcomes.append("ok")
        except Exception as error:  # 무엇이 났는지 시험이 본다
            outcomes.append(type(error).__name__)
        finally:
            connection.close()

    threads = [threading.Thread(target=run, args=(job,)) for job in jobs]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    return sorted(outcomes)


@pytest.mark.django_db(transaction=True)
def test_two_invites_accepted_at_once_make_one_home(meeting_at_the_user_lock: None) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("accounts.homes.lock_user", lambda user_id: None)  # 준비는 겨루지 않는다
        first, second = _home("first", "첫 집"), _home("second", "둘째 집")
    tokens = [_invite(first)[1], _invite(second)[1]]
    guest = find_or_create_user(ISSUER, "guest")

    outcomes = _at_once(
        *[lambda t=token: invites.accept(web_principal(guest), t) for token in tokens]
    )

    assert outcomes == ["OtherHome", "ok"]
    assert len(_homes_of(guest)) == 1


@pytest.mark.django_db(transaction=True)
def test_accepting_while_making_a_home_leaves_one_home(
    meeting_at_the_user_lock: None,
) -> None:
    with pytest.MonkeyPatch.context() as patch:
        patch.setattr("accounts.homes.lock_user", lambda user_id: None)
        owner = _home()
    token = _invite(owner)[1]
    guest = find_or_create_user(ISSUER, "guest")

    outcomes = _at_once(
        lambda: invites.accept(web_principal(guest), token),
        lambda: homes.create_home(guest, "내 집", 1),
    )

    # 받기가 먼저면 만들기는 그 집을 돌려주고, 만들기가 먼저면 받기가 거절된다.
    held = _homes_of(guest)
    assert (held, outcomes) in ((["우리 집"], ["ok", "ok"]), (["내 집"], ["OtherHome", "ok"]))
    assert Tenant.objects.count() == 1 + (held == ["내 집"])
