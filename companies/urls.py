from django.urls import path

from .views import (
    api_credential_regenerate,
    api_credential_revoke,
    api_integrations,
    connection,
    invoice_settings,
    invoice_template_preview,
    sale_type_settings,
    settings,
    sync_activity,
    workstation_delete,
    workstations,
)

app_name = "companies"
urlpatterns = [
    path("settings/", settings, name="settings"),
    path("invoice-settings/", invoice_settings, name="invoice_settings"),
    path("sale-types/", sale_type_settings, name="sale_type_settings"),
    path(
        "invoice-settings/preview/",
        invoice_template_preview,
        name="invoice_template_preview",
    ),
    path("connection/", connection, name="connection"),
    path("integrations/", api_integrations, name="integrations"),
    path(
        "integrations/<int:pk>/revoke/",
        api_credential_revoke,
        name="integration_revoke",
    ),
    path(
        "integrations/<int:pk>/regenerate/",
        api_credential_regenerate,
        name="integration_regenerate",
    ),
    path("integrations/sync-activity/", sync_activity, name="sync_activity"),
    path("workstations/", workstations, name="workstations"),
    path(
        "workstations/<int:pk>/delete/",
        workstation_delete,
        name="workstation_delete",
    ),
]
