from datetime import date
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase, SimpleTestCase
from django.urls import reverse

from companies.models import Company
from fbr.exceptions import LocalValidationError
from fbr.friendly_errors import FRIENDLY_FBR_ERRORS, fbr_error_details
from fbr.payload_validator import validate_fbr_payload
from fbr.serializers import invoice_to_fbr_payload
from invoices.forms import InvoiceItemForm
from invoices.models import Invoice, InvoiceItem
from invoices.rate_calculations import (
    calculate_sales_tax,
    compute_third_schedule_line,
    parse_rate_description,
)


class RateParsingAndTaxTests(SimpleTestCase):
    def test_parses_all_supported_fbr_rate_descriptions(self):
        self.assertEqual(
            parse_rate_description("18%"),
            {"kind": "percentage", "percent": Decimal("18")},
        )
        self.assertEqual(
            parse_rate_description("Exempt"), {"kind": "exempt", "percent": Decimal("0")}
        )
        self.assertEqual(
            parse_rate_description("Rs.3"),
            {"kind": "fixed", "amount": Decimal("3")},
        )
        self.assertEqual(
            parse_rate_description("Rs.200"),
            {"kind": "fixed", "amount": Decimal("200")},
        )
        self.assertEqual(
            parse_rate_description("18% along with rupees 60 per kilogram"),
            {
                "kind": "compound",
                "percent": Decimal("18"),
                "per_kg": Decimal("60"),
            },
        )
        self.assertIsNone(parse_rate_description("per unit (special rate)"))

    def test_calculates_percentage_fixed_compound_and_exempt_taxes(self):
        def tax(rate, value, quantity):
            return calculate_sales_tax(
                rate_description=rate,
                value_excluding_tax=Decimal(value),
                quantity=Decimal(quantity),
            )

        self.assertEqual(tax("1.43%", "100", "1"), Decimal("1.43"))
        self.assertEqual(tax("Rs.3", "100", "12"), Decimal("36"))
        self.assertEqual(tax("Rs.200", "100", "123"), Decimal("24600"))
        self.assertEqual(
            tax("18% along with rupees 60 per kilogram", "100", "1"),
            Decimal("78"),
        )
        self.assertEqual(tax("Exempt", "100", "12"), Decimal("0"))

    def test_third_schedule_tax_exclusive_and_inclusive_retail_prices(self):
        tax_exclusive = compute_third_schedule_line(
            unit_selling_price_excl_tax=Decimal("12"),
            quantity=Decimal("100"),
            unit_retail_price=Decimal("10"),
            is_retail_price_tax_inclusive=False,
            tax_rate_percent=Decimal("18"),
            fed_payable=Decimal("0"),
            discount=Decimal("0"),
        )
        self.assertEqual(
            tax_exclusive["fixed_notified_value_or_retail_price"],
            Decimal("1000.00"),
        )
        self.assertEqual(tax_exclusive["sales_tax"], Decimal("180.00"))

        tax_inclusive = compute_third_schedule_line(
            unit_selling_price_excl_tax=Decimal("12"),
            quantity=Decimal("100"),
            unit_retail_price=Decimal("11.8"),
            is_retail_price_tax_inclusive=True,
            tax_rate_percent=Decimal("18"),
            fed_payable=Decimal("0"),
            discount=Decimal("0"),
        )
        self.assertEqual(
            tax_inclusive["fixed_notified_value_or_retail_price"],
            Decimal("1000.00"),
        )
        self.assertEqual(tax_inclusive["sales_tax"], Decimal("180.00"))

    def test_third_schedule_line_total_and_discount_do_not_change_retail_tax(self):
        arguments = {
            "quantity": Decimal("100"),
            "unit_retail_price": Decimal("10"),
            "is_retail_price_tax_inclusive": False,
            "tax_rate_percent": Decimal("18"),
            "fed_payable": Decimal("0"),
        }
        no_discount = compute_third_schedule_line(
            unit_selling_price_excl_tax=Decimal("12"),
            discount=Decimal("0"),
            **arguments,
        )
        discounted = compute_third_schedule_line(
            unit_selling_price_excl_tax=Decimal("12"),
            discount=Decimal("56.36"),
            **arguments,
        )
        changed_selling_price = compute_third_schedule_line(
            unit_selling_price_excl_tax=Decimal("20"),
            discount=Decimal("0"),
            **arguments,
        )
        self.assertEqual(
            no_discount["value_sales_excluding_tax"], Decimal("1200.00")
        )
        self.assertEqual(no_discount["sales_tax"], Decimal("180.00"))
        self.assertEqual(no_discount["total_values"], Decimal("1380.00"))
        self.assertEqual(
            discounted["fixed_notified_value_or_retail_price"],
            Decimal("1000.00"),
        )
        self.assertEqual(discounted["sales_tax"], Decimal("180.00"))
        self.assertEqual(discounted["total_values"], Decimal("1323.64"))
        self.assertNotEqual(
            changed_selling_price["value_sales_excluding_tax"],
            no_discount["value_sales_excluding_tax"],
        )
        self.assertEqual(
            changed_selling_price["sales_tax"], no_discount["sales_tax"]
        )


class InvoiceItemRateFormTests(TestCase):
    def setUp(self):
        user = get_user_model().objects.create_user(
            email="rate-form@example.com", password="Password123!"
        )
        self.company = Company.objects.create(
            owner=user,
            legal_name="Rate Form Co",
            ntn="1234567",
            province="Punjab",
            address="Main Road",
        )

    def form_data(self, **overrides):
        data = {
            "product_description": "Test item",
            "hs_code": "1234.5678",
            "sale_type": "Goods at standard rate (default)",
            "uom": "Numbers, pieces, units",
            "rate": "18%",
            "quantity": "1",
            "unit_price": "100",
        }
        data.update(overrides)
        return data

    def test_3rd_schedule_requires_per_unit_retail_price_and_computes_fields(self):
        missing = InvoiceItemForm(
            self.form_data(sale_type="3rd Schedule Goods")
        )
        self.assertFalse(missing.is_valid())
        self.assertIn("unit_retail_price", missing.errors)

        zero = InvoiceItemForm(
            self.form_data(
                sale_type="3rd Schedule Goods", unit_retail_price="0"
            )
        )
        self.assertFalse(zero.is_valid())
        self.assertIn("unit_retail_price", zero.errors)

        complete = InvoiceItemForm(
            self.form_data(
                sale_type="3rd Schedule Goods",
                quantity="100",
                unit_price="12",
                unit_retail_price="10",
                value_sales_excluding_tax="500",
                fixed_notified_value_or_retail_price="400",
                sales_tax="99",
                further_tax="10",
                extra_tax="10",
                total_values="1",
            )
        )
        self.assertTrue(complete.is_valid(), complete.errors)
        self.assertEqual(complete.cleaned_data["sales_tax"], Decimal("180.00"))
        self.assertEqual(
            complete.cleaned_data["value_sales_excluding_tax"], Decimal("1200.00")
        )
        self.assertEqual(
            complete.cleaned_data["fixed_notified_value_or_retail_price"],
            Decimal("1000.00"),
        )
        self.assertEqual(complete.cleaned_data["total_values"], Decimal("1380.00"))
        self.assertFalse(complete.cleaned_data["is_retail_price_tax_inclusive"])

        inclusive = InvoiceItemForm(
            self.form_data(
                sale_type="3rd Schedule Goods",
                quantity="100",
                unit_price="12",
                unit_retail_price="11.8",
                is_retail_price_tax_inclusive="on",
            )
        )
        self.assertTrue(inclusive.is_valid(), inclusive.errors)
        self.assertEqual(
            inclusive.cleaned_data["fixed_notified_value_or_retail_price"],
            Decimal("1000.00"),
        )
        self.assertEqual(inclusive.cleaned_data["sales_tax"], Decimal("180.00"))

    def test_reduced_rate_does_not_use_or_require_retail_price(self):
        form = InvoiceItemForm(
            self.form_data(
                sale_type="Goods at Reduced Rate",
                fixed_notified_value_or_retail_price="100",
            )
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["sales_tax"], Decimal("18"))
        self.assertEqual(form.cleaned_data["fixed_notified_value_or_retail_price"], 0)
        self.assertEqual(form.cleaned_data["unit_retail_price"], Decimal("0"))

    def test_optional_retail_price_accepts_zero_and_preserves_entered_values(self):
        sale_types = (
            "Goods at standard rate (default)",
            "Goods at Reduced Rate",
            "Exempt goods",
            "Goods at zero-rate",
            "Cotton ginners",
            "Services",
        )
        for sale_type in sale_types:
            with self.subTest(sale_type=sale_type):
                for raw_value in ("", "0", None):
                    data = self.form_data(sale_type=sale_type)
                    if raw_value is None:
                        data.pop("unit_retail_price", None)
                    else:
                        data["unit_retail_price"] = raw_value
                    optional = InvoiceItemForm(
                        data,
                        buyer_registration_type=(
                            "Registered" if sale_type == "Cotton ginners" else ""
                        ),
                    )
                    self.assertTrue(optional.is_valid(), optional.errors)
                    self.assertEqual(
                        optional.cleaned_data["unit_retail_price"], Decimal("0")
                    )

                entered = InvoiceItemForm(
                    self.form_data(
                        sale_type=sale_type, unit_retail_price="12.345678"
                    ),
                    buyer_registration_type=(
                        "Registered" if sale_type == "Cotton ginners" else ""
                    ),
                )
                self.assertTrue(entered.is_valid(), entered.errors)
                self.assertEqual(
                    entered.cleaned_data["unit_retail_price"], Decimal("12.345678")
                )
                self.assertEqual(
                    entered.cleaned_data["fixed_notified_value_or_retail_price"],
                    Decimal("12.345678"),
                )

    def test_optional_retail_price_reaches_non_third_schedule_payload_as_number(self):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_date=date.today(),
            buyer_business_name="Buyer",
            buyer_registration_type="Unregistered",
            buyer_province="Punjab",
            buyer_address="Buyer Road",
        )
        form = InvoiceItemForm(
            self.form_data(
                sale_type="Cotton ginners", unit_retail_price="12.345678"
            ),
            buyer_registration_type="Registered",
        )
        self.assertTrue(form.is_valid(), form.errors)
        item = form.save(commit=False)
        item.invoice = invoice
        item.calculate_values()
        item.save()

        payload_value = invoice_to_fbr_payload(invoice)["items"][0][
            "fixedNotifiedValueOrRetailPrice"
        ]
        self.assertEqual(payload_value, Decimal("12.345678"))
        self.assertIsInstance(payload_value, Decimal)

    def test_requested_non_third_schedule_types_build_valid_zero_price_payloads(self):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_date=date.today(),
            buyer_ntn_cnic="1234567890123",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Buyer Road",
        )
        sale_types = (
            "Goods at standard rate (default)",
            "Goods at Reduced Rate",
            "Exempt goods",
            "Goods at zero-rate",
            "Cotton ginners",
            "Services",
        )
        for sale_type in sale_types:
            with self.subTest(sale_type=sale_type):
                form = InvoiceItemForm(
                    self.form_data(sale_type=sale_type, unit_retail_price=""),
                    buyer_registration_type="Registered",
                )
                self.assertTrue(form.is_valid(), form.errors)
                item = form.save(commit=False)
                item.invoice = invoice
                item.calculate_values()
                item.save()

        payload = invoice_to_fbr_payload(invoice)
        errors, _warnings = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])
        for line in payload["items"]:
            value = line["fixedNotifiedValueOrRetailPrice"]
            self.assertEqual(value, Decimal("0"))
            self.assertIsInstance(value, Decimal)

    def test_reduced_rate_editor_hides_third_schedule_retail_controls(self):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_date=date.today(),
            buyer_business_name="Buyer",
            buyer_registration_type="Unregistered",
            buyer_province="Punjab",
            buyer_address="Buyer Road",
        )
        InvoiceItem.objects.create(
            invoice=invoice,
            product_description="Reduced rate item",
            hs_code="1234.5678",
            sale_type="Goods at Reduced Rate",
            uom="Numbers, pieces, units",
            rate="18%",
            quantity=Decimal("1"),
            unit_price=Decimal("100"),
        )
        self.client.force_login(self.company.owner)
        response = self.client.get(reverse("invoices:edit", args=[invoice.pk]))
        self.assertContains(response, 'data-third-schedule-retail-row hidden')

    def test_third_schedule_payload_uses_shared_calculation_and_empty_extra_tax(self):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_date=date.today(),
            buyer_business_name="Buyer",
            buyer_registration_type="Unregistered",
            buyer_province="Punjab",
            buyer_address="Buyer Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Third schedule item",
            hs_code="1234.5678",
            sale_type="3rd Schedule Goods",
            uom="Numbers, pieces, units",
            rate="18%",
            quantity=Decimal("100"),
            unit_price=Decimal("12"),
            unit_retail_price=Decimal("10"),
        )
        item.calculate_values()
        item.save()

        payload = invoice_to_fbr_payload(invoice)
        line = payload["items"][0]
        self.assertEqual(line["valueSalesExcludingST"], Decimal("1200.00"))
        self.assertEqual(
            line["fixedNotifiedValueOrRetailPrice"], Decimal("1000.00")
        )
        self.assertEqual(line["salesTaxApplicable"], Decimal("180.00"))
        self.assertEqual(line["totalValues"], Decimal("1380.00"))
        self.assertEqual(line["furtherTax"], Decimal("0"))
        self.assertEqual(line["extraTax"], "")
        errors, _warnings = validate_fbr_payload(payload, environment="sandbox")
        self.assertEqual(errors, [])

    def test_unknown_rate_requires_manual_tax_and_preserves_it(self):
        missing = InvoiceItemForm(self.form_data(rate="Rs. 4 per 40 units"))
        self.assertFalse(missing.is_valid())
        self.assertIn("sales_tax", missing.errors)

        manual = InvoiceItemForm(
            self.form_data(rate="Rs. 4 per 40 units", sales_tax="7.5")
        )
        self.assertTrue(manual.is_valid(), manual.errors)
        self.assertEqual(manual.cleaned_data["sales_tax"], Decimal("7.5"))

    def test_cotton_ginners_registration_and_withholding_rules(self):
        base = self.form_data(
            sale_type="Cotton ginners",
            sales_tax_withheld_at_source="18",
        )
        unregistered = InvoiceItemForm(
            base, buyer_registration_type="Unregistered"
        )
        self.assertFalse(unregistered.is_valid())
        self.assertIn("__all__", unregistered.errors)

        valid = InvoiceItemForm(base, buyer_registration_type="Registered")
        self.assertTrue(valid.is_valid(), valid.errors)

        mismatch = InvoiceItemForm(
            self.form_data(
                sale_type="Cotton ginners",
                sales_tax_withheld_at_source="3",
            ),
            buyer_registration_type="Registered",
        )
        self.assertFalse(mismatch.is_valid())
        self.assertIn("sales_tax_withheld_at_source", mismatch.errors)

    @patch("invoices.forms.hs_uoms", return_value=[{"id": "1", "description": "KG"}])
    def test_man_uom_is_validated_as_outgoing_kg(self, hs_uoms_mock):
        form = InvoiceItemForm(
            self.form_data(uom="man", quantity="2", kg_per_man="40"),
            company=self.company,
        )
        self.assertTrue(form.is_valid(), form.errors)
        item = form.save(commit=False)
        item.calculate_values()
        self.assertEqual(item.fbr_quantity_and_uom(), (Decimal("80"), "KG"))
        hs_uoms_mock.assert_called_once_with(
            self.company, "1234.5678", cache_only=True
        )

    @patch("invoices.forms.hs_uoms", return_value=[{"id": "1", "description": "KG"}])
    def test_fixed_rate_uses_converted_man_quantity(self, _hs_uoms_mock):
        form = InvoiceItemForm(
            self.form_data(
                rate="Rs.200",
                uom="man",
                quantity="2",
                kg_per_man="40",
            ),
            company=self.company,
        )
        self.assertTrue(form.is_valid(), form.errors)
        item = form.save(commit=False)
        item.calculate_values()
        self.assertEqual(item.sales_tax, Decimal("16000"))


class FriendlyFbrErrorTests(SimpleTestCase):
    def test_all_required_codes_have_friendly_and_expandable_raw_details(self):
        self.assertEqual(
            set(FRIENDLY_FBR_ERRORS),
            {
                "0007", "0013", "0162", "0050", "0052", "0056", "0093",
                "0091", "0163", "0100", "0101", "0102", "0164",
            },
        )
        details = fbr_error_details("0164", "Raw FBR response")
        self.assertEqual(details["friendly"], "Only KWH is allowed for this HS code.")
        self.assertEqual(details["code"], "0164")
        self.assertEqual(details["message"], "Raw FBR response")
        self.assertEqual(
            fbr_error_details("0091", "Raw")["friendly"],
            "Extra tax must be empty for this sale type.",
        )
        self.assertEqual(
            fbr_error_details("0102", "Raw")["friendly"],
            "Tax must be calculated from the retail price.",
        )


class FriendlyFbrErrorViewTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="friendly-error@example.com", password="Password123!"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Friendly Error Co",
            ntn="1234567",
            province="Punjab",
            address="Main Road",
        )
        self.invoice = Invoice.objects.create(
            company=self.company,
            invoice_date=date.today(),
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Buyer Road",
        )
        self.client.force_login(self.user)

    @patch(
        "invoices.views.validate_invoice",
        side_effect=LocalValidationError(
            ["FBR raw response"], code="0164", message="FBR raw response"
        ),
    )
    def test_single_invoice_error_shows_friendly_line_and_expandable_raw_detail(
        self, _validate_mock
    ):
        response = self.client.post(
            reverse("invoices:validate", args=[self.invoice.pk]),
            follow=True,
        )
        self.assertContains(response, "Only KWH is allowed for this HS code.")
        self.assertContains(response, "FBR detail (0164)")
        self.assertContains(response, "FBR raw response")
