"""「바뀐 것」: 최근 묶음과 되돌릴 수 있는지. 웹의 기록 화면과 MCP 가 같이 읽는다."""

from dataclasses import dataclass
from datetime import datetime

from sandcorp_kit.core.principal import Principal
from sandcorp_kit.core.scopes import has_scope
from sandcorp_kit.perm.check import require

from accounts.names import member_name
from stock import access, batches, services
from stock.batches import RowChange
from stock.models import Batch

LATER_CHANGED = "뒤에 같은 것을 고쳐 되돌릴 수 없습니다."
MAX_BATCHES = 500


@dataclass(frozen=True, slots=True)
class Entry:
    """묶음 하나."""

    id: int
    at: datetime
    # 사람의 이름. 탈퇴한 사람이면 「탈퇴한 구성원」.
    who: str
    mine: bool
    # "web" 또는 "ai".
    via: str
    # 이 묶음이 되돌린 묶음.
    undoes: int | None
    # 전·후는 `services.data_of` 의 줄 모양. 모르는 대상의 줄은 없다.
    changes: tuple[RowChange, ...]
    # 이미 되돌린 묶음.
    undone: bool
    # 되돌릴 수 없는 까닭. 비었고 `undone` 이 아니면 되돌릴 수 있다.
    reason: str
    # 먼저 되돌릴 묶음 번호(최근 것부터).
    first: tuple[int, ...]

    @property
    def undoable(self) -> bool:
        return not self.undone and not self.reason


def _shown(target: str, row_id: str, values: batches.Values | None) -> dict[str, object] | None:
    return None if values is None else services.data_of(target, row_id, values)


def list_changes(principal: Principal, *, limit: int = 20) -> list[Entry]:
    """최근 것부터 `limit` 개(최대 `MAX_BATCHES`). 묶음 수가 늘어도 질의 수는 같다."""
    require(principal, "pantry.read")
    limit = max(1, min(limit, MAX_BATCHES))
    found = list(
        Batch.objects.select_related("actor").prefetch_related("changes").order_by("-pk")[:limit]
    )
    changes = {batch.pk: sorted(batch.changes.all(), key=lambda c: c.pk) for batch in found}
    standings = batches.standings(changes)
    entries = []
    for batch in found:
        standing = standings[batch.pk]
        undone = standing.undone_by is not None
        reason: str = ""
        first: tuple[int, ...] = ()
        if undone:
            pass
        elif not has_scope(principal.scopes, batches.undo_scope(changes[batch.pk])):
            reason = access.NO_UNDO
        elif standing.unknown:
            reason = batches.UNKNOWN
        elif standing.differs:
            first = standing.first
            reason = LATER_CHANGED if first else batches.CHANGED
        elif standing.taken:
            reason = batches.name_taken(standing.taken)
        entries.append(
            Entry(
                id=batch.pk,
                at=batch.created_at,
                who=member_name(batch.actor),
                mine=batch.actor_id is not None and str(batch.actor_id) == principal.user_id,
                via="web" if batch.via == "web" else "ai",
                undoes=batch.undoes_id,
                changes=tuple(
                    RowChange(
                        c.target,
                        c.target_id,
                        _shown(c.target, c.target_id, c.before),
                        _shown(c.target, c.target_id, c.after),
                    )
                    for c in changes[batch.pk]
                    if batches.known(c)
                ),
                undone=undone,
                reason=reason,
                first=first,
            )
        )
    return entries
