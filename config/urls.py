from django.conf import settings
from django.contrib import admin
from django.contrib.sitemaps.views import sitemap
from django.urls import include, path
from django.views.static import serve

from seo.sitemaps import GuideSitemap, StaticViewSitemap
from seo.views import robots_txt

# 2FA enforcement for the admin panel only: the default admin site instance
# becomes an OTPAdminSite, so /admin/ requires password + valid TOTP code.
# Emergency disable: comment out these two lines and restart the server.
# from django_otp.admin import OTPAdminSite

# admin.site.__class__ = OTPAdminSite

urlpatterns = [
    path("Sample64bitx780/", admin.site.urls),
    path("company/", include("companies.urls")),
    path("customers/", include("customers.urls")),
    path("products/", include("products.urls")),
    path("invoices/", include("invoices.urls")),
    path("fbr/", include("fbr.urls")),
    path("api/integrations/", include("integrations.urls")),
    # Technical SEO: crawler directives + XML sitemap (public pages & guides).
    path("robots.txt", robots_txt),
    # Favicon at the site root. In production nginx's `location = /favicon.ico`
    # serves this before the request reaches Django; this route is the WSGI/dev
    # fallback so the stable root URL always resolves to the brand icon.
    path(
        "favicon.ico",
        serve,
        {"document_root": str(settings.BASE_DIR / "static"), "path": "img/favicon.ico"},
        name="favicon",
    ),
    path(
        "sitemap.xml",
        sitemap,
        {"sitemaps": {"static": StaticViewSitemap, "guides": GuideSitemap}},
        name="sitemap",
    ),
    path("guides/", include("guides.urls")),
    path("static/<path:path>", serve, {"document_root": settings.STATIC_ROOT}),
    path("media/<path:path>", serve, {"document_root": settings.MEDIA_ROOT}),
    path("", include("accounts.urls")),
]
