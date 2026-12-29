import logging
import re

from django.core.cache import cache
from django.core.validators import RegexValidator
from django.db import DatabaseError, models
from django.db.models.functions import Lower
from django.utils.text import slugify

from SERVICE_INTERNAL.abstract import invalidate_cache

logger = logging.getLogger(__name__)


#   -------------------------------------------------------------------------
#   NEWS CATEGORIES
#   -------------------------------------------------------------------------
#   These used to be a hardcoded CATEGORY list in this file. Every category is
#   now a row in Category, added and removed by admins / superusers from the
#   PANEL page (ADMIN.views.PanelCategoryCreateView / PanelCategoryDeleteView).
#   The ten original categories are inserted by migration 0016_seed_categories.
#
#   Nothing outside this file should ever query Category to build a menu,
#   a dropdown or a validation set. Call get_category_choices() instead: it
#   reads ONE cache entry that has NO TTL, and that entry is rebuilt from the
#   table (BLOG/signals.py) the moment a Category is added, changed or removed.
#
#   THE CACHE KEY BELOW IS OWNED BY THIS FEATURE ALONE. Do not reuse the
#   string, do not build another key that could equal it, and do not change
#   what is stored under it without bumping the trailing version (v1 -> v2):
#   Redis keeps a no-TTL value across deploys, so a new shape stored under an
#   old key would be served to the new code forever.
CATEGORY_CACHE_KEY = "BLOG.Category::choices::v1"

_CACHE_MISS = object()

category_name_validator = RegexValidator(
    regex=r"^[A-Za-z0-9]+(?:[ -][A-Za-z0-9]+)*$",
    message="Use letters, numbers, single spaces or hyphens only.",
)


class Category(models.Model):
    """One news category. `name` is BOTH the value stored on Blog.category and
    the label readers see (templates title-case it), which is exactly how the
    old hardcoded list behaved: ('JAMB', 'JAMB').

    Stored in capitals and unique regardless of case. Deliberately NOT
    renamable from PANEL: stories keep this text in Blog.category, so a rename
    would orphan them or collide with the unique story constraint. Removing a
    category only retires it (existing stories stay published, see
    HOME.views.EditNewsView `legacy_category`).

    Changes made with QuerySet.update() or bulk_create() bypass the signals
    that refresh the cache. Use save() / delete(), or call
    refresh_category_cache() yourself afterwards.
    """

    #   max_length MUST stay equal to Blog.category.max_length
    name = models.CharField(
        max_length=20,
        validators=[category_name_validator],
        help_text="Letters, numbers, single spaces or hyphens. Saved in capitals.",
    )

    class Meta:
        ordering = ["id"]   #   MENU ORDER = THE ORDER THEY WERE ADDED
        verbose_name_plural = "categories"
        constraints = [
            models.UniqueConstraint(
                Lower("name"),
                name="unique_category_name_lower",
                violation_error_message="That category already exists.",
            ),
        ]

    def save(self, *args, **kwargs):
        self.name = " ".join((self.name or "").split()).upper()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.name


def _load_category_choices():
    """The only place the Category table is read to build the choices list."""
    return [(name, name) for name in Category.objects.values_list("name", flat=True)]


def _is_choices_list(value):
    return isinstance(value, list) and all(isinstance(item, tuple) and len(item) == 2 for item in value)


def refresh_category_cache():
    """Invalidate the cached categories and store the current ones. Runs after
    every committed Category change (BLOG/signals.py). The stale entry is
    deleted BEFORE the table is read, so if that read ever failed the cache
    would be left empty (the next reader rebuilds it) rather than stale."""
    invalidate_cache(CATEGORY_CACHE_KEY)
    choices = _load_category_choices()
    cache.set(CATEGORY_CACHE_KEY, choices, timeout=None)   #   timeout=None: NEVER EXPIRES
    return choices


def get_category_choices():
    """[(value, label), ...] for every current category, in menu order.

    Served from the cache; built from the table once when the cache is empty.
    Safe to call while the table does not exist yet (system checks call it
    through Blog.category before `migrate` has created the table): that
    returns [] and, importantly, is NOT cached, otherwise a no-TTL cache would
    remember the empty answer forever.
    """
    cached = cache.get(CATEGORY_CACHE_KEY, _CACHE_MISS)
    #   A value of the wrong shape (foreign write, older version) is treated as a miss and healed.
    if _is_choices_list(cached):
        return cached
    try:
        return refresh_category_cache()
    except DatabaseError:
        logger.warning("BLOG categories could not be read from the database; returning none, nothing cached.")
        return []


def public_story_q(prefix=""):
    """Stories whose author still carries a staff tag. Demoting an author to a
    regular user hides their stories without deleting them, and re-converting
    the account brings them back. `prefix` is for joins, e.g. "blog__"."""
    from AUTHENTICATION.models import Auth

    authors = Auth.everyone.filter(
        models.Q(is_staff=True) | models.Q(is_admin=True) | models.Q(is_superuser=True)
    )
    return models.Q(**{f"{prefix}author_id__in": authors.values("pk")})


class LiveBlogManager(models.Manager):
    """Stories of hibernated/deleted authors stay visible and are anonymized on
    public surfaces. Stories of demoted authors (no staff tag) are hidden."""

    def get_queryset(self):
        return super().get_queryset().filter(public_story_q())


class Blog(models.Model):
    image_1 = models.URLField(blank=True, null=True)
    #   THE EXACT CLOUDINARY ASSET `image_1` LIVES AT (blank when image_1 is
    #   a pasted external URL, not an uploaded file -- see AddNewsView).
    #   Kept so a FUTURE "edit story" upload can overwrite THIS SAME asset
    #   in place (SERVICE_INTERNAL.images.upload_news_image `public_id=`)
    #   instead of leaving it behind as an orphan while a brand new file
    #   gets created for the replacement picture -- same pattern already
    #   used by upload_profile_image for avatars.
    image_public_id = models.CharField(max_length=255, blank=True, default="", help_text = "this let me know the picture used in this story is uploaded, its empty when its copied link")
    image_info = models.CharField(max_length=100, default="The image is self explanatory.")    #   THE ABOUT PICTURE THHAT WILL SHOW SLIGHTLY BELOW THE PICTURE IN IMAGE 
    author = models.ForeignKey('AUTHENTICATION.Auth', on_delete=models.CASCADE, related_name='blogs', limit_choices_to= {'is_staff':True})
    category = models.CharField(max_length=20, choices=get_category_choices, blank=False, null=False)
    #   SEO/GEO URL SLUG. GENERATED ONCE FROM `heading` THE FIRST TIME THE STORY
    #   IS SAVED (SEE save() BELOW) AND NEVER TOUCHED AGAIN. IT REPLACES THE OLD
    #   /blog/<id>/ NUMERIC PATH WITH A DESCRIPTIVE /blog/<slug>-<id>/ PATH.
    slug = models.SlugField(max_length=350, blank=True, null=True, unique=True)

    #   -----------------------------------------------------------------
    #   NEVER ALLOW THIS FIELD TO BE EDITED AFTER THE STORY IS PUBLISHED.
    #   ------------------------------------------------------------------
    #   `slug` above is derived from `heading` exactly once, on first save,
    #   and the public story URL is built from that slug (e.g.
    #   /blog/how-to-pass-jamb-2026-104/). If `heading` is changed later:
    #     1. The slug stays stale and the URL no longer describes the
    #        story, which is the exact opposite of the SEO improvement
    #        this field exists for.
    #     2. Every already-indexed search result, shared social link and
    #        external backlink pointing at the old slug still resolves
    #        (the id suffix keeps it working), but now shows a title that
    #        no longer matches the story, hurting click-through rate and
    #        trust signals for both classic SEO and GEO (generative
    #        engines quoting a title that no longer matches the page).
    #     3. Silently regenerating the slug on every title edit is worse:
    #        it breaks every previously shared/indexed link outright.
    #   So: do NOT add an admin action, view, form field or API endpoint
    #   that lets `heading` be edited once a story has a slug. If the
    #   heading truly has a typo, that is a deliberate delete-and-repost
    #   decision, not a quiet edit.
    heading = models.CharField(max_length=100, blank=False, null=False)
    content = models.TextField(blank=False, null=False)
    #   AUTHOR CHOICE FOR THE STORY'S TABLE OF CONTENTS. "Off" by default, so an
    #   older story renders exactly as it always did. Any other value turns each
    #   #/##/### heading into a jump target and splices a "TABLE OF CONTENT"
    #   section in right after the opening paragraph (see
    #   BLOG.views.enhance_story_body). The value picks how much of the list is
    #   open when a reader first lands on the story:
    #     TOC_OFF        no list at all
    #     TOC_TITLE_ONLY  the outer disclosure starts closed (title only)
    #     TOC_TOP_LEVEL   outer open, only # rows shown, each with a chevron
    #     TOC_FULL        outer open and every branch open
    #   It is a DISPLAY PREFERENCE, not content: changing it never touches
    #   `content` and never moves `last_edited` (see HOME.views.EditNewsView),
    #   so switching the list on, off or between levels is not "an edit".
    TOC_OFF = 0
    TOC_TITLE_ONLY = 1
    TOC_TOP_LEVEL = 2
    TOC_FULL = 3
    TOC_MODE_CHOICES = [
        (TOC_OFF, "Off - no contents list"),
        (TOC_TITLE_ONLY, "Level 1 - title only"),
        (TOC_TOP_LEVEL, "Level 2 - top sections"),
        (TOC_FULL, "Level 3 - fully open"),
    ]
    toc_mode = models.PositiveSmallIntegerField(
        default=TOC_OFF,
        choices=TOC_MODE_CHOICES,
        help_text="How the story's table of contents starts out (Off or one of three collapse levels)",
    )
    views = models.PositiveIntegerField(default=0, db_index=True)
    likes = models.PositiveIntegerField(default=0)
    non_anonymous_viewer = models.ManyToManyField("AUTHENTICATION.Auth", related_name="non_anonymous_viewer", blank=True)   #   TRACKIG THE PEOPLE WHO VEIWED SO I CAN CREATE THEIR HISTORY
    last_updated = models.DateTimeField(auto_now=True, blank=True, null=True, help_text="CHANGES ANYTIME UPDATES IS MADE")
    #   SET ONLY BY HOME.views.EditNewsView WHEN A STAFF MEMBER ACTUALLY EDITS A
    #   PUBLISHED STORY, AND NULL FOR A STORY THAT WAS NEVER EDITED. `last_updated`
    #   above cannot answer "was this story edited?" because auto_now fills it in
    #   at creation too (and the migration that added it stamped every older row
    #   with one shared timestamp), so it is never null. The "this post was last
    #   updated ..." notice on the story page keys off this field instead.
    last_edited = models.DateTimeField(blank=True, null=True, help_text="SET ONLY WHEN STAFF EDIT THE STORY AFTER PUBLISHING, NULL IF NEVER EDITED")
    date_created = models.DateTimeField(auto_now_add=True)

    objects = LiveBlogManager()
    all_objects = models.Manager()   #   includes hidden stories of demoted authors (admin and cleanup only)

    class Meta:
        constraints = [

            models.UniqueConstraint(
                Lower("heading"),
                "category",
                "author",
                name="unique_story_heading_author_category",
            ),
        ]
    
    def save(self, *args, **kwargs):
        """Generate `slug` once, the first time the story is saved.

        The slug is `slugify(heading)` plus the row's own id
        (story/slug-slug-slug-<id>), so it is always unique without a
        collision-retry loop and it is stable forever: the id half never
        changes, so an old shared/indexed link never breaks. Existing rows
        already have a slug and are left untouched, and this never re-runs
        just because `heading` was edited (see the note on `heading`
        above for why title edits should not happen at all).
        """
        is_new = self._state.adding
        super().save(*args, **kwargs)
        if is_new and not self.slug:
            base = slugify(self.heading)[:340] or "story"
            Blog.all_objects.filter(pk=self.pk).update(slug=f"{base}-{self.pk}")
            self.slug = f"{base}-{self.pk}"

    @property
    def edited_gap_label(self):
        """How long after first publication the last edit happened, worded for
        the story page notice: "5 minutes", "3 hours", "2 days", "1 week".
        Under a week it is minutes / hours / days, from a week on it is whole
        weeks. Empty string when the story was never edited."""
        if not self.last_edited or not self.date_created:
            return ""

        seconds = max(int((self.last_edited - self.date_created).total_seconds()), 0)

        def plural(amount, unit):
            return f"{amount} {unit}{'' if amount == 1 else 's'}"

        if seconds < 60:
            return "less than a minute"
        if seconds < 3600:
            return plural(seconds // 60, "minute")
        if seconds < 86400:
            return plural(seconds // 3600, "hour")
        days = seconds // 86400
        if days < 7:
            return plural(days, "day")
        return plural(days // 7, "week")

    def get_category_display(self):
        """Category.name is both value and label, so the label IS the stored
        value. Defined here so Django does not generate the choices-based one,
        which would read the category cache once per story card on listing
        pages (a network round trip each on Redis)."""
        return self.category

    @property
    def word_count(self):
        text = self.content or ""
        return len(re.findall(r"\b\S+\b", text))

    from functools import cached_property
    @cached_property
    def author_name(self):
        author = self.author
        if getattr(author, "deleted_at", None):
            return "Unknown"
        try:
            #   Use the reverse one-to-one so a page that prefetched or
            #   select_related author__staffprofile answers from that cache
            #   instead of running one profile query per story.
            profile = author.staffprofile
            if profile and profile.full_name:
                return profile.full_name
        except Exception:
            pass
        email = getattr(author, "email", "") or ""
        local = email.split("@")[0] if "@" in email else email
        return local.title() if local else "Unknown"

    @cached_property
    def author_portfolio_url(self):
        """/portfolio/<slug>/ for the story card byline, or "" when the author
        has no public portfolio (hibernated, inactive, not staff level, or no
        slug yet). Same eligibility the story page uses for its author link.
        Reads the reverse one-to-one like author_name, so a listing that
        prefetched author__staffprofile (with slug) adds no query per card."""
        author = self.author
        if author is None or getattr(author, "deleted_at", None):
            return ""
        if not author.is_active or not (author.is_staff or author.is_admin or author.is_superuser):
            return ""
        try:
            slug = author.staffprofile.slug
        except Exception:
            return ""
        if not slug:
            return ""
        from django.urls import reverse

        return reverse("staff:portfolio", args=[slug])

    @property
    def author_avatar(self):
        author = self.author
        if getattr(author, "deleted_at", None):
            return "/static/Profile_avatar_placeholder.png"
        return getattr(author, "profile_img", "") or "/static/Profile_avatar_placeholder.png"

    @property
    def is_author_hibernated(self):
        return bool(getattr(self.author, "deleted_at", None))

    def __str__(self):
        return f"{self.author.email.split("@")[0]}. {self.views} Views. {self.heading[:20]}"


class BlogLike(models.Model):
    """A persistent like by one signed-in user on one story."""

    user = models.ForeignKey(
        "AUTHENTICATION.Auth",
        on_delete=models.CASCADE,
        related_name="story_likes",
    )
    blog = models.ForeignKey(
        Blog,
        on_delete=models.CASCADE,
        related_name="user_likes",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["user", "blog"],
                name="unique_user_blog_like",
            ),
        ]

    def __str__(self):
        return f"{self.user.email} liked {self.blog.heading}"


class StoryView(models.Model):
    """One row per counted story open.

    `Blog.views` stays the fast cumulative counter the story page reads; this
    table is the timestamped history behind it, so ANALYTICS can chart views
    over a period. A row is written in the very same branch that bumps
    `Blog.views` (BLOG.views.StoryDetailView), so bot traffic and htmx/partial
    requests never land here either -- the two counters always agree.

    `user` is set for a signed-in reader and left null for an anonymous one.
    On account deletion the row survives (SET_NULL) so a historical view count
    never shrinks.

    Rows are queued in the analytics cache while the reader is on the page
    and written here by the ``/health`` flush; analytics adds the still-pending
    rows on top so the count never lags.
    """

    blog = models.ForeignKey(
        Blog,
        on_delete=models.CASCADE,
        related_name="view_events",
    )
    user = models.ForeignKey(
        "AUTHENTICATION.Auth",
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="story_views",
    )
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"View of {self.blog_id} at {self.created_at:%Y-%m-%d %H:%M}"


class LiveCommentManager(models.Manager):
    """Comments remain visible even when commenter or story author is
    hibernated; identity is anonymized at render time."""

    def get_queryset(self):
        return super().get_queryset()


class Comment(models.Model):
    """Comment / Feedback under the blog post"""
    blog = models.ForeignKey(Blog, on_delete=models.CASCADE, related_name='comments')
    author = models.ForeignKey('AUTHENTICATION.Auth', on_delete=models.CASCADE, related_name='comments')
    content = models.TextField(blank=False, null=False)
    likes = models.PositiveIntegerField(default=0)
    date_created = models.DateTimeField(auto_now_add=True)    #   NEEDED FOR THE COMMENT TIMESTAMP ("x days ago") SHOWN IN THE UI

    objects = LiveCommentManager()
    all_objects = models.Manager()

    @property
    def is_author_hibernated(self):
        return bool(getattr(self.author, "deleted_at", None))

    @property
    def author_display_name(self):
        author = self.author
        if getattr(author, "deleted_at", None):
            return "Unknown"
        try:
            #   Same as Blog.author_name: honour select_related/prefetch on a
            #   comment list instead of querying the profile per comment.
            profile = author.staffprofile
            if profile and profile.full_name:
                return profile.full_name
        except Exception:
            pass
        email = getattr(author, "email", "") or ""
        local = email.split("@")[0] if "@" in email else email
        return local.title() if local else "Unknown"

    @property
    def author_avatar_url(self):
        author = self.author
        if getattr(author, "deleted_at", None):
            return "/static/Profile_avatar_placeholder.png"
        return getattr(author, "profile_img", "") or "/static/Profile_avatar_placeholder.png"
