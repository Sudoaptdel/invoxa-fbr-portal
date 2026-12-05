import re
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from invoices.forms import InvoiceItemForm
from invoices.models import Invoice, InvoiceItem
from invoices.sale_types import DEFAULT_SALE_TYPE, SALE_TYPES


class SaleTypePickerTests(TestCase):
    def setUp(self):
        self.owner = get_user_model().objects.create_user(
            email="invoice-sale-types@example.com",
            password="A-strong-password-123",
        )
        self.company = Company.objects.create(
            owner=self.owner,
            legal_name="Invoice Sale Type Co",
            ntn="7000993",
            address="3 Test Road",
            province="Punjab",
        )

    def test_create_picker_contains_each_enabled_type_once_and_defaults_standard(self):
        self.company.disabled_sale_types = ["Ship breaking"]
        self.company.save(update_fields=["disabled_sale_types"])
        self.client.force_login(self.owner)
        response = self.client.get(reverse("invoices:create"))
        content = response.content.decode()

        self.assertContains(response, f'value="{DEFAULT_SALE_TYPE.name}" selected')
        self.assertNotIn('value="Ship breaking"', content)
        dropdown = re.search(
            r'<select[^>]+name="items-0-sale_type"[^>]*>(.*?)</select>',
            content,
            re.DOTALL,
        )
        self.assertIsNotNone(dropdown)
        self.assertEqual(
            dropdown.group(1).count('value="Goods at standard rate (default)"'), 1
        )
        for sale_type in SALE_TYPES:
            if sale_type.name != "Ship breaking":
                self.assertEqual(
                    dropdown.group(1).count(f'value="{sale_type.name}"'), 1
                )

    def test_disabled_sale_type_remains_selectable_and_valid_when_editing_existing_item(self):
        sale_type = "Ship breaking"
        self.company.disabled_sale_types = [sale_type]
        self.company.save(update_fields=["disabled_sale_types"])
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="DISABLED-SALE-TYPE",
            invoice_date=date.today(),
            buyer_ntn_cnic="1234567",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Address",
        )
        item = InvoiceItem.objects.create(
            invoice=invoice,
            product_description="Existing item",
            hs_code="8471.3000",
            sale_type=sale_type,
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal("1"),
            unit_price=Decimal("100"),
        )
        self.assertTrue(item.sale_type_disabled_at_upload is False)
        self.client.force_login(self.owner)
        edit_response = self.client.get(reverse("invoices:edit", args=[invoice.pk]))
        self.assertContains(edit_response, f"{sale_type} (disabled in settings)")

        data = {
            "product_description": "Existing item",
            "hs_code": "8471.3000",
            "sale_type": sale_type,
            "uom": "Numbers, pieces, units",
            "rate": "18",
            "quantity": "1",
            "unit_price": "100",
        }
        with mock.patch("invoices.forms.hs_uoms", return_value=[]):
            form = InvoiceItemForm(data, instance=item, company=self.company)
            self.assertIn(
                (sale_type, f"{sale_type} (disabled in settings)"),
                form.fields["sale_type"].choices,
            )
            self.assertTrue(form.is_valid(), form.errors)
            new_item_form = InvoiceItemForm(data, company=self.company)
            self.assertFalse(new_item_form.is_valid())
            self.assertIn("sale_type", new_item_form.errors)

    def test_legacy_goods_alias_remains_valid_without_appearing_in_picker(self):
        data = {
            "product_description": "Legacy standard-rate item",
            "hs_code": "8471.3000",
            "sale_type": "Goods",
            "uom": "Numbers, pieces, units",
            "rate": "18",
            "quantity": "1",
            "unit_price": "100",
        }
        with mock.patch("invoices.forms.hs_uoms", return_value=[]):
            form = InvoiceItemForm(data)
        self.assertNotIn(
            ("Goods", "Goods"), form.fields["sale_type"].choices
        )
        self.assertTrue(form.is_valid(), form.errors)
