from decimal import Decimal, InvalidOperation, ROUND_HALF_UP

from unit_conversion import normalize_unit

from .exceptions import LocalValidationError
from invoices.rate_calculations import (
    compute_third_schedule_line,
    parse_rate_description,
)
from invoices.sale_types import requires_unit_retail_price

INVOICE_TYPE_MAP = {
    "sale_invoice": "Sale Invoice",
    "debit_note": "Debit Note",
    "credit_note": "Credit Note",
}


SALE_TYPE_MAP = {
    "Goods": "Goods at standard rate (default)",
    "Cotton ginners": "Cotton ginners",
}


SALE_TYPE_SCENARIO_MAP = {
    "Cotton ginners": "SN009",
}


def scenario_id_for_sale_type(sale_type):
    return SALE_TYPE_SCENARIO_MAP.get(sale_type, "")


def sale_type_payload_value(sale_type):
    """Return the FBR wire value for a stored sale type label.

    Unknown values pass through unchanged, matching the old behaviour and
    keeping agent/bulk-imported sale types (e.g. "Normal Sale") intact.
    """
    return SALE_TYPE_MAP.get(sale_type, sale_type)


def _dec(value):
    if value is None or value == "":
        return Decimal("0.00")
    return value if isinstance(value, Decimal) else Decimal(str(value))


def _money(value):
    # FBR's money fields carry two decimals; stored amounts keep six, so this
    # is the one place an amount is rounded down to paisa.
    return _dec(value).quantize(Decimal("0.01"))


def _qty(value):
    # Three decimals is the precision the FBR quantity field accepts.
    return _dec(value).quantize(Decimal("0.001"))


def _qty_kg(value):
    # A converted (man) line multiplies a 6-decimal quantity by a 3-decimal
    # kg-per-man factor, so the product can carry up to 9 decimals: the wire
    # value is capped at 4 decimals, rounding HALF UP. Never applied to a
    # non-man line, whose quantity keeps going through _qty untouched.
    return _dec(value).quantize(Decimal("0.0001"), rounding=ROUND_HALF_UP)


def format_rate(rate):
    text = str(rate).strip()
    if not text:
        return ""
    if text.endswith("%"):
        return text
    try:
        quantized = _dec(text).quantize(Decimal("0.01"))
    except InvalidOperation:
        # Literal markers such as "Exempt" are sent to FBR exactly as stored.
        return text
    if quantized == quantized.to_integral():
        return f"{int(quantized)}%"
    return f"{quantized.normalize()}%"


def invoice_to_fbr_payload(invoice):
    company = invoice.company
    items = []
    for item in invoice.items.all():
        # Man lines send the frozen kg snapshot + "KG"; every other line is
        # returned exactly as stored (item.quantity, item.uom) so its payload
        # stays byte-for-byte identical to before this feature.
        payload_quantity, payload_uom = item.fbr_quantity_and_uom()
        payload_quantity = (
            _qty_kg(payload_quantity)
            if item.is_converted_line
            else _qty(payload_quantity)
        )
        # Final safety gate: FBR has no "man" uoM. If a line's outgoing unit
        # still normalises to man it means the snapshot never converted it —
        # block the submission rather than send a unit FBR will reject.
        if normalize_unit(payload_uom) is not None:
            raise LocalValidationError(
                [
                    f"Line '{item.product_description}' still uses the unit "
                    f"'{payload_uom}', which FBR does not accept. Re-save the "
                    "invoice so it can be converted to kg before submission."
                ]
            )
        value = _money(item.value_sales_excluding_tax)
        tax = _money(item.sales_tax)
        further = _money(item.further_tax)
        extra = _money(item.extra_tax)
        fed = _money(item.fed_payable)
        discount = _money(item.discount)
        withheld = _money(item.sales_tax_withheld_at_source)
        is_third_schedule = requires_unit_retail_price(item.sale_type)
        if is_third_schedule:
            parsed_rate = parse_rate_description(item.rate)
            if not parsed_rate or parsed_rate["kind"] != "percentage":
                raise LocalValidationError(
                    [
                        "3rd Schedule Goods requires an FBR percentage rate."
                    ]
                )
            if not item.unit_retail_price or item.unit_retail_price <= 0:
                raise LocalValidationError(
                    ["3rd Schedule Goods requires a per-unit retail price."]
                )
            calculated = compute_third_schedule_line(
                unit_selling_price_excl_tax=item.unit_price,
                quantity=item.quantity,
                unit_retail_price=item.unit_retail_price,
                is_retail_price_tax_inclusive=item.is_retail_price_tax_inclusive,
                tax_rate_percent=parsed_rate["percent"],
                fed_payable=item.fed_payable or Decimal("0"),
                discount=item.discount or Decimal("0"),
            )
            value = calculated["value_sales_excluding_tax"]
            tax = calculated["sales_tax"]
            further = calculated["further_tax"]
            extra = calculated["extra_tax"]
            # FBR's SN008 sample sends extraTax as "0" while error 0091 says
            # it must be empty; we send "" – confirm in sandbox.
            fed = calculated["fed_payable"]
            discount = calculated["discount"]
            total = calculated["total_values"]
            fixed_notified_value = calculated[
                "fixed_notified_value_or_retail_price"
            ]
        else:
            # totalValues is the sum of the rounded wire components, not the
            # rounded stored total: amounts are stored with six decimals, and
            # rounding each part separately and the total separately can differ by
            # a paisa or two. The invoice must add up on the wire, which is what
            # both FBR and fbr.payload_validator check.
            total = value + tax + further + extra + fed - discount - withheld
            fixed_notified_value = _dec(
                item.fixed_notified_value_or_retail_price
            )
        entry = {
            "hsCode": item.hs_code,
            "productDescription": item.product_description,
            "rate": format_rate(item.rate),
            "uoM": payload_uom,
            "quantity": payload_quantity,
            "totalValues": total,
            "valueSalesExcludingST": value,
            "fixedNotifiedValueOrRetailPrice": fixed_notified_value,
            "salesTaxApplicable": tax,
            "salesTaxWithheldAtSource": withheld,
            "extraTax": extra,
            "furtherTax": further,
            "fedPayable": fed,
            "discount": discount,
            "saleType": sale_type_payload_value(item.sale_type),
        }
        # Optional string fields are omitted when empty — never sent as "".
        if (item.sro_schedule_no or "").strip():
            entry["sroScheduleNo"] = item.sro_schedule_no
        if (item.sro_item_serial_no or "").strip():
            entry["sroItemSerialNo"] = item.sro_item_serial_no
        items.append(entry)
    payload = {
        "invoiceType": INVOICE_TYPE_MAP.get(invoice.invoice_type, invoice.invoice_type),
        "invoiceDate": invoice.invoice_date.isoformat(),
        "sellerNTNCNIC": company.ntn,
        "sellerBusinessName": company.legal_name,
        "sellerProvince": company.province,
        "sellerAddress": company.address,
        "buyerBusinessName": invoice.buyer_business_name,
        "buyerProvince": invoice.buyer_province,
        "buyerAddress": invoice.buyer_address,
        "buyerRegistrationType": invoice.buyer_registration_type,
        # No "scenarioId" here: per the FBR DI API v1.12 spec it is required
        # for sandbox testing only and must never be sent for real invoices.
        "items": items,
    }
    # buyerNTNCNIC is conditional: sent only when populated (unregistered
    # buyers may omit it), never sent as "".
    if (invoice.buyer_ntn_cnic or "").strip():
        payload["buyerNTNCNIC"] = invoice.buyer_ntn_cnic
    # invoiceRefNo is conditional: sent only when populated. For debit/credit
    # notes the payload validator rejects a missing/empty reference.
    if (invoice.invoice_ref_no or "").strip():
        payload["invoiceRefNo"] = invoice.invoice_ref_no
    return payload
