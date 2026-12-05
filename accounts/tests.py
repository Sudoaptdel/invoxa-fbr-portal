from datetime import timedelta

from django.core import mail
from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company

from accounts.models import EmailVerificationOTP
from accounts.admin import activate_accounts, approve_accounts, suspend_accounts


class AccountAndTenantTests(TestCase):
    def test_operator_can_approve_and_activate_account(self):
        user = get_user_model().objects.create_user(
            email="owner@example.com",
            password="A-strong-password-123",
            is_email_verified=True,
        )
        company = Company.objects.create(
            owner=user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )
        approve_accounts(None, None, get_user_model().objects.filter(pk=user.pk))
        user.refresh_from_db()
        self.assertEqual(user.account_status, user.AccountStatus.APPROVED)
        activate_accounts(None, None, get_user_model().objects.filter(pk=user.pk))
        user.refresh_from_db()
        company.refresh_from_db()
        self.assertEqual(user.account_status, user.AccountStatus.ACTIVE)
        self.assertTrue(company.is_active)

    def test_operator_suspension_deactivates_company(self):
        user = get_user_model().objects.create_user(
            email="owner@example.com",
            password="A-strong-password-123",
            is_email_verified=True,
            account_status=get_user_model().AccountStatus.ACTIVE,
        )
        company = Company.objects.create(
            owner=user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
            is_active=True,
        )
        suspend_accounts(None, None, get_user_model().objects.filter(pk=user.pk))
        company.refresh_from_db()
        self.assertEqual(user.account_status, get_user_model().AccountStatus.ACTIVE)
        user.refresh_from_db()
        self.assertEqual(user.account_status, get_user_model().AccountStatus.SUSPENDED)
        self.assertFalse(company.is_active)

    def test_landing_page_is_available_at_root(self):
        response = self.client.get(reverse("accounts:landing"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Multi-Tenant FBR e-Invoicing Platform")

    def test_registration_hashes_password_and_creates_company(self):
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": "owner@example.com",
                "first_name": "Owner",
                "last_name": "One",
                "password": "A-strong-password-123",
                "password_confirmation": "A-strong-password-123",
                "legal_name": "Owner Trading",
                "ntn": "1234567",
                "address": "Main Road",
                "province": "Punjab",
            },
        )
        self.assertRedirects(response, reverse("accounts:verify_email"))
        user = get_user_model().objects.get(email="owner@example.com")
        self.assertTrue(user.has_usable_password())
        self.assertNotEqual(user.password, "A-strong-password-123")
        self.assertEqual(user.company.legal_name, "Owner Trading")

    def test_email_otp_verification_updates_account_status(self):
        self.client.post(
            reverse("accounts:register"),
            {
                "email": "owner@example.com",
                "first_name": "Owner",
                "password": "A-strong-password-123",
                "password_confirmation": "A-strong-password-123",
                "legal_name": "Owner Trading",
                "ntn": "1234567",
                "address": "Main Road",
                "province": "Punjab",
            },
        )
        user = get_user_model().objects.get(email="owner@example.com")
        otp = EmailVerificationOTP.objects.get(user=user)
        code = mail.outbox[0].body.rsplit(": ", 1)[1].strip()
        response = self.client.post(reverse("accounts:verify_email"), {"code": code})
        user.refresh_from_db()
        otp.refresh_from_db()
        self.assertEqual(response.status_code, 200)
        self.assertTrue(user.is_email_verified)
        self.assertEqual(user.account_status, user.AccountStatus.PENDING_APPROVAL)
        self.assertIsNotNone(otp.used_at)
        self.assertTrue(otp.code_hash.startswith("pbkdf2_"))

    def test_expired_otp_cannot_be_used(self):
        self.client.post(
            reverse("accounts:register"),
            {
                "email": "owner@example.com",
                "first_name": "Owner",
                "password": "A-strong-password-123",
                "password_confirmation": "A-strong-password-123",
                "legal_name": "Owner Trading",
                "ntn": "1234567",
                "address": "Main Road",
                "province": "Punjab",
            },
        )
        user = get_user_model().objects.get(email="owner@example.com")
        otp = EmailVerificationOTP.objects.get(user=user)
        code = mail.outbox[0].body.rsplit(": ", 1)[1].strip()
        otp.expires_at = timezone.now() - timedelta(minutes=1)
        otp.save(update_fields=["expires_at"])
        response = self.client.post(reverse("accounts:verify_email"), {"code": code})
        self.assertContains(response, "invalid, expired")

    def test_unverified_user_cannot_login(self):
        user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        response = self.client.post(
            reverse("accounts:login"),
            {"username": user.email, "password": "A-strong-password-123"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_password_reset_request_completes_without_server_error(self):
        get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        response = self.client.post(
            reverse("accounts:password_reset"), {"email": "owner@example.com"}
        )
        self.assertRedirects(response, reverse("accounts:password_reset_done"))
        self.assertEqual(len(mail.outbox), 1)

    def test_password_reset_flow_updates_password_end_to_end(self):
        import re

        user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        self.client.post(reverse("accounts:password_reset"), {"email": user.email})
        link = re.search(r"(/password-reset/confirm/\S+)", mail.outbox[0].body)
        self.assertIsNotNone(link)
        # The emailed link redirects to the token-backed new-password form.
        confirm = self.client.get(link.group(1), follow=True)
        self.assertContains(confirm, "Set a new password")
        self.assertContains(confirm, 'name="new_password1"')
        response = self.client.post(
            confirm.request["PATH_INFO"],
            {
                "new_password1": "Another-strong-pass-9",
                "new_password2": "Another-strong-pass-9",
            },
        )
        self.assertRedirects(response, reverse("accounts:password_reset_complete"))
        user.refresh_from_db()
        self.assertTrue(user.check_password("Another-strong-pass-9"))
        complete = self.client.get(reverse("accounts:password_reset_complete"))
        self.assertContains(complete, "Password updated")
        self.assertContains(complete, reverse("accounts:login"))

    def test_password_reset_confirm_rejects_bad_token(self):
        user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        from django.utils.http import urlsafe_base64_encode
        from django.utils.encoding import force_bytes

        uid = urlsafe_base64_encode(force_bytes(user.pk))
        response = self.client.get(
            reverse(
                "accounts:password_reset_confirm",
                kwargs={"uidb64": uid, "token": "bogus-token"},
            )
        )
        self.assertContains(response, "invalid or has expired")
        self.assertContains(response, reverse("accounts:password_reset"))

    def test_dashboard_uses_logged_in_company_only(self):
        user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        Company.objects.create(
            owner=user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )
        other = get_user_model().objects.create_user(
            email="other@example.com", password="A-strong-password-123"
        )
        Company.objects.create(
            owner=other,
            legal_name="Other Trading",
            ntn="7654321",
            address="Other Road",
            province="Sindh",
        )
        self.client.force_login(user)
        response = self.client.get(reverse("accounts:dashboard"))
        self.assertContains(response, "Owner Trading")
        self.assertNotContains(response, "Other Trading")

    def test_suspended_user_cannot_login(self):
        user = get_user_model().objects.create_user(
            email="owner@example.com",
            password="A-strong-password-123",
            account_status=get_user_model().AccountStatus.SUSPENDED,
        )
        response = self.client.post(
            reverse("accounts:login"),
            {"username": user.email, "password": "A-strong-password-123"},
        )
        self.assertEqual(response.status_code, 200)
        self.assertFalse(response.wsgi_request.user.is_authenticated)

    def test_unverified_user_can_reregister_and_restart_verification(self):
        # 1. Register unverified user
        self.client.post(
            reverse("accounts:register"),
            {
                "email": "unverified@example.com",
                "first_name": "Initial",
                "last_name": "Name",
                "password": "Password-old-123",
                "password_confirmation": "Password-old-123",
                "legal_name": "Initial Trading",
                "ntn": "1111111",
                "address": "Address 1",
                "province": "Punjab",
            },
        )
        # Simulate session loss
        session = self.client.session
        session.clear()
        session.save()

        # 2. Re-register with same unverified email
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": "unverified@example.com",
                "first_name": "Updated",
                "last_name": "Name",
                "password": "Password-new-123",
                "password_confirmation": "Password-new-123",
                "legal_name": "Updated Trading",
                "ntn": "1111111",
                "address": "Address 2",
                "province": "Punjab",
            },
        )
        self.assertRedirects(response, reverse("accounts:verify_email"))
        user = get_user_model().objects.get(email="unverified@example.com")
        self.assertEqual(user.first_name, "Updated")
        self.assertTrue(user.check_password("Password-new-123"))
        self.assertEqual(self.client.session.get("verification_user_id"), user.pk)

    def test_unverified_user_can_resend_verification_code_by_email(self):
        # Register user and clear session
        user = get_user_model().objects.create_user(
            email="lostsession@example.com",
            password="A-strong-password-123",
            is_email_verified=False,
        )
        Company.objects.create(
            owner=user,
            legal_name="Lost Session Co",
            ntn="9999999",
            address="Road",
            province="Sindh",
        )
        session = self.client.session
        session.clear()
        session.save()

        response = self.client.post(
            reverse("accounts:resend_verification_code"),
            {"email": "lostsession@example.com"},
        )
        self.assertRedirects(response, reverse("accounts:verify_email"))
        self.assertEqual(self.client.session.get("verification_user_id"), user.pk)
        self.assertTrue(len(mail.outbox) > 0)
        self.assertIn("lostsession@example.com", mail.outbox[-1].to)

    def test_verified_user_cannot_reregister(self):
        get_user_model().objects.create_user(
            email="verified@example.com",
            password="A-strong-password-123",
            is_email_verified=True,
        )
        response = self.client.post(
            reverse("accounts:register"),
            {
                "email": "verified@example.com",
                "first_name": "Test",
                "password": "A-strong-password-123",
                "password_confirmation": "A-strong-password-123",
                "legal_name": "Verified Co",
                "ntn": "8888888",
                "address": "Road",
                "province": "Sindh",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This email is already registered.")
