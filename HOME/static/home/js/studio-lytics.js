(function () {
  "use strict";
  var root = document.querySelector("[data-studio-lytics]");
  var section = document.getElementById("studio-analytics");
  var panel = document.getElementById("studio-analytics-panel");
  if (!root || !section || !panel) return;
  var started = false;
  var loaded = "";

  function viewedAuthor() {
    var picker = panel.querySelector('select[name="author"]');
    return picker ? picker.value : root.getAttribute("data-own-author");
  }

  function sync() {
    if (section.hidden) return;
    if (!started) {
      started = true;
      document.body.dispatchEvent(new CustomEvent("studio:lytics"));
    }
    //  wait for the top panel so an admin's chosen author is known
    if (!panel.querySelector("[data-profile-analytics]")) return;
    var id = viewedAuthor();
    if (id && id !== loaded && window.AnalyticsAuthor) {
      loaded = id;
      window.AnalyticsAuthor.load(id);
    }
  }

  new MutationObserver(function () {
    sync();
    if (!section.hidden && window.AnalyticsCharts) window.AnalyticsCharts.redraw();
  }).observe(section, { attributes: true, attributeFilter: ["hidden"] });

  document.body.addEventListener("htmx:afterSwap", function (event) {
    if (event.detail && event.detail.target === panel) sync();
  });

  //  the range form has no action of its own: Enter must not reload the page
  root.addEventListener("submit", function (event) {
    if (event.target.id === "analytics-authors-form") event.preventDefault();
  });

  //  after htmx has bound its triggers on DOMContentLoaded
  document.addEventListener("DOMContentLoaded", function () {
    window.setTimeout(sync, 0);
  });
})();
