from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("invoices", "0014_invoiceitem_fbr_reference_descriptions"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoiceitem",
            name="unit_retail_price",
            field=models.DecimalField(
                blank=True,
                decimal_places=6,
                default=Decimal("0.00"),
                max_digits=20,
            ),
        ),
        migrations.AddField(
            model_name="invoiceitem",
            name="is_retail_price_tax_inclusive",
            field=models.BooleanField(default=False),
        ),
    ]
