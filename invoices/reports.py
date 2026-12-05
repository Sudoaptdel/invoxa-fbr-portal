"""Excel report for invoices submitted to the tax authority.

Builds a real .xlsx workbook with openpyxl (the library already used by
the bulk import flow); the file is never a renamed CSV. All queryset
scoping and authorization happens in the view — this module only
formats the rows it is given.

The Excel and PDF date-range reports share `collect_report_data` so the
numbers in both formats are guaranteed identical.
"""

import io
from datetime import datetime
from decimal import Decimal

import openpyxl
from django.db.models import DateTimeField, OuterRef, Subquery, Sum
from django.utils import timezone
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from openpyxl.utils import get_column_letter
from openpyxl.worksheet.properties import PageSetupProperties

from fbr.models import FBRSubmission
from invoices.models import Invoice, InvoiceItem

AUTHORITY = "FBR"  # The only tax authority wired up in this project today.
REPORT_TITLE = "Invoice Submission Confirmation Report"

# Invoice pks per chunk when resolving per-item tax components, so very
# large exports never build one unbounded IN clause.
COMPONENT_CHUNK = 500

# Latest accepted submit timestamp per invoice as a queryset annotation, so
# filtering and reporting happen in the DB (no N+1 fetches per row).
def annotate_submission_datetime(invoices):
    latest_submit = (
        FBRSubmission.objects.filter(
            invoice=OuterRef("pk"),
            kind=FBRSubmission.Kind.SUBMIT,
            submission_status=Invoice.Status.ACCEPTED,
            fbr_invoice_number__gt="",
            submitted_at__isnull=False,
        )
        .order_by("-submitted_at")
        .values("submitted_at")[:1]
    )
    return invoices.annotate(
        submission_datetime=Subquery(latest_submit, output_field=DateTimeField())
    )


COLUMNS = [
    "Sr #",
    "Invoice Ref/Number",
    "Invoice Date",
    "Buyer Name",
    "Buyer NTN/CNIC",
    "Authority",
    "Total Value (excl. tax)",
    "Sales Tax",
    "Further/Extra Tax",
    "Discount / Withheld",
    "Total Amount",
    f"{AUTHORITY} Invoice Number",
    "Submission Status",
    "Submission Date/Time",
]
NUM_COLUMNS = len(COLUMNS)
# 1-based indexes of the money columns; every one gets a SUM formula below.
CURRENCY_COLUMNS = (7, 8, 9, 10, 11)
CENTERED_COLUMNS = (1, 6, 13)
DATE_COLUMN = 3
FBR_NUMBER_COLUMN = 12
SUBMITTED_AT_COLUMN = 14

# Fixed widths that the data-driven autosize must never override.
MIN_WIDTHS = {1: 6.5, FBR_NUMBER_COLUMN: 30.0, SUBMITTED_AT_COLUMN: 19.0, DATE_COLUMN: 12.0}
MAX_AUTOSIZE = 42

TITLE_FONT = Font(bold=True, size=14, color="2E5A35")
LABEL_FONT = Font(bold=True, color="2E5A35")
HEADER_FONT = Font(bold=True, color="2E5A35")
HEADER_FILL = PatternFill("solid", fgColor="E1F0E2")
TOTALS_FONT = Font(bold=True)
THIN_SIDE = Side(style="thin", color="BFBFBF")
TABLE_BORDER = Border(left=THIN_SIDE, right=THIN_SIDE, top=THIN_SIDE, bottom=THIN_SIDE)

MONEY_FORMAT = "#,##0.00"
DATE_FORMAT = "YYYY-MM-DD"
DATETIME_FORMAT = "YYYY-MM-DD HH:MM"

TWO_PLACES = Decimal("0.01")
ZERO = Decimal("0.00")


def _money(value):
    """All money math stays in Decimal and is rounded once, to 2 places."""
    return (value if isinstance(value, Decimal) else Decimal(str(value or 0))).quantize(
        TWO_PLACES
    )


def _guard_text(value):
    """Neutralize spreadsheet formula injection: any text starting with
    =, +, - or @ is prefixed with an apostrophe and kept as a string."""
    text = "" if value is None else str(value)
    if text[:1] in ("=", "+", "-", "@"):
        return "'" + text
    return text


def _filters_description(filters, search_query):
    labels = {
        "date_from": "From",
        "date_to": "To",
        "ref": "Reference",
        "company": "Company",
        "product": "Product",
        "buyer_ntn": "Buyer NTN/CNIC",
    }
    parts = [
        f"{label}: {filters[key]}"
        for key, label in labels.items()
        if filters.get(key)
    ]
    if search_query:
        parts.append(f"Search: {search_query}")
    return "; ".join(parts) if parts else "None"


def _item_component_map(invoice_pks):
    """Per-invoice sums of every money component stored on the line items,
    in chunked aggregate queries (one per 500 invoices)."""
    result = {}
    pks = sorted(set(invoice_pks))
    for start in range(0, len(pks), COMPONENT_CHUNK):
        chunk = pks[start : start + COMPONENT_CHUNK]
        rows = (
            InvoiceItem.objects.filter(invoice_id__in=chunk)
            .values("invoice_id")
            .annotate(
                value=Sum("value_sales_excluding_tax"),
                tax=Sum("sales_tax"),
                further=Sum("further_tax"),
                extra=Sum("extra_tax"),
                fed=Sum("fed_payable"),
                discount=Sum("discount"),
                withheld=Sum("sales_tax_withheld_at_source"),
            )
        )
        result.update({row["invoice_id"]: row for row in rows})
    return result


def collect_report_data(invoices):
    """Materialize the (already scoped + filtered) submitted-invoice
    queryset into plain rows with fully reconciled money columns:

        Total Amount = Value excl. tax + Sales Tax + Further/Extra Tax
                       - Discount/Withheld

    Components come from the stored line items so every row adds up;
    invoices without items fall back to the stored header totals with the
    difference surfaced in the Further/Extra Tax column.
    """
    invoice_dicts = list(
        invoices.order_by("invoice_date", "pk").values(
            "pk",
            "invoice_ref_no",
            "invoice_date",
            "buyer_business_name",
            "buyer_ntn_cnic",
            "subtotal",
            "sales_tax_total",
            "grand_total",
            "fbr_invoice_number",
            "submission_datetime",
        )
    )
    components = _item_component_map(entry["pk"] for entry in invoice_dicts)

    rows = []
    totals = {
        "count": len(invoice_dicts),
        "value": ZERO,
        "tax": ZERO,
        "other": ZERO,
        "deducted": ZERO,
        "amount": ZERO,
    }
    for serial, entry in enumerate(invoice_dicts, start=1):
        comp = components.get(entry["pk"])
        if comp:
            value = _money(comp["value"])
            tax = _money(comp["tax"])
            other = _money(
                (comp["further"] or ZERO) + (comp["extra"] or ZERO) + (comp["fed"] or ZERO)
            )
            deducted = _money((comp["discount"] or ZERO) + (comp["withheld"] or ZERO))
            amount = value + tax + other - deducted
        else:
            value = _money(entry["subtotal"])
            tax = _money(entry["sales_tax_total"])
            deducted = ZERO
            amount = _money(entry["grand_total"])
            other = amount - value - tax
        totals["value"] += value
        totals["tax"] += tax
        totals["other"] += other
        totals["deducted"] += deducted
        totals["amount"] += amount
        rows.append(
            {
                "serial": serial,
                "ref": entry["invoice_ref_no"] or f"#{entry['pk']}",
                "invoice_date": entry["invoice_date"],
                "buyer_name": entry["buyer_business_name"],
                "buyer_ntn": entry["buyer_ntn_cnic"] or "-",
                "authority": AUTHORITY,
                "value": value,
                "tax": tax,
                "other_tax": other,
                # Shown as a negative adjustment so the row adds up visually;
                # never a "-0.00" negative zero.
                "deducted": (-deducted) if deducted else ZERO,
                "amount": amount,
                "fbr_invoice_number": entry["fbr_invoice_number"],
                "status": "Submitted",
                "submitted_at": entry.get("submission_datetime"),
            }
        )
    return {"rows": rows, "totals": totals}


def report_grand_total(dataset):
    """Single source of truth for "total value" across header blocks, the
    Excel totals row, the PDF and the page — all read the same dataset."""
    return dataset["totals"]["amount"]


def build_submission_workbook(dataset, meta_lines, title=REPORT_TITLE):
    """Render the dataset + meta lines into the .xlsx workbook and return
    its bytes. Column widths are computed from the data table only, so the
    merged header block never stretches them."""
    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Submission Report"

    last_letter = get_column_letter(NUM_COLUMNS)
    sheet.merge_cells(f"A1:{last_letter}1")
    sheet.cell(row=1, column=1, value=title).font = TITLE_FONT

    for offset, (label, value) in enumerate(meta_lines, start=2):
        sheet.merge_cells(f"A{offset}:B{offset}")
        sheet.cell(row=offset, column=1, value=_guard_text(label)).font = LABEL_FONT
        sheet.merge_cells(f"C{offset}:F{offset}")
        cell = sheet.cell(
            row=offset,
            column=3,
            value=_guard_text(value) if isinstance(value, str) else value,
        )
        if isinstance(value, Decimal):
            cell.number_format = MONEY_FORMAT

    header_row = len(meta_lines) + 3
    for column, text in enumerate(COLUMNS, start=1):
        cell = sheet.cell(row=header_row, column=column, value=text)
        cell.font = HEADER_FONT
        cell.fill = HEADER_FILL
        cell.alignment = Alignment(horizontal="center")
        cell.border = TABLE_BORDER

    first_data_row = header_row + 1
    row_number = first_data_row
    for row in dataset["rows"]:
        values = [
            row["serial"],
            _guard_text(row["ref"]),
            row["invoice_date"],
            _guard_text(row["buyer_name"]),
            _guard_text(row["buyer_ntn"]),
            row["authority"],
            row["value"],
            row["tax"],
            row["other_tax"],
            row["deducted"],
            row["amount"],
            _guard_text(row["fbr_invoice_number"]),
            row["status"],
            _local_wall_clock(row["submitted_at"]),
        ]
        for column, value in enumerate(values, start=1):
            cell = sheet.cell(row=row_number, column=column, value=value)
            cell.border = TABLE_BORDER
            _style_data_cell(cell, column, value)
        row_number += 1
    last_data_row = row_number - 1

    if dataset["rows"]:
        sheet.cell(row=row_number, column=2, value="TOTAL").font = TOTALS_FONT
        sheet.cell(row=row_number, column=2).border = TABLE_BORDER
        for column in CURRENCY_COLUMNS:
            letter = get_column_letter(column)
            cell = sheet.cell(
                row=row_number,
                column=column,
                value=f"=SUM({letter}{first_data_row}:{letter}{last_data_row})",
            )
            cell.number_format = MONEY_FORMAT
            cell.font = TOTALS_FONT
            cell.alignment = Alignment(horizontal="right")
            cell.border = TABLE_BORDER
        sheet.auto_filter.ref = (
            f"A{header_row}:{last_letter}{last_data_row}"
        )

    sheet.freeze_panes = sheet.cell(row=first_data_row, column=1)
    _set_column_widths(sheet, dataset["rows"], header_row)

    sheet.page_setup.orientation = "landscape"
    sheet.page_setup.fitToWidth = 1
    sheet.page_setup.fitToHeight = 0
    sheet.sheet_properties.pageSetUpPr = PageSetupProperties(fitToPage=True)
    sheet.print_title_rows = f"{header_row}:{header_row}"

    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _local_wall_clock(value):
    """Excel stores naive wall-clock values; render in the local zone."""
    if value is None:
        return None
    return timezone.localtime(value).replace(tzinfo=None)


def _style_data_cell(cell, column, value):
    if column in CURRENCY_COLUMNS:
        cell.number_format = MONEY_FORMAT
        cell.alignment = Alignment(horizontal="right")
    elif column == DATE_COLUMN:
        cell.number_format = DATE_FORMAT
    elif column == SUBMITTED_AT_COLUMN and isinstance(value, datetime):
        cell.number_format = DATETIME_FORMAT
    elif column in CENTERED_COLUMNS:
        cell.alignment = Alignment(horizontal="center")


def _display_length(column, value):
    """Approximate rendered width for the data-only auto-size pass."""
    if value is None:
        return 0
    if column in CURRENCY_COLUMNS:
        if isinstance(value, str):
            return len(value)
        return len(f"{_money(value):,.2f}")
    if column == DATE_COLUMN:
        return 10
    if column == SUBMITTED_AT_COLUMN and isinstance(value, datetime):
        return 16
    return len(str(value))


def _set_column_widths(sheet, rows, header_row):
    """Widths come from the table header + data rows only — never from the
    merged header block, which used to stretch columns like Sr #."""
    data_values = list(_table_rows_for_width(rows))
    for column in range(1, NUM_COLUMNS + 1):
        longest = max(
            (
                _display_length(column, values[column - 1])
                for values in data_values + [COLUMNS]
            ),
            default=0,
        )
        # MIN_WIDTHS columns (narrow Sr #, wide FBR number, dates) keep a
        # fixed floor; everything else auto-sizes off the table content.
        floor = MIN_WIDTHS.get(column, 10)
        width = max(min(longest + 2, MAX_AUTOSIZE), floor)
        sheet.column_dimensions[get_column_letter(column)].width = width


def _table_rows_for_width(rows):
    for row in rows:
        yield [
            row["serial"],
            row["ref"],
            row["invoice_date"],
            row["buyer_name"],
            row["buyer_ntn"],
            row["authority"],
            row["value"],
            row["tax"],
            row["other_tax"],
            row["deducted"],
            row["amount"],
            row["fbr_invoice_number"],
            row["status"],
            row["submitted_at"],
        ]


def build_submitted_invoices_report(invoices, company, filters=None, search_query=""):
    """Render the filtered, tenant-scoped submitted-invoice queryset (must
    carry the `submission_datetime` annotation) into an .xlsx workbook."""
    filters = filters or {}
    dataset = collect_report_data(invoices)
    totals = dataset["totals"]
    meta_lines = [
        ("Business name:", company.legal_name),
        ("Generated:", timezone.localtime().strftime("%Y-%m-%d %H:%M")),
        ("Filters applied:", _filters_description(filters, search_query)),
        ("Total invoices:", totals["count"]),
        ("Total value (PKR):", _money(totals["amount"])),
    ]
    return build_submission_workbook(dataset, meta_lines)
