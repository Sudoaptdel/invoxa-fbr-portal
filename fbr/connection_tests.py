"""Sandbox-only FBR connection testing.

Runs the official FBR validate/post APIs against a few predefined dummy
invoices using ONLY the authenticated company's own configuration. Dummy
invoices are deleted again afterwards; permanent, secret-free outcomes are
stored on FBRConnectionTest. Production never triggers dummy submissions.
"""

from decimal import Decimal

from django.utils import timezone

from companies.models import Company
from invoices.models import Invoice, InvoiceItem

from .exceptions import FBRAuthenticationError, FBRError
from .models import FBRConnectionTest
from .services import submit_invoice, validate_invoice

TEST_INVOICE_SPECS = (
    {
        "rate": "18.00",
        "sale_type": "Goods",
        "description": "FBR sandbox connection test — standard rate goods",
    },
    {
        "rate": "5.00",
        "sale_type": "Goods",
        "description": "FBR sandbox connection test — reduced rate goods",
    },
    {
        "rate": "18.00",
        "sale_type": "Services",
        "description": "FBR sandbox connection test — services",
    },
)


def _build_test_invoice(company, spec, suffix):
    if company.fbr_environment != Company.FBREnvironment.SANDBOX:
        # Defense in depth: dummy invoices must never exist outside the
        # sandbox, even if a caller skips the run_connection_test guard.
        raise ValueError("Connection test invoices can only be built in the sandbox environment.")
    stamp = timezone.now().strftime("%Y%m%d%H%M%S%f")
    invoice = Invoice.objects.create(
        company=company,
        invoice_ref_no=f"CONNTEST-{stamp}-{suffix}",
        invoice_date=timezone.localdate(),
        invoice_type=Invoice.InvoiceType.SALE,
        buyer_ntn_cnic="1234567",
        buyer_business_name=f"FBR Sandbox Buyer {suffix}",
        buyer_registration_type="Registered",
        buyer_province="Punjab",
        buyer_address="1 Sandbox Street, Lahore",
        scenario_id="SN001",
    )
    item = InvoiceItem(
        invoice=invoice,
        product_description=spec["description"],
        hs_code="8471.3000",
        sale_type=spec["sale_type"],
        uom="Each",
        rate=Decimal(spec["rate"]),
        quantity=Decimal("1.000"),
        unit_price=Decimal("1000.00"),
    )
    item.calculate_values()
    item.save()
    invoice.recalculate_totals()
    invoice.save(update_fields=["subtotal", "sales_tax_total", "grand_total"])
    return invoice


def _record(company, environment, status, ref, response_status, fbr_number, code, message):
    return FBRConnectionTest.objects.create(
        company=company,
        environment=environment,
        status=status,
        test_invoice_ref=ref,
        fbr_response_status=response_status,
        fbr_invoice_number=fbr_number,
        error_code=code,
        error_message=message,
    )


def run_connection_test(company, user):
    """Execute the connection test for this company only.

    Returns {"steps": [...], "verified": bool, "production": bool}.
    """
    steps = []
    environment = company.fbr_environment
    created = []

    def finish(verified):
        for invoice in created:
            # Also removes the per-attempt FBRSubmission rows (CASCADE),
            # keeping the company's invoice history and submission log clean.
            invoice.delete()
        return {"steps": steps, "verified": verified, "production": environment != "sandbox"}

    if environment != Company.FBREnvironment.SANDBOX:
        _record(
            company,
            environment,
            FBRConnectionTest.Status.MANUAL_REVIEW,
            "",
            "",
            "",
            "production",
            "Production connection verification is a manual onboarding step. Dummy invoices are never submitted to production.",
        )
        steps.append(
            {
                "label": "Production guard",
                "ok": False,
                "detail": "Automatic test invoices are sandbox-only. Production verification requires manual onboarding confirmation.",
            }
        )
        return finish(False)

    if not (company.fbr_api_token or "").strip():
        _record(
            company,
            environment,
            FBRConnectionTest.Status.FAILED,
            "",
            "",
            "",
            "missing_token",
            "No FBR API token saved for this company.",
        )
        steps.append(
            {
                "label": "Authentication",
                "ok": False,
                "detail": "No FBR API token saved. Save the connection first.",
            }
        )
        return finish(False)

    for index, spec in enumerate(TEST_INVOICE_SPECS, start=1):
        invoice = _build_test_invoice(company, spec, index)
        created.append(invoice)
        ref = invoice.invoice_ref_no
        fbr_number = ""
        err_code = ""
        err_message = ""
        response_status = ""
        ok = False

        try:
            if index == 1:
                try:
                    validate_invoice(invoice, user)
                except FBRAuthenticationError as exc:
                    steps.append({"label": "Authentication", "ok": False, "detail": exc.message})
                    _record(company, environment, FBRConnectionTest.Status.FAILED, ref, "", "", exc.code or "401", exc.message)
                    return finish(False)
                except FBRError as exc:
                    steps.append({"label": "Authentication", "ok": True, "detail": "Sandbox token accepted."})
                    steps.append({"label": "Invoice validation", "ok": False, "detail": exc.message})
                    _record(company, environment, FBRConnectionTest.Status.FAILED, ref, "", "", exc.code or "validation", exc.message)
                    return finish(False)
                steps.append({"label": "Authentication", "ok": True, "detail": "Sandbox token accepted."})
                steps.append({"label": "Invoice validation", "ok": True, "detail": "Official FBR validation API passed."})
            else:
                validate_invoice(invoice, user)

            submit_invoice(invoice, user)
            invoice.refresh_from_db()
            fbr_number = invoice.fbr_invoice_number
            response_status = invoice.status
            ok = invoice.status == Invoice.Status.ACCEPTED and bool(fbr_number)
            if not ok:
                err_message = "FBR did not confirm the test invoice."
        except FBRAuthenticationError as exc:
            steps.append({"label": "Authentication", "ok": False, "detail": exc.message})
            _record(company, environment, FBRConnectionTest.Status.FAILED, ref, "", "", exc.code or "401", exc.message)
            return finish(False)
        except FBRError as exc:
            err_code = exc.code or ""
            err_message = exc.message
            response_status = "failed"

        steps.append(
            {
                "label": f"Test invoice {index}",
                "ok": ok,
                "detail": f"FBR invoice {fbr_number}" if ok else (err_message or "Unknown error"),
            }
        )
        _record(
            company,
            environment,
            FBRConnectionTest.Status.PASSED if ok else FBRConnectionTest.Status.FAILED,
            ref,
            response_status,
            fbr_number,
            err_code,
            err_message,
        )
        if not ok:
            return finish(False)

    return finish(True)
