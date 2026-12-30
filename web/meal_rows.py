"""장보기의 식단 줄을 화면의 값으로 바꾼다. 셈은 `stock.shortage`."""

from collections.abc import Iterable
from decimal import Decimal

from stock import services, shortage
from stock.portion import number_text


def meal_rows(lines: Iterable[shortage.Line]) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    for line in lines:
        seen = "" if line.count is None else number_text(line.count)
        rows.append(
            {
                "id": line.id,
                "anchor": f"bt-{line.id}",
                "name": line.name,
                "need_unit": line.need_unit,
                "checked": line.checked,
                "seen": seen,
                "quantity": f"{seen}{line.unit}" if seen else "",
                "meals": line.meals,
                # 담은 줄은 보관할 곳, 안 산 줄은 「2팩 있음 · 1개 필요」.
                "detail": line.place if line.checked else line.note,
            }
        )
    return rows


def refusal_text(problem: services.Problem) -> str:
    """담지 못한 까닭과 지금 살 양."""
    text = f"{problem.name}: {problem.reason}"
    for row in problem.rows:
        if row["count"] is not None:
            text += f" 지금 {number_text(Decimal(str(row['count'])))}{row['unit']}"
    return text
