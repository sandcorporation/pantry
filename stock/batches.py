"""묶음: 집 자료의 모든 쓰기가 지나는 곳.

**잠금 순서는 여기서 정한다** — `writing()` 이 집 잠금을 맨 먼저 잡고, 그 뒤에 요청 키와 줄을
읽는다. 한 집의 묶음은 차례대로 돌아 서로 다른 순서로 줄을 잡아도 교착하지 않는다.

대상 종류를 더하려면 `version` 칸이 있는 모델의 `Target` 을 `TARGETS` 에 넣는다. 저장·되돌리기·
전후 기록은 그대로 쓴다.

`TARGETS` 에 없는 대상(뒤 버전이 저장한 것)은 `known()` 이 가른다. 읽을 때는 그 변경을 빼고, 그런
줄이 하나라도 든 묶음은 되돌리지 않는다. 쓰기는 오류다.
"""

import hashlib
import json
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import date, datetime
from decimal import Decimal
from typing import Any

from django.db import transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.context import current_tenant
from sandcorp_kit.core.errors import Conflict
from sandcorp_kit.core.models import TenantScoped
from sandcorp_kit.core.principal import Principal

from accounts.homes import lock_home
from stock import access
from stock.cuts import Lacked
from stock.models import (
    Batch,
    Change,
    CookLog,
    HomeInfo,
    Meal,
    Recipe,
    ShoppingItem,
    StockItem,
)

type Values = dict[str, Any]


@dataclass(frozen=True, slots=True)
class Target:
    """변경의 대상 종류. `fields` 는 전·후로 남기고 되돌릴 때 견주는 칸이다."""

    key: str
    model: type[TenantScoped]
    fields: tuple[str, ...]
    # 묶음 밖에서 바뀌는 칸. 전·후에 남겨 지운 줄을 되살릴 때만 쓰고, 견주거나 고친 줄을
    # 되돌릴 때는 보지 않는다.
    loose: tuple[str, ...] = ()
    # 집 안에서 하나뿐이어야 하는 칸. 되돌리기는 지금 그 값을 가진 남의 줄을 그대로 둔다.
    once: str = ""

    def snapshot(self, row: TenantScoped) -> Values:
        values = {name: _plain(getattr(row, name)) for name in (*self.fields, *self.loose)}
        return {**values, "version": getattr(row, "version")}  # noqa: B009

    def loaded(self, values: Values) -> Values:
        """저장해 둔 값을 모델 칸의 파이썬 값으로. 칸이 생기기 전의 묶음에는 그 칸이 없다."""
        meta = self.model._meta
        return {
            name: meta.get_field(name).to_python(values[name])  # type: ignore[union-attr]
            for name in self.fields
            if name in values
        }

    def same(self, left: Values | None, right: Values | None) -> bool:
        """버전을 뺀 값이 같은가. 둘 다 없음(지운 줄)도 같다. 한쪽에 없는 칸은 견주지 않는다."""
        if left is None or right is None:
            return left is right
        mine, theirs = self.loaded(left), self.loaded(right)
        return all(mine[name] == theirs[name] for name in mine.keys() & theirs.keys())

    def held_outside(self, ids: Sequence[str]) -> frozenset[object]:
        """`ids` 가 아닌 줄이 가진 `once` 값."""
        if not self.once:
            return frozenset()
        others = self.model._default_manager.exclude(pk__in=ids)
        return frozenset(others.values_list(self.once, flat=True))

    def rows(self, ids: Sequence[str]) -> dict[str, TenantScoped]:
        found = self.model._default_manager.filter(pk__in=ids)
        return {str(row.pk): row for row in found}


STOCK = Target(
    "stock",
    StockItem,
    (
        "name",
        "place",
        "amount",
        "count",
        "unit",
        "arrived_amount",
        "arrived_count",
        "arrived_unit",
        "bought_on",
        "expires_on",
        "expires_estimated",
        "added_at",
        "used",
    ),
)
COOK = Target("cook", CookLog, ("cooked_on", "menu", "note"))
RECIPE = Target("recipe", Recipe, ("name", "servings", "ingredients", "steps"))
MEAL = Target(
    "meal",
    Meal,
    (
        "planned_on",
        "slot",
        "name",
        "servings",
        "ingredients",
        "steps",
        "recipe_id",
        "recipe_version",
        "status",
        "cook_id",
        "lacked",
    ),
    # 레시피로 저장할 때 묶음 밖에서 더한다 — 되돌려도 본 적 있는 내용은 「바뀐」 것이 아니다.
    loose=("recipe_seen",),
)


@dataclass(frozen=True, slots=True)
class _HomeTarget(Target):
    def loaded(self, values: Values) -> Values:
        """`name` 은 `HomeInfo` 의 칸이 아니라 `Tenant.name` 이다."""
        columns = tuple(name for name in self.fields if name != "name")
        return {**Target(self.key, self.model, columns).loaded(values), "name": values["name"]}


HOME = _HomeTarget(
    "home", HomeInfo, ("name", "people", "cannot_eat", "dislikes", "tools", "diners")
)
SHOPPING = Target(
    "shopping",
    ShoppingItem,
    ("name", "food", "amount", "count", "unit", "place", "keep_days"),
    loose=("checked",),
    once="name",
)
TARGETS = {target.key: target for target in (STOCK, SHOPPING, COOK, RECIPE, HOME, MEAL)}


def known(change: Change) -> bool:
    return change.target in TARGETS


def _plain(value: object) -> object:
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, date | datetime):
        return value.isoformat()
    return value


@dataclass(frozen=True, slots=True)
class RowChange:
    target: str
    id: str
    before: Values | None
    after: Values | None


def _completes(change: RowChange) -> bool:
    before, after = change.before, change.after
    if before is None or after is None:
        return False
    was, then = before["status"], after["status"]
    return bool(was == Meal.Status.LEFT and then == Meal.Status.DONE)


@dataclass(frozen=True, slots=True)
class Saved:
    """저장한 결과. 바뀐 줄이 없으면 묶음도 없다(`batch is None`)."""

    batch: int | None
    changes: tuple[RowChange, ...]
    # 되돌리면서 같은 이름의 줄이 이미 있어 되살리지 않은 이름.
    kept: tuple[str, ...] = ()

    @property
    def lacked(self) -> tuple[Lacked, ...]:
        """이 묶음이 요리를 완료하면서 모자라거나 줄이지 못한 재료."""
        return tuple(
            Lacked(**line)
            for change in self.changes
            if change.target == MEAL.key and _completes(change)
            for line in change.after["lacked"]  # type: ignore[index]
        )


class Draft:
    """만드는 중인 묶음. 줄은 이것으로만 쓴다 — 전·후가 남고 버전이 묶음마다 한 번 오른다."""

    def __init__(self, principal: Principal) -> None:
        self._principal = principal
        self._touched: dict[tuple[str, str], tuple[Values | None, Values | None]] = {}
        self.kept: list[str] = []

    def stored(self, target: Target, row: TenantScoped) -> Values | None:
        """이 묶음을 시작하기 전의 값. 이 묶음이 만든 줄이면 None."""
        key = (target.key, str(row.pk))
        return self._touched[key][0] if key in self._touched else target.snapshot(row)

    def create(self, target: Target, row: TenantScoped) -> None:
        row.save(force_insert=True)
        self._note(target, str(row.pk), None, target.snapshot(row))

    def change(self, target: Target, row: TenantScoped, **values: Any) -> None:
        before = target.snapshot(row)
        for name, value in values.items():
            setattr(row, name, value)
        if (target.key, str(row.pk)) not in self._touched:
            setattr(row, "version", before["version"] + 1)  # noqa: B010
        row.save()
        self._note(target, str(row.pk), before, target.snapshot(row))

    def delete(self, target: Target, row: TenantScoped) -> None:
        self._note(target, str(row.pk), target.snapshot(row), None)
        row.delete()

    def restore(self, target: Target, row_id: str, values: Values) -> None:
        """지운 줄을 같은 번호로 되살린다. 버전은 뒤로 가지 않는다."""
        pk = target.model._meta.pk.to_python(row_id)
        loose = {name: values[name] for name in target.loose}
        kept = {**target.loaded(values), **loose, "pk": pk, "version": values["version"] + 1}
        self.create(target, target.model(**kept))

    def _note(
        self, target: Target, row_id: str, before: Values | None, after: Values | None
    ) -> None:
        key = (target.key, row_id)
        if key in self._touched:
            before = self._touched[key][0]
        self._touched[key] = (before, after)

    def commit(
        self, *, undoes: Batch | None = None, request_key: str = "", request_digest: str = ""
    ) -> Saved:
        # 되돌리기는 견주는 칸이 같아도 남긴다. 이제 안 쓰는 칸만 고친 옛 묶음도 「되돌림」이 된다.
        changes = tuple(
            RowChange(key, row_id, before, after)
            for (key, row_id), (before, after) in self._touched.items()
            if undoes is not None or not TARGETS[key].same(before, after)
        )
        if not changes:
            return Saved(None, (), tuple(self.kept))
        user_id = self._principal.user_id
        batch = Batch.objects.create(
            created_at=now(),
            actor_id=None if user_id is None else int(user_id),
            via=self._principal.via,
            undoes=undoes,
            request_key=request_key,
            request_digest=request_digest,
        )
        for change in changes:
            Change.objects.create(
                batch=batch,
                target=change.target,
                target_id=change.id,
                before=change.before,
                after=change.after,
            )
        return Saved(batch.pk, changes, tuple(self.kept))


@contextmanager
def writing(principal: Principal, needs: str) -> Iterator[Draft]:
    """쓰기 하나의 트랜잭션. 집 잠금을 먼저 잡고 `needs` 권한을 본다.

    예외가 나가면 아무것도 남지 않는다."""
    with transaction.atomic():
        lock_home(current_tenant().pk)
        access.require_now(principal, needs)
        yield Draft(principal)


def saved_of(batch: Batch) -> Saved:
    changes = tuple(
        RowChange(change.target, change.target_id, change.before, change.after)
        for change in Change.objects.filter(batch=batch).order_by("pk")
        if known(change)
    )
    return Saved(batch.pk, changes)


# ── 요청 키 ──────────────────────────────────────────────────────────────────


# 나중에 생긴 칸(변경과 재료 줄). 안 보냈으면 지문에 넣지 않는다 — 배포가 겹쳐 두 이미지가 받아도
# 같은 요청의 지문은 같다.
_LATER_ARGS = frozenset({"kcal", "no_kcal", "old_kcal_sent"})


def _without_unsent(values: Values) -> Values:
    return {
        name: value
        for name, value in values.items()
        if name not in _LATER_ARGS or (value is not None and value is not False)
    }


def _sent(change: Any) -> Values:  # Any: 변경 dataclass
    sent = _without_unsent(asdict(change))
    if sent.get("ingredients") is not None:
        sent["ingredients"] = [_without_unsent(line) for line in sent["ingredients"]]
    return sent


def digest(changes: Sequence[Any]) -> str:  # Any: 변경 dataclass
    body = [[type(change).__name__, _sent(change)] for change in changes]
    text = json.dumps(body, sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(text.encode()).hexdigest()


class RequestUndone(Conflict):
    """그 요청 키로 저장한 묶음이 지금 되돌려져 있다. 다시 저장하려면 새 키로 보낸다."""


def replay(principal: Principal, request_key: str, request_digest: str) -> Saved | None:
    """이 사람이 이 집에서 그 키로 저장한 결과. `writing()` 안에서 부른다.

    그 묶음이 되돌려져 있으면 `RequestUndone` — 보낸 내용이 달라도 같다."""
    if not request_key or principal.user_id is None:
        return None
    batch = Batch.objects.filter(actor_id=int(principal.user_id), request_key=request_key).first()
    if batch is None:
        return None
    if _undone_by(batch.pk, _undos(batch.pk)) is not None:
        raise RequestUndone("이 요청으로 저장한 것은 되돌렸습니다. 아무것도 저장하지 않았습니다.")
    if batch.request_digest != request_digest:
        raise Conflict("이 요청 키는 다른 내용에 이미 썼습니다. 아무것도 저장하지 않았습니다.")
    return saved_of(batch)


# ── 되돌리기 ─────────────────────────────────────────────────────────────────


def _only_diners_differ(change: Change) -> bool:
    before, after = change.before, change.after
    if change.target != HOME.key or before is None or after is None:
        return False
    # 칸이 생기기 전의 묶음에는 `diners` 가 없다.
    if "diners" not in before or "diners" not in after:
        return False
    names = (before.keys() | after.keys()) - {"version"}
    return {name for name in names if before.get(name) != after.get(name)} == {"diners"}


def undo_scope(changes: Sequence[Change]) -> str:
    """이 묶음을 되돌리는 데 필요한 권한."""
    if changes and all(_only_diners_differ(change) for change in changes):
        return access.DINERS
    return access.WRITE


class UndoBlocked(Conflict):
    """`batches` 는 먼저 되돌릴 묶음 번호(최근 것부터)."""

    def __init__(self, message: str, batches: Sequence[int]) -> None:
        super().__init__(message, extra={"batches": json.dumps(list(batches))})
        self.batches = list(batches)


@dataclass(frozen=True, slots=True)
class Standing:
    """묶음 하나를 지금 되돌릴 수 있는지."""

    # 이 묶음을 지금 되돌려 놓고 있는 묶음.
    undone_by: int | None
    # 지금 값이 이 묶음이 남긴 값과 다른 줄이 있다.
    differs: bool
    # 먼저 되돌릴 묶음(최근 것부터).
    first: tuple[int, ...]
    # 값은 같아도 되돌리면 겹치는 이름(남의 줄이 가졌다).
    taken: str
    # 모르는 대상의 줄이 있다. 그러면 위의 셋은 보지 않고 비운다.
    unknown: bool


def _undone_by(batch_id: int, undos: Mapping[int, Sequence[int]]) -> int | None:
    """되돌리기를 다시 되돌렸으면 None."""
    for undo in sorted(undos.get(batch_id, ()), reverse=True):
        if _undone_by(undo, undos) is None:
            return undo
    return None


def _undos(after: int) -> dict[int, list[int]]:
    """`after` 번 뒤의 되돌리기: 되돌려진 묶음 → 되돌린 묶음들. 되돌리기는 늘 뒤 번호다."""
    undos: dict[int, list[int]] = {}
    later = Batch.objects.filter(pk__gt=after, undoes__isnull=False)
    for undone, undo in later.values_list("undoes_id", "pk"):
        undos.setdefault(undone, []).append(undo)
    return undos


def _clashing_name(change: Change, held: frozenset[object]) -> str:
    """고친 줄을 이전 이름으로 되돌릴 때 그 이름을 남의 줄이 가졌으면 그 이름."""
    once = TARGETS[change.target].once
    if not once or change.before is None or change.after is None:
        return ""
    value = change.before.get(once)
    return str(value) if value in held else ""


def standings(changes: Mapping[int, Sequence[Change]]) -> dict[int, Standing]:
    """묶음 번호 → 그 묶음의 변경들을 받아 되돌릴 수 있는지 본다.

    묶음이 몇 개든 질의 수는 같다."""
    if not changes:
        return {}
    every = [change for mine in changes.values() for change in mine]
    rows: dict[tuple[str, str], TenantScoped] = {}
    owners: dict[str, list[tuple[object, str]]] = {}
    for key, target in TARGETS.items():
        ids = {change.target_id for change in every if change.target == key}
        if not ids:
            continue
        rows.update({(key, row_id): row for row_id, row in target.rows(list(ids)).items()})
        if target.once:
            held = target.model._default_manager.values_list(target.once, "pk")
            owners[key] = [(value, str(pk)) for value, pk in held]

    def differs(change: Change) -> bool:
        target = TARGETS[change.target]
        row = rows.get((change.target, change.target_id))
        return not target.same(change.after, None if row is None else target.snapshot(row))

    unknown = {number for number, mine in changes.items() if not all(map(known, mine))}
    # 모르는 대상이 든 묶음에서 견줄 줄. 하나도 없다 — 일부만 보고 가르지 않는다.
    judged = {number: [] if number in unknown else mine for number, mine in changes.items()}
    differing = {
        number: {(c.target, c.target_id) for c in mine if differs(c)}
        for number, mine in judged.items()
    }
    oldest = min(changes)
    undos = _undos(oldest)
    touched: dict[tuple[str, str], list[tuple[int, int | None]]] = {}
    if moved := set().union(*differing.values()):
        later = Change.objects.filter(
            target_id__in={row_id for _, row_id in moved}, batch_id__gt=oldest
        ).values_list("target", "target_id", "batch_id", "batch__undoes_id")
        for key, row_id, number, undoes in later:
            touched.setdefault((key, row_id), []).append((number, undoes))

    found = {}
    for number, mine in judged.items():
        after = {
            (other, undoes)
            for row in differing[number]
            for other, undoes in touched.get(row, ())
            if other > number and _undone_by(other, undos) is None
        }
        # 되돌리기가 아닌 묶음이 있으면 그것만 준다.
        first = [other for other, undoes in after if undoes is None]
        first = first or [other for other, _ in after]
        ids = {c.target_id for c in mine}
        names = (
            _clashing_name(c, frozenset(v for v, pk in owners.get(c.target, ()) if pk not in ids))
            for c in mine
        )
        found[number] = Standing(
            undone_by=_undone_by(number, undos),
            differs=bool(differing[number]),
            first=tuple(sorted(first, reverse=True)),
            taken=next((name for name in names if name), ""),
            unknown=number in unknown,
        )
    return found


def _standing(batch: Batch) -> Standing:
    return standings({batch.pk: list(Change.objects.filter(batch=batch))})[batch.pk]


def undone_by(batch: Batch) -> Batch | None:
    """이 묶음을 지금 되돌려 놓고 있는 묶음. 되돌리기를 다시 되돌렸으면 None."""
    number = _undone_by(batch.pk, _undos(batch.pk))
    return None if number is None else Batch.objects.get(pk=number)


CHANGED = "지금 값이 달라 되돌릴 수 없습니다."
UNKNOWN = "여기서 볼 수 없는 변경이 있어 되돌릴 수 없습니다."


def name_taken(name: str) -> str:
    return f"같은 이름의 줄이 이미 있어 되돌릴 수 없습니다: {name}"


def revert(draft: Draft, batch: Batch) -> None:
    """`batch` 가 바꾼 줄을 이전 값으로. 지금 값이 하나라도 다르면 아무것도 안 바꾼다."""
    standing = _standing(batch)
    if standing.unknown:
        raise UndoBlocked(UNKNOWN, [])
    if standing.differs:
        if (undo := standing.undone_by) is not None:
            raise UndoBlocked(f"이미 되돌렸습니다. 다시 살리려면 되돌릴 묶음 번호: {undo}", [undo])
        numbers = list(standing.first)
        if not numbers:
            raise UndoBlocked(CHANGED, [])
        listed = ", ".join(str(number) for number in numbers)
        raise UndoBlocked(
            f"뒤에 같은 줄을 고친 묶음이 있습니다. 먼저 되돌릴 묶음 번호: {listed}", numbers
        )
    changes = list(Change.objects.filter(batch=batch).order_by("-pk"))
    # 이 묶음이 바꾼 줄끼리는 이전 값으로 돌아가면 겹치지 않는다. 남의 줄만 본다.
    held = {
        key: target.held_outside([c.target_id for c in changes if c.target == key])
        for key, target in TARGETS.items()
    }
    for change in changes:
        target = TARGETS[change.target]
        if change.before is None:
            draft.delete(target, target.rows([change.target_id])[change.target_id])
            continue
        if change.after is None:
            value = change.before.get(target.once)
            if value in held[change.target]:
                draft.kept.append(str(value))
            else:
                draft.restore(target, change.target_id, change.before)
        elif name := _clashing_name(change, held[change.target]):
            raise UndoBlocked(name_taken(name), [])
        else:
            row = target.rows([change.target_id])[change.target_id]
            draft.change(target, row, **target.loaded(change.before))
