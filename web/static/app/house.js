// 집 화면의 향상: 확인 창, 주소 복사, 한 번만 보이는 초대 링크. 없어도 링크와 폼으로 다 된다.
(function () {
  "use strict";

  var confirmBox = document.getElementById("confirm");
  if (confirmBox) {
    var close = function () { location.assign(confirmBox.dataset.close); };
    var focused = confirmBox.querySelector("[autofocus]");
    confirmBox.removeAttribute("open");
    confirmBox.showModal();
    if (focused) focused.focus();
    confirmBox.addEventListener("cancel", function (event) { event.preventDefault(); close(); });
  }

  function notify(text, failed) {
    var old = document.getElementById("notice");
    if (old) old.remove();
    var bar = document.createElement("div");
    bar.className = "sc-savebar" + (failed ? " pt-notice--error" : "");
    bar.id = "notice";
    var words = document.createElement("span");
    words.className = "sc-savebar-text";
    words.textContent = text;
    bar.append(words);
    document.querySelector(".pt-dock").prepend(bar);
    var live = document.getElementById(failed ? "alert" : "live");
    live.textContent = "";
    setTimeout(function () { live.textContent = text; }, 150);
  }

  function copy(input) {
    var byHand = function () {
      input.focus();
      input.select();
      if (document.execCommand("copy")) notify("복사했습니다.");
      else notify("복사하지 못했습니다. 주소를 직접 복사해 주세요.", true);
    };
    if (!navigator.clipboard) return byHand();
    navigator.clipboard.writeText(input.value).then(function () { notify("복사했습니다."); }, byHand);
  }

  document.querySelectorAll("[data-copy]").forEach(function (button) {
    button.hidden = false;
    button.addEventListener("click", function () { copy(document.getElementById(button.dataset.copy)); });
  });

  // 새로 고침이 링크를 또 만들지 않게 주소를 집 화면으로 바꾼다.
  var fresh = document.getElementById("fresh-link");
  if (fresh) {
    history.replaceState(null, "", fresh.dataset.replace);
    fresh.querySelector("[data-copy]").focus();
    fresh.scrollIntoView({ block: "center" });
  }
})();
