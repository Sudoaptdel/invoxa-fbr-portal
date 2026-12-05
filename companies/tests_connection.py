from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from fbr.connection_tests import TEST_INVOICE_SPECS, _build_test_invoice
from invoices.models import Invoice

TOKEN = "company-a-sandbox-token-987654"


class ConnectionPageTests(TestCase):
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
        self.client.force_login(self.user)
        self.url = reverse("companies:connection")

    def test_requires_login(self):
        self.client.logout()
        response = self.client.get(self.url)
        self.assertRedirects(
            response, f"{reverse('accounts:login')}?next={self.url}"
        )

    def test_page_renders_status_without_exposing_token_or_test_controls(self):
        """Customers see the connection status, never admin testing controls."""
        self.company.fbr_api_token = TOKEN
        self.company.save()
        response = self.client.get(self.url)
        body = response.content.decode()
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Connection Status")
        self.assertContains(response, "Pending Verification")
        self.assertContains(
            response,
            "Your FBR connection has been submitted and is waiting for administrator verification.",
        )
        self.assertContains(response, "FBR Environment</label>")
        self.assertContains(response, "FBR API Token</label>")
        self.assertContains(response, "Save Connection")
        self.assertIn("••••••••••••••••7654", body.replace("</span>", ""))
        self.assertNotIn(TOKEN, body)
        # Admin-only scenario testing controls must never appear here.
        self.assertNotIn("Test Connection", body)
        self.assertNotIn("Test Selected Scenarios", body)
        self.assertNotIn("SN001", body)
        self.assertNotIn("scenario_id", body)

    def test_verified_connection_shows_verified_message(self):
        self.company.fbr_api_token = TOKEN
        self.company.connection_status = Company.ConnectionStatus.VERIFIED
        self.company.save()
        response = self.client.get(self.url)
        self.assertContains(response, "Verified")
        self.assertContains(response, "Your FBR connection has been verified.")

    def test_save_connection_updates_company_and_sets_pending(self):
        response = self.client.post(
            self.url,
            {
                "fbr_environment": "sandbox",
                "fbr_api_token": TOKEN,
            },
        )
        self.assertRedirects(response, self.url)
        self.company.refresh_from_db()
        self.assertEqual(self.company.fbr_api_token, TOKEN)
        # Saving credentials never verifies the connection automatically.
        self.assertEqual(
            self.company.connection_status,
            Company.ConnectionStatus.PENDING_VERIFICATION,
        )

    def test_changing_credentials_resets_verified_status_to_pending(self):
        self.company.fbr_api_token = TOKEN
        self.company.connection_status = Company.ConnectionStatus.VERIFIED
        self.company.save()
        response = self.client.post(
            self.url,
            {
                "fbr_environment": "sandbox",
                "fbr_api_token": "new-token-9999",
            },
        )
        self.assertRedirects(response, self.url)
        self.company.refresh_from_db()
        self.assertEqual(
            self.company.connection_status,
            Company.ConnectionStatus.PENDING_VERIFICATION,
        )

    def test_unchanged_credentials_keep_verified_status(self):
        self.company.fbr_api_token = TOKEN
        self.company.fbr_environment = "sandbox"
        self.company.connection_status = Company.ConnectionStatus.VERIFIED
        self.company.save()
        response = self.client.post(
            self.url,
            {
                "fbr_environment": "sandbox",
                "fbr_api_token": "",
            },
        )
        self.assertRedirects(response, self.url)
        self.company.refresh_from_db()
        self.assertEqual(
            self.company.connection_status, Company.ConnectionStatus.VERIFIED
        )
        self.assertEqual(self.company.fbr_api_token, TOKEN)

    def test_company_isolation_of_connection_data(self):
        other_user = get_user_model().objects.create_user(
            email="other@example.com", password="A-strong-password-123"
        )
        Company.objects.create(
            owner=other_user,
            legal_name="Other Trading",
            ntn="7654321",
            address="Other Road",
            province="Sindh",
            fbr_api_token="other-company-token-ABCD",
        )
        response = self.client.get(self.url)
        body = response.content.decode()
        self.assertNotIn("ABCD", body)
        self.assertNotIn("Other Trading", body)

    def test_dummy_invoice_builder_refuses_production_environment(self):
        """Defense in depth: dummy invoices can never be built for production."""
        self.company.fbr_environment = "production"
        self.company.save()
        with self.assertRaises(ValueError):
            _build_test_invoice(self.company, TEST_INVOICE_SPECS[0], 1)
        self.assertEqual(Invoice.objects.filter(company=self.company).count(), 0)
