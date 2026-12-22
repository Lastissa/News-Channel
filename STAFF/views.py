"""Public author portfolio and reader-facing author follow."""

import logging
import re
from datetime import timedelta

from django.core.paginator import EmptyPage, Paginator
from django.db.models import Count, Max, Prefetch, Q, Sum
from django.http import Http404, JsonResponse
from django.shortcuts import render
from django.urls import reverse
from django.utils import timezone
from django.views import View

from AUTHENTICATION.models import Auth
from BLOG.models import Blog, get_category_choices
from SERVICE_INTERNAL.abstract import is_rate_limited
from SERVICE_INTERNAL.config import StaffConfig
from SERVICE_INTERNAL.email_single import _try_send_new_follower_email
from SERVICE_INTERNAL.permissions import is_authenticated
from STAFF.models import AuthorFollow, StaffProfile
from STAFF.view_counters import portfolio_views_today, record_portfolio_view

logger = logging.getLogger(__name__)

PORTFOLIO_STORY_LIMIT = 6
PORTFOLIO_FEED_FIELDS = (
    "id",
    "slug",
    "heading",
    "category",
    "content",
    "image_1",
    "image_info",
    "views",
    "likes",
    "date_created",
)

#   Neutral portrait shown in the "author of the week" slot while no reporter has
#   published this week. Gravatar's built-in mystery-person image (external, and
#   the generated gradient silhouette still shows if it cannot load).
UNKNOWN_PORTRAIT = (
    "https://www.gravatar.com/avatar/"
    "00000000000000000000000000000000?d=mp&f=y&s=500"
)

#   (key, label, StaffProfile field, aria label). The key doubles as the icon
#   name and as the fab-* class that carries the hover colour.
SOCIAL_LINKS = (
    ("whatsapp", "WhatsApp", "whatsapp_handle", "Chat with {name} on WhatsApp"),
    ("twitter", "X (Twitter)", "twitter_handle", "Follow {name} on X"),
    ("facebook", "Facebook", "facebook_handle", "Visit {name} on Facebook"),
)


def _portfolio_story_paginator(author):
    return Paginator(
        Blog.objects.filter(author=author)
        .only(*PORTFOLIO_FEED_FIELDS)
        .order_by("-date_created", "-pk"),
        PORTFOLIO_STORY_LIMIT,
    )


def _prepare_portfolio_stories(stories):
    from BLOG.views import _clean_content_block

    for story in stories:
        content = story.content.strip()
        first_block = re.split(r"\n\s*\n", content, maxsplit=1)[0] if content else ""
        story.feed_excerpt = _clean_content_block(first_block)
    return stories


def _portfolio_author_or_404(author_id):
    """Only a staff-level account has a portfolio. Hibernated accounts remain
    reachable as anonymized/noindex pages."""
    author = (
        Auth.everyone.filter(pk=author_id)
        .filter(Q(is_staff=True) | Q(is_admin=True) | Q(is_superuser=True))
        .first()
    )
    if author is None:
        raise Http404("This author does not have a portfolio.")
    return author


def _portfolio_profile_or_404(author_slug):
    """Slug based lookup for the public portfolio URL. Hibernated accounts
    remain reachable as anonymized/noindex pages."""
    profile = (
        StaffProfile.objects.filter(slug=author_slug)
        .filter(Q(auth__is_staff=True) | Q(auth__is_admin=True) | Q(auth__is_superuser=True))
        .select_related("auth")
        .first()
    )
    if profile is None:
        raise Http404("This author does not have a portfolio.")
    return profile


def _display_name(profile, author):
    """The portfolio username. Hibernated accounts are rendered as Unknown."""
    if getattr(author, "deleted_at", None):
        return "Unknown"
    if profile and profile.full_name.strip():
        return profile.full_name.strip()
    return author.email.split("@")[0].title()


def _portfolio_stats(author):
    """Accumulated numbers over the author's stories, one aggregate query."""
    stats = Blog.objects.filter(author=author).aggregate(
        total_views=Sum("views"),
        total_likes=Sum("likes"),
        story_count=Count("id"),
        latest_story=Max("date_created"),
    )
    total_views = stats["total_views"] or 0
    total_likes = stats["total_likes"] or 0
    story_count = stats["story_count"] or 0
    return {
        "total_views": total_views,
        "total_likes": total_likes,
        "story_count": story_count,
        "latest_story": stats["latest_story"],
        "average_views": round(total_views / story_count) if story_count else 0,
        "average_likes": round(total_likes / story_count) if story_count else 0,
    }


def _portfolio_socials(profile, display_name):
    """Every filled social of the author, in the order the icons are drawn.
    An empty handle is skipped so no dead icon is ever rendered, and only
    http(s) links are accepted so a stray value can never become a
    javascript: link."""
    socials = []
    if not profile:
        return socials
    for key, label, field, aria in SOCIAL_LINKS:
        url = (getattr(profile, field, "") or "").strip().rstrip('/')
        if url.lower().startswith(("http://", "https://")):
            socials.append({"key": key, "label": label, "url": url, "aria": aria.format(name=display_name)})
    return socials


def _top_category(author):
    """Label of the category the author has published the most stories in,
    or an empty string when they have published nothing."""
    row = (
        Blog.objects.filter(author=author)
        .values("category")
        .annotate(total=Count("id"), views=Sum("views"))
        .order_by("-total", "-views", "category")
        .first()
    )
    if not row:
        return ""
    labels = dict(get_category_choices())
    return labels.get(row["category"], row["category"]).title()


class PortfolioView(View):
    """The staff portfolio page a staff member can submit for jobs."""

    def get(self, request, author_slug):
        profile = _portfolio_profile_or_404(author_slug)
        author = profile.auth
        is_anonymized = bool(getattr(author, "deleted_at", None))

        #   VIEW COUNT: one cache write (flushed to the database by /health).
        #   The author's own visits, bots and quick refreshes from the same IP
        #   are skipped inside record_portfolio_view. Hibernated profiles are
        #   anonymized pages and are not counted.
        if not is_anonymized:
            record_portfolio_view(request, author)
        viewer_is_author = bool(
            not is_anonymized and is_authenticated(request.user) and request.user.pk == author.pk
        )
        own_views_today = portfolio_views_today(author.pk) if viewer_is_author else None

        display_name = _display_name(profile, author)
        bio = "" if is_anonymized else ((profile.bio or "").strip() if profile else "")
        tribute = "" if is_anonymized else ((profile.tribute_bio or "").strip() if profile else "")
        role_label = "" if is_anonymized else (StaffConfig.role_label(profile.role) if profile else "Staff")
        sex_label = "" if is_anonymized else (profile.get_gender_display() if profile and profile.gender else "")

        stats = _portfolio_stats(author)
        story_count = stats["story_count"]

        top_category = _top_category(author) if story_count else ""

        follower_count = 0 if is_anonymized else AuthorFollow.objects.filter(author=author).count()
        following_count = 0 if is_anonymized else AuthorFollow.objects.filter(follower=author).count()
        is_following = bool(
            not is_anonymized
            and is_authenticated(request.user)
            and AuthorFollow.objects.filter(follower=request.user, author=author).exists()
        )

        socials = [] if is_anonymized else _portfolio_socials(profile, display_name)
        speciality = []
        if not is_anonymized and profile and isinstance(profile.speciality, list):
            speciality = [str(item).strip() for item in profile.speciality if str(item).strip()]

        description_source = (
            "This author profile is currently unavailable."
            if is_anonymized
            else (bio or f"{display_name}, {role_label} at {self._project_name()}.")
        )

        #   NUMBERED PAGES: ?page=N, six stories a page. A bad or out of range
        #   number falls back to the nearest real page (get_page), so the URL
        #   can never 404 or raise.
        story_paginator = _portfolio_story_paginator(author)
        stories_page = story_paginator.get_page(request.GET.get("page"))
        story_page_range = list(
            story_paginator.get_elided_page_range(stories_page.number, on_each_side=1, on_ends=1)
        ) if story_paginator.num_pages > 1 else []
        stories = _prepare_portfolio_stories(stories_page.object_list)
        top_viewed_stories = (
            Blog.objects.filter(author=author)
            .only("id", "slug", "heading", "category", "image_1", "views")
            .order_by("-views", "-date_created", "-pk")[:3]
        )

        context = {
            "author": author,
            "staff_profile": profile,
            "staff_image": "/static/Profile_avatar_placeholder.png" if is_anonymized else (author.profile_img or None),
            "display_name": display_name,
            "sex_label": sex_label,
            "bio": bio,
            "role_label": role_label,
            "socials": socials,
            "speciality": speciality,
            "tribute": tribute,
            "stats": stats,
            "top_category": top_category,
            "stories": stories,
            "stories_page": stories_page,
            "story_page_range": story_page_range,
            "story_ellipsis": story_paginator.ELLIPSIS,
            "top_viewed_stories": top_viewed_stories,
            "follower_count": follower_count,
            "following_count": following_count,
            "is_following": is_following,
            "follow_endpoint": "" if is_anonymized else reverse("staff:author_follow", args=[author.pk]),
            "meta_description": description_source[:300],
            "page_og_image": "" if is_anonymized else (author.profile_img or None),
            "person_schema_json": self._person_schema(
                request, author, display_name, description_source, role_label, socials, speciality,
                slug=profile.slug if profile else "",
                is_anonymized=is_anonymized,
            ),
            "is_anonymized": is_anonymized,
            "viewer_is_author": viewer_is_author,
            "own_views_today": own_views_today,
        }
        return render(request, "staff/portfolio.html", context)

    @staticmethod
    def _project_name():
        from SERVICE_INTERNAL.config import About

        return About.project_name

    @staticmethod
    def _person_schema(request, author, display_name, description, role_label, socials, speciality, slug="", is_anonymized=False):
        """JSON-LD for the portfolio. Hibernated profiles emit a minimal
        anonymized Person so no real identity leaks into structured data."""
        from SERVICE_INTERNAL.config import About
        from SERVICE_INTERNAL.schema import dumps, person_node, profile_page_node

        url = f"{About.domain}{request.path}"
        if is_anonymized:
            person = person_node(
                name="Unknown",
                slug=slug,
                url=url,
                image="",
                description="",
                job_title="",
                same_as=[],
                knows_about=[],
                email="",
                hire_date="",
            )
            page = profile_page_node(url=url, name="Unknown", person=person, description="")
            return dumps({"@context": "https://schema.org", **page})

        person = person_node(
            name=display_name,
            slug=slug,
            url=url,
            image=author.profile_img or "",
            description=description[:300],
            job_title=role_label,
            same_as=[social["url"] for social in socials],
            knows_about=speciality,
            email=author.email,
            hire_date=author.date_joined.date().isoformat() if author.date_joined else "",
        )
        page = profile_page_node(url=url, name=display_name, person=person, description=description[:300])
        return dumps({"@context": "https://schema.org", **page})


class EditorialTeamView(View):
    """Public directory of active editorial accounts and their published work."""

    def get(self, request):
        from SERVICE_INTERNAL.config import About, StaffConfig
        from SERVICE_INTERNAL.schema import dumps, organization_id, person_node

        today = timezone.localdate()
        #   The week runs Sunday to Saturday, so the "author of the week" is
        #   recalculated every Sunday. On a Sunday the window is just today.
        week_start = today - timedelta(days=(today.weekday() + 1) % 7)

        authors = list(
            Auth.objects.filter(is_active=True)
            .filter(Q(is_staff=True) | Q(is_admin=True) | Q(is_superuser=True))
            .annotate(
                story_count=Count("blogs"),
                total_views=Sum("blogs__views"),
                week_story_count=Count(
                    "blogs",
                    filter=Q(blogs__date_created__date__gte=week_start),
                ),
            )
            .prefetch_related(
                Prefetch(
                    "blogs",
                    queryset=Blog.objects.only(
                        "id", "author_id", "slug", "heading", "category", "image_1", "date_created"
                    ).order_by("-date_created", "-pk")[:1],
                    to_attr="latest_editorial_stories",
                )
            )
        )
        profiles = {
            profile.auth_id: profile
            for profile in StaffProfile.objects.filter(auth_id__in=[author.pk for author in authors])
        }

        members = []
        for author in authors:
            profile = profiles.get(author.pk)
            slug = profile.slug if profile else ""
            speciality = profile.speciality if profile and isinstance(profile.speciality, list) else []
            display_name = _display_name(profile, author)
            members.append(
                {
                    "display_name": display_name,
                    "portrait": author.profile_img or "",
                    "slug": slug,
                    "portfolio_url": reverse("staff:portfolio", args=[slug]) if slug else "",
                    "profile": profile,
                    "email": author.email,
                    "socials": _portfolio_socials(profile, display_name),
                    "speciality": [str(beat).strip() for beat in speciality if str(beat).strip()],
                    "joined": author.date_joined,
                    "story_count": author.story_count,
                    "week_story_count": author.week_story_count,
                    "total_views": author.total_views or 0,
                    "total_views_display": f"{author.total_views or 0:,}",
                    "latest_story": next(iter(author.latest_editorial_stories), None),
                }
            )

        #   Keep the alphabetical order here so the hero author keeps the same
        #   portrait hue and gradient id they had before the grid was reordered.
        members.sort(key=lambda member: member["display_name"].casefold())

        #   Portraits fall back to a generated gradient silhouette. The hue and a
        #   stable gradient id are decided here so the template only prints them.
        for position, member in enumerate(members):
            member["hue"] = 205 + ((position * 9) % 24)
            member["grad_id"] = f"ef-portrait-grad-{position}"
            member["grid_grad_id"] = f"{member['grad_id']}-grid"

        #   Author of the week: the reporter who has published the most stories
        #   since the most recent Sunday. Nobody qualifies early in the week, so
        #   the hero stays empty and the template shows "Undecided" instead.
        weekly_contributors = [
            member for member in members if member["week_story_count"] > 0
        ]
        highlight = max(
            weekly_contributors,
            key=lambda member: (
                member["week_story_count"],
                member["latest_story"].date_created,
            ),
            default=None,
        )
        #   The grid below the hero is the editorial directory. It shows every
        #   active author, including the author of the week, ordered by the
        #   amount of stories they have published.
        members.sort(
            key=lambda member: (
                -member["story_count"],
                -member["total_views"],
                member["display_name"].casefold(),
            )
        )
        grid_members = list(members)
        team_story_total = sum(member["story_count"] for member in members)
        writer_word = "writer" if len(members) == 1 else "writers"

        #   Each member is built by the shared person_node builder, so the
        #   directory points at the SAME Person @id their portfolio and their
        #   stories use -- one author entity sitewide, not a fourth copy.
        person_schema = [
            person_node(
                name=member["display_name"],
                slug=member["slug"],
                url=(
                    f"{About.domain.rstrip('/')}"
                    f"{reverse('staff:portfolio', args=[member['slug']])}"
                    if member["slug"]
                    else ""
                ),
                image=member["portrait"],
                job_title=(
                    StaffConfig.role_label(member["profile"].role)
                    if member["profile"] and member["profile"].role
                    else ""
                ),
                knows_about=member["speciality"],
            )
            for member in members
        ]
        team_schema = {
            "@context": "https://schema.org",
            "@type": "Organization",
            "@id": f"{About.domain.rstrip('/')}{reverse('editorial_team')}#organization",
            "name": f"{About.project_name} Editorial Team",
            "url": f"{About.domain.rstrip('/')}{reverse('editorial_team')}",
            "parentOrganization": {"@id": organization_id()},
            "member": person_schema,
        }
        team_schema_json = dumps(team_schema)
        return render(
            request,
            "staff/editorial_team.html",
            {
                "members": members,
                "highlight": highlight,
                "grid_members": grid_members,
                "team_size": len(members),
                "team_story_total": team_story_total,
                "project_name": About.project_name,
                "project_cachphrase": About.project_cachphrase,
                "meta_description": (
                    f"Meet the {len(members)} {writer_word} and editors behind "
                    f"{About.project_name}. Read each journalist's bio and their "
                    f"latest education, university and policy reporting."
                ),
                "team_schema_json": team_schema_json,
                "page_og_image": highlight["portrait"] if highlight else None,
                "unknown_portrait": UNKNOWN_PORTRAIT,
            },
        )


class PortfolioStoriesView(View):
    """Returns the next slice of one author's published work for the feed."""

    def get(self, request, author_slug):
        profile = _portfolio_profile_or_404(author_slug)
        raw_page = request.GET.get("page", "")
        try:
            page_number = int(raw_page)
        except (TypeError, ValueError):
            return JsonResponse({"detail": "Invalid story page."}, status=400)
        if page_number < 2:
            return JsonResponse({"detail": "Invalid story page."}, status=400)

        author = profile.auth
        is_anonymized = bool(getattr(author, "deleted_at", None))
        paginator = _portfolio_story_paginator(author)
        try:
            page = paginator.page(page_number)
        except EmptyPage as exc:
            raise Http404("Story page not found.") from exc

        response = render(
            request,
            "staff/partials/portfolio_feed_items.html",
            {
                "stories": _prepare_portfolio_stories(page.object_list),
                "staff_profile": profile,
                "staff_image": "/static/Profile_avatar_placeholder.png" if is_anonymized else (author.profile_img or None),
                "display_name": _display_name(profile, author),
                "is_anonymized": is_anonymized,
            },
        )
        response["X-Portfolio-Has-Next"] = "true" if page.has_next() else "false"
        if page.has_next():
            response["X-Portfolio-Next-Page"] = str(page.next_page_number())
        return response


class AuthorFollowToggleView(View):
    """Follow or unfollow an author. Following means personally receiving
    the newsletter whenever this author makes a post (the sending itself is
    wired when the author newsletter ships; the note on every follow button
    already promises exactly this)."""

    def post(self, request, author_id):
        remaining_time, is_limited = is_rate_limited(request, 10, 3)
        if is_limited:
            return JsonResponse({"detail": f"Too frequent requests. Wait {remaining_time} seconds."}, status=429)

        if not is_authenticated(request.user):
            return JsonResponse({"detail": "You have to log in to follow this author."}, status=401)

        author = _portfolio_author_or_404(author_id)
        if getattr(author, "deleted_at", None):
            return JsonResponse({"detail": "This author is unavailable."}, status=404)
        if author.pk == request.user.pk:
            return JsonResponse({"detail": "You cannot follow your own account."}, status=400)

        existing = AuthorFollow.objects.filter(follower=request.user, author=author).first()
        if existing:
            existing.delete()
            following = False
            detail = f"Unfollowed {self._display_name_for(author)}."
        else:
            if getattr(author, "deleted_at", None):
                return JsonResponse({"detail": "This author is unavailable."}, status=404)
            AuthorFollow.objects.create(follower=request.user, author=author)
            following = True
            detail = f"Following {self._display_name_for(author)}."

        follower_count = AuthorFollow.objects.filter(author=author).count()
        if following:
            self._notify_author_of_new_follower(author, request.user, follower_count)
        logger.info("AUTHOR FOLLOW: %s %s %s", request.user.email, "followed" if following else "unfollowed", author.email)
        return JsonResponse(
            {"detail": detail, "following": following, "follower_count": follower_count},
            status=200,
        )

    @staticmethod
    def _notify_author_of_new_follower(author, follower, follower_count):
        """Email the author unless they switched new follower alerts off in
        their profile. An author without a staff profile has no toggle to
        opt out with, so they are skipped too."""
        author_profile = StaffProfile.objects.filter(auth=author).only("get_follower_notification").first()
        if author_profile is None or not author_profile.get_follower_notification:
            return
        follower_profile = StaffProfile.objects.filter(auth=follower).only("full_name").first()
        if follower_profile and follower_profile.full_name.strip():
            follower_label = follower_profile.full_name.strip()
        else:
            local, _, domain = follower.email.partition("@")
            follower_label = f"{local[:1]}***@{domain}" if domain else "A reader"
        _try_send_new_follower_email(author, follower_label, follower_count)

    @staticmethod
    def _display_name_for(author):
        profile = StaffProfile.objects.filter(auth=author).only("full_name").first()
        if profile and profile.full_name.strip():
            return profile.full_name.strip()
        return author.email.split("@")[0].title()
