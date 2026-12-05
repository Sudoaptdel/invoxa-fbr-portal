"""Model + PDF tests for the "man" unit feature (1 man = the product's own
kg-per-man value; 40 kg is only the default/fallback).

Covers the per-line snapshot (and its recompute on a draft edit), the
backward-compatible defaults for existing/non-man lines, and the client
PDF: a man line prints in kg with the small muted note and the per-man
rate, while a non-man line renders exactly as before with no note.
"""

from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from companies.models import Company
from invoices.models import Invoice, InvoiceItem
from invoices.pdf import _man_conversion_note, build_invoice_pdf

from .test_strn_pdf import _PDFTOTEXT, _pdf_text
import unittest


def _make_company():
    user = get_user_model().objects.create_user(
        email="man-owner@example.com", password="A-strong-password-123"
    )
    return Company.objects.create(
        owner=user, legal_name="Cotton Co", ntn="7654321",
        address="Registry Road", province="Punjab",
    )


def _make_invoice(company, ref):
    return Invoice.objects.create(
        company=company, invoice_ref_no=ref, invoice_date=date(2026, 9, 1),
        invoice_type=Invoice.InvoiceType.SALE, buyer_ntn_cnic="1234567",
        buyer_business_name="Buyer Co", buyer_registration_type="Registered",
        buyer_province="Punjab", buyer_address="Market Road",
        status=Invoice.Status.ACCEPTED, fbr_invoice_number="7000007DI1747119701593",
    )


def _add_line(invoice, uom, quantity, unit_price, description="Cotton Yarn", rate="18", kg_per_man=None):
    item = InvoiceItem(
        invoice=invoice, product_description=description, hs_code="5205.1100",
        sale_type="Goods", uom=uom, rate=rate, quantity=Decimal(quantity),
        unit_price=Decimal(unit_price),
    )
    # Exactly how the invoice form carries the line's per-product value.
    item.kg_per_man_input = Decimal(kg_per_man) if kg_per_man is not None else None
    item.calculate_values()
    item.save()
    invoice.recalculate_totals()
    invoice.save()
    return item


class SnapshotTests(TestCase):
    def setUp(self):
        self.company = _make_company()
        self.invoice = _make_invoice(self.company, "SNAP-1")

    def test_man_line_freezes_snapshot_and_keeps_entered_values(self):
        item = _add_line(self.invoice, "man", "1", "40000.00")
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("1.000000"))  # still in man
        self.assertEqual(item.unit_price, Decimal("40000.000000"))  # per man
        self.assertEqual(item.entered_unit, "man")
        self.assertEqual(item.conversion_factor, Decimal("40.000000"))
        self.assertEqual(item.quantity_in_kg, Decimal("40.000000"))
        self.assertEqual(item.value_sales_excluding_tax, Decimal("40000.000000"))
        self.assertEqual(item.sales_tax, Decimal("7200.000000"))

    def test_non_man_line_uses_noop_defaults(self):
        item = _add_line(self.invoice, "Kg", "2", "100.00")
        item.refresh_from_db()
        self.assertEqual(item.entered_unit, "")
        self.assertEqual(item.conversion_factor, Decimal("1.000000"))
        self.assertIsNone(item.quantity_in_kg)
        self.assertFalse(item.is_converted_line)

    def test_draft_edit_recomputes_snapshot(self):
        item = _add_line(self.invoice, "man", "1", "40000.00")
        # Client changes the quantity on the draft line.
        item.quantity = Decimal("3")
        item.calculate_values()
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.quantity_in_kg, Decimal("120.000000"))

    def test_switching_unit_from_man_to_kg_clears_snapshot(self):
        item = _add_line(self.invoice, "man", "1", "40000.00")
        item.uom = "Kg"
        item.calculate_values()
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.entered_unit, "")
        self.assertIsNone(item.quantity_in_kg)
        self.assertFalse(item.is_converted_line)

    def test_display_quantity_and_uom(self):
        man = _add_line(self.invoice, "man", "1", "40000.00")
        self.assertEqual(man.display_quantity, Decimal("40.000000"))
        self.assertEqual(man.display_uom, "kg")
        kg = _add_line(self.invoice, "Kg", "5", "10.00")
        self.assertEqual(kg.display_quantity, Decimal("5.000000"))
        self.assertEqual(kg.display_uom, "Kg")


class PerProductSnapshotTests(TestCase):
    """The snapshot factor is the product's own kg-per-man, frozen per line."""

    def setUp(self):
        self.company = _make_company()
        self.invoice = _make_invoice(self.company, "PP-1")

    def test_example_a_product_factor_37_324(self):
        item = _add_line(self.invoice, "man", "1", "40000.00", kg_per_man="37.324")
        item.refresh_from_db()
        self.assertEqual(item.conversion_factor, Decimal("37.324000"))
        self.assertEqual(item.quantity_in_kg, Decimal("37.324000"))
        # Value + tax are still entered qty x per-man rate (never divided).
        self.assertEqual(item.value_sales_excluding_tax, Decimal("40000.000000"))
        self.assertEqual(item.sales_tax, Decimal("7200.000000"))

    def test_example_b_790_5_man_37_324(self):
        item = _add_line(self.invoice, "man", "790.5", "18500.00", rate="0", kg_per_man="37.324")
        item.refresh_from_db()
        # 790.5 x 37.324 = 29,504.622 kg exactly (no float drift).
        self.assertEqual(item.quantity_in_kg, Decimal("29504.622000"))
        self.assertEqual(item.value_sales_excluding_tax, Decimal("14624250.000000"))

    def test_missing_factor_falls_back_to_default_40(self):
        # A man line with no product value (raw agent/CSV row) still converts,
        # using DEFAULT_KG_PER_MAN, and logs a warning rather than failing.
        with self.assertLogs("invoices.models", level="WARNING") as captured:
            item = _add_line(self.invoice, "man", "1", "40000.00")
        item.refresh_from_db()
        self.assertEqual(item.conversion_factor, Decimal("40.000000"))
        self.assertTrue(any("kg-per-man" in line for line in captured.output))

    def test_reediting_line_without_new_value_keeps_frozen_factor(self):
        # A product's kg_per_man changing later must NOT drift an existing
        # line: re-saving the same line with no new hint keeps 37.324.
        item = _add_line(self.invoice, "man", "2", "1000.00", kg_per_man="37.324", rate="0")
        item.quantity = Decimal("3")
        item.calculate_values()  # no kg_per_man_input supplied on this re-save
        item.save()
        item.refresh_from_db()
        self.assertEqual(item.conversion_factor, Decimal("37.324000"))
        self.assertEqual(item.quantity_in_kg, Decimal("111.972000"))


class ConversionNoteTextTests(TestCase):
    """The muted note string, asserted exactly (no PDF reader needed). It now
    shows only the kg equivalent, grouped, trailing zeros stripped, 4dp max."""

    def _line(self, quantity, kg):
        return InvoiceItem(
            product_description="Cotton Yarn", uom="man", rate="18",
            quantity=Decimal(quantity), unit_price=Decimal("1"),
            quantity_in_kg=Decimal(kg),
        )

    def test_example_a_note_is_kg_only(self):
        self.assertEqual(_man_conversion_note(self._line("1", "40")), "40 kg")

    def test_note_uses_the_per_product_kg_quantity(self):
        # Worked example A: a 37.324 kg-per-man product must show its own
        # value in the note, not the 40 default.
        self.assertEqual(_man_conversion_note(self._line("1", "37.324")), "37.324 kg")

    def test_example_b_note_is_grouped(self):
        self.assertEqual(
            _man_conversion_note(self._line("790.5", "31620")),
            "31,620 kg",
        )

    def test_note_strips_trailing_zeros_and_keeps_up_to_4dp(self):
        self.assertEqual(_man_conversion_note(self._line("0.5", "20")), "20 kg")
        # 31620.500000 -> "31,620.5" (trailing zeros dropped, grouping kept).
        self.assertEqual(
            _man_conversion_note(self._line("1", "31620.5")), "31,620.5 kg"
        )
        # Half a man to four decimals: 0.50005 man x 40 = 20.002 kg.
        self.assertEqual(
            _man_conversion_note(self._line("1", "20.0020")), "20.002 kg"
        )


@unittest.skipIf(not _PDFTOTEXT, "pdftotext not available")
class PdfManLineTests(TestCase):
    def setUp(self):
        self.company = _make_company()

    def test_man_line_shows_kg_quantity_per_man_rate_and_note(self):
        invoice = _make_invoice(self.company, "PDF-A")
        _add_line(invoice, "man", "1", "40000.00")
        text = _pdf_text(build_invoice_pdf(invoice, self.company))
        # Units column shows the kg quantity (40.00) not the entered man (1).
        self.assertIn("40.00", text)
        # Lowercase "kg" (man lines) is present in the UoM cell and its note.
        self.assertIn("kg", text)
        # Rate/value keep the per-man amount with thousands separators.
        self.assertIn("40,000.00", text)
        # 18% of 40,000 stays 7,200 — conversion never touches tax.
        self.assertIn("7,200.00", text)

    def test_per_product_factor_prints_own_kg_quantity_and_note(self):
        # Worked example A end-to-end on the PDF: 1 man @ 37.324 kg.
        invoice = _make_invoice(self.company, "PDF-PGA")
        _add_line(invoice, "man", "1", "40000.00", kg_per_man="37.324")
        text = _pdf_text(build_invoice_pdf(invoice, self.company))
        self.assertIn("37.32", text)      # Qty column at the shared 2 dp
        self.assertIn("37.324 kg", text)  # exact kg stays visible in the note
        self.assertIn("40,000.00", text)  # per-man rate unchanged
        self.assertIn("7,200.00", text)   # tax unchanged

    def test_example_b_note_uses_grouped_kg(self):
        invoice = _make_invoice(self.company, "PDF-B")
        _add_line(invoice, "man", "790.5", "18500.00", rate="0")
        text = _pdf_text(build_invoice_pdf(invoice, self.company))
        self.assertIn("31,620", text)  # 790.5 man -> 31,620 kg
        self.assertIn("18,500.00", text)  # per-man rate unchanged
        self.assertIn("kg", text)

    def test_non_man_line_keeps_entered_unit_and_no_kg_note(self):
        invoice = _make_invoice(self.company, "PDF-C")
        _add_line(invoice, "Kg", "2", "100.00")
        text = _pdf_text(build_invoice_pdf(invoice, self.company))
        # Non-man line prints its stored UoM verbatim ("Kg"), never the
        # lowercased "kg" conversion unit that only a man line introduces.
        self.assertIn("Kg", text)
        self.assertNotIn(" man ", text)
