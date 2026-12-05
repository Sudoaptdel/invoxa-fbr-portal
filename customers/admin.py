from django.contrib import admin

from .models import Customer


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = (
        "business_name",
        "company",
        "ntn_cnic",
        "registration_type",
        "is_active",
    )
    list_filter = ("registration_type", "is_active", "province")
    search_fields = ("business_name", "ntn_cnic", "company__legal_name")
