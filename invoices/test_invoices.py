from datetime import date
from decimal import Decimal
from unittest.mock import patch
import io
import json
import re

from django.conf import settings
from django.contrib.auth import get_user_model
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import SimpleTestCase, TestCase
from django.urls import reverse
from django.utils import timezone

from reportlab.lib.units import mm
from reportlab.pdfgen import canvas
from reportlab.platypus import Spacer

from companies.forms import CompanySettingsForm
from companies.models import Company
from customers.models import Customer
from fbr.client import DecimalEncoder

from invoices.models import Invoice, InvoiceItem
from invoices.pdf import (
    MAX_BOTTOM_GAP,
    QRCodeFlowable,
    _BottomSpacer,
    build_invoice_pdf,
    format_strn,
)


def _pdf_page_count(pdf):
    """Count pages without pulling in a PDF reader: the document is built with
    pageCompression=0, so ReportLab writes one plain ``/Type /Page`` dictionary
    per page (the page tree itself is ``/Type /Pages``)."""
    return len(re.findall(rb"/Type\s*/Page[^s]", pdf))


class InvoiceTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )
        self.other_user = get_user_model().objects.create_user(
            email="other@example.com", password="A-strong-password-123"
        )
        self.other_company = Company.objects.create(
            owner=self.other_user,
            legal_name="Other Trading",
            ntn="7654321",
            address="Other Road",
            province="Sindh",
        )

    def test_create_invoice_renders_requested_sections(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Invoice Details")
        self.assertContains(response, "Item Details")
        self.assertContains(response, "Items table")
        self.assertContains(response, "Validate with FBR")
        self.assertContains(response, "preview-items-body")
        self.assertContains(response, "toast-region")

    def test_create_invoice_only_embeds_logged_in_company_customers(self):
        Customer.objects.create(
            company=self.company,
            business_name="Visible Buyer",
            ntn_cnic="7654321",
            registration_type="registered",
            province="Punjab",
            address="Buyer Road",
        )
        Customer.objects.create(
            company=self.other_company,
            business_name="Hidden Buyer",
            ntn_cnic="1234567",
            registration_type="registered",
            province="Sindh",
            address="Other Road",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        customers = response.context["customers"]
        self.assertIn("Visible Buyer", [entry["business_name"] for entry in customers])
        self.assertNotIn(
            "Hidden Buyer", [entry["business_name"] for entry in customers]
        )

    def test_item_calculation_uses_decimal_values(self):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_date="2026-08-23",
            buyer_ntn_cnic="7654321",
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
            uom="Numbers, pieces, units",
            rate=Decimal("18.00"),
            quantity=Decimal("2"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        self.assertEqual(item.value_sales_excluding_tax, Decimal("200.00"))
        self.assertEqual(item.sales_tax, Decimal("36.00"))
        self.assertEqual(item.total_values, Decimal("236.00"))

    def test_invoice_create_assigns_company_and_calculates_totals(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:create"),
            {
                "invoice_ref_no": "INV-1",
                "invoice_date": timezone.localdate().isoformat(),
                "invoice_type": "sale_invoice",
                "buyer_ntn_cnic": "7654321",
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
                "items-0-quantity": "2",
                "items-0-unit_price": "100",
                "items-0-further_tax": "0",
                "items-0-extra_tax": "0",
                "items-0-fed_payable": "0",
                "items-0-discount": "0",
            },
        )
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(invoice_ref_no="INV-1")
        self.assertEqual(invoice.company, self.company)
        self.assertEqual(invoice.grand_total, Decimal("236.00"))

    def test_save_draft_keeps_draft_status(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:create"), self.invoice_payload(save_draft="1")
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Invoice.objects.get(invoice_ref_no="DRAFT-1").status, Invoice.Status.DRAFT
        )

    def blank_item_row(self, index, **overrides):
        """What the page posts for an untouched "New line item" row: every
        field the user types into is blank, while the tax/discount inputs keep
        the rendered 0.00 default (the JS rewrites further_tax back to 0.00).
        The disabled calculated fields are not submitted at all."""
        row = {
            f"items-{index}-id": "",
            f"items-{index}-product_master": "",
            f"items-{index}-sale_type": "",
            f"items-{index}-hs_code": "",
            f"items-{index}-product_description": "",
            f"items-{index}-rate": "",
            f"items-{index}-uom": "",
            f"items-{index}-quantity": "",
            f"items-{index}-unit_price": "",
            f"items-{index}-further_tax": "0.00",
            f"items-{index}-fixed_notified_value_or_retail_price": "0.00",
            f"items-{index}-sales_tax_withheld_at_source": "0.00",
            f"items-{index}-extra_tax": "0.00",
            f"items-{index}-fed_payable": "0.00",
            f"items-{index}-discount": "0.00",
            f"items-{index}-sro_schedule_no": "",
            f"items-{index}-sro_item_serial_no": "",
        }
        row.update(overrides)
        return row

    def test_untouched_extra_blank_line_is_ignored(self):
        """One real line plus an empty extra line saves normally."""
        self.client.force_login(self.user)
        payload = self.invoice_payload(
            invoice_ref_no="BLANK-EXTRA-1",
            **{"items-TOTAL_FORMS": "2", **self.blank_item_row(1)},
        )
        response = self.client.post(reverse("invoices:create"), payload)
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(invoice_ref_no="BLANK-EXTRA-1")
        self.assertEqual(invoice.items.count(), 1)
        self.assertEqual(invoice.grand_total, Decimal("236.00"))

    def test_blank_extra_line_with_cleared_zero_defaults_is_ignored(self):
        """Deleting even the 0.00 defaults leaves the line empty."""
        self.client.force_login(self.user)
        blank = self.blank_item_row(
            1,
            **{
                "items-1-further_tax": "",
                "items-1-extra_tax": "",
                "items-1-fed_payable": "",
                "items-1-discount": "",
                "items-1-sales_tax_withheld_at_source": "",
                "items-1-fixed_notified_value_or_retail_price": "",
            },
        )
        payload = self.invoice_payload(
            invoice_ref_no="BLANK-EXTRA-2", **{"items-TOTAL_FORMS": "2", **blank}
        )
        response = self.client.post(reverse("invoices:create"), payload)
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(invoice_ref_no="BLANK-EXTRA-2")
        self.assertEqual(invoice.items.count(), 1)

    def test_partially_filled_extra_line_is_still_validated(self):
        """A line the user started must report the missing required fields."""
        self.client.force_login(self.user)
        payload = self.invoice_payload(
            invoice_ref_no="BLANK-EXTRA-3",
            **{
                "items-TOTAL_FORMS": "2",
                **self.blank_item_row(1, **{"items-1-product_description": "Half"}),
            },
        )
        response = self.client.post(reverse("invoices:create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This invoice could not be saved")
        self.assertFalse(Invoice.objects.filter(invoice_ref_no="BLANK-EXTRA-3").exists())

    def test_two_filled_lines_save(self):
        self.client.force_login(self.user)
        payload = self.invoice_payload(
            invoice_ref_no="TWO-LINES-1",
            **{
                "items-TOTAL_FORMS": "2",
                "items-1-product_description": "Bolt",
                "items-1-hs_code": "7318.1500",
                "items-1-sale_type": "Goods",
                "items-1-uom": "Numbers, pieces, units",
                "items-1-rate": "18",
                "items-1-quantity": "1",
                "items-1-unit_price": "12.123456",
            },
        )
        response = self.client.post(reverse("invoices:create"), payload)
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(invoice_ref_no="TWO-LINES-1")
        self.assertEqual(invoice.items.count(), 2)
        # 2 x 100 @ 18% = 236.00, plus 12.123456 @ 18% = 14.305678
        self.assertEqual(invoice.grand_total, Decimal("250.305678"))

    def test_edit_page_untouched_extra_line_keeps_single_item(self):
        invoice = self.create_draft_via_post("EDIT-BLANK-EXTRA")
        item = invoice.items.get()
        self.client.force_login(self.user)
        payload = self.invoice_payload(
            invoice_ref_no="EDIT-BLANK-EXTRA",
            **{
                "items-TOTAL_FORMS": "2",
                "items-INITIAL_FORMS": "1",
                "items-0-id": str(item.pk),
                **self.blank_item_row(1),
            },
        )
        response = self.client.post(reverse("invoices:edit", args=[invoice.pk]), payload)
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.items.count(), 1)
        self.assertEqual(invoice.grand_total, Decimal("236.00"))

    def test_create_form_renders_one_initial_item_row(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, "items-0-product_description")

    def test_create_page_offers_exempt_goods_sale_type(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, 'value="Exempt goods"')

    def test_create_page_offers_cotton_ginners_sale_type(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, 'value="Cotton ginners"')

    def test_cotton_ginners_payload_exact_and_sn009_mapping(self):
        from fbr.serializers import (
            invoice_to_fbr_payload,
            scenario_id_for_sale_type,
        )

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="COTTON-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Registered Cotton Spinner",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Raw Cotton",
            hs_code="5201.0000",
            sale_type="Cotton ginners",
            uom="Kg",
            rate=Decimal("18"),
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        payload = invoice_to_fbr_payload(invoice)
        self.assertEqual(payload["items"][0]["saleType"], "Cotton ginners")
        self.assertEqual(payload["items"][0]["rate"], "18%")
        self.assertEqual(scenario_id_for_sale_type("Cotton ginners"), "SN009")

    def test_exempt_goods_sale_type_reaches_fbr_payload_unchanged(self):
        from fbr.serializers import invoice_to_fbr_payload

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="EXEMPT-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Sixth Schedule Widget",
            hs_code="8471.3000",
            sale_type="Exempt goods",
            uom="Numbers, pieces, units",
            rate=Decimal("0"),
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        payload = invoice_to_fbr_payload(invoice)
        self.assertEqual(payload["items"][0]["saleType"], "Exempt goods")

    def test_goods_sale_type_maps_to_fbr_standard_rate_value(self):
        """UI label "Goods" must reach the FBR payload as the full saleType string."""
        from fbr.serializers import invoice_to_fbr_payload

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="GOODS-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Standard Rate Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Numbers, pieces, units",
            rate=Decimal("18"),
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        payload = invoice_to_fbr_payload(invoice)
        self.assertEqual(
            payload["items"][0]["saleType"], "Goods at standard rate (default)"
        )

    def test_create_page_offers_processing_conversion_sale_type(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, 'value="Processing/Conversion of Goods"')

    def test_processing_conversion_sale_type_reaches_fbr_payload_unchanged(self):
        """The literal FBR saleType string must pass through without mapping."""
        from fbr.serializers import invoice_to_fbr_payload

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="PROC-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Processing Widget",
            hs_code="8471.3000",
            sale_type="Processing/Conversion of Goods",
            uom="Numbers, pieces, units",
            rate=Decimal("18"),
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        payload = invoice_to_fbr_payload(invoice)
        self.assertEqual(
            payload["items"][0]["saleType"], "Processing/Conversion of Goods"
        )

    def test_create_page_offers_exempt_rate_choice(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, 'value="Exempt"')

    def test_exempt_rate_is_kept_literal_everywhere(self):
        from fbr.serializers import invoice_to_fbr_payload
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(
            data={
                "product_description": "Exempt Widget",
                "hs_code": "8471.3000",
                "sale_type": "Exempt goods",
                "uom": "Numbers, pieces, units",
                "rate": "Exempt",
                "quantity": "2",
                "unit_price": "100",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        # The literal string is preserved - never converted to 0.
        self.assertEqual(form.cleaned_data["rate"], "Exempt")

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="EXEMPT-RATE-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Exempt Widget",
            hs_code="8471.3000",
            sale_type="Exempt goods",
            uom="Numbers, pieces, units",
            rate=form.cleaned_data["rate"],
            quantity=Decimal("2"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        # Stored exactly as "Exempt"; calculations behave as 0% tax.
        self.assertEqual(item.rate, "Exempt")
        self.assertEqual(item.sales_tax, Decimal("0.00"))
        self.assertEqual(item.total_values, Decimal("200.00"))
        payload = invoice_to_fbr_payload(invoice)
        self.assertEqual(payload["items"][0]["rate"], "Exempt")

    def test_edit_form_prefills_exempt_rate_option(self):
        from invoices.forms import InvoiceItemForm

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="EXEMPT-EDIT-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem.objects.create(
            invoice=invoice,
            product_description="Exempt Widget",
            hs_code="8471.3000",
            sale_type="Exempt goods",
            uom="Numbers, pieces, units",
            rate="Exempt",
            quantity=Decimal("1"),
            unit_price=Decimal("50.00"),
        )
        form = InvoiceItemForm(instance=item)
        self.assertEqual(form.initial["rate"], "Exempt")

    def test_invalid_submission_shows_visible_error_summary(self):
        self.client.force_login(self.user)
        payload = self.invoice_payload()
        payload["items-TOTAL_FORMS"] = "0"
        response = self.client.post(reverse("invoices:create"), payload)
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "This invoice could not be saved")
        self.assertFalse(Invoice.objects.exists())

    @patch("fbr.services.post_json")
    def test_submit_invoice_moves_to_ready_for_fbr(self, post_json_mock):
        self.company.fbr_api_token = "test-token"
        self.company.save()
        post_json_mock.return_value = (
            200,
            {"validationResponse": {"statusCode": "00", "status": "Valid"}},
            '{"validationResponse": {"statusCode": "00", "status": "Valid"}}',
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:create"),
            self.invoice_payload(submit_invoice="1", invoice_ref_no="READY-1"),
        )
        self.assertEqual(response.status_code, 302)
        self.assertEqual(
            Invoice.objects.get(invoice_ref_no="READY-1").status,
            Invoice.Status.READY_FOR_FBR,
        )

    def invoice_payload(self, **overrides):
        payload = {
            "invoice_ref_no": "DRAFT-1",
            "invoice_date": timezone.localdate().isoformat(),
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": "7654321",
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
            "items-0-quantity": "2",
            "items-0-unit_price": "100",
            "items-0-further_tax": "0",
            "items-0-extra_tax": "0",
            "items-0-fed_payable": "0",
            "items-0-discount": "0",
        }
        payload.update(overrides)
        return payload

    def test_invoice_list_is_company_scoped(self):
        Invoice.objects.create(
            company=self.company,
            invoice_ref_no="OWN-1",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="1",
            buyer_business_name="Visible Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        Invoice.objects.create(
            company=self.other_company,
            invoice_ref_no="OTHER-1",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="2",
            buyer_business_name="Hidden Buyer",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="Road",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:list"))
        self.assertContains(response, "Visible Buyer")
        self.assertNotContains(response, "Hidden Buyer")

    def test_rejected_invoice_filter_is_scoped_and_preserves_filters(self):
        rejected = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="REJECTED-1",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="1",
            buyer_business_name="Rejected Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.REJECTED,
        )
        Invoice.objects.create(
            company=self.company,
            invoice_ref_no="DRAFT-1",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="1",
            buyer_business_name="Draft Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.DRAFT,
        )
        Invoice.objects.create(
            company=self.other_company,
            invoice_ref_no="REJECTED-OTHER",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="1",
            buyer_business_name="Other Rejected Buyer",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="Road",
            status=Invoice.Status.REJECTED,
        )
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("invoices:rejected"),
            {"q": "Rejected", "date_from": "2026-08-01", "page": 1},
        )
        self.assertContains(response, "REJECTED-1")
        self.assertNotContains(response, "DRAFT-1")
        self.assertNotContains(response, "REJECTED-OTHER")
        self.assertEqual(response.context["bulk_total"], 1)
        self.assertIn("date_from=2026-08-01", response.context["query_string"])
        self.assertContains(response, "status-badge-rejected")
        self.assertEqual(response.context["page"].object_list[0].pk, rejected.pk)

    def test_bulk_csv_preview_validates_and_creates_draft(self):
        csv_content = (
            "invoice_ref_no,invoice_date,buyer_ntn_cnic,buyer_business_name,"
            "buyer_registration_type,buyer_province,buyer_address,hs_code,"
            "product_description,sale_type,uom,rate,quantity,unit_price\n"
            f"BATCH-1,{timezone.localdate().isoformat()},7654321,Buyer,"
            "Registered,Punjab,Road,8471.3000,Widget,Goods,Each,18,2,100\n"
        ).encode()
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "invoices.csv", csv_content, content_type="text/csv"
                )
            },
        )
        self.assertEqual(response.status_code, 200)
        response = self.client.post(reverse("invoices:bulk_import"), {"confirm": "1"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            Invoice.objects.get(invoice_ref_no="BATCH-1").grand_total, Decimal("236.00")
        )

    def test_bulk_csv_rejects_commas_and_missing_headers(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "invoices.csv",
                    b"invoice_ref_no,invoice_date\nA,2026-08-23\n",
                    content_type="text/csv",
                )
            },
        )
        self.assertContains(response, "Missing required columns")

    def test_bulk_csv_non_utf8_encoding_is_graceful(self):
        # UTF-16 bytes are not valid UTF-8; must not crash with a 500.
        header = (
            "invoice_ref_no,invoice_date,buyer_ntn_cnic,buyer_business_name,"
            "buyer_registration_type,buyer_province,buyer_address,hs_code,"
            "product_description,sale_type,uom,rate,quantity,unit_price\n"
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "invoices.csv",
                    header.encode("utf-16"),
                    content_type="text/csv",
                )
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Could not read this CSV file")

    def test_bulk_csv_ragged_rows_report_row_errors(self):
        # A data row shorter than the header yields None values; those must
        # surface as row-level errors, not an unhandled exception.
        content = (
            b"invoice_ref_no,invoice_date,buyer_ntn_cnic,buyer_business_name,"
            b"buyer_registration_type,buyer_province,buyer_address,hs_code,"
            b"product_description,sale_type,uom,rate,quantity,unit_price\n"
            b"BATCH-R,2026-08-23,7654321\n"
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {"file": SimpleUploadedFile("invoices.csv", content, content_type="text/csv")},
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Row 2")
        self.assertEqual(Invoice.objects.filter(invoice_ref_no="BATCH-R").count(), 0)

    def _xlsx_bytes(self, rows):
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.active
        for row in rows:
            sheet.append(row)
        buffer = io.BytesIO()
        book.save(buffer)
        return buffer.getvalue()

    def test_bulk_xlsx_preview_validates_and_creates_draft(self):
        header = [
            "invoice_ref_no", "invoice_date", "buyer_ntn_cnic",
            "buyer_business_name", "buyer_registration_type", "buyer_province",
            "buyer_address", "hs_code", "product_description", "sale_type",
            "uom", "rate", "quantity", "unit_price",
        ]
        body = [
            "BATCH-X", timezone.localdate(), "7654321", "Buyer", "Registered",
            "Punjab", "Road", "8471.3000", "Widget", "Goods", "Each", 18, 2, 100,
        ]
        exempt = [
            "BATCH-X", timezone.localdate(), "7654321", "Buyer", "Registered",
            "Punjab", "Road", "8471.3000", "Gadget", "Goods", "Each",
            "Exempt", 1.5, 40,
        ]
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "invoices.xlsx",
                    self._xlsx_bytes([header, body, exempt]),
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "2</strong>")  # valid rows summary
        response = self.client.post(reverse("invoices:bulk_import"), {"confirm": "1"})
        self.assertEqual(response.status_code, 200)
        invoice = Invoice.objects.get(invoice_ref_no="BATCH-X")
        # 200 + 18% tax = 236, plus 60 exempt -> 296.00
        self.assertEqual(invoice.grand_total, Decimal("296.00"))
        self.assertEqual(invoice.items.count(), 2)

    def test_bulk_xlsx_missing_columns_reports_error(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "invoices.xlsx", self._xlsx_bytes([["invoice_ref_no"], ["A"]]),
                    content_type="application/octet-stream",
                )
            },
        )
        self.assertContains(response, "Missing required columns")

    def test_bulk_xls_corrupt_file_is_graceful(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "bad.xls", b"not an excel file", content_type="application/octet-stream"
                )
            },
        )
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Could not read this Excel file")

    def test_bulk_unsupported_extension_rejected(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:bulk_import"),
            {"file": SimpleUploadedFile("notes.txt", b"x", content_type="text/plain")},
        )
        self.assertContains(response, "Upload a CSV or Excel file")

    def test_import_page_shows_template_download_button(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:bulk_import"))
        self.assertContains(response, reverse("invoices:import_template"))
        self.assertContains(response, "Download Excel template")

    def test_template_download_round_trips_through_import(self):
        from openpyxl import load_workbook

        from invoices.bulk_import import TEMPLATE_COLUMNS

        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:import_template"))
        self.assertEqual(response.status_code, 200)
        self.assertIn("spreadsheetml", response["Content-Type"])
        book = load_workbook(io.BytesIO(response.content))
        sheet = book.active
        self.assertEqual([cell.value for cell in sheet[1]], list(TEMPLATE_COLUMNS))
        self.assertEqual(sheet.max_row, 3)  # header + two sample rows
        # The downloaded template validates cleanly when re-uploaded as-is.
        preview = self.client.post(
            reverse("invoices:bulk_import"),
            {
                "file": SimpleUploadedFile(
                    "invoxa-bulk-import-template.xlsx",
                    response.content,
                    content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                )
            },
        )
        self.assertContains(preview, "2</strong>")  # both sample rows valid
        self.assertContains(preview, "Create draft invoices")

    def create_draft_via_post(self, ref):
        self.client.force_login(self.user)
        self.client.post(
            reverse("invoices:create"), self.invoice_payload(invoice_ref_no=ref)
        )
        return Invoice.objects.get(invoice_ref_no=ref)

    def test_edit_page_preserves_saved_item_values(self):
        """Regression: item description, rate and amounts must render prefilled on the edit form."""
        invoice = self.create_draft_via_post("EDIT-RENDER")
        response = self.client.get(reverse("invoices:edit", args=[invoice.pk]))
        self.assertContains(response, 'value="Widget"')
        self.assertContains(response, '<option value="18" selected>18%</option>')
        # HS code is now free-text input (with datalist suggestions), so the
        # saved value renders as an input value instead of a selected option.
        self.assertContains(response, 'value="8471.3000"')
        # Amounts keep the decimals they actually have: the stored quantity is
        # 2.000000 now, which renders trimmed to "2.00" rather than padding to
        # the six stored places.
        self.assertContains(response, 'value="2.00"')
        self.assertContains(response, 'value="100.00"')

    def test_edit_invoice_updates_fields_and_resets_to_draft(self):
        invoice = self.create_draft_via_post("EDIT-1")
        invoice.status = Invoice.Status.VALIDATED
        invoice.save()
        item = invoice.items.first()
        payload = self.invoice_payload(
            invoice_ref_no="EDIT-1",
            buyer_business_name="Renamed Buyer",
            **{
                "items-INITIAL_FORMS": "1",
                "items-0-id": str(item.pk),
                "items-0-product_description": "Widget v2",
            },
        )
        response = self.client.post(reverse("invoices:edit", args=[invoice.pk]), payload)
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.buyer_business_name, "Renamed Buyer")
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)
        self.assertEqual(invoice.items.count(), 1)
        self.assertEqual(invoice.items.first().product_description, "Widget v2")

    def test_edit_and_delete_are_company_scoped(self):
        other_invoice = Invoice.objects.create(
            company=self.other_company,
            invoice_ref_no="OTHER-EDIT",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="2",
            buyer_business_name="Hidden",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="Road",
        )
        self.client.force_login(self.user)
        self.assertEqual(
            self.client.get(reverse("invoices:edit", args=[other_invoice.pk])).status_code, 404
        )
        self.assertEqual(
            self.client.get(reverse("invoices:delete", args=[other_invoice.pk])).status_code,
            404,
        )

    def test_accepted_invoice_cannot_be_edited_or_deleted(self):
        invoice = self.create_draft_via_post("LOCKED-1")
        invoice.status = Invoice.Status.ACCEPTED
        invoice.fbr_invoice_number = "FBR-99"
        invoice.save()
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("invoices:edit", args=[invoice.pk]),
            self.invoice_payload(invoice_ref_no="LOCKED-1"),
        )
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.ACCEPTED)
        response = self.client.post(reverse("invoices:delete", args=[invoice.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())

    def test_delete_invoice_removes_draft(self):
        invoice = self.create_draft_via_post("DEL-1")
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:delete", args=[invoice.pk]))
        self.assertContains(response, "Delete this invoice?")
        response = self.client.post(reverse("invoices:delete", args=[invoice.pk]))
        self.assertEqual(response.status_code, 302)
        self.assertFalse(Invoice.objects.filter(pk=invoice.pk).exists())

    def test_list_shows_edit_delete_actions_for_drafts_only(self):
        draft = self.create_draft_via_post("ACT-1")
        accepted = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="ACT-2",
            invoice_date="2026-08-23",
            buyer_ntn_cnic="3",
            buyer_business_name="Locked Buyer",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="Road",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="FBR-1",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:list"))
        self.assertContains(response, reverse("invoices:edit", args=[draft.pk]))
        self.assertContains(response, reverse("invoices:delete", args=[draft.pk]))
        self.assertNotContains(response, reverse("invoices:edit", args=[accepted.pk]))
        self.assertNotContains(response, reverse("invoices:delete", args=[accepted.pk]))


class HsCodeManualEntryTests(TestCase):
    """HS code is free-text with datalist suggestions; manual codes outside
    the suggestion list must be accepted if they match the FBR shape."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="hs-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="HS Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )

    def item_form_data(self, hs_code):
        return {
            "product_description": "Widget",
            "hs_code": hs_code,
            "sale_type": "Goods",
            "uom": "Numbers, pieces, units",
            "rate": "18",
            "quantity": "2",
            "unit_price": "100",
        }

    def test_manual_hs_code_outside_suggestion_list_is_accepted(self):
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(data=self.item_form_data("0101.2100"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["hs_code"], "0101.2100")

    def test_suggested_hs_codes_still_accepted(self):
        from invoices.forms import InvoiceItemForm

        for code in ("8471.3000", "3917.0000"):
            with self.subTest(code=code):
                form = InvoiceItemForm(data=self.item_form_data(code))
                self.assertTrue(form.is_valid(), form.errors)

    def test_malformed_hs_code_is_rejected(self):
        from invoices.forms import InvoiceItemForm

        for code in ("8471", "8471-3000", "ABCD.3000", "8471.30"):
            with self.subTest(code=code):
                form = InvoiceItemForm(data=self.item_form_data(code))
                self.assertFalse(form.is_valid())
                self.assertIn("hs_code", form.errors)

    def test_create_page_renders_hs_code_input_with_datalist(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, 'id="hs-code-options"')
        self.assertContains(response, 'list="hs-code-options"')

    def test_create_invoice_with_manual_hs_code(self):
        self.client.force_login(self.user)
        payload = {
            "invoice_ref_no": "HS-1",
            "invoice_date": timezone.localdate().isoformat(),
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": "7654321",
            "buyer_business_name": "Buyer",
            "buyer_registration_type": "Registered",
            "buyer_province": "Punjab",
            "buyer_address": "Road",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-product_description": "Widget",
            "items-0-hs_code": "0101.2100",
            "items-0-sale_type": "Goods",
            "items-0-uom": "Numbers, pieces, units",
            "items-0-rate": "18",
            "items-0-quantity": "2",
            "items-0-unit_price": "100",
            "items-0-further_tax": "0",
            "items-0-extra_tax": "0",
            "items-0-fed_payable": "0",
            "items-0-discount": "0",
        }
        response = self.client.post(reverse("invoices:create"), payload)
        self.assertEqual(response.status_code, 302)
        invoice = Invoice.objects.get(invoice_ref_no="HS-1")
        self.assertEqual(invoice.items.first().hs_code, "0101.2100")


class SroManualEntryTests(TestCase):
    """SRO Schedule No and SRO Item Serial No are free-text with datalist
    suggestions; manual values outside the list must be accepted and reach
    FBR unchanged."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="sro-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="SRO Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )

    def test_create_page_renders_sro_inputs_with_datalists(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:create"))
        self.assertContains(response, 'id="sro-schedule-options"')
        self.assertContains(response, 'id="sro-serial-options"')
        self.assertContains(response, 'list="sro-schedule-options"')
        self.assertContains(response, 'list="sro-serial-options"')

    def test_manual_sro_values_are_accepted(self):
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(
            data={
                "product_description": "Sixth Schedule Widget",
                "hs_code": "8471.3000",
                "sale_type": "Exempt goods",
                "uom": "Numbers, pieces, units",
                "rate": "Exempt",
                "quantity": "1",
                "unit_price": "100",
                "sro_schedule_no": "6th Schd Table I",
                "sro_item_serial_no": "100",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)
        self.assertEqual(form.cleaned_data["sro_schedule_no"], "6th Schd Table I")
        self.assertEqual(form.cleaned_data["sro_item_serial_no"], "100")

    def test_suggested_sro_values_still_accepted(self):
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(
            data={
                "product_description": "Widget",
                "hs_code": "8471.3000",
                "sale_type": "Goods",
                "uom": "Numbers, pieces, units",
                "rate": "18",
                "quantity": "1",
                "unit_price": "100",
                "sro_schedule_no": "SRO-01",
                "sro_item_serial_no": "2",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)

    def test_manual_sro_values_reach_fbr_payload_unchanged(self):
        from fbr.serializers import invoice_to_fbr_payload

        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="SRO-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="7654321",
            buyer_business_name="Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
        )
        item = InvoiceItem(
            invoice=invoice,
            product_description="Sixth Schedule Widget",
            hs_code="8471.3000",
            sale_type="Exempt goods",
            uom="Numbers, pieces, units",
            rate="Exempt",
            quantity=Decimal("1"),
            unit_price=Decimal("100.00"),
            sro_schedule_no="6th Schd Table I",
            sro_item_serial_no="100",
        )
        item.calculate_values()
        item.save()
        payload = invoice_to_fbr_payload(invoice)
        self.assertEqual(payload["items"][0]["sroScheduleNo"], "6th Schd Table I")
        self.assertEqual(payload["items"][0]["sroItemSerialNo"], "100")

    def test_sro_fields_remain_optional(self):
        from invoices.forms import InvoiceItemForm

        form = InvoiceItemForm(
            data={
                "product_description": "Widget",
                "hs_code": "8471.3000",
                "sale_type": "Goods",
                "uom": "Numbers, pieces, units",
                "rate": "18",
                "quantity": "1",
                "unit_price": "100",
            }
        )
        self.assertTrue(form.is_valid(), form.errors)


class NtnCnicAlphanumericTests(TestCase):
    """NTN/CNIC identifiers may contain letters (e.g. "I329682") and must be
    preserved as strings all the way into the FBR payload."""

    VALIDATE_OK = (
        200,
        {"validationResponse": {"statusCode": "00", "status": "Valid"}},
        '{"validationResponse": {"statusCode": "00", "status": "Valid"}}',
    )

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="ntn-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="NTN Trading",
            ntn="I329682",
            address="Main Road",
            province="Punjab",
            fbr_api_token="test-token",
        )

    def make_invoice(self, ref, buyer_ntn_cnic="I123456"):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=timezone.localdate().isoformat(),
            invoice_type=Invoice.InvoiceType.SALE,
            scenario_id="SN001",
            buyer_ntn_cnic=buyer_ntn_cnic,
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
            uom="Numbers, pieces, units",
            rate=Decimal("18.00"),
            quantity=Decimal("2"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    @patch("fbr.services.post_json")
    def test_validate_accepts_alphanumeric_seller_ntn(self, post_json_mock):
        post_json_mock.return_value = self.VALIDATE_OK
        invoice = self.make_invoice("NTN-ALPHA-1")
        self.client.force_login(self.user)
        response = self.client.post(reverse("invoices:validate", args=[invoice.pk]))
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.READY_FOR_FBR)
        payload = post_json_mock.call_args.args[1]
        self.assertIsInstance(payload["sellerNTNCNIC"], str)
        self.assertEqual(payload["sellerNTNCNIC"], "I329682")
        self.assertEqual(payload["buyerNTNCNIC"], "I123456")

    @patch("fbr.services.post_json")
    def test_validate_still_accepts_numeric_ntn(self, post_json_mock):
        post_json_mock.return_value = self.VALIDATE_OK
        self.company.ntn = "4899542"
        self.company.save()
        invoice = self.make_invoice("NTN-NUMERIC-1", buyer_ntn_cnic="4899542")
        self.client.force_login(self.user)
        response = self.client.post(reverse("invoices:validate", args=[invoice.pk]))
        self.assertEqual(response.status_code, 302)
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.READY_FOR_FBR)
        payload = post_json_mock.call_args.args[1]
        self.assertIsInstance(payload["sellerNTNCNIC"], str)
        self.assertEqual(payload["sellerNTNCNIC"], "4899542")
        self.assertEqual(payload["buyerNTNCNIC"], "4899542")

    @patch("fbr.services.post_json")
    def test_validate_accepts_long_alphanumeric_ntn(self, post_json_mock):
        post_json_mock.return_value = self.VALIDATE_OK
        self.company.ntn = "ABC123456"
        self.company.save()
        invoice = self.make_invoice("NTN-LONG-1")
        self.client.force_login(self.user)
        self.client.post(reverse("invoices:validate", args=[invoice.pk]))
        payload = post_json_mock.call_args.args[1]
        self.assertEqual(payload["sellerNTNCNIC"], "ABC123456")

    def test_validate_rejects_special_characters_in_seller_ntn(self):
        for bad_ntn in ("I-329682", "I 329682", "I@329682"):
            with self.subTest(ntn=bad_ntn):
                self.company.ntn = bad_ntn
                self.company.save()
                invoice = self.make_invoice(f"NTN-BAD-{abs(hash(bad_ntn))}")
                self.client.force_login(self.user)
                response = self.client.post(
                    reverse("invoices:validate", args=[invoice.pk]), follow=True
                )
                self.assertContains(
                    response, "Seller NTN/CNIC can contain only letters and numbers."
                )
                invoice.refresh_from_db()
                self.assertEqual(invoice.status, Invoice.Status.DRAFT)

    def test_invoice_form_rejects_special_characters_in_buyer_ntn(self):
        self.make_invoice("NTN-FORM-BASE")
        form_data = {
            "invoice_ref_no": "NTN-FORM-1",
            "invoice_date": timezone.localdate().isoformat(),
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": "I-329682",
            "buyer_business_name": "Buyer",
            "buyer_registration_type": "Registered",
            "buyer_province": "Punjab",
            "buyer_address": "Road",
        }
        from invoices.forms import InvoiceForm

        form = InvoiceForm(data=form_data)
        self.assertFalse(form.is_valid())
        self.assertIn("buyer_ntn_cnic", form.errors)

    def test_company_settings_form_ntn_rule(self):
        base = {
            "legal_name": "NTN Trading",
            "address": "Main Road",
            "province": "Punjab",
        }
        valid = CompanySettingsForm(data={**base, "ntn": "I329682"}, instance=self.company)
        self.assertTrue(valid.is_valid())
        self.assertEqual(valid.cleaned_data["ntn"], "I329682")
        invalid = CompanySettingsForm(data={**base, "ntn": "I-329682"}, instance=self.company)
        self.assertFalse(invalid.is_valid())
        self.assertIn("ntn", invalid.errors)


class ProductionPayloadComplianceTests(TestCase):
    """The normal Create Invoice -> Validate -> Submit workflow must emit the
    exact production payload defined by the FBR DI API v1.12 spec: exact field
    names, NTN/CNIC preserved as strings, money/quantity as JSON numbers,
    the user's own date and reference number, and NO scenarioId."""

    VALIDATE_OK = (
        200,
        {"validationResponse": {"statusCode": "00", "status": "Valid"}},
        '{"validationResponse": {"statusCode": "00", "status": "Valid"}}',
    )

    HEADER_FIELDS = {
        "invoiceType",
        "invoiceDate",
        "sellerNTNCNIC",
        "sellerBusinessName",
        "sellerProvince",
        "sellerAddress",
        "buyerNTNCNIC",
        "buyerBusinessName",
        "buyerProvince",
        "buyerAddress",
        "buyerRegistrationType",
        "invoiceRefNo",  # present in these tests because a ref is supplied
        "items",
    }
    ITEM_FIELDS = {
        "hsCode",
        "productDescription",
        "rate",
        "uoM",
        "quantity",
        "totalValues",
        "valueSalesExcludingST",
        "fixedNotifiedValueOrRetailPrice",
        "salesTaxApplicable",
        "salesTaxWithheldAtSource",
        "extraTax",
        "furtherTax",
        "fedPayable",
        "discount",
        "saleType",
        # sroScheduleNo / sroItemSerialNo are omitted when empty and only
        # present when the company filled them in.
    }

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="prod-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Prod Trading",
            ntn="I397236",
            address="Main Road",
            province="Punjab",
            fbr_api_token="test-token",
        )
        self.client.force_login(self.user)

    def form_data(self, **overrides):
        data = {
            "invoice_ref_no": "INV-001",
            "invoice_date": timezone.localdate().isoformat(),
            "invoice_type": "sale_invoice",
            "buyer_ntn_cnic": "4899542",
            "buyer_business_name": "Buyer Industries",
            "buyer_registration_type": "Registered",
            "buyer_province": "Sindh",
            "buyer_address": "Karachi",
            "items-TOTAL_FORMS": "1",
            "items-INITIAL_FORMS": "0",
            "items-MIN_NUM_FORMS": "1",
            "items-MAX_NUM_FORMS": "1000",
            "items-0-product_description": "Widget",
            "items-0-hs_code": "0101.2100",
            "items-0-sale_type": "Goods",
            "items-0-uom": "Numbers, pieces, units",
            "items-0-rate": "18",
            "items-0-quantity": "1",
            "items-0-unit_price": "1000",
            "items-0-further_tax": "0",
            "items-0-extra_tax": "0",
            "items-0-fed_payable": "0",
            "items-0-discount": "0",
            "submit_invoice": "1",
        }
        data.update(overrides)
        return data

    def create_and_capture(self, **overrides):
        with patch("fbr.services.post_json") as post_json_mock:
            post_json_mock.return_value = self.VALIDATE_OK
            response = self.client.post(
                reverse("invoices:create"), self.form_data(**overrides)
            )
            self.assertEqual(response.status_code, 302)
            self.assertTrue(post_json_mock.called)
            url = post_json_mock.call_args.args[0]
            payload = post_json_mock.call_args.args[1]
        return url, payload

    def test_numeric_seller_ntn_reaches_payload(self):
        self.company.ntn = "8885801"
        self.company.save()
        _url, payload = self.create_and_capture(invoice_ref_no="NTN-1")
        self.assertIsInstance(payload["sellerNTNCNIC"], str)
        self.assertEqual(payload["sellerNTNCNIC"], "8885801")

    def test_alphanumeric_seller_ntn_reaches_payload(self):
        _url, payload = self.create_and_capture(invoice_ref_no="NTN-2")
        self.assertIsInstance(payload["sellerNTNCNIC"], str)
        self.assertEqual(payload["sellerNTNCNIC"], "I397236")

    def test_numeric_buyer_ntn_reaches_payload(self):
        _url, payload = self.create_and_capture(invoice_ref_no="NTN-3")
        self.assertIsInstance(payload["buyerNTNCNIC"], str)
        self.assertEqual(payload["buyerNTNCNIC"], "4899542")

    def test_thirteen_digit_buyer_cnic_reaches_payload(self):
        _url, payload = self.create_and_capture(
            invoice_ref_no="NTN-4", buyer_ntn_cnic="3716076014797"
        )
        self.assertIsInstance(payload["buyerNTNCNIC"], str)
        self.assertEqual(payload["buyerNTNCNIC"], "3716076014797")

    def test_buyer_ntn_with_dash_or_space_is_rejected_locally(self):
        for bad in ("I397-236", "I397 236"):
            with self.subTest(value=bad):
                with patch("fbr.services.post_json") as post_json_mock:
                    response = self.client.post(
                        reverse("invoices:create"),
                        self.form_data(
                            invoice_ref_no=f"BAD-{abs(hash(bad))}",
                            buyer_ntn_cnic=bad,
                        ),
                    )
                    post_json_mock.assert_not_called()
                self.assertEqual(response.status_code, 200)
                self.assertContains(
                    response, "Buyer NTN/CNIC can contain only letters and numbers."
                )
                self.assertFalse(Invoice.objects.exists())

    def test_seller_ntn_with_dash_or_space_is_rejected_locally(self):
        base = {
            "legal_name": "Prod Trading",
            "address": "Main Road",
            "province": "Punjab",
        }
        for bad in ("I397-236", "I397 236"):
            with self.subTest(value=bad):
                form = CompanySettingsForm(
                    data={**base, "ntn": bad}, instance=self.company
                )
                self.assertFalse(form.is_valid())
                self.assertIn("ntn", form.errors)

    def test_complete_payload_matches_fbr_production_spec(self):
        _url, payload = self.create_and_capture(
            invoice_ref_no="INV-777", invoice_date=timezone.localdate().isoformat()
        )
        # Exact FBR header field names, nothing more (no scenarioId).
        self.assertEqual(set(payload.keys()), self.HEADER_FIELDS)
        self.assertNotIn("scenarioId", payload)
        item = payload["items"][0]
        self.assertEqual(set(item.keys()), self.ITEM_FIELDS)
        # Values come from the user's form and the company profile.
        self.assertEqual(payload["sellerNTNCNIC"], "I397236")
        self.assertEqual(payload["buyerNTNCNIC"], "4899542")
        self.assertEqual(payload["sellerBusinessName"], "Prod Trading")
        self.assertEqual(payload["invoiceDate"], timezone.localdate().isoformat())
        self.assertEqual(payload["invoiceRefNo"], "INV-777")
        self.assertEqual(item["uoM"], "Numbers, pieces, units")
        self.assertEqual(item["rate"], "18%")
        # Wire format: money/quantity must be JSON numbers, not strings.
        wire = json.loads(json.dumps(payload, cls=DecimalEncoder))
        wire_item = wire["items"][0]
        for key in (
            "quantity",
            "totalValues",
            "valueSalesExcludingST",
            "fixedNotifiedValueOrRetailPrice",
            "salesTaxApplicable",
            "salesTaxWithheldAtSource",
            "extraTax",
            "furtherTax",
            "fedPayable",
            "discount",
        ):
            self.assertIsInstance(wire_item[key], (int, float), key)
        self.assertEqual(wire_item["valueSalesExcludingST"], 1000.00)
        self.assertEqual(wire_item["salesTaxApplicable"], 180.00)
        self.assertIsInstance(wire["sellerNTNCNIC"], str)

    def test_production_company_hits_production_validate_endpoint(self):
        self.company.fbr_environment = "production"
        self.company.is_active = True
        self.company.connection_status = Company.ConnectionStatus.VERIFIED
        self.company.save()
        self.user.account_status = self.user.AccountStatus.ACTIVE
        self.user.save()
        url, payload = self.create_and_capture(invoice_ref_no="PROD-1")
        self.assertEqual(url, settings.FBR_VALIDATE_URL_PRODUCTION)
        self.assertNotIn("_sb", url)
        self.assertNotIn("scenarioId", payload)

    def test_create_page_never_shows_scenario_field(self):
        response = self.client.get(reverse("invoices:create"))
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "Scenario ID")
        self.assertNotContains(response, "scenario_id")


class SubmittedInvoicesPageTests(TestCase):
    """Invoices > Submitted Invoices shows only FBR-accepted invoices with
    their assigned FBR number and a PDF download action."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="submitted-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Submitted Trading",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.accepted = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="SUB-1",
            invoice_date="2026-08-30",
            buyer_ntn_cnic="4899542",
            buyer_business_name="Accepted Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="7000007DI1747119701593",
        )
        self.draft = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="SUB-DRAFT-1",
            invoice_date="2026-08-31",
            buyer_ntn_cnic="4899542",
            buyer_business_name="Draft Buyer",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.DRAFT,
        )

    def test_submitted_page_lists_only_fbr_accepted_invoices(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted"))
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "Submitted Invoices")
        self.assertContains(response, "FBR Number")
        self.assertContains(response, "SUB-1")
        self.assertContains(response, "7000007DI1747119701593")
        self.assertNotContains(response, "SUB-DRAFT-1")

    def test_submitted_page_shows_download_action(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted"))
        self.assertContains(
            response, reverse("invoices:download", args=[self.accepted.pk])
        )
        self.assertContains(response, "Download PDF")

    def test_history_page_also_offers_download_for_accepted_invoices(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:list"))
        self.assertContains(
            response, reverse("invoices:download", args=[self.accepted.pk])
        )

    def test_sidebar_links_to_submitted_invoices(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted"))
        self.assertContains(response, reverse("invoices:submitted"))


class SubmittedInvoicesExportTests(TestCase):
    """Excel export of Submitted Invoices: a real .xlsx generated
    server-side, scoped to the logged-in company, filtered exactly like
    the page (only invoices with an assigned FBR number)."""

    XLSX_CONTENT_TYPE = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="export-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Export Trading",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.other_user = get_user_model().objects.create_user(
            email="export-other@example.com", password="A-strong-password-123"
        )
        self.other_company = Company.objects.create(
            owner=self.other_user,
            legal_name="Other Export Trading",
            ntn="1112223",
            address="Other Road",
            province="Sindh",
        )
        self.accepted = self.make_invoice(
            self.company, "EXP-1", "2026-08-10", "1111111", "7000007DI1747119701593"
        )
        self.other_accepted = self.make_invoice(
            self.other_company, "OTHER-9", "2026-08-11", "2222222", "8000008DI1747119701594"
        )
        self.draft = self.make_invoice(
            self.company, "EXP-DRAFT", "2026-08-12", "3333333", ""
        )

    def make_invoice(self, company, ref, inv_date, buyer_ntn, fbr_number):
        return Invoice.objects.create(
            company=company,
            invoice_ref_no=ref,
            invoice_date=inv_date,
            buyer_ntn_cnic=buyer_ntn,
            buyer_business_name=f"Buyer {ref}",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.ACCEPTED if fbr_number else Invoice.Status.DRAFT,
            fbr_invoice_number=fbr_number,
            subtotal=Decimal("100.00"),
            sales_tax_total=Decimal("18.00"),
            grand_total=Decimal("118.00"),
        )

    def export(self, params=None, user=None):
        self.client.force_login(user or self.user)
        return self.client.get(reverse("invoices:submitted_export"), params or {})

    def sheet(self, response):
        import openpyxl

        book = openpyxl.load_workbook(io.BytesIO(response.content))
        return book["Submission Report"]

    def test_export_returns_xlsx_with_report_filename(self):
        response = self.export()
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], self.XLSX_CONTENT_TYPE)
        self.assertRegex(
            response["Content-Disposition"],
            r'attachment; filename="Submitted-Invoices-Report_\d{4}-\d{2}-\d{2}_\d{4}\.xlsx"',
        )

    def test_export_lists_only_own_submitted_invoices(self):
        sheet = self.sheet(self.export())
        self.assertEqual(sheet["A1"].value, "Invoice Submission Confirmation Report")
        # Header block values live in the merged C:F cell, never in B.
        self.assertEqual(sheet["C2"].value, "Export Trading")
        self.assertEqual(sheet["C5"].value, 1)
        refs = [row[1].value for row in sheet.iter_rows(min_row=9, max_row=9)]
        self.assertEqual(refs, ["EXP-1"])
        all_text = " ".join(
            str(cell.value)
            for row in sheet.iter_rows(min_row=9)
            for cell in row
            if cell.value is not None
        )
        self.assertNotIn("EXP-DRAFT", all_text)
        self.assertNotIn("OTHER-9", all_text)
        self.assertNotIn("8000008DI1747119701594", all_text)

    def test_export_respects_page_filters(self):
        response = self.export({"ref": "OTHER"})
        sheet = self.sheet(response)
        # The other company's ref never matches this company's scope.
        self.assertEqual(sheet["C5"].value, 0)
        response = self.export({"date_from": "2026-08-01", "date_to": "2026-08-09"})
        sheet = self.sheet(response)
        self.assertEqual(sheet["C5"].value, 0)
        self.assertIn("From: 2026-08-01", sheet["C4"].value)

    def test_export_button_visible_on_submitted_page(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted"))
        self.assertContains(response, "Download Excel Report")
        self.assertContains(response, reverse("invoices:submitted_export"))

    def test_export_button_disabled_when_nothing_to_export(self):
        self.draft.delete()
        self.accepted.delete()
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted"))
        self.assertContains(response, "Nothing to export yet")
        content = response.content.decode()
        export_button = next(
            line
            for line in content.splitlines()
            if 'id="export-excel"' in line
        )
        self.assertIn("disabled", export_button)
        self.assertIn('aria-disabled="true"', export_button)

    def test_export_requires_login(self):
        response = self.client.get(reverse("invoices:submitted_export"))
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_other_client_exports_only_its_own_invoices(self):
        sheet = self.sheet(self.export(user=self.other_user))
        self.assertEqual(sheet["C2"].value, "Other Export Trading")
        self.assertEqual(sheet["C5"].value, 1)
        self.assertEqual([row[1].value for row in sheet.iter_rows(min_row=9, max_row=9)], ["OTHER-9"])
        self.assertNotIn("EXP-1", str(sheet["A9"].value))

    def test_totals_row_uses_sum_formulas_and_money_formats(self):
        second = self.make_invoice(
            self.company, "EXP-2", "2026-08-13", "4444444", "9000009DI1747119701595"
        )
        sheet = self.sheet(self.export())
        self.assertEqual(sheet["G9"].number_format, "#,##0.00")
        totals_row = 9 + 2 - 1 + 1  # rows 9-10 data, totals on row 11
        self.assertEqual(sheet.cell(row=totals_row, column=2).value, "TOTAL")
        # Every money column (value, sales tax, further/extra, discount,
        # total amount) carries a SUM formula over the data rows.
        for column, letter in ((7, "G"), (8, "H"), (9, "I"), (10, "J"), (11, "K")):
            self.assertEqual(
                sheet.cell(row=totals_row, column=column).value,
                f"=SUM({letter}9:{letter}10)",
            )
            self.assertEqual(sheet.cell(row=totals_row, column=column).number_format, "#,##0.00")
        second.delete()

    def test_submission_datetime_comes_from_accepted_submit(self):
        from django.utils import timezone as tz
        from fbr.models import FBRSubmission

        moment = tz.localtime().replace(microsecond=0)
        FBRSubmission.objects.create(
            company=self.company,
            invoice=self.accepted,
            kind=FBRSubmission.Kind.SUBMIT,
            submission_status=Invoice.Status.ACCEPTED,
            fbr_invoice_number=self.accepted.fbr_invoice_number,
            submitted_at=moment,
        )
        sheet = self.sheet(self.export())
        cell = sheet.cell(row=9, column=14)
        self.assertEqual(cell.number_format, "YYYY-MM-DD HH:MM")
        self.assertEqual(cell.value.strftime("%Y-%m-%d %H:%M"), moment.strftime("%Y-%m-%d %H:%M"))

    def test_formula_injection_is_guarded(self):
        self.accepted.buyer_business_name = "=HYPERLINK(\"http://evil\")"
        self.accepted.invoice_ref_no = "-REF"
        self.accepted.save()
        sheet = self.sheet(self.export())
        self.assertTrue(sheet["B9"].value.startswith("'"))
        self.assertTrue(sheet["D9"].value.startswith("'"))
        self.assertEqual(sheet["B9"].data_type, "s")


class SubmissionReportLayoutTests(TestCase):
    """Part 1: the data table drives widths, every row reconciles in
    Decimal, and the workbook carries the requested polish (freeze panes,
    autofilter, print setup, real date cells)."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="layout-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Layout Trading",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.detailed = self.make_invoice(
            "LAY-1", "2026-08-10", "7000007DI1747119701593"
        )
        # One item whose components include extra tax and a discount: the
        # row must add up exactly (40,000 + 7,200 + 1,599.98 - 50).
        self.make_item(self.detailed)
        self.plain = self.make_invoice(
            "LAY-2", "2026-08-11", "7000007DI1747119701594"
        )

    def make_invoice(self, ref, inv_date, fbr_number, grand="118.00"):
        return Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=inv_date,
            buyer_ntn_cnic="1234567",
            buyer_business_name=f"Buyer {ref}",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number=fbr_number,
            subtotal=Decimal("100.00"),
            sales_tax_total=Decimal("18.00"),
            grand_total=Decimal(grand),
        )

    def make_item(self, invoice):
        return InvoiceItem.objects.create(
            invoice=invoice,
            product_description="Widget",
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Kg",
            rate="18.00",
            quantity=Decimal("1.000"),
            unit_price=Decimal("40000.00"),
            value_sales_excluding_tax=Decimal("40000.00"),
            sales_tax=Decimal("7200.00"),
            extra_tax=Decimal("1599.98"),
            discount=Decimal("50.00"),
        )

    def sheet(self):
        import openpyxl

        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted_export"))
        return openpyxl.load_workbook(io.BytesIO(response.content))["Submission Report"]

    def test_header_block_values_never_widen_the_data_columns(self):
        sheet = self.sheet()
        # Long header-block text lives in merged cells; widths come from the
        # table only, so Sr # stays narrow and the FBR number stays wide.
        self.assertLessEqual(sheet.column_dimensions["A"].width, 8)
        self.assertGreaterEqual(sheet.column_dimensions["L"].width, 28)

    def test_row_total_reconciles_from_stored_components(self):
        sheet = self.sheet()
        value, tax, other, deducted, amount = (sheet.cell(row=9, column=c).value for c in (7, 8, 9, 10, 11))
        self.assertAlmostEqual(value + tax + other + deducted, amount)
        self.assertAlmostEqual(amount, 48749.98)  # no 48,800 / .98 drift
        # Fallback row (no items) uses the stored header totals and still adds up.
        row10 = [sheet.cell(row=10, column=c).value for c in (7, 8, 9, 10, 11)]
        self.assertAlmostEqual(row10[0] + row10[1] + row10[2] + row10[3], row10[4])
        self.assertAlmostEqual(row10[4], 118.00)

    def test_header_total_matches_totals_row(self):
        sheet = self.sheet()
        self.assertAlmostEqual(sheet["C6"].value, 48749.98 + 118.00)
        self.assertEqual(sheet.cell(row=11, column=11).value, "=SUM(K9:K10)")

    def test_column_order_header_row_and_polish(self):
        from invoices.reports import COLUMNS

        sheet = self.sheet()
        header_row = 8
        self.assertEqual(
            [sheet.cell(row=header_row, column=c).value for c in range(1, 15)],
            COLUMNS,
        )
        self.assertEqual(sheet.freeze_panes, "A9")
        self.assertEqual(sheet.auto_filter.ref, f"A{header_row}:N10")
        self.assertEqual(sheet.page_setup.orientation, "landscape")
        self.assertEqual(sheet.page_setup.fitToWidth, 1)
        self.assertIn("$8:$8", sheet.print_title_rows)

    def test_cell_formats_dates_and_alignment(self):
        sheet = self.sheet()
        date_cell = sheet.cell(row=9, column=3)
        self.assertEqual(date_cell.number_format, "YYYY-MM-DD")
        self.assertEqual(date_cell.value.year, 2026)
        self.assertEqual(sheet.cell(row=9, column=11).number_format, "#,##0.00")
        self.assertEqual(sheet.cell(row=9, column=11).alignment.horizontal, "right")
        self.assertEqual(sheet.cell(row=9, column=1).alignment.horizontal, "center")
        self.assertEqual(sheet.cell(row=9, column=13).alignment.horizontal, "center")

    def test_blank_ref_falls_back_to_invoice_id(self):
        self.detailed.delete()
        self.plain.invoice_ref_no = ""
        self.plain.save()
        sheet = self.sheet()
        self.assertEqual(sheet.cell(row=9, column=2).value, f"#{self.plain.pk}")


class SubmissionDateRangeReportTests(TestCase):
    """Part 2: GET /invoices/submitted/report/ — date/time/amount filtered
    Excel and PDF reports built from one shared dataset, tenant-scoped."""

    XLSX_CONTENT_TYPE = (
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
    )

    def setUp(self):
        from datetime import datetime

        from django.utils import timezone as tz
        from fbr.models import FBRSubmission

        self.user = get_user_model().objects.create_user(
            email="range-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Range Trading",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.other_user = get_user_model().objects.create_user(
            email="range-other@example.com", password="A-strong-password-123"
        )
        self.other_company = Company.objects.create(
            owner=self.other_user,
            legal_name="Other Range Trading",
            ntn="1112223",
            address="Other Road",
            province="Sindh",
        )
        self.old = self.make_invoice(self.company, "R-OLD", "2026-06-30", "7001", "100.00")
        self.mid = self.make_invoice(self.company, "R-MID", "2026-08-01", "7002", "200.00")
        self.nearby = self.make_invoice(self.company, "R-NEW", "2026-12-15", "7003", "400.00")
        self.draft = self.make_invoice(self.company, "R-DRAFT", "2026-09-01", "", "999.00")
        self.foreign = self.make_invoice(self.other_company, "R-OTHER", "2026-09-02", "8001", "500.00")
        for invoice, moment in (
            (self.old, datetime(2026, 7, 1, 9, 0)),
            (self.mid, datetime(2026, 8, 10, 18, 30)),
            (self.nearby, datetime(2026, 12, 15, 11, 0)),
            (self.foreign, datetime(2026, 9, 5, 12, 0)),
        ):
            FBRSubmission.objects.create(
                company=invoice.company,
                invoice=invoice,
                kind=FBRSubmission.Kind.SUBMIT,
                submission_status=Invoice.Status.ACCEPTED,
                fbr_invoice_number=invoice.fbr_invoice_number,
                submitted_at=tz.make_aware(moment),
            )

    def make_invoice(self, company, ref, inv_date, fbr_number, grand):
        return Invoice.objects.create(
            company=company,
            invoice_ref_no=ref,
            invoice_date=inv_date,
            buyer_ntn_cnic="1234567",
            buyer_business_name=f"Buyer {ref}",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=Invoice.Status.ACCEPTED if fbr_number else Invoice.Status.DRAFT,
            fbr_invoice_number=fbr_number,
            subtotal=Decimal("100.00"),
            sales_tax_total=Decimal("18.00"),
            grand_total=Decimal(grand),
        )

    def report(self, params, user=None):
        self.client.force_login(user or self.user)
        return self.client.get(reverse("invoices:submitted_report"), params)

    def xlsx_refs(self, response):
        import openpyxl

        sheet = openpyxl.load_workbook(io.BytesIO(response.content))["Submission Report"]
        header = next(r for r in range(1, 20) if sheet.cell(row=r, column=1).value == "Sr #")
        refs = []
        row = header + 1
        while sheet.cell(row=row, column=2).value not in (None, "TOTAL"):
            refs.append(sheet.cell(row=row, column=2).value)
            row += 1
        return refs

    def base_params(self, **overrides):
        params = {"format": "xlsx", "date_field": "submission", "from": "2026-07-01", "to": "2026-12-15"}
        params.update(overrides)
        return params

    def test_requires_login(self):
        response = self.client.get(reverse("invoices:submitted_report"), self.base_params())
        self.assertEqual(response.status_code, 302)
        self.assertIn("login", response.url)

    def test_xlsx_happy_path_filename_period_header_and_rows(self):
        response = self.report(self.base_params())
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], self.XLSX_CONTENT_TYPE)
        self.assertEqual(
            response["Content-Disposition"],
            'attachment; filename="Submission-Report_2026-07-01_to_2026-12-15.xlsx"',
        )
        import openpyxl

        sheet = openpyxl.load_workbook(io.BytesIO(response.content))["Submission Report"]
        self.assertEqual(sheet["C3"].value, "01 Jul 2026 - 15 Dec 2026 (Submission Date)")
        self.assertEqual(sheet["C6"].value, 3)
        self.assertEqual(self.xlsx_refs(response), ["R-OLD", "R-MID", "R-NEW"])

    def test_pdf_uses_same_filters_and_returns_real_pdf(self):
        response = self.report(self.base_params(format="pdf"))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertIn(
            'filename="Submission-Report_2026-07-01_to_2026-12-15.pdf"',
            response["Content-Disposition"],
        )
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_empty_period_never_downloads_an_empty_file(self):
        response = self.report(self.base_params(**{"from": "2027-01-01", "to": "2027-01-31"}))
        self.assertEqual(response.status_code, 404)
        self.assertEqual(
            response.json()["detail"], "No submitted invoices found for this period."
        )

    def test_validation_errors(self):
        cases = [
            (self.base_params(**{"from": "2026-08-10", "to": "2026-08-01"}), "on or before"),
            (self.base_params(**{"from": "2025-01-01", "to": "2026-02-01"}), "366"),
            ({"format": "xlsx", "from": "2026-07-01"}, "required"),
            (self.base_params(min_amount="500", max_amount="100"), "minimum"),
            (self.base_params(from_time="25:00"), "hh:mm"),
            (self.base_params(from_time="12:00", to_time="10:00"), "on or before"),
            (self.base_params(min_amount="abc"), "number"),
            (self.base_params(format="docx"), "format"),
            (self.base_params(date_field="bogus"), "date field"),
        ]
        for params, fragment in cases:
            response = self.report(params)
            self.assertEqual(response.status_code, 400, params)
            self.assertIn(fragment, response.json()["detail"].lower())

    def test_amount_filter(self):
        response = self.report(self.base_params(min_amount="150", max_amount="350"))
        self.assertEqual(self.xlsx_refs(response), ["R-MID"])

    def test_time_filter_applies_to_submission_window(self):
        params = self.base_params(**{"from": "2026-08-10", "to": "2026-08-10"})
        response = self.report(dict(params, from_time="18:00", to_time="19:00"))
        self.assertEqual(self.xlsx_refs(response), ["R-MID"])
        response = self.report(dict(params, from_time="08:00", to_time="10:00"))
        self.assertEqual(response.status_code, 404)

    def test_invoice_date_field(self):
        response = self.report(
            self.base_params(date_field="invoice_date", **{"from": "2026-06-01", "to": "2026-06-30"})
        )
        self.assertEqual(self.xlsx_refs(response), ["R-OLD"])

    def test_cross_client_reports_stay_isolated(self):
        response = self.report(self.base_params(), user=self.other_user)
        refs = self.xlsx_refs(response)
        self.assertEqual(refs, ["R-OTHER"])
        self.assertNotIn("R-OLD", refs)
        own_refs = self.xlsx_refs(self.report(self.base_params()))
        self.assertNotIn("R-OTHER", own_refs)

    def test_drafts_without_fbr_number_are_excluded(self):
        response = self.report(
            self.base_params(**{"from": "2026-09-01", "to": "2026-09-30"})
        )
        self.assertEqual(response.status_code, 404)  # only the draft is in range


class InvoicePrintFlowTests(TestCase):
    """Part 3: per-row Print button + Invoice Preview dialog markup, and the
    download endpoint's tenant check that both the dialog and print rely on."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="print-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Print Trading",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.other_user = get_user_model().objects.create_user(
            email="print-other@example.com", password="A-strong-password-123"
        )
        self.other_company = Company.objects.create(
            owner=self.other_user, legal_name="Other Print", ntn="1112223",
            address="Other Road", province="Sindh",
        )
        self.accepted = Invoice.objects.create(
            company=self.company, invoice_ref_no="PRT-1", invoice_date="2026-08-10",
            buyer_ntn_cnic="1234567", buyer_business_name="Buyer",
            buyer_registration_type="Registered", buyer_province="Punjab",
            buyer_address="Road", status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="7000007DI1747119701593",
            subtotal=Decimal("100.00"), sales_tax_total=Decimal("18.00"),
            grand_total=Decimal("118.00"),
        )
        self.draft = Invoice.objects.create(
            company=self.company, invoice_ref_no="PRT-DRAFT", invoice_date="2026-08-11",
            buyer_ntn_cnic="7654321", buyer_business_name="Draft Buyer",
            buyer_registration_type="Registered", buyer_province="Punjab",
            buyer_address="Road", status=Invoice.Status.DRAFT,
            subtotal=Decimal("10.00"), sales_tax_total=Decimal("1.00"),
            grand_total=Decimal("11.00"),
        )

    def test_submitted_page_offers_print_button_and_preview_dialog(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:submitted"))
        self.assertContains(response, 'class="table-action invoice-print"')
        self.assertContains(response, "data-print-url=")
        self.assertContains(response, 'id="invoice-print-dialog"')
        self.assertContains(response, "Invoice Preview")
        self.assertContains(response, 'id="print-dialog-print"')

    def test_print_button_absent_outside_submitted_page(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:list"))
        self.assertNotContains(response, "invoice-print")

    def test_download_returns_pdf_to_owner(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:download", args=[self.accepted.pk]))
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_download_is_404_for_other_clients_invoice(self):
        self.client.force_login(self.other_user)
        response = self.client.get(reverse("invoices:download", args=[self.accepted.pk]))
        self.assertEqual(response.status_code, 404)

    def test_download_unsubmitted_invoice_redirects(self):
        self.client.force_login(self.user)
        response = self.client.get(reverse("invoices:download", args=[self.draft.pk]))
        self.assertEqual(response.status_code, 302)


class InvoiceListFilterTests(TestCase):
    """Unified filter bar on Drafts, Submitted Invoices and Invoice History:
    each filter narrows independently and combined filters apply AND logic."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="filter-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Filter Trading",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.inv_a = self.make_invoice(
            "ALPHA-1", "2026-08-01", "1111111", Invoice.Status.DRAFT
        )
        self.make_item(self.inv_a, "Steel Rod")
        self.inv_b = self.make_invoice(
            "BETA-2", "2026-08-15", "2222222", Invoice.Status.ACCEPTED
        )
        self.inv_b.fbr_invoice_number = "7000007DI1747119701593"
        self.inv_b.save()
        self.make_item(self.inv_b, "Copper Wire")
        self.inv_c = self.make_invoice(
            "GAMMA-3", "2026-08-30", "I397236", Invoice.Status.DRAFT
        )
        self.make_item(self.inv_c, "Steel Plate")
        self.client.force_login(self.user)

    def make_invoice(self, ref, inv_date, buyer_ntn, status):
        return Invoice.objects.create(
            company=self.company,
            invoice_ref_no=ref,
            invoice_date=inv_date,
            buyer_ntn_cnic=buyer_ntn,
            buyer_business_name=f"Buyer {ref}",
            buyer_registration_type="Registered",
            buyer_province="Punjab",
            buyer_address="Road",
            status=status,
        )

    def make_item(self, invoice, description):
        InvoiceItem.objects.create(
            invoice=invoice,
            product_description=description,
            hs_code="8471.3000",
            sale_type="Goods",
            uom="Kg",
            rate="18.00",
            quantity=Decimal("1.000"),
            unit_price=Decimal("100.00"),
        )

    def refs_on(self, response):
        return [ref for ref in ("ALPHA-1", "BETA-2", "GAMMA-3") if ref in str(response.content)]

    def test_date_from_is_open_ended_lower_bound(self):
        response = self.client.get(reverse("invoices:list"), {"date_from": "2026-08-10"})
        self.assertEqual(self.refs_on(response), ["BETA-2", "GAMMA-3"])

    def test_date_to_is_open_ended_upper_bound(self):
        response = self.client.get(reverse("invoices:list"), {"date_to": "2026-08-10"})
        self.assertEqual(self.refs_on(response), ["ALPHA-1"])

    def test_full_date_range_is_inclusive(self):
        response = self.client.get(
            reverse("invoices:list"),
            {"date_from": "2026-08-01", "date_to": "2026-08-15"},
        )
        self.assertEqual(self.refs_on(response), ["ALPHA-1", "BETA-2"])

    def test_invalid_date_value_is_ignored_safely(self):
        response = self.client.get(reverse("invoices:list"), {"date_from": "garbage"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(len(self.refs_on(response)), 3)

    def test_reference_filter_is_case_insensitive_contains(self):
        response = self.client.get(reverse("invoices:list"), {"ref": "beta"})
        self.assertEqual(self.refs_on(response), ["BETA-2"])

    def test_company_name_filter_matches_seller_profile(self):
        response = self.client.get(reverse("invoices:list"), {"company": "filter trading"})
        self.assertEqual(len(self.refs_on(response)), 3)
        response = self.client.get(reverse("invoices:list"), {"company": "no-such-company"})
        self.assertEqual(self.refs_on(response), [])

    def test_product_name_filter_matches_any_item(self):
        response = self.client.get(reverse("invoices:list"), {"product": "steel"})
        self.assertEqual(self.refs_on(response), ["ALPHA-1", "GAMMA-3"])

    def test_buyer_ntn_filter_matches_alphanumeric_identifiers(self):
        response = self.client.get(reverse("invoices:list"), {"buyer_ntn": "I397"})
        self.assertEqual(self.refs_on(response), ["GAMMA-3"])

    def test_combined_filters_apply_and_logic(self):
        response = self.client.get(
            reverse("invoices:list"), {"product": "steel", "buyer_ntn": "I397"}
        )
        self.assertEqual(self.refs_on(response), ["GAMMA-3"])
        response = self.client.get(
            reverse("invoices:list"), {"product": "steel", "buyer_ntn": "2222222"}
        )
        self.assertEqual(self.refs_on(response), [])

    def test_filtering_drafts_stays_on_drafts_page(self):
        response = self.client.get(reverse("invoices:drafts"), {"ref": "gamma"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["drafts_only"], True)
        self.assertContains(response, "GAMMA-3")
        self.assertNotContains(response, "ALPHA-1")
        self.assertNotContains(response, "BETA-2")

    def test_filtering_submitted_stays_on_submitted_page(self):
        response = self.client.get(
            reverse("invoices:submitted"), {"buyer_ntn": "2222222"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.context["submitted_only"], True)
        self.assertContains(response, "BETA-2")
        self.assertNotContains(response, "ALPHA-1")
        self.assertNotContains(response, "GAMMA-3")

    def test_active_filters_are_highlighted_and_repopulated(self):
        response = self.client.get(
            reverse("invoices:list"), {"ref": "alpha", "date_from": "2026-08-01"}
        )
        content = str(response.content)
        self.assertIn('name="ref" value="alpha"', content)
        self.assertIn('name="date_from" value="2026-08-01"', content)
        self.assertIn("filter-active", content)

    def test_clear_filters_link_points_to_plain_page(self):
        response = self.client.get(reverse("invoices:list"), {"ref": "alpha"})
        self.assertContains(response, 'href="/invoices/"')

    def test_pagination_links_preserve_filters(self):
        for index in range(12):
            invoice = self.make_invoice(
                f"PG-{index}", "2026-08-05", "3333333", Invoice.Status.DRAFT
            )
            self.make_item(invoice, "Bulk Item")
        first = self.client.get(reverse("invoices:drafts"), {"ref": "PG"})
        content = str(first.content)
        self.assertIn("page=2", content)
        second = self.client.get(
            reverse("invoices:drafts"), {"ref": "PG", "page": "2"}
        )
        self.assertEqual(second.context["page"].paginator.count, 12)
        self.assertEqual(len(second.context["page"].object_list), 2)
        self.assertEqual(second.context["filters"]["ref"], "PG")

    def test_unfiltered_listing_is_unchanged(self):
        response = self.client.get(reverse("invoices:list"))
        self.assertEqual(len(self.refs_on(response)), 3)
        drafts = self.client.get(reverse("invoices:drafts"))
        self.assertEqual(self.refs_on(drafts), ["ALPHA-1", "GAMMA-3"])
        submitted = self.client.get(reverse("invoices:submitted"))
        self.assertEqual(self.refs_on(submitted), ["BETA-2"])


class InvoicePdfRenderTests(TestCase):
    """The redesigned PDF renders from real invoice/company data, carries the
    FBR compliance block, and never claims to be an FBR-generated document."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="pdf-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Pdf Render Trading",
            ntn="I397236",
            address="Main Road",
            province="Punjab",
        )
        self.invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no="PDF-1",
            invoice_date=date(2026, 8, 31),
            buyer_ntn_cnic="3716076014797",
            buyer_business_name="Buyer Co",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_strn="3277123412301",
            buyer_address="Buyer Street",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="7000007DI1747119701593",
        )
        item = InvoiceItem(
            invoice=self.invoice,
            product_description="Cotton Yarn",
            hs_code="5205.1100",
            sale_type="Normal Sale",
            uom="Kg",
            rate="18.00",
            quantity=Decimal("10.000"),
            unit_price=Decimal("100.00"),
        )
        item.calculate_values()
        item.save()
        self.invoice.recalculate_totals()
        self.invoice.save()

    def test_download_returns_pdf_with_compliance_content(self):
        self.client.force_login(self.user)
        response = self.client.get(
            reverse("invoices:download", args=[self.invoice.pk])
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        content = response.content
        self.assertTrue(content.startswith(b"%PDF"))
        # Human-readable FBR number, badge, branding and disclaimer.
        self.assertIn(b"7000007DI1747119701593", content)
        self.assertIn(b"SALE TAX INVOICE", content)
        self.assertIn(b"Invoxa", content)
        self.assertIn(b"signature", content)
        # STRN is display-formatted in the PDF while the DB keeps the raw value.
        self.assertIn(b"32-77-1234-123-01", content)
        self.assertNotIn(b"3277123412301", content)
        self.assertEqual(
            Invoice.objects.get(pk=self.invoice.pk).buyer_strn, "3277123412301"
        )
        # Invoxa's own representation of the invoice, not an FBR document.
        self.assertNotIn(b"FBR-generated", content)
        self.assertNotIn(b"Scenario", content)

    def test_qr_flowable_uses_version_2_grid(self):
        flowable = QRCodeFlowable("7000007DI1747119701593")
        # Version 2.0 = 25x25 modules plus the quiet zone on each side.
        self.assertEqual(len(flowable.matrix), 29)
        self.assertTrue(all(len(row) == 29 for row in flowable.matrix))

    def _add_items(self, count):
        for index in range(count):
            item = InvoiceItem(
                invoice=self.invoice,
                product_description=f"Cotton Yarn lot {index}",
                hs_code="5205.1100",
                sale_type="Normal Sale",
                uom="Kg",
                rate="18.00",
                quantity=Decimal("10.000"),
                unit_price=Decimal("100.00"),
            )
            item.calculate_values()
            item.save()
        self.invoice.recalculate_totals()
        self.invoice.save()

    def test_typical_invoice_stays_on_a_single_page(self):
        # Regression: a hardcoded 100mm gap above the FBR block pushed the
        # compliance block and footer onto a second page from three line items
        # upwards. The gap is flexible now, so a normal invoice still fits.
        self._add_items(2)  # setUp already added one, so three in total.
        pdf = build_invoice_pdf(self.invoice, self.company)
        self.assertEqual(_pdf_page_count(pdf), 1)

    def test_long_invoice_does_not_strand_the_footer(self):
        # Forty items overflow the items table onto a second page; the FBR
        # block and footer travel with it as one unit instead of the footer
        # ending up alone on a third page.
        self._add_items(39)
        pdf = build_invoice_pdf(self.invoice, self.company)
        self.assertEqual(_pdf_page_count(pdf), 2)
        self.assertIn(b"7000007DI1747119701593", pdf)
        self.assertIn(b"signature", pdf)


class FurtherTaxPdfRenderTests(TestCase):
    """The invoice PDF shows a per-item "Further Tax" column and a
    "Further tax total:" row. The values are display-only: the stored
    further_tax and the grand total (which already includes it through
    InvoiceItem.total_values) are never changed by rendering."""

    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="further-tax@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Further Tax Traders",
            ntn="1234567",
            address="Tax Road",
            province="Punjab",
        )

    def make_invoice(self, invoice_type=Invoice.InvoiceType.SALE, items=1):
        invoice = Invoice.objects.create(
            company=self.company,
            invoice_ref_no=f"FT-{invoice_type}-{items}",
            invoice_date=date(2026, 8, 31),
            invoice_type=invoice_type,
            buyer_ntn_cnic="3716076014797",
            buyer_business_name="Buyer Co",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="Buyer Street",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="7000007DI1747119701593",
        )
        for index in range(items):
            item = InvoiceItem(
                invoice=invoice,
                product_description=f"Cotton Yarn lot {index}",
                hs_code="5205.1100",
                sale_type="Normal Sale",
                uom="Kg",
                rate="18.00",
                quantity=Decimal("10.000"),
                unit_price=Decimal("100.00"),
                further_tax=Decimal("1500.00"),
            )
            item.calculate_values()
            item.save()
        invoice.recalculate_totals()
        invoice.save()
        return invoice

    def test_further_tax_column_and_total_render(self):
        invoice = self.make_invoice(items=1)
        pdf = build_invoice_pdf(invoice, self.company)
        self.assertIn(b"Further tax total:", pdf)
        self.assertIn(b"1,500.00", pdf)
        # Grand total stays 1,000 value + 180 ST + 1,500 further tax:
        # rendering neither drops nor double-counts the further tax.
        self.assertEqual(invoice.grand_total, Decimal("2680.00"))
        self.assertIn(b"2,680.00", pdf)

    def test_zero_and_legacy_invoices_still_render(self):
        # Legacy invoices keep the field default of 0.00; the renderer must
        # print that as 0.00 and never crash on a missing value.
        from invoices.pdf import _num

        invoice = self.make_invoice(items=1)
        item = invoice.items.get()
        item.further_tax = Decimal("0.00")
        item.save()
        pdf = build_invoice_pdf(invoice, self.company)
        self.assertIn(b"Further tax total:", pdf)
        self.assertTrue(pdf.startswith(b"%PDF"))
        # Defensive: a null further_tax formats as 0.00, same as other money
        # cells (the DB column itself is non-null with a 0.00 default).
        self.assertEqual(_num(None), "0.00")

    def test_multi_page_invoice_keeps_column_and_footer(self):
        # 40 items overflow onto further pages (the one-item-per-row baseline
        # stays on a single page); the Further Tax total and the FBR block
        # travel together as one unit, so the footer is never stranded.
        invoice = self.make_invoice(items=40)
        pdf = build_invoice_pdf(invoice, self.company)
        self.assertGreater(_pdf_page_count(pdf), 1)
        self.assertIn(b"Further tax total:", pdf)
        self.assertIn(b"7000007DI1747119701593", pdf)
        self.assertIn(b"signature", pdf)

    def test_debit_note_shows_further_tax(self):
        invoice = self.make_invoice(invoice_type=Invoice.InvoiceType.DEBIT, items=2)
        pdf = build_invoice_pdf(invoice, self.company)
        self.assertIn(b"Further tax total:", pdf)
        self.assertIn(b"1,500.00", pdf)


class BottomSpacerTests(SimpleTestCase):
    """_BottomSpacer absorbs the leftover space on a page so the FBR block and
    footer sit at the bottom, and gives way when the invoice runs long."""

    def _height(self, tail_height, avail_height):
        spacer = _BottomSpacer([Spacer(1, tail_height)])
        spacer.canv = canvas.Canvas(io.BytesIO())
        return spacer.wrap(170 * mm, avail_height)[1]

    def test_gap_is_capped_on_a_short_invoice(self):
        # Plenty of room: the gap stops at the designed maximum rather than
        # stretching the FBR block right down onto the footer.
        self.assertAlmostEqual(
            self._height(50 * mm, 277 * mm), MAX_BOTTOM_GAP, places=1
        )

    def test_gap_shrinks_to_keep_the_tail_on_the_page(self):
        self.assertAlmostEqual(
            self._height(50 * mm, 120 * mm), 120 * mm - 50 * mm - 1, places=1
        )

    def test_reports_too_tall_when_the_tail_cannot_fit(self):
        # Returning more than the available height makes ReportLab move the
        # spacer and the tail to the next page together.
        self.assertGreater(self._height(50 * mm, 40 * mm), 40 * mm)


class StrnFormatterTests(TestCase):
    """format_strn is display-only: 13-digit values get XX-XX-XXXX-XXX-XX,
    everything else passes through untouched."""

    def test_raw_13_digits_are_formatted(self):
        self.assertEqual(format_strn("3277123412301"), "32-77-1234-123-01")

    def test_already_formatted_stays_formatted(self):
        self.assertEqual(format_strn("32-77-1234-123-01"), "32-77-1234-123-01")

    def test_space_separated_is_formatted(self):
        self.assertEqual(format_strn("32 77 1234 123 01"), "32-77-1234-123-01")

    def test_none_is_safe(self):
        self.assertEqual(format_strn(None), "")

    def test_empty_is_safe(self):
        self.assertEqual(format_strn(""), "")

    def test_wrong_length_is_untouched(self):
        self.assertEqual(format_strn("12345"), "12345")

    def test_non_digit_is_untouched(self):
        self.assertEqual(format_strn("STRN-1"), "STRN-1")
