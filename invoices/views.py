import json

from datetime import date, datetime, time
from decimal import Decimal, InvalidOperation

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q
from django.http import FileResponse, HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_GET, require_POST

from companies.models import Company
from products.models import Product
from unit_conversion import DEFAULT_KG_PER_MAN
from customers.models import Customer
from fbr.exceptions import FBRError, LocalValidationError
from fbr.friendly_errors import fbr_error_details
from fbr.models import FBRSubmission
from fbr.reference_data import hs_uoms, sale_type_rates, sro_items, sro_schedules
from fbr.services import submit_invoice, validate_invoice

from .bulk_actions import (
    ACTION_STATUSES, PDF_LIMIT, PROCESS_LIMIT, SELECTION_LIMIT,
    build_pdf_archive, eligible_invoices, process_invoices,
)
from .bulk_import import (
    build_import_template,
    create_draft_invoices,
    parse_invoice_upload,
)
from .forms import BulkImportForm, InvoiceForm, InvoiceItemFormSet
from .models import Invoice
from .pdf import build_invoice_pdf
from .report_pdf import build_submission_report_pdf
from .reports import (
    REPORT_TITLE,
    annotate_submission_datetime,
    build_submission_workbook,
    build_submitted_invoices_report,
    collect_report_data,
)


def _invoice_editor_context(company, form, formset, extra=None):
    products = list(
        Product.objects.filter(company=company, is_active=True).values(
            "id", "item_name", "hs_code", "uom", "sale_price", "kg_per_man"
        )
    )
    customers = list(
        Customer.objects.filter(company=company, is_active=True).values(
            "ntn_cnic",
            "business_name",
            "registration_type",
            "province",
            "strn",
            "address",
        )
    )
    context = {
        "form": form,
        "formset": formset,
        "products": products,
        "customers": customers,
        # The live preview mirror only: the suggested kg-per-man prefill.
        "default_kg_per_man": DEFAULT_KG_PER_MAN,
    }
    if extra:
        context.update(extra)
    return context


def _parse_iso_date(text):
    try:
        return date.fromisoformat(text)
    except (TypeError, ValueError):
        return None


def _item_form_kwargs(request, form, company, invoice):
    if request.method == "POST":
        buyer_registration_type = request.POST.get("buyer_registration_type", "")
        invoice_date = request.POST.get("invoice_date", "")
    else:
        buyer_registration_type = (
            form["buyer_registration_type"].value()
            or getattr(invoice, "buyer_registration_type", "")
        )
        invoice_date = form["invoice_date"].value() or getattr(
            invoice, "invoice_date", None
        )
    return {
        "company": company,
        "buyer_registration_type": buyer_registration_type,
        "invoice_date": invoice_date,
    }


def _show_fbr_error(request, exc, invoice_id):
    code = str(getattr(exc, "code", "") or "")
    if code:
        details = fbr_error_details(code, getattr(exc, "message", ""))
        request.session["friendly_fbr_error"] = {
            "invoice_id": invoice_id,
            **details,
        }
        messages.error(request, details["friendly"])
    else:
        messages.error(request, getattr(exc, "message", str(exc)))


def _invoice_filters_from_request(request):
    """Read the unified filter bar values from the query string."""
    return {
        "date_from": request.GET.get("date_from", "").strip(),
        "date_to": request.GET.get("date_to", "").strip(),
        "ref": request.GET.get("ref", "").strip(),
        "company": request.GET.get("company", "").strip(),
        "product": request.GET.get("product", "").strip(),
        "buyer_ntn": request.GET.get("buyer_ntn", "").strip(),
    }


def _apply_invoice_filters(invoices, filters):
    """Apply the unified filter bar as an AND chain on the queryset."""
    start = _parse_iso_date(filters.get("date_from"))
    if start:
        invoices = invoices.filter(invoice_date__gte=start)
    end = _parse_iso_date(filters.get("date_to"))
    if end:
        invoices = invoices.filter(invoice_date__lte=end)
    if filters.get("ref"):
        invoices = invoices.filter(invoice_ref_no__icontains=filters["ref"])
    if filters.get("company"):
        invoices = invoices.filter(company__legal_name__icontains=filters["company"])
    if filters.get("product"):
        # Item join can match several rows per invoice; keep one row each.
        invoices = invoices.filter(
            items__product_description__icontains=filters["product"]
        ).distinct()
    if filters.get("buyer_ntn"):
        invoices = invoices.filter(buyer_ntn_cnic__icontains=filters["buyer_ntn"])
    return invoices


def _filter_query_string(request):
    """Current query string without `page`, so pagination keeps all filters."""
    params = request.GET.copy()
    params.pop("page", None)
    return params.urlencode()


def _search_invoices(invoices, query):
    if query:
        return invoices.filter(
            Q(invoice_ref_no__icontains=query) | Q(buyer_business_name__icontains=query)
            | Q(buyer_ntn_cnic__icontains=query) | Q(fbr_invoice_number__icontains=query)
        )
    return invoices


def _bulk_context(invoices, page, action, scope):
    eligible_statuses = (
        frozenset() if action == "pdf" else ACTION_STATUSES[action]
    )
    if action == "validate" and scope == "history":
        eligible_statuses = frozenset({Invoice.Status.DRAFT})
    for invoice in page.object_list:
        invoice.bulk_eligible = bool(invoice.fbr_invoice_number) if action == "pdf" else (
            invoice.status in eligible_statuses and not invoice.fbr_invoice_number
        )
    labels = {"validate": "Draft", "submit": "Ready for FBR", "pdf": "Submitted"}
    buttons = {"validate": "Validate All", "submit": "Submit All", "pdf": "Download PDFs"}
    if scope == "rejected":
        labels["validate"] = "Rejected"
        buttons["validate"] = "Re-validate All"
    return {"bulk_action": action, "bulk_scope": scope,
            "bulk_total": eligible_invoices(invoices, action, scope).count(),
            "bulk_label": labels[action], "bulk_button": buttons[action]}


@login_required
def invoice_list(request):
    company = get_object_or_404(Company, owner=request.user)
    invoices = Invoice.objects.filter(company=company).prefetch_related("items")
    query = request.GET.get("q", "").strip()
    if query:
        invoices = invoices.filter(
            Q(invoice_ref_no__icontains=query)
            | Q(buyer_business_name__icontains=query)
            | Q(buyer_ntn_cnic__icontains=query)
            | Q(fbr_invoice_number__icontains=query)
        )
    filters = _invoice_filters_from_request(request)
    invoices = _apply_invoice_filters(invoices, filters)
    page = Paginator(invoices, 10).get_page(request.GET.get("page"))
    return render(
        request,
        "invoices/list.html",
        {
            "page": page,
            "search_query": query,
            "filters": filters,
            "query_string": _filter_query_string(request),
            **_bulk_context(invoices, page, "validate", "history"),
        },
    )


@login_required
@transaction.atomic
def invoice_create(request):
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        form = InvoiceForm(request.POST)
        invoice = (
            form.save(commit=False) if form.is_valid() else Invoice(company=company)
        )
        formset = InvoiceItemFormSet(
            request.POST,
            instance=invoice,
            form_kwargs=_item_form_kwargs(request, form, company, invoice),
        )
        if form.is_valid() and formset.is_valid():
            invoice.company = company
            invoice.status = Invoice.Status.DRAFT
            invoice.save()
            for item in formset.save(commit=False):
                if formset.deleted_forms and item in [
                    deleted.instance for deleted in formset.deleted_forms
                ]:
                    continue
                item.invoice = invoice
                item.calculate_values()
                item.save()
            for deleted in formset.deleted_forms:
                if deleted.instance.pk:
                    deleted.instance.delete()
            invoice.recalculate_totals()
            invoice.save(
                update_fields=[
                    "subtotal",
                    "sales_tax_total",
                    "grand_total",
                    "status",
                    "updated_at",
                ]
            )
            if request.POST.get("submit_invoice") == "1":
                try:
                    validate_invoice(invoice, request.user)
                    messages.success(
                        request,
                        "FBR validated this invoice. You can now submit it.",
                    )
                except LocalValidationError as exc:
                    if exc.code:
                        _show_fbr_error(request, exc, invoice.pk)
                    else:
                        messages.error(request, " ".join(exc.errors))
                except FBRError as exc:
                    _show_fbr_error(request, exc, invoice.pk)
            return redirect("invoices:detail", pk=invoice.pk)
    else:
        form = InvoiceForm()
        formset = InvoiceItemFormSet(
            instance=Invoice(),
            form_kwargs=_item_form_kwargs(request, form, company, Invoice()),
        )
    return render(
        request,
        "invoices/create.html",
        _invoice_editor_context(company, form, formset),
    )


@login_required
@transaction.atomic
def invoice_edit(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=pk, company=company)
    if not invoice.is_editable:
        messages.error(
            request, "This invoice is accepted, submitting, or awaiting FBR reconciliation and cannot be changed."
        )
        return redirect("invoices:detail", pk=invoice.pk)
    if request.method == "POST":
        form = InvoiceForm(request.POST, instance=invoice)
        formset = InvoiceItemFormSet(
            request.POST,
            instance=invoice,
            form_kwargs=_item_form_kwargs(request, form, company, invoice),
        )
        if form.is_valid() and formset.is_valid():
            invoice = form.save(commit=False)
            invoice.status = Invoice.Status.DRAFT
            invoice.save()
            for item in formset.save(commit=False):
                item.invoice = invoice
                item.calculate_values()
                item.save()
            for deleted in formset.deleted_objects:
                deleted.delete()
            invoice.recalculate_totals()
            invoice.save(
                update_fields=[
                    "subtotal",
                    "sales_tax_total",
                    "grand_total",
                    "status",
                    "updated_at",
                ]
            )
            messages.success(
                request, "Invoice updated. Validate it again before submitting to FBR."
            )
            return redirect("invoices:detail", pk=invoice.pk)
    else:
        form = InvoiceForm(instance=invoice)
        formset = InvoiceItemFormSet(
            instance=invoice,
            form_kwargs=_item_form_kwargs(request, form, company, invoice),
        )
    return render(
        request,
        "invoices/create.html",
        _invoice_editor_context(company, form, formset, {"editing": invoice}),
    )


@login_required
@transaction.atomic
def invoice_delete(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    invoice = get_object_or_404(Invoice.objects.select_for_update(), pk=pk, company=company)
    if not invoice.is_editable:
        messages.error(request, "This invoice is accepted, submitting, or awaiting FBR reconciliation and cannot be deleted.")
        return redirect("invoices:detail", pk=invoice.pk)
    if request.method == "POST":
        invoice.delete()
        messages.success(request, "Invoice deleted.")
        return redirect("invoices:list")
    return render(request, "invoices/confirm_delete.html", {"invoice": invoice})


@login_required
def invoice_detail(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    invoice = get_object_or_404(
        Invoice.objects.prefetch_related("items", "fbr_submissions"),
        pk=pk,
        company=company,
    )
    attempts = invoice.fbr_submissions.filter(company=company)
    fbr_error_detail = request.session.get("friendly_fbr_error")
    if fbr_error_detail and fbr_error_detail.get("invoice_id") == invoice.pk:
        request.session.pop("friendly_fbr_error", None)
    else:
        fbr_error_detail = None
    return render(
        request,
        "invoices/detail.html",
        {
            "invoice": invoice,
            "attempts": attempts,
            "fbr_environment": company.fbr_environment,
            "can_validate": invoice.status
            in {
                Invoice.Status.DRAFT,
                Invoice.Status.VALIDATED,
                Invoice.Status.REJECTED,
                Invoice.Status.FAILED,
            },
            "can_submit": invoice.status == Invoice.Status.READY_FOR_FBR,
            "fbr_error_detail": fbr_error_detail,
        },
    )


@login_required
@require_POST
def invoice_validate(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    invoice = get_object_or_404(
        Invoice.objects.prefetch_related("items"), pk=pk, company=company
    )
    try:
        validate_invoice(invoice, request.user)
        messages.success(request, "FBR validated this invoice. You can now submit it.")
    except LocalValidationError as exc:
        if exc.code:
            _show_fbr_error(request, exc, invoice.pk)
        else:
            messages.error(request, " ".join(exc.errors))
    except FBRError as exc:
        _show_fbr_error(request, exc, invoice.pk)
    return redirect("invoices:detail", pk=invoice.pk)


@login_required
@require_POST
def invoice_submit(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    invoice = get_object_or_404(
        Invoice.objects.prefetch_related("items"), pk=pk, company=company
    )
    try:
        submit_invoice(invoice, request.user)
        invoice.refresh_from_db()
        messages.success(
            request,
            f"FBR accepted this invoice. FBR invoice number: {invoice.fbr_invoice_number}",
        )
    except LocalValidationError as exc:
        if exc.code:
            _show_fbr_error(request, exc, invoice.pk)
        else:
            messages.error(request, " ".join(exc.errors))
    except FBRError as exc:
        _show_fbr_error(request, exc, invoice.pk)
    except Exception as exc:
        messages.error(
            request, "The submission result could not be saved or confirmed. "
            "Check this invoice with an administrator before retrying."
        )
    return redirect("invoices:detail", pk=invoice.pk)


@login_required
def invoice_download(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    invoice = get_object_or_404(
        Invoice.objects.prefetch_related("items"), pk=pk, company=company
    )
    if not invoice.fbr_invoice_number:
        messages.error(request, "The invoice can be downloaded once FBR accepts it.")
        return redirect("invoices:detail", pk=invoice.pk)
    pdf = build_invoice_pdf(invoice, company)
    ref = (invoice.invoice_ref_no or str(invoice.pk)).replace(" ", "-")
    response = HttpResponse(pdf, content_type="application/pdf")
    response["Content-Disposition"] = (
        f'attachment; filename="Invoice-{ref}-FBR-{invoice.fbr_invoice_number}.pdf"'
    )
    return response


@login_required
def invoice_bulk_import(request):
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        if request.POST.get("confirm") == "1":
            rows = request.session.pop("bulk_import_rows", [])
            try:
                created = create_draft_invoices(rows, company)
            except LocalValidationError as exc:
                messages.error(request, " ".join(exc.errors))
                return redirect("invoices:bulk_import")
            return render(
                request, "invoices/import_complete.html", {"count": len(created)}
            )
        form = BulkImportForm(request.POST, request.FILES)
        preview = None
        if form.is_valid():
            upload = form.cleaned_data["file"]
            if not upload.name.lower().endswith((".csv", ".xlsx", ".xls")):
                form.add_error(
                    "file", "Upload a CSV or Excel file (.csv, .xlsx or .xls)."
                )
            else:
                preview = parse_invoice_upload(upload, company)
                preview["can_confirm"] = bool(
                    preview["valid"]
                    and not preview["errors"]
                    and not preview["duplicates"]
                )
                if not preview["errors"] and preview["valid"]:
                    request.session["bulk_import_rows"] = preview["valid"]
    else:
        form = BulkImportForm()
        preview = None
    return render(request, "invoices/import.html", {"form": form, "preview": preview})


@login_required
def invoice_import_template(request):
    """Download a ready-to-fill Excel template for the bulk import workflow."""
    response = HttpResponse(
        build_import_template(),
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )
    response["Content-Disposition"] = (
        'attachment; filename="invoxa-bulk-import-template.xlsx"'
    )
    return response


@login_required
def invoice_ready(request):
    company = get_object_or_404(Company, owner=request.user)
    query = request.GET.get("q", "").strip()
    filters = _invoice_filters_from_request(request)
    invoices = _apply_invoice_filters(_search_invoices(
        Invoice.objects.filter(company=company, status=Invoice.Status.READY_FOR_FBR), query
    ), filters)
    page = Paginator(invoices, 10).get_page(request.GET.get("page"))
    return render(request, "invoices/list.html", {
        "page": page, "ready_only": True, "search_query": query, "filters": filters,
        "query_string": _filter_query_string(request),
        **_bulk_context(invoices, page, "submit", "ready"),
    })


@login_required
def invoice_drafts(request):
    company = get_object_or_404(Company, owner=request.user)
    invoices = Invoice.objects.filter(
        company=company, status=Invoice.Status.DRAFT
    ).prefetch_related("items")
    query = request.GET.get("q", "").strip()
    invoices = _search_invoices(invoices, query)
    filters = _invoice_filters_from_request(request)
    invoices = _apply_invoice_filters(invoices, filters)
    page = Paginator(invoices, 10).get_page(request.GET.get("page"))
    return render(
        request,
        "invoices/list.html",
        {
            "page": page,
            "drafts_only": True,
            "search_query": query,
            "filters": filters,
            "query_string": _filter_query_string(request),
            **_bulk_context(invoices, page, "validate", "drafts"),
        },
    )


@login_required
def invoice_rejected(request):
    company = get_object_or_404(Company, owner=request.user)
    invoices = Invoice.objects.filter(
        company=company, status=Invoice.Status.REJECTED
    ).prefetch_related("items")
    query = request.GET.get("q", "").strip()
    invoices = _search_invoices(invoices, query)
    filters = _invoice_filters_from_request(request)
    invoices = _apply_invoice_filters(invoices, filters)
    page = Paginator(invoices, 10).get_page(request.GET.get("page"))
    return render(
        request,
        "invoices/list.html",
        {
            "page": page,
            "rejected_only": True,
            "search_query": query,
            "filters": filters,
            "query_string": _filter_query_string(request),
            **_bulk_context(invoices, page, "validate", "rejected"),
        },
    )


def _submitted_invoices_for_user(request, company):
    """The Submitted Invoices scope, shared by the page and its export so
    both apply identical tenant scoping, search and filters. Only invoices
    carrying an assigned FBR invoice number (successful submissions)."""
    invoices = annotate_submission_datetime(
        Invoice.objects.filter(company=company).exclude(fbr_invoice_number="")
    ).prefetch_related("items")
    query = request.GET.get("q", "").strip()
    if query:
        invoices = invoices.filter(
            Q(invoice_ref_no__icontains=query)
            | Q(buyer_business_name__icontains=query)
            | Q(fbr_invoice_number__icontains=query)
        )
    filters = _invoice_filters_from_request(request)
    invoices = _apply_invoice_filters(invoices, filters)
    return invoices, query, filters


@login_required
def invoice_submitted(request):
    """Invoices accepted by FBR — identified by an assigned FBR invoice number."""
    company = get_object_or_404(Company, owner=request.user)
    invoices, query, filters = _submitted_invoices_for_user(request, company)
    page = Paginator(invoices, 10).get_page(request.GET.get("page"))
    return render(
        request,
        "invoices/list.html",
        {
            "page": page,
            "search_query": query,
            "submitted_only": True,
            "filters": filters,
            "query_string": _filter_query_string(request),
            "submitted_count": invoices.count(),
            **_bulk_context(invoices, page, "pdf", "submitted"),
        },
    )


@login_required
def invoice_submitted_export(request):
    """GET /invoices/submitted/export/ — Excel report of the submitted
    invoices currently matched by the page's filters, scoped to the logged-in
    company. Same query params as the list endpoint; pagination is ignored so
    the report always covers the full filtered set."""
    company = get_object_or_404(Company, owner=request.user)
    invoices, query, filters = _submitted_invoices_for_user(request, company)
    data = build_submitted_invoices_report(
        invoices, company, filters=filters, search_query=query
    )
    response = HttpResponse(
        data,
        content_type=(
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        ),
    )
    filename = f"Submitted-Invoices-Report_{timezone.localtime():%Y-%m-%d_%H%M}.xlsx"
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


def _bulk_ids(request, company, body, action, limit):
    if not isinstance(body, dict):
        raise ValueError("Send an object containing invoice IDs or all_matching.")
    if body.get("all_matching") is True:
        if "ids" in body:
            raise ValueError("Choose invoice IDs or all matching invoices, not both.")
        scope = body.get("scope", "submitted" if action == "pdf" else "history")
        if not isinstance(scope, str) or scope not in {
            "history", "drafts", "rejected", "ready", "submitted"
        }:
            raise ValueError("Unknown invoice list.")
        if scope == "submitted":
            invoices, _query, _filters = _submitted_invoices_for_user(request, company)
        else:
            invoices = Invoice.objects.filter(company=company)
            if scope == "drafts":
                invoices = invoices.filter(status=Invoice.Status.DRAFT)
            elif scope == "rejected":
                invoices = invoices.filter(status=Invoice.Status.REJECTED)
            elif scope == "ready":
                invoices = invoices.filter(status=Invoice.Status.READY_FOR_FBR)
            invoices = _apply_invoice_filters(
                _search_invoices(invoices, request.GET.get("q", "").strip()),
                _invoice_filters_from_request(request),
            )
        ids = list(
            eligible_invoices(invoices, action, scope)
            .values_list("pk", flat=True)[:limit + 1]
        )
    else:
        ids = body.get("ids")
        if not isinstance(ids, list) or any(type(pk) is not int or pk <= 0 or pk > 9223372036854775807 for pk in ids):
            raise ValueError("Provide a list of positive integer invoice IDs.")
        if len(ids) > SELECTION_LIMIT:
            raise ValueError(f"Select at most {SELECTION_LIMIT} invoices.")
        ids = list(dict.fromkeys(ids))
    if len(ids) > limit:
        raise ValueError(f"Select at most {limit} invoices per request. Use smaller batches or narrow your filters.")
    if not ids:
        raise ValueError("No eligible invoices selected. Refresh the list or adjust your filters.")
    return ids


def _bulk_body(request):
    try:
        body = json.loads(request.body)
    except (ValueError, UnicodeDecodeError):
        raise ValueError("Send valid JSON containing the selected invoice IDs.")
    if not isinstance(body, dict):
        raise ValueError("Send an object containing the selected invoice IDs.")
    return body


@login_required
@require_POST
def invoice_bulk_selection(request):
    company = get_object_or_404(Company, owner=request.user)
    try:
        body = _bulk_body(request)
        action = body.get("action")
        if not isinstance(action, str) or action not in {"validate", "submit", "pdf"}:
            raise ValueError("Choose validate, submit, or pdf.")
        ids = _bulk_ids(request, company, body, action, SELECTION_LIMIT)
        # Selection never discloses foreign IDs and never includes wrong statuses.
        ids = list(eligible_invoices(Invoice.objects.filter(company=company, pk__in=ids), action).values_list("pk", flat=True))
    except ValueError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)
    return JsonResponse({"ids": ids, "count": len(ids), "chunk_size": PROCESS_LIMIT})


@transaction.non_atomic_requests
@login_required
@require_POST
def invoice_bulk_process(request, action):
    company = get_object_or_404(Company, owner=request.user)
    try:
        ids = _bulk_ids(request, company, _bulk_body(request), action, PROCESS_LIMIT)
    except ValueError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)
    return JsonResponse({"results": process_invoices(company, request.user, ids, action)})


@login_required
@require_POST
def invoice_bulk_download_pdf(request):
    company = get_object_or_404(Company, owner=request.user)
    try:
        ids = _bulk_ids(request, company, _bulk_body(request), "pdf", PDF_LIMIT)
    except ValueError as exc:
        return JsonResponse({"detail": str(exc)}, status=400)
    archive, failures = build_pdf_archive(company, request.user, ids)
    response = FileResponse(archive, as_attachment=True, filename="Invoxa-Invoices.zip", content_type="application/zip")
    response["X-PDF-Failures"] = str(len(failures))
    response["X-PDF-Successes"] = str(len(ids) - len(failures))
    response["Cache-Control"] = "no-store"
    return response


@login_required
@require_GET
def api_fbr_reference(request):
    company = get_object_or_404(Company, owner=request.user)
    kind = (request.GET.get("kind") or "").strip()
    invoice_date = _parse_iso_date(request.GET.get("date"))
    if kind == "rate":
        items = (
            sale_type_rates(
                company,
                request.GET.get("sale_type", ""),
                company.province,
                invoice_date,
            )
            if invoice_date
            else None
        )
    elif kind == "sro":
        items = (
            sro_schedules(
                company,
                request.GET.get("rate_id", ""),
                company.province,
                invoice_date,
            )
            if invoice_date and request.GET.get("rate_id")
            else None
        )
    elif kind == "sro-item":
        items = (
            sro_items(
                company,
                request.GET.get("sro_id", ""),
                invoice_date,
            )
            if invoice_date and request.GET.get("sro_id")
            else None
        )
    elif kind == "uom":
        hs_code = (request.GET.get("hs_code") or "").strip()
        items = hs_uoms(company, hs_code) if hs_code else None
    else:
        return JsonResponse({"available": False, "items": []}, status=400)
    return JsonResponse({"available": items is not None, "items": items or []})


# Upper bound on the date-range report window, in days.
REPORT_MAX_RANGE_DAYS = 366


def _parse_report_time(raw):
    """HH:MM or HH:MM:SS -> datetime.time; None for anything malformed."""
    parts = raw.split(":")
    if len(parts) not in (2, 3) or not all(part.isdigit() for part in parts):
        return None
    try:
        return time(*(int(part) for part in parts))
    except ValueError:  # out-of-range hour/minute/second
        return None


def _parse_report_amount(raw):
    """Plain decimal amount; None for anything malformed."""
    try:
        return Decimal(raw)
    except (InvalidOperation, ValueError):
        return None


def _parse_report_params(request):
    """Validate the date-range report query string; returns (params, errors).
    The client runs the same checks for instant feedback; these are the
    authoritative ones."""
    errors = []
    fmt = (request.GET.get("format") or "xlsx").strip().lower()
    if fmt not in ("xlsx", "pdf"):
        errors.append("Unknown report format; choose Excel or PDF.")
    date_field = (request.GET.get("date_field") or "submission").strip()
    if date_field not in ("submission", "invoice_date"):
        errors.append("Unknown date field; choose Invoice Date or Submission Date.")
    start = _parse_iso_date(request.GET.get("from"))
    end = _parse_iso_date(request.GET.get("to"))
    if not start or not end:
        errors.append("Both a From and a To date are required.")
    else:
        if start > end:
            errors.append("The From date must be on or before the To date.")
        if (end - start).days > REPORT_MAX_RANGE_DAYS:
            errors.append(f"The report period cannot exceed {REPORT_MAX_RANGE_DAYS} days.")
    from_raw = (request.GET.get("from_time") or "").strip()
    to_raw = (request.GET.get("to_time") or "").strip()
    from_time = time(0, 0)
    to_time = time(23, 59, 59)
    if from_raw:
        from_time = _parse_report_time(from_raw)
        if from_time is None:
            errors.append("From time must be a valid HH:MM value.")
            from_time = time(0, 0)
    if to_raw:
        to_time = _parse_report_time(to_raw)
        if to_time is None:
            errors.append("To time must be a valid HH:MM value.")
            to_time = time(23, 59, 59)
    if from_raw and to_raw and from_time > to_time:
        errors.append("From time must be on or before To time.")
    min_amount = max_amount = None
    min_raw = (request.GET.get("min_amount") or "").strip()
    max_raw = (request.GET.get("max_amount") or "").strip()
    if min_raw:
        min_amount = _parse_report_amount(min_raw)
        if min_amount is None:
            errors.append("Minimum amount must be a number.")
    if max_raw:
        max_amount = _parse_report_amount(max_raw)
        if max_amount is None:
            errors.append("Maximum amount must be a number.")
    if min_amount is not None and max_amount is not None and min_amount > max_amount:
        errors.append("Minimum amount must be on or below maximum amount.")
    params = {
        "format": fmt,
        "date_field": date_field,
        "date_from": start,
        "date_to": end,
        "from_time": from_time,
        "to_time": to_time,
        "has_time_range": bool(from_raw or to_raw),
        "min_amount": min_amount,
        "max_amount": max_amount,
    }
    return params, errors


@login_required
def invoice_submitted_report(request):
    """GET /invoices/submitted/report/ — date-range submission report as
    Excel or PDF. Only successfully submitted invoices (assigned FBR
    number), scoped to the logged-in company with the same authorization
    as the list view. Both formats render the exact same dataset, so the
    numbers always match."""
    company = get_object_or_404(Company, owner=request.user)
    params, errors = _parse_report_params(request)
    if errors:
        return JsonResponse({"detail": errors[0]}, status=400)

    invoices = annotate_submission_datetime(
        Invoice.objects.filter(company=company).exclude(fbr_invoice_number="")
    )
    window = None
    if params["date_field"] == "submission" or params["has_time_range"]:
        current_tz = timezone.get_current_timezone()
        window = (
            timezone.make_aware(
                datetime.combine(params["date_from"], params["from_time"]), current_tz
            ),
            timezone.make_aware(
                datetime.combine(params["date_to"], params["to_time"]), current_tz
            ),
        )
    if params["date_field"] == "submission":
        invoices = invoices.filter(
            submission_datetime__gte=window[0], submission_datetime__lte=window[1]
        )
    else:
        invoices = invoices.filter(
            invoice_date__gte=params["date_from"], invoice_date__lte=params["date_to"]
        )
        if params["has_time_range"]:
            invoices = invoices.filter(
                submission_datetime__gte=window[0], submission_datetime__lte=window[1]
            )
    if params["min_amount"] is not None:
        invoices = invoices.filter(grand_total__gte=params["min_amount"])
    if params["max_amount"] is not None:
        invoices = invoices.filter(grand_total__lte=params["max_amount"])

    dataset = collect_report_data(invoices)
    if not dataset["rows"]:
        return JsonResponse(
            {"detail": "No submitted invoices found for this period."}, status=404
        )

    field_label = (
        "Submission Date" if params["date_field"] == "submission" else "Invoice Date"
    )
    filter_bits = []
    if params["has_time_range"]:
        filter_bits.append(
            f"Time: {params['from_time']:%H:%M} - {params['to_time']:%H:%M}"
        )
    if params["min_amount"] is not None or params["max_amount"] is not None:
        low = f"{params['min_amount']:,.2f}" if params["min_amount"] is not None else ""
        high = f"{params['max_amount']:,.2f}" if params["max_amount"] is not None else ""
        filter_bits.append(f"Amount: {low} to {high}")
    meta_lines = [
        ("Business name:", company.legal_name),
        (
            "Period:",
            f"{params['date_from']:%d %b %Y} - {params['date_to']:%d %b %Y} ({field_label})",
        ),
        ("Generated:", timezone.localtime().strftime("%Y-%m-%d %H:%M")),
        ("Filters applied:", "; ".join(filter_bits) or "None"),
        ("Total invoices:", dataset["totals"]["count"]),
        ("Total value (PKR):", dataset["totals"]["amount"]),
    ]
    filename = f"Submission-Report_{params['date_from']}_to_{params['date_to']}"
    if params["format"] == "pdf":
        data = build_submission_report_pdf(dataset, meta_lines, company, REPORT_TITLE)
        content_type = "application/pdf"
        filename += ".pdf"
    else:
        data = build_submission_workbook(dataset, meta_lines)
        content_type = (
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        )
        filename += ".xlsx"
    response = HttpResponse(data, content_type=content_type)
    response["Content-Disposition"] = f'attachment; filename="{filename}"'
    return response


@login_required
def api_hs_uoms(request):
    """GET /invoices/api/hs-uoms/?hs_code=8471.3000&annexure_id=3

    Returns JSON list of HS-code-specific UOMs:
    {"hs_code": "8471.3000", "annexure_id": 3, "uoms": [{"uom_id": 77, "description": "Square Meter"}, ...]}
    """
    hs_code = (request.GET.get("hs_code") or "").strip()
    company = get_object_or_404(Company, owner=request.user)
    uoms = hs_uoms(company, hs_code) if hs_code else None
    return JsonResponse(
        {
            "hs_code": hs_code,
            "annexure_id": 3,
            "available": uoms is not None,
            "uoms": [
                {
                    "uom_id": (
                        int(item["id"]) if item["id"].isdigit() else item["id"]
                    ),
                    "description": item["description"],
                }
                for item in uoms or []
            ],
        }
    )
