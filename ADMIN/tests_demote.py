from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from AUTHENTICATION.models import Auth
from BLOG.models import Blog, Comment
from HOME.models import Bookmark
from STAFF.models import StaffProfile


class StaffDemoteTests(TestCase):
    def setUp(self):
        cache.clear()
        self.addCleanup(cache.clear)
        self.admin = Auth.objects.create_admin(email="boss@example.com")
        self.author = Auth.objects.create_staff(email="writer@example.com")
        StaffProfile.objects.create(auth=self.author, gender="F", full_name="Ada Writer")
        self.story = Blog.objects.create(
            author=self.author, heading="Hidden later", content="Body text", category="JAMB"
        )
        self.client.force_login(self.admin)

    def demote(self, account):
        return self.client.post(reverse("control:staff_demote"), {"email": account.email})

    def test_demote_hides_but_keeps_stories_and_convert_brings_them_back(self):
        url = reverse("blog:story_detail", args=[self.story.slug])
        self.assertEqual(self.client.get(url).status_code, 200)   #   now cached
        self.assertContains(self.client.get("/rss.xml"), "Hidden later")

        self.assertEqual(self.demote(self.author).status_code, 200)

        self.author.refresh_from_db()
        self.assertFalse(self.author.is_staff)
        self.assertFalse(StaffProfile.objects.filter(auth=self.author).exists())
        self.assertFalse(Blog.objects.filter(pk=self.story.pk).exists())
        self.assertTrue(Blog.all_objects.filter(pk=self.story.pk).exists())
        self.assertEqual(self.client.get(url).status_code, 404)
        self.assertNotContains(self.client.get("/rss.xml"), "Hidden later")

        response = self.client.post(
            reverse("control:staff_convert"),
            {"email": self.author.email, "full_name": "Ada Writer", "gender": "F", "role": "JOURNALIST"},
        )
        self.assertEqual(response.status_code, 201)
        self.assertEqual(self.client.get(url).status_code, 200)
        self.assertContains(self.client.get("/rss.xml"), "Hidden later")

    def test_bookmarks_and_comment_history_skip_hidden_stories(self):
        reader = Auth.objects.create_user(email="reader@example.com")
        Bookmark.objects.create(user=reader, blog=self.story)
        Comment.objects.create(author=reader, blog=self.story, content="Nice")
        self.demote(self.author)
        self.client.force_login(reader)
        for name in ("home:profile",):
            self.assertNotContains(self.client.get(reverse(name)), "Hidden later")

    def test_guards(self):
        member = Auth.objects.create_user(email="member@example.com")
        other_admin = Auth.objects.create_admin(email="other@example.com")
        self.assertEqual(self.demote(member).status_code, 409)
        self.assertEqual(self.demote(self.admin).status_code, 403)
        self.assertEqual(self.demote(other_admin).status_code, 403)
        self.client.force_login(self.author)
        self.assertEqual(self.demote(other_admin).status_code, 403)

    def test_add_staff_page_shows_the_section(self):
        self.assertContains(self.client.get(reverse("control:staff_create")), "data-staff-demote-card")
