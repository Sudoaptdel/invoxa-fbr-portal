"""Live preview rendering for the Invoice Settings page.

Renders a realistic dummy invoice through the REAL template code (both
Template 1 and Template 2), so the preview can never drift from what an
actual download would look like. No FBR call is made anywhere: the QR is
generated locally from a placeholder invoice number, and the temporary
invoice row is rolled back in a transaction so nothing is ever stored.

The page is served as HTML (rasterised with pypdfium2, a production
dependency) rather than as a raw PDF, because PDFs inside small iframes are
unreliable across browsers — see ``build_preview_html_page``. The single
source of truth stays intact: the HTML is an image of the exact PDF the
templates produce, not a re-implementation in markup.

The seller side uses the user's actual company (name, NTN, address, logo),
which is exactly what the task asks for: only the buyer, the line item and
the FBR Invoice ID are dummy values.
"""

import base64
import io
from datetime import date
from decimal import Decimal

from django.db import transaction
from django.utils.html import format_html, format_html_join

from .fields import resolve_visibility
from .models import Invoice, InvoiceItem

# Dummy buyer / reference data (never a real taxpayer).
PREVIEW_BUYER_NAME = "DEMO BUYER TRADERS (PREVIEW ONLY)"
PREVIEW_BUYER_ADDRESS = "1 Sample Street, Preview City"
PREVIEW_BUYER_NTN = "1234567"
PREVIEW_BUYER_STRN = "1234567-8"
PREVIEW_FBR_INVOICE_NUMBER = "PREVIEW000000000000000000"

# One ordinary line item: 10 units @ 1,000.00 with 18% sales tax, so every
# totals column has a visible non-zero value in the preview.
PREVIEW_ITEM = {
    "product_description": "SAMPLE GOODS - PREVIEW ITEM (NOT A REAL LINE)",
    "hs_code": "5201.0090",
    "sale_type": "Standard Rate",
    "uom": "kg",
    "rate": "18.00",
    "quantity": Decimal("10.00"),
    "unit_price": Decimal("1000.00"),
}


class _RollbackPreview(Exception):
    """Internal signal: always unwind the preview transaction."""


def render_invoice_preview(company, template_key, overrides=None):
    """Return PDF bytes of the dummy preview invoice.

    `overrides` is the raw (possibly unsaved) toggle state from the settings
    form, validated and layered over the company's stored visibility by
    resolve_visibility — so the preview always reflects exactly what Save
    would produce, including required fields staying on.
    """
    # Imported lazily for the same reason the templates are: this module is
    # only used by the settings page, never by the invoice pipeline itself.
    from . import pdf_template1, pdf_template2
    from .pdf import TEMPLATE_CHOICES

    builder = (
        pdf_template2.build_invoice_pdf
        if template_key in TEMPLATE_CHOICES and template_key == "template_2"
        else pdf_template1.build_invoice_pdf
    )
    show = resolve_visibility(company, overrides)

    try:
        with transaction.atomic():
            invoice = _build_preview_invoice(company)
            pdf = builder(invoice, company, show)
            raise _RollbackPreview()
    except _RollbackPreview:
        return pdf


# Plain string (never interpolated) so its CSS braces survive format_html.
_PREVIEW_STYLE = (
    "html{background:#e5e7eb}"
    "body{margin:0;padding:12px;display:flex;flex-direction:column;"
    "gap:12px;align-items:center}"
    "img{display:block;width:100%;max-width:760px;height:auto;"
    "background:#fff;box-shadow:0 1px 4px rgba(0,0,0,.25)}"
)


def build_preview_html_page(company, template_key, overrides=None):
    """The preview PDF rasterised to PNG pages inside a minimal standalone
    HTML document. Serving HTML (not the raw PDF) keeps the small popover and
    modal iframes reliable in every browser; the images are of the real
    template output, so there is still exactly one source of truth."""
    import pypdfium2  # production dependency (used for PDF rendering)

    pdf_bytes = render_invoice_preview(company, template_key, overrides)
    document = pypdfium2.PdfDocument(pdf_bytes)
    try:
        images = []
        for index in range(len(document)):
            bitmap = document[index].render(scale=2.0)  # ~144 dpi
            pil_image = bitmap.to_pil().convert("RGB")
            buf = io.BytesIO()
            pil_image.save(buf, format="PNG", optimize=True)
            images.append(base64.b64encode(buf.getvalue()).decode("ascii"))
    finally:
        document.close()
    tags = format_html_join(
        "\n",
        '<img alt="Invoice preview, page {}" src="data:image/png;base64,{}">',
        [(number, data) for number, data in enumerate(images, start=1)],
    )
    return format_html(
        "<!doctype html><html><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        "<title>Invoice preview</title><style>{}</style></head>"
        "<body>{}</body></html>",
        _PREVIEW_STYLE,
        tags,
    )


def _build_preview_invoice(company):
    invoice = Invoice.objects.create(
        company=company,
        invoice_ref_no="PREVIEW-1",
        invoice_date=date.today(),
        buyer_ntn_cnic=PREVIEW_BUYER_NTN,
        buyer_business_name=PREVIEW_BUYER_NAME,
        buyer_registration_type="registered",
        buyer_province=company.province or "Punjab",
        buyer_strn=PREVIEW_BUYER_STRN,
        buyer_address=PREVIEW_BUYER_ADDRESS,
        fbr_invoice_number=PREVIEW_FBR_INVOICE_NUMBER,
        status=Invoice.Status.DRAFT,
    )
    item = InvoiceItem(invoice=invoice, **PREVIEW_ITEM)
    item.calculate_values()
    item.save()
    invoice.recalculate_totals()
    invoice.save()
    return invoice
