(function () {
  "use strict";
  var dialog, frame, picture, caption, actions, download, change, failed;
  var pressedOutside = false;
  function make(tag, className, text) {
    var node = document.createElement(tag);
    node.className = className;
    if (text) node.textContent = text;
    return node;
  }
  function isOutside(node) {
    return !node.closest(".image-viewer-picture, .image-viewer-caption, .image-viewer-action, .image-viewer-close");
  }
  function fit() {
    if (!dialog.open || !picture.complete || !picture.naturalWidth) return;
    var width = picture.naturalWidth;
    var height = picture.naturalHeight;
    var scale = Math.min(
      frame.clientWidth / width,
      frame.clientHeight / height,
      Math.max(1, 320 / Math.max(width, height))
    );
    picture.style.width = Math.floor(width * scale) + "px";
    picture.style.height = Math.floor(height * scale) + "px";
  }
  function build() {
    dialog = make("dialog", "image-viewer");
    dialog.setAttribute("aria-label", "Picture viewer");
    var close = make("button", "image-viewer-close", "\u00d7");
    close.type = "button";
    close.setAttribute("aria-label", "Close picture");
    close.addEventListener("click", function () { dialog.close(); });
    var stage = make("div", "image-viewer-stage");
    frame = make("div", "image-viewer-frame");
    picture = make("img", "image-viewer-picture");
    picture.addEventListener("load", fit);
    window.addEventListener("resize", fit);
    frame.appendChild(picture);
    failed = make("p", "image-viewer-caption", "This picture could not be loaded.");
    caption = make("p", "image-viewer-caption");
    picture.addEventListener("error", function () { failed.hidden = false; });
    actions = make("div", "image-viewer-actions");
    download = make("a", "image-viewer-action");
    change = make("button", "image-viewer-action is-primary", "Change photo");
    change.type = "button";
    change.addEventListener("click", function () {
      var upload = document.querySelector("[data-upload-profile-image]");
      dialog.close();
      if (upload) upload.click();
    });
    actions.append(download, change);
    stage.append(frame, failed, caption, actions);
    dialog.append(close, stage);
    dialog.addEventListener("pointerdown", function (event) {
      pressedOutside = isOutside(event.target);
    });
    dialog.addEventListener("click", function (event) {
      if (pressedOutside && isOutside(event.target)) dialog.close();
      pressedOutside = false;
    });
    dialog.addEventListener("close", function () {
      document.documentElement.classList.remove("image-viewer-open");
    });
    document.body.appendChild(dialog);
  }
  function setDownload(image) {
    var source = image.getAttribute("src") || "";
    var url = image.getAttribute("data-download-url") || source;
    download.hidden = source.indexOf("Profile_avatar_placeholder") !== -1;
    if (download.hidden) return;
    var target = new URL(url, window.location.href);
    var local = target.origin === window.location.origin;
    if (local) {
      var match = target.pathname.match(/\.(jpe?g|png|webp|gif)$/i);
      var name = "profile-picture." + (match ? match[1].toLowerCase() : "jpg");
      if (target.pathname.indexOf("/cdn/") !== -1) target.searchParams.set("filename", name);
      download.setAttribute("download", name);
      download.removeAttribute("target");
    } else {
      download.removeAttribute("download");
      download.target = "_blank";
      download.rel = "noopener noreferrer";
    }
    download.textContent = local ? "Download" : "Open original";
    download.href = target.href;
  }
  function open(image) {
    if (!dialog) build();
    if (dialog.open) return;
    var isAvatar = image.getAttribute("data-image-viewer") === "avatar";
    var figure = image.closest("figure");
    var note = figure && figure.querySelector("figcaption");
    var text = note ? note.textContent.trim() : "";
    if (text.indexOf("404") === 0) text = "";
    failed.hidden = true;
    picture.removeAttribute("style");
    picture.alt = isAvatar ? "Your profile picture" : image.alt;
    picture.src = image.currentSrc || image.src;
    caption.textContent = text;
    caption.hidden = !text;
    actions.hidden = !isAvatar;
    if (isAvatar) setDownload(image);
    document.documentElement.classList.add("image-viewer-open");
    dialog.showModal();
    fit();
  }
  function viewable(node) {
    if (!node || node.tagName !== "IMG" || node.classList.contains("is-failed")) return false;
    if (node.getAttribute("data-image-viewer") === "avatar") return true;
    return !!node.closest("[data-image-viewer-zone]") && !node.closest("a, button, aside");
  }
  if (typeof HTMLDialogElement !== "function") return;
  document.addEventListener("click", function (event) {
    if (event.ctrlKey || event.metaKey || event.shiftKey || event.altKey) return;
    if (!viewable(event.target)) return;
    event.preventDefault();
    open(event.target);
  }, true);
  document.addEventListener("keydown", function (event) {
    if (event.key !== "Enter" && event.key !== " ") return;
    if (!viewable(event.target)) return;
    event.preventDefault();
    open(event.target);
  });
  document.querySelectorAll("[data-image-viewer-zone] img").forEach(function (image) {
    if (image.closest("a, button, aside")) return;
    image.tabIndex = 0;
    image.setAttribute("role", "button");
    image.setAttribute("aria-label", "View picture" + (image.alt ? ": " + image.alt : ""));
  });
})();
