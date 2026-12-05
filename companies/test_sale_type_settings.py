from django.contrib.auth import get_user_model
from django.db import connection
from django.db.migrations.loader import MigrationLoader
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from invoices.sale_types import DEFAULT_SALE_TYPE, SALE_TYPES, enabled_sale_types


class SaleTypeSettingsTests(TestCase):
    def setUp(self):
        user_model = get_user_model()
        self.owner = user_model.objects.create_user(
            email="sale-types-owner@example.com",
            password="A-strong-password-123",
        )
        self.no_company_user = user_model.objects.create_user(
            email="sale-types-no-company@example.com",
            password="A-strong-password-123",
        )
        self.company = Company.objects.create(
            owner=self.owner,
            legal_name="Sale Type Co",
            ntn="7000991",
            address="1 Test Road",
            province="Punjab",
        )
        self.url = reverse("companies:sale_type_settings")

    def test_existing_and_new_companies_start_with_all_types_enabled(self):
        self.assertEqual(self.company.disabled_sale_types, [])
        self.assertEqual(enabled_sale_types(self.company), SALE_TYPES)
        self.assertEqual(
            Company._meta.get_field("disabled_sale_types").default, list
        )
        migrated_company = MigrationLoader(connection).project_state(
            [("companies", "0009_company_disabled_sale_types")]
        ).apps.get_model("companies", "Company")
        self.assertEqual(
            migrated_company._meta.get_field("disabled_sale_types").default, list
        )

        new_user = get_user_model().objects.create_user(
            email="sale-types-new@example.com",
            password="A-strong-password-123",
        )
        new_company = Company.objects.create(
            owner=new_user,
            legal_name="New Sale Type Co",
            ntn="7000992",
            address="2 Test Road",
            province="Punjab",
        )
        self.assertEqual(enabled_sale_types(new_company), SALE_TYPES)

    def test_owner_without_staff_access_can_change_company_settings(self):
        self.assertFalse(self.owner.is_staff)
        self.client.force_login(self.owner)
        response = self.client.post(
            self.url,
            {
                "enabled_sale_types": [
                    DEFAULT_SALE_TYPE.name,
                    "Services",
                    "Cotton ginners",
                ]
            },
        )
        self.assertRedirects(response, self.url)
        self.company.refresh_from_db()
        self.assertEqual(
            set(self.company.disabled_sale_types),
            {sale_type.name for sale_type in SALE_TYPES}
            - {DEFAULT_SALE_TYPE.name, "Services", "Cotton ginners"},
        )

    def test_user_without_invoice_settings_access_cannot_open_or_save(self):
        self.client.force_login(self.no_company_user)
        invoice_settings_url = reverse("companies:invoice_settings")
        self.assertEqual(self.client.get(invoice_settings_url).status_code, 404)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        self.assertEqual(
            self.client.post(
                self.url, {"enabled_sale_types": [DEFAULT_SALE_TYPE.name]}
            ).status_code,
            404,
        )

    def test_standard_rate_is_locked_and_cannot_be_disabled_by_post(self):
        self.company.disabled_sale_types = [DEFAULT_SALE_TYPE.name]
        self.company.save(update_fields=["disabled_sale_types"])
        self.assertIn(DEFAULT_SALE_TYPE, enabled_sale_types(self.company))
        self.company.disabled_sale_types = []
        self.company.save(update_fields=["disabled_sale_types"])

        self.client.force_login(self.owner)
        response = self.client.get(self.url)
        self.assertContains(response, 'value="Goods at standard rate (default)"')
        self.assertContains(response, 'checked disabled')
        rejected = self.client.post(
            self.url, {"enabled_sale_types": ["Services"]}
        )
        self.assertEqual(rejected.status_code, 200)
        self.company.refresh_from_db()
        self.assertEqual(self.company.disabled_sale_types, [])

    def test_settings_page_shows_scenarios_and_retailer_hint(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url)
        for value in ("SN001", "SN026", "SN028", "Goods as per SRO.297(|)/2023"):
            self.assertContains(response, value)
        self.assertContains(response, "retailer-registered sellers only")
