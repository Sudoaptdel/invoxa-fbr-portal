"""Date-range submission report PDF.

Companion to reports.py: the PDF consumes the exact same dataset produced
by reports.collect_report_data, so Excel and PDF numbers always match.
Letterhead, palette and number formatting are reused from the invoice
PDF generator (invoices/pdf.py).
"""

import io

from django.utils import timezone
from reportlab.lib.pagesizes import A4, landscape
from reportlab.lib.styles import ParagraphStyle, getSampleStyleSheet
from reportlab.lib.units import mm
from reportlab.pdfgen import canvas as pdf_canvas
from reportlab.platypus import Paragraph, SimpleDocTemplate, Spacer, Table, TableStyle

from .pdf import (
    BLACK,
    DARK_GREY,
    GREY_HEADER,
    GREY_LINE,
    GREY_LIGHT,
    _company_logo_flowable,
    _esc,
    _num,
)

PAGE_SIZE = landscape(A4)
MARGIN = 12 * mm
CONTENT_WIDTH = PAGE_SIZE[0] - 2 * MARGIN  # ~273mm

# Abbreviated forms of the Excel headers so all 14 columns fit landscape A4.
PDF_COLUMNS = [
    "#",
    "Ref",
    "Invoice\nDate",
    "Buyer Name",
    "Buyer\nNTN/CNIC",
    "Auth",
    "Value excl.\nTax",
    "Sales\nTax",
    "Further/\nExtra Tax",
    "Discount /\nWithheld",
    "Total\nAmount",
    "FBR Invoice No.",
    "Status",
    "Submitted\nOn",
]
PDF_COLUMN_WIDTHS = [
    5, 22, 15, 34, 18, 9, 21, 16, 18, 18, 21, 33, 14, 19,
]  # mm, sums to 263 < CONTENT_WIDTH
PDF_RIGHT_COLUMNS = (6, 7, 8, 9, 10)
PDF_CENTER_COLUMNS = (0, 5, 12)


def _canvas_class(footer_left):
    """Two-pass canvas factory: stamps the generated-on line and page
    numbers on every page once the total count is known."""

    class _NumberedCanvas(pdf_canvas.Canvas):
        def __init__(self, *args, **kwargs):
            self._saved_page_states = []
            super().__init__(*args, **kwargs)

        def showPage(self):
            self._saved_page_states.append(dict(self.__dict__))
            self._startPage()

        def save(self):
            total = len(self._saved_page_states)
            for state in self._saved_page_states:
                self.__dict__.update(state)
                self._draw_footer(total)
                super().showPage()
            super().save()

        def _draw_footer(self, total):
            self.saveState()
            self.setFont("Helvetica", 7)
            self.setFillColor(DARK_GREY)
            self.setStrokeColor(GREY_LINE)
            self.setLineWidth(0.5)
            self.line(MARGIN, 10 * mm, PAGE_SIZE[0] - MARGIN, 10 * mm)
            self.drawString(MARGIN, 7 * mm, footer_left)
            self.drawRightString(
                PAGE_SIZE[0] - MARGIN, 7 * mm, f"Page {self._pageNumber} of {total}"
            )
            self.restoreState()

    return _NumberedCanvas


def build_submission_report_pdf(dataset, meta_lines, company, title):
    """Render the shared dataset into an A4-landscape PDF and return bytes.

    `meta_lines` are (label, value) pairs shown under the letterhead —
    the period, filters applied and totals; identical values to the
    Excel header block.
    """
    buffer = io.BytesIO()
    doc = SimpleDocTemplate(
        buffer,
        pagesize=PAGE_SIZE,
        title=f"Invoxa — {title}",
        topMargin=12 * mm,
        bottomMargin=16 * mm,  # keeps body clear of the drawn footer
        leftMargin=MARGIN,
        rightMargin=MARGIN,
        pageCompression=0,
    )
    base = getSampleStyleSheet()
    small = ParagraphStyle("report_small", parent=base["Normal"], fontSize=7.5, leading=10)
    small_bold = ParagraphStyle(
        "report_small_bold", parent=small, fontName="Helvetica-Bold"
    )
    head_cell = ParagraphStyle(
        "report_head",
        parent=base["Normal"],
        fontSize=6.5,
        leading=8,
        fontName="Helvetica-Bold",
        textColor=BLACK,
    )
    cell = ParagraphStyle("report_cell", parent=small)
    cell_right = ParagraphStyle(
        "report_cell_right", parent=small, alignment=2
    )
    cell_center = ParagraphStyle(
        "report_cell_center", parent=small, alignment=1
    )

    story = []

    # Business letterhead: logo (when usable) + name / NTN block.
    logo = _company_logo_flowable(company)
    identity = [
        Paragraph(f"<b>{_esc(company.legal_name)}</b>", ParagraphStyle(
            "report_company", parent=base["Normal"], fontSize=11, leading=14
        )),
        Paragraph(f"NTN/CNIC: {_esc(company.ntn)}", small),
    ]
    if logo is not None:
        header_table = Table(
            [[logo, identity]], colWidths=[25 * mm, CONTENT_WIDTH - 25 * mm]
        )
    else:
        header_table = Table([[identity]], colWidths=[CONTENT_WIDTH])
    header_table.setStyle(TableStyle([("VALIGN", (0, 0), (-1, -1), "TOP")]))
    story.append(header_table)
    story.append(Spacer(1, 4 * mm))

    story.append(
        Paragraph(
            f"<b>{_esc(title)}</b>",
            ParagraphStyle(
                "report_title",
                parent=base["Normal"],
                fontSize=13,
                leading=16,
                alignment=1,
                textColor=BLACK,
            ),
        )
    )
    story.append(Spacer(1, 2.5 * mm))
    for label, value in meta_lines:
        story.append(
            Paragraph(f"<b>{_esc(label)}</b> {_esc(value)}", small)
        )
    story.append(Spacer(1, 3 * mm))

    # Invoice table with a repeating header row and totals row.
    def styled(value, style):
        return Paragraph(str(value), style)

    data = [[styled(head.replace("\n", "<br/>"), head_cell) for head in PDF_COLUMNS]]
    for row in dataset["rows"]:
        submitted = row["submitted_at"]
        data.append(
            [
                styled(row["serial"], cell_center),
                styled(_esc(row["ref"]), cell),
                styled(row["invoice_date"].strftime("%d %b %Y") if row["invoice_date"] else "-", cell),
                styled(_esc(row["buyer_name"]), cell),
                styled(_esc(row["buyer_ntn"]), cell),
                styled(row["authority"], cell_center),
                styled(_num(row["value"]), cell_right),
                styled(_num(row["tax"]), cell_right),
                styled(_num(row["other_tax"]), cell_right),
                styled(_num(row["deducted"]), cell_right),
                styled(_num(row["amount"]), cell_right),
                styled(_esc(row["fbr_invoice_number"]), cell),
                styled(row["status"], cell_center),
                styled(
                    submitted.strftime("%d %b %Y %H:%M") if submitted else "-",
                    cell,
                ),
            ]
        )
    totals = dataset["totals"]
    data.append(
        [
            styled("", cell),
            styled("<b>TOTAL</b>", small_bold),
            "",
            "",
            "",
            "",
            styled(f"<b>{_num(totals['value'])}</b>", cell_right),
            styled(f"<b>{_num(totals['tax'])}</b>", cell_right),
            styled(f"<b>{_num(totals['other'])}</b>", cell_right),
            styled(f"<b>{_num(-totals['deducted'])}</b>", cell_right),
            styled(f"<b>{_num(totals['amount'])}</b>", cell_right),
            "",
            styled(f"<b>{totals['count']} invoices</b>", cell_center),
            "",
        ]
    )

    scale = CONTENT_WIDTH / (sum(PDF_COLUMN_WIDTHS) * mm)
    col_widths = [w * mm * scale for w in PDF_COLUMN_WIDTHS]
    table = Table(data, colWidths=col_widths, repeatRows=1)
    style = [
        ("BACKGROUND", (0, 0), (-1, 0), GREY_HEADER),
        ("GRID", (0, 0), (-1, -1), 0.4, GREY_LINE),
        ("LINEABOVE", (0, -1), (-1, -1), 0.8, BLACK),
        ("BACKGROUND", (0, -1), (-1, -1), GREY_LIGHT),
        ("VALIGN", (0, 0), (-1, -1), "TOP"),
        ("TOPPADDING", (0, 0), (-1, -1), 2),
        ("BOTTOMPADDING", (0, 0), (-1, -1), 2),
        ("LEFTPADDING", (0, 0), (-1, -1), 2),
        ("RIGHTPADDING", (0, 0), (-1, -1), 2),
    ]
    table.setStyle(TableStyle(style))
    story.append(table)

    generated_on = timezone.localtime().strftime("%d %b %Y, %H:%M")
    doc.build(
        story,
        canvasmaker=_canvas_class(f"Generated on {generated_on} by Invoxa"),
    )
    return buffer.getvalue()
