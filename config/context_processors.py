"""Template context processors for site-wide variables."""

from django.conf import settings

from seo.faq import FAQ_ITEMS
from seo.structured_data import build_faq_jsonld, build_site_jsonld


def whatsapp_number(request):
    """Single source of truth for the WhatsApp contact (international digits,
    e.g. 923253260029) and the default pre-filled message, so templates never
    hard-code them in multiple spots. See settings.WHATSAPP_NUMBER and
    settings.WHATSAPP_MESSAGE."""
    return {
        "whatsapp_number": settings.WHATSAPP_NUMBER,
        "whatsapp_message": settings.WHATSAPP_MESSAGE,
    }


def seo_defaults(request):
    """Site-wide SEO context: canonical origin, the noindex flag raised by
    seo.middleware.SeoRobotsMiddleware for private paths, a path-based
    canonical URL, and the pre-serialised JSON-LD blocks."""
    path = request.path if request is not None else "/"
    return {
        "seo_site_url": settings.SITE_URL,
        "seo_noindex": getattr(request, "seo_noindex", False),
        "seo_canonical": settings.SITE_URL + path,
        "faq_items": FAQ_ITEMS,
        "seo_jsonld_site": build_site_jsonld(settings.SITE_URL),
        "seo_jsonld_faq": build_faq_jsonld(),
    }
