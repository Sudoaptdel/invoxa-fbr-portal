import secrets
from datetime import timedelta

from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.core.mail import send_mail
from django.template.loader import render_to_string
from django.utils import timezone

from .models import EmailVerificationOTP


def issue_email_verification_otp(user):
    code = f"{secrets.randbelow(1_000_000):06d}"
    EmailVerificationOTP.objects.filter(user=user, used_at__isnull=True).update(
        used_at=timezone.now()
    )
    otp = EmailVerificationOTP.objects.create(
        user=user,
        code_hash=make_password(code),
        expires_at=timezone.now() + timedelta(minutes=10),
    )
    send_mail(
        subject="Verify your Invoxa email address",
        message=f"Your Invoxa verification code expires in 10 minutes: {code}",
        from_email=getattr(settings, "DEFAULT_FROM_EMAIL", "no-reply@invoxa.local"),
        recipient_list=[user.email],
        html_message=render_to_string(
            "emails/otp_verification.html",
            {
                "code": code,
                "logo_url": settings.EMAIL_BASE_URL
                + settings.STATIC_URL
                + "img/invoxa_logo.png",
            },
        ),
    )
    return otp


def verify_email_otp(otp, code):
    if not otp.is_usable:
        return False
    otp.attempts += 1
    valid = check_password(code, otp.code_hash)
    if valid:
        otp.used_at = timezone.now()
    otp.save(update_fields=["attempts", "used_at"])
    return valid
