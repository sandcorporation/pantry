// 모든 화면이 같이 쓰는 향상. 없어도 링크와 폼으로 다 된다.
(function () {
  "use strict";
  var $ = function (selector) { return document.querySelector(selector); };
  var $$ = function (selector, root) { return Array.from((root || document).querySelectorAll(selector)); };

  // 낭독기는 화면이 열린 뒤에 바뀐 글을 읽는다.
  function say(region, text) {
    var live = document.getElementById(region);
    live.textContent = "";
    setTimeout(function () { live.textContent = text; }, 150);
  }
  $$("[data-say]").forEach(function (node) {
    say(node.dataset.say || "live", node.textContent.trim());
  });

  // 한 일의 결과가 있는 화면인데 초점 받을 것이 없으면 화면 제목에 둔다. 주소가 가리킨 것은 그대로.
  function focusTitle() {
    var title = $("h1");
    if (title) { title.tabIndex = -1; title.focus({ preventScroll: true }); }
  }
  var pointed = location.hash && document.getElementById(location.hash.slice(1));
  if ($("#notice") && !$("[autofocus]") && !pointed) focusTitle();

  // 창 안에서 글자를 끌어 고르다 바깥에서 놓으면(또는 그 반대) 브라우저는 그 창을 누른 것으로 알린다.
  // 누른 곳과 놓은 곳이 모두 바깥일 때만 바깥 누르기로 넘긴다.
  var pressed, released;
  document.addEventListener("mousedown", function (event) { pressed = event.target; }, true);
  document.addEventListener("mouseup", function (event) { released = event.target; }, true);
  document.addEventListener("click", function (event) {
    var target = event.target;
    if (target.nodeName === "DIALOG" && (pressed !== target || released !== target)) event.stopPropagation();
  }, true);

  // 서랍: 모달로 띄우고, 닫으면 그 주소로 간다.
  var drawer = $("#drawer");
  if (drawer) {
    // 고친 것을 두고 닫는지 묻는 서랍(`ask.js`)은 이 사건을 막는다.
    var close = function () {
      if (drawer.dispatchEvent(new Event("pantry:close", { cancelable: true }))) {
        location.assign(drawer.dataset.close);
      }
    };
    drawer.removeAttribute("open");
    drawer.showModal();
    drawer.addEventListener("cancel", function (event) { event.preventDefault(); close(); });
    drawer.addEventListener("click", function (event) { if (event.target === drawer) close(); });
  }

  // 알림 닫기
  $$("[data-dismiss]").forEach(function (button) {
    button.hidden = false;
    button.addEventListener("click", function () {
      $("#notice").remove();
      focusTitle();
    });
  });

  // 개수 −/+
  $$("[data-step]").forEach(function (button) {
    button.hidden = false;
    button.addEventListener("click", function () {
      var input = document.getElementById(button.dataset.for);
      var next = Math.round(((Number(input.value) || 0) + Number(button.dataset.step)) * 100) / 100;
      input.value = Math.max(Number(button.dataset.min || 0), next);
    });
  });

  // 줄(재료) 더하기·빼기 — 스크립트가 없으면 같은 단추가 폼을 보낸다.
  var rows = $("[data-rows]");
  if (rows) {
    $("[data-add-row]").addEventListener("click", function (event) {
      event.preventDefault();
      rows.appendChild($("[data-row-template]").content.cloneNode(true));
      rows.lastElementChild.querySelector("input").focus();
    });
    rows.addEventListener("click", function (event) {
      var button = event.target.closest("[data-del-row]");
      if (!button) return;
      event.preventDefault();
      var row = button.closest("[data-row]");
      var next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (next ? next.querySelector("[data-del-row]") : $("[data-add-row]")).focus();
    });
  }

  // 레시피 순서 줄과 넣는 것의 더하기·빼기·차례 바꾸기 — 스크립트가 없으면 같은 단추가 폼을 보낸다.
  var cards = $("[data-cards]");
  if (cards) {
    var recipe = cards.closest("form");
    var made = 0;
    var newKey = function () {
      var key;
      do { key = "n" + (made += 1); } while (recipe.querySelector('[name="step"][value="' + key + '"]'));
      return key;
    };
    var build = function (template, key) {
      var holder = document.createElement("div");
      holder.innerHTML = $(template).innerHTML.split("__key__").join(key);
      return holder.firstElementChild;
    };
    // 뺀 자리 다음에 할 일: 이웃 줄의 빼기, 없으면 더하기.
    var drop = function (row, del, add) {
      var next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (next ? next.querySelector(del) : add).focus();
    };
    recipe.addEventListener("click", function (event) {
      var button = event.target.closest("[data-add-card], [data-del-card], [data-up], [data-down], [data-add-in], [data-del-in]");
      if (!button) return;
      event.preventDefault();
      var card = button.closest("[data-card]");
      if (button.matches("[data-add-card]")) {
        var added = cards.appendChild(build("[data-card-template]", newKey()));
        added.querySelector("select").focus();
      } else if (button.matches("[data-del-card]")) {
        drop(card, "[data-del-card]", $("[data-add-card]"));
      } else if (button.matches("[data-add-in]")) {
        var key = card.querySelector('[name="step"]').value;
        var line = card.querySelector("[data-in-rows]").appendChild(build("[data-in-template]", key));
        line.querySelector("input").focus();
      } else if (button.matches("[data-del-in]")) {
        drop(button.closest("[data-in-row]"), "[data-del-in]", card.querySelector("[data-add-in]"));
      } else {
        var up = button.matches("[data-up]");
        var other = up ? card.previousElementSibling : card.nextElementSibling;
        if (other) {
          cards.insertBefore(card, up ? other : other.nextElementSibling);
          var place = Array.prototype.indexOf.call(cards.children, card) + 1;
          $("[data-moved]").textContent = place + "번째 순서로 옮겼습니다.";
        }
        button.focus();
      }
    });
  }

  // 이름 찾기
  var search = $("#search");
  if (search) {
    var timer;
    var plain = function (text) { return text.replace(/\s/g, "").toLowerCase(); };
    var filter = function () {
      var wanted = plain($("#q").value);
      var found = 0;
      $$(".pt-shelf").forEach(function (shelf) {
        var shown = 0;
        $$("li[data-name]", shelf).forEach(function (row) {
          row.hidden = !plain(row.dataset.name).includes(wanted);
          if (!row.hidden) shown += 1;
        });
        shelf.hidden = !shown;
        found += shown;
      });
      $("#no-match").hidden = found > 0;
      clearTimeout(timer);
      timer = setTimeout(function () { say("live", found ? found + "가지" : "찾는 식재료가 없습니다."); }, 500);
    };
    search.hidden = false;
    $("#q").addEventListener("input", filter);
    if ($("#q").value) filter();
  }
})();
