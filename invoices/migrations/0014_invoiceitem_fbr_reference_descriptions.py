from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("invoices", "0013_invoiceitem_sale_type_disabled_at_upload"),
    ]

    operations = [
        migrations.AlterField(
            model_name="invoiceitem",
            name="rate",
            field=models.CharField(max_length=120),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="uom",
            field=models.CharField(max_length=150),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="sro_schedule_no",
            field=models.CharField(blank=True, max_length=150),
        ),
        migrations.AlterField(
            model_name="invoiceitem",
            name="sro_item_serial_no",
            field=models.CharField(blank=True, max_length=150),
        ),
    ]
