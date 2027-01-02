(function () {
  "use strict";
  var form = document.getElementById("newsletter-form");
  if (!form) return;

  var statusEl = document.getElementById("newsletter-status");
  var emailInput = document.getElementById("newsletter-email");
  var submitBtn = form.querySelector("button[type=submit]");
  if (!statusEl || !emailInput || !submitBtn) return;

  function parseResponse(response, text) {
    if (response.redirected) {
      return {
        ok: false,
        detail: "Redirected instead of returning data. Refresh and try again.",
      };
    }

    var contentType = response.headers.get("Content-Type") || "";
    if (!/(?:^|\/|\+)json\b/i.test(contentType)) {
      return { ok: false, detail: "The server returned an invalid response. Please try again." };
    }

    var payload;
    try {
      payload = JSON.parse(text);
    } catch (e) {
      return { ok: false, detail: "The server returned an invalid response. Please try again." };
    }
    if (!payload || typeof payload !== "object" || Array.isArray(payload)) {
      return { ok: false, detail: "The server returned an invalid response. Please try again." };
    }
    return {
      ok: response.ok,
      detail: payload.detail || (response.ok ? "Subscribed. Check your inbox." : "Something went wrong."),
    };
  }

  form.addEventListener("submit", function (event) {
    event.preventDefault();
    var email = emailInput.value.trim();
    if (!email) return;

    var previousValue = email;
    statusEl.textContent = "Subscribing...";
    statusEl.className = "newsletter-status";
    submitBtn.disabled = true;
    emailInput.value = "";

    fetch(form.dataset.endpoint, {
      method: "POST",
      headers: {
        "X-CSRFToken": (form.querySelector('[name="csrfmiddlewaretoken"]') || {}).value || "",
        "X-Requested-With": "XMLHttpRequest",
      },
      credentials: "same-origin",
      body: new FormData(form),
    })
      .then(function (response) {
        return response.text().then(function (text) { return parseResponse(response, text); });
      })
      .then(function (result) {
        submitBtn.disabled = false;
        if (result.ok) {
          statusEl.textContent = result.detail;
          statusEl.className = "newsletter-status is-ok";
        } else {
          emailInput.value = previousValue;
          statusEl.textContent = result.detail;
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
})();
