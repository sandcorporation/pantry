// 식단 폼의 셈. 서버(`stock/portion.py`·`web/meal_lines.py`)와 같은 답을 낸다 — 입력과 답의 표는
// `stock/tests/portion_cases.json` 과 `web/tests/meal_says_cases.json` 이다.
// 재고 한 줄은 [이름, 양, 개수(글, 없으면 null), 단위] 다.
(function (root) {
  "use strict";
  var AMOUNT = /^(?:(?:([0-9]+)\s+)?([0-9]+)\s*\/\s*([0-9]+)|([0-9]+(?:\.[0-9]+)?))\s*(.*)$/u;
  var UNIT = /^[\p{L}㎍㎎㎏㎕㎖㎗㎘]*$/u;
  var MAX_AMOUNT = 30, MAX_UNIT = 10, MAX_COUNT = 9999, MAX_KCAL = 50000;
  var DEFAULT_UNIT = "개", WATER = "물", SPOONS = ["큰술", "작은술", "컵", "꼬집"];

  // 분수는 {n, d}. 소수 셈의 오차 없이 서버와 같은 자리에서 올린다.
  function decimal(text) {
    var found = /^([0-9]+)(?:\.([0-9]+))?$/.exec(String(text));
    if (!found) return null;
    var tail = found[2] || "";
    return { n: BigInt(found[1] + tail), d: 10n ** BigInt(tail.length) };
  }

  function quantity(amount) {
    var found = AMOUNT.exec(amount.trim());
    if (!found) return null;
    var unit = found[5];
    if (!UNIT.test(unit) || unit.includes("반")) return null;
    var value;
    if (found[4]) value = decimal(found[4]);
    else {
      var top = BigInt(found[2]), bottom = BigInt(found[3]);
      if (bottom === 0n || (found[1] && top >= bottom)) return null;
      value = { n: BigInt(found[1] || 0) * bottom + top, d: bottom };
    }
    return { n: value.n, d: value.d, unit: unit };
  }

  // 100분의 몇. 딱 절반은 올리고, 0 보다 큰 값은 0 이 되지 않는다.
  function hundredths(n, d) {
    var h = (200n * n + d) / (2n * d);
    return n > 0n && h < 1n ? 1n : h;
  }

  function said(h) {
    var rest = h % 100n;
    var whole = String(h / 100n);
    return rest ? whole + "." + String(rest).padStart(2, "0").replace(/0$/, "") : whole;
  }

  function scaledAmount(amount, written, servings) {
    var read = quantity(amount);
    if (!read) return null;
    if (written === servings) return amount;
    var head = amount.trim();
    if (read.unit) head = head.slice(0, -read.unit.length);
    var number = said(hundredths(read.n * BigInt(servings), read.d * BigInt(written)));
    var out = number + head.slice(head.trimEnd().length) + read.unit;
    return Array.from(out).length <= MAX_AMOUNT ? out : null;
  }

  function scaledKcal(kcal, written, servings) {
    return Math.min(Math.floor((2 * kcal * servings + written) / (2 * written)), MAX_KCAL);
  }

  function scaledCount(count, written, servings) {
    var value = decimal(count);
    var h = hundredths(value.n * BigInt(servings), value.d * BigInt(written));
    var most = BigInt(MAX_COUNT) * 100n;
    return said(h > most ? most : h);
  }

  // `written` 인분에 적은 칸의 글을 `servings` 인분으로. 셀 수 없는 글은 그대로다.
  function at(cell, written, value, servings) {
    if (written === servings) return value;
    if (cell === "amount") {
      var moved_ = scaledAmount(value, written, servings);
      return moved_ === null ? value : moved_;
    }
    if (cell === "kcal") {
      return /^[0-9]{1,9}$/.test(value) ? String(scaledKcal(Number(value), written, servings)) : value;
    }
    return /^[0-9]{1,9}(\.[0-9]{1,9})?$/.test(value) ? scaledCount(value, written, servings) : value;
  }

  // `shown` 인분의 칸에 적힌 값을 `servings` 인분으로. 바탕에서 나오지 않는 값은 사람이 친 값이다.
  function moved(cell, current, basis, shown, servings) {
    var written = basis ? basis[0] : shown;
    var value = basis ? String(basis[1]) : current;
    if (current !== at(cell, written, value, shown)) { written = servings; value = current; }
    return [at(cell, written, value, servings), [written, value]];
  }

  function firstUse(stock, name, amount) {
    var read = quantity(amount);
    if (!read) return null;
    var unit = read.unit || DEFAULT_UNIT;
    if (read.n <= 0n || read.n > BigInt(MAX_COUNT) * read.d || Array.from(unit).length > MAX_UNIT) return null;
    var rows = live(stock, name);
    if (rows.length) {
      if (!rows.some(function (row) { return row[1] === "count" && row[3] === unit; })) return null;
    } else if (name === WATER || SPOONS.includes(unit)) return null;
    return { count: said(hundredths(read.n, read.d)), unit: unit };
  }

  // 재료의 양이 `before` 에서 `after` 가 될 때의 개수. 따라가지 않으면 null.
  function followed(count, unit, before, after) {
    var old = quantity(before), next = quantity(after), held = decimal(count);
    if (!old || !next || !held) return null;
    if ((old.unit || DEFAULT_UNIT) !== unit || (next.unit || DEFAULT_UNIT) !== unit) return null;
    if (hundredths(old.n, old.d) * held.d !== held.n * 100n) return null;
    if (next.n <= 0n || next.n > BigInt(MAX_COUNT) * next.d) return null;
    return said(hundredths(next.n, next.d));
  }

  // 「없음」과 0개인 줄은 재고가 없는 것으로 본다.
  function live(stock, name) {
    return stock.filter(function (row) {
      return row[0] === name && row[1] !== "none" && (row[2] === null || decimal(row[2]).n > 0n);
    });
  }

  function heldText(rows, labels) {
    var counts = new Map(), states = new Set();
    rows.forEach(function (row) {
      if (row[2] === null) { states.add(row[1]); return; }
      var value = decimal(row[2]);
      counts.set(row[3], (counts.get(row[3]) || 0n) + hundredths(value.n, value.d));
    });
    var words = [];
    counts.forEach(function (sum, unit) { words.push(said(sum) + unit); });
    states.forEach(function (amount) { words.push(labels[amount]); });
    return words.join(" · ") || labels.none;
  }

  function uncountable(rows) {
    return rows.some(function (row) { return row[1] === "plenty" || row[1] === "unknown"; });
  }

  function mismatched(rows, unit) {
    if (!rows.length || uncountable(rows)) return false;
    return !rows.some(function (row) { return row[1] === "count" && row[3] === unit; });
  }

  function parts(line, stock, labels) {
    var own = line.name.trim();
    var name = line.useName.trim() || own;
    var rows = live(stock, name);
    var now = rows.length ? "지금 " + heldText(rows, labels) : "재고에 없음";
    var amount = line.amount.trim();
    var other = name !== own ? name + " " : "";
    if (line.type === "none") {
      var mine = live(stock, own);
      if (own === WATER) return [[amount], ""];
      if (!mine.length) return [[amount, "재고에 없음 · 장보기에 안 넣음"], ""];
      return [[amount, "재고 " + heldText(mine, labels) + " · 그대로 둠"], ""];
    }
    if (line.type === "state") {
      var left = ["plenty", "little", "none"].includes(line.left) ? labels[line.left] : "";
      var bought = line.buy ? "사야 함" : rows.length ? "" : "장보기에 안 넣음";
      return [[amount, other + "쓰고 나면 " + left, now, bought], ""];
    }
    var count = line.count.trim(), unit = line.unit.trim() || DEFAULT_UNIT;
    if (!count) return [[amount, now], ""];
    var used = count + unit;
    var head = [used !== amount ? amount : "", other + used + " 씀"];
    if (mismatched(rows, unit)) return [head.concat(heldText(rows, labels) + " 있음 · " + used + " 필요"), "확인"];
    return [head.concat(now, uncountable(rows) ? "개수를 셀 수 없음" : ""), ""];
  }

  // 접힌 줄의 말과 표시.
  function say(line, stock, labels) {
    var found = parts(line, stock, labels);
    return { says: found[0].filter(Boolean).join(" · "), badge: found[1] };
  }

  // 직접 적은 인분이 아닌데 읽히지 않아 그대로 둔 양.
  function unread(amount, basis, servings) {
    if (!amount.trim() || !basis || basis[0] === servings) return false;
    return scaledAmount(String(basis[1]), basis[0], servings) === null;
  }

  function total(pairs, name, unit) {
    var sum = { n: 0n, d: 1n };
    for (var pair of pairs) {
      if (pair[0].trim() !== name) continue;
      var read = quantity(pair[1]);
      if (!read || read.unit !== unit) return null;
      sum = { n: sum.n * read.d + read.n * sum.d, d: sum.d * read.d };
    }
    return sum;
  }

  // 순서의 양(나눠 적었으면 합)이 재료와 다르면 「재료는 2모」. 쌍은 [이름, 양].
  function differs(name, ingredients, used) {
    name = name.trim();
    var have = ingredients.filter(function (pair) { return name && pair[0].trim() === name; });
    var first = have.length ? quantity(have[0][1]) : null;
    if (!first) return "";
    var whole = total(have, name, first.unit), sum = total(used, name, first.unit);
    if (!whole || !sum) return "";
    var gap = whole.n * sum.d - sum.n * whole.d;
    if ((gap < 0n ? -gap : gap) * 50n <= whole.d * sum.d) return "";
    // 서버의 `quantize` 처럼 딱 절반은 짝수로 간다.
    var scaled = whole.n * 100n, h = scaled / whole.d, twice = (scaled % whole.d) * 2n;
    if (twice > whole.d || (twice === whole.d && h % 2n === 1n)) h += 1n;
    return "재료는 " + said(h) + first.unit;
  }

  // 「개수로 줄이기」를 새로 고른 줄의 처음 개수와 단위.
  function countOf(amount) {
    var read = quantity(amount);
    return read
      ? { count: said(hundredths(read.n, read.d)), unit: read.unit || DEFAULT_UNIT }
      : { count: "1", unit: DEFAULT_UNIT };
  }

  // 「남은 정도로 적기」를 새로 고른 줄의 처음 상태: 지금보다 한 단계 아래.
  function leftOf(stock, name) {
    var held = live(stock, name).find(function (row) { return row[1] !== "count"; });
    return { plenty: "little", little: "none" }[held && held[1]] || "little";
  }

  var api = {
    quantity: quantity, scaledAmount: scaledAmount, scaledKcal: scaledKcal, scaledCount: scaledCount,
    at: at, moved: moved, firstUse: firstUse, followed: followed, say: say, unread: unread,
    differs: differs, countOf: countOf, leftOf: leftOf,
  };
  if (typeof module === "object" && module.exports) module.exports = api;
  else root.pantryPortion = api;
})(this);
