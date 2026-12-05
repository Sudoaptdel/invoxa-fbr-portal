from django.db import models
from django.urls import reverse
from django.utils import timezone


class PostQuerySet(models.QuerySet):
    def published(self):
        return self.filter(is_published=True, published_at__lte=timezone.now())


class Post(models.Model):
    """A public guide/article. Drafts and future-dated posts are invisible
    to list views, detail views and the sitemap alike."""

    title = models.CharField(max_length=200)
    slug = models.SlugField(max_length=200, unique=True)
    meta_description = models.CharField(
        max_length=300,
        blank=True,
        help_text="Search-result snippet. Keep under 160 characters.",
    )
    content = models.TextField(help_text="Plain text; blank lines start paragraphs.")
    cover_image = models.ImageField(upload_to="guides/covers/", blank=True)
    published_at = models.DateTimeField(default=timezone.now)
    is_published = models.BooleanField(default=False)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    objects = PostQuerySet.as_manager()

    class Meta:
        ordering = ["-published_at"]

    def __str__(self):
        return self.title

    def get_absolute_url(self):
        return reverse("guides:detail", kwargs={"slug": self.slug})
