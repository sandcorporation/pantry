"""식단 폼의 셈이 서버와 화면의 스크립트에서 같은지 본다.

입력과 답은 `stock/tests/portion_cases.json` 과 `meal_says_cases.json` 에 있고, 서버 쪽
`portion_cases.json` 은 `stock/tests/test_portion.py` 가 본다."""

import json
import subprocess
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from web import meal_lines

ROOT = Path(__file__).resolve().parents[2]
SCRIPT = ROOT / "web/static/app/portion.js"
TABLES = (ROOT / "stock/tests/portion_cases.json", ROOT / "web/tests/meal_says_cases.json")
CASES: dict[str, list[Any]] = json.loads(TABLES[1].read_text(encoding="utf-8"))

# 표의 줄마다 [갈래, 차례, 나온 답] 가운데 다른 것만 내보낸다.
RUNNER = """
const fs = require("fs");
const [script, ...tables] = process.argv.slice(1);
const portion = require(script);
const read = (path) => JSON.parse(fs.readFileSync(path, "utf8"));
const cases = Object.assign({}, ...tables.map(read));
const labels = {
  count: "개수", plenty: "넉넉함", little: "조금", none: "없음", unknown: "양 안 적음",
};
const run = {
  amount: ([a, w, s, out]) => [portion.scaledAmount(a, w, s), out],
  kcal: ([k, w, s, out]) => [portion.scaledKcal(k, w, s), out],
  count: ([c, w, s, out]) => [portion.scaledCount(c, w, s), out],
  at: ([cell, w, v, s, out]) => [portion.at(cell, w, v, s), out],
  first_use: (row) => {
    const found = portion.firstUse(row.stock, row.name, row.amount);
    return [found && [found.count, found.unit], row.use];
  },
  followed: ([count, unit, before, after, out]) =>
    [portion.followed(count, unit, before, after), out],
  say: ([line, stock, says, badge]) => {
    const sent = Object.assign(
      { useName: "", count: "", unit: "", left: "", buy: false }, line);
    return [portion.say(sent, stock, labels), { says, badge }];
  },
  differs: ([name, ingredients, used, out]) => [portion.differs(name, ingredients, used), out],
  moved: ([cell, current, basis, shown, servings, text, held]) =>
    [portion.moved(cell, current, basis, shown, servings), [text, held]],
};
const wrong = [];
let seen = 0;
for (const [kind, rows] of Object.entries(cases)) {
  rows.forEach((row, at) => {
    const [got, expected] = run[kind](row);
    seen += 1;
    if (JSON.stringify(got) !== JSON.stringify(expected)) wrong.push([kind, at, got]);
  });
}
console.log(JSON.stringify({ seen, wrong }));
"""


@dataclass(frozen=True)
class Held:
    name: str
    amount: str
    count: Decimal | None
    unit: str


def test_the_script_answers_as_the_tables_say() -> None:
    done = subprocess.run(
        ["node", "-e", RUNNER, str(SCRIPT), *map(str, TABLES)],
        capture_output=True,
        text=True,
        check=True,
    )

    said = json.loads(done.stdout)
    rows = sum(len(table) for path in TABLES for table in json.loads(path.read_text()).values())
    assert said == {"seen": rows, "wrong": []}


@pytest.mark.parametrize(("sent", "stock", "says", "badge"), CASES["say"])
def test_what_a_folded_line_says(
    sent: dict[str, Any], stock: list[list[Any]], says: str, badge: str
) -> None:
    line = meal_lines.Line(
        "1",
        sent["name"],
        sent["amount"],
        use_type=sent["type"],
        use_name=sent.get("useName", ""),
        count=sent.get("count", ""),
        unit=sent.get("unit", ""),
        left=sent.get("left", ""),
        buy=sent.get("buy", False),
    )
    held = [
        Held(name, amount, None if count is None else Decimal(count), unit)
        for name, amount, count, unit in stock
    ]

    meal_lines.describe([line], meal_lines.shelf_of(held), 2)

    assert (line.says, line.badge) == (says, badge)


@pytest.mark.parametrize(("name", "ingredients", "used", "expected"), CASES["differs"])
def test_a_step_amount_that_differs_from_the_ingredient(
    name: str, ingredients: list[list[str]], used: list[list[str]], expected: str
) -> None:
    pairs = [(a, b) for a, b in ingredients], [(a, b) for a, b in used]

    assert meal_lines.differs(name, *pairs) == expected


@pytest.mark.parametrize(
    ("cell", "current", "basis", "shown", "servings", "text", "held"), CASES["moved"]
)
def test_a_typed_cell_becomes_the_amount_at_that_number(
    cell: str,
    current: str,
    basis: list[Any] | None,
    shown: int,
    servings: int,
    text: str,
    held: list[Any],
) -> None:
    said, (written, value) = meal_lines.moved(cell, current, basis, shown, servings)

    assert (said, [written, str(value)]) == (text, held)
