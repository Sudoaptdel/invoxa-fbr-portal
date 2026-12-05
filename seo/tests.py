import json
import re
from datetime import timedelta

from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from guides.models import Post

JSONLD_RE = re.compile(
    r'<script type="application/ld\+json">(.*?)</script>', re.DOTALL
)


def jsonld_blocks(html):
    return [json.loads(block) for block in JSONLD_RE.findall(html)]


class RobotsTxtTests(TestCase):
    def test_robots_txt_allows_public_and_disallows_private(self):
        response = self.client.get("/robots.txt")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/plain", response["Content-Type"])
        body = response.content.decode()
        self.assertIn("User-agent: *", body)
        self.assertIn("Allow: /", body)
        for private in ("/dashboard/", "/invoices/", "/api/", "/login/"):
            self.assertIn(f"Disallow: {private}", body)
        # The obfuscated admin slug must never be advertised in robots.txt.
        self.assertNotIn("Sample64bitx780", body)

    def test_robots_txt_references_absolute_sitemap_url(self):
        body = self.client.get("/robots.txt").content.decode()
        self.assertIn("Sitemap: https://invoxa.codinglayers.tech/sitemap.xml", body)


class SitemapTests(TestCase):
    def setUp(self):
        self.published = Post.objects.create(
            title="Published Guide",
            slug="published-guide",
            meta_description="A published guide.",
            content="Body.",
            is_published=True,
        )
        self.draft = Post.objects.create(
            title="Draft Guide",
            slug="draft-guide",
            content="Body.",
            is_published=False,
        )

    def test_sitemap_lists_public_pages(self):
        response = self.client.get("/sitemap.xml")
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        for path in ("/", "/get-started/", "/guides/", "/compliance/"):
            self.assertIn(f"<loc>http://testserver{path}</loc>", body)

    def test_sitemap_includes_published_guides_only(self):
        body = self.client.get("/sitemap.xml").content.decode()
        self.assertIn("/guides/published-guide/", body)
        self.assertNotIn("/guides/draft-guide/", body)

    def test_sitemap_uses_https_when_request_is_secure(self):
        body = self.client.get("/sitemap.xml", secure=True).content.decode()
        self.assertIn("<loc>https://testserver/</loc>", body)


class NoindexTests(TestCase):
    def test_private_paths_get_x_robots_tag_header(self):
        for path in ("/login/", "/register/", "/dashboard/", "/invoices/list/"):
            response = self.client.get(path)
            self.assertEqual(
                response.headers.get("X-Robots-Tag"),
                "noindex, nofollow",
                msg=f"{path} missing X-Robots-Tag",
            )

    def test_private_page_renders_noindex_meta_tag(self):
        body = self.client.get("/login/").content.decode()
        self.assertIn('<meta name="robots" content="noindex, nofollow" />', body)

    def test_public_pages_have_no_robots_header_or_meta(self):
        response = self.client.get("/")
        self.assertIsNone(response.headers.get("X-Robots-Tag"))
        self.assertNotIn('name="robots"', response.content.decode())


class PublicPageMetaTests(TestCase):
    def test_landing_has_canonical_title_and_description(self):
        body = self.client.get("/").content.decode()
        self.assertIn(
            '<link rel="canonical" href="https://invoxa.codinglayers.tech/" />',
            body,
        )
        title = re.search(r"<title>(.*?)</title>", body, re.DOTALL).group(1).strip()
        self.assertLess(len(title), 60)
        description = re.search(
            r'<meta name="description" content="(.*?)"', body
        ).group(1)
        self.assertLess(len(description), 160)
        # Target keywords appear naturally in the landing metadata.
        self.assertIn("FBR", title)
        self.assertIn("PRAL/FBR", description)

    def test_landing_has_og_and_twitter_tags(self):
        body = self.client.get("/").content.decode()
        for tag in (
            'property="og:title"',
            'property="og:description"',
            'property="og:type"',
            'property="og:url"',
            'property="og:image"',
            'property="og:site_name"',
            'name="twitter:card"',
        ):
            self.assertIn(tag, body)

    def test_guide_detail_canonical_and_article_type(self):
        Post.objects.create(
            title="GST Basics",
            slug="gst-basics",
            meta_description="GST basics for Pakistani businesses.",
            content="Body.",
            is_published=True,
        )
        body = self.client.get("/guides/gst-basics/").content.decode()
        self.assertIn(
            '<link rel="canonical" href="https://invoxa.codinglayers.tech'
            '/guides/gst-basics/" />',
            body,
        )
        self.assertIn('<meta property="og:type" content="article" />', body)


class JsonLdTests(TestCase):
    def test_site_jsonld_has_organization_and_software_application(self):
        blocks = jsonld_blocks(self.client.get("/").content.decode())
        graph = blocks[0]["@graph"]
        types = {node["@type"] for node in graph}
        self.assertIn("Organization", types)
        self.assertIn("SoftwareApplication", types)
        software = next(n for n in graph if n["@type"] == "SoftwareApplication")
        self.assertEqual(software["applicationCategory"], "BusinessApplication")
        self.assertEqual(software["name"], "Invoxa")

    def test_faq_jsonld_matches_visible_faq_section(self):
        body = self.client.get("/").content.decode()
        blocks = jsonld_blocks(body)
        faq = next(b for b in blocks if b.get("@type") == "FAQPage")
        self.assertEqual(len(faq["mainEntity"]), 4)
        first_question = faq["mainEntity"][0]["name"]
        # The visible section renders the same question text.
        self.assertIn(first_question, body)

    def test_private_pages_still_emit_valid_jsonld(self):
        blocks = jsonld_blocks(self.client.get("/login/").content.decode())
        self.assertTrue(blocks)


class GuideViewTests(TestCase):
    def setUp(self):
        self.published = Post.objects.create(
            title="Published Guide",
            slug="published-guide",
            meta_description="A published guide.",
            content="Line one.\n\nLine two.",
            is_published=True,
            published_at=timezone.now() - timedelta(days=1),
        )
        self.future = Post.objects.create(
            title="Future Guide",
            slug="future-guide",
            content="Body.",
            is_published=True,
            published_at=timezone.now() + timedelta(days=1),
        )
        self.draft = Post.objects.create(
            title="Draft Guide", slug="draft-guide", content="Body."
        )

    def test_list_shows_only_published_and_past_dated(self):
        body = self.client.get(reverse("guides:list")).content.decode()
        self.assertIn("Published Guide", body)
        self.assertNotIn("Future Guide", body)
        self.assertNotIn("Draft Guide", body)

    def test_draft_and_future_detail_return_404(self):
        self.assertEqual(
            self.client.get("/guides/draft-guide/").status_code, 404
        )
        self.assertEqual(
            self.client.get("/guides/future-guide/").status_code, 404
        )

    def test_unknown_path_returns_real_404_status(self):
        self.assertEqual(self.client.get("/guides/nope/").status_code, 404)
        self.assertEqual(self.client.get("/definitely-not-a-page/").status_code, 404)


class FaviconTests(TestCase):
    """Guards the Google Search favicon fix.

    The stable root /favicon.ico must resolve to the real brand ICO (not a
    login redirect or 404), and the public homepage <head> must advertise the
    modern sized-PNG set while the old wordmark apple-touch-icon and the
    duplicate `shortcut icon` tag stay removed.
    """

    ICO_MAGIC = b"\x00\x00\x01\x00"

    def test_root_favicon_serves_brand_ico(self):
        response = self.client.get("/favicon.ico")
        self.assertEqual(response.status_code, 200)
        # `serve` returns a streamed FileResponse, so read streaming_content.
        payload = b"".join(
            chunk if isinstance(chunk, bytes) else chunk.read()
            for chunk in response.streaming_content
        )
        # Must be the actual icon bytes, not an HTML error/redirect page.
        self.assertTrue(payload.startswith(self.ICO_MAGIC))

    def test_homepage_head_advertises_stable_icon_set(self):
        body = self.client.get("/").content.decode()
        self.assertIn('rel="icon" href="/favicon.ico"', body)
        self.assertIn('sizes="any"', body)
        for name in (
            "favicon-48x48.png",
            "favicon-96x96.png",
            "favicon-192x192.png",
            "apple-touch-icon.png",
        ):
            self.assertIn(name, body)

    def test_homepage_head_drops_legacy_wordmark_and_shortcut_tags(self):
        body = self.client.get("/").content.decode()
        # The wide wordmark must no longer be used as the apple-touch-icon.
        self.assertNotIn("invoxa_logo.png", body.split("apple-touch-icon")[-1][:200])
        # The duplicate/legacy `shortcut icon` relationship is gone.
        self.assertNotIn('rel="shortcut icon"', body)

    def test_favicon_template_comment_is_not_leaked_as_text(self):
        # Django `{# #}` comments are single-line only; a multi-line one leaks
        # into the rendered HTML as visible text. Guard against reintroducing it.
        body = self.client.get("/").content.decode()
        self.assertNotIn("Stable root /favicon.ico", body)
        self.assertNotIn("{#", body)
