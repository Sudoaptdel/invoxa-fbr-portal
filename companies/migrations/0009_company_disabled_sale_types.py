from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("companies", "0008_company_invoice_field_visibility_and_more"),
    ]

    operations = [
        migrations.AddField(
            model_name="company",
            name="disabled_sale_types",
            field=models.JSONField(blank=True, default=list),
        ),
    ]
