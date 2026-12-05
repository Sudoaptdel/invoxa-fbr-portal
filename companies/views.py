from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.paginator import Paginator
from django.http import HttpResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.clickjacking import xframe_options_sameorigin
from django.views.decorators.http import require_GET, require_POST

from integrations.models import CompanyAPICredential, SyncLog

from .forms import (
    CompanySettingsForm,
    FBRConnectionForm,
    GenerateAPICredentialForm,
    WorkstationNameForm,
)
from .models import Company, WorkstationName


@login_required
def settings(request):
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        form = CompanySettingsForm(request.POST, request.FILES, instance=company)
        if form.is_valid():
            form.save()
            messages.success(request, "Changes saved")
            return redirect("companies:settings")
    else:
        form = CompanySettingsForm(instance=company)
    return render(
        request,
        "companies/settings.html",
        {
            "form": form,
            "company": company,
        },
    )


@login_required
def connection(request):
    """Customer FBR connection page.

    Customers can save their credentials and see the verification status.
    Scenario testing is an admin-only feature and is intentionally not
    available here; new/changed credentials reset the connection to
    Pending Verification until an administrator verifies it.
    """
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        form = FBRConnectionForm(request.POST, instance=company)
        if form.is_valid():
            form.save()
            company.refresh_from_db()
            if company.connection_status == Company.ConnectionStatus.PENDING_VERIFICATION:
                messages.info(
                    request,
                    "Your FBR connection has been submitted and is waiting for administrator verification.",
                )
            else:
                messages.success(request, "Connection saved")
            return redirect("companies:connection")
        messages.error(request, "Fix the highlighted connection details.")
    else:
        form = FBRConnectionForm(instance=company)
    return render(
        request,
        "companies/connection.html",
        {
            "form": form,
            "company": company,
            "fbr_token_saved": bool(company.fbr_api_token),
            "fbr_token_tail": company.fbr_api_token[-4:] if company.fbr_api_token else "",
        },
    )


@login_required
def api_integrations(request):
    """Company Settings > Integrations: manage machine-to-machine API keys.

    The raw secret is only ever available immediately after it is generated
    or regenerated (via a one-time session flash popped on render) — it is
    never retrievable again afterward.
    """
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        form = GenerateAPICredentialForm(request.POST)
        if form.is_valid():
            credential, raw_secret = CompanyAPICredential.generate(
                company=company,
                scopes=form.cleaned_data["scopes"],
                label=form.cleaned_data["label"],
            )
            request.session["new_api_credential"] = {
                "id": credential.pk,
                "secret": raw_secret,
            }
            messages.success(request, "New API key generated.")
            return redirect("companies:integrations")
        messages.error(request, "Fix the highlighted errors and try again.")
    else:
        form = GenerateAPICredentialForm()

    reveal = request.session.pop("new_api_credential", None)
    revealed_credential = None
    revealed_secret = None
    if reveal:
        revealed_credential = CompanyAPICredential.objects.filter(
            pk=reveal["id"], company=company
        ).first()
        revealed_secret = reveal["secret"] if revealed_credential else None
    return render(
        request,
        "companies/integrations.html",
        {
            "form": form,
            "company": company,
            "credentials": company.api_credentials.all(),
            "revealed_credential": revealed_credential,
            "revealed_secret": revealed_secret,
        },
    )


@login_required
@require_POST
def api_credential_revoke(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    credential = get_object_or_404(CompanyAPICredential, pk=pk, company=company)
    credential.is_active = False
    credential.save(update_fields=["is_active"])
    messages.success(request, f"API key {credential.key[:8]}\u2026 revoked.")
    return redirect("companies:integrations")


@login_required
@require_POST
def api_credential_regenerate(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    credential = get_object_or_404(CompanyAPICredential, pk=pk, company=company)
    raw_secret = credential.regenerate_secret()
    request.session["new_api_credential"] = {"id": credential.pk, "secret": raw_secret}
    messages.success(
        request, "Secret regenerated. The previous secret no longer works."
    )
    return redirect("companies:integrations")


@login_required
def sync_activity(request):
    """Company Settings > Integrations > Sync Activity.

    Read-only audit trail of every bulk-import sync attempt for this
    company (successful, partial, or failed), for troubleshooting a
    misbehaving integration. Logging happens in `integrations.sync_log`;
    this view only reads what was already recorded.
    """
    company = get_object_or_404(Company, owner=request.user)
    logs = SyncLog.objects.filter(company=company).select_related("api_credential")
    page = Paginator(logs, 25).get_page(request.GET.get("page"))
    return render(
        request,
        "companies/sync_activity.html",
        {"company": company, "page": page},
    )


@login_required
def workstations(request):
    """Company Settings > Workstation Names.

    Source PCs are auto-listed by the bulk-import agent API (see
    `WorkstationName.note_sighting`); the admin just assigns a friendly
    name that prints on invoice PDFs. Company-owner scoped: every query
    is filtered through `Company, owner=request.user`, so one company can
    never see or edit another company's rows.
    """
    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        try:
            pk = int(request.POST.get("pk") or 0)
        except ValueError:
            pk = 0
        row = get_object_or_404(WorkstationName, pk=pk, company=company)
        form = WorkstationNameForm(request.POST, instance=row)
        if form.is_valid():
            form.save()
            messages.success(request, "Workstation name saved.")
        else:
            messages.error(request, "Name must be 60 characters or fewer.")
        return redirect("companies:workstations")
    return render(
        request,
        "companies/workstations.html",
        {"company": company, "rows": company.workstation_names.all()},
    )


@login_required
@require_POST
def workstation_delete(request, pk):
    company = get_object_or_404(Company, owner=request.user)
    row = get_object_or_404(WorkstationName, pk=pk, company=company)
    row.delete()
    messages.success(request, "Workstation removed.")
    return redirect("companies:workstations")


# --- Invoice Settings (templates + printable-field toggles) ---------------

def _visibility_groups(show):
    """Registry fields grouped for the page, in registry order, each field
    paired with its current visibility. The UI, the validation and both PDF
    templates all read the same invoices.fields registry — this only
    reshapes it for rendering."""
    from invoices.fields import FIELD_GROUP_LABELS, INVOICE_FIELDS

    groups = []
    for group_key, label in FIELD_GROUP_LABELS.items():
        fields = [
            (f, bool(show.get(f.key, f.default)))
            for f in INVOICE_FIELDS
            if f.group == group_key
        ]
        if fields:
            groups.append((group_key, label, fields))
    return groups


@login_required
def invoice_settings(request):
    """Company Settings > Invoice Settings.

    Chooses the PDF template and which printable fields appear, per company.
    Everything here is display-only: totals, stored invoices and the FBR
    payload are untouched (the Post Fee toggle keeps its long-standing
    behaviour of adding the printed-only fee line). Scoped to the caller's
    own company like every other settings view.
    """
    from invoices.fields import (
        OPTIONAL_KEYS,
        registry_defaults,
        resolve_visibility,
        store_overrides,
    )
    from invoices.pdf import TEMPLATE_CHOICES

    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        template = request.POST.get("invoice_template", "")
        if template not in TEMPLATE_CHOICES:
            # Server-side whitelist: an unknown/blank template is rejected
            # outright rather than silently falling back.
            messages.error(request, "Unknown invoice template.")
            return redirect("companies:invoice_settings")
        # Checkboxes post "on" when checked and are absent when not; required
        # fields are not rendered as inputs at all, and resolve_visibility
        # forces them on regardless of anything a crafted POST may contain.
        raw = {key: bool(request.POST.get(key)) for key in OPTIONAL_KEYS}
        show = resolve_visibility(company, raw)
        overrides, post_fee = store_overrides(show)
        company.invoice_template = template
        company.invoice_field_visibility = overrides
        company.include_post_fee = post_fee
        company.save(
            update_fields=[
                "invoice_template",
                "invoice_field_visibility",
                "include_post_fee",
            ]
        )
        messages.success(request, "Invoice settings saved")
        return redirect("companies:invoice_settings")

    show = resolve_visibility(company)
    return render(
        request,
        "companies/invoice_settings.html",
        {
            "company": company,
            "groups": _visibility_groups(show),
            "show": show,
            "defaults": registry_defaults(),
            "template_choices": Company.InvoiceTemplate.choices,
        },
    )


@login_required
def sale_type_settings(request):
    """Company Settings > Sale Type: choose the sale types offered on invoices."""
    from invoices.sale_types import (
        DEFAULT_SALE_TYPE,
        SALE_TYPES,
        SALE_TYPE_NAMES,
        enabled_sale_types,
    )

    company = get_object_or_404(Company, owner=request.user)
    if request.method == "POST":
        enabled_names = set(request.POST.getlist("enabled_sale_types"))
        if not enabled_names:
            messages.error(request, "Enable at least one sale type.")
        elif DEFAULT_SALE_TYPE.name not in enabled_names:
            messages.error(
                request, "Goods at standard rate (default) must remain enabled."
            )
        else:
            company.disabled_sale_types = [
                name for name in SALE_TYPE_NAMES if name not in enabled_names
            ]
            company.save(update_fields=["disabled_sale_types"])
            messages.success(request, "Sale type settings saved.")
            return redirect("companies:sale_type_settings")
        selected_names = enabled_names.intersection(SALE_TYPE_NAMES)
        if DEFAULT_SALE_TYPE.name not in selected_names:
            selected_names.add(DEFAULT_SALE_TYPE.name)
    else:
        selected_names = {
            sale_type.name for sale_type in enabled_sale_types(company)
        }

    return render(
        request,
        "companies/sale_type_settings.html",
        {
            "company": company,
            "sale_types": [
                (sale_type, sale_type.name in selected_names)
                for sale_type in SALE_TYPES
            ],
        },
    )


@login_required
@require_GET
@xframe_options_sameorigin
def invoice_template_preview(request):
    """Preview of the dummy invoice rendered through the REAL template code
    with the page's CURRENT (possibly unsaved) toggle state, so the preview
    always shows what Save would produce. Served as an HTML page (an image of
    the exact preview PDF) because PDFs in small iframes are unreliable;
    `?format=pdf` returns the raw PDF inline for "open in new tab". No FBR
    call: the QR is generated locally from a placeholder number and the
    temporary invoice row is rolled back.

    X-Frame-Options is relaxed to SAMEORIGIN for THIS route only (the site
    default stays DENY) — the Invoice Settings page embeds this view in its
    hover popover and preview modal iframes.
    """
    from invoices.pdf import TEMPLATE_CHOICES
    from invoices.preview import build_preview_html_page, render_invoice_preview

    company = get_object_or_404(Company, owner=request.user)
    template = request.GET.get("template", "")
    if template not in TEMPLATE_CHOICES:
        return HttpResponse("Unknown template", status=400)
    # Per-field state arrives as f_<key>=1|0 pairs built by the page's JS.
    overrides = {}
    for key in request.GET:
        if key.startswith("f_"):
            overrides[key[2:]] = request.GET.get(key)
    if request.GET.get("format") == "pdf":
        pdf = render_invoice_preview(company, template, overrides)
        response = HttpResponse(pdf, content_type="application/pdf")
        response["Content-Disposition"] = f'inline; filename="preview_{template}.pdf"'
        return response
    page = build_preview_html_page(company, template, overrides)
    return HttpResponse(page)
