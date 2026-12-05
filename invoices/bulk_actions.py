"""HTTP-independent bulk orchestration; provider operations stay in their services."""
import logging
import re
import tempfile
import zipfile

from fbr import services as fbr_services
from fbr.exceptions import FBRError, LocalValidationError
from fbr.friendly_errors import fbr_error_details, friendly_fbr_error

from .models import Invoice
from .pdf import build_invoice_pdf

logger = logging.getLogger(__name__)
ACTION_STATUSES = {
    "validate": frozenset({Invoice.Status.DRAFT, Invoice.Status.REJECTED}),
    "submit": frozenset({Invoice.Status.READY_FOR_FBR}),
}
PROCESS_LIMIT = 1  # One 30-second FBR call, not five calls inside a proxy request.
SELECTION_LIMIT = 5000
PDF_LIMIT = 200


def eligible_invoices(invoices, action, scope=None):
    if action == "pdf":
        return invoices.exclude(fbr_invoice_number="")
    statuses = ACTION_STATUSES[action]
    if action == "validate" and scope == "history":
        statuses = frozenset({Invoice.Status.DRAFT})
    return invoices.filter(
        status__in=statuses, fbr_invoice_number=""
    )


def friendly_error(exc):
    if isinstance(exc, LocalValidationError):
        if exc.code:
            return friendly_fbr_error(exc.code, exc.message)
        return " ".join(str(error) for error in exc.errors)
    if isinstance(exc, FBRError):
        return friendly_fbr_error(exc.code, exc.message)
    return "The invoice could not be processed locally. Please check its details before retrying."


def process_invoices(company, user, invoice_ids, action):
    """Each existing service owns its invoice transactions, never a batch transaction.

    In particular, submission must commit its in-flight claim BEFORE contacting
    the provider, so a worker crash cannot roll a sent invoice back to retryable.
    """
    results = []
    for invoice_id in invoice_ids:
        result = {"id": invoice_id, "invoice_ref": f"Invoice {invoice_id}",
                  "customer_name": "", "status": "error", "retryable": False}
        invoice = None
        try:
            invoice = Invoice.objects.select_related("company").get(
                pk=invoice_id, company=company, company__owner=user
            )
            result.update(invoice_ref=str(invoice), customer_name=invoice.buyer_business_name)
            if action == "validate":
                fbr_services.validate_invoice(invoice, user, require_draft=True)
            else:
                fbr_services.submit_invoice(invoice, user, require_ready=True, preserve_ready=True)
            invoice.refresh_from_db()
            result.update(status="success", invoice_status=invoice.status,
                          status_label=invoice.get_status_display(),
                          fbr_invoice_number=invoice.fbr_invoice_number)
        except Invoice.DoesNotExist:
            result["message"] = "This invoice is unavailable or does not belong to your company."
        except Exception as exc:
            result["message"] = friendly_error(exc)
            if getattr(exc, "code", ""):
                result["error_detail"] = fbr_error_details(exc.code, exc.message)
            if not isinstance(exc, FBRError):
                logger.exception("Bulk %s failed invoice=%s company=%s", action, invoice_id, company.pk)
            if invoice is not None:
                try:
                    invoice.refresh_from_db()
                    blocked = invoice.status in {Invoice.Status.SUBMITTING, Invoice.Status.NOT_CONFIRMED}
                    result.update(invoice_status=invoice.status, status_label=invoice.get_status_display(),
                                  retryable=invoice.status in ACTION_STATUSES[action] and not invoice.fbr_invoice_number,
                                  reconciliation_required=blocked)
                    if blocked:
                        result["message"] += " Do not retry: reconcile this invoice with FBR first."
                except Exception:
                    result["message"] = (
                        "The local result could not be read. Do not retry submission until an "
                        "administrator checks this invoice and its FBR status."
                    )
                    result["reconciliation_required"] = True
        logger.info("Bulk %s company=%s invoice=%s outcome=%s", action, company.pk, invoice_id, result["status"])
        results.append(result)
    return results


def build_pdf_archive(company, user, invoice_ids):
    """Disk-backed archive, at most one PDF and one invoice's items in memory."""
    archive = tempfile.TemporaryFile(mode="w+b")
    failures = []
    used_names = set()
    try:
        with zipfile.ZipFile(archive, "w", compression=zipfile.ZIP_DEFLATED) as output:
            for invoice_id in invoice_ids:
                ref = f"Invoice {invoice_id}"
                try:
                    invoice = Invoice.objects.prefetch_related("items").get(
                        pk=invoice_id, company=company, company__owner=user
                    )
                    ref = str(invoice)
                    if not invoice.fbr_invoice_number:
                        raise ValueError("Only invoices accepted by FBR can be downloaded.")
                    stem = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "-", ref).strip(" .") or f"Invoice-{invoice_id}"
                    # Prefixing avoids Windows device filenames such as CON.pdf.
                    stem = "Invoice-" + stem[:100]
                    filename = stem + ".pdf"
                    suffix = 0
                    while filename.casefold() in used_names:
                        suffix += 1
                        filename = f"{stem}-{invoice_id}-{suffix}.pdf"
                    used_names.add(filename.casefold())
                    output.writestr(filename, build_invoice_pdf(invoice, company))
                except Exception as exc:
                    if isinstance(exc, Invoice.DoesNotExist):
                        message = "Invoice unavailable or not owned by your company."
                    elif isinstance(exc, ValueError) and str(exc).startswith("Only invoices"):
                        message = str(exc)
                    else:
                        message = "PDF generation failed. Please retry this invoice separately or contact support."
                        logger.exception("Bulk PDF failed invoice=%s company=%s", invoice_id, company.pk)
                    failures.append(f"{ref}: {message}".replace("\r", " ").replace("\n", " "))
            if failures:
                output.writestr("errors.txt", "\n".join(failures))
        archive.seek(0)
        return archive, failures
    except Exception:
        archive.close()
        raise
