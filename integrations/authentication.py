"""Reusable machine-to-machine authentication for the Integration API.

Generic by design: `require_api_scope("some_scope")` returns a DRF
permission class enforcing the full auth/security scheme below, gated on
whichever scope string a future endpoint needs. No redesign required to
add a second integration — just pick a new scope name.

Scheme enforced (all required):
  - X-API-Key    resolves a `CompanyAPICredential`; must be active, and its
                 company must be active.
  - Scope check  the credential's `scopes` must include the endpoint's
                 required scope.
  - X-Timestamp  unix timestamp; rejected if more than 5 minutes from the
                 server's clock (replay protection).
  - X-Signature  hex HMAC-SHA256 over `X-Timestamp + raw request body`,
                 keyed with the credential's secret; compared with
                 `hmac.compare_digest`.
  - Rate limit   100 requests/minute per API key.

On success, `request.company` and `request.api_credential` are set for the
view to use, and `last_used_at` is updated.
"""

import hashlib
import hmac
import time

from django.core.cache import cache
from rest_framework import exceptions
from rest_framework.authentication import BaseAuthentication
from rest_framework.permissions import BasePermission

from .models import CompanyAPICredential

REPLAY_WINDOW_SECONDS = 5 * 60
RATE_LIMIT_PER_MINUTE = 100


class APIKeyAuthentication(BaseAuthentication):
    """No-op authenticator required only so DRF returns HTTP 401 (rather
    than 403) for credential/signature failures.

    All real authentication happens in `_ScopedAPIKeyPermission` below
    (which needs to run as a permission, not an authenticator, so it can
    also enforce per-endpoint scopes and rate limits). DRF's default
    exception handler downgrades `AuthenticationFailed` to 403 whenever a
    view has no registered authenticator with an `authenticate_header`, so
    this class exists purely to supply one.
    """

    def authenticate(self, request):
        return None

    def authenticate_header(self, request):
        return "ApiKey"


class _ScopedAPIKeyPermission(BasePermission):
    """Base permission implementing the header/signature/rate-limit checks.

    Do not use directly — use `require_api_scope(scope)` below, which binds
    `required_scope` for a specific endpoint.
    """

    required_scope = None

    def has_permission(self, request, view):
        credential = self._authenticate(request)
        if self.required_scope and not credential.has_scope(self.required_scope):
            raise exceptions.PermissionDenied(
                f"This API key does not have the '{self.required_scope}' scope."
            )
        self._enforce_rate_limit(credential)
        credential.mark_used()
        request.api_credential = credential
        request.company = credential.company
        return True

    def _authenticate(self, request):
        api_key = request.headers.get("X-API-Key")
        timestamp = request.headers.get("X-Timestamp")
        signature = request.headers.get("X-Signature")
        if not api_key or not timestamp or not signature:
            raise exceptions.AuthenticationFailed(
                "X-API-Key, X-Timestamp and X-Signature headers are all required."
            )

        try:
            credential = CompanyAPICredential.objects.select_related("company").get(
                key=api_key, is_active=True
            )
        except CompanyAPICredential.DoesNotExist:
            raise exceptions.AuthenticationFailed("Invalid or inactive API key.")

        if not credential.company.is_active:
            raise exceptions.AuthenticationFailed("Company account is inactive.")

        try:
            request_time = float(timestamp)
        except (TypeError, ValueError):
            raise exceptions.AuthenticationFailed(
                "X-Timestamp must be a unix timestamp (seconds)."
            )
        if abs(time.time() - request_time) > REPLAY_WINDOW_SECONDS:
            raise exceptions.AuthenticationFailed(
                "Request timestamp is expired or too far in the future."
            )

        raw_secret = credential.get_secret()
        signed_payload = timestamp.encode("utf-8") + request.body
        expected_signature = hmac.new(
            raw_secret.encode("utf-8"), signed_payload, hashlib.sha256
        ).hexdigest()
        if not hmac.compare_digest(expected_signature, signature):
            raise exceptions.AuthenticationFailed("Invalid request signature.")

        return credential

    def _enforce_rate_limit(self, credential):
        # Fixed-window counter per API key. Uses Django's cache framework;
        # for multi-process deployments, configure a shared cache backend
        # (e.g. Redis) so the limit is enforced globally rather than
        # per-process.
        bucket = int(time.time() // 60)
        cache_key = f"integrations:ratelimit:{credential.key}:{bucket}"
        cache.add(cache_key, 0, timeout=60)
        count = cache.incr(cache_key)
        if count > RATE_LIMIT_PER_MINUTE:
            raise exceptions.Throttled(
                detail=f"Rate limit exceeded ({RATE_LIMIT_PER_MINUTE} requests/minute)."
            )


def require_api_scope(scope):
    """Return a DRF permission class requiring `scope` on the API credential.

    Usage:
        class MyIntegrationView(APIView):
            authentication_classes = []
            permission_classes = [require_api_scope("some_scope")]
    """
    return type(
        f"RequireAPIScope_{scope}",
        (_ScopedAPIKeyPermission,),
        {"required_scope": scope},
    )
