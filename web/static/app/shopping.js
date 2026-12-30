// 장보기 체크와 「장보기 끝」 단추. 없으면 줄마다 「저장」 단추로 된다.
(function () {
  "use strict";
  var BOXES = ".pt-checkform input[type=checkbox]";
  var button = document.getElementById("finish-btn");
  if (!button) return;
  // 직접 넣은 줄마다: 서버에 남은 값과, 지금 돌고 있는 저장.
  var saved = new Map();
  var saving = new Map();
  // 식단 줄은 체크하면 줄이 나타나거나 합쳐지거나 사라진다. 차례대로 보내고, 다 끝나면 서버가
  // 마지막으로 준 구역으로 갈아 끼운다.
  var queue = Promise.resolve();
  var pending = new Set();
  var latest = null;
  var finishing = false;

  function say(region, text) {
    var live = document.getElementById(region);
    live.textContent = "";
    setTimeout(function () { live.textContent = text; }, 150);
  }

  function summary() {
    var checked = Array.from(document.querySelectorAll(BOXES)).filter(function (box) {
      return box.checked;
    });
    var food = checked.some(function (box) { return box.dataset.food === "1"; });
    document.getElementById("finish-count").textContent = checked.length;
    document.getElementById("finish-note").textContent =
      !checked.length ? "" : food ? " · 식재료는 재고로" : " · 목록에서만 빠짐";
    button.disabled = finishing || !checked.length;
  }

  function show(text, back) {
    var template = document.getElementById("check-failed");
    var old = document.getElementById("notice");
    if (old) old.remove();
    var notice = template.content.firstElementChild.cloneNode(true);
    notice.querySelector(".sc-savebar-text").textContent = text;
    notice.querySelector("button").addEventListener("click", function () {
      notice.remove();
      var target = back();
      if (target) target.focus();
    });
    document.querySelector(".pt-dock").prepend(notice);
    say("alert", text);
  }

  function failureText(name, refused) {
    var template = document.getElementById("check-failed");
    return name + (refused
      ? " 체크를 되돌렸습니다. " + template.dataset.refused
      : " 체크를 저장하지 못해 되돌렸습니다.");
  }

  function post(url, body) {
    // 로그인 화면으로 돌려보내는 답은 저장 실패다.
    return fetch(url, {
      method: "POST",
      body: body,
      headers: { "X-Requested-With": "fetch" },
      redirect: "manual",
      keepalive: true
    });
  }

  function refusedError(response) {
    var error = new Error("save failed");
    error.refused = response.status === 403 && response.headers.has("X-Pantry-Refused");
    return error;
  }

  function send(box, checked) {
    var body = new FormData(box.form);
    body.set("checked", checked ? "1" : "0");
    return post(box.form.action, body).then(function (response) {
      if (!response.ok) throw refusedError(response);
    });
  }

  // 한 줄의 저장은 차례대로 보낸다 — 마지막에 누른 값이 남는다.
  function save(box) {
    if (saving.has(box)) return;
    var checked = box.checked;
    if (checked === saved.get(box)) return;
    var request = send(box, checked).then(function () {
      saved.set(box, checked);
      saving.delete(box);
      save(box);
      return saving.get(box);
    }, function (error) {
      saving.delete(box);
      box.checked = saved.get(box);
      summary();
      show(failureText(box.dataset.name, error.refused), function () { return box; });
      throw error;
    });
    saving.set(box, request);
    request.catch(function () {});
  }

  function rows() {
    return Array.from(document.querySelectorAll("#meal-lines .pt-buy"));
  }

  // 같은 (이름, 단위)의 줄. 담음 상태까지 같은 줄을 먼저 고른다.
  function rowOf(name, unit, checked) {
    var same = rows().filter(function (row) {
      return row.dataset.name === name && row.dataset.unit === unit;
    });
    return same.find(function (row) { return row.dataset.checked === checked; }) || same[0];
  }

  function focusedPlace() {
    var active = document.activeElement;
    var row = active && active.closest("#meal-lines .pt-buy");
    if (!row) return null;
    var box = row.querySelector("input[type=checkbox]");
    return {
      name: row.dataset.name,
      unit: row.dataset.unit,
      checked: box && box.checked ? "1" : "0",
      index: rows().indexOf(row),
      href: active.getAttribute("href")
    };
  }

  function refocus(place) {
    var row = rowOf(place.name, place.unit, place.checked);
    var target = row && place.href && row.querySelector('a[href="' + place.href + '"]');
    if (!row) {
      var all = rows();
      row = all[Math.min(place.index, all.length - 1)];
    }
    target = target || (row && row.querySelector("input[type=checkbox]")) ||
      document.getElementById("quick-name");
    if (target) target.focus();
  }

  function replace(html) {
    var holder = document.createElement("div");
    holder.innerHTML = html;
    var fresh = holder.querySelector("#meal-lines");
    var place = focusedPlace();
    document.getElementById("meal-lines").replaceWith(fresh);
    var total = Number(fresh.dataset.total);
    var sub = document.querySelector(".sc-page-head-sub");
    if (sub) {
      sub.textContent = total + "개";
      sub.hidden = !total;
    }
    summary();
    if (place) refocus(place);
  }

  function saveMeal(box) {
    var checked = box.checked;
    var url = box.form.action;
    var name = box.dataset.name;
    var unit = box.form.elements.need_unit.value;
    var body = new FormData(box.form);
    body.set("checked", checked ? "1" : "0");
    body.set("was", checked ? "0" : "1");
    function back() {
      var row = rowOf(name, unit, checked ? "1" : "0");
      return row && row.querySelector("input[type=checkbox]");
    }
    var request = queue.then(function () { return post(url, body); }).then(function (response) {
      if (!response.ok && response.status !== 409) throw refusedError(response);
      return response.text().then(function (html) {
        latest = html;
        if (response.ok) return;
        var holder = document.createElement("div");
        holder.innerHTML = html;
        show(holder.querySelector("#meal-lines").dataset.refused, back);
        var error = new Error("changed");
        error.shown = true;
        throw error;
      });
    }).catch(function (error) {
      if (!error.shown) {
        box.checked = !checked;
        summary();
        show(failureText(name, error.refused), back);
      }
      throw error;
    });
    function settled() {
      pending.delete(request);
      if (!pending.size && latest !== null) {
        replace(latest);
        latest = null;
      }
    }
    pending.add(request);
    queue = request.then(settled, settled);
  }

  document.addEventListener("change", function (event) {
    var box = event.target;
    if (!box.matches(BOXES)) return;
    var notice = document.getElementById("notice");
    if (notice) notice.remove();
    summary();
    say("live", box.dataset.name + (box.checked ? " 담음" : " 담지 않음"));
    if (box.hasAttribute("data-meal")) {
      saveMeal(box);
      return;
    }
    if (!saved.has(box)) saved.set(box, box.defaultChecked);
    save(box);
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Enter" && event.target.matches(BOXES)) {
      event.preventDefault();
      event.target.click();
    }
  });
  document.addEventListener("submit", function (event) {
    if (event.target.matches(".pt-checkform")) event.preventDefault();
  });

  // 체크가 다 저장된 뒤에 끝낸다. 하나라도 실패하면 끝내지 않는다.
  var form = button.form;
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    finishing = true;
    button.disabled = true;
    Promise.all(Array.from(saving.values()).concat(Array.from(pending))).then(
      function () { form.submit(); },
      function () {
        finishing = false;
        summary();
      }
    );
  });
  // 뒤로 가기로 돌아오면 화면의 값이 낡는다.
  window.addEventListener("pageshow", function (event) { if (event.persisted) location.reload(); });
  summary();
})();
