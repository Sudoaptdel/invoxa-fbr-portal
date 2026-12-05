"""Tests for the code-defined video guide posts (guides/video_posts.py).

These guard the promises the SEO brief made: the facade ships no iframe, the
structured data is generated from the same list the page renders, and a video
post behaves like a database ``Post`` everywhere the guides list, the sitemap
and the URL conf already look.
"""

import json
import re
from dataclasses import replace
from html import unescape
from pathlib import Path
from unittest import mock

from django.conf import settings
from django.test import TestCase
from django.urls import reverse

from guides.models import Post
from guides.video_posts import VIDEO_POSTS, get_video_post

from .video_posts import _CREATE_INVOICE_POST

SLUG = _CREATE_INVOICE_POST.slug
PATH = f"/guides/{SLUG}/"

JSONLD_RE = re.compile(
    r'<script type="application/ld\+json">(.*?)</script>', re.DOTALL
)


def jsonld_blocks(body):
    return [json.loads(block) for block in JSONLD_RE.findall(body)]


def guide_graph(body):
    """The @graph emitted by seo.structured_data.build_video_guide_jsonld."""
    for block in jsonld_blocks(body):
        nodes = block.get("@graph", [])
        if any(node.get("@type") == "VideoObject" for node in nodes):
            return nodes
    raise AssertionError("no VideoObject @graph in page")


class VideoPostDataTests(TestCase):
    """Rules the data module must keep so the templates stay generic."""

    def test_accent_phrase_is_exact_substring_of_title(self):
        # h1_before / h1_after split the title on it; a mismatch would silently
        # drop part of the H1.
        for post in VIDEO_POSTS:
            self.assertIn(post.accent_phrase, post.title)
            self.assertEqual(
                post.h1_before + post.accent_phrase + post.h1_after, post.title
            )

    def test_slugs_are_unique(self):
        slugs = [post.slug for post in VIDEO_POSTS]
        self.assertEqual(len(slugs), len(set(slugs)))

    def test_snippet_lengths(self):
        for post in VIDEO_POSTS:
            self.assertLess(len(post.title_tag), 60)
            self.assertLess(len(post.meta_description), 160)

    def test_chapter_anchors_point_at_real_step_anchors(self):
        for post in VIDEO_POSTS:
            anchors = {step.anchor for step in post.steps}
            for chapter in post.what_you_learn:
                self.assertTrue(chapter.anchor.startswith("#"))
                self.assertIn(chapter.anchor[1:], anchors)

    def test_chapter_times_parse_as_seek_positions(self):
        for chapter in _CREATE_INVOICE_POST.what_you_learn:
            self.assertRegex(chapter.time, r"^\d{2}:\d{2}$")
            self.assertGreater(chapter.seconds, 0)
        # "mm:ss" really does convert to seconds (a wrong parse would seek the
        # self-hosted player to the wrong spot).
        self.assertEqual(_CREATE_INVOICE_POST.what_you_learn[0].seconds, 135)

    def test_duration_is_iso_8601(self):
        self.assertRegex(_CREATE_INVOICE_POST.duration_iso, r"^PT\d+M\d+S$")

    def test_image_files_exist_on_disk(self):
        # static() is manifest-resolved in production, so a missing file only
        # breaks at deploy time — check the source files instead.
        for post in VIDEO_POSTS:
            for relative in (post.thumbnail, post.og_image):
                self.assertTrue(
                    (settings.BASE_DIR / "static" / Path(relative)).is_file(),
                    f"missing static image: {relative}",
                )

    def test_every_step_has_a_keyword_heading_and_body_text(self):
        steps = _CREATE_INVOICE_POST.steps
        self.assertEqual(len(steps), 3)
        for step in steps:
            self.assertTrue(step.heading.strip())
            self.assertTrue(step.plain_text)
            self.assertTrue(step.fields)


class VideoPostDetailTests(TestCase):
    def setUp(self):
        self.response = self.client.get(PATH)
        self.body = self.response.content.decode()

    def test_ok_and_single_h1(self):
        self.assertEqual(self.response.status_code, 200)
        self.assertEqual(self.body.count("<h1"), 1)
        self.assertIn(_CREATE_INVOICE_POST.title, self.body)

    def test_seo_head_tags(self):
        self.assertIn(
            "<title>How to Make FBR Invoices in Invoxa | Video Guide</title>",
            re.sub(r"\s*\n\s*", "", self.body),
        )
        self.assertIn(
            '<meta name="robots" content="index, follow" />', self.body
        )
        self.assertIn(
            f'<link rel="canonical" href="https://invoxa.codinglayers.tech{PATH}" />',
            self.body,
        )
        self.assertIn('<meta property="og:type" content="article" />', self.body)
        self.assertIn('name="twitter:card" content="summary_large_image"', self.body)
        self.assertIn("static/img/guides/invoxa-create-invoice-add-customers-products-og", self.body)

    def test_facade_ships_no_iframe_but_keeps_the_embed_data(self):
        self.assertNotIn("<iframe", self.body)
        self.assertIn(
            'data-vg-embed="https://drive.google.com/file/d/'
            '1sJZZ7zB2gxdTIpQsf68VNDcBxNBsUh0w/preview"',
            self.body,
        )
        self.assertIn('data-vg-source="drive"', self.body)

    def test_poster_is_lcp_ready_and_player_is_labelled(self):
        self.assertIn('fetchpriority="high"', self.body)
        self.assertIn('width="1280"', self.body)
        self.assertIn('height="720"', self.body)
        self.assertIn('aria-label="Play video: How to Create an Invoice', self.body)
        self.assertIn("Open it directly on Google Drive", self.body)

    def test_drive_source_has_no_self_hosted_tags(self):
        self.assertNotIn("<video", self.body)
        self.assertNotIn('property="og:video"', self.body)

    def test_js_is_deferred_and_drive_preconnected(self):
        self.assertIn('rel="preconnect" href="https://drive.google.com"', self.body)
        script = next(
            tag
            for tag in re.findall(r"<script[^>]*>", self.body)
            if "guides_video.js" in tag
        )
        self.assertIn("defer", script)  # must never block the first paint
        self.assertNotIn('src=""', script)

    def test_internal_links_and_cta(self):
        self.assertIn('href="/get-started/"', self.body)
        self.assertIn(reverse("guides:list"), self.body)
        self.assertIn(
            "https://wa.me/923253260029?text=Hello%2C%20I%20need%20help%20with%20Invoxa",
            self.body,
        )

    def test_step_anchors_are_present_for_chapter_links(self):
        for step in _CREATE_INVOICE_POST.steps:
            self.assertIn(f'id="{step.anchor}"', self.body)

    def test_transcript_is_rendered_for_crawlers(self):
        # Search engines cannot watch the video, so the summary must be in the
        # HTML. Compare unescaped: the copy contains ">" (Master Data > Customers).
        rendered = unescape(self.body)
        self.assertIn("Video summary / transcript", rendered)
        for line in _CREATE_INVOICE_POST.transcript:
            self.assertIn(line, rendered)

    def test_no_template_comment_leaks(self):
        self.assertNotIn("{#", self.body)


class VideoPostStructuredDataTests(TestCase):
    def setUp(self):
        self.body = self.client.get(PATH).content.decode()
        self.graph = guide_graph(self.body)
        self.types = {node["@type"] for node in self.graph}

    def test_all_four_schema_types_present(self):
        for expected in ("VideoObject", "Article", "BreadcrumbList", "HowTo", "FAQPage"):
            self.assertIn(expected, self.types)

    def test_video_object_fields(self):
        video = next(n for n in self.graph if n["@type"] == "VideoObject")
        self.assertEqual(video["name"], _CREATE_INVOICE_POST.title)
        self.assertEqual(video["duration"], _CREATE_INVOICE_POST.duration_iso)
        self.assertRegex(video["uploadDate"], r"^\d{4}-\d{2}-\d{2}$")
        self.assertTrue(
            video["thumbnailUrl"].startswith("https://invoxa.codinglayers.tech/static/")
        )
        self.assertTrue(video["embedUrl"].endswith("/preview"))
        self.assertNotIn("contentUrl", video)  # only for the self-hosted source
        self.assertTrue(video["publisher"]["logo"]["url"].startswith("https://"))

    def test_faq_schema_matches_visible_faqs(self):
        faq = next(n for n in self.graph if n["@type"] == "FAQPage")
        self.assertEqual(len(faq["mainEntity"]), 6)
        for item in faq["mainEntity"]:
            self.assertIn(item["name"], self.body)
            self.assertIn(item["acceptedAnswer"]["text"], self.body)

    def test_howto_steps_match_visible_steps(self):
        how_to = next(n for n in self.graph if n["@type"] == "HowTo")
        self.assertEqual(len(how_to["step"]), 3)
        self.assertEqual(how_to["totalTime"], _CREATE_INVOICE_POST.duration_iso)
        for step, node in zip(_CREATE_INVOICE_POST.steps, how_to["step"]):
            self.assertEqual(node["@type"], "HowToStep")
            self.assertEqual(node["position"], step.number)
            self.assertEqual(node["name"], step.heading)
            self.assertEqual(node["text"], step.plain_text)
            self.assertTrue(node["url"].endswith(f"#{step.anchor}"))

    def test_breadcrumb_lists_home_and_guides(self):
        crumb = next(n for n in self.graph if n["@type"] == "BreadcrumbList")
        urls = [item["item"] for item in crumb["itemListElement"]]
        self.assertEqual(len(urls), 3)
        self.assertTrue(urls[-1].endswith(PATH))


class VideoPostSelfHostedSourceTests(TestCase):
    """VIDEO_SOURCE = "self" must swap the player, not the page."""

    def render(self):
        with mock.patch("guides.video_posts.VIDEO_SOURCE", "self"), mock.patch(
            "guides.views.VIDEO_SOURCE", "self"
        ):
            response = self.client.get(PATH)
        return response.content.decode(), guide_graph(response.content.decode())

    def test_native_video_and_controls_render(self):
        body, _ = self.render()
        self.assertIn("<video", body)
        self.assertIn('preload="metadata"', body)
        self.assertIn("playsinline", body)
        self.assertIn('src="/media/videos/invoxa-guide.mp4"', body)
        self.assertIn('data-vg-source="self"', body)

    def test_social_and_schema_point_at_the_mp4(self):
        body, graph = self.render()
        self.assertIn('property="og:video"', body)
        video = next(n for n in graph if n["@type"] == "VideoObject")
        self.assertTrue(video["contentUrl"].endswith("/media/videos/invoxa-guide.mp4"))


class VideoPostRegistrationTests(TestCase):
    def test_list_page_shows_the_video_card(self):
        body = self.client.get(reverse("guides:list")).content.decode()
        self.assertIn(PATH, body)
        self.assertIn(_CREATE_INVOICE_POST.title, body)
        self.assertRegex(body, r">\s*Video\s*<")  # the badge on the card

    def test_sitemap_includes_the_video_post_and_the_list(self):
        body = self.client.get("/sitemap.xml").content.decode()
        self.assertIn(f"<loc>http://testserver{PATH}</loc>", body)
        self.assertIn("<loc>http://testserver/guides/</loc>", body)

    def test_robots_does_not_disallow_guides(self):
        body = self.client.get("/robots.txt").content.decode()
        self.assertNotIn("Disallow: /guides/", body)

    def test_database_guides_still_work_alongside(self):
        Post.objects.create(
            title="GST Basics",
            slug="gst-basics",
            meta_description="GST basics.",
            content="Body.",
            is_published=True,
        )
        listing = self.client.get(reverse("guides:list")).content.decode()
        self.assertIn("GST Basics", listing)
        self.assertIn(PATH, listing)
        self.assertEqual(self.client.get("/guides/gst-basics/").status_code, 200)

    def test_unpublished_video_post_is_invisible_everywhere(self):
        hidden = replace(_CREATE_INVOICE_POST, is_published=False)
        table = {hidden.slug: hidden}
        with mock.patch("guides.video_posts.VIDEO_POSTS", (hidden,)), mock.patch(
            "guides.video_posts._BY_SLUG", table
        ):
            self.assertIsNone(get_video_post(SLUG))
            self.assertEqual(self.client.get(PATH).status_code, 404)
            self.assertNotIn(PATH, self.client.get(reverse("guides:list")).content.decode())
            self.assertNotIn(PATH, self.client.get("/sitemap.xml").content.decode())

    def test_future_dated_video_post_is_invisible(self):
        from datetime import timedelta

        from django.utils import timezone

        future = replace(
            _CREATE_INVOICE_POST, published_at=timezone.now() + timedelta(days=2)
        )
        with mock.patch("guides.video_posts.VIDEO_POSTS", (future,)), mock.patch(
            "guides.video_posts._BY_SLUG", {future.slug: future}
        ):
            self.assertEqual(self.client.get(PATH).status_code, 404)
            self.assertNotIn(
                PATH, self.client.get("/sitemap.xml").content.decode()
            )

    def test_unknown_slug_still_404s(self):
        self.assertEqual(self.client.get("/guides/nope/").status_code, 404)


DESKTOP_NAV = re.compile(
    r'<nav class="hidden items-center gap-6 lg:flex"[^>]*>(.*?)</nav>', re.S
)
MOBILE_NAV = re.compile(r'<nav id="(?:public|landing)-menu"[^>]*>(.*?)</nav>', re.S)
LINK_LABEL = re.compile(r">([A-Za-z][A-Za-z0-9 &-]*?)</a>")
HEADER = re.compile(r"<header.*?</header>", re.S)


class PublicNavTests(TestCase):
    """The marketing header shared by the landing and guides pages.

    These guard the layout fixes: the link row must not be squeezed into the
    fixed-height bar at tablet widths, every link must stay reachable through
    the mobile menu, and the active-section marker must appear only where the
    reader actually is.
    """

    def html(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200)
        return response.content.decode()

    def header(self, path):
        """The <header> markup only — the pages themselves use md: utilities
        and aria-current elsewhere, which says nothing about the nav."""
        return HEADER.search(self.html(path)).group(0)

    def test_public_pages_switch_to_the_menu_below_lg(self):
        for path in ("/", "/guides/", PATH):
            with self.subTest(path=path):
                header = self.header(path)
                self.assertIn("gap-6 lg:flex", header)
                self.assertIn('aria-label="Toggle menu"', header)
                self.assertIn("lg:hidden", header)
                # `md:flex` put seven labels + logo + two CTAs into 736px at
                # 768px wide, which wrapped them onto two lines inside h-14.
                self.assertNotIn("md:flex", header)
                self.assertNotIn("md:hidden", header)

    def test_mobile_menu_reaches_every_desktop_link(self):
        page = self.html("/guides/")
        desktop = LINK_LABEL.findall(DESKTOP_NAV.search(page).group(1))
        mobile = LINK_LABEL.findall(MOBILE_NAV.search(page).group(1))
        self.assertEqual(desktop, [label for label in mobile if label != "Log In"])

    def test_logged_out_mobile_menu_offers_log_in(self):
        mobile = MOBILE_NAV.search(self.html("/guides/")).group(1)
        self.assertIn("Log In", mobile)
        self.assertIn(f'href="{reverse("accounts:login")}"', mobile)

    def test_guides_link_is_the_active_item_on_guides_pages(self):
        for path in ("/guides/", PATH):
            with self.subTest(path=path):
                anchor = re.search(
                    r'<a href="/guides/"[^>]*aria-current="page"[^>]*>',
                    self.header(path),
                )
                self.assertIsNotNone(anchor)
                self.assertIn("after:bg-brand", anchor.group(0))

    def test_guides_link_is_not_active_on_the_landing_page(self):
        header = self.header("/")
        self.assertNotIn('aria-current="page"', header)
        self.assertIn(
            'href="/guides/" class="whitespace-nowrap text-sm font-medium', header
        )

    def test_the_bar_follows_the_pages_content_column(self):
        # Guides pages set a narrower reading column; the logo must line up with
        # it instead of sitting 112px further out. All three guides pages share
        # the same bar so the header does not jump between them, while the
        # landing page and /get-started/ (both 7xl) keep the default.
        Post.objects.create(
            title="GST Basics",
            slug="gst-basics",
            meta_description="GST basics.",
            content="Body.",
            is_published=True,
        )
        for path in ("/guides/", PATH, "/guides/gst-basics/"):
            with self.subTest(path=path):
                self.assertIn(
                    "max-w-5xl items-center justify-between", self.header(path)
                )
        for path in ("/", reverse("accounts:setup_guide")):
            with self.subTest(path=path):
                self.assertIn(
                    "max-w-7xl items-center justify-between", self.header(path)
                )

    def test_guides_headings_are_not_capped_at_eleven_characters(self):
        # app.css has a legacy `h1 { max-width: 11ch }`; without max-w-none the
        # page heading stacks one or two words per line.
        for path in ("/guides/", PATH):
            with self.subTest(path=path):
                heading = re.search(r"<h1[^>]*>", self.html(path)).group(0)
                self.assertIn("max-w-none", heading)
