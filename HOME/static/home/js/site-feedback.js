(function () {
  "use strict";
  var toastHost = null;
  var bottomToastHost = null;
  var topToastHost = null;
  var MAX_TOASTS = 2;

  function trimToastStack(host, selector) {
    if (!host) return;
    var nodes = host.querySelectorAll(selector);
    var allowed = MAX_TOASTS - 1;
    for (var i = 0; i < nodes.length - allowed; i++) {
      var node = nodes[i];
      window.clearTimeout(node._dismissTimer);
      if (node.parentNode) node.parentNode.removeChild(node);
    }
  }

  function dismissToast(node) {
    if (!node || node.dataset.dismissed === "true") return;
    node.dataset.dismissed = "true";
    window.clearTimeout(node._dismissTimer);
    node.classList.remove("is-visible");
    node.classList.add("is-leaving");
    window.setTimeout(function () { node.remove(); }, 260);
  }

  function toast(message, tone, placement) {
    if (!toastHost) {
      toastHost = document.createElement("div");
      toastHost.className = "site-toast-stack";
      toastHost.setAttribute("aria-live", "polite");
      toastHost.setAttribute("aria-relevant", "additions");
      toastHost.setAttribute("aria-atomic", "false");
      toastHost.setAttribute("role", "region");
      toastHost.setAttribute("aria-label", "Notifications");
      document.body.appendChild(toastHost);
    }
    trimToastStack(toastHost, ".site-toast:not(.is-leaving)");
    var node = document.createElement("div");
    var isError = tone === "error";
    var isInfo = tone === "info";
    var isPersistentNotice = placement === "top";
    var duration = isPersistentNotice ? 8000 : (isError ? 3000 : 2500);
    var remaining = duration;
    var timerStartedAt = 0;
    var paused = false;
    node.className = "site-toast site-toast--" + (isError ? "error" : (isInfo ? "info" : "success")) + " is-entering";
    node.setAttribute("role", isError ? "alert" : "status");
    node.innerHTML =
      '<span class="site-toast__icon" aria-hidden="true">' +
        (isError
          ? '<svg viewBox="0 0 20 20"><path d="M10 2.5a7.5 7.5 0 1 0 0 15 7.5 7.5 0 0 0 0-15Zm0 4v4m0 2.5h.01" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>'
          : (isInfo
            ? '<svg viewBox="0 0 20 20"><circle cx="10" cy="10" r="7" fill="none" stroke="currentColor" stroke-width="1.7" stroke-dasharray="32 12"/></svg>'
            : '<svg viewBox="0 0 20 20"><path d="m4.5 10.2 3.6 3.5 7.4-7.4" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/></svg>')) +
      '</span><span class="site-toast__message"></span>' +
      '<button type="button" class="site-toast__close" aria-label="Dismiss notification">' +
        '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="m5 5 10 10M15 5 5 15" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linecap="round"/></svg>' +
      '</button><span class="site-toast__progress" aria-hidden="true"></span>';
    node.querySelector(".site-toast__message").textContent = message;
    node.dataset.dismissed = "false";
    node.style.setProperty("--toast-duration", duration + "ms");
    node.querySelector(".site-toast__close").addEventListener("click", function () {
      dismissToast(node);
    });

    function scheduleDismissal() {
      timerStartedAt = Date.now();
      node._dismissTimer = window.setTimeout(function () {
        dismissToast(node);
      }, remaining);
    }
    function pauseDismissal() {
      if (paused || node.dataset.dismissed === "true") return;
      paused = true;
      window.clearTimeout(node._dismissTimer);
      remaining = Math.max(0, remaining - (Date.now() - timerStartedAt));
      node.classList.add("is-paused");
    }
    function resumeDismissal() {
      if (!paused || node.matches(":hover") || node.contains(document.activeElement)) return;
      paused = false;
      node.classList.remove("is-paused");
      scheduleDismissal();
    }

    node.addEventListener("mouseenter", pauseDismissal);
    node.addEventListener("mouseleave", resumeDismissal);
    node.addEventListener("focusin", pauseDismissal);
    node.addEventListener("focusout", function () {
      window.setTimeout(resumeDismissal, 0);
    });
    toastHost.appendChild(node);
    requestAnimationFrame(function () {
      node.classList.remove("is-entering");
      node.classList.add("is-visible");
    });
    scheduleDismissal();
  }

  function bottomToast(message, tone, placement, durationMs) {
    var resolvedPlacement = placement;
    var resolvedDuration = durationMs;
    if (typeof placement === "number") {
      resolvedDuration = placement;
      resolvedPlacement = "bottom";
    }
    if (typeof durationMs === "string" && (durationMs === "top" || durationMs === "bottom")) {
      resolvedPlacement = durationMs;
      resolvedDuration = undefined;
    }
    var isTop = resolvedPlacement === "top";
    var host = isTop ? topToastHost : bottomToastHost;
    if (!host) {
      host = document.createElement("div");
      host.className = "site-bottomtoast-stack" + (isTop ? " site-bottomtoast-stack--top" : "");
      host.setAttribute("aria-live", "polite");
      host.setAttribute("aria-relevant", "additions");
      host.setAttribute("role", "region");
      host.setAttribute("aria-label", "Notifications");
      document.body.appendChild(host);
      if (isTop) topToastHost = host; else bottomToastHost = host;
    }
    trimToastStack(host, ".site-bottomtoast");
    var isError = tone === "error";
    var isPersistentNotice = isTop;
    var duration = typeof resolvedDuration === "number" && resolvedDuration > 0
      ? resolvedDuration
      : (isPersistentNotice ? 8000 : (isError ? 3000 : 2500));
    var node = document.createElement("div");
    node.className = "site-bottomtoast" + (isError ? " site-bottomtoast--error" : "") + " is-entering";
    node.setAttribute("role", isError ? "alert" : "status");
    node.textContent = message;
    host.appendChild(node);
    requestAnimationFrame(function () {
      node.classList.remove("is-entering");
      node.classList.add("is-visible");
    });
    window.setTimeout(function () {
      node.classList.remove("is-visible");
      window.setTimeout(function () { node.remove(); }, 260);
    }, duration);
  }

  window.AbuToast = toast;
  window.bottomtoast = bottomToast;

  document.addEventListener("DOMContentLoaded", function () {
    var messageNodes = document.querySelectorAll(".django-message");
    messageNodes.forEach(function (node) {
      var text = (node.textContent || "").trim();
      if (!text) return;
      var classes = node.className ? node.className.split(" ") : [];
      var tone = classes.indexOf("error") !== -1 || classes.indexOf("danger") !== -1 ? "error" : "success";
      bottomToast(text, tone, classes.indexOf("story-edited") !== -1 ? "top" : "bottom");
    });
  });
})();
