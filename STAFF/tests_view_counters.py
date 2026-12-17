"""Cache-first portfolio view and /personalized/ visit counters.

Covers the queue + /health flush (STAFF.view_counters), the author-only
"viewed today" line, the admin day-by-day fragments, the hero/feed duplicate
fix and the author link on story cards. Runs on an isolated cache so queued
events never leak between tests.
"""
from datetime import timedelta
from unittest import mock

from django.core.cache import cache
from django.test import RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from AUTHENTICATION.models import Auth
from BLOG.models import Blog
from HOME.models import ReadingHistory
from HOME.views import _personalized_feed_queryset, _personalized_hero_stories
from STAFF import view_counters
from STAFF.models import PersonalizedVisitDay, PortfolioViewDay, StaffProfile

ISOLATED_CACHE = {
    "default": {
        "BACKEND": "django.core.cache.backends.locmem.LocMemCache",
        "LOCATION": "view-counter-tests",
    }
}
BROWSER = "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 Chrome/126 Safari/537.36"


def _request(ip="10.0.0.1", user=None, agent=BROWSER):
    request = RequestFactory().get("/portfolio/x/", HTTP_USER_AGENT=agent, REMOTE_ADDR=ip)
    request.user = user if user is not None else mock.Mock(is_authenticated=False, pk=None)
    return request


@override_settings(CACHES=ISOLATED_CACHE)
class ViewCounterTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("AUTHENTICATION.signals._try_send_login_email")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.author = Auth.objects.create_user(email="author@example.com", is_staff=True)
        self.profile = StaffProfile.objects.create(auth=self.author, full_name="Ada Writer", gender="F")
        self.reader = Auth.objects.create_user(email="reader@example.com")
        self.today = timezone.localdate()

    # ---- recording rules -------------------------------------------------

    def test_portfolio_view_is_queued_not_written(self):
        self.assertTrue(view_counters.record_portfolio_view(_request(), self.author))
        self.assertEqual(PortfolioViewDay.objects.count(), 0)
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 1)

    def test_author_own_visit_is_not_counted(self):
        request = _request(user=self.author)
        self.assertFalse(view_counters.record_portfolio_view(request, self.author))
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 0)

    def test_same_ip_refresh_inside_five_seconds_counts_once(self):
        self.assertTrue(view_counters.record_portfolio_view(_request(ip="9.9.9.9"), self.author))
        self.assertFalse(view_counters.record_portfolio_view(_request(ip="9.9.9.9"), self.author))
        self.assertFalse(view_counters.record_portfolio_view(_request(ip="9.9.9.9"), self.author))
        self.assertTrue(view_counters.record_portfolio_view(_request(ip="8.8.8.8"), self.author))
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 2)

    def test_same_ip_counts_again_after_the_window(self):
        view_counters.record_portfolio_view(_request(ip="9.9.9.9"), self.author)
        cache.delete(view_counters._IP_KEY.format(author_id=self.author.pk, ip="9.9.9.9"))
        self.assertTrue(view_counters.record_portfolio_view(_request(ip="9.9.9.9"), self.author))
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 2)

    def test_ip_window_is_per_author(self):
        other = Auth.objects.create_user(email="other@example.com", is_staff=True)
        self.assertTrue(view_counters.record_portfolio_view(_request(ip="9.9.9.9"), self.author))
        self.assertTrue(view_counters.record_portfolio_view(_request(ip="9.9.9.9"), other))

    def test_bots_are_not_counted(self):
        request = _request(agent="Googlebot/2.1 (+http://www.google.com/bot.html)")
        self.assertFalse(view_counters.record_portfolio_view(request, self.author))
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 0)

    def test_keeable_bot_is_not_counted(self):
        request = _request(agent="Keeable/1.0")
        self.assertFalse(view_counters.record_portfolio_view(request, self.author))
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 0)

    def test_anonymous_personalized_visit_is_ignored(self):
        self.assertFalse(view_counters.record_personalized_visit(mock.Mock(is_authenticated=False, pk=None)))
        self.assertFalse(view_counters.record_personalized_visit(None))

    # ---- flush -----------------------------------------------------------

    def test_flush_folds_events_into_one_row_per_day(self):
        for ip in ("1.1.1.1", "2.2.2.2", "3.3.3.3"):
            view_counters.record_portfolio_view(_request(ip=ip), self.author)
        for _ in range(2):
            view_counters.record_personalized_visit(self.reader)

        result = view_counters.flush_pending_views()

        self.assertTrue(result["flushed"])
        self.assertEqual(PortfolioViewDay.objects.get(author=self.author, day=self.today).count, 3)
        self.assertEqual(PersonalizedVisitDay.objects.get(user=self.reader, day=self.today).count, 2)

    def test_second_flush_never_counts_an_event_twice(self):
        view_counters.record_portfolio_view(_request(), self.author)
        view_counters.flush_pending_views()
        view_counters.flush_pending_views()
        self.assertEqual(PortfolioViewDay.objects.get(author=self.author).count, 1)

    def test_flush_adds_to_an_existing_row(self):
        PortfolioViewDay.objects.create(author=self.author, day=self.today, count=10)
        view_counters.record_portfolio_view(_request(), self.author)
        view_counters.flush_pending_views()
        self.assertEqual(PortfolioViewDay.objects.get(author=self.author).count, 11)

    def test_readout_is_database_plus_queue_with_no_double_count(self):
        PortfolioViewDay.objects.create(author=self.author, day=self.today, count=5)
        view_counters.record_portfolio_view(_request(), self.author)
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 6)
        view_counters.flush_pending_views()
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 6)

    def test_failed_flush_keeps_events_and_retries(self):
        view_counters.record_portfolio_view(_request(), self.author)
        with mock.patch("STAFF.view_counters._add_to_row", side_effect=RuntimeError("db down")):
            result = view_counters.flush_pending_views()
        self.assertFalse(result["flushed"])
        self.assertEqual(PortfolioViewDay.objects.count(), 0)
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 1)

        view_counters.flush_pending_views()
        self.assertEqual(PortfolioViewDay.objects.get(author=self.author).count, 1)

    def test_event_for_a_deleted_account_does_not_block_the_queue(self):
        gone = Auth.objects.create_user(email="gone@example.com")
        view_counters.record_personalized_visit(gone)
        view_counters.record_personalized_visit(self.reader)
        gone_id = gone.pk
        gone.delete()

        result = view_counters.flush_pending_views()

        self.assertTrue(result["flushed"])
        self.assertFalse(PersonalizedVisitDay.objects.filter(user_id=gone_id).exists())
        self.assertEqual(PersonalizedVisitDay.objects.get(user=self.reader).count, 1)

    def test_health_probe_runs_the_flush(self):
        view_counters.record_portfolio_view(_request(), self.author)
        response = self.client.get("/health/")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(PortfolioViewDay.objects.get(author=self.author).count, 1)

    def test_events_keep_the_day_they_happened_on(self):
        yesterday = self.today - timedelta(days=1)
        with mock.patch("STAFF.view_counters.timezone.localdate", return_value=yesterday):
            view_counters.record_portfolio_view(_request(ip="4.4.4.4"), self.author)
        view_counters.record_portfolio_view(_request(ip="5.5.5.5"), self.author)
        view_counters.flush_pending_views()
        self.assertEqual(PortfolioViewDay.objects.get(day=yesterday).count, 1)
        self.assertEqual(PortfolioViewDay.objects.get(day=self.today).count, 1)

    # ---- portfolio page --------------------------------------------------

    def test_portfolio_page_counts_a_visitor_and_shows_the_line_to_the_author_only(self):
        url = reverse("staff:portfolio", args=[self.profile.slug])

        visitor = self.client.get(url, HTTP_USER_AGENT=BROWSER, REMOTE_ADDR="7.7.7.7")
        self.assertEqual(visitor.status_code, 200)
        self.assertNotContains(visitor, "viewed your portfolio today")
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 1)

        self.client.force_login(self.author)
        own = self.client.get(url, HTTP_USER_AGENT=BROWSER, REMOTE_ADDR="6.6.6.6")
        self.assertContains(own, "person has")
        self.assertContains(own, "viewed your portfolio today")
        #   Looking at your own page, again and again, never adds to the count.
        self.client.get(url, HTTP_USER_AGENT=BROWSER, REMOTE_ADDR="6.6.6.6")
        self.assertEqual(view_counters.portfolio_views_today(self.author.pk), 1)

    def test_own_line_sits_before_latest_updates(self):
        self.client.force_login(self.author)
        body = self.client.get(
            reverse("staff:portfolio", args=[self.profile.slug]), HTTP_USER_AGENT=BROWSER
        ).content.decode()
        self.assertLess(body.index("viewed your portfolio today"), body.index("Latest updates"))

    # ---- personalized page ----------------------------------------------

    def test_personalized_shell_counts_the_signed_in_reader(self):
        self.client.force_login(self.reader)
        self.assertEqual(self.client.get(reverse("home:personalized")).status_code, 200)
        self.client.get(reverse("home:personalized"))
        view_counters.flush_pending_views()
        self.assertEqual(PersonalizedVisitDay.objects.get(user=self.reader).count, 2)

    def test_personalized_guest_page_is_not_counted(self):
        self.client.get(reverse("home:personalized"))
        self.assertEqual(view_counters.pending_events(), [])


@override_settings(CACHES=ISOLATED_CACHE)
class AdminVisitFragmentTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("AUTHENTICATION.signals._try_send_login_email")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.admin = Auth.objects.create_admin(email="admin@example.com")
        self.author = Auth.objects.create_user(email="writer@example.com", is_staff=True)
        StaffProfile.objects.create(auth=self.author, full_name="Ada Writer", gender="F")
        self.reader = Auth.objects.create_user(email="reader@example.com")
        self.today = timezone.localdate()

    def test_non_admin_is_refused(self):
        self.client.force_login(self.reader)
        for name in ("control:analytics_personalized_visits", "control:analytics_portfolio_views"):
            self.assertEqual(self.client.get(reverse(name)).status_code, 403)

    def test_personalized_fragment_lists_readers_and_navigates_days(self):
        yesterday = self.today - timedelta(days=1)
        PersonalizedVisitDay.objects.create(user=self.reader, day=yesterday, count=4)
        view_counters.record_personalized_visit(self.reader)   #   still queued

        self.client.force_login(self.admin)
        url = reverse("control:analytics_personalized_visits")

        today_html = self.client.get(url)
        self.assertEqual(today_html.status_code, 200)
        self.assertEqual(today_html.context["visits"]["total"], 1)
        self.assertEqual(today_html.context["visits"]["rows"][0]["count"], 1)
        self.assertIsNone(today_html.context["visits"]["next_day"])
        self.assertContains(today_html, "analytics-personalized-chart-data")

        back = self.client.get(url, {"day": yesterday.isoformat()})
        self.assertEqual(back.context["visits"]["total"], 4)
        self.assertEqual(back.context["visits"]["next_day"], self.today)
        chart = back.context["visits"]["chart"]
        self.assertEqual(len(chart["labels"]), 14)
        self.assertEqual(chart["series"][0]["values"][-1], 4)       #   window ends on the chosen day
        self.assertEqual(chart["series"][1]["values"][-1], 1)       #   one reader

    def test_bad_or_future_day_falls_back_to_today(self):
        self.client.force_login(self.admin)
        url = reverse("control:analytics_personalized_visits")
        future = (self.today + timedelta(days=9)).isoformat()
        for raw in (future, "2026-13-45", "garbage"):
            response = self.client.get(url, {"day": raw})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response.context["visits"]["day"], self.today)

    def test_portfolio_fragment_shows_day_and_all_time(self):
        PortfolioViewDay.objects.create(author=self.author, day=self.today - timedelta(days=3), count=7)
        PortfolioViewDay.objects.create(author=self.author, day=self.today, count=2)
        view_counters.record_portfolio_view(_request(ip="3.3.3.3"), self.author)

        self.client.force_login(self.admin)
        response = self.client.get(reverse("control:analytics_portfolio_views"))

        self.assertEqual(response.status_code, 200)
        row = response.context["visits"]["rows"][0]
        self.assertEqual(row["name"], "Ada Writer")
        self.assertEqual(row["count"], 3)        #   2 stored + 1 queued
        self.assertEqual(row["all_time"], 10)
        self.assertContains(response, "All time")

    def test_empty_day_renders_a_message(self):
        self.client.force_login(self.admin)
        response = self.client.get(reverse("control:analytics_portfolio_views"))
        self.assertContains(response, "No portfolio was viewed")

    def test_pages_embed_the_new_sections(self):
        self.client.force_login(self.admin)
        story_page = self.client.get(reverse("control:story_lytics"))
        self.assertContains(story_page, reverse("control:analytics_personalized_visits"))
        author_page = self.client.get(reverse("control:author_lytics"))
        self.assertContains(author_page, reverse("control:analytics_portfolio_views"))


@override_settings(CACHES=ISOLATED_CACHE)
class PersonalizedDuplicateAndBylineTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("AUTHENTICATION.signals._try_send_login_email")
        patcher.start()
        self.addCleanup(patcher.stop)

        self.author = Auth.objects.create_user(email="byline@example.com", is_staff=True)
        self.profile = StaffProfile.objects.create(auth=self.author, full_name="Ada Writer", gender="F")
        self.reader = Auth.objects.create_user(email="reader@example.com")

        self.read = [
            Blog.objects.create(author=self.author, heading=f"Read story {i}", category="NEWS", content="c")
            for i in range(5)
        ]
        for story in self.read:
            ReadingHistory.objects.create(user=self.reader, blog=story)
        self.unread = [
            Blog.objects.create(author=self.author, heading=f"Fresh story {i}", category="NEWS", content="c")
            for i in range(9)
        ]

    def test_feed_never_repeats_a_hero_story(self):
        recent = [row.blog for row in ReadingHistory.objects.filter(user=self.reader)]
        hero_ids = {story.id for story in _personalized_hero_stories(recent)}
        self.assertEqual(len(hero_ids), 5)
        self.assertEqual(hero_ids, set(_personalized_hero_stories(recent, ids_only=True)))

        feed_ids = {story.id for story in _personalized_feed_queryset(self.reader, recent)}
        self.assertFalse(hero_ids & feed_ids)
        #   The four unread stories that are not in the hero are still offered.
        self.assertEqual(len(feed_ids & {story.id for story in self.unread}), 4)

    def test_feed_endpoint_pages_never_contain_a_hero_story(self):
        self.client.force_login(self.reader)
        hero = self.client.get(reverse("home:personalized_hero"))
        hero_ids = {story.id for story in hero.context["featured_posts"]}
        self.assertEqual(len(hero_ids), 5)

        seen = set()
        page = 1
        while page:
            response = self.client.get(reverse("home:personalized_feed"), {"page": page})
            seen |= {story.id for story in response.context["feed_items"]}
            page = response["X-Personalized-Next-Page"]
        self.assertFalse(hero_ids & seen)

    def test_story_card_byline_links_to_the_portfolio(self):
        response = self.client.get(reverse("home:home"))
        link = reverse("staff:portfolio", args=[self.profile.slug])
        self.assertContains(response, f'href="{link}"')
        self.assertContains(response, "story-card-byline--link")

    def test_card_without_a_portfolio_stays_plain_text(self):
        plain = Auth.objects.create_user(email="plain@example.com")      #   not staff level
        Blog.objects.create(author=plain, heading="Plain author story", category="NEWS", content="c")
        response = self.client.get(reverse("home:category", args=["news"]))
        self.assertContains(response, "story-card-byline")
        story = [s for s in response.context["page_obj"].object_list if s.author_id == plain.pk][0]
        self.assertEqual(story.author_portfolio_url, "")

    def test_card_query_count_does_not_grow_with_more_authors(self):
        """The byline link reads the prefetched profile, so more distinct
        authors on the page must not add a query per card."""
        from django.db import connection
        from django.test.utils import CaptureQueriesContext

        def home_queries():
            cache.clear()
            with CaptureQueriesContext(connection) as ctx:
                self.client.get(reverse("home:category", args=["news"]))
            return len(ctx)

        home_queries()   #   warm-up: one-time lazy work (site settings, categories) is not per card
        before = home_queries()
        for index in range(6):
            writer = Auth.objects.create_user(email=f"extra{index}@example.com", is_staff=True)
            StaffProfile.objects.create(auth=writer, full_name=f"Extra Writer {index}", gender="O")
            Blog.objects.create(author=writer, heading=f"Extra story {index}", category="NEWS", content="c")
        self.assertEqual(home_queries(), before)
