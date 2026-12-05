import json
from datetime import date, datetime, timezone as datetime_timezone
from decimal import Decimal
from unittest.mock import patch

from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse

from fbr.exceptions import LocalValidationError
from fbr.services import submit_invoice, validate_invoice
from fbr.tests import SUBMIT_OK, VALIDATE_OK, make_company, make_user
from invoices.bulk_actions import process_invoices
from invoices.date_rules import (
    FBR_PREVIOUS_MONTH_MESSAGE,
    PAKISTAN_TIME_ZONE,
    PREVIOUS_MONTH_WARNING,
    CurrentMonth,
    current_month_validation_message,
    get_current_month_range,
)
from invoices.forms import InvoiceForm
from invoices.models import Invoice, InvoiceItem

MONTH = CurrentMonth(
    today=date(2026, 11, 29),
    start=date(2026, 11, 1),
    end=date(2026, 11, 30),
)
OLD_DATE = date(2026, 10, 31)
FORM_ERROR = current_month_validation_message(MONTH)


def response(payload):
    return 200, payload, json.dumps(payload)


class CurrentMonthRangeTests(SimpleTestCase):
    def test_utc_month_boundary_uses_pakistan_date(self):
        with patch("invoices.date_rules.datetime") as clock:
            clock.now.side_effect = lambda tz: datetime(
                2026, 11, 30, 19, 30, tzinfo=datetime_timezone.utc
            ).astimezone(tz)
            month = get_current_month_range()
        clock.now.assert_called_once_with(PAKISTAN_TIME_ZONE)
        self.assertEqual(month.today, date(2026, 12, 1))
        self.assertEqual(month.start, date(2026, 12, 1))
        self.assertEqual(month.end, date(2026, 12, 31))

    def test_leap_february_and_validation_message(self):
        month = get_current_month_range(date(2024, 2, 29))
        self.assertEqual(month.end, date(2024, 2, 29))
        self.assertEqual(
            current_month_validation_message(month),
            "Invoice date must be within the current month "
            "(01 Feb 2024 to 29 Feb 2024).",
        )


class InvoiceDateFormTests(TestCase):
    def setUp(self):
        clock = patch("invoices.date_rules.datetime")
        self.mock_clock = clock.start()
        self.addCleanup(clock.stop)
        self.mock_clock.now.return_value = datetime(
            2026, 11, 29, 12, tzinfo=PAKISTAN_TIME_ZONE
        )

    def form_data(self, invoice_date=MONTH.today.isoformat()):
        return {
            "invoice_ref_no": "DATE-1",
            "invoice_date": invoice_date,
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": "1234567",
            "buyer_business_name": "Buyer",
            "buyer_registration_type": "Registered",
            "buyer_province": "Punjab",
            "buyer_address": "Road",
        }

    def test_new_form_uses_server_pakistan_today_and_month_bounds(self):
        form = InvoiceForm()
        self.assertEqual(form.initial["invoice_date"], MONTH.today)
        attrs = form.fields["invoice_date"].widget.attrs
        self.assertEqual(attrs["min"], "2026-11-01")
        self.assertEqual(attrs["max"], "2026-11-30")
        self.assertEqual(attrs["data-current-month-error"], FORM_ERROR)

    def test_current_month_dates_are_valid(self):
        for value in (MONTH.start, MONTH.today, MONTH.end):
            with self.subTest(value=value):
                form = InvoiceForm(self.form_data(value.isoformat()))
                self.assertTrue(form.is_valid(), form.errors)

    def test_previous_and_future_dates_have_the_same_inline_error(self):
        for value in (OLD_DATE.isoformat(), "2026-12-01"):
            with self.subTest(value=value):
                form = InvoiceForm(self.form_data(value))
                self.assertFalse(form.is_valid())
                self.assertEqual(form.errors["invoice_date"], [FORM_ERROR])

    def test_agent_form_can_preserve_an_old_draft_date(self):
        form = InvoiceForm(
            self.form_data(OLD_DATE.isoformat()), enforce_current_month=False
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.instance.invoice_date, OLD_DATE)

    def test_old_invoice_editor_starts_today_without_mutating_the_instance(self):
        invoice = Invoice(pk=1, invoice_date=OLD_DATE)
        form = InvoiceForm(instance=invoice)
        self.assertEqual(form.initial["invoice_date"], MONTH.today)
        self.assertTrue(form.invoice_date_reset_for_current_month)
        self.assertEqual(invoice.invoice_date, OLD_DATE)


class InvoiceDateViewTests(TestCase):
    def setUp(self):
        clock = patch("invoices.date_rules.datetime")
        self.mock_clock = clock.start()
        self.addCleanup(clock.stop)
        self.mock_clock.now.return_value = datetime(
            2026, 11, 29, 12, tzinfo=PAKISTAN_TIME_ZONE
        )
        uom_patch = patch("invoices.forms.hs_uoms", return_value=[])
        uom_patch.start()
        self.addCleanup(uom_patch.stop)
        self.user = make_user("invoice-date-owner@example.com")
        self.company = make_company(self.user, "1234567")
        self.client.force_login(self.user)

    def make_invoice(self, ref, invoice_date, status=Invoice.Status.DRAFT, fbr_number=""):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=invoice_date,
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=status,
            fbr_invoice_number=fbr_number,
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal("2"),
            unit_price=Decimal("100"),
        )
        item.calculate_values()
        item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    def form_payload(self, invoice, invoice_date):
        item = invoice.items.first()
        return {
            "invoice_ref_no": invoice.invoice_ref_no,
            "invoice_date": invoice_date.isoformat(),
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": invoice.buyer_ntn_cnic,
            "buyer_business_name": invoice.buyer_business_name,
            "buyer_registration_type": invoice.buyer_registration_type,
            "buyer_province": invoice.buyer_province,
            "buyer_address": invoice.buyer_address,
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "1",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-id": str(item.pk),
            "items-0-product_description": item.product_description,
            "items-0-hs_code": item.hs_code,
            "items-0-sale_type": item.sale_type,
            "items-0-uom": item.uom,
            "items-0-rate": item.rate,
            "items-0-quantity": str(item.quantity),
            "items-0-unit_price": str(item.unit_price),
            "items-0-further_tax": "0",
            "items-0-extra_tax": "0",
            "items-0-fed_payable": "0",
            "items-0-discount": "0",
        }

    def test_create_page_renders_server_bounds_today_and_inline_error(self):
        page = self.client.get(reverse("invoices:create"))
        self.assertContains(page, 'min="2026-11-01"')
        self.assertContains(page, 'max="2026-11-30"')
        self.assertContains(page, 'value="2026-11-29"')
        self.assertContains(page, FORM_ERROR)
        self.assertContains(page, 'id="invoice-date-error"')

    def test_old_draft_edit_starts_today_without_changing_stored_date(self):
        invoice = self.make_invoice("OLD-DRAFT", OLD_DATE)
        page = self.client.get(reverse("invoices:edit", args=[invoice.pk]))
        self.assertContains(page, 'value="2026-11-29"')
        self.assertContains(page, PREVIOUS_MONTH_WARNING)
        invoice.refresh_from_db()
        self.assertEqual(invoice.invoice_date, OLD_DATE)

    def test_old_draft_cannot_be_saved_with_its_old_date(self):
        invoice = self.make_invoice("OLD-DRAFT", OLD_DATE)
        page = self.client.post(
            reverse("invoices:edit", args=[invoice.pk]),
            self.form_payload(invoice, OLD_DATE),
        )
        self.assertEqual(page.status_code, 200)
        self.assertContains(page, FORM_ERROR)
        invoice.refresh_from_db()
        self.assertEqual(invoice.invoice_date, OLD_DATE)

    def test_list_warns_only_for_unsubmitted_out_of_month_dates(self):
        self.make_invoice("OLD-DRAFT", OLD_DATE)
        self.make_invoice("CURRENT-DRAFT", MONTH.today)
        self.make_invoice(
            "OLD-ACCEPTED",
            OLD_DATE,
            status=Invoice.Status.ACCEPTED,
            fbr_number="FBR-1",
        )
        page = self.client.get(reverse("invoices:list"))
        self.assertContains(page, PREVIOUS_MONTH_WARNING, count=1)

    def test_portal_csv_import_rejects_an_old_date_before_creating_a_draft(self):
        content = (
            "invoice_ref_no,invoice_date,buyer_ntn_cnic,buyer_business_name,"
            "buyer_registration_type,buyer_province,buyer_address,hs_code,"
            "product_description,sale_type,uom,rate,quantity,unit_price\n"
            f"CSV-OLD,{OLD_DATE.isoformat()},7654321,Buyer,Registered,Punjab,"
            "Road,8471.3000,Widget,Goods,Each,18,2,100\n"
        ).encode()
        page = self.client.post(
            reverse("invoices:bulk_import"),
            {"file": SimpleUploadedFile("invoices.csv", content, content_type="text/csv")},
        )
        self.assertContains(page, FORM_ERROR)
        self.assertFalse(Invoice.objects.filter(invoice_ref_no="CSV-OLD").exists())


class FBRCurrentMonthGateTests(TestCase):
    def setUp(self):
        clock = patch("invoices.date_rules.datetime")
        self.mock_clock = clock.start()
        self.addCleanup(clock.stop)
        self.mock_clock.now.return_value = datetime(
            2026, 11, 29, 12, tzinfo=PAKISTAN_TIME_ZONE
        )
        self.user = make_user("fbr-date-owner@example.com")
        self.company = make_company(self.user, "1234567")
        network = patch("fbr.client.urlopen", side_effect=AssertionError("Live FBR forbidden"))
        network.start()
        self.addCleanup(network.stop)
        http_patch = patch("fbr.services.post_json")
        self.http = http_patch.start()
        self.addCleanup(http_patch.stop)

    def make_invoice(self, ref, invoice_date, status=Invoice.Status.DRAFT):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=invoice_date,
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=status,
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate="18",
            quantity=Decimal("2"),
            unit_price=Decimal("100"),
        )
        item.calculate_values()
        item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    def test_validate_blocks_old_date_before_http(self):
        invoice = self.make_invoice("OLD-VALIDATE", OLD_DATE)
        with self.assertRaises(LocalValidationError) as caught:
            validate_invoice(invoice, self.user)
        self.assertEqual(caught.exception.errors, [FBR_PREVIOUS_MONTH_MESSAGE])
        self.http.assert_not_called()
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)

    def test_submit_blocks_old_ready_date_before_http(self):
        invoice = self.make_invoice(
            "OLD-SUBMIT", OLD_DATE, status=Invoice.Status.READY_FOR_FBR
        )
        with self.assertRaises(LocalValidationError) as caught:
            submit_invoice(invoice, self.user)
        self.assertEqual(caught.exception.errors, [FBR_PREVIOUS_MONTH_MESSAGE])
        self.http.assert_not_called()
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.READY_FOR_FBR)

    def test_bulk_validate_reports_old_date_and_continues(self):
        old = self.make_invoice("OLD-BULK", OLD_DATE)
        good = self.make_invoice("GOOD-BULK", MONTH.today)
        self.http.return_value = response(VALIDATE_OK)
        results = process_invoices(
            self.company, self.user, [old.pk, good.pk], "validate"
        )
        self.assertEqual([row["status"] for row in results], ["error", "success"])
        self.assertEqual(results[0]["message"], FBR_PREVIOUS_MONTH_MESSAGE)
        self.http.assert_called_once()
        good.refresh_from_db()
        self.assertEqual(good.status, Invoice.Status.READY_FOR_FBR)

    def test_bulk_submit_reports_old_date_and_continues(self):
        old = self.make_invoice(
            "OLD-BULK", OLD_DATE, status=Invoice.Status.READY_FOR_FBR
        )
        good = self.make_invoice(
            "GOOD-BULK", MONTH.today, status=Invoice.Status.READY_FOR_FBR
        )
        self.http.return_value = response(SUBMIT_OK)
        results = process_invoices(self.company, self.user, [old.pk, good.pk], "submit")
        self.assertEqual([row["status"] for row in results], ["error", "success"])
        self.assertEqual(results[0]["message"], FBR_PREVIOUS_MONTH_MESSAGE)
        self.http.assert_called_once()
        old.refresh_from_db()
        good.refresh_from_db()
        self.assertEqual(old.status, Invoice.Status.READY_FOR_FBR)
        self.assertEqual(good.status, Invoice.Status.ACCEPTED)
