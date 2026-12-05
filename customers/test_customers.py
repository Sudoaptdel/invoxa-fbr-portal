from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from customers.models import Customer


class CustomerTests(TestCase):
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

    def test_customer_create_assigns_logged_in_company(self):
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("customers:create"),
            {
                "business_name": "Buyer One",
                "contact_person": "A Buyer",
                "email": "buyer@example.com",
                "ntn_cnic": "7654321",
                "registration_type": "registered",
                "strn": "STRN-1",
                "province": "Punjab",
                "address": "Buyer Road",
                "is_active": "on",
            },
        )
        self.assertRedirects(response, reverse("customers:list"))
        customer = Customer.objects.get()
        self.assertEqual(customer.company, self.company)

    def test_customer_list_is_company_scoped(self):
        Customer.objects.create(
            company=self.company,
            business_name="Visible Buyer",
            ntn_cnic="1111111",
            registration_type="registered",
            province="Punjab",
            address="Road",
        )
        Customer.objects.create(
            company=self.other_company,
            business_name="Hidden Buyer",
            ntn_cnic="2222222",
            registration_type="registered",
            province="Sindh",
            address="Road",
        )
        self.client.force_login(self.user)
        response = self.client.get(reverse("customers:list"))
        self.assertContains(response, "Visible Buyer")
        self.assertNotContains(response, "Hidden Buyer")

    def test_customer_can_be_updated(self):
        customer = Customer.objects.create(
            company=self.company,
            business_name="Original Buyer",
            ntn_cnic="1111111",
            registration_type="registered",
            province="Punjab",
            address="Road",
        )
        self.client.force_login(self.user)
        response = self.client.post(
            reverse("customers:update", args=[customer.pk]),
            {
                "business_name": "Updated Buyer",
                "contact_person": "Contact",
                "email": "buyer@example.com",
                "ntn_cnic": "1111111",
                "registration_type": "registered",
                "province": "Punjab",
                "address": "New Road",
                "is_active": "on",
            },
        )
        self.assertRedirects(response, reverse("customers:list"))
        customer.refresh_from_db()
        self.assertEqual(customer.business_name, "Updated Buyer")

    def test_customer_can_be_deleted_with_post(self):
        customer = Customer.objects.create(
            company=self.company,
            business_name="Delete Buyer",
            ntn_cnic="1111111",
            registration_type="registered",
            province="Punjab",
            address="Road",
        )
        self.client.force_login(self.user)
        response = self.client.post(reverse("customers:delete", args=[customer.pk]))
        self.assertRedirects(response, reverse("customers:list"))
        self.assertFalse(Customer.objects.filter(pk=customer.pk).exists())

    def test_customer_crud_cannot_touch_other_company(self):
        customer = Customer.objects.create(
            company=self.other_company,
            business_name="Other Buyer",
            ntn_cnic="2222222",
            registration_type="registered",
            province="Sindh",
            address="Road",
        )
        self.client.force_login(self.user)
        self.assertEqual(
            self.client.get(
                reverse("customers:update", args=[customer.pk])
            ).status_code,
            404,
        )
        self.assertEqual(
            self.client.post(
                reverse("customers:delete", args=[customer.pk])
            ).status_code,
            404,
        )
        self.assertTrue(Customer.objects.filter(pk=customer.pk).exists())
