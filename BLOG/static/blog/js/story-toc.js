(function () {
  "use strict";
  var TARGET_CLASS = "story-toc-target";
  var HIGHLIGHT_MS = 1600;
  var highlightTimer = null;
  function prefersReducedMotion() {
    return window.matchMedia
      && window.matchMedia("(prefers-reduced-motion: reduce)").matches;
  }
  function scrollContainer(element) {
    var node = element.parentElement;
    while (node) {
      var overflowY = window.getComputedStyle(node).overflowY;
      if (/(auto|scroll|overlay)/.test(overflowY) && node.scrollHeight > node.clientHeight) {
        return node;
      }
      node = node.parentElement;
    }
    return document.scrollingElement || document.documentElement;
  }
  function highlight(element) {
    var shown = document.querySelectorAll("." + TARGET_CLASS);
    for (var i = 0; i < shown.length; i++) shown[i].classList.remove(TARGET_CLASS);
    element.classList.add(TARGET_CLASS);
    if (highlightTimer) window.clearTimeout(highlightTimer);
    highlightTimer = window.setTimeout(function () {
      element.classList.remove(TARGET_CLASS);
      highlightTimer = null;
    }, HIGHLIGHT_MS);
  }
  function followLink(link, event) {
    var href = link.getAttribute("href") || "";
    if (href.charAt(0) !== "#" || href.length < 2) return;
    var target = document.getElementById(href.slice(1));
    if (!target) return;
    event.preventDefault();
    target.scrollIntoView({
      behavior: prefersReducedMotion() ? "auto" : "smooth",
      block: "start",
    });
    highlight(target);
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, "", href);
    }
  }
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest(".story-toc-link");
    if (link) {
      followLink(link, event);
      return;
    }
    var button = event.target.closest && event.target.closest(".story-toc-branch");
    if (!button) return;
    var item = button.closest(".story-toc-item");
    var children = item && item.querySelector(":scope > .story-toc-children");
    if (!children) return;
    var isOpen = button.getAttribute("aria-expanded") === "true";
    var scroller = scrollContainer(button);
    var beforeTop = button.getBoundingClientRect().top;
    button.setAttribute("aria-expanded", isOpen ? "false" : "true");
    if (isOpen) {
      children.setAttribute("hidden", "");
    } else {
      children.removeAttribute("hidden");
    }
    function pin() {
      var delta = button.getBoundingClientRect().top - beforeTop;
      if (!delta) return;
      scroller.scrollTo({
        top: scroller.scrollTop + delta,
        left: scroller.scrollLeft,
        behavior: "instant",
      });
    }
    pin();
    window.requestAnimationFrame(pin);
  });
})();
