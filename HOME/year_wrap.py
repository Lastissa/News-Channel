import random
from collections import Counter, defaultdict
from datetime import date, datetime, timedelta, timezone as datetime_timezone

from django.db.models import Count, Max, Q
from django.db.models.functions import TruncDate
from django.urls import reverse
from django.utils import timezone

from AUTHENTICATION.models import Auth
from BLOG.models import Blog, BlogLike, Comment, StoryView, get_category_choices, public_story_q
from HOME.models import Bookmark, CategorySubscription, ReadingHistory
from SERVICE_INTERNAL.sessions import live_sessions_for
from STAFF.models import StaffProfile


def _year_window(user, today):
    year_start = date(today.year, 1, 1)
    joined = timezone.localtime(user.date_joined).date() if user.date_joined else year_start
    return max(year_start, joined), today


def _in_date_range(queryset, field, start, end):
    return queryset.filter(
        **{
            f"{field}__date__gte": start,
            f"{field}__date__lte": end,
        }
    )


def _pending_views(start, end):
    from SERVICE_INTERNAL.analytics_buffer import pending_story_views

    pending = []
    for row in pending_story_views():
        if not isinstance(row, dict):
            continue
        try:
            occurred_at = datetime.fromtimestamp(
                float(row["occurred_at"]),
                tz=datetime_timezone.utc,
            )
        except (KeyError, TypeError, ValueError, OverflowError):
            continue
        if start <= timezone.localtime(occurred_at).date() <= end:
            pending.append(row)
    return pending


def _blog_metadata(blog_ids):
    metadata = {}
    ids = list(set(blog_ids))
    for offset in range(0, len(ids), 400):
        rows = Blog.objects.filter(pk__in=ids[offset : offset + 400]).values(
            "id",
            "author_id",
            "category",
            "heading",
            "slug",
            "image_1",
            "author__profile_img",
        )
        metadata.update((row["id"], row) for row in rows)
    return metadata


def _public_name(email, full_name="", deleted=False):
    if deleted:
        return "Unknown"
    if full_name and full_name.strip():
        return full_name.strip()
    local = (email or "").partition("@")[0]
    return local.title() or "Reader"


def _reader_active_session_count(user):
    return len(live_sessions_for(user))


def _reader_interest_categories(user, view_category_counts, start, end):
    categories = Counter(view_category_counts)
    if not categories:
        history = _in_date_range(
            ReadingHistory.objects.filter(user_id=user.pk),
            "read_at",
            start,
            end,
        )
        categories.update(
            {
                row["blog__category"]: row["total"]
                for row in history.values("blog__category").annotate(total=Count("pk"))
            }
        )

    selected = list(
        CategorySubscription.objects.filter(user_id=user.pk).values_list(
            "category", flat=True
        )
    )
    current_categories = {choice[0] for choice in get_category_choices()}
    selected = [category for category in selected if category in current_categories]
    ranked = [item[0] for item in categories.most_common(5)]
    for category in selected:
        if category not in ranked:
            ranked.append(category)
    return ranked[:5]


def _partner_match(user, categories, start, end, pending):
    if not categories:
        return None

    scores = defaultdict(lambda: {"categories": set(), "views": 0})
    candidate_views = (
        StoryView.objects.filter(
            user__is_active=True,
            user__deleted_at__isnull=True,
            blog__category__in=categories,
        )
        .exclude(user_id=user.pk)
    )
    candidate_views = _in_date_range(candidate_views, "created_at", start, end)
    for row in candidate_views.values("user_id", "blog__category").annotate(
        total=Count("pk")
    ):
        scores[row["user_id"]]["categories"].add(row["blog__category"])
        scores[row["user_id"]]["views"] += row["total"]

    pending_user_ids = {
        row.get("user_id")
        for row in pending
        if row.get("user_id") and row.get("user_id") != user.pk
    }
    eligible_pending = set(
        Auth.objects.filter(
            pk__in=pending_user_ids,
            is_active=True,
        ).values_list("pk", flat=True)
    )
    pending_blog_ids = [
        row.get("blog_id")
        for row in pending
        if row.get("user_id") in eligible_pending
    ]
    metadata = _blog_metadata(pending_blog_ids)
    for row in pending:
        candidate_id = row.get("user_id")
        story = metadata.get(row.get("blog_id"))
        if (
            candidate_id in eligible_pending
            and story
            and story["category"] in categories
        ):
            scores[candidate_id]["categories"].add(story["category"])
            scores[candidate_id]["views"] += 1

    preference_rows = CategorySubscription.objects.filter(
        user__is_active=True,
        user__deleted_at__isnull=True,
        category__in=categories,
    ).exclude(user_id=user.pk).values("user_id", "category")
    for row in preference_rows:
        scores[row["user_id"]]["categories"].add(row["category"])

    if not scores:
        return None

    candidate_id = max(
        scores,
        key=lambda account_id: (
            len(scores[account_id]["categories"]),
            scores[account_id]["views"],
            -account_id,
        ),
    )
    partner = (
        Auth.objects.filter(
            pk=candidate_id,
            is_active=True,
        )
        .only("id", "profile_img")
        .first()
    )
    if partner is None:
        return None

    stories = list(
        Blog.objects.filter(author_id=partner.pk, views__gt=0)
        .only("id", "heading", "slug", "category", "views", "image_1")
        .order_by("-views", "-date_created", "-pk")[:3]
    )
    return {
        "image": partner.profile_img or "/static/Profile_avatar_placeholder.png",
        "categories": sorted(scores[candidate_id]["categories"]),
        "stories": [
            {
                "heading": story.heading,
                "category": story.category,
                "views": story.views,
                "image": story.image_1 or "",
                "url": reverse("blog:story_detail", args=[story.slug]),
            }
            for story in stories
        ],
    }


def build_reader_wrap(user, today=None):
    today = today or timezone.localdate()
    start, end = _year_window(user, today)
    pending = _pending_views(start, end)
    user_views = _in_date_range(
        StoryView.objects.filter(public_story_q("blog__"), user_id=user.pk),
        "created_at",
        start,
        end,
    )
    rows = list(
        user_views.values(
            "blog_id",
            "blog__author_id",
            "blog__author__email",
            "blog__author__deleted_at",
            "blog__author__profile_img",
            "blog__author__staffprofile__full_name",
            "blog__category",
            "blog__heading",
            "blog__slug",
            "blog__image_1",
        )
        .annotate(total=Count("pk"))
        .order_by("-total", "blog_id")
    )

    author_counts = Counter()
    category_counts = Counter()
    story_counts = Counter()
    author_names = {}
    author_images = {}
    story_details = {}
    for row in rows:
        author_id = row["blog__author_id"]
        author_counts[author_id] += row["total"]
        category_counts[row["blog__category"]] += row["total"]
        story_counts[row["blog_id"]] += row["total"]
        author_names[author_id] = _public_name(
            row["blog__author__email"],
            row["blog__author__staffprofile__full_name"] or "",
            bool(row["blog__author__deleted_at"]),
        )
        author_images[author_id] = row["blog__author__profile_img"] or ""
        story_details[row["blog_id"]] = row

    pending_user_rows = [
        row for row in pending if row.get("user_id") == user.pk
    ]
    pending_blog_ids = [
        row.get("blog_id")
        for row in pending_user_rows
        if row.get("blog_id")
    ]
    pending_metadata = _blog_metadata(pending_blog_ids)
    pending_days = set()
    valid_pending_count = 0
    for row in pending_user_rows:
        story = pending_metadata.get(row.get("blog_id"))
        if not story:
            continue
        valid_pending_count += 1
        story_id = row["blog_id"]
        story_counts[story_id] += 1
        category_counts[story["category"]] += 1
        author_counts[story["author_id"]] += 1
        if not author_images.get(story["author_id"]):
            author_images[story["author_id"]] = story.get("author__profile_img") or ""
        pending_days.add(
            timezone.localtime(
                datetime.fromtimestamp(
                    float(row["occurred_at"]),
                    tz=datetime_timezone.utc,
                )
            ).date()
        )
        if story["author_id"] not in author_names:
            profile_name = (
                StaffProfile.objects.filter(auth_id=story["author_id"])
                .values_list("full_name", flat=True)
                .first()
            )
            author_email = Auth.objects.filter(pk=story["author_id"]).values_list(
                "email", flat=True
            ).first()
            author_names[story["author_id"]] = _public_name(
                author_email or "",
                profile_name or "",
            )
        story_details.setdefault(story_id, story)

    first_view = StoryView.objects.filter(public_story_q("blog__"), user_id=user.pk).order_by(
        "created_at", "pk"
    ).values(
        "created_at",
        "blog__heading",
        "blog__category",
        "blog__image_1",
        "blog__slug",
    ).first()
    first_story = None
    first_view_timestamp = first_view["created_at"].timestamp() if first_view else None
    if first_view and first_view["blog__heading"]:
        first_story = {
            "heading": first_view["blog__heading"],
            "category": first_view["blog__category"] or "",
            "image": first_view["blog__image_1"] or "",
            "url": reverse("blog:story_detail", args=[first_view["blog__slug"]])
            if first_view["blog__slug"]
            else "",
        }
    pending_first_view = min(
        (
            row
            for row in pending_user_rows
            if pending_metadata.get(row.get("blog_id"))
        ),
        key=lambda row: float(row["occurred_at"]),
        default=None,
    )
    if pending_first_view and (
        first_view_timestamp is None
        or float(pending_first_view["occurred_at"]) < first_view_timestamp
    ):
        story = pending_metadata[pending_first_view["blog_id"]]
        first_story = {
            "heading": story["heading"],
            "category": story["category"] or "",
            "image": story.get("image_1") or "",
            "url": reverse("blog:story_detail", args=[story["slug"]])
            if story.get("slug")
            else "",
        }

    read_days = set(
        user_views.annotate(read_day=TruncDate("created_at")).values_list(
            "read_day", flat=True
        ).distinct()
    )
    read_days.update(pending_days)
    view_count = user_views.count() + valid_pending_count
    unique_stories = len(story_counts)
    ranked_categories = category_counts.most_common(2)
    top_category = ranked_categories[0][0] if ranked_categories else ""
    second_category = ranked_categories[1][0] if len(ranked_categories) > 1 else ""
    ranked_authors = author_counts.most_common(2)
    top_author_id = ranked_authors[0][0] if ranked_authors else None
    second_author_id = ranked_authors[1][0] if len(ranked_authors) > 1 else None
    top_story_id = story_counts.most_common(1)[0][0] if story_counts else None
    top_story = story_details.get(top_story_id) if top_story_id else None
    if top_story:
        top_story_data = {
            "heading": top_story.get("blog__heading") or top_story.get("heading"),
            "slug": top_story.get("blog__slug") or top_story.get("slug"),
            "category": top_story.get("blog__category") or top_story.get("category") or "",
            "image": top_story.get("blog__image_1") or top_story.get("image_1") or "",
        }
        if not top_story_data["heading"]:
            top_story_data = Blog.objects.filter(pk=top_story_id).values(
                "heading", "slug", "category", "image_1"
            ).first()
        top_story = top_story_data

    bookmark_count = _in_date_range(
        Bookmark.objects.filter(user_id=user.pk), "created_at", start, end
    ).count()
    like_count = _in_date_range(
        BlogLike.objects.filter(user_id=user.pk), "created_at", start, end
    ).count()
    comment_count = _in_date_range(
        Comment.objects.filter(author_id=user.pk), "date_created", start, end
    ).count()
    categories = _reader_interest_categories(user, category_counts, start, end)
    partner = _partner_match(user, categories, start, end, pending)
    active_session_count = _reader_active_session_count(user)

    def author_summary(author_id):
        if author_id is None:
            return None
        return {
            "name": author_names.get(author_id, "Unknown"),
            "image": author_images.get(author_id) or "/static/Profile_avatar_placeholder.png",
            "views": author_counts[author_id],
        }
    top_author = author_summary(top_author_id)
    second_author = author_summary(second_author_id)
    top_story_data = (
        {
            "heading": top_story["heading"],
            "category": top_story.get("category") or "",
            "image": top_story.get("image") or "",
            "url": reverse("blog:story_detail", args=[top_story["slug"]])
            if top_story.get("slug")
            else "",
        }
        if top_story
        else None
    )

    def make_quiz(choices, answer_id, key):
        if len(choices) < 2:
            return None
        random.Random(f"{user.pk}:{today.year}:{key}").shuffle(choices)
        answer = next(
            (choice for choice in choices if choice["id"] == answer_id),
            None,
        )
        return {"choices": choices, "answer": answer} if answer else None

    author_choices = [
        {
            "id": author_id,
            "label": author_names.get(author_id, "Unknown"),
            "image": author_images.get(author_id)
            or "/static/Profile_avatar_placeholder.png",
            "views": views,
        }
        for author_id, views in author_counts.most_common(4)
    ]
    story_choices = []
    for story_id, views in story_counts.most_common(4):
        story = story_details.get(story_id, {})
        heading = story.get("blog__heading") or story.get("heading")
        if not heading:
            continue
        slug = story.get("blog__slug") or story.get("slug")
        story_choices.append(
            {
                "id": story_id,
                "label": heading,
                "category": story.get("blog__category")
                or story.get("category")
                or "",
                "image": story.get("blog__image_1")
                or story.get("image_1")
                or "",
                "url": reverse("blog:story_detail", args=[slug]) if slug else "",
                "views": views,
            }
        )
    category_choices = [
        {"id": category, "label": category, "views": views}
        for category, views in category_counts.most_common(4)
    ]

    return {
        "year": today.year,
        "joined": user.date_joined,
        "start": start,
        "story_views": view_count,
        "unique_stories": unique_stories,
        "first_story": first_story,
        "active_days": len(read_days),
        "bookmarks": bookmark_count,
        "likes": like_count,
        "comments": comment_count,
        "top_category": top_category,
        "second_category": second_category,
        "top_author": top_author,
        "second_author": second_author,
        "top_story": top_story_data,
        "author_quiz": make_quiz(author_choices, top_author_id, "author"),
        "story_quiz": make_quiz(story_choices, top_story_id, "story"),
        "category_quiz": make_quiz(
            category_choices,
            top_category,
            "category",
        ),
        "active_sessions": active_session_count,
        "partner": partner,
    }


def _author_week_wins(user, today):
    year_start, _ = _year_window(user, today)
    first_sunday = year_start - timedelta(days=(year_start.weekday() + 1) % 7)
    this_week_sunday = today - timedelta(days=(today.weekday() + 1) % 7)
    last_complete_saturday = this_week_sunday - timedelta(days=1)
    if first_sunday > last_complete_saturday:
        return 0

    eligible_authors = list(
        Auth.objects.filter(is_active=True)
        .filter(Q(is_staff=True) | Q(is_admin=True) | Q(is_superuser=True))
        .values("id", "email")
    )
    author_ids = [author["id"] for author in eligible_authors]
    profile_names = dict(
        StaffProfile.objects.filter(auth_id__in=author_ids).values_list(
            "auth_id", "full_name"
        )
    )
    names = {
        author["id"]: _public_name(
            author["email"],
            profile_names.get(author["id"], ""),
        )
        for author in eligible_authors
    }
    weekly = defaultdict(dict)
    daily = (
        Blog.objects.filter(
            author_id__in=author_ids,
            date_created__date__gte=first_sunday,
            date_created__date__lte=last_complete_saturday,
        )
        .order_by()
        .annotate(story_day=TruncDate("date_created"))
        .values("author_id", "story_day")
        .annotate(story_count=Count("pk"), latest_story=Max("date_created"))
        .order_by("story_day")
    )
    for row in daily:
        day = row["story_day"]
        week_start = day - timedelta(days=(day.weekday() + 1) % 7)
        current = weekly[week_start].setdefault(
            row["author_id"],
            {"count": 0, "latest": row["latest_story"]},
        )
        current["count"] += row["story_count"]
        current["latest"] = max(current["latest"], row["latest_story"])

    wins = 0
    for week_start, totals in weekly.items():
        candidates = sorted(totals, key=lambda author_id: names[author_id].casefold())
        winner = max(
            candidates,
            key=lambda author_id: (
                totals[author_id]["count"],
                totals[author_id]["latest"],
            ),
        )
        if winner == user.pk and week_start >= first_sunday:
            wins += 1
    return wins


def _author_ranks(user, start, end, pending_metadata, pending):
    eligible = list(
        Auth.objects.filter(is_active=True)
        .filter(Q(is_staff=True) | Q(is_admin=True) | Q(is_superuser=True))
        .values_list("pk", flat=True)
    )
    story_counts = dict(
        _in_date_range(Blog.objects.filter(author_id__in=eligible), "date_created", start, end)
        .values("author_id")
        .annotate(total=Count("pk"))
        .values_list("author_id", "total")
    )
    metric_queries = {
        "views": _in_date_range(
            StoryView.objects.filter(blog__author_id__in=eligible),
            "created_at",
            start,
            end,
        )
        .values("blog__author_id")
        .annotate(total=Count("pk")),
        "likes": _in_date_range(
            BlogLike.objects.filter(blog__author_id__in=eligible),
            "created_at",
            start,
            end,
        )
        .values("blog__author_id")
        .annotate(total=Count("pk")),
        "comments": _in_date_range(
            Comment.objects.filter(blog__author_id__in=eligible),
            "date_created",
            start,
            end,
        )
        .values("blog__author_id")
        .annotate(total=Count("pk")),
    }
    results = {
        name: {row["blog__author_id"]: row["total"] for row in rows}
        for name, rows in metric_queries.items()
    }
    for row in pending:
        story = pending_metadata.get(row.get("blog_id"))
        if story and story["author_id"] in eligible:
            results["views"][story["author_id"]] = (
                results["views"].get(story["author_id"], 0) + 1
            )

    ranks = {}
    for metric, counts in results.items():
        if not story_counts.get(user.pk):
            ranks[metric] = None
            continue
        own_count = counts.get(user.pk, 0)
        ranks[metric] = 1 + sum(
            1
            for author_id in story_counts
            if author_id != user.pk and counts.get(author_id, 0) > own_count
        )
    return ranks, len(story_counts)


def build_author_wrap(user, today=None):
    today = today or timezone.localdate()
    start, end = _year_window(user, today)
    pending = _pending_views(start, end)
    authored_stories = _in_date_range(
        Blog.objects.filter(author_id=user.pk),
        "date_created",
        start,
        end,
    )
    story_count = authored_stories.count()
    category_counts = {
        row["category"]: row["total"]
        for row in authored_stories.values("category").annotate(total=Count("pk"))
    }
    top_category = (
        max(category_counts, key=lambda category: (category_counts[category], category))
        if category_counts
        else ""
    )

    own_story_ids = list(authored_stories.values_list("pk", flat=True))
    author_views = _in_date_range(
        StoryView.objects.filter(blog_id__in=own_story_ids),
        "created_at",
        start,
        end,
    )
    view_count = author_views.count()
    like_count = _in_date_range(
        BlogLike.objects.filter(blog_id__in=own_story_ids),
        "created_at",
        start,
        end,
    ).count()
    comment_count = _in_date_range(
        Comment.objects.filter(blog_id__in=own_story_ids),
        "date_created",
        start,
        end,
    ).count()
    bookmark_count = _in_date_range(
        Bookmark.objects.filter(blog_id__in=own_story_ids),
        "created_at",
        start,
        end,
    ).count()

    pending_story_ids = [
        row.get("blog_id")
        for row in pending
        if row.get("blog_id")
    ]
    pending_metadata = _blog_metadata(pending_story_ids)
    own_pending = [
        row
        for row in pending
        if pending_metadata.get(row.get("blog_id"), {}).get("author_id") == user.pk
    ]
    view_count += len(own_pending)

    story_view_counts = {
        row["blog_id"]: row["total"]
        for row in author_views.values("blog_id").annotate(total=Count("pk"))
    }
    for row in own_pending:
        story_view_counts[row["blog_id"]] = story_view_counts.get(row["blog_id"], 0) + 1
    top_story = None
    if story_view_counts:
        top_story_id = max(
            story_view_counts,
            key=lambda story_id: (story_view_counts[story_id], -story_id),
        )
        story = Blog.objects.filter(pk=top_story_id).first()
        if story:
            top_story = {
                "heading": story.heading,
                "category": story.category,
                "image": story.image_1 or "",
                "views": story_view_counts[top_story_id],
                "url": reverse("blog:story_detail", args=[story.slug])
                if story.slug
                else "",
            }

    ranks, ranked_author_count = _author_ranks(
        user,
        start,
        end,
        pending_metadata,
        pending,
    )
    return {
        "year": today.year,
        "joined": user.date_joined,
        "stories": story_count,
        "views": view_count,
        "likes": like_count,
        "comments": comment_count,
        "bookmarks": bookmark_count,
        "top_category": top_category,
        "top_story": top_story,
        "author_week_wins": _author_week_wins(user, today),
        "ranks": ranks,
        "ranked_author_count": ranked_author_count,
    }
