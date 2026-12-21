(function () {
  "use strict";

  var soundtrack = document.querySelector("[data-wrap-audio]");
  var audioToggle = document.querySelector("[data-wrap-audio-toggle]");
  var manuallyPaused = false;
  var playSoundtrack = function () {};
  var preloader = document.querySelector("[data-wrap-preloader]");
  var stylesheet = document.getElementById("year-wrap-stylesheet");
  var heroImage = document.querySelector(
    "[data-wrap-slide].is-current .wrap-scene-art img"
  );
  var cssReady = !stylesheet || stylesheet.dataset.ready === "true";
  var imageReady = !heroImage || heroImage.complete;
  var audioReady = !soundtrack || soundtrack.readyState >= 2;

  function maybeHidePreloader(force) {
    if (
      !preloader
      || preloader.hidden
      || preloader.classList.contains("is-leaving")
      || (!force && !(cssReady && imageReady && audioReady))
    ) return;
    preloader.classList.add("is-leaving");
    window.setTimeout(function () {
      preloader.hidden = true;
    }, 350);
  }

  if (preloader) {
    if (stylesheet && !cssReady) {
      stylesheet.addEventListener("load", function () {
        cssReady = true;
        maybeHidePreloader(false);
      }, { once: true });
      stylesheet.addEventListener("error", function () {
        cssReady = true;
        maybeHidePreloader(false);
      }, { once: true });
      window.setTimeout(function () {
        cssReady = true;
        maybeHidePreloader(false);
      }, 2500);
    }

    if (heroImage && !imageReady) {
      heroImage.addEventListener("load", function () {
        imageReady = true;
        maybeHidePreloader(false);
      }, { once: true });
      heroImage.addEventListener("error", function () {
        imageReady = true;
        maybeHidePreloader(false);
      }, { once: true });
      window.setTimeout(function () {
        imageReady = true;
        maybeHidePreloader(false);
      }, 1600);
    }

    if (soundtrack && !audioReady) {
      soundtrack.addEventListener("canplay", function () {
        audioReady = true;
        maybeHidePreloader(false);
      }, { once: true });
      soundtrack.addEventListener("error", function () {
        audioReady = true;
        maybeHidePreloader(false);
      }, { once: true });
      window.setTimeout(function () {
        audioReady = true;
        maybeHidePreloader(false);
      }, 1800);
    }

    window.setTimeout(function () {
      maybeHidePreloader(true);
    }, 4200);
    maybeHidePreloader(false);
  }

  if (soundtrack && audioToggle) {
    soundtrack.volume = 0.5;

    function setAudioState(isPlaying) {
      audioToggle.setAttribute("aria-pressed", String(isPlaying));
      audioToggle.setAttribute(
        "aria-label",
        isPlaying ? "Pause Wrap soundtrack" : "Play Wrap soundtrack"
      );
    }

    playSoundtrack = function () {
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
    };

    soundtrack.addEventListener("playing", function () {
      setAudioState(true);
    });
    soundtrack.addEventListener("pause", function () {
      setAudioState(false);
    });
    soundtrack.addEventListener("waiting", function () {
      if (!soundtrack.paused) {
        audioToggle.setAttribute("aria-label", "Loading Wrap soundtrack");
      }
    });
    soundtrack.addEventListener("error", function () {
      audioToggle.disabled = true;
      audioToggle.setAttribute("aria-label", "Wrap soundtrack unavailable");
    });
    audioToggle.addEventListener("click", function () {
      if (soundtrack.paused) {
        manuallyPaused = false;
        playSoundtrack();
      } else {
        manuallyPaused = true;
        soundtrack.pause();
      }
    });

    soundtrack.load();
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
  var timerDuration = 10200;
  var timerRemaining = timerDuration;
  var timerDeadline = 0;
  var slideshowPaused = false;

  function warmImage(index) {
    var slide = slides[index];
    if (!slide) return;
    Array.prototype.forEach.call(slide.querySelectorAll("img"), function (image) {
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
        : slideshowPaused
          ? "PAUSED"
          : (timerDuration / 1000) + " SEC";
    }
    timerTrack.setAttribute("aria-valuenow", "0");
  }

  function updatePausePresentation() {
    if (progress) {
      progress.textContent = slideshowPaused
        ? "Paused · tap anywhere to resume"
        : timerRemaining === 0 && slides[current].hasAttribute("data-wrap-hold")
          ? slides[current].hasAttribute("data-wrap-quiz")
            ? "Choose an answer or skip"
            : "Tap to enter the mystery"
          : "Moment " + String(current + 1).padStart(2, "0")
            + " of " + String(slides.length).padStart(2, "0");
    }
    if (timerLabel) {
      timerLabel.textContent = slides[current].hasAttribute("data-wrap-ending")
        ? "THE END"
        : slideshowPaused
          ? "PAUSED"
          : timerRemaining > 0
            ? (timerRemaining / 1000).toFixed(1) + " SEC"
            : "WAITING";
    }
    timerTrack.setAttribute(
      "aria-label",
      slideshowPaused ? "Slideshow paused" : "Time until the next moment"
    );
  }

  function runTimer(duration) {
    timerRemaining = duration;
    timerDeadline = Date.now() + duration;
    progressFill.style.transition = reduceMotion.matches
      ? "none"
      : "width " + duration + "ms linear";
    window.requestAnimationFrame(function () {
      progressFill.style.width = "100%";
    });

    autoAdvanceTimer = window.setTimeout(function () {
      autoAdvanceTimer = null;
      timerRemaining = 0;
      timerDeadline = 0;
      timerTrack.setAttribute("aria-valuenow", "100");
      if (slides[current].hasAttribute("data-wrap-hold")) {
        var isQuiz = slides[current].hasAttribute("data-wrap-quiz");
        if (progress) {
          progress.textContent = isQuiz
            ? "Choose an answer or skip"
            : "Tap to enter the mystery";
        }
        return;
      }
      show(current + 1, 1);
    }, duration);
  }

  function startTimer() {
    window.clearTimeout(autoAdvanceTimer);
    autoAdvanceTimer = null;
    timerDeadline = 0;
    timerRemaining = timerDuration;
    progressFill.style.transition = "none";
    progressFill.style.width = "0%";
    timerTrack.setAttribute("aria-valuenow", "0");
    void progressFill.offsetWidth;

    if (slides[current].hasAttribute("data-wrap-ending")) {
      timerRemaining = 0;
      progressFill.style.width = "100%";
      timerTrack.setAttribute("aria-valuenow", "100");
      if (progress) progress.textContent = "Until next year";
      return;
    }

    if (slideshowPaused) {
      updatePausePresentation();
      return;
    }
    runTimer(timerDuration);
  }

  function toggleSlideshowPause() {
    if (slides[current].hasAttribute("data-wrap-ending")) return;

    if (slideshowPaused) {
      slideshowPaused = false;
      updatePausePresentation();
      if (timerRemaining > 0) {
        runTimer(timerRemaining);
      } else if (!slides[current].hasAttribute("data-wrap-hold")) {
        show(current + 1, 1);
      }
      return;
    }

    slideshowPaused = true;
    timerRemaining = autoAdvanceTimer === null
      ? 0
      : Math.max(0, timerDeadline - Date.now());
    window.clearTimeout(autoAdvanceTimer);
    autoAdvanceTimer = null;
    progressFill.style.transition = "none";
    progressFill.style.width = Math.min(
      100,
      Math.max(0, ((timerDuration - timerRemaining) / timerDuration) * 100)
    ) + "%";
    timerTrack.setAttribute(
      "aria-valuenow",
      String(Math.round(((timerDuration - timerRemaining) / timerDuration) * 100))
    );
    updatePausePresentation();
  }

  function show(index, direction) {
    var nextIndex = Math.max(0, Math.min(index, slides.length - 1));
    if (nextIndex === current || isTransitioning) return;

    window.clearTimeout(autoAdvanceTimer);
    autoAdvanceTimer = null;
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
      if (current === 0 && soundtrack && soundtrack.paused && !manuallyPaused) {
        playSoundtrack();
      }
      show(current + 1, 1);
    });

    document.addEventListener("click", function (event) {
      var target = event.target;
      if (!target || typeof target.closest !== "function") return;
      if (
        target.closest(
          "button, a, input, select, textarea, [contenteditable='true'], [role='button'], [data-wrap-preloader]"
        )
      ) return;
      toggleSlideshowPause();
    });
  });

  function formatCount(value) {
    if (window.Intl && window.Intl.NumberFormat) {
      return new window.Intl.NumberFormat().format(value);
    }
    return String(value);
  }

  var quizStages = {};
  deck.querySelectorAll("[data-wrap-quiz-stage]").forEach(function (scene) {
    var quizName = scene.dataset.wrapQuiz;
    if (!quizStages[quizName]) quizStages[quizName] = {};
    quizStages[quizName][scene.dataset.wrapQuizStage] = scene;
  });

  Object.keys(quizStages).forEach(function (quizName) {
    var stages = quizStages[quizName];
    var selectSlide = stages.select;
    var revealSlide = stages.reveal;
    if (!selectSlide || !revealSlide) return;

    var choices = Array.prototype.slice.call(
      selectSlide.querySelectorAll("[data-wrap-quiz-choice]")
    );
    var answerImage = revealSlide.querySelector("[data-wrap-quiz-answer-image]");
    var imageWindow = revealSlide.querySelector("[data-wrap-quiz-image-window]");
    var revealSculpture = revealSlide.querySelector("[data-wrap-quiz-reveal-sculpture]");
    var selected = null;

    function showQuizReveal() {
      if (!selected) return false;

      var answerLabel = revealSlide.dataset.answerLabel || "your top pick";
      var answerKind = revealSlide.dataset.answerKind || "pick";
      var answerCount = Number(revealSlide.dataset.answerCount);
      var selectedCount = Number(selected.dataset.choiceCount);
      var correctPick = selected.dataset.choiceCorrect === "true";
      var answer = revealSlide.querySelector("[data-wrap-quiz-answer]");
      var count = revealSlide.querySelector("[data-wrap-quiz-count]");
      var message = revealSlide.querySelector("[data-wrap-quiz-message]");
      var feedback = revealSlide.querySelector("[data-wrap-quiz-feedback]");
      var caption = revealSlide.querySelector("[data-wrap-quiz-answer-caption]");
      var revealMark = revealSlide.querySelector("[data-wrap-quiz-reveal-mark]");

      if (!isFinite(answerCount) || !isFinite(selectedCount)) {
        return false;
      }

      if (answer) answer.textContent = answerLabel;
      if (count) {
        count.textContent = formatCount(answerCount)
          + (answerCount === 1 ? " story open" : " story opens");
      }
      if (message) {
        message.textContent = correctPick
          ? "You remembered your most-read " + answerKind + "."
          : "Your top " + answerKind + " was " + answerLabel + ".";
      }
      var selectedLabel = selected.dataset.choiceLabel || "your pick";
      var selectedMetric = answerKind === "author"
        ? "You opened this author's stories"
        : answerKind === "story"
          ? "You opened this story"
          : "You opened stories in this category";
      if (feedback) {
        feedback.textContent = correctPick
          ? selectedMetric + " " + formatCount(selectedCount)
            + (selectedCount === 1 ? " time." : " times.")
          : "You picked " + selectedLabel
            + ", with " + formatCount(selectedCount)
            + (selectedCount === 1 ? " story open. " : " story opens. ")
            + answerLabel + " was your most-read " + answerKind + ".";
      }
      if (caption) caption.textContent = "TOP " + answerKind.toUpperCase();

      var answerImageUrl = revealSlide.dataset.answerImage || "";
      if (answerImage && imageWindow && answerImageUrl) {
        answerImage.src = answerImageUrl;
        answerImage.alt = answerLabel;
        imageWindow.hidden = false;
        if (revealSculpture) revealSculpture.hidden = true;
      } else {
        if (answerImage) answerImage.removeAttribute("src");
        if (imageWindow) imageWindow.hidden = true;
        if (revealSculpture) revealSculpture.hidden = false;
        if (revealMark) revealMark.textContent = revealSlide.dataset.answerArt || answerLabel;
      }
      return true;
    }

    choices.forEach(function (choice) {
      choice.addEventListener("click", function () {
        choices.forEach(function (item) {
          item.classList.remove("is-picked");
          item.setAttribute("aria-pressed", "false");
        });
        selected = choice;
        selected.classList.add("is-picked");
        selected.setAttribute("aria-pressed", "true");
        if (!showQuizReveal()) return;
        show(slides.indexOf(revealSlide), 1);
      });
    });

    Array.prototype.forEach.call(
      selectSlide.querySelectorAll("[data-wrap-quiz-skip]"),
      function (button) {
        button.addEventListener("click", function () {
          show(slides.indexOf(revealSlide) + 1, 1);
        });
      }
    );
  });

  deck.addEventListener("keydown", function (event) {
    if (event.altKey || event.ctrlKey || event.metaKey) return;
    if (event.target.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(event.target.tagName)) return;
    if (event.key === "ArrowLeft") {
      event.preventDefault();
      show(current - 1, -1);
    } else if (event.key === "ArrowRight" && !slides[current].hasAttribute("data-wrap-hold")) {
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
