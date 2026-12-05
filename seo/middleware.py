"""Indexing control for private (behind-login) areas of the site.

Private paths get an ``X-Robots-Tag: noindex, nofollow`` response header and
a ``request.seo_noindex`` flag that the base template turns into a
``<meta name="robots">`` tag, so crawlers are told twice not to index app
pages. Public marketing pages are untouched.
"""

# Path prefixes that must never appear in search results. Everything else
# (landing, setup guide, compliance, guides, robots/sitemap) stays indexable.
# The obfuscated admin slug is deliberately NOT listed in robots.txt (that
# would advertise it), but it is noindexed here.
PRIVATE_PATH_PREFIXES = (
    "/dashboard/",
    "/invoices/",
    "/company/",
    "/customers/",
    "/products/",
    "/fbr/",
    "/api/",
    "/Sample64bitx780/",
    "/login/",
    "/logout/",
    "/register/",
    "/verify-email/",
    "/password-change/",
    "/password-reset/",
)


class SeoRobotsMiddleware:
    """Flag private requests before views render and tag every response."""

    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        # Set before the view runs so context processors/templates see it.
        request.seo_noindex = request.path.startswith(PRIVATE_PATH_PREFIXES)
        response = self.get_response(request)
        if request.seo_noindex:
            response.headers.setdefault("X-Robots-Tag", "noindex, nofollow")
        return response
