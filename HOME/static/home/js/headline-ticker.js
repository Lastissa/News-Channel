(function () {
  "use strict";
  var TICKER_SPEED_PX_PER_SECOND = 60;
  function build(track) {
    var original = track.querySelector("[data-ticker-segment]:not([data-ticker-clone])");
    if (!original) return;
    Array.prototype.slice.call(track.querySelectorAll("[data-ticker-clone]")).forEach(function (node) {
      node.remove();
    });
    var bar = track.parentElement;
    var segmentWidth = original.getBoundingClientRect().width;
    var barWidth = bar.clientWidth;
    if (!segmentWidth || !barWidth) return;
    var copiesPerGroup = Math.max(1, Math.ceil(barWidth / segmentWidth));
    function addClone() {
      var clone = original.cloneNode(true);
      clone.setAttribute("data-ticker-clone", "");
      clone.setAttribute("aria-hidden", "true");
      Array.prototype.slice.call(clone.querySelectorAll("a")).forEach(function (link) {
        link.setAttribute("tabindex", "-1");
      });
      track.appendChild(clone);
    }
    for (var i = 0; i < copiesPerGroup * 2 - 1; i += 1) addClone();
    var groupWidth = segmentWidth * copiesPerGroup;
    track.style.setProperty("--ticker-shift", "-" + groupWidth + "px");
    var speed = parseFloat(track.getAttribute("data-ticker-speed")) || TICKER_SPEED_PX_PER_SECOND;
    track.style.animationDuration = groupWidth / speed + "s";  }
  function buildAll() {
    Array.prototype.slice.call(document.querySelectorAll("[data-ticker-track]")).forEach(build);
  }
  function init() {
    buildAll();
    if (document.fonts && document.fonts.ready) document.fonts.ready.then(buildAll);
    var resizeTimer = null;
    window.addEventListener("resize", function () {
      window.clearTimeout(resizeTimer);
      resizeTimer = window.setTimeout(buildAll, 150);
    });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
