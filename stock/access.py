"""집 자료를 바꾸는 권한. 저장의 검사는 `stock/batches.py` 의 `writing()` 한 곳에서
`require_now` 로 한다.

사람의 권한(「고치기까지」·「읽기만」)과 역할의 짝은 `accounts/homes.py` 의 `Access`."""

from sandcorp_kit.audit.security import deny
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope, intersect
from sandcorp_kit.perm.effective import membership_scopes

# 재고·장보기·레시피·해 먹은 기록·집 정보.
WRITE = "pantry.write"
# 집 정보 가운데 사람별(`diners`).
DINERS = "pantry.diners"

REFUSED = (
    "바꿀 권한이 없어 아무것도 저장하지 않았습니다. 읽기만 권한은 사람별만 고칠 수 있고, "
    "권한은 집주인이 Pantry 웹의 집 화면에서 바꿀 수 있습니다."
)
NO_UNDO = "바꿀 권한이 없어 되돌릴 수 없습니다."


def can_edit(principal: Principal) -> bool:
    """이 요청으로 집 자료를 고칠 수 있는가."""
    return has_scope(principal.scopes, WRITE)


def can_edit_diners(principal: Principal) -> bool:
    """이 요청으로 사람별을 고칠 수 있는가."""
    return has_scope(principal.scopes, DINERS)


def require_now(principal: Principal, scope: str) -> None:
    """요청을 시작할 때의 스코프와 지금 역할이 겹친 것에 `scope` 가 있어야 한다.

    집 잠금을 기다리는 사이 내려간 권한과 꺼진 멤버십을 여기서 막는다."""
    member = principal.membership_id
    held = frozenset[str]() if member is None else membership_scopes(member)
    if not has_scope(intersect(principal.scopes, held), scope):
        raise deny(scope, message=REFUSED)
