from django.urls import path

from .views import (
    connection_detail,
    connection_list,
    connection_verify,
    scenario_test_run,
)

app_name = "fbr"
urlpatterns = [
    path("admin/connections/", connection_list, name="connection_list"),
    path(
        "admin/connections/<int:company_id>/",
        connection_detail,
        name="connection_detail",
    ),
    path(
        "admin/connections/<int:company_id>/test/",
        scenario_test_run,
        name="scenario_test_run",
    ),
    path(
        "admin/connections/<int:company_id>/verify/",
        connection_verify,
        name="connection_verify",
    ),
]
