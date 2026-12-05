"""Tests for the per-product kg-per-man value.

Covers the ProductForm server-side validation (the field is required and
positive only when the unit normalises to man; a non-man unit clears it) and
the data migration that back-fills 40.000 onto every pre-existing man product
so old behaviour is preserved. No live FBR call.
"""

from decimal import Decimal
import itertools

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.apps import apps

from companies.models import Company
from products.forms import ProductForm
from products.models import Product

# The migration module owns the back-fill helpers; import it by module path
# (Django migration files are not re-exported from the package __init__).
import importlib

_migration = importlib.import_module("products.migrations.0002_product_kg_per_man")
backfill_man_products = _migration.backfill_man_products
undo_backfill = _migration.undo_backfill


class ProductKgPerManFormTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="cotton-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user, legal_name="Cotton Co", ntn="1234567",
            address="Main Road", province="Punjab",
        )

    def _data(self, **overrides):
        base = {
            "item_code": "YARN-1",
            "item_name": "Cotton Yarn",
            "item_type": "Yarn",
            "hs_code": "5205.1100",
            "uom": "man",
            "kg_per_man": "37.324",
            "purchase_price": "0",
            "sale_price": "40000",
            "is_active": True,
        }
        base.update(overrides)
        return base

    def test_man_product_with_37_324_is_valid_and_saves(self):
        form = ProductForm(data=self._data())
        self.assertTrue(form.is_valid(), form.errors)
        product = form.save(commit=False)
        product.company = self.company
        product.save()
        self.assertEqual(product.kg_per_man, Decimal("37.324"))

    def test_man_product_with_default_40_is_valid(self):
        form = ProductForm(data=self._data(kg_per_man="40"))
        self.assertTrue(form.is_valid(), form.errors)

    def test_alias_unit_man_variants_are_treated_as_man(self):
        for alias in ("man", "MAN ", "maund", "من"):
            with self.subTest(alias=alias):
                form = ProductForm(data=self._data(uom=alias, kg_per_man=""))
                self.assertFalse(form.is_valid())
                self.assertIn("kg_per_man", form.errors)

    def test_blank_kg_per_man_rejected_for_man(self):
        form = ProductForm(data=self._data(kg_per_man=""))
        self.assertFalse(form.is_valid())
        self.assertIn("kg_per_man", form.errors)

    def test_zero_and_negative_rejected(self):
        for bad in ("0", "-1", "-0.001"):
            with self.subTest(bad=bad):
                form = ProductForm(data=self._data(kg_per_man=bad))
                self.assertFalse(form.is_valid())
                self.assertIn("kg_per_man", form.errors)

    def test_more_than_three_decimals_rejected(self):
        form = ProductForm(data=self._data(kg_per_man="37.3245"))
        self.assertFalse(form.is_valid())
        self.assertIn("kg_per_man", form.errors)

    def test_non_numeric_rejected(self):
        form = ProductForm(data=self._data(kg_per_man="abc"))
        self.assertFalse(form.is_valid())
        self.assertIn("kg_per_man", form.errors)

    def test_non_man_unit_ignores_and_clears_kg_per_man(self):
        form = ProductForm(data=self._data(uom="Kg", kg_per_man="37.324"))
        self.assertTrue(form.is_valid(), form.errors)
        self.assertIsNone(form.cleaned_data["kg_per_man"])


class ManProductBackfillMigrationTests(TestCase):
    """The data migration must set 40.000 on every existing man product and
    leave every other product at NULL."""

    # Shared counter so each Company created here gets a distinct ntn.
    _NEXT_NTN = itertools.count(9000001)

    def _make(self, uom, kg_per_man=None):
        # Every Company owns a row and ntn is unique, so each product needs
        # its own owner/company; one shared sequence numbers both.
        seq = next(self._NEXT_NTN)
        user = get_user_model().objects.create_user(
            email=f"{uom.strip().casefold()}-{seq}@example.com",
            password="A-strong-password-1",
        )
        company = Company.objects.create(
            owner=user, legal_name="C", ntn=str(seq),
            address="a", province="Punjab",
        )
        return Product.objects.create(
            company=company, item_code="X", item_name="X", item_type="t",
            hs_code="5205.1100", uom=uom, kg_per_man=kg_per_man,
        )

    def test_backfill_sets_40_on_man_products_only(self):
        man = self._make("man")
        maund = self._make("Maund ")
        urdu = self._make("من")
        plain_kg = self._make("Kg")
        pcs = self._make("Numbers, pieces, units")

        backfill_man_products(apps, None)

        for product in (man, maund, urdu):
            product.refresh_from_db()
        plain_kg.refresh_from_db()
        pcs.refresh_from_db()
        # Every man spelling keeps the historical 40 kg weight exactly.
        self.assertEqual(man.kg_per_man, Decimal("40.000"))
        self.assertEqual(maund.kg_per_man, Decimal("40.000"))
        self.assertEqual(urdu.kg_per_man, Decimal("40.000"))
        # Nothing else is touched - they stay NULL and convert as before.
        self.assertIsNone(plain_kg.kg_per_man)
        self.assertIsNone(pcs.kg_per_man)

    def test_backfill_is_idempotent(self):
        # RunPython can be replayed (e.g. after an unapplied revert); a second
        # pass must leave the same 40.000 and never double anything.
        self._make("man")
        backfill_man_products(apps, None)
        backfill_man_products(apps, None)
        self.assertEqual(
            [p.kg_per_man for p in Product.objects.all()], [Decimal("40.000")]
        )

    def test_undo_reverts_man_products_to_null(self):
        man = self._make("man")
        backfill_man_products(apps, None)
        man.refresh_from_db()
        self.assertEqual(man.kg_per_man, Decimal("40.000"))
        undo_backfill(apps, None)
        man.refresh_from_db()
        self.assertIsNone(man.kg_per_man)
