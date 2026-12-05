from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("invoices", "0012_invoiceitem_unit_conversion_snapshot"),
    ]

    operations = [
        migrations.AddField(
            model_name="invoiceitem",
            name="sale_type_disabled_at_upload",
            field=models.BooleanField(default=False),
        ),
    ]
