"""다음 화면 아래에 한 번 보이는 결과 알림. 모든 화면이 같이 쓴다(`web/_dock.html`)."""

from django.http import HttpRequest
from django.utils.functional import SimpleLazyObject

_KEY = "notice"
SAVE_FAILED = "저장하지 못했습니다. 다시 눌러 주세요."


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


def context(request: HttpRequest) -> dict[str, object]:
    """템플릿이 읽을 때만 꺼낸다 — 안 보인 알림은 남는다."""
    session = getattr(request, "session", None)
    if session is None:
        return {}
    return {"notice": SimpleLazyObject(lambda: session.pop(_KEY, None))}
