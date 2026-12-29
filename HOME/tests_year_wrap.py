from datetime import date, datetime, time
from unittest import mock

from django.core.cache import cache
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from ADMIN.models import SiteSettings
from AUTHENTICATION.models import Auth
from BLOG.models import Blog, StoryView
from HOME.year_wrap import _author_week_wins, build_reader_wrap
from STAFF.models import StaffProfile


@override_settings(
    STORAGES={
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
)
class YearWrapTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        patcher = mock.patch("AUTHENTICATION.signals._try_send_login_email")
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_story(self, author, heading, **extra):
        fields = {
            "category": "GENERAL",
            "content": "A story for the Wrap tests.",
        }
        fields.update(extra)
        return Blog.objects.create(
            author=author,
            heading=heading,
            **fields,
        )

    def test_reader_wrap_includes_persisted_and_pending_story_opens(self):
        reader = Auth.objects.create_user(email="wrap-reader@example.com")
        author = Auth.objects.create_user(
            email="wrap-author@example.com",
            is_staff=True,
            profile_img="https://example.com/wrap-author.jpg",
        )
        StaffProfile.objects.create(auth=author, gender="M", full_name="Wrap Author")
        story = self.make_story(author, "A story from this year")
        StoryView.objects.create(user=reader, blog=story)
        StoryView.objects.create(user=reader, blog=story)
        pending = {
            "user_id": reader.pk,
            "blog_id": story.pk,
            "occurred_at": timezone.now().timestamp(),
        }

        with mock.patch("HOME.year_wrap._pending_views", return_value=[pending]), mock.patch(
            "HOME.year_wrap.live_sessions_for", return_value=[]
        ):
            result = build_reader_wrap(reader)

        self.assertEqual(result["story_views"], 3)
        self.assertEqual(result["unique_stories"], 1)
        self.assertEqual(result["top_story"]["heading"], story.heading)
        self.assertEqual(result["top_story"]["url"], reverse("blog:story_detail", args=[story.slug]))
        self.assertEqual(result["top_author"]["image"], author.profile_img)
        self.assertEqual(result["first_story"]["heading"], story.heading)

    def test_meet_partner_matches_shared_interests_without_opt_in_and_hides_email(self):
        reader = Auth.objects.create_user(email="reader-private@example.com")
        partner = Auth.objects.create_user(
            email="partner-private@example.com",
            profile_img="https://example.com/partner.jpg",
            is_staff=True,   #   stories of accounts without a staff tag are hidden
        )
        author = Auth.objects.create_user(email="wrap-stories@example.com", is_staff=True)
        StaffProfile.objects.create(auth=author, gender="M", full_name="Story Author")
        shared_story = self.make_story(author, "A shared category story")
        StoryView.objects.create(user=reader, blog=shared_story)
        StoryView.objects.create(user=partner, blog=shared_story)
        partner_story = self.make_story(partner, "Partner's popular story", views=12)

        with mock.patch("HOME.year_wrap._pending_views", return_value=[]), mock.patch(
            "HOME.year_wrap.live_sessions_for", return_value=[]
        ):
            result = build_reader_wrap(reader)

        self.assertEqual(result["partner"]["image"], partner.profile_img)
        self.assertEqual(result["partner"]["stories"][0]["heading"], partner_story.heading)
        self.assertNotIn("email", result["partner"])
        self.assertNotIn("partner-private@example.com", str(result["partner"]))

    def test_reader_wrap_includes_second_category_author_and_first_story(self):
        reader = Auth.objects.create_user(email="wrap-details-reader@example.com")
        first_author = Auth.objects.create_user(
            email="wrap-first-author@example.com",
            is_staff=True,
        )
        StaffProfile.objects.create(
            auth=first_author,
            gender="M",
            full_name="First Author",
        )
        second_author = Auth.objects.create_user(
            email="wrap-second-author@example.com",
            is_staff=True,
        )
        StaffProfile.objects.create(
            auth=second_author,
            gender="F",
            full_name="Second Author",
        )
        first_story = self.make_story(
            first_author,
            "The first story they opened",
            category="GENERAL",
        )
        second_story = self.make_story(
            second_author,
            "Another story",
            category="POLITICS",
        )
        StoryView.objects.create(user=reader, blog=first_story)
        StoryView.objects.create(user=reader, blog=first_story)
        StoryView.objects.create(user=reader, blog=second_story)
        first_open = StoryView.objects.create(user=reader, blog=first_story)
        StoryView.objects.filter(pk=first_open.pk).update(
            created_at=timezone.make_aware(
                datetime.combine(date(timezone.localdate().year - 1, 1, 1), time(12))
            )
        )

        with mock.patch("HOME.year_wrap._pending_views", return_value=[]), mock.patch(
            "HOME.year_wrap.live_sessions_for", return_value=[]
        ):
            result = build_reader_wrap(reader)

        self.assertEqual(result["top_category"], "GENERAL")
        self.assertEqual(result["second_category"], "POLITICS")
        self.assertEqual(result["second_author"]["name"], "Second Author")
        self.assertEqual(result["first_story"]["heading"], first_story.heading)

    def test_author_week_counts_completed_sunday_to_saturday_weeks_only(self):
        author = Auth.objects.create_user(email="weekly-author@example.com", is_staff=True)
        StaffProfile.objects.create(auth=author, gender="M", full_name="Weekly Author")
        rival = Auth.objects.create_user(email="weekly-rival@example.com", is_staff=True)
        StaffProfile.objects.create(auth=rival, gender="F", full_name="Weekly Rival")
        joined = timezone.make_aware(datetime(2025, 12, 25, 12))
        Auth.objects.filter(pk=author.pk).update(date_joined=joined)
        Auth.objects.filter(pk=rival.pk).update(date_joined=joined)
        author.refresh_from_db()

        for owner, heading, day in (
            (author, "Sunday week story", date(2025, 12, 28)),
            (author, "Year boundary story", date(2026, 1, 1)),
            (rival, "Completed week rival story", date(2026, 1, 3)),
            (rival, "Incomplete current week story", date(2026, 1, 4)),
            (rival, "Another incomplete story", date(2026, 1, 5)),
        ):
            story = self.make_story(owner, heading)
            Blog.objects.filter(pk=story.pk).update(
                date_created=timezone.make_aware(datetime.combine(day, time(12)))
            )

        self.assertEqual(_author_week_wins(author, date(2026, 1, 7)), 1)
        Auth.objects.filter(pk=author.pk).update(
            date_joined=timezone.make_aware(datetime(2026, 1, 5, 12))
        )
        author.refresh_from_db()
        self.assertEqual(_author_week_wins(author, date(2026, 1, 5)), 0)

    def test_wrap_route_is_admin_gated_and_profile_preferences_persist(self):
        settings_row = SiteSettings.get_solo()
        self.assertEqual(
            self.client.get(reverse("home:year_wrap")).status_code,
            404,
        )

        admin = Auth.objects.create_user(email="wrap-admin@example.com", is_admin=True)
        self.client.force_login(admin)
        response = self.client.post(
            reverse("control:panel_year_wrap_toggle"),
            {"enabled": "true"},
        )
        self.assertEqual(response.status_code, 200)
        settings_row.refresh_from_db()
        self.assertTrue(settings_row.wrap_enabled)

        reader = Auth.objects.create_user(email="wrap-settings@example.com")
        most_read_author = Auth.objects.create_user(
            email="wrap-most-read-author@example.com",
            is_staff=True,
            profile_img="https://example.com/most-read-author.jpg",
        )
        StaffProfile.objects.create(
            auth=most_read_author,
            gender="M",
            full_name="Most Read Author",
        )
        most_read_story = self.make_story(most_read_author, "A story from the author")
        StoryView.objects.create(user=reader, blog=most_read_story)
        StoryView.objects.create(user=reader, blog=most_read_story)
        second_author = Auth.objects.create_user(
            email="wrap-second-quiz-author@example.com",
            is_staff=True,
        )
        StaffProfile.objects.create(
            auth=second_author,
            gender="F",
            full_name="Second Quiz Author",
        )
        second_story = self.make_story(
            second_author,
            "A different story to guess",
            category="POLITICS",
        )
        StoryView.objects.create(user=reader, blog=second_story)
        partner = Auth.objects.create_user(email="wrap-reader-partner@example.com")
        StoryView.objects.create(user=partner, blog=most_read_story)
        self.client.force_login(reader)
        response = self.client.post(
            reverse("home:profile_wrap_notification_toggle"),
            data='{"enabled": false}',
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 200)
        reader.refresh_from_db()
        self.assertFalse(reader.wrap_notifications_enabled)

        self.client.logout()
        guest_page = self.client.get(reverse("home:year_wrap"))
        self.assertEqual(guest_page.status_code, 200)
        self.assertContains(guest_page, "Sign in to enter")
        self.assertNotContains(guest_page, "data-year-wrap-widget")
        auth_page = self.client.get(reverse("auth:login"))
        self.assertNotContains(auth_page, "data-year-wrap-widget")
        guest_home = self.client.get(reverse("home:home"))
        self.assertContains(guest_home, "data-year-wrap-widget")
        self.assertContains(guest_home, "data-year-wrap-invite")

        self.client.force_login(reader)
        with mock.patch("HOME.year_wrap.live_sessions_for", return_value=[]), mock.patch(
            "HOME.year_wrap._pending_views", return_value=[]
        ):
            reader_page = self.client.get(reverse("home:year_wrap"))
        self.assertEqual(reader_page.status_code, 200)
        self.assertContains(reader_page, "A world of stories")
        self.assertContains(reader_page, "Ready to view")
        self.assertContains(reader_page, "data-wrap-preloader")
        self.assertContains(reader_page, "class=\"brand-word mh\"")
        self.assertContains(reader_page, "data-wrap-deck")
        self.assertContains(reader_page, "wrap-room")
        self.assertContains(reader_page, "wrap-hud")
        self.assertContains(reader_page, "data-wrap-timer")
        self.assertContains(reader_page, "10.2 sec")
        self.assertContains(reader_page, "data-wrap-audio")
        self.assertContains(reader_page, "wrap-theme.mp3")
        self.assertContains(reader_page, "data-wrap-audio-toggle")
        self.assertContains(reader_page, "wrap-audio-slash")
        self.assertContains(reader_page, "<svg")
        self.assertNotContains(reader_page, "♪")
        self.assertContains(reader_page, 'data-wrap-quiz="author"')
        self.assertContains(reader_page, 'data-wrap-quiz="story"')
        self.assertContains(reader_page, 'data-wrap-quiz="category"')
        self.assertContains(reader_page, "data-wrap-ending")
        self.assertContains(reader_page, "data-wrap-hold")
        self.assertNotContains(reader_page, "wrap-reader-partner@example.com")
        self.assertContains(reader_page, "Swipe to explore")
        self.assertContains(reader_page, "wrap-image-window--portrait")
        self.assertContains(reader_page, "https://example.com/most-read-author.jpg")
        self.assertContains(reader_page, "FIRST STORY YOU OPENED")
        self.assertContains(reader_page, "A story from the author")
        self.assertContains(reader_page, "data-wrap-close")
        self.assertNotContains(reader_page, "Your account join date.")
        self.assertNotContains(reader_page, 'class="site-footer"')
        self.assertNotContains(reader_page, 'id="theme-toggle"')
        reader_home = self.client.get(reverse("home:home"))
        self.assertContains(reader_home, "data-year-wrap-widget")
        self.assertNotContains(reader_home, "data-year-wrap-invite")

    def test_reader_wrap_quizzes_reveal_after_selection_without_count_stage(self):
        SiteSettings.objects.update_or_create(
            pk=1,
            defaults={"wrap_enabled": True},
        )
        reader = Auth.objects.create_user(email="wrap-staged-quiz-reader@example.com")

        for email, name, category, heading in (
            (
                "wrap-staged-quiz-author-one@example.com",
                "First Quiz Author",
                "GENERAL",
                "First quiz story",
            ),
            (
                "wrap-staged-quiz-author-two@example.com",
                "Second Quiz Author",
                "POLITICS",
                "Second quiz story",
            ),
        ):
            author = Auth.objects.create_user(email=email, is_staff=True)
            StaffProfile.objects.create(auth=author, gender="M", full_name=name)
            story = self.make_story(author, heading, category=category)
            StoryView.objects.create(user=reader, blog=story)

        self.client.force_login(reader)
        with mock.patch("HOME.year_wrap.live_sessions_for", return_value=[]), mock.patch(
            "HOME.year_wrap._pending_views", return_value=[]
        ):
            response = self.client.get(reverse("home:year_wrap"))

        self.assertEqual(response.status_code, 200)
        for quiz in ("author", "story", "category"):
            for stage in ("select", "reveal"):
                self.assertContains(
                    response,
                    f'data-wrap-quiz="{quiz}" data-wrap-quiz-stage="{stage}"',
                )
            self.assertNotContains(
                response,
                f'data-wrap-quiz="{quiz}" data-wrap-quiz-stage="count"',
            )
        self.assertNotContains(response, "data-wrap-quiz-count-options")
        self.assertNotContains(response, "How many")
        self.assertNotContains(response, "type=\"number\"")
        self.assertNotContains(response, "data-wrap-quiz-reveal disabled")

    def test_staff_wrap_defaults_to_combined_edition_without_mode_picker(self):
        staff = Auth.objects.create_user(email="wrap-staff@example.com", is_staff=True)
        StaffProfile.objects.create(auth=staff, gender="M", full_name="Wrap Staff")
        reader = Auth.objects.create_user(email="wrap-chart-reader@example.com")
        story = self.make_story(
            staff,
            "A story with a ranking chart",
            image_1="https://example.com/ranked-story.jpg",
        )
        StoryView.objects.create(user=reader, blog=story)
        StoryView.objects.create(user=reader, blog=story)
        rival = Auth.objects.create_user(email="wrap-chart-rival@example.com", is_staff=True)
        StaffProfile.objects.create(auth=rival, gender="F", full_name="Wrap Rival")
        rival_story = self.make_story(rival, "A story from a rival author")
        StoryView.objects.create(user=reader, blog=rival_story)
        SiteSettings.objects.update_or_create(
            pk=1,
            defaults={"wrap_enabled": True},
        )
        self.client.force_login(staff)

        with mock.patch("HOME.year_wrap.live_sessions_for", return_value=[]), mock.patch(
            "HOME.year_wrap._pending_views", return_value=[]
        ):
            author_page = self.client.get(reverse("home:year_wrap"))
        self.assertEqual(author_page.status_code, 200)
        self.assertContains(author_page, "data-wrap-deck")
        self.assertContains(author_page, "Ready to view")
        self.assertContains(author_page, "READER & AUTHOR EDITION")
        self.assertContains(author_page, "BEHIND THE BYLINE")
        self.assertContains(author_page, "wrap-rank-chart")
        self.assertContains(author_page, "Your rankings among 2 authors")
        self.assertContains(author_page, "https://example.com/ranked-story.jpg")
        self.assertNotContains(author_page, "TWO SIDES OF YOUR YEAR")
        self.assertNotContains(author_page, "wrap-mode-picker")
