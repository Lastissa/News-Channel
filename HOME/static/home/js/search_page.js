(function () {
  var pageForm = document.querySelector(".search-page-form");
  var pageInput = document.getElementById("search-page-input");
  var hidden = document.getElementById("search-scope-hidden");
  var sortHidden = document.getElementById("search-sort-hidden");
  if (!pageForm || !pageInput || !window.htmx) return;
  var navInput = document.getElementById("search-input");
  var navForm = navInput && navInput.closest("form");
  if (navForm) {
    navForm.addEventListener("submit", function (event) {
      var words = navInput.value.trim();
      if (!words) return;
      event.preventDefault();
      pageInput.value = words;
      window.htmx.trigger(pageForm, "submit");
    });
  }
  pageInput.addEventListener("input", function () {
    if (navInput) navInput.value = pageInput.value;
  });
  function currentScopes() {
    return Array.prototype.slice.call(document.querySelectorAll("[data-scope-option]:checked")).map(function (el) {
      return el.value;
    });
  }
  function syncScopeHidden() {
    if (!hidden) return;
    var scopes = currentScopes();
    if (scopes.indexOf("headline") !== -1 && scopes.indexOf("content") !== -1) {
      hidden.value = "all";
    } else if (scopes.indexOf("content") !== -1) {
      hidden.value = "content";
    } else {
      hidden.value = "headline";
    }
  }
  function syncSortHidden() {
    if (!sortHidden) return;
    var checked = document.querySelector("[data-sort-option]:checked");
    sortHidden.value = checked ? checked.value : "newest";
  }
  function triggerSearch() {
    var words = pageInput.value.trim();
    if (!words) return;
    window.htmx.trigger(pageForm, "submit");
  }
  document.addEventListener("change", function (event) {
    var target = event.target;
    if (target && target.matches("[data-scope-option]")) {
      if (!currentScopes().length) {
        target.checked = true;
      }
      syncScopeHidden();
      triggerSearch();
      return;
    }
    if (target && target.matches("[data-sort-option]")) {
      syncSortHidden();
      triggerSearch();
    }
  });
})();
