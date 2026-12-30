"""권한 「고치기까지」·「읽기만」의 화면. 서비스와 MCP 는 `stock/tests/test_access.py`."""

from dataclasses import dataclass
from html.parser import HTMLParser
from typing import Any

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.test import Client
from django.urls import Resolver404, resolve
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.models import Membership, Tenant

from accounts import homes, invites
from accounts.identity import find_or_create_user
from config.tests.support import at_home, join
from stock import access, meals, records, services
from stock.models import (
    Batch,
    CookLog,
    HomeInfo,
    Meal,
    MealCheck,
    Recipe,
    ShoppingItem,
    StockItem,
)
from web.urls import urlpatterns

pytestmark = pytest.mark.django_db

# 주소 이름의 갈래. 새 이름은 한 곳에 넣어야 한다.
EDITING = {
    "add",
    "add-meal",
    "add-meal-recipe",
    "plan-recipe",
    "edit-meal",
    "edit-stock",
    "shopping",
    "finish-shopping",
    "edit-shopping",
    "check-shopping",
    "check-meal-line",
    "edit-meal-check",
    "edit-recipe",
    "save-recipe",
    "save-recipe-before",
    "delete-recipe",
    "delete-meal",
    "meal-anytime",
    "save-meal-recipe",
    "meal-done",
    "save-made-recipe",
    "edit-home",
    "undo",
}
DINERS = {"add-diner", "edit-diner"}
OWNER_ONLY = {"make-invite", "cancel-invite", "set-access", "remove-member", "delete-home"}
NO_HOME_DATA = {
    "home",
    "create-home",
    "close-done",
    "recipes",
    "recipe",
    "meals",
    "meal",
    "log",
    "log-changes",
    "made",
    "house",
    "leave-home",
    "invite",
    "invite-accept",
    "auth-webhook",
    "logout",
    "static",
}
ME = services.Diner("별명1", ["땅콩"], [])


@dataclass
class Person:
    web: Client
    user: User


@dataclass
class House:
    owner: Person
    family: Person
    reader: Person
    stock: str
    line: str
    checked: str
    recipe: str
    meal: str
    mixed: int


def person(sub: str) -> Person:
    user = find_or_create_user(settings.TEST_ISSUER, sub, f"{sub}@example.test")
    web = Client()
    web.force_login(user)
    return Person(web, user)


@pytest.fixture
def house() -> House:
    owner, family, reader = person("owner"), person("family"), person("reader")
    tenant = homes.create_home(owner.user, "우리 집", 2)
    join(family.user, tenant, "family")
    join(reader.user, tenant, "reader")
    with at_home(owner.user) as principal:
        saved = services.apply_changes(
            principal,
            [
                services.AddStock("두부"),
                services.AddShopping("우유"),
                services.AddShopping("파"),
                services.AddRecipe("된장찌개", 2),
                services.AddCook("된장찌개"),
                services.UpdateHome(1, diners=[ME]),
                meals.AddMeal(name="카레"),
            ],
        )
        lines = [c.id for c in saved.changes if c.target == "shopping"]
        services.check_shopping(principal, lines[1], True)
    ids = {change.target: change.id for change in saved.changes}
    assert saved.batch is not None
    return House(
        owner,
        family,
        reader,
        ids["stock"],
        lines[0],
        lines[1],
        ids["recipe"],
        ids["meal"],
        saved.batch,
    )


def set_access(house: House, who: Person, value: str) -> None:
    membership = Membership.objects.get(user=who.user)
    with at_home(house.owner.user) as principal:
        homes.set_access(principal, membership.pk, value)


def state() -> list[object]:
    models = (StockItem, ShoppingItem, MealCheck, CookLog, Recipe, Meal, HomeInfo, Batch)
    tenant = Tenant.objects.get()
    with with_tenant(tenant):
        held: list[object] = [list(model.objects.order_by("pk").values()) for model in models]
    return [*held, tenant.name]


def text(response: Any) -> str:
    return str(response.content.decode())


def editing(house: House) -> dict[str, tuple[str, dict[str, str]]]:
    """고치는 주소마다 저장이 될 만한 POST 한 번."""
    stock = {"name": "계란", "amt": "count", "count": "1", "unit": "개", "place": "냉장"}
    info = {"name": "새 집", "people": "3", "version": "2"}
    picked = {"servings": "2", "shown": "2", "when": "any", "request_key": "k-plan"}
    recipe = {"name": "새 이름", "servings": "3", "version": "1", "request_key": "k-recipe"}
    return {
        "add": ("/add/", stock | {"due": "", "request_key": "k-add"}),
        "add-meal": ("/meals/add/", {}),
        "add-meal-recipe": (f"/meals/add/{house.recipe}/", picked),
        "plan-recipe": (f"/recipes/{house.recipe}/add-meal/", picked),
        "edit-meal": (f"/meals/{house.meal}/edit/", picked | {"name": "찌개", "version": "1"}),
        "edit-stock": (f"/stock/{house.stock}/", {"intent": "remove", "version": "1"}),
        "shopping": ("/shopping/", {"name": "계란", "request_key": "k-quick"}),
        "finish-shopping": ("/shopping/finish/", {}),
        "edit-shopping": (f"/shopping/{house.line}/", {"intent": "remove", "version": "1"}),
        "check-shopping": (f"/shopping/{house.line}/check/", {"checked": "1"}),
        "check-meal-line": (
            "/shopping/meals/check/",
            {"name": "계란", "need_unit": "개", "seen": "1", "checked": "1", "was": "0"},
        ),
        "edit-meal-check": ("/shopping/meals/1/", {"amt": "count", "count": "1"}),
        "edit-recipe": (f"/recipes/{house.recipe}/edit/", recipe),
        "save-recipe": (f"/recipes/{house.recipe}/save-lines/", recipe),
        "save-recipe-before": (f"/recipes/{house.recipe}/save/", recipe),
        "delete-recipe": (f"/recipes/{house.recipe}/delete/", {"version": "1"}),
        "delete-meal": (f"/meals/{house.meal}/delete/", {"version": "1", "request_key": "k-gone"}),
        "meal-anytime": (f"/meals/{house.meal}/anytime/", {"version": "1", "request_key": "k-any"}),
        "save-meal-recipe": (f"/meals/{house.meal}/save-recipe/", recipe | {"to": "new"}),
        "meal-done": (f"/meals/{house.meal}/done/", {"version": "1", "request_key": "k-done"}),
        # 권한은 기록을 찾기 전에 본다.
        "save-made-recipe": ("/log/1/save-recipe/", {"to": "new", "name": "카레"}),
        "edit-home": ("/house/edit/", info),
        "undo": (f"/undo/{house.mixed}/", {}),
    }


def assert_refused(response: Any) -> None:
    assert response.status_code == 403, response.content
    shown = text(response)
    assert access.REFUSED in shown
    # 앱의 화면 안이고 돌아갈 길이 있다.
    assert 'class="sc-app"' in shown and "화면으로</a>" in shown


def test_every_web_address_has_one_kind() -> None:
    kinds = (EDITING, DINERS, OWNER_ONLY, NO_HOME_DATA)
    names = {pattern.name for pattern in urlpatterns}

    assert names == set().union(*kinds)
    assert sum(len(kind) for kind in kinds) == len(names)


@pytest.mark.parametrize("name", sorted(EDITING))
def test_a_reader_is_refused_at_every_editing_address(house: House, name: str) -> None:
    url, data = editing(house)[name]
    before = state()

    response = house.reader.web.post(url, data)

    assert_refused(response)
    assert state() == before


@pytest.mark.parametrize(
    "url",
    [
        "/add/",
        "/stock/{stock}/",
        "/shopping/{line}/",
        "/recipes/{recipe}/edit/",
        "/meals/{meal}/save-recipe/",
        "/meals/{meal}/done/",
        "/meals/add/",
        "/meals/add/{recipe}/",
        "/recipes/{recipe}/add-meal/",
        "/meals/{meal}/edit/",
        "/house/edit/",
    ],
)
def test_a_reader_opening_an_edit_address_sees_no_form(house: House, url: str) -> None:
    ids = {"stock": house.stock, "line": house.line, "recipe": house.recipe, "meal": house.meal}
    address = url.format(**ids)

    assert_refused(house.reader.web.get(address))
    assert house.family.web.get(address).status_code == 200


def test_a_refusal_on_the_web_leaves_a_security_record(house: House) -> None:
    house.reader.web.post("/shopping/finish/")

    assert AuditEvent.objects.filter(action=access.WRITE).count() == 1


class Targets(HTMLParser):
    """화면의 폼(POST)과 링크가 가는 주소 이름."""

    def __init__(self) -> None:
        super().__init__()
        self.forms: set[str] = set()
        self.links: set[str] = set()

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        held = dict(attrs)
        if tag == "form" and held.get("method") == "post":
            self._add(self.forms, held.get("action"))
        elif tag == "a":
            self._add(self.links, held.get("href"))

    def _add(self, found: set[str], url: str | None) -> None:
        path = (url or "").split("#")[0].split("?")[0]
        try:
            name = resolve(path).url_name
        except Resolver404:
            return
        if name:
            found.add(name)


def targets(who: Person, url: str) -> Targets:
    response = who.web.get(url)
    assert response.status_code == 200, url
    found = Targets()
    found.feed(text(response))
    return found


def screens(house: House) -> list[str]:
    return [
        "/",
        "/shopping/",
        "/meals/",
        f"/meals/{house.meal}/",
        "/recipes/",
        f"/recipes/{house.recipe}/",
        "/log/",
        "/log/changes/",
        "/house/",
        "/house/diners/new/",
        "/house/diners/1/",
    ]


def test_a_reader_screens_lead_to_nothing_they_cannot_do(house: House) -> None:
    for url in screens(house):
        found = targets(house.reader, url)

        assert not found.forms & (EDITING | OWNER_ONLY), url
        # `/shopping/` 링크는 메뉴다. 그 주소의 고치기는 POST 다.
        assert not found.links & (EDITING - {"shopping"} | OWNER_ONLY), url


def test_the_family_screens_keep_their_controls(house: House) -> None:
    expected = {
        "/": ({"add", "edit-stock"}, set()),
        "/shopping/": ({"edit-shopping"}, {"shopping", "check-shopping", "finish-shopping"}),
        f"/recipes/{house.recipe}/": ({"edit-recipe", "plan-recipe"}, {"delete-recipe"}),
        "/meals/": ({"add-meal"}, set()),
        f"/meals/{house.meal}/": ({"save-meal-recipe", "edit-meal"}, {"delete-meal"}),
        "/log/changes/": (set(), {"undo"}),
        "/house/": ({"edit-home", "add-diner", "edit-diner"}, set()),
    }
    for url, (links, forms) in expected.items():
        found = targets(house.family, url)

        assert links <= found.links, url
        assert forms <= found.forms, url


def test_both_see_the_home_and_only_the_reader_loses_the_controls(house: House) -> None:
    for who in (house.reader, house.family):
        assert "두부" in text(who.web.get("/"))
        assert "우유" in text(who.web.get("/shopping/"))
        assert "된장찌개" in text(who.web.get("/recipes/"))
        assert "된장찌개" in text(who.web.get("/log/"))
        assert "땅콩" in text(who.web.get("/house/"))

    reader = text(house.reader.web.get("/shopping/"))

    assert 'type="checkbox"' not in reader and "shopping.js" not in reader
    assert 'id="finish"' not in reader
    # 담은 줄만.
    assert reader.count("담음</span>") == 1 and reader.count("pt-got") == 1
    assert "고치기</span>" not in text(house.reader.web.get("/"))


def test_empty_screens_offer_a_reader_nothing_to_add() -> None:
    owner, reader = person("owner"), person("reader")
    join(reader.user, homes.create_home(owner.user, "우리 집", 2), "reader")
    hint = "AI에게 레시피를 저장해 달라고 하세요"

    stock = text(reader.web.get("/"))

    assert "아직 식재료가 없습니다" in stock and "AI 연결" in stock
    assert 'href="/add/"' not in stock and 'href="/add/"' in text(owner.web.get("/"))
    assert hint not in text(reader.web.get("/recipes/"))
    assert hint in text(owner.web.get("/recipes/"))


@pytest.mark.parametrize("who", ["reader", "family"])
def test_both_add_edit_and_remove_a_diner(house: House, who: str) -> None:
    web = getattr(house, who).web

    added = web.post("/house/diners/new/", {"nickname": "손님", "request_key": "k1"})
    edited = web.post(
        "/house/diners/2/",
        {"nickname": "손님", "dislikes": "가지", "was_nickname": "손님", "request_key": "k2"},
    )

    assert added.status_code == 302 and edited.status_code == 302
    with at_home(house.owner.user) as principal:
        assert records.home_info(principal).diners[1]["dislikes"] == ["가지"]

    removed = web.post(
        "/house/diners/2/",
        {"intent": "remove", "was_nickname": "손님", "was_dislikes": "가지", "request_key": "k3"},
    )

    assert removed.status_code == 302
    with at_home(house.owner.user) as principal:
        assert len(records.home_info(principal).diners) == 1


def test_a_reader_undoes_diners_and_nothing_else(house: House) -> None:
    assert f'action="/undo/{house.mixed}/"' in text(house.family.web.get("/log/changes/"))
    assert f'action="/undo/{house.mixed}/"' not in text(house.reader.web.get("/log/changes/"))
    assert access.NO_UNDO not in text(house.reader.web.get("/log/changes/"))

    house.reader.web.post("/house/diners/new/", {"nickname": "손님", "request_key": "k1"})
    log = text(house.reader.web.get("/log/changes/"))
    with with_tenant(Tenant.objects.get()):
        diners = Batch.objects.order_by("-pk")[0].pk

    assert f'action="/undo/{diners}/"' in log
    assert f'action="/undo/{house.mixed}/"' not in log

    assert house.reader.web.post(f"/undo/{diners}/").status_code == 302
    with at_home(house.owner.user) as principal:
        assert len(records.home_info(principal).diners) == 1


def test_a_reader_still_reads_why_a_later_change_blocks_an_undo(house: House) -> None:
    house.reader.web.post("/house/diners/new/", {"nickname": "손님", "request_key": "k1"})
    house.family.web.post(
        "/house/diners/2/",
        {"nickname": "손님", "dislikes": "가지", "was_nickname": "손님", "request_key": "k2"},
    )

    assert 'class="pt-block"' in text(house.reader.web.get("/log/changes/"))


def test_the_family_undoes_a_mixed_batch(house: House) -> None:
    assert house.family.web.post(f"/undo/{house.mixed}/").status_code == 302

    with with_tenant(Tenant.objects.get()):
        assert not StockItem.objects.exists()


@pytest.mark.parametrize("who", ["reader", "family"])
def test_both_keep_their_own_ai_connection_logout_and_leaving(house: House, who: str) -> None:
    web = getattr(house, who).web
    shown = text(web.get("/house/"))
    reader_says = "사람별로 못 먹는 것·먹어도 되는 것·싫어하는 것만 고칩니다. 권한은 집주인이"

    assert (reader_says in shown) is (who == "reader")
    assert ("바뀐 것은 기록에서 되돌릴 수 있습니다." in shown) is (who == "family")
    assert f'value="{settings.MCP_RESOURCE}"' in shown and 'action="/logout/"' in shown
    assert web.post("/house/leave/").status_code == 302
    assert homes.active_membership(getattr(house, who).user.pk) is None


@pytest.mark.parametrize("who", ["reader", "family"])
def test_only_the_owner_invites_removes_changes_access_and_deletes(house: House, who: str) -> None:
    web = getattr(house, who).web
    owner = Membership.objects.get(user=house.owner.user)
    other = house.family if who == "reader" else house.reader
    target = Membership.objects.get(user=other.user)
    with at_home(house.owner.user) as principal:
        invite = invites.create(principal).invite.pk

    assert web.post("/house/invites/", {"access": "family"}).status_code == 403
    assert web.post(f"/house/invites/{invite}/cancel/").status_code == 403
    assert web.post(f"/house/members/{owner.pk}/remove/").status_code == 403
    assert web.post("/house/delete/", {"name": "우리 집"}).status_code == 403

    said = web.post(
        f"/house/members/{target.pk}/access/",
        {"access": "reader" if other is house.family else "family"},
        follow=True,
    )

    assert "집주인만 권한을 바꿀 수 있습니다." in text(said)
    held = homes.access_of(target.pk)
    assert held == ("family" if other is house.family else "reader")
    shown = text(web.get("/house/"))
    assert "/access/" not in shown and 'name="access"' not in shown


# ── 연 사이에 내려간 사람 ────────────────────────────────────────────────────


def test_lowering_and_raising_applies_to_the_next_request_of_one_session(house: House) -> None:
    form = {"name": "계란", "amt": "count", "count": "1", "unit": "개", "place": "냉장"}
    form |= {"due": "", "request_key": "k-add"}
    assert house.family.web.get("/add/").status_code == 200

    set_access(house, house.family, "reader")

    assert_refused(house.family.web.post("/add/", form))

    set_access(house, house.family, "family")

    assert house.family.web.post("/add/", form).status_code == 302


def test_keeping_my_value_after_being_lowered_is_refused(house: House) -> None:
    mine = {"name": "순두부", "amt": "unknown", "unit": "개", "place": "냉장", "due": ""}
    url = f"/stock/{house.stock}/"
    house.owner.web.post(url, mine | {"name": "연두부", "version": "1", "request_key": "o"})
    clash = house.family.web.post(url, mine | {"version": "1", "request_key": "f"})
    assert clash.status_code == 409
    set_access(house, house.family, "reader")
    before = state()

    response = house.family.web.post(url, mine | {"version": "2", "request_key": "again"})

    assert_refused(response)
    assert state() == before


def test_a_scripted_check_is_told_that_the_refusal_is_about_access(house: House) -> None:
    url = f"/shopping/{house.line}/check/"
    fetch = {"X-Requested-With": "fetch"}
    assert f'data-refused="{access.REFUSED}"' in text(house.family.web.get("/shopping/"))
    set_access(house, house.family, "reader")

    response = house.family.web.post(url, {"checked": "1"}, headers=fetch)

    assert response.status_code == 403 and response["X-Pantry-Refused"] == "1"


def test_undo_in_a_notice_and_the_finish_box_follows_the_access_when_drawn(house: House) -> None:
    house.family.web.post("/shopping/finish/")
    assert "되돌리기</button>" in text(house.family.web.get("/shopping/"))

    set_access(house, house.family, "reader")
    lowered = text(house.family.web.get("/shopping/"))

    assert "재고에 1가지 넣음" in lowered and "되돌리기</button>" not in lowered
    assert 'action="/shopping/done/close/"' in lowered
    assert house.family.web.post("/shopping/done/close/").status_code == 302
    assert "재고에 1가지 넣음" not in text(house.family.web.get("/shopping/"))


def test_a_notice_left_before_being_lowered_has_no_undo(house: House) -> None:
    house.family.web.post("/shopping/", {"name": "계란", "request_key": "k"})
    set_access(house, house.family, "reader")

    shown = text(house.family.web.get("/shopping/"))

    assert "계란을 더했습니다." in shown and "되돌리기</button>" not in shown


# ── 집주인의 화면 ────────────────────────────────────────────────────────────


def test_the_owner_changes_access_and_is_told(house: House) -> None:
    member = Membership.objects.get(user=house.family.user)
    anchor = f"access-{member.pk}"
    before = text(house.owner.web.get("/house/"))
    assert f'action="/house/members/{member.pk}/access/"' in before
    assert 'aria-label="family@example.test 권한"' in before

    said = house.owner.web.post(
        f"/house/members/{member.pk}/access/", {"access": "reader"}, follow=True
    )

    shown = text(said)
    assert homes.access_of(member.pk) == "reader"
    assert "님은 이제 「읽기만」입니다." in shown
    select = shown[shown.index(f'id="{anchor}"') :]
    assert "autofocus" in select[: select.index(">")]
    assert '<option value="reader" selected>' in select[: select.index("</select>")]
    assert ">가족</span>" in shown


def test_a_person_who_leaves_right_after_the_save_is_not_an_error(
    house: House, monkeypatch: pytest.MonkeyPatch
) -> None:
    member = Membership.objects.get(user=house.reader.user).pk
    save = homes.set_access

    def save_then_leave(principal: Any, membership_id: int, value: str) -> None:
        save(principal, membership_id, value)
        with at_home(house.reader.user) as leaving:
            homes.leave_home(leaving)

    monkeypatch.setattr(homes, "set_access", save_then_leave)

    answer = house.owner.web.post(f"/house/members/{member}/access/", {"access": "family"})

    assert (answer.status_code, answer["Location"]) == (302, "/house/")


def test_the_owner_has_no_access_control_on_their_own_row(house: House) -> None:
    owner = Membership.objects.get(user=house.owner.user)

    assert f"/house/members/{owner.pk}/access/" not in text(house.owner.web.get("/house/"))


@pytest.mark.parametrize(
    ("value", "said"),
    [("admin", "권한은 「고치기까지」와 「읽기만」 가운데 하나입니다."), ("reader", "이미 나간")],
)
def test_access_is_not_saved_for_an_unknown_value_or_a_person_who_left(
    house: House, value: str, said: str
) -> None:
    member = Membership.objects.get(user=house.family.user)
    if value == "reader":
        house.family.web.post("/house/leave/")

    response = house.owner.web.post(
        f"/house/members/{member.pk}/access/", {"access": value}, follow=True
    )

    assert said in text(response)
    assert homes.access_of(member.pk) == "family"


@pytest.mark.parametrize(
    ("sent", "label", "preview"),
    [
        ({"access": "reader"}, "읽기만", "reader"),
        ({"access": "family"}, "고치기까지", "family"),
        # 권한 칸이 생기기 전에 연 화면.
        ({}, "고치기까지", "family"),
    ],
)
def test_the_owner_invites_with_an_access_and_the_guest_reads_what_it_allows(
    house: House, sent: dict[str, str], label: str, preview: str
) -> None:
    made = text(house.owner.web.post("/house/invites/", sent))

    assert f"「{label}」 권한입니다. 7일 안에 한 번 쓸 수 있습니다." in made
    assert f"까지 · {label}</span>" in made
    link = made[made.index('id="fresh" readonly value="') :].split('"')[3]
    guest = Client()
    guest.post("/invite/", {"token": link.split("#")[1]})
    shown = text(guest.get("/invite/"))
    assert ("것만 고칩니다." in shown) is (preview == "reader")
    assert ("함께 보고 고칩니다." in shown) is (preview == "family")


def test_an_invite_with_an_unknown_access_is_not_made(house: House) -> None:
    response = house.owner.web.post("/house/invites/", {"access": "owner"}, follow=True)

    assert "가운데 하나입니다." in text(response)
    with at_home(house.owner.user) as principal:
        assert invites.pending(principal) == []
