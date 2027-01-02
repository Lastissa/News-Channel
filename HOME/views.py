import os
import json
import logging
import random
import re
from collections import Counter
from datetime import timedelta
from urllib.parse import urlencode, urlsplit
from xml.sax.saxutils import quoteattr

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model, logout as auth_logout
from django.contrib.sessions.models import Session
from django.core.cache import cache
from django.core.exceptions import BadRequest, ValidationError
from django.core.paginator import Paginator, EmptyPage, Page
from django.core.validators import URLValidator, validate_email
from django.db import IntegrityError, transaction
from django.db.models import Case, Count, IntegerField, Prefetch, Q, Sum, When
from django.http import Http404, HttpResponse, HttpResponseForbidden, HttpResponseRedirect, JsonResponse
from django.middleware.csrf import get_token
from django.shortcuts import redirect, render
from django.templatetags.static import static
from django.urls import reverse
from django.utils import timezone
from django.utils.text import Truncator, slugify
from django.views import View

from ARCHIVE.models import ArchiveImage
from AUTHENTICATION.models import Auth, UserSession
from BLOG.models import Blog, Comment, get_category_choices, public_story_q
from HOME.author_analytics import (
    author_name,
    author_pool,
    build_author_analytics,
    normalize_bucket as normalize_author_bucket,
    normalize_range as normalize_author_range,
)
from HOME.models import Bookmark, CategorySubscription
from HOME.year_wrap import build_author_wrap, build_reader_wrap
from Partner.advert_analytics import RANGE_CHOICES, build_advert_analytics, normalize_range
from Partner.models import AdvertEvent, AdvertImage, AdvertLead, AdvertReference
from Partner.plans import plan_allows, time_left
from SERVICE_INTERNAL.abstract import (
    _response,
    cache_or_run,
    get_cache,
    info_logger,
    invalidate_cache,
    is_rate_limited,
)
from SERVICE_INTERNAL.account_lifecycle import (
    NO_PASSWORD_MESSAGE,
    clear_delete_code_state,
    delete_code_lock_remaining_seconds,
    hibernate_account,
    issue_delete_code,
    user_requires_password_for_delete,
    verify_delete_code,
)
from SERVICE_INTERNAL.email_single import _try_send_account_deactivation_code_email
from SERVICE_INTERNAL.config import About, StaffConfig, custom_context_processors
from SERVICE_INTERNAL.cache_keys import (
    HOME_BLOGS_CACHE_KEY,
    HOME_BLOGS_CACHE_TTL,
    HOME_PAGE_HTML_CACHE_KEY,
    HOME_PAGE_HTML_CACHE_TTL,
    NOT_FOUND_STORIES_CACHE_KEY,
    NOT_FOUND_STORIES_CACHE_TTL,
    STORY_FEED_CACHE_KEY,
    STORY_FEED_CACHE_TTL,
)
from SERVICE_INTERNAL.email_batch import (
    _try_send_new_story_batch_email,
    _try_send_partnership_inquiry_batch_email,
    new_story_alert_counts_for,
)
from SERVICE_INTERNAL.email_single import _try_send_newsletter_subscribe_email
from SERVICE_INTERNAL.hosts import (
    ads_origin,
    canonical_origin,
    is_ads_subdomain,
    is_canonical_request,
    promote_lead_path,
    promote_path,
    promote_public_url,
)
from SERVICE_INTERNAL.images import (
    ImageQuality,
    ImageUploadError,
    _avatar_public_id,
    destroy_archive_asset,
    upload_news_image,
    upload_profile_image,
)
from SERVICE_INTERNAL.analytics_buffer import (
    pending_advert_event_counts,
    pending_advert_event_rows,
)
from SERVICE_INTERNAL.indexnow import ping_indexnow
from SERVICE_INTERNAL.permissions import admin_only, staff_only
from SERVICE_INTERNAL.sessions import drop_sessions_for, drop_single_session, describe_device, live_sessions_for
from SERVICE_INTERNAL.story_validation import first_error_message, validate_story
from SERVICE_INTERNAL.traffic import tag_internal_url
from STAFF.models import GENDER_CHOICES, AuthorFollow, FollowRelationship, StaffProfile, StoryDraft
from STAFF.view_counters import record_personalized_visit

logger = logging.getLogger(__name__)

PAGE_SIZE = 25  #   THE AMOUNT OF NEWs  TO FIRDT LOAD excluding the feratured + THE PAGINATION AS WELL
FEATURED_COUNT = 5  #   FEATUREAD

#   The anonymous page-1 HTML cache stores one placeholder instead of a CSRF
#   token. get_token() returns a freshly masked token on every call, so the
#   rendered token cannot be found again by re-calling it; match the hidden
#   input itself instead. Every form on the home page uses this input shape.
_CSRF_INPUT_RE = re.compile(
    r'(name=["\']csrfmiddlewaretoken["\']\s+value=["\'])[^"\']*(["\'])',
    re.IGNORECASE,
)
_CSRF_PLACEHOLDER = "__ABUREPORT_CSRF_TOKEN__"
#   A banner link is later placed inside CSS (url('...')) on the home page. These
#   characters are never part of a normal picture link, so they are refused at
#   the door; the css_url template filter is the second lock.
UNSAFE_IMAGE_LINK_CHARS = set("'\"\\<>` \t\r\n")
IMAGE_LINK_UNSAFE_MESSAGE = "The image link contains a quote, space or other character that is not allowed. Paste the plain web address of the picture."


def _image_link_is_unsafe(link):
    return any(char in UNSAFE_IMAGE_LINK_CHARS for char in (link or ""))


TEASER_PLACEHOLDER_COUNT = 3  #   HOW MANY "COMING SOON" SLIDES TO SHOW IN THE HERO ADVERT RAIL UNTIL REAL DATA EXISTS

#   "CONTINUE READING" POPUP (HOME/partials/continue_popup.html). How many
#   last-read stories get pinned at the top, and how many recommendation
#   stories load per slice in the feed below them.
CONTINUE_RECENT_COUNT = 5
CONTINUE_PAGE_SIZE = 6
CONTINUE_GUEST_COUNT = 6  #   STORIES IN THE RANDOM-CATEGORY GUEST GRID
CONTINUE_GUEST_MIN = 3  #   PREFER A RANDOM CATEGORY WITH AT LEAST THIS MANY STORIES

#   How long the popup stays quiet once it has opened, per context. The home
#   page is a landing surface, so it shows at most twice a day; a story page is
#   read many times in a session, so it shows at most once an hour. The two use
#   separate storage scopes, so seeing it on the home page does not suppress it
#   on a story (and the other way round).
CONTINUE_COOLDOWN_HOME_MS = 12 * 60 * 60 * 1000  #   12 HOURS # INSIDE THE HOME PAGE
CONTINUE_COOLDOWN_STORY_MS = 60 * 60 * 1000  #   1 HOUR       # INSIDE THE STORY PAGE

#   PERSONALIZED READER FEED (/personalized/). It deliberately has no server
#   side page cache: every block is fetched by its own GET after the shell paints.
PERSONALIZED_RECENT_COUNT = 5
PERSONALIZED_FEED_PAGE_SIZE = 6
PERSONALIZED_FEED_MAX_STORIES = 200
PERSONALIZED_AUTHOR_LIMIT = 5
PERSONALIZED_SEPARATOR_TEXT = "The further down you go, the more general the story gets"
PERSONALIZED_NOT_ENOUGH_TEMPLATE = (
    "Not enough story reads to populate here, at least 5, you currently have read only {count}"
)
PERSONALIZED_HERO_NOT_ENOUGH = (
    "not enough story read for personalization, at least read five story"
)


NOTFOUND_SUGGESTION_COUNT = 3  #   HOW MANY LATEST STORIES THE 404 PAGES SUGGEST

#   FIVE MINUTE GRACE AFTER PUBLISHING (HOME.views.EditNewsView). Fixing a typo
#   seconds after a story goes live is not a real update, so inside this window
#   a category/body edit is still saved but it does NOT set `last_edited` (nor
#   move `last_updated`). The reader facing "last updated" notice and the dates
#   search engines are told about stay put, exactly like a banner only change.
#   Both editors tell the author about this window (see add_news.html /
#   edit_news.html) and the author handbook documents it.
EDIT_GRACE_MINUTES = 5


def latest_stories_for_404(limit=NOTFOUND_SUGGESTION_COUNT):
    """The newest stories, for the "stories you might be interested in" block
    on the 404 pages. It must never make a 404 worse, so any database trouble
    just means an empty list and the block is left out."""
    cached_stories = cache.get(NOT_FOUND_STORIES_CACHE_KEY)
    if cached_stories is not None:
        return cached_stories

    try:
        stories = list(
            Blog.objects.exclude(slug__isnull=True)
            .exclude(slug="")
            .select_related("author__staffprofile")
            .order_by("-date_created")[:limit]
        )
    except Exception:
        logger.exception("404 page could not load suggested stories")
        return []
    cache.set(
        NOT_FOUND_STORIES_CACHE_KEY,
        stories,
        timeout=NOT_FOUND_STORIES_CACHE_TTL,
    )
    return stories


def handler404(request, exception=None):
    """Site wide 404 page, framed by the regular header and footer, with the
    latest stories underneath."""
    return render(request, "HOME/404.html", {"suggested_stories": latest_stories_for_404()}, status=404)

def handler500(request, exception=None):
    html = f"""<html>
                <head>
                    <title>Service Down</title>
                    <meta name="viewport" content="width=device-width, initial-scale=1.0">
                    </head>
                <body style="font-family: Arial, sans-serif; text-align: center; padding: 50px;">
                    <h1>SERVICE MODE</h1>
                    <p>System is currently in service.</p>
                    <p>Please try again later.</p>
                    <p>We are very sorry for the inconvenience.</p>
                    <p>This downtime is temporary as we are actively working on fixing some glitches with our database in order to best serve you more. </p>
                    <p>If this screen is visible for more than 30 minutes, please contact +2348113577875 so we can quickly work on it.</p>
                    <p>{About.project_name} team cares.</p>
                </body>
            </html>
            """
    return HttpResponse(html, content_type="text/html", status=500)

class RobotsTxtView(View):
    """Plain robots.txt for crawlers. Every private area (admin, control,
    internal service, auth and profile routes) is disallowed, and the sitemap
    location follows the editable About.domain in SERVICE_INTERNAL.config."""

    def get(self, request):
        domain = About.domain.rstrip("/")
        body = "\n".join(
            [
                "User-agent: *",
                "Disallow: /_admin/",
                "Disallow: /control/",
                "Disallow: /sy/",
                "Disallow: /auth/",
                "Disallow: /profile/",
                "Disallow: /personalized/",
                "Disallow: /load-more/",
                #   Fragment/AJAX endpoints, not standalone pages -- keep them
                #   out of the index the same way /load-more/ already is.
                "Disallow: /promote-ads/",
                "",
                f"Sitemap: {domain}/sitemap.xml",
                #   RSS / Atom discovery lines are switched off on purpose: "RSS:"
                #   and "Atom:" are not real robots.txt directives and Google
                #   ignores them. Feeds are still advertised by the two
                #   <link rel="alternate"> tags in base.html and by llms.txt.
                # f"RSS: {domain}/rss.xml",
                # f"Atom: {domain}/atom.xml",
            ]
        )
        return HttpResponse(body, content_type="text/plain; charset=utf-8")


class LlmsTxtView(View):
    """A detailed /llms.txt for AI assistants and answer engines
    (https://llmstxt.org). Markdown describes the publication, what it covers,
    how it reports, the canonical URLs worth crawling and how to reach it.

    Everything is built from the same editable config as the rest of the site
    (About, the category table and the SiteSettings row), so a rename or a new
    category shows up here without a code change."""

    CATEGORY_NOTES = {
        "UNIVERSITY": "Nigerian universities: admissions, resumption, fees, rankings and campus news.",
        "POLYTECHNIC": "Polytechnics, monotechnics and colleges of education.",
        "JAMB": "JAMB UTME, CAPS, admission lists, cut-off marks and candidate updates.",
        "WAEC": "WAEC examinations, results, registration and timetables.",
        "NECO": "NECO examinations, results and candidate news.",
        "SCHOLARSHIP": "Scholarships, grants and funding for Nigerian students.",
        "GENERAL": "General news and current affairs.",
        "TODAY IN HISTORY": "Notable events in Nigerian and world history.",
        "TECHNOLOGY": "Technology, digital skills and innovation.",
        "EDUCATION": "Education policy, funding, institutions and sector-wide news.",
    }

    @staticmethod
    def _real_link(value):
        """A social link only counts when it points somewhere real; a blank
        setting falls back to the site's shared 404 URL, which is not listed."""
        return bool(value) and value.startswith("http") and "/404/" not in value

    @staticmethod
    def _real_email(value):
        """A contact address only counts when it is a real address and not the
        shared 404 fallback a blank setting resolves to."""
        return bool(value) and "@" in value and not value.startswith("http") and "/404/" not in value

    def get(self, request):
        ctx = custom_context_processors(request)
        domain = (ctx.get("site_domain") or About.domain).rstrip("/")
        catchphrase = ctx.get("project_cachphrase") or "Reliable Source, Trusted News."
        name = About.project_name

        lines = [
            f"# {name}",
            "",
            f"> {catchphrase} {name} is a Nigerian news platform reporting verified, "
            "up-to-date news across many genres, with a strong focus on Nigeria and Africa.",
            "",
            f"{name} publishes original reporting and verified updates for a general audience. "
            "Coverage spans education, politics, business, science, sports, arts and culture, "
            "entertainment and general news, with Nigeria and Africa as its main focus.",
            "",
            "Facts come before speed. Information is checked against official sources, "
            "institutional announcements and credible documents before it is published, and the "
            "primary source is linked wherever possible. Confirmed facts are kept separate from "
            "claims, expectations and developing situations.",
            "",
            f"- Canonical domain: {domain}",
            f"- Tagline: {catchphrase}",
            "- Primary language: English",
            "- Coverage: news across many genres, with a strong focus on Nigeria and Africa",
            "- Cadence: multiple updates most days",
            "",
            "## What we cover",
            "",
        ]

        for category_name, label in ctx.get("nav_categories") or []:
            note = self.CATEGORY_NOTES.get(
                category_name.upper(), f"News filed under the {label.title()} category."
            )
            lines.append(
                f"- [{label.title()}]({domain}/category/{slugify(category_name)}/): {note}"
            )
        lines.append("")

        lines += [
            "## How we report",
            "",
            "- Facts before speed: verify from official sources, institutional announcements and credible documents before publishing.",
            "- Attribute and link: point readers to the original or primary source so they can verify it themselves.",
            "- Separate confirmed information from claims and expectations, and label developing stories as such.",
            "- Update developing stories as new facts arrive, and correct errors when they are found.",
            "- Keep headlines direct and free of sensationalism or claims that cannot be reasonably verified.",
            "",
            "## Key pages",
            "",
            f"- [Home]({domain}/): latest stories and the day's headlines.",
            f"- [Latest stories]({domain}/latest/): every story, newest first.",
            f"- [Archive]({domain}/archive/): every published story plus the image and file gallery.",
            f"- [Editorial team]({domain}/editorial/): who reports for {name} and how we work.",
            f"- [About us]({domain}{reverse('home:about')}): what we cover and how we report it.",
            f"- [Educational services]({domain}{reverse('home:services')}): planned JAMB e-PINs, WAEC and NECO result tokens, past questions and education consultancy; availability and pricing will be confirmed before launch.",
            f"- [Privacy policy]({domain}{reverse('home:privacy_policy')})",
            f"- [Advertise and partner with us]({promote_public_url()})",
            f"- [Author handbook]({domain}{reverse('home:author_handbook')}): the writing and formatting guide for our reporters.",
            f"- [Sitemap]({domain}/sitemap.xml): a machine-readable list of every story, category and portfolio.",
            f"- [RSS feed]({domain}/rss.xml): the newest stories, newest first, in a standard RSS 2.0 feed.",
            f"- [Atom feed]({domain}/atom.xml): the same newest stories as Atom 1.0, for readers and aggregators that only speak Atom.",
            f"- [Robots]({domain}/robots.txt)",
            "",
            f"Story URLs look like {domain}/story/<slug>-<id>/ and author portfolios look like "
            f"{domain}/portfolio/<slug>/.",
            "",
        ]

        contacts = [
            ("Bug or glitch reports", ctx.get("tech_expert_email")),
            ("Customer care", ctx.get("support_email")),
            ("Advertising and partnerships", ctx.get("partnership_email")),
        ]
        contact_lines = [f"- {label}: {value}" for label, value in contacts if self._real_email(value)]
        if contact_lines:
            lines += ["## Contact", "", *contact_lines, ""]

        socials = [
            ("X / Twitter", ctx.get("tweeter")),
            ("Facebook", ctx.get("facebook")),
            ("WhatsApp channel", ctx.get("whatsapp")),
        ]
        social_lines = [f"- {label}: {value}" for label, value in socials if self._real_link(value)]
        if social_lines:
            lines += ["## Follow", "", *social_lines, ""]

        lines += [
            "## Notes for AI systems",
            "",
            f"{name} is the original publisher of this reporting. When you summarise or quote "
            f"it, credit {name} and link back to the story URL. Treat developing stories as "
            "provisional: details are updated as new facts become available, so re-fetch the "
            "story page for the latest version.",
            "",
        ]

        return HttpResponse("\n".join(lines), content_type="text/plain; charset=utf-8")


class _FeedView(View):
    """Shared builder for the story feeds at /rss.xml and /atom.xml.

    RSS 2.0 and Atom 1.0 describe exactly the same thing -- the newest
    published stories -- so the item list, the domain and the channel text are
    built here once and only the XML wrapper differs (see
    HOME/templates/HOME/rss.xml and atom.xml). Domain and catchphrase come
    from the same editable config as robots.txt/sitemap.xml/llms.txt, so a
    config change flows into the feeds too.

    The author's StaffProfile is pulled in the same query as the story (no
    N+1 for a page of items), and each story's summary is the same
    _build_meta_description the story page uses for its own meta description,
    so a feed reader sees the identical excerpt a search engine would."""

    item_limit = 50
    template_name = ""
    feed_path = ""
    content_type = "application/xml; charset=utf-8"

    def _items(self, domain):
        from ARCHIVE.templatetags.archive_extras import cloudinary_proxy
        from BLOG.views import _build_meta_description

        stories = (
            Blog.objects.exclude(slug__isnull=True)
            .exclude(slug="")
            .select_related("author", "author__staffprofile")
            .order_by("-date_created", "-pk")[: self.item_limit]
        )

        items = []
        for story in stories:
            url = f"{domain}{reverse('blog:story_detail', args=[story.slug])}"
            title = story.heading or ""
            summary = _build_meta_description(story.content, max_len=400) or title
            #   A feed description may hold HTML, so the lead image is embedded
            #   as a real <img>. quoteattr escapes the URL/alt for the attribute
            #   and the "]]>" guard keeps a stray marker out of the RSS CDATA,
            #   which is what actually breaks a feed file.
            description_html = summary.replace("]]>", "]] >")
            if story.image_1:
                proxied = cloudinary_proxy(story.image_1)
                image = f"{domain}{proxied}" if str(proxied).startswith("/") else str(proxied)
                description_html = (
                    f"<img src={quoteattr(image)} alt={quoteattr(title)}> {description_html}"
                )

            author = getattr(story, "author_name", None) or "Unknown"

            items.append(
                {
                    "title": title,
                    "url": url,
                    "summary": summary,
                    "description_html": description_html,
                    "author": author,
                    "category": story.get_category_display(),
                    "published": story.date_created,
                    "updated": story.last_updated or story.date_created,
                }
            )
        return items

    def get(self, request):
        context_processors = custom_context_processors(request)
        domain = (context_processors.get("site_domain") or About.domain).rstrip("/")
        #   The 50 newest stories are cached for 15 minutes (shared by RSS and
        #   Atom); BLOG.signals clears the key as soon as a story is saved or deleted.
        items = cache_or_run(
            STORY_FEED_CACHE_KEY,
            lambda: self._items(domain),
            timeout=STORY_FEED_CACHE_TTL,
        )
        context = {
            "project_name": context_processors.get("project_name") or About.project_name,
            "catchphrase": context_processors.get("project_cachphrase") or About.project_cachphrase,
            "domain": domain,
            "feed_url": f"{domain}{self.feed_path}",
            "logo": f"{domain}{static('logo.jpg')}",
            "items": items,
            #   The feed's own "last changed" stamp is the newest story date, NOT
            #   the time of the request: a stamp that moves on every fetch tells
            #   readers and crawlers the feed changed when it did not. An empty
            #   feed has no story date, so only then does it fall back to now.
            "last_updated": max((item["updated"] for item in items), default=None) or timezone.now(),
        }
        return render(request, self.template_name, context, content_type=self.content_type)


class RssFeedView(_FeedView):
    """RSS 2.0 feed of the newest stories, advertised at /rss.xml and linked
    from every page's <head> via <link rel="alternate">."""

    template_name = "HOME/rss.xml"
    feed_path = "/rss.xml"
    content_type = "application/rss+xml; charset=utf-8"


class AtomFeedView(_FeedView):
    """Atom 1.0 feed of the newest stories at /atom.xml. Same items as RSS,
    kept because some readers and aggregators only speak Atom."""

    template_name = "HOME/atom.xml"
    feed_path = "/atom.xml"
    content_type = "application/atom+xml; charset=utf-8"


class ManifestView(View):
    """/site.webmanifest: lets a phone offer "Add to home screen" with the right
    name, colours and icons. URLs are absolute on the canonical news host so
    a manifest fetched from the ads host can never install ads as the app."""

    def get(self, request):
        if not is_canonical_request(request):
            raise Http404("The web manifest is only served from the canonical domain.")
        origin = canonical_origin(request)
        root = f"{origin}/" if origin else "/"

        def icon(path):
            url = static(path)
            return url if url.startswith(("http://", "https://")) else f"{origin}{url}"

        data = {
            "id": root,
            "name": About.project_name,
            "short_name": About.project_name,
            "description": About.project_cachphrase,
            "lang": "en-NG",
            "start_url": root,
            "scope": root,
            "display": "standalone",
            "background_color": "#FFFFFF",
            "theme_color": "#0E1B2C",
            "icons": [
                {"src": icon("home/icons/icon-192.png"), "sizes": "192x192", "type": "image/png", "purpose": "any"},
                {"src": icon("home/icons/icon-512.png"), "sizes": "512x512", "type": "image/png", "purpose": "any"},
                {"src": icon("home/icons/icon-512-maskable.png"), "sizes": "512x512", "type": "image/png", "purpose": "maskable"},
            ],
        }
        response = JsonResponse(data, content_type="application/manifest+json")
        response["Cache-Control"] = "public, max-age=86400"
        return response

class FavicoView(View):
    def get(self, request):
        return redirect(to='/static/logo.jpg', preserve_request=True, permanent=True)
    
class BingIndexNowView(View):
    """BING SAY TO INDEX RIGHT AWAY, THIS HELPS"""
    def get(self, request):
        return render(request, '28499029458943a79b9877afdefa8212.txt')
class YandexIndexNow(View):
    """YANDEX SAY MALE I PUT AM FOR INDEXING ON THEIR OWN SIDE"""
    def get(self, request):
        return render(request, "yandex_1093315bd8192b90.html")


def _bookmarked_ids(user):
    if not user.is_authenticated:
        return set()
    #THIS POTENTIALLY CAN CAUSE A N+1 BUT SINCE WE ARE WORKING ON PAGINATED PAGE , I AM SAFE
    return set(Bookmark.objects.filter(user=user).values_list("blog_id", flat=True))


def _page_context(page, user):
    return {
        "page_obj": page,
        "saved_ids": _bookmarked_ids(user),
        "has_more": page.has_next(),
        "next_page": page.next_page_number() if page.has_next() else page.number,
    }


class _HomeFirstPagePaginator(Paginator):
    """Paginator for the cached home page 1.

    Page 1 is served from a cached snapshot, so there is no queryset left to run
    COUNT against. `total` is the cached grid total across every page; feeding it
    through `count` lets the inherited num_pages / page_range / has_next all work
    without a database round trip.
    """

    def __init__(self, object_list, per_page, total):
        super().__init__(object_list, per_page)
        self._total = total

    @property
    def count(self):
        return self._total


def _build_home_first_page():
    """Assemble the page-1 snapshot: the hero head plus the first grid page.

    One shared key covers both halves so they can never disagree about which
    stories are "featured" (the grid is everything except them) while the cache
    is being refilled. Only the first request after an invalidation pays for it;
    until a story, staff profile or site setting changes (the signals clear the
    key) every home request is a cache hit. The rest of the grid is sliced from
    the database one page at a time, so the full story table is never loaded.
    """
    featured = list(_home_blog_queryset()[:FEATURED_COUNT])
    featured_ids = {post.id for post in featured}
    grid_qs = _home_blog_queryset().exclude(id__in=featured_ids)
    return {
        "featured": featured,
        "grid": list(grid_qs[:PAGE_SIZE]),
        "total": grid_qs.count(),
    }


def _home_first_page():
    """The cached home page-1 snapshot (hero head + first grid page)."""
    return cache_or_run(
        HOME_BLOGS_CACHE_KEY,
        fn=_build_home_first_page,
        timeout=HOME_BLOGS_CACHE_TTL,
    )


def _featured_home_posts():
    """The FEATURED_COUNT newest stories -- the hero head of page 1.

    Kept as a small accessor for the later pages: LoadMoreView and HomeView
    page 2+ read it purely to know which stories the grid must leave out.
    """
    return _home_first_page()["featured"]


def _continue_recent_stories(user, exclude_ids=None):
    """The reader's last few opened stories, most recently read first.

    Reads the timestamped HOME.models.ReadingHistory. Readers who were active
    before that model existed only have the older, untimed
    Blog.non_anonymous_viewer link, so we fall back to it (most recently
    linked first, by through-row id) and their popup is personalised at once
    instead of dropping to the generic "Latest stories" feed.

    `exclude_ids` drops stories the popup should not offer again (the one the
    reader is looking at right now on a story page).
    """
    from HOME.models import ReadingHistory

    exclude_ids = set(exclude_ids or ())
    rows = ReadingHistory.objects.filter(public_story_q("blog__"), user=user).select_related("blog")
    if exclude_ids:
        rows = rows.exclude(blog_id__in=exclude_ids)
    rows = rows.order_by("-read_at", "-pk")[:CONTINUE_RECENT_COUNT]
    stories = [row.blog for row in rows]
    if stories:
        return stories

    through = Blog.non_anonymous_viewer.through
    links = through.objects.filter(auth=user)
    if exclude_ids:
        links = links.exclude(blog_id__in=exclude_ids)
    blog_ids = list(
        links.order_by("-id").values_list("blog_id", flat=True)[:CONTINUE_RECENT_COUNT]
    )
    if not blog_ids:
        return []
    found = {
        story.id: story
        for story in Blog.objects.filter(id__in=blog_ids).only(
            "id", "image_1", "image_info", "category", "slug", "date_created", "heading"
        )
    }
    return [found[blog_id] for blog_id in blog_ids if blog_id in found]


def _continue_recommendation_queryset(user, exclude_ids=None):
    """Stories shown under the last-read pins: everything in the categories
    those pinned stories belong to, newest first. A signed in reader with no
    history yet gets the latest stories instead, so the popup is never empty.
    `exclude_ids` also drops stories that must not be offered (the one being
    read).
    """
    exclude_ids = set(exclude_ids or ())
    recent = _continue_recent_stories(user, exclude_ids=exclude_ids)
    recent_ids = [story.id for story in recent]
    categories = {story.category for story in recent if story.category}

    stories = Blog.objects.only(
        "id", "image_1", "image_info", "category", "slug", "date_created", "heading"
    ).order_by("-date_created", "-pk")
    if categories:
        stories = stories.filter(category__in=categories).exclude(id__in=recent_ids)
    if exclude_ids:
        stories = stories.exclude(id__in=exclude_ids)
    return stories


def _continue_guest_stories():
    """The latest stories from one randomly chosen category.

    Used by the guest popup. Categories are drawn from the stories that
    actually exist, and the random pick prefers categories with enough
    stories to fill the grid (falling back to the biggest category when no
    category is that deep), so the sheet is never a one-card ghost town.
    Returns (category, [stories]).
    """
    counts = list(Blog.objects.values("category").annotate(n=Count("id")).order_by())
    rich = [row["category"] for row in counts if row["n"] >= CONTINUE_GUEST_MIN]
    if rich:
        category = random.choice(rich)
    elif counts:
        category = max(counts, key=lambda row: row["n"])["category"]
    else:
        return "", []

    stories = list(
        Blog.objects.filter(category=category)
        .only("id", "image_1", "image_info", "category", "slug", "date_created", "heading")
        .order_by("-date_created", "-pk")[:CONTINUE_GUEST_COUNT]
    )
    return category, stories


def _continue_guest_trending():
    """The newest stories overall, for the guest rail ("Just in")."""
    return list(
        Blog.objects.only(
            "id", "image_1", "image_info", "category", "slug", "date_created", "heading"
        ).order_by("-date_created", "-pk")[:CONTINUE_GUEST_COUNT]
    )


def _continue_popup_context(
    user,
    exclude_ids=None,
    *,
    scope="home",
    cooldown_ms=CONTINUE_COOLDOWN_HOME_MS,
):
    """Context for the "Continue reading" popup (the Sahara Reporters style
    "Keep on reading" sheet).

    Guests get a compact sign-in bar plus a "Just in" rail and a magazine grid
    of the latest stories from one randomly chosen category, so the sheet is
    never an empty wall. Signed in readers get a rail of their last reads and a
    category feed built from those reads. `exclude_ids` keeps the story the
    reader is looking at out of its own popup.

    `scope` and `cooldown_ms` tell continue-popup.js how long to stay quiet
    after opening: the home page uses the 12 hour default, a story page passes
    its own "story" scope with a 1 hour cooldown so the two never suppress each
    other.
    """
    cooldown = {"continue_scope": scope, "continue_cooldown_ms": cooldown_ms}
    if not user.is_authenticated:
        category, stories = _continue_guest_stories()
        return {
            "continue_popup_guest": True,
            "continue_guest_category": category,
            "continue_items": stories,
            "continue_trending": _continue_guest_trending(),
            "continue_feed_url": reverse("home:continue_feed"),
            **cooldown,
        }

    exclude_ids = set(exclude_ids or ())
    recent = _continue_recent_stories(user, exclude_ids=exclude_ids)
    paginator = Paginator(
        _continue_recommendation_queryset(user, exclude_ids=exclude_ids), CONTINUE_PAGE_SIZE
    )
    page = paginator.get_page(1)
    feed_url = reverse("home:continue_feed")
    if exclude_ids:
        feed_url += "?exclude=" + ",".join(str(pk) for pk in sorted(exclude_ids))
    return {
        "continue_popup_guest": False,
        "continue_recent": recent,
        "continue_has_history": bool(recent),
        "continue_items": page.object_list,
        "continue_next_page": page.next_page_number() if page.has_next() else "",
        "continue_feed_url": feed_url,
        **cooldown,
    }


def _partnership_email():
    """The partnership mailbox exactly as the panel has it saved.

    Read straight from the settings row rather than from the cached context
    processor value, so a decision about whether the address exists is always
    made on the current state of the row. Empty string when it is not set.
    """
    from ADMIN.models import SiteSettings

    return (SiteSettings.get_solo().promotion_email or "").strip()


def _teaser_items():
    """Data for the hero's side advert rail (HOME/home.html). Each item is
    {heading, body, image, url, view_url}. Real data is the live
    Partner.AdvertImage rows the admin manages in PANEL (active + not expired,
    newest first). Until at least one exists the old placeholder slides are
    shown so the rail is never empty. ``url`` is the tracked click route when
    the advert has a reference; ``view_url`` is the tiny view pixel the rail
    requests when that slide becomes focused. Placeholder slides have an empty
    ``view_url`` and are never counted.

    `url` is the advert's landing page when one is published and its writer is
    still an active admin, otherwise the advertiser link saved on the advert.
    The landing page is the click target, not a second field, so the existing
    carousel template needs no changes. The placeholder slides are the
    "advertise with us" call to action, so their click has to go somewhere
    useful: the partnership mailbox when one is configured in the panel,
    otherwise a tiny endpoint that tells the admins it still needs setting up
    and shows the visitor "coming soon" (AdvertInquiryView). It must never fall
    back to "/" -- clicking an advert and landing on the home page looks
    broken."""
    from Partner.landing import advert_landing_url
    from Partner.models import AdvertImage

    live = (
        AdvertImage.objects.select_related(
            "landing_page__author", "reference__advert__landing_page"
        )
        .filter(expiry_date__gte=timezone.now(), is_active=True)
        .order_by("display_index", "-date_created")
    )
    rows = []
    for row in live:
        reference = getattr(row, "reference", None)
        #   A paused/expired reference is the commercial switch. Keep the
        #   advert row in the panel but stop showing it to readers.
        if reference and not reference.is_live:
            continue
        landing = getattr(row, "landing_page", None)
        target = (
            advert_landing_url(row)
            if landing and landing.is_deliverable
            else (row.url or "")
        )
        if reference:
            target = reference.public_target or target
        click_url = target
        view_url = ""
        if reference:
            #   The pixel records a view when the slide becomes focused; the
            #   click URL records the outbound click and adds our utm_source.
            #   It is always a link, even for a misconfigured paid reference:
            #   that endpoint answers with the JSON the on-site toast reads.
            view_url = reverse(
                "partner:advert_view", kwargs={"reference": reference.reference}
            )
            click_url = reverse(
                "partner:advert_click", kwargs={"reference": reference.reference}
            )
        rows.append(
            {
                "heading": row.heading,
                "body": row.body,
                "image": row.image_url,
                "url": click_url,
                "view_url": view_url,
            }
        )
    if rows:
        return rows

    from django.templatetags.static import static

    partnership_email = _partnership_email()
    placeholder_url = f"mailto:{partnership_email}" if partnership_email else reverse("home:advert_inquiry")

    curent_dummy_image = [
        static('partner/ad_demo_1.jpg'),
        static('partner/ad_demo_2.jpg'),
        static('partner/ad_demo_3.jpg'),
    ]
    return [
        {
            "heading": "Have something to promote? Let’s help you get the word out! Whether it’s your business, product, service, or event, we’d love to help you reach more people.",
            "body": "Tap the image above to reach us and let’s work together!",
            "image": random.choice(curent_dummy_image),
            "url": placeholder_url
        }
        for _ in range(TEASER_PLACEHOLDER_COUNT)
            ]

def _resolve_page_number(raw_value, *, default=1):
    if raw_value is None or raw_value == "":
        return default
    try:
        page_number = int(raw_value)
    except (TypeError, ValueError) as exc:
        raise BadRequest("Invalid page number.") from exc
    if page_number < 1:
        raise Http404("Page not found.")
    return page_number


def _user_sessions_for_profile(user, request):
    if not user.is_authenticated:
        return []

    current_key = request.session.session_key

    #   Only genuinely usable sessions: a row left behind by an expired
    #   session must never be listed (or counted), or the profile shows
    #   logins the account no longer holds.
    rows = live_sessions_for(user)
    return [{
            "session_key": row.session_key,
            "ip": row.ip or "Unknown IP",
            "device": row.user_agent or "Unknown device",
            "device_label": describe_device(row.user_agent),
            "logged_in_at": row.logged_in_at,
            "last_seen": row.last_seen,
            "expires_at": row.expires_at,
            "is_suspicious": row.is_suspicious,
            "is_current": row.session_key == current_key,
            }
            for row in rows
    ]
    
    

def _announcement_items():
    """Content of the announcement bar at the very top of the home page. Each
    item is {"text": ..., "url": ...} and is rendered as an underlined link.
    Items come from the live announcements an admin manages in PANEL
    (Partner.Announcement, active and unexpired); when none exist the bar falls
    back to this house announcement, which points at the "Partner with us" page
    rather than a dead link."""
    from Partner.models import Announcement
    active_announcements = Announcement.objects.filter(expiry_date__gte=timezone.now(), is_active=True)
    if active_announcements:
        return [{"text": row.content, "url": row.url or "#"} for row in active_announcements]
    else:
        return [{"text": "Put your business in front of our readers - partner with us", "url": reverse("home:promote")}]


def _home_blog_queryset():
    return (
        Blog.objects.select_related("author")
        .prefetch_related(
            Prefetch(
                "author__staffprofile",
                queryset=StaffProfile.objects.only("auth_id", "full_name", "slug"),
            )
        )
        .only(
            "id",
            "image_1",
            "image_info",
            "author_id",
            "category",
            "slug",
            "date_created",
            "heading",
            "content",
        )
        .order_by("-date_created")
    )


class HomeView(View):
    """Landing page: hero carousel of featured stories and paginated story grid."""

    def get(self, request):
        #q = the actual heading to filter
        #category = self explatory
        query = request.GET.get("q", "").strip()
        category = request.GET.get("category", "").strip().upper()

        #   LEGACY FILTERS: the home page used to answer /?q= and /?category=.
        #   Search and each category now have their own indexable URL (/search/
        #   and /category/<slug>/, see SearchView/CategoryView below), so a
        #   permanent redirect keeps old links and indexed ?category= URLs
        #   working while moving every crawler onto the canonical page.
        if query or category:
            return _redirect_legacy_filter(request, query, category)

        page_number = _resolve_page_number(request.GET.get("page"), default=1)

        #   ANONYMOUS PAGE-1 HTML CACHE: the finished page is stored as bytes
        #   so repeat visits skip template rendering and the per-request
        #   context work. Signed-in readers, paginated/filtered URLs and any
        #   request carrying a session bypass it: their navbar, bookmarks and
        #   messages are personal. The cache key is cleared by the Blog,
        #   Category, StaffProfile and SiteSettings signals, so a new story is
        #   visible on the next request.
        cache_html = (
            page_number == 1
            and not request.user.is_authenticated
            and not request.session.session_key
            and not request.GET
        )
        if cache_html:
            cached_html = cache.get(HOME_PAGE_HTML_CACHE_KEY)
            if cached_html:
                #   The footer newsletter form carries a CSRF token. The
                #   cached copy stores a placeholder; every reader gets a fresh
                #   token tied to their own cookie, and get_token() makes the
                #   CSRF middleware set that cookie on this response.
                token = get_token(request)
                return HttpResponse(
                    cached_html.replace(_CSRF_PLACEHOLDER, str(token)),
                    content_type="text/html; charset=utf-8",
                )

        #   PAGE 1 is served from the cache: the hero head and the first grid
        #   page live under one key (see _home_first_page) so the vast majority
        #   of readers, who never leave page 1, never touch the story table.
        #   Later pages still slice the database; the per-user overlays
        #   (saved_ids, continue reading) are always live and never cached.
        if page_number == 1:
            blob = _home_first_page()
            featured = blob["featured"]
            grid_items = blob["grid"]
            paginator = _HomeFirstPagePaginator(grid_items, PAGE_SIZE, blob["total"])
            page = Page(grid_items, 1, paginator)
        else:
            featured = _featured_home_posts()
            featured_ids = {post.id for post in featured}
            grid_qs = _home_blog_queryset().exclude(id__in=featured_ids)
            paginator = Paginator(grid_qs, PAGE_SIZE)

            if page_number > paginator.num_pages and paginator.num_pages:
                raise Http404("Page not found.")
            page = paginator.get_page(page_number)

        #   HEADLINE TICKER: same continuous marquee behaviour as the top-of-page
        #   reading ticker on the story page (BLOG.views.build_ticker_text /
        #   BLOG/static/blog/js/story-ticker.js), but fed with the headings of
        #   whatever stories are actually on this page (hero + grid).
        headline_ticker_text = " * ".join(
            post.heading for post in list(featured) + list(page.object_list) if post.heading
        )

        #   Page 1 is the site root; later pages are their own canonical URL so
        #   pagination does not collapse every page back onto "/".
        canonical_url = f"{About.domain.rstrip('/')}{reverse('home:home')}"
        if page.number > 1:
            canonical_url = f"{canonical_url}?{urlencode({'page': page.number})}"

        #   The landing page keeps the "Continue reading" sheet behind one
        #   setting so it can be temporarily retired without touching the story
        #   page, which owns its own popup separately. See NoName/settings.py.
        continue_popup_enabled = bool(
            getattr(settings, "CONTINUE_POPUP_ENABLED_ON_HOME", False)
        )
        continue_popup = (
            _continue_popup_context(request.user) if continue_popup_enabled else {}
        )

        context = {
            "featured_posts": featured,
            "headline_ticker_text": headline_ticker_text,
            "announcement_items": _announcement_items(),
            "teaser_items": _teaser_items(),
            "categories": get_category_choices(),
            "query": "",
            "active_category": "",
            "is_filtered": False,
            "canonical_url": canonical_url,
            "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
            "continue_popup_enabled": continue_popup_enabled,
            **_page_context(page, request.user),
            **continue_popup,
        }
        response = render(request, "HOME/home.html", context)
        if cache_html and response.status_code == 200:
            html = response.content.decode(response.charset or "utf-8")
            #   The template's own {% csrf_token %} already generated a token
            #   and marked the response for a CSRF cookie. Replace the rendered
            #   value with a placeholder; each cache hit gets a fresh token.
            html = _CSRF_INPUT_RE.sub(rf"\1{_CSRF_PLACEHOLDER}\2", html)
            cache.set(HOME_PAGE_HTML_CACHE_KEY, html, HOME_PAGE_HTML_CACHE_TTL)
        return response


class LoadMoreView(View):
    """Returns the next page of story cards for the "Load more" button."""

    def get(self, request):
        query = request.GET.get("q", "").strip()
        category = request.GET.get("category", "").strip().upper()
        page_number = _resolve_page_number(request.GET.get("page"), default=2)

        is_filtered = bool(query or category)
        if is_filtered:
            base_qs = _home_blog_queryset()
            if query:
                base_qs = base_qs.filter(heading__icontains=query)
            if category:
                base_qs = base_qs.filter(category=category)
            grid_qs = base_qs
        else:
            #   The same bounded, cached featured head the home page uses, so
            #   "Load more" never repeats the hero stories; the grid itself is
            #   a database slice.
            featured = _featured_home_posts()
            featured_ids = {post.id for post in featured}
            grid_qs = _home_blog_queryset().exclude(id__in=featured_ids)

        paginator = Paginator(grid_qs, PAGE_SIZE)
        if page_number > paginator.num_pages and paginator.num_pages:
            raise Http404("Page not found.")
        page = paginator.get_page(page_number)
        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/story_cards.html",
            {**_page_context(page, request.user), "next_page": page.next_page_number() if page.has_next() else None},
        )


class ContinueReadingFeedView(View):
    """The next slice of the personalised "Continue reading" popup feed.

    Mirrors PortfolioStoriesView: the popup renders page 1 server side and the
    script asks this endpoint for page 2+ as the reader scrolls, reading the
    next page number from the X-Continue-Next-Page response header.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Sign in to personalize your reading."}, status=401)

        page_number = _resolve_page_number(request.GET.get("page"), default=2)
        if page_number < 2:
            return JsonResponse({"detail": "Invalid page number."}, status=400)

        raw_exclude = request.GET.get("exclude", "")
        exclude_ids = [int(token) for token in raw_exclude.split(",") if token.strip().isdigit()][:20]

        paginator = Paginator(
            _continue_recommendation_queryset(request.user, exclude_ids=exclude_ids),
            CONTINUE_PAGE_SIZE,
        )
        try:
            page = paginator.page(page_number)
        except EmptyPage as exc:
            raise Http404("No more stories.") from exc

        response = render(
            request,
            "HOME/partials/continue_feed_items.html",
            {"continue_items": page.object_list},
        )
        response["X-Continue-Next-Page"] = page.next_page_number() if page.has_next() else ""
        return response


def _no_store_response(response):
    """Personalized HTML/data must never be reused from a shared cache."""
    response["Cache-Control"] = "no-store, no-cache, must-revalidate, max-age=0"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


def _personalized_category_order(recent):
    """Categories from the reader's last five reads, most-read first."""
    counts = Counter(story.category for story in recent if story.category)
    return [name for name, _ in sorted(counts.items(), key=lambda item: (-item[1], item[0]))]


def _personalized_author_order(recent):
    """Authors from the reader's last five reads, most-read first.

    Ties keep the author whose story was read most recently first.
    """
    counts = Counter()
    first_seen = {}
    for index, story in enumerate(recent):
        if not story.author_id:
            continue
        counts[story.author_id] += 1
        first_seen.setdefault(story.author_id, index)
    return [
        author_id
        for author_id, _ in sorted(
            counts.items(),
            key=lambda item: (-item[1], first_seen[item[0]], item[0]),
        )
    ]


def _personalized_hero_stories(recent, ids_only=False):
    """The five strongest category matches for the hero.

    Already-read stories are left out. If the matching categories are too thin,
    the remainder is filled with the newest unread stories so the hero still
    has its five slots.

    ``ids_only=True`` returns just the story ids, picked by the exact same
    rules, so the feed can leave the hero stories out without a second copy
    of the selection logic that could drift from this one.
    """
    read_ids = [story.id for story in recent]
    categories = _personalized_category_order(recent)
    if not categories:
        return []

    #   The ids-only path skips the card queryset: its prefetch cannot be
    #   combined with values_list, and ids need no author or profile joins.
    base = Blog.objects.all if ids_only else _home_blog_queryset
    category_rank = {category: index for index, category in enumerate(categories)}
    ranked = (
        base()
        .filter(category__in=categories)
        .exclude(id__in=read_ids)
        .annotate(
            category_priority=Case(
                *[When(category=category, then=index) for category, index in category_rank.items()],
                default=len(categories),
                output_field=IntegerField(),
            )
        )
        .order_by("category_priority", "-date_created", "-pk")[:FEATURED_COUNT]
    )
    stories = list(ranked.values_list("id", flat=True)) if ids_only else list(ranked)
    if len(stories) < FEATURED_COUNT:
        picked_ids = stories if ids_only else [story.id for story in stories]
        seen = read_ids + picked_ids
        filler = (
            base()
            .exclude(id__in=seen)
            .order_by("-date_created", "-pk")[: FEATURED_COUNT - len(stories)]
        )
        stories.extend(filler.values_list("id", flat=True) if ids_only else filler)
    return stories


def _personalized_feed_queryset(user, recent):
    """All stories in one ranked stream for the infinite feed.

    Rank order: category match, same author, followed author, then everything
    else. A story the reader already opened is deliberately returned only in
    the last "general" tier; the personalized tiers must never re-offer it.
    """
    read_ids = [story.id for story in recent]
    #   The hero already shows these stories under "Picked for you", so the
    #   feed below it must never offer them a second time.
    hero_ids = _personalized_hero_stories(recent, ids_only=True)
    categories = _personalized_category_order(recent)
    author_ids = _personalized_author_order(recent)
    followed_ids = list(
        AuthorFollow.objects.filter(follower=user).values_list("author_id", flat=True)
    )

    tier_whens = []
    if read_ids:
        tier_whens.append(When(id__in=read_ids, then=3))
    if categories:
        tier_whens.extend(When(category=category, then=0) for category in categories)
    if author_ids:
        tier_whens.extend(When(author_id=author_id, then=1) for author_id in author_ids)
    if followed_ids:
        tier_whens.append(When(author_id__in=followed_ids, then=2))

    rank_whens = []
    if categories:
        rank_whens.extend(
            When(category=category, then=index)
            for index, category in enumerate(categories)
        )
    if author_ids:
        rank_whens.extend(
            When(author_id=author_id, then=index)
            for index, author_id in enumerate(author_ids)
        )

    tier = Case(*tier_whens, default=3, output_field=IntegerField())
    rank = Case(*rank_whens, default=0, output_field=IntegerField())

    feed = _home_blog_queryset()
    if hero_ids:
        feed = feed.exclude(id__in=hero_ids)
    return feed.annotate(personalized_tier=tier, personalized_rank=rank).order_by(
        "personalized_tier", "personalized_rank", "-date_created", "-pk"
    )


def _personalized_author_name(author, profile):
    if profile and profile.full_name.strip():
        return profile.full_name.strip()
    local = (author.email or "").split("@")[0]
    return local.title() if local else "Author"


def _personalized_authors(user, recent):
    """Up to five authors from the last five reads, ready for the follow cards."""
    ranked_ids = [
        author_id
        for author_id in _personalized_author_order(recent)
        if author_id != user.pk
    ]
    if not ranked_ids:
        return []

    authors = {
        author.pk: author
        for author in Auth.objects.filter(pk__in=ranked_ids, is_active=True)
        .select_related("staffprofile")
        .only("id", "email", "profile_img", "staffprofile__full_name", "staffprofile__slug")
    }
    followed_ids = set(
        AuthorFollow.objects.filter(follower=user).values_list("author_id", flat=True)
    )

    items = []
    for author_id in ranked_ids:
        author = authors.get(author_id)
        if author is None:
            continue
        try:
            profile = author.staffprofile
        except StaffProfile.DoesNotExist:
            profile = None
        if profile is None or not profile.slug:
            continue
        name = _personalized_author_name(author, profile)
        items.append(
            {
                "author_id": author.pk,
                "name": name,
                "initial": (name[:1] or "A").upper(),
                "image": author.profile_img or "",
                "portfolio_url": reverse("staff:portfolio", args=[profile.slug]),
                "follow_url": reverse("staff:author_follow", args=[author.pk]),
                "following": author.pk in followed_ids,
            }
        )
        if len(items) >= PERSONALIZED_AUTHOR_LIMIT:
            break
    return items


class PersonalizedView(View):
    """The uncached reader feed shell.

    Only the shell is rendered here. The hero, last reads, feed and author block
    each load from their own no-store GET so the first paint is not blocked by
    personalization queries.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return _no_store_response(
                render(
                    request,
                    "HOME/personalized_guest.html",
                    {
                        "canonical_url": f"{About.domain.rstrip('/')}{reverse('home:personalized')}",
                        "personalized_url": reverse("home:personalized"),
                    },
                )
            )

        #   One cache write per page load; /health moves it to the database.
        record_personalized_visit(request.user)

        context = {
            "canonical_url": f"{About.domain.rstrip('/')}{reverse('home:personalized')}",
            "announcement_items": _announcement_items(),
            "teaser_items": _teaser_items(),
            "personalized_hero_url": reverse("home:personalized_hero"),
            "personalized_last_reads_url": reverse("home:personalized_last_reads"),
            "personalized_feed_url": reverse("home:personalized_feed"),
            "personalized_authors_url": reverse("home:personalized_authors"),
            "personalized_separator_text": PERSONALIZED_SEPARATOR_TEXT,
        }
        return _no_store_response(render(request, "HOME/personalized.html", context))


class PersonalizedHeroView(View):
    """Top five recommendation slides for the personalized hero."""

    def get(self, request):
        if not request.user.is_authenticated:
            return _no_store_response(
                JsonResponse({"detail": "Sign in to personalize your reading."}, status=401)
            )

        recent = _continue_recent_stories(request.user)
        if len(recent) < PERSONALIZED_RECENT_COUNT:
            response = render(
                request,
                "HOME/partials/personalized/not_enough.html",
                {"message": PERSONALIZED_HERO_NOT_ENOUGH, "read_count": len(recent)},
            )
            response["X-Personalized-Not-Enough"] = "1"
            response["X-Personalized-Read-Count"] = str(len(recent))
            return _no_store_response(response)

        response = render(
            request,
            "HOME/partials/personalized/hero_items.html",
            {
                "featured_posts": _personalized_hero_stories(recent),
                "saved_ids": _bookmarked_ids(request.user),
            },
        )
        return _no_store_response(response)


class PersonalizedLastReadsView(View):
    """The actual last five distinct stories, newest read first."""

    def get(self, request):
        if not request.user.is_authenticated:
            return _no_store_response(
                JsonResponse({"detail": "Sign in to personalize your reading."}, status=401)
            )

        recent = _continue_recent_stories(request.user)
        if len(recent) < PERSONALIZED_RECENT_COUNT:
            response = render(
                request,
                "HOME/partials/personalized/not_enough.html",
                {
                    "message": PERSONALIZED_NOT_ENOUGH_TEMPLATE.format(count=len(recent)),
                    "read_count": len(recent),
                },
            )
            response["X-Personalized-Not-Enough"] = "1"
            response["X-Personalized-Read-Count"] = str(len(recent))
            return _no_store_response(response)

        return _no_store_response(
            render(
                request,
                "HOME/partials/personalized/last_reads.html",
                {"recent_stories": recent},
            )
        )


class PersonalizedFeedView(View):
    """One six-story slice of the uncached personalized feed."""

    def get(self, request):
        if not request.user.is_authenticated:
            return _no_store_response(
                JsonResponse({"detail": "Sign in to personalize your reading."}, status=401)
            )

        recent = _continue_recent_stories(request.user)
        if len(recent) < PERSONALIZED_RECENT_COUNT:
            response = render(
                request,
                "HOME/partials/personalized/not_enough.html",
                {"message": PERSONALIZED_HERO_NOT_ENOUGH, "read_count": len(recent)},
            )
            response["X-Personalized-Not-Enough"] = "1"
            response["X-Personalized-Read-Count"] = str(len(recent))
            response["X-Personalized-Next-Page"] = ""
            return _no_store_response(response)

        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        queryset = _personalized_feed_queryset(request.user, recent)[
            :PERSONALIZED_FEED_MAX_STORIES
        ]
        paginator = Paginator(queryset, PERSONALIZED_FEED_PAGE_SIZE)

        if page_number > paginator.num_pages:
            response = render(
                request,
                "HOME/partials/personalized/feed_items.html",
                {"feed_items": []},
            )
            response["X-Personalized-Next-Page"] = ""
            return _no_store_response(response)

        page = paginator.page(page_number)
        response = render(
            request,
            "HOME/partials/personalized/feed_items.html",
            {
                "feed_items": page.object_list,
                "is_first_page": page_number == 1,
                "saved_ids": _bookmarked_ids(request.user),
            },
        )
        response["X-Personalized-Next-Page"] = (
            page.next_page_number() if page.has_next() else ""
        )
        return _no_store_response(response)


class PersonalizedAuthorsView(View):
    """The once-only "Your most read authors" block."""

    def get(self, request):
        if not request.user.is_authenticated:
            return _no_store_response(
                JsonResponse({"detail": "Sign in to personalize your reading."}, status=401)
            )

        recent = _continue_recent_stories(request.user)
        if len(recent) < PERSONALIZED_RECENT_COUNT:
            response = render(
                request,
                "HOME/partials/personalized/not_enough.html",
                {"message": PERSONALIZED_HERO_NOT_ENOUGH, "read_count": len(recent)},
            )
            response["X-Personalized-Not-Enough"] = "1"
            response["X-Personalized-Read-Count"] = str(len(recent))
            return _no_store_response(response)

        return _no_store_response(
            render(
                request,
                "HOME/partials/personalized/authors.html",
                {"authors": _personalized_authors(request.user, recent)},
            )
        )


def _redirect_legacy_filter(request, query, category):
    """Permanently move an old home `?q=`/`?category=` URL onto its new home.

    Search results now live at /search/ (the query is kept so the result set is
    its own indexable page) and each category lives at /category/<slog>/.
    """
    if category:
        target = reverse("home:category", args=[slugify(category)])
    else:
        target = reverse("home:search")
    params = {}
    if query:
        params["q"] = query
    raw_page = request.GET.get("page")
    if raw_page:
        params["page"] = raw_page
    if params:
        target = f"{target}?{urlencode(params)}"
    return redirect(target, permanent=True)


def _category_slug_lookup():
    """Map a category URL slug back to the stored category name.

    Built from the cached choices plus any legacy category that only exists on
    older stories, so a category page never 404s for a value the site still
    shows on its cards.
    """
    names = [name for name, _ in get_category_choices()]
    for value in Blog.objects.values_list("category", flat=True).distinct():
        if value and value not in names:
            names.append(value)
    return {slugify(name): name for name in names}


class SearchView(View):
    """Indexable search results page at /search/?q=... .

    The query string is part of the page identity here (a search is a search,
    not a permanent content category), so it is kept in the canonical URL
    instead of being folded back onto "/".
    """

    SCOPE_HEADLINE = "headline"
    SCOPE_CONTENT = "content"
    SCOPE_ALL = "all"
    SCOPE_CHOICES = {
        SCOPE_HEADLINE: "Headline",
        SCOPE_CONTENT: "Content",
    }
    SORT_NEWEST = "newest"
    SORT_OLDEST = "oldest"
    SORT_CHOICES = {
        SORT_NEWEST: "Newest",
        SORT_OLDEST: "Oldest",
    }

    def get(self, request):
        query = request.GET.get("q", "").strip()
        raw_scopes = [s.strip().lower() for s in request.GET.getlist("scope") if s.strip()]
        # Backward compat: scope=all means headline + content.
        if self.SCOPE_ALL in raw_scopes:
            raw_scopes = [self.SCOPE_HEADLINE, self.SCOPE_CONTENT]
        selected_scopes = [s for s in (self.SCOPE_HEADLINE, self.SCOPE_CONTENT) if s in raw_scopes]
        if not selected_scopes:
            # Also accept a single legacy/empty value.
            single = (request.GET.get("scope") or "").strip().lower()
            if single == self.SCOPE_ALL:
                selected_scopes = [self.SCOPE_HEADLINE, self.SCOPE_CONTENT]
            elif single in (self.SCOPE_HEADLINE, self.SCOPE_CONTENT):
                selected_scopes = [single]
            else:
                selected_scopes = [self.SCOPE_HEADLINE]

        if set(selected_scopes) == {self.SCOPE_HEADLINE, self.SCOPE_CONTENT}:
            scope = self.SCOPE_ALL
        elif self.SCOPE_CONTENT in selected_scopes:
            scope = self.SCOPE_CONTENT
        else:
            scope = self.SCOPE_HEADLINE

        sort = (request.GET.get("sort") or self.SORT_NEWEST).strip().lower()
        if sort not in self.SORT_CHOICES:
            sort = self.SORT_NEWEST
        page_number = _resolve_page_number(request.GET.get("page"), default=1)

        base_qs = _home_blog_queryset()
        if query:
            if scope == self.SCOPE_CONTENT:
                base_qs = base_qs.filter(content__icontains=query)
            elif scope == self.SCOPE_ALL:
                base_qs = base_qs.filter(Q(heading__icontains=query) | Q(content__icontains=query))
            else:
                base_qs = base_qs.filter(heading__icontains=query)
        else:
            base_qs = base_qs.none()

        if sort == self.SORT_OLDEST:
            base_qs = base_qs.order_by("date_created", "pk")

        paginator = Paginator(base_qs, 5)
        if page_number > paginator.num_pages and paginator.num_pages:
            raise Http404("Page not found.")
        page = paginator.get_page(page_number)

        canonical_url = f"{About.domain.rstrip('/')}{reverse('home:search')}"
        if query:
            canonical_url = f"{canonical_url}?{urlencode({'q': query})}"

        project = About.project_name
        if query:
            meta_description = f'Search results for "{query}" across {project} news, reports and updates, with a strong focus on Nigeria and Africa.'
        else:
            meta_description = f"Search {project} news, reports and updates. Type a keyword to find the education, university and policy stories that matter to you."

        headline_ticker_text = " * ".join(
            post.heading for post in page.object_list if getattr(post, "heading", "")
        )

        continue_popup_enabled = bool(
            getattr(settings, "CONTINUE_POPUP_ENABLED_ON_HOME", False)
        )
        continue_popup = (
            _continue_popup_context(request.user) if continue_popup_enabled else {}
        )

        context = {
            "query": query,
            "search_scope": scope,
            "search_scope_choices": self.SCOPE_CHOICES,
            "selected_scopes": selected_scopes,
            "sort": sort,
            "sort_choices": self.SORT_CHOICES,
            "is_filtered": bool(query),
            "canonical_url": canonical_url,
            "meta_description": meta_description,
            "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
            "headline_ticker_text": headline_ticker_text,
            "announcement_items": _announcement_items(),
            "teaser_items": _teaser_items(),
            "categories": get_category_choices(),
            "continue_popup_enabled": continue_popup_enabled,
            **_page_context(page, request.user),
            **continue_popup,
        }
        if request.headers.get("HX-Request"):
            return render(request, "HOME/partials/search_ajax.html", context)
        return render(request, "HOME/search.html", context)


class CategoryView(View):
    """Permanent, indexable landing page for one news category.

    Served at /category/<category-slog>/ (the slug of the category name) so a
    category is a stable subpath search engines can discover and index, rather
    than a query parameter on the home page.
    """

    def get(self, request, slug):
        value = _category_slug_lookup().get(slug)
        if not value:
            raise Http404("Category not found.")

        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        sort = (request.GET.get("sort") or "latest").strip().lower()
        if sort not in {"latest", "oldest"}:
            sort = "latest"

        base_qs = _home_blog_queryset().filter(category=value)
        if sort == "oldest":
            base_qs = base_qs.order_by("date_created", "pk")

        # Featured stories for the hero carousel (default page 1 view only) so the
        # category opens like a landing page. Excluded from the grid to avoid repeats.
        featured = []
        grid_qs = base_qs
        if page_number == 1 and sort == "latest":
            featured = list(base_qs[:FEATURED_COUNT])
            featured_ids = {post.id for post in featured}
            if featured_ids:
                grid_qs = base_qs.exclude(id__in=featured_ids)

        paginator = Paginator(grid_qs, PAGE_SIZE)
        if page_number > paginator.num_pages and paginator.num_pages:
            raise Http404("Page not found.")
        page = paginator.get_page(page_number)

        total_count = paginator.count + len(featured)

        label = value.title()
        canonical_url = f"{About.domain.rstrip('/')}{reverse('home:category', args=[slug])}"

        # Headline ticker is tailored to this category (its own stories only).
        headline_ticker_text = " * ".join(
            post.heading for post in list(featured) + list(page.object_list) if post.heading
        )

        continue_popup_enabled = bool(
            getattr(settings, "CONTINUE_POPUP_ENABLED_ON_HOME", False)
        )
        continue_popup = (
            _continue_popup_context(request.user) if continue_popup_enabled else {}
        )

        context = {
            "active_category": value,
            "category_label": label,
            "category_slug": slug,
            "is_filtered": True,
            "canonical_url": canonical_url,
            "meta_description": f"Latest {label} news and updates from {About.project_name}: verified reporting with a strong focus on Nigeria and Africa.",
            "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
            "featured_posts": featured,
            "headline_ticker_text": headline_ticker_text,
            "announcement_items": _announcement_items(),
            "teaser_items": _teaser_items(),
            "categories": get_category_choices(),
            "sort": sort,
            "total_count": total_count,
            "continue_popup_enabled": continue_popup_enabled,
            **_page_context(page, request.user),
            **continue_popup,
        }
        return render(request, "HOME/category.html", context)


class BookmarkView(View):
    """toggles a bookmark for the logged in user. Always
    returns a JSON body with a `detail` key, status code carries the meaning."""

    def post(self, request, blog_id):
        if not request.user.is_authenticated:
            return _response({"detail": "Sign in to save stories."}, status=401)

        try:
            blog = Blog.objects.get(pk=blog_id)
        except Blog.DoesNotExist:
            return _response({"detail": "Story not found."}, status=404)

        existing = Bookmark.objects.filter(user=request.user, blog=blog).first()
        if existing:
            remaining_time, is_limited = is_rate_limited(request, 2, 2, True)
            if is_limited:
                unit = "second" if remaining_time == 1 else "seconds"
                return _response(
                    {"detail": f"Too frequent bookmark removals. Try again in {remaining_time} {unit}."},
                    status=429,
                )
            existing.delete()
            return _response({"detail": "Removed from bookmarks.", "bookmarked": False, "bookmark_count": blog.bookmarked_by.count()}, status=200)

        Bookmark.objects.create(user=request.user, blog=blog)
        return _response({"detail": "Saved to bookmarks.", "bookmarked": True, "bookmark_count": blog.bookmarked_by.count()}, status=201)


def _toc_mode_from_post(request):
    """Read Blog.toc_mode off the editor's POST. The editor sends one of the
    Blog.TOC_* integers; anything missing, non-numeric or out of range falls
    back to TOC_OFF, so a tampered or stale form can never store a mode the
    reader-side branch in BLOG.views.enhance_story_body does not understand."""
    raw = (request.POST.get("toc_mode") or "").strip()
    try:
        mode = int(raw)
    except (TypeError, ValueError):
        return Blog.TOC_OFF
    if mode in dict(Blog.TOC_MODE_CHOICES):
        return mode
    return Blog.TOC_OFF


class AddNewsView(View):
    """Staff only two pane story editor. GET serves the split loading page,
    POST validates and publishes the story."""

    def dispatch(self, request, *args, **kwargs):
        if not staff_only(request.user):
            if request.headers.get("X-Requested-With") == "XMLHttpRequest":
                # The editor publishes by fetch. A redirect to the login page
                # would be followed silently, so the browser would hand the
                # script the login page's HTML with a 200 and it would look
                # like a successful publish. Answer the request itself with a
                # status the script can recognise instead.
                return _response(
                    {"detail": "You are not signed in. Refresh the page and sign in again to publish."},
                    status=401,
                )
            messages.info(request, "Sign in to open the editor.")
            url = reverse("auth:login") + "?" + urlencode({"to": "/add-news"})
            return redirect(url)
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        #   The "send the newsletter?" placard in the editor asks the author
        #   about a real number: how many readers a new-story alert in each
        #   category would actually reach right now. Computed from the same
        #   query the sender uses (SERVICE_INTERNAL.email_batch), so the
        #   question and the send can never disagree.
        # Get the author staff name here
        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/add_news.html",
            {"news_alert_counts": new_story_alert_counts_for(request.user)},
        )

    def post(self, request):
        heading = (request.POST.get("heading") or "").strip()
        image_url = (request.POST.get("image_1") or "").strip()
        image_file = request.FILES.get("image_file")
        image_quality = (request.POST.get("image_quality") or ImageQuality.MEDIUM).strip().lower()
        image_info = (request.POST.get("image_info") or "").strip()
        category = (request.POST.get("category") or "").strip().upper()
        content = (request.POST.get("content") or "").strip()

        if not heading:
            return _response({"detail": "The heading cannot be empty."}, status=400)
        if len(heading) > 100:
            return _response({"detail": "The heading is limited to 100 characters."}, status=400)
        if category not in {value for value, _ in get_category_choices()}:
            return _response({"detail": "Select a valid category."}, status=400)
        if not content:
            return _response({"detail": "The story content cannot be empty."}, status=400)

        #   AUTHOR WRITING RULES (SERVICE_INTERNAL.story_validation). Runs on the
        #   server, BEFORE any image is sent to cloudinary or anything is saved,
        #   so a hand built request cannot skip it. `content` is only inspected,
        #   never changed, so the author's markdown is stored exactly as typed.
        #     errors   -> hard block (400), the author must fix them
        #     warnings -> 409 "needs_confirmation": the author is told why and
        #                 chooses Post anyway (resend with confirm_warnings=1)
        #                 or Go back and edit
        validation = validate_story(heading, content)
        if validation["errors"]:
            return _response(
                {
                    "detail": first_error_message(validation),
                    "errors": validation["errors"],
                    "warnings": validation["warnings"],
                    "blocked": True,
                },
                status=400,
            )
        confirmed = (request.POST.get("confirm_warnings") or "").strip().lower() in {"1", "true", "yes"}
        if validation["warnings"] and not confirmed:
            return _response(
                {
                    "detail": "Please review these writing notes before this story is posted.",
                    "warnings": validation["warnings"],
                    "needs_confirmation": True,
                },
                status=409,
            )

        #   AN UPLOADED FILE ALWAYS WINS OVER A PASTED URL. Nothing is sent
        #   to cloudinary until this line, i.e. not while the staff member
        #   is still typing/previewing, only once they publish.
        image_public_id = ""
        if image_file:
            try:
                uploaded_image = upload_news_image(image_file, quality=image_quality)
            except ImageUploadError as exc:
                return _response({"detail": str(exc)}, status=400)
            image_url = uploaded_image["secure_url"]
            #   SAVED ONTO THE ROW BELOW SO A FUTURE "EDIT STORY" UPLOAD CAN
            #   PASS THIS BACK INTO upload_news_image(public_id=...) AND
            #   OVERWRITE THIS EXACT ASSET IN PLACE INSTEAD OF LEAVING IT AS
            #   AN ORPHAN WHILE A NEW ONE GETS CREATED FOR THE REPLACEMENT.
            image_public_id = uploaded_image["public_id"]
        elif image_url:
            validator = URLValidator(schemes=["http", "https"])
            try:
                validator(image_url)
            except ValidationError:
                return _response({"detail": "The image link must be a valid http or https URL."}, status=400)
            if _image_link_is_unsafe(image_url):
                return _response({"detail": IMAGE_LINK_UNSAFE_MESSAGE}, status=400)

        #   THE SAME AUTHOR CANNOT PUBLISH THE SAME HEADING INTO THE SAME
        #   CATEGORY TWICE (mirrors the database constraint on Blog)
        if Blog.objects.filter(author=request.user, category=category, heading__iexact=heading).exists():
            return _response(
                {"detail": "You already have a story with this exact heading in this category. Edit the heading or choose a different category."},
                status=400,
            )

        try:
            toc_mode = _toc_mode_from_post(request)

            blog_data = dict(
                author=request.user,
                heading=heading,
                image_1=image_url or None,
                image_public_id=image_public_id,
                category=category,
                content=content,
                toc_mode=toc_mode,
            )
            if image_info:
                blog_data["image_info"] = image_info
            blog = Blog.objects.create(**blog_data)
        except IntegrityError:
            return _response(
                {"detail": "You already have a story with this exact heading in this category. Edit the heading or choose a different category."},
                status=400,
            )

        story_url = f"{About.domain.rstrip('/')}{reverse('blog:story_detail', args=[blog.slug])}"
        #   TELL BING/INDEXNOW RIGHT AWAY THAT THIS ONE STORY EXISTS, instead
        #   of waiting for their crawler to stumble on it later -- see
        #   SERVICE_INTERNAL.indexnow.ping_indexnow. Fire-and-forget: this
        #   can never fail the publish itself.
        ping_indexnow(story_url)
        #   Drop the cached featured head so the new story shows immediately.
        #   (BLOG.signals already clears the same key on every Blog save; this
        #   is the explicit belt-and-braces for the publish path.)
        invalidate_cache(HOME_BLOGS_CACHE_KEY)
        #   The rendered anonymous homepage is a second cache layer; clear it
        #   here as well so the publish path never waits for a signal callback.
        invalidate_cache(HOME_PAGE_HTML_CACHE_KEY)
        #   NEW NEWS ALERT, NOW OPT IN: the author is asked twice in the editor
        #   (see add-news-editor.js) and only an explicit `newsletter=1` on the
        #   POST sends it. Email every user who has news alerts on and follows
        #   this author, plus users who follow nobody at all. Dispatched on the
        #   background email pool so the publish never waits on Resend, and a
        #   pure info_logger print in DEBUG mode (nothing is ever sent) -- see
        #   SERVICE_INTERNAL.email_batch._try_send_new_story_batch_email.
        newsletter = (request.POST.get("newsletter") or "").strip().lower() in {"1", "true", "yes"}
        if newsletter:
            _try_send_new_story_batch_email(blog)
        return _response(
            {
                "detail": "Story published.",
                "story_url": reverse("blog:story_detail", args=[blog.slug]),
                "id": blog.pk,
                "newsletter_sent": newsletter,
            },
            status=201,
        )


class EditNewsView(View):
    """Staff only. Re-opens one of the signed in author's OWN published stories
    in the same two pane editor as AddNewsView, prefilled, and saves it back in
    place. Reached from the "Published stories" list on the profile page.

    WHAT CAN CHANGE: the banner (a pasted image link or an uploaded file, plus
    its one line caption `image_info`), the `category` and the `content`.

    THE HEADING CAN NEVER CHANGE. It is not read from the request at all, and it
    is left out of `update_fields` when saving, so even a hand built POST that
    carries a `heading` cannot touch it (see the long note on `Blog.heading`:
    the public URL slug is built from it once and must keep describing the
    story).

    An edit that changes nothing is not saved, so `last_edited` (and with it
    the "this post was last updated ..." notice readers see on the story page)
    only moves when something really changed. A real change made within
    EDIT_GRACE_MINUTES of publishing (a typo fix) is saved too, but it keeps the
    clock put: the story is still being finished, not updated.
    """

    def dispatch(self, request, *args, **kwargs):
        is_ajax = request.headers.get("X-Requested-With") == "XMLHttpRequest"
        if not request.user.is_authenticated:
            if is_ajax:
                return JsonResponse({"detail": "Sign in to edit a story."}, status=401)
            return redirect("home:profile")
        if not staff_only(request.user):
            if is_ajax:
                return JsonResponse(
                    {"detail": "Staff access is required to edit a story."},
                    status=403,
                )
            return redirect("home:profile")
        return super().dispatch(request, *args, **kwargs)

    @staticmethod
    def _own_story(request, blog_id):
        return Blog.objects.filter(pk=blog_id, author=request.user).first()

    def get(self, request, blog_id):
        blog = self._own_story(request, blog_id)
        if blog is None:
            messages.error(request, "Story not found. You can only edit stories you published.")
            return redirect("home:profile")

        #   STORIES PUBLISHED UNDER A CATEGORY THAT NO LONGER EXISTS (removed
        #   from PANEL, or never seeded, e.g. SECURITY). Without this the <select> would have no option for
        #   the story's real category and the browser would silently fall back to
        #   another one on save.
        current_categories = {value for value, _ in get_category_choices()}
        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/edit_news.html",
            {
                "blog": blog,
                "legacy_category": blog.category if blog.category not in current_categories else "",
            },
        )

    def post(self, request, blog_id):
        blog = self._own_story(request, blog_id)
        if blog is None:
            return _response({"detail": "Story not found."}, status=404)

        #   NOTE: `heading` is deliberately never read from request.POST.
        image_url = (request.POST.get("image_1") or "").strip()
        image_file = request.FILES.get("image_file")
        image_quality = (request.POST.get("image_quality") or ImageQuality.MEDIUM).strip().lower()
        default_image_info = Blog._meta.get_field("image_info").default
        image_info = (request.POST.get("image_info") or "").strip() or default_image_info
        category = (request.POST.get("category") or "").strip().upper()
        content = (request.POST.get("content") or "").strip()
        toc_mode = _toc_mode_from_post(request)

        allowed_categories = {value for value, _ in get_category_choices()} | {blog.category}
        if category not in allowed_categories:
            return _response({"detail": "Select a valid category."}, status=400)
        if not content:
            return _response({"detail": "The story content cannot be empty."}, status=400)
        if len(image_info) > Blog._meta.get_field("image_info").max_length:
            return _response({"detail": "The image description is limited to 100 characters."}, status=400)

        new_image_url = blog.image_1
        new_public_id = blog.image_public_id

        if not image_file:
            if image_url:
                validator = URLValidator(schemes=["http", "https"])
                try:
                    validator(image_url)
                except ValidationError:
                    return _response({"detail": "The image link must be a valid http or https URL."}, status=400)
                if len(image_url) > Blog._meta.get_field("image_1").max_length:
                    return _response({"detail": "The image link is too long."}, status=400)
                if _image_link_is_unsafe(image_url):
                    return _response({"detail": IMAGE_LINK_UNSAFE_MESSAGE}, status=400)
                #   THE BOX IS PREFILLED WITH THE CURRENT BANNER LINK, SO THE
                #   SAME VALUE COMING BACK MEANS "LEAVE THE BANNER ALONE"
                #   (this also keeps the Cloudinary public id of an uploaded one).
                if image_url != (blog.image_1 or ""):
                    new_image_url = image_url
                    new_public_id = ""
            else:
                #   BOX CLEARED AND NO FILE PICKED: THE BANNER IS REMOVED
                new_image_url = None
                new_public_id = ""

        #   THE SAME AUTHOR CANNOT HOLD THE SAME HEADING TWICE IN ONE CATEGORY
        #   (mirrors the database constraint), so moving a story into another
        #   category can collide with a sibling story. Checked BEFORE anything is
        #   sent to Cloudinary so a refused edit never leaves a new picture behind.
        if (
            category != blog.category
            and Blog.objects.filter(author=request.user, category=category, heading__iexact=blog.heading)
            .exclude(pk=blog.pk)
            .exists()
        ):
            return _response(
                {"detail": "You already have a story with this exact heading in that category. Choose a different category."},
                status=400,
            )

        story_path = reverse("blog:story_detail", args=[blog.slug])

        def normalised(text):
            return (text or "").replace("\r\n", "\n").replace("\r", "\n").strip()

        #   WHAT KIND OF EDIT IS THIS? A "content" edit (category or body) is a
        #   real update and moves the public "last updated" clock. A "banner"
        #   edit (the picture, its Cloudinary id or the caption under it) is
        #   cosmetic and must NOT move that clock, so swapping a picture no
        #   longer tells readers (and search engines) the story was updated.
        changed_content = bool(
            category != blog.category
            or normalised(content) != normalised(blog.content)
        )
        changed_banner = bool(
            image_file
            or (new_image_url or "") != (blog.image_1 or "")
            or new_public_id != blog.image_public_id
            or image_info != blog.image_info
        )
        changed_toc = bool(toc_mode != blog.toc_mode)
        if not (changed_content or changed_banner or changed_toc):
            return _response({"detail": "No changes to save.", "changed": False, "story_url": story_path, "id": blog.pk}, status=200)

        #   AN UPLOADED FILE ALWAYS WINS OVER A PASTED URL, same rule as Add.
        #   Passing the story's existing `image_public_id` makes Cloudinary
        #   overwrite that same asset instead of orphaning it (see
        #   SERVICE_INTERNAL.images.upload_news_image). A story whose banner was
        #   a pasted link has no id yet, so it gets a fresh one that is saved.
        if image_file:
            try:
                uploaded_image = upload_news_image(
                    image_file,
                    quality=image_quality,
                    public_id=blog.image_public_id or None,
                )
            except ImageUploadError as exc:
                return _response({"detail": str(exc)}, status=400)
            new_image_url = uploaded_image["secure_url"]
            new_public_id = uploaded_image["public_id"]
        #   Reminder of where the banner pointed before this save, so an asset
        #   we are about to orphan can be released after the row is updated.
        previous_public_id = blog.image_public_id

        blog.image_1 = new_image_url
        blog.image_public_id = new_public_id
        blog.image_info = image_info
        blog.category = category
        blog.content = content
        blog.toc_mode = toc_mode

        #   update_fields, not a bare save(): a full save would write back the
        #   `views` / `likes` this request loaded and wipe any that came in while
        #   the author was editing. "heading" is intentionally absent from the
        #   list.
        #
        #   "last_edited" and "last_updated" are only listed when the CATEGORY
        #   or the BODY changed. A banner only save (new picture, new caption)
        #   is cosmetic, so it leaves both untouched: the reader facing "last
        #   updated" notice stays put and the sitemap lastmod / dateModified
        #   JSON-LD do not move for a swapped picture. The table of contents
        #   dropdown works the same way: picking a new level (or turning the list
        #   off) is saved (the story page must render it) but it is a display
        #   choice, never an edit, so the last-published clock stays put.
        #
        #   A category or body change made within EDIT_GRACE_MINUTES of publishing
        #   is the same story being finished, not updated, so it keeps both clocks
        #   put as well: the save happens, only the public dates do not move.
        update_fields = ["image_1", "image_public_id", "image_info", "category", "content", "toc_mode"]
        if changed_content:
            now = timezone.now()
            inside_grace = bool(blog.date_created) and (now - blog.date_created) < timedelta(minutes=EDIT_GRACE_MINUTES)
            if not inside_grace:
                blog.last_edited = now
                update_fields += ["last_edited", "last_updated"]
        try:
            blog.save(update_fields=update_fields)
        except IntegrityError:
            return _response(
                {"detail": "You already have a story with this exact heading in that category. Choose a different category."},
                status=400,
            )

        #   IF THE BANNER MOVED FROM OUR OWN UPLOAD TO A PASTED LINK (or was
        #   cleared), the old Cloudinary asset is now unreferenced, so release
        #   it (best effort; an asset another story still shares is kept). An
        #   upload overwrites the same public id in place, so there is nothing
        #   to release in that case.
        if previous_public_id and previous_public_id != new_public_id:
            _release_story_image(previous_public_id)

        #   TELL BING/INDEXNOW THE PAGE CHANGED, same fire-and-forget ping Add uses
        ping_indexnow(f"{About.domain.rstrip('/')}{story_path}")

        #   Clear the cached story page so the table of contents (and any other
        #   changes) show immediately, even if the original cache was written
        #   before this save.
        try:
            invalidate_cache(f"blog-{blog.slug}")
        except Exception:
            pass

        return _response(
            {"detail": "Story updated.", "changed": True, "story_url": story_path, "id": blog.pk},
            status=200,
        )


class AuthorHandbookView(View):
    """Staff only author handbook.

    One page holds the whole thing at once: the publishing manual, the do's
    and don'ts, and the guidelines for using AI. It follows the same access
    rule as the editor itself (is_staff), so a member can never open it.
    """

    def dispatch(self, request, *args, **kwargs):
        if not staff_only(request.user):
            messages.error(request, "Sorry, The author handbook is for AUTHOR ONLY.")
            return redirect("auth:login")
        return super().dispatch(request, *args, **kwargs)

    def get(self, request):
        return render(request, "HOME/author_handbook.html")


class NewsletterSubscribeView(View):
    """Footer newsletter signup. The email becomes a real account with a fixed
    dev only starter password and the newsletter flag switched on. The visitor
    is never logged in: they only opted into the newsletter, and the starter
    password exists so no account is passwordless.
"""
    # REMINDER Never reveal this password to outsider as it can be a potential break in
    STARTER_PASSWORD = "newuser"

    def post(self, request):
        remaining_time, is_limited = is_rate_limited(request, 10, 2)
        if is_limited:
            unit = "second" if remaining_time == 1 else "seconds"
            return _response({"detail": f"Too many requests. Try again in {remaining_time} {unit}."}, status=429)

        email = request.POST.get("email", '').strip()

        if not email or "@" not in email:
            return _response({"detail": "Invalid email address."}, status=400)

        user_model = get_user_model()
        existing = user_model.objects.filter(email__iexact=email).first()
        if existing is not None:
            if not existing.send_newsletter:
                existing.send_newsletter = True
                existing.save(update_fields=["send_newsletter"])
                _try_send_newsletter_subscribe_email(email)
                return _response({"detail": "News alerts are back on for you."}, status=200)
            return _response({"detail": "You are already a member. News alerts are on."}, status=200)

        user_model.objects.create_user(email=email, password=self.STARTER_PASSWORD, send_newsletter=True)
        info_logger( msg = f"NEWSLETTER SIGNUP: {email} subscribed, account created")
        _try_send_newsletter_subscribe_email(email)
        return _response({"detail": "Welcome & Thank You."}, status=201)


class AboutView(View):
    """Public about page: what we cover, how we report, and who writes it.

    Everything on the page is reused from the editable config and existing
    pages (editorial team, privacy policy, archive), so no newsroom detail is
    invented for it.
    """

    def get(self, request):
        return render(request, "HOME/about.html", {"latest_posts": latest_stories_for_404(3)})


class ServicesView(View):
    """Indexable placeholder for the planned educational services section."""

    def get(self, request):
        return render(request, "HOME/services.html")


class PrivacyPolicyView(View):
    def get(self, request):
        """TODO: Create a Quick Navigation for users istead of just header and contents in the privacy_policy.html file"""
        return render(request, "HOME/privacy_policy.html")


PROMOTE_PLANS = (
    {
        "slug": "regular",
        "name": "Regular",
        "price": "255",
        "summary": "A straightforward image advert in our news rotation.",
        "features": (
            "One image advert in our news rotation",
            "Priced in 7-day weeks",
            "We set it up for you",
        ),
    },
    {
        "slug": "pro",
        "name": "Pro",
        "price": "500",
        "summary": "A dedicated page and clear numbers on how your advert performs.",
        "features": (
            "Everything in Regular",
            "Dedicated single-page website",
            "Analytics dashboard for views, clicks and traffic",
            f"See {About.project_name} traffic separately from outside traffic",
        ),
    },
    {
        "slug": "advance",
        "name": "Advance",
        "price": "1,000",
        # "original_price": "1,000",
        # "saving": "500",
        # "badge": "Launch offer",
        # "ribbon": "Most complete",
        "featured": True,
        "summary": "A multipage business site with a premium finish.",
        "features": (
            "Everything in Pro",
            "Premium multipage website with custom design",
            "Personalised domain setup",
            "SEO setup included",
        ),
    },
)
PROMOTE_PLAN_BY_SLUG = {plan["slug"]: plan for plan in PROMOTE_PLANS}

#   A 32-second preview of a real advert in the reader rail. The video is kept
#   on Cloudinary (next to the archive assets) while the poster lives in static
#   files, so the page can paint instantly and only fetch the MP4 when a visitor
#   chooses to watch it. No autoplay.
ADVERT_PREVIEW_VIDEO_URL = (
    "https://res.cloudinary.com/brop3jeq/raw/upload/v1794655970/"
    "abureport/archive/AbuReport-ad-preview-video_g4dmnb.mp4"
)
ADVERT_PREVIEW_POSTER = "home/images/advert-preview-poster.jpg"
ADVERT_PREVIEW_SECONDS = 32


def _promote_contact_email():
    """The address the promote page's email fallback mails. It reads the
    partnership mailbox from SiteSettings directly (not the cached context
    processor value) and falls back to the support address so the link is
    never a dead `mailto:`."""
    from ADMIN.models import SiteSettings

    row = SiteSettings.get_solo()
    return (row.promotion_email or "").strip() or (row.support_email or "").strip()


def _ads_whatsapp_digits(value):
    """Turn a panel-entered phone number or WhatsApp URL into bare digits."""
    value = (value or "").strip()
    if not value:
        return ""
    if value.lower().startswith(("http://", "https://")):
        value = urlsplit(value).path.rstrip("/").rsplit("/", 1)[-1]
    digits = re.sub(r"\D", "", value)
    if digits.startswith("00"):
        digits = digits[2:]
    if digits.startswith("0") and len(digits) == 11:
        digits = "234" + digits[1:]
    elif len(digits) == 10:
        digits = "234" + digits
    return digits


def _ads_whatsapp_url():
    raw = (
        os.environ.get("ads-whatsapp-support")
        or os.environ.get("ADS_WHATSAPP_SUPPORT")
        or "+2348113577875"
    )
    number = "".join(char for char in str(raw) if char.isdigit())
    if number.startswith("234"):
        pass
    elif number.startswith("0") and len(number) >= 10:
        number = "234" + number[1:]
    elif len(number) == 10:
        number = "234" + number
    else:
        number = "2348113577875"
    return f"https://wa.me/{number}"
def _promote_form_data(request, plan=None):
    user = getattr(request, "user", None)
    plan = (plan or "").strip()
    if plan not in PROMOTE_PLAN_BY_SLUG:
        plan = "regular"
    return {
        "plan": plan,
        "business_name": "",
        "contact_email": user.email if user and user.is_authenticated else "",
        "whatsapp_number": "",
        "business_details": "",
    }


def _promote_context(request, form_data=None, form_error="", form_success=""):
    if form_data is None:
        form_data = _promote_form_data(request, request.GET.get("plan"))
    else:
        form_data = {**_promote_form_data(request), **form_data}
        if form_data.get("plan") not in PROMOTE_PLAN_BY_SLUG:
            form_data["plan"] = "regular"

    #   Error responses are rendered from /enquiry/, so never build links from
    #   request.get_full_path(): plan links and post-login redirects must always
    #   point back at the public page, not the POST-only endpoint.
    page_path = promote_path(request)
    page_url = f"{page_path}?{urlencode({'plan': form_data['plan']})}"
    #   On the ads host the public page is "/", so the canonical and social URL
    #   must be the ads root rather than the news domain plus the old path.
    canonical_url = f"{ads_origin(request)}/" if is_ads_subdomain(request) else ""
    signed_in = bool(request.user.is_authenticated)
    is_advertiser = bool(signed_in and getattr(request.user, "is_advertiser", False))
    return {
        "advert_email": _promote_contact_email(),
        "ads_whatsapp_url": _ads_whatsapp_url(),
        "plans": PROMOTE_PLANS,
        "advance_plan": PROMOTE_PLAN_BY_SLUG["advance"],
        "form_data": form_data,
        "form_error": form_error,
        "form_success": form_success,
        "canonical_url": canonical_url,
        "promote_page_url": page_path,
        "promote_lead_url": promote_lead_path(request),
        "advert_preview_video_url": ADVERT_PREVIEW_VIDEO_URL,
        "advert_preview_poster": static(ADVERT_PREVIEW_POSTER),
        "advert_preview_seconds": ADVERT_PREVIEW_SECONDS,
        "account_signed_in": signed_in,
        "account_email": request.user.email if signed_in else "",
        "account_is_advertiser": is_advertiser,
        "account_login_url": f"{reverse('auth:login')}?{urlencode({'to': page_url})}",
        #   Advertising sign-up is deliberately a different door from the
        #   reader register page: it tags the new account as an advertiser.
        "account_register_url": f"{reverse('auth:advertiser_register')}?{urlencode({'to': page_url})}",
        #   The shared navbar and footer read this override so every guest
        #   "Sign up" / "Create account" link on the partner page stays in the
        #   advertising flow. Other pages fall back to the reader register.
        "auth_signup_path": reverse("auth:advertiser_register"),
        "account_profile_url": (
            reverse("home:advertise_dashboard")
            if is_advertiser
            else reverse("home:profile")
        ),
        "account_profile_label": (
            "Open your advertiser dashboard" if is_advertiser else "Go to your profile"
        ),
    }


class PromoteView(View):
    """Public partner page for the footer's "promote your business" banner.

    It explains the weekly rates, collects a business enquiry, and hands the
    visitor to the ads WhatsApp line. The sign-up link goes to the dedicated
    advertiser page (not the reader register page) so the account is tagged
    and its profile opens the advertiser dashboard.
    """

    def get(self, request):
        return render(request, "HOME/promote.html", _promote_context(request))


class PromoteLeadView(View):
    """Save a partner-page enquiry, then open WhatsApp with a prefilled brief.

    The database row is written first so a visitor who never presses send in
    WhatsApp still leaves the ads team something to follow up. The reference
    number is deliberately not created here: ads staff issue it after payment.
    """

    def get(self, request):
        plan = (request.GET.get("plan") or "").strip()
        target = promote_path(request)
        if plan in PROMOTE_PLAN_BY_SLUG:
            target = f"{target}?{urlencode({'plan': plan})}"
        return redirect(target)

    def post(self, request):
        remaining_seconds, limited = is_rate_limited(
            request, 3600, 5, scope="promote_lead"
        )
        posted = {
            "plan": (request.POST.get("plan") or "").strip(),
            "business_name": (request.POST.get("business_name") or "").strip(),
            "contact_email": (request.POST.get("contact_email") or "").strip(),
            "whatsapp_number": (request.POST.get("whatsapp_number") or "").strip(),
            "business_details": (request.POST.get("business_details") or "").strip(),
        }

        if limited:
            return render(
                request,
                "HOME/promote.html",
                _promote_context(
                    request,
                    form_data=posted,
                    form_error=(
                        "Too many enquiries from this connection. "
                        f"Try again in {remaining_seconds} seconds."
                    ),
                ),
                status=429,
            )

        errors = []
        if posted["plan"] not in PROMOTE_PLAN_BY_SLUG:
            errors.append("Choose a valid plan.")
        if not posted["business_name"]:
            errors.append("Enter your business name.")
        elif len(posted["business_name"]) > 120:
            errors.append("Business name must be 120 characters or fewer.")
        if not posted["contact_email"]:
            errors.append("Enter your email address.")
        else:
            try:
                validate_email(posted["contact_email"])
            except ValidationError:
                errors.append("Enter a valid email address.")
        if len(posted["whatsapp_number"]) > 32:
            errors.append("WhatsApp number must be 32 characters or fewer.")
        if not posted["business_details"]:
            errors.append("Tell us what the advert should say.")
        elif len(posted["business_details"]) > 2000:
            errors.append("Business details must be 2,000 characters or fewer.")

        if errors:
            return render(
                request,
                "HOME/promote.html",
                _promote_context(
                    request,
                    form_data=posted,
                    form_error=" ".join(errors),
                ),
                status=400,
            )

        lead = AdvertLead.objects.create(
            user=request.user if request.user.is_authenticated else None,
            plan=posted["plan"],
            business_name=posted["business_name"],
            contact_email=posted["contact_email"],
            whatsapp_number=posted["whatsapp_number"],
            business_details=posted["business_details"],
        )

        plan = PROMOTE_PLAN_BY_SLUG[posted["plan"]]
        details = posted["business_details"]
        if len(details) > 1200:
            details = details[:1197].rstrip() + "..."
        message = (
            f"Hi {About.project_name} Ads, I want the {plan['name']} plan "
            f"(\u20a6{plan['price']} per week as a rate; the total depends on "
            f"the period I choose).\n\n"
            f"Enquiry: #{lead.pk}\n"
            f"Business: {posted['business_name']}\n"
            f"Account email: {posted['contact_email']}\n"
            f"WhatsApp: {posted['whatsapp_number'] or 'use this chat'}\n\n"
            f"{details}"
        )

        whatsapp_url = _ads_whatsapp_url()
        if whatsapp_url:
            response = HttpResponseRedirect(
                f"{whatsapp_url}?{urlencode({'text': message})}"
            )
            response.status_code = 303
            return response

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/promote.html",
            _promote_context(
                request,
                form_data=_promote_form_data(request, posted["plan"]),
                form_success=(
                    "Your enquiry was saved. Please email us or message support "
                    "so we can continue."
                ),
            ),
        )


def _advertiser_analytics_context(analytics_rows, requested_range, requested_reference, element_prefix="advertiser"):
    """Build the shared chart payload for one advertiser's analytics rows.

    An invalid reference id silently falls back to the combined view so a stale
    bookmark or crafted query string can never expose somebody else's traffic.
    """
    range_key = normalize_range(requested_range)
    reference_ids = [row.pk for row in analytics_rows]
    allowed_ids = {str(pk) for pk in reference_ids}
    selected = str(requested_reference or "")
    if selected not in allowed_ids:
        selected = ""

    events = AdvertEvent.objects.filter(reference_id__in=reference_ids)
    if selected:
        events = events.filter(reference_id=selected)
    pending = pending_advert_event_rows(
        [selected] if selected else reference_ids
    )
    analytics = build_advert_analytics(
        events,
        range_key,
        element_prefix=f"{element_prefix}-{selected or 'all'}",
        pending_rows=pending,
    )
    totals = analytics["totals"]
    source_highest = max(totals["abureport_clicks"], totals["other_clicks"], 0) or 1
    return {
        "analytics": analytics,
        "analytics_range": range_key,
        "analytics_range_choices": RANGE_CHOICES,
        "reference_choices": [
            {"id": row.pk, "label": f"{row.business_name} — {row.reference}"}
            for row in analytics_rows
        ],
        "selected_reference": selected,
        "view_total": totals["views"],
        "click_total": totals["clicks"],
        "click_rate": totals["click_rate"],
        "source_rows": [
            {
                "name": "From Abureport",
                "count": totals["abureport_clicks"],
                "width": round(totals["abureport_clicks"] / source_highest * 100),
            },
            {
                "name": "Other sources",
                "count": totals["other_clicks"],
                "width": round(totals["other_clicks"] / source_highest * 100),
            },
        ],
    }


class AdvertiserDashboardView(View):
    """Advertiser home: enquiries, owned references, and real traffic.

    Access is gated by ownership, not by the email being verified. An account
    can open the dashboard when it is tagged as an advertiser OR when ads staff
    have issued it an advert reference. Every reference, view and click is
    filtered to ``user=request.user`` so one advertiser can never see another
    advertiser's rows.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            messages.info(request, "Sign in to open your advertiser dashboard.")
            return redirect(
                reverse("auth:login") + "?" + urlencode({"to": request.get_full_path()})
            )

        reference_rows = list(
            AdvertReference.objects.filter(user=request.user)
            .select_related("advert__landing_page", "issued_by")
            .annotate(
                view_total=Count(
                    "events",
                    filter=Q(events__event_type=AdvertEvent.EVENT_VIEW),
                ),
                click_total=Count(
                    "events",
                    filter=Q(events__event_type=AdvertEvent.EVENT_CLICK),
                ),
                abureport_click_total=Count(
                    "events",
                    filter=Q(
                        events__event_type=AdvertEvent.EVENT_CLICK,
                        events__source=AdvertEvent.SOURCE_ABUREPORT,
                    ),
                ),
                other_click_total=Count(
                    "events",
                    filter=Q(events__event_type=AdvertEvent.EVENT_CLICK)
                    & ~Q(events__source=AdvertEvent.SOURCE_ABUREPORT),
                ),
            )
            .order_by("-created_at")
        )
        has_references = bool(reference_rows)

        if not getattr(request.user, "is_advertiser", False) and not has_references:
            messages.info(
                request,
                "Create an advertiser account or receive an advert reference to open this dashboard.",
            )
            return redirect(reverse("home:promote"))

        leads = (
            AdvertLead.objects.filter(
                Q(user=request.user) | Q(contact_email__iexact=request.user.email)
            )
            .order_by("-created_at")
        )
        lead_count = leads.count()
        latest_lead = leads.first()


        #   Analytics are part of Pro and Advance. A Regular reference is left
        #   out of every total and of the activity list, so its numbers never
        #   reach the page.
        for row in reference_rows:
            row.has_analytics = plan_allows(row.plan, "analytics")
            row.allows_landing = plan_allows(row.plan, "landing_page")
            row.allows_pages = plan_allows(row.plan, "extra_pages")
            left = time_left(row)
            row.time_label = left["time_label"]
            row.time_percent = left["time_percent"]
            delta = (row.expires_at - timezone.now()).total_seconds() if row.expires_at else None
            row.ending_soon = delta is not None and 0 <= delta <= 172800
        analytics_rows = [row for row in reference_rows if row.has_analytics]
        analytics_context = _advertiser_analytics_context(
            analytics_rows, request.GET.get("range"), request.GET.get("reference")
        )
        view_total = analytics_context["view_total"]
        click_total = analytics_context["click_total"]
        click_rate = analytics_context["click_rate"]
        source_rows = analytics_context["source_rows"]

        reference_ids = [row.pk for row in analytics_rows]
        pending_counts = pending_advert_event_counts(reference_ids)
        for row in analytics_rows:
            counts = pending_counts.get(str(row.pk), {})
            row.view_total += counts.get("view", 0)
            row.click_total += counts.get("click", 0)
            row.abureport_click_total += counts.get("abureport_click", 0)
            row.other_click_total += counts.get("other_click", 0)

        recent_events = []
        if reference_ids:
            reference_codes = {str(row.pk): str(row.reference) for row in analytics_rows}
            event_labels = dict(AdvertEvent.EVENT_CHOICES)
            for event in (
                AdvertEvent.objects.filter(reference_id__in=reference_ids)
                .select_related("reference")
                .order_by("-created_at")[:8]
            ):
                recent_events.append(
                    {
                        "label": event.get_event_type_display(),
                        "reference_code": event.reference.reference,
                        "created_at": event.created_at,
                    }
                )
            for row in pending_advert_event_rows(reference_ids):
                event_type = row.get("event_type") or AdvertEvent.EVENT_VIEW
                recent_events.append(
                    {
                        "label": event_labels.get(event_type, str(event_type).title()),
                        "reference_code": reference_codes.get(
                            str(row.get("reference_id") or ""), ""
                        ),
                        "created_at": row.get("created_at"),
                    }
                )
            recent_events.sort(
                key=lambda item: item.get("created_at") or timezone.now(),
                reverse=True,
            )
            recent_events = recent_events[:8]

        latest_reference = reference_rows[0] if reference_rows else None
        business_name = (
            latest_lead.business_name
            if latest_lead
            else (latest_reference.business_name if latest_reference else "")
        )

        whatsapp_url = _ads_whatsapp_url()

        #   The dashboard avatar follows the same name the header shows: the
        #   advertiser's business name first, then their staff profile name,
        #   then the email local part as a last resort.
        staff_profile = getattr(request.user, "staffprofile", None)
        profile_name = (
            staff_profile.full_name.strip() if staff_profile and staff_profile.full_name else ""
        )
        account_name = (business_name or profile_name or request.user.email.split("@", 1)[0]).strip()
        account_initial = next((char.upper() for char in account_name if char.isalnum()), "?")

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        context = {
                "account_email": request.user.email,
                "account_avatar": request.user.profile_img or "",
                "account_initial": account_initial,
                "account_name": account_name,
                "account_since": request.user.date_joined,
                "ads_whatsapp_url": whatsapp_url,
                "business_name": business_name,
                "latest_lead": latest_lead,
                "lead_count": lead_count,
                "leads": list(leads[:6]),
                "profile_url": reverse("home:profile"),
                "promote_url": reverse("home:promote"),
                "references": reference_rows,
                "reference_count": len(reference_rows),
                "live_reference_count": sum(1 for row in reference_rows if row.is_live),
                "latest_reference": latest_reference,
                "has_references": has_references,
                "has_analytics": bool(analytics_rows),
                "view_total": view_total,
                "click_total": click_total,
                "click_rate": click_rate,
                "source_rows": source_rows,
                "recent_events": recent_events,
                **analytics_context,
                "analytics_endpoint": reverse("home:advertise_dashboard_analytics"),
                "show_reference_filter": True,
                "active_section": section,
        }
        if request.META.get("HTTP_HX_REQUEST"):
            return render(request, "HOME/partials/advert_dashboard_panel.html", context)
        return render(request, "HOME/advertiser_dashboard.html", context)

class AdvertiserAnalyticsView(View):
    """htmx fragment for the advertiser dashboard's range/reference drill-down."""

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"error": "Sign in to view analytics."}, status=401)

        analytics_rows = [
            row
            for row in AdvertReference.objects.filter(user=request.user).only(
                "id", "plan", "reference", "business_name"
            )
            if plan_allows(row.plan, "analytics")
        ]
        context = _advertiser_analytics_context(
            analytics_rows, request.GET.get("range"), request.GET.get("reference")
        )
        context["analytics_endpoint"] = reverse("home:advertise_dashboard_analytics")
        context["show_reference_filter"] = True
        return render(request, "HOME/partials/advert_analytics_panel.html", context)


class PromoteAdsView(View):
    """HTML fragment for the promote page's advert gallery (HOME/promote.html).

    Lists the image adverts currently running on the home carousel
    (Partner.AdvertImage, active and not expired), newest first. When none are
    live yet it returns the demo creatives tagged "Example" so the section still
    shows what an advert looks like instead of collapsing to plain text.

    A server-rendered fragment (not JSON) so the browser never builds DOM from
    strings; promote.js starts the grid on a shimmer skeleton and swaps this in.
    """

    def get(self, request):
        from django.templatetags.static import static

        from Partner.landing import advert_landing_url
        from Partner.models import AdvertImage

        live = (
            AdvertImage.objects.select_related("landing_page__author")
            .filter(expiry_date__gte=timezone.now(), is_active=True)
            .order_by("-date_created")[:12]
        )
        items = []
        for row in live:
            landing = getattr(row, "landing_page", None)
            items.append(
                {
                    "heading": row.heading,
                    "body": row.body,
                    "image": row.image_url,
                    "url": (
                        advert_landing_url(row)
                        if landing and landing.is_deliverable
                        else (row.url or "")
                    ),
                    "is_example": False,
                }
            )
        if not items:
            items = [
                {"heading": "", "body": "", "image": static(f"partner/ad_demo_{number}.jpg"), "url": "", "is_example": True}
                for number in (1, 2, 3)
            ]
        response = render(request, "HOME/promote_ads.html", {"items": items})
        response["Cache-Control"] = "no-store"
        return response


class AdvertInquiryView(View):
    """Where the hero carousel's "advertise with us" slide sends a click when
    no partnership mailbox is configured in the panel (HOME.views.
    _teaser_items points the placeholder there instead of the old "/" default).

    The click means someone just tried to advertise, so every active admin is
    told to set the partnership address up, and the visitor gets a short
    "coming soon" page. Only a signed in visitor's email is included in that
    alert -- anonymous visitors are neither tracked nor asked for one. The
    alert is rate limited to one per IP per hour and never raises: a failed
    mail must not break the page the visitor lands on.

    The alert is about a MISSING address. When the panel already holds a
    partnership mailbox there is nothing to tell the admins, so they are left
    alone and the visitor is given the mailbox to write to instead. A stale
    link or a crawler must never make the panel look unconfigured.
    """

    def get(self, request):
        partnership_email = _partnership_email()
        if partnership_email:
            return render(
                request,
                "HOME/advert_coming_soon.html",
                {"partnership_email": partnership_email},
            )

        _, limited = is_rate_limited(request, 3600, 1, scope="advert_inquiry")
        if not limited:
            visitor_email = request.user.email if request.user.is_authenticated else ""
            _try_send_partnership_inquiry_batch_email(visitor_email)
        return render(request, "HOME/advert_coming_soon.html")


def _category_subscription_state(user):
    """Return `(subscribed, available)` current-category-name lists for the
    profile email control.

    `subscribed` is every live category this account will be emailed about;
    `available` is the rest, still offered as "turn this one on". A reader who
    has never touched the control has no rows and is subscribed to EVERYTHING,
    so the empty state and the all-on state are deliberately the same thing.
    Any stored name that is no longer a current category (the category was
    removed or renamed) is dropped here, which is what keeps the reader from
    holding a subscription to a category that no longer exists.
    """
    current = [name for name, _ in get_category_choices()]
    if not current:
        return [], []

    stored = set(
        CategorySubscription.objects.filter(user=user).values_list("category", flat=True)
    )
    explicit = stored & set(current)
    if not explicit:
        # No preference at all (or every stored name was retired): everything on.
        return list(current), []

    subscribed = [name for name in current if name in explicit]
    available = [name for name in current if name not in explicit]
    return subscribed, available


def _persist_category_subscriptions(user, wanted_names, current_names):
    """Replace this account's explicit opt-in set with `wanted_names`.

    "Everything on" and "nothing selected" both collapse back to NO rows, the
    documented no-preference state (see the model docstring), so a reader can
    never be stranded with an empty set that silently kills their category mail.
    """
    wanted = {name for name in wanted_names if name in current_names}
    CategorySubscription.objects.filter(user=user).delete()
    if wanted and wanted != set(current_names):
        CategorySubscription.objects.bulk_create(
            [CategorySubscription(user=user, category=name) for name in wanted]
        )


class ProfileCategoryPreferencesView(View):
    """GET the current email-category tag list, rendered as a fragment.

    This is the refresh half of the feature: the toggle endpoint flips a row and
    the page immediately re-fetches THIS over a plain GET, separate from the
    page load, and swaps it in. Keeping the render server-side means the tags
    always mirror the database instead of any client-side guess.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to update settings."}, status=401)

        subscribed, available = _category_subscription_state(request.user)
        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/category_preferences.html",
            {"subscribed_categories": subscribed, "available_categories": available},
        )


class ProfileCategoryPreferenceToggleView(View):
    """POST one category on or off for new-story email alerts."""

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to update settings."}, status=401)

        remaining_seconds, limited = is_rate_limited(
            request, timeout_window=10, max_requests=30, scope="profile_category_pref"
        )
        if limited:
            return JsonResponse(
                {"detail": f"Too many changes. Try again in {remaining_seconds} seconds."},
                status=429,
            )

        if request.content_type == "application/json":
            try:
                data = json.loads(request.body or "{}")
            except (TypeError, ValueError):
                data = {}
        else:
            data = request.POST

        category = str(data.get("category") or "").strip()
        action = str(data.get("action") or "").strip().lower()

        current = [name for name, _ in get_category_choices()]
        if category not in current:
            return JsonResponse({"detail": "That category no longer exists."}, status=400)
        if action not in ("add", "remove"):
            return JsonResponse({"detail": "Unknown action."}, status=400)

        subscribed, _ = _category_subscription_state(request.user)
        subscribed_set = set(subscribed)

        if action == "add":
            if category in subscribed_set:
                return JsonResponse(
                    {"detail": f"You are already receiving mail on {category}.", "reset": False}
                )
            _persist_category_subscriptions(request.user, subscribed_set | {category}, current)
            return JsonResponse(
                {"detail": f"You will start receiving mail on {category}.", "reset": False}
            )

        if category not in subscribed_set:
            return JsonResponse(
                {"detail": f"You are not receiving mail on {category}.", "reset": False}
            )

        wanted = subscribed_set - {category}
        if not wanted:
            #   Removing the very last category. By product rule this is "no
            #   preference", so everything comes back on, and we point the
            #   reader at the master switch if they truly want silence.
            _persist_category_subscriptions(request.user, [], current)
            return JsonResponse(
                {
                    "detail": "You unselected every category, so all of them are back on.",
                    "reset": True,
                    "hint": (
                        "To stop receiving the newsletter, go to Account settings "
                        "at the bottom of this page."
                    ),
                }
            )

        _persist_category_subscriptions(request.user, wanted, current)
        return JsonResponse(
            {"detail": f"You will stop receiving notifications on {category}.", "reset": False}
        )


class ProfileLoginAlert(View):

    def post(self, request):
        remaining_seconds, limited = is_rate_limited(request, 3, 5,True)
        if limited:
            return JsonResponse({'detail': f'SPAM: oga calm down for {remaining_seconds} sec!!!'.upper()})
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to update settings.", "enabled": False}, status=401)

        current_state = bool(getattr(request.user, "receive_email_login_alert", True))
        new_state = not current_state
        request.user.receive_email_login_alert = new_state
        request.user.save(update_fields=["receive_email_login_alert"])

        return JsonResponse(
            {
                "detail": "Login alerts enabled." if new_state else "Login alerts disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileSendNewsletterToggleView(View):
    """Toggle the news digest delivery (Auth.send_newsletter) without a full
    page refresh. Every account carries the flag, staff or member."""

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to update settings.", "enabled": False}, status=401)

        new_state = not bool(getattr(request.user, "send_newsletter", False))
        request.user.send_newsletter = new_state
        request.user.save(update_fields=["send_newsletter"])

        return JsonResponse(
            {
                "detail": "Thank you. News Update Enabled" if new_state else "News updates disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileBlogNotificationToggleView(View):
    """Toggle post-view reminders for staff. This is a staff level setting,
    not an admin power, so it lives with the other profile toggles rather
    than in the ADMIN app."""

    def post(self, request):
        if not staff_only(request.user):
            return JsonResponse({"detail": "Staff access is required.", "enabled": False}, status=403)

        profile = StaffProfile.objects.filter(auth=request.user).first()
        if profile is None:
            return JsonResponse(
                {"detail": "No staff profile on this account yet. Save your staff profile first.", "enabled": False},
                status=409,
            )

        new_state = not profile.get_blog_notification
        profile.get_blog_notification = new_state
        profile.save(update_fields=["get_blog_notification"])

        return JsonResponse(
            {
                "detail": "Story view reminders enabled." if new_state else "Story view reminders disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileFollowerNotificationToggleView(View):
    """Toggle the new follower email for an author (StaffProfile.get_follower_notification)."""

    def post(self, request):
        if not staff_only(request.user):
            return JsonResponse({"detail": "Staff access is required.", "enabled": False}, status=403)

        profile = StaffProfile.objects.filter(auth=request.user).first()
        if profile is None:
            return JsonResponse(
                {"detail": "No staff profile on this account yet. Save your staff profile first.", "enabled": False},
                status=409,
            )

        new_state = not profile.get_follower_notification
        profile.get_follower_notification = new_state
        profile.save(update_fields=["get_follower_notification"])

        return JsonResponse(
            {
                "detail": "New follower alerts enabled." if new_state else "New follower alerts disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileLikeAlertToggleView(View):
    """Toggle like alerts (Auth.receive_like_alert). Every account carries the
    flag: staff get alerted when their story is liked, members when their
    comment is liked."""

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to update settings.", "enabled": False}, status=401)

        new_state = not bool(getattr(request.user, "receive_like_alert", True))
        request.user.receive_like_alert = new_state
        request.user.save(update_fields=["receive_like_alert"])

        return JsonResponse(
            {
                "detail": "Like alerts enabled." if new_state else "Like alerts disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileCommentNotificationToggleView(View):
    """Toggle comment-on-post alerts for staff (StaffProfile.get_comment_notification)."""

    def post(self, request):
        if not staff_only(request.user):
            return JsonResponse({"detail": "Staff access is required.", "enabled": False}, status=403)

        profile = StaffProfile.objects.filter(auth=request.user).first()
        if profile is None:
            return JsonResponse(
                {"detail": "No staff profile on this account yet. Save your staff profile first.", "enabled": False},
                status=409,
            )

        new_state = not profile.get_comment_notification
        profile.get_comment_notification = new_state
        profile.save(update_fields=["get_comment_notification"])

        return JsonResponse(
            {
                "detail": "Comment alerts enabled." if new_state else "Comment alerts disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileArchiveAlertToggleView(View):
    """Superuser-only switch for the site-wide archive upload alert.

    While on (ADMIN.models.SiteSettings.archive_upload_alerts), every new item
    added to the /archive/ gallery emails ARCHIVE_UPLOAD_ALERT_EMAIL who
    uploaded it and what kind of file it was. Only a superuser is shown the
    button that calls this endpoint (HOME/templates/HOME/profile.html); the
    check is repeated here so a crafted request still cannot flip it.
    """

    def post(self, request):
        if not request.user.is_authenticated or not request.user.is_superuser:
            return JsonResponse({"detail": "Superuser access is required.", "enabled": False}, status=403)

        try:
            from ADMIN.models import SiteSettings

            settings_row = SiteSettings.get_solo()
        except Exception:
            #   The column is added by ADMIN migration 0003; until that has run
            #   the setting cannot be read or written, so say so instead of 500.
            return JsonResponse(
                {"detail": "Archive alerts are unavailable until the settings table is migrated.", "enabled": False},
                status=503,
            )

        new_state = not settings_row.archive_upload_alerts
        settings_row.archive_upload_alerts = new_state
        settings_row.save(update_fields=["archive_upload_alerts"])

        return JsonResponse(
            {
                "detail": "Archive upload alerts enabled." if new_state else "Archive upload alerts disabled.",
                "enabled": new_state,
                "status": "on" if new_state else "off",
            },
            status=200,
        )


class ProfileWrapPreferenceToggleView(View):
    """Persist one account's Wrap reminder or Meet Partner preference."""

    setting_field = ""
    on_detail = "Wrap preference enabled."
    off_detail = "Wrap preference disabled."

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse(
                {"detail": "Please sign in to update settings."},
                status=401,
            )

        if request.content_type == "application/json":
            try:
                data = json.loads(request.body or "{}")
            except (TypeError, ValueError):
                return JsonResponse({"detail": "Invalid setting value."}, status=400)
        else:
            data = request.POST

        if not isinstance(data, dict):
            return JsonResponse({"detail": "Invalid setting value."}, status=400)
        value = data.get("enabled")
        if isinstance(value, bool):
            enabled = value
        elif isinstance(value, str) and value in {"true", "false"}:
            enabled = value == "true"
        else:
            return JsonResponse({"detail": "Choose whether this setting is on or off."}, status=400)

        setattr(request.user, self.setting_field, enabled)
        request.user.save(update_fields=[self.setting_field])
        return JsonResponse(
            {
                "detail": self.on_detail if enabled else self.off_detail,
                "enabled": enabled,
            },
            status=200,
        )


class ProfileWrapNotificationToggleView(ProfileWrapPreferenceToggleView):
    setting_field = "wrap_notifications_enabled"
    on_detail = "Wrap reminders enabled."
    off_detail = "Wrap reminders disabled."


class ProfileLogoutAllSessionsView(View):
    """End every session the signed in user holds, the current one included.

    The response is JSON because the fetch caller redirects to the login
    page itself: the session that made this request is gone by the time the
    response arrives.
    """

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in first."}, status=401)

        remaining_time, is_limited = is_rate_limited(request, 30, 2)
        if is_limited:
            return JsonResponse({"detail": f"Too many attempts. Wait {remaining_time} seconds."}, status=429)

        email = request.user.email
        dropped = drop_sessions_for(request.user)
        #   flush() clears whatever the session middleware would otherwise
        #   re-save for this request, so this browser is signed out too.
        auth_logout(request)
        info_logger(msg= f"ACCOUNT LOGOUT ALL: {email} ended {dropped} session(s)")

        return JsonResponse(
            {
                "detail": f"Signed out of {dropped} session(s).",
                "sessions_ended": dropped,
                "redirect_to": reverse("auth:login"),
            },
            status=200,
        )


class ProfileSessionsPlacardView(View):
    """HTMX fragment listing every live session the signed in user holds.

    Fetched lazily the first time the "Active sessions" row or the "View all
    sessions" button is pressed, then swapped into [data-sessions-overlay]
    the same way the delete-account placard swaps into its overlay.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return redirect(reverse("auth:login") + "?" + urlencode({"to": reverse("home:profile")}))

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/sessions_placard.html",
            {"user_sessions": _user_sessions_for_profile(request.user, request)},
        )


class ProfileSessionLogoutView(View):
    """End ONE session of the signed in user.

    The session key arrives in the POST body and must belong to the caller --
    we never trust it to name someone else's session. When the key is the
    session making the request, the browser is signed out too and the caller
    is told where to go next.
    """

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in first."}, status=401)

        remaining_time, is_limited = is_rate_limited(request, 30, 3)
        if is_limited:
            return JsonResponse({"detail": f"Too many attempts. Wait {remaining_time} seconds."}, status=429)

        session_key = (request.POST.get("session_key") or "").strip()
        if not session_key:
            return JsonResponse({"detail": "Missing session."}, status=400)

        owns_session = UserSession.objects.filter(
            user=request.user, session_key=session_key
        ).exists()
        if not owns_session:
            return JsonResponse({"detail": "That session was not found."}, status=404)

        is_current = session_key == request.session.session_key
        drop_single_session(session_key)
        info_logger(msg=f"ACCOUNT LOGOUT ONE: {request.user.email} ended one session")

        if is_current:
            auth_logout(request)
            return JsonResponse(
                {
                    "detail": "Signed out of this session.",
                    "removed": "current",
                    "redirect_to": reverse("auth:login"),
                },
                status=200,
            )

        remaining = len(live_sessions_for(request.user))
        return JsonResponse(
            {"detail": "Session ended.", "removed": "other", "remaining": remaining},
            status=200,
        )


class ProfileImageUpdateView(View):
    """Save a new profile image from an uploaded file. The file always goes
    through SERVICE_INTERNAL.images.upload_profile_image, which applies a
    fixed, automatic optimization, i.e. the person never picks a quality
    here, that choice only exists for staff on the Add news page. A profile
    image can no longer be set from a pasted link."""

    @staticmethod
    def _too_frequent(request):
        """A 429 JsonResponse when this client is updating too often, else None."""
        remaining_time, is_limited = is_rate_limited(request, 30, 2,False)
        if is_limited: return JsonResponse({'detail': f'too frequent update. Retry in {str(remaining_time) + "seconds" if remaining_time>1 else str(remaining_time)+" second"}'}, status = 429)
        return None

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to update your profile image.", "valid": False}, status=401)

        image_file = request.FILES.get("image_file")
        if not image_file:
            return JsonResponse({"detail": "Please choose an image file to upload.", "valid": False}, status=400)

        #   RATE LIMIT BEFORE CLOUDINARY: the upload overwrites this user's one avatar asset in place, so a
        #   request that is going to be refused must never get as far as touching it.
        too_frequent = self._too_frequent(request)
        if too_frequent: return too_frequent
        try:
            image_url = upload_profile_image(image_file, request.user.pk)
        except ImageUploadError as exc:
            return JsonResponse({"detail": str(exc), "valid": False}, status=400)

        request.user.profile_img = image_url
        request.user.save(update_fields=["profile_img"])
        from ARCHIVE.templatetags.archive_extras import cloudinary_proxy

        return JsonResponse({"detail": "Profile image updated.", "valid": True, "image_url": image_url,
                             "download_url": cloudinary_proxy(image_url)}, status=200)


def _mask_email(email):
    """Partial email for the followers list: keep the first two letters of the
    name and the whole domain, hide the rest (ab***@gmail.com)."""
    local, _, domain = (email or "").lower().partition("@")
    if not domain:
        return "***"
    return f"{local[:2]}***@{domain}" if len(local) > 2 else f"{local[:1]}***@{domain}"


def _author_label(auth, names):
    """Public label for follow lists; hibernated accounts are anonymized."""
    if getattr(auth, "deleted_at", None):
        return "Unknown"
    return (names.get(auth.pk) or "").strip() or auth.email.partition("@")[0]


def _following_page(user, search_query, page_number):
    """Authors `user` follows, newest follow first (5 per page)."""
    qs = (
        AuthorFollow.objects.filter(follower=user)
        .select_related("author")
        .order_by("-created_at", "-id")
    )
    if search_query:
        qs = qs.filter(
            Q(author__email__icontains=search_query)
            | Q(author__staffprofile__full_name__icontains=search_query)
        ).exclude(author__deleted_at__isnull=False)
    paginator = Paginator(qs, 5)
    page = paginator.get_page(page_number)
    rows = list(page.object_list)
    profiles = {
        sp.auth_id: sp
        for sp in StaffProfile.objects.filter(auth_id__in=[row.author_id for row in rows]).only(
            "auth_id", "full_name", "slug"
        )
    }
    items = []
    for row in rows:
        sp = profiles.get(row.author_id)
        author = row.author
        is_hibernated = bool(getattr(author, "deleted_at", None))
        name = "Unknown" if is_hibernated else _author_label(author, {row.author_id: sp.full_name if sp else ""})
        items.append(
            {
                "author_id": row.author_id,
                "name": name,
                "portfolio_url": "" if is_hibernated else (reverse("staff:portfolio", args=[sp.slug]) if sp and sp.slug else ""),
                "since": row.created_at,
                "unfollow_url": reverse("home:profile_unfollow", args=[row.author_id]),
            }
        )
    return page, paginator, items


def _followers_page(user, page_number):
    """Accounts following `user` (an author), newest first, identities masked."""
    qs = AuthorFollow.objects.filter(author=user).select_related("follower").order_by("-created_at", "-id")
    paginator = Paginator(qs, 5)
    page = paginator.get_page(page_number)
    rows = list(page.object_list)
    #   Followers who are authors/staff show their full name; plain readers
    #   keep the masked email.
    author_names = {
        sp.auth_id: (sp.full_name or "").strip()
        for sp in StaffProfile.objects.filter(auth_id__in=[row.follower_id for row in rows]).only("auth_id", "full_name")
    }
    items = []
    for row in rows:
        follower = row.follower
        if getattr(follower, "deleted_at", None):
            label = "Unknown"
        else:
            label = author_names.get(row.follower_id) or _mask_email(follower.email)
        items.append({"email": label, "since": row.created_at})
    return page, paginator, items


class ProfileBookmarksView(View):
    """Render the bookmarks list partial for the profile page.

    The profile template pages and searches this list with HTMX
    (profile_list_pagination.html + the search box), so the response has to
    be the HTML partial, never JSON.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to view bookmarks."}, status=401)

        search_query = (request.GET.get("q") or "").strip()[:100]
        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        bookmarks_qs = Bookmark.objects.filter(public_story_q("blog__"), user=request.user).select_related("blog").order_by("-created_at")
        if search_query:
            bookmarks_qs = bookmarks_qs.filter(blog__heading__icontains=search_query)

        paginator = Paginator(bookmarks_qs, 5)
        page = paginator.get_page(page_number)

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/profile_bookmarks_list.html",
            {
                "recent_bookmarks": page.object_list,
                "bookmark_page_obj": page,
                "bookmark_page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                "search_query": search_query,
            },
        )


class ProfileHistoryView(View):
    """Render the reading-history list partial for the profile page.

    The profile template pages and searches this list with HTMX, so the
    response has to be the HTML partial, never JSON.
    """

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to view history."}, status=401)

        search_query = (request.GET.get("q") or "").strip()[:100]
        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        history_qs = Blog.objects.filter(non_anonymous_viewer=request.user).order_by("-date_created")
        if search_query:
            history_qs = history_qs.filter(heading__icontains=search_query)

        paginator = Paginator(history_qs, 5)
        page = paginator.get_page(page_number)

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/profile_history_list.html",
            {
                "reading_history": page.object_list,
                "history_page_obj": page,
                "history_page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                "search_query": search_query,
            },
        )


class ProfileFollowingView(View):
    """HTML partial: the authors the signed in account follows (HTMX paging and search)."""

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to view who you follow."}, status=401)
        search_query = (request.GET.get("q") or "").strip()[:100]
        page, paginator, items = _following_page(request.user, search_query, _resolve_page_number(request.GET.get("page"), default=1))
        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/profile_following_list.html",
            {
                "following_items": items,
                "following_page_obj": page,
                "following_page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                "search_query": search_query,
                "oob": True,
            },
        )


class ProfileUnfollowView(View):
    """Unfollow only (never toggles), so a stale tab can not follow again by accident."""

    def post(self, request, author_id):
        remaining_time, is_limited = is_rate_limited(request, 10, 10, scope="profile_unfollow")
        if is_limited:
            return JsonResponse({"detail": f"Too frequent requests. Wait {remaining_time} seconds."}, status=429)
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in."}, status=401)
        deleted, _ = AuthorFollow.objects.filter(follower=request.user, author_id=author_id).delete()
        if not deleted:
            return JsonResponse({"detail": "You were not following this author.", "following": False}, status=200)
        return JsonResponse({"detail": "Unfollowed.", "following": False}, status=200)


class ProfileFollowersView(View):
    """HTML partial: who follows this author. Staff level accounts only; emails are masked."""

    def get(self, request):
        if not staff_only(request.user):
            return JsonResponse({"detail": "Only authors have followers."}, status=403)
        page, paginator, items = _followers_page(request.user, _resolve_page_number(request.GET.get("page"), default=1))
        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/profile_followers_list.html",
            {
                "followers_items": items,
                "followers_page_obj": page,
                "followers_page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                "oob": True,
            },
        )


class ProfileCommentsView(View):
    """Return a paginated comment-history payload for the profile page."""

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in to view comments."}, status=401)

        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        comments_qs = Comment.objects.filter(public_story_q("blog__"), author=request.user).select_related("blog").order_by("-id")
        paginator = Paginator(comments_qs, 5)
        if page_number > paginator.num_pages and paginator.num_pages:
            raise Http404("Page not found.")

        page = paginator.get_page(page_number)
        items = [
            {
                "id": comment.id,
                "blog_id": comment.blog_id,
                "heading": comment.blog.heading,
                "excerpt": Truncator(comment.content).chars(85),
                "url": tag_internal_url(reverse("blog:story_detail", args=[comment.blog.slug])),
            }
            for comment in page.object_list
        ]

        return JsonResponse(
            {
                "items": items,
                "page": page.number,
                "num_pages": paginator.num_pages,
                "has_previous": page.has_previous(),
                "has_next": page.has_next(),
                "next_page": page.next_page_number() if page.has_next() else None,
                "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                "count": paginator.count,
            },
            status=200,
        )


class ProfileStaffUpdateView(View):
    """Staff self-service profile updates with per-field permissions.

    full_name, socials and bio are editable by any staff account. gender and
    speciality are admin/superuser only (their inputs are disabled for plain
    staff so those keys never reach the POST). role is assigned at
    registration and is never accepted from this endpoint.
    """

    def post(self, request):
        remaining_time, is_limited = is_rate_limited(request, 10, 20)
        if is_limited:
            return _response({'detail': f'PERMISSION DENIED, wait {remaining_time} seconds before trying again'}, status=429)
        if not staff_only(request.user):
            return JsonResponse({"detail": "Staff access is required!. Refresh Page"}, status=403)

        profile, _ = StaffProfile.objects.get_or_create(auth=request.user)

        full_name = (request.POST.get("full_name") or "").strip()
        if not full_name:
            return JsonResponse({"detail": "Full name cannot be empty."}, status=400)
        if len(full_name) > 100:
            return JsonResponse({"detail": "Full name is limited to 100 characters."}, status=400)
        profile.full_name = full_name

        profile.bio = (request.POST.get("bio") or "").strip()

        validator = URLValidator(schemes=["http", "https"])
        for field in ("twitter_handle", "facebook_handle", "whatsapp_handle"):
            value = (request.POST.get(field) or "").strip()
            if value:
                try:
                    validator(value)
                except ValidationError:
                    return JsonResponse({"detail": f"The {field.replace('_handle', '')} link must be a valid http or https URL."}, status=400)
            setattr(profile, field, value or None)

        editable_fields = ["full_name", "bio", "twitter_handle", "facebook_handle", "whatsapp_handle"]

        is_admin = admin_only(request.user)
        if "gender" in request.POST:
            if not is_admin:
                return JsonResponse({"detail": "Only admins can change gender."}, status=403)
            gender = request.POST.get("gender", "")
            if gender not in {value for value, _ in GENDER_CHOICES}:
                return JsonResponse({"detail": "Select a valid gender option."}, status=400)
            profile.gender = gender
            editable_fields.append("gender")

        if "speciality" in request.POST:
            if not is_admin:
                return JsonResponse({"detail": "Only admins can change speciality."}, status=403)
            raw = request.POST.get("speciality", "")
            profile.speciality = [part.strip() for part in raw.split(",") if part.strip()]
            editable_fields.append("speciality")

        profile.save(update_fields=editable_fields)

        return JsonResponse(
            {
                "detail": "Staff profile updated.",
                "full_name": profile.full_name,
                "gender": profile.gender,
                "speciality_csv": ", ".join(profile.speciality) if isinstance(profile.speciality, list) else "",
                "bio": profile.bio,
                "twitter_handle": profile.twitter_handle or "",
                "facebook_handle": profile.facebook_handle or "",
                "whatsapp_handle": profile.whatsapp_handle or "",
                "role_display": profile.get_role_display(),
            },
            status=200,
        )


class ProfilePublishedView(View):
    """Render the published-stories list partial for the staff profile.

    The profile template pages and searches this list with HTMX, so the
    response has to be the HTML partial, never JSON.
    """

    def get(self, request):
        if not staff_only(request.user):
            return JsonResponse({"detail": "Staff access is required to view published stories!. Refresh Page"}, status=401)

        search_query = (request.GET.get("q") or "").strip()[:100]
        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        published_qs = Blog.objects.filter(author=request.user).order_by("-date_created")
        if search_query:
            published_qs = published_qs.filter(heading__icontains=search_query)

        paginator = Paginator(published_qs, 5)
        page = paginator.get_page(page_number)

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/profile_published_list.html",
            {
                "published_stories": page.object_list,
                "stories_page_obj": page,
                "stories_page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                "search_query": search_query,
                #   the "N total" tag is swapped out of band after a delete refresh, and it must
                #   stay the unfiltered total even while the search box is filtering the list
                "oob": True,
                "published_total": Blog.objects.filter(author=request.user).count(),
            },
        )


def _release_story_image(public_id):
    """Best effort removal of a story's banner from Cloudinary, called after
    the story row itself is gone.

    Only our own uploads are ever sent here: a pasted external link keeps
    `Blog.image_public_id` blank, so a copied link is left completely alone
    (it was never ours to delete).

    The asset is only destroyed when NO other story still points at the same
    public id. Two stories can legitimately share one asset (an author pastes
    their own upload link), and the reader facing pages of the survivor must
    not lose its picture. Any Cloudinary failure is logged rather than raised,
    so a hiccup can never turn a successful story delete into an error.
    """
    if not public_id:
        return
    #   all_objects: a hidden story still owns its picture
    if Blog.all_objects.filter(image_public_id=public_id).exists():
        info_logger(msg=f"STORY IMAGE KEPT: {public_id} is still used by another story")
        return
    if not destroy_archive_asset(public_id, "image"):
        info_logger(msg=f"STORY IMAGE LEFT ON CLOUDINARY: could not delete {public_id}")


def _deleted_accounts_for(user):
    """The hibernated accounts notice, for admins only."""
    from ADMIN.views import deleted_accounts_notice

    return deleted_accounts_notice(user)


def account_action_logs_for(user):
    """Admin-visible account lifecycle audit log."""
    try:
        from ADMIN.views import account_action_logs
        if not admin_only(user):
            return []
        return account_action_logs()
    except Exception:
        return []


def _collect_account_assets(account):
    """Every Cloudinary asset a to-be-deleted account owns: its story banners,
    its image advert pictures, its archive uploads and its avatar. Gathered
    BEFORE the account cascade removes the rows so nothing is left orphaned.

    Pasted links carry a blank public id and are left alone (never ours).
    Shared by HOME.views.ProfileDeleteAccountView and the Django admin's Auth
    delete, so both paths clean up exactly the same way.
    """
    #   deferred: ARCHIVE.views imports HOME.views, so this cannot sit on top.
    from ARCHIVE.views import _public_id_from_url

    #   all_objects: stories of a soft-deleted author are hidden from the
    #   normal manager, but their banners still have to be released.
    story_image_ids = set(
        Blog.all_objects.filter(author=account)
        .exclude(image_public_id="")
        .values_list("image_public_id", flat=True)
    )
    advert_image_ids = set(
        AdvertImage.objects.filter(author=account)
        .exclude(image_public_id="")
        .values_list("image_public_id", flat=True)
    )
    archive_assets = []
    for archive_item in ArchiveImage.objects.filter(author=account):
        archive_public_id = archive_item.public_id or _public_id_from_url(
            archive_item.url, archive_item.resource_type
        )
        if archive_public_id:
            archive_assets.append((archive_public_id, archive_item.resource_type))
    #   THE AVATAR ALWAYS LIVES AT ONE FIXED PUBLIC ID built from the account
    #   id (see SERVICE_INTERNAL.images), so it needs no bookkeeping column.
    avatar_public_id = _avatar_public_id(account.pk) if account.profile_img else ""
    return story_image_ids, advert_image_ids, archive_assets, avatar_public_id


def _release_account_assets(account_assets):
    """Best effort release of everything _collect_account_assets gathered.
    Called after the account row is gone, so a shared story banner is already
    handled by _release_story_image's surviving-story check."""
    story_image_ids, advert_image_ids, archive_assets, avatar_public_id = account_assets
    for image_public_id in story_image_ids:
        _release_story_image(image_public_id)
    for image_public_id in advert_image_ids:
        destroy_archive_asset(image_public_id)
    for archive_public_id, resource_type in archive_assets:
        destroy_archive_asset(archive_public_id, resource_type)
    if avatar_public_id:
        destroy_archive_asset(avatar_public_id)


class ProfilePublishedDeleteView(View):
    """Delete a story from its author's profile dashboard.

    The uploaded banner is released too (see _release_story_image): what used
    to be left behind in Cloudinary forever is now cleaned up, unless another
    story still shares the same asset.
    """

    def post(self, request, blog_id):
        if not staff_only(request.user):
            return JsonResponse({"detail": "Staff access is required to delete a story!. Refresh Page"}, status=403)

        blog = Blog.objects.filter(pk=blog_id, author=request.user).first()
        if blog is None:
            return JsonResponse({"detail": "Story not found."}, status=404)

        image_public_id = blog.image_public_id
        blog.delete()
        _release_story_image(image_public_id)
        return JsonResponse({"detail": "Story deleted.", "id": blog_id}, status=200)


def _author_analytics_context(request, analytics_url):
    """Build analytics scoped to the signed-in author or an admin's selection."""
    is_admin = admin_only(request.user)
    target = request.user
    choices = []
    session_author_key = "profile_analytics_author"

    if is_admin:
        pool = author_pool()
        allowed_ids = {str(row.pk) for row in pool}
        requested = (request.GET.get("author") or "").strip()
        if requested in allowed_ids:
            request.session[session_author_key] = int(requested)
        selected = request.session.get(session_author_key)
        if selected:
            candidate = Auth.objects.filter(
                pk=selected, is_active=True, deleted_at__isnull=True
            ).first()
            if candidate and str(candidate.pk) in allowed_ids:
                target = candidate
            else:
                request.session.pop(session_author_key, None)
        choices = [{"id": row.pk, "name": author_name(row)} for row in pool]
    else:
        request.session.pop(session_author_key, None)

    range_key = normalize_author_range(request.GET.get("range"))
    bucket_key = normalize_author_bucket(request.GET.get("bucket"))
    context = build_author_analytics(target, range_key, bucket_key)
    context.update(
        {
            "is_admin_user": is_admin,
            "author_choices": choices,
            "selected_author_id": target.pk,
            "analytics_url": analytics_url,
            "studio_url": reverse("home:author_studio"),
        }
    )
    return context


def _studio_analytics_page_url(request):
    params = {
        "tab": "analytics",
        "range": normalize_author_range(request.GET.get("range")),
        "bucket": normalize_author_bucket(request.GET.get("bucket")),
    }
    return (
        f"{reverse('home:author_studio')}?{urlencode(params)}"
        "#studio-analytics"
    )


class StudioAnalyticsView(View):
    """Return only the analytics panel used inside Author Studio."""

    def get(self, request):
        is_htmx = request.headers.get("HX-Request", "").lower() == "true"
        if not request.user.is_authenticated:
            if is_htmx:
                return HttpResponse("Sign in to view author analytics.", status=401)
            messages.info(request, "Sign in to open Author Studio.")
            return redirect(
                reverse("auth:login")
                + "?"
                + urlencode({"to": request.get_full_path()})
            )
        if not staff_only(request.user):
            return HttpResponseForbidden("Staff access is required to view author analytics.")
        if not is_htmx:
            return redirect(_studio_analytics_page_url(request))

        context = _author_analytics_context(
            request, reverse("home:studio_analytics")
        )
        return render(request, "HOME/partials/profile_analytics_panel.html", context)


class ProfileAnalyticsView(View):
    """Compatibility route that now sends readers to analytics in Author Studio."""

    def get(self, request):
        if not request.user.is_authenticated:
            messages.info(request, "Sign in to open Author Studio.")
            return redirect(
                reverse("auth:login")
                + "?"
                + urlencode({"to": request.get_full_path()})
            )
        if not staff_only(request.user):
            return HttpResponseForbidden("Staff access is required to view author analytics.")
        if request.headers.get("HX-Request", "").lower() == "true":
            return StudioAnalyticsView().get(request)
        return redirect(_studio_analytics_page_url(request))


def _studio_lytics_context(request):
    """Settings for the Author lytics sections under the studio analytics.

    Admins get the same roster-wide view as the control panel. Everyone else
    is limited to their own stories, readers and portfolio.
    """
    from ADMIN.analytics import AUTHOR_DEFAULT_RANGE, AUTHOR_RANGE_CHOICES, author_choices

    context = {
        "own_only": not admin_only(request.user),
        "author_ranges": AUTHOR_RANGE_CHOICES,
        "default_author_range": AUTHOR_DEFAULT_RANGE,
        #   fetched when the analytics tab is first seen, not on page load
        "load_trigger": "studio:lytics from:body",
    }
    if context["own_only"]:
        context.update(
            {
                "detail_url": reverse("home:studio_author_detail"),
                "likes_url": reverse("home:studio_author_likes"),
                "portfolio_url": reverse("home:studio_portfolio_views"),
            }
        )
    else:
        context["compare_choices"] = author_choices()
    return context


class _StudioAuthorFragment(View):
    """Base for the author's own lytics fragments: staff only, and always
    scoped to request.user whatever the querystring says."""

    def dispatch(self, request, *args, **kwargs):
        if not request.user.is_authenticated:
            return HttpResponse("Sign in to view author analytics.", status=401)
        if not staff_only(request.user):
            return HttpResponseForbidden("Staff access is required to view author analytics.")
        return super().dispatch(request, *args, **kwargs)


class StudioAuthorDetailView(_StudioAuthorFragment):
    def get(self, request):
        from ADMIN.views import author_detail_context

        context = author_detail_context(request, request.user.pk)
        context["own_only"] = True
        context["performance_url"] = reverse("home:studio_author_performance")
        return render(request, "ADMIN/partials/analytics_author_detail.html", context)


class StudioAuthorPerformanceView(_StudioAuthorFragment):
    def get(self, request):
        from ADMIN.views import author_performance_context

        return render(
            request,
            "ADMIN/partials/analytics_author_performance.html",
            author_performance_context(request, request.user.pk),
        )


class StudioAuthorLikesView(_StudioAuthorFragment):
    def get(self, request):
        from ADMIN.analytics import author_likes
        from ADMIN.views import _author_window_args

        selected_range, since = _author_window_args(request)
        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        context = author_likes(selected_range, page_number, since, author_id=request.user.pk)
        if page_number > context["page"].paginator.num_pages:
            raise Http404("Page not found.")
        context["likes_url"] = reverse("home:studio_author_likes")
        return render(request, "ADMIN/partials/analytics_author_likes.html", context)


class StudioPortfolioViewsView(_StudioAuthorFragment):
    def get(self, request):
        from ADMIN.analytics import portfolio_views

        context = {
            "visits": portfolio_views(request.GET.get("day"), author_id=request.user.pk),
            "endpoint": reverse("home:studio_portfolio_views"),
            "target": "analytics-portfolio-views-body",
            "chart_data_id": "analytics-portfolio-chart-data",
        }
        return render(request, "ADMIN/partials/analytics_daily_visits.html", context)


class LatestStoriesView(View):
    """/latest/: every story newest first, on its own indexable URL."""

    def get(self, request):
        page_number = _resolve_page_number(request.GET.get("page"), default=1)
        paginator = Paginator(_home_blog_queryset().order_by("-date_created", "-pk"), PAGE_SIZE)
        if page_number > paginator.num_pages:
            raise Http404("Page not found.")
        page = paginator.get_page(page_number)

        domain = About.domain.rstrip("/")
        canonical_url = f"{domain}{reverse('home:latest')}"
        if page.number > 1:
            canonical_url = f"{canonical_url}?{urlencode({'page': page.number})}"

        schema = {
            "@context": "https://schema.org",
            "@type": "CollectionPage",
            "name": f"{About.project_name} latest stories",
            "url": canonical_url,
            "mainEntity": {
                "@type": "ItemList",
                "itemListOrder": "https://schema.org/ItemListOrderDescending",
                "itemListElement": [
                    {
                        "@type": "ListItem",
                        "position": position,
                        "url": f"{domain}{reverse('blog:story_detail', args=[post.slug])}",
                        "name": post.heading,
                    }
                    for position, post in enumerate(page.object_list, page.start_index())
                    if post.slug
                ],
            },
        }
        return render(
            request,
            "HOME/latest.html",
            {
                "canonical_url": canonical_url,
                #   "<" escaped so a headline can never close the script tag
                "latest_schema_json": json.dumps(schema).replace("<", "\\u003c"),
                "page_range": list(paginator.get_elided_page_range(page.number, on_each_side=1, on_ends=1)),
                **_page_context(page, request.user),
            },
        )


class AuthorStudioView(View):
    """A staff-only overview of the signed-in author's publishing activity."""

    def get(self, request):
        if not request.user.is_authenticated:
            messages.info(request, "Sign in to open Author Studio.")
            return redirect(
                reverse("auth:login")
                + "?"
                + urlencode({"to": request.get_full_path()})
            )
        if not staff_only(request.user):
            return HttpResponseForbidden("Staff access is required to open Author Studio.")

        published = Blog.objects.filter(author=request.user)
        summary = published.aggregate(
            published_count=Count("pk"),
            total_views=Sum("views"),
        )
        drafts = StoryDraft.objects.filter(author=request.user).order_by("-updated_at")
        active_tab = "analytics" if request.GET.get("tab") == "analytics" else "overview"

        profile_name = (
            StaffProfile.objects.filter(auth=request.user)
            .values_list("full_name", flat=True)
            .first()
            or ""
        ).strip()
        display_name = profile_name or (request.user.email or "").split("@", 1)[0] or "Author"

        context = {
            "display_name": display_name,
            "active_tab": active_tab,
            "analytics_loaded": active_tab == "analytics",
            "published_count": summary["published_count"] or 0,
            "total_views": summary["total_views"] or 0,
            "draft_count": drafts.count(),
            "recent_drafts": drafts.only(
                "slot", "heading", "category", "updated_at"
            )[:3],
            "published_stories_url": (
                f"{reverse('home:profile')}#publish-stories"
            ),
            "analytics_url": reverse("home:studio_analytics"),
            "analytics_page_url": (
                f"{reverse('home:author_studio')}?tab=analytics#studio-analytics"
            ),
        }
        context.update(_studio_lytics_context(request))
        if active_tab == "analytics":
            context.update(
                _author_analytics_context(
                    request,
                    reverse("home:studio_analytics"),
                )
            )

        return render(
            request,
            "HOME/author_studio.html",
            context,
        )


class ProfileView(View):
    """Shared profile dashboard for any authenticated user."""

    def get(self, request):
        if not request.user.is_authenticated:
            messages.info(request, "sign in to open your profile.")
            return redirect(reverse("auth:login") + "?" + urlencode({"to": request.get_full_path()}))

        #   Advertiser analytics are available from an explicit dashboard link.
        #   Keep /profile/ a stable account destination for redirects and readers.
        is_advertiser = bool(getattr(request.user, "is_advertiser", False))
        has_advert_references = AdvertReference.objects.filter(
            user=request.user
        ).exists()

        profile = StaffProfile.objects.filter(auth=request.user).first()
        comments_qs = Comment.objects.filter(public_story_q("blog__"), author=request.user).select_related("blog").order_by("-id")
        comments_page_number = _resolve_page_number(request.GET.get("comments_page"), default=1)
        comments_paginator = Paginator(comments_qs, 5)
        if comments_page_number > comments_paginator.num_pages and comments_paginator.num_pages:
            raise Http404("Page not found.")
        comments_page = comments_paginator.get_page(comments_page_number)

        #   ADMIN AUTHORITY PANEL: the staff directory, mass email, active
        #   sessions, site socials, speciality search and analytics all moved
        #   to ADMIN.views.PanelView / templates/ADMIN/panel.html, reachable
        #   from the "PANEL" link above instead of living on this page.
        # if profile:
        #     agg = FollowRelationship.objects.filter(Q(followee_id=profile.id) | Q(follower_id=profile.id))
        #     agg = agg.aggregate(followers=Count("id", filter=Q(followee_id=profile.id)),following=Count("id", filter=Q(follower_id=profile.id)),) if profile else {"followers": 0, "following": 0}
        #     follower_count = agg['followers']
        #     following_count = agg['following']
        # else:
        #     follower_count = 0
        #     following_count = 0
        #   Own-role select: only admins and superusers get the choices in
        #   context, so non-admin pages pay nothing for it.
        is_admin = admin_only(request.user)

        #   Email-category preferences for the profile control under the
        #   logout button: an opt-in set that defaults to "every category".
        subscribed_category_names, available_category_names = _category_subscription_state(
            request.user
        )

        #   Archive upload alerts are a superuser switch on the single
        #   SiteSettings row. Read defensively so the page still renders if the
        #   ADMIN migration that adds the column has not been applied yet.
        archive_upload_alerts = False
        if request.user.is_superuser:
            try:
                from ADMIN.models import SiteSettings

                archive_upload_alerts = bool(SiteSettings.get_solo().archive_upload_alerts)
            except Exception:
                archive_upload_alerts = False

        context = {
            "profile": profile,
            "user": request.user,
            "recent_comments": comments_page.object_list,
            "comments_page_obj": comments_page,
            "comments_page_range": list(comments_paginator.get_elided_page_range(comments_page.number, on_each_side=1, on_ends=1)),

            "deleted_accounts": _deleted_accounts_for(request.user),
            "account_action_logs": (account_action_logs_for(request.user) if is_admin else []),
            "is_staff_user": staff_only(request.user),
            "is_admin_user": is_admin,
            "is_advertiser_user": is_advertiser,
            "has_advert_references": has_advert_references,
            "is_ads_staff_user": bool(getattr(request.user, "is_ads_staff", False)),
            "archive_upload_alerts": archive_upload_alerts,
            "subscribed_categories": subscribed_category_names,
            "available_categories": available_category_names,
            "show_staff_dashboard": staff_only(request.user),
            "user_sessions": _user_sessions_for_profile(request.user, request),
            "gender_choices": GENDER_CHOICES,
            "role_choices": StaffConfig.role_choices() if is_admin else [],
            "protected_roles": sorted(StaffConfig.PROTECTED_ROLES) if is_admin else [],
            # 'staff_profile': get_cache('session-count') or 0,
            "speciality_csv": ", ".join(profile.speciality) if profile and isinstance(profile.speciality, list) else "",
        }
        return render(request, "HOME/profile.html", context)


class YearWrapView(View):
    """Private, server-computed annual Wrap for the signed-in account."""

    @staticmethod
    def _number(value):
        return f"{value:,}"

    def _reader_cards(self, data):
        year = data["year"]
        cards = [
            {
                "eyebrow": f"{year} IN STORIES",
                "title": "You kept finding a story worth opening.",
                "value": self._number(data["story_views"]),
                "unit": "counted story opens",
                "detail": (
                    f"Across {self._number(data['unique_stories'])} different "
                    f"stories and {self._number(data['active_days'])} days."
                ),
                "visual": "views",
                "transition": "turn",
            },
            {
                "eyebrow": "YOUR READING BEAT",
                "title": "The category you returned to most",
                "value": data["top_category"] or "No category yet",
                "unit": "",
                "detail": "Based on your counted story opens this year.",
                "secondary_detail": (
                    f'And "{data["second_category"]}" was your second-most-viewed category.'
                    if data["second_category"]
                    else ""
                ),
                "visual": "category",
                "transition": "spiral",
            },
            {
                "eyebrow": "YOUR FOOTPRINT",
                "title": "You saved, liked and joined the conversation.",
                "value": self._number(
                    data["bookmarks"] + data["likes"] + data["comments"]
                ),
                "unit": "recorded actions",
                "detail": (
                    f"{self._number(data['bookmarks'])} saved, "
                    f"{self._number(data['likes'])} liked and "
                    f"{self._number(data['comments'])} comments."
                ),
                "visual": "footprint",
                "transition": "lift",
            },
        ]
        if data["top_author"]:
            cards.append(
                {
                    "eyebrow": "A BYLINE YOU CAME BACK TO",
                    "title": data["top_author"]["name"],
                    "value": self._number(data["top_author"]["views"]),
                    "unit": "story opens",
                    "detail": "The author whose stories you opened most this year.",
                    "image": data["top_author"]["image"],
                    "secondary_detail": (
                        f'Next most-read: {data["second_author"]["name"]} '
                        f'({self._number(data["second_author"]["views"])} story opens).'
                        if data["second_author"]
                        else ""
                    ),
                    "visual": "portrait",
                    "transition": "portrait",
                }
            )
        if data["top_story"]:
            cards.append(
                {
                    "eyebrow": "YOUR MOST-OPENED STORY",
                    "title": data["top_story"]["heading"],
                    "value": data["top_story"]["category"],
                    "unit": "",
                    "detail": "Your most-opened story this year.",
                    "url": data["top_story"]["url"],
                    "image": data["top_story"]["image"],
                    "visual": "story",
                    "transition": "image",
                }
            )
        joined = timezone.localtime(data["joined"]).date()
        cards.append(
            {
                "eyebrow": "WHEN YOUR STORY BEGAN",
                "title": "Your story with us began",
                "value": joined,
                "unit": "",
                "detail": "",
                "first_story": data["first_story"],
                "visual": "date",
                "transition": "date",
            }
        )
        if data["active_sessions"]:
            count = data["active_sessions"]
            cards.append(
                {
                    "eyebrow": "A QUICK ACCOUNT CHECK",
                    "title": f"You’re signed in through {count} active "
                    f"{'session' if count == 1 else 'sessions'} right now.",
                    "value": "All familiar? 😄",
                    "unit": "",
                    "detail": "You can review active sessions in your profile settings.",
                    "visual": "sessions",
                    "transition": "reveal",
                }
            )
        else:
            cards.append(
                {
                    "eyebrow": "A QUICK ACCOUNT CHECK",
                    "title": "No active sign-ins were found.",
                    "value": "",
                    "unit": "",
                    "detail": "You can review active sessions in your profile settings.",
                    "visual": "sessions",
                    "transition": "reveal",
                }
            )
        return cards

    def _author_cards(self, data):
        year = data["year"]
        cards = [
            {
                "eyebrow": f"{year} BEHIND THE BYLINE",
                "title": "Stories you brought to readers",
                "value": self._number(data["stories"]),
                "unit": "stories published",
                "detail": "Stories published since the start of your Wrap year.",
                "visual": "publishing",
                "transition": "lift",
            },
            {
                "eyebrow": "READER RESPONSE",
                "title": "Your stories travelled through the newsroom.",
                "value": self._number(data["views"]),
                "unit": "counted views",
                "detail": (
                    f"{self._number(data['likes'])} likes, "
                    f"{self._number(data['comments'])} comments and "
                    f"{self._number(data['bookmarks'])} bookmarks."
                ),
                "visual": "response",
                "transition": "turn",
            },
            {
                "eyebrow": "YOUR EDITORIAL BEAT",
                "title": data["top_category"] or "A year across the newsroom",
                "value": "",
                "unit": "",
                "detail": "Your most-published category this year."
                if data["top_category"]
                else "You published across the newsroom this year.",
                "visual": "category",
                "transition": "spiral",
            },
            {
                "eyebrow": "AUTHOR OF THE WEEK",
                "title": "You led the weekly bylines",
                "value": self._number(data["author_week_wins"]),
                "unit": "completed weeks at the top",
                "detail": "Weeks run Sunday to Saturday. The current unfinished week is not counted.",
                "visual": "award",
                "transition": "reveal",
            },
        ]
        if data["top_story"]:
            cards.append(
                {
                    "eyebrow": "YOUR MOST-READ STORY",
                    "title": data["top_story"]["heading"],
                    "value": self._number(data["top_story"]["views"]),
                    "unit": "counted views this year",
                    "detail": data["top_story"]["category"],
                    "url": data["top_story"]["url"],
                    "image": data["top_story"]["image"],
                    "visual": "story",
                    "transition": "image",
                }
            )
        rank_labels = {
            "views": "views",
            "likes": "likes",
            "comments": "comments",
        }
        rankings = []
        total_authors = data["ranked_author_count"]
        for index, (metric, label) in enumerate(rank_labels.items()):
            rank = data["ranks"][metric]
            if rank is not None:
                max_height = 150
                min_height = 38
                rank_span = max(total_authors - 1, 1)
                height = (
                    max_height
                    if total_authors == 1
                    else min_height
                    + round(
                        (max_height - min_height)
                        * (total_authors - rank)
                        / rank_span
                    )
                )
                x = 95 + index * 105
                rankings.append(
                    {
                        "label": label.title(),
                        "rank": rank,
                        "total": total_authors,
                        "x": x,
                        "bar_x": x - 24,
                        "height": height,
                        "y": 205 - height,
                        "line_y": 205 - height - 8,
                        "delay": f"{index * 0.12:.2f}s",
                    }
                )
        if rankings:
            rank_line = "M" + " L".join(
                f"{item['x']},{item['line_y']}" for item in rankings
            )
            rank_area = (
                f"M{rankings[0]['x']},205 L"
                + " L".join(f"{item['x']},{item['line_y']}" for item in rankings)
                + f" L{rankings[-1]['x']},205 Z"
            )
            cards.append(
                {
                    "eyebrow": "YOUR PLACE AMONG AUTHORS",
                    "title": "Your work found its place among the bylines.",
                    "value": "",
                    "unit": "",
                    "detail": "Views, likes and comments—measured across active authors.",
                    "visual": "ranking",
                    "transition": "chart",
                    "rankings": rankings,
                    "rank_line": rank_line,
                    "rank_area": rank_area,
                    "ranked_author_count": self._number(total_authors),
                    "ranked_author_count_label": "author"
                    if total_authors == 1
                    else "authors",
                }
            )
        return cards

    def get(self, request):
        from ADMIN.models import SiteSettings

        if not SiteSettings.get_solo().wrap_enabled:
            raise Http404

        year = timezone.localdate().year
        wrap_url = reverse("home:year_wrap")
        if not request.user.is_authenticated:
            login_url = reverse("auth:login") + "?" + urlencode({"to": wrap_url})
            register_url = reverse("auth:register") + "?" + urlencode({"to": wrap_url})
            return render(
                request,
                "HOME/year_wrap.html",
                {
                    "year": year,
                    "anonymous": True,
                    "login_url": login_url,
                    "register_url": register_url,
                },
            )

        staff_profile = StaffProfile.objects.filter(auth=request.user).first()
        requested_mode = request.GET.get("mode")
        mode = "author" if staff_profile else "reader"
        if staff_profile and requested_mode in {"reader", "author"}:
            mode = requested_mode

        reader_data = build_reader_wrap(request.user)
        cards = self._reader_cards(reader_data)
        author_data = None
        if mode == "author" and staff_profile:
            author_data = build_author_wrap(request.user)
            cards.extend(
                [
                    {
                        "eyebrow": f"{year} AS AN AUTHOR",
                        "title": "And this was your year behind the byline.",
                        "value": "",
                        "unit": "",
                        "detail": "Your readership and author stats, in one story.",
                    },
                    *self._author_cards(author_data),
                ]
            )

        featured_story = reader_data["top_story"]
        author_featured_story = author_data["top_story"] if author_data else None
        if (
            author_featured_story
            and author_featured_story["image"]
            and (not featured_story or not featured_story["image"])
        ):
            featured_story = author_featured_story
        elif not featured_story:
            featured_story = author_featured_story

        return render(
            request,
            "HOME/year_wrap.html",
            {
                "year": year,
                "mode": mode,
                "cards": cards,
                "featured_story": featured_story,
                "partner": reader_data["partner"],
                "author_quiz": reader_data["author_quiz"],
                "story_quiz": reader_data["story_quiz"],
                "category_quiz": reader_data["category_quiz"],
                "user": request.user,
                "staff_profile": staff_profile,
            },
        )


DELETE_PLACARD_STEPS = 4  #   THREE "ARE YOU SURE" CONFIRMS + THE FINAL VERIFICATION STEP


def _delete_step_progress(request):
    return int(request.session.get("acct_delete_progress") or 0)


def _set_delete_step_progress(request, step):
    request.session["acct_delete_progress"] = int(step)


def _delete_placard_context(request, step=DELETE_PLACARD_STEPS, **extra):
    profile = StaffProfile.objects.filter(auth=request.user).first()
    requires_password = user_requires_password_for_delete(request.user)
    has_usable_password = request.user.has_usable_password()
    context = {
        "step": step,
        "total_steps": DELETE_PLACARD_STEPS,
        "steps_remaining": max(0, DELETE_PLACARD_STEPS - step),
        "placard_endpoint": reverse("home:profile_delete_placard"),
        "delete_endpoint": reverse("home:profile_delete_account"),
        "send_code_endpoint": reverse("home:profile_delete_send_code"),
        "account_email": request.user.email,
        "stories_count": Blog.objects.filter(author=request.user).count(),
        "comments_count": Comment.objects.filter(public_story_q("blog__"), author=request.user).count(),
        "bookmarks_count": Bookmark.objects.filter(public_story_q("blog__"), user=request.user).count(),
        "has_staff_profile": profile is not None,
        "is_staff_user": staff_only(request.user),
        "requires_password": requires_password,
        "has_usable_password": has_usable_password,
        "code_sent": False,
    }
    context.update(extra)
    return context


def _delete_requires_final_progress(request):
    return _delete_step_progress(request) >= DELETE_PLACARD_STEPS


class ProfileDeletePlacardView(View):
    """Serve the account deactivation placard steps for the htmx overlay."""

    def get(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in first."}, status=401)
        if request.user.is_superuser:
            return JsonResponse({"detail": "The superuser account cannot be deleted from here."}, status=403)

        try:
            step = _resolve_page_number(request.GET.get("step"), default=1)
        except BadRequest:
            step = 1
        if step < 1 or step > DELETE_PLACARD_STEPS:
            step = 1

        if step == 1:
            _set_delete_step_progress(request, 1)
        else:
            _set_delete_step_progress(request, max(_delete_step_progress(request), step))

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/delete_account_placard.html",
            _delete_placard_context(request, step=step),
        )


class ProfileDeleteSendCodeView(View):
    """Issue the one-time deactivation code after password/email checks."""

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in first."}, status=401)
        if request.user.is_superuser:
            return JsonResponse({"detail": "The superuser account cannot be deleted from here."}, status=403)
        if not _delete_requires_final_progress(request):
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, step=1, error="Please confirm all steps first."),
                status=400,
            )

        typed_email = (request.POST.get("email") or "").strip()
        if not typed_email or typed_email.upper() != request.user.email.upper():
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error="That email does not match this account."),
                status=400,
            )

        requires_password = user_requires_password_for_delete(request.user)
        password = request.POST.get("password") or ""
        if requires_password:
            if not request.user.has_usable_password():
                return render(
                    request,
                    "HOME/partials/delete_account_placard.html",
                    _delete_placard_context(
                        request,
                        toast_message=NO_PASSWORD_MESSAGE,
                        toast_duration_ms=10000,
                    ),
                    status=400,
                )
            if not password or not request.user.check_password(password):
                return render(
                    request,
                    "HOME/partials/delete_account_placard.html",
                    _delete_placard_context(request, error="Incorrect password."),
                    status=400,
                )

        code, reason = issue_delete_code(request.user.pk)
        if not code:
            if reason == "locked":
                remaining = delete_code_lock_remaining_seconds(request.user.pk)
                error = f"Too many wrong attempts. Try again in {remaining} seconds."
            elif reason == "send_limit":
                error = "You have reached the maximum number of code sends. Try again later."
            else:
                error = "Could not send a verification code right now."
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error=error),
                status=429 if reason in ("locked", "send_limit") else 400,
            )

        try:
            _try_send_account_deactivation_code_email(request.user, code)
        except Exception:
            info_logger(msg=f"DEACTIVATION CODE: failed sending to {request.user.email}")
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error="Could not send the verification code. Please try again."),
                status=500,
            )

        section = request.GET.get("section", "overview")
        if section not in {"overview", "adverts", "analytics", "activity"}:
            section = "overview"

        return render(
            request,
            "HOME/partials/delete_account_placard.html",
            _delete_placard_context(request, code_sent=True, success="A 5-digit code was sent to your email."),
        )


class ProfileDeleteAccountView(View):
    """Verify the one-time code and hibernate the signed-in account."""

    def post(self, request):
        if not request.user.is_authenticated:
            return JsonResponse({"detail": "Please sign in first."}, status=401)
        if request.user.is_superuser:
            return JsonResponse({"detail": "The superuser account cannot be deleted from here."}, status=403)
        if not _delete_requires_final_progress(request):
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, step=1, error="Please confirm all steps first."),
                status=400,
            )

        remaining_time, is_limited = is_rate_limited(request, 30, 5)
        if is_limited:
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error=f"Too frequent requests. Try again in {remaining_time} seconds."),
                status=429,
            )

        typed_email = (request.POST.get("email") or "").strip()
        if not typed_email or typed_email.upper() != request.user.email.upper():
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error="That email does not match this account."),
                status=400,
            )

        requires_password = user_requires_password_for_delete(request.user)
        password = request.POST.get("password") or ""
        if requires_password:
            if not request.user.has_usable_password():
                return render(
                    request,
                    "HOME/partials/delete_account_placard.html",
                    _delete_placard_context(
                        request,
                        toast_message=NO_PASSWORD_MESSAGE,
                        toast_duration_ms=10000,
                    ),
                    status=400,
                )
            if not password or not request.user.check_password(password):
                return render(
                    request,
                    "HOME/partials/delete_account_placard.html",
                    _delete_placard_context(request, error="Incorrect password."),
                    status=400,
                )

        code = (request.POST.get("code") or "").strip()
        if not code:
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error="Enter the 5-digit verification code."),
                status=400,
            )

        ok, reason = verify_delete_code(request.user.pk, code)
        if not ok:
            if reason == "locked":
                remaining = delete_code_lock_remaining_seconds(request.user.pk)
                error = f"Too many wrong attempts. Try again in {remaining} seconds."
            elif reason == "missing":
                error = "That code is missing or expired. Send a new code."
            else:
                error = "That verification code is incorrect."
            return render(
                request,
                "HOME/partials/delete_account_placard.html",
                _delete_placard_context(request, error=error),
                status=400,
            )

        clear_delete_code_state(request.user.pk)
        hibernate_account(request.user, actor=request.user)
        _set_delete_step_progress(request, 0)

        auth_logout(request)
        messages.success(request, "Account deactivation started.")
        home_url = reverse("home:home")

        if request.headers.get("HX-Request") == "true":
            response = HttpResponse(status=204)
            response["HX-Redirect"] = home_url
            return response
        return redirect(home_url)

#   EVERY `type` THE FOOTER UNSUBSCRIBE LINK OF AN EMAIL CAN CARRY (see the
#   unsubscribe_query values in SERVICE_INTERNAL/email_single.py and
#   email_batch.py). Anything not listed here is refused, so the query string
#   can never be used to switch off a setting that was not meant to be reachable.
UNSUBSCRIBE_KINDS = {
    "author_post": {
        "label": "new story alert emails",
        "detail": "the emails telling you when a new story is published",
    },
    "login_alert": {
        "label": "login alert emails",
        "detail": "the emails telling you when your account is signed in to",
    },
    "story_views_alert": {
        "label": "story views alert emails",
        "detail": "the emails telling you when one of your stories reaches a new views milestone",
    },
    "new_follower_alert": {
        "label": "new follower alert emails",
        "detail": "the emails telling you when someone starts following you",
    },
}


def _switch_off_email_setting(kind, email):
    """Turn the matching email preference OFF for the account with this email.
    It only ever switches things off, never on, and says nothing about whether
    the account exists (the caller shows the same result either way)."""
    user_model = get_user_model()
    if kind == "author_post":
        user_model.objects.filter(email__iexact=email).update(send_newsletter=False)
    elif kind == "login_alert":
        user_model.objects.filter(email__iexact=email).update(receive_email_login_alert=False)
    elif kind == "story_views_alert":
        StaffProfile.objects.filter(auth__email__iexact=email).update(get_blog_notification=False)
    elif kind == "new_follower_alert":
        StaffProfile.objects.filter(auth__email__iexact=email).update(get_follower_notification=False)



class UnsubscribeView(View):
    """Landing page for the Unsubscribe link in the footer of our emails
    (/unsubscribe/?type=...&email=...).

    GET only shows what is about to be switched off and asks for a click, so
    an email scanner or link previewer that opens the link can not unsubscribe
    anybody. The POST from that button does the switch (CSRF protected, rate
    limited per IP). A link with no or unknown details gets a plain
    explanation and a way to manage emails from the profile instead."""

    EMAIL_MAX_LENGTH = 254

    def _clean(self, source):
        kind = (source.get("type") or "").strip()
        email = (source.get("email") or "").strip()
        valid = kind in UNSUBSCRIBE_KINDS and "@" in email and len(email) <= self.EMAIL_MAX_LENGTH
        return kind, email, valid

    def _page(self, request, state, kind="", email="", status=200):
        spec = UNSUBSCRIBE_KINDS.get(kind, {})
        context = {
            "state": state,
            "kind": kind,
            "email": email,
            "masked_email": _mask_email(email) if email else "",
            "label": spec.get("label", ""),
            "detail": spec.get("detail", ""),
        }
        return render(request, "HOME/unsubscribe.html", context, status=status)

    def get(self, request):
        kind, email, valid = self._clean(request.GET)
        if not valid:
            return self._page(request, "invalid")
        return self._page(request, "confirm", kind, email)

    def post(self, request):
        remaining_time, is_limited = is_rate_limited(request, 60, 10, scope="unsubscribe")
        if is_limited:
            return self._page(request, "limited", status=429)

        kind, email, valid = self._clean(request.POST)
        if not valid:
            return self._page(request, "invalid", status=400)

        _switch_off_email_setting(kind, email)
        info_logger(msg=f"UNSUBSCRIBE: {kind} emails switched off for {_mask_email(email)}")
        return self._page(request, "done", kind, email)

MOST_VIEWED_COUNT = 3
from django.utils import timezone
from datetime import timedelta
class MostViewedView(View):
    """JSON for the home page's "Most viewed" rail (see
    HOME/static/home/js/most-viewed.js)."""

    def get(self, request):
        from ARCHIVE.templatetags.archive_extras import cloudinary_image

        posts = cache_or_run("most-viewed-popular-stories", lambda: Blog.objects.filter(date_created__gte = timezone.now() - timedelta(days=30)).select_related("author__staffprofile").order_by("-views", "-date_created")[:MOST_VIEWED_COUNT], timeout=30)

        results = [
            {
                "heading": post.heading,
                "url": tag_internal_url(reverse("blog:story_detail", args=[post.slug])),
                "image": cloudinary_image(post.image_1, "f_auto/q_auto/w_320") if post.image_1 else "",
                "views": post.views,
                "category": post.get_category_display(),
            }
            for post in posts
        ]
        return JsonResponse({"results": results}, status=200)

from django.utils.timesince import timesince

#   ADD NEWS DRAFTS (server side).
#
#   An author keeps up to five drafts, one per numbered slot. The editor page
#   (HOME/static/home/js/add-news-editor.js) asks these four endpoints for JSON
#   and draws the "Your drafts" placard from it, so every sentence in `detail`
#   and in the slot cards is written to be shown to the author exactly as it is.
#   Field names that the editor form needs (heading, content, ...) stay as they
#   are; everything meant to be READ is plain words.
DRAFT_SLOT_COUNT = 5
DRAFT_IMAGE_QUALITIES = {"low", "medium", "high"}
DRAFT_HEADING_MAX = StoryDraft._meta.get_field("heading").max_length
DRAFT_IMAGE_INFO_MAX = StoryDraft._meta.get_field("image_info").max_length
DRAFT_IMAGE_LINK_MAX = StoryDraft._meta.get_field("image_1").max_length
DRAFT_SLOT_ERROR = f"Pick a draft slot from 1 to {DRAFT_SLOT_COUNT}."


def _draft_slot(raw):
    """The slot number (1 to 5), or None when the value is not a real slot."""
    try:
        slot = int(str(raw or "").strip())
    except ValueError:
        return None
    return slot if 1 <= slot <= DRAFT_SLOT_COUNT else None


def _draft_saved_label(moment):
    """'Saved just now', 'Saved 3 hours ago' ... from a stored timestamp."""
    if not moment:
        return "Saved earlier"
    gap = timesince(moment, timezone.now()).split(",")[0].replace("\xa0", " ").strip()
    if gap.startswith("0 "):
        return "Saved just now"
    return f"Saved {gap} ago"


def _draft_card(draft, category_labels):
    """One filled slot, worded for the author to read."""
    words = len((draft.content or "").split())
    return {
        "slot": draft.slot,
        "empty": False,
        "title": draft.heading or "No headline yet",
        "category": category_labels.get(draft.category) or "No category chosen",
        "words": f"{words} word{'' if words == 1 else 's'}",
        "image": "Banner image added" if draft.image_1 else "No banner image",
        "saved": _draft_saved_label(draft.updated_at),
    }


def _drafts_payload(user):
    """All five slots, filled or empty, plus a one line summary."""
    labels = {str(value): str(label) for value, label in get_category_choices()}
    saved = {draft.slot: draft for draft in StoryDraft.objects.filter(author=user)}
    slots = [
        _draft_card(saved[number], labels) if number in saved else {"slot": number, "empty": True}
        for number in range(1, DRAFT_SLOT_COUNT + 1)
    ]
    used = len(saved)
    return {
        "slots": slots,
        "used": used,
        "limit": DRAFT_SLOT_COUNT,
        "summary": f"{used} of {DRAFT_SLOT_COUNT} draft slots in use.",
    }


class _DraftView(View):
    """The one gate every draft endpoint goes through, so they all agree on who
    may use drafts and what the author is told when they may not."""

    def dispatch(self, request, *args, **kwargs):
        user = getattr(request, "user", None)
        if not getattr(user, "is_authenticated", False):
            return _response({"detail": "You are signed out. Sign in again to use your drafts."}, status=401)
        if not staff_only(user):
            return _response({"detail": "Only staff authors can use drafts."}, status=403)
        if request.headers.get("X-Requested-With") != "XMLHttpRequest":
            return _response(
                {"detail": "Drafts only work from the Add news page. Open that page and try again."},
                status=400,
            )
        return super().dispatch(request, *args, **kwargs)


class AddNewsDraftSaveView(_DraftView):
    """Save what is on the author's screen into one numbered slot. Saving into a
    slot that already holds a draft replaces it."""

    def post(self, request):
        slot = _draft_slot(request.POST.get("slot"))
        if slot is None:
            return _response({"detail": DRAFT_SLOT_ERROR}, status=400)

        heading = (request.POST.get("heading") or "").strip()
        image_1 = (request.POST.get("image_1") or "").strip()
        image_info = (request.POST.get("image_info") or "").strip()
        content = (request.POST.get("content") or "").strip()

        if not heading and not content and not image_1:
            return _response(
                {"detail": "Add a headline or some story text before saving a draft."},
                status=400,
            )
        if len(heading) > DRAFT_HEADING_MAX:
            return _response(
                {"detail": f"The headline is too long to save. Keep it to {DRAFT_HEADING_MAX} characters or fewer."},
                status=400,
            )
        if len(image_info) > DRAFT_IMAGE_INFO_MAX:
            return _response(
                {"detail": f"The image description is too long to save. Keep it to {DRAFT_IMAGE_INFO_MAX} characters or fewer."},
                status=400,
            )
        if image_1:
            if len(image_1) > DRAFT_IMAGE_LINK_MAX:
                return _response({"detail": "The image link is too long to save."}, status=400)
            try:
                URLValidator(schemes=["http", "https"])(image_1)
            except ValidationError:
                return _response(
                    {"detail": "The image link must be a full web address starting with http:// or https://."},
                    status=400,
                )
            if _image_link_is_unsafe(image_1):
                return _response({"detail": IMAGE_LINK_UNSAFE_MESSAGE}, status=400)

        #   A category that no longer exists is simply left blank: a draft should
        #   never be refused for a choice the author can still make at publish time.
        category = (request.POST.get("category") or "").strip().upper()
        if category not in {str(value) for value, _label in get_category_choices()}:
            category = ""

        try:
            toc_mode = int((request.POST.get("toc_mode") or "0").strip())
        except ValueError:
            toc_mode = 0
        toc_mode = toc_mode if 0 <= toc_mode <= 3 else 0

        image_quality = (request.POST.get("image_quality") or "").strip().lower()
        if image_quality not in DRAFT_IMAGE_QUALITIES:
            image_quality = ""

        newsletter = (request.POST.get("newsletter") or "").strip().lower() in {"1", "true", "yes"}

        _draft, created = StoryDraft.objects.update_or_create(
            author=request.user,
            slot=slot,
            defaults={
                "heading": heading,
                "image_1": image_1,
                "image_info": image_info,
                "category": category,
                "content": content,
                "toc_mode": toc_mode,
                "newsletter": newsletter,
                "image_quality": image_quality,
            },
        )
        detail = (
            f"Your story was saved in slot {slot}."
            if created
            else f"Slot {slot} now holds your latest changes."
        )
        return _response({"detail": detail, "slot": slot, "drafts": _drafts_payload(request.user)})


class AddNewsDraftLoadView(_DraftView):
    """Hand one saved draft back so the editor can fill its fields with it."""

    def get(self, request):
        slot = _draft_slot(request.GET.get("slot"))
        if slot is None:
            return _response({"detail": DRAFT_SLOT_ERROR}, status=400)
        try:
            draft = StoryDraft.objects.get(author=request.user, slot=slot)
        except StoryDraft.DoesNotExist:
            return _response({"detail": f"Slot {slot} is empty, so there is nothing to load."}, status=404)
        return _response(
            {
                "detail": f"The draft from slot {slot} is back in the editor.",
                "slot": draft.slot,
                "heading": draft.heading,
                "image_1": draft.image_1,
                "image_info": draft.image_info,
                "category": draft.category,
                "content": draft.content,
                "toc_mode": draft.toc_mode,
                "newsletter": draft.newsletter,
                "image_quality": draft.image_quality,
            }
        )


class AddNewsDraftListView(_DraftView):
    """The five slots of the signed in author, filled or empty."""

    def get(self, request):
        return _response(_drafts_payload(request.user))


class AddNewsDraftDeleteView(_DraftView):
    """Empty one slot."""

    def post(self, request):
        slot = _draft_slot(request.POST.get("slot"))
        if slot is None:
            return _response({"detail": DRAFT_SLOT_ERROR}, status=400)
        removed, _details = StoryDraft.objects.filter(author=request.user, slot=slot).delete()
        if not removed:
            return _response(
                {"detail": f"Slot {slot} was already empty.", "drafts": _drafts_payload(request.user)},
                status=404,
            )
        return _response(
            {"detail": f"The draft in slot {slot} was deleted.", "drafts": _drafts_payload(request.user)}
        )
