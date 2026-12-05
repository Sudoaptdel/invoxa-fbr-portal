from django.contrib import admin

from .models import CompanyAPICredential, SyncLog


@admin.register(CompanyAPICredential)
class CompanyAPICredentialAdmin(admin.ModelAdmin):
    list_display = (
        "key",
        "label",
        "company",
        "scopes",
        "is_active",
        "created_at",
        "last_used_at",
    )
    list_filter = ("is_active",)
    search_fields = ("key", "label", "company__legal_name")
    # Secrets are never exposed in the admin, even encrypted.
    exclude = ("secret_hash",)
    readonly_fields = ("key", "created_at", "last_used_at")


@admin.register(SyncLog)
class SyncLogAdmin(admin.ModelAdmin):
    list_display = (
        "synced_at",
        "company",
        "request_status",
        "total_invoices_in_batch",
        "created_count",
        "updated_count",
        "locked_fbr_submitted_count",
        "validation_error_count",
    )
    list_filter = ("request_status",)
    search_fields = ("company__legal_name", "attempted_api_key", "agent_windows_username")
    readonly_fields = [f.name for f in SyncLog._meta.fields]
