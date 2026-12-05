SUCCESS_CODES = {"00", "0", 0, "000"}


def validation_block(payload):
    if not isinstance(payload, dict):
        return {}
    return (
        payload.get("validationResponse")
        or payload.get("ValidationResponse")
        or payload
    )


def invoice_statuses(payload):
    block = validation_block(payload)
    statuses = block.get("invoiceStatuses") or block.get("InvoiceStatuses") or []
    return statuses if isinstance(statuses, list) else []


def status_code(payload):
    block = validation_block(payload)
    if "statusCode" in block:
        return block.get("statusCode")
    if "StatusCode" in block:
        return block.get("StatusCode")
    return None


def status_text(payload):
    block = validation_block(payload)
    return block.get("status") or block.get("Status") or ""


def error_code(payload):
    block = validation_block(payload)
    return str(block.get("errorCode") or block.get("ErrorCode") or "")


def error_message(payload):
    block = validation_block(payload)
    message = block.get("error") or block.get("Error") or ""
    for entry in invoice_statuses(payload):
        if not isinstance(entry, dict):
            continue
        line = entry.get("error") or entry.get("Error") or ""
        if line:
            message = f"{message} {line}".strip()
    return str(message)


def clean_fbr_invoice_number(value):
    if not value:
        return ""
    val = str(value).strip()
    if val.endswith("-1"):
        return val[:-2]
    return val


def extract_fbr_invoice_number(payload):
    keys = (
        "invoiceNo",
        "InvoiceNo",
        "invoiceNumber",
        "InvoiceNumber",
        "datedInvoiceNo",
        "fbrInvoiceNumber",
        "FBRInvoiceNumber",
    )
    for entry in invoice_statuses(payload):
        if not isinstance(entry, dict):
            continue
        for key in keys:
            value = str(entry.get(key) or "").strip()
            if value:
                return clean_fbr_invoice_number(value)
    block = validation_block(payload)
    if isinstance(block, dict):
        for key in keys:
            value = str(block.get(key) or "").strip()
            if value:
                return clean_fbr_invoice_number(value)
    return ""


def is_successful(payload, http_status):
    if http_status != 200:
        return False
    code = status_code(payload)
    text = str(status_text(payload)).lower()
    if error_code(payload) and str(error_code(payload)) not in {"", "00", "0"}:
        if code not in SUCCESS_CODES and text not in {"valid", "success", "ok"}:
            return False
    if code in SUCCESS_CODES:
        return True
    if text in {"valid", "success", "ok"}:
        return True
    statuses = invoice_statuses(payload)
    if statuses:
        return all(
            str(entry.get("statusCode") or entry.get("StatusCode") or "")
            in {"00", "0", "000"}
            for entry in statuses
            if isinstance(entry, dict)
        )
    return False
