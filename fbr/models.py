from django.conf import settings
from django.db import models
from django.utils import timezone

from companies.models import Company
from invoices.models import Invoice


class FBRSubmission(models.Model):
    class Kind(models.TextChoices):
        VALIDATE = "validate", "Validate"
        SUBMIT = "submit", "Submit"

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="fbr_submissions"
    )
    invoice = models.ForeignKey(
        Invoice, on_delete=models.CASCADE, related_name="fbr_submissions"
    )
    environment = models.CharField(max_length=20, default="sandbox")
    kind = models.CharField(max_length=20, choices=Kind.choices)
    request_payload = models.JSONField(default=dict)
    response_payload = models.JSONField(default=dict)
    http_status = models.PositiveIntegerField(null=True, blank=True)
    validation_status = models.CharField(max_length=40, blank=True)
    submission_status = models.CharField(max_length=40, blank=True)
    fbr_invoice_number = models.CharField(max_length=80, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.TextField(blank=True)
    submitted_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [
            models.Index(fields=["company", "invoice"]),
            models.Index(fields=["invoice", "kind"]),
        ]

    def save(self, *args, **kwargs):
        if self.fbr_invoice_number and self.fbr_invoice_number.endswith("-1"):
            self.fbr_invoice_number = self.fbr_invoice_number[:-2]
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.kind} {self.invoice_id} {self.environment}"


def current_environment():
    return getattr(settings, "FBR_ENVIRONMENT", "sandbox")


class FBRConnectionTest(models.Model):
    """Outcome of a sandbox connection test; never stores secrets."""

    class Status(models.TextChoices):
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"
        MANUAL_REVIEW = "manual_review", "Manual review"

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="fbr_connection_tests"
    )
    environment = models.CharField(max_length=20)
    status = models.CharField(max_length=20, choices=Status.choices)
    test_invoice_ref = models.CharField(max_length=60, blank=True)
    fbr_response_status = models.CharField(max_length=40, blank=True)
    fbr_invoice_number = models.CharField(max_length=80, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.TextField(blank=True)
    tested_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-tested_at"]
        indexes = [models.Index(fields=["company", "-tested_at"])]

    def __str__(self):
        return f"{self.company_id} {self.environment} {self.status}"


class FBRScenarioTest(models.Model):
    """Outcome of one admin-run sandbox scenario test; never stores secrets."""

    class Status(models.TextChoices):
        PASSED = "passed", "Passed"
        FAILED = "failed", "Failed"

    class Stage(models.TextChoices):
        LOCAL = "local", "Local checks"
        VALIDATION = "validation", "Validation"
        POSTING = "posting", "Posting"

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="fbr_scenario_tests"
    )
    scenario_id = models.CharField(max_length=10)
    status = models.CharField(max_length=20, choices=Status.choices)
    stage = models.CharField(max_length=20, choices=Stage.choices, blank=True)
    invoice_ref_no = models.CharField(max_length=80, blank=True)
    invoice_date = models.DateField(null=True, blank=True)
    validation_response = models.JSONField(default=dict)
    posting_response = models.JSONField(default=dict)
    fbr_invoice_number = models.CharField(max_length=80, blank=True)
    error_code = models.CharField(max_length=40, blank=True)
    error_message = models.TextField(blank=True)
    tested_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="fbr_scenario_tests",
    )
    tested_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-tested_at"]
        indexes = [
            models.Index(fields=["company", "scenario_id", "-tested_at"]),
        ]

    def __str__(self):
        return f"{self.company_id} {self.scenario_id} {self.status}"


class AdminAuditLog(models.Model):
    """Audit trail of admin actions on company FBR connections.

    Records who did what, when, and the outcome. API tokens are never
    written to this log.
    """

    class Action(models.TextChoices):
        SCENARIO_VALIDATION = "scenario_validation", "Scenario Validation"
        SCENARIO_POSTING = "scenario_posting", "Scenario Posting"
        CONNECTION_VERIFICATION = "connection_verification", "Connection Verification"

    admin_user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="fbr_admin_audit_logs",
    )
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="fbr_admin_audit_logs"
    )
    scenario_id = models.CharField(max_length=10, blank=True)
    action = models.CharField(max_length=40, choices=Action.choices)
    result = models.CharField(max_length=40, blank=True)
    detail = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]
        indexes = [models.Index(fields=["company", "-created_at"])]

    def __str__(self):
        return f"{self.action} {self.company_id} {self.result}"


class HsCodeUom(models.Model):
    """FBR HS-code-specific Unit of Measurement cache.

    Fetched from FBR endpoint: GET /pdi/v2/HS_UOM?hs_code=...&annexure_id=...
    """

    hs_code = models.CharField(max_length=20, db_index=True)
    annexure_id = models.IntegerField(default=1)
    uom_id = models.IntegerField()
    description = models.CharField(max_length=150)
    last_synced_at = models.DateTimeField(default=timezone.now)

    class Meta:
        ordering = ["description"]
        constraints = [
            models.UniqueConstraint(
                fields=["hs_code", "annexure_id", "uom_id"],
                name="unique_hscode_annexure_uom",
            )
        ]
        indexes = [
            models.Index(fields=["hs_code", "annexure_id"]),
        ]

    def __str__(self):
        return f"{self.hs_code} (Annex {self.annexure_id}) - {self.uom_id}: {self.description}"

