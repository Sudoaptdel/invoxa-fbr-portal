import datetime
import logging
from decimal import Decimal

from django.conf import settings
from django.db import transaction
from django.utils import timezone

from companies.models import Company
from invoices.models import POST_FEE_AMOUNT, Invoice

from .client import get_json, post_json
from .exceptions import (
    FBRAuthenticationError,
    FBRConfigurationError,
    FBRError,
    FBRNetworkError,
    LocalValidationError,
)
from .models import FBRSubmission, HsCodeUom

logger = logging.getLogger(__name__)
from .payload_validator import ensure_payload_valid
from .responses import (
    error_code,
    error_message,
    extract_fbr_invoice_number,
    is_successful,
    status_text,
)
from .serializers import invoice_to_fbr_payload
from .validators import validate_invoice_date_for_fbr, validate_invoice_locally

TERMINAL_SUCCESS = {Invoice.Status.ACCEPTED}

# User-facing message for a submission whose outcome is unknown because the
# network failed during the request. The invoice is parked in NOT_CONFIRMED and
# must be reconciled before any resubmission, so we deliberately do NOT tell the
# user to simply "try again" -- blindly resubmitting an invoice FBR may already
# have accepted would create a duplicate. Technical detail (exception type and
# message) is preserved separately in the stored attempt's response payload.
UNCONFIRMED_NETWORK_MESSAGE = (
    "We couldn't confirm whether this invoice reached FBR due to a network "
    "issue. It is marked as Not Confirmed. Please check its status with FBR "
    "before resubmitting to avoid creating a duplicate."
)


def _friendly(exc):
    if isinstance(exc, FBRError):
        return exc.message
    return "FBR could not process this invoice. The technical details were saved."


def _require_token(company):
    token = (company.fbr_api_token or "").strip()
    if not token:
        raise FBRConfigurationError(
            "FBR is not configured for this company. Add the company's FBR API token in Company Settings."
        )
    return token


def urls_for(environment):
    """Official FBR URLs for the given environment; env overrides apply only to the matching environment."""
    if environment == "production":
        validate_url = settings.FBR_VALIDATE_URL_PRODUCTION
        post_url = settings.FBR_POST_URL_PRODUCTION
    else:
        validate_url = settings.FBR_VALIDATE_URL_SANDBOX
        post_url = settings.FBR_POST_URL_SANDBOX
    if settings.FBR_ENVIRONMENT == environment:
        validate_url = settings.FBR_VALIDATE_URL or validate_url
        post_url = settings.FBR_POST_URL or post_url
    return validate_url, post_url


def _require_production_access(user, company):
    if company.fbr_environment != "production":
        return
    active = (
        getattr(user, "account_status", "")
        == getattr(user, "AccountStatus", type("A", (), {"ACTIVE": "active"})).ACTIVE
    )
    if hasattr(user, "AccountStatus"):
        active = user.account_status == user.AccountStatus.ACTIVE
    if not active or not company.is_active:
        raise FBRConfigurationError(
            "Production FBR submission is only available for active approved accounts."
        )
    # Production-only guard: credentials that were changed (and therefore reset
    # to Pending Verification) must not reach the FBR production endpoints
    # until an administrator verifies the connection again.
    if company.connection_status != Company.ConnectionStatus.VERIFIED:
        raise FBRConfigurationError(
            "This company's FBR connection is not verified. An administrator "
            "must verify the connection before Production submissions."
        )


def _sanitize_payload(payload):
    if isinstance(payload, Decimal):
        return format(payload, "f")
    if isinstance(payload, dict):
        redacted = {}
        for key, value in payload.items():
            lowered = str(key).lower()
            if any(
                part in lowered
                for part in ("token", "authorization", "password", "secret")
            ):
                redacted[key] = "***"
            else:
                redacted[key] = _sanitize_payload(value)
        return redacted
    if isinstance(payload, list):
        return [_sanitize_payload(value) for value in payload]
    return payload


def _store_attempt(
    invoice,
    *,
    kind,
    request_payload,
    response_payload,
    http_status,
    validation_status="",
    submission_status="",
    fbr_invoice_number="",
    err_code="",
    err_message="",
    submitted=False,
):
    return FBRSubmission.objects.create(
        company=invoice.company,
        invoice=invoice,
        environment=invoice.company.fbr_environment,
        kind=kind,
        request_payload=_sanitize_payload(request_payload),
        response_payload=(
            response_payload
            if isinstance(response_payload, dict)
            else {"raw": response_payload}
        ),
        http_status=http_status,
        validation_status=validation_status,
        submission_status=submission_status,
        fbr_invoice_number=fbr_invoice_number or "",
        error_code=err_code or "",
        error_message=err_message or "",
        submitted_at=timezone.now() if submitted else None,
    )


def already_confirmed(invoice):
    if invoice.status == Invoice.Status.ACCEPTED and invoice.fbr_invoice_number:
        return True
    return invoice.fbr_submissions.filter(
        kind=FBRSubmission.Kind.SUBMIT,
        fbr_invoice_number__gt="",
        submission_status=Invoice.Status.ACCEPTED,
    ).exists()


def validate_invoice(invoice, user, *, require_draft=False):
    """Validate a snapshot; commit only if no edit or submission changed it."""
    with transaction.atomic():
        locked = Invoice.objects.select_for_update().select_related("company").prefetch_related("items").get(
            pk=invoice.pk, company__owner=user
        )
        if locked.fbr_invoice_number or already_confirmed(locked) or locked.status in {
            Invoice.Status.SUBMITTING, Invoice.Status.NOT_CONFIRMED,
        }:
            raise FBRConfigurationError(
                "This invoice is submitted or awaiting reconciliation and cannot be validated."
            )
        if require_draft and locked.status not in {
            Invoice.Status.DRAFT,
            Invoice.Status.REJECTED,
        }:
            raise FBRConfigurationError(
                "Only Draft or Rejected invoices can be bulk validated."
            )
    # No database write lock spans the remote call (especially on SQLite).
    _validate_invoice(locked, user)
    invoice.status = locked.status
    return invoice


def _validation_snapshot(invoice):
    """Compare stored values, including items, without relying on clock resolution."""
    def values(instance):
        return tuple(getattr(instance, field.attname) for field in instance._meta.concrete_fields)

    return (
        values(invoice), values(invoice.company),
        tuple(values(item) for item in sorted(invoice.items.all(), key=lambda item: item.pk)),
    )


def _record_validation(invoice, *, next_status=None, **attempt):
    with transaction.atomic():
        current = Invoice.objects.select_for_update().select_related("company").prefetch_related("items").get(
            pk=invoice.pk
        )
        stale = _validation_snapshot(current) != _validation_snapshot(invoice)
        if not stale and next_status is not None:
            # Compare-and-set also prevents a stale result on SQLite.
            changed = Invoice.objects.filter(pk=invoice.pk, updated_at=invoice.updated_at).update(
                updated_at=timezone.now()
            )
            stale = changed != 1
            if not stale:
                current.status = next_status
                current.save(update_fields=["status", "updated_at"])
                invoice.status = next_status
        _store_attempt(invoice, **attempt)
    if stale:
        raise FBRConfigurationError(
            "This invoice or its company settings changed during validation. "
            "The old validation result was not applied. Refresh and validate the current invoice."
        )


def _validate_invoice(invoice, user):
    _require_production_access(user, invoice.company)
    validate_invoice_locally(invoice)
    token = _require_token(invoice.company)
    validate_url, _post_url = urls_for(invoice.company.fbr_environment)
    payload = invoice_to_fbr_payload(invoice)
    # Final gate: an invalid payload never reaches the FBR request.
    ensure_payload_valid(payload, environment=invoice.company.fbr_environment)
    try:
        http_status, parsed, raw = post_json(validate_url, payload, token)
    except FBRNetworkError as exc:
        _record_validation(
            invoice,
            kind=FBRSubmission.Kind.VALIDATE,
            request_payload=payload,
            response_payload={"error": exc.technical or exc.message},
            http_status=None,
            validation_status="failed",
            err_code=exc.code,
            err_message=exc.message,
            next_status=Invoice.Status.DRAFT,
        )
        raise
    except FBRAuthenticationError as exc:
        _record_validation(
            invoice,
            kind=FBRSubmission.Kind.VALIDATE,
            request_payload=payload,
            response_payload={"error": exc.technical or exc.message},
            http_status=401,
            validation_status="failed",
            err_code="401",
            err_message=exc.message,
        )
        raise
    except FBRError as exc:
        # Remaining FBR failures (e.g. an unreadable HTTP-200 body). The
        # invoice stays DRAFT, but the attempt is still recorded.
        _record_validation(
            invoice,
            kind=FBRSubmission.Kind.VALIDATE,
            request_payload=payload,
            response_payload={"error": exc.technical or exc.message},
            http_status=None,
            validation_status="failed",
            err_code=exc.code,
            err_message=exc.message,
        )
        raise

    parsed = parsed or {}
    if not parsed and raw:
        parsed = {"raw": raw}
    success = is_successful(parsed, http_status)
    err = error_message(parsed)
    if http_status >= 500:
        err = err or "FBR is temporarily unavailable."
        success = False
    _record_validation(
        invoice,
        next_status=Invoice.Status.READY_FOR_FBR if success else Invoice.Status.DRAFT,
        kind=FBRSubmission.Kind.VALIDATE,
        request_payload=payload,
        response_payload=parsed,
        http_status=http_status,
        validation_status="valid" if success else "invalid",
        err_code=error_code(parsed) or (str(http_status) if not success else ""),
        err_message=err,
    )
    if success:
        return invoice
    raise LocalValidationError(
        [err or "FBR rejected this invoice during validation. It was not submitted."],
        code=error_code(parsed),
        message=err or "FBR rejected this invoice during validation. It was not submitted.",
    )


@transaction.atomic
def _mark_submitting(invoice):
    locked = (
        Invoice.objects.select_for_update().select_related("company").get(pk=invoice.pk)
    )
    if already_confirmed(locked):
        raise FBRConfigurationError(
            "This invoice already has a confirmed FBR invoice number and will not be sent again."
        )
    if locked.status == Invoice.Status.NOT_CONFIRMED:
        raise FBRConfigurationError(
            "This invoice is not confirmed. Do not resubmit until it is reconciled."
        )
    if locked.status == Invoice.Status.SUBMITTING:
        raise FBRConfigurationError("This invoice is already being submitted.")
    if locked.status != Invoice.Status.READY_FOR_FBR:
        raise FBRConfigurationError("Validate the invoice with FBR before submitting.")
    changed = Invoice.objects.filter(
        pk=locked.pk, status=Invoice.Status.READY_FOR_FBR, fbr_invoice_number=""
    ).update(status=Invoice.Status.SUBMITTING, updated_at=timezone.now())
    if changed != 1:
        raise FBRConfigurationError("This invoice is already being submitted.")
    locked.status = Invoice.Status.SUBMITTING
    return locked


@transaction.atomic
def _save_failed_attempt(invoice, **attempt):
    invoice.save(update_fields=["status", "updated_at"])
    return _store_attempt(invoice, **attempt)


def submit_invoice(invoice, user, *, require_ready=False, preserve_ready=False):
    """Claim durably before HTTP; never roll an uncertain remote outcome back to ready.

    Bulk callers must not put an outer transaction around this service: the claim
    and the final response each have their own per-invoice transaction.
    """
    invoice.refresh_from_db()
    if invoice.company.owner_id != user.pk:
        raise FBRConfigurationError("This invoice is not available to your company.")
    if invoice.status in {Invoice.Status.SUBMITTING, Invoice.Status.NOT_CONFIRMED}:
        raise FBRConfigurationError(
            "This invoice is submitting or not confirmed. Reconcile it with FBR before retrying."
        )
    if require_ready and invoice.status != Invoice.Status.READY_FOR_FBR:
        raise FBRConfigurationError("Only Ready for FBR invoices can be bulk submitted.")
    return _submit_invoice(invoice, user, preserve_ready=preserve_ready)


def _submit_invoice(invoice, user, *, preserve_ready=False):
    _require_production_access(user, invoice.company)
    if already_confirmed(invoice):
        raise FBRConfigurationError(
            "This invoice already has a confirmed FBR invoice number and will not be sent again."
        )
    if invoice.status != Invoice.Status.READY_FOR_FBR:
        validate_invoice(invoice, user)
        invoice.refresh_from_db()
    # Build the payload under the same lock as the durable submission claim.
    with transaction.atomic():
        invoice = Invoice.objects.select_for_update().select_related("company").get(
            pk=invoice.pk, company__owner=user
        )
        _require_production_access(user, invoice.company)
        validate_invoice_date_for_fbr(invoice)
        token = _require_token(invoice.company)
        payload = invoice_to_fbr_payload(invoice)
        ensure_payload_valid(payload, environment=invoice.company.fbr_environment)
        invoice = _mark_submitting(invoice)
    _validate_url, post_url = urls_for(invoice.company.fbr_environment)
    try:
        http_status, parsed, raw = post_json(post_url, payload, token)
    except FBRNetworkError as exc:
        invoice.status = Invoice.Status.NOT_CONFIRMED
        _save_failed_attempt(
            invoice,
            kind=FBRSubmission.Kind.SUBMIT,
            request_payload=payload,
            response_payload={"error": exc.technical or exc.message},
            http_status=None,
            submission_status=Invoice.Status.NOT_CONFIRMED,
            err_code=exc.code,
            err_message=UNCONFIRMED_NETWORK_MESSAGE,
            submitted=True,
        )
        # Re-raise with the user-facing message; keep the original code and the
        # technical detail for logs/debugging. Chained via `from exc`.
        raise FBRNetworkError(
            UNCONFIRMED_NETWORK_MESSAGE, code=exc.code, technical=exc.technical
        ) from exc
    except FBRAuthenticationError as exc:
        invoice.status = Invoice.Status.READY_FOR_FBR if preserve_ready else Invoice.Status.FAILED
        _save_failed_attempt(
            invoice,
            kind=FBRSubmission.Kind.SUBMIT,
            request_payload=payload,
            response_payload={"error": exc.technical or exc.message},
            http_status=401,
            submission_status=Invoice.Status.FAILED,
            err_code="401",
            err_message=exc.message,
            submitted=True,
        )
        raise
    except FBRError as exc:
        # Remaining FBR failures after the row lock, most importantly an
        # unreadable HTTP-200 body (FBRResponseError). The invoice must never
        # stay stuck in SUBMITTING and the attempt must still be recorded.
        invoice.status = Invoice.Status.NOT_CONFIRMED
        _save_failed_attempt(
            invoice,
            kind=FBRSubmission.Kind.SUBMIT,
            request_payload=payload,
            response_payload={"error": exc.technical or exc.message},
            http_status=None,
            submission_status=Invoice.Status.NOT_CONFIRMED,
            err_code=exc.code,
            err_message=exc.message,
            submitted=True,
        )
        raise
    except Exception as exc:
        # Safety net for any low-level network/connection error that was not
        # already translated into an FBRError by the client (e.g. an exotic
        # socket/ssl failure). The outcome is unknown, so the invoice is parked
        # in NOT_CONFIRMED and the technical detail is kept out of the message
        # shown to the user (it stays in the stored attempt + `technical`).
        invoice.status = Invoice.Status.NOT_CONFIRMED
        _save_failed_attempt(
            invoice,
            kind=FBRSubmission.Kind.SUBMIT,
            request_payload=payload,
            response_payload={"error": f"{exc.__class__.__name__}: {exc}"},
            http_status=None,
            submission_status=Invoice.Status.NOT_CONFIRMED,
            err_code="network_error",
            err_message=UNCONFIRMED_NETWORK_MESSAGE,
            submitted=True,
        )
        raise FBRNetworkError(
            UNCONFIRMED_NETWORK_MESSAGE,
            code="network_error",
            technical=f"{exc.__class__.__name__}: {exc}",
        ) from exc

    parsed = parsed or ({"raw": raw} if raw else {})
    fbr_number = extract_fbr_invoice_number(parsed)
    success = is_successful(parsed, http_status) and bool(fbr_number)
    err = error_message(parsed)

    if http_status and http_status >= 500:
        invoice.status = Invoice.Status.NOT_CONFIRMED
        submission_status = Invoice.Status.NOT_CONFIRMED
        err = err or "FBR returned a server error. The invoice is not confirmed."
    elif success:
        invoice.status = Invoice.Status.ACCEPTED
        invoice.fbr_invoice_number = fbr_number
        submission_status = Invoice.Status.ACCEPTED
    elif fbr_number:
        invoice.status = Invoice.Status.ACCEPTED
        invoice.fbr_invoice_number = fbr_number
        submission_status = Invoice.Status.ACCEPTED
    elif http_status == 200 and not fbr_number and not err:
        invoice.status = Invoice.Status.NOT_CONFIRMED
        submission_status = Invoice.Status.NOT_CONFIRMED
        err = (
            "FBR did not return a usable invoice number. The invoice is not confirmed."
        )
    elif http_status == 200:
        invoice.status = Invoice.Status.REJECTED
        submission_status = Invoice.Status.REJECTED
        err = err or "FBR rejected this invoice."
    else:
        invoice.status = Invoice.Status.FAILED
        submission_status = Invoice.Status.FAILED
        err = err or "FBR submission failed."

    # Freeze the PDF-only post fee at acceptance so later checkbox changes
    # never alter a reprint. Null stays null for invoices that were already
    # accepted before the field existed (they render no fee).
    save_fields = ["status", "fbr_invoice_number", "updated_at"]
    if invoice.status == Invoice.Status.ACCEPTED and invoice.post_fee_amount is None:
        invoice.post_fee_amount = (
            POST_FEE_AMOUNT if invoice.company.include_post_fee else Decimal("0.00")
        )
        save_fields.append("post_fee_amount")

    if preserve_ready and submission_status in {Invoice.Status.REJECTED, Invoice.Status.FAILED}:
        invoice.status = Invoice.Status.READY_FOR_FBR

    try:
        with transaction.atomic():
            invoice.save(update_fields=save_fields)
            _store_attempt(
                invoice,
                kind=FBRSubmission.Kind.SUBMIT,
                request_payload=payload,
                response_payload=parsed,
                http_status=http_status,
                submission_status=submission_status,
                fbr_invoice_number=fbr_number,
                err_code=error_code(parsed),
                err_message=err,
                submitted=True,
            )
    except Exception as exc:
        # The remote API and our database cannot share an atomic commit. Keep
        # the committed claim blocked and retain the returned number as evidence.
        message = (
            "FBR responded, but its result could not be saved locally. "
            "Do not resubmit; ask an administrator to reconcile this invoice."
        )
        if fbr_number:
            message += f" FBR invoice number: {fbr_number}."
        logger.exception("FBR persistence failure invoice=%s number=%s", invoice.pk, fbr_number)
        try:
            with transaction.atomic():
                Invoice.objects.filter(pk=invoice.pk).update(
                    status=Invoice.Status.NOT_CONFIRMED, updated_at=timezone.now()
                )
                _store_attempt(
                    invoice, kind=FBRSubmission.Kind.SUBMIT,
                    request_payload=payload, response_payload=parsed,
                    http_status=http_status, submission_status=Invoice.Status.NOT_CONFIRMED,
                    fbr_invoice_number=fbr_number, err_code="local_save_failed",
                    err_message=message, submitted=True,
                )
        except Exception:
            logger.exception("FBR reconciliation evidence could not be saved invoice=%s", invoice.pk)
        raise FBRError(message, code="local_save_failed") from exc
    if submission_status in {
        Invoice.Status.REJECTED,
        Invoice.Status.FAILED,
        Invoice.Status.NOT_CONFIRMED,
    }:
        raise FBRError(err, code=error_code(parsed) or submission_status)


def resolve_transaction_type_id(
    sale_type: str, company=None, token=None
) -> int | None:
    """Resolve an FBR transaction type ID by name from transtypecode."""
    sale_type = (sale_type or "").strip()
    if not sale_type:
        return None
    if not token and company:
        token = (company.fbr_api_token or "").strip()
    url = getattr(
        settings,
        "FBR_TRANSTYPE_CODE_URL",
        "https://gw.fbr.gov.pk/pdi/v1/transtypecode",
    )
    try:
        http_status, parsed, _raw = get_json(url, token=token)
    except (FBRAuthenticationError, FBRNetworkError, FBRError):
        return None
    if http_status != 200 or not isinstance(parsed, list):
        return None
    wanted = sale_type.casefold()
    for item in parsed:
        if not isinstance(item, dict):
            continue
        name = next(
            (
                item.get(field)
                for field in (
                    "description",
                    "name",
                    "saleType",
                    "sale_type",
                    "transactionDescription",
                    "transTypeDesc",
                )
                if item.get(field) is not None
            ),
            "",
        )
        if str(name).strip().casefold() != wanted:
            continue
        transaction_id = next(
            (
                item.get(field)
                for field in (
                    "transTypeId",
                    "trans_type_id",
                    "transactionTypeId",
                    "transactionType",
                    "id",
                )
                if item.get(field) is not None
            ),
            None,
        )
        try:
            return int(transaction_id) if transaction_id is not None else None
        except (TypeError, ValueError):
            return None
    return None


def fetch_sale_type_rates(
    sale_type: str,
    invoice_date,
    *,
    origination_supplier: int = 1,
    company=None,
    token=None,
) -> list[dict]:
    """Fetch SaleTypeToRate rows using the transaction type resolved from FBR."""
    transaction_type_id = resolve_transaction_type_id(
        sale_type, company=company, token=token
    )
    if transaction_type_id is None:
        return []
    if not token and company:
        token = (company.fbr_api_token or "").strip()
    date_text = (
        invoice_date.isoformat()
        if hasattr(invoice_date, "isoformat")
        else str(invoice_date)
    )
    try:
        date_object = datetime.date.fromisoformat(date_text)
        date_param = date_object.strftime("%d-%b-%Y")
    except (TypeError, ValueError):
        return []
    url = getattr(
        settings,
        "FBR_SALE_TYPE_TO_RATE_URL",
        "https://gw.fbr.gov.pk/pdi/v2/SaleTypeToRate",
    )
    params = {
        "date": date_param,
        "transTypeId": transaction_type_id,
        "originationSupplier": int(origination_supplier),
    }
    try:
        http_status, parsed, _raw = get_json(url, params=params, token=token)
    except (FBRAuthenticationError, FBRNetworkError, FBRError):
        return []
    if http_status != 200 or not isinstance(parsed, list):
        return []
    return [item for item in parsed if isinstance(item, dict)]


def fetch_hs_uoms(
    hs_code: str, annexure_id: int = 1, company=None, token=None
) -> list[dict]:
    """Fetch HS-code-specific UOMs from FBR API (GET /pdi/v2/HS_UOM).

    Query params: hs_code, annexure_id.
    Response format: JSON array of objects, e.g. [{"uoM_ID": 77, "description": "Square Meter"}]
    Returns parsed list: [{"uom_id": 77, "description": "Square Meter"}, ...]
    Catches 401/500/network errors gracefully and returns an empty list.
    """
    hs_code = (hs_code or "").strip()
    if not hs_code:
        return []

    if not token and company:
        token = (company.fbr_api_token or "").strip()

    url = getattr(settings, "FBR_HS_UOM_URL", "https://gw.fbr.gov.pk/pdi/v2/HS_UOM")
    params = {"hs_code": hs_code, "annexure_id": int(annexure_id)}

    try:
        http_status, parsed, raw = get_json(url, params=params, token=token)
    except (FBRAuthenticationError, FBRNetworkError, FBRError) as exc:
        logger.warning(
            f"FBR HS_UOM fetch failed for hs_code='{hs_code}', annexure_id={annexure_id}: {exc}"
        )
        return []
    except Exception as exc:
        logger.error(
            f"Unexpected error during FBR HS_UOM fetch for hs_code='{hs_code}': {exc}"
        )
        return []

    if http_status != 200:
        logger.warning(
            f"FBR HS_UOM endpoint returned status {http_status} for hs_code='{hs_code}'"
        )
        return []

    results = []
    if isinstance(parsed, list):
        for item in parsed:
            if isinstance(item, dict):
                u_id = (
                    item.get("uoM_ID")
                    if item.get("uoM_ID") is not None
                    else (
                        item.get("uom_id")
                        if item.get("uom_id") is not None
                        else item.get("uomId")
                    )
                )
                desc = (
                    item.get("description")
                    or item.get("uoM_Description")
                    or item.get("uomDescription")
                    or ""
                ).strip()
                if u_id is not None and desc:
                    try:
                        results.append({"uom_id": int(u_id), "description": desc})
                    except (ValueError, TypeError):
                        pass
    return results


def get_hs_uoms(
    hs_code: str, annexure_id: int = 1, company=None, max_age_days: int = 7
) -> list[dict]:
    """Retrieve HS-code UOMs, serving from local HsCodeUom DB cache first.

    Falls back to a fresh FBR API call if cache is empty or older than max_age_days.
    """
    hs_code = (hs_code or "").strip()
    if not hs_code:
        return []

    cutoff = timezone.now() - datetime.timedelta(days=max_age_days)
    cached_qs = HsCodeUom.objects.filter(hs_code=hs_code, annexure_id=annexure_id)
    if cached_qs.exists():
        newest = cached_qs.order_by("-last_synced_at").first()
        if newest and newest.last_synced_at >= cutoff:
            return [
                {"uom_id": obj.uom_id, "description": obj.description}
                for obj in cached_qs.order_by("description")
            ]

    # Cache missing or stale -> fetch from FBR
    fresh_items = fetch_hs_uoms(
        hs_code=hs_code, annexure_id=annexure_id, company=company
    )
    if fresh_items:
        now = timezone.now()
        with transaction.atomic():
            for item in fresh_items:
                HsCodeUom.objects.update_or_create(
                    hs_code=hs_code,
                    annexure_id=annexure_id,
                    uom_id=item["uom_id"],
                    defaults={
                        "description": item["description"],
                        "last_synced_at": now,
                    },
                )
        cached_qs = HsCodeUom.objects.filter(hs_code=hs_code, annexure_id=annexure_id)
        return [
            {"uom_id": obj.uom_id, "description": obj.description}
            for obj in cached_qs.order_by("description")
        ]

    # API call failed or empty: fall back to existing (even if stale) DB entries
    if cached_qs.exists():
        return [
            {"uom_id": obj.uom_id, "description": obj.description}
            for obj in cached_qs.order_by("description")
        ]

    return []

    return invoice
