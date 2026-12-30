// 완료 확인: 적는 동안 「지금 → 바뀔 양」을 서버의 셈으로 다시 받는다. 없어도 고친 양으로 저장된다.
(function () {
  "use strict";
  var body = document.querySelector("[data-done]");
  if (!body) return;
  var form = body.closest("form");

  // 있으면 「줄이지 않기」가 켜진 줄의 값은 보지 않는다.
  var scripted = document.createElement("input");
  scripted.type = "hidden";
  scripted.name = "js";
  scripted.value = "1";
  body.appendChild(scripted);

  var waiting, telling;
  var latest = 0;
  var changed = {};

  // 낭독기에는 손을 멈춘 뒤 바뀐 줄만 한 번 알린다.
  function tell() {
    clearTimeout(telling);
    telling = setTimeout(function () {
      var text = Object.keys(changed).map(function (id) { return document.getElementById(id).textContent; }).join(". ");
      changed = {};
      var live = document.getElementById("live");
      // 서랍 밖의 알림 칸은 모달 뒤라 읽히지 않는다.
      if (live && live.parentNode !== body) body.appendChild(live);
      if (live && text) live.textContent = text;
    }, 700);
  }

  function preview() {
    var mine = (latest += 1);
    var data = new FormData(form);
    data.set("preview", "1");
    fetch(form.action, { method: "POST", body: data, redirect: "error" })
      .then(function (response) { return response.ok ? response.text() : ""; })
      .then(function (html) {
        // 늦게 온 답은 버린다. 입력 칸은 건드리지 않는다.
        if (mine !== latest || !html) return;
        var next = new DOMParser().parseFromString(html, "text/html");
        form.querySelectorAll("[data-out]").forEach(function (node) {
          var found = next.getElementById(node.id);
          if (!found || found.innerHTML === node.innerHTML) return;
          node.innerHTML = found.innerHTML;
          if (/^cut-\d+$/.test(node.id)) { changed[node.id] = true; tell(); }
        });
      })
      .catch(function () {});
  }

  function soon() {
    latest += 1;
    clearTimeout(waiting);
    waiting = setTimeout(preview, 200);
  }

  // 쓴 양을 적으면 「줄이지 않기」가 풀린다.
  function used(target) {
    var set = target.closest(".pt-cut-set");
    if (set && target.type !== "checkbox") set.querySelector('[type="checkbox"]').checked = false;
  }

  function edited(event) {
    var target = event.target;
    if (!target.name || target.name === "note" || target.name === "cooked_on") return;
    used(target);
    soon();
  }
  form.addEventListener("input", edited);
  form.addEventListener("change", edited);
  // −/+ 는 `app.js` 가 값을 바꾼다. 입력 사건은 없다.
  form.addEventListener("click", function (event) {
    var button = event.target.closest("[data-step]");
    if (!button) return;
    used(document.getElementById(button.dataset.for));
    soon();
  });
})();
