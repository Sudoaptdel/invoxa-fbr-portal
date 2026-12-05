"""Single source of truth for user units FBR does not recognise.

A cotton-industry client sells by the "man". The weight of 1 man is NOT
fixed: every product carries its own kg-per-man value (some customers
use 37.324 kg, not 40). FBR has no "man" uoM, so every quantity that
leaves the portal for FBR must be in kg while the client-facing screens
and PDF keep the entered man quantity and per-man rate.

DEFAULT_KG_PER_MAN below is the only 40 in the project and it is only
ever a form prefill / last-resort fallback: real conversions use the
per-product value copied into each invoice line's snapshot.

Everything here is Decimal only; a float never touches a quantity.

MIRRORS: the inline scripts in templates/invoices/create.html and
templates/products/form.html restate the alias set for their live
client-side hints only (they read the per-product factor from the page
data, never from a hard-coded number). The server stays the authority.
"""

from decimal import Decimal

# normalised alias -> canonical unit it converts to
UNIT_ALIASES = {
    "man": "kg",
    "mann": "kg",
    "maund": "kg",
    "mund": "kg",
    # Urdu spelling the cotton trade types into the UoM box.
    "من": "kg",
}

# canonical units that need converting before they reach FBR. The
# multiplier is NOT stored here any more: it is a per-product setting
# (Product.kg_per_man) snapshotted onto every invoice line.
CONVERTIBLE_UNITS = {"kg"}

# The single suggested default (product form prefill + agent/import
# fallback only). Per-product values override it everywhere real data
# is converted.
DEFAULT_KG_PER_MAN = Decimal("40")

# Value written to the FBR payload uoM field for converted lines. This is
# the exact string the existing kg products already send (see
# fbr.payload_validator.VALID_UOMS, which accepts both "KG" and "Kg").
FBR_CANONICAL_UNITS = {
    "kg": "KG",
}

# The entered-unit spellings that normalise to man, exposed so Python
# callers (forms, templates) mirror the JS lists from one source.
MAN_UNIT_ALIASES = tuple(
    alias for alias, canonical in UNIT_ALIASES.items() if canonical == "kg"
)


def normalize_unit(text):
    """Trim + casefold an entered unit; return the canonical unit
    ("kg" for man and its aliases) or None when no conversion applies.
    Any other text (kg, pcs, "") is never a conversion candidate."""
    key = str(text or "").strip().casefold()
    canonical = UNIT_ALIASES.get(key)
    return canonical if canonical in CONVERTIBLE_UNITS else None


def conversion_factor(entered_unit, kg_per_man=None):
    """Decimal multiplier for a convertible entered unit, or None when the
    unit converts to nothing (i.e. is sent to FBR exactly as entered).

    The per-product kg_per_man wins whenever it is a positive value;
    DEFAULT_KG_PER_MAN is the fallback for lines that have none."""
    if normalize_unit(entered_unit) is None:
        return None
    if kg_per_man is not None and str(kg_per_man).strip() != "":
        factor = Decimal(str(kg_per_man))
        if factor > 0:
            return factor
    return DEFAULT_KG_PER_MAN


def fbr_unit(entered_unit):
    """The FBR wire uoM a convertible unit maps to ("KG" for man and its
    aliases), or None when the unit needs no conversion."""
    canonical = normalize_unit(entered_unit)
    return FBR_CANONICAL_UNITS.get(canonical) if canonical else None


def to_fbr_quantity(entered_qty, entered_unit, kg_per_man=None):
    """Return (quantity, uoM) for the FBR payload.

    Convertible units come back in kg (entered qty x the per-product
    kg_per_man, DEFAULT_KG_PER_MAN as fallback) with the FBR wire uoM;
    everything else is returned completely unchanged so non-man payloads
    stay byte-for-byte identical to before this feature existed.
    """
    factor = conversion_factor(entered_unit, kg_per_man)
    if factor is None:
        return entered_qty, entered_unit
    canonical = normalize_unit(entered_unit)
    return Decimal(entered_qty) * factor, FBR_CANONICAL_UNITS[canonical]


def to_display_quantity(entered_qty, entered_unit, kg_per_man=None):
    """Quantity in the converted display unit, or None when the unit does
    not convert. Used by any view that must show what was sent to FBR
    (kg) instead of the raw man count."""
    factor = conversion_factor(entered_unit, kg_per_man)
    if factor is None:
        return None
    return Decimal(entered_qty) * factor
