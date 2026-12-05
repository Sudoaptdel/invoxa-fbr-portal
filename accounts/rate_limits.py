"""Rolling-window rate limits for OTP and password-reset requests.

Database-backed on purpose: the project has no Redis/cache backend and no
django-ratelimit dependency. OTP requests are counted from the existing
EmailVerificationOTP log (one row per issued OTP); reset requests from
PasswordResetRequestLog. The two counters are fully independent.

Windows are rolling (the last 60 minutes), not fixed clock hours: once a
user's oldest request inside the window ages out, they may request again.
Only the request/send actions are limited — verifying a code the user
already received is never counted or blocked here.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.utils import timezone

from .models import EmailVerificationOTP, PasswordResetRequestLog

RATE_LIMIT_MAX_REQUESTS = 5
RATE_LIMIT_WINDOW = timedelta(hours=1)
RATE_LIMIT_MESSAGE = "Too many requests. Please try again later."


def _cutoff():
    return timezone.now() - RATE_LIMIT_WINDOW


def otp_request_count(email):
    """OTP requests for the given email inside the rolling window."""
    user = (
        get_user_model()
        .objects.filter(email__iexact=(email or "").strip())
        .only("pk")
        .first()
    )
    if user is None:
        return 0
    return EmailVerificationOTP.objects.filter(
        user=user, created_at__gte=_cutoff()
    ).count()


def otp_rate_limited(email):
    return otp_request_count(email) >= RATE_LIMIT_MAX_REQUESTS


def reset_request_count(email):
    return PasswordResetRequestLog.objects.filter(
        email=(email or "").strip().lower(), created_at__gte=_cutoff()
    ).count()


def reset_rate_limited(email):
    return reset_request_count(email) >= RATE_LIMIT_MAX_REQUESTS


def record_reset_request(email):
    """Log a reset request; prunes rows older than any window as it goes."""
    PasswordResetRequestLog.objects.filter(created_at__lt=_cutoff()).delete()
    return PasswordResetRequestLog.objects.create(
        email=(email or "").strip().lower()
    )
