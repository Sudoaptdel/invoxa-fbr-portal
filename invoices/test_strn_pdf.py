"""Tests for the seller STRN line and the buyer "Province:" label on the
invoice PDF.

The change is display-only: it adds an optional Sales Tax Registration Number
(ST RN) to the Seller block and normalises the Buyer province label. Neither
the FBR submission payload nor the printed FBR QR/reference data are affected —
these tests assert that explicitly.
"""

import os
import shutil
import subprocess
import tempfile
import unittest
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from companies.models import Company
from fbr.serializers import invoice_to_fbr_payload
from invoices.models import Invoice, InvoiceItem
from invoices.pdf import build_invoice_pdf

_PDFTOTEXT = shutil.which("pdftotext")


def _pdf_text(pdf_bytes):
    """Extract printable text from PDF bytes via poppler's pdftotext.

    This pdftotext build cannot read from stdin, so the PDF is written to a
    temp file first and read back with ``-layout``. Skips when unavailable.
    """
    if not _PDFTOTEXT:
        raise unittest.SkipTest("pdftotext is not available")
    with tempfile.NamedTemporaryFile(suffix=".pdf", delete=False) as handle:
        handle.write(pdf_bytes)
        pdf_path = handle.name
    try:
        result = subprocess.run(
            [_PDFTOTEXT, "-layout", pdf_path, "-"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=False,
        )
    finally:
        os.unlink(pdf_path)
    return result.stdout.decode("latin-1")


class SellerStrnPdfTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="strn-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="STRN Traders",
            ntn="7654321",
            address="Registry Road",
            province="Punjab",
        )
        self.invoice = self._make_invoice(self.company, "REF-STRN-1")

    def _make_invoice(self, company, ref):
        invoice = Invoice.objects.create(
            company=company,
            invoice_ref_no=ref,
            invoice_date=date(2026, 9, 1),
            invoice_type=Invoice.InvoiceType.SALE,
            buyer_business_name="Buyer Shop",
            buyer_ntn_cnic="11223344",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="Buyer Street",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="FBR-TEST-0001",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="0101.2100",
            sale_type="Normal Sale of Goods",
            uom="Numbers, pieces, units",
            rate="18%",
            quantity=Decimal("2.000"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    def _set_strn(self, value):
        self.company.strn = value
        self.company.save()
        self.company.refresh_from_db()

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_seller_strn_prints_when_set(self):
        self._set_strn("3277123412301")
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        # 13 digits render grouped for display only.
        self.assertIn("STRN:", text)
        self.assertIn("32-77-1234-123-01", text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_seller_strn_hidden_when_unset(self):
        self._set_strn(None)
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertNotIn("STRN:", text)
        self.assertNotIn("None", text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_seller_strn_hidden_when_blank(self):
        self._set_strn("")
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertNotIn("STRN:", text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_non_numeric_strn_prints_verbatim(self):
        self._set_strn("STRN-ABC")
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertIn("STRN:", text)
        self.assertIn("STRN-ABC", text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_buyer_uses_province_label_not_registration_dash(self):
        self._set_strn(None)
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        # Buyer province now matches the Seller "Province:" format.
        self.assertIn("Province:", text)
        # The old "<registration type> — <province>" line is gone.
        self.assertNotIn("Registered", text)
        self.assertNotIn("\u2014", text)  # em dash

    def test_fbr_payload_ignores_strn_entirely(self):
        without = invoice_to_fbr_payload(self.invoice)
        self._set_strn("3277123412301")
        with_strn = invoice_to_fbr_payload(self.invoice)
        self.assertEqual(without, with_strn)
        self.assertFalse(any("strn" in key.lower() for key in without))

    def test_fbr_qr_ref_and_seller_identity_survive(self):
        # STRN is PDF-only; the fields feeding the QR/ref and seller identity
        # stay exactly as stored.
        self._set_strn("3277123412301")
        payload = invoice_to_fbr_payload(self.invoice)
        self.assertEqual(payload["sellerNTNCNIC"], "7654321")
        self.assertEqual(payload["sellerProvince"], "Punjab")
        self.assertEqual(self.invoice.fbr_invoice_number, "FBR-TEST-0001")
