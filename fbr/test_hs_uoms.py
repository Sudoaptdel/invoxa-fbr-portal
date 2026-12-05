from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from fbr.exceptions import FBRAuthenticationError, FBRNetworkError
from fbr.models import HsCodeUom
from fbr.services import fetch_hs_uoms, get_hs_uoms

User = get_user_model()


class HsUomServiceTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="test@example.com",
            password="Password123!",
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Test Company PK",
            ntn="1234567-8",
            province="Punjab",
            address="123 Street",
            fbr_api_token="dummy-token-123",
            fbr_environment="sandbox",
        )

    @patch("fbr.services.get_json")
    def test_fetch_hs_uoms_success(self, mock_get_json):
        mock_get_json.return_value = (
            200,
            [
                {"uoM_ID": 77, "description": "Square Meter"},
                {"uoM_ID": 12, "description": "Meter"},
            ],
            '[{"uoM_ID": 77, "description": "Square Meter"}, {"uoM_ID": 12, "description": "Meter"}]',
        )

        results = fetch_hs_uoms("8471.3000", annexure_id=1, company=self.company)

        self.assertEqual(len(results), 2)
        self.assertEqual(results[0], {"uom_id": 77, "description": "Square Meter"})
        self.assertEqual(results[1], {"uom_id": 12, "description": "Meter"})
        mock_get_json.assert_called_once()

    @patch("fbr.services.get_json")
    def test_fetch_hs_uoms_handles_401(self, mock_get_json):
        mock_get_json.side_effect = FBRAuthenticationError("Unauthorized", code="401")

        results = fetch_hs_uoms("8471.3000", annexure_id=1, company=self.company)

        self.assertEqual(results, [])

    @patch("fbr.services.get_json")
    def test_fetch_hs_uoms_handles_network_error(self, mock_get_json):
        mock_get_json.side_effect = FBRNetworkError("Timeout", code="timeout")

        results = fetch_hs_uoms("8471.3000", annexure_id=1, company=self.company)

        self.assertEqual(results, [])

    @patch("fbr.services.fetch_hs_uoms")
    def test_get_hs_uoms_cache_miss_fetches_and_saves(self, mock_fetch):
        mock_fetch.return_value = [
            {"uom_id": 77, "description": "Square Meter"},
            {"uom_id": 12, "description": "Meter"},
        ]

        results = get_hs_uoms("8471.3000", annexure_id=1, company=self.company)

        self.assertEqual(len(results), 2)
        self.assertTrue(HsCodeUom.objects.filter(hs_code="8471.3000", annexure_id=1, uom_id=77).exists())
        mock_fetch.assert_called_once_with(hs_code="8471.3000", annexure_id=1, company=self.company)

    @patch("fbr.services.fetch_hs_uoms")
    def test_get_hs_uoms_cache_hit_prevents_api_call(self, mock_fetch):
        HsCodeUom.objects.create(
            hs_code="8471.3000",
            annexure_id=1,
            uom_id=77,
            description="Square Meter",
            last_synced_at=timezone.now(),
        )

        results = get_hs_uoms("8471.3000", annexure_id=1, company=self.company)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["description"], "Square Meter")
        mock_fetch.assert_not_called()

    @patch("fbr.services.fetch_hs_uoms")
    def test_get_hs_uoms_fallback_to_stale_cache_on_api_failure(self, mock_fetch):
        stale_time = timezone.now() - timezone.timedelta(days=10)
        HsCodeUom.objects.create(
            hs_code="8471.3000",
            annexure_id=1,
            uom_id=77,
            description="Square Meter",
            last_synced_at=stale_time,
        )
        mock_fetch.return_value = []  # API failed or returned empty

        results = get_hs_uoms("8471.3000", annexure_id=1, company=self.company)

        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["description"], "Square Meter")


class HsUomApiViewTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="apiuser@example.com",
            password="Password123!",
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="API Test Co",
            ntn="9999999-9",
            province="Punjab",
            address="456 Avenue",
            fbr_api_token="token-abc",
        )
        self.client.force_login(self.user)

    @patch("invoices.views.hs_uoms")
    def test_api_hs_uoms_endpoint(self, mock_hs_uoms):
        mock_hs_uoms.return_value = [
            {"id": "77", "description": "Square Meter"}
        ]
        url = reverse("invoices:api_hs_uoms") + "?hs_code=8471.3000&annexure_id=3"

        response = self.client.get(url)

        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertEqual(data["hs_code"], "8471.3000")
        self.assertEqual(data["annexure_id"], 3)
        self.assertTrue(data["available"])
        self.assertEqual(data["uoms"], [{"uom_id": 77, "description": "Square Meter"}])
        mock_hs_uoms.assert_called_once_with(self.company, "8471.3000")


class InvoiceItemFormHsUomTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            email="formuser@example.com",
            password="Password123!",
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Form Test Co",
            ntn="8888888-8",
            province="Punjab",
            address="789 Street",
        )
        HsCodeUom.objects.create(
            hs_code="8471.3000",
            annexure_id=1,
            uom_id=77,
            description="Meter",
            last_synced_at=timezone.now(),
        )

    @patch("invoices.forms.hs_uoms")
    def test_item_form_accepts_dynamic_hs_uom(self, mock_hs_uoms):
        from invoices.forms import InvoiceItemForm

        mock_hs_uoms.return_value = [{"id": "77", "description": "Meter"}]
        form_data = {
            "product_description": "Custom Cable",
            "hs_code": "8471.3000",
            "sale_type": "Goods",
            "uom": "Meter",
            "rate": "18",
            "quantity": "10.000",
            "unit_price": "50.00",
        }
        form = InvoiceItemForm(data=form_data, company=self.company)
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["uom"], "Meter")

    @patch("invoices.forms.hs_uoms")
    def test_item_form_rejects_invalid_uom(self, mock_hs_uoms):
        from invoices.forms import InvoiceItemForm

        mock_hs_uoms.return_value = [{"id": "77", "description": "Meter"}]
        form_data = {
            "product_description": "Custom Cable",
            "hs_code": "8471.3000",
            "sale_type": "Goods",
            "uom": "FakeUnknownUnit",
            "rate": "18",
            "quantity": "10.000",
            "unit_price": "50.00",
        }
        form = InvoiceItemForm(data=form_data, company=self.company)
        self.assertFalse(form.is_valid())
        self.assertIn("uom", form.errors)

