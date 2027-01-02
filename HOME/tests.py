import itertools
import json
from datetime import timedelta
from types import SimpleNamespace
from unittest import mock
from urllib.parse import parse_qs, urlsplit
from xml.etree import ElementTree

from django.core.files.uploadedfile import SimpleUploadedFile
from django.core.cache import cache
from django.db import connection
from django.db.models import Q
from django.test import RequestFactory, TestCase, override_settings
from django.test.utils import CaptureQueriesContext
from django.templatetags.static import static
from django.urls import reverse
from django.utils import dateformat, timezone

from ADMIN.models import SiteSettings
from ARCHIVE.models import ArchiveImage
from AUTHENTICATION.models import Auth
from BLOG.models import Blog, Category, get_category_choices, refresh_category_cache
from HOME.models import ReadingHistory, CategorySubscription, CategorySubscription
from Partner.models import AdvertEvent, AdvertImage, AdvertLandingPage, AdvertLead, AdvertReference
from SERVICE_INTERNAL import email_batch
from SERVICE_INTERNAL.cache_keys import HOME_PAGE_HTML_CACHE_KEY
from SERVICE_INTERNAL.config import About, custom_context_processors
from SERVICE_INTERNAL.hosts import canonical_origin
from SERVICE_INTERNAL.email_single import (
    _try_send_new_comment_email,
    _try_send_new_follower_email,
    _try_send_story_like_email,
)
from STAFF.models import AuthorFollow, StaffProfile


_counter = itertools.count(1)


#   A complete, source-attributed body. The editor now blocks a body under 100
#   words and warns below the 300-word target, and it warns when a story names no
#   source (SERVICE_INTERNAL/story_validation.py). Tests that expect a clean
#   publish use this: it is over 300 words and carries a "Source:" line, so it
#   produces no warnings at all.
PUBLISHABLE_BODY = (
    "The university transport office confirmed on Monday that the revised campus shuttle routes will begin "
    "operating next week, ending weeks of uncertainty for students who depend on the service to reach lectures "
    "on time.\n\n"
    "### What changes\n\n"
    "Under the new arrangement, buses will serve the north and south campuses throughout the day, with the first "
    "departure moved earlier to match the morning lecture schedule. Officials said the number of vehicles on the "
    "busiest routes will increase from six to nine, and a supervisor will be stationed at each terminal to keep "
    "departures on time. Current fares remain unchanged, and the office said any future adjustment will be "
    "announced at least two weeks in advance so that students can plan their budgets. The revised timetable also "
    "adds a late evening service on weekdays for students who stay behind for practical classes and library work.\n\n"
    "### Why it matters\n\n"
    "The shuttle service carries thousands of students every day, and delays in the past have forced many to miss "
    "the first lecture of the morning or to arrive late for examinations. Student leaders welcomed the change but "
    "asked the university to publish the full timetable online so that commuters can check it before leaving their "
    "hostels. The office said the timetable will be posted on the university website and on notice boards at the "
    "main gates, and that drivers will receive a copy at the start of every shift.\n\n"
    "### What students should do\n\n"
    "Students who use the service are advised to check the new timetable before classes resume and to arrive at "
    "their terminal a few minutes early, especially during the first week when demand is usually highest. "
    "Complaints about missed or overcrowded buses can be filed at the transport office, and officials promised to "
    "review the feedback after the first month of operation. The office also said a short survey will be shared "
    "with student leaders so that routes can be adjusted where demand is strongest.\n\n"
    "Source: University transport office briefing, 13 October 2026."
)


#   A real but short report between the 100-word floor and the 300-word target, and
#   with no source. It must be CONFIRMED (409), never blocked (400).
CONFIRMABLE_BODY = (
    "The university's transport office said the revised campus shuttle routes will begin operating next week, "
    "ending weeks of uncertainty for students who depend on the service to reach lectures on time. Buses will "
    "serve the north and south campuses throughout the day, and the first departure will move earlier to match "
    "the morning lecture schedule. Current fares remain unchanged, and officials said the timetable will be "
    "posted on the university website and on notice boards at the main gates. Student leaders welcomed the "
    "change and asked the office to review the routes again after the first month of operation."
)


class QuietTestCase(TestCase):
    """force_login fires AUTHENTICATION.signals.track_login, which sends a real
    "New login" email through Resend. Tests must never email anyone, so that
    one call is stubbed out for every test in a subclass."""

    def setUp(self):
        super().setUp()
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("AUTHENTICATION.signals._try_send_login_email")
        patcher.start()
        self.addCleanup(patcher.stop)


def make_staff(email="editor@example.com"):
    user = Auth.objects.create_user(email=email, is_staff=True)
    StaffProfile.objects.create(auth=user, gender="M", full_name="Test Editor", get_blog_notification=False)
    return user


def make_story(author, heading="Original Heading", category="GENERAL", **extra):
    data = dict(
        author=author,
        heading=heading,
        category=category,
        content="Original content.",
        image_1="https://example.com/original.jpg",
        image_info="Original caption.",
    )
    data.update(extra)
    return Blog.objects.create(**data)


class HomeHeadingSemanticsTests(QuietTestCase):
    def setUp(self):
        super().setUp()
        self.author = make_staff()

    def test_editorial_team_is_a_standalone_primary_nav_item(self):
        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'<li class="editorial-team-tag"><a href="{reverse("editorial_team")}">Editorial team</a></li>',
        )

    def test_home_carousel_has_one_h1_for_its_lead_story(self):
        make_story(self.author, heading="Lead story headline")
        make_story(self.author, heading="Second featured headline")

        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f"{About.project_name} is a Nigerian digital news platform providing reliable, timely and relevant news, updates, educational related services and stories for readers in Nigeria and beyond.",
        )
        self.assertEqual(response.content.count(b"<h1"), 1)
        lead_heading = Blog.objects.order_by("-date_created").first().heading
        h1_text = response.content.decode().split("<h1", 1)[1].split("</h1>", 1)[0]
        self.assertIn(lead_heading, h1_text)

    def test_filtered_results_redirect_to_the_search_page(self):
        make_story(self.author, heading="UNILORIN admission update")

        response = self.client.get(reverse("home:home"), {"q": "UNILORIN"})

        #   The old /?q= URL permanently moves to the indexable search page.
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], f"{reverse('home:search')}?q=UNILORIN")

        results = self.client.get(reverse("home:search"), {"q": "UNILORIN"})
        self.assertEqual(results.status_code, 200)
        self.assertEqual(results.content.count(b"<h1"), 1)
        self.assertContains(results, 'id="headline"')
        self.assertContains(results, "UNILORIN")

    def test_home_cache_is_invalidated_when_a_story_is_edited(self):
        story = make_story(self.author, heading="Cached headline")
        response = self.client.get(reverse("home:home"))
        self.assertContains(response, "Cached headline")
        self.assertIsNotNone(cache.get("home_page_blogs_v2"))
        self.assertIsNotNone(cache.get(HOME_PAGE_HTML_CACHE_KEY))

        with self.captureOnCommitCallbacks(execute=True):
            make_story(self.author, heading="Uploaded headline")

        self.assertIsNone(cache.get("home_page_blogs_v2"))
        self.assertIsNone(cache.get(HOME_PAGE_HTML_CACHE_KEY))
        response = self.client.get(reverse("home:home"))
        self.assertContains(response, "Uploaded headline")

        with self.captureOnCommitCallbacks(execute=True):
            story.heading = "Updated headline"
            story.save(update_fields=["heading"])

        self.assertIsNone(cache.get("home_page_blogs_v2"))
        self.assertIsNone(cache.get(HOME_PAGE_HTML_CACHE_KEY))
        response = self.client.get(reverse("home:home"))
        self.assertContains(response, "Updated headline")

    def test_anonymous_html_cache_stores_a_csrf_placeholder_only(self):
        make_story(self.author, heading="Cached CSRF headline")

        first = self.client.get(reverse("home:home"))
        cached_html = cache.get(HOME_PAGE_HTML_CACHE_KEY)

        self.assertEqual(first.status_code, 200)
        self.assertIsInstance(cached_html, str)
        self.assertIn("__ABUREPORT_CSRF_TOKEN__", cached_html)
        self.assertNotIn("__ABUREPORT_CSRF_TOKEN__", first.content.decode())
        self.assertIn('name="csrfmiddlewaretoken"', first.content.decode())

        second = self.client.get(reverse("home:home"))
        self.assertEqual(second.status_code, 200)
        self.assertNotIn("__ABUREPORT_CSRF_TOKEN__", second.content.decode())
        self.assertIn('name="csrfmiddlewaretoken"', second.content.decode())

    def test_signed_in_reader_bypasses_the_anonymous_html_cache(self):
        make_story(self.author, heading="Member headline")
        self.client.force_login(self.author)

        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(cache.get(HOME_PAGE_HTML_CACHE_KEY))

    def test_home_story_query_only_prefetches_staff_full_name(self):
        make_story(self.author)

        with CaptureQueriesContext(connection) as captured:
            response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        profile_queries = [
            query["sql"]
            for query in captured
            if "STAFF_staffprofile" in query["sql"]
        ]
        self.assertEqual(len(profile_queries), 1)
        self.assertIn("full_name", profile_queries[0])
        self.assertNotIn("gender", profile_queries[0])

        with CaptureQueriesContext(connection) as cached_queries:
            cached_response = self.client.get(reverse("home:home"))

        self.assertEqual(cached_response.status_code, 200)
        self.assertFalse(any("STAFF_staffprofile" in query["sql"] for query in cached_queries))


class SiteSocialCacheTests(QuietTestCase):
    def test_social_settings_are_cached_until_the_settings_row_changes(self):
        with self.captureOnCommitCallbacks(execute=True):
            settings_row = SiteSettings.objects.create(
                pk=1,
                twitter_handle="https://x.com/first",
            )

        request = RequestFactory().get("/")
        first_context = custom_context_processors(request)
        self.assertEqual(first_context["tweeter"], "https://x.com/first")
        self.assertIsNotNone(cache.get("site_settings_socials"))
        cache.set("home_page_blogs_v2", {"posts": []})

        with self.captureOnCommitCallbacks(execute=True):
            settings_row.twitter_handle = "https://x.com/updated"
            settings_row.save()

        self.assertIsNone(cache.get("site_settings_socials"))
        self.assertIsNone(cache.get("home_page_blogs_v2"))
        updated_context = custom_context_processors(request)
        self.assertEqual(updated_context["tweeter"], "https://x.com/updated")


@mock.patch("HOME.views.ping_indexnow")
class AddNewsValidationTests(QuietTestCase):
    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.client.force_login(self.author)
        self.url = reverse("home:add_news")

    def post_story(self, heading, content, **extra):
        payload = {"heading": heading, "category": "GENERAL", "content": content}
        payload.update(extra)
        return self.client.post(self.url, payload)

    def test_add_news_page_shows_formatting_guide_and_copy_all(self, _ping):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="formatting-guide"')
        self.assertContains(response, "Formatting guide")
        self.assertContains(response, "data-guide-copy-all")
        self.assertContains(response, "data-draft-key")
        self.assertContains(response, "data-editor-draft-status")
        self.assertContains(response, "data-archive-open")
        self.assertContains(response, "data-archive-refresh")
        self.assertContains(response, "data-editor-modal-confirm")
        self.assertContains(response, static("home/js/add-news-editor.js"))
        self.assertContains(response, static("home/js/add-news-editor.js") + "?v=20261111-1")
        self.assertContains(response, "Image and file archive")
        self.assertContains(response, "Do not begin the content with a")
        self.assertContains(response, "position: sticky")
        self.assertContains(response, "top: var(--header-h, 64px)")
        #   The 5 minute grace window (HOME.views.EDIT_GRACE_MINUTES) is explained
        #   to the author right above the workspace.
        self.assertContains(response, "editor-grace-note")
        self.assertContains(response, "5 minute rule")

    def test_formatting_guide_tells_authors_to_check_todays_news_first(self, _ping):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Check today")
        self.assertContains(response, "news first")
        self.assertContains(response, "abureport")
        self.assertContains(
            response,
            "If we have not published that news yet, go ahead and write it.",
        )

    def test_headline_copy_in_first_paragraph_is_blocked_server_side(self, _ping):
        heading = "UNILORIN Announces New Academic Calendar"
        content = (
            f"{heading}. The university released the timetable on Monday. "
            "Students can check registration and examination dates on the official website."
        )
        response = self.post_story(heading, content)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(any(error["code"] == "first_paragraph_matches_heading" for error in response.json()["errors"]))
        self.assertIn("first paragraph is too similar", response.json()["detail"])
        self.assertFalse(Blog.objects.filter(author=self.author).exists())

    def test_duplicate_main_markdown_heading_is_blocked(self, _ping):
        heading = "UNILORIN Announces New Academic Calendar"
        content = (
            f"### {heading}\n\nThe university released the timetable on Monday. "
            "Students can check registration and examination dates on the official website."
        )
        response = self.post_story(heading, content)

        self.assertEqual(response.status_code, 400)
        self.assertTrue(any(error["code"] == "body_starts_with_heading_copy" for error in response.json()["errors"]))

    def test_report_below_target_requires_confirmation_not_rejection(self, _ping):
        heading = "UNILORIN postpones examinations"
        content = CONFIRMABLE_BODY

        response = self.post_story(heading, content)
        self.assertEqual(response.status_code, 409)
        self.assertTrue(response.json()["needs_confirmation"])
        self.assertFalse(Blog.objects.filter(author=self.author).exists())

        confirmed = self.post_story(heading, content, confirm_warnings="yes")
        self.assertEqual(confirmed.status_code, 201)
        story = Blog.objects.get(author=self.author)
        self.assertEqual(story.content, content)

    def test_report_under_the_floor_is_blocked_outright(self, _ping):
        heading = "UNILORIN postpones examinations"
        content = "The university postponed examinations until Monday."

        response = self.post_story(heading, content)
        self.assertEqual(response.status_code, 400)
        self.assertTrue(any(error["code"] == "body_too_short" for error in response.json()["errors"]))
        self.assertFalse(Blog.objects.filter(author=self.author).exists())

    def test_filler_and_empty_headings_are_blocked(self, _ping):
        for content, expected_code in [
            ("##\n\nThe university announced the change yesterday.", "empty_heading"),
            ("test test test test test test", "meaningless_text"),
            ("--------------------\n\nThe university announced the change yesterday.", "decorative_separator"),
        ]:
            with self.subTest(code=expected_code):
                response = self.post_story("University announces a change", content)
                self.assertEqual(response.status_code, 400)
                self.assertTrue(any(error["code"] == expected_code for error in response.json()["errors"]))

    def test_real_markdown_sections_are_preserved(self, _ping):
        heading = "University announces a new student transport schedule"
        content = PUBLISHABLE_BODY
        response = self.post_story(heading, content)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Blog.objects.get(author=self.author).content, content)

    def test_about_and_follow_phrases_do_not_block_publishing(self, _ping):
        heading = "About us: university announces a new student transport schedule"
        content = f"{PUBLISHABLE_BODY}\n\nAbout me and follow me for more updates."

        response = self.post_story(heading, content)

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Blog.objects.get(author=self.author).content, content)

    def test_add_page_shows_the_table_of_contents_picker_off_by_default(self, _ping):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'name="toc_mode"')
        self.assertContains(response, "data-editor-toc-mode")
        html = response.content.decode()
        #   Off is the pre-selected option, so a new story has no list.
        self.assertIn('<option value="0" selected>Off - no contents list</option>', html)
        self.assertNotIn('<option value="2" selected>', html)
        #   The note that changing this never moves the published time.
        self.assertContains(response, "not</strong> change the story's last published time")

    def test_publishing_with_a_toc_level_stores_it(self, _ping):
        response = self.post_story(
            "University announces a new student transport schedule",
            PUBLISHABLE_BODY,
            toc_mode="2",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Blog.objects.get(author=self.author).toc_mode, Blog.TOC_TOP_LEVEL)

    def test_publishing_without_a_toc_choice_leaves_it_off(self, _ping):
        response = self.post_story(
            "University announces a new student transport schedule",
            PUBLISHABLE_BODY,
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Blog.objects.get(author=self.author).toc_mode, Blog.TOC_OFF)

    def test_publishing_with_a_bad_toc_value_falls_back_to_off(self, _ping):
        response = self.post_story(
            "University announces a new student transport schedule",
            PUBLISHABLE_BODY,
            toc_mode="99",
        )

        self.assertEqual(response.status_code, 201)
        self.assertEqual(Blog.objects.get(author=self.author).toc_mode, Blog.TOC_OFF)

    def test_signed_out_xhr_publish_returns_401_json_not_a_redirect(self, _ping):
        self.client.logout()
        response = self.client.post(
            self.url,
            {"heading": "Some heading", "category": "GENERAL", "content": "Some body."},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        # A redirect would be followed silently by fetch and its HTML would look
        # like a successful publish; the editor must get a status it can read.
        self.assertEqual(response.status_code, 401)
        self.assertIn("application/json", response["Content-Type"])
        self.assertIn("sign", response.json()["detail"].lower())
        self.assertFalse(Blog.objects.exists())

    def test_signed_out_form_post_still_redirects_to_login(self, _ping):
        self.client.logout()
        response = self.client.post(self.url, {"heading": "Some heading"})

        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("auth:login"), response["Location"])

    def test_formatting_guide_tells_authors_to_avoid_unverifiable_claims(self, _ping):
        response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Avoid claims we cannot independently verify while writing news.")


class NewStoryAlertTests(QuietTestCase):
    """Publishing a story (HOME.views.AddNewsView) must queue the new-story
    alert batch: everyone who has news alerts on AND follows this author, plus
    everyone who has news alerts on and follows no author at all. DEBUG mode
    must never send anything, only report via info_logger. The newsletter is
    opt-in: nothing goes out unless the editor posted `newsletter=1` (the
    two-step placard in HOME/add_news.html asks the author twice)."""

    def setUp(self):
        super().setUp()
        self.author = make_staff("publisher@example.com")
        self.client.force_login(self.author)

    def _publish(self, heading="New alert test story", newsletter=True):
        data = {
            "heading": heading,
            "category": "GENERAL",
            "content": PUBLISHABLE_BODY,
        }
        if newsletter:
            data["newsletter"] = "1"
        return self.client.post(reverse("home:add_news"), data)

    def test_publish_queues_alert_for_followers_and_unfollowed_users_only(self):
        follower = Auth.objects.create_user(email="follower@example.com", send_newsletter=True)
        lonely = Auth.objects.create_user(email="lonely@example.com", send_newsletter=True)
        silent = Auth.objects.create_user(email="silent@example.com", send_newsletter=False)
        other_author = make_staff("other-author@example.com")
        other_fan = Auth.objects.create_user(email="other-fan@example.com", send_newsletter=True)

        AuthorFollow.objects.create(follower=follower, author=self.author)
        AuthorFollow.objects.create(follower=other_fan, author=other_author)

        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ) as executor:
            response = self._publish()

        self.assertEqual(response.status_code, 201)
        executor.submit.assert_called_once()
        dispatched, recipients, subject, build_html_for = executor.submit.call_args[0]
        self.assertEqual(dispatched.__name__, "_dispatch_batch_email")
        self.assertEqual(
            sorted(email.lower() for email in recipients),
            ["follower@example.com", "lonely@example.com"],
        )
        recipient_set = {email.lower() for email in recipients}
        #   The author never mails themself, switched-off users are skipped, and
        #   somebody who follows a DIFFERENT author only gets that author's alerts.
        self.assertNotIn("publisher@example.com", recipient_set)
        self.assertNotIn("silent@example.com", recipient_set)
        self.assertNotIn("other-fan@example.com", recipient_set)

    def test_debug_mode_prints_but_never_sends(self):
        Auth.objects.create_user(email="lonely@example.com", send_newsletter=True)

        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ) as executor, mock.patch.object(email_batch.settings, "DEBUG", True):
            response = self._publish()

        self.assertEqual(response.status_code, 201)
        executor.submit.assert_not_called()

    def test_category_opt_in_keeps_the_alert(self):
        follower = Auth.objects.create_user(email="kept@example.com", send_newsletter=True)
        AuthorFollow.objects.create(follower=follower, author=self.author)
        #   Explicitly on for GENERAL, the category this publish uses.
        CategorySubscription.objects.create(user=follower, category="GENERAL")

        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ) as executor:
            response = self._publish()

        self.assertEqual(response.status_code, 201)
        _, recipients, _, _ = executor.submit.call_args[0]
        self.assertIn("kept@example.com", [r.lower() for r in recipients])

    def test_category_opt_out_drops_the_alert(self):
        neutral = Auth.objects.create_user(email="neutral@example.com", send_newsletter=True)
        follower = Auth.objects.create_user(email="muted@example.com", send_newsletter=True)
        AuthorFollow.objects.create(follower=neutral, author=self.author)
        AuthorFollow.objects.create(follower=follower, author=self.author)
        #   An explicit set that does NOT include GENERAL: this reader has said
        #   they only want the other category, so a GENERAL story skips them
        #   while the no-preference reader still gets it.
        other = next(name for name, _ in get_category_choices() if name != "GENERAL")
        CategorySubscription.objects.create(user=follower, category=other)

        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ) as executor:
            response = self._publish()

        self.assertEqual(response.status_code, 201)
        _, recipients, _, _ = executor.submit.call_args[0]
        lowered = [r.lower() for r in recipients]
        self.assertIn("neutral@example.com", lowered)
        self.assertNotIn("muted@example.com", lowered)

    def test_alert_mail_tells_readers_they_can_filter_from_their_profile(self):
        Auth.objects.create_user(email="reader@example.com", send_newsletter=True)

        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ) as executor:
            response = self._publish()

        self.assertEqual(response.status_code, 201)
        _, _, _, build_html_for = executor.submit.call_args[0]
        html = build_html_for("reader@example.com")
        self.assertIn("choose the kind of email you receive", html)
        self.assertIn(f'href="{About.domain}/profile/"', html)

    def test_publishing_without_choosing_the_newsletter_sends_nothing(self):
        Auth.objects.create_user(email="follower@example.com", send_newsletter=True)

        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ) as executor:
            response = self._publish(newsletter=False)

        self.assertEqual(response.status_code, 201)
        executor.submit.assert_not_called()
        self.assertFalse(response.json()["newsletter_sent"])

    def test_choosing_the_newsletter_is_reported_back_to_the_editor(self):
        with mock.patch("HOME.views.ping_indexnow"), mock.patch(
            "SERVICE_INTERNAL.email_batch._EMAIL_EXECUTOR"
        ):
            response = self._publish()

        self.assertEqual(response.status_code, 201)
        self.assertTrue(response.json()["newsletter_sent"])

    def test_editor_placard_is_given_the_real_audience_size(self):
        follower = Auth.objects.create_user(email="follower@example.com", send_newsletter=True)
        Auth.objects.create_user(email="quiet@example.com", send_newsletter=False)
        AuthorFollow.objects.create(follower=follower, author=self.author)

        response = self.client.get(reverse("home:add_news"))

        self.assertEqual(response.status_code, 200)
        #   The placard reads this JSON to say how many readers would actually
        #   be emailed, so a quiet account must not be counted.
        self.assertContains(response, 'id="news-alert-counts"')
        counts = response.context["news_alert_counts"]
        self.assertEqual(counts["GENERAL"], 1)


class ProfileSignInRedirectTests(QuietTestCase):
    """A guest who lands on their profile is sent to sign in, and the profile
    is carried through as the return path so signing in lands them back there."""

    def test_guest_profile_redirects_to_login_with_profile_as_return_path(self):
        response = self.client.get(reverse("home:profile"))

        self.assertEqual(response.status_code, 302)
        self.assertTrue(response["Location"].startswith(reverse("auth:login")))
        self.assertEqual(
            parse_qs(urlsplit(response["Location"]).query).get("to"),
            ["/profile/"],
        )

    def test_signing_in_from_that_redirect_returns_to_profile(self):
        user = Auth.objects.create_user(email="guest@example.com", password="secret123")

        response = self.client.post(
            reverse("auth:login"),
            {"email": user.email, "password": "secret123", "to": "/profile/"},
        )

        self.assertRedirects(response, reverse("home:profile"), fetch_redirect_response=False)


class EngagementEmailCopyTests(TestCase):
    """The like / comment / new-follower alerts use a plain action headline
    (not the raw story heading) and point readers at their profile to manage
    the mail they receive."""

    def _capture(self, sender, *args):
        with mock.patch("SERVICE_INTERNAL.email_single._dispatch_email") as dispatch:
            sender(*args)
        dispatch.assert_called_once()
        receiver, subject, html = dispatch.call_args[0]
        return subject, html

    def test_story_like_email_has_a_clear_headline_and_profile_link(self):
        author = SimpleNamespace(email="author@example.com")
        blog = SimpleNamespace(heading="Campus shuttle routes change", likes=3, slug="shuttle", pk=1)

        subject, html = self._capture(_try_send_story_like_email, author, blog, "Ada")

        self.assertIn("New like on your story", subject)
        self.assertIn("New like on your story", html)
        self.assertIn("Campus shuttle routes change", html)
        self.assertIn(f'href="{About.domain}/profile/"', html)
        self.assertNotIn("Keep up the great work", html)

    def test_comment_email_has_a_clear_headline_and_profile_link(self):
        author = SimpleNamespace(email="author@example.com")
        blog = SimpleNamespace(heading="Campus shuttle routes change", slug="shuttle", pk=1)
        comment = SimpleNamespace(content="Great report, thanks for the detail.")

        subject, html = self._capture(_try_send_new_comment_email, author, blog, comment, "Ada")

        self.assertIn("New comment on your story", subject)
        self.assertIn("New comment on your story", html)
        self.assertIn("Campus shuttle routes change", html)
        self.assertIn(f'href="{About.domain}/profile/"', html)

    def test_follower_email_has_a_clear_headline_and_profile_link(self):
        author = SimpleNamespace(email="author@example.com")

        subject, html = self._capture(_try_send_new_follower_email, author, "Ada", 4)

        self.assertIn("You have a new follower", subject)
        self.assertIn("You have a new follower", html)
        self.assertIn(f'href="{About.domain}/profile/"', html)
        self.assertNotIn("<p>Hi,</p>", html)

    def test_newsletter_confirmation_includes_a_working_unsubscribe_link(self):
        _, html = self._capture(_try_send_newsletter_subscribe_email, "reader@example.com")

        unsubscribe_link = f'{About.domain}/unsubscribe/?type=author_post&email=reader%40example.com'
        self.assertIn(f'<a href="{unsubscribe_link}">Unsubscribe</a>', html)
        self.assertEqual(
            parse_qs(urlsplit(unsubscribe_link).query),
            {"type": ["author_post"], "email": ["reader@example.com"]},
        )


class CategoryEmailPreferenceTests(QuietTestCase):
    """The profile email-category control: an opt-in set that defaults to
    "everything on", ignores categories that no longer exist, and resets to all
    when the reader clears the last one."""

    def setUp(self):
        super().setUp()
        self.user = Auth.objects.create_user(email="reader@example.com")
        self.client.force_login(self.user)
        self.categories = [name for name, _ in get_category_choices()]

    def _toggle(self, category, action):
        return self.client.post(
            reverse("home:profile_category_preference_toggle"),
            data=json.dumps({"category": category, "action": action}),
            content_type="application/json",
        )

    def _rows(self):
        return set(
            CategorySubscription.objects.filter(user=self.user).values_list("category", flat=True)
        )

    def test_no_rows_means_every_category_is_on(self):
        html = self.client.get(reverse("home:profile_category_preferences")).content.decode()

        self.assertNotIn("Not receiving", html)
        for name in self.categories:
            self.assertIn(f'data-cat-action="remove" data-cat-name="{name}"', html)
        self.assertEqual(self._rows(), set())

    def test_profile_page_includes_the_control(self):
        html = self.client.get(reverse("home:profile")).content.decode()

        self.assertIn("data-category-prefs", html)
        self.assertIn("data-toggle-url", html)

    def test_removing_a_category_keeps_the_rest_on(self):
        dropped = self.categories[0]
        response = self._toggle(dropped, "remove")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["reset"])
        self.assertEqual(self._rows(), set(self.categories) - {dropped})

    def test_re_adding_the_missing_category_clears_the_preference(self):
        dropped = self.categories[0]
        self._toggle(dropped, "remove")
        self._toggle(dropped, "add")

        self.assertEqual(self._rows(), set())

    def test_clearing_the_last_category_resets_to_all_on(self):
        keep, *others = self.categories
        for name in others:
            self._toggle(name, "remove")
        self.assertEqual(self._rows(), {keep})

        response = self._toggle(keep, "remove")
        payload = response.json()

        self.assertTrue(payload["reset"])
        self.assertIn("Account settings", payload["hint"])
        self.assertEqual(self._rows(), set())

    def test_retired_category_rows_are_ignored(self):
        CategorySubscription.objects.create(user=self.user, category="OLD SUBJECT")

        html = self.client.get(reverse("home:profile_category_preferences")).content.decode()

        self.assertNotIn("OLD SUBJECT", html)
        self.assertIn(f'data-cat-action="remove" data-cat-name="{self.categories[0]}"', html)

    def test_unknown_category_is_rejected(self):
        self.assertEqual(self._toggle("NOPE NOPE", "remove").status_code, 400)

    def test_requires_login(self):
        self.client.logout()

        self.assertEqual(self._toggle(self.categories[0], "remove").status_code, 401)
        self.assertEqual(
            self.client.get(reverse("home:profile_category_preferences")).status_code, 401
        )


class HomeAdvertTeaserTests(QuietTestCase):
    """The hero carousel's placeholder slides are the "advertise with us" call
    to action (HOME.views._teaser_items). They must never fall back to "/":
    with a partnership mailbox configured they open it, otherwise they point
    at the AdvertInquiryView that tells the admins it still needs setting up."""

    def _placeholder_url(self):
        from HOME.views import _teaser_items

        #   The test database has no live advert, so _teaser_items returns the
        #   placeholder slides.
        return _teaser_items()[0]["url"]

    def test_placeholder_opens_the_partnership_mailbox_when_configured(self):
        row = SiteSettings.get_solo()
        row.promotion_email = "partners@example.com"
        row.save()

        self.assertEqual(self._placeholder_url(), "mailto:partners@example.com")

    def test_placeholder_falls_back_to_the_advertise_page_without_a_mailbox(self):
        row = SiteSettings.get_solo()
        row.promotion_email = ""
        row.save()

        self.assertEqual(self._placeholder_url(), reverse("home:advert_inquiry"))

    def test_live_advert_with_a_published_landing_page_opens_that_page(self):
        from HOME.views import _teaser_items

        admin = Auth.objects.create_user(
            email="teaser-landing-admin@example.com", is_staff=True, is_admin=True
        )
        advert = AdvertImage.objects.create(
            author=admin,
            expiry_date=timezone.now() + timedelta(days=7),
            heading="Campus hostel rooms",
            body="Book a room.",
            image_url="https://cdn.example.com/ads/hostel.jpg",
            url="https://hostel.example.com",
        )
        AdvertLandingPage.objects.create(
            advert=advert,
            author=admin,
            html_public_id="abureport/advert-landing/advert_teaser.html",
            is_published=True,
        )

        item = _teaser_items()[0]

        self.assertEqual(
            item["url"],
            reverse(
                "partner:advert_landing",
                kwargs={"slug": "campus-hostel-rooms", "pk": advert.pk},
            ),
        )


class AdSurfaceLabellingTests(QuietTestCase):
    """Segment 6 (ad & traffic policy hygiene): the paid/promotional surfaces on
    the home page must be labelled and must not point anywhere dead. The
    hero-teaser advert rail carries an "Adverts" label, advances on a timer and
    still supports native scrolling plus arrows; every advert link carries
    rel="sponsored". The top bar is now an announcement strip, so its house
    fallback must still land on the promote page rather than a broken URL."""

    def test_advert_rail_auto_advances_but_stays_manually_scrollable(self):
        """The rail advances itself, but native scrolling and the arrows still
        work and pause the timer so a reader can choose any advert."""
        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'data-teaser-track')
        self.assertContains(response, 'data-teaser-prev')
        self.assertContains(response, 'data-teaser-next')
        self.assertContains(response, 'teaser-spacer')
        self.assertContains(response, 'data-autoplay="6000"')
        self.assertContains(response, 'data-resume-after="4500"')
        self.assertNotContains(response, 'data-teaser-count')

    def test_ad_surfaces_are_labelled_and_the_ticker_fallback_is_live(self):
        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-label="Adverts"')
        self.assertContains(response, 'rel="sponsored noopener"')

        from HOME.views import _announcement_items

        #   The test database has no live announcement, so the bar shows the
        #   house fallback -- which must be a real page, not a dead link.
        self.assertEqual(_announcement_items()[0]["url"], reverse("home:promote"))

        #   The top bar is an announcement strip, not a paid surface: it is an
        #   announcement-ticker and no longer advertises itself as "Sponsored".
        self.assertContains(response, 'class="announcement-ticker"')
        self.assertNotContains(response, 'aria-label="Sponsored"')


class PromotePageViewTests(QuietTestCase):
    """The footer's "promote your business" banner lands on the partner page:
    the weekly plans, the account links, the lead form that hands off to
    WhatsApp, and the async advert gallery fed by PromoteAdsView."""

    def test_promote_page_renders_plans_and_gallery(self):
        row = SiteSettings.get_solo()
        row.promotion_email = "partners@example.com"
        row.ads_whatsapp_support = "+234 800 123 4567"
        row.save()

        response = self.client.get(reverse("home:promote"))

        self.assertEqual(response.status_code, 200)
        #   The old stub returned exactly this body; the real page must not.
        self.assertNotEqual(response.content, b"still in progress")
        self.assertContains(response, "Advertise on")
        self.assertContains(response, "Regular")
        self.assertContains(response, "Pro")
        self.assertContains(response, "Advance")
        self.assertContains(response, "1,000")
        self.assertNotContains(response, "Launch offer")
        self.assertNotContains(response, "current promotion")
        self.assertNotContains(response, "free for the first 2 weeks")
        self.assertNotContains(response, "PROD")
        #   The page's own email fallback (not the footer's generic links).
        self.assertContains(response, 'href="mailto:partners@example.com?subject=Advert%20enquiry"')
        self.assertContains(response, "https://wa.me/2348001234567")
        self.assertContains(response, "data-promote-ads")
        self.assertContains(response, 'data-ads-url="' + reverse("home:promote_ads") + '"')
        self.assertContains(response, '<meta name="robots" content="index, follow">')
        #   The hero is a real, click-to-play preview of an AbuReport advert.
        self.assertContains(response, "data-preview-video")
        self.assertContains(response, "data-preview-play")
        self.assertContains(response, 'preload="none"')
        self.assertContains(
            response,
            "https://res.cloudinary.com/brop3jeq/raw/upload/v1794655970/"
            "abureport/archive/AbuReport-ad-preview-video_g4dmnb.mp4",
        )
        self.assertContains(response, "advert-preview-poster")

    def test_promote_page_falls_back_to_default_whatsapp_without_a_mailbox(self):
        row = SiteSettings.get_solo()
        row.promotion_email = ""
        row.support_email = ""
        row.ads_whatsapp_support = ""
        row.save()

        response = self.client.get(reverse("home:promote"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "mailto:partners@example.com")
        self.assertContains(response, "https://wa.me/2349031394284")

    def test_promote_page_links_to_account_login_and_advertiser_signup(self):
        response = self.client.get(reverse("home:promote"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("auth:login"))
        self.assertContains(response, reverse("auth:advertiser_register"))
        self.assertNotContains(response, reverse("auth:register"))
        self.assertContains(response, "Create an advertiser account")

    def test_promote_page_explains_that_the_weekly_figure_is_a_rate(self):
        response = self.client.get(reverse("home:promote"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "weekly rates, not weekly charges")
        self.assertContains(response, "calculated from the weekly rate")
        self.assertContains(response, "not a requirement to pay every week")

    def test_signed_in_user_email_is_prefilled(self):
        advertiser = Auth.objects.create_user(email="advertiser@example.com")
        self.client.force_login(advertiser)

        response = self.client.get(reverse("home:promote"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'value="ADVERTISER@EXAMPLE.COM"')
        self.assertContains(response, "Signed in as ADVERTISER@EXAMPLE.COM")

    @override_settings(
        STORAGES={
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
            },
        }
    )
    def test_advertiser_profile_remains_a_stable_account_destination(self):
        advertiser = Auth.objects.create_user(
            email="advertiser@example.com", is_advertiser=True
        )
        self.client.force_login(advertiser)

        response = self.client.get(reverse("home:profile"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Advertiser")
        self.assertContains(response, reverse("home:advertise_dashboard"))
        profile_url = reverse("home:profile")
        self.assertContains(response, f'href="{profile_url}">Reader profile</a>')

    def test_dashboard_shows_only_this_advertisers_enquiries(self):
        advertiser = Auth.objects.create_user(
            email="advertiser@example.com", is_advertiser=True
        )
        other = Auth.objects.create_user(email="other@example.com")
        AdvertLead.objects.create(
            user=advertiser,
            plan="pro",
            business_name="Advertiser Shop",
            contact_email=advertiser.email,
            business_details="One shop.",
        )
        AdvertLead.objects.create(
            plan="regular",
            business_name="Same Email Shop",
            contact_email=advertiser.email,
            business_details="A lead sent before signing up.",
        )
        AdvertLead.objects.create(
            user=other,
            plan="advance",
            business_name="Other Shop",
            contact_email=other.email,
            business_details="Someone else.",
        )
        self.client.force_login(advertiser)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["lead_count"], 2)
        self.assertContains(response, "Advertiser Shop")
        self.assertContains(response, "Same Email Shop")
        self.assertNotContains(response, "Other Shop")
        self.assertContains(response, "Views, clicks and traffic")

    def test_dashboard_shows_profile_picture_when_available(self):
        advertiser = Auth.objects.create_user(
            email="avatar@example.com",
            is_advertiser=True,
            profile_img="https://cdn.example.com/avatars/advertiser.jpg",
        )
        self.client.force_login(advertiser)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="ads-dash-avatar-img"')
        self.assertContains(
            response, 'src="https://cdn.example.com/avatars/advertiser.jpg"'
        )

    def test_dashboard_uses_name_initial_svg_without_profile_picture(self):
        advertiser = Auth.objects.create_user(
            email="initial@example.com", is_advertiser=True
        )
        StaffProfile.objects.create(auth=advertiser, full_name="Ngozi Okafor")
        self.client.force_login(advertiser)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'class="ads-dash-avatar-initial"')
        self.assertContains(response, 'dominant-baseline="central">N</text>')
        self.assertNotContains(response, 'class="ads-dash-avatar-img"')

    def test_dashboard_uses_business_name_for_the_avatar_initial(self):
        advertiser = Auth.objects.create_user(
            email="business@example.com", is_advertiser=True
        )
        StaffProfile.objects.create(auth=advertiser, full_name="Ngozi Okafor")
        AdvertLead.objects.create(
            user=advertiser,
            plan="pro",
            business_name="Zaria Stores",
            contact_email=advertiser.email,
            business_details="A shop with a business name.",
        )
        self.client.force_login(advertiser)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'dominant-baseline="central">Z</text>')

    def test_dashboard_redirects_accounts_without_the_advertiser_tag(self):
        reader = Auth.objects.create_user(email="reader@example.com")
        self.client.force_login(reader)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertRedirects(
            response,
            reverse("home:promote"),
            fetch_redirect_response=False,
        )

    def test_enquiry_is_saved_and_redirects_to_whatsapp(self):
        row = SiteSettings.get_solo()
        row.ads_whatsapp_support = "+2348001234567"
        row.save()

        response = self.client.post(
            reverse("home:promote_lead"),
            {
                "plan": "pro",
                "business_name": "Grace Stores",
                "contact_email": "grace@example.com",
                "whatsapp_number": "+2348011112222",
                "business_details": "We sell fabrics in Kano.",
            },
        )

        self.assertEqual(response.status_code, 303)
        lead = AdvertLead.objects.get()
        self.assertEqual(lead.plan, "pro")
        self.assertEqual(lead.business_name, "Grace Stores")
        self.assertEqual(lead.contact_email, "grace@example.com")
        self.assertIsNone(lead.user_id)
        self.assertTrue(response.url.startswith("https://wa.me/2348001234567?"))
        message = parse_qs(urlsplit(response.url).query)["text"][0]
        self.assertIn("Pro plan", message)
        self.assertIn("per week as a rate", message)
        self.assertIn("Grace Stores", message)
        self.assertIn(f"#{lead.pk}", message)

    def test_signed_in_enquiry_attaches_the_account(self):
        advertiser = Auth.objects.create_user(email="advertiser@example.com")
        self.client.force_login(advertiser)

        response = self.client.post(
            reverse("home:promote_lead"),
            {
                "plan": "regular",
                "business_name": "Advertiser Shop",
                "contact_email": "advertiser@example.com",
                "business_details": "A small shop near the campus.",
            },
        )

        self.assertEqual(response.status_code, 303)
        self.assertEqual(AdvertLead.objects.get().user_id, advertiser.pk)

    def test_enquiry_rejects_an_unknown_plan(self):
        response = self.client.post(
            reverse("home:promote_lead"),
            {
                "plan": "gold",
                "business_name": "Grace Stores",
                "contact_email": "grace@example.com",
                "business_details": "We sell fabrics in Kano.",
            },
        )

        self.assertEqual(response.status_code, 400)
        self.assertContains(response, "Choose a valid plan.", status_code=400)
        self.assertEqual(AdvertLead.objects.count(), 0)
        #   Error pages render from /enquiry/; plan links and the post-login
        #   redirect must still point at the public page, not the POST endpoint.
        self.assertContains(
            response,
            f'href="{reverse("home:promote")}?plan=pro#advertise"',
            status_code=400,
        )

    def test_enquiry_endpoint_redirects_get_to_the_public_page(self):
        response = self.client.get(
            reverse("home:promote_lead"),
            {"plan": "advance"},
        )

        self.assertRedirects(
            response,
            f'{reverse("home:promote")}?plan=advance',
            fetch_redirect_response=False,
        )

    def test_footer_links_to_the_promote_page(self):
        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="' + reverse("home:promote") + '">Partner with us</a>')

    def test_ads_feed_lists_a_live_advert(self):
        AdvertImage.objects.create(
            author=make_staff("advertiser@example.com"),
            expiry_date=timezone.now() + timedelta(days=7),
            heading="Campus hostel rooms",
            body="Book a room before the semester starts.",
            image_url="https://cdn.example.com/ads/hostel.jpg",
            url="https://hostel.example.com",
            is_active=True,
        )

        response = self.client.get(reverse("home:promote_ads"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Campus hostel rooms")
        self.assertContains(response, "https://cdn.example.com/ads/hostel.jpg")
        self.assertContains(response, "https://hostel.example.com")

    def test_ads_feed_uses_a_deliverable_landing_page(self):
        admin = Auth.objects.create_user(
            email="promote-landing-admin@example.com",
            is_staff=True,
            is_admin=True,
        )
        advert = AdvertImage.objects.create(
            author=admin,
            expiry_date=timezone.now() + timedelta(days=7),
            heading="Campus hostel rooms",
            body="Book a room before the semester starts.",
            image_url="https://cdn.example.com/ads/hostel.jpg",
            url="https://hostel.example.com",
            is_active=True,
        )
        AdvertLandingPage.objects.create(
            advert=advert,
            author=admin,
            html_public_id="abureport/advert-landing/advert_promote.html",
            is_published=True,
        )

        response = self.client.get(reverse("home:promote_ads"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'href="/ads/campus-hostel-rooms-{advert.pk}/"',
        )
        self.assertNotContains(response, 'href="https://hostel.example.com"')

    def test_ads_feed_skips_expired_and_inactive_adverts(self):
        AdvertImage.objects.create(
            author=make_staff("expired@example.com"),
            expiry_date=timezone.now() - timedelta(days=1),
            image_url="https://cdn.example.com/ads/expired.jpg",
            url="https://example.com",
        )
        AdvertImage.objects.create(
            author=make_staff("paused@example.com"),
            expiry_date=timezone.now() + timedelta(days=7),
            image_url="https://cdn.example.com/ads/paused.jpg",
            url="https://example.com",
            is_active=False,
        )

        response = self.client.get(reverse("home:promote_ads"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "expired")
        self.assertNotContains(response, "paused")
        #   With nothing live it drops to the tagged example creatives.
        self.assertContains(response, "Example")

    def test_ads_feed_falls_back_to_example_creatives(self):
        AdvertImage.objects.all().delete()

        response = self.client.get(reverse("home:promote_ads"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Example")
        self.assertContains(response, static("partner/ad_demo_1.jpg"))
        self.assertEqual(response["Cache-Control"], "no-store")


@override_settings(
    ADS_HOST="ads.example.com",
    ALLOWED_HOSTS=["example.com", "ads.example.com"],
    DEBUG=False,
)
class AdsSubdomainRoutingTests(QuietTestCase):
    """The ads page has a host of its own, while the news site keeps its URLs.

    These tests use an isolated host pair rather than the local env, so they
    also prove the canonical/meta URL and the form endpoint follow the ads host
    instead of the first ALLOWED_HOSTS entry.
    """

    def test_ads_host_root_serves_the_promote_page(self):
        response = self.client.get("/", HTTP_HOST="ads.example.com")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Advertise on")
        self.assertContains(
            response,
            '<link rel="canonical" href="https://ads.example.com/">',
        )
        self.assertContains(
            response,
            '<meta property="og:url" content="https://ads.example.com/">',
        )
        self.assertContains(response, 'action="/enquiry/"')
        self.assertContains(response, 'href="/?plan=pro#advertise"')

    def test_ads_host_enquiry_path_reaches_the_lead_view(self):
        response = self.client.get(
            "/enquiry/",
            {"plan": "advance"},
            HTTP_HOST="ads.example.com",
        )

        self.assertRedirects(
            response,
            "/?plan=advance",
            fetch_redirect_response=False,
        )

    @override_settings(ALLOWED_HOSTS=["example.com", "ads.example.com", ".example.com"])
    def test_advert_subdomain_serves_its_page_and_unknown_labels_404(self):
        owner = Auth.objects.create_user(email="sub-owner@example.com")
        AdvertReference.objects.create(
            user=owner,
            plan=AdvertLead.PLAN_PRO,
            business_name="Sub Business",
            subdomain="newads",
            public_url="https://shop.example.org/",
        )

        live = self.client.get(
            "/",
            HTTP_HOST="newads.example.com",
            HTTP_USER_AGENT="Mozilla/5.0 (TestBrowser)",
        )
        #   With no custom HTML the paid subdomain stays up with the built-in
        #   page; its Learn more link still uses the desk's public URL.
        self.assertEqual(live.status_code, 200)
        self.assertContains(live, "advertisement is being build, check back soon..")
        self.assertContains(live, "https://shop.example.org/?utm_source=abureport")
        self.assertEqual(AdvertEvent.objects.filter(reference__subdomain="newads").count(), 1)

        unknown = self.client.get("/", HTTP_HOST="nothere.example.com")
        self.assertEqual(unknown.status_code, 404)

    @override_settings(ALLOWED_HOSTS=["example.com", "ads.example.com", ".example.com"])
    def test_regular_plan_reference_never_answers_on_a_subdomain(self):
        owner = Auth.objects.create_user(email="regular-sub@example.com")
        AdvertReference.objects.create(
            user=owner, plan=AdvertLead.PLAN_REGULAR, business_name="Regular Business",
            subdomain="regularsub", public_url="https://shop.example.org/",
        )
        response = self.client.get("/", HTTP_HOST="regularsub.example.com")
        self.assertEqual(response.status_code, 404)

    @override_settings(ALLOWED_HOSTS=["example.com", "ads.example.com", ".example.com"])
    def test_an_advert_with_a_subdomain_opens_there_and_never_on_the_path(self):
        from datetime import timedelta
        from unittest import mock as _mock
        from django.utils import timezone as _tz
        from Partner.models import AdvertImage, AdvertLandingPage

        admin = Auth.objects.create_user(email="sub-landing-admin@example.com", is_staff=True, is_admin=True)
        owner = Auth.objects.create_user(email="sub-landing-owner@example.com")
        advert = AdvertImage.objects.create(
            author=admin, expiry_date=_tz.now() + timedelta(days=5), heading="Sub Shop", body="x",
            image_url="https://cdn.example.com/x.jpg",
        )
        AdvertLandingPage.objects.create(advert=advert, author=admin, html_public_id="x/a.html", is_published=True)
        reference = AdvertReference.objects.create(
            user=owner, plan=AdvertLead.PLAN_PRO, business_name="Sub Shop", advert=advert, subdomain="newshop",
        )

        #   The click target is the subdomain, not the /ads/ path.
        self.assertIn("newshop.example.com", reference.public_target)
        self.assertNotIn("/ads/", reference.public_target)

        #   The path page sends the reader to the subdomain.
        path_page = self.client.get(f"/ads/sub-shop-{advert.pk}/", HTTP_HOST="example.com")
        self.assertEqual(path_page.status_code, 302)
        self.assertIn("newshop.example.com", path_page["Location"])

        #   The subdomain root shows the page itself, with no redirect.
        with _mock.patch("Partner.views.fetch_advert_landing_html", return_value="<!doctype html><p>Hello from the advert</p>"):
            root = self.client.get("/", HTTP_HOST="newshop.example.com")
        self.assertEqual(root.status_code, 200)
        self.assertIn("Hello from the advert", root.content.decode())

    def test_old_main_domain_promote_url_redirects_to_the_ads_host(self):
        response = self.client.get(
            "/promote-your-bussiness/",
            {"plan": "pro"},
            HTTP_HOST="example.com",
        )

        self.assertEqual(response.status_code, 301)
        self.assertEqual(
            response["Location"],
            "https://ads.example.com/?plan=pro",
        )

    def test_ads_host_navigation_returns_to_the_news_site(self):
        response = self.client.get("/about/", HTTP_HOST="ads.example.com")

        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://example.com/about/")


class AdvertInquiryViewTests(QuietTestCase):
    """Clicking that placeholder when no mailbox exists must alert the admins
    (HOME.views.AdvertInquiryView) and show the visitor "coming soon". Only a
    signed in visitor's email is handed to the alert."""

    def setUp(self):
        super().setUp()
        self.url = reverse("home:advert_inquiry")

    def test_signed_in_visitor_email_is_forwarded_and_page_says_coming_soon(self):
        visitor = Auth.objects.create_user(email="visitor@example.com")
        self.client.force_login(visitor)

        with mock.patch("HOME.views._try_send_partnership_inquiry_batch_email") as alert:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Coming soon")
        alert.assert_called_once_with(visitor.email)

    def test_anonymous_visitor_email_is_not_forwarded(self):
        with mock.patch("HOME.views._try_send_partnership_inquiry_batch_email") as alert:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        alert.assert_called_once_with("")

    def test_alert_is_rate_limited_to_one_per_ip(self):
        with mock.patch("HOME.views._try_send_partnership_inquiry_batch_email") as alert:
            self.client.get(self.url)
            self.client.get(self.url)

        self.assertEqual(alert.call_count, 1)

    def test_a_configured_mailbox_never_triggers_the_not_set_up_alert(self):
        """The alert is about a MISSING address. With one saved in the panel
        the admins must not be told the partnership address is unset, and the
        visitor is handed the mailbox instead."""
        row = SiteSettings.get_solo()
        row.promotion_email = "partners@example.com"
        row.save()

        with mock.patch("HOME.views._try_send_partnership_inquiry_batch_email") as alert:
            response = self.client.get(self.url)

        self.assertEqual(response.status_code, 200)
        alert.assert_not_called()
        self.assertContains(response, "partners@example.com")
        self.assertContains(response, "mailto:partners@example.com")
        self.assertNotContains(response, "still being set up")


@mock.patch("HOME.views.ping_indexnow")
class EditNewsViewTests(QuietTestCase):
    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.blog = make_story(self.author)
        #   A normal edit happens well after publishing, so move `date_created`
        #   back past the 5 minute grace window (HOME.views.EDIT_GRACE_MINUTES).
        #   The tests about the window set their own date_created.
        Blog.objects.filter(pk=self.blog.pk).update(date_created=timezone.now() - timedelta(minutes=30))
        self.blog.refresh_from_db()
        self.url = reverse("home:edit_news", args=[self.blog.id])
        self.client.force_login(self.author)

    def post(self, **fields):
        payload = {
            "image_1": self.blog.image_1 or "",
            "image_info": self.blog.image_info,
            "category": self.blog.category,
            "content": self.blog.content,
        }
        payload.update(fields)
        return self.client.post(self.url, payload)

    #   ------------------------------------------------------------ access
    def test_anonymous_and_non_staff_are_sent_to_profile(self, _ping):
        self.client.logout()
        self.assertRedirects(self.client.get(self.url), reverse("home:profile"), fetch_redirect_response=False)

        member = Auth.objects.create_user(email="member@example.com")
        self.client.force_login(member)
        self.assertRedirects(self.client.get(self.url), reverse("home:profile"), fetch_redirect_response=False)
        response = self.client.post(self.url, {"content": "hijack", "category": "GENERAL"})
        self.assertEqual(response.status_code, 302)
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.content, "Original content.")

    def test_staff_cannot_open_or_edit_someone_elses_story(self, _ping):
        other = make_staff("other@example.com")
        theirs = make_story(other, heading="Theirs")
        url = reverse("home:edit_news", args=[theirs.id])

        self.assertRedirects(self.client.get(url), reverse("home:profile"), fetch_redirect_response=False)
        response = self.client.post(url, {"content": "hijack", "category": "GENERAL"})
        self.assertEqual(response.status_code, 404)
        theirs.refresh_from_db()
        self.assertEqual(theirs.content, "Original content.")
        self.assertIsNone(theirs.last_edited)

    #   ------------------------------------------------------------ GET
    def test_get_opens_prefilled_with_locked_heading(self, _ping):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertTemplateUsed(response, "HOME/edit_news.html")
        self.assertContains(response, 'value="Original Heading"')
        self.assertContains(response, 'value="https://example.com/original.jpg"')
        self.assertContains(response, 'value="Original caption."')
        self.assertContains(response, ">Original content.</textarea>")
        self.assertContains(response, '<option value="GENERAL" selected>')
        #   The 5 minute grace window (HOME.views.EDIT_GRACE_MINUTES) is explained
        #   to the author right above the workspace.
        self.assertContains(response, "editor-grace-note")
        self.assertContains(response, "5 minute rule")
        self.assertContains(response, static("home/js/edit-news-editor.js"))
        self.assertContains(response, static("home/css/add-news.css"))
        #   the heading input is disabled and has no name, so it can never be submitted
        html = response.content.decode()
        heading_input = html[html.index('id="editor-heading"'):]
        heading_input = heading_input[: heading_input.index(">")]
        self.assertIn("disabled", heading_input)
        self.assertNotIn("name=", heading_input)

    def test_edit_guide_tells_authors_to_avoid_unverifiable_claims(self, _ping):
        response = self.client.get(self.url)
        self.assertContains(response, "Avoid claims we cannot independently verify while writing news.")

    def test_get_keeps_a_retired_category_selectable(self, _ping):
        legacy = make_story(self.author, heading="Old one", category="SECURITY")
        response = self.client.get(reverse("home:edit_news", args=[legacy.id]))
        self.assertContains(response, '<option value="SECURITY" selected>')

    def test_content_with_markup_is_escaped_in_the_textarea(self, _ping):
        tricky = make_story(self.author, heading="Tricky", content="</textarea><script>alert(1)</script>")
        response = self.client.get(reverse("home:edit_news", args=[tricky.id]))
        self.assertNotContains(response, "<script>alert(1)</script>")
        self.assertContains(response, "&lt;/textarea&gt;&lt;script&gt;")

    #   ------------------------------------------------------------ POST: what can change
    def test_banner_category_and_content_can_be_edited(self, _ping):
        before = self.blog.last_updated
        response = self.post(
            image_1="https://example.com/new.jpg",
            image_info="New caption.",
            category="SCHOLARSHIP",
            content="Brand new content.",
        )
        self.assertEqual(response.status_code, 200)
        body = response.json()
        self.assertTrue(body["changed"])
        self.assertEqual(body["story_url"], reverse("blog:story_detail", args=[self.blog.slug]))

        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_1, "https://example.com/new.jpg")
        self.assertEqual(self.blog.image_info, "New caption.")
        self.assertEqual(self.blog.category, "SCHOLARSHIP")
        self.assertEqual(self.blog.content, "Brand new content.")
        self.assertIsNotNone(self.blog.last_edited)
        self.assertGreater(self.blog.last_updated, before)

    def test_about_and_follow_phrases_do_not_block_editing(self, _ping):
        content = "About us, about me, and follow me for updates."

        response = self.post(content=content)

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.content, content)

    def test_a_content_edit_within_five_minutes_is_saved_without_moving_the_clocks(self, _ping):
        #   A typo fixed right after publishing is the story being finished, not
        #   updated: the body is saved, but `last_edited` and `last_updated` stay
        #   put so readers and search engines still see the original time.
        Blog.objects.filter(pk=self.blog.pk).update(date_created=timezone.now() - timedelta(minutes=4))
        self.blog.refresh_from_db()
        before = self.blog.last_updated

        response = self.post(content="Fixed a typo.")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.content, "Fixed a typo.")
        self.assertIsNone(self.blog.last_edited)
        self.assertEqual(self.blog.last_updated, before)

    def test_a_content_edit_after_the_grace_window_moves_the_clocks(self, _ping):
        #   setUp already aged the story past the window, so this is a real edit.
        before = self.blog.last_updated
        response = self.post(content="A real update.")
        self.assertEqual(response.status_code, 200)
        self.blog.refresh_from_db()
        self.assertIsNotNone(self.blog.last_edited)
        self.assertGreater(self.blog.last_updated, before)

    def test_heading_can_never_be_edited_even_with_a_tampered_post(self, _ping):
        slug = self.blog.slug
        response = self.post(heading="HACKED HEADING", content="Changed body.")
        self.assertEqual(response.status_code, 200)
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.heading, "Original Heading")
        self.assertEqual(self.blog.slug, slug)
        self.assertEqual(self.blog.content, "Changed body.")

    def test_save_never_writes_heading_views_or_likes(self, _ping):
        with mock.patch.object(Blog, "save", autospec=True, side_effect=Blog.save) as spy:
            self.post(content="Changed body.")
        fields = spy.call_args.kwargs["update_fields"]
        self.assertNotIn("heading", fields)
        self.assertNotIn("views", fields)
        self.assertNotIn("likes", fields)
        self.assertNotIn("slug", fields)
        self.assertIn("last_edited", fields)
        self.assertIn("last_updated", fields)

    def test_views_that_arrive_during_an_edit_are_not_wiped(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(views=41, likes=3)
        self.post(content="Changed body.")
        self.blog.refresh_from_db()
        self.assertEqual((self.blog.views, self.blog.likes), (41, 3))

    def test_edit_that_changes_nothing_is_not_saved(self, _ping):
        before = Blog.objects.get(pk=self.blog.pk).last_updated
        response = self.post()
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.json()["changed"])
        self.blog.refresh_from_db()
        self.assertIsNone(self.blog.last_edited)
        self.assertEqual(self.blog.last_updated, before)

    def test_browser_style_line_endings_do_not_count_as_a_change(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(content="Line one.\r\n\r\nLine two.")
        self.blog.refresh_from_db()
        response = self.post(content="Line one.\n\nLine two.")
        self.assertFalse(response.json()["changed"])

    #   ------------------------------------------------------------ POST: validation
    def test_validation_errors(self, _ping):
        for fields, needle in [
            ({"content": "   "}, "content cannot be empty"),
            ({"category": "NOPE"}, "valid category"),
            ({"category": ""}, "valid category"),
            ({"image_1": "javascript:alert(1)"}, "valid http or https"),
            ({"image_1": "https://example.com/" + "a" * 300}, "too long"),
            ({"image_info": "x" * 101}, "100 characters"),
        ]:
            with self.subTest(fields=fields):
                response = self.post(**fields)
                self.assertEqual(response.status_code, 400)
                self.assertIn(needle, response.json()["detail"])
        self.blog.refresh_from_db()
        self.assertIsNone(self.blog.last_edited)

    def test_moving_into_a_category_that_already_has_the_same_heading_is_refused(self, _ping):
        make_story(self.author, heading="original heading", category="WAEC")
        response = self.post(category="WAEC")
        self.assertEqual(response.status_code, 400)
        self.assertIn("already have a story", response.json()["detail"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.category, "GENERAL")

    def test_retired_category_can_stay_but_cannot_be_newly_picked(self, _ping):
        legacy = make_story(self.author, heading="Old one", category="SECURITY", content="Old body.")
        url = reverse("home:edit_news", args=[legacy.id])
        payload = {"image_1": legacy.image_1, "image_info": legacy.image_info, "category": "SECURITY", "content": "New body."}
        self.assertEqual(self.client.post(url, payload).status_code, 200)
        legacy.refresh_from_db()
        self.assertEqual((legacy.category, legacy.content), ("SECURITY", "New body."))

        #   a different story cannot be moved INTO the retired category
        self.assertEqual(self.post(category="SECURITY").status_code, 400)

    #   ------------------------------------------------------------ POST: banner handling
    def test_uploaded_file_overwrites_the_same_cloudinary_asset(self, _ping):
        before = self.blog.last_updated
        Blog.objects.filter(pk=self.blog.pk).update(image_public_id="abureport/news/abc123")
        upload = SimpleUploadedFile("pic.jpg", b"fake-bytes", content_type="image/jpeg")
        with mock.patch(
            "HOME.views.upload_news_image",
            return_value={"secure_url": "https://res.cloudinary.com/x/image/upload/v2/abureport/news/abc123.jpg", "public_id": "abureport/news/abc123"},
        ) as uploader:
            response = self.client.post(
                self.url,
                {"image_file": upload, "image_quality": "high", "image_info": "Original caption.", "category": "GENERAL", "content": "Original content."},
            )
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.assertEqual(uploader.call_args.kwargs["public_id"], "abureport/news/abc123")
        self.assertEqual(uploader.call_args.kwargs["quality"], "high")
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_1, "https://res.cloudinary.com/x/image/upload/v2/abureport/news/abc123.jpg")
        self.assertEqual(self.blog.image_public_id, "abureport/news/abc123")
        #   BANNER ONLY: the picture changed but category and body did not, so the
        #   "last updated" clock must not move.
        self.assertIsNone(self.blog.last_edited)
        self.assertEqual(self.blog.last_updated, before)

    def test_caption_only_change_does_not_move_the_last_updated_clock(self, _ping):
        before = self.blog.last_updated
        response = self.post(image_info="A brand new caption.")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_info, "A brand new caption.")
        self.assertIsNone(self.blog.last_edited)
        self.assertEqual(self.blog.last_updated, before)

    #   ------------------------------------------------------------ POST: table of contents picker
    def test_choosing_a_toc_level_saves_it_without_marking_the_story_edited(self, _ping):
        before = self.blog.last_updated
        response = self.post(toc_mode="3")
        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.toc_mode, Blog.TOC_FULL)
        #   A display preference is NOT an edit: the reader facing "last updated"
        #   notice must not move just because the author changed the contents list.
        self.assertIsNone(self.blog.last_edited)
        self.assertEqual(self.blog.last_updated, before)

    def test_turning_the_toc_off_saves_it_without_marking_the_story_edited(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(toc_mode=Blog.TOC_FULL)
        self.blog.refresh_from_db()
        before = self.blog.last_updated

        response = self.post(toc_mode="0")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["changed"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.toc_mode, Blog.TOC_OFF)
        self.assertIsNone(self.blog.last_edited)
        self.assertEqual(self.blog.last_updated, before)

    def test_toc_change_alongside_a_body_change_still_marks_the_story_edited(self, _ping):
        response = self.post(content="Changed body.", toc_mode="2")
        self.assertEqual(response.status_code, 200)
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.content, "Changed body.")
        self.assertEqual(self.blog.toc_mode, Blog.TOC_TOP_LEVEL)
        self.assertIsNotNone(self.blog.last_edited)

    def test_toc_only_edit_is_still_saved_even_though_it_is_not_an_edit(self, _ping):
        #   Guards the exact trap the feature was asked to avoid: the picker is
        #   persisted (the story page must render the list) while the public clock
        #   stays put. So the save DOES happen, it is just not called an edit.
        with mock.patch.object(Blog, "save", autospec=True, side_effect=Blog.save) as spy:
            self.post(toc_mode="1")
        fields = spy.call_args.kwargs["update_fields"]
        self.assertIn("toc_mode", fields)
        self.assertNotIn("last_edited", fields)
        self.assertNotIn("last_updated", fields)

    def test_an_out_of_range_toc_value_is_stored_as_off(self, _ping):
        response = self.post(toc_mode="99")
        self.assertEqual(response.status_code, 200)
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.toc_mode, Blog.TOC_OFF)

    def test_get_reflects_the_saved_toc_choice(self, _ping):
        html = self.client.get(self.url).content.decode()
        toc_select = html[html.index('id="editor-toc-mode"'):]
        toc_select = toc_select[: toc_select.index("</select>")]
        self.assertIn('<option value="0" selected>', toc_select)

        Blog.objects.filter(pk=self.blog.pk).update(toc_mode=Blog.TOC_TOP_LEVEL)
        html = self.client.get(self.url).content.decode()
        toc_select = html[html.index('id="editor-toc-mode"'):]
        toc_select = toc_select[: toc_select.index("</select>")]
        self.assertIn('<option value="2" selected>', toc_select)

    def test_first_upload_on_a_story_with_a_pasted_link_saves_the_new_public_id(self, _ping):
        upload = SimpleUploadedFile("pic.png", b"fake-bytes", content_type="image/png")
        with mock.patch(
            "HOME.views.upload_news_image",
            return_value={"secure_url": "https://res.cloudinary.com/x/new.png", "public_id": "abureport/news/fresh"},
        ) as uploader:
            self.client.post(self.url, {"image_file": upload, "category": "GENERAL", "content": "Original content."})
        self.assertIsNone(uploader.call_args.kwargs["public_id"])
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_public_id, "abureport/news/fresh")

    def test_failed_upload_changes_nothing(self, _ping):
        from SERVICE_INTERNAL.images import ImageUploadError

        upload = SimpleUploadedFile("pic.png", b"fake-bytes", content_type="image/png")
        with mock.patch("HOME.views.upload_news_image", side_effect=ImageUploadError("Cloudinary is down.")):
            response = self.client.post(self.url, {"image_file": upload, "category": "GENERAL", "content": "Changed body."})
        self.assertEqual(response.status_code, 400)
        self.assertEqual(response.json()["detail"], "Cloudinary is down.")
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.content, "Original content.")
        self.assertIsNone(self.blog.last_edited)

    def test_refused_edit_never_reaches_cloudinary(self, _ping):
        make_story(self.author, heading="original heading", category="WAEC")
        upload = SimpleUploadedFile("pic.png", b"fake-bytes", content_type="image/png")
        with mock.patch("HOME.views.upload_news_image") as uploader:
            response = self.client.post(self.url, {"image_file": upload, "category": "WAEC", "content": "Original content."})
        self.assertEqual(response.status_code, 400)
        uploader.assert_not_called()

    def test_prefilled_cloudinary_link_coming_back_keeps_the_public_id(self, _ping):
        link = "https://res.cloudinary.com/x/image/upload/v1/abureport/news/abc123.jpg"
        Blog.objects.filter(pk=self.blog.pk).update(image_1=link, image_public_id="abureport/news/abc123")
        self.blog.refresh_from_db()
        response = self.post(content="Changed body.")
        self.assertEqual(response.status_code, 200)
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_1, link)
        self.assertEqual(self.blog.image_public_id, "abureport/news/abc123")

    def test_switching_an_uploaded_banner_to_a_pasted_link_clears_the_public_id(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(image_public_id="abureport/news/abc123")
        self.blog.refresh_from_db()
        with mock.patch("HOME.views.destroy_archive_asset", return_value=True) as destroy_asset:
            self.post(image_1="https://example.com/external.jpg")
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_1, "https://example.com/external.jpg")
        self.assertEqual(self.blog.image_public_id, "")
        #   the uploaded asset is now unreferenced, so it is released
        destroy_asset.assert_called_once_with("abureport/news/abc123", "image")

    def test_clearing_the_link_removes_the_banner(self, _ping):
        self.post(image_1="")
        self.blog.refresh_from_db()
        self.assertIsNone(self.blog.image_1)

    def test_blank_caption_falls_back_to_the_model_default(self, _ping):
        self.post(image_info="   ")
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.image_info, "The image is self explanatory.")

    def test_successful_edit_pings_indexnow(self, ping):
        self.post(content="Changed body.")
        self.assertEqual(ping.call_count, 1)
        self.assertTrue(ping.call_args.args[0].endswith(reverse("blog:story_detail", args=[self.blog.slug])))

    def test_no_change_does_not_ping_indexnow(self, ping):
        self.post()
        ping.assert_not_called()


@mock.patch("HOME.views.ping_indexnow")
class StoryDeleteReleasesImageTests(QuietTestCase):
    """Deleting a story (or a whole account) must not leave an uploaded banner
    behind in Cloudinary, but must never touch a pasted link or an asset that
    another story still shares."""

    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.blog = make_story(self.author)
        self.url = reverse("home:profile_published_delete", args=[self.blog.id])
        self.client.force_login(self.author)

    def test_deleting_a_story_releases_its_uploaded_banner(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(image_public_id="abureport/news/abc123")
        with mock.patch("HOME.views.destroy_archive_asset", return_value=True) as destroy_asset:
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertFalse(Blog.objects.filter(pk=self.blog.pk).exists())
        destroy_asset.assert_called_once_with("abureport/news/abc123", "image")

    def test_a_pasted_link_is_never_sent_to_cloudinary(self, _ping):
        with mock.patch("HOME.views.destroy_archive_asset") as destroy_asset:
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        destroy_asset.assert_not_called()

    def test_a_shared_asset_is_kept_for_the_surviving_story(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(image_public_id="abureport/news/shared")
        survivor = make_story(self.author, heading="Survivor", image_public_id="abureport/news/shared")
        with mock.patch("HOME.views.destroy_archive_asset") as destroy_asset:
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 200)
        survivor.refresh_from_db()
        self.assertEqual(survivor.image_public_id, "abureport/news/shared")
        destroy_asset.assert_not_called()

    def test_a_non_owner_cannot_delete_or_release(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(image_public_id="abureport/news/abc123")
        intruder = make_staff("intruder@example.com")
        self.client.force_login(intruder)
        with mock.patch("HOME.views.destroy_archive_asset") as destroy_asset:
            response = self.client.post(self.url)
        self.assertEqual(response.status_code, 404)
        self.assertTrue(Blog.objects.filter(pk=self.blog.pk).exists())
        destroy_asset.assert_not_called()

    def test_self_service_hibernation_keeps_account_and_public_content(self, _ping):
        """Self-service deactivation now hibernates (does not hard-delete the account)."""
        from SERVICE_INTERNAL.account_lifecycle import hibernate_account

        Blog.objects.filter(pk=self.blog.pk).update(image_public_id="abureport/news/abc123")
        with mock.patch("SERVICE_INTERNAL.account_lifecycle.drop_sessions_for", return_value=0), mock.patch(
            "SERVICE_INTERNAL.account_lifecycle.invalidate_account_caches"
        ), mock.patch("SERVICE_INTERNAL.account_lifecycle.notify_admins_deactivation_started"):
            hibernate_account(self.author, actor=self.author)

        author = Auth.everyone.get(pk=self.author.pk)
        self.assertIsNotNone(author.deleted_at)
        self.assertFalse(author.is_active)
        self.assertTrue(Blog.objects.filter(pk=self.blog.pk).exists())
        self.blog.refresh_from_db()
        self.assertEqual(self.blog.author_name, "Unknown")


class AuthorHandbookViewTests(QuietTestCase):
    def setUp(self):
        super().setUp()
        self.url = reverse("home:author_handbook")

    def test_staff_can_open_the_handbook(self):
        self.client.force_login(make_staff())
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Author handbook")
        self.assertContains(response, "Using AI")
        self.assertNotContains(response, "Read as slides")
        self.assertNotContains(response, "author-handbook.js")

    def test_handbook_tells_authors_to_avoid_unverifiable_claims(self):
        self.client.force_login(make_staff())
        response = self.client.get(self.url)
        self.assertContains(response, "Avoid claims we cannot independently verify while writing news.")

    def test_members_are_sent_away(self):
        member = Auth.objects.create_user(email="member@example.com")
        self.client.force_login(member)
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("home:home"), fetch_redirect_response=False)

    def test_anonymous_visitors_are_sent_away(self):
        response = self.client.get(self.url)
        self.assertRedirects(response, reverse("home:home"), fetch_redirect_response=False)


@mock.patch("HOME.views.ping_indexnow")
class ProfileEditLinkTests(QuietTestCase):
    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.blog = make_story(self.author)
        self.client.force_login(self.author)

    def test_published_list_carries_the_edit_url(self, _ping):
        response = self.client.get(reverse("home:profile_published"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("home:edit_news", args=[self.blog.id])}"')

    def test_profile_page_lists_an_edit_link_per_story(self, _ping):
        response = self.client.get(reverse("home:profile"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, f'href="{reverse("home:edit_news", args=[self.blog.id])}"')


class EditedGapLabelTests(TestCase):
    def label(self, **delta):
        n = next(_counter)
        author = Auth.objects.create_user(email=f"gap{n}@example.com", is_staff=True)
        blog = make_story(author, heading=f"Gap {n}")
        blog.last_edited = blog.date_created + timedelta(**delta)
        return blog.edited_gap_label

    def test_never_edited_is_empty(self):
        author = make_staff("never@example.com")
        self.assertEqual(make_story(author).edited_gap_label, "")

    def test_wording(self):
        cases = [
            (dict(seconds=30), "less than a minute"),
            (dict(minutes=1), "1 minute"),
            (dict(minutes=5), "5 minutes"),
            (dict(hours=1), "1 hour"),
            (dict(hours=23), "23 hours"),
            (dict(days=1), "1 day"),
            (dict(days=3), "3 days"),
            (dict(days=6, hours=23), "6 days"),
            (dict(days=7), "1 week"),
            (dict(days=13), "1 week"),
            (dict(days=15), "2 weeks"),
        ]
        for delta, expected in cases:
            with self.subTest(delta=delta):
                self.assertEqual(self.label(**delta), expected)

    def test_clock_skew_never_goes_negative(self):
        self.assertEqual(self.label(seconds=-90), "less than a minute")


@mock.patch("HOME.views.ping_indexnow")
class StoryUpdatedNoticeTests(QuietTestCase):
    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.blog = make_story(self.author)

    def story(self):
        return self.client.get(reverse("blog:story_detail", args=[self.blog.slug]))

    def test_never_edited_story_shows_no_notice(self, _ping):
        response = self.story()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["messages"]), [])
        self.assertNotContains(response, "story-edited")

    def test_edited_story_shows_the_notice_with_days(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(last_edited=self.blog.date_created + timedelta(days=3))
        response = self.story()
        notices = list(response.context["messages"])
        self.assertEqual(len(notices), 1)
        self.assertEqual(str(notices[0]), "Last updated 3 days after its initial publication.")
        self.assertIn("story-edited", notices[0].tags)
        self.assertContains(response, 'class="django-message story-edited info"')

    def test_edited_story_shows_the_notice_with_weeks(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(last_edited=self.blog.date_created + timedelta(days=15))
        notices = list(self.story().context["messages"])
        self.assertEqual(str(notices[0]), "Last updated 2 weeks after its initial publication.")

    def test_notice_shows_on_every_open_not_just_the_first(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(last_edited=self.blog.date_created + timedelta(days=2))
        for _ in range(3):
            self.assertEqual(len(list(self.story().context["messages"])), 1)

    def test_notice_does_not_leak_onto_other_pages(self, _ping):
        Blog.objects.filter(pk=self.blog.pk).update(last_edited=self.blog.date_created + timedelta(days=2))
        self.story()
        self.assertNotContains(self.client.get(reverse("home:home")), "last updated")

    def test_editing_through_the_view_then_reading_shows_the_notice(self, _ping):
        #   Age the story past the 5 minute grace window so this edit is a real
        #   update (HOME.views.EDIT_GRACE_MINUTES). A fix made inside the window
        #   is covered by test_a_quick_fix_after_publishing_shows_no_notice.
        Blog.objects.filter(pk=self.blog.pk).update(date_created=timezone.now() - timedelta(hours=1))
        self.client.force_login(self.author)
        response = self.client.post(
            reverse("home:edit_news", args=[self.blog.id]),
            {"image_1": self.blog.image_1, "image_info": self.blog.image_info, "category": "GENERAL", "content": "Fixed a typo."},
        )
        self.assertEqual(response.status_code, 200)
        self.client.logout()

        notices = list(self.story().context["messages"])
        self.assertEqual(str(notices[0]), "Last updated 1 hour after its initial publication.")

    def test_a_quick_fix_after_publishing_shows_no_notice(self, _ping):
        #   The story is brand new, so this edit lands inside the 5 minute window
        #   and must not paint an "updated" notice on the reader's page.
        self.client.force_login(self.author)
        response = self.client.post(
            reverse("home:edit_news", args=[self.blog.id]),
            {"image_1": self.blog.image_1, "image_info": self.blog.image_info, "category": "GENERAL", "content": "Fixed a typo."},
        )
        self.assertEqual(response.status_code, 200)
        self.client.logout()

        response = self.story()
        self.assertEqual(list(response.context["messages"]), [])
        self.assertNotContains(response, "story-edited")


@mock.patch("HOME.views.ping_indexnow")
class ProfileListSearchTests(QuietTestCase):
    """Published stories, bookmarks and reading history are HTMX lists: each
    endpoint answers `?q=` with a rendered fragment filtered by story heading."""

    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.jamb = make_story(self.author, heading="JAMB result checker opens")
        self.waec = make_story(self.author, heading="WAEC timetable released")
        self.client.force_login(self.author)

    def test_published_search_filters_by_heading(self, _ping):
        response = self.client.get(reverse("home:profile_published"), {"q": "jamb"})
        self.assertContains(response, "JAMB result checker opens")
        self.assertNotContains(response, "WAEC timetable released")

    def test_published_search_only_covers_the_signed_in_authors_stories(self, _ping):
        other = make_staff("other@example.com")
        make_story(other, heading="JAMB story by someone else")
        response = self.client.get(reverse("home:profile_published"), {"q": "jamb"})
        self.assertNotContains(response, "someone else")

    def test_published_search_with_no_match_says_so(self, _ping):
        response = self.client.get(reverse("home:profile_published"), {"q": "zzz"})
        self.assertContains(response, "No published stories match")

    def test_published_search_is_staff_only(self, _ping):
        self.client.logout()
        member = Auth.objects.create_user(email="member2@example.com")
        self.client.force_login(member)
        response = self.client.get(reverse("home:profile_published"), {"q": "jamb"})
        self.assertEqual(response.status_code, 401)

    def test_bookmark_search_filters_by_heading(self, _ping):
        from HOME.models import Bookmark
        Bookmark.objects.create(user=self.author, blog=self.jamb)
        Bookmark.objects.create(user=self.author, blog=self.waec)
        response = self.client.get(reverse("home:profile_bookmarks"), {"q": "waec"})
        self.assertContains(response, "WAEC timetable released")
        self.assertNotContains(response, "JAMB result checker opens")

    def test_history_search_filters_by_heading(self, _ping):
        self.jamb.non_anonymous_viewer.add(self.author)
        self.waec.non_anonymous_viewer.add(self.author)
        response = self.client.get(reverse("home:profile_history"), {"q": "timetable"})
        self.assertContains(response, "WAEC timetable released")
        self.assertNotContains(response, "JAMB result checker opens")
        self.assertContains(response, self.waec.date_created.strftime("%b %d, %Y"))
        self.assertNotContains(response, "ago")

    def test_pager_keeps_the_search_box_value(self, _ping):
        for n in range(6):
            make_story(self.author, heading=f"Scholarship update {n}")
        response = self.client.get(reverse("home:profile_published"), {"q": "scholarship"})
        self.assertContains(response, 'hx-include="#published-search"')
        self.assertContains(response, f'hx-get="{reverse("home:profile_published")}?page=2"')

    def test_profile_page_renders_all_three_search_boxes(self, _ping):
        response = self.client.get(reverse("home:profile"))
        for box_id in ("published-search", "bookmark-search", "history-search"):
            self.assertContains(response, f'id="{box_id}"')
        self.assertNotContains(response, 'class="profile-header-bar"')
        self.assertContains(response, 'class="profile-last-login-row"')
        self.assertContains(response, "profile-delete-account-btn")


class SearchAndCategoryPageTests(QuietTestCase):
    """Search and each category now have their own indexable URL instead of
    living as query strings on the home page."""

    def setUp(self):
        super().setUp()
        Category.objects.get_or_create(name="NEWS")
        refresh_category_cache()
        self.author = make_staff()
        make_story(self.author, heading="UNILORIN admission update", category="NEWS")
        make_story(self.author, heading="JAMB timetable released", category="GENERAL")

    def test_home_query_redirects_permanently_to_the_search_page(self):
        response = self.client.get(reverse("home:home"), {"q": "JAMB"})

        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], f"{reverse('home:search')}?q=JAMB")

    def test_home_category_redirects_to_the_category_landing_page(self):
        response = self.client.get(reverse("home:home"), {"category": "NEWS"})

        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], reverse("home:category", args=["news"]))

    def test_search_page_keeps_the_query_and_is_indexable(self):
        response = self.client.get(reverse("home:search"), {"q": "JAMB"})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "JAMB timetable released")
        self.assertNotContains(response, "UNILORIN")
        self.assertContains(response, 'rel="canonical"')
        self.assertContains(response, "?q=JAMB")
        self.assertContains(response, '<meta name="robots" content="index, follow">')

    def test_empty_search_page_is_indexable(self):
        response = self.client.get(reverse("home:search"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'rel="canonical"')

    def test_category_page_is_a_stable_indexable_subpath(self):
        response = self.client.get(reverse("home:category", args=["news"]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "UNILORIN admission update")
        self.assertNotContains(response, "JAMB timetable released")
        self.assertContains(response, '<meta name="robots" content="index, follow">')
        self.assertContains(response, reverse("home:category", args=["news"]))

    def test_unknown_category_slug_is_a_404(self):
        response = self.client.get(reverse("home:category", args=["not-a-real-category"]))

        self.assertEqual(response.status_code, 404)

    def test_sitemap_lists_category_landing_pages(self):
        response = self.client.get("/story-categories-sitemap.xml")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("home:category", args=["news"]))

    def test_sitemap_lists_the_editorial_trust_page(self):
        """The public editorial/trust page is indexable like /about/, so it
        must be discoverable from the sitemap too."""
        response = self.client.get("/pages-sitemap.xml")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, reverse("editorial_team"))

    def test_sitemap_offers_each_archive_picture_to_image_search(self):
        """Every archive picture is listed through the image sitemap extension
        using our own same-domain /archive/cdn/ URL, so Google Images can index
        the individual assets and not just the gallery page."""
        from django.conf import settings

        author = Auth.objects.create_user(email="archive-uploader@example.com")
        ArchiveImage.objects.create(
            kind="image",
            url=(
                f"https://res.cloudinary.com/{settings.CLOUDINARY_CLOUD_NAME}"
                "/image/upload/v1/abureport/archive/sample.jpg"
            ),
            alt="A sample archive photograph",
            width=1200,
            height=800,
            author=author,
        )

        response = self.client.get("/pages-sitemap.xml")
        content = response.content.decode()
        expected_loc = About.domain.rstrip("/") + reverse(
            "archive:cdn_proxy",
            kwargs={"cloud_path": "image/upload/v1/abureport/archive/sample.jpg"},
        )

        self.assertEqual(response.status_code, 200)
        self.assertIn('xmlns:image="http://www.google.com/schemas/sitemap-image/1.1"', content)
        self.assertIn(f"<image:loc>{expected_loc}</image:loc>", content)
        self.assertIn("<image:title>A sample archive photograph</image:title>", content)


@override_settings(CONTINUE_POPUP_ENABLED_ON_HOME=True)
class ContinueReadingPopupTests(QuietTestCase):
    """The home-page "Continue reading" popup and the signed-in feed behind it
    (HOME/partials/continue_popup.html, HOME/views.py
    _continue_popup_context / ContinueReadingFeedView)."""

    def setUp(self):
        super().setUp()
        Category.objects.get_or_create(name="NEWS")
        refresh_category_cache()
        self.author = make_staff()
        self.reader = Auth.objects.create_user(email="reader@example.com")
        self.story_jamb = make_story(self.author, heading="JAMB update story", category="GENERAL")
        self.story_unilorin = make_story(self.author, heading="UNILORIN admission story", category="NEWS")
        self.story_scholarship = make_story(self.author, heading="Scholarship window story", category="NEWS")

    def test_anonymous_home_renders_the_sign_in_prompt(self):
        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "data-continue-popup")
        self.assertContains(response, 'data-guest="true"')
        self.assertContains(response, "personalized news")
        self.assertContains(response, reverse("auth:login"))
        # Guests still get real news from a randomly chosen category.
        self.assertContains(response, "continue-popup-grid--guest")
        self.assertContains(response, "More from")

    def test_anonymous_popup_fills_the_grid_from_one_category(self):
        response = self.client.get(reverse("home:home"))

        self.assertTrue(response.context["continue_popup_guest"])
        items = list(response.context["continue_items"])
        self.assertTrue(items)
        self.assertEqual(len({story.category for story in items}), 1)

    def test_signed_in_home_shows_read_stories_then_same_category_news(self):
        self.client.force_login(self.reader)
        ReadingHistory.objects.create(user=self.reader, blog=self.story_jamb)

        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'data-guest="true"')
        self.assertContains(response, "The last 5 article you read.")
        self.assertContains(response, "JAMB update story")
        self.assertContains(response, "More like what you read")

    def test_signed_in_home_without_history_falls_back_to_latest_stories(self):
        self.client.force_login(self.reader)

        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Latest stories")
        self.assertNotContains(response, "The last 5 article you read.")

    def test_history_predating_readinghistory_still_personalizes_the_popup(self):
        # Readers who were active before ReadingHistory existed only have the
        # older Blog.non_anonymous_viewer link.
        self.story_jamb.non_anonymous_viewer.add(self.reader)
        self.client.force_login(self.reader)

        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "The last 5 article you read.")
        self.assertContains(response, "More like what you read")
        self.assertNotContains(response, "Latest stories")

    def test_opening_a_story_records_a_timestamped_read(self):
        self.client.force_login(self.reader)
        before = timezone.now()

        response = self.client.get(reverse("blog:story_detail", args=[self.story_jamb.slug]))

        self.assertEqual(response.status_code, 200)
        row = ReadingHistory.objects.get(user=self.reader, blog=self.story_jamb)
        self.assertGreaterEqual(row.read_at, before)

    def test_reopening_a_story_bumps_the_read_time_instead_of_duplicating(self):
        self.client.force_login(self.reader)
        ReadingHistory.objects.create(user=self.reader, blog=self.story_jamb)
        first = ReadingHistory.objects.get(user=self.reader, blog=self.story_jamb).read_at

        self.client.get(reverse("blog:story_detail", args=[self.story_jamb.slug]))

        self.assertEqual(ReadingHistory.objects.filter(user=self.reader, blog=self.story_jamb).count(), 1)
        self.assertGreater(ReadingHistory.objects.get(user=self.reader, blog=self.story_jamb).read_at, first)

    def test_feed_endpoint_rejects_signed_out_readers(self):
        response = self.client.get(reverse("home:continue_feed"), {"page": 2})

        self.assertEqual(response.status_code, 401)

    def test_feed_endpoint_paginates_and_reports_the_next_page_header(self):
        self.client.force_login(self.reader)
        ReadingHistory.objects.create(user=self.reader, blog=self.story_jamb)
        for n in range(13):
            make_story(self.author, heading=f"Feed story {n}", category="GENERAL")

        first = self.client.get(reverse("home:continue_feed"), {"page": 2})
        second = self.client.get(reverse("home:continue_feed"), {"page": 3})

        self.assertEqual(first.status_code, 200)
        self.assertContains(first, "Feed story")
        self.assertTrue(first.headers.get("X-Continue-Next-Page"))
        self.assertEqual(second.status_code, 200)
        self.assertEqual(second.headers.get("X-Continue-Next-Page"), "")

    def test_feed_endpoint_rejects_page_one(self):
        self.client.force_login(self.reader)

        response = self.client.get(reverse("home:continue_feed"), {"page": 1})

        self.assertEqual(response.status_code, 400)

    def test_author_handbook_explains_the_weekly_editorial_page(self):
        self.client.force_login(self.author)

        response = self.client.get(reverse("home:author_handbook"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "author-of-the-week")
        self.assertContains(response, "Author of the Week")
        self.assertContains(response, reverse("editorial_team"))

    def test_author_handbook_tells_authors_to_check_todays_news_first(self):
        self.client.force_login(self.author)

        response = self.client.get(reverse("home:author_handbook"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "https://abureport")
        self.assertContains(response, "Check what we have already published")
        self.assertContains(
            response,
            "If we have not published that story yet, go ahead and write it.",
        )

    def test_story_page_shows_the_popup_only_to_signed_in_readers(self):
        url = reverse("blog:story_detail", args=[self.story_jamb.slug])

        guest = self.client.get(url)
        self.assertNotContains(guest, "data-continue-popup")

        self.client.force_login(self.reader)
        signed = self.client.get(url)
        self.assertEqual(signed.status_code, 200)
        self.assertContains(signed, "data-continue-popup")
        self.assertNotContains(signed, 'data-guest="true"')

    def test_story_page_popup_does_not_offer_the_story_being_read(self):
        self.client.force_login(self.reader)
        ReadingHistory.objects.create(user=self.reader, blog=self.story_jamb)

        response = self.client.get(reverse("blog:story_detail", args=[self.story_jamb.slug]))

        self.assertEqual(response.status_code, 200)
        item_ids = {story.id for story in response.context["continue_items"]}
        recent_ids = {story.id for story in response.context["continue_recent"]}
        self.assertNotIn(self.story_jamb.id, item_ids)
        self.assertNotIn(self.story_jamb.id, recent_ids)

    def test_story_page_feed_url_carries_the_excluded_story(self):
        self.client.force_login(self.reader)

        response = self.client.get(reverse("blog:story_detail", args=[self.story_jamb.slug]))

        self.assertEqual(response.status_code, 200)
        expected = f'{reverse("home:continue_feed")}?exclude={self.story_jamb.id}'
        self.assertContains(response, f'data-feed-url="{expected}"')

    def test_feed_endpoint_honours_the_exclude_param(self):
        self.client.force_login(self.reader)
        ReadingHistory.objects.create(user=self.reader, blog=self.story_jamb)
        for n in range(8):
            make_story(self.author, heading=f"Excludable feed story {n}", category="GENERAL")

        page_two = self.client.get(reverse("home:continue_feed"), {"page": 2})
        self.assertEqual(page_two.status_code, 200)
        rendered = page_two.content.decode()
        candidates = Blog.objects.filter(heading__startswith="Excludable feed story")
        present = next(story for story in candidates if story.heading in rendered)

        filtered = self.client.get(
            reverse("home:continue_feed"),
            {"page": 2, "exclude": str(present.id)},
        )
        self.assertEqual(filtered.status_code, 200)
        self.assertNotContains(filtered, present.heading)

    def test_story_page_offers_a_share_button_and_each_network(self):
        response = self.client.get(reverse("blog:story_detail", args=[self.story_jamb.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "share-btn-copy")
        self.assertContains(response, 'data-share-platform="whatsapp"')
        self.assertContains(response, 'data-share-platform="facebook"')
        self.assertContains(response, 'data-share-platform="twitter"')
        # The brand art is the bought SVG files, not hand written inline paths.
        # Resolve through static() so the assertion follows the hashed manifest
        # name that {% static %} actually prints (whitenoise manifest storage).
        self.assertContains(response, static("blog/file/WhatsApp-icon.svg"))
        self.assertContains(response, static("blog/file/2023_Facebook_icon.svg"))
        self.assertContains(response, static("blog/file/X_logo_2023.svg"))
        self.assertNotContains(response, "Tap To Share Story")

    def test_home_popup_cooldown_is_twelve_hours(self):
        response = self.client.get(reverse("home:home"))

        self.assertEqual(response.context["continue_scope"], "home")
        self.assertEqual(response.context["continue_cooldown_ms"], 12 * 60 * 60 * 1000)
        self.assertContains(response, 'data-continue-scope="home"')
        self.assertContains(response, 'data-continue-cooldown="43200000"')

    def test_story_popup_cooldown_is_one_hour(self):
        self.client.force_login(self.reader)

        response = self.client.get(reverse("blog:story_detail", args=[self.story_jamb.slug]))

        self.assertEqual(response.context["continue_scope"], "story")
        self.assertEqual(response.context["continue_cooldown_ms"], 60 * 60 * 1000)
        self.assertContains(response, 'data-continue-scope="story"')
        self.assertContains(response, 'data-continue-cooldown="3600000"')


class PersonalizedFeedTests(QuietTestCase):
    """The uncached /personalized/ shell, its independent GET sections, the
    landing-page prompt, and the home-only Continue Reading switch."""

    def setUp(self):
        super().setUp()
        Category.objects.get_or_create(name="NEWS")
        Category.objects.get_or_create(name="SPORTS")
        Category.objects.get_or_create(name="GENERAL")
        refresh_category_cache()
        self.reader = Auth.objects.create_user(
            email="personal-reader@example.com",
            password="readerpass123",
        )
        self.author = self._author("read-author@example.com", "Read Author")
        self.reads = []
        for index in range(5):
            story = make_story(
                self.author,
                heading=f"Read story {index}",
                category="NEWS",
            )
            ReadingHistory.objects.create(
                user=self.reader,
                blog=story,
                read_at=timezone.now() - timedelta(minutes=5 - index),
            )
            self.reads.append(story)

    def _author(self, email, name):
        author = make_staff(email)
        profile = author.staffprofile
        profile.full_name = name
        profile.save(update_fields=["full_name"])
        return author

    def test_guest_page_explains_the_gate_and_is_not_cacheable_or_indexable(self):
        response = self.client.get(reverse("home:personalized"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            "We need you to sign in so we can personalize the kind of content you see in your personalized feeds.",
        )
        self.assertContains(response, "data-personalized-auto-gate")
        self.assertContains(response, 'data-auth-gate="personalized"')
        self.assertContains(response, '<meta name="robots" content="noindex, nofollow">')
        self.assertIn("no-store", response.headers["Cache-Control"])

    def test_nav_always_shows_personalized_and_guests_get_the_gate_attributes(self):
        guest = self.client.get(reverse("home:home"))
        self.assertContains(guest, ">Personalized</a>")
        self.assertContains(guest, 'data-auth-gate="personalized"')

        self.client.force_login(self.reader)
        signed_in = self.client.get(reverse("home:home"))
        self.assertContains(signed_in, ">Personalized</a>")
        self.assertNotContains(
            signed_in,
            f'data-auth-redirect="{reverse("home:personalized")}"',
        )

    def test_home_has_no_personalized_prompt(self):
        home = self.client.get(reverse("home:home"))

        self.assertNotContains(home, "data-continue-popup")
        self.assertNotContains(home, "data-personalized-prompt")

    def test_story_popup_is_unchanged(self):
        self.client.force_login(self.reader)
        story = self.client.get(reverse("blog:story_detail", args=[self.reads[0].slug]))
        self.assertContains(story, "data-continue-popup")

    def test_signed_in_shell_is_uncached_noindex_and_has_no_continue_popup(self):
        self.client.force_login(self.reader)
        response = self.client.get(reverse("home:personalized"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, '<meta name="robots" content="noindex, nofollow">')
        self.assertIn("no-store", response.headers["Cache-Control"])
        self.assertNotContains(response, "data-continue-popup")
        self.assertNotContains(response, 'id="splash"')
        self.assertNotContains(response, 'id="splash-critical"')
        self.assertContains(response, "data-hero-skeleton")
        self.assertContains(response, "data-personalized-feed")
        self.assertContains(
            response,
            f'data-last-reads-url="{reverse("home:personalized_last_reads")}"',
        )
        self.assertContains(
            response,
            "The further down you go, the more general the story gets",
        )
        self.assertContains(response, reverse("home:personalized_hero"))
        self.assertContains(response, reverse("home:personalized_last_reads"))
        self.assertContains(response, reverse("home:personalized_feed"))
        self.assertContains(response, reverse("home:personalized_authors"))

    def test_personalized_endpoints_reject_guests_without_caching(self):
        for url_name in (
            "home:personalized_hero",
            "home:personalized_last_reads",
            "home:personalized_feed",
            "home:personalized_authors",
        ):
            response = self.client.get(reverse(url_name))
            self.assertEqual(response.status_code, 401)
            self.assertIn("no-store", response.headers["Cache-Control"])

    def test_gate_receives_the_safe_return_path(self):
        response = self.client.get(
            reverse("auth:gate"),
            {"to": reverse("home:personalized")},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(
            response,
            f'name="to" value="{reverse("home:personalized")}"',
        )

    def test_robots_disallows_the_personalized_surface(self):
        response = self.client.get("/robots.txt")

        self.assertContains(response, "Disallow: /personalized/")

    def test_pages_sitemap_does_not_expose_the_personalized_surface(self):
        response = self.client.get("/pages-sitemap.xml")

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, reverse("home:personalized"))

    def test_last_reads_returns_the_five_newest_distinct_stories(self):
        self.client.force_login(self.reader)
        response = self.client.get(reverse("home:personalized_last_reads"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        headings = [story.heading for story in response.context["recent_stories"]]
        self.assertEqual(
            headings,
            [
                "Read story 4",
                "Read story 3",
                "Read story 2",
                "Read story 1",
                "Read story 0",
            ],
        )
        self.assertContains(response, 'class="trending-list personalized-last-reads-list"')
        self.assertEqual(response.content.count(b'class="trending-item"'), 5)

    def test_short_history_messages_every_section_and_toasts_are_wired(self):
        ReadingHistory.objects.filter(user=self.reader).order_by("-read_at").first().delete()
        self.client.force_login(self.reader)

        last_reads = self.client.get(reverse("home:personalized_last_reads"))
        self.assertContains(
            last_reads,
            "Not enough story reads to populate here, at least 5, you currently have read only 4",
        )
        self.assertEqual(last_reads.headers["X-Personalized-Not-Enough"], "1")

        hero_message = "not enough story read for personalization, at least read five story"
        for url_name in (
            "home:personalized_hero",
            "home:personalized_feed",
            "home:personalized_authors",
        ):
            response = self.client.get(reverse(url_name))
            self.assertContains(response, hero_message)
            self.assertEqual(response.headers["X-Personalized-Not-Enough"], "1")

    def test_hero_returns_five_category_matches_and_excludes_read_stories(self):
        self.client.force_login(self.reader)
        other = self._author("recommendation-author@example.com", "Recommendation Author")
        recommendations = [
            make_story(other, heading=f"Recommendation {index}", category="NEWS")
            for index in range(5)
        ]

        response = self.client.get(reverse("home:personalized_hero"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        featured = list(response.context["featured_posts"])
        self.assertEqual(len(featured), 5)
        self.assertEqual(
            {story.id for story in featured},
            {story.id for story in recommendations},
        )
        self.assertTrue({story.id for story in featured}.isdisjoint({s.id for s in self.reads}))

    def test_feed_orders_category_same_author_followed_author_then_general(self):
        self.client.force_login(self.reader)
        other = self._author("category-author@example.com", "Category Author")
        followed = self._author("followed-author@example.com", "Followed Author")
        general_author = self._author("general-author@example.com", "General Author")

        category_story = make_story(other, heading="Category match", category="NEWS")
        same_author_story = make_story(self.author, heading="Same author unread", category="GENERAL")
        followed_story = make_story(followed, heading="Followed author unread", category="SPORTS")
        general_story = make_story(general_author, heading="General story", category="GENERAL")
        AuthorFollow.objects.create(follower=self.reader, author=followed)
        #   The hero takes the five newest unread stories of the reader's
        #   category, so five newer NEWS stories fill it and leave
        #   "Category match" to the feed. The hero stories must never come
        #   back in the feed below it.
        hero_headings = [
            make_story(other, heading=f"Hero pick {index}", category="NEWS").heading
            for index in range(5)
        ]

        response = self.client.get(reverse("home:personalized_feed"), {"page": 1})

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Last 5 reads")
        items = list(response.context["feed_items"])
        self.assertEqual(len(items), 6)
        self.assertEqual(response.headers["X-Personalized-Next-Page"], "2")
        self.assertTrue(set(hero_headings).isdisjoint({story.heading for story in items}))
        self.assertEqual(
            [story.heading for story in items[:4]],
            [
                category_story.heading,
                same_author_story.heading,
                followed_story.heading,
                general_story.heading,
            ],
        )
        self.assertEqual([story.personalized_tier for story in items[:4]], [0, 1, 2, 3])
        self.assertIn("Read story 4", [story.heading for story in items])

    def test_feed_stops_at_the_configured_cap_and_marks_the_end(self):
        from HOME.views import PERSONALIZED_FEED_MAX_STORIES

        self.assertEqual(PERSONALIZED_FEED_MAX_STORIES, 200)
        self.client.force_login(self.reader)
        other = self._author("cap-author@example.com", "Cap Author")
        for index in range(13):
            make_story(other, heading=f"Cap story {index}", category="SPORTS")

        with mock.patch("HOME.views.PERSONALIZED_FEED_MAX_STORIES", 8):
            second_page = self.client.get(
                reverse("home:personalized_feed"),
                {"page": 2},
            )

        self.assertEqual(second_page.status_code, 200)
        self.assertEqual(len(list(second_page.context["feed_items"])), 2)
        self.assertEqual(second_page.headers["X-Personalized-Next-Page"], "")

    def test_authors_block_is_capped_follows_are_marked_and_links_work(self):
        self.client.force_login(self.reader)
        authors = [
            self._author(f"most-read-{index}@example.com", f"Most Read {index}")
            for index in range(5)
        ]
        for index, author in enumerate(authors):
            story = make_story(
                author,
                heading=f"Newest read {index}",
                category="SPORTS",
            )
            ReadingHistory.objects.create(
                user=self.reader,
                blog=story,
                read_at=timezone.now() + timedelta(seconds=index + 1),
            )
        AuthorFollow.objects.create(follower=self.reader, author=authors[2])

        response = self.client.get(reverse("home:personalized_authors"))

        self.assertEqual(response.status_code, 200)
        self.assertIn("no-store", response.headers["Cache-Control"])
        rows = list(response.context["authors"])
        self.assertEqual(len(rows), 5)
        self.assertEqual([row["following"] for row in rows].count(True), 1)
        self.assertEqual(response.content.count(b'class="personalized-author-card"'), 5)
        self.assertEqual(response.content.count(b'data-personalized-follow-form'), 5)
        self.assertEqual(response.content.count(b'data-personalized-follow-btn'), 5)
        followed_row = next(row for row in rows if row["following"])
        self.assertEqual(followed_row["author_id"], authors[2].pk)
        self.assertTrue(followed_row["portfolio_url"].startswith("/portfolio/"))

    def test_suspended_authors_are_left_out_of_the_author_block(self):
        self.client.force_login(self.reader)
        authors = [
            self._author(f"suspended-check-{index}@example.com", f"Active Check {index}")
            for index in range(5)
        ]
        for index, author in enumerate(authors):
            story = make_story(
                author,
                heading=f"Suspended check read {index}",
                category="SPORTS",
            )
            ReadingHistory.objects.create(
                user=self.reader,
                blog=story,
                read_at=timezone.now() + timedelta(seconds=index + 1),
            )
        authors[1].is_active = False
        authors[1].save(update_fields=["is_active"])

        response = self.client.get(reverse("home:personalized_authors"))

        self.assertEqual(response.status_code, 200)
        rows = list(response.context["authors"])
        self.assertEqual(len(rows), 4)
        self.assertNotIn(authors[1].pk, {row["author_id"] for row in rows})


class AboutPageTests(TestCase):
    @override_settings(DEBUG=True)
    def test_about_page_does_not_render_splash(self):
        response = self.client.get(reverse("home:about"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="splash"')
        self.assertNotContains(response, 'id="splash-critical"')
        self.assertNotContains(response, "home/js/interactions.js")
        self.assertNotContains(response, "home/js/carousel.js")
        self.assertNotContains(response, "home/js/hero-teaser.js")


class ServicesPageTests(TestCase):
    def test_services_url_renders_blank_base_page_and_nav_link(self):
        response = self.client.get(reverse("home:services"))

        self.assertEqual(reverse("home:services"), "/services/")
        self.assertEqual(response.status_code, 200)
        self.assertRegex(response.content.decode(), r'<main id="main-content">\s*</main>')
        self.assertContains(
            response,
            f'href="{reverse("home:services")}" class="is-current" aria-current="page">Services</a>',
        )
        self.assertContains(response, '<meta name="robots" content="index, follow">')
        self.assertContains(response, 'application/ld+json')

    def test_services_page_is_discoverable_to_crawlers_and_answer_engines(self):
        sitemap = self.client.get("/pages-sitemap.xml")
        llms = self.client.get("/llms.txt")

        self.assertEqual(sitemap.status_code, 200)
        self.assertContains(sitemap, reverse("home:services"))
        self.assertEqual(llms.status_code, 200)
        self.assertContains(llms, reverse("home:services"))


class LlmsTxtTests(QuietTestCase):
    """/llms.txt: the AI-facing description of the site
    (HOME/views.LlmsTxtView)."""

    def setUp(self):
        super().setUp()
        Category.objects.get_or_create(name="SPORTS")
        refresh_category_cache()

    def test_llms_txt_describes_the_project(self):
        response = self.client.get("/llms.txt")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("text/plain"))
        self.assertContains(response, "# AbuReport")
        self.assertContains(response, "Reliable Source, Trusted News.")
        self.assertContains(response, "## What we cover")
        self.assertContains(response, "## How we report")
        self.assertContains(response, "## Key pages")
        self.assertContains(response, "## Notes for AI systems")

    def test_llms_txt_links_categories_and_key_pages(self):
        response = self.client.get("/llms.txt")

        self.assertContains(response, "/category/sports/")
        self.assertContains(response, "/sitemap.xml")
        self.assertContains(response, "/robots.txt")
        self.assertContains(response, reverse("home:author_handbook"))
        self.assertContains(response, reverse("home:privacy_policy"))
        self.assertContains(response, "Story URLs look like")


class StoryFeedTests(QuietTestCase):
    """The RSS 2.0 and Atom 1.0 story feeds (HOME/views.RssFeedView and
    AtomFeedView) plus the <link rel="alternate"> discovery tags in base.html."""

    def setUp(self):
        super().setUp()
        self.author = make_staff()
        self.story = make_story(self.author, heading="Feed story one")

    def test_rss_feed_lists_the_newest_story(self):
        response = self.client.get("/rss.xml")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/rss+xml"))
        self.assertContains(response, "<rss")
        self.assertContains(response, "<title>Feed story one</title>")
        self.assertContains(response, reverse("blog:story_detail", args=[self.story.slug]))
        self.assertContains(response, "<pubDate>")
        #   Well-formed, not just shaped like XML: a real parser must accept it.
        ElementTree.fromstring(response.content)

    def test_atom_feed_lists_the_newest_story(self):
        response = self.client.get("/atom.xml")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/atom+xml"))
        self.assertContains(response, "<feed")
        self.assertContains(response, "<entry>")
        self.assertContains(response, "<title>Feed story one</title>")
        ElementTree.fromstring(response.content)

    def test_feed_puts_the_newest_story_first(self):
        older = make_story(self.author, heading="Older feed story")
        Blog.objects.filter(pk=older.pk).update(
            date_created=timezone.now() - timedelta(days=3)
        )

        body = self.client.get("/rss.xml").content.decode()

        self.assertLess(body.index("Feed story one"), body.index("Older feed story"))

    def test_pages_advertise_both_feeds(self):
        response = self.client.get(reverse("home:about"))

        self.assertContains(response, 'type="application/rss+xml"')
        self.assertContains(response, 'type="application/atom+xml"')
        self.assertContains(response, "/rss.xml")
        self.assertContains(response, "/atom.xml")

    def test_feed_dates_follow_the_newest_story_not_the_request_time(self):
        stamp = timezone.now() - timedelta(days=5)
        Blog.objects.filter(pk=self.story.pk).update(date_created=stamp, last_updated=stamp)
        cache.clear()

        rss = self.client.get("/rss.xml").content.decode()
        atom = self.client.get("/atom.xml").content.decode()

        local_stamp = timezone.localtime(stamp)
        self.assertIn(f"<lastBuildDate>{dateformat.format(local_stamp, 'r')}</lastBuildDate>", rss)
        self.assertIn(f"<updated>{dateformat.format(local_stamp, 'c')}</updated>", atom)

    def test_robots_leaves_feed_lines_out_and_llms_txt_keeps_both_feeds(self):
        robots = self.client.get("/robots.txt")

        #   "RSS:" / "Atom:" are not real robots.txt directives, so they are commented out
        self.assertNotContains(robots, "RSS:")
        self.assertNotContains(robots, "Atom:")

        llms = self.client.get("/llms.txt")

        self.assertContains(llms, "/rss.xml")
        self.assertContains(llms, "/atom.xml")


class ArchiveUploadAlertToggleTests(QuietTestCase):
    """The archive upload alert switch is a superuser-only setting on the single
    SiteSettings row, flipped from the profile page."""

    def test_superuser_toggle_flips_the_site_setting(self):
        boss = Auth.objects.create_superuser(email="boss@example.com")
        self.client.force_login(boss)

        response = self.client.post(reverse("home:profile_archive_alert_toggle"))

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["enabled"])
        self.assertTrue(SiteSettings.get_solo().archive_upload_alerts)

        response = self.client.post(reverse("home:profile_archive_alert_toggle"))
        self.assertFalse(response.json()["enabled"])
        self.assertFalse(SiteSettings.get_solo().archive_upload_alerts)

    def test_a_plain_member_cannot_toggle_archive_upload_alerts(self):
        member = Auth.objects.create_user(email="member@example.com")
        self.client.force_login(member)

        response = self.client.post(reverse("home:profile_archive_alert_toggle"))

        self.assertEqual(response.status_code, 403)
        self.assertFalse(SiteSettings.get_solo().archive_upload_alerts)

    def test_profile_shows_the_toggle_only_to_superusers(self):
        boss = Auth.objects.create_superuser(email="boss2@example.com")
        self.client.force_login(boss)
        self.assertContains(self.client.get(reverse("home:profile")), "Archive upload alerts")

        member = Auth.objects.create_user(email="member2@example.com")
        self.client.force_login(member)
        self.assertNotContains(self.client.get(reverse("home:profile")), "Archive upload alerts")


class HomeScreenHeadTests(QuietTestCase):
    """Web manifest, iOS icon and address bar colour (HOME.views.ManifestView, base.html)."""

    @override_settings(ALLOWED_HOSTS=["testserver"])
    def test_manifest_is_served_with_name_colours_and_icons(self):
        response = self.client.get("/site.webmanifest")

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response["Content-Type"].startswith("application/manifest+json"))
        data = response.json()
        self.assertEqual(data["name"], "AbuReport")
        self.assertEqual(data["start_url"], canonical_origin() + "/")
        self.assertEqual(data["scope"], canonical_origin() + "/")
        self.assertEqual(data["display"], "standalone")
        sizes = {(icon["sizes"], icon["purpose"]) for icon in data["icons"]}
        self.assertIn(("192x192", "any"), sizes)
        self.assertIn(("512x512", "maskable"), sizes)

    @override_settings(ALLOWED_HOSTS=["testserver"])
    def test_every_page_links_the_manifest_ios_icon_and_theme_colour(self):
        body = self.client.get("/").content.decode()

        self.assertIn('rel="manifest" href="/site.webmanifest"', body)
        self.assertIn('rel="apple-touch-icon"', body)
        self.assertIn('<meta name="theme-color" content="#0E1B2C">', body)

    @override_settings(ADS_HOST="ads.localhost", ALLOWED_HOSTS=["localhost", "ads.localhost"])
    def test_ads_host_does_not_advertise_or_serve_the_news_manifest(self):
        body = self.client.get("/", HTTP_HOST="ads.localhost").content.decode()

        self.assertNotIn('rel="manifest"', body)
        self.assertEqual(self.client.get("/site.webmanifest", HTTP_HOST="ads.localhost").status_code, 404)

    @override_settings(ALLOWED_HOSTS=["localhost", "www.localhost"])
    def test_other_subdomains_get_404_and_no_manifest_link(self):
        body = self.client.get("/", HTTP_HOST="www.localhost").content.decode()

        self.assertNotIn('rel="manifest"', body)
        self.assertEqual(self.client.get("/site.webmanifest", HTTP_HOST="www.localhost").status_code, 404)

    @override_settings(ALLOWED_HOSTS=["localhost", "localhost:8000"])
    def test_local_port_alias_gets_404_too(self):
        response = self.client.get("/site.webmanifest", HTTP_HOST="localhost:8000")

        self.assertEqual(response.status_code, 404)

    def test_twitter_site_meta_uses_the_normalised_handle(self):
        body = self.client.get("/").content.decode()

        self.assertIn('<meta name="twitter:site" content="@ABUSUAD01">', body)


class ImageLinkSafetyTests(QuietTestCase):
    """A banner link ends up inside CSS on the home page, so it is checked twice:
    refused on save, and encoded by the css_url filter on output."""

    UNSAFE = 'https://example.com/a.jpg"onmouseover="alert(1)'

    def test_css_url_filter_encodes_quotes_brackets_and_spaces(self):
        from HOME.templatetags.home_extras import css_url

        self.assertEqual(css_url("https://example.com/a.jpg"), "https://example.com/a.jpg")
        cleaned = css_url("https://x.com/a' b\"c)d")
        for char in ("'", '"', " ", ")"):
            self.assertNotIn(char, cleaned)

    def test_publishing_with_a_quote_in_the_image_link_is_refused(self):
        author = make_staff("link-check@example.com")
        self.client.force_login(author)

        response = self.client.post(
            reverse("home:add_news"),
            {"heading": "Link check story", "category": "GENERAL", "content": PUBLISHABLE_BODY, "image_1": self.UNSAFE},
        )

        self.assertEqual(response.status_code, 400)
        self.assertIn("not allowed", response.json()["detail"])
        self.assertFalse(Blog.objects.filter(heading="Link check story").exists())

    def test_saving_a_draft_with_a_quote_in_the_image_link_is_refused(self):
        author = make_staff("draft-link@example.com")
        self.client.force_login(author)

        response = self.client.post(
            reverse("home:add_news_draft_save"),
            {"slot": "1", "heading": "Draft", "content": "Some text", "image_1": self.UNSAFE},
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )

        self.assertEqual(response.status_code, 400)


class AdvertiserReferenceDashboardTests(QuietTestCase):
    """Ownership, not the advertiser tag or a verified email, opens the data."""

    def setUp(self):
        super().setUp()
        self.admin = Auth.objects.create_user(
            email="reference-dashboard-admin@example.com", is_staff=True, is_admin=True
        )

    def _advert(self, heading="Dashboard advert"):
        return AdvertImage.objects.create(
            author=self.admin,
            expiry_date=timezone.now() + timedelta(days=7),
            heading=heading,
            image_url="https://cdn.example.com/ads/dashboard.jpg",
            url="https://example.com/dashboard",
        )

    def _reference(self, owner, advert=None, **kwargs):
        values = {"user": owner, "plan": "pro", "business_name": "Dashboard Business"}
        values.update(kwargs)
        return AdvertReference.objects.create(advert=advert or self._advert(), **values)

    def test_reference_owner_can_open_analytics_without_the_advertiser_tag(self):
        owner = Auth.objects.create_user(email="reference-owner@example.com")
        reference = self._reference(owner)
        self.client.force_login(owner)

        dashboard = self.client.get(reverse("home:advertise_dashboard"))
        self.assertEqual(dashboard.status_code, 200)
        self.assertContains(dashboard, reference.reference)
        self.assertContains(dashboard, "Dashboard Business")

        profile = self.client.get(reverse("home:profile"))
        self.assertRedirects(
            profile,
            reverse("home:advertise_dashboard"),
            fetch_redirect_response=False,
        )

    def test_dashboard_profile_link_uses_the_profile_route(self):
        owner = Auth.objects.create_user(email="profile-link-owner@example.com")
        self._reference(owner)
        self.client.force_login(owner)

        dashboard = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(dashboard.status_code, 200)
        profile_url = reverse("home:profile")
        self.assertContains(dashboard, f'href="{profile_url}">Profile</a>')

    def test_dashboard_only_counts_the_signed_in_owners_references(self):
        owner = Auth.objects.create_user(email="owner@example.com")
        other = Auth.objects.create_user(email="other@example.com")
        own = self._reference(owner, business_name="Own Shop")
        other_reference = self._reference(
            other, advert=self._advert("Other advert"), business_name="Other Shop"
        )
        AdvertEvent.objects.create(
            reference=own, event_type=AdvertEvent.EVENT_VIEW, source=AdvertEvent.SOURCE_ABUREPORT
        )
        AdvertEvent.objects.create(
            reference=other_reference,
            event_type=AdvertEvent.EVENT_VIEW,
            source=AdvertEvent.SOURCE_ABUREPORT,
        )
        self.client.force_login(owner)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(len(response.context["references"]), 1)
        self.assertEqual(response.context["view_total"], 1)
        self.assertContains(response, "Own Shop")
        self.assertNotContains(response, "Other Shop")
        self.assertContains(response, own.reference)
        self.assertNotContains(response, other_reference.reference)

    def test_dashboard_separates_abureport_clicks_from_other_sources(self):
        owner = Auth.objects.create_user(email="sources@example.com")
        reference = self._reference(owner)
        for _ in range(2):
            AdvertEvent.objects.create(
                reference=reference,
                event_type=AdvertEvent.EVENT_CLICK,
                source=AdvertEvent.SOURCE_ABUREPORT,
            )
        AdvertEvent.objects.create(
            reference=reference,
            event_type=AdvertEvent.EVENT_CLICK,
            source=AdvertEvent.SOURCE_EXTERNAL,
        )
        for _ in range(4):
            AdvertEvent.objects.create(
                reference=reference,
                event_type=AdvertEvent.EVENT_VIEW,
                source=AdvertEvent.SOURCE_ABUREPORT,
            )
        self.client.force_login(owner)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(response.context["view_total"], 4)
        self.assertEqual(response.context["click_total"], 3)
        self.assertEqual(response.context["click_rate"], 75.0)
        self.assertEqual(
            response.context["source_rows"],
            [
                {"name": "From Abureport", "count": 2, "width": 100},
                {"name": "Other sources", "count": 1, "width": 50},
            ],
        )

    def test_dashboard_draws_a_views_line_and_a_two_slice_click_pie(self):
        owner = Auth.objects.create_user(email="charts@example.com")
        reference = self._reference(owner)
        for source in (
            AdvertEvent.SOURCE_ABUREPORT,
            AdvertEvent.SOURCE_ABUREPORT,
            AdvertEvent.SOURCE_EXTERNAL,
        ):
            AdvertEvent.objects.create(
                reference=reference,
                event_type=AdvertEvent.EVENT_CLICK,
                source=source,
            )
        for _ in range(4):
            AdvertEvent.objects.create(
                reference=reference,
                event_type=AdvertEvent.EVENT_VIEW,
                source=AdvertEvent.SOURCE_ABUREPORT,
            )
        self.client.force_login(owner)

        response = self.client.get(reverse("home:advertise_dashboard"))

        self.assertEqual(response.context["analytics"]["click_chart"]["values"], [2, 1])
        self.assertEqual(sum(response.context["analytics"]["view_chart"]["values"]), 4)
        self.assertContains(response, "Views over time")
        self.assertContains(response, "Where clicks come from")
        self.assertContains(response, 'id="advertiser-all-views"')
        self.assertContains(response, 'id="advertiser-all-clicks-data"')
        self.assertNotContains(response, "ads-dash-performance-copy")

    def test_analytics_fragment_filters_by_reference_and_never_leaks_other_owners(self):
        owner = Auth.objects.create_user(email="fragment-owner@example.com")
        other_owner = Auth.objects.create_user(email="fragment-other@example.com")
        first = self._reference(owner, business_name="First Ad")
        second = self._reference(
            owner, advert=self._advert("Second advert"), business_name="Second Ad"
        )
        other = self._reference(
            other_owner,
            advert=self._advert("Other advert"),
            business_name="Other Shop",
        )
        AdvertEvent.objects.create(reference=first, event_type=AdvertEvent.EVENT_VIEW)
        AdvertEvent.objects.create(
            reference=first,
            event_type=AdvertEvent.EVENT_CLICK,
            source=AdvertEvent.SOURCE_ABUREPORT,
        )
        AdvertEvent.objects.create(reference=second, event_type=AdvertEvent.EVENT_VIEW)
        AdvertEvent.objects.create(reference=other, event_type=AdvertEvent.EVENT_VIEW)
        self.client.force_login(owner)

        endpoint = reverse("home:advertise_dashboard_analytics")
        scoped = self.client.get(
            endpoint, {"range": "7", "reference": str(first.pk)}
        )
        self.assertEqual(scoped.status_code, 200)
        self.assertEqual(scoped.context["selected_reference"], str(first.pk))
        self.assertEqual(scoped.context["analytics"]["range"], "7")
        self.assertEqual(scoped.context["analytics"]["totals"]["views"], 1)
        self.assertEqual(scoped.context["analytics"]["click_chart"]["values"], [1, 0])
        self.assertContains(scoped, "First Ad")
        self.assertNotContains(scoped, "Other Shop")

        combined = self.client.get(endpoint, {"reference": str(other.pk)})
        self.assertEqual(combined.context["selected_reference"], "")
        self.assertEqual(combined.context["analytics"]["totals"]["views"], 2)

    def test_analytics_fragment_requires_a_signed_in_owner(self):
        response = self.client.get(reverse("home:advertise_dashboard_analytics"))
        self.assertEqual(response.status_code, 401)

    def test_home_rail_uses_tracked_click_and_view_urls(self):
        from HOME.views import _teaser_items

        owner = Auth.objects.create_user(email="rail-owner@example.com")
        reference = self._reference(owner)

        item = _teaser_items()[0]

        self.assertEqual(
            item["url"],
            reverse("partner:advert_click", args=[reference.reference]),
        )
        self.assertEqual(
            item["view_url"],
            reverse("partner:advert_view", args=[reference.reference]),
        )

    def test_paused_reference_is_hidden_from_the_home_rail(self):
        from HOME.views import _teaser_items

        owner = Auth.objects.create_user(email="paused-rail@example.com")
        reference = self._reference(owner)
        reference.status = AdvertReference.STATUS_PAUSED
        reference.save(update_fields=["status"])

        self.assertFalse(
            any(
                reference.reference in item.get("view_url", "")
                for item in _teaser_items()
            )
        )


class AdvertiserDashboardPlanTests(TestCase):
    """Analytics belong to Pro and Advance. A Regular reference shows no numbers."""

    def setUp(self):
        self.owner = Auth.objects.create_user(email="dash-owner@example.com")
        self.client.force_login(self.owner)

    def _make(self, plan, business):
        reference = AdvertReference.objects.create(user=self.owner, plan=plan, business_name=business)
        AdvertEvent.objects.create(
            reference=reference, event_type=AdvertEvent.EVENT_VIEW, source=AdvertEvent.SOURCE_ABUREPORT, ip_hash="a" * 64
        )
        return reference

    def test_regular_reference_gets_an_upgrade_note_and_no_totals(self):
        self._make(AdvertLead.PLAN_REGULAR, "Regular Co")
        response = self.client.get(reverse("home:advertise_dashboard"))
        self.assertContains(response, "Analytics come with Pro")
        self.assertFalse(response.context["has_analytics"])
        self.assertEqual(response.context["view_total"], 0)
        self.assertEqual(list(response.context["recent_events"]), [])

    def test_pro_reference_counts_toward_the_totals(self):
        self._make(AdvertLead.PLAN_REGULAR, "Regular Co")
        self._make(AdvertLead.PLAN_PRO, "Pro Co")
        response = self.client.get(reverse("home:advertise_dashboard"))
        self.assertTrue(response.context["has_analytics"])
        self.assertEqual(response.context["view_total"], 1)


    def test_regular_references_never_render_chart_data_or_a_chart_fragment(self):
        self._make(AdvertLead.PLAN_REGULAR, "Regular Co")
        dashboard = self.client.get(reverse("home:advertise_dashboard"))
        self.assertNotContains(dashboard, "data-advert-chart")
        self.assertNotContains(dashboard, "data-advert-analytics")

        fragment = self.client.get(reverse("home:advertise_dashboard_analytics"))
        self.assertNotContains(fragment, "data-advert-chart")


class SearchPageAjaxTests(TestCase):
    """A search made on the search page is an ajax request, not a page reload."""

    def test_page_form_and_header_search_are_wired_for_ajax(self):
        page = self.client.get(reverse("home:search"), {"q": "jamb"})
        self.assertContains(page, 'class="search-page-form"')
        self.assertContains(page, 'hx-push-url="true"')
        self.assertContains(page, "home/js/search_page")
        self.assertContains(page, 'id="search-filter-slot"')

    def test_ajax_answer_carries_results_heading_filter_and_title_without_the_page_shell(self):
        response = self.client.get(reverse("home:search"), {"q": "jamb", "scope": "all"}, HTTP_HX_REQUEST="true")
        html = response.content.decode()
        self.assertNotIn("<!DOCTYPE", html)
        self.assertIn('hx-swap-oob="true"', html)
        self.assertIn("Search results for", html)
        self.assertIn("<title>Search: jamb", html)
        self.assertIn('id="search-scope"', html)


class SelfServiceDeactivationFlowTests(QuietTestCase):
    """The placard confirms three times, then sends a 5-digit code and only
    hibernates when the code, email and (when required) password all match."""

    def setUp(self):
        super().setUp()
        self.user = Auth.objects.create_user(
            email="deactivate-me@example.com", password="secret123"
        )
        self.client.force_login(self.user)

    def _set_progress(self, step=4):
        session = self.client.session
        session["acct_delete_progress"] = step
        session.save()

    def test_first_placard_step_renders_and_records_progress(self):
        response = self.client.get(reverse("home:profile_delete_placard"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Deactivate account")
        self.assertEqual(self.client.session["acct_delete_progress"], 1)

    def test_send_code_requires_the_confirmations(self):
        response = self.client.post(
            reverse("home:profile_delete_send_code"), {"email": self.user.email}
        )
        self.assertEqual(response.status_code, 400)

    def test_send_code_rejects_a_mismatched_email(self):
        self._set_progress()
        response = self.client.post(
            reverse("home:profile_delete_send_code"), {"email": "other@example.com"}
        )
        self.assertEqual(response.status_code, 400)

    @mock.patch("HOME.views._try_send_account_deactivation_code_email")
    def test_send_code_emails_a_five_digit_code(self, send_code):
        self._set_progress()
        response = self.client.post(
            reverse("home:profile_delete_send_code"), {"email": self.user.email}
        )
        self.assertEqual(response.status_code, 200)
        send_code.assert_called_once()
        self.assertRegex(send_code.call_args.args[1], r"^\d{5}$")

    def test_send_code_blocks_a_content_owner_without_usable_password(self):
        make_story(self.user, heading="Owned story")
        Auth.objects.filter(pk=self.user.pk).update(password="!")
        self.user.refresh_from_db()
        self.assertFalse(self.user.has_usable_password())
        self._set_progress()
        # Django's backend normally drops a session whose user has no usable
        # password. Keep the signed-in request user attached so the view's own
        # server-side guard (the required toast) is what answers the submit.
        with mock.patch(
            "django.contrib.auth.middleware.get_user", return_value=self.user
        ):
            response = self.client.post(
                reverse("home:profile_delete_send_code"), {"email": self.user.email}
            )
        self.assertEqual(response.status_code, 400)
        self.assertContains(
            response,
            "Reset password first before trying to delete account.",
            status_code=400,
        )

    @mock.patch("HOME.views._try_send_account_deactivation_code_email")
    def test_send_code_requires_the_right_password_for_a_content_owner(self, send_code):
        make_story(self.user, heading="Owned story")
        self._set_progress()
        wrong = self.client.post(
            reverse("home:profile_delete_send_code"),
            {"email": self.user.email, "password": "wrong-password"},
        )
        self.assertEqual(wrong.status_code, 400)
        send_code.assert_not_called()

        good = self.client.post(
            reverse("home:profile_delete_send_code"),
            {"email": self.user.email, "password": "secret123"},
        )
        self.assertEqual(good.status_code, 200)
        send_code.assert_called_once()

    def test_confirmation_requires_progress(self):
        response = self.client.post(
            reverse("home:profile_delete_account"),
            {"email": self.user.email, "code": "12345"},
        )
        self.assertEqual(response.status_code, 400)

    @mock.patch("HOME.views.clear_delete_code_state")
    @mock.patch("HOME.views.verify_delete_code", return_value=(True, ""))
    def test_confirming_the_code_hibernates_and_logs_out(self, verify, _clear):
        self._set_progress()
        with mock.patch("HOME.views.hibernate_account") as hibernate:
            response = self.client.post(
                reverse("home:profile_delete_account"),
                {"email": self.user.email, "code": "12345"},
            )
        self.assertEqual(response.status_code, 302)
        hibernate.assert_called_once()
        verify.assert_called_once()
        self.assertNotIn("_auth_user_id", self.client.session)


class DeleteCodeLifecycleTests(TestCase):
    """Server-side code rules: single-use, three sends in ten minutes, five
    wrong attempts then a ten-minute lockout."""

    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)

    def test_issued_code_is_five_digits_and_single_use(self):
        from SERVICE_INTERNAL.account_lifecycle import issue_delete_code, verify_delete_code

        code, reason = issue_delete_code(900001)
        self.assertEqual(reason, "")
        self.assertRegex(code, r"^\d{5}$")
        self.assertEqual(verify_delete_code(900001, code), (True, ""))
        self.assertEqual(verify_delete_code(900001, code), (False, "missing"))

    def test_five_wrong_attempts_lock_the_code(self):
        from SERVICE_INTERNAL.account_lifecycle import (
            delete_code_lock_remaining_seconds,
            issue_delete_code,
            verify_delete_code,
        )

        code, _ = issue_delete_code(900002)
        wrong = "00000" if code != "00000" else "11111"
        result = reason = None
        for _ in range(5):
            result, reason = verify_delete_code(900002, wrong)
        self.assertFalse(result)
        self.assertEqual(reason, "locked")
        self.assertGreater(delete_code_lock_remaining_seconds(900002), 0)

    def test_three_sends_allowed_then_the_fourth_is_refused(self):
        from SERVICE_INTERNAL.account_lifecycle import issue_delete_code

        for _ in range(3):
            code, reason = issue_delete_code(900003)
            self.assertIsNotNone(code, reason)
        code, reason = issue_delete_code(900003)
        self.assertIsNone(code)
        self.assertEqual(reason, "send_limit")


class HibernationSideEffectsTests(QuietTestCase):
    """Hibernation removes follows in both directions and keeps the account
    row (so an admin can restore it), with no hard delete or purge."""

    def test_hibernate_deletes_follows_in_both_directions(self):
        from SERVICE_INTERNAL.account_lifecycle import hibernate_account

        author = make_staff("hibernate-author@example.com")
        member = Auth.objects.create_user(email="hibernate-member@example.com")
        AuthorFollow.objects.create(follower=member, author=author)
        AuthorFollow.objects.create(follower=author, author=member)

        with mock.patch("SERVICE_INTERNAL.account_lifecycle.drop_sessions_for", return_value=0), mock.patch(
            "SERVICE_INTERNAL.account_lifecycle.invalidate_account_caches"
        ), mock.patch("SERVICE_INTERNAL.account_lifecycle.notify_admins_deactivation_started"):
            hibernate_account(author, actor=author)

        self.assertFalse(
            AuthorFollow.objects.filter(Q(author=author) | Q(follower=author)).exists()
        )
        stored = Auth.everyone.get(pk=author.pk)
        self.assertIsNotNone(stored.deleted_at)
        self.assertFalse(stored.is_active)
