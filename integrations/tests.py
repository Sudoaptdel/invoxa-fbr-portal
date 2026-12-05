import hashlib
import hmac
import json
import time
from datetime import timedelta
from unittest import mock

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from fbr.models import FBRSubmission
from invoices.date_rules import PREVIOUS_MONTH_WARNING, get_current_month_range
from invoices.models import Invoice

from .models import CompanyAPICredential, SyncLog
from .sync_log import record_sync_log

BULK_IMPORT_URL_NAME = "integrations:bulk_import_invoices"


def _valid_invoice_payload(idempotency_key="AGENT-0001", **overrides):
    payload = {
        "idempotency_key": idempotency_key,
        "invoice_ref_no": f"INV-{idempotency_key}",
        "invoice_date": timezone.localdate().isoformat(),
        "invoice_type": "sale_invoice",
        "buyer_ntn_cnic": "1234567",
        "buyer_business_name": "Acme Traders",
        "buyer_registration_type": "Registered",
        "buyer_province": "Sindh",
        "buyer_strn": "",
        "buyer_address": "Shop 1, Karachi",
        "agent_windows_username": "DESKTOP-1\\jdoe",
        "agent_local_ip": "192.168.1.20",
        "items": [
            {
                "product_description": "Cotton Yarn",
                "hs_code": "5205.1100",
                "sale_type": "Goods",
                "uom": "Kg",
                "rate": "18",
                "quantity": "10",
                "unit_price": "500",
            }
        ],
    }
    payload.update(overrides)
    return payload


class BulkImportAPITestCase(TestCase):
    """Shared helpers for signing and sending requests to the bulk-import API."""

    def setUp(self):
        self.url = reverse(BULK_IMPORT_URL_NAME)
        self.user_a = get_user_model().objects.create_user(
            email="owner-a@example.com", password="A-strong-password-123"
        )
        self.company_a = Company.objects.create(
            owner=self.user_a,
            legal_name="Company A Trading",
            ntn="1111111",
            address="A Road",
            province="Sindh",
            is_active=True,
        )
        self.credential_a, self.secret_a = CompanyAPICredential.generate(
            company=self.company_a, scopes=["bulk_import"], label="Agent A"
        )
        uom_patch = mock.patch("invoices.forms.hs_uoms", return_value=[])
        uom_patch.start()
        self.addCleanup(uom_patch.stop)

    def _sign(self, secret, timestamp, body_bytes):
        return hmac.new(
            secret.encode("utf-8"),
            timestamp.encode("utf-8") + body_bytes,
            hashlib.sha256,
        ).hexdigest()

    def _post(self, body_dict, *, api_key=None, secret=None, timestamp=None, tamper_after_signing=False):
        body_bytes = json.dumps(body_dict).encode("utf-8")
        timestamp = timestamp if timestamp is not None else str(time.time())
        signature = self._sign(secret, timestamp, body_bytes)
        if tamper_after_signing:
            # Sign the original body, then send a different one — the
            # signature should no longer match.
            body_dict = {**body_dict, "tampered": True}
            body_bytes = json.dumps(body_dict).encode("utf-8")
        return self.client.post(
            self.url,
            data=body_bytes,
            content_type="application/json",
            HTTP_X_API_KEY=api_key,
            HTTP_X_TIMESTAMP=timestamp,
            HTTP_X_SIGNATURE=signature,
        )

    def _get_status(self, ids, *, api_key=None, secret=None, timestamp=None):
        """Sign a GET to the status endpoint. A GET has an empty request
        body, so the signature covers (timestamp + b"") — matching what the
        agent's http_client.get_json does. Query params are not part of the
        signed payload."""
        url = reverse("integrations:invoice_status") + f"?ids={ids}"
        timestamp = timestamp if timestamp is not None else str(time.time())
        signature = self._sign(secret, timestamp, b"")
        return self.client.get(
            url,
            HTTP_X_API_KEY=api_key,
            HTTP_X_TIMESTAMP=timestamp,
            HTTP_X_SIGNATURE=signature,
        )


class ValidRequestTests(BulkImportAPITestCase):
    def test_valid_signed_request_creates_invoice(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-0001")]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        self.assertEqual(response.status_code, 200)
        results = response.json()["results"]
        self.assertEqual(len(results), 1)
        self.assertEqual(results[0]["status"], "created")
        self.assertNotIn("warning", results[0])

        invoice = Invoice.objects.get(pk=results[0]["invoice_id"])
        self.assertEqual(invoice.company_id, self.company_a.pk)
        self.assertTrue(invoice.synced_via_agent)
        self.assertEqual(invoice.agent_windows_username, "DESKTOP-1\\jdoe")
        self.assertEqual(invoice.agent_local_ip, "192.168.1.20")
        self.assertIsNotNone(invoice.agent_synced_at)
        self.assertEqual(invoice.agent_idempotency_key, "AGENT-0001")
        self.assertEqual(invoice.items.count(), 1)
        self.assertEqual(invoice.grand_total, invoice.items.first().total_values)

        self.credential_a.refresh_from_db()
        self.assertIsNotNone(self.credential_a.last_used_at)

    def test_previous_month_date_is_created_as_warned_draft(self):
        old_date = (
            get_current_month_range().start - timedelta(days=1)
        ).isoformat()
        body = {
            "invoices": [
                _valid_invoice_payload("AGENT-OLD-MONTH", invoice_date=old_date)
            ]
        }
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["status"], "created")
        self.assertEqual(result["warning"], PREVIOUS_MONTH_WARNING)

        invoice = Invoice.objects.get(pk=result["invoice_id"])
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)
        self.assertEqual(invoice.invoice_date.isoformat(), old_date)
        self.assertTrue(invoice.synced_via_agent)

        status_response = self._get_status(
            invoice.pk, api_key=self.credential_a.key, secret=self.secret_a
        )
        self.assertEqual(
            status_response.json()["invoices"][0]["warning"],
            PREVIOUS_MONTH_WARNING,
        )

    def test_disabled_sale_type_from_agent_is_saved_as_flagged_draft(self):
        disabled_type = "Services"
        self.company_a.disabled_sale_types = [disabled_type]
        self.company_a.save(update_fields=["disabled_sale_types"])
        payload = _valid_invoice_payload(
            "AGENT-DISABLED-SALE-TYPE",
            items=[
                {
                    "product_description": "Steel",
                    "hs_code": "7207.1100",
                    "sale_type": disabled_type,
                    "uom": "Kg",
                    "rate": "18",
                    "quantity": "10",
                    "unit_price": "500",
                }
            ],
        )
        response = self._post(
            {"invoices": [payload]},
            api_key=self.credential_a.key,
            secret=self.secret_a,
        )
        result = response.json()["results"][0]
        self.assertEqual(result["status"], "created")
        invoice = Invoice.objects.get(pk=result["invoice_id"])
        self.assertEqual(invoice.status, Invoice.Status.DRAFT)
        self.assertEqual(invoice.items.count(), 1)
        self.assertTrue(invoice.items.get().sale_type_disabled_at_upload)

    def test_missing_headers_rejected(self):
        response = self.client.post(
            self.url,
            data=json.dumps({"invoices": []}),
            content_type="application/json",
        )
        self.assertEqual(response.status_code, 401)


class TamperedRequestTests(BulkImportAPITestCase):
    def test_tampered_body_with_stale_signature_is_rejected(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-0002")]}
        response = self._post(
            body,
            api_key=self.credential_a.key,
            secret=self.secret_a,
            tamper_after_signing=True,
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(Invoice.objects.filter(company=self.company_a).count(), 0)

    def test_invalid_secret_is_rejected(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-0003")]}
        response = self._post(body, api_key=self.credential_a.key, secret="wrong-secret")
        self.assertEqual(response.status_code, 401)


class ExpiredTimestampTests(BulkImportAPITestCase):
    def test_expired_timestamp_is_rejected(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-0004")]}
        stale_timestamp = str(time.time() - 600)  # 10 minutes old
        response = self._post(
            body,
            api_key=self.credential_a.key,
            secret=self.secret_a,
            timestamp=stale_timestamp,
        )
        self.assertEqual(response.status_code, 401)
        self.assertEqual(Invoice.objects.filter(company=self.company_a).count(), 0)


class IdempotencyTests(BulkImportAPITestCase):
    def test_resending_same_key_updates_not_duplicates(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-0005", buyer_business_name="Original Name")]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        invoice_id = response.json()["results"][0]["invoice_id"]

        body2 = {
            "invoices": [
                _valid_invoice_payload("AGENT-0005", buyer_business_name="Updated Name")
            ]
        }
        response2 = self._post(body2, api_key=self.credential_a.key, secret=self.secret_a)
        result2 = response2.json()["results"][0]
        self.assertEqual(result2["status"], "updated")
        self.assertEqual(result2["invoice_id"], invoice_id)

        self.assertEqual(Invoice.objects.filter(company=self.company_a).count(), 1)
        invoice = Invoice.objects.get(pk=invoice_id)
        self.assertEqual(invoice.buyer_business_name, "Updated Name")

    def test_fbr_submitted_invoice_is_never_modified(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-0006")]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        invoice_id = response.json()["results"][0]["invoice_id"]

        invoice = Invoice.objects.get(pk=invoice_id)
        invoice.status = Invoice.Status.ACCEPTED
        invoice.fbr_invoice_number = "FBR-9999999"
        invoice.save(update_fields=["status", "fbr_invoice_number"])

        before_name = invoice.buyer_business_name
        before_items = list(invoice.items.values_list("pk", flat=True))
        before_updated_at = invoice.updated_at

        body2 = {
            "invoices": [
                _valid_invoice_payload("AGENT-0006", buyer_business_name="Should Not Apply")
            ]
        }
        response2 = self._post(body2, api_key=self.credential_a.key, secret=self.secret_a)
        result2 = response2.json()["results"][0]
        self.assertEqual(result2["status"], "locked_fbr_submitted")
        self.assertEqual(result2["invoice_id"], invoice_id)
        self.assertEqual(result2["fbr_reference"], "FBR-9999999")

        invoice.refresh_from_db()
        self.assertEqual(invoice.buyer_business_name, before_name)
        self.assertEqual(invoice.updated_at, before_updated_at)
        self.assertEqual(list(invoice.items.values_list("pk", flat=True)), before_items)


class TemporarySubmissionLockTests(BulkImportAPITestCase):
    @mock.patch("fbr.client.urlopen", side_effect=AssertionError("Live FBR forbidden"))
    def test_inflight_and_uncertain_are_nonterminal_and_cannot_be_overwritten(self, _network):
        body = {"invoices": [_valid_invoice_payload("TEMP-LOCK")]}
        result = self._post(body, api_key=self.credential_a.key, secret=self.secret_a).json()["results"][0]
        invoice = Invoice.objects.get(pk=result["invoice_id"])
        for status in [Invoice.Status.SUBMITTING, Invoice.Status.NOT_CONFIRMED]:
            invoice.status = status
            invoice.save()
            result = self._post(body, api_key=self.credential_a.key, secret=self.secret_a).json()["results"][0]
            self.assertEqual(result["status"], "validation_error")
            invoice.refresh_from_db()
            self.assertEqual(invoice.status, status)
        invoice.status = Invoice.Status.READY_FOR_FBR
        invoice.save()
        result = self._post(body, api_key=self.credential_a.key, secret=self.secret_a).json()["results"][0]
        self.assertEqual(result["status"], "updated")


class CompanyIsolationTests(BulkImportAPITestCase):
    def setUp(self):
        super().setUp()
        self.user_b = get_user_model().objects.create_user(
            email="owner-b@example.com", password="A-strong-password-123"
        )
        self.company_b = Company.objects.create(
            owner=self.user_b,
            legal_name="Company B Trading",
            ntn="2222222",
            address="B Road",
            province="Punjab",
            is_active=True,
        )
        self.credential_b, self.secret_b = CompanyAPICredential.generate(
            company=self.company_b, scopes=["bulk_import"], label="Agent B"
        )

    def test_company_a_key_cannot_touch_company_b_invoice(self):
        # Company B already has an invoice under this idempotency key.
        b_body = {"invoices": [_valid_invoice_payload("SHARED-KEY")]}
        b_response = self._post(b_body, api_key=self.credential_b.key, secret=self.secret_b)
        b_invoice_id = b_response.json()["results"][0]["invoice_id"]

        # Company A uses the SAME idempotency key — must create its own
        # invoice, never touch or view Company B's.
        a_body = {"invoices": [_valid_invoice_payload("SHARED-KEY")]}
        a_response = self._post(a_body, api_key=self.credential_a.key, secret=self.secret_a)
        a_result = a_response.json()["results"][0]
        self.assertEqual(a_result["status"], "created")
        self.assertNotEqual(a_result["invoice_id"], b_invoice_id)

        a_invoice = Invoice.objects.get(pk=a_result["invoice_id"])
        b_invoice = Invoice.objects.get(pk=b_invoice_id)
        self.assertEqual(a_invoice.company_id, self.company_a.pk)
        self.assertEqual(b_invoice.company_id, self.company_b.pk)


class ScopeEnforcementTests(BulkImportAPITestCase):
    def test_key_without_bulk_import_scope_is_rejected(self):
        credential, secret = CompanyAPICredential.generate(
            company=self.company_a, scopes=["some_other_scope"], label="No scope"
        )
        body = {"invoices": [_valid_invoice_payload("AGENT-0007")]}
        response = self._post(body, api_key=credential.key, secret=secret)
        self.assertEqual(response.status_code, 403)
        self.assertEqual(Invoice.objects.filter(company=self.company_a).count(), 0)

    def test_inactive_key_is_rejected(self):
        self.credential_a.is_active = False
        self.credential_a.save(update_fields=["is_active"])
        body = {"invoices": [_valid_invoice_payload("AGENT-0008")]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        self.assertEqual(response.status_code, 401)


class ValidationErrorTests(BulkImportAPITestCase):
    def test_invalid_invoice_reports_field_errors_and_creates_nothing(self):
        bad_item = _valid_invoice_payload("AGENT-0009")
        bad_item["buyer_province"] = ""  # required field left blank
        body = {"invoices": [bad_item]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        self.assertEqual(response.status_code, 200)
        result = response.json()["results"][0]
        self.assertEqual(result["status"], "validation_error")
        self.assertIn("buyer_province", result["errors"])
        self.assertEqual(Invoice.objects.filter(company=self.company_a).count(), 0)


class SyncLogTests(BulkImportAPITestCase):
    def test_successful_request_logs_one_row_with_counts(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-LOG-1")]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        self.assertEqual(response.status_code, 200)

        self.assertEqual(SyncLog.objects.count(), 1)
        log = SyncLog.objects.get()
        self.assertEqual(log.company_id, self.company_a.pk)
        self.assertEqual(log.api_credential_id, self.credential_a.pk)
        self.assertEqual(log.request_status, SyncLog.RequestStatus.SUCCESS)
        self.assertEqual(log.total_invoices_in_batch, 1)
        self.assertEqual(log.created_count, 1)
        self.assertEqual(log.updated_count, 0)
        self.assertEqual(log.agent_windows_username, "DESKTOP-1\\jdoe")
        self.assertEqual(log.agent_local_ip, "192.168.1.20")
        self.assertEqual(len(log.raw_response_summary["results"]), 1)

    def test_batch_with_validation_error_logs_partial(self):
        good = _valid_invoice_payload("AGENT-LOG-2")
        bad = _valid_invoice_payload("AGENT-LOG-3")
        bad["buyer_province"] = ""
        body = {"invoices": [good, bad]}
        self._post(body, api_key=self.credential_a.key, secret=self.secret_a)

        log = SyncLog.objects.get()
        self.assertEqual(log.request_status, SyncLog.RequestStatus.PARTIAL)
        self.assertEqual(log.total_invoices_in_batch, 2)
        self.assertEqual(log.created_count, 1)
        self.assertEqual(log.validation_error_count, 1)
        self.assertTrue(log.needs_attention)

    def test_locked_fbr_submitted_response_logs_partial_with_no_writes(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-LOG-4")]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        invoice_id = response.json()["results"][0]["invoice_id"]
        invoice = Invoice.objects.get(pk=invoice_id)
        invoice.status = Invoice.Status.ACCEPTED
        invoice.fbr_invoice_number = "FBR-LOG-1"
        invoice.save(update_fields=["status", "fbr_invoice_number"])

        body2 = {"invoices": [_valid_invoice_payload("AGENT-LOG-4")]}
        self._post(body2, api_key=self.credential_a.key, secret=self.secret_a)

        # "-pk" tiebreaker: on SQLite, synced_at has only millisecond
        # precision, so two logs created in the same millisecond would
        # otherwise order non-deterministically.
        second_log = SyncLog.objects.order_by("-synced_at", "-pk").first()
        self.assertEqual(second_log.request_status, SyncLog.RequestStatus.PARTIAL)
        self.assertEqual(second_log.locked_fbr_submitted_count, 1)
        self.assertTrue(second_log.needs_attention)

    def test_signature_failure_logs_auth_failed_with_resolved_company(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-LOG-5")]}
        response = self._post(body, api_key=self.credential_a.key, secret="wrong-secret")
        self.assertEqual(response.status_code, 401)

        log = SyncLog.objects.get()
        self.assertEqual(log.request_status, SyncLog.RequestStatus.AUTH_FAILED)
        # Diagnostic-only resolution: the key is valid even though the
        # signature wasn't, so the company can still be identified for
        # troubleshooting.
        self.assertEqual(log.company_id, self.company_a.pk)
        self.assertEqual(log.attempted_api_key, self.credential_a.key)
        self.assertEqual(log.total_invoices_in_batch, 0)

    def test_unknown_api_key_logs_with_no_company(self):
        body = {"invoices": [_valid_invoice_payload("AGENT-LOG-6")]}
        response = self._post(body, api_key="totally-unknown-key", secret="whatever")
        self.assertEqual(response.status_code, 401)

        log = SyncLog.objects.get()
        self.assertEqual(log.request_status, SyncLog.RequestStatus.AUTH_FAILED)
        self.assertIsNone(log.company)
        self.assertIsNone(log.api_credential)
        self.assertEqual(log.attempted_api_key, "totally-unknown-key")

    def test_missing_scope_logs_auth_failed(self):
        credential, secret = CompanyAPICredential.generate(
            company=self.company_a, scopes=[], label="No scope"
        )
        body = {"invoices": [_valid_invoice_payload("AGENT-LOG-7")]}
        response = self._post(body, api_key=credential.key, secret=secret)
        self.assertEqual(response.status_code, 403)

        log = SyncLog.objects.get()
        self.assertEqual(log.request_status, SyncLog.RequestStatus.AUTH_FAILED)
        self.assertEqual(log.company_id, self.company_a.pk)

    def test_logging_never_breaks_the_response_even_if_it_raises(self):
        with mock.patch(
            "integrations.sync_log.SyncLog.objects.create",
            side_effect=RuntimeError("boom"),
        ):
            body = {"invoices": [_valid_invoice_payload("AGENT-LOG-8")]}
            response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["status"], "created")
        self.assertEqual(SyncLog.objects.count(), 0)

    def test_truncates_raw_response_summary_over_200_entries(self):
        fake_request = type("FakeRequest", (), {"headers": {}, "company": self.company_a, "api_credential": self.credential_a})()
        results = [
            {"idempotency_key": f"K-{i}", "status": "created", "invoice_id": i}
            for i in range(250)
        ]
        record_sync_log(
            fake_request, request_status=SyncLog.RequestStatus.SUCCESS, results=results
        )
        log = SyncLog.objects.get()
        self.assertEqual(log.total_invoices_in_batch, 250)
        self.assertEqual(len(log.raw_response_summary["results"]), 200)
        self.assertTrue(log.raw_response_summary["truncated"])
        self.assertEqual(log.created_count, 250)


class InvoiceStatusTests(BulkImportAPITestCase):
    """Read-only status endpoint the agent polls to detect successful FBR
    submission. The agent only writes a log row when status == accepted and
    fbr_invoice_number is non-empty, so these lock that contract."""

    def _create_invoice(self, key):
        body = {"invoices": [_valid_invoice_payload(key)]}
        response = self._post(body, api_key=self.credential_a.key, secret=self.secret_a)
        return response.json()["results"][0]["invoice_id"]

    def test_accepted_invoice_returns_number_status_and_tax_authority(self):
        invoice_id = self._create_invoice("ST-ACCEPT")
        invoice = Invoice.objects.get(pk=invoice_id)
        invoice.status = Invoice.Status.ACCEPTED
        invoice.fbr_invoice_number = "1234567DI89012345"
        invoice.save(update_fields=["status", "fbr_invoice_number"])
        FBRSubmission.objects.create(
            company=self.company_a,
            invoice=invoice,
            kind=FBRSubmission.Kind.SUBMIT,
            submission_status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="1234567DI89012345",
            submitted_at=timezone.now(),
        )

        response = self._get_status(
            invoice_id, api_key=self.credential_a.key, secret=self.secret_a
        )
        self.assertEqual(response.status_code, 200)
        rows = response.json()["invoices"]
        self.assertEqual(len(rows), 1)
        row = rows[0]
        self.assertEqual(row["invoice_id"], invoice_id)
        self.assertEqual(row["status"], Invoice.Status.ACCEPTED)
        self.assertEqual(row["fbr_invoice_number"], "1234567DI89012345")
        self.assertEqual(row["tax_authority"], "FBR")
        self.assertEqual(row["buyer_name"], "Acme Traders")
        self.assertEqual(row["invoice_date"], timezone.localdate().isoformat())
        self.assertTrue(row["total_amount"])
        self.assertIsNotNone(row["submitted_at"])

    def test_draft_invoice_reports_draft_and_empty_number(self):
        invoice_id = self._create_invoice("ST-DRAFT")
        response = self._get_status(
            invoice_id, api_key=self.credential_a.key, secret=self.secret_a
        )
        row = response.json()["invoices"][0]
        self.assertEqual(row["status"], Invoice.Status.DRAFT)
        self.assertEqual(row["fbr_invoice_number"], "")
        self.assertIsNone(row["submitted_at"])

    def test_other_company_id_is_invisible(self):
        other_user = get_user_model().objects.create_user(
            email="owner-other@example.com", password="A-strong-password-123"
        )
        other_company = Company.objects.create(
            owner=other_user, legal_name="Other", ntn="9999999",
            address="R", province="Sindh", is_active=True,
        )
        other_invoice = Invoice.objects.create(
            company=other_company,
            invoice_ref_no="OTHER-1",
            invoice_date=timezone.now().date(),
            buyer_business_name="Other Buyer",
            buyer_registration_type="Registered",
            buyer_province="Sindh",
            buyer_address="X",
            status=Invoice.Status.ACCEPTED,
            fbr_invoice_number="SECRET-FBR",
        )
        mine_id = self._create_invoice("ST-ISO")
        response = self._get_status(
            f"{mine_id},{other_invoice.pk}",
            api_key=self.credential_a.key,
            secret=self.secret_a,
        )
        self.assertEqual(response.status_code, 200)
        returned_ids = {row["invoice_id"] for row in response.json()["invoices"]}
        self.assertEqual(returned_ids, {mine_id})
        # The other company's FBR number must never appear anywhere.
        self.assertNotIn("SECRET-FBR", response.content.decode())

    def test_key_without_scope_is_rejected(self):
        credential, secret = CompanyAPICredential.generate(
            company=self.company_a, scopes=["some_other_scope"], label="No scope"
        )
        invoice_id = self._create_invoice("ST-SCOPE")
        response = self._get_status(invoice_id, api_key=credential.key, secret=secret)
        self.assertEqual(response.status_code, 403)

    def test_missing_signature_is_rejected(self):
        response = self.client.get(reverse("integrations:invoice_status") + "?ids=1")
        self.assertEqual(response.status_code, 401)

    def test_no_valid_ids_is_bad_request(self):
        response = self._get_status(
            "abc,,", api_key=self.credential_a.key, secret=self.secret_a
        )
        self.assertEqual(response.status_code, 400)

    def test_over_100_ids_is_bad_request(self):
        ids = ",".join(str(i) for i in range(1, 102))
        response = self._get_status(
            ids, api_key=self.credential_a.key, secret=self.secret_a
        )
        self.assertEqual(response.status_code, 400)

    def test_expired_timestamp_is_rejected(self):
        invoice_id = self._create_invoice("ST-EXPIRE")
        response = self._get_status(
            invoice_id,
            api_key=self.credential_a.key,
            secret=self.secret_a,
            timestamp=str(time.time() - 600),
        )
        self.assertEqual(response.status_code, 401)
