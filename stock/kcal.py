"""칼로리: 재료 줄의 한도, 1인분 값의 계산(화면·MCP·기록이 모두 이것을 쓴다), 양을 바꾼 줄의
비례 계산."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from fractions import Fraction
from math import floor

# 재료 한 줄의 `kcal` — 100g 이 아니라 적은 양 전체의 열량.
MIN_KCAL, MAX_KCAL = 0, 50000
KCAL_RANGE = f"{MIN_KCAL} 이상 {MAX_KCAL} 이하 정수로 적어 주세요."

# 정수·소수(`number`)이거나 분수·대분수(`whole top/bottom`), 그 뒤는 단위.
_AMOUNT = re.compile(
    r"(?:(?:(?P<whole>[0-9]+)\s+)?(?P<top>[0-9]+)\s*/\s*(?P<bottom>[0-9]+)"
    r"|(?P<number>[0-9]+(?:\.[0-9]+)?))\s*(?P<unit>.*)"
)
# 글자가 아닌 단위 기호.
_UNIT_SIGNS = frozenset("㎍㎎㎏㎕㎖㎗㎘")


def _half_up(value: Fraction) -> int:
    """딱 0.5 는 올린다(`round` 는 짝수로 간다)."""
    return floor(value + Fraction(1, 2))


@dataclass(frozen=True, slots=True)
class PerServing:
    # 재료가 없거나 모두 빈 값이면 None. 0 은 값이다.
    kcal: int | None = None
    # 빈 값인 재료가 섞여 아는 것만 더했다. 값이 없으면 False 다.
    incomplete: bool = False

    @property
    def said(self) -> str:
        """「약 480kcal 이상」. 값이 없으면 빈 글."""
        if self.kcal is None:
            return ""
        return f"약 {self.kcal}kcal{' 이상' if self.incomplete else ''}"


def per_serving(ingredients: Sequence[Mapping[str, object]], servings: int) -> PerServing:
    """재료 `kcal` 의 합 ÷ 인분. 딱 0.5 는 올린다."""
    known = [kcal for line in ingredients if isinstance(kcal := line.get("kcal"), int)]
    # 비교 화면은 아직 검사하지 않은 인분을 넘긴다.
    if not known or servings < 1:
        return PerServing()
    return PerServing(_half_up(Fraction(sum(known), servings)), len(known) < len(ingredients))


def _quantity(amount: str) -> tuple[Fraction, str] | None:
    """「숫자 하나 + 단위」로 읽히는 양. 애매하면 짐작하지 않고 None."""
    found = _AMOUNT.fullmatch(amount.strip())
    if found is None:
        return None
    unit = found["unit"]
    # 빈칸·숫자·물결표가 남으면 수가 둘이거나 범위일 수 있다. 「1모 반」의 「반」도 수다.
    if not all(char.isalpha() or char in _UNIT_SIGNS for char in unit) or unit.endswith("반"):
        return None
    if found["number"]:
        return Fraction(found["number"]), unit
    whole, top, bottom = int(found["whole"] or 0), int(found["top"]), int(found["bottom"])
    if bottom == 0 or (found["whole"] and top >= bottom):
        return None
    return whole + Fraction(top, bottom), unit


def scaled(kcal: int, before: str, after: str) -> int | None:
    """양을 `before` 에서 `after` 로 바꾼 재료의 열량. 두 양이 「숫자 하나 + 같은 단위」로 읽히지
    않거나 옛 양이 0 이거나 결과가 상한을 넘으면 None."""
    old, new = _quantity(before), _quantity(after)
    if old is None or new is None or old[1] != new[1] or old[0] == 0:
        return None
    total = _half_up(kcal * new[0] / old[0])
    return total if total <= MAX_KCAL else None
