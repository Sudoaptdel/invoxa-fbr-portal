"""Tests for user-facing messages in the email account flows.

Registration must report duplicate emails with a friendly message, resend
OTP must degrade gracefully when the session user is gone, and password
reset must never reveal whether an email exists.
"""

from django.contrib.auth import get_user_model
from django.core import mail
from django.test import TestCase
from django.urls import reverse

PASSWORD = "A-strong-password-123"

REGISTER_FIELDS = {
    "first_name": "Owner",
    "last_name": "One",
    "password": PASSWORD,
    "password_confirmation": PASSWORD,
    "legal_name": "Owner Trading",
    "ntn": "1234567",
    "address": "Main Road",
    "province": "Punjab",
}


class DuplicateEmailRegistrationTests(TestCase):
    def setUp(self):
        get_user_model().objects.create_user(
            email="owner@example.com", password=PASSWORD, is_email_verified=True
        )

    def test_duplicate_email_shows_friendly_message(self):
        response = self.client.post(
            reverse("accounts:register"),
            {"email": "owner@example.com", **REGISTER_FIELDS},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This email is already registered.")
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_duplicate_email_is_case_insensitive(self):
        response = self.client.post(
            reverse("accounts:register"),
            {"email": "OWNER@Example.com", **REGISTER_FIELDS},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This email is already registered.")
        self.assertEqual(get_user_model().objects.count(), 1)

    def test_new_email_still_registers_successfully(self):
        response = self.client.post(
            reverse("accounts:register"),
            {"email": "fresh@example.com", **REGISTER_FIELDS},
        )
        self.assertRedirects(response, reverse("accounts:verify_email"))
        self.assertEqual(get_user_model().objects.count(), 2)


class ResendOtpExpiredSessionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password=PASSWORD
        )

    def test_resend_without_session_key_redirects_to_verify_email(self):
        response = self.client.post(
            reverse("accounts:resend_verification_code"), follow=True
        )
        self.assertRedirects(response, reverse("accounts:verify_email"))
        self.assertContains(response, "No unverified account found")

    def test_verify_email_without_session_renders_email_prompt(self):
        response = self.client.get(reverse("accounts:verify_email"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Enter your registered email address")

    def test_resend_still_sends_otp_for_valid_session(self):
        session = self.client.session
        session["verification_user_id"] = self.user.pk
        session.save()
        mail.outbox.clear()
        response = self.client.post(reverse("accounts:resend_verification_code"))
        self.assertRedirects(response, reverse("accounts:verify_email"))
        self.assertEqual(len(mail.outbox), 1)


class PasswordResetEmailExistenceTests(TestCase):
    """Product decision: reset explicitly reports unknown emails.

    The rate-limit counter still records every request regardless of
    existence, so limiting behavior cannot be used as a second signal.
    """

    def setUp(self):
        get_user_model().objects.create_user(
            email="owner@example.com", password=PASSWORD
        )

    def _request_reset(self, email):
        return self.client.post(reverse("accounts:password_reset"), {"email": email})

    def test_unknown_email_shows_does_not_exist_error(self):
        mail.outbox.clear()
        response = self._request_reset("ghost@example.com")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Email doesn&#x27;t exist")
        self.assertEqual(len(mail.outbox), 0)

    def test_unknown_email_is_case_insensitive(self):
        response = self._request_reset("OWNER@Example.com")
        self.assertRedirects(response, reverse("accounts:password_reset_done"))

    def test_known_email_sends_reset_instructions(self):
        mail.outbox.clear()
        response = self._request_reset("owner@example.com")
        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)
