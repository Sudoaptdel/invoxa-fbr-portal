from django.contrib.sitemaps import Sitemap
from django.urls import reverse
from django.utils import timezone

from guides.models import Post
from guides.video_posts import published_video_posts

# name -> (changefreq, priority) for the public, indexable pages.
_STATIC_PAGES = {
    "accounts:landing": ("daily", "1.0"),
    "accounts:setup_guide": ("monthly", "0.8"),
    "guides:list": ("weekly", "0.7"),
    "accounts:compliance": ("yearly", "0.4"),
}


class StaticViewSitemap(Sitemap):
    """Public marketing pages (landing + its feature/pricing/FAQ sections
    live under one URL, so anchors are not listed separately)."""

    def items(self):
        return list(_STATIC_PAGES)

    def location(self, item):
        return reverse(item)

    def changefreq(self, item):
        return _STATIC_PAGES[item][0]

    def priority(self, item):
        return _STATIC_PAGES[item][1]


class GuideSitemap(Sitemap):
    """Published guides only; drafts never reach the sitemap.

    Video guide posts are defined in code (guides/video_posts.py) instead of the
    database, but expose the same ``published_at`` / ``get_absolute_url``
    interface, so both sources are listed by one sitemap."""

    changefreq = "monthly"
    priority = 0.6

    def items(self):
        database_posts = Post.objects.filter(
            is_published=True, published_at__lte=timezone.now()
        )
        return list(database_posts) + published_video_posts()

    def lastmod(self, obj):
        return obj.published_at

    def location(self, obj):
        return obj.get_absolute_url()
