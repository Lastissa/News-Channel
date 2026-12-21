(function () {
  "use strict";

  var soundtrack = document.querySelector("[data-wrap-audio]");
  var audioToggle = document.querySelector("[data-wrap-audio-toggle]");
  var audioLabel = document.querySelector("[data-wrap-audio-label]");

  if (soundtrack && audioToggle) {
    soundtrack.volume = 0.5;

    function setAudioState(isPlaying) {
      audioToggle.setAttribute("aria-pressed", String(isPlaying));
      audioToggle.setAttribute(
        "aria-label",
        isPlaying ? "Pause Wrap soundtrack" : "Play Wrap soundtrack"
      );
      if (audioLabel) audioLabel.textContent = isPlaying ? "Pause soundtrack" : "Play soundtrack";
    }

    function playSoundtrack() {
      try {
        var playback = soundtrack.play();
        if (playback && typeof playback.catch === "function") {
          playback.catch(function () {
            setAudioState(false);
          });
        }
      } catch (error) {
        setAudioState(false);
      }
    }

    soundtrack.addEventListener("playing", function () {
      setAudioState(true);
    });
    soundtrack.addEventListener("pause", function () {
      setAudioState(false);
    });
    soundtrack.addEventListener("error", function () {
      audioToggle.disabled = true;
      audioToggle.setAttribute("aria-label", "Wrap soundtrack unavailable");
      if (audioLabel) audioLabel.textContent = "Sound unavailable";
    });
    audioToggle.addEventListener("click", function () {
      if (soundtrack.paused) {
        playSoundtrack();
      } else {
        soundtrack.pause();
      }
    });

    playSoundtrack();
  }

  var deck = document.querySelector("[data-wrap-deck]");
  if (!deck) return;

  var slides = Array.prototype.slice.call(deck.querySelectorAll("[data-wrap-slide]"));
  var nextButtons = Array.prototype.slice.call(deck.querySelectorAll("[data-wrap-next]"));
  var progress = deck.querySelector("[data-wrap-progress]");
  var progressFill = deck.querySelector("[data-wrap-progress-fill]");
  var timerTrack = deck.querySelector("[data-wrap-timer]");
  var timerLabel = deck.querySelector("[data-wrap-duration]");
  var world = document.querySelector("[data-wrap-world]");
  if (!slides.length || !nextButtons.length || !progressFill || !timerTrack) return;

  var current = Math.max(0, slides.findIndex(function (slide) {
    return slide.classList.contains("is-current");
  }));
  var pointerStart = null;
  var transitionTimer = null;
  var autoAdvanceTimer = null;
  var isTransitioning = false;
  var transitionNames = ["iris", "turn", "wash"];
  var reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");
  var timerDuration = 6000;

  function warmImage(index) {
    var slide = slides[index];
    if (!slide) return;
    Array.prototype.forEach.call(slide.querySelectorAll(".wrap-scene-art img"), function (image) {
      if (image.loading === "lazy") image.loading = "eager";
    });
  }

  function updateControls() {
    if (progress) {
      progress.textContent = "Moment " + String(current + 1).padStart(2, "0") + " of " + String(slides.length).padStart(2, "0");
    }
    if (timerLabel) {
      timerLabel.textContent = slides[current].hasAttribute("data-wrap-ending")
        ? "THE END"
        : (timerDuration / 1000) + " SEC";
    }
    timerTrack.setAttribute("aria-valuenow", "0");
  }

  function startTimer() {
    window.clearTimeout(autoAdvanceTimer);
    progressFill.style.transition = "none";
    progressFill.style.width = "0%";
    timerTrack.setAttribute("aria-valuenow", "0");
    void progressFill.offsetWidth;

    if (slides[current].hasAttribute("data-wrap-ending")) {
      progressFill.style.width = "100%";
      timerTrack.setAttribute("aria-valuenow", "100");
      if (progress) progress.textContent = "Until next year";
      return;
    }

    progressFill.style.transition = reduceMotion.matches ? "none" : "width " + timerDuration + "ms linear";
    window.requestAnimationFrame(function () {
      progressFill.style.width = "100%";
    });

    autoAdvanceTimer = window.setTimeout(function () {
      timerTrack.setAttribute("aria-valuenow", "100");
      if (slides[current].hasAttribute("data-wrap-hold")) {
        if (progress) progress.textContent = "Tap to enter the mystery";
        if (timerLabel) timerLabel.textContent = "YOUR MOVE";
        return;
      }
      show(current + 1, 1);
    }, timerDuration);
  }

  function show(index, direction) {
    var nextIndex = Math.max(0, Math.min(index, slides.length - 1));
    if (nextIndex === current || isTransitioning) return;

    window.clearTimeout(autoAdvanceTimer);
    var outgoing = slides[current];
    var incoming = slides[nextIndex];
    var transitionClass = direction < 0 ? "is-leaving-right" : "is-leaving-left";
    isTransitioning = true;
    window.clearTimeout(transitionTimer);

    outgoing.classList.remove("is-current", "is-leaving-left", "is-leaving-right");
    outgoing.classList.add(transitionClass);
    outgoing.setAttribute("aria-hidden", "true");
    outgoing.inert = true;

    incoming.hidden = false;
    incoming.scrollTop = 0;
    incoming.inert = false;
    incoming.setAttribute("aria-hidden", "false");
    incoming.dataset.transition = incoming.dataset.transition || transitionNames[nextIndex % transitionNames.length];
    void incoming.offsetWidth;
    incoming.classList.add("is-current");

    current = nextIndex;
    updateControls();
    warmImage(nextIndex + 1);
    startTimer();

    var heading = incoming.querySelector("h1, h2");
    if (heading) {
      heading.setAttribute("tabindex", "-1");
      heading.focus({ preventScroll: true });
    }

    transitionTimer = window.setTimeout(function () {
      outgoing.classList.remove("is-leaving-left", "is-leaving-right");
      outgoing.hidden = true;
      isTransitioning = false;
    }, reduceMotion.matches ? 0 : 950);
  }

  nextButtons.forEach(function (button) {
    button.addEventListener("click", function () {
      show(current + 1, 1);
    });
  });

  deck.addEventListener("keydown", function (event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      show(current - 1, -1);
    } else if (event.key === "ArrowRight") {
      event.preventDefault();
      show(current + 1, 1);
    }
  });

  deck.addEventListener("touchstart", function (event) {
    if (event.changedTouches.length) {
      pointerStart = {
        x: event.changedTouches[0].clientX,
        y: event.changedTouches[0].clientY
      };
    }
  }, { passive: true });

  deck.addEventListener("touchend", function (event) {
    if (!pointerStart || !event.changedTouches.length) return;
    var distanceX = event.changedTouches[0].clientX - pointerStart.x;
    var distanceY = event.changedTouches[0].clientY - pointerStart.y;
    if (
      !slides[current].hasAttribute("data-wrap-hold")
      && Math.abs(distanceX) > 60
      && Math.abs(distanceX) > Math.abs(distanceY) * 1.25
    ) {
      show(current + (distanceX < 0 ? 1 : -1), distanceX < 0 ? 1 : -1);
    }
    pointerStart = null;
  }, { passive: true });

  function returnToPreviousPage(event) {
    var returnUrl = "";
    try {
      returnUrl = window.sessionStorage.getItem("abureport-year-wrap-return-url") || "";
      window.sessionStorage.removeItem("abureport-year-wrap-return-url");
    } catch (error) {
      returnUrl = "";
    }

    if (returnUrl) {
      try {
        var savedUrl = new URL(returnUrl, window.location.href);
        if (savedUrl.origin === window.location.origin && savedUrl.pathname !== window.location.pathname) {
          event.preventDefault();
          window.location.assign(savedUrl.href);
          return;
        }
      } catch (error) {
        returnUrl = "";
      }
    }

    if (window.history.length > 1 && document.referrer) {
      try {
        var referrerUrl = new URL(document.referrer);
        if (
          referrerUrl.origin === window.location.origin
          && referrerUrl.pathname !== window.location.pathname
        ) {
          event.preventDefault();
          window.history.back();
        }
      } catch (error) {
        return;
      }
    }
  }

  Array.prototype.forEach.call(document.querySelectorAll("[data-wrap-close]"), function (link) {
    link.addEventListener("click", returnToPreviousPage);
  });

  warmImage(current + 1);

  if (world && !reduceMotion.matches && window.matchMedia("(pointer: fine)").matches) {
    var layers = Array.prototype.slice.call(world.querySelectorAll("[data-room-depth]"));
    var art = Array.prototype.slice.call(deck.querySelectorAll(".wrap-scene-art, .wrap-scene-copy"));
    var frame = null;

    world.addEventListener("pointermove", function (event) {
      var bounds = world.getBoundingClientRect();
      var x = (event.clientX - bounds.left) / bounds.width - 0.5;
      var y = (event.clientY - bounds.top) / bounds.height - 0.5;
      if (frame) window.cancelAnimationFrame(frame);
      frame = window.requestAnimationFrame(function () {
        layers.forEach(function (layer) {
          var depth = Number(layer.dataset.roomDepth) || 1;
          layer.style.setProperty("--parallax-x", (-x * depth * 4) + "px");
          layer.style.setProperty("--parallax-y", (-y * depth * 4) + "px");
        });
        art.forEach(function (element) {
          var multiplier = element.classList.contains("wrap-scene-copy") ? 8 : -7;
          element.style.setProperty("--parallax-x", (x * multiplier) + "px");
          element.style.setProperty("--parallax-y", (y * multiplier) + "px");
        });
      });
    });
  }

  slides.forEach(function (slide, index) {
    var active = index === current;
    slide.hidden = !active;
    slide.inert = !active;
    slide.setAttribute("aria-hidden", String(!active));
  });
  updateControls();
  startTimer();
})();
