"""MCP 도구. 입력 모양은 명세의 `apply_changes`(변경 목록) — 지금 입력 대상은 재고뿐이다."""

from datetime import date
from decimal import Decimal
from typing import Annotated, Literal

from django.utils.timezone import localdate
from pydantic import BaseModel, ConfigDict, Field
from sandcorp_kit.core.clock import now
from sandcorp_kit.mcp.registry import ToolContext, tool

from stock import records, services
from stock.batches import HOME, Saved


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class GetPantryArgs(Strict):
    pass


Place = Literal["냉장", "냉동", "실온", "안 정함"]
ID = "get_pantry 가 준 줄의 id"
VERSION = "get_pantry 가 준 줄의 version. 그 뒤에 누가 고쳤으면 저장하지 않고 지금 값을 알려 준다"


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
    place: Place = "안 정함"
    amount: Amount = Amount(kind="unknown")
    expires: Expires | None = None
    bought_on: date | None = Field(default=None, description="산 날. 비면 오늘")


class StockUse(Strict):
    """쓴 것. count(개수로 적힌 줄)나 left(넉넉함·조금인 줄) 중 하나."""

    op: Literal["use"]
    target: Literal["stock"]
    name: str = Field(default="", description="id 를 비우면 이 이름의 줄을 기한 이른 것부터 쓴다")
    id: str | None = Field(default=None, description=ID)
    version: int | None = Field(default=None, description=VERSION)
    count: Decimal | None = Field(default=None, description="쓴 개수")
    unit: str = Field(default="", description="쓴 개수의 단위")
    left: Literal["plenty", "little", "none"] | None = Field(
        default=None, description="쓰고 난 상태: plenty=넉넉함, little=조금, none=없음"
    )


class StockUpdate(Strict):
    """보낸 칸만 고친다."""

    op: Literal["update"]
    target: Literal["stock"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)
    name: str | None = None
    place: Place | None = None
    amount: Amount | None = Field(default=None, description="남은 양")
    expires: Expires | None = Field(default=None, description="null 을 보내면 기한을 지운다")
    bought_on: date | None = None


class StockRemove(Strict):
    """줄을 목록에서 지운다."""

    op: Literal["remove"]
    target: Literal["stock"]
    id: str = Field(description=ID)
    version: int = Field(description=VERSION)


Change = Annotated[StockAdd | StockUse | StockUpdate | StockRemove, Field(discriminator="op")]


class ApplyChangesArgs(Strict):
    changes: list[Change] = Field(min_length=1, max_length=100)
    request_key: str = Field(
        default="",
        max_length=services.MAX_REQUEST_KEY,
        description="요청마다 새로 짓는 임의 문자열. 답을 못 받아 다시 보낼 때만 같은 값을 쓴다",
    )


class UndoChangeArgs(Strict):
    batch: int = Field(description="되돌릴 묶음 번호")


def _place(place: str) -> str:
    return "" if place == services.UNSET_PLACE else place


def _change(change: StockAdd | StockUse | StockUpdate | StockRemove) -> services.StockChange:
    match change:
        case StockAdd():
            return services.AddStock(
                name=change.name,
                place=_place(change.place),
                amount=change.amount.kind,
                count=change.amount.count,
                unit=change.amount.unit,
                expires_on=None if change.expires is None else change.expires.date,
                expires_estimated=change.expires is not None and change.expires.estimated,
                bought_on=change.bought_on,
            )
        case StockUse():
            return services.UseStock(
                name=change.name,
                item_id=change.id,
                version=change.version,
                count=change.count,
                unit=change.unit,
                left=change.left,
            )
        case StockUpdate():
            amount, expires = change.amount, change.expires
            return services.UpdateStock(
                item_id=change.id,
                version=change.version,
                name=change.name,
                place=None if change.place is None else _place(change.place),
                amount=None if amount is None else amount.kind,
                count=None if amount is None else amount.count,
                unit="" if amount is None else amount.unit,
                expires_on=None if expires is None else expires.date,
                expires_estimated=expires is not None and expires.estimated,
                clear_expires=expires is None and "expires" in change.model_fields_set,
                bought_on=change.bought_on,
            )
        case StockRemove():
            return services.RemoveStock(item_id=change.id, version=change.version)


def _saved(saved: Saved) -> dict[str, object]:
    return {
        "batch": saved.batch,
        "kept": list(saved.kept),
        "changes": [
            {
                "target": change.target,
                "before": None
                if change.before is None
                else services.data_of(change.target, change.id, change.before),
                "after": None
                if change.after is None
                else services.data_of(change.target, change.id, change.after),
            }
            for change in saved.changes
        ],
    }


@tool(name="get_pantry", scope="pantry.read", args=GetPantryArgs, read_only=True)
def get_pantry(context: ToolContext, args: GetPantryArgs) -> dict[str, object]:
    """집의 재고를 읽는다. `today` 는 한국 날짜다."""
    home = None
    if context.tenant is not None:
        info = records.row_of(HOME, records.home_info(context.principal))
        home = {"name": info["name"], "people": info["people"]}
    return {
        "today": localdate(now()).isoformat(),
        "home": home,
        "stock": [services.stock_row(item) for item in services.list_stock(context.principal)],
    }


@tool(name="apply_changes", scope="pantry.write", args=ApplyChangesArgs)
def apply_changes(context: ToolContext, args: ApplyChangesArgs) -> dict[str, object]:
    """재고 더하기·쓰기·고치기·빼기 목록을 한 묶음으로 저장한다. 하나라도 틀리면 전부 안 한다.

    답의 `batch` 는 되돌릴 때 쓰는 묶음 번호, `changes` 는 바뀐 줄의 전·후다."""
    saved = services.apply_changes(
        context.principal,
        [_change(change) for change in args.changes],
        request_key=args.request_key,
    )
    return _saved(saved)


@tool(name="undo_change", scope="pantry.write", args=UndoChangeArgs)
def undo_change(context: ToolContext, args: UndoChangeArgs) -> dict[str, object]:
    """묶음 하나를 되돌린다. 뒤에 같은 줄을 고친 묶음이 있으면 먼저 되돌릴 번호를 알려 준다."""
    return _saved(services.undo(context.principal, args.batch))
