from django.contrib import admin

from .models import Product


@admin.register(Product)
class ProductAdmin(admin.ModelAdmin):
    list_display = (
        "item_code",
        "item_name",
        "company",
        "uom",
        "sale_price",
        "is_active",
    )
    list_filter = ("item_type", "uom", "is_active")
    search_fields = ("item_code", "item_name", "hs_code", "company__legal_name")
