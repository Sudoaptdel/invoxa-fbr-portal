from decimal import Decimal

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company

from products.models import Product


class ProductTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Owner Trading",
            ntn="1234567",
            address="Main Road",
            province="Punjab",
        )
        self.other_user = get_user_model().objects.create_user(
            email="other@example.com", password="A-strong-password-123"
        )
        self.other_company = Company.objects.create(
            owner=self.other_user,
            legal_name="Other Trading",
            ntn="7654321",
            address="Other Road",
            province="Sindh",
        )

    def test_product_create_assigns_logged_in_company(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("products:create"),
            {
                "item_code": "ITEM-1",
                "item_name": "Widget",
                "item_type": "Finished good",
                "hs_code": "8471.3000",
                "uom": "Each",
                "purchase_price": "100.00",
                "sale_price": "125.50",
                "is_active": "on",
            },
        )
        self.assertRedirects(response, reverse("products:list"))
        product = Product.objects.get()
        self.assertEqual(product.company, self.company)
        self.assertEqual(product.sale_price, Decimal("125.50"))

    def test_product_list_is_company_scoped(self):
        Product.objects.create(
            company=self.company,
            item_code="OWN-1",
            item_name="Visible Item",
            item_type="Finished good",
            hs_code="8471.3000",
            uom="Each",
        )
        Product.objects.create(
            company=self.other_company,
            item_code="OTHER-1",
            item_name="Hidden Item",
            item_type="Finished good",
            hs_code="8471.3000",
            uom="Each",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("products:list"))
        self.assertContains(response, "Visible Item")
        self.assertNotContains(response, "Hidden Item")

    def test_product_can_be_updated(self):
        product = Product.objects.create(
            company=self.company,
            item_code="OWN-1",
            item_name="Original Item",
            item_type="Finished good",
            hs_code="8471.3000",
            uom="Each",
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("products:update", args=[product.pk]),
            {
                "item_code": "OWN-1",
                "item_name": "Updated Item",
                "item_type": "Service",
                "hs_code": "3917.0000",
                "uom": "Kg",
                "purchase_price": "80.00",
                "sale_price": "99.50",
                "is_active": "on",
            },
        )
        self.assertRedirects(response, reverse("products:list"))
        product.refresh_from_db()
        self.assertEqual(product.item_name, "Updated Item")
        self.assertEqual(product.sale_price, Decimal("99.50"))

    def test_product_can_be_deleted_with_post(self):
        product = Product.objects.create(
            company=self.company,
            item_code="OWN-1",
            item_name="Delete Item",
            item_type="Finished good",
            hs_code="8471.3000",
            uom="Each",
        )
        self.client.force_login(self.user)
        response = self.client.post(reverse("products:delete", args=[product.pk]))
        self.assertRedirects(response, reverse("products:list"))
        self.assertFalse(Product.objects.filter(pk=product.pk).exists())

    def test_product_crud_cannot_touch_other_company(self):
        product = Product.objects.create(
            company=self.other_company,
            item_code="OTHER-1",
            item_name="Other Item",
            item_type="Finished good",
            hs_code="8471.3000",
            uom="Each",
        )
        self.client.force_login(self.user)
        self.assertEqual(
            self.client.get(reverse("products:update", args=[product.pk])).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(reverse("products:delete", args=[product.pk])).status_code,
            404,
        )
        self.assertTrue(Product.objects.filter(pk=product.pk).exists())
