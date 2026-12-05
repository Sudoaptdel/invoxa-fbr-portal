from django.contrib import admin

from .models import AdminAuditLog, FBRConnectionTest, FBRScenarioTest, FBRSubmission, HsCodeUom


@admin.register(FBRSubmission)
class FBRSubmissionAdmin(admin.ModelAdmin):
    list_display = (
        "invoice",
        "company",
        "kind",
        "environment",
        "http_status",
        "validation_status",
        "submission_status",
        "fbr_invoice_number",
        "created_at",
    )
    list_filter = ("kind", "environment", "submission_status", "validation_status")
    search_fields = ("fbr_invoice_number", "invoice__invoice_ref_no", "company__legal_name")
    readonly_fields = (
        "company",
        "invoice",
        "environment",
        "kind",
        "request_payload",
        "response_payload",
        "http_status",
        "validation_status",
        "submission_status",
        "fbr_invoice_number",
        "error_code",
        "error_message",
        "submitted_at",
        "created_at",
        "updated_at",
    )


@admin.register(FBRConnectionTest)
class FBRConnectionTestAdmin(admin.ModelAdmin):
    list_display = (
        "company",
        "environment",
        "status",
        "test_invoice_ref",
        "fbr_invoice_number",
        "error_code",
        "tested_at",
    )
    list_filter = ("status", "environment")
    search_fields = ("company__legal_name", "test_invoice_ref", "fbr_invoice_number")
    readonly_fields = (
        "company",
        "environment",
        "status",
        "test_invoice_ref",
        "fbr_response_status",
        "fbr_invoice_number",
        "error_code",
        "error_message",
        "tested_at",
    )


@admin.register(FBRScenarioTest)
class FBRScenarioTestAdmin(admin.ModelAdmin):
    list_display = (
        "company",
        "scenario_id",
        "status",
        "stage",
        "invoice_ref_no",
        "fbr_invoice_number",
        "tested_by",
        "tested_at",
    )
    list_filter = ("status", "stage", "scenario_id")
    search_fields = (
        "company__legal_name",
        "scenario_id",
        "invoice_ref_no",
        "fbr_invoice_number",
    )
    readonly_fields = (
        "company",
        "scenario_id",
        "status",
        "stage",
        "invoice_ref_no",
        "invoice_date",
        "validation_response",
        "posting_response",
        "fbr_invoice_number",
        "error_code",
        "error_message",
        "tested_by",
        "tested_at",
    )


@admin.register(AdminAuditLog)
class AdminAuditLogAdmin(admin.ModelAdmin):
    list_display = (
        "admin_user",
        "company",
        "action",
        "scenario_id",
        "result",
        "created_at",
    )
    list_filter = ("action", "result")
    search_fields = ("company__legal_name", "admin_user__email", "scenario_id")
    readonly_fields = (
        "admin_user",
        "company",
        "scenario_id",
        "action",
        "result",
        "detail",
        "created_at",
    )


@admin.register(HsCodeUom)
class HsCodeUomAdmin(admin.ModelAdmin):
    list_display = (
        "hs_code",
        "annexure_id",
        "uom_id",
        "description",
        "last_synced_at",
    )
    list_filter = ("annexure_id",)
    search_fields = ("hs_code", "description")
    readonly_fields = (
        "hs_code",
        "annexure_id",
        "uom_id",
        "description",
        "last_synced_at",
    )

