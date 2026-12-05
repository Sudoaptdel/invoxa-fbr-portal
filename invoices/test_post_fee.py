"""Tests for the optional per-company "Include Post Fee" PDF line.

The fee is PDF-only: a fixed Rs 1.00 added once per invoice (never per item)
to the totals block and rolled into the boxed "Total value (PKR)". It must not
touch stored totals, the FBR payload, the dashboard or the Excel report.

Rendering rules (see invoices.pdf._post_fee_amount):
- Draft / not-yet-submitted: follow the company's current checkbox.
- Accepted by this feature: render the frozen invoice.post_fee_amount.
- Accepted before this feature (post_fee_amount is null): never show a fee.
"""

import unittest
from decimal import Decimal
from unittest.mock import patch

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from fbr.serializers import invoice_to_fbr_payload
from fbr.services import submit_invoice
from invoices.models import Invoice, InvoiceItem
from invoices.pdf import _num, build_invoice_pdf

from .test_strn_pdf import _PDFTOTEXT, _pdf_text

# A submit response that satisfies is_successful + extract_fbr_invoice_number.
SUBMIT_OK = {
    "validationResponse": {
        "statusCode": "00",
        "status": "Success",
        "invoiceStatuses": [{"invoiceNo": "FBR-998877"}],
    }
}


def _make_item(invoice, description, unit_price, qty=Decimal("1.000")):
    item = InvoiceItem(
        invoice=invoice,
        product_description=description,
        hs_code="8471.3000",
        sale_type="Normal Sale of Goods",
        uom="Numbers, pieces, units",
        rate="18%",
        quantity=qty,
        unit_price=unit_price,
    )
    item.calculate_values()
    item.save()
    return item


class PostFeePdfTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="postfee-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Courier Traders",  # avoid the substring "Post Fee"
            ntn="9900112",
            address="1 Main Street",
            province="Punjab",
            fbr_environment="sandbox",
            fbr_api_token="dummy-sandbox-token",
        )
        self.invoice = self._make_invoice("PF-1")

    def _make_invoice(self, ref, descriptions=("Widget",)):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=timezone.localdate(),
            invoice_type=Invoice.InvoiceType.SALE,
            buyer_business_name="Buyer Shop",
            buyer_ntn_cnic="11223344",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Buyer Street",
            scenario_id="SN001",
        )
        for desc in descriptions:
            _make_item(invoice, desc, Decimal("100.00"))
        invoice.recalculate_totals()
        invoice.save()
        invoice.refresh_from_db()
        return invoice

    def _set_fee(self, value):
        self.company.include_post_fee = value
        self.company.save(update_fields=["include_post_fee"])
        self.company.refresh_from_db()

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_option_off_pdf_is_unchanged(self):
        self._set_fee(False)
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertNotIn("Post Fee", text)
        # Boxed total equals the stored grand total (no +1).
        self.assertIn(_num(self.invoice.grand_total), text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_option_on_draft_shows_fee_and_adjusted_total(self):
        self._set_fee(True)
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertIn("Post Fee", text)
        self.assertIn(_num(Decimal("1.00")), text)
        self.assertIn(_num(self.invoice.grand_total + Decimal("1.00")), text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_multiple_items_get_only_one_fee(self):
        invoice = self._make_invoice(
            "PF-MULTI", descriptions=("A", "B", "C")
        )
        self._set_fee(True)
        text = _pdf_text(build_invoice_pdf(invoice, self.company))
        # One label, one added rupee — not three.
        self.assertEqual(text.count("Post Fee"), 1)
        self.assertIn(_num(invoice.grand_total + Decimal("1.00")), text)
        self.assertNotIn(_num(invoice.grand_total + Decimal("3.00")), text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_pre_feature_accepted_null_renders_no_fee(self):
        # Simulates an invoice accepted before the field existed: ACCEPTED
        # with post_fee_amount null must ignore an ON checkbox.
        self.invoice.status = Invoice.Status.ACCEPTED
        self.invoice.fbr_invoice_number = "FBR-OLD-0001"
        self.invoice.post_fee_amount = None
        self.invoice.save()
        self._set_fee(True)
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertNotIn("Post Fee", text)
        self.assertIn(_num(self.invoice.grand_total), text)

    def test_fbr_payload_and_stored_totals_ignore_the_fee(self):
        self.invoice.refresh_from_db()
        total_before = self.invoice.grand_total
        payload_off = invoice_to_fbr_payload(self.invoice)
        self._set_fee(True)
        self.invoice.refresh_from_db()
        payload_on = invoice_to_fbr_payload(self.invoice)
        self.assertEqual(payload_off, payload_on)
        self.assertFalse(
            any("postfee" in k.lower() or "post_fee" in k.lower() for k in payload_on)
        )
        # Stored totals never change with the checkbox.
        self.assertEqual(self.invoice.grand_total, total_before)


class PostFeeFreezeOnSubmitTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="postfee-submit@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Freeze Co",
            ntn="9900334",
            address="1 Main Street",
            province="Punjab",
            fbr_environment="sandbox",
            fbr_api_token="dummy-sandbox-token",
            include_post_fee=True,
        )
        self.invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="PF-SUB",
            invoice_date=timezone.localdate(),
            invoice_type=Invoice.InvoiceType.SALE,
            buyer_business_name="Buyer Shop",
            buyer_ntn_cnic="11223344",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Buyer Street",
            scenario_id="SN001",
            status=Invoice.Status.READY_FOR_FBR,
        )
        _make_item(self.invoice, "Widget", Decimal("100.00"))
        self.invoice.recalculate_totals()
        self.invoice.save()

    @patch("fbr.services.post_json")
    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_submit_freezes_fee_then_checkbox_off_still_prints(self, post_json_mock):
        post_json_mock.return_value = (200, SUBMIT_OK, "{}")
        submit_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.ACCEPTED)
        self.assertEqual(self.invoice.post_fee_amount, Decimal("1.00"))

        # Turn the option OFF after submission: the reprint must not change.
        self.company.include_post_fee = False
        self.company.save(update_fields=["include_post_fee"])
        self.company.refresh_from_db()
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertIn("Post Fee", text)
        self.assertIn(_num(self.invoice.grand_total + Decimal("1.00")), text)

    @patch("fbr.services.post_json")
    def test_submit_with_option_off_stores_zero(self, post_json_mock):
        post_json_mock.return_value = (200, SUBMIT_OK, "{}")
        self.company.include_post_fee = False
        self.company.save(update_fields=["include_post_fee"])
        submit_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.ACCEPTED)
        self.assertEqual(self.invoice.post_fee_amount, Decimal("0.00"))


class PostFeeSettingsAccessTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            email="settings-owner@example.com", password="A-strong-password-123"
        )
        self.other = User.objects.create_user(
            email="settings-other@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.owner,
            legal_name="Settings Co",
            ntn="9900556",
            address="1 Main Street",
            province="Punjab",
        )
        self.other_company = Company.objects.create(
            owner=self.other,
            legal_name="Other Co",
            ntn="9900778",
            address="2 Market Road",
            province="Sindh",
        )

    def _post_data(self, checked):
        # The Post Fee toggle moved to Invoice Settings but is still backed by
        # the same Company.include_post_fee column.
        data = {"invoice_template": "template_1"}
        if checked:
            data["post_fee"] = "on"
        return data

    def test_owner_can_toggle_checkbox(self):
        self.client.force_login(self.owner)
        response = self.client.post(
            reverse("companies:invoice_settings"),
            self._post_data(True),
        )
        self.assertEqual(response.status_code, 302)
        self.company.refresh_from_db()
        self.assertTrue(self.company.include_post_fee)

    def test_other_company_user_does_not_change_first_company(self):
        # The `other` user edits only their own company; company A is never
        # reachable from this view (it is scoped to owner=request.user).
        self.client.force_login(self.other)
        response = self.client.post(
            reverse("companies:invoice_settings"),
            self._post_data(True),
        )
        self.assertEqual(response.status_code, 302)
        self.other_company.refresh_from_db()
        self.assertTrue(self.other_company.include_post_fee)
        self.company.refresh_from_db()
        self.assertFalse(self.company.include_post_fee)

    def test_anonymous_is_redirected(self):
        response = self.client.post(
            reverse("companies:invoice_settings"),
            self._post_data(True),
        )
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.headers["Location"].lower())
