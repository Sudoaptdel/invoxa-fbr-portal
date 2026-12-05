from datetime import date
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.core.cache import cache
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from fbr.reference_data import sale_type_rates


class FBRReferenceDataTests(TestCase):
    def setUp(self):
        cache.clear()
        user = get_user_model().objects.create_user(
            email="reference@example.com", password="Password123!"
        )
        self.company = Company.objects.create(
            owner=user,
            legal_name="Reference Co",
            ntn="1234567",
            province="Punjab",
            address="Main Road",
            fbr_api_token="company-token",
        )

    @patch("fbr.reference_data.get_json")
    def test_sale_type_mapping_is_case_insensitive_and_cached(self, get_json_mock):
        get_json_mock.side_effect = [
            (
                200,
                [
                    {
                        "transactioN_TYPE_ID": 3,
                        "transactioN_DESC": "Goods at standard rate (default)",
                    }
                ],
                "",
            ),
            (200, [{"provinceCode": 7, "provinceName": "Punjab"}], ""),
            (
                200,
                [{"ratE_ID": 9, "ratE_DESC": "18%", "ratE_VALUE": 18}],
                "",
            ),
        ]

        first = sale_type_rates(
            self.company,
            "goods at standard rate (DEFAULT)",
            "Punjab",
            date(2026, 6, 4),
        )
        second = sale_type_rates(
            self.company,
            "Goods at standard rate (default)",
            "Punjab",
            date(2026, 6, 4),
        )

        self.assertEqual(first, [{"id": "9", "description": "18%", "value": "18"}])
        self.assertEqual(second, first)
        self.assertEqual(get_json_mock.call_count, 3)
        rate_call = get_json_mock.call_args_list[2]
        self.assertEqual(
            rate_call.args[0],
            "https://gw.fbr.gov.pk/pdi/v2/SaleTypeToRate",
        )
        self.assertEqual(
            rate_call.kwargs["params"],
            {
                "date": "04-Jun-2026",
                "transTypeId": 3,
                "originationSupplier": 7,
            },
        )
        self.assertEqual(rate_call.kwargs["token"], "company-token")

    @patch("fbr.reference_data.get_json")
    def test_unmatched_sale_type_falls_back_without_rate_request(self, get_json_mock):
        get_json_mock.return_value = (
            200,
            [{"transactioN_TYPE_ID": 3, "transactioN_DESC": "Other"}],
            "",
        )

        result = sale_type_rates(
            self.company, "Goods at standard rate (default)", "Punjab", date.today()
        )

        self.assertIsNone(result)
        get_json_mock.assert_called_once()

    @patch("fbr.reference_data.get_json", side_effect=TimeoutError("timed out"))
    def test_timeout_returns_manual_fallback(self, get_json_mock):
        result = sale_type_rates(
            self.company, "Goods at standard rate (default)", "Punjab", date.today()
        )
        self.assertIsNone(result)
        get_json_mock.assert_called_once()

    @patch("invoices.views.sale_type_rates", return_value=None)
    def test_reference_api_marks_lookup_failure_for_manual_fallback(self, rates_mock):
        self.client.force_login(self.company.owner)
        response = self.client.get(
            reverse("invoices:api_fbr_reference"),
            {
                "kind": "rate",
                "sale_type": "Goods at standard rate (default)",
                "date": "2026-06-04",
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"available": False, "items": []})
        rates_mock.assert_called_once()
