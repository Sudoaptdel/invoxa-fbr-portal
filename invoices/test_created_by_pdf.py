"""Tests for the invoice PDF "Created by :" header line.

The line prints the admin-assigned WorkstationName for the invoice's
agent-reported local IP, and nothing at all when there is no source, no
row, or a blank name. Purely display-side: the FBR payload is asserted
identical with and without a named workstation.
"""

import unittest
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from companies.models import Company, WorkstationName
from fbr.serializers import invoice_to_fbr_payload
from invoices.models import Invoice, InvoiceItem
from invoices.pdf import build_invoice_pdf

from .test_strn_pdf import _PDFTOTEXT, _pdf_text


class CreatedByPdfTests(TestCase):
    def setUp(self):
        self.user_a = get_user_model().objects.create_user(
            email="cb-owner-a@example.com", password="A-strong-password-123"
        )
        self.company_a = Company.objects.create(
            owner=self.user_a, legal_name="CB Traders A", ntn="5550001",
            address="A Road", province="Sindh",
        )
        self.user_b = get_user_model().objects.create_user(
            email="cb-owner-b@example.com", password="B-strong-password-123"
        )
        self.company_b = Company.objects.create(
            owner=self.user_b, legal_name="CB Traders B", ntn="5550002",
            address="B Road", province="Punjab",
        )
        self.invoice = self._make_invoice(self.company_a, "REF-CB-1", "192.168.1.50")

    def _make_invoice(self, company, ref, agent_ip):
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
            agent_local_ip=agent_ip,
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

    def _name(self, company= None, ip="192.168.1.50", name="Shop Floor PC 1"):
        row, _ = WorkstationName.objects.get_or_create(
            company=company or self.company_a, source_ip=ip
        )
        row.display_name = name
        row.save()
        return row

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_created_by_line_prints_assigned_name(self):
        self._name()
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company_a))
        self.assertIn("Created by :", text)
        self.assertIn("Shop Floor PC 1", text)
        # The raw IP must never appear on the PDF.
        self.assertNotIn("192.168.1.50", text)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_line_hidden_without_row_blank_name_or_source_ip(self):
        # No row at all.
        self.assertNotIn("Created by :", _pdf_text(build_invoice_pdf(self.invoice, self.company_a)))
        # Row exists but the name is still blank.
        self._name(name="   ")
        self.assertNotIn("Created by :", _pdf_text(build_invoice_pdf(self.invoice, self.company_a)))
        # Named row for another IP than the invoice's (web-created invoice).
        self._name(name="Front Desk")
        web_invoice = self._make_invoice(self.company_a, "REF-CB-WEB", "")
        self.assertNotIn("Created by :", _pdf_text(build_invoice_pdf(web_invoice, self.company_a)))

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_two_companies_same_ip_keep_separate_names(self):
        self._name(self.company_a, name="Company A PC")
        self._name(self.company_b, name="Company B PC")
        invoice_b = self._make_invoice(self.company_b, "REF-CB-2", "192.168.1.50")
        text_a = _pdf_text(build_invoice_pdf(self.invoice, self.company_a))
        text_b = _pdf_text(build_invoice_pdf(invoice_b, self.company_b))
        self.assertIn("Company A PC", text_a)
        self.assertNotIn("Company B PC", text_a)
        self.assertIn("Company B PC", text_b)
        self.assertNotIn("Company A PC", text_b)

    @unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
    def test_long_and_special_char_name_renders_without_breaking(self):
        self._name(name="Reception & Admin <Front> " + "x" * 30)
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company_a))
        self.assertIn("Created by :", text)
        # The 28mm value column wraps long names across lines (the point of
        # this test), so assert on fragments. The literal <Front> surviving
        # extraction proves the name was treated as text, not markup.
        self.assertIn("Reception", text)
        self.assertIn("<Front>", text)

    def test_fbr_payload_identical_with_or_without_workstation_name(self):
        before = invoice_to_fbr_payload(self.invoice)
        self._name()
        after = invoice_to_fbr_payload(self.invoice)
        self.assertEqual(before, after)
        self.assertFalse(
            any(("workstation" in k.lower()) or ("created" in k.lower()) for k in before)
        )
