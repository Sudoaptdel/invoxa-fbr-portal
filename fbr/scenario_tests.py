"""Admin-only FBR SANDBOX scenario testing (SN001-SN028).

The official scenario files live in ``fbr/scenario_payloads/SNxxx.json``
(one file per scenario, split from the master scenarios.json) and are
deployed with the code — they are never accepted from or editable via the
web. Each file carries request metadata plus the payload under
``body.content``; legacy payload-only files are still accepted. The files
never contain API tokens — the token always comes from the company's own
connection settings.

Safety properties enforced here (defense in depth):

* Scenario tests ALWAYS use ``settings.FBR_VALIDATE_URL_SANDBOX`` and
  ``settings.FBR_POST_URL_SANDBOX`` directly. Endpoint selection never comes
  from a request, a company field, or ``urls_for()``.
* A connection whose environment is not ``sandbox`` is refused BEFORE any
  HTTP request is made.
* The company's own ``fbr_api_token`` is used and never stored, logged, or
  returned in responses.
* Every run validates BEFORE posting; posting happens only after a
  successful validation.
"""

import copy
import json
import logging
import uuid
from pathlib import Path

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from companies.models import Company

from .client import post_json
from .exceptions import FBRConfigurationError, FBRError
from .models import AdminAuditLog, FBRScenarioTest
from .responses import (
    error_code,
    error_message,
    extract_fbr_invoice_number,
    is_successful,
)
from .services import _sanitize_payload

logger = logging.getLogger(__name__)

SCENARIOS_DIR = Path(__file__).resolve().parent / "scenario_payloads"
ALLOWED_SCENARIO_IDS = tuple(f"SN{number:03d}" for number in range(1, 29))

# Buyer fields may be overridden from settings; when blank the official
# scenario JSON buyer data is preserved unchanged (requirement: never invent
# buyer NTN/CNIC values).
_BUYER_SETTING_MAP = (
    ("buyerNTNCNIC", "FBR_SCENARIO_TEST_BUYER_NTNCNIC"),
    ("buyerBusinessName", "FBR_SCENARIO_TEST_BUYER_BUSINESS_NAME"),
    ("buyerProvince", "FBR_SCENARIO_TEST_BUYER_PROVINCE"),
    ("buyerAddress", "FBR_SCENARIO_TEST_BUYER_ADDRESS"),
)


def is_allowed_scenario_id(scenario_id):
    return scenario_id in ALLOWED_SCENARIO_IDS


def _scenario_path(scenario_id):
    return SCENARIOS_DIR / f"{scenario_id}.json"


def _extract_payload(data):
    """Return the invoice payload from a scenario file.

    Supports the wrapped definition format (``body.content``, produced when
    splitting the master scenarios.json) as well as legacy payload-only
    files where the payload sits at the top level.
    """
    body = data.get("body")
    if isinstance(body, dict) and isinstance(body.get("content"), dict):
        return body["content"]
    return data


def available_scenarios():
    """Metadata for the admin selector: id, installed flag, optional name."""
    scenarios = []
    for scenario_id in ALLOWED_SCENARIO_IDS:
        path = _scenario_path(scenario_id)
        name = ""
        installed = path.is_file()
        if installed:
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                name = str(
                    data.get("scenarioName") or data.get("name") or ""
                ).strip()
            except (OSError, json.JSONDecodeError):
                installed = False
        scenarios.append({"id": scenario_id, "installed": installed, "name": name})
    return scenarios


def load_scenario(scenario_id):
    """Load one official scenario payload; raises FBRConfigurationError otherwise."""
    if not is_allowed_scenario_id(scenario_id):
        raise FBRConfigurationError(
            "Unknown scenario id.", code="invalid_scenario"
        )
    path = _scenario_path(scenario_id)
    if not path.is_file():
        raise FBRConfigurationError(
            f"Scenario file {scenario_id}.json is not installed on the server.",
            code="scenario_missing",
        )
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise FBRConfigurationError(
            f"Scenario file {scenario_id}.json is not valid JSON.",
            code="scenario_invalid",
            technical=str(exc),
        ) from exc
    payload = _extract_payload(data) if isinstance(data, dict) else None
    if not isinstance(payload, dict) or not isinstance(payload.get("items"), list):
        raise FBRConfigurationError(
            f"Scenario file {scenario_id}.json has an invalid structure.",
            code="scenario_invalid",
        )
    return payload


def generate_invoice_ref_no(scenario_id):
    """Collision-safe unique invoiceRefNo for every test submission."""
    stamp = timezone.now().strftime("%Y%m%d")
    return f"SCENARIO-{scenario_id}-{stamp}-{uuid.uuid4().hex[:8].upper()}"


def build_scenario_payload(company, scenario, scenario_id, *, invoice_ref_no, invoice_date):
    """Return a scenario payload with dynamic fields applied.

    Only the seller/company fields, invoiceDate and invoiceRefNo are dynamic.
    Scenario-specific values (hsCode, rate, saleType, SRO fields, quantities,
    product descriptions, buyer registration type, …) are preserved exactly
    as supplied in the official scenario JSON.
    """
    if not (company.ntn or "").strip():
        raise FBRConfigurationError(
            "Company profile is missing its NTN. Complete the company profile first.",
            code="missing_ntn",
        )
    if not (company.address or "").strip():
        raise FBRConfigurationError(
            "Company profile is missing its address. Complete the company profile first.",
            code="missing_address",
        )
    if not (company.legal_name or "").strip() or not (company.province or "").strip():
        raise FBRConfigurationError(
            "Company profile is incomplete (business name / province).",
            code="missing_company_info",
        )

    payload = copy.deepcopy(scenario)  # never mutate the loaded scenario
    payload["sellerNTNCNIC"] = company.ntn.strip()
    payload["sellerBusinessName"] = company.legal_name.strip()
    payload["sellerProvince"] = company.province.strip()
    payload["sellerAddress"] = company.address.strip()
    payload["invoiceDate"] = invoice_date.isoformat()
    payload["invoiceRefNo"] = invoice_ref_no
    payload.setdefault("scenarioId", scenario_id)

    for field, setting_name in _BUYER_SETTING_MAP:
        override = (getattr(settings, setting_name, "") or "").strip()
        if override:
            payload[field] = override
    return payload


def _require_sandbox(company):
    """Absolute production guard: scenario tests are sandbox-only."""
    if company.fbr_environment != Company.FBREnvironment.SANDBOX:
        raise FBRConfigurationError(
            "Scenario testing is only allowed for sandbox connections. "
            "No FBR request was sent.",
            code="production_guard",
        )


def _require_company_token(company):
    token = (company.fbr_api_token or "").strip()
    if not token:
        raise FBRConfigurationError(
            "No FBR API token saved for this company.", code="missing_token"
        )
    return token


def _audit(admin_user, company, action, scenario_id="", result="", detail=""):
    return AdminAuditLog.objects.create(
        admin_user=admin_user if getattr(admin_user, "is_staff", False) else None,
        company=company,
        scenario_id=scenario_id,
        action=action,
        result=result,
        detail=detail,
    )


def _record_test(company, scenario_id, admin_user, **fields):
    return FBRScenarioTest.objects.create(
        company=company,
        scenario_id=scenario_id,
        tested_by=admin_user if getattr(admin_user, "is_staff", False) else None,
        **fields,
    )


def run_scenario_test(company, scenario_id, admin_user):
    """Validate then post ONE scenario against the FBR sandbox.

    Always returns an FBRScenarioTest row; per-scenario failures are captured
    in the row so a batch of scenarios can continue after individual errors.
    """
    today = timezone.localdate()
    ref_no = generate_invoice_ref_no(scenario_id)
    base = {"invoice_ref_no": ref_no, "invoice_date": today}

    def failed(stage, code, message, validation_response=None, posting_response=None):
        return _record_test(
            company,
            scenario_id,
            admin_user,
            status=FBRScenarioTest.Status.FAILED,
            stage=stage,
            error_code=code or "",
            error_message=message or "",
            validation_response=_sanitize_payload(validation_response or {}),
            posting_response=_sanitize_payload(posting_response or {}),
            **base,
        )

    # --- Local checks (sandbox guard, token, scenario file, company data) ---
    try:
        _require_sandbox(company)
        token = _require_company_token(company)
        scenario = load_scenario(scenario_id)
        payload = build_scenario_payload(
            company, scenario, scenario_id, invoice_ref_no=ref_no, invoice_date=today
        )
    except FBRError as exc:
        _audit(
            admin_user,
            company,
            AdminAuditLog.Action.SCENARIO_VALIDATION,
            scenario_id,
            "failed",
            exc.message,
        )
        return failed(FBRScenarioTest.Stage.LOCAL, exc.code, exc.message)
    except Exception as exc:  # never leak tracebacks to the browser
        logger.exception(
            "Scenario test setup failed (company=%s scenario=%s)",
            company.pk,
            scenario_id,
        )
        return failed(
            FBRScenarioTest.Stage.LOCAL,
            "internal",
            "Unexpected server error while preparing the scenario test.",
        )

    # --- STEP 1: validation against the SANDBOX validation endpoint only ---
    try:
        http_status, parsed, raw = post_json(
            settings.FBR_VALIDATE_URL_SANDBOX, payload, token
        )
    except FBRError as exc:
        _audit(
            admin_user,
            company,
            AdminAuditLog.Action.SCENARIO_VALIDATION,
            scenario_id,
            "failed",
            exc.message,
        )
        return failed(
            FBRScenarioTest.Stage.VALIDATION,
            exc.code,
            exc.message,
            validation_response={"error": exc.technical or exc.message},
        )
    except Exception:
        logger.exception(
            "Scenario validation crashed (company=%s scenario=%s)",
            company.pk,
            scenario_id,
        )
        return failed(
            FBRScenarioTest.Stage.VALIDATION,
            "internal",
            "Unexpected server error during scenario validation.",
        )

    validation_response = parsed or ({"raw": raw} if raw else {})
    if not is_successful(parsed, http_status):
        message = error_message(parsed) or f"FBR validation failed (HTTP {http_status})."
        _audit(
            admin_user,
            company,
            AdminAuditLog.Action.SCENARIO_VALIDATION,
            scenario_id,
            "failed",
            message,
        )
        return failed(
            FBRScenarioTest.Stage.VALIDATION,
            error_code(parsed) or str(http_status),
            message,
            validation_response=validation_response,
        )
    _audit(
        admin_user,
        company,
        AdminAuditLog.Action.SCENARIO_VALIDATION,
        scenario_id,
        "passed",
        f"HTTP {http_status}",
    )

    # --- STEP 2: posting, only after a successful validation ---------------
    try:
        post_status, post_parsed, post_raw = post_json(
            settings.FBR_POST_URL_SANDBOX, payload, token
        )
    except FBRError as exc:
        _audit(
            admin_user,
            company,
            AdminAuditLog.Action.SCENARIO_POSTING,
            scenario_id,
            "failed",
            exc.message,
        )
        return failed(
            FBRScenarioTest.Stage.POSTING,
            exc.code,
            exc.message,
            validation_response=validation_response,
            posting_response={"error": exc.technical or exc.message},
        )
    except Exception:
        logger.exception(
            "Scenario posting crashed (company=%s scenario=%s)", company.pk, scenario_id
        )
        return failed(
            FBRScenarioTest.Stage.POSTING,
            "internal",
            "Unexpected server error during scenario posting.",
            validation_response=validation_response,
        )

    posting_response = post_parsed or ({"raw": post_raw} if post_raw else {})
    fbr_number = extract_fbr_invoice_number(post_parsed or {})
    posted = bool(post_status == 200 and fbr_number)
    message = "" if posted else (
        error_message(post_parsed)
        or "FBR posting did not return a usable invoice number."
    )
    _audit(
        admin_user,
        company,
        AdminAuditLog.Action.SCENARIO_POSTING,
        scenario_id,
        "passed" if posted else "failed",
        f"FBR invoice {fbr_number}" if posted else message,
    )
    if posted:
        return _record_test(
            company,
            scenario_id,
            admin_user,
            status=FBRScenarioTest.Status.PASSED,
            stage="",
            fbr_invoice_number=fbr_number,
            validation_response=_sanitize_payload(validation_response),
            posting_response=_sanitize_payload(posting_response),
            **base,
        )
    return failed(
        FBRScenarioTest.Stage.POSTING,
        error_code(post_parsed) or str(post_status),
        message,
        validation_response=validation_response,
        posting_response=posting_response,
    )


@transaction.atomic
def mark_connection_verified(company, admin_user):
    """Explicit admin verification; never triggered automatically by tests."""
    company.connection_status = Company.ConnectionStatus.VERIFIED
    company.save(update_fields=["connection_status", "updated_at"])
    _audit(
        admin_user,
        company,
        AdminAuditLog.Action.CONNECTION_VERIFICATION,
        "",
        "verified",
        f"Connection marked verified by {getattr(admin_user, 'email', 'admin')}.",
    )
    return company
