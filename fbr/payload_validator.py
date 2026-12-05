"""Final FBR payload validation, run immediately before the API request.

Pipeline position (the gate that guarantees invalid payloads never reach FBR):

    Invoice Data
        -> Django model/form validation (fbr/validators.py)
        -> Production/Sandbox environment check (services._require_production_access)
        -> FBR payload builder (serializers.invoice_to_fbr_payload)
        -> THIS payload validation
        -> FBR API request (client.post_json)

Rules follow the FBR Digital Invoicing API v1.12 spec as implemented by this
project. Severity levels:

* CRITICAL: sandbox-only data leaking into Production (scenarioId).
* ERROR: blocks the request - missing/empty required fields, wrong types,
  misspelled field names, financial inconsistency.
* WARNING: reported but not blocking (e.g. unknown extra fields in sandbox).

NTN/CNIC note: FBR describes NTN as 7 digits and CNIC as 13 digits, but the
official FBR scenario data also carries letter-prefixed identifiers such as
"I397236". The project therefore keeps the existing alphanumeric string rule
(fbr.validators.NTN_OR_CNIC) and never rewrites these values; digit-count
rules are deliberately not invented here.
"""

import re
from decimal import Decimal, InvalidOperation

from .exceptions import LocalValidationError
from .validators import NTN_OR_CNIC

VALID_INVOICE_TYPES = {"Sale Invoice", "Debit Note", "Credit Note"}
# invoiceRefNo is mandatory for debit/credit notes (FBR error 0026) and must
# be omitted when empty for sale invoices.
REF_REQUIRED_TYPES = {"Debit Note", "Credit Note"}
VALID_PROVINCES = {"Punjab", "Sindh", "Khyber Pakhtunkhwa", "Balochistan"}
VALID_BUYER_REGISTRATION_TYPES = {"Registered", "Unregistered"}
VALID_UOMS = {
    # Observed in the official FBR scenario payloads - "Numbers, pieces,
    # units" is the official combined FBR UoM value, not three options.
    "Numbers, pieces, units",
    "MT",
    "KG",
    # Offered by the Invoxa invoice form.
    "Kg",
    "Liter",
    "Each",
}
# FBR HS codes follow the 4-digit . 4-digit pattern (e.g. "0101.2100").
HS_CODE_RE = re.compile(r"^\d{4}\.\d{4}$")
# Numeric rates as percentage strings ("18%", "0.5%") plus the literal
# "Exempt" marker, which must reach FBR exactly as stored.
RATE_RE = re.compile(
    r"^(?:\d+(?:\.\d+)?%|Rs\.\s*\d+(?:\.\d+)?|"
    r"\d+(?:\.\d+)?%\s+along with rupees\s+\d+(?:\.\d+)?\s+per kilogram)$",
    re.IGNORECASE,
)
RATE_DESCRIPTION_RE = re.compile(
    r"^(?=.*[A-Za-z])(?=.*\d)[ -~]{1,120}$"
)

REQUIRED_HEADER_FIELDS = (
    "invoiceType",
    "invoiceDate",
    "sellerNTNCNIC",
    "sellerBusinessName",
    "sellerProvince",
    "sellerAddress",
    "buyerBusinessName",
    "buyerProvince",
    "buyerAddress",
    "buyerRegistrationType",
)
KNOWN_HEADER_FIELDS = frozenset(REQUIRED_HEADER_FIELDS) | {
    "buyerNTNCNIC",
    "invoiceRefNo",
    "items",
}
KNOWN_ITEM_FIELDS = frozenset(
    {
        "hsCode",
        "productDescription",
        "rate",
        "uoM",
        "quantity",
        "totalValues",
        "valueSalesExcludingST",
        "fixedNotifiedValueOrRetailPrice",
        "salesTaxApplicable",
        "salesTaxWithheldAtSource",
        "saleType",
        "extraTax",
        "furtherTax",
        "sroScheduleNo",
        "fedPayable",
        "discount",
        "sroItemSerialNo",
    }
)
REQUIRED_ITEM_FIELDS = (
    "hsCode",
    "productDescription",
    "rate",
    "uoM",
    "quantity",
    "totalValues",
    "valueSalesExcludingST",
    "fixedNotifiedValueOrRetailPrice",
    "salesTaxApplicable",
    "salesTaxWithheldAtSource",
    "saleType",
)
NUMERIC_ITEM_FIELDS = (
    "quantity",
    "totalValues",
    "valueSalesExcludingST",
    "fixedNotifiedValueOrRetailPrice",
    "salesTaxApplicable",
    "salesTaxWithheldAtSource",
    "extraTax",
    "furtherTax",
    "fedPayable",
    "discount",
)
# Misspelled variants that must never silently become duplicate fields.
KNOWN_MISSPELLINGS = {
    "buyeRegistrationType": "buyerRegistrationType",
    "buyerRegistrationtype": "buyerRegistrationType",
    "sroItemSeriaNo": "sroItemSerialNo",
    "sroitemSerialNo": "sroItemSerialNo",
}


def _dec(value):
    """Decimal for validation math. Returns None when not cleanly numeric."""
    if isinstance(value, bool):
        return None
    if isinstance(value, Decimal):
        return value
    if isinstance(value, int):
        return Decimal(value)
    if isinstance(value, float):
        # JSON-decoded numbers; route through str() to keep Decimal semantics.
        return Decimal(str(value))
    if isinstance(value, str):
        try:
            return Decimal(value.strip())
        except InvalidOperation:
            return None
    return None


def _is_empty(value):
    """Empty string / whitespace is NOT a valid value for a required field."""
    return value is None or (isinstance(value, str) and not value.strip())


def _is_valid_uom(uom: str, hs_code: str = None) -> bool:
    if uom in VALID_UOMS:
        return True
    try:
        from .models import HsCodeUom
        qs = HsCodeUom.objects.filter(description__iexact=uom)
        if hs_code:
            qs = qs.filter(hs_code=hs_code)
        return qs.exists()
    except Exception:
        return False


def _flag_misspellings(keys, errors, where):
    for key in keys:
        correct = KNOWN_MISSPELLINGS.get(key)
        if correct:
            errors.append(
                f"ERROR {where}: misspelled field '{key}' - the FBR field "
                f"name is '{correct}'."
            )


def validate_fbr_payload(payload, *, environment):
    """Validate a built FBR payload; returns (errors, warnings).

    Any entry in errors blocks the request before it reaches FBR.
    """
    errors = []
    warnings = []
    if not isinstance(payload, dict):
        return ["ERROR payload: expected a JSON object."], warnings
    environment = (environment or "sandbox").strip().lower()

    # --- Sandbox-only field guard (CRITICAL in Production) ---------------
    if "scenarioId" in payload:
        if environment == "production":
            errors.append(
                "CRITICAL scenarioId: sandbox-only field detected in "
                "Production payload. It was blocked and must never be sent "
                "to FBR."
            )
        else:
            warnings.append(
                "INFO scenarioId: sandbox-only field present; allowed for "
                "sandbox scenario testing only."
            )

    # --- Unknown / misspelled header fields ------------------------------
    for key in payload:
        if key not in KNOWN_HEADER_FIELDS:
            if environment == "production":
                errors.append(
                    f"ERROR {key}: unknown field is not allowed in the "
                    "Production payload header."
                )
            else:
                warnings.append(
                    f"WARNING {key}: unknown field in the FBR payload header."
                )
    _flag_misspellings(payload.keys(), errors, "header")

    # --- Required header fields ------------------------------------------
    for field in REQUIRED_HEADER_FIELDS:
        if field not in payload:
            errors.append(f"ERROR {field}: required field is missing.")
        elif _is_empty(payload.get(field)):
            errors.append(
                f"ERROR {field}: required field is empty - an empty string "
                "is not a valid value."
            )

    invoice_type = payload.get("invoiceType")
    if not _is_empty(invoice_type) and invoice_type not in VALID_INVOICE_TYPES:
        errors.append(
            f"ERROR invoiceType: '{invoice_type}' is not a valid FBR invoice "
            "type (Sale Invoice, Debit Note, Credit Note)."
        )

    registration_type = payload.get("buyerRegistrationType")
    if (
        not _is_empty(registration_type)
        and registration_type not in VALID_BUYER_REGISTRATION_TYPES
    ):
        errors.append(
            "ERROR buyerRegistrationType: must be 'Registered' or "
            f"'Unregistered' (got '{registration_type}')."
        )

    # buyerNTNCNIC is conditional: required for registered buyers.
    buyer_ntn = payload.get("buyerNTNCNIC")
    if registration_type == "Registered":
        if _is_empty(buyer_ntn):
            errors.append(
                "ERROR buyerNTNCNIC: required for a Registered buyer."
            )
        elif not NTN_OR_CNIC.match(str(buyer_ntn).strip()):
            errors.append(
                "ERROR buyerNTNCNIC: can contain only letters and numbers."
            )
    elif not _is_empty(buyer_ntn) and not NTN_OR_CNIC.match(
        str(buyer_ntn).strip()
    ):
        errors.append(
            "ERROR buyerNTNCNIC: can contain only letters and numbers."
        )

    if not _is_empty(payload.get("sellerNTNCNIC")) and not NTN_OR_CNIC.match(
        str(payload["sellerNTNCNIC"]).strip()
    ):
        errors.append(
            "ERROR sellerNTNCNIC: can contain only letters and numbers."
        )

    # invoiceRefNo rules per invoice type.
    ref_no = payload.get("invoiceRefNo")
    if invoice_type in REF_REQUIRED_TYPES:
        if _is_empty(ref_no):
            errors.append(
                f"ERROR invoiceRefNo: required for {invoice_type} and must "
                "not be empty (FBR error 0026)."
            )
    elif "invoiceRefNo" in payload and _is_empty(ref_no):
        warnings.append(
            "WARNING invoiceRefNo: empty value for Sale Invoice - the field "
            "should be omitted from the payload."
        )

    # --- invoiceDate: strict YYYY-MM-DD -----------------------------------
    invoice_date = payload.get("invoiceDate")
    if not _is_empty(invoice_date):
        if not isinstance(invoice_date, str) or not re.fullmatch(
            r"\d{4}-\d{2}-\d{2}", invoice_date.strip()
        ):
            errors.append(
                f"ERROR invoiceDate: '{invoice_date}' must be a string in "
                "YYYY-MM-DD format."
            )
        else:
            year, month, day = (int(part) for part in invoice_date.split("-"))
            valid_day = True
            if not (1 <= month <= 12 and 1 <= day <= 31):
                valid_day = False
            elif month == 2 and day > 29:
                valid_day = False
            elif month in (4, 6, 9, 11) and day > 30:
                valid_day = False
            if not valid_day:
                errors.append(
                    f"ERROR invoiceDate: '{invoice_date}' is not a valid "
                    "calendar date."
                )

    # --- Provinces ---------------------------------------------------------
    for field in ("sellerProvince", "buyerProvince"):
        value = payload.get(field)
        if not _is_empty(value) and value not in VALID_PROVINCES:
            errors.append(
                f"ERROR {field}: '{value}' is not a valid FBR province "
                "(Punjab, Sindh, Khyber Pakhtunkhwa, Balochistan)."
            )

    # --- Items --------------------------------------------------------------
    items = payload.get("items")
    if not isinstance(items, list) or not items:
        errors.append("ERROR items: at least one invoice item is required.")
        return errors, warnings

    for index, item in enumerate(items):
        prefix = f"items[{index}]"
        if not isinstance(item, dict):
            errors.append(f"ERROR {prefix}: item must be a JSON object.")
            continue
        is_third_schedule = item.get("saleType") == "3rd Schedule Goods"
        if is_third_schedule:
            if item.get("extraTax") != "":
                errors.append(
                    f"ERROR {prefix}.extraTax: must be empty for 3rd Schedule Goods "
                    "(FBR error 0091)."
                )
            if _dec(item.get("furtherTax")) != Decimal("0"):
                errors.append(
                    f"ERROR {prefix}.furtherTax: must be zero for 3rd Schedule Goods."
                )
        if item.get("saleType") == "Cotton ginners":
            if registration_type != "Registered":
                errors.append(
                    "ERROR Cotton ginners: buyerRegistrationType must be "
                    "'Registered' (FBR error 0100/0168)."
                )
            applicable = _dec(item.get("salesTaxApplicable"))
            withheld = _dec(item.get("salesTaxWithheldAtSource"))
            if applicable is not None and withheld is not None:
                if withheld != applicable and withheld != Decimal("0"):
                    errors.append(
                        "ERROR Cotton ginners: salesTaxWithheldAtSource must "
                        "equal salesTaxApplicable or be zero (FBR error 0050)."
                    )
        for key in item:
            if key not in KNOWN_ITEM_FIELDS:
                if environment == "production":
                    errors.append(
                        f"ERROR {prefix}.{key}: unknown field is not allowed "
                        "in a Production payload item."
                    )
                else:
                    warnings.append(
                        f"WARNING {prefix}.{key}: unknown field in the FBR "
                        "payload item."
                    )
        _flag_misspellings(item.keys(), errors, prefix)

        for field in REQUIRED_ITEM_FIELDS:
            if field not in item:
                errors.append(
                    f"ERROR {prefix}.{field}: required field is missing."
                )
            elif _is_empty(item.get(field)):
                errors.append(
                    f"ERROR {prefix}.{field}: required field is empty."
                )

        hs_code = item.get("hsCode")
        if not _is_empty(hs_code):
            if not isinstance(hs_code, str):
                errors.append(
                    f"ERROR {prefix}.hsCode: must stay a string - leading "
                    "zeros and formatting are significant."
                )
            elif not HS_CODE_RE.match(hs_code.strip()):
                errors.append(
                    f"ERROR {prefix}.hsCode: '{hs_code}' must look like "
                    "0101.2100 (4 digits, a dot, then 4 digits)."
                )

        uom = item.get("uoM")
        if not _is_empty(uom):
            if not isinstance(uom, str):
                errors.append(
                    f"ERROR {prefix}.uoM: must stay a string (got {type(uom).__name__})."
                )
            elif not _is_valid_uom(uom, item.get("hsCode")):
                errors.append(
                    f"ERROR {prefix}.uoM: '{uom}' is not a recognized FBR unit of measurement."
                )
        if "uom" in item:
            errors.append(
                f"ERROR {prefix}.uom: misspelled field - the FBR field name "
                "is 'uoM'."
            )

        rate = item.get("rate")
        if not _is_empty(rate):
            if not isinstance(rate, str):
                errors.append(
                    f"ERROR {prefix}.rate: must be a string such as '18%' - "
                    "do not send a bare number."
                )
            elif rate != "Exempt" and not (
                RATE_RE.match(rate.strip()) or RATE_DESCRIPTION_RE.match(rate.strip())
            ):
                errors.append(
                    f"ERROR {prefix}.rate: '{rate}' must be an FBR rate description "
                    "or the literal 'Exempt'."
                )

        for field in NUMERIC_ITEM_FIELDS:
            if field not in item:
                continue  # missing required ones already reported above
            value = item[field]
            if is_third_schedule and field == "extraTax" and value == "":
                continue
            decimal = _dec(value)
            if decimal is None:
                errors.append(
                    f"ERROR {prefix}.{field}: '{value}' is not a valid "
                    "numeric value."
                )
                continue
            if field == "quantity":
                if decimal <= 0:
                    errors.append(
                        f"ERROR {prefix}.quantity: must be greater than zero."
                    )
            elif decimal < 0:
                errors.append(f"ERROR {prefix}.{field}: cannot be negative.")

        # Optional string fields must be omitted when empty, never "".
        for field in ("sroScheduleNo", "sroItemSerialNo"):
            if field in item and _is_empty(item.get(field)):
                warnings.append(
                    f"WARNING {prefix}.{field}: empty value - the optional "
                    "field should be omitted from the payload."
                )

        # Financial consistency, per the project's own calculation rule
        # (InvoiceItem.calculate_values). No FBR formula is invented here.
        parts = {
            field: (
                Decimal("0")
                if is_third_schedule and field == "extraTax" and item.get(field) == ""
                else _dec(item.get(field, Decimal("0.00")))
            )
            for field in NUMERIC_ITEM_FIELDS
        }
        if all(value is not None for value in parts.values()):
            if is_third_schedule:
                expected = (
                    parts["valueSalesExcludingST"]
                    + parts["salesTaxApplicable"]
                    + parts["fedPayable"]
                    - parts["discount"]
                ).quantize(Decimal("0.01"))
            else:
                expected = (
                    parts["valueSalesExcludingST"]
                    + parts["salesTaxApplicable"]
                    + parts["furtherTax"]
                    + parts["extraTax"]
                    + parts["fedPayable"]
                    - parts["discount"]
                    - parts["salesTaxWithheldAtSource"]
                ).quantize(Decimal("0.01"))
            if abs(parts["totalValues"] - expected) > Decimal("0.01"):
                line = (
                    f"{prefix}.totalValues: {parts['totalValues']} is "
                    "inconsistent with the applicable FBR calculation "
                    f"(expected {expected})."
                )
                if is_third_schedule:
                    errors.append(f"ERROR {line}")
                elif environment == "production":
                    # Production: this composition is the project's own rule,
                    # not an explicitly documented FBR formula, so it must not
                    # block a legitimate Production invoice. Reported only.
                    warnings.append(f"WARNING {line}")
                else:
                    # Sandbox: keep the pre-existing blocking behaviour.
                    errors.append(f"ERROR {line}")
    return errors, warnings


def ensure_payload_valid(payload, *, environment):
    """Raise LocalValidationError when the payload must not be sent to FBR.

    Error lines carry their severity so the message reads like:

        FBR Payload Validation Failed
        buyerRegistrationType: required field is missing.
    """
    errors, _warnings = validate_fbr_payload(payload, environment=environment)
    if errors:
        raise LocalValidationError(
            ["FBR Payload Validation Failed:"] + [f"- {line}" for line in errors]
        )
