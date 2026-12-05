import csv
import io
from collections import defaultdict
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from io import TextIOWrapper

import openpyxl
import xlrd

from fbr.exceptions import LocalValidationError
from products.models import Product
from unit_conversion import normalize_unit

from .date_rules import current_month_validation_message, get_current_month_range
from .models import Invoice, InvoiceItem

REQUIRED_COLUMNS = {
    "invoice_ref_no",
    "invoice_date",
    "buyer_ntn_cnic",
    "buyer_business_name",
    "buyer_registration_type",
    "buyer_province",
    "buyer_address",
    "hs_code",
    "product_description",
    "sale_type",
    "uom",
    "rate",
    "quantity",
    "unit_price",
}
NUMERIC_COLUMNS = {
    "rate",
    "quantity",
    "unit_price",
    "further_tax",
    "extra_tax",
    "fed_payable",
    "discount",
    "sales_tax_withheld_at_source",
    "fixed_notified_value_or_retail_price",
}
HEADER_COLUMNS = {
    "invoice_ref_no",
    "invoice_date",
    "buyer_ntn_cnic",
    "buyer_business_name",
    "buyer_registration_type",
    "buyer_province",
    "buyer_address",
}

# Column order used by the downloadable Excel template.
TEMPLATE_COLUMNS = [
    "invoice_ref_no",
    "invoice_date",
    "buyer_ntn_cnic",
    "buyer_business_name",
    "buyer_registration_type",
    "buyer_province",
    "buyer_address",
    "hs_code",
    "product_description",
    "sale_type",
    "uom",
    "rate",
    "quantity",
    "unit_price",
    "further_tax",
    "extra_tax",
    "fed_payable",
    "discount",
    "sales_tax_withheld_at_source",
    "fixed_notified_value_or_retail_price",
]


def build_import_template():
    """Return the ready-to-fill bulk import workbook as .xlsx bytes."""
    from openpyxl.styles import Font, PatternFill
    from openpyxl.utils import get_column_letter

    book = openpyxl.Workbook()
    sheet = book.active
    sheet.title = "Invoices"
    sheet.append(TEMPLATE_COLUMNS)
    header_fill = PatternFill("solid", fgColor="E1F0E2")
    for column in range(1, len(TEMPLATE_COLUMNS) + 1):
        cell = sheet.cell(row=1, column=column)
        cell.font = Font(bold=True, color="2E5A35")
        cell.fill = header_fill
        sheet.column_dimensions[get_column_letter(column)].width = 18
    # Two sample rows (one taxed, one exempt) showing the long format.
    sample_header = [
        "INV-1001",
        get_current_month_range().today.isoformat(),
        "3716076014797",
        "Madina Traders",
        "Registered",
        "Sindh",
        "Shop 4, Jodia Bazar, Karachi",
    ]
    sheet.append(sample_header + [
        "5205.1100", "Cotton Yarn 20s", "Normal Sale", "Kg", "18", "120", "950",
    ])
    sheet.append(sample_header + [
        "6301.4000", "Handloom Blanket", "Exempt Supply", "Pcs", "Exempt", "40", "1500",
    ])
    sheet.freeze_panes = "A2"
    buffer = io.BytesIO()
    book.save(buffer)
    return buffer.getvalue()


def _cell_to_text(value):
    """Normalize an Excel cell to the same string semantics as CSV text."""
    if value is None:
        return ""
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _excel_rows(upload):
    """Return (headers, row_dicts) from the first sheet of an Excel file."""
    if upload.name.lower().endswith(".xlsx"):
        book = openpyxl.load_workbook(upload.file, read_only=True, data_only=True)
        raw = [tuple(row) for row in book.active.iter_rows(values_only=True)]
    else:
        book = xlrd.open_workbook(file_contents=upload.read())
        sheet = book.sheet_by_index(0)
        raw = []
        for r in range(sheet.nrows):
            raw.append(
                tuple(
                    xlrd.xldate_as_datetime(sheet.cell(r, c).value, book.datemode)
                    if sheet.cell(r, c).ctype == xlrd.XL_CELL_DATE
                    else sheet.cell(r, c).value
                    for c in range(sheet.ncols)
                )
            )
    raw = [row for row in raw if any(cell not in (None, "") for cell in row)]
    if not raw:
        return set(), []
    headers = [str(cell).strip() if cell is not None else "" for cell in raw[0]]
    rows = []
    for raw_row in raw[1:]:
        rows.append(
            {
                headers[index]: (
                    _cell_to_text(raw_row[index]) if index < len(raw_row) else ""
                )
                for index in range(len(headers))
                if headers[index]
            }
        )
    return set(headers), rows


def parse_invoice_upload(upload, company):
    """Validate an uploaded .csv / .xlsx / .xls invoice file; every format
    feeds the same row pipeline and returns the same preview structure."""
    name = upload.name.lower()
    if name.endswith(".csv"):
        try:
            reader = csv.DictReader(
                TextIOWrapper(upload.file, encoding="utf-8-sig", newline="")
            )
            headers = set(reader.fieldnames or [])
            rows = list(reader)
        except UnicodeDecodeError:
            return {
                "valid": [],
                "errors": [
                    "Could not read this CSV file. Re-save it as plain text "
                    "(UTF-8) and try again."
                ],
                "duplicates": [],
            }
    elif name.endswith((".xlsx", ".xls")):
        try:
            headers, rows = _excel_rows(upload)
        except Exception:
            return {
                "valid": [],
                "errors": [
                    "Could not read this Excel file. Save it as .xlsx (or a "
                    "plain .csv) and try again."
                ],
                "duplicates": [],
            }
    else:
        return {
            "valid": [],
            "errors": ["Unsupported file type: upload .csv, .xlsx or .xls."],
            "duplicates": [],
        }
    missing = sorted(REQUIRED_COLUMNS - headers)
    if missing:
        return {
            "valid": [],
            "errors": [f"Missing required columns: {', '.join(missing)}"],
            "duplicates": [],
        }
    return _process_rows(rows, company)


def _process_rows(rows, company):
    grouped = defaultdict(list)
    errors = []
    month = get_current_month_range()
    for row_number, row in enumerate(rows, start=2):
        if any("=" in (value or "")[:1] for value in row.values()):
            errors.append(f"Row {row_number}: spreadsheet formulas are not accepted.")
            continue
        try:
            invoice_date = date.fromisoformat(row["invoice_date"])
            rate_text = (row["rate"] or "").strip()
            # "Exempt" is a literal rate marker, not a number.
            rate = "Exempt" if rate_text.lower() == "exempt" else Decimal(rate_text)
            quantity = Decimal(row["quantity"])
            unit_price = Decimal(row["unit_price"])
            if any(
                "," in (row[column] or "")
                for column in NUMERIC_COLUMNS
                if column in row
            ):
                raise ValueError("numeric values must not contain commas")
        except (TypeError, ValueError, InvalidOperation):
            errors.append(
                f"Row {row_number}: date must be YYYY-MM-DD and numeric fields must use plain numbers without commas."
            )
            continue
        if not month.contains(invoice_date):
            errors.append(
                f"Row {row_number}: {current_month_validation_message(month)}"
            )
            continue
        if not row["invoice_ref_no"]:
            errors.append(f"Row {row_number}: invoice_ref_no is required for grouping.")
            continue
        item = {key: row.get(key, "") for key in row}
        item.update(
            {
                "invoice_date": invoice_date.isoformat(),
                "rate": str(rate),
                "quantity": str(quantity),
                "unit_price": str(unit_price),
            }
        )
        grouped[row["invoice_ref_no"]].append(item)
    duplicates = [
        reference
        for reference in grouped
        if Invoice.objects.filter(company=company, invoice_ref_no=reference).exists()
    ]
    valid = []
    for reference, rows in grouped.items():
        values = {column: rows[0].get(column, "") for column in HEADER_COLUMNS}
        for row in rows[1:]:
            if any(row.get(column, "") != values[column] for column in HEADER_COLUMNS):
                errors.append(
                    f"Invoice {reference}: header values must match on every line."
                )
                break
        else:
            if reference not in duplicates:
                valid.extend(rows)
    return {"valid": valid, "errors": errors, "duplicates": duplicates}


def _import_kg_per_man(row, kg_per_man_by_name, kg_per_man_by_hs):
    """kg-per-man for an imported man row: the matching product's value,
    matched first by item name, then by HS code. None (→ DEFAULT fallback
    with a warning in the model) when no product carries one."""
    value = kg_per_man_by_name.get((row.get("product_description") or "").strip())
    if value is None:
        value = kg_per_man_by_hs.get((row.get("hs_code") or "").strip())
    return value


def create_draft_invoices(rows, company):
    # Re-check at confirmation time in case the month changed after preview.
    month = get_current_month_range()
    for row in rows:
        invoice_date = row["invoice_date"]
        if isinstance(invoice_date, str):
            invoice_date = date.fromisoformat(invoice_date)
        if not month.contains(invoice_date):
            raise LocalValidationError([current_month_validation_message(month)])

    # Per-product kg-per-man lookup for imported man lines (built once).
    man_products = Product.objects.filter(company=company, is_active=True).exclude(
        kg_per_man=None
    )
    kg_per_man_by_name = {
        product.item_name.strip(): product.kg_per_man for product in man_products
    }
    kg_per_man_by_hs = {}
    for product in man_products:
        if product.hs_code:
            kg_per_man_by_hs.setdefault(product.hs_code.strip(), product.kg_per_man)
    grouped = defaultdict(list)
    for row in rows:
        grouped[row["invoice_ref_no"]].append(row)
    created = []
    for reference, items in grouped.items():
        header = items[0]
        invoice = Invoice.objects.create(
            company=company,
            invoice_ref_no=reference,
            invoice_date=header["invoice_date"],
            buyer_ntn_cnic=header["buyer_ntn_cnic"],
            buyer_business_name=header["buyer_business_name"],
            buyer_registration_type=header["buyer_registration_type"],
            buyer_province=header["buyer_province"],
            buyer_address=header["buyer_address"],
        )
        for row in items:
            item = InvoiceItem(
                invoice=invoice,
                product_description=row["product_description"],
                hs_code=row["hs_code"],
                sale_type=row["sale_type"],
                uom=row["uom"],
                rate=row["rate"],
                quantity=Decimal(row["quantity"]),
                unit_price=Decimal(row["unit_price"]),
                further_tax=Decimal(row.get("further_tax") or "0"),
                extra_tax=Decimal(row.get("extra_tax") or "0"),
                fed_payable=Decimal(row.get("fed_payable") or "0"),
                discount=Decimal(row.get("discount") or "0"),
                sales_tax_withheld_at_source=Decimal(
                    row.get("sales_tax_withheld_at_source") or "0"
                ),
                fixed_notified_value_or_retail_price=Decimal(
                    row.get("fixed_notified_value_or_retail_price") or "0"
                ),
            )
            # Imported "man" rows have no per-line kg-per-man column, so take
            # the matching product's value when one exists. If there is no
            # match/value the model falls back to DEFAULT_KG_PER_MAN and logs
            # a warning; the PDF note still shows the kg actually used.
            if normalize_unit(row["uom"]) is not None:
                item.kg_per_man_input = _import_kg_per_man(
                    row, kg_per_man_by_name, kg_per_man_by_hs
                )
            item.calculate_values()
            item.save()
        invoice.recalculate_totals()
        invoice.save(
            update_fields=["subtotal", "sales_tax_total", "grand_total", "updated_at"]
        )
        created.append(invoice)
    return created
