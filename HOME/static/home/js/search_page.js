/* Search page: a search made here never reloads the page.
   - The page form already asks the server with htmx (see search.html).
   - The search box in the site header would normally leave for a new page, so
     on this page it hands its words to the page form instead.
   - The filter controls keep the hidden scope/sort fields in step, so the next
     search keeps the filter the reader picked. */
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

  //  Keep both boxes showing the same words.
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
      // Keep at least one scope selected.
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
