import os
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent
load_dotenv(BASE_DIR / ".env")

SECRET_KEY = os.getenv("DJANGO_SECRET_KEY", "development-only-change-me")
DEBUG = os.getenv("DJANGO_DEBUG", "False").lower() == "true"

import sys

_is_testing = "test" in sys.argv

if (
    not DEBUG
    and not _is_testing
    and (not SECRET_KEY or SECRET_KEY == "development-only-change-me")
):
    from django.core.exceptions import ImproperlyConfigured

    raise ImproperlyConfigured(
        "DJANGO_SECRET_KEY environment variable must be set to a secure secret key when DEBUG is False."
    )

# ALLOWED_HOSTS and CSRF trusted origins are environment-driven so production
# hosts can be changed via .env without editing code (no hard-coded hosts).
ALLOWED_HOSTS = [
    host.strip()
    for host in os.getenv("DJANGO_ALLOWED_HOSTS", "127.0.0.1,localhost,[::1]").split(
        ","
    )
    if host.strip()
]

CSRF_TRUSTED_ORIGINS = [
    origin.strip()
    for origin in os.getenv("DJANGO_CSRF_TRUSTED_ORIGINS", "").split(",")
    if origin.strip()
]
INSTALLED_APPS = [
    "django.contrib.admin",
    "django.contrib.auth",
    "django.contrib.contenttypes",
    "django.contrib.sessions",
    "django.contrib.messages",
    "django.contrib.staticfiles",
    "django.contrib.humanize",
    "django.contrib.sitemaps",
    "django_otp",
    "django_otp.plugins.otp_totp",
    "rest_framework",
    "accounts",
    "companies",
    "customers",
    "products",
    "invoices",
    "fbr",
    "integrations",
    "seo",
    "guides",
]

# The Integration API authenticates via its own signed-request scheme (see
# integrations/authentication.py), never via DRF's session/basic auth or
# global permissions, so no default classes are set here — each API view
# declares authentication_classes/permission_classes explicitly.
MIDDLEWARE = [
    "django.middleware.security.SecurityMiddleware",
    "whitenoise.middleware.WhiteNoiseMiddleware",
    "seo.middleware.SeoRobotsMiddleware",
    "django.contrib.sessions.middleware.SessionMiddleware",
    "django.middleware.common.CommonMiddleware",
    "django.middleware.csrf.CsrfViewMiddleware",
    "django.contrib.auth.middleware.AuthenticationMiddleware",
    "django_otp.middleware.OTPMiddleware",
    "django.contrib.messages.middleware.MessageMiddleware",
    "django.middleware.clickjacking.XFrameOptionsMiddleware",
]
ROOT_URLCONF = "config.urls"
TEMPLATES = [
    {
        "BACKEND": "django.template.backends.django.DjangoTemplates",
        "DIRS": [BASE_DIR / "templates"],
        "APP_DIRS": True,
        "OPTIONS": {
            "context_processors": [
                "django.template.context_processors.request",
                "django.contrib.auth.context_processors.auth",
                "django.contrib.messages.context_processors.messages",
                "config.context_processors.whatsapp_number",
                "config.context_processors.seo_defaults",
            ]
        },
    }
]
WSGI_APPLICATION = "config.wsgi.application"

if os.getenv("POSTGRES_DB"):
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.postgresql",
            "NAME": os.getenv("POSTGRES_DB"),
            "USER": os.getenv("POSTGRES_USER", "postgres"),
            "PASSWORD": os.getenv("POSTGRES_PASSWORD", ""),
            "HOST": os.getenv("POSTGRES_HOST", "127.0.0.1"),
            "PORT": os.getenv("POSTGRES_PORT", "5432"),
        }
    }
else:
    DATABASES = {
        "default": {
            "ENGINE": "django.db.backends.sqlite3",
            "NAME": BASE_DIR / "db.sqlite3",
        }
    }

AUTH_PASSWORD_VALIDATORS = [
    {
        "NAME": "django.contrib.auth.password_validation.UserAttributeSimilarityValidator"
    },
    {
        "NAME": "django.contrib.auth.password_validation.MinimumLengthValidator",
        "OPTIONS": {"min_length": 12},
    },
    {"NAME": "django.contrib.auth.password_validation.CommonPasswordValidator"},
    {"NAME": "django.contrib.auth.password_validation.NumericPasswordValidator"},
]
LANGUAGE_CODE = "en-us"
TIME_ZONE = "Asia/Karachi"
USE_I18N = True
USE_TZ = True
STATIC_URL = "/static/"
STATICFILES_DIRS = [BASE_DIR / "static"]
STATIC_ROOT = BASE_DIR / "staticfiles"
MEDIA_URL = "/media/"
MEDIA_ROOT = BASE_DIR / "media"
# Canonical public origin used for <link rel="canonical">, Open Graph URLs,
# robots.txt's Sitemap line and JSON-LD. Production default; override via
# SITE_URL in .env for other deployments.
_site_url = os.getenv("SITE_URL", "https://invoxa.codinglayers.tech").strip()
SITE_URL = (_site_url if "://" in _site_url else "https://" + _site_url).rstrip("/")
DEFAULT_AUTO_FIELD = "django.db.models.BigAutoField"
AUTH_USER_MODEL = "accounts.User"
LOGIN_URL = "accounts:login"
LOGIN_REDIRECT_URL = "accounts:dashboard"
LOGOUT_REDIRECT_URL = "accounts:login"
# Brevo SMTP delivers the OTP and password-reset emails.
EMAIL_BACKEND = "django.core.mail.backends.smtp.EmailBackend"
# Brevo SMTP configuration (ready for production when domain is set up):
EMAIL_HOST = "smtp-relay.brevo.com"
EMAIL_PORT = 587
EMAIL_USE_TLS = True
EMAIL_HOST_USER = os.getenv("BREVO_SMTP_LOGIN", "")
EMAIL_HOST_PASSWORD = os.getenv("BREVO_SMTP_KEY", "")
DEFAULT_FROM_EMAIL = os.getenv(
    "DEFAULT_FROM_EMAIL", "no-reply@invoxa.codinglayers.tech"
)

# Invoxa branding printed in the footer of generated invoice PDFs.
INVOXA_CONTACT_EMAIL = os.getenv("INVOXA_CONTACT_EMAIL", "support@codinglayers.tech")
INVOXA_WEBSITE = os.getenv("INVOXA_WEBSITE", "invoxa.codinglayers.tech")
# Single source of truth for the WhatsApp contact used on the landing page
# (pricing CTA + floating chat button, exposed to templates via
# config/context_processors.py). International format, digits only, no '+'
# or spaces — wa.me requires this shape. Leave WHATSAPP_NUMBER empty to hide
# the floating chat button entirely.
WHATSAPP_NUMBER = os.getenv("WHATSAPP_NUMBER", "923253260029")
# Default pre-filled message used by WhatsApp links/buttons on the landing
# page (floating "Chat with us" button). Override via environment variable.
WHATSAPP_MESSAGE = os.getenv(
    "WHATSAPP_MESSAGE",
    "Hi CodingLayers, I'm interested in your software/website development services.",
)
# Absolute base URL (scheme + host) used to reference branded assets, such as
# the logo, inside outgoing emails; defaults to the public Invoxa website.
_email_base = os.getenv("EMAIL_BASE_URL", "").strip() or INVOXA_WEBSITE
EMAIL_BASE_URL = (
    _email_base if "://" in _email_base else "https://" + _email_base
).rstrip("/")

if not DEBUG and not _is_testing:
    # Hashed + gzipped static files for long-lived immutable caching; nginx
    # serves STATIC_ROOT directly, WhiteNoise is the in-app fallback.
    STORAGES = {
        "default": {"BACKEND": "django.core.files.storage.FileSystemStorage"},
        "staticfiles": {
            "BACKEND": "whitenoise.storage.CompressedManifestStaticFilesStorage"
        },
    }
    SECURE_CONTENT_TYPE_NOSNIFF = True
    # Django's default is "same-origin"; nginx sends "strict-origin-when-cross-origin"
    # on the /static/ and /media/ responses it serves straight from disk. Matching
    # it here keeps one consistent policy across the site instead of two.
    SECURE_REFERRER_POLICY = "strict-origin-when-cross-origin"
    SECURE_HSTS_SECONDS = 31536000
    SECURE_HSTS_INCLUDE_SUBDOMAINS = True
    SESSION_COOKIE_SECURE = True
    SECURE_SSL_REDIRECT = True
    CSRF_COOKIE_SECURE = True
    SECURE_HSTS_PRELOAD = True
    # nginx terminates TLS and forwards the original scheme; trust it so
    # request.is_secure() is correct and SECURE_SSL_REDIRECT does not loop.
    SECURE_PROXY_SSL_HEADER = ("HTTP_X_FORWARDED_PROTO", "https")
# FBR Digital Invoicing API (v1.12). URLs live here — never in views/templates.
# Override FBR_VALIDATE_URL / FBR_POST_URL only when the official endpoints change.
# NOTE: there is intentionally NO global FBR token here. Each company stores its
# own credential (Company.fbr_api_token) and environment (Company.fbr_environment).
FBR_ENVIRONMENT = os.getenv("FBR_ENVIRONMENT", "sandbox").strip().lower()
FBR_VALIDATE_URL_SANDBOX = "https://gw.fbr.gov.pk/di_data/v1/di/validateinvoicedata_sb"
FBR_POST_URL_SANDBOX = "https://gw.fbr.gov.pk/di_data/v1/di/postinvoicedata_sb"
FBR_VALIDATE_URL_PRODUCTION = "https://gw.fbr.gov.pk/di_data/v1/di/validateinvoicedata"
FBR_POST_URL_PRODUCTION = "https://gw.fbr.gov.pk/di_data/v1/di/postinvoicedata"

if FBR_ENVIRONMENT == "production":
    _default_validate_url = FBR_VALIDATE_URL_PRODUCTION
    _default_post_url = FBR_POST_URL_PRODUCTION
else:
    FBR_ENVIRONMENT = "sandbox"
    _default_validate_url = FBR_VALIDATE_URL_SANDBOX
    _default_post_url = FBR_POST_URL_SANDBOX

FBR_VALIDATE_URL = os.getenv("FBR_VALIDATE_URL", "").strip() or _default_validate_url
FBR_POST_URL = os.getenv("FBR_POST_URL", "").strip() or _default_post_url
FBR_HS_UOM_URL = os.getenv(
    "FBR_HS_UOM_URL", "https://gw.fbr.gov.pk/pdi/v2/HS_UOM"
).strip()
FBR_TRANSTYPE_CODE_URL = os.getenv(
    "FBR_TRANSTYPE_CODE_URL",
    "https://gw.fbr.gov.pk/pdi/v1/transtypecode",
).strip()
FBR_SALE_TYPE_TO_RATE_URL = os.getenv(
    "FBR_SALE_TYPE_TO_RATE_URL",
    "https://gw.fbr.gov.pk/pdi/v2/SaleTypeToRate",
).strip()
FBR_TIMEOUT_SECONDS = int(os.getenv("FBR_TIMEOUT_SECONDS", "30"))

# Admin-only sandbox scenario testing (SN001-SN028). The official scenario
# JSON files live in fbr/scenarios/ and are never editable from the web.
# Scenario tests ALWAYS use FBR_VALIDATE_URL_SANDBOX / FBR_POST_URL_SANDBOX
# directly and are refused for production connections.
# Optional buyer overrides: when left blank, the buyer data contained in
# each official scenario JSON is preserved unchanged.
FBR_SCENARIO_TEST_BUYER_NTNCNIC = os.getenv(
    "FBR_SCENARIO_TEST_BUYER_NTNCNIC", ""
).strip()
FBR_SCENARIO_TEST_BUYER_BUSINESS_NAME = os.getenv(
    "FBR_SCENARIO_TEST_BUYER_BUSINESS_NAME", ""
).strip()
FBR_SCENARIO_TEST_BUYER_PROVINCE = os.getenv(
    "FBR_SCENARIO_TEST_BUYER_PROVINCE", ""
).strip()
FBR_SCENARIO_TEST_BUYER_ADDRESS = os.getenv(
    "FBR_SCENARIO_TEST_BUYER_ADDRESS", ""
).strip()
