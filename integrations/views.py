from django.db import transaction
from django.db.models import Max
from django.utils import timezone
from rest_framework import status
from rest_framework.response import Response
from rest_framework.views import APIView

from companies.models import WorkstationName
from fbr.exceptions import LocalValidationError
from fbr.models import FBRSubmission
from fbr.services import already_confirmed
from fbr.validators import validate_invoice_locally
from invoices.date_rules import PREVIOUS_MONTH_WARNING
from invoices.forms import InvoiceForm, InvoiceItemForm
from invoices.models import Invoice
from invoices.sale_types import is_sale_type_enabled

from .authentication import APIKeyAuthentication, require_api_scope
from .models import SyncLog
from .sync_log import record_sync_log

# Max invoice ids accepted per status request (see InvoiceStatusView).
STATUS_MAX_IDS = 100

# A second tax authority can be added later by returning its own label here;
# the log format already carries a tax_authority column so this needs no
# format change on the agent side.
TAX_AUTHORITY = "FBR"


def _truncate(value, max_length):
    text = "" if value is None else str(value).strip()
    return text[:max_length]


class BulkImportInvoicesView(APIView):
    """POST /api/integrations/bulk-import/invoices/

    Machine-to-machine bulk invoice sync for client-side agents.

    Reuses the exact same `InvoiceForm` / `InvoiceItemForm` validation used
    by the manual web invoice-creation flow (see invoices/views.py), so
    there is a single source of truth for "what makes an invoice valid".

    An invoice already submitted to FBR (per `fbr.services.already_confirmed`,
    the same check the manual submit flow uses) is never created, updated,
    or otherwise modified by this endpoint under any circumstance.
    """

    authentication_classes = [APIKeyAuthentication]
    permission_classes = [require_api_scope("bulk_import")]

    def post(self, request):
        body = request.data
        payload = body.get("invoices") if isinstance(body, dict) else body
        if not isinstance(payload, list):
            record_sync_log(
                request, request_status=SyncLog.RequestStatus.SERVER_ERROR
            )
            return Response(
                {"detail": "Request body must contain an 'invoices' list."},
                status=status.HTTP_400_BAD_REQUEST,
            )

        company = request.company
        # Each invoice is processed independently and in its own DB
        # transaction, so one invoice's failure can never block or roll
        # back any other invoice in the same batch.
        results = [self._process_one(company, item) for item in payload]
        # Auto-list the source PC (blank name) so the company admin only has
        # to assign a friendly label later. note_sighting() never raises and
        # ignores a missing/bad IP — old agents are unaffected.
        first = next((item for item in payload if isinstance(item, dict)), {})
        WorkstationName.note_sighting(
            company,
            first.get("agent_local_ip"),
            first.get("agent_windows_username"),
        )
        record_sync_log(
            request,
            request_status=self._overall_status(results),
            results=results,
            payload=payload,
        )
        return Response({"results": results}, status=status.HTTP_200_OK)

    @staticmethod
    def _overall_status(results):
        has_issue = any(
            row.get("status") in ("validation_error", "locked_fbr_submitted")
            for row in results
        )
        return (
            SyncLog.RequestStatus.PARTIAL
            if has_issue
            else SyncLog.RequestStatus.SUCCESS
        )

    def handle_exception(self, exc):
        # Logging wrapper only — does not alter DRF's normal exception
        # handling (auth/scope/rate-limit rejections keep their original
        # responses; this just records that the attempt happened).
        response = super().handle_exception(exc)
        log_status = (
            SyncLog.RequestStatus.AUTH_FAILED
            if response.status_code in (401, 403, 429)
            else SyncLog.RequestStatus.SERVER_ERROR
        )
        record_sync_log(self.request, request_status=log_status)
        return response

    def _process_one(self, company, item):
        item = item if isinstance(item, dict) else {}
        idempotency_key = str(item.get("idempotency_key") or "").strip()
        if not idempotency_key:
            return {
                "idempotency_key": idempotency_key,
                "status": "validation_error",
                "errors": {"idempotency_key": ["This field is required."]},
            }

        try:
            with transaction.atomic():
                existing = (
                    Invoice.objects.select_for_update()
                    .filter(company=company, agent_idempotency_key=idempotency_key)
                    .first()
                )
                # Immutability gate: an FBR-submitted invoice is never
                # touched, no matter what the payload contains.
                if existing and existing.status in {Invoice.Status.SUBMITTING, Invoice.Status.NOT_CONFIRMED}:
                    return {
                        "idempotency_key": idempotency_key,
                        "status": "validation_error",
                        "invoice_id": existing.pk,
                        "errors": {"non_field_errors": [
                            "Invoice is submitting or awaiting FBR reconciliation; it cannot be changed yet."
                        ]},
                    }
                if existing and (already_confirmed(existing) or not existing.is_editable):
                    return {
                        "idempotency_key": idempotency_key,
                        "status": "locked_fbr_submitted",
                        "invoice_id": existing.pk,
                        "fbr_reference": existing.fbr_invoice_number,
                    }
                return self._validate_and_save(company, item, existing, idempotency_key)
        except Exception as exc:  # noqa: BLE001 - convert to a per-row result
            return {
                "idempotency_key": idempotency_key,
                "status": "validation_error",
                "errors": {"non_field_errors": [str(exc)]},
            }

    def _validate_and_save(self, company, item, existing, idempotency_key):
        # Agent syncs are draft-preserving: an old source date is kept and
        # warned about, then blocked by the normal FBR validate/submit gates.
        header_form = InvoiceForm(
            item, instance=existing, enforce_current_month=False
        )
        header_valid = header_form.is_valid()

        raw_items = item.get("items")
        raw_items = raw_items if isinstance(raw_items, list) else []
        item_forms = [
            InvoiceItemForm(
                row if isinstance(row, dict) else {},
                company=company,
                allow_disabled_sale_types=True,
                buyer_registration_type=item.get("buyer_registration_type", ""),
                invoice_date=item.get("invoice_date"),
            )
            for row in raw_items
        ]
        items_valid = all(form.is_valid() for form in item_forms)

        errors = {}
        if not header_valid:
            errors.update(header_form.errors.get_json_data(escape_html=False))
        if not raw_items:
            errors["items"] = [{"message": "At least one invoice item is required."}]
        elif not items_valid:
            errors["items"] = [
                form.errors.get_json_data(escape_html=False) for form in item_forms
            ]

        if errors:
            return {
                "idempotency_key": idempotency_key,
                "status": "validation_error",
                "errors": errors,
            }

        is_update = existing is not None
        invoice = header_form.save(commit=False)
        invoice.company = company  # never allow cross-company reassignment
        invoice.status = Invoice.Status.DRAFT
        invoice.agent_idempotency_key = idempotency_key
        invoice.synced_via_agent = True
        invoice.agent_windows_username = _truncate(
            item.get("agent_windows_username"), 150
        )
        invoice.agent_local_ip = _truncate(item.get("agent_local_ip"), 45)
        invoice.agent_synced_at = timezone.now()
        invoice.save()

        if is_update:
            invoice.items.all().delete()
        for form in item_forms:
            line_item = form.save(commit=False)
            line_item.invoice = invoice
            line_item.sale_type_disabled_at_upload = not is_sale_type_enabled(
                company, line_item.sale_type
            )
            line_item.calculate_values()
            line_item.save()

        invoice.recalculate_totals()
        invoice.save(
            update_fields=[
                "subtotal",
                "sales_tax_total",
                "grand_total",
                "status",
                "agent_idempotency_key",
                "synced_via_agent",
                "agent_windows_username",
                "agent_local_ip",
                "agent_synced_at",
                "updated_at",
            ]
        )

        # Reuse the same FBR-readiness business-rule validation used before
        # a manual submission; failing this rolls back this invoice only
        # (we're inside the per-invoice `transaction.atomic()` block).
        try:
            validate_invoice_locally(invoice, check_current_month=False)
        except LocalValidationError as exc:
            transaction.set_rollback(True)
            return {
                "idempotency_key": idempotency_key,
                "status": "validation_error",
                "errors": {"non_field_errors": list(exc.errors)},
            }

        result = {
            "idempotency_key": idempotency_key,
            "status": "updated" if is_update else "created",
            "invoice_id": invoice.pk,
        }
        if invoice.requires_current_month_date:
            result["warning"] = PREVIOUS_MONTH_WARNING
        return result


class InvoiceStatusView(APIView):
    """GET /api/integrations/invoices/status/?ids=1,2,3

    Read-only status lookup so a client-side agent can poll invoices it
    uploaded as Drafts and learn when one has been successfully submitted
    to FBR (and the FBR invoice number to record locally).

    Scope is intentionally limited to `bulk_import` (the same scope the
    agent already has) so existing API keys keep working without a new
    scope migration. Every returned field is derived from the portal's
    own Invoice / FBRSubmission rows, so the agent never has to guess
    what "submitted" means.

    Hard guarantees:
      - Only the requesting credential's own company's invoices are ever
        visible; ids belonging to another company are silently dropped
        (they simply never appear in the response).
      - The response is the sole source of truth for the agent's log
        trigger: it only writes a row when `status == "accepted"` AND
        `fbr_invoice_number` is non-empty (see the agent's fbr_log.py).

    Signing is unchanged for GET: `request.body` is empty bytes, so the
    signature covers (timestamp + b""), and the existing replay window +
    rate limit in the auth layer apply to this method too.
    """

    authentication_classes = [APIKeyAuthentication]
    permission_classes = [require_api_scope("bulk_import")]

    def get(self, request):
        raw_ids = request.query_params.get("ids", "")
        invoice_ids = self._parse_ids(raw_ids)
        if not invoice_ids:
            return Response(
                {"detail": "Provide one or more invoice ids via ?ids=1,2,3."},
                status=status.HTTP_400_BAD_REQUEST,
            )
        if len(invoice_ids) > STATUS_MAX_IDS:
            return Response(
                {
                    "detail": (
                        f"Too many ids requested; {STATUS_MAX_IDS} per call is "
                        "the maximum. The agent batches its pending list."
                    )
                },
                status=status.HTTP_400_BAD_REQUEST,
            )

        # Company scoping happens here: the filter on `company` is what
        # keeps one company from ever reading another's invoices.
        invoices = (
            Invoice.objects.filter(pk__in=invoice_ids, company=request.company)
            .only(
                "pk",
                "invoice_ref_no",
                "invoice_date",
                "buyer_business_name",
                "grand_total",
                "status",
                "fbr_invoice_number",
            )
        )
        submitted_at_by_invoice = self._submitted_at_map([inv.pk for inv in invoices])

        results = [
            self._serialize(inv, submitted_at_by_invoice.get(inv.pk))
            for inv in invoices
        ]
        return Response({"invoices": results}, status=status.HTTP_200_OK)

    @staticmethod
    def _parse_ids(raw_ids):
        parsed = []
        seen = set()
        for token in str(raw_ids or "").split(","):
            token = token.strip()
            if not token.isdigit():
                continue
            value = int(token)
            if value not in seen:
                seen.add(value)
                parsed.append(value)
        return parsed

    @staticmethod
    def _submitted_at_map(invoice_pks):
        """Latest accepted FBR submit timestamp per invoice, in one query.

        Best-effort: an invoice accepted directly (without a matching
        accepted SUBMIT row) simply has no submitted_at, which the agent
        tolerates (it keys the log row off the accepted status + number,
        not the timestamp).
        """
        if not invoice_pks:
            return {}
        rows = (
            FBRSubmission.objects.filter(
                invoice_id__in=invoice_pks,
                kind=FBRSubmission.Kind.SUBMIT,
                submission_status=Invoice.Status.ACCEPTED,
                fbr_invoice_number__gt="",
                submitted_at__isnull=False,
            )
            .values("invoice_id")
            .annotate(latest=Max("submitted_at"))
        )
        return {row["invoice_id"]: row["latest"] for row in rows}

    @staticmethod
    def _serialize(invoice, submitted_at):
        return {
            "invoice_id": invoice.pk,
            "invoice_ref_no": invoice.invoice_ref_no,
            "status": invoice.status,
            "fbr_invoice_number": invoice.fbr_invoice_number,
            "tax_authority": TAX_AUTHORITY,
            "buyer_name": invoice.buyer_business_name,
            "invoice_date": invoice.invoice_date.isoformat()
            if invoice.invoice_date
            else "",
            "total_amount": str(invoice.grand_total),
            "submitted_at": submitted_at.isoformat() if submitted_at else None,
            "warning": (
                PREVIOUS_MONTH_WARNING
                if invoice.requires_current_month_date
                and not invoice.fbr_invoice_number
                else ""
            ),
        }
