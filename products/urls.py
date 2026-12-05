from django.urls import path

from .views import product_create, product_delete, product_list, product_update

app_name = "products"
urlpatterns = [
    path("", product_list, name="list"),
    path("new/", product_create, name="create"),
    path("<int:pk>/edit/", product_update, name="update"),
    path("<int:pk>/delete/", product_delete, name="delete"),
]
