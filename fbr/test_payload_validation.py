"""Tests for the final FBR payload validation gate (fbr/payload_validator.py).

Covers the production payload rules: required/empty fields, invoice-type
conditional fields, Production vs Sandbox scenarioId handling, item field
rules, numeric/date/type validation, optional-field handling, multi-item
payloads, financial consistency, and naming consistency.
"""

import copy
import json
from datetime import date
from decimal import Decimal
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.utils import timezone

from companies.models import Company
from fbr.exceptions import LocalValidationError
from fbr.payload_validator import ensure_payload_valid, validate_fbr_payload
from fbr.serializers import invoice_to_fbr_payload
from fbr.services import validate_invoice
from invoices.models import Invoice, InvoiceItem


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self):
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


VALIDATE_OK = {"validationResponse": {"statusCode": "00", "status": "Valid"}}


def valid_sale_payload():
    """The corrected Production payload for the example from the brief."""
    return {
        "invoiceType": "Sale Invoice",
        "invoiceDate": "2025-04-21",
        "sellerNTNCNIC": "I397236",
        "sellerBusinessName": "Company 8",
        "sellerProvince": "Sindh",
        "sellerAddress": "Karachi",
        "buyerNTNCNIC": "4899542",
        "buyerBusinessName": "FERTILIZER MANUFAC IRS NEW",
        "buyerProvince": "Sindh",
        "buyerAddress": "Karachi",
        "buyerRegistrationType": "Unregistered",
        "items": [
            {
                "hsCode": "0101.2100",
                "productDescription": "product Description",
                "rate": "18%",
                "uoM": "Numbers, pieces, units",
                "quantity": Decimal("1.000"),
                "totalValues": Decimal("1300.00"),
                "valueSalesExcludingST": Decimal("1000.00"),
                "fixedNotifiedValueOrRetailPrice": Decimal("0.00"),
                "salesTaxApplicable": Decimal("180.00"),
                "salesTaxWithheldAtSource": Decimal("0.00"),
                "extraTax": Decimal("0.00"),
                "furtherTax": Decimal("120.00"),
                "sroScheduleNo": "SRO123",
                "fedPayable": Decimal("0.00"),
                "discount": Decimal("0.00"),
                "saleType": "Goods at standard rate (default)",
            }
        ],
    }


class PayloadValidatorHeaderTests(TestCase):
    """1-3: valid payload, missing required field, empty required field."""

    def test_valid_sale_invoice_production_payload_passes(self):
        errors, warnings = validate_fbr_payload(
            valid_sale_payload(), environment="production"
        )
        self.assertEqual(errors, [])

    def test_missing_required_field_is_an_error(self):
        payload = valid_sale_payload()
        del payload["buyerBusinessName"]
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertIn("ERROR buyerBusinessName: required field is missing.", errors)

    def test_empty_required_field_is_an_error(self):
        for field in ("sellerAddress", "invoiceDate", "buyerRegistrationType"):
            with self.subTest(field=field):
                payload = valid_sale_payload()
                payload[field] = ""
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertTrue(
                    any(line.startswith(f"ERROR {field}:") for line in errors),
                    errors,
                )

    def test_whitespace_only_required_field_is_treated_as_empty(self):
        payload = valid_sale_payload()
        payload["sellerBusinessName"] = "   "
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any(line.startswith("ERROR sellerBusinessName:") for line in errors)
        )

    def test_invalid_invoice_type_is_an_error(self):
        payload = valid_sale_payload()
        payload["invoiceType"] = "Proforma Invoice"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("invoiceType" in line for line in errors))

    def test_invalid_buyer_registration_type_is_an_error(self):
        payload = valid_sale_payload()
        payload["buyerRegistrationType"] = "Semi Registered"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any(line.startswith("ERROR buyerRegistrationType:") for line in errors)
        )

    def test_buyer_ntn_required_for_registered_buyer(self):
        payload = valid_sale_payload()
        payload["buyerRegistrationType"] = "Registered"
        payload["buyerNTNCNIC"] = ""
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertIn("ERROR buyerNTNCNIC: required for a Registered buyer.", errors)

    def test_invalid_province_is_an_error(self):
        payload = valid_sale_payload()
        payload["buyerProvince"] = "Karachi"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("buyerProvince" in line for line in errors))


class PayloadValidatorInvoiceTypeRuleTests(TestCase):
    """4-5: invoiceRefNo rules per invoice type."""

    def test_debit_note_without_invoice_ref_no_is_blocked(self):
        payload = valid_sale_payload()
        payload["invoiceType"] = "Debit Note"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any(
                line.startswith("ERROR invoiceRefNo:") and "Debit Note" in line
                for line in errors
            ),
            errors,
        )

    def test_debit_note_with_ref_passes(self):
        payload = valid_sale_payload()
        payload["invoiceType"] = "Debit Note"
        payload["invoiceRefNo"] = "DN-2025-001"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])

    def test_sale_invoice_empty_ref_is_warning_not_error(self):
        payload = valid_sale_payload()
        payload["invoiceRefNo"] = ""
        errors, warnings = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])
        self.assertTrue(any("invoiceRefNo" in line for line in warnings))

    def test_sale_invoice_without_ref_passes(self):
        payload = valid_sale_payload()
        self.assertNotIn("invoiceRefNo", payload)
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])


class PayloadValidatorScenarioIdTests(TestCase):
    """6-7: scenarioId must never reach Production, is allowed in Sandbox."""

    def test_production_payload_with_scenario_id_is_critical(self):
        payload = valid_sale_payload()
        payload["scenarioId"] = "SN001"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any(line.startswith("CRITICAL scenarioId:") for line in errors), errors
        )

    def test_ensure_payload_valid_blocks_scenario_id_in_production(self):
        payload = valid_sale_payload()
        payload["scenarioId"] = "SN001"
        with self.assertRaises(LocalValidationError) as ctx:
            ensure_payload_valid(payload, environment="production")
        self.assertTrue(
            any("scenarioId" in line for line in ctx.exception.errors)
        )

    def test_sandbox_payload_with_scenario_id_is_not_blocked(self):
        payload = valid_sale_payload()
        payload["scenarioId"] = "SN001"
        errors, warnings = validate_fbr_payload(payload, environment="sandbox")
        self.assertEqual(errors, [])
        self.assertTrue(any("scenarioId" in line for line in warnings))

    def test_serializer_never_emits_scenario_id(self):
        # Even a legacy invoice carrying scenario_id in the DB never sends it.
        user = get_user_model().objects.create_user(email="p1@example.com", password="x")
        company = Company.objects.create(
            owner=user, legal_name="Co", ntn="1234567",
            address="A", province="Punjab",
        )
        invoice = Invoice.objects.create(
            company=company, invoice_date=timezone.localdate(),
            invoice_type=Invoice.InvoiceType.SALE, scenario_id="SN001",
            buyer_ntn_cnic="4899542", buyer_business_name="Buyer",
            buyer_registration_type="Registered", buyer_province="Punjab",
            buyer_address="Road",
        )
        payload = invoice_to_fbr_payload(invoice)
        self.assertNotIn("scenarioId", payload)


class PayloadValidatorTypeTests(TestCase):
    """8-10: invalid numeric values, invalid dates, invalid item fields."""

    def test_invalid_numeric_value_is_an_error(self):
        payload = valid_sale_payload()
        payload["items"][0]["quantity"] = "abc"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any("items[0].quantity" in line and "not a valid numeric" in line
                for line in errors),
            errors,
        )

    def test_negative_amount_is_an_error(self):
        payload = valid_sale_payload()
        payload["items"][0]["discount"] = Decimal("-5.00")
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("items[0].discount" in line for line in errors))

    def test_zero_quantity_is_an_error(self):
        payload = valid_sale_payload()
        payload["items"][0]["quantity"] = Decimal("0")
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any("quantity" in line and "greater than zero" in line
                for line in errors)
        )

    def test_invalid_date_format_is_an_error(self):
        for bad in ("21-04-2025", "2025/04/21", "21 April 2025", 20250421):
            with self.subTest(value=bad):
                payload = valid_sale_payload()
                payload["invoiceDate"] = bad
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertTrue(
                    any(line.startswith("ERROR invoiceDate:") for line in errors),
                    errors,
                )

    def test_impossible_calendar_date_is_an_error(self):
        payload = valid_sale_payload()
        payload["invoiceDate"] = "2025-13-01"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("invoiceDate" in line for line in errors))

    def test_malformed_hs_code_is_an_error(self):
        for bad in ("01012100", "AB01.2100", "0101.21"):
            with self.subTest(code=bad):
                payload = valid_sale_payload()
                payload["items"][0]["hsCode"] = bad
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertTrue(
                    any("items[0].hsCode" in line for line in errors), errors
                )

    def test_hs_code_must_stay_a_string(self):
        payload = valid_sale_payload()
        payload["items"][0]["hsCode"] = 101.2100
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("hsCode" in line and "string" in line for line in errors))

    def test_unknown_uom_is_an_error(self):
        payload = valid_sale_payload()
        payload["items"][0]["uoM"] = "Boxes of a dozen"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("items[0].uoM" in line for line in errors))

    def test_official_fbr_uom_values_are_accepted(self):
        for uom in ("Numbers, pieces, units", "MT", "KG", "Each"):
            with self.subTest(uom=uom):
                payload = valid_sale_payload()
                payload["items"][0]["uoM"] = uom
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertEqual(errors, [], uom)

    def test_lowercase_uom_key_is_flagged_as_misspelled(self):
        payload = valid_sale_payload()
        payload["items"][0]["uom"] = payload["items"][0].pop("uoM")
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any("misspelled" in line and "'uoM'" in line for line in errors), errors
        )

    def test_rate_must_be_a_percentage_string_or_exempt(self):
        for bad in (18, "18", "eighteen percent"):
            with self.subTest(rate=bad):
                payload = valid_sale_payload()
                payload["items"][0]["rate"] = bad
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertTrue(any("items[0].rate" in line for line in errors))
        for good in ("18%", "0.5%", "Exempt"):
            with self.subTest(rate=good):
                payload = valid_sale_payload()
                payload["items"][0]["rate"] = good
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertEqual(errors, [])

    def test_missing_item_field_is_reported_per_item(self):
        payload = valid_sale_payload()
        del payload["items"][0]["salesTaxApplicable"]
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertIn(
            "ERROR items[0].salesTaxApplicable: required field is missing.", errors
        )


class PayloadValidatorOptionalFieldTests(TestCase):
    """11: empty optional fields warn but never block."""

    def test_empty_optional_fields_are_warnings_only(self):
        payload = valid_sale_payload()
        payload["items"][0]["sroScheduleNo"] = ""
        payload["items"][0]["sroItemSerialNo"] = ""
        errors, warnings = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])
        self.assertTrue(any("sroScheduleNo" in line for line in warnings))
        self.assertTrue(any("sroItemSerialNo" in line for line in warnings))

    def test_serializer_omits_empty_optional_fields(self):
        user = get_user_model().objects.create_user(email="p2@example.com", password="x")
        company = Company.objects.create(
            owner=user, legal_name="Co", ntn="1234567",
            address="A", province="Punjab",
        )
        invoice = Invoice.objects.create(
            company=company, invoice_date=timezone.localdate(),
            buyer_ntn_cnic="4899542", buyer_business_name="Buyer",
            buyer_registration_type="Registered", buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice, product_description="Widget", hs_code="8471.3000",
            sale_type="Goods", uom="Each", rate=Decimal("18.00"),
            quantity=Decimal("1.000"), unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        payload = invoice_to_fbr_payload(invoice)
        self.assertNotIn("invoiceRefNo", payload)
        self.assertNotIn("sroScheduleNo", payload["items"][0])
        self.assertNotIn("sroItemSerialNo", payload["items"][0])


class PayloadValidatorMultiItemAndConsistencyTests(TestCase):
    """12-13: multiple items and financial consistency."""

    def test_multiple_items_are_each_validated(self):
        payload = valid_sale_payload()
        good_item = copy.deepcopy(payload["items"][0])
        bad_item = copy.deepcopy(payload["items"][0])
        bad_item["hsCode"] = ""
        payload["items"] = [good_item, bad_item]
        errors, _ = validate_fbr_payload(payload, environment="production")
        # The error names the second item specifically.
        self.assertTrue(any("items[1].hsCode" in line for line in errors), errors)
        self.assertFalse(any("items[0].hsCode" in line for line in errors))

    def test_empty_items_list_is_an_error(self):
        payload = valid_sale_payload()
        payload["items"] = []
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("items" in line for line in errors))

    def test_financial_inconsistency_is_a_production_warning(self):
        # The composition rule is the project's own calculation, not an
        # explicitly documented FBR formula, so Production reports it without
        # blocking a potentially legitimate invoice.
        payload = valid_sale_payload()
        # 1000 + 180 + 120 = 1300 is consistent; 1500 is not.
        payload["items"][0]["totalValues"] = Decimal("1500.00")
        errors, warnings = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])
        self.assertTrue(
            any(
                "items[0].totalValues" in line and "inconsistent" in line
                for line in warnings
            ),
            warnings,
        )

    def test_financial_inconsistency_still_blocks_in_sandbox(self):
        # Sandbox keeps the pre-existing blocking behaviour.
        payload = valid_sale_payload()
        payload["items"][0]["totalValues"] = Decimal("1500.00")
        errors, _ = validate_fbr_payload(payload, environment="sandbox")
        self.assertTrue(
            any(
                "items[0].totalValues" in line and "inconsistent" in line
                for line in errors
            ),
            errors,
        )

    def test_financially_consistent_item_passes(self):
        payload = valid_sale_payload()
        payload["items"][0]["totalValues"] = Decimal("1300.00")
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])

    def test_fbr_fixed_compound_and_unparsed_rate_descriptions_are_preserved(self):
        for rate in (
            "Rs.3",
            "18% along with rupees 60 per kilogram",
            "Rs. 4 per 40 units",
        ):
            with self.subTest(rate=rate):
                payload = valid_sale_payload()
                payload["items"][0]["rate"] = rate
                errors, _ = validate_fbr_payload(payload, environment="production")
                self.assertFalse(
                    any("items[0].rate:" in error for error in errors), errors
                )


class PayloadValidatorNamingTests(TestCase):
    """Naming consistency: misspelled fields are flagged, never duplicated."""

    def test_misspelled_buyer_registration_type_is_flagged(self):
        payload = valid_sale_payload()
        payload["buyeRegistrationType"] = payload.pop("buyerRegistrationType")
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(
            any("buyeRegistrationType" in line and "buyerRegistrationType" in line
                for line in errors),
            errors,
        )

    def test_unknown_field_in_production_is_an_error(self):
        payload = valid_sale_payload()
        payload["extraField"] = "x"
        errors, _ = validate_fbr_payload(payload, environment="production")
        self.assertTrue(any("extraField" in line for line in errors))

    def test_unknown_field_in_sandbox_is_a_warning(self):
        payload = valid_sale_payload()
        payload["extraField"] = "x"
        errors, warnings = validate_fbr_payload(payload, environment="sandbox")
        self.assertEqual(errors, [])
        self.assertTrue(any("extraField" in line for line in warnings))


class PayloadGateIntegrationTests(TestCase):
    """The gate sits before the HTTP request: invalid payloads never reach FBR."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="gate-owner@example.com", password="x"
        )
        self.user.account_status = "active"
        self.user.is_email_verified = True
        self.user.save()
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Gate Trading",
            ntn="I397236",
            address="Main Road",
            province="Punjab",
            is_active=True,
            fbr_environment="production",
            fbr_api_token="token-G",
            connection_status=Company.ConnectionStatus.VERIFIED,
        )

    def make_invoice(self, ref, **item_overrides):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=timezone.localdate(),
            invoice_type=Invoice.InvoiceType.SALE,
            buyer_ntn_cnic="4899542",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Each",
            rate=Decimal("18.00"),
            quantity=Decimal("1.000"),
            unit_price=Decimal("1000.00"),
        )
        item.calculate_values()
        for field, value in item_overrides.items():
            setattr(item, field, value)
        item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    def test_consistent_invoice_passes_the_gate_to_fbr(self):
        invoice = self.make_invoice("GATE-OK")
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(VALIDATE_OK)
            validate_invoice(invoice, self.user)
        self.assertTrue(opener.called)

    def test_inconsistent_totals_warn_but_do_not_block_production(self):
        invoice = self.make_invoice("GATE-BAD")
        # invoice_to_fbr_payload now derives totalValues from the rounded wire
        # components, so a stored line can no longer disagree with itself. An
        # inconsistent total only reaches the gate from outside the builder
        # (a hand-built or machine payload), which is what this check guards.
        payload = invoice_to_fbr_payload(invoice)
        payload["items"][0]["totalValues"] = Decimal("9999.00")
        errors, warnings = validate_fbr_payload(payload, environment="production")
        self.assertEqual(errors, [])
        self.assertTrue(
            any("totalValues" in line for line in warnings), warnings
        )
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(VALIDATE_OK)
            validate_invoice(invoice, self.user)
        self.assertTrue(opener.called)

    def test_invalid_uom_blocks_before_any_http_request(self):
        invoice = self.make_invoice("GATE-UOM", uom="Handfuls")
        with mock.patch("fbr.client.urlopen") as opener:
            with self.assertRaises(LocalValidationError):
                validate_invoice(invoice, self.user)
        opener.assert_not_called()

    def test_debit_note_without_ref_is_blocked_locally(self):
        invoice = self.make_invoice("", )
        invoice.invoice_type = Invoice.InvoiceType.DEBIT
        invoice.save(update_fields=["invoice_type", "updated_at"])
        with mock.patch("fbr.client.urlopen") as opener:
            with self.assertRaises(LocalValidationError):
                validate_invoice(invoice, self.user)
        opener.assert_not_called()

    def test_credentials_never_appear_in_validation_errors(self):
        invoice = self.make_invoice("GATE-SECRET", uom="Handfuls")
        with mock.patch("fbr.client.urlopen"):
            with self.assertRaises(LocalValidationError) as ctx:
                validate_invoice(invoice, self.user)
        joined = " ".join(ctx.exception.errors)
        self.assertNotIn("token-G", joined)
