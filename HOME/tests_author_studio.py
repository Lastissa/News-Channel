from unittest import mock

from django.test import TestCase, override_settings
from django.urls import reverse

from AUTHENTICATION.models import Auth
from BLOG.models import Blog
from STAFF.models import StaffProfile, StoryDraft


@override_settings(
    STORAGES={
        "staticfiles": {
            "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
        },
    }
)
class AuthorStudioTests(TestCase):
    def setUp(self):
        patcher = mock.patch("AUTHENTICATION.signals._try_send_login_email")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_staff_dashboard_shows_only_their_own_publishing_data(self):
        author = Auth.objects.create_staff(email="studio-author@example.com")
        other_author = Auth.objects.create_staff(email="studio-other@example.com")
        Blog.objects.create(
            author=author,
            category="GENERAL",
            heading="My newsroom story",
            content="Published story content.",
            views=17,
        )
        Blog.objects.create(
            author=other_author,
            category="GENERAL",
            heading="Another author's story",
            content="Private to the other author.",
            views=99,
        )
        StoryDraft.objects.create(
            author=author,
            slot=1,
            heading="My unfinished story",
            content="Private draft content.",
        )
        StoryDraft.objects.create(
            author=other_author,
            slot=1,
            heading="Another author's private draft",
            content="Do not show this draft.",
        )
        self.client.force_login(author)

        response = self.client.get(reverse("home:author_studio"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["published_count"], 1)
        self.assertEqual(response.context["total_views"], 17)
        self.assertEqual(response.context["draft_count"], 1)
        self.assertNotIn("recent_stories", response.context)
        self.assertContains(response, "Recent stories")
        self.assertContains(response, "Manage stories")
        self.assertNotContains(response, "My newsroom story")
        self.assertContains(response, "My unfinished story")
        self.assertNotContains(response, "Another author's story")
        self.assertNotContains(response, "Another author's private draft")
        self.assertContains(response, reverse("home:author_studio"))
        self.assertContains(
            response,
            f'href="{reverse("home:profile")}#publish-stories">Manage stories</a>',
        )

    def test_empty_dashboard_keeps_story_management_and_draft_guidance(self):
        author = Auth.objects.create_staff(email="studio-empty@example.com")
        self.client.force_login(author)

        response = self.client.get("/studio/")

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Recent stories")
        self.assertContains(response, "Manage stories")
        self.assertNotContains(response, "Your published stories will appear here.")
        self.assertContains(response, "No saved drafts yet.")

    def test_signed_out_visitors_return_to_studio_after_login(self):
        response = self.client.get("/studio/")

        self.assertEqual(response.status_code, 302)
        self.assertIn("to=%2Fstudio%2F", response.url)

    def test_regular_members_cannot_open_author_studio(self):
        member = Auth.objects.create_user(email="studio-member@example.com")
        self.client.force_login(member)

        response = self.client.get("/studio/")

        self.assertEqual(response.status_code, 403)

    def test_existing_author_analytics_has_a_named_direct_route(self):
        self.assertEqual(reverse("home:profile_analytics"), "/profile/analytics/")

    def test_legacy_analytics_route_redirects_to_the_studio_tab(self):
        author = Auth.objects.create_staff(email="studio-analytics@example.com")
        StaffProfile.objects.create(
            auth=author,
            gender="M",
            full_name="Studio Analytics Author",
        )
        self.client.force_login(author)

        response = self.client.get(
            reverse("home:profile_analytics"),
        )

        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            response.url,
            "/studio/?tab=analytics&range=30&bucket=daily#studio-analytics",
        )

    def test_analytics_tab_has_server_rendered_fallback_and_panel_target(self):
        author = Auth.objects.create_staff(email="studio-analytics@example.com")
        self.client.force_login(author)

        overview = self.client.get(reverse("home:author_studio"))
        analytics = self.client.get(
            reverse("home:author_studio"),
            {"tab": "analytics", "range": "7"},
        )

        self.assertContains(overview, 'hx-target="#studio-analytics-panel"')
        self.assertContains(overview, "studio-skeleton-kpis")
        self.assertContains(overview, "studio-skeleton-ranks")
        self.assertContains(overview, "studio-skeleton-chart")
        self.assertContains(overview, "studio-skeleton-category")
        self.assertNotContains(overview, 'id="profile-content"')
        self.assertEqual(analytics.status_code, 200)
        self.assertContains(analytics, "Author analytics")
        self.assertContains(analytics, 'class="is-active" aria-current="true">7 days')


class AjaxJsonResponseContractTests(TestCase):
    def test_edit_story_permission_errors_return_json_to_ajax_clients(self):
        url = reverse("home:edit_news", args=[1])

        anonymous = self.client.post(
            url,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(anonymous.status_code, 401)
        self.assertEqual(anonymous["Content-Type"], "application/json")
        self.assertEqual(anonymous.json()["detail"], "Sign in to edit a story.")

        member = Auth.objects.create_user(email="studio-edit-denied@example.com")
        self.client.force_login(member)
        forbidden = self.client.post(
            url,
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
            HTTP_ACCEPT="application/json",
        )
        self.assertEqual(forbidden.status_code, 403)
        self.assertEqual(forbidden["Content-Type"], "application/json")
        self.assertEqual(
            forbidden.json()["detail"],
            "Staff access is required to edit a story.",
        )
