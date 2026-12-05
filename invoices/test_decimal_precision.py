"""Six-decimal precision on invoice amounts and quantities.

A client needs figures such as 12.123456, so the invoice model, forms and
calculations keep up to six decimal places instead of rounding every amount to
paisa. Three invariants matter:

1. Nothing the user typed within the six stored places is rounded away on the
   way in (model), on the way through the form, or on the way out to the
   detail/list pages and the edit form. The PDF is the one deliberate
   exception: it prints every number at two decimals for readability
   (display only — stored values and payloads keep the full precision).
2. The FBR wire keeps the precision the API accepts - two decimals for money,
   three for quantity - and the payload still adds up, so the local
   pre-validation gate never raises a false inconsistency on a valid invoice.
3. Existing two-decimal invoices are untouched: values, display ("100.00") and
   payloads stay exactly as they were.
"""

import re
import unittest
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.db import connection
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from fbr.payload_validator import validate_fbr_payload
from fbr.serializers import invoice_to_fbr_payload
from invoices.models import Invoice, InvoiceItem, format_decimal
from invoices.pdf import _amount, build_invoice_pdf
from invoices.templatetags.invoice_format import invoice_amount

from .test_strn_pdf import _PDFTOTEXT, _pdf_text


class FormattingHelperTests(SimpleTestCase):
    """format_decimal is shared by the templates and the edit form. The PDF
    has its own two-decimal helper (_amount/_num): the printout deliberately
    shows paisa only while the screens keep every entered decimal."""

    def test_stale_trailing_zeros_from_the_column_are_trimmed(self):
        # SQLite reads a DecimalField back at the column's six places.
        self.assertEqual(format_decimal(Decimal("100.000000")), "100.00")
        self.assertEqual(format_decimal(Decimal("2.000000")), "2.00")

    def test_entered_decimals_survive_without_rounding(self):
        self.assertEqual(format_decimal(Decimal("12.123456")), "12.123456")
        self.assertEqual(format_decimal(Decimal("12.123400")), "12.1234")
        self.assertEqual(format_decimal(Decimal("0.000001")), "0.000001")
        self.assertEqual(format_decimal(Decimal("0.12")), "0.12")

    def test_two_decimals_are_the_floor_never_the_ceiling(self):
        self.assertEqual(format_decimal(Decimal("1")), "1.00")
        self.assertEqual(format_decimal(Decimal("0.1")), "0.10")

    def test_grouping_is_on_for_display_and_off_for_number_inputs(self):
        self.assertEqual(format_decimal(Decimal("1234567.123456")), "1,234,567.123456")
        self.assertEqual(
            format_decimal(Decimal("1234567.123456"), grouping=False),
            "1234567.123456",
        )

    def test_non_numbers_and_floats_are_handled_safely(self):
        self.assertEqual(format_decimal(None), "")
        self.assertEqual(format_decimal(""), "")
        # A float is routed through str() so no binary artefacts appear.
        self.assertEqual(format_decimal(12.5), "12.50")
        self.assertEqual(format_decimal("Exempt"), "Exempt")

    def test_template_filter_delegates_to_it_and_pdf_has_its_own_helper(self):
        self.assertEqual(invoice_amount(Decimal("12.123456")), "12.123456")
        self.assertEqual(invoice_amount(Decimal("100.000000")), "100.00")
        # The PDF prints two decimals even when the stored value has six.
        self.assertEqual(_amount(Decimal("12.123456")), "12.12")
        self.assertEqual(_amount(Decimal("100.00")), "100.00")


class PdfTwoDecimalFormattingTests(SimpleTestCase):
    """The PDF's shared display helper: exactly 2 decimals, ROUND_HALF_UP,
    thousands separators. Pure formatting — nothing is stored or rounded."""

    def test_sample_invoice_figures_from_the_report(self):
        self.assertEqual(_amount(Decimal("31620.000000")), "31,620.00")
        self.assertEqual(_amount(Decimal("15672757.4615")), "15,672,757.46")
        self.assertEqual(_amount(Decimal("2821096.34307")), "2,821,096.34")
        self.assertEqual(_amount(Decimal("18493854.80457")), "18,493,854.80")

    def test_half_ulp_ties_round_up(self):
        # ROUND_HALF_UP, not banker's rounding and never a float: 2.125 and
        # 2.675 both go up (float formatting would render 2.675 as "2.67").
        self.assertEqual(_amount(Decimal("2.125")), "2.13")
        self.assertEqual(_amount(Decimal("2.675")), "2.68")
        self.assertEqual(_amount(Decimal("0.005")), "0.01")
        self.assertEqual(_amount(Decimal("-0.005")), "-0.01")

    def test_zero_and_whole_numbers_still_show_two_places(self):
        self.assertEqual(_amount(Decimal("0")), "0.00")
        self.assertEqual(_amount(Decimal("40.000000")), "40.00")
        self.assertEqual(_amount(Decimal("1")), "1.00")

    def test_large_values_group_correctly(self):
        self.assertEqual(
            _amount(Decimal("1234567890.126789")), "1,234,567,890.13"
        )
        self.assertEqual(_amount(Decimal("999999.995")), "1,000,000.00")

    def test_no_number_ever_prints_more_than_two_decimals(self):
        for value in ("12.123456", "0.000001", "31620.0", "99.999999"):
            with self.subTest(value=value):
                text = _amount(Decimal(value))
                self.assertRegex(text, r"^-?[\d,]+\.\d{2}$")


class SixDecimalModelTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="precision@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Precision Traders",
            ntn="3344556",
            address="1 Main Street",
            province="Punjab",
            fbr_environment="sandbox",
            fbr_api_token="dummy-sandbox-token",
        )

    def make_invoice(self, ref):
        return Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=date(2026, 10, 1),
            buyer_ntn_cnic="11223344",
            buyer_business_name="Buyer Shop",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Buyer Street",
            scenario_id="SN001",
        )

    def make_item(self, ref, quantity, unit_price, **overrides):
        invoice = self.make_invoice(ref)
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal(quantity),
            unit_price=Decimal(unit_price),
        )
        for field, value in overrides.items():
            setattr(item, field, Decimal(value))
        item.calculate_values()
        item.save()
        return item

    def make_item_for(self, invoice, unit_price, quantity="1.000000"):
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal(quantity),
            unit_price=Decimal(unit_price),
        )
        item.calculate_values()
        item.save()
        return item

    def test_six_places_round_trip_through_the_database(self):
        item = self.make_item("PREC-RT", "12.123456", "3.000001")
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("12.123456"))
        self.assertEqual(item.unit_price, Decimal("3.000001"))

    def test_calculated_amounts_keep_six_places_instead_of_paisa(self):
        item = self.make_item("PREC-CALC", "3.001234", "12.123456")
        item.refresh_from_db()
        # 3.001234 x 12.123456 = 36.385328344704 -> six places, not 36.39
        self.assertEqual(item.value_sales_excluding_tax, Decimal("36.385328"))
        # 18% of that = 6.54935904 -> six places, not 6.55
        self.assertEqual(item.sales_tax, Decimal("6.549359"))
        self.assertEqual(item.total_values, Decimal("42.934687"))

    def test_fractional_tax_is_not_truncated_to_two_places(self):
        item = self.make_item("PREC-TAX", "1.000000", "100.000000")
        item.refresh_from_db()
        self.assertEqual(item.sales_tax, Decimal("18.000000"))

    def test_deductions_keep_their_precision_in_the_total(self):
        item = self.make_item(
            "PREC-DISC", "1.000000", "100.000000", discount="0.123456"
        )
        item.refresh_from_db()
        # 100 + 18 - 0.123456
        self.assertEqual(item.total_values, Decimal("117.876544"))

    def test_large_amounts_still_fit_after_widening_the_columns(self):
        # 14 integer digits still fit (the columns now hold max_digits=20).
        # Note: SQLite rounds a Decimal read-back beyond 15 significant digits
        # (django.db.backends.sqlite3 operations uses a prec=15 context), which
        # is pre-existing behaviour and unrelated to the widened columns; the
        # PostgreSQL production database stores all of them exactly.
        item = self.make_item("PREC-BIG", "1.000000", "12345678.123456")
        item.refresh_from_db()
        self.assertEqual(item.unit_price, Decimal("12345678.123456"))
        self.assertEqual(item.value_sales_excluding_tax, Decimal("12345678.123456"))

    def test_invoice_totals_accumulate_without_early_rounding(self):
        invoice = self.make_invoice("PREC-TOT")
        for price in ("12.123456", "12.123456", "12.123456"):
            self.make_item_for(invoice, price)
        invoice.recalculate_totals()
        invoice.save()
        invoice.refresh_from_db()
        self.assertEqual(invoice.subtotal, Decimal("36.370368"))
        self.assertEqual(invoice.sales_tax_total, Decimal("6.546666"))
        self.assertEqual(invoice.grand_total, Decimal("42.917034"))

    def test_legacy_two_decimal_invoices_are_unchanged(self):
        invoice = self.make_invoice("PREC-LEGACY")
        item = self.make_item_for(invoice, "100.00")
        invoice.recalculate_totals()
        invoice.save()
        invoice.refresh_from_db()
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("1.000000"))
        self.assertEqual(item.value_sales_excluding_tax, Decimal("100.00"))
        self.assertEqual(item.sales_tax, Decimal("18.00"))
        self.assertEqual(item.total_values, Decimal("118.00"))
        self.assertEqual(invoice.grand_total, Decimal("118.00"))
        self.assertEqual(format_decimal(invoice.grand_total), "118.00")

    def test_post_fee_column_is_left_alone(self):
        field = Invoice._meta.get_field("post_fee_amount")
        self.assertEqual(field.decimal_places, 2)
        self.assertEqual(field.max_digits, 16)


class SixDecimalFormTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="precision-form@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Precision Form Traders",
            ntn="4455667",
            address="2 Main Street",
            province="Punjab",
            fbr_environment="sandbox",
            fbr_api_token="dummy-sandbox-token",
        )

    def payload(self, **overrides):
        data = {
            "invoice_ref_no": "FORM-PREC-1",
            "invoice_date": timezone.localdate().isoformat(),
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": "11223344",
            "buyer_business_name": "Buyer",
            "buyer_registration_type": "Registered",
            "buyer_province": "Punjab",
            "buyer_address": "Road",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-product_description": "Widget",
            "items-0-hs_code": "8471.3000",
            "items-0-sale_type": "Goods",
            "items-0-uom": "Numbers, pieces, units",
            "items-0-rate": "18",
            "items-0-quantity": "3.001234",
            "items-0-unit_price": "12.123456",
            "items-0-further_tax": "0",
            "items-0-extra_tax": "0",
            "items-0-fed_payable": "0",
            "items-0-discount": "0.123456",
        }
        data.update(overrides)
        return data

    def test_create_page_number_inputs_accept_six_decimals(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        html = response.content.decode()
        # Django derives step from the field's decimal_places; a step of 0.01
        # would make the browser's checkValidity() gate block the submission.
        for field in (
            "quantity",
            "unit_price",
            "discount",
            "further_tax",
            "extra_tax",
            "fed_payable",
            "sales_tax_withheld_at_source",
            "fixed_notified_value_or_retail_price",
        ):
            with self.subTest(field=field):
                self.assertRegex(
                    html, rf'name="items-0-{field}"[^>]*step="0\.000001"'
                )
        self.assertNotIn('step="0.01"', html)
        # The per-line "Kg per man" input is the one deliberate exception: it is
        # a 3-decimal field by design, so its own step is 0.001. Any OTHER tag
        # with that step would mean a 6-decimal money/quantity field lost its
        # precision and the browser's checkValidity() would gate the submit.
        for tag in re.findall(r'<input[^>]*step="0\.001"[^>]*>', html):
            self.assertRegex(tag, r'name="items-[^"]*-kg_per_man"')

    def test_item_form_cleaned_data_keeps_six_places(self):
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(
            data={
                "product_description": "Widget",
                "hs_code": "8471.3000",
                "sale_type": "Goods",
                "uom": "Numbers, pieces, units",
                "rate": "18",
                "quantity": "12.123456",
                "unit_price": "0.000001",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["quantity"], Decimal("12.123456"))
        self.assertEqual(form.cleaned_data["unit_price"], Decimal("0.000001"))

    def test_seventh_decimal_is_rejected_by_the_validator(self):
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(
            data={
                "product_description": "Widget",
                "hs_code": "8471.3000",
                "sale_type": "Goods",
                "uom": "Numbers, pieces, units",
                "rate": "18",
                "quantity": "12.1234567",
                "unit_price": "100",
            }
        )
        self.assertFalse(form.is_valid())
        self.assertIn("quantity", form.errors)

    def test_full_submission_stores_six_decimal_results(self):
        self.client.force_login(self.user)
        response = self.client.post(reverse("invoices:create"), self.payload())
        self.assertEqual(response.status_code, 302, response.content)
        invoice = Invoice.objects.get(invoice_ref_no="FORM-PREC-1")
        item = invoice.items.get()
        self.assertEqual(item.quantity, Decimal("3.001234"))
        self.assertEqual(item.unit_price, Decimal("12.123456"))
        self.assertEqual(item.value_sales_excluding_tax, Decimal("36.385328"))
        self.assertEqual(item.total_values, Decimal("42.811231"))
        self.assertEqual(invoice.grand_total, Decimal("42.811231"))

    def test_edit_form_shows_stored_decimals_without_stale_zeros(self):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="FORM-PREC-2",
            invoice_date=date(2026, 10, 1),
            buyer_ntn_cnic="11223344",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        InvoiceItem.objects.create(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal("12.123456"),
            unit_price=Decimal("100.00"),
            value_sales_excluding_tax=Decimal("1212.3456"),
            sales_tax=Decimal("218.222208"),
            total_values=Decimal("1430.567808"),
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:edit", args=[invoice.pk]))
        self.assertContains(response, 'value="12.123456"')
        # A whole-rupee amount stored at six places must not read back as
        # "100.000000" in the input.
        self.assertContains(response, 'value="100.00"')
        self.assertNotContains(response, 'value="100.000000"')


class FbrWirePrecisionTests(TestCase):
    """The API keeps its own limits: 2 decimals for money, 3 for quantity."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="precision-fbr@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Precision FBR Traders",
            ntn="5566778",
            address="3 Main Street",
            province="Punjab",
            fbr_environment="sandbox",
            fbr_api_token="dummy-sandbox-token",
        )

    def build(self, ref, quantity, unit_price, **overrides):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=date(2026, 10, 1),
            buyer_ntn_cnic="11223344",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            scenario_id="SN001",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal(quantity),
            unit_price=Decimal(unit_price),
        )
        for field, value in overrides.items():
            setattr(item, field, Decimal(value))
        item.calculate_values()
        item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    def test_money_is_rounded_to_two_decimals_and_quantity_to_three(self):
        invoice = self.build("WIRE-1", "12.123456", "10.000000")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(entry["quantity"], Decimal("12.123"))
        self.assertEqual(entry["valueSalesExcludingST"], Decimal("121.23"))
        self.assertEqual(entry["salesTaxApplicable"], Decimal("21.82"))
        self.assertEqual(entry["discount"], Decimal("0.00"))

    def test_six_decimal_discount_reaches_the_wire_at_two(self):
        invoice = self.build("WIRE-2", "1", "100.00", discount="0.123456")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(entry["discount"], Decimal("0.12"))

    def test_payload_never_sends_the_stored_six_places(self):
        invoice = self.build("WIRE-3", "3.001234", "12.123456", discount="0.123456")
        payload = invoice_to_fbr_payload(invoice)
        for entry in payload["items"]:
            for key, value in entry.items():
                if key == "quantity":
                    self.assertLessEqual(-value.as_tuple().exponent, 3)
                elif isinstance(value, Decimal):
                    self.assertLessEqual(-value.as_tuple().exponent, 2)

    def test_total_values_is_the_sum_of_the_rounded_wire_parts(self):
        invoice = self.build("WIRE-4", "3.001234", "12.123456", discount="0.123456")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        expected = (
            entry["valueSalesExcludingST"]
            + entry["salesTaxApplicable"]
            + entry["furtherTax"]
            + entry["extraTax"]
            + entry["fedPayable"]
            - entry["discount"]
            - entry["salesTaxWithheldAtSource"]
        )
        self.assertEqual(entry["totalValues"], expected)

    def test_fractional_cent_invoice_still_passes_the_local_gate(self):
        # Several components each carry a sub-paisa remainder at six places.
        # Rounding the stored total separately would send 118.02 while the
        # rounded parts add up to 118.00 - a two-paisa gap the local gate
        # treats as an inconsistency (an error in sandbox). Deriving the wire
        # total from the rounded parts keeps the payload self-consistent.
        invoice = self.build(
            "WIRE-5",
            "1",
            "100.004999",
            further_tax="0.004999",
            extra_tax="0.004999",
            fed_payable="0.004999",
        )
        item = invoice.items.get()
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(item.total_values, Decimal("118.020896"))
        self.assertEqual(
            item.total_values.quantize(Decimal("0.01")), Decimal("118.02")
        )
        self.assertEqual(entry["totalValues"], Decimal("118.00"))
        errors, warnings = validate_fbr_payload(
            invoice_to_fbr_payload(invoice), environment="sandbox"
        )
        self.assertEqual(
            [line for line in errors + warnings if "totalValues" in line], []
        )

    def test_legacy_payload_is_byte_for_byte_unchanged(self):
        invoice = self.build("WIRE-6", "2", "100.00")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(entry["quantity"], Decimal("2.000"))
        self.assertEqual(entry["valueSalesExcludingST"], Decimal("200.00"))
        self.assertEqual(entry["salesTaxApplicable"], Decimal("36.00"))
        self.assertEqual(entry["totalValues"], Decimal("236.00"))


class DisplayTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="precision-view@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Precision View Traders",
            ntn="6677889",
            address="4 Main Street",
            province="Punjab",
            fbr_environment="sandbox",
            fbr_api_token="dummy-sandbox-token",
        )
        self.invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="VIEW-1",
            invoice_date=date(2026, 10, 1),
            buyer_ntn_cnic="11223344",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            scenario_id="SN001",
        )
        item = InvoiceItem(
            invoice=self.invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal("12.123456"),
            unit_price=Decimal("10.000000"),
        )
        item.calculate_values()
        item.save()
        self.invoice.recalculate_totals()
        self.invoice.save()
        self.invoice.refresh_from_db()

    def test_detail_page_shows_the_entered_decimals(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:detail", args=[self.invoice.pk]))
        self.assertContains(response, "12.123456")
        self.assertContains(response, "121.23456")  # subtotal, not 121.23

    def test_list_page_shows_the_grand_total_at_full_precision(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:list"))
        self.assertContains(response, "143.056781")

    def test_two_decimal_invoice_still_displays_two_decimals(self):
        legacy = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="VIEW-LEGACY",
            invoice_date=date(2026, 10, 1),
            buyer_ntn_cnic="11223344",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            scenario_id="SN001",
        )
        item = InvoiceItem(
            invoice=legacy,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal("2.000"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        legacy.recalculate_totals()
        legacy.save()
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:detail", args=[legacy.pk]))
        self.assertContains(response, "PKR 200.00")
        self.assertContains(response, "PKR 236.00")
        self.assertNotContains(response, "236.000000")

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_pdf_prints_amounts_at_two_decimals(self):
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        # Display-only rounding: qty, value, tax and total print at 2 places.
        self.assertIn("12.12", text)
        self.assertIn("121.23", text)
        self.assertIn("21.82", text)
        self.assertIn("143.06", text)
        # The raw six-decimal figures no longer appear on the printout.
        self.assertNotIn("12.123456", text)
        self.assertNotIn("121.23456", text)
        self.assertNotIn("143.056781", text)

    def test_pdf_rendering_leaves_stored_values_and_payload_unchanged(self):
        # The rounding is display-only: rendering the PDF must not touch the
        # database, and the FBR payload keeps the exact stored figures.
        import json

        item_before = {f.name: getattr(self.invoice.items.get(), f.name)
                       for f in self.invoice.items.get()._meta.fields}
        invoice_before = {f.name: getattr(self.invoice, f.name)
                          for f in self.invoice._meta.fields}
        payload_before = json.dumps(
            invoice_to_fbr_payload(self.invoice), sort_keys=True, default=str
        )

        build_invoice_pdf(self.invoice, self.company)

        item = self.invoice.items.get()
        item.refresh_from_db()
        self.invoice.refresh_from_db()
        self.assertEqual(
            {f.name: getattr(item, f.name) for f in item._meta.fields},
            item_before,
        )
        self.assertEqual(
            {f.name: getattr(self.invoice, f.name) for f in self.invoice._meta.fields},
            invoice_before,
        )
        self.assertEqual(
            json.dumps(
                invoice_to_fbr_payload(self.invoice), sort_keys=True, default=str
            ),
            payload_before,
        )
        # The screens still show the full precision the user typed.
        self.assertEqual(item.quantity, Decimal("12.123456"))
        self.assertEqual(item.value_sales_excluding_tax, Decimal("121.234560"))


class MigrationStateTests(TestCase):
    def test_applied_migration_state_matches_the_models(self):
        """The hand-written 0011 AlterFields must match, or PostgreSQL would
        keep truncating to the old two/three decimal columns."""
        from django.db.migrations.executor import MigrationExecutor

        executor = MigrationExecutor(connection)
        state = executor.loader.project_state(("invoices", "0011_invoice_amounts_six_decimal_places"))

        def places(model, field):
            return state.models["invoices", model.lower()].fields[field]

        for model, fields in (
            ("Invoice", ("subtotal", "sales_tax_total", "grand_total")),
            (
                "InvoiceItem",
                (
                    "quantity",
                    "unit_price",
                    "value_sales_excluding_tax",
                    "sales_tax",
                    "sales_tax_withheld_at_source",
                    "further_tax",
                    "extra_tax",
                    "fed_payable",
                    "discount",
                    "total_values",
                    "fixed_notified_value_or_retail_price",
                ),
            ),
        ):
            for field in fields:
                with self.subTest(model=model, field=field):
                    self.assertEqual(places(model, field).decimal_places, 6)
                    self.assertEqual(places(model, field).max_digits, 20)
