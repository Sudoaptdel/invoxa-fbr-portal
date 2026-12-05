import re
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP


_PERCENT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*%\s*$")
_FIXED_RE = re.compile(r"^\s*Rs\.\s*(\d+(?:\.\d+)?)\s*$", re.IGNORECASE)
_COMPOUND_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)?)\s*%\s+along with rupees\s+"
    r"(\d+(?:\.\d+)?)\s+per kilogram\s*$",
    re.IGNORECASE,
)
_LEGACY_PERCENT_RE = re.compile(r"^\s*(\d+(?:\.\d+)?)\s*$")


def parse_rate_description(description):
    """Return a typed Decimal rate, or None when FBR's wording is unknown."""
    text = str(description or "").strip()
    if text.casefold() == "exempt":
        return {"kind": "exempt", "percent": Decimal("0")}
    match = _PERCENT_RE.fullmatch(text) or _LEGACY_PERCENT_RE.fullmatch(text)
    if match:
        return {"kind": "percentage", "percent": Decimal(match.group(1))}
    match = _FIXED_RE.fullmatch(text)
    if match:
        return {"kind": "fixed", "amount": Decimal(match.group(1))}
    match = _COMPOUND_RE.fullmatch(text)
    if match:
        return {
            "kind": "compound",
            "percent": Decimal(match.group(1)),
            "per_kg": Decimal(match.group(2)),
        }
    return None


def calculate_sales_tax(
    *,
    rate_description,
    value_excluding_tax,
    quantity,
):
    parsed = parse_rate_description(rate_description)
    if parsed is None:
        return None
    kind = parsed["kind"]
    if kind == "exempt":
        return Decimal("0")
    if kind == "fixed":
        return parsed["amount"] * quantity
    if kind == "compound":
        return (
            value_excluding_tax * parsed["percent"] / Decimal("100")
            + parsed["per_kg"] * quantity
        )
    return value_excluding_tax * parsed["percent"] / Decimal("100")


def compute_third_schedule_line(
    *,
    unit_selling_price_excl_tax,
    quantity,
    unit_retail_price,
    is_retail_price_tax_inclusive,
    tax_rate_percent,
    fed_payable,
    discount,
):
    cents = Decimal("0.01")
    value_sales_excluding_tax = (
        unit_selling_price_excl_tax * quantity
    ).quantize(cents, rounding=ROUND_HALF_UP)
    if is_retail_price_tax_inclusive:
        unit_retail_excl_tax = unit_retail_price / (
            Decimal("1") + tax_rate_percent / Decimal("100")
        )
    else:
        unit_retail_excl_tax = unit_retail_price
    fixed_notified_value_or_retail_price = (
        unit_retail_excl_tax * quantity
    ).quantize(cents, rounding=ROUND_HALF_UP)
    sales_tax = (
        fixed_notified_value_or_retail_price
        * tax_rate_percent
        / Decimal("100")
    ).quantize(cents, rounding=ROUND_HALF_UP)
    rounded_fed_payable = fed_payable.quantize(cents, rounding=ROUND_HALF_UP)
    rounded_discount = discount.quantize(cents, rounding=ROUND_HALF_UP)
    total_values = (
        value_sales_excluding_tax
        + sales_tax
        + fed_payable
        - discount
    ).quantize(cents, rounding=ROUND_HALF_UP)
    return {
        "value_sales_excluding_tax": value_sales_excluding_tax,
        "fixed_notified_value_or_retail_price": fixed_notified_value_or_retail_price,
        "sales_tax": sales_tax,
        "further_tax": Decimal("0"),
        "extra_tax": "",
        "fed_payable": rounded_fed_payable,
        "discount": rounded_discount,
        "total_values": total_values,
    }
