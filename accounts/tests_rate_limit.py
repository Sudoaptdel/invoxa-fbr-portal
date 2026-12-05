"""Tests for the rolling-window rate limits on OTP and reset requests.

Only the request/send actions are limited; OTP verification (entering a
code) is never blocked. Limits are per email, rolling 1 hour, max 5, and
the blocked response never reveals whether the account exists.
"""

from datetime import timedelta

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from accounts.models import EmailVerificationOTP, PasswordResetRequestLog
from accounts.rate_limits import RATE_LIMIT_MESSAGE

PASSWORD = "A-strong-password-123"


class OTPRateLimitTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password=PASSWORD
        )
        session = self.client.session
        session["verification_user_id"] = self.user.pk
        session.save()

    def _resend(self):
        return self.client.post(reverse("accounts:resend_verification_code"))

    def test_sixth_otp_request_blocked(self):
        for _ in range(5):
            self.assertEqual(self._resend().status_code, 302)
        self.assertEqual(len(mail.outbox), 5)
        self.assertEqual(EmailVerificationOTP.objects.count(), 5)

        response = self._resend()
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, RATE_LIMIT_MESSAGE, status_code=429)
        # No extra email and no extra OTP row for the blocked request.
        self.assertEqual(len(mail.outbox), 5)
        self.assertEqual(EmailVerificationOTP.objects.count(), 5)

    def test_otp_verification_entry_is_not_limited(self):
        for _ in range(5):
            self._resend()
        # Entering a code must still work (200 with a form error, not 429).
        response = self.client.post(
            reverse("accounts:verify_email"), {"code": "000000"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, RATE_LIMIT_MESSAGE, status_code=200)

    def test_rolling_window_frees_user(self):
        for _ in range(5):
            self._resend()
        # Age every request out of the 1-hour window.
        EmailVerificationOTP.objects.update(
            created_at=timezone.now() - timedelta(minutes=61)
        )
        self.assertEqual(self._resend().status_code, 302)
        self.assertEqual(len(mail.outbox), 6)

    def test_register_blocked_for_limited_email(self):
        for _ in range(5):
            self._resend()
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": self.user.email,
                "first_name": "New",
                "last_name": "User",
                "password": PASSWORD,
                "password_confirmation": PASSWORD,
                "legal_name": "New Co",
                "ntn": "9999999",
                "address": "Street",
                "province": "Punjab",
            },
        )
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, RATE_LIMIT_MESSAGE, status_code=429)


class ResetRateLimitTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password=PASSWORD
        )

    def _reset(self, email):
        return self.client.post(reverse("accounts:password_reset"), {"email": email})

    def test_sixth_reset_request_blocked(self):
        for _ in range(5):
            self.assertEqual(self._reset(self.user.email).status_code, 302)
        self.assertEqual(len(mail.outbox), 5)

        response = self._reset(self.user.email)
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, RATE_LIMIT_MESSAGE, status_code=429)
        self.assertEqual(len(mail.outbox), 5)

    def test_unknown_email_still_rate_limited(self):
        # Requests are counted even when no account matches, so the
        # 6th attempt is blocked exactly like a known email's would be.
        for _ in range(5):
            response = self._reset("ghost@example.com")
            self.assertEqual(response.status_code, 200)
            self.assertContains(response, "Email doesn&#x27;t exist")
        self.assertEqual(len(mail.outbox), 0)  # nothing sent for unknown email

        response = self._reset("ghost@example.com")
        self.assertEqual(response.status_code, 429)
        self.assertContains(response, RATE_LIMIT_MESSAGE, status_code=429)

    def test_rolling_window_frees_user(self):
        for _ in range(5):
            self._reset(self.user.email)
        PasswordResetRequestLog.objects.update(
            created_at=timezone.now() - timedelta(minutes=61)
        )
        self.assertEqual(self._reset(self.user.email).status_code, 302)
        self.assertEqual(len(mail.outbox), 6)

    def test_otp_and_reset_limits_are_independent(self):
        # Five OTP requests must not block a reset request...
        session = self.client.session
        session["verification_user_id"] = self.user.pk
        session.save()
        for _ in range(5):
            self.client.post(reverse("accounts:resend_verification_code"))
        self.assertEqual(self._reset(self.user.email).status_code, 302)

        # ...and five reset requests must not block an OTP resend.
        other = get_user_model().objects.create_user(
            email="other@example.com", password=PASSWORD
        )
        for _ in range(5):
            self._reset(other.email)
        session = self.client.session
        session["verification_user_id"] = other.pk
        session.save()
        response = self.client.post(reverse("accounts:resend_verification_code"))
        self.assertEqual(response.status_code, 302)
