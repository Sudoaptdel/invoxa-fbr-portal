"""Invoice PDF Template 2 — the minimalist AHMAD-7 layout.

Replicates Reference/AHMAD-7.pdf exactly: A4 portrait, white background, no
filled headers, dark navy/near-black text (#111827), muted grey secondary
text (#374151), thin light-grey 0.5pt borders (#E5E7EB), and the Figtree
sans-serif family bundled locally under static/fonts/figtree (no CDN, so PDF
rendering works offline). Font sizes, positions and border geometry were
extracted from the reference with pdfplumber (see docs/reference/).

Shares everything semantic with Template 1: the same context (invoice,
company), the same number/text helpers, QR generator, footer component and
the same field-visibility dict resolved from invoices.fields. Elements are
REMOVED (never hidden with CSS-style tricks) so the layout closes up: table
columns drop out entirely and the remaining columns re-share the full width
proportionally to the reference widths.
"""

import io
from decimal import InvalidOperation

from django.conf import settings
from reportlab.lib import colors
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont as RLTTFont
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .models import POST_FEE_LABEL
from .pdf_common import (
    QRCodeFlowable,
    _BottomSpacer,
    _amount,
    _company_logo_flowable,
    _created_by_name,
    _dec,
    _display_uom,
    _esc,
    _fbr_logo,
    _man_conversion_note,
    _post_fee_amount,
    build_footer_flowables,
    fbr_number_for_print,
    format_strn,
)
from .words import amount_in_words

# Palette extracted from AHMAD-7.pdf (pdfplumber non_stroking_color values).
INK = colors.HexColor("#111827")  # (0.0667, 0.0941, 0.1529) near-black navy
MUTED = colors.HexColor("#374151")  # address line grey
BORDER = colors.HexColor("#E5E7EB")  # thin table borders
PURE_BLACK = colors.HexColor("#000000")  # HS code + description text

# Geometry extracted from the reference (pt): content spans x=27..568.5.
MARGIN_PT = 27
QR_SIDE = 26.5 * mm  # QR block in the sample is ~75pt square.

_FONT_DIR = settings.BASE_DIR / "static" / "fonts" / "figtree"


def _register_figtree():
    """Bundle Figtree locally; fall back to Helvetica if a file is missing so
    a font problem can never crash the PDF (mirrors the logo policy)."""
    try:
        pdfmetrics.registerFont(
            RLTTFont("Figtree", str(_FONT_DIR / "Figtree-Regular.ttf"))
        )
        pdfmetrics.registerFont(
            RLTTFont("Figtree-Semi", str(_FONT_DIR / "Figtree-SemiBold.ttf"))
        )
        return "Figtree", "Figtree-Semi"
    except Exception:
        return "Helvetica", "Helvetica-Bold"


FIGTREE, FIGTREE_SEMI = _register_figtree()

# Sizes measured from the reference: 12.75pt company name, 9pt body,
# 7.5pt description, 13.5pt line grid.
TITLE_SIZE = 12.75
BODY_SIZE = 9
DESC_SIZE = 7.5
LEADING = 13.5

# Reference column widths in pt (sum = 541.5 = full content width). Units,
# UoM and % are a few pt wider than the raw reference: the portal's 2-decimal
# display rule ("31,620.00") needs the room, and the space comes out of the
# Description column so the table still fills exactly 100% of the width.
BASE_COLUMNS = [
    # key, header lines (None = built by the group logic), width, alignment
    ("description", "Description", 120.7, "LEFT"),
    ("units", "Units", 62.0, "RIGHT"),
    ("uom", "UoM", 44.0, "LEFT"),
    ("rate", "Rate", 61.9, "RIGHT"),
    ("discount", "Discount", 60.0, "RIGHT"),
    ("value_excl_tax", "Value<br/>Excluding<br/>Sales Tax", 72.9, "RIGHT"),
    ("st_percent", "%", 34.0, "CENTER"),
    ("st_value", "Value", 68.0, "RIGHT"),
    ("further_tax", "Further Tax", 60.0, "RIGHT"),
    ("extra_tax", "Extra Tax", 60.0, "RIGHT"),
    ("value_incl_tax", "Value<br/>including<br/>Sales Tax", 78.0, "RIGHT"),
]

# Optional money columns render in Template 2 ONLY when the invoice actually
# carries a non-zero value for them (task A4) — and only when enabled.
CONDITIONAL_KEYS = ("discount", "further_tax", "extra_tax")


def _styles():
    base = getSampleStyleSheet()["Normal"]

    def make(name, size, font, color, align=0, leading=LEADING):
        return ParagraphStyle(
            name,
            parent=base,
            fontSize=size,
            leading=leading,
            textColor=color,
            fontName=font,
            alignment=align,
        )

    return {
        "company_name": make("company_name", TITLE_SIZE, FIGTREE_SEMI, INK),
        "muted": make("muted", BODY_SIZE, FIGTREE, MUTED),
        "body": make("body", BODY_SIZE, FIGTREE, INK),
        "body_semi": make("body_semi", BODY_SIZE, FIGTREE_SEMI, INK),
        "label_semi": make("label_semi", BODY_SIZE, FIGTREE_SEMI, INK),
        "th": make("th", BODY_SIZE, FIGTREE_SEMI, INK),
        "th_right": make("th_right", BODY_SIZE, FIGTREE_SEMI, INK, align=2),
        "th_center": make("th_center", BODY_SIZE, FIGTREE_SEMI, INK, align=1),
        "hs": make("hs", BODY_SIZE, FIGTREE_SEMI, PURE_BLACK),
        "desc": make("desc", DESC_SIZE, FIGTREE, PURE_BLACK, leading=11.3),
        "cell": make("cell", BODY_SIZE, FIGTREE, INK),
        "cell_right": make("cell_right", BODY_SIZE, FIGTREE, INK, align=2),
        "cell_center": make("cell_center", BODY_SIZE, FIGTREE, INK, align=1),
        "cell_note": make("cell_note", 7, FIGTREE, MUTED, leading=9),
        "total": make("total", BODY_SIZE, FIGTREE_SEMI, INK),
        "total_right": make("total_right", BODY_SIZE, FIGTREE_SEMI, INK, align=2),
        "words": make("words", BODY_SIZE, FIGTREE, INK),
    }


def _kv(label, value, styles):
    """'FBR Invoice ID: xxx' — bold label, regular value, one Paragraph."""
    return Paragraph(
        f'<font name="{FIGTREE_SEMI}">{label}</font> {_esc(value)}',
        styles["body"],
    )


def _visible_columns(invoice, show):
    """Compute the Template 2 grid once: whole columns are dropped when their
    field is off, and the optional money columns appear only when the invoice
    has a non-zero value AND the field is enabled. The Sales Tax group needs
    at least one visible sub-column to exist at all."""
    items = list(invoice.items.all())
    has_value = {
        "discount": any(_dec(i.discount) != 0 for i in items),
        "further_tax": any(_dec(i.further_tax) != 0 for i in items),
        "extra_tax": any(_dec(i.extra_tax) != 0 for i in items),
    }
    columns = []
    for key, header, width, align in BASE_COLUMNS:
        if not show.get(key, True):
            continue
        if key in CONDITIONAL_KEYS and not has_value[key]:
            continue
        columns.append({"key": key, "header": header, "width": width, "align": align})
    return columns


def _build_items_table(invoice, columns, show, styles, doc_width):
    """Bordered grid with the two-row header, grouped 'Sales Tax' span and
    the bold Total row. All spans/colspans are computed from the FINAL
    visible column list, so any combination closes cleanly."""
    keys = [c["key"] for c in columns]
    st_pct = "st_percent" in keys
    st_val = "st_value" in keys
    grouped = st_pct and st_val  # only a 2-sub-column group needs row 2

    header_row1, header_row2 = [], []
    spans = []
    for index, col in enumerate(columns):
        key = col["key"]
        if key == "st_percent" and grouped:
            header_row1.append(Paragraph("Sales Tax", styles["th_center"]))
            header_row2.append("")
            spans.append(("SPAN", (index, 0), (index + 1, 0)))  # colspan = 2
            continue
        if key == "st_value" and grouped:
            header_row1.append("")  # consumed by the group span above
            header_row2.append(Paragraph(col["header"], styles["th_right"]))
            continue
        header_row1.append(
            Paragraph(
                col["header"],
                styles["th_right" if col["align"] == "RIGHT" and key != "uom" else "th"]
                if col["align"] != "CENTER" else styles["th_center"],
            )
        )
        if grouped:
            header_row2.append("")
            spans.append(("SPAN", (index, 0), (index, 1)))

    rows = [header_row1] + ([header_row2] if grouped else [])

    total_units = _dec("0.00")
    total_excl = _dec("0.00")
    total_st = _dec("0.00")
    total_pct_display = None  # single tax rate -> print "18%" style once
    total_further = _dec("0.00")
    total_extra = _dec("0.00")
    total_discount = _dec("0.00")
    total_incl = _dec("0.00")

    for item in invoice.items.all():
        if item.is_converted_line:
            uom_paragraphs = [Paragraph("kg", styles["cell"])]
            if show.get("kg_note", True):
                uom_paragraphs.append(
                    Paragraph(_esc(_man_conversion_note(item)), styles["cell_note"])
                )
            qty_value = item.quantity_in_kg
        else:
            uom_paragraphs = [
                Paragraph(_esc(_display_uom(item.uom, item.quantity)), styles["cell"])
            ]
            qty_value = item.quantity

        try:
            percent_cell = f"{_dec(item.rate):,.0f}%"
            rate_is_numeric = True
        except InvalidOperation:
            percent_cell = str(item.rate)  # e.g. the "Exempt" marker
            rate_is_numeric = False

        desc_paragraphs = []
        if show.get("hs_code", True):
            desc_paragraphs.append(
                Paragraph(f"HS Code: {_esc(item.hs_code)}", styles["hs"])
            )
        desc_paragraphs.append(
            Paragraph(_esc(item.product_description), styles["desc"])
        )

        cells_by_key = {
            "description": desc_paragraphs,
            "units": Paragraph(_amount(qty_value), styles["cell_right"]),
            "uom": uom_paragraphs,
            "rate": Paragraph(_amount(item.unit_price), styles["cell_right"]),
            "discount": Paragraph(_amount(item.discount), styles["cell_right"]),
            "value_excl_tax": Paragraph(
                _amount(item.value_sales_excluding_tax), styles["cell_right"]
            ),
            "st_percent": Paragraph(percent_cell, styles["cell_center"]),
            "st_value": Paragraph(_amount(item.sales_tax), styles["cell_right"]),
            "further_tax": Paragraph(_amount(item.further_tax), styles["cell_right"]),
            "extra_tax": Paragraph(_amount(item.extra_tax), styles["cell_right"]),
            "value_incl_tax": Paragraph(_amount(item.total_values), styles["cell_right"]),
        }
        rows.append([cells_by_key[c["key"]] for c in columns])

        total_units += _dec(qty_value)
        total_excl += _dec(item.value_sales_excluding_tax)
        total_st += _dec(item.sales_tax)
        total_further += _dec(item.further_tax)
        total_extra += _dec(item.extra_tax)
        total_discount += _dec(item.discount)
        total_incl += _dec(item.total_values)
        if rate_is_numeric:
            value = _dec(item.rate)
            if total_pct_display is None:
                total_pct_display = value
            elif total_pct_display != value:
                total_pct_display = None  # mixed rates: no summary percent

    # Total row: bold, each total under its own column; label spans the
    # columns before the first total when those are empty.
    total_cells = {"description": Paragraph("Total", styles["total"])}
    if "units" in keys:
        total_cells["units"] = Paragraph(_amount(total_units), styles["total_right"])
    if "value_excl_tax" in keys:
        total_cells["value_excl_tax"] = Paragraph(
            _amount(total_excl), styles["total_right"]
        )
    if "st_percent" in keys:
        # The reference leaves the % cell of the Total row empty.
        total_cells["st_percent"] = ""
    if "st_value" in keys:
        total_cells["st_value"] = Paragraph(_amount(total_st), styles["total_right"])
    if "further_tax" in keys:
        total_cells["further_tax"] = Paragraph(
            _amount(total_further), styles["total_right"]
        )
    if "extra_tax" in keys:
        total_cells["extra_tax"] = Paragraph(
            _amount(total_extra), styles["total_right"]
        )
    if "discount" in keys:
        total_cells["discount"] = Paragraph(
            _amount(total_discount), styles["total_right"]
        )
    if "value_incl_tax" in keys:
        total_cells["value_incl_tax"] = Paragraph(
            _amount(total_incl), styles["total_right"]
        )
    rows.append(
        [total_cells.get(c["key"], "") for c in columns]
    )

    # Post Fee rows (if any) are appended by the caller; totals here are the
    # plain per-column sums printed in the bold Total row.
    return rows, spans, grouped, {
        "units": total_units,
        "value_excl_tax": total_excl,
        "st_value": total_st,
        "further_tax": total_further,
        "extra_tax": total_extra,
        "discount": total_discount,
        "value_incl_tax": total_incl,
    }


def build_invoice_pdf(invoice, company, show):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        title=f"Invoxa — Invoice {invoice.invoice_ref_no}",
        topMargin=42,
        bottomMargin=10 * mm,
        leftMargin=MARGIN_PT,
        rightMargin=27.5,
        pageCompression=0,  # keep text extractable for verification tools.
    )
    styles = _styles()
    story = []

    # ---- 1. HEADER: company block left, QR + FBR logo right (top-aligned).
    seller_lines = [Paragraph(_esc(company.legal_name), styles["company_name"])]
    spacer_after_name = Spacer(1, 7)
    if show.get("company_address", True) and company.address:
        seller_lines.append(Paragraph(_esc(company.address), styles["muted"]))
    owner_email = getattr(getattr(company, "owner", None), "email", "") or ""
    if show.get("company_email", True) and owner_email:
        seller_lines.append(_kv("E-mail:", owner_email, styles))
    if show.get("company_ntn", True):
        seller_lines.append(_kv("NTN / CNIC:", company.ntn, styles))
    seller_strn = getattr(company, "strn", None)
    if seller_strn and show.get("company_strn", True):
        seller_lines.append(_kv("STRN:", format_strn(seller_strn), styles))
    seller_block = [seller_lines[0], spacer_after_name, *seller_lines[1:]]

    fbr_no = fbr_number_for_print(invoice)
    right_block = None
    right_width = 0
    if fbr_no and (show.get("fbr_qr", True) or show.get("fbr_logo", True)):
        # QR ~26.5mm square with the FBR DI logo immediately to its right,
        # both top-aligned — exactly as measured in the sample. Either half
        # can be toggled off; what remains keeps its position at the right.
        qr_gap = 3 * mm
        cells, widths = [], []
        if show.get("fbr_qr", True):
            cells.append(QRCodeFlowable(fbr_no, size=QR_SIDE))
            widths.append(QR_SIDE)
        if show.get("fbr_logo", True):
            if cells:
                cells.append("")
                widths.append(qr_gap)
            cells.append(_fbr_logo(height=QR_SIDE))
            widths.append(QR_SIDE)  # logo box is ~QR size in the sample
        right_block = Table([cells], colWidths=widths)
        right_block.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
        right_width = sum(widths)
    company_logo = (
        _company_logo_flowable(company, max_size=60)
        if show.get("company_logo", True)
        else None
    )

    header_cells, header_widths = [], []
    if company_logo is not None:
        header_cells.append([company_logo])
        header_widths.append(company_logo.drawWidth + 4)
        header_cells.append("")
        header_widths.append(6)
    seller_width = doc.width - right_width - sum(header_widths)
    header_cells.append(seller_block)
    header_widths.append(seller_width)
    if right_block is not None:
        header_cells.append(right_block)
        header_widths.append(right_width)
    header_table = Table([header_cells], colWidths=header_widths)
    header_table.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(header_table)
    story.append(Spacer(1, 30))

    # ---- 2. BUYER / REFERENCE box: 2 columns 50/50, header row + body row.
    buyer_lines = [Paragraph(_esc(invoice.buyer_business_name), styles["body"])]
    if show.get("buyer_address", True) and invoice.buyer_address:
        buyer_lines.append(Paragraph(_esc(invoice.buyer_address), styles["body"]))
    if show.get("buyer_ntn_cnic", True):
        buyer_lines.append(_kv("NTN / CNIC #", invoice.buyer_ntn_cnic, styles))
    if invoice.buyer_strn and show.get("buyer_strn", True):
        buyer_lines.append(_kv("STRN:", format_strn(invoice.buyer_strn), styles))

    reference_lines = []
    if show.get("invoice_number", True):
        reference_lines.append(
            _kv("Invoice #:", invoice.invoice_ref_no or "—", styles)
        )
    if show.get("invoice_date", True):
        reference_lines.append(
            _kv("Invoice Date:", invoice.invoice_date.strftime("%Y-%m-%d"), styles)
        )
    if show.get("fbr_invoice_id", True):
        reference_lines.append(_kv("FBR Invoice ID:", fbr_no or "—", styles))
    created_by = _created_by_name(invoice, company) if show.get("created_by", True) else ""
    if created_by:
        reference_lines.append(_kv("Created by:", created_by, styles))

    half = doc.width / 2.0
    party_padding = 8
    party_table = Table(
        [
            [
                Paragraph("Buyer", styles["body_semi"]),
                Paragraph("Reference", styles["body_semi"]),
            ],
            [buyer_lines, reference_lines],
        ],
        colWidths=[half, half],
        rowHeights=[29, None],
    )
    party_table.setStyle(
        TableStyle(
            [
                ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("LEFTPADDING", (0, 0), (-1, -1), party_padding + 8),
                ("RIGHTPADDING", (0, 0), (-1, -1), party_padding),
                ("TOPPADDING", (0, 0), (-1, 0), 11),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 7),
                ("TOPPADDING", (0, 1), (-1, 1), 11),
                ("BOTTOMPADDING", (0, 1), (-1, 1), 11),
            ]
        )
    )
    story.append(party_table)
    story.append(Spacer(1, 12))

    # ---- 3. ITEMS TABLE (grid, grouped Sales Tax header, Total row).
    columns = _visible_columns(invoice, show)
    rows, spans, grouped, totals = _build_items_table(
        invoice, columns, show, styles, doc.width
    )

    # Post Fee: one extra line in the totals area (the table's last rows),
    # included in the final total — same behaviour as Template 1, existing
    # stored totals and the FBR payload never include the fee.
    post_fee = _post_fee_amount(invoice, company) if show.get("post_fee", False) else _dec("0.00")
    last_key = columns[-1]["key"] if columns else None
    if post_fee > 0 and last_key == "value_incl_tax":
        # Labels go in BEFORE the Table is constructed — ReportLab copies the
        # row data at init, so mutating rows afterwards would be ignored.
        fee_row = [""] * len(columns)
        fee_row[0] = Paragraph(POST_FEE_LABEL, styles["cell"])
        fee_row[-1] = Paragraph(_amount(post_fee), styles["cell_right"])
        rows.append(fee_row)
        fee_row_index = len(rows) - 1
        grand_row = [""] * len(columns)
        grand_row[0] = Paragraph("Total including Post Fee", styles["total"])
        grand_row[-1] = Paragraph(
            _amount(totals["value_incl_tax"] + post_fee), styles["total_right"]
        )
        rows.append(grand_row)
        grand_row_index = len(rows) - 1
    else:
        fee_row_index = grand_row_index = None

    weights = [c["width"] for c in columns]
    total_weight = sum(weights)
    widths = [w / total_weight * doc.width for w in weights]
    header_rows = 2 if grouped else 1
    items_table = Table(rows, colWidths=widths, repeatRows=header_rows)
    align_commands = []
    for index, col in enumerate(columns):
        if col["align"] == "RIGHT":
            align_commands.append(("ALIGN", (index, header_rows), (index, -1), "RIGHT"))
        elif col["align"] == "CENTER":
            align_commands.append(("ALIGN", (index, header_rows), (index, -1), "CENTER"))
    style_commands = [
        ("GRID", (0, 0), (-1, -1), 0.5, BORDER),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("LEFTPADDING", (0, 0), (-1, -1), party_padding),
        ("RIGHTPADDING", (0, 0), (-1, -1), party_padding),
        ("TOPPADDING", (0, 0), (-1, -1), 6),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 6),
        # Header rows sit vertically centred in their 26.5pt reference rows.
        ("VALIGN", (0, 0), (-1, header_rows - 1), "MIDDLE"),
        ("TOPPADDING", (0, 0), (-1, header_rows - 1), 4),
        ("BOTTOMPADDING", (0, 0), (-1, header_rows - 1), 4),
        # The bold Total row (and the fee rows below it) close the grid.
    ] + spans + align_commands
    if fee_row_index is not None:
        style_commands += [
            ("SPAN", (0, fee_row_index), (-2, fee_row_index)),
            ("ALIGN", (0, fee_row_index), (-2, fee_row_index), "RIGHT"),
            ("SPAN", (0, grand_row_index), (-2, grand_row_index)),
            ("ALIGN", (0, grand_row_index), (-2, grand_row_index), "RIGHT"),
        ]
    items_table.setStyle(TableStyle(style_commands))
    story.append(items_table)
    story.append(Spacer(1, 15.6))

    # ---- 4. AMOUNT IN WORDS (bold label, existing words function).
    if show.get("amount_in_words", True):
        printed_total = invoice.grand_total + post_fee
        story.append(
            Paragraph(
                f'<font name="{FIGTREE_SEMI}">Amount in Words:</font> '
                f"{amount_in_words(_dec(printed_total))}",
                styles["words"],
            )
        )

    # ---- 5. FOOTER: the exact same footer component as the current invoices,
    # bottom-anchored the same way (the sample's own signature/note lines are
    # deliberately NOT copied — the portal footer wins).
    tail = build_footer_flowables(show)
    story.append(_BottomSpacer(tail))
    story.append(KeepTogether(tail))

    doc.build(story)
    return buffer.getvalue()
