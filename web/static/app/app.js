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

  // 서랍: 모달로 띄우고, 닫으면 그 주소로 간다.
  var drawer = $("#drawer");
  if (drawer) {
    var close = function () { location.assign(drawer.dataset.close); };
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

  // 재료 줄 더하기·빼기 — 스크립트가 없으면 같은 단추가 폼을 보낸다.
  var ingredients = $("#ingrs");
  if (ingredients) {
    $("[data-add-row]").addEventListener("click", function (event) {
      event.preventDefault();
      ingredients.appendChild($("#ingr-row").content.cloneNode(true));
      ingredients.lastElementChild.querySelector("input").focus();
    });
    ingredients.addEventListener("click", function (event) {
      var button = event.target.closest("[data-del-row]");
      if (!button) return;
      event.preventDefault();
      var row = button.closest(".pt-ingr");
      var next = row.nextElementSibling || row.previousElementSibling;
      row.remove();
      (next ? next.querySelector("[data-del-row]") : $("[data-add-row]")).focus();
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
      $$(".pt-shelves > div").forEach(function (column) { column.hidden = !column.querySelector(".pt-shelf:not([hidden])"); });
      var columns = $$(".pt-shelves > div:not([hidden])").length;
      $(".pt-shelves").classList.toggle("pt-shelves--one", columns < 2);
      $("#no-match").hidden = found > 0;
      clearTimeout(timer);
      timer = setTimeout(function () { say("live", found ? found + "가지" : "찾는 식재료가 없습니다."); }, 500);
    };
    search.hidden = false;
    $("#q").addEventListener("input", filter);
    if ($("#q").value) filter();
  }
})();
