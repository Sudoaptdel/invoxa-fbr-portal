from django.conf import settings
from django.shortcuts import render


def robots_txt(request):
    """Serve /robots.txt from a template so crawlers get Allow/Disallow rules
    and the absolute sitemap URL without touching the web server config."""
    return render(
        request,
        "seo/robots.txt",
        {"site_url": settings.SITE_URL},
        content_type="text/plain; charset=utf-8",
    )
