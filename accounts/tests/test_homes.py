"""집은 활성 멤버십으로 정한다. 한 사람은 집 하나다."""

import threading
from collections.abc import Generator

import pytest
from django.db import IntegrityError, connection, transaction
from django.db.models.signals import pre_save
from django.test import Client, override_settings
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.perm.effective import delegated_scopes, membership_scopes
from sandcorp_kit.perm.models import RoleAssignment

from accounts.homes import create_home
from accounts.identity import find_or_create_user
from config.tests.support import ALL_SCOPES, Idp, add_args, call, join, result, rpc
from stock.models import StockItem


@pytest.mark.django_db
def test_a_logged_in_person_makes_a_home_and_owns_it(idp: Idp) -> None:
    web = Client()
    user = idp.login(web, "sub-1", "a@example.test")
    assert "집 만들기" in web.get("/").content.decode()

    response = web.post("/home/", {"name": "우리 집", "people": "2"}, follow=True)

    assert "우리 집을 만들었습니다." in response.content.decode()
    membership = Membership.objects.get(user=user)
    assert membership.tenant.name == "우리 집"
    assert membership.tenant.settings == {"people": 2}
    assert [a.role.key for a in RoleAssignment.objects.filter(membership=membership)] == ["owner"]


@pytest.mark.django_db
def test_home_form_says_what_is_wrong() -> None:
    web = Client()
    web.force_login(find_or_create_user("https://idp.example.test/", "sub-1"))
    response = web.post("/home/", {"name": "", "people": "0"})
    assert response.status_code == 400
    assert "집 이름을 적어 주세요." in response.content.decode()
    assert "1 이상 적어 주세요." in response.content.decode()
    assert not Tenant.objects.exists()


@pytest.fixture
def both_making_a_home() -> Generator[None]:
    """두 요청이 모두 「집 없음」을 본 뒤에야 만들게 세운다."""
    barrier = threading.Barrier(2)

    def wait(sender: type[Tenant], **_: object) -> None:
        barrier.wait(timeout=5)

    pre_save.connect(wait, sender=Tenant, weak=False, dispatch_uid="both-making")
    yield
    pre_save.disconnect(sender=Tenant, dispatch_uid="both-making")


@pytest.mark.django_db(transaction=True)
def test_pressing_twice_at_once_makes_one_home(both_making_a_home: None) -> None:
    user = find_or_create_user("https://idp.example.test/", "sub-1")
    clients = [Client(), Client()]
    for client in clients:
        client.force_login(user)
    statuses: list[int] = []

    def press(client: Client) -> None:
        try:
            statuses.append(client.post("/home/", {"name": "집", "people": "2"}).status_code)
        finally:
            connection.close()

    threads = [threading.Thread(target=press, args=(client,)) for client in clients]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert statuses == [302, 302]
    assert Tenant.objects.count() == 1
    assert Membership.objects.count() == 1


@pytest.mark.django_db
def test_the_database_keeps_one_home_per_person() -> None:
    user = find_or_create_user("https://idp.example.test/", "sub-1")
    create_home(user, "첫 집", 2)
    other = Tenant.objects.create(slug="other", name="다른 집")
    with pytest.raises(IntegrityError), transaction.atomic():
        Membership.objects.create(tenant=other, user=user, status=Membership.Status.ACTIVE)
    assert create_home(user, "둘째 집", 2).name == "첫 집"


def _home_with_stock(idp: Idp, sub: str, item: str) -> Tenant:
    tenant = create_home(idp.login(Client(), sub), f"{sub} 집", 2)
    result(call(idp.token(sub), "apply_changes", add_args(item)))
    return tenant


@pytest.mark.django_db
def test_a_request_cannot_pick_another_home(idp: Idp) -> None:
    _home_with_stock(idp, "sub-1", "두부")
    theirs = _home_with_stock(idp, "sub-2", "우유")
    headers = {"X-Tenant": theirs.slug, "Host": f"{theirs.slug}.testserver"}

    with override_settings(ALLOWED_HOSTS=["*"]):
        token = idp.token("sub-1", tenant=theirs.slug)
        seen = result(call(token, "get_pantry", headers=headers, path=f"/mcp?tenant={theirs.slug}"))
        web = Client()
        idp.login(web, "sub-1")
        page = web.get("/", {"tenant": theirs.slug}, headers=headers).content.decode()

    assert [row["name"] for row in seen["stock"]] == ["두부"]
    assert seen["home"]["name"] == "sub-1 집"
    assert "두부" in page and "우유" not in page


@pytest.mark.django_db
def test_someone_without_a_home_gets_no_data(idp: Idp) -> None:
    _home_with_stock(idp, "sub-1", "두부")
    token = idp.token("sub-9")

    listed = rpc("tools/list", token=token)
    called = call(token, "get_pantry")
    written = call(token, "apply_changes", add_args("우유"))

    assert listed.json()["result"]["tools"] == []
    for response in (called, written):
        assert response.status_code == 403, response.content
        assert "두부" not in response.content.decode()
    assert StockItem.unscoped(reason="시험: 저장된 줄 세기").count() == 1


@pytest.mark.django_db
def test_family_has_no_manage_scope(idp: Idp) -> None:
    owner = idp.login(Client(), "sub-1")
    tenant = create_home(owner, "집", 2)
    membership = join(idp.login(Client(), "sub-2"), tenant, "family")
    asked = ALL_SCOPES.split()

    assert "pantry.manage" in delegated_scopes(asked, Membership.objects.get(user=owner).pk)
    assert delegated_scopes(asked, membership.pk) == {"pantry.read", "pantry.write"}
    assert "pantry.manage" not in membership_scopes(membership.pk)
    result(call(idp.token("sub-2"), "apply_changes", add_args("계란")))
    with with_tenant(tenant):
        assert [item.name for item in StockItem.objects.all()] == ["계란"]
