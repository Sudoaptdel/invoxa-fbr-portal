"""Best-effort audit logging for the Integration API.

This module is purely observational: it never influences the auth
decision made by `integrations.authentication`, and a failure here can
never break the actual sync response returned to the client (every
public entry point swallows its own exceptions and reports them to
Sentry when available, falling back to Python logging otherwise).
"""

import logging

from .models import CompanyAPICredential, SyncLog

logger = logging.getLogger("integrations.sync_log")

MAX_LOGGED_RESULTS = 200

_RESULT_STATUS_TO_COUNT_FIELD = {
    "created": "created_count",
    "updated": "updated_count",
    "locked_fbr_submitted": "locked_fbr_submitted_count",
    "validation_error": "validation_error_count",
}


def _resolve_company_and_credential(request):
    """Best-effort lookup for the log entry only.

    If the request already passed authentication, `request.company` /
    `request.api_credential` were set by the (unmodified) permission
    class and are used as-is. Otherwise we independently re-look-up the
    credential by the raw API key purely for diagnostics — this has no
    bearing on whether the request was allowed to proceed.
    """
    credential = getattr(request, "api_credential", None)
    company = getattr(request, "company", None)
    api_key = request.headers.get("X-API-Key") or ""
    if credential is None and api_key:
        credential = (
            CompanyAPICredential.objects.filter(key=api_key)
            .select_related("company")
            .first()
        )
    if company is None and credential is not None:
        company = credential.company
    return company, credential, api_key


def _extract_agent_identity(payload):
    """One sync request comes from one agent machine, so the first
    invoice entry carrying agent metadata is a reasonable proxy for the
    whole batch's identity."""
    if isinstance(payload, list):
        for item in payload:
            if not isinstance(item, dict):
                continue
            username = item.get("agent_windows_username")
            local_ip = item.get("agent_local_ip")
            if username or local_ip:
                return str(username or "")[:150], str(local_ip or "")[:45]
    return "", ""


def record_sync_log(request, *, request_status, results=None, payload=None):
    """Write one SyncLog row for a bulk-import request. Never raises."""
    try:
        results = results or []
        company, credential, api_key = _resolve_company_and_credential(request)
        username, local_ip = _extract_agent_identity(payload)

        counts = dict.fromkeys(_RESULT_STATUS_TO_COUNT_FIELD.values(), 0)
        for row in results:
            field = _RESULT_STATUS_TO_COUNT_FIELD.get((row or {}).get("status"))
            if field:
                counts[field] += 1

        truncated = len(results) > MAX_LOGGED_RESULTS
        summary = {"results": results[:MAX_LOGGED_RESULTS]}
        if truncated:
            summary["truncated"] = True

        SyncLog.objects.create(
            company=company,
            api_credential=credential,
            attempted_api_key=api_key,
            agent_windows_username=username,
            agent_local_ip=local_ip,
            request_status=request_status,
            total_invoices_in_batch=len(results),
            raw_response_summary=summary,
            **counts,
        )
    except Exception:  # noqa: BLE001 - logging must never break the response
        logger.exception("Failed to record bulk-import SyncLog entry")
        _report_to_sentry()


def _report_to_sentry():
    try:
        import sentry_sdk
    except ImportError:
        return
    try:
        sentry_sdk.capture_exception()
    except Exception:  # noqa: BLE001 - telemetry must never raise
        pass
