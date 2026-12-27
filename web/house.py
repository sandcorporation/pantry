"""집 화면: 집 정보, 구성원, 초대 링크, AI 연결, 내 계정, 나가기·집 지우기.

권한과 집 경계는 부르는 서비스 함수가 지킨다. 화면은 못 하는 것을 보이지 않게만 한다."""

from collections.abc import Callable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import date
from functools import wraps
from typing import Concatenate
from uuid import uuid4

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
from sandcorp_kit.core.errors import (
    Conflict,
    InsufficientScope,
    InvalidArgs,
    NotFound,
    NotPermitted,
)
from sandcorp_kit.perm.check import check, current_principal, require

from accounts import deletion, homes, invites
from accounts.homes import Access
from accounts.names import member_name
from stock import records, services
from web import invites as invite_links
from web.forms import HomeInfoForm, split_list
from web.notices import SAVE_FAILED, tell
from web.refusal import edit_screen, refused
from web.words import with_eul

MAKE_BUTTON = "make-invite"
EDIT_BUTTON = "edit-home"
ADD_DINER_BUTTON = "add-diner"
THEIRS_KEPT = "가족이 고친 값을 그대로 뒀습니다."
UNCHANGED = "바뀐 것이 없습니다."
# 사람 칸이 집 정보 폼에 있던 때 연 화면이 그 칸을 함께 보냈을 때.
DINERS_NOT_SAVED = (
    "사람별 내용은 저장되지 않았습니다. 「사람 더하기」와 사람마다의 「고치기」로 저장해 주세요."
)
LISTS = ("cannot_eat", "dislikes", "tools")
LIST_LABELS = ("모두 · 못 먹는 것", "모두 · 싫어하는 것", "조리 도구")
DINER_KEYS = ("nickname", "cannot_eat", "can_eat", "dislikes")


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
            if refused(error):
                raise  # `RefusalMiddleware`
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
    access: Access

    @property
    def anchor(self) -> str:
        return f"access-{self.membership_id}"


@dataclass(frozen=True, slots=True)
class InviteRow:
    id: int
    made: str
    until: str
    expired: bool
    access: str


def _day(day: date) -> str:
    return f"{day.month}/{day.day}"


def _members(request: HttpRequest) -> list[MemberRow]:
    rows = []
    for member in homes.members(current_principal(request)):
        mine = member.user.pk == request.user.pk
        name = "나" if mine else member_name(member.user)
        email = member.user.email if member.user.email != name else ""
        row = MemberRow(member.membership_id, name, email, member.is_owner, mine, member.access)
        rows.append(row)
    return rows


def _page(
    request: HttpRequest, extra: dict[str, object] | None = None, *, status: int = 200
) -> HttpResponse:
    principal = current_principal(request)
    own = bool(check(principal, "member.manage"))
    pending = [
        InviteRow(
            row.id,
            _day(localdate(row.created_at)),
            _day(localdate(row.expires_at)),
            row.expired,
            row.access.label,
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
        "accesses": Access.choices,
        "mcp_url": settings.MCP_RESOURCE,
        **(extra or {}),
    }
    return render(request, "web/house.html", context, status=status)


@require_GET
@_in_home
def show(request: HttpRequest) -> HttpResponse:
    return _page(request)


# ── 집 정보 ──────────────────────────────────────────────────────────────────


def _info_form(request: HttpRequest) -> HomeInfoForm:
    info = records.home_info(current_principal(request))
    initial = {"name": info.name, "people": info.people, "version": info.version}
    initial |= {name: ", ".join(getattr(info, name)) for name in LISTS}
    return HomeInfoForm(initial=initial)


def _info_drawer(
    request: HttpRequest,
    form: HomeInfoForm,
    *,
    failures: Sequence[str] = (),
    status: int = 200,
) -> HttpResponse:
    said = [*failures, *(str(reason) for reason in form.non_field_errors())]
    drawer = {
        "title": "집 정보 고치기",
        "body": "web/_home_form.html",
        "close": f"/house/#{EDIT_BUTTON}",
        "focus_title": not form.errors,
        "form": form,
        "failure": " ".join(reason for reason in said if reason),
    }
    return _page(request, {"drawer": drawer}, status=status)


def _told(request: HttpRequest, text: str, stale: str, *, undo: int | None = None) -> None:
    """`stale` 은 저장하지 않은 것. 있으면 오류로 알린다."""
    said = f"{text} {stale}" if stale else text
    tell(request, said, undo=undo, error=bool(stale), focus=EDIT_BUTTON)


def _clash(request: HttpRequest, form: HomeInfoForm, stale: str) -> HttpResponse:
    """먼저 바뀐 지금 값과 내 값을 나란히 보이고 고르게 한다."""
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
    differences = [pair for pair in pairs if pair[1] != pair[2]]
    if not differences:
        _told(request, UNCHANGED, stale)
        return redirect("house")
    # 내가 보낸 값은 그대로 다시 싣고, 읽은 판만 지금 것으로 바꾼다. 옛 화면의 사람 칸은 싣지 않고
    # 표시만 남긴다 — 저장한 뒤에도 알린다.
    names = ("name", "people", *LISTS, "diners")
    carried = [(name, value) for name in names for value in request.POST.getlist(name)]
    carried.append(("version", str(info.version)))
    drawer = {
        "title": "다른 사람이 먼저 고쳤습니다",
        "body": "web/_stock_clash.html",
        "close": f"/house/#{EDIT_BUTTON}",
        "focus_title": True,
        "item_name": info.name,
        "differences": differences,
        "carried": carried,
        "failure": stale,
    }
    return _page(request, {"drawer": drawer}, status=409)


def _rejected(
    request: HttpRequest, form: HomeInfoForm, error: InvalidArgs, stale: str
) -> HttpResponse:
    """서비스가 거절한 까닭을 그 칸에 붙인다."""
    for key, reasons in error.fields.items():
        name = key.rsplit(".", 1)[-1]
        form.add_error(name if name in form.fields else None, reasons[0])
    return _info_drawer(request, form, failures=[stale], status=400)


@require_http_methods(["GET", "POST"])
@_in_home
@edit_screen
def edit(request: HttpRequest) -> HttpResponse:
    """이름·인원·「모두」·조리 도구. 사람 목록은 보내지도 바꾸지도 않는다."""
    principal = current_principal(request)
    if request.method == "GET":
        return _info_drawer(request, _info_form(request))
    stale = DINERS_NOT_SAVED if "diners" in request.POST else ""
    if request.POST.get("keep") == "theirs":
        _told(request, THEIRS_KEPT, stale)
        return redirect("house")
    # 옛 화면의 사람 더하기·빼기 단추는 저장하지 않는다.
    if "add_diner" in request.POST or "del_diner" in request.POST:
        form = HomeInfoForm(initial=request.POST.dict())
        return _info_drawer(request, form, failures=[stale or DINERS_NOT_SAVED])
    form = HomeInfoForm(request.POST)
    if not form.is_valid():
        return _info_drawer(request, form, failures=[stale], status=400)
    change = services.UpdateHome(
        version=form.cleaned_data["version"] or 0,
        name=form.cleaned_data["name"],
        people=form.cleaned_data["people"],
        cannot_eat=form.items("cannot_eat"),
        dislikes=form.items("dislikes"),
        tools=form.items("tools"),
    )
    try:
        saved = services.apply_changes(principal, [change])
    except services.ChangesConflict:
        return _clash(request, form, stale)
    except InvalidArgs as error:
        return _rejected(request, form, error, stale)
    except DatabaseError:
        return _info_drawer(request, form, failures=[SAVE_FAILED, stale], status=503)
    text = UNCHANGED if saved.batch is None else "집 정보를 고쳤습니다."
    _told(request, text, stale, undo=saved.batch)
    return redirect("house")


# ── 사람 한 명 ───────────────────────────────────────────────────────────────
#
# 주소에는 차례 번호만 쓴다. 별명과 목록의 값은 본문으로만 오간다. 저장할 때는 폼을 열 때 읽은 값
# (`was_*`)으로 그 사람을 찾는다.


@dataclass(frozen=True, slots=True)
class DinerFields:
    """사람 서랍의 칸. 목록 칸은 쉼표로 나눈 글이다."""

    nickname: str = ""
    cannot_eat: str = ""
    dislikes: str = ""
    # None 은 이 칸이 없던 때 연 화면이다 — 다시 그려도 칸을 두지 않는다.
    can_eat: str | None = ""

    def diner(self) -> services.Diner:
        return services.Diner(
            self.nickname.strip(),
            split_list(self.cannot_eat),
            split_list(self.dislikes),
            None if self.can_eat is None else split_list(self.can_eat),
        )


def _stored(diner: Mapping[str, object]) -> services.Diner:
    return services.Diner(**records.read_diner(diner))


def _read(request: HttpRequest) -> services.Diner | None:
    """폼을 열 때 읽은 그 사람. 쉼표가 든 항목이 있어 항목마다 따로 싣는다."""
    if "was_nickname" not in request.POST:
        return None
    return services.Diner(
        request.POST["was_nickname"],
        request.POST.getlist("was_cannot_eat"),
        request.POST.getlist("was_dislikes"),
        # 새 화면은 비어 있어도 빈 값 하나를 싣는다.
        request.POST.getlist("was_can_eat") if "was_can_eat" in request.POST else None,
    )


def _diners(request: HttpRequest) -> list[services.Diner]:
    info = records.home_info(current_principal(request))
    return [_stored(diner) for diner in info.diners]


def _position(diners: Sequence[services.Diner], nickname: str) -> int:
    """그 별명의 차례(1부터). 없으면 0."""
    return next((number for number, diner in enumerate(diners, 1) if diner.nickname == nickname), 0)


def _diner_button(number: int) -> str:
    return f"diner-{number}" if number else ADD_DINER_BUTTON


def _diner_drawer(
    request: HttpRequest,
    fields: DinerFields,
    *,
    request_key: str,
    number: int = 0,
    read: services.Diner | None = None,
    again: str = "",
    errors: Mapping[str, str] | None = None,
    failure: str = "",
    status: int = 200,
) -> HttpResponse:
    """`read` 가 있으면 고치기, 없으면 더하기. `again` 은 뺀 사람을 다시 더하는 별명."""
    errors = errors or {}
    editing = read is not None
    focus = next((key for key in DINER_KEYS if key in errors), "")
    if not focus and not editing:
        focus = "nickname"
    drawer = {
        "title": "사람 고치기" if editing else "사람 더하기",
        "body": "web/_diner_form.html",
        "close": f"/house/#{_diner_button(number)}",
        "focus_title": not focus,
        "focus": focus,
        "fields": fields,
        "errors": errors,
        "read": read,
        "again": again,
        "request_key": request_key,
        "failure": failure,
    }
    return _page(request, {"drawer": drawer}, status=status)


def _diner_text(diner: services.Diner) -> str:
    lists = [("못 먹는 것", diner.cannot_eat)]
    if diner.can_eat is not None:
        lists.append(("먹어도 되는 것", diner.can_eat))
    lists.append(("싫어하는 것", diner.dislikes))
    return " · ".join(f"{label} {', '.join(items) or '없음'}" for label, items in lists)


def _diner_clash(
    request: HttpRequest, fields: DinerFields, nickname: str, *, remove: bool
) -> HttpResponse:
    """`nickname` 사람을 그사이 고쳤거나 뺐다. 그 사람의 지금 값과 내 값만 보인다."""
    diners = _diners(request)
    number = _position(diners, nickname)
    mine = fields.diner()
    values = [("nickname", mine.nickname), ("intent", "remove" if remove else "save")]
    values += [("cannot_eat", fields.cannot_eat), ("dislikes", fields.dislikes)]
    if fields.can_eat is not None:
        values.append(("can_eat", fields.can_eat))
    if number:
        now_is = diners[number - 1]
        values.append(("was_nickname", now_is.nickname))
        values += [("was_cannot_eat", item) for item in now_is.cannot_eat]
        values += [("was_dislikes", item) for item in now_is.dislikes]
        # 안 보낸 칸은 견주지 않는다. 빼기는 지금 값을 보이므로 본 것이다.
        if mine.can_eat is not None or remove:
            values += [("was_can_eat", item) for item in ("", *(now_is.can_eat or ()))]
        if remove:
            differences = [("사람", _diner_text(now_is), "뺌")]
            yes = "빼기"
        else:
            lists = [("못 먹는 것", now_is.cannot_eat, mine.cannot_eat)]
            if mine.can_eat is not None:
                lists.append(("먹어도 되는 것", now_is.can_eat or (), mine.can_eat))
            lists.append(("싫어하는 것", now_is.dislikes, mine.dislikes))
            pairs = [("별명", now_is.nickname, mine.nickname)]
            pairs += [
                (label, ", ".join(now) or "없음", ", ".join(dict.fromkeys(my)) or "없음")
                for label, now, my in lists
            ]
            differences = [pair for pair in pairs if pair[1] != pair[2]]
            yes = "내 값으로 바꾸기"
    else:
        if remove:
            tell(request, "이미 뺐거나 별명이 바뀐 사람입니다.", focus=ADD_DINER_BUTTON)
            return redirect("house")
        # 둘이 별명을 똑같이 바꿨다.
        same = _position(diners, mine.nickname)
        differences = []
        if not (same and records.same_diner(asdict(diners[same - 1]), mine)):
            differences = [("사람", "뺐거나 별명을 바꿨습니다", _diner_text(mine))]
        values.append(("again", nickname))
        yes = "다시 더하기"
    if not differences:
        tell(request, UNCHANGED, focus=_diner_button(number))
        return redirect("house")
    values.append(("request_key", uuid4().hex))
    drawer = {
        "title": "다른 사람이 먼저 고쳤습니다",
        "body": "web/_stock_clash.html",
        "close": f"/house/#{_diner_button(number)}",
        "focus_title": True,
        "item_name": nickname,
        "differences": differences,
        "carried": values,
        "yes": yes,
    }
    return _page(request, {"drawer": drawer}, status=409)


def _save_diner(request: HttpRequest, number: int) -> HttpResponse:
    """`number` 가 0 이면 더하기."""
    principal = current_principal(request)
    fields = DinerFields(
        request.POST.get("nickname", ""),
        request.POST.get("cannot_eat", ""),
        request.POST.get("dislikes", ""),
        request.POST.get("can_eat"),
    )
    read = _read(request) if number else None
    again = request.POST.get("again", "") if number else ""
    if request.POST.get("keep") == "theirs":
        held = _position(_diners(request), read.nickname) if read else 0
        tell(request, THEIRS_KEPT, focus=_diner_button(held))
        return redirect("house")
    remove = read is not None and request.POST.get("intent") == "remove"
    change: services.AddDiner | services.UpdateDiner | services.RemoveDiner
    if read is None:
        change = services.AddDiner(fields.diner(), again=again)
    elif remove:
        change = services.RemoveDiner(read)
    else:
        change = services.UpdateDiner(read, fields.diner())
    key = request.POST.get("request_key", "")

    def again_drawer(
        *, request_key: str, errors: Mapping[str, str] | None = None, failure: str = "", status: int
    ) -> HttpResponse:
        return _diner_drawer(
            request,
            fields,
            number=number,
            read=read,
            again=again,
            request_key=request_key,
            errors=errors,
            failure=failure,
            status=status,
        )

    try:
        saved = services.apply_changes(principal, [change], request_key=key)
    except services.ChangesConflict:
        return _diner_clash(request, fields, read.nickname if read else again, remove=remove)
    except InvalidArgs as error:
        errors = {name.rsplit(".", 1)[-1]: said[0] for name, said in error.fields.items()}
        rest = " ".join(said for name, said in errors.items() if name not in DINER_KEYS)
        return again_drawer(request_key=uuid4().hex, errors=errors, failure=rest, status=400)
    except Conflict as error:
        return again_drawer(request_key=uuid4().hex, failure=str(error), status=409)
    except DatabaseError:
        # 저장됐는지 모른다 — 같은 키로 다시 눌러야 두 번 저장하지 않는다.
        return again_drawer(request_key=key, failure=SAVE_FAILED, status=503)
    name = read.nickname if read is not None and remove else fields.nickname.strip()
    held = 0 if remove else _position(_diners(request), name)
    done = "뺐습니다" if remove else "더했습니다" if read is None else "고쳤습니다"
    text = UNCHANGED if saved.batch is None else f"{with_eul(name)} {done}."
    tell(request, text, undo=saved.batch, focus=_diner_button(held))
    return redirect("house")


@require_http_methods(["GET", "POST"])
@_in_home
def add_diner(request: HttpRequest) -> HttpResponse:
    if request.method == "GET":
        return _diner_drawer(request, DinerFields(), request_key=uuid4().hex)
    return _save_diner(request, 0)


@require_http_methods(["GET", "POST"])
@_in_home
def edit_diner(request: HttpRequest, number: int) -> HttpResponse:
    if request.method == "POST" and number:
        return _save_diner(request, number)
    diners = _diners(request)
    if not 1 <= number <= len(diners):
        tell(request, "그 사람이 없습니다.", error=True, focus=ADD_DINER_BUTTON)
        return _page(request, status=404)
    diner = diners[number - 1]
    fields = DinerFields(
        diner.nickname,
        ", ".join(diner.cannot_eat),
        ", ".join(diner.dislikes),
        ", ".join(diner.can_eat or ()),
    )
    return _diner_drawer(request, fields, number=number, read=diner, request_key=uuid4().hex)


# ── 초대 ─────────────────────────────────────────────────────────────────────


@sensitive_variables()
@require_POST
@_in_home
def make_invite(request: HttpRequest) -> HttpResponse:
    """링크는 이 답에만 있다 — 세션·쿠키·주소 어디에도 담지 않는다."""
    # 권한 칸이 생기기 전에 연 화면은 보내지 않는다.
    access = request.POST.get("access", Access.EDIT)
    try:
        created = invites.create(current_principal(request), access)
    except InvalidArgs as error:
        tell(request, str(error), error=True, focus=MAKE_BUTTON)
        return redirect("house")
    except DatabaseError:
        tell(request, "링크를 만들지 못했습니다. 다시 눌러 주세요.", error=True, focus=MAKE_BUTTON)
        return redirect("house")
    fresh: dict[str, object] = {
        "fresh": invite_links.link(request, created.token),
        "fresh_access": Access(access).label,
    }
    response = _page(request, fresh)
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


# ── 권한 ─────────────────────────────────────────────────────────────────────


@require_POST
@_in_home
def set_access(request: HttpRequest, membership_id: int) -> HttpResponse:
    principal = current_principal(request)
    access = request.POST.get("access", "")
    focus = f"access-{membership_id}"
    try:
        homes.set_access(principal, membership_id, access)
    except InsufficientScope:
        # 화면을 연 사이 집주인이 바뀌었다.
        tell(request, "집주인만 권한을 바꿀 수 있습니다. 바꾸지 않았습니다.", error=True)
    except NotPermitted as error:
        tell(request, str(error), error=True, focus=focus)
    except NotFound:
        tell(request, "이미 나간 사람입니다. 바꾸지 않았습니다.", error=True, focus=MAKE_BUTTON)
    except InvalidArgs as error:
        tell(request, str(error), error=True, focus=focus)
    except DatabaseError:
        tell(request, SAVE_FAILED, error=True, focus=focus)
    else:
        rows = _members(request)
        name = next((row.name for row in rows if row.membership_id == membership_id), None)
        # 저장한 사이 나간 사람은 줄이 없다. 알릴 이름도 없다.
        if name is not None:
            tell(request, f"{name} 님은 이제 「{Access(access).label}」입니다.", focus=focus)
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
        body=(
            f"남긴 기록은 「{name}」에 그대로 있습니다. 사람별로 적은 것도 집에 남으니, 지우려면 "
            "먼저 빼세요. 다시 들어오려면 새 초대가 필요합니다."
        ),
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
