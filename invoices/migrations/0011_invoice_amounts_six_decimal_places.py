"""Invoice amounts and quantities widen from two decimals (quantity from
three) to six, with max_digits 20 so the fourteen integer digits the old
(16, 2) columns allowed are still available.

Widening only: no stored value is re-rounded or truncated, and existing
rows keep their current amounts. Postgres numeric(16,2) -> numeric(20,6)
preserves the exact digits it already holds.
"""

from decimal import Decimal

from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("invoices", "0010_invoice_post_fee_amount"),
    ]

    operations = [
        migrations.AlterField(
            model_name="invoice",
            name="grand_total",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoice",
            name="sales_tax_total",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoice",
            name="subtotal",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="discount",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="extra_tax",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="fed_payable",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="fixed_notified_value_or_retail_price",
            field=models.DecimalField(
                blank=True, decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="further_tax",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="quantity",
            field=models.DecimalField(decimal_places=6, max_digits=20),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="sales_tax",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="sales_tax_withheld_at_source",
            field=models.DecimalField(
                blank=True, decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="total_values",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="unit_price",
            field=models.DecimalField(decimal_places=6, max_digits=20),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="value_sales_excluding_tax",
            field=models.DecimalField(
                decimal_places=6, default=Decimal("0.00"), max_digits=20
            ),
        ),
    ]
