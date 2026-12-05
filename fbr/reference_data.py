import hashlib
import logging
from datetime import date

from django.core.cache import cache

from .client import get_json

logger = logging.getLogger(__name__)

REFERENCE_BASE_URL = "https://gw.fbr.gov.pk"
CACHE_SECONDS = 24 * 60 * 60


def _cache_key(company, path, params):
    token = (getattr(company, "fbr_api_token", "") or "").strip()
    fingerprint = hashlib.sha256(token.encode("utf-8")).hexdigest()[:16]
    query = "&".join(f"{key}={params[key]}" for key in sorted(params))
    return f"fbr-reference:{company.pk}:{fingerprint}:{path}:{query}"


def _records(payload):
    if isinstance(payload, list):
        return [record for record in payload if isinstance(record, dict)]
    if isinstance(payload, dict):
        for key in ("data", "result", "results"):
            value = payload.get(key)
            if isinstance(value, list):
                return [record for record in value if isinstance(record, dict)]
    return []


def _get(company, path, params, *, cache_only=False):
    token = (getattr(company, "fbr_api_token", "") or "").strip()
    if not token:
        return None
    key = _cache_key(company, path, params)
    cached = cache.get(key, None)
    if cached is not None:
        return cached
    if cache_only:
        return None
    try:
        status, payload, _raw = get_json(
            f"{REFERENCE_BASE_URL}{path}", params=params, token=token
        )
        if status < 200 or status >= 300:
            logger.warning(
                "FBR reference lookup failed path=%s status=%s company=%s",
                path,
                status,
                company.pk,
            )
            return None
        records = _records(payload)
        cache.set(key, records, CACHE_SECONDS)
        return records
    except Exception:
        logger.exception(
            "FBR reference lookup failed path=%s company=%s", path, company.pk
        )
        return None


def _value(record, *keys):
    for key in keys:
        value = record.get(key)
        if value is not None:
            return value
    lowered = {str(key).lower(): value for key, value in record.items()}
    for key in keys:
        value = lowered.get(key.lower())
        if value is not None:
            return value
    return None


def _date_param(value):
    if isinstance(value, str):
        try:
            value = date.fromisoformat(value)
        except ValueError:
            return None
    if not isinstance(value, date):
        return None
    return value.strftime("%d-%b-%Y")


def _province_id(company, seller_province, *, cache_only=False):
    records = _get(company, "/pdi/v1/provinces", {}, cache_only=cache_only)
    if records is None:
        return None
    wanted = (seller_province or "").strip().casefold()
    for record in records:
        name = _value(record, "provinceName", "provinceDesc", "province")
        if str(name or "").strip().casefold() == wanted:
            return _value(record, "provinceCode", "provinceId", "province_id")
    logger.warning(
        "FBR province not found province=%s company=%s",
        seller_province,
        company.pk,
    )
    return None


def _described_items(records, id_keys, desc_keys):
    result = []
    for record in records:
        identifier = _value(record, *id_keys)
        description = _value(record, *desc_keys)
        if identifier is None or description is None:
            continue
        result.append({"id": str(identifier), "description": str(description)})
    return result


def sale_type_rates(
    company, sale_type, seller_province, invoice_date, *, cache_only=False
):
    date_text = _date_param(invoice_date)
    if not date_text:
        return None
    types = _get(
        company, "/pdi/v1/transtypecode", {}, cache_only=cache_only
    )
    if types is None:
        return None
    wanted = (sale_type or "").strip().casefold()
    transaction_type_id = None
    for record in types:
        description = _value(
            record, "transactioN_DESC", "transactionDesc", "transTypeDesc",
            "description",
        )
        if str(description or "").strip().casefold() == wanted:
            transaction_type_id = _value(
                record, "transactioN_TYPE_ID", "transTypeId", "transTypeID",
                "transactionTypeId",
            )
            break
    if transaction_type_id is None:
        logger.warning(
            "FBR sale type has no transaction type mapping sale_type=%s company=%s",
            sale_type,
            company.pk,
        )
        return None
    province_id = _province_id(
        company, seller_province, cache_only=cache_only
    )
    if province_id is None:
        return None
    records = _get(
        company,
        "/pdi/v2/SaleTypeToRate",
        {
            "date": date_text,
            "transTypeId": transaction_type_id,
            "originationSupplier": province_id,
        },
        cache_only=cache_only,
    )
    if records is None:
        return None
    result = []
    for record in records:
        rate_id = _value(record, "ratE_ID", "rateId", "rate_ID", "rate_id")
        description = _value(
            record, "ratE_DESC", "rateDesc", "rate_DESC", "rate_desc"
        )
        rate_value = _value(record, "ratE_VALUE", "rateValue", "rate_VALUE")
        if rate_id is not None and description is not None:
            result.append(
                {
                    "id": str(rate_id),
                    "description": str(description),
                    "value": "" if rate_value is None else str(rate_value),
                }
            )
    return result


def sro_schedules(
    company, rate_id, seller_province, invoice_date, *, cache_only=False
):
    date_text = _date_param(invoice_date)
    province_id = _province_id(
        company, seller_province, cache_only=cache_only
    )
    if not date_text or province_id is None:
        return None
    records = _get(
        company,
        "/pdi/v1/SroSchedule",
        {
            "rate_id": rate_id,
            "date": date_text,
            "origination_supplier_csv": province_id,
        },
        cache_only=cache_only,
    )
    if records is None:
        return None
    return _described_items(
        records,
        ("srO_ID", "sroId", "sro_ID", "sro_id"),
        ("srO_DESC", "sroDesc", "sro_DESC", "sro_desc"),
    )


def sro_items(company, sro_id, invoice_date, *, cache_only=False):
    if not isinstance(invoice_date, date):
        try:
            invoice_date = date.fromisoformat(invoice_date)
        except (TypeError, ValueError):
            return None
    records = _get(
        company,
        "/pdi/v2/SROItem",
        {"date": invoice_date.isoformat(), "sro_id": sro_id},
        cache_only=cache_only,
    )
    if records is None:
        return None
    return _described_items(
        records,
        ("srO_ITEM_ID", "sroItemId", "sro_ITEM_ID", "sro_item_id"),
        ("srO_ITEM_DESC", "sroItemDesc", "sro_ITEM_DESC", "sro_item_desc"),
    )


def hs_uoms(company, hs_code, *, cache_only=False):
    records = _get(
        company,
        "/pdi/v2/HS_UOM",
        {"hs_code": hs_code, "annexure_id": 3},
        cache_only=cache_only,
    )
    if records is None:
        return None
    return _described_items(
        records,
        ("uoM_ID", "uomId", "uoMId", "uom_id"),
        ("description", "uoM_DESC", "uomDesc", "uoM"),
    )
