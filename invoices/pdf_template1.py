"""Invoice PDF Template 1 — the classic portal layout (unchanged design).

This is the layout the portal has always printed, moved out of invoices/pdf.py
so the Invoice Settings page can offer it side by side with Template 2. With
every field at its registry default the output is visually identical to the
pre-feature PDF; the `show` dict (resolved once in the view/dispatcher from
invoices.fields) only ever REMOVES elements, and the surrounding structure
closes up: hidden table columns are dropped from the grid and the remaining
columns re-share the full width proportionally to their original weights.
"""

import io
from decimal import InvalidOperation

from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.platypus import (
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    Table,
    TableStyle,
)

from .pdf_common import (
    BLACK,
    DARK_GREY,
    GREY_HEADER,
    GREY_LINE,
    QRCodeFlowable,
    _BottomSpacer,
    _amount,
    _company_logo_flowable,
    _created_by_name,
    _dec,
    _display_uom,
    _esc,
    _fbr_logo,
    _man_uom_cell,
    _post_fee_amount,
    build_footer_flowables,
    fbr_number_for_print,
    format_strn,
)
from .models import POST_FEE_LABEL

# (registry key | None, header label, width weight, body alignment).
# None keys are structural and always render. Weights are the ORIGINAL
# column weights so a full table matches the historical layout exactly and a
# table with dropped columns keeps the old proportions for what remains.
TEMPLATE1_COLUMNS = [
    ("sr", "Sr#", 5, "CENTER"),
    ("hs_code", "HS code", 11, "LEFT"),
    ("description", "Description", 18, "LEFT"),
    ("uom", "UOM", 9, "LEFT"),
    ("units", "Qty", 8, "RIGHT"),
    ("rate", "Price/unit", 11, "RIGHT"),
    ("discount", "Disc (PKR)", 10, "RIGHT"),
    ("value_excl_tax", "Value excl. ST", 13, "RIGHT"),
    ("st_percent", "ST rate", 8, "RIGHT"),
    ("st_value", "ST amount", 11, "RIGHT"),
    ("further_tax", "Further Tax", 11, "RIGHT"),
    ("value_incl_tax", "Value incl. ST", 13, "RIGHT"),
]

# Structural columns that always render (no registry key, never hidden).
ALWAYS_VISIBLE = {"sr", "description"}


def _visible_columns(show):
    return [
        c
        for c in TEMPLATE1_COLUMNS
        if c[0] in ALWAYS_VISIBLE or show.get(c[0], True)
    ]


def build_invoice_pdf(invoice, company, show):
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=A4,
        title=f"Invoxa — Invoice {invoice.invoice_ref_no}",
        topMargin=10 * mm,
        bottomMargin=10 * mm,
        leftMargin=12 * mm,
        rightMargin=12 * mm,
        pageCompression=0,  # keep text extractable for verification tools.
    )
    styles = getSampleStyleSheet()

    # Define paragraph styles
    title_style = ParagraphStyle(
        "title",
        parent=styles["Normal"],
        fontSize=16,
        leading=20,
        textColor=BLACK,
        alignment=1,  # center
        fontName="Helvetica-Bold",
        spaceAfter=6,
    )
    header_label = ParagraphStyle(
        "header_label",
        parent=styles["Normal"],
        fontSize=8,
        leading=8,
        textColor=DARK_GREY,
        fontName="Helvetica-Bold",
    )
    header_value = ParagraphStyle(
        "header_value",
        parent=styles["Normal"],
        fontSize=9,
        leading=9,
        textColor=BLACK,
        fontName="Helvetica",
    )
    section_header = ParagraphStyle(
        "section_header",
        parent=styles["Normal"],
        fontSize=9,
        leading=11,
        textColor=BLACK,
        fontName="Helvetica-Bold",
    )
    seller_buyer_value = ParagraphStyle(
        "seller_buyer_value",
        parent=styles["Normal"],
        fontSize=8,
        leading=10,
        textColor=BLACK,
        fontName="Helvetica",
    )
    seller_buyer_value_bold = ParagraphStyle(
        "seller_buyer_value_bold",
        parent=seller_buyer_value,
        fontName="Helvetica-Bold",
    )
    table_header_style = ParagraphStyle(
        "table_header",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=10,
        textColor=BLACK,
        fontName="Helvetica-Bold",
    )
    table_cell_style = ParagraphStyle(
        "table_cell",
        parent=styles["Normal"],
        fontSize=7.5,
        leading=10,
        textColor=BLACK,
        fontName="Helvetica",
    )
    table_cell_secondary = ParagraphStyle(
        "table_cell_secondary",
        parent=styles["Normal"],
        fontSize=6.5,
        leading=9,
        textColor=DARK_GREY,
        fontName="Helvetica",
    )
    # Muted conversion note printed directly under "kg" in the UoM cell of a
    # man line (e.g. "40 kg"). Same small grey centred style as before; the
    # note is now a single line so it never adds extra row height.
    uom_conversion_note = ParagraphStyle(
        "uom_conversion_note",
        parent=styles["Normal"],
        fontSize=7,
        leading=8,
        textColor=DARK_GREY,
        fontName="Helvetica",
        alignment=1,  # center
    )
    table_cell_right = ParagraphStyle(
        "table_cell_right",
        parent=table_cell_style,
        alignment=2,  # right align
    )
    totals_label = ParagraphStyle(
        "totals_label",
        parent=styles["Normal"],
        fontSize=8,
        leading=11,
        textColor=BLACK,
        fontName="Helvetica-Bold",
        alignment=2,  # right align
    )
    totals_value = ParagraphStyle(
        "totals_value",
        parent=styles["Normal"],
        fontSize=8,
        leading=11,
        textColor=BLACK,
        fontName="Helvetica",
        alignment=2,  # right align
    )
    fbr_heading = ParagraphStyle(
        "fbr_heading",
        parent=styles["Normal"],
        fontSize=9,
        leading=12,
        textColor=BLACK,
        fontName="Helvetica-Bold",
        alignment=1,  # center
    )
    fbr_invoice_no = ParagraphStyle(
        "fbr_invoice_no",
        parent=styles["Normal"],
        fontSize=8,
        leading=11,
        textColor=BLACK,
        fontName="Helvetica-Bold",
        alignment=1,  # center
    )
    fbr_text = ParagraphStyle(
        "fbr_text",
        parent=styles["Normal"],
        fontSize=7,
        leading=10,
        textColor=DARK_GREY,
        alignment=1,  # center
    )

    story = []

    # 1. HEADER: company logo on the left (when usable and enabled) and the
    # invoice date / ref no as a compact block aligned to the right edge.
    # Without a usable logo the same right-aligned block renders alone — no
    # placeholder. Hidden detail lines are not emitted at all, so the block
    # simply holds fewer rows.
    date_ref_widths = [29 * mm, 28 * mm]
    date_ref_rows = []
    if show.get("invoice_date", True):
        date_ref_rows.append(
            [
                Paragraph("Invoice Date :", header_label),
                Paragraph(
                    _esc(invoice.invoice_date.strftime('%d %b %Y')),
                    header_value,
                ),
            ]
        )
    if show.get("invoice_number", True):
        date_ref_rows.append(
            [
                Paragraph("Invoice Ref No :", header_label),
                Paragraph(_esc(invoice.invoice_ref_no) or '—', header_value),
            ]
        )
    # Optional third row: the workstation label, wrapped by the Paragraph
    # itself so long names never break the header layout.
    created_by = _created_by_name(invoice, company) if show.get("created_by", True) else ""
    if created_by:
        date_ref_rows.append(
            [
                Paragraph("Created by :", header_label),
                Paragraph(_esc(created_by), header_value),
            ]
        )
    date_ref_block = Table(
        date_ref_rows,
        colWidths=date_ref_widths,
    )
    date_ref_block.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (0, -1), "LEFT"),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("BOX", (0, 0), (-1, -1), 0.5, BLACK),
                ("BOTTOMBORDER", (1, 0), (1, -1), 0.5, BLACK),
                ("TOPPADDING", (0, 0), (-1, -1), 1 * mm),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1 * mm),
                ("LEFTPADDING", (0, 0), (-1, -1), 2 * mm),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2 * mm),
            ]
        )
    )
    date_ref_width = sum(date_ref_widths)
    company_logo = (
        _company_logo_flowable(company, max_size=75)
        if show.get("company_logo", True)
        else None
    )
    if company_logo is not None:
        logo_col_width = company_logo.drawWidth + 4 * mm
        header_table = Table(
            [[company_logo, "", date_ref_block]],
            colWidths=[
                logo_col_width,
                doc.width - logo_col_width - date_ref_width,
                date_ref_width,
            ],
        )
        header_table.setStyle(
            TableStyle(
                [
                    ("ALIGN", (0, 0), (0, 0), "LEFT"),
                    ("ALIGN", (2, 0), (2, 0), "RIGHT"),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
    else:
        header_table = Table(
            [["", date_ref_block]],
            colWidths=[doc.width - date_ref_width, date_ref_width],
        )
        header_table.setStyle(
            TableStyle(
                [
                    ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("TOPPADDING", (0, 0), (-1, -1), 0),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                    ("LEFTPADDING", (0, 0), (-1, -1), 0),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ]
            )
        )
    story.append(header_table)
    story.append(Spacer(1, 3 * mm))

    # 2. TITLE: Centered "SALE TAX INVOICE" in plain black text
    story.append(Paragraph("SALE TAX INVOICE", title_style))
    story.append(Spacer(1, 4 * mm))

    # 3. SELLER / BUYER: Grey header bars with black text below. Disabled
    # lines are never appended, so the remaining lines close up naturally.
    seller_data = [[Paragraph("SELLER", section_header)]]
    seller_data.append([Paragraph(_esc(company.legal_name), seller_buyer_value_bold)])
    if show.get("company_address", True):
        seller_data.append(
            [Paragraph(f"<b>Address:</b> {_esc(company.address)}", seller_buyer_value)]
        )
    if show.get("company_ntn", True):
        seller_data.append(
            [Paragraph(f"<b>NTN/CNIC:</b> {_esc(company.ntn)}", seller_buyer_value)]
        )
    seller_strn = getattr(company, "strn", None)
    if seller_strn and show.get("company_strn", True):
        seller_data.append(
            [
                Paragraph(
                    f"<b>STRN:</b> {_esc(format_strn(seller_strn))}", seller_buyer_value
                )
            ]
        )
    if show.get("company_province", True):
        seller_data.append(
            [Paragraph(f"<b>Province:</b> {_esc(company.province)}", seller_buyer_value)]
        )

    buyer_data = [[Paragraph("BUYER", section_header)]]
    buyer_data.append(
        [Paragraph(_esc(invoice.buyer_business_name), seller_buyer_value_bold)]
    )
    if show.get("buyer_address", True):
        buyer_data.append(
            [
                Paragraph(
                    f"<b>Address:</b> {_esc(invoice.buyer_address)}", seller_buyer_value
                )
            ]
        )
    if show.get("buyer_ntn_cnic", True):
        buyer_data.append(
            [
                Paragraph(
                    f"<b>NTN/CNIC:</b> {_esc(invoice.buyer_ntn_cnic)}", seller_buyer_value
                )
            ]
        )
    if show.get("buyer_province", True):
        buyer_data.append(
            [
                Paragraph(
                    f"<b>Province:</b> {_esc(invoice.buyer_province)}",
                    seller_buyer_value,
                )
            ]
        )
    if invoice.buyer_strn and show.get("buyer_strn", True):
        buyer_data.append(
            [
                Paragraph(
                    f"<b>STRN:</b> {_esc(format_strn(invoice.buyer_strn))}",
                    seller_buyer_value,
                )
            ]
        )

    gap = 4 * mm
    panel_width = (doc.width - gap) / 2

    seller_table = Table(seller_data, colWidths=[panel_width - 2 * mm])
    seller_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), GREY_HEADER),
                ("TOPPADDING", (0, 0), (-1, 0), 3),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 3),
                ("LEFTPADDING", (0, 0), (-1, 0), 4),
                ("RIGHTPADDING", (0, 0), (-1, 0), 4),
                ("TOPPADDING", (0, 1), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 1), (-1, -1), 2),
                ("LEFTPADDING", (0, 1), (-1, -1), 3),
                ("RIGHTPADDING", (0, 1), (-1, -1), 3),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )

    buyer_table = Table(buyer_data, colWidths=[panel_width - 2 * mm])
    buyer_table.setStyle(
        TableStyle(
            [
                ("BACKGROUND", (0, 0), (-1, 0), GREY_HEADER),
                ("TOPPADDING", (0, 0), (-1, 0), 3),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 3),
                ("LEFTPADDING", (0, 0), (-1, 0), 4),
                ("RIGHTPADDING", (0, 0), (-1, 0), 4),
                ("TOPPADDING", (0, 1), (-1, -1), 2),
                ("BOTTOMPADDING", (0, 1), (-1, -1), 2),
                ("LEFTPADDING", (0, 1), (-1, -1), 3),
                ("RIGHTPADDING", (0, 1), (-1, -1), 3),
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ]
        )
    )

    parties = Table(
        [[seller_table, buyer_table]],
        colWidths=[panel_width, panel_width],
    )
    parties.setStyle(
        TableStyle(
            [
                ("VALIGN", (0, 0), (-1, -1), "TOP"),
                ("TOPPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ]
        )
    )
    story.append(parties)
    story.append(Spacer(1, 4 * mm))

    # 4. LINE ITEMS TABLE with grey header and black grid. Hidden fields drop
    # their whole column (header + cells + width share); the remaining columns
    # re-divide the FULL table width proportionally to their original weights,
    # so borders and alignment stay intact with no empty gap left behind.
    columns = _visible_columns(show)
    rows = [[Paragraph(header, table_header_style) for _, header, _, _ in columns]]
    total_discount = _dec("0.00")
    total_further_tax = _dec("0.00")
    for index, item in enumerate(invoice.items.all(), start=1):
        try:
            rate_cell = f"{_dec(item.rate):,.2f}%"
        except InvalidOperation:
            rate_cell = str(item.rate)
        total_discount += item.discount
        # Older invoices may carry no further-tax value; render it as 0.00.
        total_further_tax += _dec(item.further_tax)

        # Man lines print in kg: the Units column shows the kg quantity at
        # the same two-decimal format as every other number, and the UoM
        # cell carries the muted exact-kg note (up to 4 places) where the
        # precision stays visible. Everything else — the per-man Rate, the
        # value, tax — stays the entered amounts.
        if item.is_converted_line:
            if show.get("kg_note", True):
                uom_cell = _man_uom_cell(item, uom_conversion_note, table_cell_style)
            else:
                uom_cell = Paragraph("kg", table_cell_style)
            qty_cell = Paragraph(_amount(item.quantity_in_kg), table_cell_right)
        else:
            uom_cell = Paragraph(
                _esc(_display_uom(item.uom, item.quantity)), table_cell_style
            )
            qty_cell = Paragraph(_amount(item.quantity), table_cell_right)

        if show.get("sale_type", True):
            description_cell = [
                Paragraph(_esc(item.product_description), table_cell_style),
                Paragraph(
                    _esc(item.sale_type) if item.sale_type else "",
                    table_cell_secondary,
                ),
            ]
        else:
            description_cell = Paragraph(_esc(item.product_description), table_cell_style)

        cells_by_key = {
            "sr": Paragraph(str(index), table_cell_style),
            "hs_code": Paragraph(_esc(item.hs_code), table_cell_style),
            "description": description_cell,
            "uom": uom_cell,
            "units": qty_cell,
            "rate": Paragraph(_amount(item.unit_price), table_cell_right),
            "discount": Paragraph(_amount(item.discount), table_cell_right),
            "value_excl_tax": Paragraph(
                _amount(item.value_sales_excluding_tax), table_cell_right
            ),
            "st_percent": Paragraph(rate_cell, table_cell_right),
            "st_value": Paragraph(_amount(item.sales_tax), table_cell_right),
            "further_tax": Paragraph(_amount(item.further_tax), table_cell_right),
            "value_incl_tax": Paragraph(_amount(item.total_values), table_cell_right),
        }
        rows.append([cells_by_key[key] for key, _h, _w, _a in columns])

    weights = [weight for _, _, weight, _ in columns]
    total_weight = sum(weights)
    widths = [w / total_weight * doc.width for w in weights]
    items_table = Table(
        rows,
        colWidths=widths,
    )
    style_commands = [
        ("FONT", (0, 0), (-1, -1), "Helvetica", 7.5),
        ("FONT", (0, 0), (-1, 0), "Helvetica-Bold", 7.5),
        ("TEXTCOLOR", (0, 0), (-1, 0), BLACK),
        ("BACKGROUND", (0, 0), (-1, 0), GREY_HEADER),
        ("GRID", (0, 0), (-1, -1), 0.5, BLACK),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("ALIGN", (0, 0), (0, -1), "CENTER"),
        ("ALIGN", (1, 0), (-1, 0), "CENTER"),
        ("TOPPADDING", (0, 0), (-1, -1), 3),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
    ]
    # Body alignment per visible column — identical to the old blanket
    # (4,1)-(-1,-1) RIGHT command when every column is shown.
    for col_index, (_key, _header, _weight, align) in enumerate(columns):
        if align == "RIGHT":
            style_commands.append(("ALIGN", (col_index, 1), (col_index, -1), "RIGHT"))
    items_table.setStyle(TableStyle(style_commands))
    story.append(items_table)
    story.append(Spacer(1, 3 * mm))

    # 5. TOTALS: Right-aligned text below table. Each line follows its own
    # field toggle; removed lines simply do not exist so the block closes up.
    totals_data = []
    if show.get("value_excl_tax", True):
        totals_data.append(
            [
                Paragraph("Value excl. ST total:", totals_label),
                Paragraph(_amount(invoice.subtotal), totals_value),
            ]
        )
    if show.get("st_value", True):
        totals_data.append(
            [
                Paragraph("Sale tax total:", totals_label),
                Paragraph(_amount(invoice.sales_tax_total), totals_value),
            ]
        )
    if show.get("further_tax", True):
        totals_data.append(
            [
                Paragraph("Further tax total:", totals_label),
                Paragraph(_amount(total_further_tax), totals_value),
            ]
        )
    if show.get("discount", True):
        totals_data.append(
            [
                Paragraph("Total discount:", totals_label),
                Paragraph(_amount(total_discount), totals_value),
            ]
        )
    # Optional PDF-only "Post Fee" line, once per invoice (never per item),
    # added after "Total discount" and rolled into the boxed total below.
    post_fee = _post_fee_amount(invoice, company) if show.get("post_fee", False) else _dec(0)
    if post_fee > 0:
        totals_data.append(
            [
                Paragraph(f"{POST_FEE_LABEL}:", totals_label),
                Paragraph(_amount(post_fee), totals_value),
            ]
        )
    # The grand-total row is boxed as its own narrow table so the border hugs
    # the label and value instead of spanning the full totals width. Its value
    # column matches the totals value column so the right edges stay aligned.
    grand_total_box = Table(
        [
            [
                Paragraph("Total value (PKR):", totals_label),
                # Grand total as printed = stored total + PDF-only post fee.
                Paragraph(_amount(invoice.grand_total + post_fee), totals_value),
            ]
        ],
        colWidths=[34 * mm, 23 * mm],
    )
    grand_total_box.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (0, 0), "RIGHT"),
                ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                ("BOX", (0, 0), (-1, -1), 0.5, BLACK),
                ("TOPPADDING", (0, 0), (-1, -1), 2 * mm),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 2 * mm),
                ("LEFTPADDING", (0, 0), (-1, -1), 2 * mm),
                ("RIGHTPADDING", (0, 0), (-1, -1), 2 * mm),
            ]
        )
    )
    totals_data.append([grand_total_box, ""])
    totals_table = Table(
        totals_data,
        colWidths=[80 * mm, 35 * mm],
    )
    totals_table.setStyle(
        TableStyle(
            [
                ("ALIGN", (0, 0), (0, -1), "RIGHT"),
                ("ALIGN", (1, 0), (1, -1), "RIGHT"),
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("TOPPADDING", (0, 0), (-1, -1), 1),
                ("BOTTOMPADDING", (0, 0), (-1, -1), 1),
                ("LEFTPADDING", (0, 0), (-1, -1), 0),
                ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                # The boxed grand-total row spans both columns and is pushed to
                # the right so its value lines up with the totals above.
                ("SPAN", (0, -1), (-1, -1)),
                ("ALIGN", (0, -1), (-1, -1), "RIGHT"),
            ]
        )
    )
    story.append(totals_table)

    # Sections 6 and 7 are collected into one bottom-anchored unit: the
    # _BottomSpacer appended below soaks up the space left on the page so the
    # FBR block and the footer sit at the bottom, and KeepTogether stops a long
    # invoice from stranding the footer on a page of its own.
    tail = []

    # 6. FBR COMPLIANCE BLOCK in bordered box. Logo and QR are individually
    # toggleable; a hidden element's column is removed entirely so the centre
    # text keeps its full width and the box border stays unbroken.
    fbr_no = fbr_number_for_print(invoice)
    if fbr_no:
        # Side columns (logo left, QR right) are individually toggleable; a
        # hidden side's whole column is removed and the centre text widens to
        # keep the box border and the historical 24 mm inner overflow margin.
        sides = []
        if show.get("fbr_logo", True):
            sides.append(_fbr_logo(height=20 * mm))
        if show.get("fbr_qr", True):
            sides.append(QRCodeFlowable(fbr_no, size=20 * mm))
        side_width = 25 * mm
        used = side_width * len(sides)
        inner_width = doc.width - 26 * mm + (50 * mm - used)
        fbr_inner = Table(
            [
                [Paragraph("FBR DIGITAL INVOICING SYSTEM", fbr_heading)],
                [Paragraph(_esc(fbr_no), fbr_invoice_no)],
                [
                    Paragraph(
                        "Scan the QR with the FBR Tax Asaan app to verify this invoice.",
                        fbr_text,
                    )
                ],
            ],
            colWidths=[inner_width],
        )
        fbr_inner.setStyle(
            TableStyle(
                [
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                    ("LEFTPADDING", (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ]
            )
        )
        fbr_cells = sides[:1] + [fbr_inner] + sides[1:]
        fbr_widths = [side_width] * len(sides[:1]) + [
            doc.width - used
        ] + [side_width] * len(sides[1:])
        fbr_row = Table([fbr_cells], colWidths=fbr_widths)
        fbr_row.setStyle(
            TableStyle(
                [
                    ("BOX", (0, 0), (-1, -1), 1, BLACK),
                    ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                    ("ALIGN", (0, 0), (-1, 0), "CENTER"),
                    ("TOPPADDING", (0, 0), (-1, -1), 4),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 4),
                    ("LEFTPADDING", (0, 0), (-1, -1), 3),
                    ("RIGHTPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        tail.append(fbr_row)
    else:
        tail.append(
            Paragraph(
                "The FBR digital invoice number, logo and QR code will appear here "
                "once this invoice is accepted by FBR.",
                fbr_text,
            )
        )
    tail.append(Spacer(1, 30 * mm))  # spacing after FBR block

    # 7. FOOTER: the shared footer component (same for every template).
    tail.extend(build_footer_flowables(show))

    story.append(_BottomSpacer(tail))
    story.append(KeepTogether(tail))

    doc.build(story)
    return buffer.getvalue()
