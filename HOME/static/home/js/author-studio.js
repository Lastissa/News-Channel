(function () {
  "use strict";

  var tabs = Array.prototype.slice.call(
    document.querySelectorAll("[data-studio-tab]")
  );
  var panels = Array.prototype.slice.call(
    document.querySelectorAll("[data-studio-panel]")
  );
  if (!tabs.length || !panels.length) return;

  function setActiveTab(name) {
    var previousName = tabs.find(function (tab) {
      return tab.getAttribute("aria-selected") === "true";
    });
    var scrollBeforeSwitch = window.pageYOffset || 0;
    tabs.forEach(function (tab) {
      var active = tab.dataset.studioTab === name;
      tab.classList.toggle("is-active", active);
      tab.setAttribute("aria-selected", active ? "true" : "false");
      tab.tabIndex = active ? 0 : -1;
    });
    panels.forEach(function (panel) {
      panel.hidden = panel.dataset.studioPanel !== name;
    });
    if (previousName && previousName.dataset.studioTab !== name) {
      window.requestAnimationFrame(function () {
        var maxScroll = Math.max(
          0,
          document.documentElement.scrollHeight - window.innerHeight
        );
        if (scrollBeforeSwitch <= maxScroll + 1) return;

        var tabList = document.getElementById("studio-tabs");
        if (!tabList) return;
        var header = document.getElementById("site-header");
        var headerHeight = header ? header.getBoundingClientRect().height : 0;
        var tabTop = tabList.getBoundingClientRect().top + (window.pageYOffset || 0);
        var reducedMotion = window.matchMedia &&
          window.matchMedia("(prefers-reduced-motion: reduce)").matches;
        window.scrollTo({
          top: Math.max(0, tabTop - headerHeight - 12),
          behavior: reducedMotion ? "auto" : "smooth"
        });
      });
    }
  }

  function updateAddress(name) {
    if (!window.history || !window.history.replaceState) return;
    var url = new URL(window.location.href);
    url.searchParams.set("tab", name);
    url.hash = name === "analytics" ? "studio-analytics" : "studio-overview";
    window.history.replaceState(null, "", url.toString());
  }

  tabs.forEach(function (tab, index) {
    tab.addEventListener("click", function (event) {
      var name = tab.dataset.studioTab;
      setActiveTab(name);
      updateAddress(name);
      if (name === "overview" || (name === "analytics" && window.htmx)) {
        event.preventDefault();
      }
    });

    tab.addEventListener("keydown", function (event) {
      if (event.key !== "ArrowLeft" && event.key !== "ArrowRight") return;
      event.preventDefault();
      var step = event.key === "ArrowRight" ? 1 : -1;
      var next = tabs[(index + step + tabs.length) % tabs.length];
      next.focus();
      next.click();
    });
  });

  function analyticsTarget(detail) {
    return detail && detail.target && detail.target.id === "studio-analytics-panel"
      ? detail.target
      : null;
  }

  function setAnalyticsRequestState(detail, failed) {
    var target = analyticsTarget(detail);
    if (!target) return;
    target.setAttribute("aria-busy", "false");
    var error = document.getElementById("studio-analytics-error");
    if (error) error.hidden = !failed;
  }

  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var target = analyticsTarget(event.detail);
    if (target) target.setAttribute("aria-busy", "true");
  });

  document.body.addEventListener("htmx:afterRequest", function (event) {
    setAnalyticsRequestState(
      event.detail,
      !(event.detail && event.detail.successful)
    );
  });

  document.body.addEventListener("htmx:sendError", function (event) {
    setAnalyticsRequestState(event.detail, true);
  });

  document.body.addEventListener("htmx:responseError", function (event) {
    setAnalyticsRequestState(event.detail, true);
  });
})();
