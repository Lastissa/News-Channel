(function () {
  "use strict";

  var widget = document.querySelector("[data-year-wrap-widget]");
  if (!widget) return;

  var returnStorageKey = "abureport-year-wrap-return-url";
  var launchLinks = widget.querySelectorAll(".year-wrap-launcher, .year-wrap-cta");
  Array.prototype.forEach.call(launchLinks, function (link) {
    link.addEventListener("click", function () {
      try {
        window.sessionStorage.setItem(returnStorageKey, window.location.href);
      } catch (error) {
        return;
      }
    });
  });

  var invitation = widget && widget.querySelector("[data-year-wrap-invite]");
  if (!invitation || widget.dataset.prompt !== "true") return;
  var launcher = widget.querySelector(".year-wrap-launcher");

  var storageKey = "abureport-year-wrap-dismissed-until";
  var cooldownMs = 60 * 60 * 1000;
  var dismissedUntil = 0;
  try {
    dismissedUntil = Number(window.sessionStorage.getItem(storageKey) || 0);
  } catch (error) {
    dismissedUntil = 0;
  }
  if (dismissedUntil > Date.now()) return;

  var closeButton = invitation.querySelector("[data-year-wrap-dismiss]");
  var previousOverflow = document.body.style.overflow;

  function dismiss() {
    invitation.hidden = true;
    document.body.style.overflow = previousOverflow;
    try {
      window.sessionStorage.setItem(storageKey, String(Date.now() + cooldownMs));
    } catch (error) {
      // The invitation still closes when storage is unavailable.
    }
    if (launcher) launcher.focus();
    if (typeof window.AbuToast === "function") {
      window.AbuToast("Visit settings in your profile to turn this notification off.", "info");
    }
  }

  closeButton.addEventListener("click", dismiss);
  invitation.addEventListener("click", function (event) {
    if (event.target === invitation) dismiss();
  });
  document.addEventListener("keydown", function (event) {
    if (invitation.hidden) return;
    if (event.key === "Escape") {
      dismiss();
      return;
    }
    if (event.key === "Tab") {
      var focusable = invitation.querySelectorAll("a[href], button:not([disabled])");
      var first = focusable[0];
      var last = focusable[focusable.length - 1];
      if (event.shiftKey && document.activeElement === first) {
        event.preventDefault();
        last.focus();
      } else if (!event.shiftKey && document.activeElement === last) {
        event.preventDefault();
        first.focus();
      }
    }
  });

  invitation.hidden = false;
  document.body.style.overflow = "hidden";
  closeButton.focus();
})();
