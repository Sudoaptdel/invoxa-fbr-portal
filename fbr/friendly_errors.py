FRIENDLY_FBR_ERRORS = {
    "0007": "Sale type does not match the seller's registration.",
    "0013": "Sale type is missing or invalid.",
    "0162": "Sale type is missing or invalid.",
    "0050": "For Cotton ginners, withholding must equal sales tax or be zero.",
    "0052": "The HS code does not match the sale type.",
    "0056": "The buyer is not in the steel sector.",
    "0091": "Extra tax must be empty for this sale type.",
    "0093": (
        "This sale type is not allowed for your business activity; consider "
        "turning it off in Settings > Sale Type."
    ),
    "0163": (
        "This sale type is not allowed for your business activity; consider "
        "turning it off in Settings > Sale Type."
    ),
    "0100": "Cotton ginners requires a registered buyer.",
    "0101": "Use Toll Manufacturing for steel.",
    "0102": "Tax must be calculated from the retail price.",
    "0164": "Only KWH is allowed for this HS code.",
}


def friendly_fbr_error(code, raw_message):
    code = str(code or "")
    return FRIENDLY_FBR_ERRORS.get(code, raw_message or "FBR could not process this invoice.")


def fbr_error_details(code, raw_message):
    return {
        "code": str(code or ""),
        "message": str(raw_message or ""),
        "friendly": friendly_fbr_error(code, raw_message),
    }
