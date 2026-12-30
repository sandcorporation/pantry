"""권한 「고치기까지」·「읽기만」: 서비스와 MCP 도구(명세의 권한 표 1~5)."""

from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace

import pytest
from django.contrib.auth.models import User
from django.test import Client
from sandcorp_kit.audit.models import AuditEvent
from sandcorp_kit.core.context import with_tenant
from sandcorp_kit.core.errors import InsufficientScope, NotFound
from sandcorp_kit.core.models import Membership, Tenant
from sandcorp_kit.core.principal import Principal

from accounts.homes import create_home, set_access
from config.tests.support import Idp, at_home, call, join, result, rpc
from stock import access, history, records, services
from stock.models import Batch, Change, CookLog, HomeInfo, Recipe, ShoppingItem, StockItem

pytestmark = pytest.mark.django_db

# 로그인 서버가 지금 내주는 꼴. `pantry.diners` 는 모른다.
ISSUED = "pantry.read pantry.write"
ME = services.Diner("나", ["땅콩"], [])
READS = {"get_pantry", "get_recipe", "get_meal", "list_changes"}
NEVER_FOR_READERS = {"apply_changes", "finish_shopping"}


@pytest.fixture
def users(idp: Idp) -> dict[str, User]:
    """집주인 `owner`, 고치기까지 `family`, 읽기만 `reader` 가 한 집에 있다."""
    found = {sub: idp.login(Client(), sub) for sub in ("owner", "family", "reader")}
    tenant: Tenant = create_home(found["owner"], "우리 집", 2)
    for sub in ("family", "reader"):
        join(found[sub], tenant, sub)
    return found


@dataclass(frozen=True)
class Rows:
    stock: str
    line: str
    recipe: str
    version: int


@pytest.fixture
def rows(users: dict[str, User]) -> Rows:
    with at_home(users["owner"]) as owner:
        saved = services.apply_changes(
            owner,
            [
                services.AddStock("두부"),
                services.AddShopping("우유"),
                services.AddRecipe("된장찌개", 2),
                services.UpdateHome(1, diners=[ME]),
            ],
        )
    ids = {change.target: change.id for change in saved.changes}
    return Rows(ids["stock"], ids["shopping"], ids["recipe"], 2)


type Write = Callable[[Principal, Rows], object]


def _state() -> list[object]:
    """집의 자료 전부."""
    models = (StockItem, ShoppingItem, CookLog, Recipe, HomeInfo, Batch)
    tenant = Tenant.objects.get()
    with with_tenant(tenant):
        held: list[object] = [list(model.objects.order_by("pk").values()) for model in models]
    return [*held, tenant.name]


def _nicknames() -> list[str]:
    with with_tenant(Tenant.objects.get()):
        return [diner["nickname"] for diner in HomeInfo.objects.get().diners]


def _save(*changes: Callable[[Rows], services.AnyChange]) -> Write:
    return lambda who, rows: services.apply_changes(who, [make(rows) for make in changes])


def _checked_then_finished(who: Principal, rows: Rows) -> None:
    services.check_shopping(who, rows.line, True)
    services.finish_shopping(who)


# 표 2·3: 고치기까지만.
EDITS: dict[str, Write] = {
    "재고 더하기": _save(lambda _: services.AddStock("계란")),
    "재고 쓰기": _save(lambda r: services.UseStock(item_id=r.stock, version=1, left="none")),
    "재고 고치기": _save(lambda r: services.UpdateStock(r.stock, 1, name="순두부")),
    "재고 빼기": _save(lambda r: services.RemoveStock(r.stock, 1)),
    "장보기 더하기": _save(lambda _: services.AddShopping("파")),
    "장보기 고치기": _save(lambda r: services.UpdateShopping(r.line, 1, name="두유")),
    "장보기 빼기": _save(lambda r: services.RemoveShopping(r.line, 1)),
    "장보기 체크": lambda who, rows: services.check_shopping(who, rows.line, True),
    "장보기 끝": lambda who, _: services.finish_shopping(who),
    "해 먹은 기록": _save(lambda _: services.AddCook("된장찌개")),
    "레시피 더하기": _save(lambda _: services.AddRecipe("김치찌개", 2)),
    "레시피 빼기": _save(lambda r: services.RemoveRecipe(r.recipe, 1)),
    "집 이름": _save(lambda r: services.UpdateHome(r.version, name="새 이름")),
    "인원": _save(lambda r: services.UpdateHome(r.version, people=3)),
    "도구": _save(lambda r: services.UpdateHome(r.version, tools=["오븐"])),
    "모두 못 먹는 것": _save(lambda r: services.UpdateHome(r.version, cannot_eat=["우유"])),
    "모두 싫어하는 것": _save(lambda r: services.UpdateHome(r.version, dislikes=["오이"])),
    "사람별과 인원": _save(lambda r: services.UpdateHome(r.version, people=3, diners=[])),
    "사람별과 재고": _save(
        lambda _: services.AddDiner(services.Diner("손님")), lambda _: services.AddStock("계란")
    ),
    "빈 목록": _save(),
}

# 표 4: 두 권한 모두.
DINER_EDITS: dict[str, Write] = {
    "사람 더하기": _save(lambda _: services.AddDiner(services.Diner("손님"))),
    "사람 고치기": _save(
        lambda _: services.UpdateDiner(ME, services.Diner("저", ["새우"], ["가지"], ["두부"]))
    ),
    "사람 빼기": _save(lambda _: services.RemoveDiner(ME)),
    "사람별 통째로": _save(lambda r: services.UpdateHome(r.version, diners=[])),
}


@pytest.mark.parametrize("write", EDITS.values(), ids=EDITS.keys())
def test_only_the_family_edits(users: dict[str, User], rows: Rows, write: Write) -> None:
    if write is EDITS["장보기 끝"]:
        write = _checked_then_finished
        with at_home(users["owner"]) as owner:
            services.check_shopping(owner, rows.line, True)
    before = _state()

    with at_home(users["reader"]) as reader, pytest.raises(InsufficientScope, match="집주인"):
        write(reader, rows)
    assert _state() == before

    if write is EDITS["빈 목록"]:
        return
    with at_home(users["family"]) as family:
        write(family, rows)
    assert _state() != before


@pytest.mark.parametrize("who", ["family", "reader"])
@pytest.mark.parametrize("write", DINER_EDITS.values(), ids=DINER_EDITS.keys())
def test_both_edit_the_diners(users: dict[str, User], rows: Rows, write: Write, who: str) -> None:
    before = _state()

    with at_home(users[who]) as principal:
        write(principal, rows)

    assert _state() != before


# ── 되돌리기(표 5) ───────────────────────────────────────────────────────────


def _batch(users: dict[str, User], *changes: services.AnyChange) -> int:
    with at_home(users["owner"]) as owner:
        saved = services.apply_changes(owner, changes)
    assert saved.batch is not None
    return saved.batch


def _seen(who: Principal, batch: int) -> tuple[bool, str]:
    (entry,) = [e for e in history.list_changes(who) if e.id == batch]
    return entry.undoable, entry.reason


UNDOABLE_BY_BOTH: dict[str, Sequence[services.AnyChange]] = {
    "사람 더하기": [services.AddDiner(services.Diner("손님"))],
    "사람별 통째로": [services.UpdateHome(2, diners=[])],
}
UNDOABLE_BY_FAMILY: dict[str, Sequence[services.AnyChange]] = {
    "인원": [services.UpdateHome(2, people=3)],
    "사람별과 인원": [services.UpdateHome(2, people=3, diners=[])],
    "사람별과 재고": [services.AddDiner(services.Diner("손님")), services.AddStock("계란")],
    "재고": [services.AddStock("계란")],
}


@pytest.mark.parametrize("changes", UNDOABLE_BY_BOTH.values(), ids=UNDOABLE_BY_BOTH.keys())
def test_a_reader_undoes_a_batch_of_diners_only(
    users: dict[str, User], rows: Rows, changes: Sequence[services.AnyChange]
) -> None:
    batch = _batch(users, *changes)

    with at_home(users["reader"]) as reader:
        assert _seen(reader, batch) == (True, "")
        assert services.may_undo(reader, batch)
        services.undo(reader, batch)

    assert _nicknames() == ["나"]


@pytest.mark.parametrize("changes", UNDOABLE_BY_FAMILY.values(), ids=UNDOABLE_BY_FAMILY.keys())
def test_a_reader_leaves_a_batch_with_anything_else(
    users: dict[str, User], rows: Rows, changes: Sequence[services.AnyChange]
) -> None:
    batch = _batch(users, *changes)
    before = _state()

    with at_home(users["reader"]) as reader:
        assert _seen(reader, batch) == (False, access.NO_UNDO)
        assert not services.may_undo(reader, batch)
        with pytest.raises(InsufficientScope, match="집주인"):
            services.undo(reader, batch)
    assert _state() == before

    with at_home(users["family"]) as family:
        assert _seen(family, batch) == (True, "")
        assert services.may_undo(family, batch)
        services.undo(family, batch)


def test_a_batch_from_before_the_diners_column_needs_the_edit_right(
    users: dict[str, User], rows: Rows
) -> None:
    batch = _batch(users, services.UpdateHome(2, diners=[]))
    with with_tenant(Tenant.objects.get()):
        change = Change.objects.get(batch_id=batch)
        assert change.before is not None and change.after is not None
        del change.before["diners"], change.after["diners"]
        change.save()

    with at_home(users["reader"]) as reader:
        assert _seen(reader, batch) == (False, access.NO_UNDO)
        with pytest.raises(InsufficientScope):
            services.undo(reader, batch)


def test_a_number_that_is_not_here_is_not_found(users: dict[str, User], rows: Rows) -> None:
    with at_home(users["reader"]) as reader:
        assert not services.may_undo(reader, 10**6)
        with pytest.raises(NotFound, match="그 묶음이 없습니다"):
            services.undo(reader, 10**6)


# ── 요청 키, 기록, 화면이 쓸 함수 ────────────────────────────────────────────


def test_a_resent_request_is_checked_before_it_is_replayed(
    users: dict[str, User], rows: Rows
) -> None:
    changes = [services.AddStock("계란")]
    with at_home(users["family"]) as family:
        services.apply_changes(family, changes, request_key="같은 요청")
        lowered = replace(family, scopes=frozenset({"pantry.read", access.DINERS}))
        with pytest.raises(InsufficientScope):
            services.apply_changes(lowered, changes, request_key="같은 요청")


def test_a_refusal_leaves_a_security_record_without_values(
    users: dict[str, User], rows: Rows
) -> None:
    with at_home(users["reader"]) as reader, pytest.raises(InsufficientScope):
        services.apply_changes(reader, [services.AddStock("재료표지7q")])

    record = AuditEvent.objects.get(action=access.WRITE)
    said = f"{record.__dict__}"
    assert "재료표지7q" not in said
    assert "@" not in said


@pytest.mark.parametrize(("who", "edits"), [("owner", True), ("family", True), ("reader", False)])
def test_the_screens_ask_what_a_person_may_do(
    users: dict[str, User], who: str, edits: bool
) -> None:
    with at_home(users[who]) as principal:
        assert access.can_edit(principal) is edits
        assert access.can_edit_diners(principal)
        records.home_info(principal)


# ── MCP ──────────────────────────────────────────────────────────────────────


def _listed(token: str) -> set[str]:
    return {t["name"] for t in rpc("tools/list", token=token).json()["result"]["tools"]}


def _refused(token: str, name: str, arguments: dict[str, object]) -> str:
    response = call(token, name, arguments)
    assert response.status_code == 200, response.content
    outcome = response.json()["result"]
    assert outcome["isError"], outcome
    said: str = outcome["content"][0]["text"]
    return said


def _diner(name: str) -> dict[str, object]:
    return {"nickname": name, "cannot_eat": [], "dislikes": []}


def test_a_family_token_of_the_issued_shape_saves_everything(
    idp: Idp, users: dict[str, User], rows: Rows
) -> None:
    token = idp.token("family", ISSUED)
    apply: dict[str, object] = {"changes": [{"op": "add", "target": "stock", "name": "계란"}]}

    assert _listed(token) >= NEVER_FOR_READERS | READS | {"update_home", "undo_change"}
    result(call(token, "apply_changes", apply))
    with at_home(users["family"]) as family:
        services.check_shopping(family, rows.line, True)
    result(call(token, "finish_shopping"))
    changed = result(call(token, "update_home", {"version": 2, "people": 9}))
    result(call(token, "undo_change", {"batch": changed["batch"]}))


def test_a_reader_token_of_the_issued_shape_changes_only_the_diners(
    idp: Idp, users: dict[str, User], rows: Rows
) -> None:
    token = idp.token("reader", ISSUED)
    with at_home(users["owner"]) as owner:
        other = services.apply_changes(owner, [services.AddStock("계란")]).batch

    saved = result(
        call(token, "update_home", {"version": 2, "diners": [_diner("나"), _diner("손님")]})
    )
    before = _state()
    said = _refused(token, "update_home", {"version": 3, "diners": [], "people": 9})
    refused_undo = _refused(token, "undo_change", {"batch": other})

    assert said == refused_undo == access.REFUSED
    assert _state() == before
    entries = result(call(token, "list_changes"))["batches"]
    undoable = {e["batch"]: e["undoable"] for e in entries}
    assert (undoable[saved["batch"]], undoable[other]) == (True, False)
    result(call(token, "undo_change", {"batch": saved["batch"]}))


@pytest.mark.parametrize(
    ("name", "arguments"),
    [
        ("apply_changes", {"changes": [{"op": "add", "target": "stock", "name": "계란"}]}),
        ("finish_shopping", {}),
    ],
)
def test_a_reader_neither_sees_nor_runs_the_edit_tools(
    idp: Idp, users: dict[str, User], rows: Rows, name: str, arguments: dict[str, object]
) -> None:
    token = idp.token("reader", ISSUED)
    with at_home(users["owner"]) as owner:
        services.check_shopping(owner, rows.line, True)
    before = _state()

    assert _listed(token) == READS | {"update_home", "undo_change"}
    _refused(token, name, arguments)

    assert _state() == before


def test_an_ai_that_was_open_before_being_lowered_is_told_why(
    idp: Idp, users: dict[str, User], rows: Rows
) -> None:
    token = idp.token("family", ISSUED)
    assert _listed(token) >= NEVER_FOR_READERS
    member = Membership.objects.get(user=users["family"]).pk
    with at_home(users["owner"]) as owner:
        services.check_shopping(owner, rows.line, True)
        set_access(owner, member, "reader")
    before = _state()
    asked: list[tuple[str, dict[str, object]]] = [
        ("apply_changes", {"changes": [{"op": "add", "target": "stock", "name": "계란"}]}),
        ("finish_shopping", {}),
    ]

    for name, arguments in asked:
        response = call(token, name, arguments)
        assert response.status_code == 200, response.content
        assert "WWW-Authenticate" not in response.headers
        outcome = response.json()["result"]
        assert outcome["isError"], outcome
        assert outcome["structuredContent"]["error"] == "insufficient_scope"
        assert "권한이 없다" in outcome["content"][0]["text"]
    assert _state() == before

    with at_home(users["owner"]) as owner:
        set_access(owner, member, "family")
    for name, arguments in asked:
        result(call(token, name, arguments))
    assert _state() != before


@pytest.mark.parametrize("who", ["owner", "family", "reader"])
def test_a_read_only_token_only_reads(
    idp: Idp, users: dict[str, User], rows: Rows, who: str
) -> None:
    token = idp.token(who, "pantry.read")
    before = _state()

    assert _listed(token) == READS
    asked: list[tuple[str, dict[str, object]]] = [
        ("update_home", {"version": 2, "diners": []}),
        ("undo_change", {"batch": 1}),
    ]
    for name, arguments in asked:
        assert call(token, name, arguments).status_code == 403
    assert _state() == before
    entries = result(call(token, "list_changes"))["batches"]
    assert not any(e["undoable"] for e in entries)


@pytest.mark.parametrize(
    ("who", "scope", "permission", "can_edit", "can_edit_diners"),
    [
        ("owner", ISSUED, "고치기까지", True, True),
        ("family", ISSUED, "고치기까지", True, True),
        ("reader", ISSUED, "읽기만", False, True),
        # 권한은 있는데 연결이 읽기만 받았다.
        ("family", "pantry.read", "고치기까지", False, False),
        ("reader", "pantry.read", "읽기만", False, False),
    ],
)
def test_get_pantry_tells_the_permission_and_what_this_connection_may_edit(
    idp: Idp,
    users: dict[str, User],
    who: str,
    scope: str,
    permission: str,
    can_edit: bool,
    can_edit_diners: bool,
) -> None:
    told = result(call(idp.token(who, scope), "get_pantry"))["access"]

    assert told == {
        "permission": permission,
        "can_edit": can_edit,
        "can_edit_diners": can_edit_diners,
    }


def test_the_server_says_whom_a_reader_asks(idp: Idp, users: dict[str, User]) -> None:
    token = idp.token("reader", ISSUED)

    said = rpc("initialize", token=token).json()["result"]["instructions"]

    assert "「읽기만」" in said
    assert "집주인이 Pantry 웹의 집 화면에서 권한을 바꿀 수 있다" in said
