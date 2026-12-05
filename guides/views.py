from django.shortcuts import get_object_or_404, render
from django.utils import timezone

from seo.structured_data import build_video_guide_jsonld

from .models import Post
from .video_posts import (
    VIDEO_GUIDE_WHATSAPP_HREF,
    VIDEO_SOURCE,
    get_video_post,
    published_video_posts,
)


def _published():
    return Post.objects.published().select_related()


def guide_list(request):
    # Video guide posts live in guides/video_posts.py (not the database), so the
    # list is the two sources merged and re-sorted by publication date.
    posts = list(_published()) + published_video_posts()
    posts.sort(key=lambda post: post.published_at, reverse=True)
    return render(request, "guides/list.html", {"posts": posts})


def _related_cards(current):
    """Cards for the "Related guides" strip: other video posts first, then
    published database guides, and always something useful if none exist."""
    cards = [
        {
            "title": post.title,
            "url": post.get_absolute_url(),
            "summary": post.meta_description,
            "is_video": True,
        }
        for post in published_video_posts()
        if post.slug != current.slug
    ]
    cards += [
        {
            "title": post.title,
            "url": post.get_absolute_url(),
            "summary": post.meta_description or post.title,
            "is_video": False,
        }
        for post in _published()
        if post.slug != current.slug
    ]
    if not cards:
        cards.append(
            {
                "title": "Getting started with Invoxa",
                "url": "/get-started/",
                "summary": (
                    "Create your Invoxa FBR e-invoicing account in 3 easy steps."
                ),
                "is_video": False,
            }
        )
    return cards[:3]


def guide_detail(request, slug):
    video_post = get_video_post(slug)
    if video_post is not None:
        return render(
            request,
            "guides/video_detail.html",
            {
                "post": video_post,
                "video_source": VIDEO_SOURCE,
                "player": video_post.player_context(),
                "whatsapp_href": VIDEO_GUIDE_WHATSAPP_HREF,
                "guide_jsonld": build_video_guide_jsonld(video_post),
                "related_guides": _related_cards(video_post),
            },
        )

    post = get_object_or_404(_published(), slug=slug)
    return render(request, "guides/detail.html", {"post": post})
