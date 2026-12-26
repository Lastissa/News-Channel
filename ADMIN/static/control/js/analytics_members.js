(function () {
  "use strict";
  var membersBody = document.getElementById("analytics-members-body");
  if (!membersBody || typeof window.htmx === "undefined") return;
  var filtersForm = document.getElementById("analytics-members-filters");
  var searchInput = filtersForm ? filtersForm.querySelector('input[type="search"]') : null;
  var MIN_SKELETON_MS = 320;
  function pageSize() {
    var size = parseInt(membersBody.dataset.pageSize, 10);
    return size > 0 ? size : 12;
  }
  function buildSkeleton() {
    var row =
      '<div class="analytics-member-skeleton-row" aria-hidden="true">' +
        '<span class="analytics-member-skeleton-avatar"></span>' +
        '<span class="analytics-member-skeleton-lines">' +
          '<span class="analytics-member-skeleton-bar"></span>' +
          '<span class="analytics-member-skeleton-bar is-short"></span>' +
        '</span>' +
        '<span class="analytics-member-skeleton-chip"></span>' +
        '<span class="analytics-member-skeleton-chip"></span>' +
      '</div>';
    var rows = "";
    for (var i = 0; i < pageSize(); i += 1) rows += row;
    return '<div class="analytics-member-skeleton" aria-hidden="true">' + rows + '</div>';
  }
  function settleHeight() {
    var locked = parseFloat(membersBody.style.height) || membersBody.scrollHeight;
    membersBody.style.height = "auto";
    var natural = membersBody.scrollHeight;
    membersBody.style.height = locked + "px";
    var duration = natural < locked ? 420 : 260;
    membersBody.style.transition = "height " + duration + "ms cubic-bezier(0.22, 1, 0.36, 1)";
    requestAnimationFrame(function () {
      membersBody.style.height = natural + "px";
      window.setTimeout(function () {
        membersBody.style.transition = "";
        membersBody.style.height = "";
        membersBody.style.overflow = "";
      }, duration + 20);
    });
  }
  function headerOffset() {
    var h = parseFloat(getComputedStyle(document.documentElement).getPropertyValue("--header-h")) || 64;
    return h + 16;
  }
  function keepHeadingInView() {
    var heading = document.getElementById("analytics-members-title") || membersBody;
    var top = heading.getBoundingClientRect().top + window.pageYOffset - headerOffset();
    if (top < window.pageYOffset) window.scrollTo({ top: Math.max(top, 0), behavior: "smooth" });
  }
  var pendingHTML = null;
  var activeXhr = null;
  var scrollAfterSwap = false;
  var requestStartedAt = 0;
  var holdTimer = null;
  var heldHTML = null;
  function releaseSkeleton() {
    membersBody.classList.remove("is-paginating");
    settleHeight();
    if (scrollAfterSwap) {
      scrollAfterSwap = false;
      keepHeadingInView();
    }
  }
  document.body.addEventListener("htmx:beforeRequest", function (event) {
    if (!event.detail || event.detail.target !== membersBody) return;
    if (activeXhr && activeXhr !== event.detail.xhr) {
      try { activeXhr.abort(); } catch (err) {  }
    }
    activeXhr = event.detail.xhr || null;
    membersBody.setAttribute("aria-busy", "true");
    if (searchInput && event.detail.elt === searchInput) {
      membersBody.classList.add("is-searching");
      return;
    }
    scrollAfterSwap = !!(event.detail.elt && event.detail.elt.closest && event.detail.elt.closest(".analytics-members-pagination"));
    requestStartedAt = Date.now();
    if (holdTimer) { window.clearTimeout(holdTimer); holdTimer = null; }
    heldHTML = null;
    if (!membersBody.classList.contains("is-paginating")) {
      pendingHTML = membersBody.innerHTML;
      var previousHeight = membersBody.offsetHeight;
      membersBody.innerHTML = buildSkeleton();
      membersBody.style.height = Math.max(previousHeight, membersBody.scrollHeight) + "px";
      membersBody.style.overflow = "hidden";
      membersBody.classList.add("is-paginating");
    } else {
      membersBody.innerHTML = buildSkeleton();
    }
  });
  membersBody.addEventListener("htmx:afterSwap", function () {
    activeXhr = null;
    membersBody.classList.remove("is-searching");
    membersBody.setAttribute("aria-busy", "false");
    if (!membersBody.classList.contains("is-paginating")) return;
    pendingHTML = null;
    var remaining = MIN_SKELETON_MS - (Date.now() - requestStartedAt);
    if (remaining > 0) {
      heldHTML = membersBody.innerHTML;
      var locked = parseFloat(membersBody.style.height) || membersBody.scrollHeight;
      membersBody.innerHTML = buildSkeleton();
      membersBody.style.height = locked + "px";
      holdTimer = window.setTimeout(function () {
        holdTimer = null;
        if (heldHTML !== null) {
          membersBody.innerHTML = heldHTML;
          heldHTML = null;
        }
        releaseSkeleton();
      }, remaining);
      return;
    }
    releaseSkeleton();
  });
  function responseDetail(event, fallback) {
    var xhr = event && event.type === "htmx:responseError" && event.detail ? event.detail.xhr : null;
    if (!xhr) return fallback;
    try {
      var data = JSON.parse(xhr.responseText || "{}");
      return (data && data.detail) || fallback;
    } catch (err) {
      return fallback;
    }
  }
  function recover(event) {
    if (!event.detail || event.detail.target !== membersBody) return;
    activeXhr = null;
    membersBody.classList.remove("is-searching");
    membersBody.setAttribute("aria-busy", "false");
    if (holdTimer) { window.clearTimeout(holdTimer); holdTimer = null; }
    heldHTML = null;
    if (membersBody.classList.contains("is-paginating")) {
      membersBody.classList.remove("is-paginating");
      if (pendingHTML !== null) membersBody.innerHTML = pendingHTML;
      pendingHTML = null;
      membersBody.style.transition = "";
      membersBody.style.height = "";
      membersBody.style.overflow = "";
    }
    if (typeof window.AbuToast === "function") {
      window.AbuToast(responseDetail(event, "Could not load those members. Try again."), "error");
    }
  }
  document.body.addEventListener("htmx:responseError", recover);
  document.body.addEventListener("htmx:sendError", recover);
  document.body.addEventListener("htmx:timeout", recover);
})();
