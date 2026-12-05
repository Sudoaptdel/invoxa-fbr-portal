from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company


class CompanySettingsTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )

    def test_company_settings_updates_logged_in_users_company(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("companies:settings"),
            {
                "legal_name": "Updated Trading",
                "ntn": "1234567",
                "address": "Updated Road",
                "province": "Sindh",
            },
        )
        self.assertRedirects(response, reverse("companies:settings"))
        self.company.refresh_from_db()
        self.assertEqual(self.company.legal_name, "Updated Trading")
        self.assertEqual(self.company.address, "Updated Road")

    def test_company_settings_requires_login(self):
        response = self.client.get(reverse("companies:settings"))
        self.assertRedirects(
            response,
            f"{reverse('accounts:login')}?next={reverse('companies:settings')}",
        )

    def test_company_settings_does_not_expose_other_company(self):
        other_user = get_user_model().objects.create_user(
            email="other@example.com", password="A-strong-password-123"
        )
        Company.objects.create(
            owner=other_user,
            legal_name="Other Trading",
            ntn="7654321",
            address="Other Road",
            province="Sindh",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("companies:settings"))
        self.assertContains(response, "Owner Trading")
        self.assertNotContains(response, "Other Trading")


class FBRConnectionTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )

    def test_save_connection_persists_credentials_without_any_live_test(self):
        """Customers only save credentials; verification is admin-only."""
        self.client.force_login(self.user)
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            response = self.client.post(
                reverse("companies:connection"),
                {
                    "fbr_environment": "sandbox",
                    "fbr_api_token": "sandbox-token-123",
                },
            )
        self.assertRedirects(response, reverse("companies:connection"))
        post_json_mock.assert_not_called()
        self.company.refresh_from_db()
        self.assertEqual(self.company.fbr_api_token, "sandbox-token-123")
        self.assertEqual(
            self.company.connection_status,
            Company.ConnectionStatus.PENDING_VERIFICATION,
        )