"""Payload-level tests for the "man" conversion (1 man = the product's own
kg-per-man value; 40 kg is only the default/fallback).

Covers the two worked examples plus the guarantees that matter:
- a man line reaches FBR as kg + "KG" with value/tax untouched,
- a non-man invoice payload is byte-for-byte identical to before,
- a man line that somehow still carries a man unit is blocked.

No live FBR call: the payload is built directly from the serializer.
"""

import json
from datetime import date
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase

from companies.models import Company
from fbr.serializers import invoice_to_fbr_payload
from invoices.models import Invoice, InvoiceItem


def _company(ntn):
    user = get_user_model().objects.create_user(email=f"{ntn}@example.com", password="x")
    return Company.objects.create(
        owner=user, legal_name=f"Co {ntn}", ntn=ntn, address="1 Main Street",
        province="Punjab", is_active=True, fbr_environment="sandbox",
        fbr_api_token="token",
    )


def _invoice(company, ref):
    return Invoice.objects.create(
        company=company, invoice_ref_no=ref, invoice_date=date(2026, 8, 1),
        invoice_type=Invoice.InvoiceType.SALE, buyer_ntn_cnic="1234567",
        buyer_business_name="Buyer Co", buyer_registration_type="Registered",
        buyer_province="Punjab", buyer_address="2 Market Road",
    )


def _man_line(invoice, quantity, unit_price, uom="man", rate="18", kg_per_man=None):
    item = InvoiceItem(
        invoice=invoice, product_description="Cotton", hs_code="5205.1100",
        sale_type="Goods", uom=uom, rate=rate, quantity=Decimal(quantity),
        unit_price=Decimal(unit_price),
    )
    # The invoice form carries the product's kg-per-man onto the line.
    item.kg_per_man_input = Decimal(kg_per_man) if kg_per_man is not None else None
    item.calculate_values()
    item.save()
    invoice.recalculate_totals()
    invoice.save()
    return item


class ManLinePayloadTests(TestCase):
    def setUp(self):
        self.company = _company("3310276810001")

    def test_example_a_one_man_40000_18pct(self):
        invoice = _invoice(self.company, "MAN-A")
        item = _man_line(invoice, "1", "40000.00")
        entry = invoice_to_fbr_payload(invoice)["items"][0]

        # FBR sees kg quantity and the KG uoM, value untouched by conversion.
        self.assertEqual(entry["quantity"], Decimal("40.000"))
        self.assertEqual(entry["uoM"], "KG")
        self.assertEqual(entry["valueSalesExcludingST"], Decimal("40000.00"))
        self.assertEqual(entry["salesTaxApplicable"], Decimal("7200.00"))
        self.assertEqual(entry["totalValues"], Decimal("47200.00"))

        # The stored line keeps the entered man quantity/rate + snapshot.
        item.refresh_from_db()
        self.assertEqual(item.quantity, Decimal("1.000000"))
        self.assertEqual(item.unit_price, Decimal("40000.000000"))
        self.assertEqual(item.entered_unit, "man")
        self.assertEqual(item.conversion_factor, Decimal("40.000000"))
        self.assertEqual(item.quantity_in_kg, Decimal("40.000000"))

    def test_example_b_790_5_man_18500(self):
        invoice = _invoice(self.company, "MAN-B")
        _man_line(invoice, "790.5", "18500.00", rate="0")
        entry = invoice_to_fbr_payload(invoice)["items"][0]

        self.assertEqual(entry["quantity"], Decimal("31620.000"))
        self.assertEqual(entry["uoM"], "KG")
        self.assertEqual(entry["valueSalesExcludingST"], Decimal("14624250.00"))

    def test_alias_and_case_still_convert(self):
        invoice = _invoice(self.company, "MAN-ALIAS")
        _man_line(invoice, "0.5", "1000.00", uom="MaUnD", rate="0")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(entry["quantity"], Decimal("20.000"))
        self.assertEqual(entry["uoM"], "KG")

    def test_per_product_factor_example_a_37_324(self):
        # Worked example A: 1 man @ 37.324 kg -> quantity 37.324, KG, and the
        # value/tax are completely untouched by the conversion.
        invoice = _invoice(self.company, "MAN-PGA")
        _man_line(invoice, "1", "40000.00", kg_per_man="37.324")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(entry["quantity"], Decimal("37.324"))
        self.assertEqual(entry["uoM"], "KG")
        self.assertEqual(entry["valueSalesExcludingST"], Decimal("40000.00"))
        self.assertEqual(entry["salesTaxApplicable"], Decimal("7200.00"))

    def test_per_product_factor_example_b_29_504_622(self):
        # Worked example B: 790.5 man @ 37.324 kg = 29,504.622 kg.
        invoice = _invoice(self.company, "MAN-PGB")
        _man_line(invoice, "790.5", "18500.00", rate="0", kg_per_man="37.324")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        self.assertEqual(entry["quantity"], Decimal("29504.6220"))
        self.assertEqual(entry["uoM"], "KG")
        self.assertEqual(entry["valueSalesExcludingST"], Decimal("14624250.00"))

    def test_kg_payload_quantity_caps_at_four_decimals_half_up(self):
        # 6-dp quantity x 3-dp factor can exceed 4 decimals: the wire value is
        # capped at 4 decimals, ROUND HALF UP, and the value never changes.
        invoice = _invoice(self.company, "MAN-PG4")
        item = _man_line(invoice, "0.000123", "1000.00", rate="0", kg_per_man="37.324")
        entry = invoice_to_fbr_payload(invoice)["items"][0]
        # 0.000123 x 37.324 = 0.004590852 -> 0.0046 (HALF UP at 4dp).
        self.assertEqual(entry["quantity"], Decimal("0.0046"))
        self.assertEqual(item.quantity_in_kg, Decimal("0.004590852"))

    def test_non_man_payload_is_byte_for_byte_unchanged(self):
        invoice = _invoice(self.company, "KG-1")
        item = InvoiceItem(
            invoice=invoice, product_description="Widget", hs_code="8471.3000",
            sale_type="Goods", uom="Kg", rate="18", quantity=Decimal("2"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        invoice.recalculate_totals()
        invoice.save()

        payload = invoice_to_fbr_payload(invoice)
        entry = payload["items"][0]
        # Non-man unit passes straight through, snapshot stays no-op.
        self.assertEqual(entry["uoM"], "Kg")
        self.assertEqual(entry["quantity"], Decimal("2.000"))
        item.refresh_from_db()
        self.assertEqual(item.entered_unit, "")
        self.assertEqual(item.conversion_factor, Decimal("1.000000"))
        self.assertIsNone(item.quantity_in_kg)

        # Simulate the pre-feature behaviour by feeding the same fields to a
        # hand-built payload dict; it must serialise identically.
        self.assertEqual(
            json.dumps(payload, sort_keys=True, default=str),
            json.dumps(_legacy_payload(invoice, item), sort_keys=True, default=str),
        )


class UnconvertedManSafetyTests(TestCase):
    def setUp(self):
        self.company = _company("3310276810002")

    def test_payload_with_raw_man_unit_is_blocked(self):
        from fbr.exceptions import LocalValidationError

        invoice = _invoice(self.company, "MAN-RAW")
        item = InvoiceItem(
            invoice=invoice, product_description="Cotton", hs_code="5205.1100",
            sale_type="Goods", uom="man", rate="18", quantity=Decimal("1"),
            unit_price=Decimal("40000.00"),
        )
        item.save()  # deliberately NOT calculate_values: no snapshot
        invoice.recalculate_totals()
        invoice.save()

        with self.assertRaises(LocalValidationError) as ctx:
            invoice_to_fbr_payload(invoice)
        self.assertTrue(any("man" in e for e in ctx.exception.errors))


def _legacy_payload(invoice, item):
    """The exact payload the codebase produced before man support: uom and
    quantity taken straight from the stored line, no conversion."""
    from fbr.serializers import format_rate, _money, _qty, sale_type_payload_value

    value = _money(item.value_sales_excluding_tax)
    tax = _money(item.sales_tax)
    total = value + tax + _money(item.further_tax) + _money(item.extra_tax) \
        + _money(item.fed_payable) - _money(item.discount) \
        - _money(item.sales_tax_withheld_at_source)
    company = invoice.company
    return {
        "invoiceType": "Sale Invoice",
        "invoiceDate": invoice.invoice_date.isoformat(),
        "sellerNTNCNIC": company.ntn,
        "sellerBusinessName": company.legal_name,
        "sellerProvince": company.province,
        "sellerAddress": company.address,
        "buyerBusinessName": invoice.buyer_business_name,
        "buyerProvince": invoice.buyer_province,
        "buyerAddress": invoice.buyer_address,
        "buyerRegistrationType": invoice.buyer_registration_type,
        "buyerNTNCNIC": invoice.buyer_ntn_cnic,
        "items": [
            {
                "hsCode": item.hs_code,
                "productDescription": item.product_description,
                "rate": format_rate(item.rate),
                "uoM": item.uom,
                "quantity": _qty(item.quantity),
                "totalValues": total,
                "valueSalesExcludingST": value,
                "fixedNotifiedValueOrRetailPrice": _money(
                    item.fixed_notified_value_or_retail_price
                ),
                "salesTaxApplicable": tax,
                "salesTaxWithheldAtSource": _money(item.sales_tax_withheld_at_source),
                "extraTax": _money(item.extra_tax),
                "furtherTax": _money(item.further_tax),
                "fedPayable": _money(item.fed_payable),
                "discount": _money(item.discount),
                "saleType": sale_type_payload_value(item.sale_type),
            }
        ],
        "invoiceRefNo": invoice.invoice_ref_no,
    }
