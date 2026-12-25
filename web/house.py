"""집 화면: 집 정보, 구성원, 초대 링크, AI 연결, 내 계정, 나가기·집 지우기.

권한과 집 경계는 부르는 서비스 함수가 지킨다. 화면은 못 하는 것을 보이지 않게만 한다."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace
from datetime import date
from functools import wraps
from typing import Any, Concatenate

from django.conf import settings
from django.contrib.auth.decorators import login_required
from django.db import DatabaseError
from django.http import HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.utils.cache import add_never_cache_headers
from django.utils.timezone import localdate
from django.views.decorators.debug import sensitive_variables
from django.views.decorators.http import require_GET, require_http_methods, require_POST
from sandcorp_kit.core.context import current_tenant, current_tenant_or_none
from sandcorp_kit.core.errors import Conflict, InvalidArgs, NotFound, NotPermitted
from sandcorp_kit.perm.check import check, current_principal, require

from accounts import deletion, homes, invites
from accounts.names import member_name
from stock import records, services
from web import invites as invite_links
from web.forms import HomeInfoForm, split_list
from web.notices import SAVE_FAILED, tell
from web.words import with_eul

MAKE_BUTTON = "make-invite"
EDIT_BUTTON = "edit-home"
LISTS = ("cannot_eat", "dislikes", "tools")
LIST_LABELS = ("모두 · 못 먹는 것", "모두 · 싫어하는 것", "조리 도구")
DINER_KEYS = ("nickname", "cannot_eat", "dislikes")


def _in_home[**P](
    view: Callable[Concatenate[HttpRequest, P], HttpResponse],
) -> Callable[Concatenate[HttpRequest, P], HttpResponse]:
    """집이 있는 사람만. 서비스의 거절은 그 상태 코드로 답한다."""

    @wraps(view)
    def wrapped(request: HttpRequest, /, *args: P.args, **kwargs: P.kwargs) -> HttpResponse:
        if current_tenant_or_none() is None:
            return redirect("home")
        try:
            return view(request, *args, **kwargs)
        except (NotPermitted, NotFound) as error:
            return HttpResponse(str(error), status=error.status, content_type="text/plain")

    return login_required(wrapped)


@dataclass(frozen=True, slots=True)
class MemberRow:
    membership_id: int
    name: str
    # 이름과 같으면 비운다.
    email: str
    is_owner: bool
    is_me: bool


@dataclass(frozen=True, slots=True)
class InviteRow:
    id: int
    made: str
    until: str
    expired: bool


def _day(day: date) -> str:
    return f"{day.month}/{day.day}"


def _members(request: HttpRequest) -> list[MemberRow]:
    rows = []
    for member in homes.members(current_principal(request)):
        mine = member.user.pk == request.user.pk
        name = "나" if mine else member_name(member.user)
        email = member.user.email if member.user.email != name else ""
        rows.append(MemberRow(member.membership_id, name, email, member.is_owner, mine))
    return rows


def _page(
    request: HttpRequest, extra: dict[str, object] | None = None, *, status: int = 200
) -> HttpResponse:
    principal = current_principal(request)
    own = bool(check(principal, "member.manage"))
    pending = [
        InviteRow(
            row.id, _day(localdate(row.created_at)), _day(localdate(row.expires_at)), row.expired
        )
        for row in (invites.pending(principal) if own else [])
    ]
    info = records.home_info(principal)
    context = {
        "current": "house",
        "home": current_tenant(),
        "info": info,
        "own": own,
        "members": _members(request),
        "invites": pending,
        "mcp_url": settings.MCP_RESOURCE,
        **(extra or {}),
    }
    return render(request, "web/house.html", context, status=status)


@require_GET
@_in_home
def show(request: HttpRequest) -> HttpResponse:
    return _page(request)


# ── 집 정보 ──────────────────────────────────────────────────────────────────


@dataclass(frozen=True, slots=True)
class DinerRow:
    """고치기 서랍의 사람 한 명. 목록 칸은 쉼표로 나눈 글이다."""

    nickname: str = ""
    cannot_eat: str = ""
    dislikes: str = ""
    errors: Mapping[str, str] = field(default_factory=dict)
    # 초점을 줄 칸.
    focus: str = ""

    @property
    def blank(self) -> bool:
        return not (self.nickname.strip() or self.cannot_eat.strip() or self.dislikes.strip())


def _stored_rows(request: HttpRequest) -> list[DinerRow]:
    info = records.home_info(current_principal(request))
    return [
        DinerRow(d["nickname"], ", ".join(d["cannot_eat"]), ", ".join(d["dislikes"]))
        for d in info.diners
    ]


def _posted_rows(request: HttpRequest) -> list[DinerRow]:
    columns = [request.POST.getlist(f"diner_{key}") for key in DINER_KEYS]
    return [DinerRow(*values) for values in zip(*columns, strict=False)]


def _info_form(request: HttpRequest) -> HomeInfoForm:
    info = records.home_info(current_principal(request))
    initial = {"name": info.name, "people": info.people, "version": info.version}
    initial |= {name: ", ".join(getattr(info, name)) for name in LISTS}
    return HomeInfoForm(initial=initial)


def _info_drawer(
    request: HttpRequest,
    form: HomeInfoForm,
    rows: list[DinerRow],
    *,
    diners_error: str = "",
    failure: str = "",
    focus_add: bool = False,
    status: int = 200,
) -> HttpResponse:
    moved = any(row.focus for row in rows) or focus_add
    drawer = {
        "title": "집 정보 고치기",
        "body": "web/_home_form.html",
        "close": f"/house/#{EDIT_BUTTON}",
        "focus_title": not (form.errors or diners_error or moved),
        "form": form,
        "diners": rows,
        "diners_error": diners_error,
        "focus_add": focus_add,
        "failure": failure or " ".join(str(reason) for reason in form.non_field_errors()),
    }
    return _page(request, {"drawer": drawer}, status=status)


def _move_rows(request: HttpRequest, rows: list[DinerRow]) -> HttpResponse:
    """스크립트 없이 사람을 더하고 뺀다. 저장하지 않는다."""
    focus_add = False
    if "add_diner" in request.POST:
        rows.append(DinerRow(focus="nickname"))
    else:
        index = request.POST["del_diner"]
        rows = [row for number, row in enumerate(rows, 1) if str(number) != index]
        focus_add = True
    form = HomeInfoForm(initial=request.POST.dict())
    return _info_drawer(request, form, rows, focus_add=focus_add)


def _diner_text(cannot_eat: list[str], dislikes: list[str]) -> str:
    avoid, hate = ", ".join(cannot_eat) or "없음", ", ".join(dislikes) or "없음"
    return f"못 먹는 것 {avoid} · 싫어하는 것 {hate}"


def _by_nickname(diners: list[tuple[str, list[str], list[str]]]) -> dict[str, str]:
    found: dict[str, list[str]] = {}
    for nickname, cannot_eat, dislikes in diners:
        found.setdefault(nickname, []).append(_diner_text(cannot_eat, dislikes))
    return {nickname: " / ".join(texts) for nickname, texts in found.items()}


def _diner_pairs(stored: list[dict[str, Any]], rows: list[DinerRow]) -> list[tuple[str, str, str]]:
    theirs = _by_nickname([(d["nickname"], d["cannot_eat"], d["dislikes"]) for d in stored])
    mine = _by_nickname(
        [
            (
                row.nickname.strip(),
                list(dict.fromkeys(split_list(row.cannot_eat))),
                list(dict.fromkeys(split_list(row.dislikes))),
            )
            for row in rows
        ]
    )
    absent = "이 사람 없음"
    return [
        (f"사람 · {name or '별명 없음'}", theirs.get(name, absent), mine.get(name, absent))
        for name in {**theirs, **mine}
    ]


def _clash(request: HttpRequest, form: HomeInfoForm, rows: list[DinerRow]) -> HttpResponse:
    """먼저 바뀐 지금 값과 내 값을 나란히 보이고 고르게 한다. 집주인만 고치니 「가족」이 아니다."""
    info = records.home_info(current_principal(request))
    mine: Mapping[str, list[str]] = {name: list(dict.fromkeys(form.items(name))) for name in LISTS}
    pairs = [
        ("집 이름", info.name, form.cleaned_data["name"]),
        ("인원", f"{info.people}명", f"{form.cleaned_data['people']}명"),
    ]
    pairs += [
        (label, ", ".join(getattr(info, name)) or "없음", ", ".join(mine[name]) or "없음")
        for name, label in zip(LISTS, LIST_LABELS, strict=True)
    ]
    if "diners" in request.POST:
        pairs += _diner_pairs(info.diners, rows)
    differences = [pair for pair in pairs if pair[1] != pair[2]]
    if not differences:
        tell(request, "바뀐 것이 없습니다.", focus=EDIT_BUTTON)
        return redirect("house")
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다.
    names = ("name", "people", *LISTS, "diners", *(f"diner_{key}" for key in DINER_KEYS))
    carried = [(name, value) for name in names for value in request.POST.getlist(name)]
    carried.append(("version", str(info.version)))
    drawer = {
        "title": "먼저 바뀐 내용이 있습니다",
        "body": "web/_stock_clash.html",
        "theirs": "지금",
        "close": f"/house/#{EDIT_BUTTON}",
        "focus_title": True,
        "item_name": info.name,
        "differences": differences,
        "carried": carried,
    }
    return _page(request, {"drawer": drawer}, status=409)


def _rejected(
    request: HttpRequest, form: HomeInfoForm, rows: list[DinerRow], error: InvalidArgs
) -> HttpResponse:
    """서비스가 거절한 까닭을 그 칸에 붙인다. 사람 칸은 `diners.<차례>.<칸>` 이다."""
    found: dict[int, dict[str, str]] = {}
    diners_error = ""
    for key, reasons in error.fields.items():
        parts = key.split(".")
        if "diners" not in parts:
            name = parts[-1]
            form.add_error(name if name in form.fields else None, reasons[0])
        elif parts[-1] == "diners":
            diners_error = reasons[0]
        else:
            found.setdefault(int(parts[-2]), {})[parts[-1]] = reasons[0]
    for index, errors in found.items():
        rows[index] = replace(rows[index], errors=errors)
    if found:
        first = min(found)
        focus = next(key for key in DINER_KEYS if key in found[first])
        rows[first] = replace(rows[first], focus=focus)
    return _info_drawer(request, form, rows, diners_error=diners_error, status=400)


@require_http_methods(["GET", "POST"])
@_in_home
def edit(request: HttpRequest) -> HttpResponse:
    principal = current_principal(request)
    if request.method == "GET":
        require(principal, "pantry.manage")
        return _info_drawer(request, _info_form(request), _stored_rows(request))
    if request.POST.get("keep") == "theirs":
        tell(request, "지금 값을 그대로 뒀습니다.", focus=EDIT_BUTTON)
        return redirect("house")
    rows = _posted_rows(request)
    if "add_diner" in request.POST or "del_diner" in request.POST:
        require(principal, "pantry.manage")
        return _move_rows(request, rows)
    # 아무것도 적지 않은 줄은 뺀다.
    rows = [row for row in rows if not row.blank]
    form = HomeInfoForm(request.POST)
    if not form.is_valid():
        require(principal, "pantry.manage")
        return _info_drawer(request, form, rows, status=400)
    # `diners` 표시가 없는 폼(이 칸이 생기기 전에 연 화면)은 사람 목록을 바꾸지 않는다.
    diners = None
    if "diners" in request.POST:
        diners = [
            services.Diner(row.nickname, split_list(row.cannot_eat), split_list(row.dislikes))
            for row in rows
        ]
    change = services.UpdateHome(
        version=form.cleaned_data["version"] or 0,
        name=form.cleaned_data["name"],
        people=form.cleaned_data["people"],
        cannot_eat=form.items("cannot_eat"),
        dislikes=form.items("dislikes"),
        tools=form.items("tools"),
        diners=diners,
    )
    try:
        saved = services.apply_changes(principal, [change])
    except services.ChangesConflict:
        return _clash(request, form, rows)
    except InvalidArgs as error:
        return _rejected(request, form, rows, error)
    except DatabaseError:
        return _info_drawer(request, form, rows, failure=SAVE_FAILED, status=503)
    text = "바뀐 것이 없습니다." if saved.batch is None else "집 정보를 고쳤습니다."
    tell(request, text, undo=saved.batch, focus=EDIT_BUTTON)
    return redirect("house")


# ── 초대 ─────────────────────────────────────────────────────────────────────


@sensitive_variables()
@require_POST
@_in_home
def make_invite(request: HttpRequest) -> HttpResponse:
    """링크는 이 답에만 있다 — 세션·쿠키·주소 어디에도 담지 않는다."""
    try:
        created = invites.create(current_principal(request))
    except DatabaseError:
        tell(request, "링크를 만들지 못했습니다. 다시 눌러 주세요.", error=True, focus=MAKE_BUTTON)
        return redirect("house")
    response = _page(request, {"fresh": invite_links.link(request, created.token)})
    add_never_cache_headers(response)
    return response


@require_POST
@_in_home
def cancel_invite(request: HttpRequest, invite_id: int) -> HttpResponse:
    try:
        invites.cancel(current_principal(request), invite_id)
    except Conflict:
        tell(request, "이미 쓴 링크입니다.", error=True, focus=MAKE_BUTTON)
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True, focus=MAKE_BUTTON)
    else:
        tell(request, "초대 링크를 취소했습니다.", focus=MAKE_BUTTON)
    return redirect("house")


# ── 되돌릴 수 없는 일: 확인하는 화면(GET)과 실행(POST) ───────────────────────


def _confirm(
    request: HttpRequest,
    *,
    title: str,
    body: str,
    yes: str,
    opener: str,
    name: str = "",
    error: str = "",
    failure: str = "",
    status: int = 200,
) -> HttpResponse:
    confirm = {
        "title": title,
        "body": body,
        "yes": yes,
        "close": f"/house/#{opener}",
        # 적어서 확인할 이름.
        "name": name,
        "name_eul": with_eul(name)[len(name) :] if name else "",
        "error": error,
        "failure": failure,
    }
    return _page(request, {"confirm": confirm}, status=status)


@require_http_methods(["GET", "POST"])
@_in_home
def remove(request: HttpRequest, membership_id: int) -> HttpResponse:
    principal = current_principal(request)
    failure = ""
    if request.method == "POST":
        try:
            removed = homes.remove_member(principal, membership_id)
        except DatabaseError:
            failure = SAVE_FAILED
        else:
            name = member_name(removed.user)
            tell(request, f"{name} 님을 내보냈습니다.", focus=MAKE_BUTTON)
            return redirect("house")
    require(principal, "member.manage")
    target = next((row for row in _members(request) if row.membership_id == membership_id), None)
    if target is None or target.is_me:
        raise NotFound("그 구성원이 없습니다.")
    return _confirm(
        request,
        title=f"{target.name} 님을 내보낼까요?",
        body="바로 웹과 AI 연결이 막힙니다. 남긴 기록은 그대로 있습니다.",
        yes="내보내기",
        opener=f"kick-{membership_id}",
        failure=failure,
        status=503 if failure else 200,
    )


@require_http_methods(["GET", "POST"])
@_in_home
def leave(request: HttpRequest) -> HttpResponse:
    principal = current_principal(request)
    name = current_tenant().name
    failure = ""
    if request.method == "POST":
        try:
            homes.leave_home(principal)
        except DatabaseError:
            failure = SAVE_FAILED
        else:
            tell(request, f"{name}에서 나왔습니다.")
            return redirect("home")
    elif any(row.is_me and row.is_owner for row in _members(request)):
        raise NotPermitted("집주인은 집에서 나갈 수 없습니다.")
    return _confirm(
        request,
        title="집에서 나갈까요?",
        body=f"남긴 기록은 「{name}」에 그대로 있습니다. 다시 들어오려면 새 초대가 필요합니다.",
        yes="나가기",
        opener="leave",
        failure=failure,
        status=503 if failure else 200,
    )


@require_http_methods(["GET", "POST"])
@_in_home
def delete(request: HttpRequest) -> HttpResponse:
    principal = current_principal(request)
    name = current_tenant().name
    error, failure, status = "", "", 200
    if request.method == "POST":
        try:
            deletion.delete_home(principal, request.POST.get("name", ""))
        except InvalidArgs as refused:
            error, status = str(refused), 400
        except DatabaseError:
            failure, status = SAVE_FAILED, 503
        else:
            tell(request, f"{with_eul(name)} 지웠습니다.")
            return redirect("home")
    else:
        require(principal, "home.delete")
    return _confirm(
        request,
        title="집을 지울까요?",
        body="재고·장보기·레시피·기록이 모두 지워지고 구성원도 집이 없는 상태가 됩니다.",
        yes="집 지우기",
        opener="del-home",
        name=name,
        error=error,
        failure=failure,
        status=status,
    )
