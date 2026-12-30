"""다음 화면 아래에 한 번 보이는 결과 알림. 모든 화면이 같이 쓴다(`web/_dock.html`)."""

from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject
from sandcorp_kit.core.context import current_tenant_or_none
from sandcorp_kit.perm.check import current_principal

from stock import services

_KEY = "notice"
SAVE_FAILED = "저장하지 못했습니다. 다시 눌러 주세요."
# 알림 글 자체가 초점을 받는다.
NOTICE = "notice"


def tell(
    request: HttpRequest,
    text: str,
    *,
    undo: int | None = None,
    error: bool = False,
    focus: str = "",
) -> None:
    """`undo` 는 「되돌리기」 로 되돌릴 묶음 번호, `focus` 는 다음 화면에서 초점을 줄 요소."""
    request.session[_KEY] = {"text": text, "undo": undo, "error": error, "focus": focus}


def _shown(request: HttpRequest) -> dict[str, object] | None:
    """「되돌리기」는 그리는 때의 권한을 따른다."""
    notice: dict[str, object] | None = request.session.pop(_KEY, None)
    if notice is None or notice["undo"] is None:
        return notice
    undo = notice["undo"]
    assert isinstance(undo, int)
    may = current_tenant_or_none() is not None and services.may_undo(
        current_principal(request), undo
    )
    return notice if may else {**notice, "undo": None}


def context(request: HttpRequest) -> dict[str, object]:
    """템플릿이 읽을 때만 꺼낸다 — 안 보인 알림은 남는다."""
    if getattr(request, "session", None) is None:
        return {}
    return {"notice": SimpleLazyObject(lambda: _shown(request))}
