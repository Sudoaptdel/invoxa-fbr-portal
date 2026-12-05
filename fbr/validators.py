import re
from decimal import Decimal, InvalidOperation

from invoices.date_rules import FBR_PREVIOUS_MONTH_MESSAGE, get_current_month_range

from .exceptions import LocalValidationError

# NTN/CNIC identifiers may contain letters (e.g. "I397236") as well as
# digits, and must be preserved as plain strings everywhere.
NTN_OR_CNIC = re.compile(r"^[A-Za-z0-9]+$")


def _dec(value):
    if value is None:
        return Decimal("0")
    return value if isinstance(value, Decimal) else Decimal(str(value))


def validate_invoice_date_for_fbr(invoice):
    if invoice.invoice_date and not get_current_month_range().contains(
        invoice.invoice_date
    ):
        raise LocalValidationError([FBR_PREVIOUS_MONTH_MESSAGE])


def validate_invoice_locally(invoice, *, check_current_month=True):
    if check_current_month:
        validate_invoice_date_for_fbr(invoice)
    errors = []
    company = invoice.company
    if not invoice.invoice_type:
        errors.append("Invoice type is required.")
    if not invoice.invoice_date:
        errors.append("Invoice date is required.")
    # No scenario checks here: scenarioId is a sandbox-only concept in the
    # FBR DI API v1.12 spec and is never part of a real invoice.
    if invoice.invoice_type in ("debit_note", "credit_note") and not (
        invoice.invoice_ref_no or ""
    ).strip():
        # FBR error 0026: Invoice Reference No. is mandatory for debit/credit notes.
        errors.append(
            "Invoice Reference No. is required for debit and credit notes."
        )
    if not company.ntn or not NTN_OR_CNIC.match(company.ntn.strip()):
        errors.append("Seller NTN/CNIC can contain only letters and numbers.")
    if not company.legal_name:
        errors.append("Seller business name is required.")
    if not company.province:
        errors.append("Seller province is required.")
    if not company.address:
        errors.append("Seller address is required.")
    if invoice.buyer_registration_type == "Registered":
        if not invoice.buyer_ntn_cnic or not NTN_OR_CNIC.match(
            invoice.buyer_ntn_cnic.strip()
        ):
            errors.append(
                "Buyer NTN/CNIC is required for a registered buyer and can "
                "contain only letters and numbers."
            )
    elif invoice.buyer_ntn_cnic and not NTN_OR_CNIC.match(
        invoice.buyer_ntn_cnic.strip()
    ):
        # Unregistered buyers may omit NTN/CNIC; a supplied value must still
        # be alphanumeric.
        errors.append("Buyer NTN/CNIC can contain only letters and numbers.")
    if not invoice.buyer_business_name:
        errors.append("Buyer name is required.")
    if not invoice.buyer_registration_type:
        errors.append("Buyer registration type is required.")
    if not invoice.buyer_province:
        errors.append("Buyer province is required.")
    items = list(invoice.items.all())
    if not items:
        errors.append("At least one invoice item is required.")
    for index, item in enumerate(items, start=1):
        prefix = f"Item {index}"
        if not item.hs_code:
            errors.append(f"{prefix}: HS code is required.")
        if not item.product_description:
            errors.append(f"{prefix}: product description is required.")
        if not item.uom:
            errors.append(f"{prefix}: UOM is required.")
        if not item.sale_type:
            errors.append(f"{prefix}: sale type is required.")
        if item.sale_type == "Cotton ginners":
            if invoice.buyer_registration_type != "Registered":
                errors.append(
                    "Cotton ginners is allowed only for Registered buyers "
                    "(FBR error 0100/0168)."
                )
            applicable = _dec(item.sales_tax)
            withheld = _dec(item.sales_tax_withheld_at_source)
            if withheld != applicable and withheld != Decimal("0"):
                errors.append(
                    "Cotton ginners: salesTaxWithheldAtSource must equal "
                    "salesTaxApplicable or be zero (FBR error 0050)."
                )
        if _dec(item.quantity) <= 0:
            errors.append(f"{prefix}: quantity must be greater than zero.")
        if not item.rate:
            errors.append(f"{prefix}: rate is required.")
        else:
            try:
                negative = _dec(item.rate) < 0
            except InvalidOperation:
                # Literal markers such as "Exempt" are valid rate values.
                negative = False
            if negative:
                errors.append(f"{prefix}: rate cannot be negative.")
        for label, value in (
            ("sales value", item.value_sales_excluding_tax),
            ("total values", item.total_values),
            ("sales tax", item.sales_tax),
            ("further tax", item.further_tax),
            ("extra tax", item.extra_tax),
            ("FED", item.fed_payable),
            ("discount", item.discount),
        ):
            if _dec(value) < 0:
                errors.append(f"{prefix}: {label} cannot be negative.")
    if errors:
        raise LocalValidationError(errors)
    return []
