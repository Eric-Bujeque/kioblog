import json
import re
import secrets

from django.contrib.auth.models import User
from django.http import Http404
from django.test import RequestFactory
from django.urls import reverse

from kioblog import models, views
from kioblog.tests import base


class KioblogViews(base.BaseTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.posts = [
            models.Post.objects.create(
                title=secrets.token_hex(nbytes=16),
                content=secrets.token_hex(nbytes=16),
                user=self.user,
                category=self.category2,
                slug=secrets.token_hex(nbytes=16),
            )
            for n in range(9)
        ]

    def test_home(self) -> None:
        response = self.client.get(reverse("kioblog-home"))
        must_keys = ["posts", "page_range", "recent_posts"]
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(key in response.context_data for key in must_keys))

    def test_categories(self) -> None:
        response = self.client.get(reverse("kioblog-category", kwargs={"category": self.category2.slug}))
        must_keys = ["posts", "page_range", "recent_posts"]
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(key in response.context_data for key in must_keys))
        self.assertEqual(response.context_data["posts"].paginator.count, 9)
        self.assertNotIn(self.post, response.context_data["posts"].paginator.object_list)

    def test_pages(self) -> None:
        response = self.client.get(reverse("kioblog-page", kwargs={"page": 1}))
        must_keys = ["posts", "page_range", "recent_posts"]
        self.assertEqual(response.status_code, 200)
        self.assertTrue(all(key in response.context_data for key in must_keys))
        self.assertEqual(len(response.context_data["posts"].object_list), 5)
        self.assertNotIn(self.post, response.context_data["posts"].object_list)
        self.assertIn(self.post, response.context_data["posts"].paginator.object_list)

    def test_post(self) -> None:
        response = self.client.get(reverse("kioblog-post", kwargs={"slug": self.post.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["post"], self.post)
        self.assertIn(self.post.content, response.content.decode())

    def test_post_page_embeds_valid_json_ld(self) -> None:
        response = self.client.get(reverse("kioblog-post", kwargs={"slug": self.post.slug}))
        html = response.content.decode()
        match = re.search(r'<script type="application/ld\+json">(.*?)</script>', html, re.DOTALL)
        self.assertIsNotNone(match, "post page has no application/ld+json script tag")
        data = json.loads(match.group(1))
        self.assertEqual(data["headline"], self.post.title)

    def test_post_context_has_neighbours_and_related(self) -> None:
        response = self.client.get(reverse("kioblog-post", kwargs={"slug": self.post.slug}))
        for key in ["prev_post", "next_post", "related_posts"]:
            self.assertIn(key, response.context_data)

    def test_tag(self) -> None:
        tag = models.Tag.objects.create(title="django", slug="django")
        self.post.tags.add(tag)
        response = self.client.get(reverse("kioblog-tag", kwargs={"tag": tag.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["tag"], tag)
        self.assertIn(self.post, response.context_data["posts"].paginator.object_list)
        self.assertNotIn(self.posts[0], response.context_data["posts"].paginator.object_list)

    def test_unknown_category_slug_is_a_404(self) -> None:
        # Before this, a mistyped or deleted category slug rendered an empty
        # archive page with status 200 instead of a real 404.
        response = self.client.get(reverse("kioblog-category", kwargs={"category": "does-not-exist"}))
        self.assertEqual(response.status_code, 404)

    def test_unknown_category_slug_is_a_404_when_paginated(self) -> None:
        response = self.client.get(reverse("kioblog-category-page", kwargs={"category": "does-not-exist", "page": 1}))
        self.assertEqual(response.status_code, 404)

    def test_unknown_tag_slug_is_a_404(self) -> None:
        response = self.client.get(reverse("kioblog-tag", kwargs={"tag": "does-not-exist"}))
        self.assertEqual(response.status_code, 404)

    def test_category_pagination_preserves_filter(self) -> None:
        response = self.client.get(
            reverse("kioblog-category-page", kwargs={"category": self.category2.slug, "page": 2})
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["category"], self.category2)
        self.assertEqual(response.context_data["posts"].paginator.count, 9)
        self.assertEqual(len(response.context_data["posts"].object_list), 4)

        page1 = self.client.get(reverse("kioblog-category", kwargs={"category": self.category2.slug}))
        html = page1.content.decode()
        self.assertIn(reverse("kioblog-category-page", kwargs={"category": self.category2.slug, "page": 2}), html)
        self.assertNotIn(reverse("kioblog-page", kwargs={"page": 2}), html)

    def test_tag_pagination_preserves_filter(self) -> None:
        tag = models.Tag.objects.create(title="django", slug="django")
        self.post.tags.add(tag)
        for post in self.posts:
            post.tags.add(tag)
        response = self.client.get(reverse("kioblog-tag-page", kwargs={"tag": tag.slug, "page": 2}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["tag"], tag)
        self.assertEqual(response.context_data["posts"].paginator.count, 10)
        self.assertEqual(len(response.context_data["posts"].object_list), 5)

        page1 = self.client.get(reverse("kioblog-tag", kwargs={"tag": tag.slug}))
        html = page1.content.decode()
        self.assertIn(reverse("kioblog-tag-page", kwargs={"tag": tag.slug, "page": 2}), html)
        self.assertNotIn(reverse("kioblog-page", kwargs={"page": 2}), html)

    def test_markdownx_endpoints_require_staff(self) -> None:
        for name in ["markdownx_upload", "markdownx_markdownify"]:
            response = self.client.post(reverse(name), {})
            self.assertEqual(response.status_code, 302)
            self.assertIn("/admin/login/", response.url)

    def test_markdownx_markdownify_accessible_to_staff(self) -> None:
        User.objects.create_user(username="staffuser", password="pass", is_staff=True)
        self.client.login(username="staffuser", password="pass")
        response = self.client.post(
            reverse("markdownx_markdownify"), {"content": "# hi"}, HTTP_X_REQUESTED_WITH="XMLHttpRequest"
        )
        self.assertEqual(response.status_code, 200)

    def test_search_matches_title(self) -> None:
        response = self.client.get(reverse("kioblog-search"), {"q": "test title"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["query"], "test title")
        self.assertIn(self.post, response.context_data["posts"])
        self.assertEqual(response.context_data["count"], 1)

    def test_search_empty_query_returns_nothing(self) -> None:
        response = self.client.get(reverse("kioblog-search"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["count"], 0)

    def test_draft_post_returns_404_for_anonymous_user(self) -> None:
        draft = models.Post.objects.create(
            title="Secret Draft",
            content="Unpublished body",
            user=self.user,
            category=self.category,
            slug="secret-draft",
            draft=True,
        )
        response = self.client.get(reverse("kioblog-post", kwargs={"slug": draft.slug}))
        self.assertEqual(response.status_code, 404)

    def test_draft_post_returns_404_for_non_staff_user(self) -> None:
        draft = models.Post.objects.create(
            title="Secret Draft",
            content="Unpublished body",
            user=self.user,
            category=self.category,
            slug="secret-draft-non-staff",
            draft=True,
        )
        User.objects.create_user(username="regularuser", password="pass", is_staff=False)
        self.client.login(username="regularuser", password="pass")
        response = self.client.get(reverse("kioblog-post", kwargs={"slug": draft.slug}))
        self.assertEqual(response.status_code, 404)

    def test_draft_post_returns_404_for_inactive_staff_user(self) -> None:
        draft = models.Post.objects.create(
            title="Secret Draft",
            content="Unpublished body",
            user=self.user,
            category=self.category,
            slug="secret-draft-inactive-staff",
            draft=True,
        )
        inactive_staff = User.objects.create_user(
            username="inactivestaff", password="pass", is_staff=True, is_active=False
        )
        request = RequestFactory().get(reverse("kioblog-post", kwargs={"slug": draft.slug}))
        request.user = inactive_staff
        with self.assertRaises(Http404):
            views.PostView.as_view()(request, slug=draft.slug)

    def test_draft_post_returns_200_for_staff_user(self) -> None:
        draft = models.Post.objects.create(
            title="Secret Draft",
            content="Unpublished body",
            user=self.user,
            category=self.category,
            slug="secret-draft-staff",
            draft=True,
        )
        User.objects.create_user(username="staffviewer", password="pass", is_staff=True)
        self.client.login(username="staffviewer", password="pass")
        response = self.client.get(reverse("kioblog-post", kwargs={"slug": draft.slug}))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context_data["post"], draft)
        self.assertIn(draft.content, response.content.decode())
