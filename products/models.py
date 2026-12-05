from decimal import Decimal

from django.db import models

from companies.models import Company


class Product(models.Model):
    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="products"
    )
    item_code = models.CharField(max_length=60)
    item_name = models.CharField(max_length=200)
    item_type = models.CharField(max_length=80)
    hs_code = models.CharField(max_length=20)
    uom = models.CharField(max_length=30)
    # Per-product weight of 1 man in kg (3 decimals, e.g. 37.324). Only
    # meaningful while uom normalises to "man"; nullable so every other
    # product (and every pre-feature row) keeps an explicit NULL.
    kg_per_man = models.DecimalField(
        max_digits=10, decimal_places=3, null=True, blank=True
    )
    purchase_price = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    sale_price = models.DecimalField(
        max_digits=14, decimal_places=2, default=Decimal("0.00")
    )
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["item_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "item_code"], name="unique_product_code_per_company"
            )
        ]
        indexes = [
            models.Index(fields=["company", "item_name"]),
            models.Index(fields=["company", "is_active"]),
        ]

    def __str__(self):
        return f"{self.item_code} - {self.item_name}"
