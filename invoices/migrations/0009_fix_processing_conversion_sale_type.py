# Data migration: correct the "Processing / Conversion of Goods" sale type typo.
#
# The value was originally saved with spaces around the slash, but the exact
# saleType string expected by the FBR Digital Invoicing API is
# "Processing/Conversion of Goods" (no spaces). The form choice, the Windows
# agent's validation list, and the docs have all been switched to the corrected
# spelling. This migration repairs any InvoiceItem rows already stored with the
# old value so no stale data is left behind. It is a no-op where none exists
# (e.g. a fresh database), so it is safe to run in every environment.

from django.db import migrations

OLD_SALE_TYPE = "Processing / Conversion of Goods"
NEW_SALE_TYPE = "Processing/Conversion of Goods"


def forwards(apps, schema_editor):
    InvoiceItem = apps.get_model("invoices", "InvoiceItem")
    InvoiceItem.objects.filter(sale_type=OLD_SALE_TYPE).update(sale_type=NEW_SALE_TYPE)


def backwards(apps, schema_editor):
    InvoiceItem = apps.get_model("invoices", "InvoiceItem")
    InvoiceItem.objects.filter(sale_type=NEW_SALE_TYPE).update(sale_type=OLD_SALE_TYPE)


class Migration(migrations.Migration):

    dependencies = [
        (
            "invoices",
            "0008_invoice_agent_idempotency_key_invoice_agent_local_ip_and_more",
        ),
    ]

    operations = [
        migrations.RunPython(forwards, backwards),
    ]
