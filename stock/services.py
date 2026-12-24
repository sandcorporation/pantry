"""재고의 읽기와 쓰기. 웹과 MCP 가 같은 함수를 지난다."""

from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import date
from decimal import Decimal

from django.db import transaction
from sandcorp_kit.core.clock import now
from sandcorp_kit.core.errors import InvalidArgs
from sandcorp_kit.core.principal import Principal
from sandcorp_kit.perm.check import require

from stock.models import StockItem

MAX_NAME = 50
MAX_UNIT = 10
MAX_COUNT = Decimal(9999)


@dataclass(frozen=True, slots=True)
class AddStock:
    name: str
    place: str = StockItem.Place.UNSET
    amount: str = StockItem.Amount.UNKNOWN
    count: Decimal | None = None
    unit: str = ""
    expires_on: date | None = None
    expires_estimated: bool = False


def _checked(change: AddStock) -> tuple[AddStock, dict[str, str]]:
    """다듬은 값과 칸별 까닭."""
    wrong: dict[str, str] = {}
    name, unit = change.name.strip(), change.unit.strip()
    if not name:
        wrong["name"] = "이름을 적어 주세요."
    elif len(name) > MAX_NAME:
        wrong["name"] = f"이름은 {MAX_NAME}자까지입니다."
    if change.place not in StockItem.Place.values:
        wrong["place"] = "보관할 곳이 틀렸습니다."
    if change.expires_on is None and change.expires_estimated:
        wrong["expires"] = "날짜를 골라 주세요."
    if change.amount not in StockItem.Amount.values:
        wrong["amount"] = "양이 틀렸습니다."
    count = change.count
    if change.amount != StockItem.Amount.COUNT:
        count, unit = None, ""
    elif count is None or not count.is_finite():
        wrong["count"] = "개수를 적어 주세요."
    elif count > MAX_COUNT:
        wrong["count"] = f"{MAX_COUNT} 이하로 적어 주세요."
    elif count < Decimal("0.01"):
        wrong["count"] = "1 이상 적어 주세요."
    else:
        count, unit = count.quantize(Decimal("0.01")), unit or "개"
        if len(unit) > MAX_UNIT:
            wrong["unit"] = f"단위는 {MAX_UNIT}자까지입니다."
    return replace(change, name=name, count=count, unit=unit), wrong


def apply_changes(principal: Principal, changes: Sequence[AddStock]) -> list[StockItem]:
    """변경 목록을 한 번에 저장한다. 하나라도 틀리면 전부 저장하지 않는다."""
    require(principal, "pantry.write")
    cleaned: list[AddStock] = []
    fields: dict[str, list[str]] = {}
    reasons: list[str] = []
    for index, change in enumerate(changes):
        checked, wrong = _checked(change)
        cleaned.append(checked)
        for field, reason in wrong.items():
            fields[f"changes.{index}.{field}"] = [reason]
            reasons.append(f"{index + 1}번째({checked.name[:MAX_NAME]}): {reason}")
    if fields:
        raise InvalidArgs("아무것도 저장하지 않았습니다. " + " / ".join(reasons), fields=fields)
    added_at = now()
    with transaction.atomic():
        return [
            StockItem.objects.create(
                name=change.name,
                place=change.place,
                amount=change.amount,
                count=change.count,
                unit=change.unit,
                expires_on=change.expires_on,
                expires_estimated=change.expires_estimated,
                added_at=added_at,
            )
            for change in cleaned
        ]


def list_stock(principal: Principal) -> list[StockItem]:
    """떨어진 것은 뒤로, 그 앞은 기한 이른 순(기한 없는 줄은 뒤), 이름순."""
    require(principal, "pantry.read")
    return sorted(
        StockItem.objects.all(),
        key=lambda item: (
            item.amount == StockItem.Amount.NONE,
            item.expires_on is None,
            item.expires_on or date.max,
            item.name,
            item.pk,
        ),
    )
