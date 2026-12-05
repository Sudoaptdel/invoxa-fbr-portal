"""Tests for the multi-template PDF engine and the field-visibility registry.

Locks in the task's core guarantees:
- ONE resolver: invoices.pdf.build_invoice_pdf dispatches on the company's
  stored choice, defaults to Template 1, and falls back safely on garbage;
- switching the choice changes the NEXT printed PDF (applied at render time);
- toggles remove elements entirely (both templates) and required fields can
  never disappear;
- display-only contract: toggling anything never moves stored totals or the
  FBR payload; the Post Fee toggle keeps its existing totals behaviour;
- the registry helpers (clean/resolve/store) enforce the storage rules.
"""

import unittest
from datetime import date
from decimal import Decimal

import pypdfium2
from django.contrib.auth import get_user_model
from django.test import TestCase

from companies.models import Company
from fbr.serializers import invoice_to_fbr_payload
from invoices.fields import (
    FIELDS_BY_KEY,
    OPTIONAL_KEYS,
    clean_overrides,
    registry_defaults,
    resolve_visibility,
    store_overrides,
)
from invoices.models import Invoice, InvoiceItem
from invoices.pdf import build_invoice_pdf, get_invoice_template
from invoices.words import amount_in_words


def _pdf_text(pdf_bytes):
    """All pages of a PDF as plain text via pypdfium2 — already a production
    requirement, so unlike the older pdftotext helper these tests never
    silently skip."""
    doc = pypdfium2.PdfDocument(pdf_bytes)
    try:
        return "\n".join(
            doc[index].get_textpage().get_text_bounded()
            for index in range(len(doc))
        )
    finally:
        doc.close()


def _make_invoice(company):
    invoice = Invoice.objects.create(
        company=company,
        invoice_ref_no="T-1",
        invoice_date=date(2026, 5, 1),
        buyer_ntn_cnic="5566778",
        buyer_business_name="ACME BUYERS",
        buyer_registration_type="registered",
        buyer_province="Sindh",
        buyer_address="Plot 4, Karachi",
        fbr_invoice_number="5566778DI00000000000001",
        status=Invoice.Status.ACCEPTED,
    )
    item = InvoiceItem(
        invoice=invoice,
        product_description="WHEAT FLOUR 50KG BAGS",
        hs_code="1101.0000",
        sale_type="Standard Rate",
        uom="bag",
        rate="18.00",
        quantity=Decimal("20.00"),
        unit_price=Decimal("2500.00"),
    )
    item.calculate_values()
    item.save()
    invoice.recalculate_totals()
    invoice.save()
    return invoice


class TemplateResolverTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            email="resolver@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.owner,
            legal_name="Resolver Co",
            ntn="1000200",
            address="7 Resolver Street",
            province="Punjab",
        )
        self.invoice = _make_invoice(self.company)

    def test_default_choice_is_template_1(self):
        self.assertEqual(get_invoice_template(self.company), "template_1")

    def test_unknown_stored_value_falls_back_to_template_1(self):
        self.company.invoice_template = "template_99"
        self.assertEqual(get_invoice_template(self.company), "template_1")

    def test_choice_switch_changes_next_print(self):
        # Template 1 (the classic layout) has no Amount in Words line;
        # Template 2 prints it by default — a cheap, stable discriminator.
        before = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertNotIn("Amount in Words", before)
        self.company.invoice_template = "template_2"
        self.company.save(update_fields=["invoice_template"])
        after = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertIn("Amount in Words", after)

    def test_template_2_prints_core_reference_values(self):
        self.company.invoice_template = "template_2"
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        for needle in (
            "Resolver Co",
            "ACME BUYERS",
            "50,000.00",   # value excluding tax
            "9,000.00",    # sales tax
            "59,000.00",   # value including tax
            "Sales Tax",   # grouped header
            "Fifty-nine thousand only.",
        ):
            self.assertIn(needle, text)


class VisibilityRenderingTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            email="visibility@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.owner,
            legal_name="Visibility Co",
            ntn="2000300",
            address="3 Unique Ave",
            province="Punjab",
        )
        self.invoice = _make_invoice(self.company)

    def _set_off(self, *keys):
        show = resolve_visibility(self.company)
        for key in keys:
            show[key] = False
        overrides, post_fee = store_overrides(show)
        self.company.invoice_field_visibility = overrides
        self.company.include_post_fee = post_fee
        self.company.save(
            update_fields=["invoice_field_visibility", "include_post_fee"]
        )

    def test_t2_toggles_remove_elements_from_print(self):
        self.company.invoice_template = "template_2"
        self._set_off("amount_in_words", "uom", "st_percent", "company_address")
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        self.assertNotIn("Amount in Words", text)
        self.assertNotIn("UoM", text)          # whole column gone, header too
        self.assertNotIn("3 Unique Ave", text)  # seller address line gone
        # The grouped header collapses to a single spanning column, but the
        # required tax VALUE column still prints.
        self.assertIn("9,000.00", text)

    def test_t1_toggles_remove_elements_from_print(self):
        from django.conf import settings

        self._set_off("uom", "rate", "company_address", "footer_note")
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        flat = " ".join(text.split())  # footer lines can wrap
        self.assertNotIn("UOM", text)
        self.assertNotIn("Price/unit", text)
        self.assertNotIn("3 Unique Ave", text)
        self.assertNotIn("signature or stamp", flat)  # footer_note is off
        # The Invoxa contact line is locked: it prints even though it sits in
        # the same footer group.
        self.assertIn(settings.INVOXA_WEBSITE, flat)
        # Required columns are untouched and the table still renders.
        self.assertIn("Description", text)
        self.assertIn("50,000.00", text)

    def test_required_fields_always_print_even_against_stored_json(self):
        # Corrupt the JSON directly (bypassing validation) to prove the
        # render-time force: required keys print no matter what is stored.
        from django.conf import settings

        self.company.invoice_field_visibility = {
            key: False for key in FIELDS_BY_KEY if not FIELDS_BY_KEY[key].required
        }
        self.company.invoice_field_visibility["units"] = False
        self.company.invoice_field_visibility["value_incl_tax"] = False
        self.company.invoice_field_visibility["footer_contact"] = False
        self.company.save(update_fields=["invoice_field_visibility"])
        text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
        flat = " ".join(text.split())
        self.assertIn("20.00", text)      # quantity column survived
        self.assertIn("59,000.00", text)  # incl-tax column survived
        self.assertIn(settings.INVOXA_WEBSITE, flat)  # locked contact line

    def test_post_fee_toggle_still_changes_printed_total(self):
        # Draft status: not-yet-submitted invoices follow the company's
        # current Include Post Fee option (accepted ones print the frozen
        # post_fee_amount, covered by invoices/test_post_fee.py).
        self.invoice.status = Invoice.Status.DRAFT
        self.invoice.save(update_fields=["status"])
        self.company.include_post_fee = True
        self.company.save(update_fields=["include_post_fee"])
        for template in ("template_1", "template_2"):
            self.company.invoice_template = template
            text = _pdf_text(build_invoice_pdf(self.invoice, self.company))
            self.assertIn("Post Fee", text)
            self.assertIn("59,001.00", text)  # 59,000.00 + 1.00 printed fee

    def test_toggles_never_change_totals_or_payload(self):
        payload_before = invoice_to_fbr_payload(self.invoice)
        totals_before = (
            self.invoice.subtotal,
            self.invoice.sales_tax_total,
            self.invoice.grand_total,
        )
        self.company.invoice_field_visibility = {
            key: False for key in OPTIONAL_KEYS if key != "post_fee"
        }
        self.company.include_post_fee = True
        self.company.save(
            update_fields=["invoice_field_visibility", "include_post_fee"]
        )
        build_invoice_pdf(self.invoice, self.company)  # must not mutate
        self.invoice.refresh_from_db()
        self.assertEqual(
            (self.invoice.subtotal, self.invoice.sales_tax_total,
             self.invoice.grand_total),
            totals_before,
        )
        self.assertEqual(invoice_to_fbr_payload(self.invoice), payload_before)


class FieldRegistryTests(TestCase):
    def test_every_field_has_a_group_and_unique_key(self):
        keys = [f.key for f in FIELDS_BY_KEY.values()]
        self.assertEqual(len(keys), len(set(keys)))
        self.assertTrue(all(f.group for f in FIELDS_BY_KEY.values()))

    def test_defaults_are_on_except_post_fee(self):
        defaults = registry_defaults()
        off = {k for k, v in defaults.items() if not v}
        self.assertEqual(off, {"post_fee"})

    def test_clean_overrides_drops_unknown_required_and_non_bool(self):
        cleaned = clean_overrides(
            {
                "uom": False,             # valid optional key
                "units": False,           # required -> dropped
                "made_up": True,          # unknown -> dropped
                "rate": "banana",         # not boolean-ish -> dropped
                "discount": "0",          # string "0" -> parsed False
            }
        )
        self.assertEqual(cleaned, {"uom": False, "discount": False})

    def test_resolve_layers_company_and_preview_overrides(self):
        self.company = Company(
            legal_name="X", ntn="1", invoice_field_visibility={"uom": False}
        )
        show = resolve_visibility(self.company)
        self.assertFalse(show["uom"])
        # Preview overrides sit on top of the stored state...
        show = resolve_visibility(self.company, {"uom": True, "rate": False})
        self.assertTrue(show["uom"])
        self.assertFalse(show["rate"])
        # ...but can never switch a required field off.
        show = resolve_visibility(self.company, {"fbr_qr": False})
        self.assertTrue(show["fbr_qr"])

    def test_store_overrides_splits_post_fee_and_drops_default_values(self):
        show = registry_defaults()
        show["uom"] = False
        show["post_fee"] = True
        overrides, post_fee = store_overrides(show)
        self.assertEqual(overrides, {"uom": False})
        self.assertTrue(post_fee)


class AmountInWordsTests(unittest.TestCase):
    def test_major_and_paise(self):
        words = amount_in_words(Decimal("18493853.26")).lower()
        self.assertIn("eighteen million", words)
        self.assertIn("four hundred and ninety-three thousand", words)
        self.assertIn("twenty-six paise only", words)

    def test_round_number(self):
        self.assertTrue(
            amount_in_words(Decimal("59000")).lower().endswith("only.")
        )
        self.assertIn("fifty-nine thousand", amount_in_words(Decimal("59000")).lower())

    def test_zero(self):
        self.assertIn("zero", amount_in_words(Decimal("0")).lower())
