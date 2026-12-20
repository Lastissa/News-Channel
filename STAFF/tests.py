from unittest import mock

from datetime import timedelta

from django.templatetags.static import static
from django.test import TestCase, override_settings
from django.urls import reverse
from django.utils import timezone

from AUTHENTICATION.models import Auth
from BLOG.models import Blog
from SERVICE_INTERNAL.config import About
from STAFF.models import StaffProfile


class PortfolioFeedTests(TestCase):
    def setUp(self):
        self.author = Auth.objects.create_user(
            email="portfolio-feed@example.com",
            is_staff=True,
        )
        with mock.patch("AUTHENTICATION.signals._try_send_login_email"):
            self.profile = StaffProfile.objects.create(
                auth=self.author,
                full_name="Portfolio Author",
                gender="O",
            )

        self.stories = [
            Blog.objects.create(
                author=self.author,
                heading=f"Portfolio story {index}",
                category="NEWS",
                content=f"Story content {index}",
                views=index * 10,
            )
            for index in range(7)
        ]

    def test_portfolio_starts_with_feed_and_no_dashboard_sections(self):
        response = self.client.get(reverse("staff:portfolio", args=[self.profile.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="splash"')
        self.assertNotContains(response, 'id="splash-critical"')
        self.assertContains(response, "Posts by Portfolio Author")
        # The feed keeps the skeleton loader and sentinel; numbered paging was
        # dropped (see the portfolio_feed endpoint tests below).
        self.assertContains(response, "portfolio-feed-skeleton")
        self.assertContains(response, "data-feed-sentinel")
        self.assertNotContains(response, "portfolio-pager")
        self.assertNotContains(response, "Recent story reach")
        self.assertEqual(len(response.context["stories"]), 6)
        self.assertEqual(
            [story.heading for story in response.context["top_viewed_stories"]],
            ["Portfolio story 6", "Portfolio story 5", "Portfolio story 4"],
        )
        content = response.content.decode()
        rail_start = content.index('class="portfolio-popular-rail"')
        feed_start = content.index('id="portfolio-feed"')
        self.assertGreater(rail_start, feed_start)
        self.assertLess(
            content.index("Portfolio story 6", rail_start),
            content.index("Portfolio story 5", rail_start),
        )
        self.assertLess(
            content.index("Portfolio story 5", rail_start),
            content.index("Portfolio story 4", rail_start),
        )

    def test_portfolio_shows_the_author_bio_when_it_is_set(self):
        self.profile.bio = "Reports on the stories that matter to our readers."
        self.profile.save(update_fields=["bio"])

        response = self.client.get(reverse("staff:portfolio", args=[self.profile.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="portfolio-bio"')
        self.assertContains(response, "Profile")
        self.assertContains(response, "Reports on the stories that matter to our readers.")

    def test_portfolio_omits_the_bio_card_when_there_is_no_bio(self):
        response = self.client.get(reverse("staff:portfolio", args=[self.profile.slug]))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="portfolio-bio"')

    def test_portfolio_schema_is_a_profile_page_for_the_author(self):
        response = self.client.get(reverse("staff:portfolio", args=[self.profile.slug]))

        self.assertContains(response, '"@type": "ProfilePage"')
        self.assertContains(response, f"/portfolio/{self.profile.slug}/#person")
        self.assertContains(response, '"@type": "Person"')
        self.assertContains(response, '"worksFor": {"@id"')

    def test_feed_endpoint_returns_next_slice_and_pagination_headers(self):
        final_story = self.stories[0]
        final_story.content = "imgc https://example.com/photo.jpg A scenic view\n\nMore story text."
        final_story.save(update_fields=["content"])
        response = self.client.get(
            reverse("staff:portfolio_stories", args=[self.profile.slug]),
            {"page": 2},
        )

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Portfolio story 0")
        self.assertContains(response, "A scenic view")
        self.assertNotContains(response, "imgc https://example.com/photo.jpg")
        self.assertEqual(response.headers["X-Portfolio-Has-Next"], "false")
        self.assertNotIn("X-Portfolio-Next-Page", response.headers)

    def test_feed_endpoint_rejects_invalid_page(self):
        response = self.client.get(
            reverse("staff:portfolio_stories", args=[self.profile.slug]),
            {"page": "invalid"},
        )

        self.assertEqual(response.status_code, 400)
        self.assertJSONEqual(response.content, {"detail": "Invalid story page."})


class EditorialTeamPageTests(TestCase):
    def setUp(self):
        self.author = Auth.objects.create_user(
            email="editorial-author@example.com",
            is_staff=True,
            profile_img="https://example.com/editor.jpg",
        )
        self.profile = StaffProfile.objects.create(
            auth=self.author,
            full_name="Editorial Author",
            gender="O",
            role="JOURNALIST",
            bio="Reports on the stories that matter.",
            speciality=["Education"],
        )
        self.author_stories = [
            Blog.objects.create(
                author=self.author,
                heading=f"Editorial story {index}",
                category="NEWS",
                content=f"Story content {index}",
                views=index * 10,
            )
            for index in range(2)
        ]
        self.author_stories[-1].image_1 = "https://example.com/story-preview.jpg"
        self.author_stories[-1].save(update_fields=["image_1"])
        self.staff_without_profile = Auth.objects.create_user(
            email="new-editor@example.com",
            is_staff=True,
        )
        self.inactive_author = Auth.objects.create_user(
            email="inactive-editor@example.com",
            is_staff=True,
            is_active=False,
        )
        self.reader = Auth.objects.create_user(email="reader@example.com")

    def test_editorial_page_shows_all_active_staff_and_real_story_data(self):
        Blog.objects.create(
            author=self.reader,
            heading="Community report",
            category="NEWS",
            content="A report published by a non-staff author.",
        )
        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, 'id="splash"')
        self.assertNotContains(response, 'id="splash-critical"')
        self.assertContains(response, "Meet Our Editorial Team")
        self.assertContains(response, "Editorial Author")
        self.assertContains(response, "New-Editor")
        self.assertContains(response, "Editorial story 1")
        self.assertContains(response, 'class="ef-hero"')
        self.assertContains(response, 'class="ef-tag"')
        self.assertContains(response, 'class="ef-grid"')
        self.assertContains(response, 'class="ef-card"')
        self.assertContains(response, 'class="ef-latest"')
        self.assertContains(response, 'class="ef-fig"')
        self.assertContains(response, "editor.jpg")
        self.assertContains(response, 'alt="Editorial Author"')
        self.assertContains(response, 'class="editorial-standards"')
        self.assertContains(response, "How we report")
        self.assertContains(response, static("staff/css/editorial_team.css"))
        self.assertContains(response, '"@type": "Organization"')
        self.assertContains(response, "application/ld+json")
        self.assertContains(response, 'name="description"')
        # The old search / pagination / count-up controls are gone.
        self.assertNotContains(response, "data-journalist-search")
        self.assertNotContains(response, "data-search-clear")
        self.assertNotContains(response, "data-count-up")
        self.assertNotContains(response, "editorial-pagination")
        self.assertNotContains(response, "editorial-motion.js")
        self.assertNotContains(response, "inactive-editor")
        self.assertNotContains(response, "reader@example")

        self.assertEqual(response.context["team_size"], 2)
        self.assertEqual(response.context["team_story_total"], 2)
        self.assertEqual(response.context["highlight"]["display_name"], "Editorial Author")
        self.assertEqual(
            response.context["highlight"]["latest_story"].heading,
            "Editorial story 1",
        )

        members = response.context["members"]
        self.assertEqual(len(members), 2)
        self.assertEqual(
            [member["display_name"] for member in members],
            ["Editorial Author", "New-Editor"],
        )
        member_by_name = {member["display_name"]: member for member in members}
        self.assertEqual(member_by_name["Editorial Author"]["story_count"], 2)
        self.assertEqual(member_by_name["Editorial Author"]["week_story_count"], 2)
        self.assertEqual(member_by_name["Editorial Author"]["total_views"], 10)
        self.assertEqual(member_by_name["Editorial Author"]["total_views_display"], "10")
        self.assertEqual(member_by_name["New-Editor"]["story_count"], 0)
        self.assertEqual(member_by_name["New-Editor"]["week_story_count"], 0)
        self.assertIsNone(member_by_name["New-Editor"]["latest_story"])

        # Each portrait carries a distinct gradient id. The grid shows every
        # active author, ordered by published story count.
        gradient_ids = [member["grad_id"] for member in members]
        self.assertEqual(len(set(gradient_ids)), len(members))
        self.assertEqual(len(response.context["grid_members"]), 2)
        self.assertEqual(
            [member["display_name"] for member in response.context["grid_members"]],
            ["Editorial Author", "New-Editor"],
        )

    def test_editorial_page_lists_every_active_member_without_paging(self):
        for index in range(5):
            Auth.objects.create_user(email=f"page-editor-{index}@example.com", is_staff=True)

        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(response.context["members"]), 7)
        self.assertEqual(len(response.context["grid_members"]), 7)
        self.assertEqual(response.content.decode().count('class="ef-card"'), 7)

    def test_editorial_grid_orders_authors_by_published_story_count(self):
        second = Auth.objects.create_user(email="ranking-second@example.com", is_staff=True)
        third = Auth.objects.create_user(email="ranking-third@example.com", is_staff=True)
        StaffProfile.objects.create(
            auth=second,
            full_name="Second Author",
            gender="O",
            bio="Second author bio.",
        )
        StaffProfile.objects.create(
            auth=third,
            full_name="Third Author",
            gender="O",
            bio="Third author bio.",
        )
        for index in range(3):
            Blog.objects.create(
                author=second,
                heading=f"Second story {index}",
                category="NEWS",
                content=f"Second story content {index}",
            )
        for index in range(1):
            Blog.objects.create(
                author=third,
                heading=f"Third story {index}",
                category="NEWS",
                content=f"Third story content {index}",
            )

        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            [member["display_name"] for member in response.context["grid_members"]],
            ["Second Author", "Editorial Author", "Third Author", "New-Editor"],
        )
        self.assertEqual(
            [member["story_count"] for member in response.context["grid_members"]],
            [3, 2, 1, 0],
        )

    def test_editorial_grid_bio_is_clipped_to_twice_the_old_length(self):
        self.profile.bio = "A" * 400
        self.profile.save(update_fields=["bio"])

        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "A" * 339 + "…")

    def test_editorial_page_formats_large_view_counts(self):
        self.author_stories[0].views = 1234567
        self.author_stories[0].save(update_fields=["views"])
        self.author_stories[1].views = 0
        self.author_stories[1].save(update_fields=["views"])

        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "1,234,567")

    @override_settings(
        STORAGES={
            "staticfiles": {
                "BACKEND": "django.contrib.staticfiles.storage.StaticFilesStorage",
            },
        }
    )
    def test_editorial_author_contacts_are_clickable_before_story_metrics(self):
        self.profile.whatsapp_handle = "https://wa.me/2348000000000"
        self.profile.twitter_handle = "https://x.com/editorial-author"
        self.profile.facebook_handle = "https://facebook.com/editorial-author"
        self.profile.save(
            update_fields=["whatsapp_handle", "twitter_handle", "facebook_handle"]
        )

        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertContains(response, f'href="mailto:{self.author.email}"')
        self.assertContains(response, 'href="https://wa.me/2348000000000"')
        self.assertContains(response, "https://wa.me/2348000000000")
        self.assertContains(response, 'href="https://x.com/editorial-author"')
        self.assertContains(response, 'href="https://facebook.com/editorial-author"')
        self.assertContains(response, static("staff/icons/email.svg"))
        self.assertContains(response, static("staff/icons/whatsapp.svg"))
        self.assertContains(response, static("staff/icons/twitter.svg"))
        self.assertContains(response, static("staff/icons/facebook.svg"))
        self.assertContains(response, 'rel="noopener noreferrer"')
        contact_position = body.index(f'href="mailto:{self.author.email}"')
        self.assertLess(
            contact_position,
            body.index('class="ef-m"', contact_position),
        )

    def test_editorial_portraits_link_to_the_author_portfolio(self):
        response = self.client.get(reverse("editorial_team"))

        portfolio_url = reverse("staff:portfolio", args=[self.profile.slug])
        self.assertContains(response, f'<a class="ef-ph" href="{portfolio_url}"')

    def test_editorial_members_carry_the_same_person_id_as_the_portfolio(self):
        response = self.client.get(reverse("editorial_team"))

        self.assertContains(
            response,
            f'"@id": "{About.domain}/portfolio/{self.profile.slug}/#person"',
        )
        self.assertContains(response, '"@type": "Person"')
        self.assertContains(response, '"knowsAbout": ["Education"]')

    def test_editorial_page_shows_yet_to_decide_when_nobody_published_this_week(self):
        Blog.objects.filter(author=self.author).update(
            date_created=timezone.now() - timedelta(days=10)
        )

        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertIsNone(response.context["highlight"])
        self.assertContains(response, "ef-hero-empty")
        self.assertContains(response, "Yet to decide")
        # The unknown-author placeholder image still fills the portrait slot.
        self.assertContains(response, "gravatar.com/avatar/")
        self.assertEqual(len(response.context["grid_members"]), 2)

    def test_editorial_links_are_available_in_navigation_and_footer(self):
        response = self.client.get(reverse("editorial_team"))

        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'aria-current="page"')
        self.assertContains(response, 'href="/editorial/"')


class StaffSlugFollowsNameTests(TestCase):
    """The portfolio slug is built from full_name and has to move with it."""

    def make_profile(self, email, name):
        auth = Auth.objects.create_user(email=email, is_staff=True)
        return StaffProfile.objects.create(auth=auth, gender="O", full_name=name)

    def test_slug_is_built_from_the_name_on_first_save(self):
        profile = self.make_profile("slug-new@example.com", "Jane Doe")
        self.assertEqual(profile.slug, "jane-doe")

    def test_renaming_rebuilds_the_slug(self):
        profile = self.make_profile("slug-rename@example.com", "Jane Doe")
        profile.full_name = "Jane Smith"
        profile.save()
        self.assertEqual(profile.slug, "jane-smith")
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-smith")

    def test_renaming_with_update_fields_still_rebuilds_the_slug(self):
        profile = self.make_profile("slug-fields@example.com", "Jane Doe")
        profile.full_name = "Jane Smith"
        profile.save(update_fields=["full_name"])
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-smith")

    def test_saving_without_a_name_change_keeps_the_slug(self):
        profile = self.make_profile("slug-same@example.com", "Jane Doe")
        profile.bio = "New bio"
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-doe")

    def test_a_name_that_slugifies_the_same_keeps_the_slug(self):
        profile = self.make_profile("slug-case@example.com", "Jane Doe")
        profile.full_name = "JANE  doe!"
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-doe")

    def test_a_taken_slug_gets_a_numeric_suffix(self):
        self.make_profile("slug-first@example.com", "Jane Smith")
        profile = self.make_profile("slug-second@example.com", "Jane Doe")
        profile.full_name = "Jane Smith"
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-smith-2")

    def test_update_fields_that_leave_the_name_out_do_not_touch_the_slug(self):
        profile = self.make_profile("slug-skip@example.com", "Jane Doe")
        profile.full_name = "Jane Smith"
        profile.bio = "New bio"
        profile.save(update_fields=["bio"])
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-doe")
        self.assertEqual(profile.full_name, "Jane Doe")

    def test_profile_update_endpoint_moves_the_portfolio_address(self):
        profile = self.make_profile("slug-view@example.com", "Jane Doe")
        with mock.patch("AUTHENTICATION.signals._try_send_login_email"):
            self.client.force_login(profile.auth)
        response = self.client.post(reverse("home:profile_staff_update"), {"full_name": "Jane Smith"})
        self.assertEqual(response.status_code, 200)

        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-smith")
        self.assertEqual(self.client.get(reverse("staff:portfolio", args=["jane-smith"])).status_code, 200)
        self.assertEqual(self.client.get("/portfolio/jane-doe/").status_code, 404)

    def test_slug_comes_from_djangos_slugify_and_is_always_lowercase(self):
        from django.utils.text import slugify

        profile = self.make_profile("slug-django@example.com", "Ol\u00fawa\u1e63eun  O'Brien-Smith")
        self.assertEqual(profile.slug, slugify("Ol\u00fawa\u1e63eun  O'Brien-Smith"))
        self.assertEqual(profile.slug, profile.slug.lower())

        profile.full_name = "JANE McDONALD"
        profile.save()
        profile.refresh_from_db()
        self.assertEqual(profile.slug, "jane-mcdonald")

    def test_the_lowercase_address_returns_the_new_name_after_a_rename(self):
        profile = self.make_profile("slug-name@example.com", "Jane Doe")
        profile.full_name = "Jane Smith"
        profile.save()

        response = self.client.get(reverse("staff:portfolio", args=[profile.slug]))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Jane Smith")
        self.assertNotContains(response, "Jane Doe")


class PortfolioHasNoDashboardChartsTests(TestCase):
    """Rank, rhythm, readership and reader response belong to Author lytics now."""

    def test_portfolio_no_longer_renders_the_old_dashboard_blocks(self):
        author = Auth.objects.create_user(email="no-charts@example.com", is_staff=True)
        profile = StaffProfile.objects.create(auth=author, gender="M", full_name="No Charts")
        Blog.objects.create(
            author=author, heading="Chartless story", category="GENERAL",
            content="Body.", image_1="https://example.com/a.jpg", views=5,
        )

        body = self.client.get(reverse("staff:portfolio", args=[profile.slug])).content.decode()

        for marker in ("Author rank", "Publishing rhythm", "portfolio-readership", "portfolio-response", "rank-bars"):
            with self.subTest(marker=marker):
                self.assertNotIn(marker, body)
