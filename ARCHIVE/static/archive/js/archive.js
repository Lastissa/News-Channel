(function () {
  "use strict";
  var shell = document.querySelector(".archive-shell");
  if (!shell) return;
  var MODAL_TIMEOUT_MS = 5000;
  var mainContent = document.getElementById("main-content");
  var overlayHost = document.querySelector("[data-archive-overlay]");
  var galleryEndpoint = shell.dataset.galleryEndpoint;
  var csrfToken = shell.dataset.csrf || "";
  var searchForm = document.querySelector("[data-archive-search-form]");
  var searchInput = document.querySelector("[data-archive-search]");
  var searchToggle = document.querySelector("[data-archive-search-toggle]");
  var kindInput = document.querySelector("[data-archive-kind]");
  var tabs = document.querySelectorAll("[data-archive-kind-btn]");
  var categorySelect = document.querySelector("[data-archive-category]");
  var uploaderSelect = document.querySelector("[data-archive-uploader]");
  var gridCategoryInput = document.querySelector("[data-archive-grid-category]");
  var gridUploaderInput = document.querySelector("[data-archive-grid-uploader]");
  var filtersForm = document.querySelector("[data-archive-filters-form]");
  var formKindInput = document.querySelector("[data-archive-form-kind]");
  var formDescrInput = document.querySelector("[data-archive-form-descr]");
  var lastOpener = null;
  function syncFilterCopies() {
    if (gridCategoryInput) gridCategoryInput.value = categorySelect ? categorySelect.value : "";
    if (gridUploaderInput) gridUploaderInput.value = uploaderSelect ? uploaderSelect.value : "";
    if (formKindInput) formKindInput.value = kindInput ? kindInput.value : "";
    if (formDescrInput) formDescrInput.value = searchInput ? searchInput.value : "";
  }
  function getCookie(name) {
    var match = document.cookie.match("(^|;)\\s*" + name + "\\s*=\\s*([^;]+)");
    return match ? decodeURIComponent(match.pop()) : "";
  }
  function csrf() {
    return csrfToken || getCookie("csrftoken");
  }
  var FOCUSABLE = 'a[href], button:not([disabled]), input:not([disabled]):not([type="hidden"]), select:not([disabled]), textarea:not([disabled]), [tabindex]:not([tabindex="-1"])';
  function trapTab(container, event) {
    if (event.key !== "Tab" || !container) return;
    var nodes = Array.prototype.filter.call(container.querySelectorAll(FOCUSABLE), function (node) {
      return node.offsetParent !== null || node === document.activeElement;
    });
    if (!nodes.length) return;
    var first = nodes[0];
    var last = nodes[nodes.length - 1];
    if (event.shiftKey && document.activeElement === first) { event.preventDefault(); last.focus(); }
    else if (!event.shiftKey && document.activeElement === last) { event.preventDefault(); first.focus(); }
  }
  function lockScroll(locked) {
    document.documentElement.classList.toggle("archive-locked", locked);
  }
  function extractDetail(rawText, genericMessage) {
    if (!rawText) return genericMessage;
    try {
      var data = JSON.parse(rawText);
      return data && data.detail ? data.detail : genericMessage;
    } catch (e) {
      return genericMessage;
    }
  }
  var toastHost = null;
  function toast(message, tone) {
    if (typeof window.AbuToast === "function") {
      window.AbuToast(message, tone);
      return;
    }
    if (!toastHost) {
      toastHost = document.createElement("div");
      toastHost.className = "site-toast-stack";
      toastHost.setAttribute("aria-live", "polite");
      document.body.appendChild(toastHost);
    }
    var node = document.createElement("div");
    node.className = "site-toast" + (tone === "error" ? " site-toast--error" : "");
    node.setAttribute("role", tone === "error" ? "alert" : "status");
    node.textContent = message;
    node.style.display = "block";
    node.style.opacity = "0";
    node.style.transform = "translateY(-6px)";
    toastHost.appendChild(node);
    requestAnimationFrame(function () {
      node.style.opacity = "1";
      node.style.transform = "translateY(0)";
    });
    window.setTimeout(function () {
      node.style.opacity = "0";
      node.style.transform = "translateY(-6px)";
      window.setTimeout(function () { node.remove(); }, 200);
    }, 5000);
  }
  function loadGrid(page) {
    var values = {
      page: page || 1,
      descr: searchInput ? searchInput.value : "",
      kind: kindInput ? kindInput.value : "",
      category: categorySelect ? categorySelect.value : "",
      uploader: uploaderSelect ? uploaderSelect.value : "",
    };
    syncFilterCopies();
    if (window.htmx && galleryEndpoint) {
      window.htmx.ajax("POST", galleryEndpoint, {
        target: "#archive-grid-shell",
        swap: "innerHTML",
        values: values,
        headers: { "X-CSRFToken": csrf() },
      });
    } else {
      var query = new URLSearchParams();
      if (values.descr) query.set("descr", values.descr);
      if (values.kind) query.set("kind", values.kind);
      if (values.category) query.set("category", values.category);
      if (values.uploader) query.set("uploader", values.uploader);
      if (values.page > 1) query.set("page", values.page);
      window.location.href = galleryEndpoint + (query.toString() ? "?" + query.toString() : "");
    }
  }
  function refreshGridToPage1() {
    loadGrid(1);
  }
  var gridShell = document.getElementById("archive-grid-shell");
  function buildGridSkeleton(count) {
    var card =
      '<article class="archive-card archive-skeleton-card" aria-hidden="true">' +
        '<div class="archive-card-media archive-skeleton-media"></div>' +
        '<div class="archive-card-body">' +
          '<div class="archive-skeleton-line"></div>' +
          '<div class="archive-skeleton-line is-short"></div>' +
          '<div class="archive-skeleton-actions"><div class="archive-skeleton-line"></div><div class="archive-skeleton-line"></div></div>' +
        '</div>' +
      '</article>';
    var cards = "";
    for (var i = 0; i < count; i++) cards += card;
    return '<div class="archive-grid archive-skeleton-grid">' + cards + '</div>';
  }
  function settleGridHeight() {
    var lockedHeight = parseFloat(gridShell.style.height) || gridShell.scrollHeight;
    var naturalHeight = gridShell.scrollHeight;
    var isShrinking = naturalHeight < lockedHeight;
    var duration = isShrinking ? 420 : 260;
    gridShell.style.transition = "height " + duration + "ms cubic-bezier(0.22, 1, 0.36, 1)";
    requestAnimationFrame(function () {
      gridShell.style.height = naturalHeight + "px";
      window.setTimeout(function () {
        gridShell.style.transition = "";
        gridShell.style.height = "";
        gridShell.style.overflow = "";
      }, duration);
    });
  }
  if (gridShell) {
    var pendingGridHTML = null;
    var activeXhr = null;
    var scrollAfterSwap = false;
    document.body.addEventListener("htmx:beforeRequest", function (event) {
      if (!event.detail || event.detail.target !== gridShell) return;
      if (activeXhr && activeXhr !== event.detail.xhr) { try { activeXhr.abort(); } catch (err) {  } }
      activeXhr = event.detail.xhr || null;
      if (event.target === searchInput) {
        gridShell.classList.add("is-searching");
        return;
      }
      scrollAfterSwap = !!(event.target.closest && event.target.closest("[data-archive-page-btn]"));
      if (!gridShell.classList.contains("is-paginating")) {
        pendingGridHTML = gridShell.innerHTML;
        gridShell.style.height = gridShell.offsetHeight + "px";
        gridShell.style.overflow = "hidden";
        gridShell.classList.add("is-paginating");
      }
      var pageSize = Math.min(parseInt(gridShell.dataset.archivePageSize, 10) || 6, 6);
      gridShell.innerHTML = buildGridSkeleton(pageSize);
    });
    gridShell.addEventListener("htmx:afterSwap", function () {
      activeXhr = null;
      gridShell.classList.remove("is-searching");
      syncFromGrid();
      sweepLoadedImages();
      if (!gridShell.classList.contains("is-paginating")) return;
      gridShell.classList.remove("is-paginating");
      pendingGridHTML = null;
      settleGridHeight();
      if (scrollAfterSwap) {
        scrollAfterSwap = false;
        var top = gridShell.getBoundingClientRect().top + window.pageYOffset - 140;
        if (top < window.pageYOffset) window.scrollTo({ top: Math.max(top, 0), behavior: "smooth" });
      }
    });
    function recoverFailedPage(event) {
      if (!event.detail || event.detail.target !== gridShell) return;
      activeXhr = null;
      gridShell.classList.remove("is-searching");
      if (!gridShell.classList.contains("is-paginating")) {
        toast(extractDetail(event.detail.xhr ? event.detail.xhr.responseText : "", "Could not load page."), "error");
        return;
      }
      gridShell.classList.remove("is-paginating");
      if (pendingGridHTML !== null) gridShell.innerHTML = pendingGridHTML;
      pendingGridHTML = null;
      gridShell.style.transition = "";
      gridShell.style.height = "";
      gridShell.style.overflow = "";
      var responseText = event.detail && event.detail.xhr ? event.detail.xhr.responseText : "";
      toast(extractDetail(responseText, "Could not load that page."), "error");
    }
    document.body.addEventListener("htmx:responseError", recoverFailedPage);
    document.body.addEventListener("htmx:sendError", recoverFailedPage);
    document.body.addEventListener("htmx:timeout", recoverFailedPage);
  }
  function sweepLoadedImages() {
    var imgs = document.querySelectorAll(".archive-card-media img:not(.is-loaded)");
    for (var i = 0; i < imgs.length; i++) {
      if (imgs[i].complete && imgs[i].naturalWidth > 0) imgs[i].classList.add("is-loaded");
    }
  }
  sweepLoadedImages();
  function syncFromGrid() {
    var meta = gridShell && gridShell.querySelector("[data-archive-meta]");
    if (!meta) return;
    var kind = meta.dataset.kind || "";
    var page = parseInt(meta.dataset.page, 10) || 1;
    var descr = meta.dataset.descr || "";
    var category = meta.dataset.category || "";
    var uploader = meta.dataset.uploader || "";
    if (kindInput) kindInput.value = kind;
    if (categorySelect) categorySelect.value = category;
    if (uploaderSelect) uploaderSelect.value = uploader;
    syncFilterCopies();
    for (var i = 0; i < tabs.length; i++) {
      var active = (tabs[i].dataset.archiveKindBtn || "") === kind;
      tabs[i].classList.toggle("is-active", active);
      if (active) tabs[i].setAttribute("aria-current", "true"); else tabs[i].removeAttribute("aria-current");
      tabs[i].setAttribute("href", tabHref(tabs[i].dataset.archiveKindBtn || "", descr, category, uploader));
    }
    var query = new URLSearchParams();
    if (descr) query.set("descr", descr);
    if (kind) query.set("kind", kind);
    if (category) query.set("category", category);
    if (uploader) query.set("uploader", uploader);
    if (page > 1) query.set("page", page);
    var qs = query.toString();
    try { window.history.replaceState(null, "", window.location.pathname + (qs ? "?" + qs : "")); } catch (err) {  }
  }
  function tabHref(kind, descr, category, uploader) {
    var query = new URLSearchParams();
    if (kind) query.set("kind", kind);
    if (descr) query.set("descr", descr);
    if (category) query.set("category", category);
    if (uploader) query.set("uploader", uploader);
    var qs = query.toString();
    return galleryEndpoint + (qs ? "?" + qs : "");
  }
  function bindFilterSelect(select) {
    if (!select) return;
    select.addEventListener("change", function () {
      syncFilterCopies();
      loadGrid(1);
    });
  }
  bindFilterSelect(categorySelect);
  bindFilterSelect(uploaderSelect);
  if (filtersForm) {
    filtersForm.addEventListener("submit", function (event) {
      if (!window.htmx) return;
      event.preventDefault();
      loadGrid(1);
    });
  }
  for (var t = 0; t < tabs.length; t++) {
    tabs[t].addEventListener("click", function (event) {
      if (!window.htmx || event.metaKey || event.ctrlKey || event.shiftKey || event.button) return;
      event.preventDefault();
      var kind = this.dataset.archiveKindBtn || "";
      if (kindInput && kindInput.value === kind) return;
      if (kindInput) kindInput.value = kind;
      loadGrid(1);
    });
  }
  function isNarrowArchive() {
    return !!(window.matchMedia && window.matchMedia("(max-width: 560px)").matches);
  }
  function setSearchOpen(open, focusInput) {
    if (!searchForm) return;
    searchForm.classList.toggle("is-open", open);
    if (searchToggle) searchToggle.setAttribute("aria-expanded", open ? "true" : "false");
    if (open && focusInput && searchInput) searchInput.focus();
  }
  if (searchForm && searchInput) {
    if (isNarrowArchive()) setSearchOpen(true, false);
    searchForm.addEventListener("submit", function (event) {
      if (!window.htmx) return;
      event.preventDefault();
      var isOpen = searchForm.classList.contains("is-open");
      if (!isOpen && !isNarrowArchive()) { setSearchOpen(true, true); return; }
      if (!searchInput.value.trim() && !isNarrowArchive()) { setSearchOpen(false); return; }
      loadGrid(1);
    });
    searchInput.addEventListener("keydown", function (event) {
      if (event.key !== "Escape") return;
      event.stopPropagation();
      if (searchInput.value) {
        searchInput.value = "";
        loadGrid(1);
      }
      setSearchOpen(false);
      if (searchToggle) searchToggle.focus();
    });
    document.addEventListener("keydown", function (event) {
      if (event.key !== "/" || event.metaKey || event.ctrlKey || event.altKey) return;
      var el = document.activeElement;
      var tag = el && el.tagName ? el.tagName.toLowerCase() : "";
      if (tag === "input" || tag === "textarea" || tag === "select" || (el && el.isContentEditable)) return;
      if (document.querySelector("[data-archive-modal]") || (viewer && !viewer.hidden)) return;
      event.preventDefault();
      setSearchOpen(true, true);
    });
  }
  var filterToggle = document.querySelector("[data-archive-filter-toggle]");
  var filterPanel = document.getElementById("archive-filter-panel");
  if (filterToggle && filterPanel) {
    var setFilterOpen = function (open) {
      filterPanel.classList.toggle("is-open", open);
      filterToggle.setAttribute("aria-expanded", open ? "true" : "false");
    };
    filterToggle.addEventListener("click", function () {
      setFilterOpen(!filterPanel.classList.contains("is-open"));
    });
    document.addEventListener("click", function (event) {
      if (!filterPanel.classList.contains("is-open")) return;
      if (filterPanel.contains(event.target) || filterToggle.contains(event.target)) return;
      setFilterOpen(false);
    });
    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape" || !filterPanel.classList.contains("is-open")) return;
      setFilterOpen(false);
      filterToggle.focus();
    });
  }
  document.addEventListener("click", function (event) {
    if (!event.target.closest("[data-archive-clear-search]")) return;
    if (searchInput) searchInput.value = "";
    loadGrid(1);
    setSearchOpen(false);
  });
  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var loadMoreBtn = event.target.closest && event.target.closest(".archive-manage-more");
    if (!loadMoreBtn) return;
    loadMoreBtn.disabled = true;
    loadMoreBtn.dataset.originalLabel = loadMoreBtn.textContent;
    loadMoreBtn.textContent = "Loading more...";
    loadMoreBtn.classList.add("is-loading");
  });
  function recoverLoadMoreButton(event) {
    var loadMoreBtn = event.target.closest && event.target.closest(".archive-manage-more");
    if (!loadMoreBtn) return;
    loadMoreBtn.disabled = false;
    loadMoreBtn.classList.remove("is-loading");
    loadMoreBtn.textContent = loadMoreBtn.dataset.originalLabel || "Load more";
    var responseText = event.type === "htmx:responseError" && event.detail && event.detail.xhr
      ? event.detail.xhr.responseText : "";
    toast(extractDetail(responseText, "Could not load more items."), "error");
  }
  document.body.addEventListener("htmx:responseError", recoverLoadMoreButton);
  document.body.addEventListener("htmx:sendError", recoverLoadMoreButton);
  document.body.addEventListener("htmx:timeout", recoverLoadMoreButton);
  var currentPreviewObjectUrl = null;
  function revokePreviewObjectUrl() {
    if (currentPreviewObjectUrl) {
      URL.revokeObjectURL(currentPreviewObjectUrl);
      currentPreviewObjectUrl = null;
    }
  }
  function previewMediaAndSize(form) {
    var img = form.querySelector("[data-archive-upload-preview-img]");
    var video = form.querySelector("[data-archive-upload-preview-video]");
    var media = video && !video.hidden ? video : (img && !img.hidden ? img : null);
    if (!media) return null;
    var natW =
      media.naturalWidth || media.videoWidth || parseInt(media.getAttribute("data-nat-w") || "0", 10) || 0;
    var natH =
      media.naturalHeight || media.videoHeight || parseInt(media.getAttribute("data-nat-h") || "0", 10) || 0;
    return { media: media, natW: natW, natH: natH };
  }
  function updateArchivePreviewSize(form) {
    if (!form) return;
    var info = previewMediaAndSize(form);
    var readout = form.querySelector("[data-archive-size-readout]");
    if (!info || !info.natW || !info.natH) {
      if (readout) readout.hidden = true;
      return;
    }
    var widthInput = form.querySelector("#archive-upload-width");
    var heightInput = form.querySelector("#archive-upload-height");
    var wrap = form.querySelector("[data-archive-upload-preview]");
    var requestedW = Math.max(0, parseInt(widthInput && widthInput.value, 10) || 0);
    var requestedH = Math.max(0, parseInt(heightInput && heightInput.value, 10) || 0);
    var outW = info.natW;
    var outH = info.natH;
    if (requestedW || requestedH) {
      var capW = requestedW || info.natW;
      var capH = requestedH || info.natH;
      var ratio = Math.min(capW / info.natW, capH / info.natH);
      if (ratio < 1) {
        outW = Math.round(info.natW * ratio);
        outH = Math.round(info.natH * ratio);
      }
    }
    if (outW < 1 || outH < 1) {
      if (readout) readout.hidden = true;
      return;
    }
    var maxW = wrap && wrap.clientWidth ? wrap.clientWidth : 320;
    var maxH = 220;
    var natFitH = Math.min(maxH, (maxW * info.natH) / info.natW);
    var natFitW = (natFitH * info.natW) / info.natH;
    var shrink = outW / info.natW;
    var dispW = Math.max(72, Math.round(natFitW * shrink));
    var dispH = Math.round((dispW * outH) / outW);
    info.media.style.width = dispW + "px";
    info.media.style.height = dispH + "px";
    if (readout) {
      if (requestedW || requestedH) {
        readout.textContent = "Archive size: " + outW + " \u00d7 " + outH + " px";
        readout.hidden = false;
      } else {
        readout.hidden = true;
      }
    }
  }
  function closeModal() {
    revokePreviewObjectUrl();
    if (!overlayHost) return;
    var layer = overlayHost.querySelector("[data-archive-modal]");
    var opener = lastOpener;
    lastOpener = null;
    function finish() {
      overlayHost.innerHTML = "";
      lockScroll(false);
      if (opener && document.body.contains(opener)) opener.focus();
    }
    if (!layer) { finish(); return; }
    layer.classList.add("is-closing");
    window.setTimeout(finish, 170);
  }
  document.body.addEventListener("htmx:afterSwap", function (event) {
    if (!overlayHost || event.detail.target !== overlayHost) return;
    if (!overlayHost.querySelector("[data-archive-modal]")) return;
    lockScroll(true);
    var manageForm = overlayHost.querySelector(".archive-manage-filters");
    if (manageForm) syncManageClear(manageForm);
    var first = overlayHost.querySelector('input:not([type="hidden"]):not([type="file"]), select, button[data-archive-modal-close]');
    var fileInput = overlayHost.querySelector("[data-archive-upload-file]");
    var target = fileInput || first;
    if (target) target.focus({ preventScroll: true });
  });
  document.addEventListener("click", function (event) {
    var opener = event.target.closest("[data-archive-add-btn], [data-archive-manage-btn]");
    if (opener) lastOpener = opener;
  });
  document.addEventListener("dragover", function (event) {
    var zone = event.target.closest && event.target.closest("[data-archive-dropzone]");
    if (zone) zone.classList.add("is-dragover");
  });
  ["dragleave", "drop"].forEach(function (name) {
    document.addEventListener(name, function (event) {
      var zone = event.target.closest && event.target.closest("[data-archive-dropzone]");
      if (zone) zone.classList.remove("is-dragover");
    });
  });
  document.addEventListener("change", function (event) {
    var fileInput = event.target;
    if (!fileInput.matches || !fileInput.matches("[data-archive-upload-file]")) return;
    var form = fileInput.closest("[data-archive-upload-form]");
    if (!form) return;
    var previewWrap = form.querySelector("[data-archive-upload-preview]");
    var previewImg = form.querySelector("[data-archive-upload-preview-img]");
    var previewVideo = form.querySelector("[data-archive-upload-preview-video]");
    var previewFile = form.querySelector("[data-archive-upload-preview-file]");
    var previewFilename = form.querySelector("[data-archive-upload-preview-filename]");
    var widthInput = form.querySelector("#archive-upload-width");
    var heightInput = form.querySelector("#archive-upload-height");
    var imageOnlyFields = form.querySelectorAll("[data-archive-image-only]");
    var resizableFields = form.querySelectorAll("[data-archive-resizable]");
    var videoOnlyNotes = form.querySelectorAll("[data-archive-video-only]");
    function setGroup(nodes, visible) {
      for (var n = 0; n < nodes.length; n++) nodes[n].style.display = visible ? "" : "none";
    }
    function hidePreviews() {
      if (previewImg) {
        previewImg.hidden = true;
        previewImg.removeAttribute("src");
        previewImg.style.width = "";
        previewImg.style.height = "";
        previewImg.removeAttribute("data-nat-w");
        previewImg.removeAttribute("data-nat-h");
      }
      if (previewVideo) {
        try { previewVideo.pause(); } catch (err) {  }
        previewVideo.hidden = true;
        previewVideo.removeAttribute("src");
        previewVideo.style.width = "";
        previewVideo.style.height = "";
      }
      if (previewFile) previewFile.hidden = true;
      var sizeReadout = form.querySelector("[data-archive-size-readout]");
      if (sizeReadout) sizeReadout.hidden = true;
    }
    revokePreviewObjectUrl();
    var file = fileInput.files && fileInput.files[0];
    if (!file) {
      if (previewWrap) previewWrap.hidden = true;
      hidePreviews();
      setGroup(imageOnlyFields, true);
      setGroup(resizableFields, true);
      setGroup(videoOnlyNotes, false);
      return;
    }
    var type = (file.type || "").toLowerCase();
    var isImage = type.indexOf("image/") === 0;
    var isVideo = type.indexOf("video/") === 0 || /\.(mp4|mov)$/i.test(file.name);
    setGroup(imageOnlyFields, isImage);
    setGroup(resizableFields, isImage || isVideo);
    setGroup(videoOnlyNotes, isVideo);
    hidePreviews();
    if (isImage) {
      currentPreviewObjectUrl = URL.createObjectURL(file);
      if (previewImg) { previewImg.src = currentPreviewObjectUrl; previewImg.hidden = false; }
      if (previewWrap) previewWrap.hidden = false;
      var probe = new Image();
      probe.onload = function () {
        if (widthInput && !widthInput.value) widthInput.value = probe.naturalWidth;
        if (heightInput && !heightInput.value) heightInput.value = probe.naturalHeight;
        if (previewImg) {
          previewImg.setAttribute("data-nat-w", probe.naturalWidth);
          previewImg.setAttribute("data-nat-h", probe.naturalHeight);
        }
        updateArchivePreviewSize(form);
      };
      probe.src = currentPreviewObjectUrl;
      return;
    }
    if (widthInput) widthInput.value = "";
    if (heightInput) heightInput.value = "";
    if (isVideo) {
      currentPreviewObjectUrl = URL.createObjectURL(file);
      if (previewVideo) {
        previewVideo.src = currentPreviewObjectUrl;
        previewVideo.hidden = false;
        previewVideo.onloadedmetadata = function () {
          if (previewVideo.videoWidth) {
            previewVideo.setAttribute("data-nat-w", previewVideo.videoWidth);
            previewVideo.setAttribute("data-nat-h", previewVideo.videoHeight);
          }
          updateArchivePreviewSize(form);
        };
      }
      if (previewWrap) previewWrap.hidden = false;
      updateArchivePreviewSize(form);
    } else {
      if (previewFile) previewFile.hidden = false;
      if (previewFilename) previewFilename.textContent = file.name;
      if (previewWrap) previewWrap.hidden = false;
    }
  });
  document.addEventListener("input", function (event) {
    var input = event.target;
    if (!input || !input.id) return;
    if (input.id !== "archive-upload-width" && input.id !== "archive-upload-height") return;
    var form = input.closest("[data-archive-upload-form]");
    if (form) updateArchivePreviewSize(form);
  });
  function bindOpenWatchdog(btn) {
    if (!btn || !overlayHost || !mainContent) return;
    var watchdogTimer = null;
    var pendingXhr = null;
    btn.addEventListener("htmx:beforeRequest", function (event) {
      pendingXhr = event.detail && event.detail.xhr;
      mainContent.classList.add("archive-page-blur");
      watchdogTimer = window.setTimeout(function () {
        watchdogTimer = null;
        if (pendingXhr) { try { pendingXhr.abort(); } catch (err) {  } }
        pendingXhr = null;
        mainContent.classList.remove("archive-page-blur");
        toast("Timeout, please try again.", "error");
      }, MODAL_TIMEOUT_MS);
    });
    btn.addEventListener("htmx:afterRequest", function (event) {
      pendingXhr = null;
      if (watchdogTimer) { window.clearTimeout(watchdogTimer); watchdogTimer = null; }
      mainContent.classList.remove("archive-page-blur");
      var status = event.detail && event.detail.xhr ? event.detail.xhr.status : 0;
      if (!event.detail.successful && status !== 0) {
        var responseText = event.detail.xhr ? event.detail.xhr.responseText : "";
        toast(extractDetail(responseText, "Could not open the popup."), "error");
      }
    });
  }
  bindOpenWatchdog(document.querySelector("[data-archive-add-btn]"));
  bindOpenWatchdog(document.querySelector("[data-archive-manage-btn]"));
  document.addEventListener("click", function (event) {
    if (event.target.closest("[data-archive-modal-close]")) closeModal();
  });
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && viewer && !viewer.hidden) { closeViewer(); return; }
    if (event.key === "Escape" && preview && !preview.hidden) { closePreview(); return; }
    if (event.key === "Escape" && overlayHost && overlayHost.querySelector("[data-archive-modal]")) { closeModal(); return; }
    var layer = overlayHost && overlayHost.querySelector("[data-archive-modal] [role='dialog']");
    if (layer) trapTab(layer, event);
  });
  var viewer = document.querySelector("[data-archive-viewer]");
  var viewerIndex = -1;
  var viewerOpener = null;
  var touchStartX = null;
  function viewerItems() {
    return gridShell ? Array.prototype.slice.call(gridShell.querySelectorAll("[data-archive-open]")) : [];
  }
  function fillViewer(index) {
    var items = viewerItems();
    var item = items[index];
    if (!item || !viewer) return;
    viewerIndex = index;
    var d = item.dataset;
    var stage = viewer.querySelector(".archive-viewer-stage");
    var img = viewer.querySelector("[data-viewer-img]");
    stage.classList.add("is-loading");
    img.onload = function () { stage.classList.remove("is-loading"); };
    img.onerror = function () { img.onerror = null; img.src = "/static/404.jpg"; stage.classList.remove("is-loading"); };
    img.alt = d.title || "";
    img.src = d.viewSrc;
    if (img.complete && img.naturalWidth > 0) stage.classList.remove("is-loading");
    viewer.querySelector("[data-viewer-title]").textContent = d.title || "";
    viewer.querySelector("[data-viewer-dims]").textContent = (d.width && d.height && d.width !== "0") ? d.width + " \u00d7 " + d.height + " px" : "Unknown";
    viewer.querySelector("[data-viewer-quality]").textContent = d.quality || "";
    viewer.querySelector("[data-viewer-uploader]").textContent = d.uploader || "";
    viewer.querySelector("[data-viewer-date]").textContent = d.date || "";
    viewer.querySelector("[data-viewer-download]").setAttribute("href", d.download || d.viewSrc);
    viewer.querySelector("[data-viewer-copy]").dataset.shareUrl = d.copy || "";
    viewer.classList.toggle("is-single", items.length < 2);
    [index - 1, index + 1].forEach(function (n) {
      if (items[n]) { var warm = new Image(); warm.src = items[n].dataset.viewSrc; }
    });
  }
  function openViewer(index, opener) {
    if (!viewer) return;
    viewerOpener = opener || null;
    viewer.classList.remove("is-closing");
    viewer.hidden = false;
    lockScroll(true);
    fillViewer(index);
    var closeBtn = viewer.querySelector(".archive-viewer-close");
    if (closeBtn) closeBtn.focus({ preventScroll: true });
  }
  function closeViewer() {
    if (!viewer || viewer.hidden) return;
    viewer.classList.add("is-closing");
    window.setTimeout(function () {
      viewer.hidden = true;
      viewer.classList.remove("is-closing");
      viewer.querySelector("[data-viewer-img]").removeAttribute("src");
      if (!(overlayHost && overlayHost.querySelector("[data-archive-modal]"))) lockScroll(false);
      if (viewerOpener && document.body.contains(viewerOpener)) viewerOpener.focus({ preventScroll: true });
      viewerOpener = null;
    }, 180);
  }
  function stepViewer(delta) {
    var items = viewerItems();
    if (items.length < 2) return;
    fillViewer((viewerIndex + delta + items.length) % items.length);
  }
  if (viewer) {
    document.addEventListener("click", function (event) {
      var open = event.target.closest("[data-archive-open]");
      if (open) {
        event.preventDefault();
        openViewer(viewerItems().indexOf(open), open);
        return;
      }
      if (viewer.hidden) return;
      if (event.target.closest("[data-archive-viewer-close]")) closeViewer();
      else if (event.target.closest("[data-viewer-prev]")) stepViewer(-1);
      else if (event.target.closest("[data-viewer-next]")) stepViewer(1);
    });
    document.addEventListener("keydown", function (event) {
      if (viewer.hidden) return;
      if (event.key === "ArrowLeft") { event.preventDefault(); stepViewer(-1); }
      else if (event.key === "ArrowRight") { event.preventDefault(); stepViewer(1); }
      else trapTab(viewer.querySelector(".archive-viewer-body"), event);
    });
    viewer.addEventListener("touchstart", function (event) {
      touchStartX = event.touches.length === 1 ? event.touches[0].clientX : null;
    }, { passive: true });
    viewer.addEventListener("touchend", function (event) {
      if (touchStartX === null) return;
      var dx = event.changedTouches[0].clientX - touchStartX;
      touchStartX = null;
      if (Math.abs(dx) > 60) stepViewer(dx < 0 ? 1 : -1);
    }, { passive: true });
  }
  var preview = document.querySelector("[data-archive-preview]");
  var previewOpener = null;
  var PREVIEW_KIND_LABEL = { document: "Document", audio: "Audio", video: "Video" };
  function clearPreviewSources() {
    if (!preview) return;
    var frame = preview.querySelector("[data-preview-frame]");
    var audio = preview.querySelector("[data-preview-audio]");
    var video = preview.querySelector("[data-preview-video]");
    if (frame) { frame.removeAttribute("src"); frame.hidden = true; }
    if (audio) { try { audio.pause(); } catch (err) {  } audio.removeAttribute("src"); audio.hidden = true; }
    if (video) { try { video.pause(); } catch (err) {  } video.removeAttribute("src"); video.hidden = true; }
  }
  function openPreview(opener) {
    if (!preview) return;
    var d = opener.dataset;
    var kind = d.previewKind || "document";
    previewOpener = opener;
    preview.querySelector("[data-preview-title]").textContent = d.previewTitle || "";
    preview.querySelector("[data-preview-kind-label]").textContent = PREVIEW_KIND_LABEL[kind] || "File";
    preview.querySelector("[data-preview-meta]").textContent = [d.previewFilename, d.previewSize].filter(Boolean).join(" \u00b7 ");
    var download = preview.querySelector("[data-preview-download]");
    if (download) {
      download.setAttribute("href", d.previewDownload || d.previewUrl || "#");
      if (d.previewFilename) download.setAttribute("download", d.previewFilename);
    }
    clearPreviewSources();
    if (kind === "audio") {
      var audio = preview.querySelector("[data-preview-audio]");
      if (audio) { audio.setAttribute("src", d.previewUrl || ""); audio.hidden = false; }
    } else if (kind === "video") {
      var video = preview.querySelector("[data-preview-video]");
      if (video) { video.setAttribute("src", d.previewUrl || ""); video.hidden = false; }
    } else {
      var frame = preview.querySelector("[data-preview-frame]");
      if (frame) { frame.setAttribute("src", d.previewUrl || ""); frame.hidden = false; }
    }
    preview.classList.remove("is-closing");
    preview.hidden = false;
    lockScroll(true);
    var closeBtn = preview.querySelector(".archive-preview-close");
    if (closeBtn) closeBtn.focus({ preventScroll: true });
  }
  function closePreview() {
    if (!preview || preview.hidden) return;
    preview.classList.add("is-closing");
    window.setTimeout(function () {
      preview.hidden = true;
      preview.classList.remove("is-closing");
      clearPreviewSources();
      if (!(overlayHost && overlayHost.querySelector("[data-archive-modal]"))) lockScroll(false);
      if (previewOpener && document.body.contains(previewOpener)) previewOpener.focus({ preventScroll: true });
      previewOpener = null;
    }, 180);
  }
  if (preview) {
    document.addEventListener("click", function (event) {
      var opener = event.target.closest("[data-archive-file-open]");
      if (!opener) {
        var tile = event.target.closest(".archive-card-media-file:not(.archive-card-media-video)");
        var card = tile && tile.closest(".archive-card");
        if (card) opener = card.querySelector("[data-archive-file-open]");
      }
      if (opener) {
        event.preventDefault();
        openPreview(opener);
        return;
      }
      if (preview.hidden) return;
      if (event.target.closest("[data-archive-preview-close]")) closePreview();
    });
    document.addEventListener("keydown", function (event) {
      if (preview.hidden) return;
      if (event.key === "Escape") { closePreview(); return; }
      trapTab(preview.querySelector(".archive-preview-body"), event);
    });
  }
  function syncArchiveVideo(video) {
    var tile = video.closest(".archive-videotile");
    if (!tile) return;
    tile.classList.toggle("is-paused", video.paused);
    var btn = tile.querySelector("[data-archive-video-toggle]");
    if (btn) btn.setAttribute("aria-label", video.paused ? "Play video" : "Pause video");
  }
  function loadArchiveVideo(video) {
    if (!video || video.getAttribute("src")) return;
    var src = video.getAttribute("data-src");
    if (!src) return;
    video.setAttribute("src", src);
    video.load();
  }
  document.addEventListener("click", function (event) {
    var btn = event.target.closest && event.target.closest("[data-archive-video-toggle]");
    if (!btn) return;
    var tile = btn.closest(".archive-videotile");
    var video = tile && tile.querySelector("video");
    if (!video) return;
    event.preventDefault();
    if (video.paused) {
      loadArchiveVideo(video);
      var played = video.play();
      if (played && played.catch) played.catch(function () {  });
    } else {
      video.pause();
    }
  });
  document.addEventListener("play", function (event) {
    if (event.target && event.target.tagName === "VIDEO" && event.target.closest(".archive-videotile")) {
      syncArchiveVideo(event.target);
    }
  }, true);
  document.addEventListener("pause", function (event) {
    if (event.target && event.target.tagName === "VIDEO" && event.target.closest(".archive-videotile")) {
      syncArchiveVideo(event.target);
    }
  }, true);
  document.body.addEventListener("archive:refresh", function () {
    refreshGridToPage1();
  });
  function syncManageClear(form) {
    var clear = form.querySelector("[data-archive-manage-clear]");
    if (!clear) return;
    var descr = form.querySelector('input[name="descr"]');
    var date = form.querySelector('input[name="date"]');
    var hasValue = (descr && descr.value.trim()) || (date && date.value);
    clear.hidden = !hasValue;
  }
  document.body.addEventListener("input", function (event) {
    var form = event.target.closest && event.target.closest(".archive-manage-filters");
    if (form) syncManageClear(form);
  });
  document.body.addEventListener("click", function (event) {
    var clear = event.target.closest("[data-archive-manage-clear]");
    if (!clear) return;
    var form = clear.closest(".archive-manage-filters");
    if (!form) return;
    var descr = form.querySelector('input[name="descr"]');
    var date = form.querySelector('input[name="date"]');
    if (descr) descr.value = "";
    if (date) date.value = "";
    syncManageClear(form);
    if (form.requestSubmit) form.requestSubmit();
    else form.dispatchEvent(new Event("submit", { bubbles: true, cancelable: true }));
  });
  function showUploadProgress(container) {
    var bar = container && container.querySelector("[data-archive-upload-progress]");
    if (!bar) return null;
    bar.hidden = false;
    var fill = bar.querySelector("[data-archive-upload-progress-fill]");
    if (fill) fill.style.width = "0%";
    return fill;
  }
  function hideUploadProgress(container) {
    var bar = container && container.querySelector("[data-archive-upload-progress]");
    if (!bar) return;
    bar.hidden = true;
    var fill = bar.querySelector("[data-archive-upload-progress-fill]");
    if (fill) fill.style.width = "0%";
  }
  function archiveFileSizeError(form) {
    var input = form.querySelector("[data-archive-upload-file]");
    var file = input && input.files && input.files[0];
    if (!file || !file.size) return "";
    var type = (file.type || "").toLowerCase();
    var isImage = type.indexOf("image/") === 0;
    var isVideo = type.indexOf("video/") === 0 || /\.(mp4|mov)$/i.test(file.name);
    var cap = isImage ? form.dataset.imageMaxMb : (isVideo ? form.dataset.videoMaxMb : form.dataset.fileMaxMb);
    var limitMb = parseFloat(cap || "");
    if (!limitMb || file.size <= limitMb * 1024 * 1024) return "";
    var sizeMb = (file.size / (1024 * 1024)).toFixed(1);
    var kind = isVideo ? "Videos" : "Files";
    return kind + " are limited to " + limitMb + "MB. This " + (isVideo ? "video" : "file") + " is " + sizeMb + "MB.";
  }
  document.addEventListener("submit", function (event) {
    var form = event.target;
    if (!form.matches || !form.matches("[data-archive-upload-form]")) return;
    event.preventDefault();
    if (form.dataset.submitting === "true") return;
    var sizeError = archiveFileSizeError(form);
    if (sizeError) {
      var sizeErrorNode = form.parentElement.querySelector("[data-archive-upload-error]");
      if (sizeErrorNode) { sizeErrorNode.textContent = sizeError; sizeErrorNode.hidden = false; }
      return;
    }
    form.dataset.submitting = "true";
    var endpoint = form.dataset.endpoint;
    var errorNode = form.parentElement.querySelector("[data-archive-upload-error]");
    var submitBtn = form.querySelector("[data-archive-upload-submit]");
    if (errorNode) { errorNode.hidden = true; errorNode.textContent = ""; }
    if (submitBtn) { submitBtn.disabled = true; submitBtn.textContent = "Uploading..."; }
    var progressFill = showUploadProgress(form);
    function finishSubmit() {
      form.dataset.submitting = "false";
      if (submitBtn) { submitBtn.disabled = false; submitBtn.textContent = "Upload"; }
      hideUploadProgress(form);
    }
    var xhr = new XMLHttpRequest();
    xhr.open("POST", endpoint, true);
    xhr.setRequestHeader("X-CSRFToken", getCookie("csrftoken"));
    xhr.setRequestHeader("X-Requested-With", "XMLHttpRequest");
    xhr.setRequestHeader("Accept", "application/json");
    xhr.upload.addEventListener("progress", function (progressEvent) {
      if (progressFill && progressEvent.lengthComputable) {
        progressFill.style.width = ((progressEvent.loaded / progressEvent.total) * 100) + "%";
      }
    });
    xhr.addEventListener("load", function () {
      var contentType = xhr.getResponseHeader("Content-Type") || "";
      var payload = null;
      var valid = /(?:^|\/|\+)json\b/i.test(contentType);
      if (valid) {
        try {
          payload = JSON.parse(xhr.responseText);
          valid = !!payload && typeof payload === "object" && !Array.isArray(payload);
        } catch (e) {
          valid = false;
        }
      }
      var expectedUrl = new URL(endpoint, window.location.href);
      var responseUrl = xhr.responseURL ? new URL(xhr.responseURL, window.location.href) : expectedUrl;
      var redirected = responseUrl.origin !== expectedUrl.origin || responseUrl.pathname !== expectedUrl.pathname;
      var ok = xhr.status >= 200 && xhr.status < 300 && valid && !redirected && payload.valid === true;
      finishSubmit();
      if (!ok) {
        var message = payload && payload.detail
          ? payload.detail
          : (redirected
              ? "The request was redirected instead of returning upload data. Refresh and try again."
              : "The server returned an invalid upload response. Please try again.");
        if (errorNode) { errorNode.textContent = message; errorNode.hidden = false; }
        else toast(message, "error");
        return;
      }
      closeModal();
      toast(payload.detail);
      refreshGridToPage1();
    });
    xhr.addEventListener("error", function () {
      finishSubmit();
      if (errorNode) { errorNode.textContent = "Network error. Nothing was uploaded."; errorNode.hidden = false; }
    });
    xhr.addEventListener("abort", finishSubmit);
    xhr.send(new FormData(form));
  });
  document.body.addEventListener("htmx:beforeRequest", function (event) {
    var form = event.target.matches && event.target.matches(".archive-manage-row-form") ? event.target : null;
    if (!form) return;
    var btn = form.querySelector("button[type='submit']");
    if (btn) {
      btn.disabled = true;
      btn.dataset.originalLabel = btn.textContent;
      btn.textContent = "Saving...";
    }
    showUploadProgress(form);
  });
  document.body.addEventListener("htmx:xhr:progress", function (event) {
    var form = event.target.matches && event.target.matches(".archive-manage-row-form") ? event.target : null;
    if (!form) return;
    var fill = form.querySelector("[data-archive-upload-progress-fill]");
    if (fill && event.detail && event.detail.lengthComputable) {
      fill.style.width = ((event.detail.loaded / event.detail.total) * 100) + "%";
    }
  });
  document.body.addEventListener("htmx:afterRequest", function (event) {
    var form = event.target.matches && event.target.matches(".archive-manage-row-form") ? event.target : null;
    if (!form) return;
    if (event.detail && event.detail.successful) return;
    var btn = form.querySelector("button[type='submit']");
    if (btn) {
      btn.disabled = false;
      btn.textContent = btn.dataset.originalLabel || "Save";
    }
    hideUploadProgress(form);
    var responseText = event.detail && event.detail.xhr ? event.detail.xhr.responseText : "";
    toast(extractDetail(responseText, "Could not save. Please try again."), "error");
  });
  function syncStudio() {
    var studio = document.querySelector("[data-studio]");
    if (!studio) return;
    var editing = !!studio.querySelector("[data-studio-editor]");
    studio.classList.toggle("is-editing", editing);
    if (!editing) {
      studio.querySelectorAll(".studio-tile.is-selected").forEach(function (t) { t.classList.remove("is-selected"); });
    }
  }
  document.body.addEventListener("htmx:afterSettle", syncStudio);
  document.body.addEventListener("htmx:oobAfterSwap", syncStudio);
  document.body.addEventListener("click", function (event) {
    var tile = event.target.closest && event.target.closest("[data-studio-tile]");
    if (tile) {
      var studio = tile.closest("[data-studio]");
      if (studio) studio.querySelectorAll(".studio-tile.is-selected").forEach(function (t) { t.classList.remove("is-selected"); });
      tile.classList.add("is-selected");
      return;
    }
    var back = event.target.closest && event.target.closest("[data-studio-back]");
    if (back) {
      var host = back.closest("[data-studio]");
      if (host) host.classList.remove("is-editing");
      return;
    }
    var keep = event.target.closest && event.target.closest("[data-studio-keep-public]");
    if (keep) {
      var form = keep.closest("form");
      var pub = form && form.querySelector('input[name="visibility"][value="public"]');
      if (pub) pub.checked = true;
      var warning = keep.closest("[data-studio-warning]");
      if (warning) warning.remove();
    }
  });
  document.body.addEventListener("input", function (event) {
    var alt = event.target.closest && event.target.closest("[data-studio-alt]");
    if (!alt) return;
    var counter = alt.closest("form").querySelector("[data-studio-count]");
    if (counter) counter.textContent = alt.value.length;
  });
  document.body.addEventListener("change", function (event) {
    var input = event.target.closest && event.target.closest("[data-studio-file]");
    if (!input) return;
    var label = input.closest("form").querySelector("[data-studio-file-name]");
    var zone = input.closest("form").querySelector(".studio-drop");
    var picked = input.files && input.files[0];
    if (label && picked) label.textContent = picked.name;
    if (zone) zone.classList.toggle("has-file", !!picked);
  });
})();
