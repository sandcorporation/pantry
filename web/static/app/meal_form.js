// 식단 넣기·고치기: 인분을 바꾸는 즉시 양이 바뀌고, 접힌 줄의 말이 적는 대로 따라온다. 없어도 같은
// 값이 저장된다(`web/meal_lines.py`). 재고 이름은 사람이 적은 글이라 `textContent` 로만 넣는다.
(function () {
  "use strict";
  var body = document.querySelector("[data-meal]");
  if (!body) return;
  var math = window.pantryPortion;
  var form = body.closest("form");
  var data = JSON.parse(document.getElementById("meal-stock").textContent);
  var lines = body.querySelector("[data-lines]");
  var servings = form.querySelector('[name="servings"]');
  var shownField = form.querySelector('[name="shown"]');
  var TYPED = { ingredient_amount: "amount", ingredient_kcal: "kcal", use_count: "count" };
  var CELLS = { amount: "ingredient_amount", kcal: "ingredient_kcal", count: "use_count" };

  // 셈에 쓸 수 있는 인분. 비웠거나 틀린 수를 치는 중이면 null — 그동안 재료는 그대로다.
  function valid(text) {
    var sent = text.trim();
    var value = /^[0-9]{1,8}$/.test(sent) ? Number(sent) : 0;
    return value >= 1 && value <= 99 ? value : null;
  }
  var shown = valid(shownField.value);

  function field(line, name) { return line.querySelector('[name="' + name + '"]'); }
  function state(line) {
    var held = JSON.parse(field(line, "ingredient_state").value);
    held.basis = held.basis || {};
    return held;
  }
  function keep(line, held) { field(line, "ingredient_state").value = JSON.stringify(held); }
  function all() { return Array.from(lines.querySelectorAll("[data-line]")); }
  // 개수가 따라갈 때 견줄 양. 적는 도중의 읽히지 않는 글은 건너뛴다.
  function remember(line) {
    line.dataset.anchor = field(line, "ingredient_amount").value;
    line.dataset.name = field(line, "ingredient_name").value;
  }
  all().forEach(remember);

  function stepRows() {
    return Array.from(form.querySelectorAll("[data-in-row]")).map(function (row) {
      return {
        row: row,
        name: row.querySelector('[name$="-in_name"]'),
        amount: row.querySelector('[name$="-in_amount"]'),
        basis: row.querySelector('[name$="-in_basis"]'),
      };
    });
  }
  function stepBasis(held) { return held.basis.value ? JSON.parse(held.basis.value) : null; }

  function show(node, text) {
    if (node.textContent !== text) node.textContent = text;
    node.hidden = !text;
  }

  function render() {
    var ingredients = [];
    all().forEach(function (line) {
      var name = field(line, "ingredient_name").value;
      var amount = field(line, "ingredient_amount").value;
      ingredients.push([name, amount]);
      var found = math.say({
        name: name,
        amount: amount,
        type: field(line, "use_type").value,
        useName: field(line, "use_name").value,
        count: field(line, "use_count").value,
        unit: field(line, "use_unit").value,
        left: field(line, "use_left").value,
        buy: field(line, "use_buy").checked,
      }, data.rows, data.labels);
      line.querySelector("[data-title]").textContent = name.trim() || "새 재료";
      line.querySelector("[data-says]").textContent = found.says;
      show(line.querySelector("[data-badge]"), found.badge);
      line.querySelector("[data-look]").hidden = !math.unread(amount, state(line).basis.amount, shown);
    });
    var rows = stepRows();
    var used = rows.map(function (held) { return [held.name.value, held.amount.value]; });
    rows.forEach(function (held) {
      held.row.querySelector("[data-look]").hidden = !math.unread(held.amount.value, stepBasis(held), shown);
      show(held.row.querySelector("[data-differs]"), math.differs(held.name.value, ingredients, used));
    });
  }

  function rescale(next) {
    all().forEach(function (line) {
      var held = state(line);
      Object.keys(CELLS).forEach(function (cell) {
        var input = field(line, CELLS[cell]);
        var found = math.moved(cell, input.value, held.basis[cell], shown, next);
        input.value = found[0];
        held.basis[cell] = found[1];
      });
      keep(line, held);
      remember(line);
    });
    stepRows().forEach(function (held) {
      var found = math.moved("amount", held.amount.value, stepBasis(held), shown, next);
      held.amount.value = found[0];
      held.basis.value = JSON.stringify(found[1]);
    });
    shown = next;
    shownField.value = String(next);
    render();
  }

  function setCount(line, held, count) {
    field(line, "use_count").value = count;
    held.basis.count = [shown, count];
  }

  function toCount(line, held, found) {
    field(line, "use_type").value = "count";
    setCount(line, held, found.count);
    field(line, "use_unit").value = found.unit;
  }

  // 새로 더한 재료의 쓸 재고는 사람이 고르기 전까지 이름과 양을 따라 처음 값이 된다.
  function first(line, held) {
    var name = field(line, "ingredient_name").value.trim();
    var found = math.firstUse(data.rows, name, field(line, "ingredient_amount").value);
    if (found) {
      field(line, "use_name").value = name;
      toCount(line, held, found);
    } else {
      field(line, "use_type").value = "none";
      field(line, "use_name").value = "";
      field(line, "use_unit").value = "";
      setCount(line, held, "");
    }
  }

  function chosen(line, held, type) {
    var name = field(line, "ingredient_name").value.trim();
    var useName = field(line, "use_name");
    if (type === "none") return;
    useName.value = useName.value.trim() || name;
    if (type === "count") {
      toCount(line, held, math.countOf(field(line, "ingredient_amount").value));
      held.own = false;
    } else {
      field(line, "use_left").value = math.leftOf(data.rows, useName.value.trim());
      field(line, "use_buy").checked = false;
    }
  }

  // 양을 고치면 개수가 따라간다. 개수를 따로 고쳤거나 단위가 다르면 그대로다.
  function follow(line, held, amount) {
    if (held.own || field(line, "use_type").value !== "count") return;
    var unit = field(line, "use_unit").value.trim() || "개";
    var next = math.followed(field(line, "use_count").value, unit, line.dataset.anchor, amount);
    if (next === null) return;
    setCount(line, held, next);
    line.dataset.anchor = amount;
  }

  function relabel(line) {
    var title = field(line, "ingredient_name").value.trim() || "새 재료";
    line.querySelectorAll("[aria-label]").forEach(function (node) {
      if (node.dataset.label === undefined) {
        if (node.name === "ingredient_name") return;
        node.dataset.label = node.getAttribute("aria-label").slice(line.dataset.titled.length);
      }
      node.setAttribute("aria-label", title + node.dataset.label);
    });
  }
  function titled(line) {
    line.dataset.titled = field(line, "ingredient_name").value.trim() || "새 재료";
  }
  all().forEach(titled);

  function lineEdited(line, target) {
    var held = state(line);
    var name = target.name;
    if (TYPED[name]) held.basis[TYPED[name]] = [shown, target.value];
    if (name === "ingredient_name") {
      var useName = field(line, "use_name");
      if (useName.value && useName.value === line.dataset.name) useName.value = target.value;
      line.dataset.name = target.value;
      relabel(line);
    }
    if (name === "use_count") held.own = true;
    if (name.startsWith("use_")) held.fresh = false;
    if (name === "use_type") chosen(line, held, target.value);
    if (name === "ingredient_amount") follow(line, held, target.value);
    if (held.fresh && (name === "ingredient_name" || name === "ingredient_amount")) first(line, held);
    keep(line, held);
  }

  function edited(event) {
    var target = event.target;
    if (target === servings) {
      var next = valid(servings.value);
      if (next && next !== shown) rescale(next);
      return;
    }
    var line = target.closest("[data-line]");
    if (line) {
      // 고르는 칸과 체크는 `change` 에서만 본다 — 같은 고침이 두 번 오지 않게.
      var picked = target.tagName === "SELECT" || target.type === "checkbox";
      if (picked !== (event.type === "change")) return;
      lineEdited(line, target);
    } else {
      var row = target.closest("[data-in-row]");
      if (!row) return;
      if (target.name.endsWith("-in_amount")) {
        row.querySelector('[name$="-in_basis"]').value = JSON.stringify([shown, target.value]);
      }
    }
    render();
  }
  form.addEventListener("input", edited);
  form.addEventListener("change", edited);

  var made = 0;
  form.addEventListener("click", function (event) {
    var button = event.target.closest("[data-step], [data-add-line], [data-del-line], [data-del-in], [data-del-card]");
    if (!button) return;
    if (button.matches("[data-step]")) {
      // −/+ 는 `app.js` 가 값을 바꾼다. 입력 사건은 없다.
      var next = valid(servings.value);
      if (next && next !== shown) rescale(next);
      return;
    }
    if (button.matches("[data-add-line]")) {
      event.preventDefault();
      var key;
      do { key = "n" + (made += 1); } while (lines.querySelector('[data-line="' + key + '"]'));
      var holder = document.createElement("div");
      holder.innerHTML = body.querySelector("[data-line-template]").innerHTML.split("__key__").join(key);
      var added = lines.appendChild(holder.firstElementChild);
      field(added, "use_type").value = "none";
      remember(added);
      titled(added);
      render();
      field(added, "ingredient_name").focus();
      return;
    }
    if (button.matches("[data-del-line]")) {
      event.preventDefault();
      var line = button.closest("[data-line]");
      var other = line.nextElementSibling || line.previousElementSibling;
      line.remove();
      (other ? other.querySelector("summary") : body.querySelector("[data-add-line]")).focus();
    }
    render();
  });
})();
