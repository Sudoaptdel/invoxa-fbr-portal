from django.contrib import admin

from .models import Company


@admin.register(Company)
class CompanyAdmin(admin.ModelAdmin):
    list_display = (
        "legal_name",
        "ntn",
        "owner",
        "is_active",
        "fbr_environment",
        "connection_status",
    )
    list_filter = ("fbr_environment", "connection_status", "is_active")
    search_fields = ("legal_name", "ntn", "owner__email")
    exclude = ("fbr_api_token",)
