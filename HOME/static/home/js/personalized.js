(function () {
  "use strict";

  /* Landing-page prompt: small, non-blocking, shown every visit. "No"
     only closes it for this page load; there is deliberately no storage. */
  function initPrompt() {
    var prompt = document.querySelector("[data-personalized-prompt]");
    if (!prompt) return;
    var timer = window.setTimeout(function () {
      prompt.hidden = false;
      window.requestAnimationFrame(function () {
        prompt.classList.add("is-visible");
      });
    }, 6000);

    function hidePrompt() {
      window.clearTimeout(timer);
      prompt.classList.remove("is-visible");
      window.setTimeout(function () { prompt.hidden = true; }, 220);
    }

    prompt.addEventListener("click", function (event) {
      if (event.target.closest("[data-personalized-dismiss]")) {
        event.preventDefault();
        hidePrompt();
        return;
      }
      if (event.target.closest("[data-personalized-open]")) hidePrompt();
    });
  }

  function showToast(message, tone) {
    if (!message || typeof window.bottomtoast !== "function") return;
    window.bottomtoast(message, tone || "success");
  }

  /* A direct visit to /personalized/ while signed out opens the same gate the
     navbar uses, instead of leaving the reader on a dead-end card. */
  function initAutoGate() {
    var node = document.querySelector("[data-personalized-auto-gate]");
    if (!node) return;
    window.setTimeout(function () {
      if (window.AbuAuthGate) {
        window.AbuAuthGate.open(
          "personalized",
          node.getAttribute("data-auth-redirect") || window.location.pathname
        );
      }
    }, 450);
  }

  function initPage() {
    var page = document.querySelector("[data-personalized-page]");
    if (!page) return;

    var heroUrl = page.getAttribute("data-hero-url");
    var lastReadsUrl = page.getAttribute("data-last-reads-url");
    var feedUrl = page.getAttribute("data-feed-url");
    var authorsUrl = page.getAttribute("data-authors-url");
    var separatorText = page.getAttribute("data-separator-text") || "The further down you go, the more general the story gets";

    var hero = page.querySelector("#hero-carousel");
    var heroStage = page.querySelector("[data-hero-stage]");
    var heroSkeleton = page.querySelector("[data-hero-skeleton]");
    var feedGrid = page.querySelector("[data-personalized-feed]");
    var feedSkeleton = page.querySelector("[data-feed-skeleton]");
    var sentinel = page.querySelector("[data-feed-sentinel]");
    var endNode = page.querySelector("[data-feed-end]");
    var statusNode = page.querySelector("[data-personalized-status]");

    var GRID_BATCH = 12; /* keep equal to PERSONALIZED_GRID_BATCH in views.py */
    var nextPage = "";
    var loadingFeed = false;
    var feedLoaded = false;
    var feedNotEnough = false;
    var authorsHtml = "";
    var authorsPlaced = false;
    var notEnoughToastShown = false;
    var lastReadsRequested = false;
    var observer = null;

    function setStatus(message) {
      if (statusNode) statusNode.textContent = message || "";
    }

    function openFeedGate() {
      if (window.AbuAuthGate) {
        window.AbuAuthGate.open("personalized", window.location.pathname);
      }
    }

    function fetchPartial(url) {
      return fetch(url, {
        method: "GET",
        credentials: "same-origin",
        cache: "no-store",
        headers: { "X-Requested-With": "XMLHttpRequest" }
      }).then(function (response) {
        if (response.status === 401) {
          openFeedGate();
          throw new Error("signin");
        }
        if (!response.ok) throw new Error("request failed");
        return response.text().then(function (text) {
          return { text: text, headers: response.headers, status: response.status };
        });
      });
    }

    function showNotEnoughToast(html) {
      if (notEnoughToastShown) return;
      var holder = document.createElement("div");
      holder.innerHTML = html;
      var node = holder.querySelector("[data-personalized-not-enough]");
      var message = node ? (node.textContent || "").trim() : (holder.textContent || "").trim();
      if (!message) return;
      notEnoughToastShown = true;
      showToast(message, "info");
    }

    function ensureSeparator() {
      if (!feedGrid || feedGrid.querySelector(".personalized-general-separator")) return;
      var firstGeneral = feedGrid.querySelector('[data-personalized-tier="3"]');
      if (!firstGeneral) return;
      var separator = document.createElement("div");
      separator.className = "personalized-general-separator";
      separator.setAttribute("role", "note");
      var span = document.createElement("span");
      span.textContent = separatorText;
      separator.appendChild(span);
      feedGrid.insertBefore(separator, firstGeneral);
    }

    function placeAuthors() {
      if (authorsPlaced || !authorsHtml || !feedLoaded || !feedGrid) return;
      var items = feedGrid.querySelectorAll(".personalized-feed-item");
      var holder = document.createElement("div");
      holder.className = "personalized-authors-slot";
      holder.innerHTML = authorsHtml;

      /* Enough feed items: the author block sits after the lead feature plus
         the first 12 grid stories (12 fills both the 2 and the 3 column grid,
         so no row is left half empty above the block). With fewer stories it
         goes after the last one. Too few reads: keep the author section's own
         "not enough" message visible below the feed's message instead of
         silently dropping it. */
      if (feedNotEnough || !items.length) {
        feedGrid.insertAdjacentElement("afterend", holder);
      } else {
        var after = items[Math.min(GRID_BATCH, items.length - 1)];
        after.insertAdjacentElement("afterend", holder);
      }
      authorsPlaced = true;
    }

    function showEnd() {
      if (endNode) endNode.hidden = false;
      if (observer) observer.disconnect();
    }

    function appendFeedHtml(html) {
      if (!html || !feedGrid) return;
      var holder = document.createElement("div");
      holder.innerHTML = html;
      while (holder.firstChild) feedGrid.appendChild(holder.firstChild);
    }

    function loadFeed(pageNumber, replace) {
      if (loadingFeed || !feedUrl) return;
      loadingFeed = true;
      setStatus(pageNumber === 1 ? "Loading your suggestions." : "Loading more stories.");

      var url = feedUrl + (feedUrl.indexOf("?") === -1 ? "?" : "&") + "page=" + encodeURIComponent(pageNumber);
      fetchPartial(url)
        .then(function (result) {
          loadingFeed = false;
          if (replace) {
            if (feedSkeleton) feedSkeleton.remove();
            feedLoaded = true;
          }

          var notEnough = result.headers.get("X-Personalized-Not-Enough") === "1";
          if (notEnough) {
            feedNotEnough = true;
            showNotEnoughToast(result.text);
          }

          appendFeedHtml(result.text);
          nextPage = result.headers.get("X-Personalized-Next-Page") || "";
          ensureSeparator();
          placeAuthors();
          if (replace && !lastReadsRequested && page.querySelector("[data-last-reads-slot]")) {
            lastReadsRequested = true;
            loadLastReads();
          }
          setStatus("");

          if (feedNotEnough) {
            /* The section already explains that five reads are needed; an
               "end of feed" note underneath would contradict it. */
            if (endNode) endNode.hidden = true;
          } else if (nextPage) {
            if (observer) observer.observe(sentinel);
          } else {
            showEnd();
          }
        })
        .catch(function (error) {
          loadingFeed = false;
          setStatus("");
          if (error && error.message === "signin") return;
          showToast("Could not load more stories. Scroll to try again.", "error");
        });
    }

    function loadHero() {
      if (!heroUrl) return;
      fetchPartial(heroUrl)
        .then(function (result) {
          if (heroStage) {
            heroStage.innerHTML = result.text;
            heroStage.hidden = false;
          }
          if (heroSkeleton) heroSkeleton.remove();
          if (window.AbuHeroCarousel) window.AbuHeroCarousel.refresh();
        })
        .catch(function () {
          if (heroSkeleton) heroSkeleton.remove();
          if (heroStage) {
            heroStage.hidden = false;
            heroStage.innerHTML = '<div class="hero-empty"><p class="hero-label"><span class="dot"></span>Picked for you</p><h2 class="hero-headline hero-headline-empty">Could not load recommendations</h2></div>';
          }
        });
    }

    /* Phones: the rows slide in one after another when the list scrolls into
       view, the same behaviour as the home page Popular rail (base.css keys it
       off .is-inview). */
    function watchInView(list) {
      if (!list) return;
      if (!("IntersectionObserver" in window)) { list.classList.add("is-inview"); return; }
      var viewObserver = new IntersectionObserver(function (entries) {
        entries.forEach(function (entry) {
          if (entry.isIntersecting && entry.intersectionRatio >= 0.2) list.classList.add("is-inview");
          else if (!entry.isIntersecting) list.classList.remove("is-inview");
        });
      }, { threshold: [0, 0.2] });
      viewObserver.observe(list);
    }

    /* The rail lives inside the first feed card's headline feature, so it can
       only be filled once page 1 of the feed has been placed. */
    function dropLastReadsSlot() {
      var slot = page.querySelector("[data-last-reads-slot]");
      var feature = page.querySelector("[data-personalized-feature]");
      if (slot) slot.remove();
      if (feature) feature.classList.add("is-solo");
    }

    function loadLastReads() {
      var stage = page.querySelector("[data-last-reads-stage]");
      if (!lastReadsUrl || !stage) return;
      fetchPartial(lastReadsUrl)
        .then(function (result) {
          if (result.headers.get("X-Personalized-Not-Enough") === "1") {
            dropLastReadsSlot();
            showNotEnoughToast(result.text);
            return;
          }
          stage.innerHTML = result.text;
          watchInView(stage.querySelector(".trending-list"));
        })
        .catch(function (error) {
          if (error && error.message === "signin") return;
          dropLastReadsSlot();
        });
    }

    function loadAuthors() {
      if (!authorsUrl) return;
      fetchPartial(authorsUrl)
        .then(function (result) {
          authorsHtml = result.text;
          placeAuthors();
        })
        .catch(function () {
          authorsHtml = "";
        });
    }

    function initFeedObserver() {
      if (!sentinel) return;
      if ("IntersectionObserver" in window) {
        observer = new IntersectionObserver(function (entries) {
          if (!entries[0] || !entries[0].isIntersecting) return;
          if (nextPage && !loadingFeed) loadFeed(parseInt(nextPage, 10) || 1, false);
        }, { rootMargin: "360px 0px" });
        observer.observe(sentinel);
      } else {
        window.addEventListener("scroll", function () {
          if (!nextPage || loadingFeed) return;
          var rect = sentinel.getBoundingClientRect();
          if (rect.top < (window.innerHeight || 0) + 360) {
            loadFeed(parseInt(nextPage, 10) || 1, false);
          }
        }, { passive: true });
      }
    }

    loadHero();
    loadFeed(1, true);
    initFeedObserver();
    loadAuthors();
  }

  /* Follow / unfollow uses the existing STAFF endpoint but keeps this block's
     own labels ("Follow" / "Unfollow"), and asks before undoing a follow. */
  document.addEventListener("submit", function (event) {
    var form = event.target.closest("[data-personalized-follow-form]");
    if (!form) return;
    event.preventDefault();

    var button = form.querySelector("[data-personalized-follow-btn]");
    if (!button || button.dataset.pending === "true") return;

    var following = button.dataset.following === "true";
    var authorName = form.getAttribute("data-author-name") || "this author";
    if (following && !window.confirm("Unfollow " + authorName + "?")) return;

    var label = button.querySelector("[data-personalized-follow-label]");
    var previousLabel = label ? label.textContent : "";

    function paint(isFollowing) {
      button.dataset.following = isFollowing ? "true" : "false";
      button.setAttribute("aria-pressed", String(isFollowing));
      button.setAttribute("aria-label", (isFollowing ? "Unfollow " : "Follow ") + authorName);
      if (label) label.textContent = isFollowing ? "Unfollow" : "Follow";
    }

    button.dataset.pending = "true";
    button.classList.add("is-pending");
    if (label) label.textContent = following ? "Unfollowing..." : "Following...";

    fetch(form.getAttribute("data-endpoint") || form.action, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "X-CSRFToken": (document.cookie.match(/(^|;)\s*csrftoken\s*=\s*([^;]+)/) || [])[2] || "",
        "X-Requested-With": "XMLHttpRequest",
        "Accept": "application/json"
      }
    })
      .then(function (response) {
        return response.text().then(function (text) {
          var contentType = response.headers.get("Content-Type") || "";
          var payload = null;
          var valid = !response.redirected && /(?:^|\/|\+)json\b/i.test(contentType);
          if (valid) {
            try {
              payload = JSON.parse(text);
              valid = !!payload && typeof payload === "object" && !Array.isArray(payload);
            } catch (e) {
              valid = false;
            }
          }
          if (!valid) {
            payload = {
              detail: response.redirected
                ? "Redirected. Refresh Page"
                : "Invalid Server Response"
            };
          }
          return {
            ok: response.ok && valid,
            status: response.status,
            text: valid ? text : JSON.stringify(payload),
            payload: payload
          };
        });
      })
      .then(function (result) {
        button.dataset.pending = "false";
        button.classList.remove("is-pending");
        var payload = result.payload;

        if (!result.ok) {
          if (label) label.textContent = previousLabel;
          if (result.status === 401) {
            openFeedGate();
            return;
          }
          showToast(payload.detail || "Could not update the follow.", "error");
          return;
        }

        if (typeof payload.following !== "boolean") {
          if (label) label.textContent = previousLabel;
          showToast("The server response did not confirm the follow status. Refresh and try again.", "error");
          return;
        }
        var isFollowing = payload.following;
        paint(isFollowing);
        showToast(payload.detail || (isFollowing ? "Followed." : "Unfollowed."));
      })
      .catch(function () {
        button.dataset.pending = "false";
        button.classList.remove("is-pending");
        if (label) label.textContent = previousLabel;
        showToast("Network Error. Follow was not updated.", "error");
      });
  });

  function init() {
    initPrompt();
    initAutoGate();
    initPage();
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
