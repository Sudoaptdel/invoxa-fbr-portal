"""Bulk tests never contact FBR: the HTTP boundary is mocked throughout."""
import io
import json
import re
import threading
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from unittest.mock import patch

from django.db import close_old_connections, connection
from django.test import Client, TestCase, TransactionTestCase
from django.urls import reverse

from fbr.exceptions import FBRError, FBRConfigurationError, FBRNetworkError
from fbr.models import FBRSubmission
from fbr.services import submit_invoice, validate_invoice
from fbr.tests import make_company, make_invoice, make_user, SUBMIT_OK, VALIDATE_OK
from invoices.bulk_actions import process_invoices
from invoices.date_rules import get_current_month_range
from invoices.models import Invoice


def response(payload):
    return 200, payload, json.dumps(payload)


class BulkActionTests(TestCase):
    def setUp(self):
        self.user = make_user("bulk-owner@example.com")
        self.company = make_company(self.user, "1234567")
        self.other_user = make_user("bulk-other@example.com")
        self.other_company = make_company(self.other_user, "7654321")
        self.client.force_login(self.user)
        self.network = patch("fbr.client.urlopen", side_effect=AssertionError("Live FBR is forbidden"))
        self.network.start()
        self.addCleanup(self.network.stop)
        self.http_patch = patch("fbr.services.post_json", return_value=response(VALIDATE_OK))
        self.http = self.http_patch.start()
        self.addCleanup(self.http_patch.stop)

    def invoice(self, ref, status=Invoice.Status.DRAFT, company=None):
        invoice = make_invoice(company or self.company)
        invoice.invoice_ref_no = ref
        invoice.status = status
        if status == Invoice.Status.ACCEPTED:
            invoice.fbr_invoice_number = f"FBR-{invoice.pk}"
        invoice.save()
        return invoice

    def post(self, name, body, query=""):
        return self.client.post(reverse(f"invoices:{name}") + query, data=json.dumps(body), content_type="application/json")

    def test_select_matching_obeys_all_filters_company_and_eligible_status(self):
        wanted = self.invoice("MATCH-1")
        self.invoice("MATCH-2", Invoice.Status.READY_FOR_FBR)
        self.invoice("MATCH-3", company=self.other_company)
        self.invoice("DIFFERENT")
        month = get_current_month_range()
        result = self.post(
            "bulk_selection",
            {"action": "validate", "scope": "drafts", "all_matching": True},
            f"?q=Buyer&ref=MATCH&date_from={month.start.isoformat()}"
            f"&date_to={month.end.isoformat()}&buyer_ntn=123&product=Widget&company=Co",
        )
        self.assertEqual(result.status_code, 200)
        self.assertEqual(result.json()["ids"], [wanted.pk])
        empty = self.post("bulk_selection", {"action": "validate", "all_matching": True}, "?product=absent")
        self.assertEqual(empty.status_code, 400)
        self.http.assert_not_called()

    def test_page_checkboxes_only_drafts_and_page_selection_is_ten(self):
        drafts = [self.invoice(f"D-{index}") for index in range(12)]
        self.invoice("READY", Invoice.Status.READY_FOR_FBR)
        self.invoice("LEGACY", Invoice.Status.VALIDATED)
        self.invoice("DONE", Invoice.Status.ACCEPTED)
        page = self.client.get(reverse("invoices:drafts"))
        check_ids = re.findall(r'class="bulk-row-check" value="(\d+)"', page.content.decode())
        self.assertEqual(len(check_ids), 10)
        self.assertEqual(page.context["bulk_total"], 12)
        history = self.client.get(reverse("invoices:list"))
        check_ids = re.findall(r'class="bulk-row-check" value="(\d+)"', history.content.decode())
        self.assertTrue(set(map(int, check_ids)) <= {invoice.pk for invoice in drafts})

    def test_ready_and_submitted_selection(self):
        ready = self.invoice("R", Invoice.Status.READY_FOR_FBR)
        submitted = self.invoice("S", Invoice.Status.ACCEPTED)
        self.invoice("V", Invoice.Status.VALIDATED)
        for action, scope, wanted in [("submit", "ready", ready), ("pdf", "submitted", submitted)]:
            result = self.post("bulk_selection", {"all_matching": True, "action": action, "scope": scope})
            self.assertEqual(result.json()["ids"], [wanted.pk])
        page = self.client.get(reverse("invoices:ready"))
        self.assertContains(page, f'class="bulk-row-check" value="{ready.pk}"')
        self.assertContains(page, "Submit All")

    def test_rejected_invoice_can_be_bulk_validated(self):
        invoice = self.invoice("REJECTED", Invoice.Status.REJECTED)
        selection = self.post(
            "bulk_selection",
            {"all_matching": True, "action": "validate", "scope": "rejected"},
        )
        self.assertEqual(selection.json()["ids"], [invoice.pk])
        result = self.post("bulk_validate", {"ids": [invoice.pk]})
        self.assertEqual(result.json()["results"][0]["status"], "success")
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.READY_FOR_FBR)

    def test_mixed_validation_keeps_failure_and_logs_successes(self):
        first, bad, last = [self.invoice(ref) for ref in ["GOOD-1", "BAD-2", "GOOD-3"]]
        self.http.side_effect = [response(VALIDATE_OK), response({"validationResponse": {
            "statusCode": "01", "error": "Buyer NTN is invalid."}}), response(VALIDATE_OK)]
        results = process_invoices(self.company, self.user, [first.pk, bad.pk, last.pk], "validate")
        self.assertEqual([row["status"] for row in results], ["success", "error", "success"])
        self.assertEqual(results[1]["invoice_ref"], "BAD-2")
        self.assertEqual(results[1]["customer_name"], "Buyer Co")
        self.assertIn("Buyer NTN is invalid", results[1]["message"])
        self.assertTrue(results[1]["retryable"])
        bad.refresh_from_db()
        first.refresh_from_db()
        self.assertEqual(bad.status, Invoice.Status.DRAFT)
        self.assertEqual(first.status, Invoice.Status.READY_FOR_FBR)
        self.assertEqual(FBRSubmission.objects.count(), 3)

    def test_bulk_fbr_error_has_friendly_line_and_raw_details(self):
        invoice = self.invoice("KWH-ERROR")
        with patch(
            "invoices.bulk_actions.fbr_services.validate_invoice",
            side_effect=FBRError("FBR raw response", code="0164"),
        ):
            result = process_invoices(
                self.company, self.user, [invoice.pk], "validate"
            )[0]
        self.assertEqual(result["message"], "Only KWH is allowed for this HS code.")
        self.assertEqual(
            result["error_detail"],
            {
                "code": "0164",
                "message": "FBR raw response",
                "friendly": "Only KWH is allowed for this HS code.",
            },
        )

    def test_unexpected_validation_db_error_rolls_back_only_that_invoice(self):
        good = self.invoice("GOOD")
        bad = self.invoice("BAD")
        later = self.invoice("LATER")
        original = Invoice.save
        def fail_one(invoice, *args, **kwargs):
            if invoice.pk == bad.pk and invoice.status == Invoice.Status.READY_FOR_FBR:
                raise RuntimeError("private database detail")
            return original(invoice, *args, **kwargs)
        with patch.object(Invoice, "save", fail_one):
            results = process_invoices(self.company, self.user, [good.pk, bad.pk, later.pk], "validate")
        self.assertEqual([row["status"] for row in results], ["success", "error", "success"])
        bad.refresh_from_db()
        self.assertEqual(bad.status, Invoice.Status.DRAFT)
        self.assertFalse(bad.fbr_submissions.exists())
        self.assertNotIn("private database", results[1]["message"])

    def test_validation_rejects_changed_content_even_when_timestamps_match(self):
        for change in ["invoice", "item", "added_item", "deleted_item", "company"]:
            with self.subTest(change=change):
                invoice = self.invoice(f"SAME-TIME-{change}")
                timestamp = invoice.updated_at
                def edit_during_http(*args):
                    if change == "invoice":
                        Invoice.objects.filter(pk=invoice.pk).update(buyer_business_name="Changed buyer")
                    elif change == "item":
                        invoice.items.update(product_description="Changed item")
                    elif change == "added_item":
                        item = invoice.items.first()
                        item.pk = None
                        item.save()
                    elif change == "deleted_item":
                        invoice.items.all().delete()
                    else:
                        type(self.company).objects.filter(pk=self.company.pk).update(legal_name="Changed seller")
                    return response(VALIDATE_OK)
                self.http.side_effect = edit_during_http
                result = process_invoices(self.company, self.user, [invoice.pk], "validate")[0]
                invoice.refresh_from_db()
                self.assertEqual(invoice.updated_at, timestamp)
                self.assertEqual(invoice.status, Invoice.Status.DRAFT)
                self.assertEqual(result["status"], "error")
                self.assertIn("changed during validation", result["message"])
                self.assertEqual(invoice.fbr_submissions.count(), 1)

    def test_mixed_submit_keeps_rejected_ready_and_freezes_fee(self):
        self.company.include_post_fee = True
        self.company.save()
        good, bad, later = [self.invoice(ref, Invoice.Status.READY_FOR_FBR) for ref in ["S1", "S2", "S3"]]
        self.http.side_effect = [response(SUBMIT_OK), response({"validationResponse": {
            "statusCode": "01", "error": "Invalid tax rate."}}), response(SUBMIT_OK)]
        results = process_invoices(self.company, self.user, [good.pk, bad.pk, later.pk], "submit")
        self.assertEqual([row["status"] for row in results], ["success", "error", "success"])
        good.refresh_from_db(); bad.refresh_from_db()
        self.assertEqual(good.post_fee_amount, Decimal("1.00"))
        self.assertEqual(good.status, Invoice.Status.ACCEPTED)
        self.assertEqual(bad.status, Invoice.Status.READY_FOR_FBR)
        self.assertIn("Invalid tax rate", results[1]["message"])
        self.assertEqual(bad.fbr_submissions.get().submission_status, Invoice.Status.REJECTED)

    def test_wrong_status_foreign_and_missing_are_rejected_without_http(self):
        draft = self.invoice("DRAFT")
        foreign = self.invoice("SECRET-REF", Invoice.Status.READY_FOR_FBR, self.other_company)
        results = process_invoices(self.company, self.user, [draft.pk, foreign.pk, 999999], "submit")
        self.assertTrue(all(row["status"] == "error" for row in results))
        self.assertNotIn("SECRET-REF", json.dumps(results))
        self.http.assert_not_called()

    def test_duplicate_ids_and_repeat_submission_only_call_fbr_once(self):
        invoice = self.invoice("ONCE", Invoice.Status.READY_FOR_FBR)
        self.http.return_value = response(SUBMIT_OK)
        first = self.post("bulk_submit", {"ids": [invoice.pk, invoice.pk]})
        self.assertEqual(first.json()["results"][0]["status"], "success")
        again = self.post("bulk_submit", {"ids": [invoice.pk]})
        self.assertEqual(again.json()["results"][0]["status"], "error")
        self.http.assert_called_once()

    def test_uncertain_submission_cannot_be_resubmitted_validated_edited_or_deleted(self):
        invoice = self.invoice("UNKNOWN", Invoice.Status.READY_FOR_FBR)
        self.http.side_effect = FBRNetworkError("Network timeout", code="timeout")
        result = self.post("bulk_submit", {"ids": [invoice.pk]}).json()["results"][0]
        self.assertTrue(result["reconciliation_required"])
        self.assertFalse(result["retryable"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.NOT_CONFIRMED)
        self.assertFalse(invoice.is_editable)
        self.post("bulk_submit", {"ids": [invoice.pk]})
        self.client.post(reverse("invoices:submit", args=[invoice.pk]))
        self.client.post(reverse("invoices:validate", args=[invoice.pk]))
        self.client.post(reverse("invoices:edit", args=[invoice.pk]), {})
        self.client.post(reverse("invoices:delete", args=[invoice.pk]))
        self.assertTrue(Invoice.objects.filter(pk=invoice.pk).exists())
        self.http.assert_called_once()

    def test_remote_success_local_save_failure_retains_evidence_and_blocks_retry(self):
        invoice = self.invoice("SAVE-FAIL", Invoice.Status.READY_FOR_FBR)
        self.http.return_value = response(SUBMIT_OK)
        original = Invoice.save
        def fail_accepted(instance, *args, **kwargs):
            if instance.pk == invoice.pk and instance.status == Invoice.Status.ACCEPTED:
                raise RuntimeError("private database failure")
            return original(instance, *args, **kwargs)
        with patch.object(Invoice, "save", fail_accepted):
            result = self.post("bulk_submit", {"ids": [invoice.pk]}).json()["results"][0]
        self.assertEqual(result["status"], "error")
        self.assertIn("FBR-998877", result["message"])
        self.assertNotIn("private database", result["message"])
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.NOT_CONFIRMED)
        attempt = invoice.fbr_submissions.get()
        self.assertEqual(attempt.fbr_invoice_number, "FBR-998877")
        self.assertEqual(attempt.error_code, "local_save_failed")
        self.post("bulk_submit", {"ids": [invoice.pk]})
        self.http.assert_called_once()

    def test_failed_audit_save_does_not_leave_an_accepted_half_commit(self):
        invoice = self.invoice("AUDIT-FAIL", Invoice.Status.READY_FOR_FBR)
        self.http.return_value = response(SUBMIT_OK)
        with patch("fbr.services._store_attempt", side_effect=RuntimeError("storage down")):
            result = self.post("bulk_submit", {"ids": [invoice.pk]}).json()["results"][0]
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.SUBMITTING)
        self.assertEqual(invoice.fbr_invoice_number, "")
        self.assertTrue(result["reconciliation_required"])
        self.post("bulk_submit", {"ids": [invoice.pk]})
        self.http.assert_called_once()

    def test_production_permissions_are_reused(self):
        invoice = self.invoice("UNAPPROVED")
        self.company.fbr_environment = "production"
        self.company.is_active = False
        self.company.save()
        result = self.post("bulk_validate", {"ids": [invoice.pk]}).json()["results"][0]
        self.assertEqual(result["status"], "error")
        self.assertIn("active approved", result["message"])
        self.http.assert_not_called()

    def test_request_method_auth_csrf_and_input_limits(self):
        self.assertEqual(self.client.get(reverse("invoices:bulk_submit")).status_code, 405)
        csrf_client = Client(enforce_csrf_checks=True)
        csrf_client.force_login(self.user)
        self.assertEqual(csrf_client.post(reverse("invoices:bulk_submit"), "{}", content_type="application/json").status_code, 403)
        for body in [[], {"ids": []}, {"ids": [True]}, {"ids": ["1"]}, {"ids": [-1]}, {"ids": [2**64]}, {"ids": [1, 2]}, {"ids": [1], "all_matching": True}]:
            with self.subTest(body=body):
                self.assertEqual(self.post("bulk_submit", body).status_code, 400)
        self.assertEqual(self.client.post(reverse("invoices:bulk_submit"), "{", content_type="application/json").status_code, 400)
        self.client.logout()
        self.assertEqual(self.post("bulk_submit", {"ids": [1]}).status_code, 302)
        self.http.assert_not_called()

    def test_pdf_archive_reuses_renderer_and_reports_partial_failures(self):
        first = self.invoice("PDF-GOOD", Invoice.Status.ACCEPTED)
        bad = self.invoice("PDF-BAD", Invoice.Status.ACCEPTED)
        third = self.invoice("PDF-LAST", Invoice.Status.ACCEPTED)
        with patch("invoices.bulk_actions.build_invoice_pdf", side_effect=[b"%PDF-good", RuntimeError("secret path"), b"%PDF-last"]) as render:
            result = self.post("bulk_download_pdf", {"ids": [first.pk, bad.pk, third.pk]})
        try:
            zipped = zipfile.ZipFile(io.BytesIO(b"".join(result.streaming_content)))
            self.assertEqual(zipped.read("Invoice-PDF-GOOD.pdf"), b"%PDF-good")
            self.assertEqual(zipped.read("Invoice-PDF-LAST.pdf"), b"%PDF-last")
            errors = zipped.read("errors.txt").decode()
            self.assertIn("PDF-BAD", errors)
            self.assertNotIn("secret path", errors)
            self.assertEqual(result["X-PDF-Failures"], "1")
            self.assertEqual([call.args[0].pk for call in render.call_args_list], [first.pk, bad.pk, third.pk])
            self.assertTrue(all(call.args[1].pk == self.company.pk for call in render.call_args_list))
        finally:
            result.close()

    def test_pdf_limit_wrong_status_foreign_sanitized_and_colliding_names(self):
        self.assertEqual(self.post("bulk_download_pdf", {"ids": list(range(1, 202))}).status_code, 400)
        good = self.invoice("../A:B", Invoice.Status.ACCEPTED)
        collision = self.invoice("../A?B", Invoice.Status.ACCEPTED)
        draft = self.invoice("NO-PDF")
        foreign = self.invoice("PRIVATE", Invoice.Status.ACCEPTED, self.other_company)
        with patch("invoices.bulk_actions.build_invoice_pdf", return_value=b"%PDF") as render:
            result = self.post("bulk_download_pdf", {"ids": [good.pk, collision.pk, draft.pk, foreign.pk]})
        try:
            zipped = zipfile.ZipFile(io.BytesIO(b"".join(result.streaming_content)))
            self.assertEqual(len(zipped.namelist()), 3)
            self.assertTrue(all("/" not in name and "\\" not in name for name in zipped.namelist()))
            self.assertEqual(render.call_count, 2)
            self.assertNotIn("PRIVATE", zipped.read("errors.txt").decode())
        finally:
            result.close()

    def test_all_matching_pdf_uses_same_filtered_scope(self):
        good = self.invoice("FILTERED-1", Invoice.Status.ACCEPTED)
        self.invoice("OTHER-1", Invoice.Status.ACCEPTED)
        with patch("invoices.bulk_actions.build_invoice_pdf", return_value=b"%PDF") as render:
            result = self.post("bulk_download_pdf", {"all_matching": True, "scope": "submitted"}, "?ref=FILTERED")
        self.assertEqual(render.call_args.args[0].pk, good.pk)
        result.close()

    def test_pdf_suffix_collisions_never_produce_duplicate_entries(self):
        first = self.invoice("TEMP", Invoice.Status.ACCEPTED)
        second = self.invoice("A:B", Invoice.Status.ACCEPTED)
        third = self.invoice("A?B", Invoice.Status.ACCEPTED)
        first.invoice_ref_no = f"A-B-{third.pk}-1"
        first.save()
        archive = tempfile.TemporaryFile(mode="w+b")
        self.addCleanup(archive.close)
        with patch("invoices.bulk_actions.build_invoice_pdf", return_value=b"%PDF"), patch(
            "invoices.bulk_actions.tempfile.TemporaryFile", return_value=archive
        ):
            result = self.post("bulk_download_pdf", {"ids": [first.pk, second.pk, third.pk]})
        try:
            zipped = zipfile.ZipFile(io.BytesIO(b"".join(result.streaming_content)))
            names = zipped.namelist()
            self.assertEqual(len(names), 3)
            self.assertEqual(len(set(name.casefold() for name in names)), 3)
        finally:
            result.close()
        self.assertTrue(archive.closed)

    def test_all_pdfs_failing_still_returns_errors_archive(self):
        invoice = self.invoice("ALL-FAIL", Invoice.Status.ACCEPTED)
        with patch("invoices.bulk_actions.build_invoice_pdf", side_effect=RuntimeError("renderer")):
            result = self.post("bulk_download_pdf", {"ids": [invoice.pk]})
        try:
            zipped = zipfile.ZipFile(io.BytesIO(b"".join(result.streaming_content)))
            self.assertEqual(zipped.namelist(), ["errors.txt"])
            self.assertIn("ALL-FAIL", zipped.read("errors.txt").decode())
            self.assertEqual(result["X-PDF-Successes"], "0")
        finally:
            result.close()

    def test_malformed_selection_scope_and_action_are_bad_requests(self):
        for body in [{"action": []}, {"action": "validate", "all_matching": True, "scope": []}]:
            self.assertEqual(self.post("bulk_selection", body).status_code, 400)

    def test_real_pdf_templates_work_through_bulk_resolver(self):
        invoice = self.invoice("REAL-PDF", Invoice.Status.ACCEPTED)
        for template in ["template_1", "template_2"]:
            self.company.invoice_template = template
            self.company.save()
            result = self.post("bulk_download_pdf", {"ids": [invoice.pk]})
            try:
                zipped = zipfile.ZipFile(io.BytesIO(b"".join(result.streaming_content)))
                self.assertEqual(result["X-PDF-Failures"], "0")
                self.assertTrue(zipped.read("Invoice-REAL-PDF.pdf").startswith(b"%PDF"))
            finally:
                result.close()


class BulkConcurrencyTests(TransactionTestCase):
    def test_validation_releases_write_lock_and_rejects_concurrently_edited_snapshot(self):
        user = make_user("validation-race@example.com")
        company = make_company(user, "4234567")
        invoice = make_invoice(company)
        unrelated = make_invoice(company)
        started, release = threading.Event(), threading.Event()
        def remote(*args):
            started.set()
            if not release.wait(10):
                raise AssertionError("Test validation was not released")
            return response(VALIDATE_OK)
        def validate():
            close_old_connections()
            try:
                return process_invoices(company, user, [invoice.pk], "validate")
            finally:
                connection.close()
        with patch("fbr.services.post_json", side_effect=remote):
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(validate)
                try:
                    self.assertTrue(started.wait(10))
                    unrelated.buyer_business_name = "Unrelated save succeeds during HTTP"
                    unrelated.save()
                    invoice.buyer_business_name = "Edited while FBR validates old data"
                    invoice.save()
                finally:
                    release.set()
                result = future.result()[0]
        invoice.refresh_from_db()
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)
        self.assertEqual(result["status"], "error")
        self.assertIn("changed during validation", result["message"])
        self.assertEqual(invoice.fbr_submissions.count(), 1)

    def test_committed_claim_blocks_concurrent_single_and_bulk_submission(self):
        user = make_user("concurrent@example.com")
        company = make_company(user, "3234567")
        invoice = make_invoice(company)
        invoice.status = Invoice.Status.READY_FOR_FBR
        invoice.save()
        started, release = threading.Event(), threading.Event()
        def remote(*args):
            started.set()
            if not release.wait(10):
                raise AssertionError("Test submission was not released")
            return response(SUBMIT_OK)
        def first():
            close_old_connections()
            try:
                return process_invoices(company, user, [invoice.pk], "submit")
            finally:
                connection.close()
        with patch("fbr.services.post_json", side_effect=remote) as http:
            with ThreadPoolExecutor(max_workers=1) as executor:
                future = executor.submit(first)
                try:
                    self.assertTrue(started.wait(10), "First submission never reached mocked FBR")
                    second = process_invoices(company, user, [invoice.pk], "submit")
                    self.assertEqual(second[0]["status"], "error")
                    with self.assertRaises(FBRConfigurationError):
                        submit_invoice(invoice, user)
                    with self.assertRaises(FBRConfigurationError):
                        validate_invoice(invoice, user)
                finally:
                    release.set()
                self.assertEqual(future.result()[0]["status"], "success")
            http.assert_called_once()
