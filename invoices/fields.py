"""Single source of truth for every field that can appear on a printed invoice.

One registry entry per printable field: key, label, group, default visibility
and a `required` flag for data that FBR mandates on a tax invoice. The Invoice
Settings UI, server-side validation, BOTH PDF templates and the live preview
all read from here, so adding a future field is a one-line change.

Display-only by contract: nothing in this module may ever influence
calculations, stored totals, the FBR payload or the QR content — only whether
an element is rendered on the PDF.

Storage model (Company):
- `invoice_field_visibility` (JSON) holds ONLY the keys that differ from the
  registry default. Unknown or missing keys fall back to the default, and
  required fields are forced visible at render time no matter what is stored.
- `post_fee` is the one legacy exception: it is backed by the existing
  ``Company.include_post_fee`` column (single source of truth — the Invoice
  Settings page moved the control, it did not duplicate the data).
"""

from dataclasses import dataclass


@dataclass(frozen=True)
class InvoiceField:
    key: str
    label: str
    group: str
    default: bool = True
    required: bool = False
    # True when the value lives in its own Company column instead of the
    # JSON visibility overrides (currently only the Post Fee toggle).
    backed_by_company_attr: str = ""
    # Tooltip shown next to a locked switch; only used when required=True.
    lock_reason: str = "Required by FBR on a tax invoice — cannot be hidden"


GROUP_HEADER = "header"
GROUP_BUYER = "buyer_reference"
GROUP_ITEMS = "items"
GROUP_TOTALS = "totals_footer"

FIELD_GROUP_LABELS = {
    GROUP_HEADER: "Header",
    GROUP_BUYER: "Buyer & Reference",
    GROUP_ITEMS: "Items table columns",
    GROUP_TOTALS: "Totals & footer",
}

# Locked fields render as always-ON switches with a lock tooltip and are
# forced True server-side even by a crafted request. Most are legal FBR
# tax-invoice requirements (QR code, FBR invoice ID, seller/buyer NTN/CNIC,
# invoice number, description/HS code, quantity, tax amounts, grand total);
# the Invoxa contact line is locked by product decision instead.
INVOICE_FIELDS = (
    # --- Header -----------------------------------------------------
    InvoiceField("company_address", "Company address", GROUP_HEADER),
    InvoiceField("company_email", "Company email", GROUP_HEADER),
    InvoiceField("company_ntn", "Company NTN / CNIC", GROUP_HEADER, required=True),
    InvoiceField("company_strn", "Company STRN", GROUP_HEADER),
    InvoiceField("company_province", "Company province", GROUP_HEADER),
    InvoiceField("company_logo", "Company logo", GROUP_HEADER),
    InvoiceField("fbr_qr", "FBR QR code", GROUP_HEADER, required=True),
    InvoiceField("fbr_logo", "FBR logo", GROUP_HEADER),
    # --- Buyer & Reference ----------------------------------------
    InvoiceField("buyer_address", "Buyer address", GROUP_BUYER),
    InvoiceField("buyer_ntn_cnic", "Buyer NTN / CNIC", GROUP_BUYER, required=True),
    InvoiceField("buyer_strn", "Buyer STRN", GROUP_BUYER),
    InvoiceField("buyer_province", "Buyer province", GROUP_BUYER),
    InvoiceField("invoice_number", "Invoice number", GROUP_BUYER, required=True),
    InvoiceField("invoice_date", "Invoice date", GROUP_BUYER, required=True),
    InvoiceField("fbr_invoice_id", "FBR Invoice ID", GROUP_BUYER, required=True),
    InvoiceField("created_by", "Created by (workstation)", GROUP_BUYER),
    # --- Items table columns ---------------------------------------
    InvoiceField("hs_code", "HS Code line", GROUP_ITEMS, required=True),
    InvoiceField("units", "Units / Quantity", GROUP_ITEMS, required=True),
    InvoiceField("uom", "UoM", GROUP_ITEMS),
    InvoiceField("rate", "Rate", GROUP_ITEMS),
    InvoiceField("value_excl_tax", "Value Excluding Sales Tax", GROUP_ITEMS, required=True),
    InvoiceField("st_percent", "Sales Tax %", GROUP_ITEMS),
    InvoiceField("st_value", "Sales Tax Value", GROUP_ITEMS, required=True),
    InvoiceField("further_tax", "Further Tax", GROUP_ITEMS),
    InvoiceField("extra_tax", "Extra Tax", GROUP_ITEMS),
    InvoiceField("discount", "Discount", GROUP_ITEMS),
    InvoiceField("value_incl_tax", "Value including Sales Tax", GROUP_ITEMS, required=True),
    InvoiceField("sale_type", "Sale type line", GROUP_ITEMS),
    InvoiceField("kg_note", "Man-to-kg note", GROUP_ITEMS),
    # --- Totals & footer -------------------------------------------
    InvoiceField(
        "post_fee",
        "Include Post Fee",
        GROUP_TOTALS,
        default=False,
        backed_by_company_attr="include_post_fee",
    ),
    InvoiceField("amount_in_words", "Amount in Words", GROUP_TOTALS),
    InvoiceField("footer_note", "System-generated note", GROUP_TOTALS),
    # Locked by product decision (not by FBR law): every invoice keeps the
    # Invoxa contact line, hence its own honest lock tooltip wording.
    InvoiceField(
        "footer_contact",
        "Invoxa contact line",
        GROUP_TOTALS,
        required=True,
        lock_reason="Always printed so every invoice keeps its Invoxa contact details — cannot be turned off",
    ),
)

FIELDS_BY_KEY = {field.key: field for field in INVOICE_FIELDS}
FIELD_KEYS = frozenset(FIELDS_BY_KEY)

# Required fields are always rendered; overrides for them are ignored.
OPTIONAL_KEYS = frozenset(k for k, f in FIELDS_BY_KEY.items() if not f.required)


def registry_defaults():
    """Fresh dict of every registry key -> its default visibility."""
    return {field.key: field.default for field in INVOICE_FIELDS}


def clean_overrides(raw):
    """Validate a submitted {key: bool} mapping against the registry.

    Accepts only known keys with boolean-ish values, silently ignores
    unknown keys and anything not clearly boolean, and NEVER lets a request
    turn a required field off. Returns the surviving {key: bool} overrides.
    """
    cleaned = {}
    for key, value in (raw or {}).items():
        field = FIELDS_BY_KEY.get(key)
        if field is None or field.required:
            continue
        parsed = _as_bool(value)
        if parsed is None:
            continue
        cleaned[key] = parsed
    return cleaned


def _as_bool(value):
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in ("1", "true", "on", "yes"):
            return True
        if lowered in ("0", "false", "off", "no"):
            return False
    return None


def resolve_visibility(company=None, overrides=None):
    """Full {key: bool} render-time visibility for one company.

    Layering: registry default -> company JSON overrides -> explicit
    `overrides` (used by the live preview for unsaved form state) -> required
    fields forced True. The Post Fee toggle reads its stored value from
    ``company.include_post_fee`` so the pre-existing option stays the single
    source of truth.
    """
    show = registry_defaults()
    if company is not None:
        stored = getattr(company, "invoice_field_visibility", None)
        if isinstance(stored, dict):
            show.update(clean_overrides(stored))
        for field in INVOICE_FIELDS:
            if field.backed_by_company_attr:
                show[field.key] = bool(
                    getattr(company, field.backed_by_company_attr, False)
                )
    if overrides:
        show.update(clean_overrides(overrides))
    for field in INVOICE_FIELDS:
        if field.required:
            show[field.key] = True
    return show


def store_overrides(show):
    """Reduce a resolved visibility dict to what should be persisted.

    Only keys that differ from the registry default are stored (B3); the
    Post Fee value is returned separately because it lives in its own column.
    Returns (json_dict, post_fee_bool).
    """
    json_overrides = {}
    post_fee = registry_defaults()["post_fee"]
    for field in INVOICE_FIELDS:
        value = bool(show.get(field.key, field.default))
        if field.backed_by_company_attr:
            post_fee = value
            continue
        if value != field.default:
            json_overrides[field.key] = value
    return json_overrides, post_fee
