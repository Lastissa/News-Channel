(function () {
  "use strict";
  var TICKER_SPEED_PX_PER_SECOND = 60;
  var TOP_RESET_PX = 8;
  document.addEventListener("DOMContentLoaded", function () {
    var track = document.querySelector("[data-ticker-track]");
    if (!track) return;
    var firstSegment = track.querySelector("[data-ticker-segment]");
    if (!firstSegment) return;
    function applyDuration() {
      var width = firstSegment.getBoundingClientRect().width;
      if (!width) return;
      var duration = width / TICKER_SPEED_PX_PER_SECOND;
      track.style.animationDuration = duration + "s";
    }
    applyDuration();
    window.addEventListener("resize", applyDuration);
    var wrap = track.closest("[data-story-ticker-wrap]");
    var closeBtn = wrap ? wrap.querySelector("[data-story-ticker-close]") : null;
    if (!wrap || !closeBtn) return;
    var dismissed = false;
    function syncTickerState() {
      var y = window.scrollY || window.pageYOffset || 0;
      if (y <= TOP_RESET_PX) {
        dismissed = false;
        wrap.classList.remove("is-dismissed");
        wrap.classList.remove("is-scrolling");
        return;
      }
      wrap.classList.toggle("is-scrolling", !dismissed);
      wrap.classList.toggle("is-dismissed", dismissed);
    }
    closeBtn.addEventListener("click", function () {
      dismissed = true;
      wrap.classList.add("is-dismissed");
      wrap.classList.remove("is-scrolling");
    });
    window.addEventListener("scroll", syncTickerState, { passive: true });
    syncTickerState();
  });
})();
