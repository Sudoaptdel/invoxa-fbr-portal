from django.urls import path

from .views import BulkImportInvoicesView, InvoiceStatusView

app_name = "integrations"
urlpatterns = [
    path(
        "bulk-import/invoices/",
        BulkImportInvoicesView.as_view(),
        name="bulk_import_invoices",
    ),
    path(
        "invoices/status/",
        InvoiceStatusView.as_view(),
        name="invoice_status",
    ),
]
