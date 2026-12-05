"""Invoice PDF entry point: the ONE resolver every PDF producer goes through.

Callers (views, previews, any future bulk/other download) keep importing
`build_invoice_pdf` from here; the company's Invoice Settings choice
(`Company.invoice_template`) decides which template module renders, applied
at render time — the choice is never stored per invoice. Shared helpers,
colours, the QR flowable and the footer live in `pdf_common`; the layouts
themselves live in `pdf_template1` (classic) and `pdf_template2` (AHMAD-7
minimalist). Field visibility comes from the single registry in
`invoices.fields`, resolved once here and consumed by the templates.

The submission-report PDF (`report_pdf.py`) is a different document (a
date-range report, not an invoice) and intentionally keeps its own fixed
layout; it still imports the shared helpers re-exported below.
"""

from companies.models import Company

from .fields import resolve_visibility  # noqa: F401
from .pdf_common import (  # noqa: F401  (re-exported for existing importers)
    BLACK,
    DARK_GREY,
    FBR_LOGO_PATH,
    GREY_HEADER,
    GREY_LIGHT,
    GREY_LINE,
    MAX_BOTTOM_GAP,
    MIN_BOTTOM_GAP,
    QRCodeFlowable,
    QR_SIZE,
    WHITE,
    _BottomSpacer,
    _amount,
    _company_logo_flowable,
    _compact_kg,
    _created_by_name,
    _dec,
    _display_uom,
    _esc,
    _fbr_logo,
    _man_conversion_note,
    _man_uom_cell,
    _money,
    _num,
    _post_fee_amount,
    build_footer_flowables,
    fbr_number_for_print,
    format_strn,
)
from . import pdf_template1, pdf_template2

# Whitelist of accepted template ids; kept in sync with
# Company.InvoiceTemplate.choices and used by server-side validation.
TEMPLATE_CHOICES = frozenset(
    choice[0] for choice in Company.InvoiceTemplate.choices
)


def get_invoice_template(company):
    """The ONE resolver: which PDF layout this company's invoices use.

    Unknown or missing values fall back to Template 1, so a company that has
    never seen the setting (or a stale row written before the migration)
    keeps printing exactly as before.
    """
    value = str(getattr(company, "invoice_template", "") or "").strip()
    return value if value in TEMPLATE_CHOICES else "template_1"


def build_invoice_pdf(invoice, company):
    """Render one invoice PDF using the company's chosen template.

    `show` (field visibility) is computed once from the registry + company
    overrides; templates only consume it. Display-only: this never changes
    stored data or FBR payloads.
    """
    show = resolve_visibility(company)
    if get_invoice_template(company) == "template_2":
        return pdf_template2.build_invoice_pdf(invoice, company, show)
    return pdf_template1.build_invoice_pdf(invoice, company, show)
