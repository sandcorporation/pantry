"""계정 합치기(시나리오 20)."""

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.auth.models import ExternalIdentity, FederatedSubject
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.invites import InviteUnusable
from sandcorp_kit.perm.models import RoleAssignment

from accounts import homes, invites
from accounts.identity import username_for
from config.tests.support import (
    Idp,
    add_args,
    at_home,
    call,
    invite_in,
    notify,
    open_home,
    result,
    rpc,
    web_principal,
)
from stock.models import Batch, StockItem


def _user(sub: str) -> User | None:
    name = username_for("https://idp.example.test/", sub)
    return User.objects.filter(username=name).first()


def _homes() -> dict[str, dict[str, str]]:
    """집 → 지금 구성원(sub) → 역할. 이 파일의 시험이 쓰는 sub 만 본다."""
    subs = {}
    for sub in ("old", "new", "third", "family", "owner", "final"):
        if user := _user(sub):
            subs[user.pk] = sub
    found: dict[str, dict[str, str]] = {t.name: {} for t in Tenant.objects.all()}
    for row in RoleAssignment.objects.filter(
        membership__status=Membership.Status.ACTIVE
    ).select_related("membership__tenant", "role"):
        membership = row.membership
        assert subs[membership.user_id] not in found[membership.tenant.name]
        found[membership.tenant.name][subs[membership.user_id]] = row.role.key
    return found


def _stock(token: str) -> list[str]:
    return [row["name"] for row in result(call(token, "get_pantry"))["stock"]]


def _merge() -> int:
    return notify("user.merged", from_sub="old", to_sub="new")


@pytest.mark.django_db
@pytest.mark.parametrize("survivor_known", [False, True])
def test_a_survivor_without_a_home_takes_over_home_role_and_records(
    idp: Idp, survivor_known: bool
) -> None:
    _, old_web = open_home(idp, "old", "옛 집")
    old_token = idp.token("old")
    result(call(old_token, "apply_changes", add_args("두부")))
    if survivor_known:
        idp.login(Client(), "new")

    assert _merge() == 204

    web = Client()
    new = idp.login(web, "new")
    assert "두부" in web.get("/").content.decode()
    assert _stock(idp.token("new")) == ["두부"]
    assert _homes() == {"옛 집": {"new": "owner"}}
    assert [b.actor_id for b in Batch.unscoped(reason="시험: 누가")] == [new.pk]
    # 사라지는 계정의 신원 연결은 없고, 남은 세션·토큰으로는 그 집이 열리지 않는다.
    assert _user("old") is None
    assert not ExternalIdentity.objects.filter(provider_sub="old").exists()
    assert not FederatedSubject.objects.filter(sub="old").exists()
    assert "두부" not in old_web.get("/").content.decode()
    assert call(old_token, "get_pantry").status_code == 401


@pytest.mark.django_db
def test_a_survivor_who_left_that_home_before_gets_it_back(idp: Idp) -> None:
    owner, _ = open_home(idp, "owner", "우리 집")
    invite_in(idp, owner, "old")
    survivor, _ = invite_in(idp, owner, "new")
    with at_home(survivor) as principal:
        homes.leave_home(principal)
    invite_in(idp, owner, "family")

    assert _merge() == 204

    assert _homes() == {"우리 집": {"owner": "owner", "new": "family", "family": "family"}}
    # 옮겨 온 멤버십이 먼저 들어온 것이다 — 남는 계정이 예전에 들어온 때로 세지 않는다.
    assert notify("user.deleted", sub="owner") == 204
    assert _homes() == {"우리 집": {"new": "owner", "family": "family"}}


@pytest.mark.django_db
@pytest.mark.parametrize("owner_sub", ["old", "new"])
def test_two_accounts_in_one_home_become_one_with_the_higher_role(idp: Idp, owner_sub: str) -> None:
    owner, _ = open_home(idp, owner_sub, "우리 집")
    invite_in(idp, owner, "new" if owner_sub == "old" else "old")
    invite_in(idp, owner, "family")
    with at_home(owner) as principal:
        pending = invites.create(principal).token
    result(call(idp.token("old"), "apply_changes", add_args("두부")))

    assert _merge() == 204

    assert _homes() == {"우리 집": {"new": "owner", "family": "family"}}
    assert Membership.objects.count() == 2
    survivor = _user("new")
    assert survivor is not None
    assert [b.actor_id for b in Batch.unscoped(reason="시험: 누가")] == [survivor.pk]
    invites.accept(web_principal(idp.login(Client(), "third")), pending)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("old", "new", "left"),
    [
        ("family", "reader", "family"),
        ("reader", "family", "family"),
        ("reader", "reader", "reader"),
        ("owner", "reader", "owner"),
        ("reader", "owner", "owner"),
    ],
)
def test_two_accounts_in_one_home_keep_the_wider_access(
    idp: Idp, old: str, new: str, left: str
) -> None:
    first = "old" if old == "owner" else "new" if new == "owner" else "owner"
    owner, _ = open_home(idp, first, "우리 집")
    for sub, role in (("old", old), ("new", new)):
        if role == "owner":
            continue
        invite_in(idp, owner, sub)
        user = _user(sub)
        assert user is not None
        membership = Membership.objects.get(user=user)
        with at_home(owner) as principal:
            homes.set_access(principal, membership.pk, role)

    assert _merge() == 204

    # `_homes` 는 한 사람에게 역할이 둘이면 실패한다.
    held = _homes()["우리 집"]
    assert held == {"new": left} | ({} if first != "owner" else {"owner": "owner"})


@pytest.mark.django_db
def test_an_owner_of_another_home_hands_it_to_the_family(idp: Idp) -> None:
    old, _ = open_home(idp, "old", "옛 집")
    invite_in(idp, old, "family")
    result(call(idp.token("old"), "apply_changes", add_args("두부")))
    open_home(idp, "new", "새 집")

    assert _merge() == 204

    assert _homes() == {"옛 집": {"family": "owner"}, "새 집": {"new": "owner"}}
    assert _stock(idp.token("new")) == []
    assert _stock(idp.token("family")) == ["두부"]
    survivor = _user("new")
    assert survivor is not None
    assert [b.actor_id for b in Batch.unscoped(reason="시험: 누가")] == [survivor.pk]


@pytest.mark.django_db
def test_a_home_used_alone_is_kept_and_written_down(idp: Idp) -> None:
    old, _ = open_home(idp, "old", "옛 집")
    result(call(idp.token("old"), "apply_changes", add_args("두부")))
    with at_home(old) as principal:
        pending = invites.create(principal).token
    open_home(idp, "new", "새 집")
    tenant = Tenant.objects.get(name="옛 집")

    assert _merge() == 204

    assert _homes() == {"옛 집": {}, "새 집": {"new": "owner"}}
    assert [i.name for i in StockItem.unscoped(reason="시험: 남은 줄")] == ["두부"]
    assert AuditEvent.objects.filter(tenant_id=tenant.pk, action="home.abandoned").count() == 1
    with pytest.raises(InviteUnusable):
        invites.accept(web_principal(idp.login(Client(), "third")), pending)


@pytest.mark.django_db
def test_the_merged_away_account_is_refused_and_the_survivor_sees_the_home(idp: Idp) -> None:
    open_home(idp, "old", "옛 집")
    token = idp.token("old")
    result(call(token, "apply_changes", add_args("두부")))
    assert _merge() == 204
    users = User.objects.count()

    assert rpc("tools/list", token=token).status_code == 401
    assert call(token, "get_pantry").status_code == 401
    client = Client()
    query = idp.callback_query(client, "old")
    back = client.get("/kit/auth/social/sandcorp/callback/", query)

    assert (back.status_code, back["Location"]) == (303, "/?login=failed")
    assert User.objects.count() == users and _user("old") is None
    assert not ExternalIdentity.objects.filter(provider_sub="old").exists()
    assert not FederatedSubject.objects.filter(sub="old").exists()
    assert _stock(idp.token("new")) == ["두부"]
    assert idp.login(Client(), "new") == _user("new")


@pytest.mark.django_db
def test_two_people_who_used_one_request_key_can_still_merge(idp: Idp) -> None:
    owner, _ = open_home(idp, "new", "우리 집")
    invite_in(idp, owner, "old")
    for sub, name in (("new", "두부"), ("old", "우유")):
        args = {**add_args(name), "request_key": "k-1"}
        result(call(idp.token(sub), "apply_changes", args))

    assert _merge() == 204

    keys = Batch.unscoped(reason="시험: 요청 키").order_by("pk")
    assert [b.request_key for b in keys] == ["k-1", ""]


@pytest.mark.django_db
def test_the_same_merge_again_ends_the_same(idp: Idp) -> None:
    old, _ = open_home(idp, "old", "옛 집")
    invite_in(idp, old, "family")
    assert notify("user.merged", event_id="01M", from_sub="old", to_sub="new") == 204
    after = (_homes(), User.objects.count(), Membership.objects.count())

    assert notify("user.merged", event_id="01M", from_sub="old", to_sub="new") == 204
    assert _merge() == 204
    assert notify("user.merged", from_sub="old", to_sub="old") == 204

    assert (_homes(), User.objects.count(), Membership.objects.count()) == after
    # 남은 토큰이 사라진 계정을 다시 만든 뒤에 또 와도 같다.
    call(idp.token("old"), "get_pantry")
    assert _merge() == 204
    assert (_homes(), User.objects.count(), Membership.objects.count()) == after


# 남는 계정의 처음 형편 → 「합치기, 그다음 남는 계정 탈퇴」 뒤의 집.
_AFTER_BOTH = {
    "no home": {"옛 집": {"family": "owner"}},
    "same home": {"옛 집": {"family": "owner"}},
    "own home": {"옛 집": {"family": "owner"}},
    "no home, old alone": {},
    "same home, old alone": {},
    "own home, old alone": {"옛 집": {}},
}


@pytest.mark.django_db
@pytest.mark.parametrize("late_merge", [False, True], ids=["in order", "merge late"])
@pytest.mark.parametrize("shape", _AFTER_BOTH)
def test_withdrawal_and_merge_end_the_same_in_either_order(
    idp: Idp, shape: str, late_merge: bool
) -> None:
    old, _ = open_home(idp, "old", "옛 집")
    if not shape.endswith("alone"):
        invite_in(idp, old, "family")
    if shape.startswith("same"):
        invite_in(idp, old, "new")
    elif shape.startswith("own"):
        open_home(idp, "new", "새 집")

    merge = ("user.merged", {"from_sub": "old", "to_sub": "new"})
    delete = ("user.deleted", {"sub": "new"})
    for kind, fields in (delete, merge) if late_merge else (merge, delete):
        assert notify(kind, **fields) == 204

    assert _homes() == _AFTER_BOTH[shape]
    assert _user("old") is None and _user("new") is None


@pytest.mark.django_db
@pytest.mark.parametrize("late", [False, True], ids=["in order", "first merge late"])
def test_a_chain_of_merges_ends_at_the_last_account(idp: Idp, late: bool) -> None:
    open_home(idp, "old", "옛 집")
    notices = [("old", "new"), ("new", "final")]

    for from_sub, to_sub in reversed(notices) if late else notices:
        assert notify("user.merged", from_sub=from_sub, to_sub=to_sub) == 204

    assert _homes() == {"옛 집": {"final": "owner"}}
