(function () {
  "use strict";

  /* Guest gate: when a signed out visitor taps like, comment, save or follow, the
     server answers 401 and interactions.js calls AbuAuthGate.open(kind). A blurred
     popup then holds the create account / sign in card (an iframe on /auth/gate/).
     When the iframe reports that a session now exists, the popup closes and a
     success toast tells the reader to go ahead with what they were doing. No page
     reload: the popup simply goes away. */

  var GATE_URL = "/auth/gate/";

  /* Copy per action. Edit the words here, nothing else reads them. */
  var COPY = {
    like: {
      title: "Show The Author Some Love.",
      hook: "Create an account or sign in.",
      verb: "like this story"
    },
    comment: {
      title: "We Want Your Take On This.",
      hook: "Create an account or sign in.",
      verb: "post your comment"
    },
    "comment-like": {
      title: "Sign in to like a comment.",
      hook: "Create an account or sign in.",
      verb: "like this comment"
    },
    bookmark: {
      title: "Save the Story For Later.",
      hook: "Create an account or sign in.",
      verb: "save this story"
    },
    follow: {
      title: "Follow This Author To Receive Updates.",
      hook: "Create an account or sign in.",
      verb: "follow this author"
    },
    personalized: {
      title: "Personalized feed",
      hook: "We need you to sign in so we can personalize the kind of content you see in your personalized feeds.",
      verb: "open your personalized feed"
    }
  };
  var FALLBACK = {
    title: "Sign in to continue.",
    hook: "Create an account or sign in.",
    verb: "continue"
  };

  var root = null;      /* overlay element */
  var frame = null;     /* iframe */
  var current = null;   /* copy for the open gate */
  var lastFocus = null;
  var closeTimer = null;
  var redirectAfterAuth = null; /* only set when this gate is a feed gate */

  function build() {
    root = document.createElement("div");
    root.className = "auth-gate";
    root.setAttribute("role", "dialog");
    root.setAttribute("aria-modal", "true");
    root.setAttribute("aria-labelledby", "auth-gate-title");
    root.innerHTML =
      '<div class="auth-gate-card is-loading" data-gate-card>' +
        '<button type="button" class="auth-gate-close" data-gate-close aria-label="Close">' +
          '<svg viewBox="0 0 20 20" aria-hidden="true"><path d="M5 5l10 10M15 5L5 15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"/></svg>' +
        '</button>' +
        '<p class="auth-gate-eyebrow">Members</p>' +
        '<h2 class="auth-gate-title" id="auth-gate-title" data-gate-title></h2>' +
        '<p class="auth-gate-hook" data-gate-hook></p>' +
        '<div class="auth-gate-frame-wrap"><iframe class="auth-gate-frame" title="Create an account or sign in" data-gate-frame></iframe></div>' +
      '</div>';
    document.body.appendChild(root);

    root.addEventListener("click", function (event) {
      if (event.target === root || event.target.closest("[data-gate-close]")) close();
    });
    frame = root.querySelector("[data-gate-frame]");
    frame.addEventListener("load", function () {
      root.querySelector("[data-gate-card]").classList.remove("is-loading");
    });
  }

  function open(kind, redirectTo) {
    if (root && root.classList.contains("is-open")) return;
    window.clearTimeout(closeTimer);
    current = COPY[kind] || FALLBACK;
    lastFocus = document.activeElement;
    redirectAfterAuth = redirectTo || null;

    if (!root) build();
    root.querySelector("[data-gate-title]").textContent = current.title;
    root.querySelector("[data-gate-hook]").textContent = current.hook;

    /* A fresh iframe each time: forms empty, CSRF pair current. */
    root.querySelector("[data-gate-card]").classList.add("is-loading");
    frame.style.height = "";
    frame.src = GATE_URL + (redirectAfterAuth ? "?to=" + encodeURIComponent(redirectAfterAuth) : "");

    root.style.display = "flex";
    document.documentElement.classList.add("auth-gate-locked");
    /* Two frames so the blur and the card animate in from their start state. */
    window.requestAnimationFrame(function () {
      window.requestAnimationFrame(function () {
        root.classList.add("is-open");
        var closeBtn = root.querySelector("[data-gate-close]");
        if (closeBtn) closeBtn.focus({ preventScroll: true });
      });
    });
  }

  function close(restoreFocus) {
    if (!root || !root.classList.contains("is-open")) return;
    root.classList.remove("is-open");
    document.documentElement.classList.remove("auth-gate-locked");
    closeTimer = window.setTimeout(function () {
      root.style.display = "none";
      frame.src = "about:blank";
    }, 260);
    if (restoreFocus !== false && lastFocus && typeof lastFocus.focus === "function") {
      try { lastFocus.focus({ preventScroll: true }); } catch (e) {}
    }
  }

  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape" && root && root.classList.contains("is-open")) close();
  });

  window.addEventListener("message", function (event) {
    if (!frame || event.origin !== window.location.origin || event.source !== frame.contentWindow) return;
    var data = event.data;
    if (!data || data.source !== "abureport-auth-gate") return;

    if (data.type === "height" && typeof data.value === "number") {
      frame.style.height = Math.min(Math.max(data.value, 220), 520) + "px";
      return;
    }
    if (data.type !== "success") return;

    /* The personalized feed gate is the one flow that must continue onto the
       page the reader asked for instead of closing back onto the landing page. */
    if (redirectAfterAuth) {
      window.location.href = data.redirect_to || redirectAfterAuth;
      return;
    }

    var verb = (current || FALLBACK).verb;
    var message = (data.mode === "register" ? "Account created. " : "Signed in. ") +
      (verb === "continue" ? "You can continue." : "You can now " + verb + ".");

    /* No full page reload: just close the popup and say what happened. The
       action that opened the gate can be retried right away. */
    close(false);
    if (typeof window.AbuToast === "function") {
      window.setTimeout(function () { window.bottomtoast(message, "success"); }, 120);
    }
  });

  /* The navbar and landing prompt point at /personalized/. Signed-out readers
     get the same sign-in card instead of a dead-end page. */
  document.addEventListener("click", function (event) {
    var trigger = event.target.closest("[data-auth-gate='personalized']");
    if (!trigger) return;
    event.preventDefault();
    open(
      "personalized",
      trigger.getAttribute("data-auth-redirect") || trigger.getAttribute("href")
    );
  });

  window.AbuAuthGate = { open: open, close: close };
})();
