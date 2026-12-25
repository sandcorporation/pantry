// 초대 링크의 토큰은 `#` 뒤에 있다 — 주소 기록에서 지우고 본문으로 보낸다.
(function () {
  "use strict";
  function send() {
    var token = location.hash.slice(1);
    if (!token) return;
    history.replaceState(null, "", location.pathname);
    var form = document.getElementById("invite-token");
    form.elements.token.value = token;
    form.submit();
  }
  window.addEventListener("hashchange", send);
  send();
})();
