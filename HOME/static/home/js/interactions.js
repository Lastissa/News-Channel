(function () {
  /* ---------- helpers ---------- */
  function getCookie(name) {
    var match = document.cookie.match("(^|;)\\s*" + name + "\\s*=\\s*([^;]+)");
    return match ? decodeURIComponent(match.pop()) : "";
  }

  /* Reads the `detail` key out of a JSON response body, whatever the status
     code was. Falls back to genericMessage if the body isn't JSON or has no
     detail key, so a non-JSON error (e.g. a raw HTML 500 page) never crashes
     the handler -- it just shows something reasonable instead. */
  function extractDetail(rawText, genericMessage) {
    if (!rawText) return genericMessage;
    try {
      var data = JSON.parse(rawText);
      return (data && data.detail) ? data.detail : genericMessage;
    } catch (e) {
      return genericMessage;
    }
  }

  function readJsonResponse(response) {
    return response.text().then(function (text) {
      var contentType = response.headers.get("Content-Type") || "";
      var payload;
      var valid = false;
      var detail = response.redirected
        ? "The request was redirected instead of returning data. Refresh and try again."
        : "The server returned an invalid response. Please try again.";

      if (!/(?:^|\/|\+)json\b/i.test(contentType) || response.redirected) {
        payload = { detail: detail };
      } else {
        try {
          payload = JSON.parse(text);
          valid = !!payload && typeof payload === "object" && !Array.isArray(payload);
        } catch (e) {
          payload = null;
        }
      }

      if (!valid) payload = { detail: detail };
      return {
        ok: response.ok && valid,
        status: response.status,
        text: valid ? text : JSON.stringify(payload),
        data: payload,
        payload: payload,
      };
    });
  }

  /* Shared by the staff-record and profile blocks further down: write one line
     of inline feedback, and post a url-encoded form with the CSRF token. */
  function say(node, message, isError) {
    if (!node) return;
    node.textContent = message;
    node.classList.toggle("is-error", !!isError);
  }

  function post(endpoint, payload) {
    var body = new URLSearchParams();
    Object.keys(payload || {}).forEach(function (key) {
      body.append(key, payload[key]);
    });

    return fetch(endpoint, {
      method: "POST",
      headers: {
        "X-CSRFToken": getCookie("csrftoken"),
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json",
        "Content-Type": "application/x-www-form-urlencoded",
      },
      credentials: "same-origin",
      body: body.toString(),
    }).then(function (response) {
      return readJsonResponse(response).then(function (result) {
        return { ok: result.ok, data: result.data };
      });
    });
  }

  var toastHost = null;         /* up toasts: top-right stack with icon/close */
  var bottomToastHost = null;   /* quiet toasts: bottom pill that fades out */
  var topToastHost = null;      /* same quiet pill, pinned to the top edge */

  /* Keep each stack short: a burst of messages must never cover the page.
     The newest two stay; older ones are removed immediately. */
  var MAX_TOASTS = 2;

  function trimToastStack(host, selector) {
    if (!host) return;
    var nodes = host.querySelectorAll(selector);
    var allowed = MAX_TOASTS - 1; /* leave room for the toast about to be added */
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

  /* All site notices use the same accessible, dismissible toast stack. */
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

  /* The quiet "bottom toast": an Android/iOS-style pill that sits at the
     bottom of the screen with small padding and simply fades out. It is
     meant for notices that don't need to scream (success / info). It takes
     (message, tone, placement, durationMs). placement may be "top" or
     "bottom"; for backward compatibility a numeric 3rd arg is treated as
     duration. durationMs overrides the default timing when provided. */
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
  /* Plain name too, so swapping the function name on a call site stays a
     one-word change (login.html and auth-gate.js use this one). */
  window.bottomtoast = bottomToast;

  /* A 401 means the visitor is signed out. Instead of an error toast, open the
     create account / sign in popup (auth-gate.js). kind picks the wording. */
  function openAuthGate(kind, fallbackMessage) {
    if (window.AbuAuthGate) {
      window.AbuAuthGate.open(kind);
    } else {
      toast(fallbackMessage, "error");
    }
  }

  document.addEventListener("DOMContentLoaded", function () {
    var messageNodes = document.querySelectorAll(".django-message");
    if (!messageNodes.length) return;

    messageNodes.forEach(function (node) {
      var text = (node.textContent || "").trim();
      if (!text) return;
      var classes = node.className ? node.className.split(" ") : [];
      var tone = classes.indexOf("error") !== -1 || classes.indexOf("danger") !== -1 ? "error" : "success";
      bottomToast(text, tone, classes.indexOf("story-edited") !== -1 ? "top" : "bottom");
    });
  });

  document.addEventListener("submit", function (event) {
    var form = event.target.closest("[data-story-report-form]");
    if (!form || form.dataset.pending === "true") return;
    event.preventDefault();

    var submitButton = form.querySelector('button[type="submit"]');
    var status = form.querySelector("[data-story-report-status]");
    var originalLabel = submitButton ? submitButton.textContent : "";
    if (submitButton) {
      submitButton.disabled = true;
      submitButton.textContent = "Sending...";
    }
    form.dataset.pending = "true";

    fetch(form.action, {
      method: "POST",
      headers: {
        "X-CSRFToken": form.querySelector('[name="csrfmiddlewaretoken"]').value,
        "X-Requested-With": "XMLHttpRequest",
      },
      body: new FormData(form),
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        result.detail = extractDetail(
          result.text,
          "We could not send your report. Please try again."
        );
        return result;
      })
      .then(function (result) {
        if (!result.ok) {
          if (status) {
            status.textContent = result.detail;
            status.hidden = false;
          }
          toast(result.detail, "error");
          return;
        }
        form.reset();
        if (status) {
          status.textContent = result.detail;
          status.hidden = false;
        }
        toast(result.detail, "success");
      })
      .catch(function () {
        var detail = "We could not send your report because of a Network problem. Please try again.";
        if (status) {
          status.textContent = detail;
          status.hidden = false;
        }
        toast(detail, "error");
      })
      .finally(function () {
        form.dataset.pending = "false";
        if (submitButton) {
          submitButton.disabled = false;
          submitButton.textContent = originalLabel;
        }
      });
  });

  /* ---------- bookmark: optimistic toggle, revert on failure ---------- */
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-bookmark-btn]");
    if (!btn || btn.dataset.pending === "true") return;

    var wasSaved = btn.dataset.saved === "true";
    var nextSaved = !wasSaved;
    var countNode = btn.querySelector("[data-bookmark-count]");
    var oldCount = countNode ? Number(countNode.textContent.trim()) || 0 : 0;

    setBookmarkVisual(btn, nextSaved);
    if (countNode) countNode.textContent = String(Math.max(0, oldCount + (nextSaved ? 1 : -1)));
    btn.dataset.pending = "true";
    btn.classList.add("is-pending");

    fetch(btn.dataset.endpoint, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        btn.dataset.pending = "false";
        btn.classList.remove("is-pending");
        if (!result.ok) {
          setBookmarkVisual(btn, wasSaved);
          if (countNode) countNode.textContent = String(oldCount);
          if (result.status === 401) {
            openAuthGate("bookmark", extractDetail(result.text, "GGGGGGGGGGGGGG."));
          } else if (result.status === 403 || result.status === 419) {
            bottomtoast(extractDetail(result.text, "Security check failed. Please reload & try again."), "error");
          } else if (result.status >= 500) {
            bottomtoast(extractDetail(result.text, "Server error. Please try again."), "error");
          } else {
            bottomtoast(extractDetail(result.text, "Could not update bookmark."), "error");
          }
          return;
        }
        // only get here on success
        var payload = result.payload;
        if (countNode) {
          if (typeof payload.bookmark_count === "number") {
            countNode.textContent = String(payload.bookmark_count);
          } else {
            countNode.textContent = String(Math.max(0, oldCount + (nextSaved ? 1 : -1)));
          }
        }
        if (typeof payload.bookmarked === "boolean") {
          setBookmarkVisual(btn, payload.bookmarked);
        }
        bottomtoast(extractDetail(result.text, "Bookmark updated."));
      })
      .catch(function () {
        btn.dataset.pending = "false";
        btn.classList.remove("is-pending");
        setBookmarkVisual(btn, wasSaved);
        if (countNode) countNode.textContent = String(oldCount);
        bottomtoast("Network Error. Story was not bookmarked.", "error");
      });
  });

  function setBookmarkVisual(btn, saved) {
    btn.dataset.saved = saved ? "true" : "false";
    btn.setAttribute("aria-pressed", saved ? "true" : "false");
    btn.classList.toggle("is-saved", saved);
    var path = btn.querySelector("path");
    if (path) path.setAttribute("fill", saved ? "currentColor" : "none");
    var label = btn.querySelector(".bookmark-label");
    if (label) label.textContent = saved ? "Bookmarked" : "Read later";
    /* A hint on hover for every chip, and a spoken label for screen readers,
       both flipped with the saved state. The card chips also carry a visible
       text label; the hero and story-page chips are icon-only, so this hover
       title (plus the one-time tip below on the story page) is the only nudge
       they show. The profile toggle keeps its own wording. */
    btn.setAttribute("aria-label", saved ? "Remove from bookmarks" : "Save story");
    btn.setAttribute("title", saved
      ? "Saved for later - click to remove"
      : "Click me to save this story and read it later");
    if (btn.classList.contains("profile-bookmark-toggle")) {
      btn.setAttribute("aria-label", saved ? "Remove bookmark" : "Save bookmark");
      btn.setAttribute("title", saved ? "Remove bookmark" : "Save bookmark");
    }
  }

  /* ---------- bookmark awareness tip (story pages only) ----------
     On a story page the bookmark chip sits at the top left of the header and,
     being icon-only, never says what it is for. On every load of a story page
     (a refresh included) a short tip appears under it, reads for a moment,
     then takes itself away after 3 seconds so it is never sitting over the
     article while somebody is reading. Anything the reader does on purpose
     retires it at once: tapping anywhere, scrolling the story, hovering or
     focusing the chip, pressing Escape, or switching tabs. Never shown to a
     reader who already saved this story, and marked aria-hidden because the
     chip already carries "Save story" as its accessible name. */
  (function () {
    var TIP_DELAY_MS = 900;
    var TIP_LIFETIME_MS = 3000;

    var chip = document.querySelector(".story-article [data-bookmark-tip-anchor]");
    if (!chip || chip.dataset.saved === "true") return;

    var tip = null;
    var showTimer = null;
    var hideTimer = null;
    var finished = false;

    function isChipVisible() {
      if (!chip || !document.body.contains(chip)) return false;
      var rect = chip.getBoundingClientRect();
      if (rect.width === 0 || rect.height === 0) return false;
      var vh = window.innerHeight || document.documentElement.clientHeight;
      var vw = window.innerWidth || document.documentElement.clientWidth;
      if (rect.bottom < 0 || rect.top > vh || rect.right < 0 || rect.left > vw) return false;
      return true;
    }

    function listen(on) {
      var method = on ? "addEventListener" : "removeEventListener";
      window[method]("scroll", onScroll, { passive: true });
      window[method]("resize", onResize);
      window[method]("keydown", onKeydown);
      document[method]("visibilitychange", onVisibility);
      document[method]("click", onPointerActivity, true);
      chip[method]("pointerenter", onPointerActivity);
      chip[method]("focus", onPointerActivity);
    }

    /* Only a scroll made while the tip is on screen retires it; the scroll a
       browser restores on a refresh must never count against it. */
    function onScroll() {
      if (tip) dismiss();
    }

    function onResize() {
      if (tip) dismiss();
    }

    function onKeydown(event) {
      if (event.key === "Escape") dismiss();
    }

    function onVisibility() {
      if (document.hidden) dismiss();
    }

    /* Any deliberate pointer or focus move on the chip: it is being looked at
       (and hover already reveals the chip's own title), so stop. */
    function onPointerActivity() {
      dismiss();
    }

    /* One exit for every case: before the tip is built this only cancels the
       timer, afterwards it fades the node out and drops it. */
    function dismiss() {
      if (finished) return;
      finished = true;
      window.clearTimeout(showTimer);
      window.clearTimeout(hideTimer);
      listen(false);
      if (!tip) return;
      var node = tip;
      tip = null;
      node.classList.remove("is-on");
      window.setTimeout(function () { node.remove(); }, 240);
    }

    function place() {
      var header = document.getElementById("site-header");
      /* The site header is sticky, so never pin the tip underneath it. */
      var ceiling = (header ? Math.max(0, header.getBoundingClientRect().bottom) : 0) + 12;
      var rect = chip.getBoundingClientRect();
      var margin = 8;
      var maxWidth = Math.min(280, window.innerWidth - margin * 2);
      tip.style.maxWidth = maxWidth + "px";
      var tipW = tip.offsetWidth;
      var centerX = rect.left + rect.width / 2;
      var left = centerX - tipW / 2;
      left = Math.min(Math.max(margin, left), Math.max(margin, window.innerWidth - tipW - margin));
      /* Place above the button to avoid blocking title text */
      var top = rect.top - tip.offsetHeight - 10;
      if (top < ceiling) {
        top = rect.bottom + 10;
      }
      top = Math.min(top, Math.max(ceiling, window.innerHeight - tip.offsetHeight - margin));
      tip.style.left = left + "px";
      tip.style.top = top + "px";
      var arrowLeft = centerX - left;
      arrowLeft = Math.min(Math.max(18, arrowLeft), tipW - 18);
      tip.style.setProperty("--bookmark-tip-arrow", arrowLeft + "px");
    }

    function show() {
      if (finished || !document.body.contains(chip)) return;
      if (!isChipVisible()) {
        dismiss();
        return;
      }
      tip = document.createElement("span");
      tip.className = "bookmark-tip";
      tip.setAttribute("role", "presentation");
      tip.setAttribute("aria-hidden", "true");
      tip.textContent = "Tap To Read This Story Later.";
      document.body.appendChild(tip);
      place();
      /* Read a layout value back so the browser commits the starting state
         before the class lands, otherwise the fade-in is coalesced away. */
      void tip.offsetWidth;
      tip.classList.add("is-on");
      hideTimer = window.setTimeout(dismiss, TIP_LIFETIME_MS);
    }

    listen(true);
    if (isChipVisible()) {
      showTimer = window.setTimeout(show, TIP_DELAY_MS);
    } else {
      finished = true;
    }
  })();

  /* ---------- share: copy link, instant feedback ---------- */
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-share-btn]");
    if (!btn) return;
    event.preventDefault();
    var extra = btn.dataset.copyExtra || "";
    var url = btn.dataset.shareUrl || "";
    var text = extra ? url + "\n\n" + extra : url;

    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(text).then(function () {
        bottomToast("copied.");
      }).catch(function () {
        bottomToast("Could not copy link.", "error");
      });
    } else {
      window.prompt("Copy this link:", url);
    }
  });

  /* ---------- share: the device's own share sheet ----------
     The home hero share button hands the story URL to the OS share sheet
     (navigator.share) so the reader picks their own app. Only the link is
     attached, nothing else. Where the API is missing (older desktop
     browsers), it falls back to copying the link like the other share
     buttons. */
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-native-share]");
    if (!btn) return;
    event.preventDefault();

    var url = btn.dataset.shareUrl || window.location.href;

    if (navigator.share) {
      navigator.share({ url: url }).catch(function () {
        /* the reader dismissed the sheet, or the OS refused it: nothing to do */
      });
      return;
    }

    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(url).then(function () {
        bottomToast("Link copied.");
      }).catch(function () {
        bottomtoast("Could not copy link.", "error");
      });
    } else {
      window.prompt("Copy this link:", url);
    }
  });

  /* ---------- share: WhatsApp / Facebook / X / Instagram ---------- */
  document.addEventListener("click", function (event) {
    var btn = event.target.closest("[data-share-platform]");
    if (!btn) return;
    event.preventDefault();

    var platform = btn.dataset.sharePlatform;
    var url = btn.dataset.shareUrl || window.location.href;
    var title = btn.dataset.shareTitle || document.title;
    var text = btn.dataset.shareText || title;

    function copyText(value, done) {
      if (navigator.clipboard && navigator.clipboard.writeText) {
        navigator.clipboard.writeText(value).then(function () { done(true); }).catch(function () { done(false); });
        return;
      }
      var ta = document.createElement("textarea");
      ta.value = value;
      ta.setAttribute("readonly", "");
      ta.style.position = "absolute";
      ta.style.left = "-9999px";
      document.body.appendChild(ta);
      ta.select();
      var ok = false;
      try { ok = document.execCommand("copy"); } catch (e) { ok = false; }
      document.body.removeChild(ta);
      done(ok);
    }

    if (platform === "whatsapp") {
      window.open("https://wa.me/?text=" + encodeURIComponent(text), "_blank", "noopener,noreferrer");
      return;
    }

    if (platform === "twitter") {
      /* X intent takes the formatted share text. */
      window.open("https://twitter.com/intent/tweet?text=" + encodeURIComponent(text), "_blank", "noopener,noreferrer");
      return;
    }

    if (platform === "facebook") {
      // Start the copy while this page still has focus
      copyText(text, function (ok) {
        if (typeof bottomToast !== "function") return;
        if (ok) bottomToast("Share text copied. Paste it into your Facebook post.");
        else bottomToast("Could not copy share text.", "error");
      });
      // Open right away (not inside the callback) to avoid the popup blocker
      window.open("https://www.facebook.com/sharer/sharer.php?u=" + encodeURIComponent(url), "_blank", "noopener,noreferrer");
      return;
    }

    if (platform === "instagram") {
      /* Instagram has no web text-share intent; copy the formatted text and open Instagram. */
      window.open("https://www.instagram.com/", "_blank", "noopener,noreferrer");
      copyText(text, function (ok) {
        if (ok && typeof bottomToast === "function") {
          bottomToast("Share text copied. Paste it on Instagram (link in comment).");
        } else if (typeof bottomToast === "function") {
          bottomToast("Could not copy share text.", "error");
        }
      });
      return;
    }
  });

  /* ---------- newsletter: optimistic submit, revert on failure ---------- */
  var newsletterForm = document.getElementById("newsletter-form");
  if (newsletterForm) {
    var statusEl = document.getElementById("newsletter-status");
    var emailInput = document.getElementById("newsletter-email");
    var submitBtn = newsletterForm.querySelector("button[type=submit]");

    newsletterForm.addEventListener("submit", function (event) {
      event.preventDefault();
      var email = emailInput.value.trim();
      if (!email) return;

      var previousValue = email;
      /*  Read the form's data BEFORE clearing the input for the optimistic
          UI below. FormData snapshots the live DOM value, so clearing the
          field first was sending an empty "email" to the view every time. */
      var body = new FormData(newsletterForm);

      statusEl.textContent = "Subscribing...";
      statusEl.className = "newsletter-status";
      submitBtn.disabled = true;
      emailInput.value = "";

      fetch(newsletterForm.dataset.endpoint, {
        method: "POST",
        headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
        body: body,
      })
        .then(readJsonResponse)
        .then(function (result) {
          submitBtn.disabled = false;
          if (result.ok) {
            /* Show the server's own wording: "already a member", "alerts back
               on" and a fresh signup all read differently and all arrive here. */
            statusEl.textContent = extractDetail(result.text, "Subscribed. Check your inbox.");
            statusEl.className = "newsletter-status is-ok";
          } else {
            emailInput.value = previousValue;
            statusEl.textContent = extractDetail(result.text, "Something went wrong.");
            statusEl.className = "newsletter-status is-error";
          }
        })
        .catch(function () {
          submitBtn.disabled = false;
          emailInput.value = previousValue;
          statusEl.textContent = "Network Error. Please try again.";
          statusEl.className = "newsletter-status is-error";
        });
    });
  }

  document.addEventListener("click", function (event) {
    var toggle = event.target.closest("[data-newsletter-toggle]");
    if (!toggle || toggle.dataset.pending === "true") return;

    var targetUrl = toggle.dataset.enableUrl;
    var previous = toggle.dataset.enabled === "true";
    var next = !previous;
    /* Each toggle carries its own label copy so the same handler serves the
       login alert and the story view reminder without hard coded text. */
    var onText = toggle.dataset.onText || "Receiving updates";
    var offText = toggle.dataset.offText || "Not receiving updates";
    var label = toggle.closest(".setting-row") && toggle.closest(".setting-row").querySelector(".setting-copy small");

    toggle.dataset.pending = "true";
    toggle.classList.add("is-pending");
    toggle.classList.toggle("is-on", next);
    toggle.setAttribute("aria-pressed", String(next));
    toggle.dataset.enabled = String(next);

    if (label) {
      label.textContent = next ? onText : offText;
    }

    fetch(targetUrl, {
      method: "POST",
      headers: {
        "X-CSRFToken": getCookie("csrftoken"),
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/json",
      },
      credentials: "same-origin",
      body: JSON.stringify({ enabled: next }),
    })
      .then(readJsonResponse)
      .then(function (result) {
        toggle.dataset.pending = "false";
        toggle.classList.remove("is-pending");

        if (!result.ok) {
          toggle.classList.toggle("is-on", previous);
          toggle.setAttribute("aria-pressed", String(previous));
          toggle.dataset.enabled = String(previous);
          if (label) {
            label.textContent = previous ? onText : offText;
          }
          toast(extractDetail(JSON.stringify(result.payload || {}), "Could not update the setting."), "error");
          return;
        }

        toggle.classList.toggle("is-on", !!result.payload.enabled);
        toggle.setAttribute("aria-pressed", String(!!result.payload.enabled));
        toggle.dataset.enabled = String(!!result.payload.enabled);
        if (label) {
          label.textContent = result.payload.enabled ? onText : offText;
        }
        toast(result.payload.detail || "Setting updated.");

        /*  The email-category control on this page tells the reader whether
            they are getting the newsletter, so re-fetch it when THAT switch
            changes -- otherwise its status line goes stale until a reload. */
        if (targetUrl && targetUrl.indexOf("send-newsletter") !== -1) {
          var catBox = document.querySelector("[data-category-prefs]");
          var prefsUrl = catBox && catBox.dataset.prefsUrl;
          if (prefsUrl) {
            fetch(prefsUrl, {
              headers: { "X-Requested-With": "XMLHttpRequest" },
              credentials: "same-origin",
            })
              .then(function (response) { return response.ok ? response.text() : null; })
              .then(function (html) {
                if (html && html.indexOf("data-category-prefs") !== -1) {
                  var current = document.querySelector("[data-category-prefs]");
                  if (current) current.outerHTML = html;
                }
              })
              .catch(function () { /* keep the copy already on screen */ });
          }
        }
      })
      .catch(function () {
        toggle.dataset.pending = "false";
        toggle.classList.remove("is-pending");
        toggle.classList.toggle("is-on", previous);
        toggle.setAttribute("aria-pressed", String(previous));
        toggle.dataset.enabled = String(previous);
        if (label) {
          label.textContent = previous ? onText : offText;
        }
        toast("Network Error. The setting was not updated.", "error");
      });
  });

  (function initAvatarCropper() {
    var MAX_AVATAR_BYTES = 8 * 1024 * 1024;   /* largest file we will even open */
    var OUTPUT_PX = 512;                      /* same size as the preset in SERVICE_INTERNAL/images.py */
    var MAX_ZOOM = 4;
    var JPEG_QUALITY = 0.9;
    var ENDPOINT = "/profile/settings/image/";

    var layer = document.querySelector("[data-avatar-crop]");
    if (!layer) return;

    var stage = layer.querySelector("[data-avatar-crop-stage]");
    var stageCanvas = layer.querySelector("[data-avatar-crop-canvas]");
    var previewCanvas = layer.querySelector("[data-avatar-crop-preview]");
    var zoomInput = layer.querySelector("[data-avatar-crop-zoom]");
    var feedback = layer.querySelector("[data-avatar-crop-feedback]");
    var confirmBtn = layer.querySelector("[data-avatar-crop-confirm]");
    var cancelBtn = layer.querySelector("[data-avatar-crop-cancel]");

    /* The whole crop is three numbers: `zoom` (1 = the largest square that
       fits the photo) and `cx`, `cy` (the point of the photo, in its own
       pixels, sitting at the middle of the frame). The visible square is
       always inside the photo, so there is never an empty edge. */
    var img = null;
    var objectUrl = null;
    var zoom = 1;
    var cx = 0;
    var cy = 0;
    var pointers = {};
    var pinchStartDistance = 0;
    var pinchStartZoom = 1;
    var pending = false;
    var isOpen = false;
    var frameQueued = false;

    function clamp(value, low, high) {
      return Math.min(high, Math.max(low, value));
    }

    function sourceSide() {
      return Math.min(img.naturalWidth, img.naturalHeight) / zoom;
    }

    function keepInsidePhoto() {
      zoom = clamp(zoom, 1, MAX_ZOOM);
      var half = sourceSide() / 2;
      cx = clamp(cx, half, img.naturalWidth - half);
      cy = clamp(cy, half, img.naturalHeight - half);
    }

    /* One painter for the stage, the preview and the file that gets uploaded,
       so what the person sees is exactly what is sent. */
    function paint(target, size) {
      if (target.width !== size) {
        target.width = size;
        target.height = size;
      }
      var ctx = target.getContext("2d");
      var side = sourceSide();
      ctx.fillStyle = "#ffffff";   /* only ever shows through a transparent PNG */
      ctx.fillRect(0, 0, size, size);
      ctx.imageSmoothingEnabled = true;
      ctx.imageSmoothingQuality = "high";
      ctx.drawImage(img, cx - side / 2, cy - side / 2, side, side, 0, 0, size, size);
    }

    function draw() {
      frameQueued = false;
      if (!img) return;
      var density = Math.min(window.devicePixelRatio || 1, 2);
      paint(stageCanvas, Math.max(160, Math.round(stage.clientWidth * density)));
      paint(previewCanvas, 192);
    }

    function queueDraw() {
      if (frameQueued) return;
      frameQueued = true;
      requestAnimationFrame(draw);
    }

    function panBy(dx, dy) {
      var sourcePerPixel = sourceSide() / stage.clientWidth;
      cx -= dx * sourcePerPixel;
      cy -= dy * sourcePerPixel;
      keepInsidePhoto();
      queueDraw();
    }

    function setZoom(next) {
      zoom = next;
      keepInsidePhoto();
      zoomInput.value = String(zoom);
      queueDraw();
    }

    function setFeedback(message) {
      feedback.textContent = message || "";
      feedback.hidden = !message;
    }

    function setPending(on) {
      pending = on;
      confirmBtn.disabled = on;
      cancelBtn.disabled = on;
      zoomInput.disabled = on;
      confirmBtn.textContent = on ? "Uploading..." : "Confirm upload";
      layer.classList.toggle("is-pending", on);
    }

    function releasePhoto() {
      if (objectUrl) URL.revokeObjectURL(objectUrl);
      objectUrl = null;
      img = null;
    }

    function openCropper(file) {
      releasePhoto();
      objectUrl = URL.createObjectURL(file);

      var candidate = new Image();
      candidate.onload = function () {
        img = candidate;
        zoom = 1;
        cx = img.naturalWidth / 2;
        cy = img.naturalHeight / 2;
        zoomInput.min = "1";
        zoomInput.max = String(MAX_ZOOM);
        zoomInput.value = "1";
        setFeedback("");
        setPending(false);
        layer.hidden = false;
        isOpen = true;
        document.documentElement.classList.add("avatar-crop-open");
        draw();
        stage.focus({ preventScroll: true });
      };
      candidate.onerror = function () {
        releasePhoto();
        toast("That file could not be opened as an image.", "error");
      };
      candidate.src = objectUrl;
    }

    function closeCropper() {
      if (pending) return;
      isOpen = false;
      layer.hidden = true;
      document.documentElement.classList.remove("avatar-crop-open");
      pointers = {};
      stage.classList.remove("is-dragging");
      releasePhoto();
      var openBtn = document.querySelector("[data-upload-profile-image]");
      if (openBtn) openBtn.focus();
    }

    function sendAvatar(blob) {
      var formData = new FormData();
      formData.append("image_file", blob, "avatar.jpg");

      fetch(ENDPOINT, {
        method: "POST",
        headers: {
          "X-CSRFToken": getCookie("csrftoken"),
          "X-Requested-With": "XMLHttpRequest"
        },
        credentials: "same-origin",
        body: formData,
      })
        .then(readJsonResponse)
        .then(function (result) {
          var payload = result.payload;

          setPending(false);
          if (!result.ok) {
            /* Stay open so the person can retry. The toast host sits under
               this window, so the message is shown inside it. */
            setFeedback(payload.detail || "Could not upload profile image.");
            return;
          }

          var avatar = document.querySelector(".profile-avatar");
          if (avatar && payload.image_url) {
            avatar.src = payload.image_url;
            avatar.setAttribute("data-download-url", payload.download_url || payload.image_url);
            avatar.onerror = function () {
              this.src = "/static/Profile_avatar_placeholder.png";
            };
          }
          closeCropper();
          toast(payload.detail || "Profile image updated.");
        })
        .catch(function () {
          setPending(false);
          setFeedback("Network Error. Profile image was not uploaded.");
        });
    }

    function confirmUpload() {
      if (pending || !img) return;
      setFeedback("");
      setPending(true);   /* locks the window before the async steps below */

      var output = document.createElement("canvas");
      paint(output, OUTPUT_PX);
      output.toBlob(function (blob) {
        if (!blob) {
          setPending(false);
          setFeedback("Could not prepare this image. Try a different photo.");
          return;
        }
        sendAvatar(blob);
      }, "image/jpeg", JPEG_QUALITY);
    }

    /* ----- opening: the icon button only asks for a file ----- */
    /* Delegated: the profile tabs swap #profile-content, which replaces both
       the button and the file input with new elements. */
    document.addEventListener("click", function (event) {
      if (!event.target.closest("[data-upload-profile-image]")) return;
      var fileInput = document.getElementById("profile-avatar-file");
      if (fileInput) fileInput.click();
    });

    document.addEventListener("change", function (event) {
      var fileInput = event.target;
      if (fileInput.id !== "profile-avatar-file") return;
      var file = fileInput.files && fileInput.files[0];
      fileInput.value = "";   /* lets the same file be picked again after a cancel */
      if (!file) return;

      if (!/^image\/(jpeg|png|webp|gif)$/.test(file.type)) {
        toast("Unsupported image type. Use JPEG, PNG, WEBP or GIF.", "error");
        return;
      }
      if (file.size > MAX_AVATAR_BYTES) {
        toast("Image is too large. Max allowed size is 8MB.", "error");
        return;
      }
      openCropper(file);
    });

    /* ----- adjusting: drag, pinch, wheel, slider, keyboard ----- */
    function pointerDistance() {
      var ids = Object.keys(pointers);
      var a = pointers[ids[0]];
      var b = pointers[ids[1]];
      return Math.hypot(a.x - b.x, a.y - b.y);
    }

    stage.addEventListener("pointerdown", function (event) {
      if (!img || pending) return;
      stage.setPointerCapture(event.pointerId);
      pointers[event.pointerId] = { x: event.clientX, y: event.clientY };
      if (Object.keys(pointers).length === 2) {
        pinchStartDistance = pointerDistance();
        pinchStartZoom = zoom;
      }
      stage.classList.add("is-dragging");
    });

    stage.addEventListener("pointermove", function (event) {
      var point = pointers[event.pointerId];
      if (!point || !img) return;

      if (Object.keys(pointers).length >= 2) {
        point.x = event.clientX;
        point.y = event.clientY;
        if (pinchStartDistance > 0) setZoom(pinchStartZoom * pointerDistance() / pinchStartDistance);
        return;
      }

      var dx = event.clientX - point.x;
      var dy = event.clientY - point.y;
      point.x = event.clientX;
      point.y = event.clientY;
      panBy(dx, dy);
    });

    function endPointer(event) {
      delete pointers[event.pointerId];
      if (!Object.keys(pointers).length) stage.classList.remove("is-dragging");
    }
    stage.addEventListener("pointerup", endPointer);
    stage.addEventListener("pointercancel", endPointer);

    stage.addEventListener("wheel", function (event) {
      if (!img || pending) return;
      event.preventDefault();
      setZoom(zoom * Math.exp(-event.deltaY * 0.0015));
    }, { passive: false });

    zoomInput.addEventListener("input", function () {
      if (!img) return;
      setZoom(parseFloat(zoomInput.value) || 1);
    });

    stage.addEventListener("keydown", function (event) {
      if (!img || pending) return;
      var step = stage.clientWidth * 0.04;
      var handled = true;
      if (event.key === "ArrowLeft") panBy(-step, 0);
      else if (event.key === "ArrowRight") panBy(step, 0);
      else if (event.key === "ArrowUp") panBy(0, -step);
      else if (event.key === "ArrowDown") panBy(0, step);
      else if (event.key === "+" || event.key === "=") setZoom(zoom + 0.1);
      else if (event.key === "-") setZoom(zoom - 0.1);
      else handled = false;
      if (handled) event.preventDefault();
    });

    /* ----- confirming / leaving ----- */
    confirmBtn.addEventListener("click", confirmUpload);
    cancelBtn.addEventListener("click", closeCropper);

    document.addEventListener("keydown", function (event) {
      if (!isOpen) return;
      if (event.key === "Escape") {
        closeCropper();
        return;
      }
      if (event.key !== "Tab") return;

      /* keep keyboard focus inside the window while it is open */
      var stops = Array.prototype.filter.call(
        layer.querySelectorAll("button, input, [tabindex=\"0\"]"),
        function (node) { return !node.disabled; }
      );
      if (!stops.length) return;
      var first = stops[0];
      var last = stops[stops.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    });

    window.addEventListener("resize", function () {
      if (isOpen) queueDraw();
    });
  })();

  /* ---------- profile pagination: bookmarks + reading history share one flow ---------- */
  var PROFILE_LISTS = {
    bookmark: {
      listId: "profile-bookmarks-list",
      endpointKey: "bookmarkEndpoint",
      paginationSelector: ".profile-bookmark-pagination",
      buttonAttr: "data-bookmark-page-btn",
      emptyText: "No bookmarks saved yet.",
      dateKey: "created_at",
      loadError: "Could not load bookmarks.",
      netError: "Network Error. unable to load Bookmarks.",
    },
    history: {
      listId: "profile-history-list",
      endpointKey: "historyEndpoint",
      paginationSelector: ".profile-history-pagination",
      buttonAttr: "data-history-page-btn",
      emptyText: "No reading history yet.",
      dateKey: "date_created",
      loadError: "Could not load history.",
      netError: "Network Error. Unable to load History.",
    },
    comment: {
      listId: "profile-comments-list",
      endpointKey: "commentsEndpoint",
      paginationSelector: ".profile-comments-pagination",
      buttonAttr: "data-comments-page-btn",
      emptyText: "No comments yet.",
      excerptKey: "excerpt",
      linkLabel: "View",
      loadError: "Could not load comments.",
      netError: "Network Error. Unable to load Comments.",
    },
    staff: {
      listId: "profile-staff-list",
      endpointKey: "staffEndpoint",
      paginationSelector: ".profile-staff-pagination",
      buttonAttr: "data-staff-page-btn",
      emptyText: "No staff accounts found.",
      excerptKey: "detail",
      loadError: "Could not load the staff directory.",
      netError: "Network Error. Unable to load staffs.",
    },
    staffPublished: {
      listId: "profile-staff-published-list",
      endpointKey: "staffPublishedEndpoint",
      paginationSelector: ".profile-staff-published-pagination",
      buttonAttr: "data-staff-published-page-btn",
      emptyText: "No stories published yet.",
      excerptKey: "detail",
      loadError: "Could not load the published news.",
      netError: "Network Error. Unable to load published news.",
    },
    published: {
      listId: "profile-published-list",
      endpointKey: "publishedEndpoint",
      paginationSelector: ".profile-published-pagination",
      buttonAttr: "data-published-page-btn",
      emptyText: "No stories published yet.",
      dateKey: "date_created",
      viewsKey: "views",
      loadError: "Could not load published stories.",
      netError: "Network Error. Published stories could not be loaded.",
    },
  };

  function renderProfileItems(config, payload) {
    var items = payload.items || [];
    if (!items.length) return '<p class="empty-copy">' + config.emptyText + "</p>";

    var linkLabel = config.linkLabel || "Open";
    var html = '<ul class="profile-list">';
    items.forEach(function (item) {
      var detailText = "";
      if (config.excerptKey) {
        detailText = item[config.excerptKey] || "";
      } else {
        var parts = [];
        if (config.viewsKey && typeof item[config.viewsKey] === "number") {
          parts.push(item[config.viewsKey] + " view" + (item[config.viewsKey] === 1 ? "" : "s"));
        }
        var rawDate = item[config.dateKey];
        if (rawDate) {
          parts.push(new Date(rawDate).toLocaleDateString(undefined, { month: 'short', day: 'numeric', year: 'numeric' }));
        }
        detailText = parts.join(" \u2022 ");
      }
      /* item.url is always sent by the server as a slug-based /story/<slug>/
         link; item.blog_id only remains as a raw numeric fallback so an
         older cached payload without "url" doesn't render a dead link. */
      var actions = '<a href="' + (item.url || '/story/' + item.blog_id + '/') + '">' + linkLabel + '</a>';
      if (config === PROFILE_LISTS.bookmark) {
        actions += '<button type="button" class="profile-bookmark-toggle" data-bookmark-btn data-endpoint="/bookmark/' + item.blog_id + '/" data-saved="true" aria-pressed="true" aria-label="Remove bookmark" title="Remove bookmark">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M6.5 3.5h11a1 1 0 0 1 1 1V21l-6.5-4-6.5 4V4.5a1 1 0 0 1 1-1Z" fill="currentColor"/></svg>' +
          '<span class="visually-hidden">Remove bookmark</span></button>';
        actions = '<div class="profile-bookmark-actions">' + actions + '</div>';
      }
      if (config === PROFILE_LISTS.published) {
        /* Edit reuses data-add-news-link so it gets the same quick
           connection check before the (heavier) editor page opens. */
        if (item.edit_url) {
          actions += '<a href="' + item.edit_url + '" class="published-story-edit-link" data-add-news-link>Edit</a>';
        }
        actions += '<form method="post" data-published-story-delete-form data-endpoint="/profile/stories/' + item.blog_id + '/delete/">' +
          '<button type="submit" class="published-story-delete-btn" aria-label="Delete ' + (item.heading || "Untitled story") + '" title="Delete story">' +
          '<svg viewBox="0 0 24 24" aria-hidden="true" focusable="false"><path d="M4 7h16M9 7V4h6v3m-8 0 1 13h8l1-13M10 11v5m4-5v5"/></svg>' +
          '<span class="visually-hidden">Delete story</span></button></form>';
        actions = '<div class="published-story-actions">' + actions + '</div>';
      }
      html += '<li' + (config === PROFILE_LISTS.published ? ' data-published-story-item' : '') + '><div><strong>' + (item.heading || "Untitled story") + '</strong><small>' + detailText + '</small></div>' + actions + '</li>';
    });
    return html + "</ul>";
  }

  /* ---------- profile: unfollow an author ----------
     Posts to the unfollow only endpoint, fades the row out, then reloads the
     current page of the list (keeping the search text) so paging and the
     total stay right. ---------- */
  document.addEventListener("submit", function (event) {
    var form = event.target.closest("[data-unfollow-form]");
    if (!form) return;
    event.preventDefault();

    var button = form.querySelector("button[type='submit']");
    if (!button || button.dataset.pending === "true") return;
    button.dataset.pending = "true";
    button.disabled = true;

    fetch(form.dataset.endpoint || form.action, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        if (!result.ok) {
          button.dataset.pending = "false";
          button.disabled = false;
          bottomtoast(extractDetail(result.text, "Could not unfollow this author."), "error");
          return;
        }
        var row = form.closest("[data-following-item]");
        if (row) row.classList.add("is-removing");
        var list = document.getElementById("profile-following-list");
        var search = document.getElementById("following-search");
        var pageNode = list && list.querySelector("[data-following-page]");
        var page = pageNode ? pageNode.getAttribute("data-following-page") : "1";
        var query = search ? search.value.trim() : "";
        bottomtoast("Unfollowed.");
        setTimeout(function () {
          if (list && window.htmx && list.dataset.followingEndpoint) {
            window.htmx.ajax("GET", list.dataset.followingEndpoint + "?page=" + encodeURIComponent(page) + "&q=" + encodeURIComponent(query), { target: "#profile-following-list", swap: "innerHTML" });
          } else if (row) {
            row.remove();
          }
        }, 220);
      })
      .catch(function () {
        button.dataset.pending = "false";
        button.disabled = false;
        toast("Network Error. Please try again.", "error");
      });
  });

  /* ---------- published story deletion ---------- */
  document.addEventListener("submit", function (event) {
    var form = event.target.closest("[data-published-story-delete-form]");
    if (!form) return;
    event.preventDefault();

    if (!window.confirm("Delete this story? This cannot be undone.")) return;

    var button = form.querySelector("button[type='submit']");
    if (!button || button.dataset.pending === "true") return;

    button.dataset.pending = "true";
    button.disabled = true;

    fetch(form.dataset.endpoint || form.action, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        if (!result.ok) {
          button.dataset.pending = "false";
          button.disabled = false;
          toast(extractDetail(result.text, "Could not delete the story."), "error");
          return;
        }

        var item = form.closest("[data-published-story-item]");
        if (item) item.remove();

        var list = document.getElementById("profile-published-list");
        if (list && !list.querySelector("[data-published-story-item]")) {
          list.innerHTML = '<p class="empty-copy">No stories published yet.</p>';
        }

        var total = document.querySelector("#publish-stories .panel-tag");
        if (total) {
          var count = Number((total.textContent || "").trim().split(" ")[0]);
          if (!isNaN(count)) total.textContent = Math.max(0, count - 1) + " total";
        }
        bottomtoast(extractDetail(result.text, "Story deleted."));
      })
      .catch(function () {
        button.dataset.pending = "false";
        button.disabled = false;
        toast("Network Error. Unable to delete story.", "error");
      });
  });

  /* ---------- add news link: quick connection check before opening ---------- */
  document.addEventListener("click", function (event) {
    var link = event.target.closest("[data-add-news-link]");
    if (!link) return;
    event.preventDefault();

    /* Fast path: the OS already reports no network. navigator.onLine alone is
       not enough though (it can stay true with no real internet), so an open
       connection is confirmed with a cheap HEAD probe before navigating. */
    if (!window.navigator.onLine) {
      toast("internet connection disabled", "error");
      return;
    }

    var controller = new AbortController();
    var timedOut = window.setTimeout(function () { controller.abort(); }, 4000);

    fetch(link.href, { method: "HEAD", cache: "no-store", credentials: "same-origin", signal: controller.signal })
      .then(function () {
        window.clearTimeout(timedOut);
        window.location.href = link.href;
      })
      .catch(function () {
        window.clearTimeout(timedOut);
        toast("internet connection disabled", "error");
      });
  });

  /* ---------- staff profile: single save, sync canonical values on success ---------- */
  var staffForm = document.querySelector("[data-staff-profile-form]");
  if (staffForm) {
    var staffSaveBtn = staffForm.querySelector("[data-staff-save-btn]");

    staffForm.addEventListener("submit", function (event) {
      event.preventDefault();
      if (!staffSaveBtn || staffSaveBtn.dataset.pending === "true") return;

      var fullNameInput = staffForm.querySelector("input[name='full_name']");
      if (fullNameInput && !fullNameInput.value.trim()) {
        toast("Full name cannot be empty.", "error");
        fullNameInput.focus();
        return;
      }

      var originalText = staffSaveBtn.textContent;
      staffSaveBtn.dataset.pending = "true";
      staffSaveBtn.disabled = true;
      staffSaveBtn.classList.add("is-pending");
      staffSaveBtn.textContent = "Saving...";

      fetch(staffForm.dataset.endpoint, {
        method: "POST",
        headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
        credentials: "same-origin",
        body: new FormData(staffForm),
      })
        .then(readJsonResponse)
        .then(function (result) {
          staffSaveBtn.dataset.pending = "false";
          staffSaveBtn.disabled = false;
          staffSaveBtn.classList.remove("is-pending");
          staffSaveBtn.textContent = originalText;

          if (!result.ok) {
            toast(extractDetail(result.text, "Could not update the staff profile."), "error");
            return;
          }

          var payload = result.payload;

          if (fullNameInput && typeof payload.full_name === "string") {
            fullNameInput.value = payload.full_name;
            var identityName = document.querySelector(".profile-identity-copy h2");
            if (identityName && payload.full_name) identityName.textContent = payload.full_name;
          }
          if (typeof payload.speciality_csv === "string") {
            var specInput = staffForm.querySelector("input[name='speciality']");
            if (specInput) specInput.value = payload.speciality_csv;
          }
          toast(payload.detail || "Staff profile updated.");
        })
        .catch(function () {
          staffSaveBtn.dataset.pending = "false";
          staffSaveBtn.disabled = false;
          staffSaveBtn.classList.remove("is-pending");
          staffSaveBtn.textContent = originalText;
          toast("Network Error. Staff profile was not updated.", "error");
        });
    });
  }

  document.addEventListener("click", function (event) {
    var pageBtn = event.target.closest("[data-bookmark-page-btn], [data-history-page-btn], [data-comments-page-btn], [data-published-page-btn], [data-staff-page-btn], [data-staff-published-page-btn]");
    if (!pageBtn) return;

    var kind = "bookmark";
    if (pageBtn.hasAttribute("data-history-page-btn")) kind = "history";
    else if (pageBtn.hasAttribute("data-comments-page-btn")) kind = "comment";
    else if (pageBtn.hasAttribute("data-published-page-btn")) kind = "published";
    else if (pageBtn.hasAttribute("data-staff-published-page-btn")) kind = "staffPublished";
    else if (pageBtn.hasAttribute("data-staff-page-btn")) kind = "staff";
    var config = PROFILE_LISTS[kind];
    var list = document.getElementById(config.listId);
    if (!list) return;

    var endpoint = list.dataset[config.endpointKey];
    var page = pageBtn.dataset.page;
    if (!endpoint || !page || list.classList.contains("is-loading")) return;

    var pagination = list.closest(".profile-card").querySelector(config.paginationSelector);
    var pagerButtons = pagination ? pagination.querySelectorAll("button") : [];
    pagerButtons.forEach(function (button) {
      button.disabled = true;
      button.setAttribute("aria-disabled", "true");
    });
    pageBtn.classList.add("is-loading");
    list.classList.add("is-loading");
    list.setAttribute("aria-busy", "true");

    function clearPagingState() {
      list.classList.remove("is-loading");
      list.setAttribute("aria-busy", "false");
      if (window.AbuProfileListLoading) window.AbuProfileListLoading.hide(list);
      pagerButtons.forEach(function (button) {
        button.disabled = false;
        button.removeAttribute("aria-disabled");
      });
    }

    list.classList.add("is-animating");
    var previousHeight = list.offsetHeight || 0;
    list.style.height = previousHeight + "px";
    list.style.overflow = "hidden";
    if (window.AbuProfileListLoading) window.AbuProfileListLoading.show(list);

    fetch(endpoint + "?page=" + encodeURIComponent(page), {
      method: "GET",
      headers: { "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(function (response) {
        return response.json().then(function (payload) {
          return { ok: response.ok, payload: payload, status: response.status };
        });
      })
      .then(function (result) {
        if (!result.ok) {
          clearPagingState();
          list.classList.remove("is-animating");
          list.style.height = "";
          list.style.overflow = "";
          bottomtoast(extractDetail(JSON.stringify(result.payload || {}), config.loadError), "error");
          return;
        }

        clearPagingState();
        list.innerHTML = renderProfileItems(config, result.payload);

        requestAnimationFrame(function () {
          var nextHeight = list.scrollHeight || 0;
          var isShrinking = nextHeight < previousHeight;
          var duration = isShrinking ? 420 : 260;

          list.style.transition = "height " + duration + "ms cubic-bezier(0.22, 1, 0.36, 1), opacity 180ms ease, transform 180ms ease";
          list.style.height = nextHeight + "px";
          list.classList.remove("is-animating");
          list.style.opacity = "1";
          list.style.transform = "translateY(0)";
          window.setTimeout(function () {
            list.style.height = "";
            list.style.overflow = "";
            list.style.transition = "";
          }, duration + 40);
        });

        if (pagination && result.payload.page_range) {
          var buttonsHtml = "";
          if (result.payload.has_previous) {
            buttonsHtml += '<button type="button" class="story-page-btn profile-page-btn page-nav" ' + config.buttonAttr + ' data-page="' + (result.payload.page - 1) + '">Prev</button>';
          }
          result.payload.page_range.forEach(function (pageNum) {
            if (pageNum === "…") {
              buttonsHtml += '<span class="story-page-btn is-ellipsis" aria-hidden="true">…</span>';
              return;
            }
            buttonsHtml += '<button type="button" class="story-page-btn profile-page-btn ' + (Number(pageNum) === Number(result.payload.page) ? 'is-active' : '') + '" ' + config.buttonAttr + ' data-page="' + pageNum + '" aria-label="Go to page ' + pageNum + '" ' + (Number(pageNum) === Number(result.payload.page) ? 'aria-current="page"' : '') + '>' + pageNum + '</button>';
          });
          if (result.payload.has_next) {
            buttonsHtml += '<button type="button" class="story-page-btn profile-page-btn page-nav" ' + config.buttonAttr + ' data-page="' + (result.payload.page + 1) + '">Next</button>';
          }
          pagination.innerHTML = buttonsHtml;
        }
      })
      .catch(function () {
        clearPagingState();
        list.classList.remove("is-animating");
        list.style.height = "";
        list.style.overflow = "";
        toast(config.netError, "error");
      });
  });

  function refreshCommentCount() {
    var countNode = document.querySelector("[data-comment-count]");
    if (!countNode) return;
    var total = document.querySelectorAll("[data-comment-item]").length;
    var label = total + " comment" + (total === 1 ? "" : "s");
    countNode.textContent = label;

    /* The count beside the like button at the top of the story. */
    var topCount = document.querySelector("[data-comment-total]");
    if (topCount) {
      topCount.textContent = total;
      topCount.closest("a").setAttribute("aria-label", "Go to comments, " + label);
    }
  }

  function ensureEmptyCommentPlaceholder() {
    var list = document.querySelector("[data-comment-list]");
    if (!list) return;
    if (!list.querySelector("[data-comment-item]")) {
      var emptyNode = list.querySelector("[data-empty-comment-state]");
      if (!emptyNode) {
        emptyNode = document.createElement("p");
        emptyNode.className = "empty-comments";
        emptyNode.setAttribute("data-empty-comment-state", "true");
        emptyNode.textContent = "No comments yet. Be the first to share your thoughts.";
        list.appendChild(emptyNode);
      }
    } else {
      var emptyNode = list.querySelector("[data-empty-comment-state]");
      if (emptyNode) emptyNode.remove();
    }
  }

  /* ---------- story like: ONE handler for the top heart and the "Like article"
     button. The server toggles and answers { liked, likes }, so nothing is
     guessed on the page: while the request is in flight both buttons just show
     a pending state, then both are set from the server's answer. A second press
     can therefore never show +1 before dropping back. ---------- */
  function setStoryLikeVisual(liked, likes) {
    var main = document.querySelector("[data-story-like-btn]");
    var top = document.querySelector("[data-story-like-metric]");
    var state = liked ? "true" : "false";
    if (main) {
      main.dataset.liked = state;
      main.setAttribute("aria-pressed", state);
      main.setAttribute("aria-label", liked ? "Unlike this story" : "Like this story");
      var label = main.querySelector("[data-story-like-label]");
      if (label) label.textContent = liked ? "Liked" : "Like this story";
    }
    if (top) {
      top.dataset.liked = state;
      top.setAttribute("aria-pressed", state);
      top.setAttribute("aria-label", (liked ? "Unlike this story" : "Like this story") + ", " + likes + " likes");
    }
    document.querySelectorAll("[data-story-like-count], [data-story-like-metric-count]").forEach(function (node) {
      node.textContent = String(likes);
    });
  }

  function setStoryLikePending(pending) {
    document.querySelectorAll("[data-story-like-btn], [data-story-like-metric]").forEach(function (btn) {
      btn.disabled = pending;
      btn.classList.toggle("is-pending", pending);
    });
  }

  /* the top heart does exactly what the bottom button does: submit the same form */
  document.addEventListener("click", function (event) {
    var topBtn = event.target.closest("[data-story-like-metric]");
    if (!topBtn) return;
    var form = document.querySelector("[data-story-like-form]");
    if (!form) return;
    event.preventDefault();
    if (typeof form.requestSubmit === "function") form.requestSubmit();
    else form.dispatchEvent(new Event("submit", { cancelable: true, bubbles: true }));
  });

  document.addEventListener("submit", function (event) {
    var storyForm = event.target.closest("[data-story-like-form]");
    if (!storyForm) return;
    event.preventDefault();

    var button = storyForm.querySelector("[data-story-like-btn]");
    if (!button || button.dataset.pending === "true") return;
    button.dataset.pending = "true";
    setStoryLikePending(true);

    fetch(storyForm.dataset.endpoint, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        button.dataset.pending = "false";
        setStoryLikePending(false);
        if (!result.ok) {
          if (result.status === 401) { openAuthGate("like", extractDetail(result.text, "All Likes Count - Sign In To Appreciate Author.")); return; }
          toast(extractDetail(result.text, "Could not update your like."), "error");
          return;
        }
        var payload = result.payload;
        var liked = typeof payload.liked === "boolean" ? payload.liked : button.dataset.liked !== "true";
        var likes = typeof payload.likes === "number" ? payload.likes : Number((document.querySelector("[data-story-like-count]") || {}).textContent) || 0;
        setStoryLikeVisual(liked, likes);
        bottomToast(payload.detail || (liked ? "Story liked." : "Like removed."));
      })
      .catch(function () {
        button.dataset.pending = "false";
        setStoryLikePending(false);
        toast("Network Error. Your like was not saved.", "error");
      });
  });

  /* ---------- author follow: one optimistic handler for the story page and
     the portfolio. Anonymous clicks get the server's 401 detail as a toast,
     so the button doubles as the "log in to follow" prompt. ---------- */
  function setFollowVisual(button, following) {
    button.dataset.following = following ? "true" : "false";
    button.setAttribute("aria-pressed", String(following));
    button.setAttribute("aria-label", following ? "Unfollow author" : "Follow author");
    button.title = following ? "Unfollow author" : "Follow author";
    var label = button.querySelector("[data-follow-label]");
    if (label) label.textContent = following ? "Following" : "Follow author";
  }

  /* The story page now shows a follow button both at the top (by the byline)
     and at the bottom, both for the same author -- keep every copy on the
     page in sync instead of only the one that was actually submitted. */
  function syncFollowButtons(following) {
    document.querySelectorAll("[data-follow-author-btn]").forEach(function (node) {
      setFollowVisual(node, following);
    });
  }

  function setFollowPending(pending) {
    document.querySelectorAll("[data-follow-author-btn]").forEach(function (node) {
      node.dataset.pending = pending ? "true" : "false";
      node.classList.toggle("is-pending", pending);
    });
  }

  document.addEventListener("submit", function (event) {
    var form = event.target.closest("[data-follow-author-form]");
    if (!form) return;
    event.preventDefault();

    var button = form.querySelector("[data-follow-author-btn]");
    if (!button || button.dataset.pending === "true") return;

    var wasFollowing = button.dataset.following === "true";
    var next = !wasFollowing;
    setFollowPending(true);
    syncFollowButtons(next);

    fetch(form.dataset.endpoint || form.action, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        setFollowPending(false);

        if (!result.ok) {
          syncFollowButtons(wasFollowing);
          var message = extractDetail(result.text, "Could not update the follow.");
          if (result.status === 401) {
            openAuthGate("follow", extractDetail(result.text, "You have to log in to follow this author."));
            return;
          }
          toast(message, "error");
          return;
        }

        var payload = result.payload;
        var following = typeof payload.following === "boolean" ? payload.following : next;
        syncFollowButtons(following);
        if (typeof payload.follower_count === "number") {
          document.querySelectorAll("[data-follow-count]").forEach(function (node) {
            node.textContent = String(payload.follower_count);
          });
          document.querySelectorAll("[data-follow-count-noun]").forEach(function (node) {
            node.textContent = payload.follower_count === 1 ? "follower" : "followers";
          });
        }
        toast(payload.detail || (following ? "Followed." : "Unfollowed."));
      })
      .catch(function () {
        setFollowPending(false);
        syncFollowButtons(wasFollowing);
        toast("Connection issue. could not update.", "error");
      });
  });

  function commentContainsOnlyEmoji(value) {
    var compact = String(value || "").replace(/\s/g, "").replace(/[#*0-9]\uFE0F?\u20E3/g, "");
    if (!compact) return false;
    var foundEmoji = false;
    for (var char of compact) {
      var cp = char.codePointAt(0);
      var emoji =
        cp === 0x00a9 || cp === 0x00ae ||
        cp === 0x203c || cp === 0x2049 ||
        cp === 0x2122 || cp === 0x2139 ||
        (cp >= 0x2190 && cp <= 0x23ff) ||
        (cp >= 0x25a0 && cp <= 0x27bf) ||
        (cp >= 0x2b00 && cp <= 0x2bff) ||
        (cp >= 0x1f000 && cp <= 0x1ffff);
      var structure = cp === 0x200d || cp === 0xfe0f ||
        (cp >= 0x1f3fb && cp <= 0x1f3ff);
      if (emoji) foundEmoji = true;
      else if (!structure) return false;
    }
    return foundEmoji;
  }

  document.addEventListener("submit", function (event) {
    var commentForm = event.target.closest("[data-comment-form]");
    if (!commentForm) return;
    event.preventDefault();

    var textarea = commentForm.querySelector("textarea[name='comment']");
    var value = textarea ? textarea.value.trim() : "";
    if (!value) {
      toast("Comment cannot be empty.", "error");
      if (textarea) textarea.focus();
      return;
    }
    // if (!commentContainsOnlyEmoji(value)) {
    //   toast("Comments can contain emojis only.", "error");
    //   if (textarea) textarea.focus();
    //   return;
    // }

    var submitBtn = commentForm.querySelector("button[type='submit']");
    if (submitBtn) {
      submitBtn.disabled = true;
      submitBtn.dataset.originalText = submitBtn.textContent;
      submitBtn.textContent = "Posting...";
    }

    var formData = new FormData(commentForm);
    //   Post to the comment form's OWN action (the {% url %} the server already
    //   rendered). Deriving the story id out of the like form's endpoint used to
    //   throw on any page without a like form and made the commenter depend on
    //   an unrelated element.
    var commentEndpoint = commentForm.getAttribute("action") || commentForm.action;
    fetch(commentEndpoint, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
      body: formData,
    })
      .then(readJsonResponse)
      .then(function (result) {
        if (submitBtn) {
          submitBtn.disabled = false;
          submitBtn.textContent = submitBtn.dataset.originalText || "Post comment";
        }
        if (!result.ok) {
          if (result.status === 401) { openAuthGate("comment", extractDetail(result.text, "Please sign in to comment.")); return; }
          var message = extractDetail(result.text, "Could not post comment.");
          toast(message, "error");
          return;
        }

        var payload = result.payload;
        var list = document.querySelector("[data-comment-list]");
        if (!list) return;
        var emptyNode = list.querySelector("[data-empty-comment-state]");
        if (emptyNode) emptyNode.remove();

        var article = document.createElement("article");
        article.className = "comment-item";
        article.setAttribute("data-comment-item", "true");
        article.setAttribute("data-comment-id", String(payload.comment_id || ""));
        article.innerHTML = '<div class="comment-header">' +
          '<div class="comment-author-block"><span class="comment-avatar">Y</span><strong>Me</strong></div>' +
          '<div class="comment-toolbar"><form method="post" action="/story/comment/' + (payload.comment_id || "") + '/like/" class="comment-like-form" data-comment-like-form data-endpoint="/story/comment/' + (payload.comment_id || "") + '/like/"><input type="hidden" name="csrfmiddlewaretoken" value="' + getCookie("csrftoken") + '"><button type="submit" class="comment-like-btn" data-comment-like-btn data-liked="false" aria-pressed="false" title="Like"><svg viewBox=\"0 0 20 20\" class=\"comment-like-icon\" aria-hidden=\"true\" focusable=\"false\"><path d=\"M10 17s-6.5-4-8-8.2C1 5.8 2.6 3.5 5.2 3.3c1.5-.1 2.9.8 3.6 2 .7-1.2 2.1-2.1 3.6-2 2.6.2 4.2 2.5 3.2 5.5-1.5 4.2-8 8.2-8 8.2z\" stroke-linejoin=\"round\"/></svg><span class="comment-like-count" data-comment-like-count>0</span></button></form><form method="post" action="' + (payload.delete_url || "") + '" class="comment-delete-form" data-comment-delete-form data-endpoint="' + (payload.delete_url || "") + '"><input type="hidden" name="csrfmiddlewaretoken" value="' + getCookie("csrftoken") + '"><button type="submit" class="comment-delete-btn" data-comment-delete-btn aria-label="Delete comment" title="Delete comment">Delete</button></form></div></div>' +
          '<p>' + (payload.content || value) + '</p>' +
          '<small data-comment-like-summary>0 likes</small>';
        list.prepend(article);
        textarea.value = "";
        refreshCommentCount();
        ensureEmptyCommentPlaceholder();
        bottomtoast(payload.detail || "Comment posted.");
      })
      .catch(function () {
        if (submitBtn) {
          submitBtn.disabled = false;
          submitBtn.textContent = submitBtn.dataset.originalText || "Post comment";
        }
        toast("Connection issue. Your comment was not posted.", "error");
      });
  });

  document.addEventListener("submit", function (event) {
    var likeForm = event.target.closest("[data-comment-like-form]");
    if (!likeForm) return;
    event.preventDefault();

    var button = likeForm.querySelector("[data-comment-like-btn]");
    if (!button || button.dataset.pending === "true") return;
    var countNode = likeForm.querySelector("[data-comment-like-count]");
    var oldValue = countNode ? Number(countNode.textContent.trim()) || 0 : 0;
    button.dataset.pending = "true";
    button.disabled = true;

    fetch(likeForm.dataset.endpoint, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        button.dataset.pending = "false";
        button.disabled = false;
        if (!result.ok) {
          if (result.status === 401) { openAuthGate("comment-like", extractDetail(result.text, "Please sign in to like this comment.")); return; }
          toast(extractDetail(result.text, "Could not update your like."), "error");
          return;
        }
        var payload = result.payload;
        var likes = typeof payload.likes === "number" ? payload.likes : oldValue;
        var liked = typeof payload.liked === "boolean" ? payload.liked : button.dataset.liked !== "true";
        button.dataset.liked = liked ? "true" : "false";
        button.setAttribute("aria-pressed", liked ? "true" : "false");
        button.title = liked ? "Unlike" : "Like";
        if (countNode) countNode.textContent = String(likes);
        var summaryNode = likeForm.closest("[data-comment-item]")?.querySelector("[data-comment-like-summary]");
        if (summaryNode) summaryNode.textContent = likes + " like" + (likes === 1 ? "" : "s");
        bottomtoast(payload.detail || (liked ? "Comment liked." : "Like removed."));
      })
      .catch(function () {
        button.dataset.pending = "false";
        button.disabled = false;
        toast("Connection issue. Your like was not saved.", "error");
      });
  });

  document.addEventListener("submit", function (event) {
    var deleteForm = event.target.closest("[data-comment-delete-form]");
    if (!deleteForm) return;
    event.preventDefault();

    var item = deleteForm.closest("[data-comment-item]");
    if (!item) return;

    fetch(deleteForm.dataset.endpoint, {
      method: "POST",
      headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
      credentials: "same-origin",
    })
      .then(readJsonResponse)
      .then(function (result) {
        if (!result.ok) {
          toast(extractDetail(result.text, "Could not delete the comment."), "error");
          return;
        }
        item.remove();
        refreshCommentCount();
        ensureEmptyCommentPlaceholder();
        toast(extractDetail(result.text, "Comment deleted."));
      })
      .catch(function () {
        toast("Connection issue. The comment was not deleted.", "error");
      });
  });

  /* ---------- load more: page bookkeeping around htmx swap ---------- */
  var loadMoreOlder = document.getElementById("load-more-older");
  var loadMoreNewer = document.getElementById("load-more-newer");
  var currentPageLabel = document.getElementById("load-more-index");
  var currentPage = 1;

  function updateLoadMorePager() {
    if (currentPageLabel) {
      currentPageLabel.textContent = String(currentPage);
    }
    if (loadMoreNewer) {
      loadMoreNewer.classList.toggle("is-disabled", currentPage <= 1);
    }
  }

  if (loadMoreOlder && window.htmx) {
    loadMoreOlder.addEventListener("htmx:configRequest", function (event) {
      var nextPage = currentPage + 1;
      currentPage = nextPage;
      updateLoadMorePager();
      event.detail.parameters.page = String(nextPage);
    });
    loadMoreOlder.addEventListener("htmx:beforeRequest", function () {
      loadMoreOlder.classList.add("is-loading");
    });
    loadMoreOlder.addEventListener("htmx:afterSwap", function () {
      loadMoreOlder.classList.remove("is-loading");
      var grid = document.getElementById("story-grid");
      var metas = grid.querySelectorAll(".page-meta");
      var lastMeta = metas[metas.length - 1];
      if (!lastMeta) return;
      var hasMore = lastMeta.dataset.hasMore === "true";
      var nextPage = lastMeta.dataset.nextPage;
      lastMeta.remove();
      if (hasMore && nextPage) {
        loadMoreOlder.dataset.nextPage = nextPage;
      } else {
        loadMoreOlder.closest(".load-more-wrap").remove();
      }
    });
    loadMoreOlder.addEventListener("htmx:responseError", function (event) {
      loadMoreOlder.classList.remove("is-loading");
      var xhr = event.detail && event.detail.xhr;
      var responseText = xhr ? xhr.responseText : "";
      toast(extractDetail(responseText, "Could not load more stories."), "error");
    });
  }

  if (loadMoreNewer) {
    loadMoreNewer.addEventListener("click", function () {
      if (currentPage > 1) {
        currentPage -= 1;
        updateLoadMorePager();
      }
    });
  }

  updateLoadMorePager();

/*  ADMIN AUTHORITY: STAFF RECORD WRITE CONTROLS
    Drives the tribute, role and account status controls on the staff detail
    page. Every control is also guarded server side in ADMIN.views, so a
    disabled button here is a convenience, not the security boundary. */
(function () {
  var shell = document.querySelector(".staff-record-shell");
  if (!shell) return;

  /*  TRIBUTE  */
  var tributeSave = shell.querySelector("[data-tribute-save]");
  var tributeInput = shell.querySelector("[data-tribute-input]");
  var tributeFeedback = shell.querySelector("[data-tribute-feedback]");

  if (tributeSave && tributeInput) {
    tributeSave.addEventListener("click", function () {
      tributeSave.disabled = true;
      say(tributeFeedback, "Saving...", false);

      post(shell.dataset.tributeEndpoint, { tribute_bio: tributeInput.value })
        .then(function (result) {
          say(tributeFeedback, result.data.detail || (result.ok ? "Tribute saved." : "Could not save the tribute."), !result.ok);
        })
        .catch(function () {
          say(tributeFeedback, "Connection issue. The tribute was not saved.", true);
        })
        .finally(function () {
          tributeSave.disabled = false;
        });
    });
  }

  /*  SPECIALITY  */
  var specialitySave = shell.querySelector("[data-speciality-save]");
  var specialityInput = shell.querySelector("[data-speciality-input]");
  var specialityFeedback = shell.querySelector("[data-speciality-feedback]");

  if (specialitySave && specialityInput) {
    specialitySave.addEventListener("click", function () {
      specialitySave.disabled = true;
      say(specialityFeedback, "Saving...", false);

      post(shell.dataset.specialityEndpoint, { speciality: specialityInput.value })
        .then(function (result) {
          say(specialityFeedback, result.data.detail || (result.ok ? "Speciality saved." : "Could not save the speciality."), !result.ok);
          if (result.ok && typeof result.data.speciality_csv === "string") {
            specialityInput.value = result.data.speciality_csv;
          }
        })
        .catch(function () {
          say(specialityFeedback, "Connection issue. The speciality was not saved.", true);
        })
        .finally(function () {
          specialitySave.disabled = false;
        });
    });
  }

  /*  ROLE. Choices are server rendered from SERVICE_INTERNAL.config so nothing
      about the role list is hard coded in this file. */
  var roleSave = shell.querySelector("[data-role-save]");
  var roleInput = shell.querySelector("[data-role-input]");
  var roleFeedback = shell.querySelector("[data-role-feedback]");
  var promotionNode = shell.querySelector("[data-staff-last-promotion]");

  if (roleSave && roleInput) {
    roleSave.addEventListener("click", function () {
      roleSave.disabled = true;
      say(roleFeedback, "Updating...", false);

      post(shell.dataset.roleEndpoint, { role: roleInput.value })
        .then(function (result) {
          say(roleFeedback, result.data.detail || (result.ok ? "Role updated." : "Could not update the role."), !result.ok);
          if (result.ok && result.data.last_promotion && promotionNode) {
            promotionNode.textContent = result.data.last_promotion;
          }
        })
        .catch(function () {
          say(roleFeedback, "Connection issue. The role was not updated.", true);
        })
        .finally(function () {
          roleSave.disabled = false;
        });
    });
  }

  /*  GENDER. Admin only control; choices are server rendered from
      STAFF.models.GENDER_CHOICES so nothing is hard coded here. */
  var genderSave = shell.querySelector("[data-gender-save]");
  var genderInput = shell.querySelector("[data-gender-input]");
  var genderFeedback = shell.querySelector("[data-gender-feedback]");

  if (genderSave && genderInput) {
    genderSave.addEventListener("click", function () {
      genderSave.disabled = true;
      say(genderFeedback, "Updating...", false);

      post(shell.dataset.genderEndpoint, { gender: genderInput.value })
        .then(function (result) {
          say(genderFeedback, result.data.detail || (result.ok ? "Gender updated." : "Could not update the gender."), !result.ok);
          if (result.ok && typeof result.data.gender === "string") {
            genderInput.value = result.data.gender;
          }
        })
        .catch(function () {
          say(genderFeedback, "Connection issue. The gender was not updated.", true);
        })
        .finally(function () {
          genderSave.disabled = false;
        });
    });
  }

  /*  ACCOUNT STATUS. Suspending ends every session the account holds. */
  var statusToggle = shell.querySelector("[data-status-toggle]");
  var statusLabel = shell.querySelector("[data-status-label]");
  var statusFeedback = shell.querySelector("[data-status-feedback]");

  if (statusToggle && !statusToggle.disabled) {
    statusToggle.addEventListener("click", function () {
      var suspending = statusToggle.classList.contains("is-on");
      if (suspending && !window.confirm("Suspend this account? Every active session will end immediately.")) {
        return;
      }

      statusToggle.disabled = true;
      say(statusFeedback, "Working...", false);

      post(shell.dataset.statusEndpoint, {})
        .then(function (result) {
          if (result.ok) {
            statusToggle.classList.toggle("is-on", !!result.data.is_active);
            statusToggle.setAttribute("aria-pressed", result.data.is_active ? "true" : "false");
            if (statusLabel) {
              statusLabel.textContent = result.data.is_active ? "Active" : "Suspended, sessions ended";
            }
          }
          say(statusFeedback, result.data.detail || (result.ok ? "Status updated." : "Could not update the status."), !result.ok);
        })
        .catch(function () {
          say(statusFeedback, "Connection issue. The status was not changed.", true);
        })
        .finally(function () {
          statusToggle.disabled = false;
        });
    });
  }

  /*  ADS DESK ACCESS. Limited flag only; it opens /control/ads/ and never the
      rest of PANEL. The admin detail page is the only place it is changed. */
  var adsAccessToggle = shell.querySelector("[data-ads-access-toggle]");
  var adsAccessLabel = shell.querySelector("[data-ads-access-label]");
  var adsAccessFeedback = shell.querySelector("[data-ads-access-feedback]");

  if (adsAccessToggle && !adsAccessToggle.disabled) {
    adsAccessToggle.addEventListener("click", function () {
      adsAccessToggle.disabled = true;
      say(adsAccessFeedback, "Working...", false);

      post(shell.dataset.adsAccessEndpoint, {})
        .then(function (result) {
          if (result.ok) {
            adsAccessToggle.classList.toggle("is-on", !!result.data.is_ads_staff);
            adsAccessToggle.setAttribute("aria-pressed", result.data.is_ads_staff ? "true" : "false");
            if (adsAccessLabel) {
              adsAccessLabel.textContent = result.data.is_ads_staff
                ? "Can manage advert references"
                : "No ads desk access";
            }
          }
          say(adsAccessFeedback, result.data.detail || (result.ok ? "Ads access updated." : "Could not update ads access."), !result.ok);
        })
        .catch(function () {
          say(adsAccessFeedback, "Connection issue. Ads access was not changed.", true);
        })
        .finally(function () {
          adsAccessToggle.disabled = false;
        });
    });
  }

  /*  SEND MAIL. One email to THIS staff member. The recipient is decided by the
      server from the staff id in the endpoint, nothing here can change it. */
  var mailBlock = shell.querySelector("[data-mail-block]");
  var mailSend = mailBlock && mailBlock.querySelector("[data-mail-send]");

  if (mailSend && !mailSend.disabled) {
    var mailSubject = mailBlock.querySelector("[data-mail-subject]");
    var mailBody = mailBlock.querySelector("[data-mail-body]");
    var mailFeedback = mailBlock.querySelector("[data-mail-feedback]");

    mailSend.addEventListener("click", function () {
      var subject = mailSubject.value.trim();
      var body = mailBody.value.trim();
      if (!subject || !body) {
        say(mailFeedback, "Enter an email heading and a message.", true);
        return;
      }
      var who = mailBlock.dataset.mailRecipient || "this staff member";
      if (!window.confirm("Send this email to " + who + "?")) return;

      mailSend.disabled = true;
      say(mailFeedback, "Sending...", false);

      post(shell.dataset.mailEndpoint, { subject: subject, body: body })
        .then(function (result) {
          if (result.ok) {
            mailSubject.value = "";
            mailBody.value = "";
          }
          say(mailFeedback, result.data.detail || (result.ok ? "Email sent." : "Could not send the email."), !result.ok);
        })
        .catch(function () {
          say(mailFeedback, "Connection issue. The email may not have been sent.", true);
        })
        .finally(function () {
          mailSend.disabled = false;
        });
    });
  }
})();

/*  PROFILE PAGE: OWN ROLE, LOG OUT ALL SESSIONS, ADD STAFF
    The profile page has no .staff-record-shell so the block above returns
    early there; these handlers live in their own scope. Every guard here is
    also enforced server side, in ADMIN.views and HOME.views. */
(function () {
  "use strict";

  /*  OWN ROLE: an admin sets their own role from their own profile. */
  var ownRoleSave = document.querySelector("[data-own-role-save]");
  var ownRoleInput = document.querySelector("[data-own-role-input]");
  var ownRoleFeedback = document.querySelector("[data-own-role-feedback]");

  if (ownRoleSave && ownRoleInput) {
    ownRoleSave.addEventListener("click", function () {
      ownRoleSave.disabled = true;
      say(ownRoleFeedback, "Updating...", false);

      post(ownRoleSave.dataset.endpoint, { role: ownRoleInput.value })
        .then(function (result) {
          say(ownRoleFeedback, result.data.detail || (result.ok ? "Role updated." : "Could not update the role."), !result.ok);
        })
        .catch(function () {
          say(ownRoleFeedback, "Connection issue. The role was not updated.", true);
        })
        .finally(function () {
          ownRoleSave.disabled = false;
        });
    });
  }

  /*  LOG OUT ALL SESSIONS: destructive from the user's point of view, so it
      confirms first, and the successful response redirects to the login page
      because the session that clicked is gone with the rest. */
  var logoutAllBtn = document.querySelector("[data-logout-all-sessions]");
  var logoutAllFeedback = document.querySelector("[data-logout-all-feedback]");

  if (logoutAllBtn) {
    logoutAllBtn.addEventListener("click", function () {
      if (!window.confirm("End every session for this account? You will be signed out on this device too. Only Do This Is You Need To LogOut From Every Single Place You Are Logged In Else Use The Logout btn in the header")) {
        return;
      }

      logoutAllBtn.disabled = true;
      say(logoutAllFeedback, "Signing out...", false);

      post(logoutAllBtn.dataset.endpoint, {})
        .then(function (result) {
          if (result.ok) {
            window.location.href = (result.data && result.data.redirect_to) || "/auth/login/";
            return;
          }
          logoutAllBtn.disabled = false;
          say(logoutAllFeedback, result.data.detail || "Could not sign out the sessions.", true);
        })
        .catch(function () {
          logoutAllBtn.disabled = false;
          say(logoutAllFeedback, "Connection issue. Sessions were not ended.", true);
        });
    });
  }

  /*  EMAIL CATEGORY PREFERENCES: the tag control under the profile logout.
      Each add/remove posts exactly one change (CSRF-protected), then re-fetches
      the server-rendered tag list over a plain GET and swaps it in -- so the UI
      always mirrors the database and the page itself never reloads. Removing
      the last category comes back flagged `reset`, because the server turns
      everything back on and tells the reader where the real off switch is. */
  document.addEventListener("click", function (event) {
    var tag = event.target.closest("[data-cat-action]");
    if (!tag || tag.dataset.pending === "true") return;

    var box = tag.closest("[data-category-prefs]");
    if (!box) return;

    var toggleUrl = box.dataset.toggleUrl;
    var prefsUrl = box.dataset.prefsUrl;
    if (!toggleUrl || !prefsUrl) return;

    tag.dataset.pending = "true";
    tag.classList.add("is-pending");

    fetch(toggleUrl, {
      method: "POST",
      headers: {
        "X-CSRFToken": getCookie("csrftoken"),
        "X-Requested-With": "XMLHttpRequest",
        "Content-Type": "application/json",
      },
      credentials: "same-origin",
      body: JSON.stringify({
        category: tag.dataset.catName || "",
        action: tag.dataset.catAction,
      }),
    })
      .then(readJsonResponse)
      .then(function (result) {
        if (!result.ok) {
          tag.dataset.pending = "false";
          tag.classList.remove("is-pending");
          toast(extractDetail(result.text, "Could not update that category."), "error");
          return;
        }

        var payload = result.payload;

        return fetch(prefsUrl, {
          headers: { "X-Requested-With": "XMLHttpRequest" },
          credentials: "same-origin",
        })
          .then(function (response) {
            return response.ok ? response.text() : null;
          })
          .then(function (html) {
            if (html && html.indexOf("data-category-prefs") !== -1) {
              var current = document.querySelector("[data-category-prefs]");
              if (current) current.outerHTML = html;
            }
            if (payload.reset) {
              toast(payload.detail || "All categories are back on.");
              if (payload.hint) bottomToast(payload.hint, "info");
            } else {
              toast(payload.detail || "Category preference updated.");
            }
          });
      })
      .catch(function () {
        tag.dataset.pending = "false";
        tag.classList.remove("is-pending");
        toast("Connection issue. That category was not changed.", "error");
      });
  });

  /*  ADD STAFF: full page form on its own route, submitted the same AJAX way
      as every other form here so the feedback pattern stays one pattern. */
  var createForm = document.querySelector("[data-staff-create-form]");

  if (createForm) {
    createForm.addEventListener("submit", function (event) {
      event.preventDefault();

      var submitBtn = createForm.querySelector("[data-staff-create-btn]");
      if (submitBtn && submitBtn.dataset.pending === "true") return;

      if (submitBtn) {
        submitBtn.dataset.pending = "true";
        submitBtn.disabled = true;
        submitBtn.classList.add("is-pending");
      }

      fetch(createForm.dataset.endpoint || createForm.action, {
        method: "POST",
        headers: {
          "X-CSRFToken": getCookie("csrftoken"),
          "X-Requested-With": "XMLHttpRequest",
          "Accept": "application/json",
        },
        credentials: "same-origin",
        body: new FormData(createForm),
      })
        .then(readJsonResponse)
        .then(function (result) {
          if (result.ok && result.payload.redirect_to) {
            window.location.href = result.payload.redirect_to;
            return;
          }
          if (submitBtn) {
            submitBtn.dataset.pending = "false";
            submitBtn.disabled = false;
            submitBtn.classList.remove("is-pending");
          }
          if (typeof window.bottomtoast === "function") {
            window.bottomtoast(
              result.payload.detail || (result.ok ? "Staff account created." : "Could not create the staff account."),
              result.ok ? "success" : "error"
            );
          }
        })
        .catch(function () {
          if (submitBtn) {
            submitBtn.dataset.pending = "false";
            submitBtn.disabled = false;
            submitBtn.classList.remove("is-pending");
          }
          if (typeof window.bottomtoast === "function") {
            window.bottomtoast("Connection issue. The staff account was not created.", "error");
          }
        });
    });
  }

  var convertCard = document.querySelector("[data-staff-convert-card]");
  if (convertCard) {
    var searchForm = convertCard.querySelector("[data-staff-convert-search-form]");
    var convertForm = convertCard.querySelector("[data-staff-convert-form]");
    var matchLabel = convertCard.querySelector("[data-staff-convert-match]");
    var confirmedEmail = convertCard.querySelector("[data-staff-convert-confirmed-email]");

    if (searchForm && convertForm && matchLabel && confirmedEmail) {
      var searchEmail = searchForm.querySelector('input[name="email"]');
      if (searchEmail) {
        searchEmail.addEventListener("input", function () {
          convertForm.hidden = true;
          confirmedEmail.value = "";
        });
      }

      searchForm.addEventListener("submit", function (event) {
        event.preventDefault();

        var searchBtn = searchForm.querySelector("[data-staff-convert-search-btn]");
        if (searchBtn && searchBtn.dataset.pending === "true") return;
        if (searchBtn) {
          searchBtn.dataset.pending = "true";
          searchBtn.disabled = true;
          searchBtn.classList.add("is-pending");
        }
        convertForm.hidden = true;
        convertForm.reset();

        fetch(convertCard.dataset.searchEndpoint || searchForm.action, {
          method: "POST",
          headers: {
            "X-CSRFToken": getCookie("csrftoken"),
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json",
          },
          credentials: "same-origin",
          body: new FormData(searchForm),
        })
          .then(readJsonResponse)
          .then(function (result) {
            if (!result.ok) {
              if (typeof window.bottomtoast === "function") {
                window.bottomtoast(result.payload.detail || "Could not find that user.", "error");
              }
              return;
            }
            confirmedEmail.value = result.payload.email;
            matchLabel.textContent = "Found " + result.payload.email + ". Complete the profile details to convert this account.";
            convertForm.hidden = false;
            if (typeof window.bottomtoast === "function") {
              window.bottomtoast(result.payload.detail || "User found.", "success");
            }
          })
          .catch(function () {
            if (typeof window.bottomtoast === "function") {
              window.bottomtoast("Connection issue. The user could not be searched.", "error");
            }
          })
          .then(function () {
            if (searchBtn) {
              searchBtn.dataset.pending = "false";
              searchBtn.disabled = false;
              searchBtn.classList.remove("is-pending");
            }
          });
      });

      convertForm.addEventListener("submit", function (event) {
        event.preventDefault();

        var convertBtn = convertForm.querySelector("[data-staff-convert-btn]");
        if (convertBtn && convertBtn.dataset.pending === "true") return;
        if (convertBtn) {
          convertBtn.dataset.pending = "true";
          convertBtn.disabled = true;
          convertBtn.classList.add("is-pending");
        }

        fetch(convertCard.dataset.convertEndpoint || convertForm.action, {
          method: "POST",
          headers: {
            "X-CSRFToken": getCookie("csrftoken"),
            "X-Requested-With": "XMLHttpRequest",
            "Accept": "application/json",
          },
          credentials: "same-origin",
          body: new FormData(convertForm),
        })
          .then(readJsonResponse)
          .then(function (result) {
            if (result.ok && result.payload.redirect_to) {
              window.location.href = result.payload.redirect_to;
              return;
            }
            if (typeof window.bottomtoast === "function") {
              window.bottomtoast(result.payload.detail || "Could not convert this user to an author.", "error");
            }
          })
          .catch(function () {
            if (typeof window.bottomtoast === "function") {
              window.bottomtoast("Connection issue. The user was not converted.", "error");
            }
          })
          .then(function () {
            if (convertBtn) {
              convertBtn.dataset.pending = "false";
              convertBtn.disabled = false;
              convertBtn.classList.remove("is-pending");
            }
          });
      });
    }
  }
  /* ---------- newsletter popup: bottom-sheet, scroll-triggered, dismissible ---------- */
  (function () {
    var popup = document.querySelector("[data-newsletter-popup]");
    if (!popup) return; // not rendered for this page/user (see newsletter_popup.html)

    var STORAGE_KEY = "abureport-newsletter-popup-state";
    var ONCE_PER_DAY_MS = 24 * 60 * 60 * 1000; // asked at most once per day, even if the visitor just ignores it
    var DISMISS_MS = 3 * 24 * 60 * 60 * 1000; // re-offer 3 days after a manual dismiss (longer than the daily rule)
    var FALLBACK_DELAY_MS = 13000; // used only when the page can't scroll at all (delayed by +5s)

    function readState() {
      try { return localStorage.getItem(STORAGE_KEY); } catch (e) { return null; }
    }
    function writeState(value) {
      try { localStorage.setItem(STORAGE_KEY, value); } catch (e) { /* storage unavailable, ignore */ }
    }

    var state = readState();
    if (state === "subscribed") return; // already subscribed, never ask again
    if (state && state !== "subscribed" && Number(state) > Date.now()) return; // still inside a dismiss cooldown

    var endpoint = popup.dataset.endpoint;
    var threshold = parseFloat(popup.dataset.scrollThreshold);
    if (isNaN(threshold) || threshold <= 0 || threshold > 1) threshold = 0.4;
    var targetSelector = popup.dataset.scrollTarget;
    var targetEl = targetSelector ? document.querySelector(targetSelector) : null;

    var form = popup.querySelector("[data-newsletter-popup-form]");
    var emailInput = document.getElementById("newsletter-popup-email");
    var statusEl = document.getElementById("newsletter-popup-status");
    var submitBtn = form ? form.querySelector(".newsletter-popup-submit") : null;
    var shown = false;

    function showPopup() {
      if (shown) return;
      shown = true;
      popup.classList.add("is-visible");
      popup.setAttribute("aria-hidden", "false");
      window.removeEventListener("scroll", onScroll);
      // remember that it was shown, so reloads and other pages stay quiet for a day
      writeState(String(Date.now() + ONCE_PER_DAY_MS));
    }

    function hidePopup(persistDismiss) {
      popup.classList.remove("is-visible");
      popup.setAttribute("aria-hidden", "true");
      if (persistDismiss) writeState(String(Date.now() + DISMISS_MS));
    }

    function scrollProgress() {
      if (targetEl) {
        var rect = targetEl.getBoundingClientRect();
        var elTop = rect.top + window.scrollY;
        var elHeight = targetEl.offsetHeight || 1;
        return (window.scrollY + window.innerHeight - elTop) / elHeight;
      }
      var doc = document.documentElement;
      var maxScroll = doc.scrollHeight - window.innerHeight;
      if (maxScroll <= 0) return -1; // page too short to scroll, caller falls back to a timer
      return window.scrollY / maxScroll;
    }

    var scrollTicking = false;
    function onScroll() {
      if (scrollTicking) return;
      scrollTicking = true;
      window.requestAnimationFrame(function () {
        scrollTicking = false;
        var progress = scrollProgress();
        if (progress >= threshold) showPopup();
      });
    }

    if (scrollProgress() === -1) {
      window.setTimeout(showPopup, FALLBACK_DELAY_MS);
    } else {
      window.addEventListener("scroll", onScroll, { passive: true });
      onScroll(); // covers a visitor who is already past the threshold on load
    }

    popup.querySelectorAll("[data-newsletter-popup-close]").forEach(function (btn) {
      btn.addEventListener("click", function () { hidePopup(true); });
    });

    if (emailInput) {
      emailInput.addEventListener("input", function () {
        emailInput.classList.remove("is-invalid");
      });
    }

    if (form) {
      form.addEventListener("submit", function (event) {
        event.preventDefault();
        var email = emailInput.value.trim();
        var validEmail = /^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email);

        if (!validEmail) {
          emailInput.classList.add("is-invalid");
          statusEl.textContent = "Enter a valid email address.";
          statusEl.className = "newsletter-popup-status is-error";
          return;
        }

        var body = new FormData(form);
        submitBtn.disabled = true;
        statusEl.textContent = "";
        statusEl.className = "newsletter-popup-status";

        fetch(endpoint, {
          method: "POST",
          headers: { "X-CSRFToken": getCookie("csrftoken"), "X-Requested-With": "XMLHttpRequest" },
          credentials: "same-origin",
          body: body,
        })
          .then(readJsonResponse)
          .then(function (result) {
            submitBtn.disabled = false;
            if (result.ok) {
              statusEl.textContent = extractDetail(result.text, "Subscribed. Check your inbox.");
              statusEl.className = "newsletter-popup-status is-ok";
              writeState("subscribed");
              window.setTimeout(function () { hidePopup(false); }, 1800);
            } else {
              emailInput.classList.add("is-invalid");
              statusEl.textContent = extractDetail(result.text, "Something went wrong.");
              statusEl.className = "newsletter-popup-status is-error";
            }
          })
          .catch(function () {
            submitBtn.disabled = false;
            statusEl.textContent = "Network Error. Please try again.";
            statusEl.className = "newsletter-popup-status is-error";
          });
      });
    }
  })();

  /* ---------- inline story videos (vidl / vidr / vidc) ----------
     The <video> autoplays muted on a loop and carries no native control bar;
     two buttons are rendered over it -- the play/pause button
     (data-video-toggle) and the sound button (data-video-sound). This keeps
     the figure's `is-paused` / `is-muted` classes in sync so CSS swaps the
     glyphs, even when autoplay was blocked or the reader pauses via the
     keyboard or a screen reader.

     SOUND RULE: sound is off by default, and the reader can only hear a
     video while that video is actually on screen. When the reader switches
     sound on, the video unmutes and plays aloud while at least some of it is
     visible; as soon as it scrolls out of view it goes silent again (the
     reader's choice to hear it is remembered, so sound returns when the
     video comes back into view, until the reader mutes it). An
     IntersectionObserver enforces this; the check is repeated in the click
     handler and in sync() so near-the-fold states are correct immediately. */
  (function initStoryVideos() {
    var IN_VIEW_RATIO = 0.15;

    function isVideoInView(video) {
      var rect = video.getBoundingClientRect();
      var height = rect.height;
      if (!height) return false;
      var viewportH = window.innerHeight || document.documentElement.clientHeight;
      var visible = Math.min(rect.bottom, viewportH) - Math.max(rect.top, 0);
      return visible > 0 && (visible / height) >= IN_VIEW_RATIO;
    }

    function sync(video) {
      var figure = video.closest(".story-inline-video");
      if (!figure) return;
      figure.classList.toggle("is-paused", video.paused);
      var playButton = figure.querySelector("[data-video-toggle]");
      if (playButton) playButton.setAttribute("aria-label", video.paused ? "Play video" : "Pause video");
      figure.classList.toggle("is-muted", !!video.muted);
      var soundButton = figure.querySelector("[data-video-sound]");
      if (soundButton) soundButton.setAttribute("aria-label", video.muted ? "Unmute video" : "Mute video");
    }

    function syncAll() {
      document.querySelectorAll(".story-inline-video video").forEach(function (video) {
        sync(video);
      });
    }

    /* Watch every inline video and keep the sound rule honest: a video the
       reader chose to hear only plays aloud while it is on screen. The
       observer is rebuilt on story-video:sync because the editor live
       preview replaces its markup on every save. */
    var observer = null;

    function observeAll() {
      if (observer) observer.disconnect();
      if (!("IntersectionObserver" in window)) return;
      observer = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          var video = entry.target;
          var figure = video.closest(".story-inline-video");
          if (!figure) return;
          if (figure.dataset.videoSound === "on") {
            video.muted = !entry.isIntersecting;
          }
          sync(video);
        });
      }, { threshold: IN_VIEW_RATIO });
      document.querySelectorAll(".story-inline-video video").forEach(function (video) {
        observer.observe(video);
      });
    }

    document.addEventListener("click", function (event) {
      var target = event.target;
      var playButton = target && target.closest ? target.closest("[data-video-toggle]") : null;
      if (playButton) {
        var figure = playButton.closest(".story-inline-video");
        var video = figure && figure.querySelector("video");
        if (!video) return;
        event.preventDefault();
        if (video.paused) {
          var played = video.play();
          if (played && played.catch) played.catch(function () { /* autoplay blocked */ });
        } else {
          video.pause();
        }
        return;
      }

      var soundButton = target && target.closest ? target.closest("[data-video-sound]") : null;
      if (!soundButton) return;
      var soundFigure = soundButton.closest(".story-inline-video");
      var soundVideo = soundFigure && soundFigure.querySelector("video");
      if (!soundVideo) return;
      event.preventDefault();
      var wantsSound = !!soundVideo.muted; /* currently muted -> turning sound on */
      soundFigure.dataset.videoSound = wantsSound ? "on" : "off";
      if (wantsSound && !isVideoInView(soundVideo)) {
        /* sound may only play for a video that is on screen; keep it silent
           until it scrolls into view, the observer picks it up from here */
        soundVideo.muted = true;
      } else {
        soundVideo.muted = !wantsSound;
      }
      sync(soundVideo);
    });

    /* media events do not bubble, so listen during the capture phase */
    document.addEventListener("play", function (event) {
      if (event.target && event.target.tagName === "VIDEO") sync(event.target);
    }, true);
    document.addEventListener("pause", function (event) {
      if (event.target && event.target.tagName === "VIDEO") sync(event.target);
    }, true);

    /* the editor live preview rebuilds its markup on every save, so re-sync
       and re-observe whenever it asks us to (see renderPreview in the
       editor scripts) */
    document.addEventListener("story-video:sync", function () {
      syncAll();
      observeAll();
    });

    if (document.readyState === "loading") {
      document.addEventListener("DOMContentLoaded", function () {
        syncAll();
        observeAll();
      });
    } else {
      syncAll();
      observeAll();
    }
  })();

  /* ---------- video theatre (tap a video to widen it) ----------
     Tapping a story inline video (vidl/vidr/vidc) or an archive video tile
     opens the same much-wider overlay player. The clip is read from the
     tapped element -- its src, or the archive tile's data-src so a video
     still downloads only when it is actually wanted. The tap is the user
     gesture that lets the sound start straight away. The native bar
     handles play/pause, the scrub bar and volume; the speed row adds
     0.5x / 1x / 2x / 10x. Escape, the close button or a tap on the dark
     backdrop closes it and, if the tapped clip was playing, resumes it.

     This lives here rather than per-page because both the story pages and
     the archive (which extends base.html) already defer this same file. */
  (function initVideoTheatre() {
    var SPEEDS = [0.5, 1, 2, 10];
    var SOURCE_SELECTOR = ".story-inline-video video, .story-inline-video iframe.story-inline-video-embed, .archive-videotile video";

    var overlay = null;
    var stageVideo = null;
    var stageFrame = null;
    var speedButtons = [];
    var sourceVideo = null;
    var sourceWasPlaying = false;
    var lastFocus = null;

    function setSpeed(rate) {
      if (stageVideo) stageVideo.playbackRate = rate;
      speedButtons.forEach(function (btn) {
        var active = Number(btn.getAttribute("data-speed")) === rate;
        btn.classList.toggle("is-active", active);
        btn.setAttribute("aria-pressed", active ? "true" : "false");
      });
    }

    function build() {
      if (overlay) return;
      overlay = document.createElement("div");
      overlay.className = "video-theatre";
      overlay.setAttribute("hidden", "");
      overlay.innerHTML =
        '<div class="video-theatre-stage">' +
          '<button type="button" class="video-theatre-close" data-theatre-close aria-label="Close video">' +
            '<svg viewBox="0 0 24 24" width="20" height="20" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" aria-hidden="true"><path d="M6 6l12 12M18 6L6 18"/></svg>' +
          '</button>' +
          '<div class="video-theatre-media" data-theatre-media></div>' +
          '<div class="video-theatre-tools" data-theatre-tools role="group" aria-label="Playback speed"></div>' +
        '</div>';
      document.body.appendChild(overlay);

      stageVideo = null;
      stageFrame = null;
      var tools = overlay.querySelector("[data-theatre-tools]");
      SPEEDS.forEach(function (rate) {
        var btn = document.createElement("button");
        btn.type = "button";
        btn.className = "video-theatre-speed";
        btn.setAttribute("data-speed", String(rate));
        btn.textContent = rate + "x";
        tools.appendChild(btn);
        speedButtons.push(btn);
      });
      setSpeed(1);

      overlay.addEventListener("click", function (event) {
        var target = event.target;
        if (target === overlay) { close(); return; }
        if (!target.closest) return;
        if (target.closest("[data-theatre-close]")) { event.preventDefault(); close(); return; }
        var speedBtn = target.closest(".video-theatre-speed");
        if (speedBtn) { event.preventDefault(); setSpeed(Number(speedBtn.getAttribute("data-speed"))); }
      });
    }

    function open(source) {
      if (!source) return;
      build();
      sourceVideo = null;
      var isFrame = source.tagName === "IFRAME";
      if (!isFrame) {
        sourceVideo = source;
        sourceWasPlaying = !source.paused;
        try { source.pause(); } catch (err) { /* already stopped */ }
      }

      var media = overlay.querySelector("[data-theatre-media]");
      if (!media) return;
      media.innerHTML = "";

      if (isFrame) {
        var srcFrame = source.getAttribute("src") || "";
        if (!srcFrame) return;
        var iframe = document.createElement("iframe");
        iframe.className = "video-theatre-embed";
        iframe.setAttribute("src", srcFrame);
        iframe.setAttribute("allowfullscreen", "");
        iframe.setAttribute("allow", "autoplay; encrypted-media; picture-in-picture; fullscreen");
        iframe.setAttribute("referrerpolicy", "strict-origin-when-cross-origin");
        iframe.setAttribute("title", source.getAttribute("title") || "Video");
        media.appendChild(iframe);
        stageFrame = iframe;
        stageVideo = null;
        overlay.classList.add("video-theatre--embed");
      } else {
        var src = source.getAttribute("src") || source.getAttribute("data-src") || "";
        if (!src) {
          var sourceTag = source.querySelector("source");
          if (sourceTag) src = sourceTag.getAttribute("src") || "";
        }
        if (!src) return;
        var videoEl = document.createElement("video");
        videoEl.className = "video-theatre-el";
        videoEl.setAttribute("controls", "");
        videoEl.setAttribute("playsinline", "");
        videoEl.setAttribute("preload", "metadata");
        videoEl.setAttribute("src", src);
        media.appendChild(videoEl);
        stageVideo = videoEl;
        stageFrame = null;
        overlay.classList.remove("video-theatre--embed");
        stageVideo.muted = false;
        stageVideo.volume = 1;
        if (stageVideo.currentSrc === src) {
          try { stageVideo.currentTime = source.currentTime || 0; } catch (err) {}
        } else {
          stageVideo.load();
        }
        setSpeed(1);
        var played = stageVideo.play();
        if (played && played.catch) played.catch(function () { /* gesture blocked */ });
      }

      lastFocus = document.activeElement;
      overlay.hidden = false;
      document.body.classList.add("video-theatre-open");
      var closeBtn = overlay.querySelector("[data-theatre-close]");
      if (closeBtn) closeBtn.focus({ preventScroll: true });
    }

    function close() {
      if (!overlay || overlay.hidden) return;
      if (stageVideo) {
        try { stageVideo.pause(); } catch (err) {}
        try { stageVideo.removeAttribute("src"); stageVideo.load(); } catch (err) {}
      }
      if (stageFrame) {
        try { stageFrame.removeAttribute("src"); stageFrame.setAttribute("src", "about:blank"); } catch (err) {}
      }
      setSpeed(1);
      overlay.hidden = true;
      document.body.classList.remove("video-theatre-open");
      if (sourceVideo && sourceWasPlaying) {
        try {
          var resumed = sourceVideo.play();
          if (resumed && resumed.catch) resumed.catch(function () { /* autoplay blocked */ });
        } catch (err) { /* ignore */ }
      }
      sourceVideo = null;
      var focusBack = lastFocus;
      lastFocus = null;
      if (focusBack && document.contains(focusBack) && focusBack.focus) {
        try { focusBack.focus({ preventScroll: true }); } catch (err) {}
      }
    }

    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || !target.closest) return;
      /* the story/archive play, pause and sound buttons keep their own job */
      if (target.closest("[data-video-toggle], [data-video-sound], [data-archive-video-toggle]")) return;
      var video = target.closest(SOURCE_SELECTOR);
      if (!video) return;
      event.preventDefault();
      open(video);
    });

    document.addEventListener("keydown", function (event) {
      if (event.key !== "Escape" || !overlay || overlay.hidden) return;
      event.preventDefault();
      close();
    });
  })();
})();

  /* Advert rail: ask the click endpoint first so a paid advert that was saved
     without a subdomain (a legacy/setup error) reports JSON instead of
     dumping raw JSON in the browser. The toast keeps the reader on this page. */
  document.addEventListener("click", function (event) {
    var link = event.target.closest && event.target.closest("a[data-ad-click]");
    if (!link || event.defaultPrevented || event.button !== 0) return;
    if (event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
    var url = link.getAttribute("href") || "";
    if (!url || url.charAt(0) === "#" || url.slice(0, 4) === "http") return;
    event.preventDefault();
    var checkUrl = url + (url.indexOf("?") === -1 ? "?" : "&") + "check=1";
    fetch(checkUrl, { credentials: "same-origin", headers: { "Accept": "application/json" } })
      .then(function (response) {
        return response.json().catch(function () { return null; }).then(function (data) {
          if (!response.ok || !data || !data.ok) {
            window.bottomtoast((data && data.detail) || "this ads was not set properly", "error");
            return;
          }
          window.location.assign(data.target || url);
        });
      })
      .catch(function () { window.location.assign(url); });
  });
})();
