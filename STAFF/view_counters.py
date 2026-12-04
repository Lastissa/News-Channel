"""Cache-first counters for author portfolio views and /personalized/ visits.

A page request never touches the database for these numbers. It appends one
tiny event to a lock-free queue in the cache (one atomic ``incr`` to claim a
slot, one ``set`` to fill it). The ``/health`` probe calls
:func:`flush_pending_views`, which folds every queued event into one
``PortfolioViewDay`` / ``PersonalizedVisitDay`` row per author (or reader) per
day, in a single transaction.

Each event owns its own cache key, so two requests can never overwrite each
other (no read-modify-write of a shared list, no lock to wait on). If the
flush fails the pointer does not move, the events stay queued and the next
probe retries them; they are never written twice.

Analytics screens add the still-queued events to the database rows, so a
number is not missing just because the probe has not run yet.

The project's default cache is used. Redis gives one shared queue for every
worker; the LocMem fallback is per process, which is fine for local work but
needs Redis for exact counts on more than one server (same note as
SERVICE_INTERNAL.analytics_buffer).
"""

from __future__ import annotations

from collections import Counter
from datetime import date, timedelta

from django.core.cache import cache
from django.db import IntegrityError, transaction
from django.db.models import F
from django.utils import timezone

from SERVICE_INTERNAL.abstract import error_logger, get_client_ip, info_logger, is_bot_request

KIND_PORTFOLIO = "portfolio"
KIND_PERSONALIZED = "personalized"

_SEQ_KEY = "viewcount:seq:v1"
_FLUSHED_KEY = "viewcount:flushed:v1"
_FLUSH_LOCK_KEY = "viewcount:flush:lock"
_SLOT_KEY = "viewcount:slot:v1:{}"
_IP_KEY = "viewcount:portfolio:ip:{author_id}:{ip}"

#   A queued event that nobody flushed in two days is dropped by the cache
#   itself, so a dead probe can never grow the cache without limit.
_SLOT_TTL = 60 * 60 * 48
_FLUSH_LOCK_SECONDS = 60
#   One flush handles at most this many events; the rest wait for the next
#   probe (every 10 minutes), so a single probe stays short.
_MAX_PER_FLUSH = 5000
#   Analytics reads never scan more than this many queued events.
_MAX_PENDING_READ = 5000

#   One portfolio view per IP per author inside this many seconds. A quick page
#   refresh from the same address does not add to the count.
PORTFOLIO_IP_WINDOW_SECONDS = 5


def _next_slot():
    """Claim the next queue position, or None when the cache cannot say."""
    try:
        return cache.incr(_SEQ_KEY)
    except ValueError:
        #   First event ever, or the cache was cleared. add() is a no-op when
        #   another request created the key a moment earlier.
        cache.add(_SEQ_KEY, 0, timeout=None)
        try:
            return cache.incr(_SEQ_KEY)
        except ValueError:
            return None
    except Exception as exc:
        error_logger(msg=f"VIEW COUNTER: could not claim a slot: {exc}")
        return None


def _queue_event(kind, subject_id):
    """Queue one +1 for ``subject_id`` (author id or reader id). Never raises."""
    try:
        slot = _next_slot()
        if not slot:
            return False
        cache.set(
            _SLOT_KEY.format(slot),
            {"kind": kind, "id": int(subject_id), "day": timezone.localdate().isoformat()},
            timeout=_SLOT_TTL,
        )
        return True
    except Exception as exc:
        error_logger(msg=f"VIEW COUNTER: event dropped ({kind} {subject_id}): {exc}")
        return False


def record_personalized_visit(user):
    """+1 for a signed-in reader opening /personalized/."""
    if user is None or not getattr(user, "is_authenticated", False) or not user.pk:
        return False
    return _queue_event(KIND_PERSONALIZED, user.pk)


def record_portfolio_view(request, author):
    """+1 for one author's portfolio, unless the visit should not count.

    Not counted: the author looking at their own portfolio, bots and crawlers,
    and a second visit from the same IP inside PORTFOLIO_IP_WINDOW_SECONDS
    (a quick refresh). Returns True only when a view was queued.
    """
    user = getattr(request, "user", None)
    if user is not None and getattr(user, "is_authenticated", False) and user.pk == author.pk:
        return False
    if is_bot_request(request):
        return False
    try:
        ip = get_client_ip(request) or "unknown"
        #   add() is atomic: only the first visit in the window creates the
        #   key, and a refresh does not extend it, so the limit is a fixed
        #   "one per 5 seconds" and not a window that keeps sliding.
        if not cache.add(
            _IP_KEY.format(author_id=author.pk, ip=ip),
            1,
            timeout=PORTFOLIO_IP_WINDOW_SECONDS,
        ):
            return False
    except Exception as exc:
        error_logger(msg=f"VIEW COUNTER: ip limiter failed, view not counted: {exc}")
        return False
    return _queue_event(KIND_PORTFOLIO, author.pk)


def _slot_range():
    """(first, last) queue positions that have not been flushed yet."""
    last = int(cache.get(_SEQ_KEY) or 0)
    flushed = int(cache.get(_FLUSHED_KEY) or 0)
    #   The cache was emptied while a flushed marker survived elsewhere: the
    #   counter restarted below the marker, so start over from 1.
    if flushed > last:
        flushed = 0
    return flushed + 1, last


def pending_events(limit=_MAX_PENDING_READ):
    """Queued, not yet flushed events as dicts (kind, id, day)."""
    first, last = _slot_range()
    if last < first:
        return []
    last = min(last, first + limit - 1)
    found = cache.get_many([_SLOT_KEY.format(slot) for slot in range(first, last + 1)])
    return [row for row in found.values() if isinstance(row, dict)]


def pending_counts(kind):
    """{(subject_id, date): count} for the queued events of one kind."""
    counts = Counter()
    for row in pending_events():
        if row.get("kind") != kind:
            continue
        try:
            day = date.fromisoformat(row.get("day", ""))
            counts[(int(row["id"]), day)] += 1
        except (KeyError, TypeError, ValueError):
            continue
    return counts


def _add_to_row(model, subject_field, subject_id, day, amount):
    """Add ``amount`` to the (subject, day) row, creating it when missing."""
    lookup = {f"{subject_field}_id": subject_id, "day": day}
    if model.objects.filter(**lookup).update(count=F("count") + amount):
        return
    try:
        with transaction.atomic():
            model.objects.create(count=amount, **lookup)
    except IntegrityError:
        #   Either another worker created the row a moment ago (add to it), or
        #   the account no longer exists (nothing to add to, drop it).
        model.objects.filter(**lookup).update(count=F("count") + amount)


def flush_pending_views():
    """Write queued events to the database. Called from the /health probe.

    All rows go in one transaction and the queue pointer moves only after it
    commits, so a failure leaves every event queued for the next probe and no
    event is ever counted twice. Returns a small dict for logging.
    """
    result = {"portfolio": 0, "personalized": 0, "flushed": False}
    if not cache.add(_FLUSH_LOCK_KEY, "1", timeout=_FLUSH_LOCK_SECONDS):
        return result

    from AUTHENTICATION.models import Auth
    from STAFF.models import PersonalizedVisitDay, PortfolioViewDay

    try:
        first, last = _slot_range()
        if last < first:
            result["flushed"] = True
            return result

        end = min(last, first + _MAX_PER_FLUSH - 1)
        keys = [_SLOT_KEY.format(slot) for slot in range(first, end + 1)]
        found = cache.get_many(keys)

        portfolio = Counter()
        personalized = Counter()
        for key in keys:
            row = found.get(key)
            if not isinstance(row, dict):
                continue   #   expired or evicted: nothing to write
            try:
                day = date.fromisoformat(row["day"])
                subject_id = int(row["id"])
            except (KeyError, TypeError, ValueError):
                continue
            if row.get("kind") == KIND_PORTFOLIO:
                portfolio[(subject_id, day)] += 1
            elif row.get("kind") == KIND_PERSONALIZED:
                personalized[(subject_id, day)] += 1

        #   An event for an account that was deleted after the visit has no
        #   row to belong to. Foreign keys are checked when the transaction
        #   commits, so one such event would fail the whole batch every time
        #   it is retried. Dropping it here keeps the queue moving.
        known_ids = set(
            Auth.everyone.filter(
                pk__in={subject_id for subject_id, _ in portfolio}
                | {subject_id for subject_id, _ in personalized}
            ).values_list("pk", flat=True)
        )
        portfolio = Counter({key: n for key, n in portfolio.items() if key[0] in known_ids})
        personalized = Counter({key: n for key, n in personalized.items() if key[0] in known_ids})

        with transaction.atomic():
            for (author_id, day), amount in portfolio.items():
                _add_to_row(PortfolioViewDay, "author", author_id, day, amount)
            for (user_id, day), amount in personalized.items():
                _add_to_row(PersonalizedVisitDay, "user", user_id, day, amount)

        #   Committed. Move the pointer first, then free the slots: if the
        #   delete fails the slots simply expire, they are never re-read.
        cache.set(_FLUSHED_KEY, end, timeout=None)
        cache.delete_many(keys)
        result["portfolio"] = sum(portfolio.values())
        result["personalized"] = sum(personalized.values())
        result["flushed"] = end >= last
        if result["portfolio"] or result["personalized"]:
            info_logger(
                msg=(
                    "VIEW COUNTER FLUSH: "
                    f"portfolio={result['portfolio']} personalized={result['personalized']}"
                )
            )
        return result
    except Exception as exc:
        error_logger(msg=f"VIEW COUNTER FLUSH FAILED (events kept in cache): {exc}")
        return result
    finally:
        cache.delete(_FLUSH_LOCK_KEY)


def portfolio_views_today(author_id):
    """Views of one author's portfolio today: database plus still queued."""
    from STAFF.models import PortfolioViewDay

    today = timezone.localdate()
    stored = (
        PortfolioViewDay.objects.filter(author_id=author_id, day=today)
        .values_list("count", flat=True)
        .first()
        or 0
    )
    return stored + pending_counts(KIND_PORTFOLIO).get((int(author_id), today), 0)


def daily_totals(model, subject_field, kind, start, end):
    """Per-day ``{day: {"total": int, "subjects": {id: int}}}`` for [start, end].

    Database rows and queued events are merged, so the chart agrees with the
    table whether or not the last probe has run.
    """
    days = {}

    def bucket(day):
        return days.setdefault(day, {"total": 0, "subjects": {}})

    rows = model.objects.filter(day__gte=start, day__lte=end).values_list(
        f"{subject_field}_id", "day", "count"
    )
    for subject_id, day, count in rows:
        slot = bucket(day)
        slot["total"] += count
        slot["subjects"][subject_id] = slot["subjects"].get(subject_id, 0) + count

    for (subject_id, day), count in pending_counts(kind).items():
        if day < start or day > end:
            continue
        slot = bucket(day)
        slot["total"] += count
        slot["subjects"][subject_id] = slot["subjects"].get(subject_id, 0) + count
    return days


def day_window(day, length=14):
    """The ``length`` days that end on ``day`` (oldest first)."""
    return [day - timedelta(days=offset) for offset in range(length - 1, -1, -1)]
