import html
import hashlib
import hmac
import logging
import random
import re
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from django.conf import settings
from django.contrib import messages
from django.core.cache import cache
from django.db import transaction
from django.db.models import F
from django.http import Http404, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape, linebreaks
from django.utils.text import slugify
from django.views import View

from ADMIN.models import SiteSettings
from AUTHENTICATION.models import Auth
from ARCHIVE.models import ArchiveImage
from SERVICE_INTERNAL.abstract import cache_or_run, get_client_ip, info_logger, is_bot_request, is_rate_limited
from SERVICE_INTERNAL.cache_keys import (
    STORY_NOT_FOUND_CACHE_PREFIX,
    STORY_NOT_FOUND_CACHE_TTL,
)
from SERVICE_INTERNAL.contact_tokens import CONTACT_TOKEN_RE, contact_values, replace_contact_tokens
from SERVICE_INTERNAL.email_single import (
    _build_email_html,
    _dispatch_email,
    _try_send_comment_like_email,
    _try_send_new_comment_email,
    _try_send_story_like_email,
    _try_send_story_views_alert_email,
)
from SERVICE_INTERNAL.traffic import tag_internal_url
from STAFF.models import AuthorFollow, StaffProfile
from .models import Blog, BlogLike, Comment

logger = logging.getLogger(__name__)

URL_RE = re.compile(r"https?://[^\s<>'\"]+")

#   OUTBOUND REFERRAL TAGGING
#   An author only ever has to paste a plain link. Before that link is drawn
#   as an anchor it is stamped with our referral parameters so every site we
#   send a reader to can see the traffic came from us: utm_source is our
#   domain (the "primary tag" -- abureport), utm_medium is "referral"
#   and utm_campaign names the story that sent the click. This is done at
#   RENDER time (never on save), so it is always current, needs no data
#   migration, and every already-published story gets it too -- the stored
#   content is never rewritten.
#
#   Only links that leave the site are tagged. Our own domain, mailto:/tel:
#   and #anchors are left exactly as written. A link the author already
#   tagged by hand (it carries a utm_source) is respected and left alone, so
#   a deliberately chosen campaign is never overwritten.
REFERRAL_SOURCE = "abureport"
REFERRAL_MEDIUM = "referral"


def _internal_hosts():
    """Every host name that belongs to this deployment: the short brand
    token used in tests, the live domain, and whatever ALLOWED_HOSTS names
    (with the `www.` spelling folded back to its bare host)."""
    hosts = {REFERRAL_SOURCE.lower(), "abureport.com", "abureport.com.ng"}
    for value in getattr(settings, "ALLOWED_HOSTS", []) or []:
        host = (value or "").strip().lower().split(":", 1)[0].strip(".")
        if not host or host == "*":
            continue
        hosts.add(host)
        if host.startswith("www."):
            hosts.add(host[4:])
    return hosts


def _is_internal_host(host):
    """True when `host` is our own site (abureport, abureport.com.ng or any
    subdomain of either, plus localhost while developing), so a link that
    stays on the site is never handed our own referral parameters and is
    never marked nofollow."""
    host = (host or "").split(":", 1)[0].lower().strip(".")
    if not host:
        return True
    if host in ("localhost", "127.0.0.1"):
        return True
    return any(host == internal or host.endswith(f".{internal}") for internal in _internal_hosts())


def tag_outbound_url(url, campaign=""):
    """Return `url` with our referral parameters appended, or `url` unchanged
    when it should not be tagged (not http/https, our own domain, already
    carries a utm_source). Existing query parameters and the #fragment are
    preserved; a fragment keeps its place at the very end."""
    try:
        parsed = urlparse(url)
    except ValueError:
        return url
    if parsed.scheme not in ("http", "https") or _is_internal_host(parsed.netloc):
        return url

    query = parse_qs(parsed.query, keep_blank_values=True)
    if "utm_source" in query:
        return url

    query["utm_source"] = [REFERRAL_SOURCE]
    query["utm_medium"] = [REFERRAL_MEDIUM]
    if campaign:
        query["utm_campaign"] = [campaign]
    new_query = urlencode(query, doseq=True)

    return urlunparse(
        (parsed.scheme, parsed.netloc, parsed.path, parsed.params, new_query, parsed.fragment)
    )


def _is_external_url(url):
    """True when `url` points outside abureport (or has no host at all, e.g.
    an /archive/ path or a #anchor, which are internal)."""
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return False
    return bool(parsed.netloc) and not _is_internal_host(parsed.netloc)


def _anchor_rel(url):
    """The `rel` value for a story link.

    A link that leaves abureport is `nofollow`: the site must not lend its
    search reputation to a destination it does not own. Internal links stay
    followed, and every new-tab link still gets `noopener noreferrer`."""
    if _is_external_url(url):
        return "nofollow noopener noreferrer"
    return "noopener noreferrer"


def _media_rel_attr(url):
    """` rel="nofollow"` for an external inline image/video URL, otherwise "".

    Pictures and videos are not anchors, so search engines do not treat their
    URLs as followed links -- the attribute is carried anyway so every
    author-supplied external URL in the story body is visibly marked the same
    way, and internal /archive/ media stays untouched."""
    return ' rel="nofollow"' if _is_external_url(url) else ""


#   MARKDOWN-STYLE LINK: "[label](https://url)". Lets the author show a short
#   word while the anchor still points at a long address, so a raw link never
#   has to stretch across the page. It is matched in the SAME pass as the
#   bare-URL form below (see _LINK_OR_URL_RE) so the URL inside the brackets
#   is never linkified a second time.
MARKDOWN_LINK_RE = re.compile(r"\[([^\[\]]+)\]\((https?://[^\s)]+)\)")
#   One alternation, tried left to right: a markdown link wins over the bare
#   URL it contains because the whole "[words](url)" is consumed in one match.
#   Group 1 = the label, group 2 = its URL; group 3 is a bare URL on its own.
_LINK_OR_URL_RE = re.compile(
    r"\[([^\[\]]+)\]\((https?://[^\s)]+)\)|(https?://[^\s<>'\"]+)"
)

#   INLINE IMAGE TOKEN: "imgl URL alt text" / "imgr URL alt text" (floated,
#   text wraps around it) / "imgc URL alt text" (centered, blocking -- the
#   surrounding text does NOT wrap it, still kept smaller than the
#   top-level/hero image). Must be checked before headings/bold/italic so
#   the URL + alt text are never consumed by those markers (see
#   DOCS/NEWS_CONTENT_CONVENTION.MD).
IMG_TOKEN_RE = re.compile(r"^(imgl|imgr|imgc)\s+(\S+)(?:\s+(.*))?$")

#   Which floated/blocking CSS class each keyword above puts on the <figure>
#   that wraps the picture and its caption -- see _render_inline_image below.
IMG_FIG_CLASSES = {
    "imgl": "story-inline-fig-left",
    "imgr": "story-inline-fig-right",
    "imgc": "story-inline-fig-center",
}

#   INLINE VIDEO TOKEN: "vidl URL caption" / "vidr URL caption" (floated,
#   text wraps around it) / "vidc URL caption" (centered, blocking -- the
#   surrounding text does NOT wrap it). Same shape as the image token above
#   but renders a self-playing <video> whose only control is a play/pause
#   button (see _render_inline_video below). Must be checked with the image
#   token, before headings/bold/italic, so the URL + caption are never
#   consumed by those markers (see DOCS/NEWS_CONTENT_CONVENTION.MD).
VID_TOKEN_RE = re.compile(r"^(vidl|vidr|vidc)\s+(\S+)(?:\s+(.*))?$")

#   Which floated/blocking CSS class each video keyword puts on the <figure>
#   wrapper. The float/centre behaviour is shared with the image figures --
#   see _render_inline_video below.
VID_FIG_CLASSES = {
    "vidl": "story-inline-fig-left",
    "vidr": "story-inline-fig-right",
    "vidc": "story-inline-fig-center",
}

#   EXTERNAL VIDEO PROVIDERS. A vidl/vidr/vidc line normally points at a
#   direct video FILE (an /archive/ upload, or any .mp4/.webm/.ogg/.mov/.m4v
#   address), which a plain <video> plays. A YouTube, Vimeo, TikTok, Facebook,
#   Instagram, Dailymotion, Twitch, X, Rumble, Odysee, Streamable, VK, Loom or
#   Google Drive address is a PAGE, not a file: it is HTML, so a <video> can
#   never load it. Those addresses are recognised here and rendered as an
#   <iframe> embed with the provider's own player instead. Anything
#   unrecognised keeps the plain <video> path.
YOUTUBE_ID_RE = re.compile(
    r"(?:youtube(?:-nocookie)?\.com/(?:watch\?[^\s#]*?v=|embed/|shorts/|live/|v/)|youtu\.be/)"
    r"([A-Za-z0-9_-]{11})"
)
VIMEO_ID_RE = re.compile(r"vimeo\.com/(?:video/|channels/[^/]+/|groups/[^/]+/videos/)?(\d+)")
TIKTOK_ID_RE = re.compile(r"tiktok\.com/(?:@[^/]+/video/|v/|t/|share/video/|embed/v2/)?(\d+)")
INSTAGRAM_ID_RE = re.compile(
    r"(?:instagram\.com|instagr\.am)/(?:reels|reel|p|tv)/([A-Za-z0-9_-]+)"
)
FACEBOOK_ID_RE = re.compile(
    r"facebook\.com/(?:watch/\?v=|[^/]+/videos/|video\.php\?v=|reel/)(\d+)"
)
DAILYMOTION_ID_RE = re.compile(r"dailymotion\.com/(?:video|embed/video)/([A-Za-z0-9]+)")
TWITCH_CLIP_RE = re.compile(
    r"clips\.twitch\.tv/(?:[A-Za-z0-9_-]+/)?([A-Za-z0-9_-]+)"
    r"|twitch\.tv/(?:[^/]+/clip/|clip/)([A-Za-z0-9_-]+)"
)
TWITTER_STATUS_RE = re.compile(r"(?:twitter\.com|x\.com)/[^/]+/status/(\d+)")
RUMBLE_ID_RE = re.compile(r"rumble\.com/(?:embed/)?([A-Za-z0-9]+)")
ODYSEE_ID_RE = re.compile(r"odysee\.com/[@\w.:-]+/([A-Za-z0-9-]+)")
STREAMABLE_ID_RE = re.compile(r"streamable\.com/(?:e/)?([A-Za-z0-9]+)")
VK_ID_RE = re.compile(r"vk\.com/video(-?\d+)_(\d+)")
LOOM_ID_RE = re.compile(r"loom\.com/(?:share|embed)/([A-Za-z0-9]+)")
GDRIVE_ID_RE = re.compile(r"drive\.google\.com/file/d/([A-Za-z0-9_-]+)")

#   Providers whose player is portrait, not landscape. The embed <figure>
#   gets `is-vertical` so CSS can reserve a 9:16 box instead of a 16:9 one
#   (a TikTok clip letterboxed into 16:9 is mostly black bars).
VERTICAL_VIDEO_RE = re.compile(
    r"tiktok\.com|instagram\.com/(?:reels|reel)/|youtube\.com/shorts/|facebook\.com/reel/",
    re.IGNORECASE,
)


def _video_is_vertical(url):
    """True when `url` is a portrait-video page (TikTok, Reels, Shorts)."""
    return bool(VERTICAL_VIDEO_RE.search(url or ""))


def _twitch_parents():
    """The host names Twitch's clip player will accept. Twitch refuses to
    frame a clip unless `parent` matches the page hosting the iframe, so build
    it from this deployment's ALLOWED_HOSTS (the same list Django already
    trusts) instead of a hard-coded localhost that only works in development."""
    parents = []
    for host in settings.ALLOWED_HOSTS:
        host = (host or "").strip().lower().lstrip(".")
        host = host.split(":")[0]
        if host and host != "*" and host not in parents:
            parents.append(host)
    return parents or ["localhost"]


def _video_embed_url(url):
    """The <iframe> src for a recognised provider page, or None when `url` is
    not one -- e.g. a direct video file, which the caller plays in a plain
    <video>.

    The embed autoplays muted and loops where the provider allows it, matching
    the direct-file <video> (browsers only allow autoplay while muted). The
    provider draws its own controls for an embed, so the custom play/pause and
    sound overlay is not used here (see _render_inline_video)."""
    value = url or ""

    youtube = YOUTUBE_ID_RE.search(value)
    if youtube:
        video_id = youtube.group(1)
        params = [
            "rel=0",
            "playsinline=1",
            "modestbranding=1",
            "autoplay=1",
            "mute=1",
            "loop=1",                      #   loop=1 needs playlist=<id> too
            f"playlist={video_id}",
        ]
        start = re.search(r"[?&](?:t|start)=(\d+)", value)
        if start:
            params.append(f"start={start.group(1)}")
        return f"https://www.youtube.com/embed/{video_id}?" + "&".join(params)

    vimeo = VIMEO_ID_RE.search(value)
    if vimeo:
        return (
            f"https://player.vimeo.com/video/{vimeo.group(1)}"
            "?autoplay=1&muted=1&loop=1&playsinline=1&dnt=1"
        )

    tiktok = TIKTOK_ID_RE.search(value)
    if tiktok:
        return (
            f"https://www.tiktok.com/embed/v2/{tiktok.group(1)}"
            "?autoplay=1&loop=1"
        )

    instagram = INSTAGRAM_ID_RE.search(value)
    if instagram:
        return f"https://www.instagram.com/p/{instagram.group(1)}/embed/"

    facebook = FACEBOOK_ID_RE.search(value)
    if facebook:
        watch_url = f"https://www.facebook.com/watch/?v={facebook.group(1)}"
        query = urlencode(
            {
                "href": watch_url,
                "show_text": "false",
                "autoplay": "true",
                "mute": "1",
            }
        )
        return f"https://www.facebook.com/plugins/video.php?{query}"

    dailymotion = DAILYMOTION_ID_RE.search(value)
    if dailymotion:
        return (
            f"https://www.dailymotion.com/embed/video/{dailymotion.group(1)}"
            "?autoplay=1&mute=1"
        )

    twitch = TWITCH_CLIP_RE.search(value)
    if twitch:
        clip_id = twitch.group(1) or twitch.group(2)
        query = urlencode(
            [("clip", clip_id), ("autoplay", "true")]
            + [("parent", host) for host in _twitch_parents()]
        )
        return f"https://clips.twitch.tv/embed?{query}"

    twitter = TWITTER_STATUS_RE.search(value)
    if twitter:
        return f"https://platform.twitter.com/embed/Tweet.html?id={twitter.group(1)}"

    if "rumble.com/embed/" in value:
        return value
    rumble = RUMBLE_ID_RE.search(value)
    if rumble:
        return f"https://rumble.com/embed/{rumble.group(1)}/"

    odysee = ODYSEE_ID_RE.search(value)
    if odysee:
        return f"https://odysee.com/$/embed/{odysee.group(1)}"

    streamable = STREAMABLE_ID_RE.search(value)
    if streamable:
        return f"https://streamable.com/e/{streamable.group(1)}"

    vk = VK_ID_RE.search(value)
    if vk:
        return (
            "https://vk.com/video_ext.php?"
            + urlencode({"oid": vk.group(1), "id": vk.group(2), "autoplay": "1"})
        )

    loom = LOOM_ID_RE.search(value)
    if loom:
        return f"https://www.loom.com/embed/{loom.group(1)}"

    gdrive = GDRIVE_ID_RE.search(value)
    if gdrive:
        return f"https://drive.google.com/file/d/{gdrive.group(1)}/preview"

    #   Google Photos share links are app pages, not embeddable players. A
    #   link straight to the media file (googleusercontent.com/...mp4) has
    #   already fallen through to the direct-file <video> path above; a share
    #   page is left alone rather than framed as a broken player.
    return None

#   INLINE FILE ATTACHMENT TOKEN: "filel URL display text". Same shape as
#   the image token above (keyword, URL, optional trailing text) but
#   renders as a preview card with a downloadable link underneath, in the
#   normal flow of the paragraph instead of a floated picture -- see
#   _render_inline_file below.
FILE_TOKEN_RE = re.compile(r"^filel\s+(\S+)(?:\s+(.*))?$")

#   WHAT THE BROWSER CAN PREVIEW FOR A filel ATTACHMENT. Kept in step with
#   ARCHIVE.views.PREVIEW_*: a document opens in the browser's reader, audio
#   and video in a player, a picture in an <img>. Anything else gets a
#   file-type cover instead of trying to force a download inside an iframe.
FILE_PREVIEW_DOCUMENT_EXTENSIONS = {
    "pdf", "txt", "csv", "json", "rtf", "xml", "md", "log",
}
FILE_PREVIEW_AUDIO_EXTENSIONS = {
    "mp3", "wav", "ogg", "m4a", "aac", "flac",
}
FILE_PREVIEW_VIDEO_EXTENSIONS = {
    "mp4", "mov", "webm", "mkv", "avi", "m4v",
}
FILE_PREVIEW_IMAGE_EXTENSIONS = {
    "jpg", "jpeg", "png", "gif", "webp", "avif", "bmp", "svg",
}
_FILE_SHEET_SVG = (
    '<svg viewBox="0 0 64 80" width="52" height="65" fill="none" '
    'stroke="currentColor" stroke-width="2" stroke-linejoin="round" '
    'aria-hidden="true"><path d="M6 2h36l16 16v58a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2Z"/>'
    '<path d="M42 2v16h16"/></svg>'
)

#   BUTTON BLOCK TOKEN: "btn URL label text". A whole line that starts with
#   `btn` becomes one button-style link. The URL is the destination and the
#   trailing text is the label printed on the button -- the block-level
#   companion to the inline "[words](url)" link above. See
#   DOCS/NEWS_CONTENT_CONVENTION.MD.
BTN_TOKEN_RE = re.compile(r"^btn\s+(\S+)(?:\s+(.*))?$")

STORY_404_CONTENT = (
    "We may not have enough stories published yet"
    "or the story you are looking for was deleted by the publisher and is no "
    "longer in existence.".capitalize()
)


def _linkify_text(value, campaign=""):
    """Turn markdown links ([words](url)) and bare URLs into anchor tags
    while preserving normal text. A markdown link lets the writer show a
    short word instead of a long raw URL; the bare-URL form stays for links
    simply pasted into the text. Both are matched in one pass so a URL that
    already sits inside "[words](...)" is never linkified a second time.

    Every link that leaves the site is stamped with our referral parameters
    (see tag_outbound_url); `campaign` is the story slug that sent the
    click. A link back to our own site, or one already tagged by hand, is
    left as written."""
    safe_text = html.escape(value, quote=False)
    safe_text = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", safe_text)
    safe_text = re.sub(r"__(.+?)__", r"<em>\1</em>", safe_text)

    #   CONTACT TOKENS: resolve after escaping and emphasis so the stored
    #   placeholder becomes a safe mailto/tel anchor at render time. The
    #   values come from PANEL, never from the story row, so changing them
    #   updates every story that used the token.
    if CONTACT_TOKEN_RE.search(safe_text):
        support_email, customer_support_mobile = contact_values()
        safe_text = replace_contact_tokens(
            safe_text,
            support_email,
            customer_support_mobile,
            link=True,
        )

    def _anchor(match):
        label, url = match.group(1), match.group(2)
        if url is None:                       #   bare-URL branch (group 3)
            url = label = match.group(3)
        #   `safe_text` is already HTML-escaped, so a "&" in the author's URL
        #   is sitting here as "&amp;". Undo that before parsing so the
        #   tagging step sees the real query string, then escape the result
        #   for the attribute. Without this a second "&" would come back out
        #   as "&amp%3B" and break the link.
        raw_url = html.unescape(url)
        tagged = html.escape(tag_outbound_url(raw_url, campaign), quote=True)
        rel = _anchor_rel(raw_url)
        return f'<a href="{tagged}" rel="{rel}" target="_blank">{label}</a>'

    return _LINK_OR_URL_RE.sub(_anchor, safe_text)


def _image_filename_from_url(url):
    """Fallback alt text when a writer omits it: the filename from the URL."""
    name = urlparse(url).path.rsplit("/", 1)[-1]
    return name or url


def _file_extension_from_url(url):
    """Lower-case extension for a filel URL, or "" when it has none.

    The path is preferred. A download URL that hides the name in a
    `?filename=` query parameter still yields the right extension, so the
    preview matches the file the reader is being offered.
    """
    try:
        parsed = urlparse(url or "")
    except ValueError:
        return ""
    name = (parsed.path or "").rsplit("/", 1)[-1]
    if "." not in name:
        name = (parse_qs(parsed.query).get("filename") or [""])[0] or name
    if "." not in name or name.endswith("."):
        return ""
    return name.rsplit(".", 1)[-1].lower()


def _file_preview_kind(url):
    """How a filel attachment can be previewed: image, audio, video,
    document, or "" when the browser has no way of showing it."""
    extension = _file_extension_from_url(url)
    if extension in FILE_PREVIEW_IMAGE_EXTENSIONS:
        return "image"
    if extension in FILE_PREVIEW_AUDIO_EXTENSIONS:
        return "audio"
    if extension in FILE_PREVIEW_VIDEO_EXTENSIONS:
        return "video"
    if extension in FILE_PREVIEW_DOCUMENT_EXTENSIONS:
        return "document"
    return ""


def _safe_preview_url(url):
    """True for an http(s) or site-relative URL, so an author-supplied
    `filel javascript:...` can never become an iframe/player src."""
    value = url or ""
    if "\\" in value:
        return False
    try:
        parsed = urlparse(value)
    except ValueError:
        return False
    if parsed.scheme in ("http", "https"):
        return True
    return not parsed.scheme and not parsed.netloc and bool(parsed.path)


def _file_preview_src(url):
    """The URL the preview should load. A forced-download `filename=`
    parameter is dropped (otherwise the iframe would download instead of
    showing the file), and our own Cloudinary assets go through the
    same-origin proxy exactly like other media in the project."""
    try:
        parsed = urlparse(url or "")
        query = parse_qs(parsed.query, keep_blank_values=True)
        path_name = (parsed.path or "").rsplit("/", 1)[-1]
        #   A URL whose path already names the file (Cloudinary's
        #   /.../report.pdf?filename=report.pdf) only carries `filename` to
        #   force a download, so drop it. A generic endpoint such as
        #   /download?filename=report.pdf may need that parameter to find the
        #   file at all; keeping it gives the browser a chance to show it.
        if "filename" in query and "." in path_name:
            query.pop("filename", None)
            url = urlunparse(
                (
                    parsed.scheme,
                    parsed.netloc,
                    parsed.path,
                    parsed.params,
                    urlencode(query, doseq=True),
                    parsed.fragment,
                )
            )
    except ValueError:
        pass

    from ARCHIVE.templatetags.archive_extras import cloudinary_proxy

    return cloudinary_proxy(url)


def _file_preview_html(url, label):
    """The preview that sits above a filel download link.

    A browser-previewable file gets its real content; an Office document,
    archive, or unknown type gets a file-sheet cover naming its extension,
    because putting those in an iframe would start a download instead of a
    preview. The download link below is always the same anchor as before.
    """
    preview_url = _file_preview_src(url)
    kind = _file_preview_kind(url) if _safe_preview_url(preview_url) else ""
    safe_url = html.escape(preview_url, quote=True)
    safe_label = html.escape(label, quote=True)

    if kind == "image":
        return (
            '<div class="story-inline-file-preview is-image">'
            f'<img class="story-inline-file-preview-image" src="{safe_url}" '
            f'alt="{safe_label}" loading="lazy">'
            "</div>"
        )
    if kind == "audio":
        return (
            '<div class="story-inline-file-preview is-audio">'
            f'<audio class="story-inline-file-preview-audio" controls '
            f'preload="metadata" src="{safe_url}"></audio>'
            "</div>"
        )
    if kind == "video":
        return (
            '<div class="story-inline-file-preview is-video">'
            f'<video class="story-inline-file-preview-video" controls '
            f'playsinline preload="metadata" src="{safe_url}"></video>'
            "</div>"
        )
    if kind == "document":
        return (
            '<div class="story-inline-file-preview is-document">'
            f'<iframe class="story-inline-file-preview-frame" src="{safe_url}" '
            f'title="Preview: {safe_label}" loading="lazy"></iframe>'
            '<p class="story-inline-file-preview-note">'
            "If the preview does not load, use Download."
            "</p>"
            "</div>"
        )

    extension = _file_extension_from_url(url).upper() or "FILE"
    return (
        '<div class="story-inline-file-preview is-unavailable">'
        f'<span class="story-inline-file-preview-sheet" aria-hidden="true">{_FILE_SHEET_SVG}</span>'
        f'<span class="story-inline-file-preview-ext">{html.escape(extension)}</span>'
        '<span class="story-inline-file-preview-message">'
        "Preview not available in the browser. Download to open."
        "</span>"
        "</div>"
    )


def _archive_dimensions_for_url(url):
    """(width, height) for `url` if it is a picture that was uploaded
    through /archive/ (see ARCHIVE.views.ArchiveUploadView, which now
    requires and stores the real Cloudinary-confirmed size on every
    ArchiveImage row) -- (None, None) for any other URL, e.g. one pasted
    from outside the project."""
    dimensions = ArchiveImage.objects.filter(url=url).values("width", "height").first()
    if not dimensions:
        parsed_path = urlparse(url).path
        if "/cdn/" in parsed_path:
            parsed_path = parsed_path.split("/cdn/", 1)[1]
        elif parsed_path.startswith("/"):
            parsed_path = parsed_path.lstrip("/")
        if parsed_path:
            dimensions = ArchiveImage.objects.filter(url__endswith=parsed_path).values("width", "height").first()
    if not dimensions:
        return None, None
    return dimensions["width"], dimensions["height"]


def _render_inline_image(direction, url, alt_text):
    """Build the inline <figure> for an imgl/imgr/imgc token. Always smaller
    than the top-level hero image. imgl/imgr float left/right so
    surrounding text wraps it; imgc is centered and blocking -- it sits on
    its own line and nothing wraps around it, it is just kept smaller than
    the hero image the same way imgl/imgr are.

    Caption: when the author typed alt text after the URL, it is shown
    beneath the picture in a <figcaption>, the same way the headline image
    description shows under the banner. When no alt text was typed the file
    name is still used for the `alt` attribute (accessibility), but it is
    never printed as a caption.

    Width/height: if `url` is a picture from /archive/, its real, stored
    size (see _archive_dimensions_for_url above) is rendered straight onto
    the <img width height> attributes -- the browser reserves the right
    box before the picture even starts downloading, so there is no layout
    shift and no need to wait for the file to load. Any other URL (one
    pasted from outside the project, where no size is known ahead of time)
    still gets a size: a tiny inline `onload` sets width/height from the
    image's own natural size once it has actually loaded, which is the
    only way to know it without one. Either way the CSS on `.story-inline-fig`
    (max-width) and `.story-inline-img` (max-height) is what actually caps
    the on-page size -- these attributes are about reserving space and
    giving the browser real numbers to shrink from, not about overriding
    that cap."""
    caption = (alt_text or "").strip()
    alt = caption or _image_filename_from_url(url)
    fig_class = IMG_FIG_CLASSES.get(direction, "story-inline-fig-left")
    safe_url = html.escape(url, quote=True)
    safe_alt = html.escape(alt, quote=True)

    width, height = _archive_dimensions_for_url(url)
    if width and height:
        size_attrs = f' width="{width}" height="{height}"'
        onload_attr = ""
    else:
        size_attrs = ""
        onload_attr = ' onload="if(!this.getAttribute(\'width\')){this.width=this.naturalWidth;this.height=this.naturalHeight;}"'

    caption_html = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
    rel_attr = _media_rel_attr(url)
    return (
        f'<figure class="story-inline-fig {fig_class}">'
        f'<img class="story-inline-img" src="{safe_url}" alt="{safe_alt}"{rel_attr}'
        f'{size_attrs} loading="lazy"{onload_attr}>'
        f"{caption_html}</figure>"
    )


def _render_inline_file(url, display_text, campaign=""):
    """Build the preview card and download link for a "filel URL text" token.

    The preview sits at the top of the card, so a reader can see a PDF,
    picture, track or clip before downloading it; the download link is the
    same pill as before and stays directly underneath. This sits in the
    normal flow of the paragraph (unlike imgl/imgr, it is never floated --
    a file has no picture to wrap text around), but clicking the link
    downloads the file instead of navigating the reader away from the
    story. The `download` attribute only actually forces a download for a
    same-origin URL in most browsers, which is exactly what the
    `cloudinary_proxy` template filter is for (see
    ARCHIVE.templatetags.archive_extras) -- any file uploaded through this
    project and served back through /archive/cdn/... downloads correctly;
    an arbitrary external URL still gets a normal link, and (like every
    other outbound link) is stamped with our referral parameters."""
    label = (display_text or "").strip() or _image_filename_from_url(url)
    safe_url = html.escape(tag_outbound_url(url, campaign), quote=True)
    safe_label = html.escape(label, quote=True)
    rel = _anchor_rel(url)
    return (
        '<div class="story-inline-file-block">'
        f"{_file_preview_html(url, label)}"
        f'<a class="story-inline-file" href="{safe_url}" download rel="{rel}">'
        f'<span class="story-inline-file-icon" aria-hidden="true"><svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4" /><polyline points="7 10 12 15 17 10" /><line x1="12" x2="12" y1="15" y2="3" /></svg></span>{safe_label}</a>'
        "</div>"
    )


def _render_inline_button(url, label_text, campaign=""):
    """Build the block-level button for a "btn URL label" token.

    Unlike `filel`, this is not a download: it is a normal link the reader
    taps, styled to stand out as a call to action. The URL is the
    destination and the trailing text is the label printed on the button.
    When no label was typed the URL itself is printed so the button is never
    blank. It sits on its own line (a <p> wrapper), so it never floats and
    surrounding text never wraps around it. As with every other outbound
    link it carries our referral parameters."""
    label = (label_text or "").strip() or url
    safe_url = html.escape(tag_outbound_url(url, campaign), quote=True)
    safe_label = html.escape(label, quote=False)
    rel = _anchor_rel(url)
    return (
        f'<p class="story-inline-btn-row">'
        f'<a class="story-inline-btn" href="{safe_url}" rel="{rel}" target="_blank">{safe_label}</a>'
        f'</p>'
    )


def _render_inline_video(direction, url, caption_text):
    """Build the inline <figure> for a vidl/vidr/vidc token.

    Placement is identical to the image token: vidl/vidr float left/right so
    surrounding text wraps around the video, vidc is centered and blocking.
    The <video> autoplays muted on a loop -- browsers only allow a video to
    autoplay while it is muted -- and carries NO native control bar. Two
    controls are drawn on top of the video: the play/pause button
    (`data-video-toggle`) and a sound button (`data-video-sound`). Sound is
    off by default, and the reader can only hear a video while it is on
    screen (HOME/static/home/js/interactions.js enforces the in-view rule).
    Both buttons are wired in that same script.

    Caption: the trailing text is shown beneath the video in a <figcaption>,
    exactly like the image token. With no trailing text no caption is drawn
    (the accessible name falls back to a plain "Story video" label).

    A recognised provider page (see _video_embed_url -- YouTube, Vimeo,
    TikTok, Facebook, Instagram, Dailymotion, Twitch, X, Rumble, Odysee,
    Streamable, VK, Loom, Google Drive) is a page, not a file, so it is
    rendered in an <iframe> with the provider's own player instead: the
    figure carries `is-embed` and no overlay buttons are drawn. Portrait
    providers (TikTok, Reels, Shorts) also carry `is-vertical` so CSS can
    reserve a 9:16 box. Every other URL keeps the self-playing <video> below."""
    caption = (caption_text or "").strip()
    fig_class = VID_FIG_CLASSES.get(direction, "story-inline-fig-left")
    safe_aria = html.escape(caption or "Story video", quote=True)
    caption_html = f"<figcaption>{html.escape(caption)}</figcaption>" if caption else ""
    rel_attr = _media_rel_attr(url)

    embed_url = _video_embed_url(url)
    if embed_url:
        safe_embed = html.escape(embed_url, quote=True)
        vertical_class = " is-vertical" if _video_is_vertical(url) else ""
        return (
            f'<figure class="story-inline-fig story-inline-video is-embed{vertical_class} {fig_class}">'
            f'<div class="story-inline-video-frame">'
            f'<iframe class="story-inline-video-embed" src="{safe_embed}"{rel_attr} '
            f'title="{safe_aria}" loading="lazy" '
            f'allow="autoplay; encrypted-media; picture-in-picture; fullscreen" '
            f'allowfullscreen referrerpolicy="strict-origin-when-cross-origin"></iframe>'
            f'</div>'
            f"{caption_html}</figure>"
        )

    safe_url = html.escape(url, quote=True)
    return (
        f'<figure class="story-inline-fig story-inline-video {fig_class}">'
        f'<div class="story-inline-video-frame">'
        f'<video class="story-inline-video-el" src="{safe_url}"{rel_attr} muted loop playsinline '
        f'autoplay preload="metadata" aria-label="{safe_aria}" '
        f'onerror="this.onerror=null;this.src=\'/static/404_video.mp4\';"></video>'
        f'<button type="button" class="story-inline-video-toggle" data-video-toggle '
        f'aria-label="Pause video">'
        f'<svg class="story-inline-video-icon story-inline-video-icon-pause" width="16" height="16" '
        f'viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        f'<rect x="6" y="5" width="4" height="14" rx="1"></rect>'
        f'<rect x="14" y="5" width="4" height="14" rx="1"></rect></svg>'
        f'<svg class="story-inline-video-icon story-inline-video-icon-play" width="16" height="16" '
        f'viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        f'<path d="M8 5v14l11-7z"></path></svg>'
        f'</button>'
        f'<button type="button" class="story-inline-video-toggle story-inline-video-sound" '
        f'data-video-sound aria-label="Unmute video">'
        f'<svg class="story-inline-video-icon story-inline-video-icon-sound-on" width="16" height="16" '
        f'viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        f'<path d="M11 5L6 9H3v6h3l5 4V5z"></path>'
        f'<path d="M15.5 8.5a5 5 0 0 1 0 7" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"></path>'
        f'<path d="M18.5 5.5a9 9 0 0 1 0 13" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"></path></svg>'
        f'<svg class="story-inline-video-icon story-inline-video-icon-sound-off" width="16" height="16" '
        f'viewBox="0 0 24 24" fill="currentColor" aria-hidden="true">'
        f'<path d="M11 5L6 9H3v6h3l5 4V5z"></path>'
        f'<line x1="16" y1="9" x2="22" y2="15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"></line>'
        f'<line x1="22" y1="9" x2="16" y2="15" stroke="currentColor" stroke-width="1.8" stroke-linecap="round"></line></svg>'
        f'</button></div>'
        f"{caption_html}</figure>"
    )


_TABLE_SEP_RE = re.compile(r'^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)+\|?\s*$')


def _split_table_row(line):
    line = line.strip()
    if line.startswith('|'):
        line = line[1:]
    if line.endswith('|'):
        line = line[:-1]
    return [cell.strip() for cell in line.split('|')]


def _table_cell_align(cell):
    cell = cell.strip()
    left = cell.startswith(':')
    right = cell.endswith(':')
    if left and right:
        return 'center'
    if right:
        return 'right'
    return 'left'


def _parse_markdown_table(lines, start_index, campaign=""):
    """Parse a markdown pipe table starting at start_index.
    Returns (html, next_index) or None."""
    if start_index + 1 >= len(lines):
        return None
    header_line = lines[start_index].strip()
    sep_line = lines[start_index + 1].strip()
    if not header_line.startswith('|') or '|' not in header_line[1:]:
        return None
    if not _TABLE_SEP_RE.match(sep_line):
        return None

    headers = _split_table_row(header_line)
    aligns = [_table_cell_align(c) for c in _split_table_row(sep_line)]
    if len(aligns) < len(headers):
        aligns += ['left'] * (len(headers) - len(aligns))

    rows = []
    i = start_index + 2
    while i < len(lines):
        row_line = lines[i].strip()
        if not row_line or not row_line.startswith('|'):
            break
        rows.append(_split_table_row(row_line))
        i += 1

    def _cell_style(idx):
        a = aligns[idx] if idx < len(aligns) else 'left'
        return f' style="text-align:{a};"' if a != 'left' else ''

    thead_cells = []
    for idx, cell in enumerate(headers):
        thead_cells.append(f'<th{_cell_style(idx)}>{_linkify_text(cell, campaign)}</th>')
    body_rows = []
    for row in rows:
        tds = []
        for idx in range(len(headers)):
            cell = row[idx] if idx < len(row) else ''
            tds.append(f'<td{_cell_style(idx)}>{_linkify_text(cell, campaign)}</td>')
        body_rows.append('<tr>' + ''.join(tds) + '</tr>')

    html = (
        '<div class="story-table-wrap">'
        '<table class="story-table">'
        '<thead><tr>' + ''.join(thead_cells) + '</tr></thead>'
        '<tbody>' + ''.join(body_rows) + '</tbody>'
        '</table></div>'
    )
    return html, i


def parse_story_content(content, campaign=""):
    """Render story text into a readable article structure with SEO-friendly blocks.

    `campaign` is the story slug; every outbound link the parser draws is
    stamped with our referral parameters naming that story (see
    tag_outbound_url). It defaults to "" so the news editor's JavaScript
    preview -- and every test -- can call the parser without a story."""
    if not content:
        return ""

    lines = [line.rstrip() for line in content.strip().splitlines()]
    blocks = []
    i = 0

    while i < len(lines):
        line = lines[i].strip()
        if not line:
            i += 1
            continue

        img_match = IMG_TOKEN_RE.match(line)
        if img_match:
            direction, url, alt_text = img_match.groups()
            blocks.append(_render_inline_image(direction, url, alt_text))
            i += 1
            continue

        file_match = FILE_TOKEN_RE.match(line)
        if file_match:
            url, display_text = file_match.groups()
            blocks.append(_render_inline_file(url, display_text, campaign))
            i += 1
            continue

        vid_match = VID_TOKEN_RE.match(line)
        if vid_match:
            direction, url, caption_text = vid_match.groups()
            blocks.append(_render_inline_video(direction, url, caption_text))
            i += 1
            continue

        btn_match = BTN_TOKEN_RE.match(line)
        if btn_match:
            url, label_text = btn_match.groups()
            blocks.append(_render_inline_button(url, label_text, campaign))
            i += 1
            continue

        if line.startswith('|'):
            table_block = _parse_markdown_table(lines, i, campaign)
            if table_block:
                html_block, i = table_block
                blocks.append(html_block)
                continue

        heading_match = re.match(r"^(#+)\s*(.*)$", line)
        if heading_match:
            heading_level = len(heading_match.group(1))
            heading_text = heading_match.group(2).strip()
            if heading_text:
                tag_level = min(heading_level + 1, 4)
                blocks.append(f'<h{tag_level}>{_linkify_text(heading_text, campaign)}</h{tag_level}>')
            i += 1
            continue

        if re.match(r"^\*\s+", line):
            items = []
            while i < len(lines):
                current = lines[i].strip()
                if not current or not re.match(r"^\*\s+", current):
                    break
                items.append(current[2:].strip())
                i += 1
            blocks.append('<ul>' + ''.join(f'<li>{_linkify_text(item, campaign)}</li>' for item in items if item) + '</ul>')
            continue

        if re.match(r"^\d+\.\s+", line):
            items = []
            while i < len(lines):
                current = lines[i].strip()
                if not current or not re.match(r"^\d+\.\s+", current):
                    break
                match = re.match(r"^\d+\.\s+(.*)$", current)
                if match:
                    items.append(match.group(1).strip())
                i += 1
            blocks.append('<ol>' + ''.join(f'<li>{_linkify_text(item, campaign)}</li>' for item in items if item) + '</ol>')
            continue

        paragraph_lines = []
        while i < len(lines):
            current = lines[i].strip()
            if not current:
                break
            if current.startswith('|') and (i + 1) < len(lines) and _TABLE_SEP_RE.match(lines[i + 1].strip()):
                break
            if re.match(r"^(#+\s+|\*\s+|\d+\.\s+|imgl\s+|imgr\s+|imgc\s+|vidl\s+|vidr\s+|vidc\s+|filel\s+|btn\s+)", current):
                break
            paragraph_lines.append(current)
            i += 1
            if i < len(lines) and not lines[i].strip():
                break

        paragraph = ' '.join(paragraph_lines).strip()
        if paragraph:
            blocks.append(f'<p>{_linkify_text(paragraph, campaign)}</p>')

    return '\n'.join(blocks)


#   STORY TABLE OF CONTENTS
#   parse_story_content above returns the whole story body as one HTML
#   string. A long story is far easier to skim when every heading is a jump
#   target, so enhance_story_body runs over that HTML and (a) gives each
#   heading a stable, unique `id` and (b) inserts a "TABLE OF CONTENT"
#   section right after the first paragraph. Only #-style headings exist
#   (DOCS/NEWS_CONTENT_CONVENTION.MD) and parse_story_content maps them to
#   h2/h3/h4, so the heading pattern below never has to think about h1/h5.
#   This runs on the parsed HTML in the VIEW only, so parse_story_content's
#   exact output -- which the news editor's JavaScript preview mirrors word
#   for word -- is never touched.
#
#   THE AUTHOR DECIDES. Blog.toc_mode (a dropdown on the add/edit editor) is
#   what turns this on and picks how much of the list is open on arrival:
#   Off returns the parser's output untouched (byte-for-byte, so nothing is
#   imposed on a reader who never asked for a list); the three on-levels are
#   "title only", "top sections" and "fully open". See Blog.TOC_* in
#   BLOG.models. The list itself is a nested tree of the #/##/### headings,
#   so a "top sections" reader sees just the # rows with a chevron beside
#   each one that has children.
_STORY_HEADING_RE = re.compile(r"<h([2-4])>(.*?)</h\1>", re.DOTALL)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_TOC_CHEVRON = (
    '<svg class="story-toc-chevron" viewBox="0 0 16 16" width="18" height="18" '
    'aria-hidden="true" focusable="false"><path d="M4 6.5 8 10.5 12 6.5" '
    'fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" '
    'stroke-linejoin="round"/></svg>'
)


def _toc_slug(text, seen):
    """A unique, URL-safe id for one heading. slugify drops the markdown
    noise (a heading can hold a link or bold text), and a repeated heading --
    or two different headings that slugify the same way -- gets a -2/-3
    suffix so no id collides and every anchor lands on the right section. A
    heading of only punctuation or emoji falls back to "part". Every id is
    prefixed with "section-": that keeps a heading whose text happens to
    slugify to one of the page's own ids (e.g. "story-heading",
    "main-content", "comments-title") from hijacking that element and
    sending the jump link to the wrong place."""
    base = slugify(text) or "part"
    candidate = f"section-{base}"
    suffix = 2
    while candidate in seen:
        candidate = f"section-{base}-{suffix}"
        suffix += 1
    seen.add(candidate)
    return candidate


def _toc_tree(headings):
    """Turn the flat [(level, slug, text), ...] list into a nested tree so the
    table of contents can show the #/##/### hierarchy. A heading nests under
    the nearest previous heading of a lower level; a jump straight from # to
    ### (a skipped level) simply nests the ### under that #. Each node is
    {"level", "slug", "text", "children"}."""
    roots = []
    stack = []
    for level, slug, text in headings:
        node = {"level": level, "slug": slug, "text": text, "children": []}
        while stack and stack[-1]["level"] >= level:
            stack.pop()
        (stack[-1]["children"] if stack else roots).append(node)
        stack.append(node)
    return roots


def _render_toc_nodes(nodes, branches_open):
    """One <li> per node. A node with children gets a chevron dropdown button
    that reveals its nested <ol>; the "fully open" level starts every branch
    open, the other on-levels start them closed. A leaf is just its link."""
    items = []
    for node in nodes:
        link = (
            f'<a class="story-toc-link" href="#{node["slug"]}">'
            f'{escape(node["text"])}</a>'
        )
        if node["children"]:
            expanded = "true" if branches_open else "false"
            hidden = "" if branches_open else " hidden"
            items.append(
                f'<li class="story-toc-item story-toc-item--has-children" data-level="{node["level"]}">'
                '<div class="story-toc-row">'
                f"{link}"
                '<button type="button" class="story-toc-branch" '
                f'aria-expanded="{expanded}" aria-label="Toggle subsections">'
                f"{_TOC_CHEVRON}</button>"
                "</div>"
                f'<ol class="story-toc-children"{hidden}>'
                f'{_render_toc_nodes(node["children"], branches_open)}</ol>'
                "</li>"
            )
        else:
            items.append(
                f'<li class="story-toc-item" data-level="{node["level"]}">'
                f'<div class="story-toc-row">{link}</div>'
                "</li>"
            )
    return "".join(items)


def _story_toc_html(headings, toc_mode):
    """The <nav> block itself. The outer <details> starts open for levels 2
    and 3 and closed for level 1 ("title only"), and the branch buttons start
    open only for level 3. That is the whole difference between the three
    collapse levels: the same tree, three different starting states. The
    "TABLE OF CONTENT" label is always visible in the summary row, so even a
    level-1 reader sees the section exists."""
    branches_open = toc_mode == Blog.TOC_FULL
    shell_open = " open" if toc_mode in (Blog.TOC_TOP_LEVEL, Blog.TOC_FULL) else ""
    rows = _render_toc_nodes(_toc_tree(headings), branches_open)
    return (
        '<nav class="story-toc" aria-label="Table of contents" '
        f'data-story-toc data-toc-mode="{toc_mode}">'
        f'<details class="story-toc-shell"{shell_open}>'
        '<summary class="story-toc-head">'
        '<span class="story-toc-title">TABLE OF CONTENT</span>'
        f"{_TOC_CHEVRON}"
        "</summary>"
        f'<ol class="story-toc-list">{rows}</ol>'
        "</details></nav>"
    )


def enhance_story_body(html_body, toc_mode=0, author_name=""):
    """When the author chose a table of contents for a story (Blog.toc_mode
    other than "Off"), give every heading in the parsed body a stable `id`
    and splice the "TABLE OF CONTENT" section in right after the first
    paragraph. With the mode off -- the default, and every story written
    before this existed -- the parsed body is returned untouched. Called only
    by StoryDetailView, never by parse_story_content, so the parser stays
    byte-for-byte identical for the editor preview and its tests."""
    if not html_body or not toc_mode:
        return html_body

    headings = []
    seen_slugs = set()

    def _tag_heading(match):
        level = int(match.group(1))
        inner = match.group(2)
        #   The plain, tag-free heading text is what the link shows and what
        #   the id is built from -- a heading holding <a>/<strong> must not
        #   leak its markup into either.
        plain = html.unescape(_HTML_TAG_RE.sub("", inner)).strip()
        slug = _toc_slug(plain, seen_slugs)
        headings.append((level, slug, plain))
        return f'<h{level} id="{slug}">{inner}</h{level}>'

    with_ids = _STORY_HEADING_RE.sub(_tag_heading, html_body)

    #   No headings means there is nothing to list; the body (with no ids
    #   added) is returned as the parser made it.
    if not headings:
        return with_ids

    #   Add "About Author" as the last item in TOC when author name is provided
    author_name_clean = (author_name or "Abureport-Author").strip().capitalize()
    if author_name_clean:
        headings.append((2, "about-author", f"About Author - {author_name_clean}"))

    #   Blocks are newline-joined (see parse_story_content), so walk them and
    #   drop the TOC just after the first real paragraph -- one that starts
    #   with a bare "<p>". The button row ("<p class=...>") deliberately does
    #   not match: it is not prose, so the TOC should not be pushed below it.
    #   A body that opens with a picture, video, list or heading and has no
    #   paragraph at all still gets the TOC, at the very top.
    blocks = with_ids.split("\n")
    insert_at = 0
    for index, block in enumerate(blocks):
        if block.startswith("<p>"):
            insert_at = index + 1
            break
    blocks.insert(insert_at, _story_toc_html(headings, toc_mode))
    return "\n".join(blocks)


TICKER_MARKER_RE = re.compile(r"^(#{1,6}\s*|\*\s+|\d+\.\s+)")


def _clean_content_block(block):
    """Plain-text rendering of one content block (one paragraph/heading/list
    chunk, i.e. the text between blank lines): strips this project's
    markdown-style markers (#, *, __, **) and replaces an inline
    imgl/imgr/imgc token with its alt text, a vidl/vidr/vidc token with its
    caption, a filel token with its link text and a btn token with its button
    label, so nothing but readable prose survives. A markdown link
    ([words](url)) keeps its words and drops the address. Shared by
    build_ticker_text (the whole story, for the reading marquee) and the
    og/meta excerpt built in StoryDetailView.get (just the story's first
    block) -- neither should ever leak a raw
    imgl/imgr/imgc/vidl/vidr/vidc/filel/btn token, a [words](url) address, or
    a leftover #/*/**/__ marker, into what a reader (or a search engine's
    snippet/the page's own <head> tags) sees."""
    has_contact_token = bool(CONTACT_TOKEN_RE.search(block))
    support_email = customer_support_mobile = ""
    if has_contact_token:
        support_email, customer_support_mobile = contact_values()
    lines = []
    for line in block.splitlines():
        line = line.strip()
        if not line:
            continue
        if _TABLE_SEP_RE.match(line):
            continue
        if line.startswith('|') and '|' in line[1:]:
            cells = [c.strip() for c in _split_table_row(line) if c.strip()]
            line = ' | '.join(cells)
        btn_match = BTN_TOKEN_RE.match(line)
        if btn_match:
            btn_url, btn_label = btn_match.groups()
            line = (btn_label or "").strip() or btn_url
        else:
            img_match = IMG_TOKEN_RE.match(line)
            if img_match:
                _, img_url, img_alt = img_match.groups()
                line = (img_alt or "").strip() or _image_filename_from_url(img_url)
            else:
                vid_match = VID_TOKEN_RE.match(line)
                if vid_match:
                    _, vid_url, vid_caption = vid_match.groups()
                    line = (vid_caption or "").strip() or _image_filename_from_url(vid_url)
                else:
                    file_match = FILE_TOKEN_RE.match(line)
                    if file_match:
                        file_url, file_text = file_match.groups()
                        line = (file_text or "").strip() or _image_filename_from_url(file_url)
                    else:
                        line = TICKER_MARKER_RE.sub("", line)
                        line = MARKDOWN_LINK_RE.sub(r"\1", line)
                        line = line.replace("**", "").replace("__", "")
        if line:
            #   Excerpt/ticker surfaces get the CURRENT contact value, never
            #   the stored placeholder (and never a stale address).
            lines.append(replace_contact_tokens(
                line, support_email, customer_support_mobile, link=False
            ))
    return " ".join(lines).strip()


def _build_meta_description(content, max_len=160):
    """A non-empty description for the story page's meta/OG/Twitter tags and
    its JSON-LD `description` (see StoryDetailView.get).

    The opening paragraph is preferred, but a one-line opener ("The match
    ended 2-0.") makes a poor snippet, so the following plain-text blocks are
    appended until there is enough to read. Blocks that clean down to nothing
    (a lone imgl/btn token, a bare heading marker) are skipped, so the tag is
    never empty when the story has any prose at all. Trimmed on a word
    boundary so it never ends mid-word."""
    if not content:
        return ""
    blocks = [block for block in re.split(r"\n\s*\n", content.strip()) if block.strip()]
    parts, length = [], 0
    for block in blocks:
        text = _clean_content_block(block)
        if not text:
            continue
        parts.append(text)
        length += len(text) + 1
        if length >= max_len:
            break
    description = " ".join(parts).strip()
    if len(description) > max_len:
        description = description[:max_len].rsplit(" ", 1)[0].rstrip(" ,;:-")
    return description


def build_ticker_text(content):
    """Plain-text feed for the reading marquee at the top of the story page.
    Cleans every paragraph/block with _clean_content_block above and joins
    them with ' * ' so the whole story can be read in one continuous pass
    while it scrolls."""
    if not content:
        return ""

    blocks = [block for block in re.split(r"\n\s*\n", content.strip()) if block.strip()]
    cleaned_blocks = [text for block in blocks if (text := _clean_content_block(block))]

    return " •• ".join(cleaned_blocks)

class StoryHome(View):
    """Redirect to the latest story. This is not meant to exist as a page
    itself, but it is useful for SEO purposes to have a /blog/ URL that
    points to the latest story instead of a bare numeric ID."""
    def get(self, request):
        latest_story = Blog.objects.order_by("-date_created").first()
        if latest_story:
            return redirect("blog:story_detail", blog_slug=latest_story.slug)
        return render(request, "blog/story_404.html", {"blog_id": "latest", "decoy_content": STORY_404_CONTENT, "suggested_stories": _suggested_stories()}, status=404)
def _suggested_stories():
    """Latest stories for the "you might be interested in" block of the story 404 page."""
    from HOME.views import latest_stories_for_404  #   LOCAL IMPORT: HOME.views already imports BLOG.models

    return latest_stories_for_404()


def _story_with_slug_prefix(blog_slug):
    prefix = slugify(blog_slug)
    if not prefix:
        return None
    return (
        Blog.objects.filter(slug__startswith=prefix)
        .order_by("-date_created", "-pk")
        .first()
    )


class RootStorySlugFallbackView(View):
    def get(self, request, blog_slug):
        matching_story = _story_with_slug_prefix(blog_slug)
        if matching_story:
            return redirect("blog:story_detail", blog_slug=matching_story.slug)
        raise Http404


class StoryDetailView(View):
    def get(self, request, blog_slug):
        story_cache_key = f"blog-{blog_slug}"
        not_found_cache_key = (
            f"{STORY_NOT_FOUND_CACHE_PREFIX}{slugify(blog_slug)}"
        )
        not_found = cache.get(not_found_cache_key, False)
        blog = None if not_found else cache.get(story_cache_key)
        if blog is None and not not_found:
            blog = Blog.objects.filter(
                slug=blog_slug
            ).select_related("author__staffprofile").first()
            if blog is not None:
                cache.set(story_cache_key, blog, timeout=100)

        if blog is None:
            if not not_found:
                matching_story = _story_with_slug_prefix(blog_slug)
                if matching_story:
                    return redirect("blog:story_detail", blog_slug=matching_story.slug)
                cache.set(
                    not_found_cache_key,
                    True,
                    timeout=STORY_NOT_FOUND_CACHE_TTL,
                )
            return render(
                request,"blog/story_404.html",{"blog_id": blog_slug, "decoy_content": STORY_404_CONTENT, "suggested_stories": _suggested_stories()},status=404,)
            
        #   A STORY STAFF HAVE EDITED SINCE PUBLISHING TELLS THE READER SO, EVERY
        #   TIME IT IS OPENED. `last_edited` is only ever set by
        #   HOME.views.EditNewsView, so null means "never edited" and nothing is
        #   shown. The "story-edited" tag is what interactions.js keys off to
        #   show this one as a notice at the TOP of the page instead of the
        #   usual bottom toast.
        if blog.last_edited:
            messages.info(
                request,
                f"Last updated {blog.edited_gap_label} after its initial publication.",
                extra_tags="story-edited",
            )

        #   THE STORY ROW ABOVE COMES FROM A 100s CACHE, SO ITS `likes` CAN BE
        #   STALE. Other readers may have liked/unliked meanwhile, so the
        #   counter is always re-read from the database before rendering.
        blog.refresh_from_db(fields=["likes", "views"])
        is_liked = (
            request.user.is_authenticated
            and BlogLike.objects.filter(blog=blog, user=request.user).exists()
        )

        #   `blog` can arrive from a 100s Redis cache, so refresh mutable
        #   author/account state before rendering public identity.
        try:
            blog.author.refresh_from_db(fields=["deleted_at", "is_active", "profile_img"])
        except Exception:
            pass
        blog.__dict__.pop("author_name", None)
        is_author_hibernated = bool(getattr(blog.author, "deleted_at", None))

        #   `blog` can arrive from a 100s Redis cache, so a row pickled just
        #   before this field shipped would not carry `toc_mode`. getattr keeps
        #   that first request from 500-ing; the cache self-heals in 100s.
        author_name = getattr(blog, "author_name", "") or ""
        render_version = blog.last_updated.isoformat() if blog.last_updated else "unversioned"
        author_version = hashlib.sha256(author_name.encode("utf-8")).hexdigest()[:12]
        rendered_story = cache_or_run(
            (
                f"story-render:{blog.pk}:{render_version}:"
                f"{getattr(blog, 'toc_mode', 0)}:{author_version}"
            ),
            lambda: {
                "body": enhance_story_body(
                    parse_story_content(
                        blog.content,
                        blog.slug,
                    ),
                    getattr(blog, "toc_mode", 0),
                    author_name,
                ),
                "ticker": build_ticker_text(blog.content),
            },
            timeout=100,
        )
        blog_content = rendered_story["body"]
        ticker_text = rendered_story["ticker"]

        comments = blog.comments.select_related("author", "author__staffprofile").order_by("id")

        try:
            author_profile = blog.author.staffprofile
        except Exception:
            author_profile = None

        if not author_profile and not is_author_hibernated:
            info_logger(msg=f"MISSING STAFFPROFILE: story for author_id={blog.author_id} was found with no staff profile")
            #   The page renders normally, but with a real 404 status so search
            #   engines never index a story whose author has no profile.
            return render(request, "blog/staffprofile_404.html", {"blog": blog}, status=404)

        author_tags = []
        if not is_author_hibernated and author_profile and isinstance(author_profile.speciality, list):
            author_tags = [str(tag).strip() for tag in author_profile.speciality if str(tag).strip()]

        #   The author's latest stories for the sidebar rail, newest first, the
        #   story being read excluded and the list capped at three.
        author_latest_stories = (
            Blog.objects.filter(author=blog.author)
            .exclude(pk=blog.pk)
            .order_by("-date_created", "-pk")[:3]
        )


        #   Only a confirmed non-bot, non-HTMX page visit moves the counter.
        #   A short per-story/per-IP cache key makes accidental reloads
        #   idempotent without storing the address in the cache key.
        if is_bot_request(request):
            info_logger(
                msg=(
                    f"BOT VIEW (no +1) on '{blog.slug}': ip={get_client_ip(request)} "
                    f"ua={request.META.get('HTTP_USER_AGENT', '')[:200]!r}"
                )
            )
        elif request.headers.get("HX-Request", "").lower() != "true":
            remote_addr = get_client_ip(request).strip() or "unknown"
            address_hash = hmac.new(
                settings.SECRET_KEY.encode("utf-8"),
                remote_addr.encode("utf-8"),
                hashlib.sha256,
            ).hexdigest()
            view_dedupe_key = f"story-view:{blog.pk}:{address_hash}"
            if cache.add(view_dedupe_key, "1", timeout=10):
                Blog.objects.filter(pk=blog.pk).update(views=F("views") + 1)
                blog.refresh_from_db(fields=["views"])

                #   TIMESTAMPED HISTORY behind Blog.views. The row is queued
                #   in the analytics cache in the SAME dedupe branch as the
                #   counter bump, then written by the /health flush. Analytics
                #   reads the database plus the still-pending cache rows, so
                #   the numbers agree even before the flush runs.
                from SERVICE_INTERNAL.analytics_buffer import buffer_story_view
                buffer_story_view(
                    blog_id=blog.pk,
                    user_id=request.user.pk if request.user.is_authenticated else None,
                )

                alert_interval = getattr(settings, "STORY_VIEWS_ALERT_INTERVAL", 10)
                if (
                    not is_author_hibernated
                    and author_profile
                    and getattr(author_profile, "get_blog_notification", False)
                    and blog.views > 0
                    and blog.views % alert_interval == 0
                ):
                    _try_send_story_views_alert_email(blog.author, blog)

        if request.user.is_authenticated:
            # THROUGH LET ME ACCESS THE BG MODEL THAT DJANGO CREATE FOR M2M
            already = Blog.non_anonymous_viewer.through.objects.filter(
                blog=blog, auth=request.user
            ).exists()
            if not already:
                Blog.non_anonymous_viewer.through.objects.create(blog=blog, auth=request.user)

            #   TIMESTAMPED READ: the M2M above predates this and carries no
            #   time, so it can only ever be ordered by the story's publish
            #   date. The "Continue reading" popup needs the true "last read"
            #   order, so every open bumps one row here too. Imported locally
            #   to keep BLOG from importing HOME at module load.
            from HOME.models import ReadingHistory

            ReadingHistory.objects.update_or_create(
                user=request.user, blog=blog, defaults={"read_at": timezone.now()}
            )

        is_bookmarked = request.user.is_authenticated and blog.bookmarked_by.filter(user=request.user).exists()

        #   AUTHOR PORTFOLIO + FOLLOW: hibernated authors are anonymized and
        #   must not expose follow controls or real identity links.
        author_has_portfolio = (not is_author_hibernated) and blog.author.is_active and (
            blog.author.is_staff or blog.author.is_admin or blog.author.is_superuser
        )
        author_portfolio_url = (
            reverse("staff:portfolio", args=[author_profile.slug])
            if author_has_portfolio and author_profile and getattr(author_profile, "slug", "")
            else ""
        )
        is_following_author = bool(
            author_has_portfolio
            and request.user.is_authenticated
            and AuthorFollow.objects.filter(follower=request.user, author=blog.author).exists()
        )
        author_follower_count = (
            AuthorFollow.objects.filter(author=blog.author).count() if author_has_portfolio else 0
        )
        #   DESCRIPTION for the <head> meta/OG/Twitter tags and the story's
        #   JSON-LD node. Built from the opening paragraph and, when that is
        #   too thin to read (or cleans down to nothing, e.g. a lone image
        #   token), the blocks that follow -- so the tag is never an empty
        #   string or a one-word snippet. _clean_content_block also drops any
        #   imgl/imgr/imgc/filel token down to just its alt/link text, so one
        #   never leaks into the <head> (see StoryDetailView.get context).
        og_descr = _build_meta_description(blog.content) or (blog.heading or "")

        #   STRUCTURED DATA: the story's NewsArticle, with its `author` built as
        #   a full Person node from the shared schema builder. The Person's @id
        #   is keyed on the author's portfolio slug, so this byline and the
        #   author's portfolio page resolve to ONE entity (E-E-A-T) instead of
        #   two unrelated nodes, and `worksFor` attaches it to the publisher.
        #   The image is the same same-origin cdn URL the page renders, resolved
        #   against the canonical domain (never the request host).
        from ARCHIVE.templatetags.archive_extras import cloudinary_proxy
        from SERVICE_INTERNAL.config import About, StaffConfig
        from SERVICE_INTERNAL.schema import dumps, news_article_node, person_node
        from STAFF.views import _portfolio_socials

        if is_author_hibernated:
            author_schema = person_node(
                name="Unknown",
                slug="",
                url="",
                image="",
                description="",
                job_title="",
                same_as=[],
                knows_about=[],
            )
        else:
            author_schema = person_node(
                name=blog.author_name,
                slug=(author_profile.slug if author_profile else "") or "",
                url=f"{About.domain}{author_portfolio_url}" if author_portfolio_url else "",
                image=blog.author.profile_img or "",
                description=((author_profile.bio or "").strip()[:300] if author_profile else ""),
                job_title=StaffConfig.role_label(author_profile.role) if author_profile and author_profile.role else "",
                same_as=[
                    social["url"]
                    for social in (_portfolio_socials(author_profile, blog.author_name) if author_profile else [])
                ],
                knows_about=author_tags,
            )

        article_image = ""
        if blog.image_1:
            proxied = cloudinary_proxy(blog.image_1)
            article_image = f"{About.domain}{proxied}" if str(proxied).startswith("/") else str(proxied)
        article_schema_json = dumps(
            {
                "@context": "https://schema.org",
                **news_article_node(
                    headline=blog.heading,
                    url=f"{About.domain}{request.path}",
                    description=og_descr,
                    author=author_schema,
                    image=article_image,
                    date_published=blog.date_created.isoformat() if blog.date_created else "",
                    date_modified=(
                        (blog.last_updated or blog.date_created).isoformat() if blog.date_created else ""
                    ),
                    section=blog.get_category_display(),
                    word_count=blog.word_count,
                ),
            }
        )

        context = {
            "blog": blog,
            "excerp": og_descr,
            "article_schema_json": article_schema_json,
            "blog_content_html": blog_content,
            "ticker_text": ticker_text,
            "comments": comments,
            "author_profile": None if is_author_hibernated else author_profile,
            "author_tags": author_tags,
            "author_latest_stories": author_latest_stories,
            "is_bookmarked": is_bookmarked,
            "is_liked": is_liked,
            "liked_comment_ids": request.session.get("liked_comments", []) if request.user.is_authenticated else [],
            "bookmark_count": blog.bookmarked_by.count(),
            "author_portfolio_url": author_portfolio_url,
            "follow_endpoint": (
                reverse("staff:author_follow", args=[blog.author_id]) if author_has_portfolio else ""
            ),
            "is_following_author": is_following_author,
            "author_follower_count": author_follower_count,
            "is_author_hibernated": is_author_hibernated,
            "social_links": []
            if is_author_hibernated
            else [
                ("Twitter", getattr(author_profile, "twitter_handle", "#") if author_profile else "#"),
                ("Facebook", getattr(author_profile, "facebook_handle", "#") if author_profile else "#"),
                ("WhatsApp", getattr(author_profile, "whatsapp_handle", "#") if author_profile else "#"),
            ],
        }

        #   CONTINUE READING ON A STORY PAGE: signed in readers only, so the
        #   bookmarked reader gets the "keep on reading" sheet here too. The
        #   story they are on is excluded -- it was just written to their
        #   ReadingHistory above, and offering it back would be odd. Imported
        #   locally to keep BLOG from importing HOME at module load.
        if request.user.is_authenticated:
            from HOME.views import (
                CONTINUE_COOLDOWN_STORY_MS,
                _continue_popup_context,
            )

            context.update(
                _continue_popup_context(
                    request.user,
                    exclude_ids=[blog.id],
                    scope="story",
                    cooldown_ms=CONTINUE_COOLDOWN_STORY_MS,
                )
            )
            context["continue_popup_enabled"] = True

        return render(request, "blog/story_detail.html", context)


#   IN-STORY ADVERT POPUP: pool settings. A pool of live adverts is drawn from
#   the database once, then every reader's GET is answered from the cache for
#   the next STORY_ADS_CACHE_TTL seconds. When it expires the next request
#   draws a fresh random pool, so the adverts keep rotating without the
#   database being hit on every popup of every reader.
STORY_ADS_POOL_SIZE = 3
STORY_ADS_CACHE_TTL = 120  # seconds
STORY_ADS_CACHE_KEY = "story_ads_pool_v3"


def _load_story_ads_pool():
    """Draw up to STORY_ADS_POOL_SIZE random live adverts (the only DB hit).

    Returned as a dict, never a bare list: SERVICE_INTERNAL.abstract.get_cache
    treats a falsy value as "not cached", so an empty list would send every
    request back to the database while no advert is live. {"ads": []} is
    truthy, so "nothing live" is cached for the same two minutes."""
    from Partner.landing import advert_landing_url
    from Partner.models import AdvertImage

    live = (
        AdvertImage.objects.select_related("landing_page__author", "reference")
        .filter(
            is_active=True,
            expiry_date__gte=timezone.now(),
        )
        .exclude(image_url="")
        .order_by("?")[:STORY_ADS_POOL_SIZE]
    )
    ads = []
    for row in live:
        landing = getattr(row, "landing_page", None)
        reference = getattr(row, "reference", None)
        reference_code = (reference.reference if reference else "").strip().upper()
        ads.append(
            {
                "id": row.pk,
                "image": row.image_url,
                "heading": row.heading or "",
                "body": row.body or "",
                "url": row.url or "",
                "landing_url": advert_landing_url(row) if landing and landing.is_deliverable else "",
                "reference": reference_code,
                "view_url": (
                    reverse("partner:advert_view", args=[reference_code]) if reference_code else ""
                ),
                "click_url": (
                    reverse("partner:advert_click", args=[reference_code]) if reference_code else ""
                ),
            }
        )
    return {"ads": ads}


class StoryAdsView(View):
    """ONE live image advert for the story-page popup.

    story-ads.js calls this the moment a story opens, shows the advert in a
    small bottom-left popup, and calls it again 30 seconds after the popup
    leaves. The adverts come from a pool of three that is cached for two
    minutes (see _load_story_ads_pool), so this view is normally cache-only.
    `?last=<id>` is the advert the reader just saw: it is skipped when the
    pool has another one, so the same creative does not show twice in a row.

    JSON, not HTML: the script builds nodes with textContent so an advert's
    heading or body can never inject markup into the story page."""

    def get(self, request):
        pool = cache_or_run(
            STORY_ADS_CACHE_KEY,
            _load_story_ads_pool,
            timeout=STORY_ADS_CACHE_TTL,
        )
        ads = pool.get("ads", []) if isinstance(pool, dict) else []

        try:
            last_id = int(request.GET.get("last", ""))
        except ValueError:
            last_id = None

        choices = [ad for ad in ads if ad["id"] != last_id] or ads
        response = JsonResponse({"ad": random.choice(choices) if choices else None})
        response["Cache-Control"] = "no-store"
        return response


class CategoryRecommendationsView(View):
    """Return the three newest stories in the current story's category."""
    def get(self, request, blog_slug):
        blog = get_object_or_404(Blog, slug=blog_slug)
        stories = (
            Blog.objects.filter(category=blog.category)
            .exclude(pk=blog.pk)
            .order_by("-date_created", "-pk")[:3]
        )
        recommendations = []
        for story in stories:
            first_block = re.split(r"\n\s*\n", story.content.strip(), maxsplit=1)[0]
            excerpt = " ".join(_clean_content_block(first_block).split())
            recommendations.append(
                {
                    "slug": story.slug,
                    "url": tag_internal_url(reverse("blog:story_detail", args=[story.slug])),
                    "heading": story.heading,
                    "image": story.image_1 or "",
                    "category": story.get_category_display(),
                    "date_created": story.date_created.isoformat(),
                    "excerpt": excerpt[:180],
                }
            )
        return JsonResponse({"stories": recommendations})


def _is_ajax(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def _authenticated_user(request):
    user = getattr(request, "user", None)
    if user and getattr(user, "is_authenticated", False):
        return user

    user_id = request.session.get("_auth_user_id")
    if user_id:
        session_user = Auth.objects.filter(pk=user_id, is_active=True).first()
        if session_user:
            request.user = session_user
            return session_user
    return None


def _actor_label(user):
    """How a liker/commenter is named in an alert email: their staff full name
    when they have one, otherwise a masked email so a reader's address is
    never handed out in full."""
    profile = StaffProfile.objects.filter(auth=user).only("full_name").first()
    if profile and profile.full_name and profile.full_name.strip():
        return profile.full_name.strip()
    local, _, domain = (user.email or "").partition("@")
    return f"{local[:1]}***@{domain}" if domain else "A reader"


class BookmarkNotFoundView(View):
    """Bookmark endpoint for the decoy 404 story page. It must never succeed:
    there is no story to attach a Bookmark row to, so every attempt gets the
    same error and the page's optimistic UI reverts itself."""

    def post(self, request):
        return JsonResponse({"detail": "Cannot bookmark, report to developer."}, status=400)


class BlogLikeView(View):
    """Toggle a persistent user/story like and keep the displayed total current."""

    def post(self, request, blog_id):
        user = _authenticated_user(request)
        if not user:
            if _is_ajax(request):
                return JsonResponse({"detail": "Please sign in to like this story."}, status=401)
            return redirect("auth:login")

        new_like = False
        with transaction.atomic():
            blog = get_object_or_404(Blog.objects.select_for_update(), pk=blog_id)
            existing_like = BlogLike.objects.filter(blog=blog, user=user).first()
            legacy_likes = request.session.get("liked_blogs", [])
            had_legacy_like = blog.id in legacy_likes

            if existing_like:
                existing_like.delete()
                Blog.objects.filter(pk=blog.pk, likes__gt=0).update(likes=F("likes") - 1)
                liked, detail = False, "Like removed."
            elif had_legacy_like:
                # Preserve the toggle behavior for sessions created before likes
                # were persisted; those existing counts already include this like.
                Blog.objects.filter(pk=blog.pk, likes__gt=0).update(likes=F("likes") - 1)
                liked, detail = False, "Like removed."
            else:
                BlogLike.objects.create(blog=blog, user=user)
                Blog.objects.filter(pk=blog.pk).update(likes=F("likes") + 1)
                liked, detail, new_like = True, "Thank You", True

            if had_legacy_like:
                request.session["liked_blogs"] = [
                    liked_id for liked_id in legacy_likes if liked_id != blog.id
                ]
                request.session.modified = True

        likes = Blog.objects.values_list("likes", flat=True).get(pk=blog.pk)

        #   Tell the author, unless the like is their own or they switched
        #   like alerts off. The fresh count is stitched on so the email is
        #   never one behind.
        if new_like and blog.author_id != user.id and getattr(blog.author, "receive_like_alert", False):
            blog.likes = likes
            _try_send_story_like_email(blog.author, blog, _actor_label(user))

        return JsonResponse({"detail": detail, "likes": likes, "liked": liked}, status=200)


class StoryReportView(View):
    """Email a reader's story report to the configured support address."""

    max_content_length = 5000

    def post(self, request, blog_id):
        blog = get_object_or_404(Blog, pk=blog_id)
        content = (request.POST.get("content") or "").strip()
        if not content:
            return self._failure(request, blog, "Please enter a report before sending.", 400)
        if len(content) > self.max_content_length:
            return self._failure(request, blog, "Reports must be 5,000 characters or fewer.", 400)

        remaining_time, limited = is_rate_limited(
            request,
            timeout_window=3600,
            max_requests=5,
            scope="story-report",
        )
        if limited:
            return self._failure(
                request,
                blog,
                f"Too many reports were sent. Please try again in {remaining_time} seconds.",
                429,
            )

        recipient = SiteSettings.get_solo().support_email.strip()
        if not recipient:
            logger.error("Could not send story report for blog %s: support email is not configured.", blog.pk)
            return self._failure(
                request,
                blog,
                "We could not send this report because the support email is not configured.",
                503,
            )

        user = _authenticated_user(request)
        reporter = user.email if user else "Anonymous"
        story_url = request.build_absolute_uri(
            reverse("blog:story_detail", kwargs={"blog_slug": blog.slug})
        )
        safe_heading = " ".join(blog.heading.splitlines())
        subject = f"Story report: {safe_heading}"
        body = (
            f"<p><strong>Reporter:</strong> {escape(reporter)}</p>"
            f"<p><strong>Story:</strong> {escape(blog.heading)}</p>"
            f'<p><strong>Story URL:</strong> <a href="{escape(story_url)}">{escape(story_url)}</a></p>'
            f"<h3>Report</h3>{linebreaks(escape(content), autoescape=False)}"
        )
        email_html = _build_email_html(
            title="Story report received",
            main_content=body,
            end_note="This report was sent by a reader using the story report form.",
        )
        sent = _dispatch_email(
            recipient,
            subject,
            email_html,
            no_async=True,
        )
        if not sent:
            logger.error("Email backend did not send story report for blog %s.", blog.pk)
            return self._failure(
                request,
                blog,
                "We could not send your report right now. Please try again later.",
                502,
            )

        detail = "Your report has been sent. Thank you for helping us improve this story."
        if _is_ajax(request):
            return JsonResponse({"detail": detail}, status=200)
        messages.success(request, detail)
        return redirect("blog:story_detail", blog_slug=blog.slug)

    def _failure(self, request, blog, detail, status):
        if _is_ajax(request):
            return JsonResponse({"detail": detail}, status=status)
        messages.error(request, detail)
        return redirect("blog:story_detail", blog_slug=blog.slug)


class CommentCreateView(View):

    def post(self, request, blog_id):
        remaining_time, limited = is_rate_limited(
            request,
            timeout_window=5,
            max_requests=3,
            scope="comment",
        )
        if limited:
            return JsonResponse({'detail': f'too many request, wait {remaining_time} seconds and retry'}, status = 429)
        blog = get_object_or_404(Blog, pk=blog_id)
        user = _authenticated_user(request)
        if not user:
            if _is_ajax(request):
                return JsonResponse({"detail": "Please sign in to comment."}, status=401)
            return redirect("auth:login")

        content = (request.POST.get("comment", "") or "").strip()
        if not content:
            return JsonResponse({"detail": "Comment cannot be empty."}, status=400)

        if Comment.objects.filter(blog=blog, author=user).exists():
            return JsonResponse({"detail": "You can only post one comment per story."}, status=400)

        comment = Comment.objects.create(blog=blog, author=user, content=content)

        #   Tell the story's author, unless the comment is their own or they
        #   switched comment alerts off (StaffProfile.get_comment_notification).
        if blog.author_id and comment.author_id != blog.author_id:
            author_profile = (
                StaffProfile.objects.filter(auth=blog.author)
                .only("get_comment_notification")
                .first()
            )
            if author_profile is not None and author_profile.get_comment_notification:
                _try_send_new_comment_email(blog.author, blog, comment, _actor_label(user))

        if _is_ajax(request):
            return JsonResponse({
                "detail": "Comment posted.",
                "comment_id": comment.id,
                "comment_count": blog.comments.count(),
                "content": comment.content,
                "delete_url": reverse("blog:comment_delete", args=[comment.id]),
            }, status=201)
        return redirect("blog:story_detail", blog_slug=blog.slug)


class CommentDeleteView(View):
    def post(self, request, comment_id):
        comment = get_object_or_404(Comment, pk=comment_id)
        user = _authenticated_user(request)
        if not user:
            if _is_ajax(request):
                return JsonResponse({"detail": "Please sign in."}, status=401)
            return redirect("auth:login")

        if comment.author_id != user.id and not user.is_staff:
            return JsonResponse({"detail": "You can only delete your own comment."}, status=403)

        blog_id = comment.blog_id
        blog_slug = comment.blog.slug
        comment.delete()
        if _is_ajax(request):
            return JsonResponse({"detail": "Comment deleted.", "comment_count": Comment.objects.filter(blog_id=blog_id).count()}, status=200)
        return redirect("blog:story_detail", blog_slug=blog_slug)


class CommentLikeView(View):
    """Toggle a comment like. On a new like the comment's author is emailed
    (unless it is their own comment or they switched like alerts off)."""

    def post(self, request, comment_id):
        comment = get_object_or_404(Comment, pk=comment_id)
        user = _authenticated_user(request)
        if not user:
            if _is_ajax(request):
                return JsonResponse({"detail": "Please sign in to like this comment."}, status=401)
            return redirect("auth:login")

        liked_comments = request.session.get("liked_comments", [])
        if comment.id in liked_comments:
            #   UNLIKE. `likes__gt=0` keeps the PositiveIntegerField from going below 0.
            Comment.objects.filter(pk=comment.pk, likes__gt=0).update(likes=F("likes") - 1)
            liked_comments = [liked_id for liked_id in liked_comments if liked_id != comment.id]
            liked, detail = False, "Like removed."
        else:
            Comment.objects.filter(pk=comment.pk).update(likes=F("likes") + 1)
            liked_comments = list(dict.fromkeys([*liked_comments, comment.id]))
            liked, detail = True, "Comment liked."
        request.session["liked_comments"] = liked_comments
        request.session.modified = True

        #   READ THE REAL TOTAL BACK: other readers may have liked meanwhile.
        likes = Comment.objects.values_list("likes", flat=True).get(pk=comment.pk)

        #   Tell the comment's author, unless it is their own comment or they
        #   switched like alerts off (Auth.receive_like_alert).
        if liked and comment.author_id != user.id and getattr(comment.author, "receive_like_alert", False):
            comment.likes = likes
            _try_send_comment_like_email(comment.author, comment.blog, comment, _actor_label(user))

        return JsonResponse({"detail": detail, "likes": likes, "liked": liked}, status=200)