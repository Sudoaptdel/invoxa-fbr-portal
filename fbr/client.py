import json
import ssl
from decimal import Decimal
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from django.conf import settings

from .exceptions import FBRAuthenticationError, FBRNetworkError, FBRResponseError


class DecimalEncoder(json.JSONEncoder):
    def default(self, o):
        if isinstance(o, Decimal):
            # FBR expects numeric fields as JSON numbers, not strings.
            # All arithmetic stays in Decimal upstream; conversion to float
            # happens only here, at wire-encoding time.
            return float(o)
        return super().default(o)


def _timeout():
    return int(getattr(settings, "FBR_TIMEOUT_SECONDS", 30))


def post_json(url, payload, token):
    """POST JSON to FBR. The company's token is only sent in the Authorization header."""
    body = json.dumps(payload, cls=DecimalEncoder).encode("utf-8")
    request = Request(
        url,
        data=body,
        method="POST",
        headers={
            "Content-Type": "application/json",
            "Accept": "application/json",
            "Authorization": f"Bearer {token}",
        },
    )
    try:
        with urlopen(
            request, timeout=_timeout(), context=ssl.create_default_context()
        ) as response:
            raw = response.read().decode("utf-8")
            http_status = response.status
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        if exc.code == 401:
            raise FBRAuthenticationError(
                "FBR rejected the integration credentials. Contact the portal administrator.",
                code="401",
                technical=f"HTTP 401 from {url}",
            ) from exc
        parsed = _parse_json(raw)
        return exc.code, parsed, raw
    except TimeoutError as exc:
        raise FBRNetworkError(
            "FBR did not respond in time. The invoice was not confirmed.",
            code="timeout",
            technical=str(exc),
        ) from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError):
            raise FBRNetworkError(
                "FBR did not respond in time. The invoice was not confirmed.",
                code="timeout",
                technical=str(reason),
            ) from exc
        raise FBRNetworkError(
            "Could not reach FBR. Please try again later.",
            code="connection",
            technical=str(reason),
        ) from exc
    except (ssl.SSLError, OSError) as exc:
        raise FBRNetworkError(
            "Network connection error while reaching FBR. Please try again later.",
            code="connection_reset",
            technical=f"{exc.__class__.__name__}: {exc}",
        ) from exc

    parsed = _parse_json(raw)
    if parsed is None and raw:
        raise FBRResponseError(
            "FBR returned a response that could not be read.",
            code="invalid_json",
            technical=raw[:500],
        )
    return http_status, parsed if parsed is not None else {}, raw


def get_json(url, params=None, token=None):
    """GET JSON from FBR with optional query params and Bearer token auth."""
    if params:
        from urllib.parse import urlencode

        url = f"{url}?{urlencode(params)}"

    headers = {"Accept": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"

    request = Request(
        url,
        method="GET",
        headers=headers,
    )
    try:
        with urlopen(
            request, timeout=_timeout(), context=ssl.create_default_context()
        ) as response:
            raw = response.read().decode("utf-8")
            http_status = response.status
    except HTTPError as exc:
        raw = exc.read().decode("utf-8", errors="replace") if exc.fp else ""
        if exc.code == 401:
            raise FBRAuthenticationError(
                "FBR rejected the integration credentials. Contact the portal administrator.",
                code="401",
                technical=f"HTTP 401 from {url}",
            ) from exc
        parsed = _parse_json(raw)
        return exc.code, parsed if parsed is not None else [], raw
    except TimeoutError as exc:
        raise FBRNetworkError(
            "FBR did not respond in time.",
            code="timeout",
            technical=str(exc),
        ) from exc
    except URLError as exc:
        reason = getattr(exc, "reason", exc)
        if isinstance(reason, TimeoutError):
            raise FBRNetworkError(
                "FBR did not respond in time.",
                code="timeout",
                technical=str(reason),
            ) from exc
        raise FBRNetworkError(
            "Could not reach FBR. Please try again later.",
            code="connection",
            technical=str(reason),
        ) from exc
    except (ssl.SSLError, OSError) as exc:
        raise FBRNetworkError(
            "Network connection error while reaching FBR. Please try again later.",
            code="connection_reset",
            technical=f"{exc.__class__.__name__}: {exc}",
        ) from exc

    parsed = _parse_json(raw)
    if parsed is None and raw:
        raise FBRResponseError(
            "FBR returned a response that could not be read.",
            code="invalid_json",
            technical=raw[:500],
        )
    return http_status, parsed if parsed is not None else [], raw


def _parse_json(raw):
    if not raw:
        return {}
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None
