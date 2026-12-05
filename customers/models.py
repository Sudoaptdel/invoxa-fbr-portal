from django.db import models

from companies.models import Company


class Customer(models.Model):
    class RegistrationType(models.TextChoices):
        REGISTERED = "registered", "Registered"
        UNREGISTERED = "unregistered", "Unregistered"

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="customers"
    )
    business_name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    ntn_cnic = models.CharField(max_length=20)
    registration_type = models.CharField(
        max_length=20, choices=RegistrationType.choices
    )
    strn = models.CharField(max_length=20, blank=True)
    province = models.CharField(max_length=80)
    address = models.TextField()
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["business_name"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "ntn_cnic"],
                name="unique_customer_identifier_per_company",
            )
        ]
        indexes = [
            models.Index(fields=["company", "business_name"]),
            models.Index(fields=["company", "is_active"]),
        ]

    def __str__(self):
        return self.business_name
