from django.contrib import admin

from .models import Invoice, InvoiceItem


class InvoiceItemInline(admin.TabularInline):
    model = InvoiceItem
    extra = 0


@admin.register(Invoice)
class InvoiceAdmin(admin.ModelAdmin):
    list_display = (
        "invoice_ref_no",
        "company",
        "buyer_business_name",
        "invoice_date",
        "grand_total",
        "status",
    )
    list_filter = ("status", "invoice_type", "invoice_date")
    search_fields = (
        "invoice_ref_no",
        "buyer_business_name",
        "buyer_ntn_cnic",
        "company__legal_name",
    )
    inlines = [InvoiceItemInline]
