"""Author-facing publishing and readership analytics."""

from __future__ import annotations

import math
from datetime import date, datetime, timedelta, timezone as dt_timezone

from django.db.models import Count
from django.db.models.functions import TruncDate, TruncWeek
from django.utils import timezone

from AUTHENTICATION.models import Auth
from BLOG.models import Blog, BlogLike, Comment, StoryView
from HOME.models import Bookmark, ReadingHistory
from SERVICE_INTERNAL.analytics_buffer import pending_story_views
from STAFF.models import StaffProfile

RANGE_DAYS = {"7": 7, "30": 30, "90": 90}
DEFAULT_RANGE = "30"
BUCKETS = {"daily", "weekly"}
RANGE_OPTIONS = (("7", "7 days"), ("30", "30 days"), ("90", "90 days"))
BUCKET_OPTIONS = (("daily", "Daily"), ("weekly", "Weekly"))


def normalize_range(value):
    return value if value in RANGE_DAYS else DEFAULT_RANGE


def normalize_bucket(value):
    return value if value in BUCKETS else "daily"


def author_pool():
    """Active staff authors who can appear in author rankings."""
    from django.db.models import Q

    return list(
        Auth.objects.filter(
            is_active=True,
            deleted_at__isnull=True,
            staffprofile__isnull=False,
        )
        .filter(Q(is_staff=True) | Q(is_admin=True) | Q(is_superuser=True))
        .select_related("staffprofile")
        .distinct()
    )


def author_name(auth):
    profile = getattr(auth, "staffprofile", None)
    name = (getattr(profile, "full_name", "") or "").strip()
    if name:
        return name
    email = (getattr(auth, "email", "") or "").strip()
    local = email.split("@", 1)[0] if email else ""
    return local or "Author"


def _pending_in_range(cutoff_timestamp, end_timestamp):
    for row in pending_story_views():
        if not isinstance(row, dict):
            continue
        try:
            blog_id = int(row.get("blog_id"))
            occurred_at = float(row.get("occurred_at") or 0)
        except (TypeError, ValueError):
            continue
        if cutoff_timestamp <= occurred_at <= end_timestamp:
            yield blog_id, occurred_at


def _bucket_start(value, bucket_key):
    if isinstance(value, datetime):
        moment = timezone.localtime(value) if timezone.is_aware(value) else value
        day = moment.date()
    elif isinstance(value, date):
        day = value
    else:
        return None
    if bucket_key == "weekly":
        day -= timedelta(days=day.weekday())
    return day


def _bucket_dates(start, end, bucket_key):
    if bucket_key == "weekly":
        start -= timedelta(days=start.weekday())
        end -= timedelta(days=end.weekday())
        step = timedelta(days=7)
    else:
        step = timedelta(days=1)
    count = (end - start).days // step.days + 1
    return [start + step * index for index in range(count)]


def _grouped_buckets(queryset, field, bucket_key):
    truncation = TruncWeek if bucket_key == "weekly" else TruncDate
    rows = (
        queryset.order_by()
        .annotate(
            bucket=truncation(field, tzinfo=timezone.get_current_timezone())
        )
        .values("bucket")
        .annotate(total=Count("pk"))
    )
    return {
        _bucket_start(row["bucket"], bucket_key): row["total"]
        for row in rows
        if row["bucket"] is not None
    }


def build_author_analytics(target, range_key=DEFAULT_RANGE, bucket_key="daily"):
    """Build one author's range-filtered rankings, category performance and trends."""
    range_key = normalize_range(range_key)
    bucket_key = normalize_bucket(bucket_key)
    now = timezone.now()
    today = timezone.localdate(now)
    chart_start = today - timedelta(days=RANGE_DAYS[range_key] - 1)
    cutoff = timezone.make_aware(
        datetime.combine(chart_start, datetime.min.time()),
        timezone.get_current_timezone(),
    )
    cutoff_timestamp = cutoff.timestamp()
    end_timestamp = now.timestamp()
    name = author_name(target)

    pool = author_pool()
    pool_ids = [row.pk for row in pool]
    category_metrics = {}

    def category_entry(category, author_id):
        by_author = category_metrics.setdefault(category or "Uncategorized", {})
        return by_author.setdefault(author_id, {"stories": 0, "views": 0})

    for row in (
        Blog.objects.filter(
            author_id__in=pool_ids,
            date_created__gte=cutoff,
            date_created__lte=now,
        )
        .order_by()
        .values("author_id", "category")
        .annotate(total=Count("pk"))
    ):
        category_entry(row["category"], row["author_id"])["stories"] = row["total"]

    for row in (
        StoryView.objects.filter(
            blog__author_id__in=pool_ids,
            created_at__gte=cutoff,
            created_at__lte=now,
        )
        .order_by()
        .values("blog__author_id", "blog__category")
        .annotate(total=Count("pk"))
    ):
        category_entry(row["blog__category"], row["blog__author_id"])["views"] = row["total"]

    pending = list(_pending_in_range(cutoff_timestamp, end_timestamp))
    pending_blog_ids = {blog_id for blog_id, _occurred_at in pending}
    blog_owners = {
        blog_id: (author_id, category or "Uncategorized")
        for blog_id, author_id, category in Blog.objects.filter(
            pk__in=pending_blog_ids,
            author_id__in=pool_ids,
        ).values_list("pk", "author_id", "category")
    }
    for blog_id, occurred_at in pending:
        owner = blog_owners.get(blog_id)
        if owner is None:
            continue
        author_id, category = owner
        category_entry(category, author_id)["views"] += 1

    read_counts = dict(
        ReadingHistory.objects.filter(
            user_id__in=pool_ids,
            read_at__gte=cutoff,
            read_at__lte=now,
        )
        .order_by()
        .values("user_id")
        .annotate(total=Count("pk"))
        .values_list("user_id", "total")
    )

    stats = {}
    for author in pool:
        author_categories = [
            values.get(author.pk, {})
            for values in category_metrics.values()
        ]
        stats[author.pk] = {
            "stories": sum(row.get("stories", 0) for row in author_categories),
            "views": sum(row.get("views", 0) for row in author_categories),
            "reads": read_counts.get(author.pk, 0),
        }

    def ranked(metric):
        ordered = sorted(
            pool,
            key=lambda author: (
                -stats[author.pk][metric],
                -stats[author.pk]["views"],
                -stats[author.pk]["stories"],
                author.pk,
            ),
        )
        return {author.pk: index for index, author in enumerate(ordered, start=1)}

    story_rank = ranked("stories")
    view_rank = ranked("views")
    read_rank = ranked("reads")
    overall_rows = sorted(
        pool,
        key=lambda author: (
            math.floor(
                (
                    story_rank[author.pk]
                    + view_rank[author.pk]
                    + read_rank[author.pk]
                )
                / 3
                + 0.5
            ),
            view_rank[author.pk],
            story_rank[author.pk],
            author.pk,
        ),
    )
    overall_rank = {
        author.pk: index for index, author in enumerate(overall_rows, start=1)
    }

    def rank_card(label, positions, metric):
        return {
            "label": label,
            "position": positions.get(target.pk, len(pool) or 1),
            "total": len(pool),
            "value": stats.get(target.pk, {}).get(metric, 0),
        }

    ranks = [
        rank_card("Stories written", story_rank, "stories"),
        rank_card("Views received", view_rank, "views"),
        rank_card("Stories read", read_rank, "reads"),
    ]
    mean_position = (
        story_rank.get(target.pk, len(pool))
        + view_rank.get(target.pk, len(pool))
        + read_rank.get(target.pk, len(pool))
    ) / 3
    overall = {
        "position": overall_rank.get(target.pk, len(pool) or 1),
        "total": len(pool),
        "average": math.floor(mean_position + 0.5),
    }

    category_rows = []
    for category, by_author in category_metrics.items():
        target_metrics = by_author.get(target.pk, {"stories": 0, "views": 0})
        if not target_metrics["stories"] and not target_metrics["views"]:
            continue

        def category_order(metric):
            return sorted(
                pool,
                key=lambda author: (
                    -by_author.get(author.pk, {}).get(metric, 0),
                    -by_author.get(
                        author.pk,
                        {"stories": 0, "views": 0},
                    ).get("views" if metric == "stories" else "stories", 0),
                    author.pk,
                ),
            )

        story_order = category_order("stories")
        view_order = category_order("views")
        category_rows.append(
            {
                "category": category,
                "stories": target_metrics["stories"],
                "story_rank": next(
                    (index for index, author in enumerate(story_order, 1) if author.pk == target.pk),
                    len(pool) or 1,
                ),
                "views": target_metrics["views"],
                "view_rank": next(
                    (index for index, author in enumerate(view_order, 1) if author.pk == target.pk),
                    len(pool) or 1,
                ),
                "rank_total": len(pool),
            }
        )
    category_rows.sort(key=lambda row: (-row["stories"], -row["views"], row["category"]))
    top_category = (
        {
            "name": category_rows[0]["category"],
            "stories": category_rows[0]["stories"],
        }
        if category_rows
        else None
    )

    bucket_dates = _bucket_dates(chart_start, today, bucket_key)
    chart_counts = {
        "stories": {
            key: value
            for key, value in _grouped_buckets(
                Blog.objects.filter(
                    author=target,
                    date_created__gte=cutoff,
                    date_created__lte=now,
                ),
                "date_created",
                bucket_key,
            ).items()
        },
        "views": _grouped_buckets(
            StoryView.objects.filter(
                blog__author=target,
                created_at__gte=cutoff,
                created_at__lte=now,
            ),
            "created_at",
            bucket_key,
        ),
    }
    for blog_id, occurred_at in pending:
        owner = blog_owners.get(blog_id)
        if owner is None or owner[0] != target.pk:
            continue
        moment = datetime.fromtimestamp(occurred_at, tz=dt_timezone.utc)
        bucket = _bucket_start(moment, bucket_key)
        if bucket is not None:
            chart_counts["views"][bucket] = chart_counts["views"].get(bucket, 0) + 1

    trend = {
        "labels": [f"{day:%b} {day.day}" for day in bucket_dates],
        "series": [
            {
                "key": key,
                "label": label,
                "values": [chart_counts[key].get(day, 0) for day in bucket_dates],
            }
            for key, label in (
                ("views", "Views"),
                ("stories", "Stories published"),
            )
        ],
    }
    trend_rows = [
        {
            "label": label,
            "views": chart_counts["views"].get(day, 0),
            "stories": chart_counts["stories"].get(day, 0),
        }
        for label, day in zip(trend["labels"], bucket_dates)
    ]

    kpis = {
        "stories": stats.get(target.pk, {}).get("stories", 0),
        "views": stats.get(target.pk, {}).get("views", 0),
        "likes": BlogLike.objects.filter(
            blog__author=target,
            created_at__gte=cutoff,
            created_at__lte=now,
        ).count(),
        "comments": Comment.objects.filter(
            blog__author=target,
            date_created__gte=cutoff,
            date_created__lte=now,
        ).count(),
        "bookmarks": Bookmark.objects.filter(
            blog__author=target,
            created_at__gte=cutoff,
            created_at__lte=now,
        ).count(),
        "reads": stats.get(target.pk, {}).get("reads", 0),
    }

    return {
        "range_key": range_key,
        "range_options": RANGE_OPTIONS,
        "bucket_key": bucket_key,
        "bucket_options": BUCKET_OPTIONS,
        "author": target,
        "author_name": name,
        "kpis": kpis,
        "ranks": ranks,
        "overall": overall,
        "category_rows": category_rows,
        "top_category": top_category,
        "trend": trend,
        "trend_rows": trend_rows,
        "has_author_profile": StaffProfile.objects.filter(auth=target).exists(),
    }
