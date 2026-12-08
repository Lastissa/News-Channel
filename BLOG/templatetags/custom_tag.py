from django import template
from django.utils import timezone

register = template.Library()

@register.filter
def before_at(value):
    """RETURN ONLY THE LASTISSA AND REMVE THE DOMAIN OF @GMAIL.COM"""
    return value.split('@')[0]


@register.filter
def in_list(value, collection):
    """`{{ comment.id|in_list:liked_comment_ids }}` -> True when the id is in the list."""
    return value in (collection or [])


@register.filter
def days_ago(value):
    """`{{ story.date_created|days_ago }}` -> today, yesterday or "x days ago".
    Counts calendar days in the site time zone, not 24 hour blocks."""
    if not value:
        return ""
    days = (timezone.localdate() - timezone.localdate(value)).days
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    return f"{days} days ago"
