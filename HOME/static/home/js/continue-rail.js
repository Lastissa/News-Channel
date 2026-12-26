(function () {
  "use strict";
  function clamp(value, low, high) {
    return value < low ? low : value > high ? high : value;
  }
  function init() {
    var section = document.querySelector("[data-continue-rail]");
    if (!section) return;
    var stage = section.querySelector("[data-continue-stage]");
    var rail = section.querySelector("[data-continue-track]");
    if (!stage || !rail) return;
    var cards = Array.prototype.slice.call(rail.querySelectorAll(".continue-card"));
    if (!cards.length) return;
    var slots = cards.map(function (card) { return card.parentNode; });
    var MOTION = !window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    var EASE = MOTION ? "smooth" : "auto";
    var prevBtn = section.querySelector("[data-continue-prev]");
    var nextBtn = section.querySelector("[data-continue-next]");
    function measure() {
      var railBox = rail.getBoundingClientRect();
      var mid = railBox.left + railBox.width / 2;
      return slots.map(function (slot) {
        var box = slot.getBoundingClientRect();
        return (box.left + box.width / 2 - mid) / (box.width || 1);
      });
    }
    function paint() {
      var offsets = measure();
      var step = offsets.length > 1
        ? Math.abs(offsets[1] - offsets[0])
        : (cards[0].getBoundingClientRect().width || 1);
      if (!step) return;
      for (var i = 0; i < cards.length; i++) {
        var d = clamp(offsets[i] / step, -1.5, 1.5);
        var a = Math.min(1, Math.abs(d));
        slots[i].style.setProperty("--d", d.toFixed(4));
        slots[i].style.setProperty("--a", a.toFixed(4));
        cards[i].style.zIndex = String(100 - Math.round(a * 100));
      }
      syncArrows();
    }
    function scrollable() {
      return rail.scrollWidth - rail.clientWidth > 2;
    }
    function syncArrows() {
      if (!prevBtn || !nextBtn) return;
      var any = scrollable();
      if (section.classList.contains("is-assembled")) section.classList.toggle("has-overflow", any);
      prevBtn.disabled = !any || rail.scrollLeft <= 2;
      nextBtn.disabled = !any || rail.scrollLeft >= rail.scrollWidth - rail.clientWidth - 2;
    }
    function pitch() {
      var slot = slots[0];
      var gap = parseFloat(window.getComputedStyle(rail).columnGap || "0") || 0;
      return slot.getBoundingClientRect().width + gap;
    }
    function centreOf(slot) {
      var target = slot.offsetLeft + slot.offsetWidth / 2 - rail.clientWidth / 2;
      return Math.max(0, Math.min(target, rail.scrollWidth - rail.clientWidth));
    }
    function pageBy(direction) {
      rail.scrollBy({ left: direction * pitch(), behavior: EASE });
    }
    var queued = false;
    function schedule() {
      if (!MOTION || queued) return;
      queued = true;
      window.requestAnimationFrame(function () {
        queued = false;
        paint();
      });
    }
    rail.addEventListener("scroll", schedule, { passive: true });
    window.addEventListener("resize", schedule);
    if (window.ResizeObserver) {
      new window.ResizeObserver(schedule).observe(rail);
    }
    if (prevBtn) prevBtn.addEventListener("click", function () { pageBy(-1); });
    if (nextBtn) nextBtn.addEventListener("click", function () { pageBy(1); });
    rail.addEventListener("keydown", function (event) {
      var handled = true;
      switch (event.key) {
        case "ArrowLeft":  pageBy(-1); break;
        case "ArrowRight": pageBy(1);  break;
        case "Home":       rail.scrollTo({ left: 0, behavior: EASE }); break;
        case "End":        rail.scrollTo({ left: rail.scrollWidth, behavior: EASE }); break;
        default: handled = false;
      }
      if (handled) event.preventDefault();
    });
    var armed = false, dragging = false, startX = 0, startScroll = 0, swallowClick = false;
    if (MOTION) {
      rail.addEventListener("pointerdown", function (event) {
        if (event.pointerType !== "mouse" || event.button !== 0) return;
        armed = true;
        dragging = false;
        startX = event.clientX;
        startScroll = rail.scrollLeft;
      });
      window.addEventListener("pointermove", function (event) {
        if (!armed || event.pointerType !== "mouse") return;
        var dx = event.clientX - startX;
        if (!dragging) {
          if (Math.abs(dx) < 5) return;
          dragging = true;
          rail.style.scrollSnapType = "none";
          rail.classList.add("is-grabbing");
          try { rail.setPointerCapture(event.pointerId); } catch (err) {  }
        }
        rail.scrollLeft = startScroll - dx;
      }, { passive: true });
      function endDrag() {
        if (!armed) return;
        armed = false;
        if (!dragging) return;
        dragging = false;
        swallowClick = true;
        rail.classList.remove("is-grabbing");
        var nearest = 0, nearestDist = Infinity;
        for (var i = 0; i < slots.length; i++) {
          var left = centreOf(slots[i]);
          var dist = Math.abs(left - rail.scrollLeft);
          if (dist < nearestDist) { nearestDist = dist; nearest = left; }
        }
        rail.scrollTo({ left: nearest, behavior: EASE });
        window.setTimeout(function () { rail.style.scrollSnapType = ""; schedule(); }, 450);
      }
      window.addEventListener("pointerup", endDrag);
      window.addEventListener("pointercancel", endDrag);
    }
    rail.addEventListener("click", function (event) {
      if (!swallowClick) return;
      swallowClick = false;
      event.preventDefault();
      event.stopPropagation();
    }, true);
    stage.addEventListener("pointermove", function (event) {
      if (!MOTION || event.pointerType !== "mouse") return;
      var box = stage.getBoundingClientRect();
      if (!box.width || !box.height) return;
      var nx = ((event.clientX - box.left) / box.width) * 2 - 1;
      var ny = ((event.clientY - box.top) / box.height) * 2 - 1;
      stage.style.setProperty("--px", nx.toFixed(3));
      stage.style.setProperty("--py", ny.toFixed(3));
      stage.style.setProperty("--tiltx", ny.toFixed(3));
    });
    stage.addEventListener("pointerleave", function () {
      if (!MOTION) return;
      stage.style.setProperty("--px", "0");
      stage.style.setProperty("--py", "0");
      stage.style.setProperty("--tiltx", "0");
    });
    var assembled = false;
    function assemble() {
      if (assembled) return;
      assembled = true;
      stage.classList.remove("is-entering");
      window.requestAnimationFrame(function () {
        window.requestAnimationFrame(function () {
          paint();
          stage.classList.add("is-3d", "is-assembling");
          section.classList.add("is-assembled");
          window.setTimeout(function () {
            stage.classList.remove("is-assembling");
            schedule();
          }, 1000);
        });
      });
    }
    if (MOTION) {
      stage.classList.add("is-entering");
      var last = cards[cards.length - 1];
      var guard = window.setTimeout(assemble, 1800);
      last.addEventListener("animationend", function () {
        window.clearTimeout(guard);
        assemble();
      });
      paint();
    } else {
      section.classList.add("is-assembled");
      syncArrows();
      rail.addEventListener("scroll", syncArrows, { passive: true });
      window.addEventListener("resize", syncArrows);
    }
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
  else init();
})();
