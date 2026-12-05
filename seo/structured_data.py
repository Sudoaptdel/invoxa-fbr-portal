"""JSON-LD structured data, built in Python so the JSON is always valid.

Templates render these pre-serialised strings inside
``<script type="application/ld+json">`` blocks; nothing is hand-assembled in
markup, so quoting/escaping can never produce malformed JSON.
"""

import json

from django.conf import settings
from django.templatetags.static import static
from django.utils.safestring import mark_safe

from .faq import FAQ_ITEMS


def build_site_jsonld(site_url):
    """Organization (CodingLayers) + SoftwareApplication (Invoxa) graph."""
    data = {
        "@context": "https://schema.org",
        "@graph": [
            {
                "@type": "Organization",
                "@id": site_url + "/#organization",
                "name": "CodingLayers",
                "url": "https://codinglayers.tech/",
                "logo": site_url + "/static/img/invoxa_logo.png",
                "contactPoint": {
                    "@type": "ContactPoint",
                    "contactType": "customer support",
                    "email": "support@codinglayers.tech",
                    "availableLanguage": ["en"],
                },
            },
            {
                "@type": "SoftwareApplication",
                "@id": site_url + "/#software",
                "name": "Invoxa",
                "url": site_url + "/",
                "applicationCategory": "BusinessApplication",
                "operatingSystem": "Web",
                "description": (
                    "Invoxa is FBR digital invoicing software for Pakistan: create, "
                    "validate and submit sales tax invoices through the FBR Digital "
                    "Invoicing (PRAL/FBR) integration."
                ),
                "publisher": {"@id": site_url + "/#organization"},
                "offers": {
                    "@type": "Offer",
                    "price": "9000",
                    "priceCurrency": "PKR",
                },
            },
        ],
    }
    return mark_safe(json.dumps(data, ensure_ascii=False))


def build_video_guide_jsonld(post):
    """Everything a video guide page declares, from the one post object.

    VideoObject + Article + FAQPage + BreadcrumbList + HowTo are emitted as a
    single ``@graph`` and every value comes from ``guides.video_posts``, which
    is the same list the template renders — so the visible FAQ items, the step
    cards and the structured data can never drift apart.

    ``contentUrl`` (the file search engines may fetch) is only published for a
    self-hosted mp4; a Drive embed is expressible through ``embedUrl`` only.
    """
    from guides.video_posts import VIDEO_SOURCE

    site_url = settings.SITE_URL
    page_url = post.absolute_url

    video = {
        "@type": "VideoObject",
        "@id": page_url + "#video",
        "name": post.title,
        "description": post.meta_description,
        "thumbnailUrl": post.absolute_thumbnail_url,
        "uploadDate": post.upload_date,
        "duration": post.duration_iso,
        "inLanguage": "en",
        "embedUrl": post.embed_url,
        "publisher": {
            "@type": "Organization",
            "name": "Invoxa",
            "alternateName": "CodingLayers",
            "url": site_url + "/",
            "logo": {
                "@type": "ImageObject",
                "url": site_url + static("img/invoxa_logo.png"),
                "width": 512,
                "height": 145,
            },
        },
        "isPartOf": {"@id": page_url + "#article"},
    }
    if VIDEO_SOURCE == "self":
        video["contentUrl"] = site_url + post.self_src

    article = {
        "@type": "Article",
        "@id": page_url + "#article",
        "headline": post.title,
        "description": post.meta_description,
        "image": post.absolute_thumbnail_url,
        "inLanguage": "en",
        "author": {
            "@type": "Organization",
            "name": post.author,
            "url": site_url + "/",
        },
        "publisher": {"@id": site_url + "/#organization"},
        "datePublished": post.upload_date,
        "dateModified": post.upload_date,
        "mainEntityOfPage": {"@type": "WebPage", "@id": page_url},
    }

    breadcrumb = {
        "@type": "BreadcrumbList",
        "itemListElement": [
            {"@type": "ListItem", "position": 1, "name": "Home", "item": site_url + "/"},
            {
                "@type": "ListItem",
                "position": 2,
                "name": "Guides",
                "item": site_url + "/guides/",
            },
            {
                "@type": "ListItem",
                "position": 3,
                "name": post.title,
                "item": page_url,
            },
        ],
    }

    how_to = {
        "@type": "HowTo",
        "@id": page_url + "#howto",
        "name": post.title,
        "description": post.meta_description,
        "totalTime": post.duration_iso,
        "step": [
            {
                "@type": "HowToStep",
                "position": step.number,
                "name": step.heading,
                "text": step.plain_text,
                # Step.anchor is a bare id ("add-customers"); the fragment slash
                # form would point at a URL that does not exist.
                "url": f"{page_url}#{step.anchor}",
            }
            for step in post.steps
        ],
    }

    faq = {
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item.question,
                "acceptedAnswer": {"@type": "Answer", "text": item.answer},
            }
            for item in post.faqs
        ],
    }

    data = {
        "@context": "https://schema.org",
        "@graph": [video, article, breadcrumb, how_to, faq],
    }
    return mark_safe(json.dumps(data, ensure_ascii=False))


def build_faq_jsonld():
    """FAQPage schema mirroring the visible FAQ section on the landing page."""
    data = {
        "@context": "https://schema.org",
        "@type": "FAQPage",
        "mainEntity": [
            {
                "@type": "Question",
                "name": item["question"],
                "acceptedAnswer": {"@type": "Answer", "text": item["answer"]},
            }
            for item in FAQ_ITEMS
        ],
    }
    return mark_safe(json.dumps(data, ensure_ascii=False))
