"""Public /archive/ gallery: anyone can browse, only a signed in user can
add a picture or file (see ArchiveUploadModalView / ArchiveUploadView
below), and only the uploader can edit or delete their own item again (see
ArchiveManageModalView / ArchiveItemEditView / ArchiveItemDeleteView)."""

import re
from difflib import SequenceMatcher
from urllib.parse import urlparse

import requests
from django.conf import settings
from django.core.paginator import Paginator
from django.db import IntegrityError
from django.db.models import Q
from django.http import (
    Http404,
    HttpResponse,
    HttpResponseRedirect,
    JsonResponse,
    StreamingHttpResponse,
)
from django.shortcuts import get_object_or_404, render
from django.urls import reverse
from django.utils.dateparse import parse_date
from django.views import View
from django.utils.decorators import method_decorator
from django.views.decorators.clickjacking import xframe_options_sameorigin

from HOME.views import _resolve_page_number
from SERVICE_INTERNAL.abstract import error_logger, is_rate_limited
from SERVICE_INTERNAL.images import (
    ALLOWED_CONTENT_TYPES,
    ARCHIVE_FILE_MAX_BYTES,
    ARCHIVE_VIDEO_MAX_BYTES,
    MAX_UPLOAD_BYTES,
    VIDEO_FILE_EXTENSIONS,
    ImageQuality,
    ImageUploadError,
    archive_image_delivery_url,
    destroy_archive_asset,
    upload_archive_file,
    upload_archive_image,
    upload_archive_video,
)
from SERVICE_INTERNAL.email_single import _try_send_archive_upload_alert_email
from SERVICE_INTERNAL.permissions import is_authenticated

from ARCHIVE.models import ArchiveImage, ArchiveKind, ArchiveVisibility

#   HOW MANY ITEMS LOAD AT ONCE, BOTH FIRST PAINT AND EVERY HTMX PAGE. 12 divides
#   evenly into the 1, 2 and 3 column grids (archive.css), so no page ends on a
#   half empty row. (It was 5, which always left an orphan card on desktop.)
PAGE_SIZE = 12
MANAGE_PAGE_SIZE = 12  #   items shown at once in the "Edit Added Images" list

MIN_DIMENSION = 50
MAX_DIMENSION = 4000

ALT_MAX_LENGTH = 150

#   THE DESCRIPTION HAS TO SAY SOMETHING. A one word description ("photo")
#   is useless in the gallery and useless in the search, so an item needs a
#   real sentence about it before it is accepted. The rule is enforced on
#   upload and on edit; rows uploaded before it existed keep whatever they
#   had.
ALT_MIN_LENGTH = 10

#   DESCRIPTION SEARCH ("descr" search key on the gallery page): a search word
#   counts as matching a word in an item's description when they are at least
#   this similar (0.70 == 70%), so typos and near spellings ("pictur",
#   "wedding" vs "weding") still find the item, not just exact words.
DESCR_MATCH_THRESHOLD = 0.70

#   TYPE FILTER ("kind" key on the gallery page): "" means everything, otherwise
#   only rows of that ArchiveKind. Anything else a visitor types is ignored.
#   "video" is a tab of its own, not a stored kind: a clip is a FILE row whose
#   name carries a video extension, so the tab is answered from the same rows as
#   the Video category (see _paginate).
VIDEO_KIND_FILTER = "video"
KIND_FILTERS = (ArchiveKind.IMAGE, ArchiveKind.FILE, VIDEO_KIND_FILTER)

#   {"low": "Low", "medium": "Medium", "high": "High"} -- the human word
#   before the " - ..." blurb in ImageQuality.CHOICES.
QUALITY_LABELS = {value: label.split(" - ")[0] for value, label in ImageQuality.CHOICES}

#   CATEGORY FILTER ("category" key on the gallery page): every visible
#   grouping an item can belong to. Pictures group by their stored quality
#   ("image-low" / "image-medium" / "image-high"), plain files by their type
#   family below. Anything else a visitor types is ignored ("" == everything).
ARCHIVE_CATEGORIES = (
    ("image-low", "Image: Low quality"),
    ("image-medium", "Image: Medium quality"),
    ("image-high", "Image: High quality"),
    ("pdf", "PDF"),
    ("document", "Document"),
    # ("spreadsheet", "Spreadsheet"),
    # ("presentation", "Presentation"),
    ("audio", "Audio"),
    ("video", "Video"),
    ("archive", "Archive file"),
    ("data", "Data file"),
    ("other", "Other file"),
)
VALID_CATEGORY_KEYS = {key for key, _label in ARCHIVE_CATEGORIES}

#   File-extension -> family key for the FILE half of the category filter.
#   Anything not listed lands in "other". The keys are the same "keywords"
#   ARCHIVE_CATEGORIES uses, and values are uppercase because
#   _file_extension() always uppercases.
_EXT_TO_FAMILY = {
    "PDF": "pdf",
    "DOC": "document", "DOCX": "document", "RTF": "document", "TXT": "document", "ODT": "document",
    # "XLS": "spreadsheet", "XLSX": "spreadsheet", "CSV": "spreadsheet", "ODS": "spreadsheet",
    # "PPT": "presentation", "PPTX": "presentation", "ODP": "presentation",
    "MP3": "audio", "WAV": "audio", "OGG": "audio", "M4A": "audio", "AAC": "audio", "FLAC": "audio",
    "MP4": "video", "MOV": "video", "AVI": "video", "MKV": "video", "WEBM": "video", "M4V": "video",
    "ZIP": "archive", "RAR": "archive", "7Z": "archive", "TAR": "archive", "GZ": "archive",
    "JSON": "data", "XML": "data",
}

#   File sizes are always shown human readable ("2.4 MB"), never as a raw
#   byte count -- see _human_file_size below.
_SIZE_UNITS = ("bytes", "KB", "MB", "GB")


def _masked_email(email):
    """"jo***@gmail.com" style masking: first 2 characters of the local
    part stay visible, the rest of the local part is blurred, the domain
    is left untouched so the picture can still be traced by a moderator
    without the full address being shown on the page."""
    email = (email or "").strip().lower()
    if "@" not in email:
        return email
    local, domain = email.split("@", 1)
    visible = local[:2]
    hidden_len = max(len(local) - 2, 3)
    return f"{visible}{'*' * hidden_len}@{domain}"


def _parse_dimension(raw_value):
    """None for an empty box (no resize requested), the int for a valid
    box, or "invalid" for anything out of range/not a number -- three
    outcomes the caller needs to tell apart, not just None/int."""
    raw_value = (raw_value or "").strip()
    if not raw_value:
        return None
    try:
        value = int(raw_value)
    except (TypeError, ValueError):
        return "invalid"
    if value < MIN_DIMENSION or value > MAX_DIMENSION:
        return "invalid"
    return value


def _human_file_size(num_bytes):
    """1536 -> "1.5 KB". Used on file cards instead of the quality tag,
    which only ever applied to pictures."""
    size = float(num_bytes or 0)
    for unit in _SIZE_UNITS:
        if size < 1024 or unit == _SIZE_UNITS[-1]:
            return f"{size:.0f} {unit}" if unit == "bytes" else f"{size:.1f} {unit}"
        size /= 1024
    return f"{size:.1f} {_SIZE_UNITS[-1]}"


def _file_extension(name):
    name = name or ""
    return name.rsplit(".", 1)[-1].upper() if "." in name else ""


#   WHAT THE BROWSER CAN SHOW ON ITS OWN, so "Preview" has something to
#   show. A document opens in the browser's own reader (a PDF, a text file),
#   audio and video open in a player. Everything else (Office documents,
#   archives) has no browser preview and only offers a download.
PREVIEW_DOCUMENT_EXTENSIONS = {"pdf", "txt", "csv", "json", "rtf", "xml", "md", "log"}
PREVIEW_AUDIO_EXTENSIONS = {"mp3", "wav", "ogg", "m4a", "aac", "flac"}
PREVIEW_VIDEO_EXTENSIONS = {"mp4", "mov", "webm", "mkv", "avi", "m4v"}


def _preview_kind(image):
    """How a file can be previewed: "document", "audio", "video", or "" when
    the browser has no way of showing it. Only plain files can be previewed;
    a picture already has the image viewer and a clip already has its own
    player on the card."""
    if image.kind != ArchiveKind.FILE:
        return ""
    extension = _file_extension(image.original_filename).lower()
    if extension in PREVIEW_DOCUMENT_EXTENSIONS:
        return "document"
    if extension in PREVIEW_AUDIO_EXTENSIONS:
        return "audio"
    if extension in PREVIEW_VIDEO_EXTENSIONS:
        return "video"
    return ""


def _serialize_images(images):
    rows = []
    for image in images:
        author = getattr(image, "author", None)
        is_hibernated = bool(author and getattr(author, "deleted_at", None))
        uploader_email = "Unknown" if is_hibernated else _masked_email(author.email if author else "")
        rows.append(
            {
                "id": image.id,
                "kind": image.kind,
                "url": image.url,
                "width": image.width,
                "height": image.height,
                "alt": image.alt,
                "quality": image.quality,
                "quality_label": QUALITY_LABELS.get(image.quality, image.quality.title()),
                "original_filename": image.original_filename,
                "file_extension": _file_extension(image.original_filename),
                #   A plain file whose extension is a video one (mp4/mov) is
                #   drawn as an inline autoplaying player, not the generic file
                #   sheet (see ARCHIVE/templates/ARCHIVE/partials/gallery_grid.html).
                "is_video": image.kind == ArchiveKind.FILE
                and _file_extension(image.original_filename).lower() in VIDEO_FILE_EXTENSIONS,
                #   HOW (AND WHETHER) THE BROWSER CAN SHOW THIS FILE, so the card
                #   can offer a preview that actually opens something.
                "preview_kind": _preview_kind(image),
                "file_size_label": _human_file_size(image.file_size),
                "uploader_email": uploader_email,
                "date_created": image.date_created,
                "visibility": image.visibility,
                "is_private": image.visibility == ArchiveVisibility.PRIVATE,
            }
        )
    return rows


def _descr_words(text):
    return re.findall(r"\w+", (text or "").lower())


def _word_similarity(query_word, desc_word):
    """0.0 - 1.0 similarity of one search word against one description word.
    An exact match or a typed-so-far prefix ("pict" -> "picture") is a full
    match, anything else falls back to difflib's ratio."""
    if query_word == desc_word:
        return 1.0
    if len(query_word) >= 3 and desc_word.startswith(query_word):
        return 1.0
    matcher = SequenceMatcher(None, query_word, desc_word)
    #   cheap upper bounds first, the exact ratio is the slow part
    if matcher.real_quick_ratio() < DESCR_MATCH_THRESHOLD or matcher.quick_ratio() < DESCR_MATCH_THRESHOLD:
        return 0.0
    return matcher.ratio()


def _descr_score(query_words, description):
    """None when the description does not match; otherwise the average of the
    best per-word similarity (1.0 == every search word found exactly). Every
    search word has to find a description word that is at least
    DESCR_MATCH_THRESHOLD similar, so "red car" needs both, not just one."""
    desc_words = _descr_words(description)
    if not desc_words:
        return None
    total = 0.0
    for query_word in query_words:
        best = max(_word_similarity(query_word, desc_word) for desc_word in desc_words)
        if best < DESCR_MATCH_THRESHOLD:
            return None
        total += best
    return total / len(query_words)


def _visible_to(viewer):
    """The "who may see this" filter every public listing applies: public
    items for everyone, plus a signed-in viewer's OWN private items. An
    anonymous viewer, or anyone else, never gets a private item back.

    Uploads of hibernated accounts remain visible; uploader identity is
    anonymized at render time.
    """
    if is_authenticated(viewer):
        return Q(visibility=ArchiveVisibility.PUBLIC) | Q(author_id=viewer.pk)
    return Q(visibility=ArchiveVisibility.PUBLIC)


def _descr_ranked_ids(descr, kind="", category="", uploader="", viewer=None):
    """Ids of every item whose description matches `descr` (fuzzy, see above),
    best match first, newest first among equal matches. Only the fields the
    comparison needs are read from the database. `kind` ("" or an
    ArchiveKind), `category` ("" or a category key) and `uploader` ("", or
    an uploader pk) narrow the candidates before the comparison, the same
    way the plain grid filters narrow it."""
    query_words = _descr_words(descr)
    if not query_words:
        return []
    candidates = ArchiveImage.objects.filter(_visible_to(viewer)).order_by("-date_created")
    if kind:
        candidates = candidates.filter(kind=kind)
    if uploader:
        candidates = candidates.filter(author_id=int(uploader))
    scored = []
    for item_id, alt, item_kind, quality, original_filename in candidates.values_list(
        "id", "alt", "kind", "quality", "original_filename"
    ):
        if category and _row_category(item_kind, quality, original_filename) != category:
            continue
        score = _descr_score(query_words, alt)
        if score is not None:
            scored.append((score, item_id))
    scored.sort(key=lambda pair: -pair[0])   #   stable, so newest stays first on ties
    return [item_id for _score, item_id in scored]


def _clean_descr(raw_value):
    return (raw_value or "").strip()[:ALT_MAX_LENGTH]


def _clean_date(raw_value):
    """The normalized ISO date string plus the date object for the "manage
    my uploads" date filter, or ("", None) for empty/unparseable input, so a
    hand-typed ?date= is simply ignored instead of erroring."""
    value = (raw_value or "").strip()
    if not value:
        return "", None
    parsed = parse_date(value)
    if parsed is None:
        return "", None
    return parsed.isoformat(), parsed


def _clean_kind(raw_value):
    value = (raw_value or "").strip().lower()
    return value if value in KIND_FILTERS else ""


def _row_category(item_kind, quality, original_filename):
    """The category key a single row belongs to, without building a model.
    Pictures group by their stored quality ("image-low" / "image-medium" /
    "image-high"); a picture whose quality value broke somehow has no
    category (""), so it never shows up under a category filter. Plain
    files always have one of the FILE half families, with unknown
    extensions falling into "other"."""
    if item_kind == ArchiveKind.IMAGE:
        quality_value = (quality or "").lower()
        return f"image-{quality_value}" if quality_value in QUALITY_LABELS else ""
    return _file_category(original_filename)


def _file_category(name):
    """The file-type family key for a plain file by its original filename
    ("pdf", "document", "spreadsheet", "presentation", "audio", "video",
    "archive", "data"), or "other" when the extension is not recognized."""
    return _EXT_TO_FAMILY.get(_file_extension(name), "other")


def _category_scan_ids(category, kind="", uploader="", viewer=None):
    """Ids of every item that belongs to `category` (quality for pictures,
    file-type family for files), newest first. Reading only the handful of
    fields the comparison needs keeps the scan light, the same pattern
    _descr_ranked_ids uses for the fuzzy search."""
    candidates = ArchiveImage.objects.filter(_visible_to(viewer)).order_by("-date_created")
    if kind:
        candidates = candidates.filter(kind=kind)
    if uploader:
        candidates = candidates.filter(author_id=int(uploader))
    return [
        item_id
        for item_id, item_kind, quality, original_filename in candidates.values_list(
            "id", "kind", "quality", "original_filename"
        )
        if _row_category(item_kind, quality, original_filename) == category
    ]


def _clean_category(raw_value):
    value = (raw_value or "").strip().lower()
    return value if value in VALID_CATEGORY_KEYS else ""


def _clean_uploader(raw_value, viewer=None):
    """The pk of an uploader who actually has items in the gallery, or ""
    for anything else. A stale or hand-typed pk is therefore harmless: it
    simply shows the same empty result a filter that matches nothing
    shows, instead of erroring."""
    value = (raw_value or "").strip()
    if not value.isdigit():
        return ""
    pk = int(value)
    return value if ArchiveImage.objects.filter(_visible_to(viewer), author_id=pk).exists() else ""


def _uploader_options(viewer=None):
    """Uploaders with at least one item. Hibernated uploaders are grouped as
    Unknown so public surfaces never reveal their real identity."""
    rows = (
        ArchiveImage.objects.filter(_visible_to(viewer))
        .select_related("author")
        .order_by("author__email")
        .values_list("author_id", "author__email", "author__deleted_at")
        .distinct()
    )
    options = []
    unknown_seen = False
    for pk, email, deleted_at in rows:
        if deleted_at:
            if not unknown_seen:
                options.append({"pk": str(pk), "masked": "Unknown"})
                unknown_seen = True
            continue
        if email:
            options.append({"pk": str(pk), "masked": _masked_email(email)})
    return options


def _category_label(category):
    for key, label in ARCHIVE_CATEGORIES:
        if key == category:
            return label
    return ""


def _uploader_label(uploader):
    if not uploader:
        return ""
    row = (
        ArchiveImage.objects.filter(author_id=int(uploader))
        .values_list("author__email", "author__deleted_at")
        .first()
    )
    if not row:
        return ""
    email, deleted_at = row
    if deleted_at:
        return "Unknown"
    return _masked_email(email) if email else ""


def _archive_upload_alerts_enabled():
    """True when a superuser has switched archive upload alerts on.

    Read straight from SiteSettings rather than a cached copy so a toggle flip
    takes effect on the very next upload. Fails closed (and silent) if the
    settings row cannot be read, e.g. before the ADMIN migration that adds the
    column has run.
    """
    try:
        from ADMIN.models import SiteSettings

        return bool(SiteSettings.get_solo().archive_upload_alerts)
    except Exception:
        return False


def _proxy_cloudinary_url(secure_url):
    """Convert a URL returned by this project's Cloudinary upload into the
    project's own proxy route before storing it."""
    parsed = urlparse(secure_url)
    cloudinary_host = f"res.cloudinary.com"
    if parsed.hostname != cloudinary_host:
        raise ImageUploadError("Cloudinary returned an unexpected asset URL.")

    path_parts = parsed.path.lstrip("/").split("/", 1)
    if len(path_parts) != 2 or path_parts[0] != settings.CLOUDINARY_CLOUD_NAME:
        raise ImageUploadError("Cloudinary returned an unexpected asset URL.")
    proxy_path = reverse("archive:cdn_proxy", kwargs={"cloud_path": path_parts[1]})
    return f"{proxy_path}?{parsed.query}" if parsed.query else proxy_path


def _public_id_from_url(url, resource_type):
    """Recover a legacy row's Cloudinary public ID when its public_id field
    predates ID storage. Never guesses from a URL without a version marker."""
    parsed = urlparse(url)
    path = parsed.path
    if "/cdn/" in path:
        path = path.split("/cdn/", 1)[1]
    else:
        cloud_prefix = f"/{settings.CLOUDINARY_CLOUD_NAME}/"
        if cloud_prefix in path:
            path = path.split(cloud_prefix, 1)[1]

    match = re.search(r"(?:^|/)v\d+/(.+)$", path)
    if not match:
        return ""
    public_id = match.group(1)
    if resource_type != "raw":
        public_id = re.sub(r"\.[^./]+$", "", public_id)
    return public_id


def _paginate(page_number, descr="", kind="", category="", uploader="", viewer=None):
    #   THE VIDEOS TAB: `kind` stays "video" in the answer (so the tab lights up
    #   and the address bar keeps it), but the rows come from the FILE kind
    #   narrowed to the Video category. A different category picked on top of the
    #   Videos tab is kept as chosen, so it simply matches nothing.
    shown_kind = kind
    if kind == VIDEO_KIND_FILTER:
        kind = ArchiveKind.FILE
        category = category or "video"
    if descr:
        ranked_ids = _descr_ranked_ids(descr, kind, category, uploader, viewer)
        paginator = Paginator(ranked_ids, PAGE_SIZE)
    elif category:
        paginator = Paginator(_category_scan_ids(category, kind, uploader, viewer), PAGE_SIZE)
    else:
        queryset = (
            ArchiveImage.objects.filter(_visible_to(viewer)).select_related("author").order_by("-date_created")
        )
        if kind:
            queryset = queryset.filter(kind=kind)
        if uploader:
            queryset = queryset.filter(author_id=int(uploader))
        paginator = Paginator(queryset, PAGE_SIZE)
    if page_number > paginator.num_pages and paginator.num_pages:
        raise Http404("Page not found.")
    page = paginator.get_page(page_number)
    if descr or category:
        by_id = ArchiveImage.objects.select_related("author").in_bulk(list(page.object_list))
        page_items = [by_id[item_id] for item_id in page.object_list if item_id in by_id]
    else:
        page_items = page.object_list
    return {
        "images": _serialize_images(page_items),
        "descr": descr,
        "kind": shown_kind,
        "category": "" if shown_kind == VIDEO_KIND_FILTER and category == "video" else category,
        "uploader": uploader,
        "category_label": "" if shown_kind == VIDEO_KIND_FILTER and category == "video" else _category_label(category),
        "uploader_label": _uploader_label(uploader),
        #   REAL count of everything the current search + type filter matches,
        #   shown in the summary line above the grid (gallery_grid.html).
        "total": paginator.count,
        "page": page.number,
        "num_pages": paginator.num_pages,
        "has_next": page.has_next(),
        "has_previous": page.has_previous(),
        "next_page": page.next_page_number() if page.has_next() else None,
        "previous_page": page.previous_page_number() if page.has_previous() else None,
        "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
        #   read by the skeleton-loading JS (archive.js) on the very first paint
        #   so it always renders exactly PAGE_SIZE placeholder cards while an
        #   htmx page swap is in flight, even if PAGE_SIZE changes later.
        "page_size": PAGE_SIZE,
    }


MANAGE_SHOW_FILTERS = ("image", "file", "private")


def _clean_show(raw_value):
    """The manage workspace's filter chip: "" (everything), "image", "file"
    or "private" (only the "Only me" items). Anything else means everything."""
    value = (raw_value or "").strip().lower()
    return value if value in MANAGE_SHOW_FILTERS else ""


def _clean_visibility(raw_value, default=ArchiveVisibility.PUBLIC):
    value = (raw_value or "").strip().lower()
    return value if value in (ArchiveVisibility.PUBLIC, ArchiveVisibility.PRIVATE) else default


def _posts_using(item):
    """Up to five blog posts whose text or headline picture points at this
    archive item, so the owner can be warned before hiding something a story
    still shows. Matches on the item's own path (no query string), which is
    how the imgl/imgr/imgc tokens and the headline image store it."""
    path = (item.url or "").split("?", 1)[0]
    if not path:
        return []
    from BLOG.models import Blog

    return list(
        Blog.all_objects.filter(Q(content__contains=path) | Q(image_1__contains=path)).values_list("heading", flat=True)[:5]
    )


def _paginate_own(user, page_number, descr="", on_date=None, show=""):
    """Same shape as _paginate above, but scoped to *this* user's own
    uploads only, and with its own (smaller) page size -- backs the "Edit
    Added Images" htmx list (see ArchiveManageModalView). `descr` filters by
    the item's description and `on_date` (a date) by the day it was added,
    both narrowing the same newest-first queryset."""
    qs = ArchiveImage.objects.filter(author=user).order_by("-date_created")
    if show == "private":
        qs = qs.filter(visibility=ArchiveVisibility.PRIVATE)
    elif show in ("image", "file"):
        qs = qs.filter(kind=show)
    if descr:
        qs = qs.filter(alt__icontains=descr)
    if on_date:
        qs = qs.filter(date_created__date=on_date)
    paginator = Paginator(qs, MANAGE_PAGE_SIZE)
    if page_number > paginator.num_pages and paginator.num_pages:
        raise Http404("Page not found.")
    page = paginator.get_page(page_number)
    return {
        "items": _serialize_images(page.object_list),
        "quality_choices": ImageQuality.CHOICES,
        "descr": descr,
        "show": show,
        "total": paginator.count,
        "date": on_date.isoformat() if on_date else "",
        "page": page.number,
        "num_pages": paginator.num_pages,
        "has_next": page.has_next(),
        "has_previous": page.has_previous(),
        "next_page": page.next_page_number() if page.has_next() else None,
        "previous_page": page.previous_page_number() if page.has_previous() else None,
    }


@method_decorator(xframe_options_sameorigin, name="dispatch")
class ArchiveGalleryView(View):
    """GET: the full /archive/ page. `descr`, `kind`, `category`, `uploader`
    and `page` in the query string are honoured, so a search, the type tabs,
    the category and added-by filters and the page a visitor is on all
    survive a refresh or a shared link (archive.js keeps the address bar in
    step with the grid). A page number past the end falls back to page 1
    instead of a 404, because a stale link should still open.
    POST: the paginated grid only, for the htmx swap, based on whatever
    page, search and filters the (still anonymous-allowed) viewer is on."""

    def get(self, request):
        descr = _clean_descr(request.GET.get("descr"))
        kind = _clean_kind(request.GET.get("kind"))
        category = _clean_category(request.GET.get("category"))
        uploader = _clean_uploader(request.GET.get("uploader"), request.user)
        viewer = request.user
        try:
            page_number = _resolve_page_number(request.GET.get("page"), default=1)
            context = _paginate(
                page_number=page_number, descr=descr, kind=kind, category=category, uploader=uploader, viewer=viewer
            )
        except Http404:
            context = _paginate(page_number=1, descr=descr, kind=kind, category=category, uploader=uploader, viewer=viewer)
        authenticated = is_authenticated(request.user)
        context["is_authenticated"] = authenticated
        context["email_verified"] = bool(authenticated and request.user.verified)
        context["can_upload"] = bool(authenticated and request.user.verified)
        context["categories"] = ARCHIVE_CATEGORIES
        context["uploaders"] = _uploader_options(viewer)
        return render(request, "ARCHIVE/gallery.html", context)

    def post(self, request):
        page_number = _resolve_page_number(request.POST.get("page"), default=1)
        context = _paginate(
            page_number=page_number,
            descr=_clean_descr(request.POST.get("descr")),
            kind=_clean_kind(request.POST.get("kind")),
            category=_clean_category(request.POST.get("category")),
            uploader=_clean_uploader(request.POST.get("uploader"), request.user),
            viewer=request.user,
        )
        authenticated = is_authenticated(request.user)
        context["can_upload"] = bool(authenticated and request.user.verified)
        return render(request, "ARCHIVE/partials/gallery_grid.html", context)


class ArchiveUploadModalView(View):
    """Serves the Add image/file htmx popup. Signed in users only -- the
    button that fires this request is hidden from anonymous visitors
    already, this is the server side half of that same rule."""

    def get(self, request):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "You are not logged in.Sign in to add an image or file."}, status=401)
        if not request.user.verified:
            return JsonResponse({"detail": "Email verification required.", "verified": False}, status=403)
        return render(
            request,
            "ARCHIVE/partials/upload_modal.html",
            {
                "quality_choices": ImageQuality.CHOICES,
                "default_quality": ImageQuality.MEDIUM,
                #   the real limits enforced in SERVICE_INTERNAL.images, so the
                #   hint under the file picker can never drift from them
                "image_max_mb": MAX_UPLOAD_BYTES // (1024 * 1024),
                "video_max_mb": ARCHIVE_VIDEO_MAX_BYTES // (1024 * 1024),
                "file_max_mb": ARCHIVE_FILE_MAX_BYTES // (1024 * 1024),
            },
        )


class ArchiveUploadView(View):
    """Validates the Add image/file form and creates the ArchiveImage row.
    Which branch runs is decided purely by the *uploaded file's* content
    type, not by anything the visitor picked in a dropdown: a JPEG/PNG
    always goes through the existing Cloudinary image transform pipeline
    (SERVICE_INTERNAL.images.upload_archive_image, width/height/quality
    required), an mp4/mov video goes through the video pipeline when the
    uploader gave a width/height to resize it (upload_archive_video) and
    otherwise stays a plain raw file, and anything else goes through the
    plain file pipeline (SERVICE_INTERNAL.images.upload_archive_file, no
    transform, no width/height/quality). Nothing is written to the database
    until Cloudinary has confirmed the upload."""

    def post(self, request):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to add an image or file.", "valid": False}, status=401)
        if not request.user.verified:
            return JsonResponse(
                {"detail": "Email verification required.", "valid": False, "verified": False},
                status=403,
            )

        upload_file = request.FILES.get("upload_file")
        alt = (request.POST.get("alt") or "").strip()

        if not upload_file:
            return JsonResponse({"detail": "Please choose a picture or file to upload.", "valid": False}, status=400)
        if not alt:
            return JsonResponse({"detail": "Please add a short description.", "valid": False}, status=400)
        if len(alt) < ALT_MIN_LENGTH:
            return JsonResponse(
                {"detail": f"The description needs at least {ALT_MIN_LENGTH} characters.", "valid": False},
                status=400,
            )
        if len(alt) > ALT_MAX_LENGTH:
            return JsonResponse({"detail": f"The description is limited to {ALT_MAX_LENGTH} characters.", "valid": False}, status=400)

        content_type = (getattr(upload_file, "content_type", "") or "").lower()
        is_image = content_type in ALLOWED_CONTENT_TYPES
        is_video = _file_extension(upload_file.name).lower() in VIDEO_FILE_EXTENSIONS

        #   RATE LIMIT BEFORE CLOUDINARY: a blocked request must never touch the upload.
        remaining_time, is_limited = is_rate_limited(request, 30, 5)
        if is_limited:
            unit = "second" if remaining_time == 1 else "seconds"
            return JsonResponse({"detail": f"Too many uploads. Try again in {remaining_time} {unit}.", "valid": False}, status=429)

        if is_image:
            quality = (request.POST.get("quality") or ImageQuality.MEDIUM).strip().lower()
            if quality not in QUALITY_LABELS:
                return JsonResponse({"detail": "Select a valid image quality.", "valid": False}, status=400)

            #   WIDTH/HEIGHT ARE REQUIRED, not optional: every archive picture
            #   needs a real, known size so it can be embedded elsewhere later
            #   (see BLOG.views._render_inline_image) without layout shift.
            width = _parse_dimension(request.POST.get("width"))
            if width is None:
                return JsonResponse({"detail": "Please set a width for the picture.", "valid": False}, status=400)
            if width == "invalid":
                return JsonResponse({"detail": f"Width must be a whole number between {MIN_DIMENSION} and {MAX_DIMENSION}.", "valid": False}, status=400)

            height = _parse_dimension(request.POST.get("height"))
            if height is None:
                return JsonResponse({"detail": "Please set a height for the picture.", "valid": False}, status=400)
            if height == "invalid":
                return JsonResponse({"detail": f"Height must be a whole number between {MIN_DIMENSION} and {MAX_DIMENSION}.", "valid": False}, status=400)

            try:
                uploaded = upload_archive_image(upload_file, quality=quality, width=width, height=height)
            except ImageUploadError as exc:
                return JsonResponse({"detail": str(exc), "valid": False}, status=400)

            row_kwargs = {
                "kind": ArchiveKind.IMAGE,
                "quality": quality,
                "width": uploaded["width"],
                "height": uploaded["height"],
            }
        else:
            #   For a VIDEO, width/height are an OPTIONAL resize: an empty box
            #   means "leave the clip as it is" and it goes up untouched on the
            #   plain raw pipeline, exactly as every file did before. When the
            #   uploader does fill one in, the clip is resized through
            #   Cloudinary's video transform (see upload_archive_video).
            width = _parse_dimension(request.POST.get("width"))
            height = _parse_dimension(request.POST.get("height"))
            if is_video and (width == "invalid" or height == "invalid"):
                return JsonResponse(
                    {"detail": f"Width and height must be whole numbers between {MIN_DIMENSION} and {MAX_DIMENSION}.", "valid": False},
                    status=400,
                )

            try:
                if is_video and (width or height):
                    uploaded = upload_archive_video(upload_file, width=width, height=height)
                else:
                    uploaded = upload_archive_file(upload_file)
            except ImageUploadError as exc:
                return JsonResponse({"detail": str(exc), "valid": False}, status=400)

            row_kwargs = {
                "kind": ArchiveKind.FILE,
                "original_filename": uploaded["original_filename"],
                "file_size": uploaded["bytes"],
            }
            if is_video:
                row_kwargs["width"] = uploaded.get("width") or 0
                row_kwargs["height"] = uploaded.get("height") or 0

        image_url = uploaded["secure_url"]
        try:
            image_url = _proxy_cloudinary_url(image_url)
        except ImageUploadError as exc:
            return JsonResponse({"detail": str(exc), "valid": False}, status=502)

        #   NO EXACT ITEM TWICE: same url + same alt text is a duplicate.
        #   Checked here for a friendly message, and enforced again by the
        #   model's UniqueConstraint below in case of a race.
        if ArchiveImage.objects.filter(url__iexact=image_url, alt__iexact=alt).exists():
            return JsonResponse({"detail": "This exact item already exists in the archive.", "valid": False}, status=400)

        try:
            archive_item = ArchiveImage.objects.create(
                url=image_url,
                alt=alt,
                author=request.user,
                public_id=uploaded.get("public_id", ""),
                resource_type=uploaded.get("resource_type", "image"),
                visibility=_clean_visibility(request.POST.get("visibility")),
                **row_kwargs,
            )
        except IntegrityError:
            return JsonResponse({"detail": "This exact item already exists in the archive.", "valid": False}, status=400)

        #   ALERT THE OWNER (off by default). Sent after the row is committed
        #   so the mail can never describe an upload that then failed to save.
        #   Any signed in member can upload, so this is the audit trail that
        #   names who uploaded and what kind of file it was.
        if _archive_upload_alerts_enabled():
            _try_send_archive_upload_alert_email(request.user, archive_item)

        return JsonResponse(
            {
                "detail": (
                    "Image added to the archive."
                    if is_image
                    else ("Video added to the archive." if is_video else "File added to the archive.")
                ),
                "valid": True,
                "id": archive_item.pk,
                "kind": archive_item.kind,
                "image_url": image_url,
                "width": archive_item.width,
                "height": archive_item.height,
            },
            status=201,
        )


class ArchiveManageModalView(View):
    """Serves the "Edit Added Images" htmx popup: every item *this* signed
    in user has uploaded, each with an inline "edit description" form and
    a delete button (see ArchiveItemEditView / ArchiveItemDeleteView).
    Reuses the same [data-archive-overlay] slot the Add Image/File modal
    uses -- there is no separate manage page."""

    def get(self, request):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to manage your uploads."}, status=401)
        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        descr = _clean_descr(request.GET.get("descr"))
        _date_value, on_date = _clean_date(request.GET.get("date"))
        show = _clean_show(request.GET.get("show"))
        context = _paginate_own(request.user, page_number, descr=descr, on_date=on_date, show=show)
        return render(request, "ARCHIVE/partials/manage_modal.html", context)


class ArchiveManageListView(View):
    """POST: same list ArchiveManageModalView renders, for the "load more"
    button inside the manage popup and for the search/date filter form --
    mirrors ArchiveGalleryView.post."""

    def post(self, request):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to manage your uploads."}, status=401)
        page_number = _resolve_page_number(request.POST.get("page"), default=1)
        descr = _clean_descr(request.POST.get("descr"))
        _date_value, on_date = _clean_date(request.POST.get("date"))
        show = _clean_show(request.POST.get("show"))
        context = _paginate_own(request.user, page_number, descr=descr, on_date=on_date, show=show)
        return render(request, "ARCHIVE/partials/manage_rows_page.html", context)


def _editor_context(request, item, with_list=True):
    """Everything manage_editor.html needs for one item, plus the filters the
    list was showing so Save/Delete re-render that same list."""
    context = {
        "editor_item": _serialize_images([item])[0],
        "quality_choices": ImageQuality.CHOICES,
        "descr": _clean_descr(request.POST.get("descr") or request.GET.get("descr")),
        "date": _clean_date(request.POST.get("date") or request.GET.get("date"))[0] or "",
        "show": _clean_show(request.POST.get("show") or request.GET.get("show")),
        "alt_min": ALT_MIN_LENGTH,
        "alt_max": ALT_MAX_LENGTH,
    }
    return context


class ArchiveItemEditView(View):
    """Updates one of *this* user's own archive items: the description
    always, and -- when an `upload_file` is attached to the same request
    -- the underlying picture/file too.

    A replacement upload reuses the item's OWN `public_id` (see
    SERVICE_INTERNAL.images.upload_archive_image / upload_archive_file
    `public_id=`), so it overwrites that exact Cloudinary asset in place:
    same id, same slot, old bytes gone. That is the whole point -- it is
    what stops an edit from leaving the previous upload behind as an
    orphan while a second, disconnected asset gets created for the new
    one. A row created before `public_id` existed (blank) falls back to
    a fresh upload the one time, and the returned id is then saved onto
    the row so every edit after that one overwrites in place.

    The replacement must match the item's existing `kind` -- an image
    slot stays an image, a file slot stays a file; swapping kind is not
    supported here. Always re-renders the manage list (page 1 of it),
    whether the edit succeeded or not, so the popup never needs a second
    request shape for the error case -- errors just show up as a banner
    above the same list. On success, `HX-Trigger` tells archive.js to
    also refresh the public gallery grid behind the popup."""

    def get(self, request, pk):
        """The editor pane for one of this user's own items."""
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to manage your uploads."}, status=401)
        item = get_object_or_404(ArchiveImage, pk=pk, author=request.user)
        context = _editor_context(request, item)
        return render(request, "ARCHIVE/partials/manage_editor.html", context)

    def post(self, request, pk):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to manage your uploads."}, status=401)

        item = get_object_or_404(ArchiveImage, pk=pk, author=request.user)
        alt = (request.POST.get("alt") or "").strip()
        requested_visibility = _clean_visibility(request.POST.get("visibility"), default=item.visibility)
        show = _clean_show(request.POST.get("show"))
        replacement_file = request.FILES.get("upload_file")
        requested_quality = (request.POST.get("quality") or item.quality).strip().lower()
        descr = _clean_descr(request.POST.get("descr"))
        _date_value, on_date = _clean_date(request.POST.get("date"))

        error = None
        if not alt:
            error = "Description can't be empty."
        elif len(alt) < ALT_MIN_LENGTH:
            error = f"The description needs at least {ALT_MIN_LENGTH} characters."
        elif len(alt) > ALT_MAX_LENGTH:
            error = f"The description is limited to {ALT_MAX_LENGTH} characters."

        #   HIDING SOMETHING A STORY STILL SHOWS: nothing is saved or uploaded
        #   yet. The editor comes back with the list of stories and a "make it
        #   private anyway" button, which re-sends the form with
        #   confirm_private=1 (readers of those stories would see a broken
        #   picture, so the owner decides knowingly).
        if (
            not error
            and requested_visibility == ArchiveVisibility.PRIVATE
            and item.visibility != ArchiveVisibility.PRIVATE
            and request.POST.get("confirm_private") != "1"
        ):
            used_in = _posts_using(item)
            if used_in:
                context = _editor_context(request, item)
                context["private_warning"] = used_in
                context["form_alt"] = alt
                context["form_visibility"] = requested_visibility
                response = render(request, "ARCHIVE/partials/manage_editor.html", context)
                response["HX-Retarget"] = "#archive-editor"
                response["HX-Reswap"] = "innerHTML"
                return response

        #   ONLY SET WHEN A REPLACEMENT UPLOAD ACTUALLY SUCCEEDED, so the
        #   dedupe check and the save below both know whether `item.url`
        #   is about to change.
        new_url = None
        quality_changed = item.kind == ArchiveKind.IMAGE and requested_quality != item.quality

        if not error and replacement_file:
            if item.kind == ArchiveKind.IMAGE:
                quality = requested_quality
                if quality not in QUALITY_LABELS:
                    error = "Select a valid image quality."

                width = item.width
                if request.POST.get("width"):
                    width = _parse_dimension(request.POST.get("width"))
                    if width in (None, "invalid"):
                        error = error or f"Width must be a whole number between {MIN_DIMENSION} and {MAX_DIMENSION}."

                height = item.height
                if not error and request.POST.get("height"):
                    height = _parse_dimension(request.POST.get("height"))
                    if height in (None, "invalid"):
                        error = f"Height must be a whole number between {MIN_DIMENSION} and {MAX_DIMENSION}."

                if not error:
                    try:
                        uploaded = upload_archive_image(
                            replacement_file, quality=quality, width=width, height=height, public_id=item.public_id or None
                        )
                    except ImageUploadError as exc:
                        error = str(exc)
                    else:
                        try:
                            new_url = _proxy_cloudinary_url(uploaded["secure_url"])
                        except ImageUploadError as exc:
                            error = str(exc)
                        if not error:
                            item.quality = quality
                            item.width = uploaded["width"]
                            item.height = uploaded["height"]
                            item.public_id = item.public_id or uploaded.get("public_id", "")
            else:
                try:
                    uploaded = upload_archive_file(replacement_file, public_id=item.public_id or None)
                except ImageUploadError as exc:
                    error = str(exc)
                else:
                    try:
                        new_url = _proxy_cloudinary_url(uploaded["secure_url"])
                    except ImageUploadError as exc:
                        error = str(exc)
                    if not error:
                        item.original_filename = uploaded["original_filename"]
                        item.file_size = uploaded["bytes"]
                        item.public_id = item.public_id or uploaded.get("public_id", "")

        elif not error and quality_changed:
            if requested_quality not in QUALITY_LABELS:
                error = "Select a valid image quality."
            elif not (item.public_id or _public_id_from_url(item.url, item.resource_type)):
                error = "This image cannot change quality because its Cloudinary asset ID is missing."
            else:
                try:
                    delivery_url = archive_image_delivery_url(
                        item.public_id or _public_id_from_url(item.url, item.resource_type),
                        requested_quality,
                        width=item.width,
                        height=item.height,
                    )
                    new_url = _proxy_cloudinary_url(delivery_url)
                    item.quality = requested_quality
                except ImageUploadError as exc:
                    error = str(exc)

        if not error:
            dedupe_url = new_url or item.url
            if ArchiveImage.objects.filter(url__iexact=dedupe_url, alt__iexact=alt).exclude(pk=item.pk).exists():
                error = "Another item already uses this exact description."

        visibility_changed = requested_visibility != item.visibility
        if not error:
            item.alt = alt
            item.visibility = requested_visibility
            if new_url:
                item.url = new_url
            update_fields = ["alt"]
            if visibility_changed:
                update_fields.append("visibility")
            if new_url:
                update_fields += ["url", "quality", "width", "height", "public_id", "original_filename", "file_size"]
            elif quality_changed:
                update_fields.append("quality")
            try:
                item.save(update_fields=list(dict.fromkeys(update_fields)))
            except IntegrityError:
                error = "Another item already uses this exact description."

        context = _paginate_own(request.user, page_number=1, descr=descr, on_date=on_date, show=show)
        context["error"] = error
        if not error:
            if visibility_changed:
                context["notice"] = (
                    "Now visible only to you." if requested_visibility == ArchiveVisibility.PRIVATE else "Now public."
                )
            else:
                context["notice"] = "Picture/file updated." if replacement_file else (
                    "Description and image quality updated." if quality_changed else "Description updated."
                )
            item.refresh_from_db()
        context.update(_editor_context(request, item, with_list=False))
        if error:
            context["form_alt"] = alt
            context["form_visibility"] = requested_visibility
        response = render(request, "ARCHIVE/partials/manage_edit_response.html", context)
        if not error:
            response["HX-Trigger"] = "archive:refresh"
        return response


class ArchiveItemDeleteView(View):
    """Deletes one of *this* user's own archive items -- the database row
    and, best effort, the underlying Cloudinary asset (see
    SERVICE_INTERNAL.images.destroy_archive_asset). Re-renders the manage
    list the same way ArchiveItemEditView does above."""

    def post(self, request, pk):
        if not is_authenticated(request.user):
            return JsonResponse({"detail": "Please sign in to manage your uploads."}, status=401)

        item = get_object_or_404(ArchiveImage, pk=pk, author=request.user)
        descr = _clean_descr(request.POST.get("descr"))
        _date_value, on_date = _clean_date(request.POST.get("date"))
        show = _clean_show(request.POST.get("show"))
        public_id = item.public_id or _public_id_from_url(item.url, item.resource_type)
        if not public_id or not destroy_archive_asset(public_id, item.resource_type):
            context = _paginate_own(request.user, page_number=1, descr=descr, on_date=on_date, show=show)
            context["error"] = "The Cloudinary image could not be deleted, so the archive item was kept. Please try again."
            context.update(_editor_context(request, item, with_list=False))
            return render(request, "ARCHIVE/partials/manage_edit_response.html", context)
        item.delete()
        context = _paginate_own(request.user, page_number=1, descr=descr, on_date=on_date, show=show)
        context["notice"] = "Item deleted."
        context["editor_item"] = None
        response = render(request, "ARCHIVE/partials/manage_edit_response.html", context)
        response["HX-Trigger"] = "archive:refresh"
        return response


class CloudinaryProxyView(View):
    """Serves every Cloudinary-hosted asset in the project -- pictures and
    plain files alike, any Cloudinary `resource_type` (image/raw/video) --
    under *this* domain rather than res.cloudinary.com, so every asset URL
    on the site shares this project's own domain for SEO/link-authority
    purposes.

    `cloud_path` is exactly what Cloudinary itself expects after the cloud
    name, e.g. "image/upload/v1699999999/abureport/archive/x.jpg" or
    "raw/upload/v1699999999/abureport/archive/report.pdf" -- the part of a
    secure_url that comes after "https://res.cloudinary.com/<cloud_name>/".

    BANDWIDTH: this view used to pull *every* byte through django (fetch the
    whole asset into memory, hand it back). On a host that bills egress, a
    single image-heavy page (10-40 pictures) or one large video then costs
    real money, and a full-file buffer per request is a memory risk on top.
    So every asset Cloudinary delivers publicly -- pictures, clips and raw
    uploads alike -- is answered with a 302 to the real Cloudinary URL: the
    browser fetches the bytes straight from Cloudinary's CDN and nothing but
    the redirect (a few hundred bytes) passes through this server. The one
    exception is a forced download, which streams through here (see below).

    (Cloudinary itself refuses two raw types -- PDF and ZIP -- with a 401;
    that is an account-level "dangerous file" policy, so those archive
    downloads cannot be served from here either. Formatting an attachment
    URL Cloudinary-side (`fl_attachment`) is not available on this account,
    which is why forced downloads cannot simply be redirected too.)

    An optional `?filename=` query parameter forces the browser to
    download the response under that exact name (used for archive FILE
    items, whose Cloudinary public id rarely matches the original
    filename a human uploaded -- see ARCHIVE/templates/ARCHIVE/partials/
    gallery_grid.html and manage_list.html). Any request that carries it is
    streamed through here so the attachment header survives; it is stripped
    out before the upstream request is made, so Cloudinary never sees it.

    Nothing calls this view directly with a hand-built URL -- every link to
    it is produced by the `cloudinary_proxy` template filter (see
    ARCHIVE.templatetags.archive_extras), which only ever rewrites a real
    secure_url this project itself uploaded, so `cloud_path` is always a
    Cloudinary-shaped path under our own cloud name, never anything a
    visitor typed in.
    """

    #   A month, so a browser (or an intermediary) re-uses both the redirect
    #   and the bytes instead of asking us again; Cloudinary asset URLs are
    #   content-addressed, so this is safe (avatars overwrite in place but
    #   carry a fresh query string).
    CACHE_CONTROL = "public, max-age=2592000"
    #   Cloudinary delivers image/, video/ and raw/ uploads publicly, so any
    #   of those can be bounced to the CDN. Only forced downloads stay here.
    REDIRECTABLE_PREFIXES = ("image/", "video/", "raw/")
    STREAM_CHUNK = 64 * 1024

    def _real_url(self, cloud_path, query_params):
        real_url = f"https://res.cloudinary.com/{settings.CLOUDINARY_CLOUD_NAME}/{cloud_path}"
        query_string = query_params.urlencode()
        return f"{real_url}?{query_string}" if query_string else real_url

    def _split_query(self):
        query_params = self.request.GET.copy()
        requested_filename = (query_params.pop("filename", [""])[0] or "").strip()
        return query_params, requested_filename

    def _guard_private(self, request, cloud_path):
        """"ONLY ME" ITEMS: True when this asset belongs to a private archive
        item and the viewer is not its uploader -- the caller then answers 404,
        exactly as if the file did not exist. The lookup is by Cloudinary
        public id (so a resized or re-quality'd copy of the same asset is
        covered too) and only ever touches the few private rows. Returns
        "owner" for the uploader (answered with no-store headers) and ""
        for a public asset."""
        public_id = _public_id_from_url(f"/cdn/{cloud_path}", cloud_path.split("/", 1)[0])
        if not public_id:
            return ""
        private_rows = ArchiveImage.objects.filter(visibility=ArchiveVisibility.PRIVATE).filter(
            Q(public_id=public_id) | Q(public_id="", url__contains=public_id)
        )
        if not private_rows.exists():
            return ""
        viewer = request.user
        if is_authenticated(viewer) and private_rows.filter(author_id=viewer.pk).exists():
            return "owner"
        raise Http404("Image not found.")

    def _mark_private(self, response):
        response["Cache-Control"] = "private, no-store"
        response["Vary"] = "Cookie"
        return response

    def get(self, request, cloud_path):
        private_owner = self._guard_private(request, cloud_path)
        query_params, requested_filename = self._split_query()
        real_url = self._real_url(cloud_path, query_params)
        if private_owner:
            if cloud_path.startswith(self.REDIRECTABLE_PREFIXES) and not requested_filename:
                return self._mark_private(HttpResponseRedirect(real_url))
            return self._mark_private(self._stream(real_url, requested_filename, cloud_path))

        if cloud_path.startswith(self.REDIRECTABLE_PREFIXES) and not requested_filename:
            response = HttpResponseRedirect(real_url)
            response["Cache-Control"] = self.CACHE_CONTROL
            return response

        return self._stream(real_url, requested_filename, cloud_path)

    def head(self, request, cloud_path):
        """Answer a HEAD with Cloudinary's own headers and no body, so a bot
        (or a browser checking for a resumable download) never makes this
        server pull a whole file just to describe it."""
        private_owner = self._guard_private(request, cloud_path)
        query_params, requested_filename = self._split_query()
        real_url = self._real_url(cloud_path, query_params)

        if cloud_path.startswith(self.REDIRECTABLE_PREFIXES) and not requested_filename:
            response = HttpResponseRedirect(real_url)
            response["Cache-Control"] = self.CACHE_CONTROL
            return self._mark_private(response) if private_owner else response

        try:
            upstream = requests.head(real_url, timeout=8, allow_redirects=True)
        except requests.RequestException as exc:
            error_logger(msg=f"CLOUDINARY PROXY HEAD FAILED ({cloud_path}): {exc}")
            raise Http404("Image not found.")

        if upstream.status_code == 404:
            raise Http404("Image not found.")
        if upstream.status_code >= 400:
            return HttpResponse(status=502)

        response = HttpResponse(status=200)
        for header in ("Content-Type", "Content-Length", "Accept-Ranges", "ETag", "Last-Modified"):
            if header in upstream.headers:
                response[header] = upstream.headers[header]
        response["Cache-Control"] = upstream.headers.get("Cache-Control") or self.CACHE_CONTROL
        return self._mark_private(response) if private_owner else response

    def _stream(self, real_url, requested_filename, cloud_path):
        """Relay the asset a chunk at a time, forwarding the client's Range
        header so a video seek asks Cloudinary for just that slice (206)
        instead of re-pulling the whole file, and caching the bytes so a
        replay costs nothing."""
        upstream_headers = {}
        range_header = self.request.headers.get("Range")
        if range_header:
            upstream_headers["Range"] = range_header

        try:
            upstream = requests.get(real_url, headers=upstream_headers, stream=True, timeout=(8, 60))
        except requests.RequestException as exc:
            error_logger(msg=f"CLOUDINARY PROXY FETCH FAILED ({cloud_path}): {exc}")
            raise Http404("Image not found.")

        if upstream.status_code == 404:
            upstream.close()
            raise Http404("Image not found.")
        if upstream.status_code >= 400:
            body_snippet = upstream.text[:300]
            upstream.close()
            error_logger(msg=f"CLOUDINARY PROXY UPSTREAM {upstream.status_code} for {real_url} :: {body_snippet}")
            return HttpResponse(status=502)

        def chunks():
            try:
                for chunk in upstream.iter_content(chunk_size=self.STREAM_CHUNK):
                    if chunk:
                        yield chunk
            finally:
                upstream.close()

        response = StreamingHttpResponse(
            chunks(),
            status=206 if upstream.status_code == 206 else 200,
            content_type=upstream.headers.get("Content-Type", "application/octet-stream"),
        )
        for header in ("Content-Length", "Content-Range", "Content-Disposition", "ETag", "Last-Modified"):
            if header in upstream.headers:
                response[header] = upstream.headers[header]
        response["Accept-Ranges"] = upstream.headers.get("Accept-Ranges", "bytes")
        response["Cache-Control"] = upstream.headers.get("Cache-Control") or self.CACHE_CONTROL
        if requested_filename:
            safe_filename = requested_filename.replace('"', "").replace("\r", "").replace("\n", "")
            response["Content-Disposition"] = f'attachment; filename="{safe_filename}"'
        return response
