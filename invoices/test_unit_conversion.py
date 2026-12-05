"""Tests for unit_conversion, the single source of truth behind the
"man" feature. The kg-per-man factor is now per-product (40 is only the
suggested default / fallback). Pure helper tests: no database, no FBR
call — the payload/PDF layers that consume the helper are covered in
fbr/test_man_unit.py and invoices/test_man_unit.py.
"""

from decimal import Decimal
from unittest import TestCase

from unit_conversion import (
    DEFAULT_KG_PER_MAN,
    conversion_factor,
    normalize_unit,
    to_display_quantity,
    to_fbr_quantity,
)


class NormalizeUnitTests(TestCase):
    def test_aliases_all_normalise_to_kg(self):
        for alias in ("man", "mann", "maund", "mund", "من"):
            with self.subTest(alias=alias):
                self.assertEqual(normalize_unit(alias), "kg")

    def test_case_and_whitespace_tolerated(self):
        for typed in ("Man", "MAN", " man ", "\tMAN\n", "MaUnD", " من "):
            with self.subTest(typed=typed):
                self.assertEqual(normalize_unit(typed), "kg")

    def test_non_man_units_are_not_conversion_candidates(self):
        for unit in ("kg", "Kg", "KG", "pcs", "Each", "Liter", "", None, "manual"):
            with self.subTest(unit=unit):
                self.assertIsNone(normalize_unit(unit))


class ConversionFactorTests(TestCase):
    def test_factor_is_a_decimal_never_a_float(self):
        factor = conversion_factor("man")
        self.assertEqual(factor, Decimal("40"))
        self.assertIsInstance(factor, Decimal)

    def test_non_convertible_unit_has_no_factor(self):
        self.assertIsNone(conversion_factor("Kg"))


class ToFbrQuantityTests(TestCase):
    def test_man_becomes_kg_quantity(self):
        qty, uom = to_fbr_quantity(Decimal("1"), "man")
        self.assertEqual(qty, Decimal("40"))
        self.assertEqual(uom, "KG")

    def test_fractional_man_stays_exact(self):
        # Worked example B: 790.5 man = 31,620 kg. Decimal math, no drift.
        qty, uom = to_fbr_quantity(Decimal("790.5"), "MAN ")
        self.assertEqual(qty, Decimal("31620.0"))
        self.assertEqual(uom, "KG")
        self.assertEqual(qty.quantize(Decimal("1")), Decimal("31620"))

    def test_half_man(self):
        qty, _uom = to_fbr_quantity(Decimal("0.5"), "man")
        self.assertEqual(qty, Decimal("20.0"))

    def test_inputs_are_never_routed_through_float(self):
        # 0.1 would be the classic float trap; Decimal("0.1")*40 is exact.
        qty, _uom = to_fbr_quantity(Decimal("0.1"), "maund")
        self.assertEqual(qty, Decimal("4.0"))

    def test_non_convertible_units_return_input_unchanged(self):
        for qty, uom in [
            (Decimal("2.5"), "Numbers, pieces, units"),
            (Decimal("1.000"), "Kg"),
            (Decimal("10"), "Liter"),
            (Decimal("3"), ""),
        ]:
            with self.subTest(uom=uom):
                returned_qty, returned_uom = to_fbr_quantity(qty, uom)
                self.assertIs(returned_qty, qty)
                self.assertIs(returned_uom, uom)


class ToDisplayQuantityTests(TestCase):
    def test_man_returns_kg_amount(self):
        self.assertEqual(to_display_quantity(Decimal("790.5"), "man"), Decimal("31620.0"))

    def test_non_convertible_unit_returns_none(self):
        self.assertIsNone(to_display_quantity(Decimal("5"), "Kg"))


class PerProductKgPerManTests(TestCase):
    """The factor is a per-product value now; 40 is only the default."""

    def test_default_constant_is_the_only_hardcoded_forty(self):
        self.assertEqual(DEFAULT_KG_PER_MAN, Decimal("40"))

    def test_conversion_factor_uses_supplied_value(self):
        self.assertEqual(conversion_factor("man", Decimal("37.324")), Decimal("37.324"))
        self.assertEqual(conversion_factor("man", "37.324"), Decimal("37.324"))

    def test_conversion_factor_falls_back_to_default(self):
        # No value, blank, zero or negative all fall back to the default.
        for missing in (None, "", "   ", Decimal("0"), Decimal("-1")):
            with self.subTest(missing=missing):
                self.assertEqual(conversion_factor("man", missing), DEFAULT_KG_PER_MAN)

    def test_non_man_unit_never_has_a_factor(self):
        self.assertIsNone(conversion_factor("Kg", Decimal("37.324")))

    def test_example_a_three_seven_three_two_four(self):
        # Worked example A: 1 man @ 37.324 kg = 37.324 kg for FBR.
        qty, uom = to_fbr_quantity(Decimal("1"), "man", Decimal("37.324"))
        self.assertEqual(qty, Decimal("37.324"))
        self.assertEqual(uom, "KG")

    def test_example_b_grouped_quantity(self):
        # Worked example B: 790.5 man @ 37.324 kg = 29,504.622 kg exactly.
        # (The task text wrote 29,505.622; 790.5 x 37.324 is 29,504.622.)
        qty, _uom = to_fbr_quantity(Decimal("790.5"), "man", Decimal("37.324"))
        self.assertEqual(qty, Decimal("29504.6220"))

    def test_example_c_default_fourty_still_works(self):
        # Worked example C: factor 40 behaves exactly as before.
        qty, uom = to_fbr_quantity(Decimal("1"), "man", Decimal("40"))
        self.assertEqual(qty, Decimal("40"))
        self.assertEqual(uom, "KG")

    def test_alias_typed_man_uses_its_own_factor(self):
        qty, uom = to_fbr_quantity(Decimal("2"), " MaUnD ", Decimal("37.324"))
        self.assertEqual(qty, Decimal("74.648"))
        self.assertEqual(uom, "KG")
