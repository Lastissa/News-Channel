(function () {
  "use strict";

  /* Reading progress for a story page. The line under the site header fills
     from the top of the story body to its end, so it measures the text and
     not the comments, author card or rails below it. It only draws; nothing
     is stored or sent. */
  var fill = document.querySelector("[data-story-progress]");
  var body = document.querySelector("[data-story-body]");
  if (!fill || !body) return;

  var ticking = false;

  function update() {
    ticking = false;
    var rect = body.getBoundingClientRect();
    var viewport = window.innerHeight || document.documentElement.clientHeight;
    var total = rect.height - viewport * 0.5;
    var done = viewport * 0.25 - rect.top;
    var ratio = total > 0 ? done / total : (rect.bottom < 0 ? 1 : 0);
    ratio = Math.max(0, Math.min(1, ratio));
    fill.style.transform = "scaleX(" + ratio.toFixed(4) + ")";
  }

  function schedule() {
    if (ticking) return;
    ticking = true;
    window.requestAnimationFrame(update);
  }

  window.addEventListener("scroll", schedule, { passive: true });
  window.addEventListener("resize", schedule);
  window.addEventListener("load", schedule);
  update();
})();
