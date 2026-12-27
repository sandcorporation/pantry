// 장보기 체크와 「장보기 끝」 단추. 없으면 줄마다 「저장」 단추로 된다.
(function () {
  "use strict";
  var boxes = Array.from(document.querySelectorAll(".pt-checkform input[type=checkbox]"));
  var button = document.getElementById("finish-btn");
  if (!button) return;
  // 줄마다: 서버에 남은 값과, 지금 돌고 있는 저장.
  var saved = new Map();
  var saving = new Map();

  function say(region, text) {
    var live = document.getElementById(region);
    live.textContent = "";
    setTimeout(function () { live.textContent = text; }, 150);
  }

  function summary() {
    var checked = boxes.filter(function (box) { return box.checked; });
    var food = checked.some(function (box) { return box.dataset.food === "1"; });
    document.getElementById("finish-count").textContent = checked.length;
    document.getElementById("finish-note").textContent =
      !checked.length ? "" : food ? " · 식재료는 재고로" : " · 목록에서만 빠짐";
    button.disabled = !checked.length;
  }

  function failed(box, refused) {
    var template = document.getElementById("check-failed");
    var text = box.dataset.name + (refused
      ? " 체크를 되돌렸습니다. " + template.dataset.refused
      : " 체크를 저장하지 못해 되돌렸습니다.");
    var old = document.getElementById("notice");
    if (old) old.remove();
    var notice = template.content.firstElementChild.cloneNode(true);
    notice.querySelector(".sc-savebar-text").textContent = text;
    notice.querySelector("button").addEventListener("click", function () {
      notice.remove();
      box.focus();
    });
    document.querySelector(".pt-dock").prepend(notice);
    say("alert", text);
  }

  function send(box, checked) {
    var body = new FormData(box.form);
    body.set("checked", checked ? "1" : "0");
    // 로그인 화면으로 돌려보내는 답은 저장 실패다.
    return fetch(box.form.action, {
      method: "POST",
      body: body,
      headers: { "X-Requested-With": "fetch" },
      redirect: "manual",
      keepalive: true
    }).then(function (response) {
      if (response.ok) return;
      var error = new Error("save failed");
      error.refused = response.status === 403 && response.headers.has("X-Pantry-Refused");
      throw error;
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
      failed(box, error.refused);
      throw error;
    });
    saving.set(box, request);
    request.catch(function () {});
  }

  boxes.forEach(function (box) {
    saved.set(box, box.defaultChecked);
    box.addEventListener("change", function () {
      var notice = document.getElementById("notice");
      if (notice) notice.remove();
      summary();
      say("live", box.dataset.name + (box.checked ? " 담음" : " 담지 않음"));
      save(box);
    });
    box.addEventListener("keydown", function (event) {
      if (event.key === "Enter") { event.preventDefault(); box.click(); }
    });
    box.form.addEventListener("submit", function (event) { event.preventDefault(); });
  });

  // 체크가 다 저장된 뒤에 끝낸다. 하나라도 실패하면 끝내지 않는다.
  var form = button.form;
  form.addEventListener("submit", function (event) {
    event.preventDefault();
    button.disabled = true;
    Promise.all(Array.from(saving.values())).then(function () { form.submit(); }, summary);
  });
  // 뒤로 가기로 돌아오면 화면의 값이 낡는다.
  window.addEventListener("pageshow", function (event) { if (event.persisted) location.reload(); });
  summary();
})();
