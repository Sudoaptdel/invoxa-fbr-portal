from django.urls import path

from .views import customer_create, customer_delete, customer_list, customer_update

app_name = "customers"
urlpatterns = [
    path("", customer_list, name="list"),
    path("new/", customer_create, name="create"),
    path("<int:pk>/edit/", customer_update, name="update"),
    path("<int:pk>/delete/", customer_delete, name="delete"),
]
