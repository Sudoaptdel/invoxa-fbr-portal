import secrets

from django.db import models
from django.utils import timezone

from companies.models import Company

from .crypto import decrypt_secret, encrypt_secret

# Catalog of scopes a company admin can grant to a key from the
# Integrations settings UI. Add a tuple here for each future integration —
# no other code needs to change to support it.
AVAILABLE_SCOPES = [
    ("bulk_import", "Bulk invoice import (agent sync)"),
]


class CompanyAPICredential(models.Model):
    """A scoped machine-to-machine API key/secret pair for one company.

    Generic by design: `scopes` decides which integration(s) a given key may
    call (e.g. ["bulk_import"]), so future integrations can reuse this same
    model/auth layer by checking a different scope string — no redesign
    needed.
    """

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="api_credentials"
    )
    # Optional friendly name so a company with several keys (e.g. one per
    # integration/agent) can tell them apart in the UI.
    label = models.CharField(max_length=100, blank=True)
    key = models.CharField(max_length=64, unique=True, editable=False)
    # NOTE: despite the name (kept for continuity with the original spec),
    # this stores a *reversible, encrypted* secret, not a one-way hash — see
    # integrations/crypto.py for why HMAC verification requires this.
    secret_hash = models.CharField(max_length=500, editable=False)
    scopes = models.JSONField(default=list)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    last_used_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "is_active"])]

    def __str__(self):
        return f"{self.label or self.key} ({self.company_id})"

    def has_scope(self, scope):
        return scope in (self.scopes or [])

    def get_secret(self):
        return decrypt_secret(self.secret_hash)

    @classmethod
    def generate(cls, *, company, scopes, label=""):
        """Create a new credential. Returns (instance, raw_secret).

        The raw secret is returned ONCE by design — callers must display it
        to the user immediately; it is never retrievable again afterward.
        """
        raw_key = secrets.token_hex(16)
        raw_secret = secrets.token_urlsafe(32)
        instance = cls.objects.create(
            company=company,
            label=label,
            key=raw_key,
            secret_hash=encrypt_secret(raw_secret),
            scopes=list(scopes),
        )
        return instance, raw_secret

    def regenerate_secret(self):
        """Rotate the secret in place (same key), immediately invalidating
        the old secret. Returns the new raw secret (shown once)."""
        raw_secret = secrets.token_urlsafe(32)
        self.secret_hash = encrypt_secret(raw_secret)
        self.save(update_fields=["secret_hash"])
        return raw_secret

    def mark_used(self):
        type(self).objects.filter(pk=self.pk).update(last_used_at=timezone.now())


class SyncLog(models.Model):
    """Audit trail of every request to an integration sync endpoint (e.g.
    the bulk-import agent), regardless of outcome — so a company admin can
    troubleshoot a misbehaving integration.

    `company` and `api_credential` are both nullable: a request with an
    invalid/unknown API key can fail before any company is resolvable at
    all, and a credential may be deleted later while its history should
    still be visible.
    """

    class RequestStatus(models.TextChoices):
        SUCCESS = "success", "Success"
        PARTIAL = "partial", "Partial"
        AUTH_FAILED = "auth_failed", "Auth failed"
        SERVER_ERROR = "server_error", "Server error"

    company = models.ForeignKey(
        Company,
        on_delete=models.CASCADE,
        null=True,
        blank=True,
        related_name="sync_logs",
    )
    api_credential = models.ForeignKey(
        CompanyAPICredential,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="sync_logs",
    )
    # The raw X-API-Key header value from the request. Kept even when it
    # doesn't resolve to any credential (wrong/revoked key) or the
    # credential is later deleted — purely for troubleshooting; this is
    # a public identifier, never the secret.
    attempted_api_key = models.CharField(max_length=64, blank=True)
    synced_at = models.DateTimeField(auto_now_add=True)
    agent_windows_username = models.CharField(max_length=150, blank=True)
    agent_local_ip = models.CharField(max_length=45, blank=True)
    request_status = models.CharField(max_length=20, choices=RequestStatus.choices)
    total_invoices_in_batch = models.IntegerField(default=0)
    created_count = models.IntegerField(default=0)
    updated_count = models.IntegerField(default=0)
    locked_fbr_submitted_count = models.IntegerField(default=0)
    validation_error_count = models.IntegerField(default=0)
    # The per-invoice results array returned to the client, capped at the
    # first 200 entries (with a "truncated": true flag) for unusually
    # large batches.
    raw_response_summary = models.JSONField(default=dict)

    class Meta:
        ordering = ["-synced_at"]
        indexes = [
            models.Index(fields=["company", "-synced_at"]),
            models.Index(fields=["request_status"]),
        ]

    @property
    def needs_attention(self):
        return self.locked_fbr_submitted_count > 0 or self.validation_error_count > 0

    def __str__(self):
        return f"{self.company_id} {self.request_status} {self.synced_at}"
