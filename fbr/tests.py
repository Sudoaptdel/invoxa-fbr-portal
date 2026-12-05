import io
import json
import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest import mock
from urllib.error import HTTPError

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import get_user_model
from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from fbr import scenario_tests
from fbr.exceptions import (
    FBRAuthenticationError,
    FBRConfigurationError,
    FBRError,
    FBRNetworkError,
    FBRResponseError,
)
from fbr.models import AdminAuditLog, FBRScenarioTest, FBRSubmission
from fbr.services import (
    UNCONFIRMED_NETWORK_MESSAGE,
    submit_invoice,
    validate_invoice,
)
from invoices.models import Invoice, InvoiceItem

VALIDATE_OK = {"validationResponse": {"statusCode": "00", "status": "Valid"}}
SUBMIT_OK = {
    "validationResponse": {
        "statusCode": "00",
        "status": "Success",
        "invoiceStatuses": [{"invoiceNo": "FBR-998877"}],
    }
}


class FakeResponse:
    def __init__(self, payload, status=200):
        self._payload = payload
        self.status = status

    def read(self):
        # Raw bytes pass through untouched (malformed-response testing).
        if isinstance(self._payload, bytes):
            return self._payload
        return json.dumps(self._payload).encode("utf-8")

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False


def make_user(email, status="active"):
    user = get_user_model().objects.create_user(email=email, password="x")
    user.account_status = status
    user.is_email_verified = True
    user.save(update_fields=["account_status", "is_email_verified", "updated_at"])
    return user


def make_company(user, ntn, token="token-A", env="sandbox"):
    return Company.objects.create(
        owner=user,
        legal_name=f"Co {ntn}",
        ntn=ntn,
        address="1 Main Street",
        province="Punjab",
        is_active=True,
        fbr_environment=env,
        fbr_api_token=token,
    )


def make_invoice(company):
    invoice = Invoice.objects.create(
        company=company,
        invoice_date=timezone.localdate(),
        invoice_type=Invoice.InvoiceType.SALE,
        buyer_ntn_cnic="1234567",
        buyer_business_name="Buyer Co",
        buyer_registration_type="Registered",
        buyer_province="Punjab",
        buyer_address="2 Market Road",
        scenario_id="SN001",
    )
    InvoiceItem.objects.create(
        invoice=invoice,
        product_description="Widget",
        hs_code="8471.3000",
        sale_type="Goods",
        uom="Numbers, pieces, units",
        rate=Decimal("18.00"),
        quantity=Decimal("1.000"),
        unit_price=Decimal("100.00"),
        value_sales_excluding_tax=Decimal("100.00"),
        sales_tax=Decimal("18.00"),
        total_values=Decimal("118.00"),
    )
    return invoice


class FBRRequestConstructionTests(TestCase):
    def setUp(self):
        self.user = make_user("owner-a@example.com")
        self.company = make_company(self.user, "3310276810442", token="token-A")
        self.invoice = make_invoice(self.company)

    def test_validate_uses_company_token_and_sandbox_url(self):
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(VALIDATE_OK)
            validate_invoice(self.invoice, self.user)
        request = opener.call_args[0][0]
        self.assertEqual(request.full_url, settings.FBR_VALIDATE_URL_SANDBOX)
        self.assertEqual(request.get_header("Authorization"), "Bearer token-A")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        payload = json.loads(request.data)
        self.assertEqual(payload["sellerNTNCNIC"], self.company.ntn)
        # scenarioId is sandbox-only per the FBR spec; even this legacy
        # invoice (which still carries scenario_id in the DB) must not send it.
        self.assertNotIn("scenarioId", payload)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.READY_FOR_FBR)

    def test_submit_success_saves_fbr_invoice_number(self):
        self.invoice.status = Invoice.Status.READY_FOR_FBR
        self.invoice.save(update_fields=["status", "updated_at"])
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(SUBMIT_OK)
            submit_invoice(self.invoice, self.user)
        request = opener.call_args[0][0]
        self.assertEqual(request.full_url, settings.FBR_POST_URL_SANDBOX)
        self.assertEqual(request.get_header("Authorization"), "Bearer token-A")
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.ACCEPTED)
        self.assertEqual(self.invoice.fbr_invoice_number, "FBR-998877")
        attempt = FBRSubmission.objects.get(kind=FBRSubmission.Kind.SUBMIT)
        self.assertEqual(attempt.fbr_invoice_number, "FBR-998877")
        self.assertEqual(attempt.environment, "sandbox")
        self.assertNotIn("token-A", json.dumps(attempt.request_payload))

    def test_missing_company_token_blocks_submission(self):
        self.company.fbr_api_token = ""
        self.company.save(update_fields=["fbr_api_token", "updated_at"])
        with mock.patch("fbr.client.urlopen") as opener:
            with self.assertRaises(FBRConfigurationError):
                validate_invoice(self.invoice, self.user)
        opener.assert_not_called()

    def test_http_401_raises_authentication_error(self):
        self.invoice.status = Invoice.Status.READY_FOR_FBR
        self.invoice.save(update_fields=["status", "updated_at"])
        error = HTTPError(
            "https://gw.fbr.gov.pk",
            401,
            "Unauthorized",
            None,
            io.BytesIO(b'{"errorCode": "401", "error": "invalid token"}'),
        )
        with mock.patch("fbr.client.urlopen", side_effect=error):
            with self.assertRaises(FBRAuthenticationError):
                submit_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.FAILED)

    def test_production_environment_uses_production_urls_and_gate(self):
        user_b = make_user("owner-b@example.com", status="approved")
        prod_company = make_company(
            user_b, "1234567890123", token="token-P", env="production"
        )
        invoice = make_invoice(prod_company)
        # Non-active account is blocked from production.
        with self.assertRaises(FBRConfigurationError):
            validate_invoice(invoice, user_b)
        # Active account but an unverified connection is also blocked.
        user_b.account_status = "active"
        user_b.save(update_fields=["account_status", "updated_at"])
        with mock.patch("fbr.client.urlopen") as opener:
            with self.assertRaises(FBRConfigurationError):
                validate_invoice(invoice, user_b)
        opener.assert_not_called()
        # Active account + verified connection reaches the production URL.
        prod_company.connection_status = Company.ConnectionStatus.VERIFIED
        prod_company.save(update_fields=["connection_status", "updated_at"])
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(VALIDATE_OK)
            validate_invoice(invoice, user_b)
        request = opener.call_args[0][0]
        self.assertEqual(request.full_url, settings.FBR_VALIDATE_URL_PRODUCTION)
        self.assertEqual(request.get_header("Authorization"), "Bearer token-P")


class ProductionFailurePathTests(TestCase):
    """Production-only failure paths: an FBR failure must never leave the
    invoice stuck in SUBMITTING, never mark it accepted, and the submission
    attempt must always be recorded."""

    def setUp(self):
        self.user = make_user("owner-prod-fails@example.com")
        self.company = make_company(
            self.user, "5510276810442", token="token-PROD", env="production"
        )
        self.company.connection_status = Company.ConnectionStatus.VERIFIED
        self.company.save(update_fields=["connection_status", "updated_at"])
        self.invoice = make_invoice(self.company)
        self.invoice.status = Invoice.Status.READY_FOR_FBR
        self.invoice.save(update_fields=["status", "updated_at"])

    def test_production_http_500_is_not_confirmed_and_recorded(self):
        error_body = {"validationResponse": {"statusCode": "99", "error": "boom"}}
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(error_body, status=500)
            with self.assertRaises(FBRError):
                submit_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertNotEqual(self.invoice.status, Invoice.Status.SUBMITTING)
        self.assertEqual(self.invoice.status, Invoice.Status.NOT_CONFIRMED)
        self.assertEqual(self.invoice.fbr_invoice_number, "")
        attempt = FBRSubmission.objects.get(kind=FBRSubmission.Kind.SUBMIT)
        self.assertEqual(attempt.http_status, 500)
        self.assertEqual(attempt.environment, "production")

    def test_production_timeout_is_not_confirmed_and_recorded(self):
        with mock.patch("fbr.client.urlopen", side_effect=TimeoutError("stalled")):
            with self.assertRaises(FBRNetworkError):
                submit_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertNotEqual(self.invoice.status, Invoice.Status.SUBMITTING)
        self.assertEqual(self.invoice.status, Invoice.Status.NOT_CONFIRMED)
        attempt = FBRSubmission.objects.get(kind=FBRSubmission.Kind.SUBMIT)
        self.assertEqual(attempt.error_code, "timeout")
        self.assertNotIn("token-PROD", json.dumps(attempt.request_payload))

    def test_network_socket_exceptions_reset_submitting_status_and_log(self):
        import ssl
        from http.client import RemoteDisconnected

        exceptions = [
            RemoteDisconnected("Remote end closed connection without response"),
            ssl.SSLError("SSL handshake failed"),
            ConnectionResetError("Connection reset by peer"),
        ]
        for exc in exceptions:
            self.invoice.status = Invoice.Status.READY_FOR_FBR
            self.invoice.save(update_fields=["status", "updated_at"])
            with mock.patch("fbr.client.urlopen", side_effect=exc):
                with self.assertRaises(FBRNetworkError):
                    submit_invoice(self.invoice, self.user)
            self.invoice.refresh_from_db()
            self.assertNotEqual(self.invoice.status, Invoice.Status.SUBMITTING)
            self.assertEqual(self.invoice.status, Invoice.Status.NOT_CONFIRMED)
            attempt = FBRSubmission.objects.filter(
                kind=FBRSubmission.Kind.SUBMIT
            ).last()
            self.assertIsNotNone(attempt)
            self.assertEqual(attempt.submission_status, Invoice.Status.NOT_CONFIRMED)

    def test_submit_view_network_error_redirects_not_500_and_flashes_message(self):
        """End-to-end proof for the reported bug: a RemoteDisconnected during a
        view-triggered submit must NOT crash with a 500, must leave the invoice
        in NOT_CONFIRMED (never stuck in SUBMITTING), and must flash a clear,
        non-technical message telling the user to check status before retrying."""
        from http.client import RemoteDisconnected

        client = Client()
        client.force_login(self.user)
        submit_url = reverse("invoices:submit", args=[self.invoice.pk])
        with mock.patch(
            "fbr.client.urlopen",
            side_effect=RemoteDisconnected("Remote end closed connection"),
        ):
            response = client.post(submit_url)

        # Not an unhandled 500 -- the view redirects back to the detail page.
        self.assertEqual(response.status_code, 302)
        self.invoice.refresh_from_db()
        self.assertNotEqual(self.invoice.status, Invoice.Status.SUBMITTING)
        self.assertEqual(self.invoice.status, Invoice.Status.NOT_CONFIRMED)

        # The user sees the clear, non-technical guidance (no raw exception).
        flashed = [m.message for m in messages.get_messages(response.wsgi_request)]
        self.assertIn(UNCONFIRMED_NETWORK_MESSAGE, flashed)

        # The attempt is recorded with the friendly message and NOT_CONFIRMED
        # outcome; the raw technical detail is preserved separately.
        attempt = FBRSubmission.objects.filter(
            kind=FBRSubmission.Kind.SUBMIT
        ).last()
        self.assertIsNotNone(attempt)
        self.assertEqual(attempt.submission_status, Invoice.Status.NOT_CONFIRMED)
        self.assertEqual(attempt.error_message, UNCONFIRMED_NETWORK_MESSAGE)
        self.assertIn("RemoteDisconnected", attempt.response_payload.get("error", ""))

    def test_production_malformed_http_200_never_sticks_in_submitting(self):
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(b"<html>not json</html>")
            with self.assertRaises(FBRResponseError):
                submit_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertNotEqual(self.invoice.status, Invoice.Status.SUBMITTING)
        self.assertNotEqual(self.invoice.status, Invoice.Status.ACCEPTED)
        self.assertEqual(self.invoice.status, Invoice.Status.NOT_CONFIRMED)
        self.assertEqual(self.invoice.fbr_invoice_number, "")
        attempt = FBRSubmission.objects.get(kind=FBRSubmission.Kind.SUBMIT)
        self.assertEqual(attempt.submission_status, Invoice.Status.NOT_CONFIRMED)
        self.assertEqual(attempt.error_code, "invalid_json")

    def test_production_validate_malformed_response_records_attempt(self):
        self.invoice.status = Invoice.Status.DRAFT
        self.invoice.save(update_fields=["status", "updated_at"])
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(b"<html>not json</html>")
            with self.assertRaises(FBRResponseError):
                validate_invoice(self.invoice, self.user)
        self.invoice.refresh_from_db()
        self.assertEqual(self.invoice.status, Invoice.Status.DRAFT)
        attempt = FBRSubmission.objects.get(kind=FBRSubmission.Kind.VALIDATE)
        self.assertEqual(attempt.validation_status, "failed")


class CompanyIsolationTests(TestCase):
    def setUp(self):
        self.user_a = make_user("a@example.com")
        self.user_b = make_user("b@example.com")
        self.company_a = make_company(self.user_a, "3310276810442", token="token-A")
        self.company_b = make_company(self.user_b, "4410276810442", token="token-B")
        self.invoice_a = make_invoice(self.company_a)
        self.client = Client()
        self.client.force_login(self.user_b)

    def get(self, path):
        return self.client.get(path)

    def post(self, path):
        return self.client.post(path)

    def test_company_b_cannot_read_company_a_invoice(self):
        self.assertEqual(self.get(f"/invoices/{self.invoice_a.pk}/").status_code, 404)

    def test_company_b_cannot_validate_company_a_invoice(self):
        response = self.post(f"/invoices/{self.invoice_a.pk}/validate/")
        self.assertEqual(response.status_code, 404)

    def test_company_b_cannot_see_company_a_token(self):
        response = self.get("/company/settings/")
        self.assertEqual(response.status_code, 200)
        self.assertNotContains(response, "token-A")


class PerCompanyCredentialTests(TestCase):
    """Company A + Token A -> Invoice A uses Token A; Company B + Token B -> Invoice B uses Token B."""

    def setUp(self):
        self.user_a = make_user("a@example.com")
        self.user_b = make_user("b@example.com")
        self.company_a = make_company(self.user_a, "3310276810442", token="TOKEN_A")
        self.company_b = make_company(self.user_b, "4410276810442", token="TOKEN_B")
        self.invoice_a = make_invoice(self.company_a)
        self.invoice_b = make_invoice(self.company_b)

    def _captured_authorization(self, invoice, user):
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(VALIDATE_OK)
            validate_invoice(invoice, user)
            return opener.call_args[0][0].get_header("Authorization")

    def test_each_companies_invoice_uses_its_own_token(self):
        self.assertEqual(
            self._captured_authorization(self.invoice_a, self.user_a),
            "Bearer TOKEN_A",
        )
        self.assertEqual(
            self._captured_authorization(self.invoice_b, self.user_b),
            "Bearer TOKEN_B",
        )

    def test_frontend_parameters_cannot_override_the_companies_credential(self):
        client = Client()
        client.force_login(self.user_a)
        with mock.patch("fbr.client.urlopen") as opener:
            opener.return_value = FakeResponse(VALIDATE_OK)
            client.post(
                f"/invoices/{self.invoice_a.pk}/validate/",
                {
                    "company": self.company_b.pk,
                    "company_id": self.company_b.pk,
                    "fbr_api_token": "TOKEN_B",
                    "token": "TOKEN_B",
                },
            )
            self.assertEqual(
                opener.call_args[0][0].get_header("Authorization"),
                "Bearer TOKEN_A",
            )


class CompanyCredentialUITests(TestCase):
    def setUp(self):
        self.user = make_user("owner-ui@example.com")
        self.company = make_company(self.user, "3310276810442", token="")
        self.client = Client()
        self.client.force_login(self.user)

    def test_token_is_written_but_never_rendered(self):
        response = self.client.post(
            "/company/connection/",
            {
                "fbr_environment": "sandbox",
                "fbr_api_token": "secret-token-1234",
            },
        )
        self.assertEqual(response.status_code, 302)
        self.company.refresh_from_db()
        self.assertEqual(self.company.fbr_api_token, "secret-token-1234")
        page = self.client.get("/company/connection/")
        self.assertNotContains(page, "secret-token-1234")
        # Only the masked tail (last 4 characters) may be shown.
        self.assertContains(page, "1234")
        profile = self.client.get("/company/settings/")
        self.assertNotContains(profile, "secret-token-1234")


# ---------------------------------------------------------------------------
# Admin-only sandbox scenario testing (SN001-SN028)
#
# The SN001/SN002 payloads below are synthetic test fixtures written to a
# temporary directory during the test run — they are NOT official FBR
# scenario data and are never installed into fbr/scenarios/.
# ---------------------------------------------------------------------------

SN001_FIXTURE = {
    "invoiceType": "Sale Invoice",
    "invoiceDate": "2025-05-10",
    "sellerNTNCNIC": "0000000",
    "sellerBusinessName": "Fixture Seller",
    "sellerProvince": "Sindh",
    "sellerAddress": "Fixture Address",
    "buyerNTNCNIC": "1234567",
    "buyerBusinessName": "Fixture Buyer",
    "buyerProvince": "Punjab",
    "buyerAddress": "Buyer Address",
    "buyerRegistrationType": "Registered",
    "invoiceRefNo": "FIXTURE-REF",
    "scenarioId": "SN001",
    "items": [
        {
            "hsCode": "8471.3000",
            "productDescription": "Fixture item",
            "rate": "18%",
            "uoM": "Each",
            "quantity": 1,
            "totalValues": 1180,
            "valueSalesExcludingST": 1000,
            "salesTaxApplicable": 180,
            "saleType": "Goods",
        }
    ],
}
SN002_FIXTURE = {**SN001_FIXTURE, "scenarioId": "SN002"}

SCENARIO_VALIDATE_OK = (
    200,
    {"validationResponse": {"statusCode": "00", "status": "Valid"}},
    "",
)
SCENARIO_SUBMIT_OK = (
    200,
    {
        "validationResponse": {
            "statusCode": "00",
            "status": "Success",
            "invoiceStatuses": [{"invoiceNo": "SBX-SN001-1", "statusCode": "00"}],
        }
    },
    "",
)
SCENARIO_VALIDATE_FAIL = (
    200,
    {
        "validationResponse": {
            "statusCode": "01",
            "status": "Invalid",
            "error": "Fixture validation error",
        }
    },
    "",
)


def make_admin(email="admin@example.com"):
    user = get_user_model().objects.create_user(email=email, password="x")
    user.is_staff = True
    user.save(update_fields=["is_staff", "updated_at"])
    return user


class ScenarioDirMixin:
    """Point the scenario loader at a temp dir with fixture JSON files."""

    def setUp(self):
        super().setUp()
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        tmp_path = Path(self._tmp.name)
        (tmp_path / "SN001.json").write_text(
            json.dumps(SN001_FIXTURE), encoding="utf-8"
        )
        (tmp_path / "SN002.json").write_text(
            json.dumps(SN002_FIXTURE), encoding="utf-8"
        )
        patcher = mock.patch.object(scenario_tests, "SCENARIOS_DIR", tmp_path)
        patcher.start()
        self.addCleanup(patcher.stop)


class ScenarioServiceTests(ScenarioDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.user = make_user("owner-scenario@example.com")
        self.company = make_company(self.user, "3310276810442", token="token-A")

    def test_validate_then_post_success_records_passed(self):
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.side_effect = [SCENARIO_VALIDATE_OK, SCENARIO_SUBMIT_OK]
            result = scenario_tests.run_scenario_test(self.company, "SN001", self.admin)

        self.assertEqual(result.status, FBRScenarioTest.Status.PASSED)
        self.assertEqual(result.fbr_invoice_number, "SBX-SN001")
        self.assertEqual(result.tested_by, self.admin)
        self.assertEqual(result.company, self.company)

        # Validation happened before posting, both on the sandbox URLs with
        # the company's own token.
        self.assertEqual(post_json_mock.call_count, 2)
        validate_call, post_call = post_json_mock.call_args_list
        self.assertEqual(validate_call.args[0], settings.FBR_VALIDATE_URL_SANDBOX)
        self.assertEqual(post_call.args[0], settings.FBR_POST_URL_SANDBOX)
        self.assertEqual(validate_call.args[2], "token-A")
        self.assertEqual(post_call.args[2], "token-A")

        # Dynamic fields: company seller data, today's date, unique ref.
        payload = validate_call.args[1]
        self.assertEqual(payload["sellerNTNCNIC"], self.company.ntn)
        self.assertEqual(payload["sellerBusinessName"], self.company.legal_name)
        self.assertEqual(payload["sellerProvince"], self.company.province)
        self.assertEqual(payload["sellerAddress"], self.company.address)
        self.assertEqual(payload["invoiceDate"], timezone.localdate().isoformat())
        self.assertTrue(payload["invoiceRefNo"].startswith("SCENARIO-SN001-"))
        self.assertNotEqual(payload["invoiceRefNo"], "FIXTURE-REF")
        # Scenario-specific values are preserved untouched.
        self.assertEqual(payload["items"][0]["hsCode"], "8471.3000")
        self.assertEqual(payload["items"][0]["rate"], "18%")
        self.assertEqual(payload["buyerRegistrationType"], "Registered")
        # Buyer data preserved from the fixture (no overrides configured).
        self.assertEqual(payload["buyerNTNCNIC"], "1234567")

        # Both steps were audited.
        actions = AdminAuditLog.objects.filter(company=self.company).values_list(
            "action", "result"
        )
        self.assertIn(("scenario_validation", "passed"), actions)
        self.assertIn(("scenario_posting", "passed"), actions)

    def test_unique_invoice_ref_per_run(self):
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.side_effect = [
                SCENARIO_VALIDATE_OK,
                SCENARIO_SUBMIT_OK,
                SCENARIO_VALIDATE_OK,
                SCENARIO_SUBMIT_OK,
            ]
            first = scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
            second = scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
        self.assertNotEqual(first.invoice_ref_no, second.invoice_ref_no)

    def test_validation_failure_skips_posting(self):
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.return_value = SCENARIO_VALIDATE_FAIL
            result = scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
        self.assertEqual(result.status, FBRScenarioTest.Status.FAILED)
        self.assertEqual(result.stage, FBRScenarioTest.Stage.VALIDATION)
        self.assertIn("Fixture validation error", result.error_message)
        # Posting endpoint was never called.
        self.assertEqual(post_json_mock.call_count, 1)
        self.assertEqual(
            post_json_mock.call_args.args[0], settings.FBR_VALIDATE_URL_SANDBOX
        )

    def test_production_connection_refused_before_any_request(self):
        self.company.fbr_environment = "production"
        self.company.save(update_fields=["fbr_environment", "updated_at"])
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            result = scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
        post_json_mock.assert_not_called()
        self.assertEqual(result.status, FBRScenarioTest.Status.FAILED)
        self.assertEqual(result.error_code, "production_guard")

    def test_missing_token_fails_without_http(self):
        self.company.fbr_api_token = ""
        self.company.save(update_fields=["fbr_api_token", "updated_at"])
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            result = scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
        post_json_mock.assert_not_called()
        self.assertEqual(result.error_code, "missing_token")

    def test_missing_scenario_file_fails_gracefully(self):
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            result = scenario_tests.run_scenario_test(self.company, "SN003", self.admin)
        post_json_mock.assert_not_called()
        self.assertEqual(result.status, FBRScenarioTest.Status.FAILED)
        self.assertEqual(result.error_code, "scenario_missing")

    def test_unknown_scenario_id_fails_gracefully(self):
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            result = scenario_tests.run_scenario_test(self.company, "SN999", self.admin)
        post_json_mock.assert_not_called()
        self.assertEqual(result.error_code, "invalid_scenario")

    def test_each_company_uses_its_own_token_and_seller_data(self):
        user_b = make_user("owner-scenario-b@example.com")
        company_b = make_company(user_b, "4410276810442", token="token-B")
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.side_effect = [
                SCENARIO_VALIDATE_OK,
                SCENARIO_SUBMIT_OK,
                SCENARIO_VALIDATE_OK,
                SCENARIO_SUBMIT_OK,
            ]
            scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
            scenario_tests.run_scenario_test(company_b, "SN001", self.admin)
        tokens = [call.args[2] for call in post_json_mock.call_args_list]
        self.assertEqual(tokens, ["token-A", "token-A", "token-B", "token-B"])
        payload_b = post_json_mock.call_args_list[2].args[1]
        self.assertEqual(payload_b["sellerNTNCNIC"], company_b.ntn)
        self.assertNotEqual(payload_b["sellerNTNCNIC"], self.company.ntn)

    def test_results_belong_to_the_correct_company(self):
        user_b = make_user("owner-scenario-c@example.com")
        company_b = make_company(user_b, "4410276810442", token="token-B")
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.side_effect = [SCENARIO_VALIDATE_OK, SCENARIO_SUBMIT_OK]
            scenario_tests.run_scenario_test(self.company, "SN001", self.admin)
        self.assertEqual(FBRScenarioTest.objects.filter(company=company_b).count(), 0)
        self.assertEqual(
            FBRScenarioTest.objects.filter(company=self.company).count(), 1
        )

    def test_mark_connection_verified_is_explicit_and_audited(self):
        scenario_tests.mark_connection_verified(self.company, self.admin)
        self.company.refresh_from_db()
        self.assertEqual(
            self.company.connection_status, Company.ConnectionStatus.VERIFIED
        )
        entry = AdminAuditLog.objects.get(
            company=self.company, action="connection_verification"
        )
        self.assertEqual(entry.admin_user, self.admin)
        self.assertEqual(entry.result, "verified")


class ScenarioAdminViewTests(ScenarioDirMixin, TestCase):
    def setUp(self):
        super().setUp()
        self.admin = make_admin()
        self.user = make_user("owner-views@example.com")
        self.company = make_company(self.user, "3310276810442", token="token-A")
        self.list_url = reverse("fbr:connection_list")
        self.detail_url = reverse("fbr:connection_detail", args=[self.company.pk])
        self.test_url = reverse("fbr:scenario_test_run", args=[self.company.pk])
        self.verify_url = reverse("fbr:connection_verify", args=[self.company.pk])

    def test_anonymous_users_are_redirected_to_login(self):
        response = Client().get(self.list_url)
        self.assertEqual(response.status_code, 302)
        self.assertIn(reverse("accounts:login"), response.url)

    def test_customer_users_get_403_on_all_scenario_urls(self):
        client = Client()
        client.force_login(self.user)
        self.assertEqual(client.get(self.list_url).status_code, 403)
        self.assertEqual(client.get(self.detail_url).status_code, 403)
        self.assertEqual(
            client.post(self.test_url, {"scenario_id": "SN001"}).status_code, 403
        )
        self.assertEqual(client.post(self.verify_url).status_code, 403)

    def test_admin_list_shows_all_companies(self):
        other = make_company(make_user("owner-other@example.com"), "4410276810442")
        client = Client()
        client.force_login(self.admin)
        response = client.get(self.list_url)
        self.assertContains(response, self.company.legal_name)
        self.assertContains(response, other.legal_name)
        self.assertContains(response, "Pending Verification")
        # Tokens are never rendered.
        self.assertNotContains(response, "token-A")

    def test_admin_detail_shows_scenario_selector_for_sandbox(self):
        client = Client()
        client.force_login(self.admin)
        response = client.get(self.detail_url)
        self.assertEqual(response.status_code, 200)
        body = response.content.decode()
        self.assertContains(response, "Sandbox Scenario Testing")
        self.assertContains(response, "Test Selected Scenarios")
        self.assertContains(response, "scenario-SN001")
        self.assertContains(response, "scenario-SN028")
        # The not-installed SN028 checkbox is disabled.
        self.assertIn('id="scenario-SN028"', body)

    def test_admin_detail_for_production_shows_guard_without_selector(self):
        self.company.fbr_environment = "production"
        self.company.save(update_fields=["fbr_environment", "updated_at"])
        client = Client()
        client.force_login(self.admin)
        response = client.get(self.detail_url)
        body = response.content.decode()
        self.assertContains(
            response, "Scenario testing is only available for sandbox connections"
        )
        self.assertNotIn("scenario-SN001", body)

    def test_scenario_run_view_returns_json_result(self):
        client = Client()
        client.force_login(self.admin)
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.side_effect = [SCENARIO_VALIDATE_OK, SCENARIO_SUBMIT_OK]
            response = client.post(self.test_url, {"scenario_id": "SN001"})
        self.assertEqual(response.status_code, 200)
        data = response.json()
        self.assertTrue(data["ok"])
        self.assertEqual(data["scenario_id"], "SN001")
        self.assertEqual(data["fbr_invoice_number"], "SBX-SN001")
        self.assertNotIn("token-A", json.dumps(data))

    def test_scenario_run_view_rejects_unknown_scenario_id(self):
        client = Client()
        client.force_login(self.admin)
        response = client.post(self.test_url, {"scenario_id": "XX001"})
        self.assertEqual(response.status_code, 400)
        self.assertFalse(response.json()["ok"])

    def test_scenario_run_view_requires_post(self):
        client = Client()
        client.force_login(self.admin)
        self.assertEqual(client.get(self.test_url).status_code, 405)

    def test_scenario_run_on_production_connection_never_calls_fbr(self):
        self.company.fbr_environment = "production"
        self.company.save(update_fields=["fbr_environment", "updated_at"])
        client = Client()
        client.force_login(self.admin)
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            response = client.post(self.test_url, {"scenario_id": "SN001"})
        post_json_mock.assert_not_called()
        data = response.json()
        self.assertFalse(data["ok"])
        self.assertIn("sandbox", data["error"])

    def test_verify_marks_connection_and_redirects(self):
        client = Client()
        client.force_login(self.admin)
        response = client.post(self.verify_url)
        self.assertRedirects(response, self.detail_url)
        self.company.refresh_from_db()
        self.assertEqual(
            self.company.connection_status, Company.ConnectionStatus.VERIFIED
        )
        self.assertTrue(
            AdminAuditLog.objects.filter(
                company=self.company, action="connection_verification"
            ).exists()
        )

    def test_verify_requires_post(self):
        client = Client()
        client.force_login(self.admin)
        self.assertEqual(client.get(self.verify_url).status_code, 405)

    def test_batch_scenarios_run_independently(self):
        """SN001 passing and SN002 failing must both be recorded."""
        client = Client()
        client.force_login(self.admin)
        with mock.patch("fbr.scenario_tests.post_json") as post_json_mock:
            post_json_mock.side_effect = [
                SCENARIO_VALIDATE_OK,
                SCENARIO_SUBMIT_OK,
                SCENARIO_VALIDATE_FAIL,
            ]
            first = client.post(self.test_url, {"scenario_id": "SN001"}).json()
            second = client.post(self.test_url, {"scenario_id": "SN002"}).json()
        self.assertTrue(first["ok"])
        self.assertFalse(second["ok"])
        self.assertEqual(second["stage"], "validation")
        self.assertEqual(
            FBRScenarioTest.objects.filter(company=self.company).count(), 2
        )


class InstalledScenarioPayloadTests(TestCase):
    """The shipped fbr/scenario_payloads/ files (wrapped format split from the
    master scenarios.json) must load correctly and carry no API tokens."""

    def test_all_28_scenarios_are_installed(self):
        installed = [
            scenario["id"]
            for scenario in scenario_tests.available_scenarios()
            if scenario["installed"]
        ]
        self.assertEqual(installed, list(scenario_tests.ALLOWED_SCENARIO_IDS))

    def test_wrapped_files_load_their_payload(self):
        for scenario_id in ("SN001", "SN010", "SN028"):
            with self.subTest(scenario=scenario_id):
                payload = scenario_tests.load_scenario(scenario_id)
                self.assertEqual(payload.get("scenarioId"), scenario_id)
                self.assertIsInstance(payload.get("items"), list)

    def test_scenario_files_contain_no_tokens(self):
        for path in scenario_tests.SCENARIOS_DIR.glob("SN*.json"):
            text = path.read_text(encoding="utf-8").lower()
            with self.subTest(file=path.name):
                self.assertNotIn("bearer", text)
                self.assertNotIn('"auth"', text)
                self.assertNotIn('"token"', text)
