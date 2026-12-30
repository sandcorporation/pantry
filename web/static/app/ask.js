// 서랍의 폼에 고친 것이 있으면 닫기 전에 한 번 묻는다. 속에 `data-ask` 가 있는 서랍에 붙는다.
// `data-dirty` 는 저장하지 못해 친 값이 남은 채 다시 그린 서랍이다.
(function () {
  "use strict";
  var marked = document.querySelector("#drawer [data-ask]");
  if (!marked) return;
  var drawer = marked.closest("dialog");
  var form = marked.closest("form");
  var closeLink = drawer.querySelector(".sc-drawer-head a");

  // 사람이 고치는 칸만 본다. 숨은 칸은 스크립트가 쓴다.
  function typed() {
    return JSON.stringify(Array.from(form.elements).filter(function (node) {
      return node.name && !["hidden", "submit", "button"].includes(node.type);
    }).map(function (node) {
      var picked = node.type === "checkbox" || node.type === "radio";
      return [node.name, picked ? node.checked : node.value];
    }));
  }
  var start = typed();
  var dirty = function () { return marked.hasAttribute("data-dirty") || typed() !== start; };

  // 물음에서 돌아오면 치던 칸으로 간다.
  var last = document.activeElement;
  form.addEventListener("focusin", function (event) {
    // 제목 줄은 브라우저가 서랍을 다시 열며 초점을 두는 자리다.
    if (!event.target.closest(".sc-drawer-head")) last = event.target;
  });

  var ask = document.createElement("dialog");
  ask.className = "sc-dialog";
  ask.setAttribute("aria-labelledby", "ask-title");
  ask.setAttribute("aria-describedby", "ask-text");
  ask.innerHTML =
    '<div class="sc-dialog-body"><h2 class="sc-dialog-title" id="ask-title">저장하지 않고 닫을까요?</h2>' +
    '<p id="ask-text">고친 내용이 사라집니다.</p></div>' +
    '<div class="sc-dialog-foot">' +
    '<button type="button" class="sc-btn sc-btn--secondary sc-btn--sm" data-stay>계속 고치기</button>' +
    '<button type="button" class="sc-btn sc-btn--danger sc-btn--sm" data-leave>저장하지 않고 닫기</button></div>';
  document.body.appendChild(ask);
  var stay = ask.querySelector("[data-stay]");

  var next;
  function open(to) {
    next = to || drawer.dataset.close;
    if (!ask.open) ask.showModal();
    stay.focus();
  }
  var leaving = false;
  stay.addEventListener("click", function () { ask.close(); });
  ask.querySelector("[data-leave]").addEventListener("click", function () {
    leaving = true;
    location.assign(next);
  });
  // 다시 띄운 뒤에 늦게 오는 `close` 는 넘긴다.
  ask.addEventListener("close", function () { if (!ask.open && last && last.isConnected) last.focus(); });
  ask.addEventListener("click", function (event) { if (event.target === ask) ask.close(); });

  // Esc 와 바깥 누르기는 `app.js` 가 이 사건으로 알린다.
  drawer.addEventListener("pantry:close", function (event) {
    if (!dirty()) return;
    event.preventDefault();
    open();
  });
  closeLink.addEventListener("click", function (event) {
    if (!dirty()) return;
    event.preventDefault();
    open();
  });
  // 서랍을 두고 다른 곳으로 가는 링크(「다른 레시피」)도 친 값이 사라진다.
  drawer.querySelectorAll("a[data-leaves]").forEach(function (link) {
    link.addEventListener("click", function (event) {
      if (!dirty()) return;
      event.preventDefault();
      open(link.href);
    });
  });
  // 브라우저는 이어 누른 Esc 를 막지 못하게 하고 서랍을 닫는다. 친 값이 남게 다시 띄운다.
  // 물음은 서랍보다 나중에 띄워야 위에 온다. 서랍이 옮긴 초점은 치던 칸으로 치지 않는다.
  drawer.addEventListener("close", function () {
    if (leaving || !dirty()) return;
    var back = last;
    if (ask.open) ask.close();
    drawer.showModal();
    last = back;
    open();
  });
})();
