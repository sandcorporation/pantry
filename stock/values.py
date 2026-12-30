"""재고·장보기·식단이 함께 보는 값의 한도와 다듬기. 틀린 칸은 `wrong` 에 까닭을 적는다."""

from decimal import Decimal

from stock.models import StockItem

MAX_NAME = 50
MAX_UNIT = 10
MAX_COUNT = Decimal(9999)
MIN_COUNT = Decimal("0.01")
MAX_KEEP_DAYS = 3650


def count_value(count: Decimal | None, minimum: Decimal, wrong: dict[str, str]) -> Decimal | None:
    if count is None or not count.is_finite():
        wrong["count"] = "개수를 적어 주세요."
    elif count > MAX_COUNT:
        wrong["count"] = f"{MAX_COUNT} 이하로 적어 주세요."
    elif count < minimum:
        wrong["count"] = "1 이상 적어 주세요." if minimum else "0 이상 적어 주세요."
    else:
        return count.quantize(MIN_COUNT)
    return count


def unit_value(unit: str, wrong: dict[str, str]) -> str:
    """개수의 단위. 비면 「개」."""
    unit = unit.strip() or "개"
    if len(unit) > MAX_UNIT:
        wrong["unit"] = f"단위는 {MAX_UNIT}자까지입니다."
    return unit


def place_value(place: str, wrong: dict[str, str]) -> str:
    if place not in StockItem.Place.values:
        wrong["place"] = "보관할 곳이 틀렸습니다."
    return place


def keep_days_value(keep_days: int, wrong: dict[str, str]) -> int:
    if not 1 <= keep_days <= MAX_KEEP_DAYS:
        wrong["keep_days"] = f"1 이상 {MAX_KEEP_DAYS} 이하로 적어 주세요."
    return keep_days
