"""MCP 도구. 입력 모양은 명세의 `apply_changes`(변경 목록) — 지금은 재고 더하기만 받는다."""

from datetime import date
from decimal import Decimal
from typing import Literal

from django.utils.timezone import localdate
from pydantic import BaseModel, ConfigDict, Field
from sandcorp_kit.core.clock import now
from sandcorp_kit.mcp.registry import ToolContext, tool

from stock import services
from stock.models import StockItem

UNSET_PLACE = "안 정함"


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetPantryArgs(Strict):
    pass


class Amount(Strict):
    kind: Literal["count", "plenty", "little", "none", "unknown"] = Field(
        description="count=개수로 셈, plenty=넉넉함, little=조금, none=없음, unknown=양 안 적음"
    )
    count: Decimal | None = Field(default=None, description="kind 가 count 일 때의 개수")
    unit: str = Field(default="", description="개수의 단위(개·모·봉 …). 비면 「개」")


class Expires(Strict):
    date: date
    estimated: bool = Field(description="포장에 적힌 날짜면 false, 어림한 날짜면 true")


class StockAdd(Strict):
    op: Literal["add"]
    target: Literal["stock"]
    name: str
    place: Literal["냉장", "냉동", "실온", "안 정함"] = "안 정함"
    amount: Amount = Amount(kind="unknown")
    expires: Expires | None = None


class ApplyChangesArgs(Strict):
    changes: list[StockAdd] = Field(min_length=1, max_length=100)


def _row(item: StockItem) -> dict[str, object]:
    return {
        "id": str(item.pk),
        "name": item.name,
        "place": item.place or UNSET_PLACE,
        "amount": {
            "kind": item.amount,
            "count": None if item.count is None else float(item.count),
            "unit": item.unit,
        },
        "expires": None
        if item.expires_on is None
        else {"date": item.expires_on.isoformat(), "estimated": item.expires_estimated},
    }


@tool(name="get_pantry", scope="pantry.read", args=GetPantryArgs, read_only=True)
def get_pantry(context: ToolContext, args: GetPantryArgs) -> dict[str, object]:
    """집의 재고를 읽는다. `today` 는 한국 날짜다."""
    return {
        "today": localdate(now()).isoformat(),
        "home": None
        if context.tenant is None
        else {"name": context.tenant.name, "people": context.tenant.settings.get("people")},
        "stock": [_row(item) for item in services.list_stock(context.principal)],
    }


@tool(name="apply_changes", scope="pantry.write", args=ApplyChangesArgs)
def apply_changes(context: ToolContext, args: ApplyChangesArgs) -> dict[str, object]:
    """재고에 식재료를 더한다. 변경 목록을 한 번에 저장하고, 하나라도 틀리면 전부 안 한다."""
    added = services.apply_changes(
        context.principal,
        [
            services.AddStock(
                name=change.name,
                place="" if change.place == UNSET_PLACE else change.place,
                amount=change.amount.kind,
                count=change.amount.count,
                unit=change.amount.unit,
                expires_on=None if change.expires is None else change.expires.date,
                expires_estimated=change.expires is not None and change.expires.estimated,
            )
            for change in args.changes
        ],
    )
    return {"added": [_row(item) for item in added]}
