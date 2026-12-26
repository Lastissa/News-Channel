(function () {
  "use strict";
  var dock = document.querySelector("[data-author-dock]");
  if (!dock) return;
  var toggle = dock.querySelector("[data-dock-toggle]");
  if (!toggle) return;
  var reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  var finePointer = window.matchMedia && window.matchMedia("(hover: hover) and (pointer: fine)").matches;
  var FOLD_AFTER = 4500;
  var LEAVE_DELAY = 700;
  var timer = null;
  if (reducedMotion) return;
  dock.classList.add("is-js");
  toggle.hidden = false;
  function clear() { if (timer) { window.clearTimeout(timer); timer = null; } }
  function open() {
    clear();
    dock.classList.remove("is-folded");
    toggle.classList.remove("is-nudge");
    toggle.setAttribute("aria-expanded", "true");
  }
  function fold() {
    clear();
    if (dock.contains(document.activeElement) && document.activeElement !== toggle) return;
    dock.classList.add("is-folded");
    toggle.classList.add("is-nudge");
    toggle.setAttribute("aria-expanded", "false");
  }
  function foldLater(delay) {
    clear();
    timer = window.setTimeout(fold, delay);
  }
  window.setTimeout(function () { dock.classList.remove("is-intro"); }, 2500);
  toggle.addEventListener("click", function () {
    if (dock.classList.contains("is-folded")) {
      open();
      if (!finePointer) foldLater(6000);
    } else {
      fold();
    }
  });
  if (finePointer) {
    dock.addEventListener("mouseenter", function () { if (dock.classList.contains("is-folded") || timer) open(); });
    dock.addEventListener("mouseleave", function () { foldLater(LEAVE_DELAY); });
  }
  dock.addEventListener("focusin", function () { if (dock.classList.contains("is-folded")) open(); });
  dock.addEventListener("focusout", function () { foldLater(LEAVE_DELAY); });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && !dock.classList.contains("is-folded")) { fold(); toggle.focus(); }
  });
  document.addEventListener("pointerdown", function (event) {
    if (!dock.contains(event.target) && !dock.classList.contains("is-folded") && !finePointer) fold();
  });
  foldLater(FOLD_AFTER);
})();
