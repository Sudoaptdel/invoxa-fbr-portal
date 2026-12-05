from decimal import Decimal, InvalidOperation

import logging

from django.db import models
from django.db.models import Q

from companies.models import Company
# Aliased so the InvoiceItem.conversion_factor snapshot field cannot
# shadow the helper function inside model methods.
from unit_conversion import DEFAULT_KG_PER_MAN
from unit_conversion import conversion_factor as _conversion_factor
from unit_conversion import fbr_unit as _fbr_unit
from unit_conversion import normalize_unit as _normalize_unit

from .date_rules import get_current_month_range

logger = logging.getLogger(__name__)

# Single source of truth for the optional PDF "Post Fee" line: one fixed
# amount per invoice (never per line item), Decimal only — never a float.
# Rendering: invoices.pdf; freezing: fbr.services.submit_invoice.
POST_FEE_AMOUNT = Decimal("1.00")
POST_FEE_LABEL = "Post Fee"

# Invoice amounts and quantities carry up to six decimal places (12.123456).
# MAX_DIGITS 20 keeps the fourteen integer digits the previous (16, 2) columns
# already allowed, so no stored value becomes unrepresentable when the columns
# are widened. Nothing is rounded to paisa anywhere except at submission
# (fbr.serializers) and at display time (format_decimal).
MAX_DIGITS = 20
DECIMAL_PLACES = 6
QUANTUM = Decimal(1).scaleb(-DECIMAL_PLACES)
ZERO = Decimal("0.00")


def _quantize(value):
    """Full-precision Decimal math, snapped to the six stored places once."""
    return value.quantize(QUANTUM)


def format_decimal(value, min_places=2, max_places=DECIMAL_PLACES, grouping=True):
    """Render a number with the decimals it actually uses: 100.000000 ->
    "100.00", 12.123400 -> "12.1234", 12.123456 -> "12.123456". Never rounds
    away an entered decimal within max_places, and never shows fewer than two
    decimals. `grouping=False` is for HTML number inputs (no commas).

    Pure Decimal string handling — the value is never routed through float.
    """
    if value is None or value == "":
        return ""
    try:
        number = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation:
        return str(value)
    if not number.is_finite():
        return str(value)
    exponent = number.normalize().as_tuple().exponent
    decimals = max(0, -exponent) if isinstance(exponent, int) else 0
    places = min(max_places, max(min_places, decimals))
    separator = "," if grouping else ""
    return f"{number:{separator}.{places}f}"


class Invoice(models.Model):
    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        VALIDATED = "validated", "Validated"
        READY_FOR_FBR = "ready_for_fbr", "Ready for FBR"
        SUBMITTING = "submitting", "Submitting"
        ACCEPTED = "accepted", "Accepted"
        REJECTED = "rejected", "Rejected"
        FAILED = "failed", "Failed"
        NOT_CONFIRMED = "not_confirmed", "Not confirmed"

    class InvoiceType(models.TextChoices):
        SALE = "sale_invoice", "Sale invoice"
        DEBIT = "debit_note", "Debit note"
        CREDIT = "credit_note", "Credit note"

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="invoices"
    )
    invoice_ref_no = models.CharField(max_length=60, blank=True)
    invoice_date = models.DateField()
    invoice_type = models.CharField(
        max_length=30, choices=InvoiceType.choices, default=InvoiceType.SALE
    )
    # Optional for Unregistered buyers; the payload validator requires it
    # for Registered buyers.
    buyer_ntn_cnic = models.CharField(max_length=20, blank=True)
    buyer_business_name = models.CharField(max_length=200)
    buyer_registration_type = models.CharField(max_length=30)
    buyer_province = models.CharField(max_length=80)
    buyer_strn = models.CharField(max_length=20, blank=True)
    buyer_address = models.TextField()
    scenario_id = models.CharField(max_length=10, blank=True)
    fbr_invoice_number = models.CharField(max_length=80, blank=True)
    subtotal = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    sales_tax_total = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    grand_total = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    # PDF post-fee frozen at successful submission: 1.00 when the company's
    # "Include Post Fee" option was ON, 0.00 when OFF, and null for invoices
    # accepted before the feature existed (they never show a fee). Drafts
    # follow the company's current setting instead. Display-only: stored
    # totals and FBR payloads never include the fee.
    post_fee_amount = models.DecimalField(
        max_digits=16, decimal_places=2, null=True, blank=True
    )
    status = models.CharField(
        max_length=30, choices=Status.choices, default=Status.DRAFT
    )
    # Idempotency key supplied by a machine-to-machine integration (e.g. the
    # bulk-import agent API) used to find-or-update the same invoice on
    # repeated syncs. Blank for invoices created through the web UI.
    agent_idempotency_key = models.CharField(max_length=100, blank=True)
    # Informational/audit metadata about an agent-synced invoice. These are
    # NEVER used for authentication or authorization — only for display.
    synced_via_agent = models.BooleanField(default=False)
    agent_windows_username = models.CharField(max_length=150, blank=True)
    agent_local_ip = models.CharField(max_length=45, blank=True)
    agent_synced_at = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-invoice_date", "-created_at"]
        constraints = [
            models.UniqueConstraint(
                fields=["company", "invoice_ref_no"],
                condition=~Q(invoice_ref_no=""),
                name="unique_invoice_ref_per_company",
            ),
            models.UniqueConstraint(
                fields=["company", "agent_idempotency_key"],
                condition=~Q(agent_idempotency_key=""),
                name="unique_agent_idempotency_key_per_company",
            ),
        ]
        indexes = [
            models.Index(fields=["company", "invoice_date"]),
            models.Index(fields=["company", "status"]),
        ]

    def recalculate_totals(self):
        items = list(self.items.all())
        self.subtotal = _quantize(
            sum((item.value_sales_excluding_tax for item in items), ZERO)
        )
        self.sales_tax_total = _quantize(sum((item.sales_tax for item in items), ZERO))
        self.grand_total = _quantize(sum((item.total_values for item in items), ZERO))

    @property
    def is_editable(self):
        """Editable until FBR accepts it (or a submission is in flight)."""
        return (
            not self.fbr_invoice_number
            and self.status not in {self.Status.SUBMITTING, self.Status.NOT_CONFIRMED}
        )

    @property
    def requires_current_month_date(self):
        """True for an unsubmitted invoice whose date FBR would reject today."""
        return not get_current_month_range().contains(self.invoice_date)

    def clean_fbr_number(self):
        if self.fbr_invoice_number and self.fbr_invoice_number.endswith("-1"):
            self.fbr_invoice_number = self.fbr_invoice_number[:-2]

    def save(self, *args, **kwargs):
        self.clean_fbr_number()
        super().save(*args, **kwargs)

    def __str__(self):
        return self.invoice_ref_no or f"Invoice {self.pk}"


class InvoiceItem(models.Model):
    # Transient per-save kg-per-man value set by the invoice form / import
    # path (never a DB column): the snapshot fields below are frozen from it.
    kg_per_man_input = None

    invoice = models.ForeignKey(Invoice, on_delete=models.CASCADE, related_name="items")
    product_description = models.CharField(max_length=250)
    hs_code = models.CharField(max_length=20)
    sale_type = models.CharField(max_length=80)
    # Set by the Windows-agent sync when a sale type is disabled in company
    # settings. It is an informational flag and never changes FBR payloads.
    sale_type_disabled_at_upload = models.BooleanField(default=False)
    uom = models.CharField(max_length=150)
    # Numeric rates ("18.00") plus the literal "Exempt" marker for
    # tax-exempt items, which must reach FBR exactly as "Exempt".
    rate = models.CharField(max_length=120)
    quantity = models.DecimalField(max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES)
    unit_price = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES
    )
    unit_retail_price = models.DecimalField(
        max_digits=MAX_DIGITS,
        decimal_places=DECIMAL_PLACES,
        default=ZERO,
        blank=True,
    )
    is_retail_price_tax_inclusive = models.BooleanField(default=False)
    fixed_notified_value_or_retail_price = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO, blank=True
    )
    value_sales_excluding_tax = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    sales_tax = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    sales_tax_withheld_at_source = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO, blank=True
    )
    sro_schedule_no = models.CharField(max_length=150, blank=True)
    sro_item_serial_no = models.CharField(max_length=150, blank=True)
    further_tax = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    extra_tax = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    fed_payable = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    discount = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    total_values = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=ZERO
    )
    # Conversion snapshot, recomputed whenever the line is saved (see
    # calculate_values) so a later edit to the product's UoM can never alter
    # an existing invoice. All three stay at their safe defaults ("" / 1 /
    # null) for every line that predates the "man" feature and for any unit
    # that needs no conversion, which keeps those invoices byte-for-byte
    # unchanged everywhere downstream.
    # UoM exactly as entered when it converts ("man", "maund", "من", ...).
    entered_unit = models.CharField(max_length=30, blank=True)
    # Decimal multiplier from the entered unit to the FBR unit; 1 = no
    # conversion. For a man line this is that line's per-product kg-per-man
    # value (up to 3 decimals, e.g. 37.324), frozen at save time so a later
    # edit to the product never rewrites an existing invoice.
    conversion_factor = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, default=Decimal("1")
    )
    # quantity x conversion_factor, i.e. what goes into the FBR payload;
    # null for every line that is sent in its entered unit.
    quantity_in_kg = models.DecimalField(
        max_digits=MAX_DIGITS, decimal_places=DECIMAL_PLACES, null=True, blank=True
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def _rate_as_decimal(self):
        """Numeric rate for calculations; "Exempt" (or anything non-numeric)
        behaves as 0% but is never rewritten in the stored value."""
        try:
            return Decimal(str(self.rate))
        except InvalidOperation:
            return Decimal("0")

    def calculate_values(self):
        # Six places, not two: the only rounding is the one that fits the
        # stored precision. The tax still derives from the stored value so
        # value + tax + fees - deductions keeps adding up exactly.
        self.value_sales_excluding_tax = _quantize(
            (self.unit_price or ZERO) * self.quantity
        )
        self.refresh_conversion_snapshot()
        from .rate_calculations import (
            calculate_sales_tax,
            compute_third_schedule_line,
            parse_rate_description,
        )
        from .sale_types import requires_unit_retail_price

        if requires_unit_retail_price(self.sale_type):
            parsed_rate = parse_rate_description(self.rate)
            if not parsed_rate or parsed_rate["kind"] != "percentage":
                raise ValueError("3rd Schedule Goods requires a percentage rate.")
            calculated = compute_third_schedule_line(
                unit_selling_price_excl_tax=self.unit_price or ZERO,
                quantity=self.quantity,
                unit_retail_price=self.unit_retail_price or ZERO,
                is_retail_price_tax_inclusive=self.is_retail_price_tax_inclusive,
                tax_rate_percent=parsed_rate["percent"],
                fed_payable=self.fed_payable or ZERO,
                discount=self.discount or ZERO,
            )
            self.value_sales_excluding_tax = calculated[
                "value_sales_excluding_tax"
            ]
            self.fixed_notified_value_or_retail_price = calculated[
                "fixed_notified_value_or_retail_price"
            ]
            self.sales_tax = calculated["sales_tax"]
            self.further_tax = calculated["further_tax"]
            self.extra_tax = ZERO
            self.total_values = calculated["total_values"]
        else:
            self.fixed_notified_value_or_retail_price = self.unit_retail_price or ZERO
            calculated_tax = calculate_sales_tax(
                rate_description=self.rate,
                value_excluding_tax=self.value_sales_excluding_tax,
                quantity=self.quantity_in_kg or self.quantity,
            )
            if calculated_tax is not None:
                self.sales_tax = _quantize(calculated_tax)
            self.total_values = _quantize(
                self.value_sales_excluding_tax
                + self.sales_tax
                + (self.further_tax or ZERO)
                + (self.extra_tax or ZERO)
                + (self.fed_payable or ZERO)
                - (self.discount or ZERO)
                - (self.sales_tax_withheld_at_source or ZERO)
            )
        # Snapshot the conversion from the line's own entered unit/quantity
        # every time values are recalculated (create + draft edit), so the
        # kg quantity frozen here never follows later product edits.

    def refresh_conversion_snapshot(self):
        """Freeze entered_unit / conversion_factor / quantity_in_kg from this
        line's own uom + quantity + per-product kg-per-man.

        The kg-per-man value is read from the transient ``kg_per_man_input``
        the invoice form / import path sets (from the selected product, or a
        value typed on the line). Resolution order for a man line:
          1. an explicit positive kg_per_man_input (product or typed);
          2. the factor already snapshotted on this line (so re-saving an
             unchanged man draft never drifts, and a later product edit
             cannot rewrite it);
          3. unit_conversion.DEFAULT_KG_PER_MAN as the last-resort fallback,
             logged as a warning because it means no product value reached
             the line (raw agent/CSV rows without a product match).
        Anything that is not a convertible unit resets to the safe no-op
        defaults ("" / 1 / None) so existing and non-man lines are
        unaffected."""
        if _normalize_unit(self.uom) is None:
            self.entered_unit = ""
            self.conversion_factor = Decimal("1")
            self.quantity_in_kg = None
            return

        explicit = getattr(self, "kg_per_man_input", None)
        existing = self.conversion_factor
        already_man = bool(self.entered_unit) and existing not in (None, Decimal("1"))
        if self._has_explicit_kg_per_man():
            factor = _conversion_factor(self.uom, explicit)
        elif already_man:
            # Re-saving an unchanged man line (no new value supplied): keep the
            # factor already frozen so a later product edit can never drift it.
            factor = existing
        else:
            factor = _conversion_factor(self.uom, None)  # DEFAULT_KG_PER_MAN
            logger.warning(
                "Invoice line %r had unit %r but no kg-per-man value; "
                "falling back to DEFAULT_KG_PER_MAN=%s kg.",
                self.product_description,
                self.uom,
                DEFAULT_KG_PER_MAN,
            )

        self.entered_unit = str(self.uom or "")[:30]
        self.conversion_factor = factor
        self.quantity_in_kg = (self.quantity or ZERO) * factor

    def _has_explicit_kg_per_man(self):
        """True when this save carries a real per-line kg-per-man value."""
        hint = getattr(self, "kg_per_man_input", None)
        if hint is None or str(hint).strip() == "":
            return False
        try:
            return Decimal(str(hint)) > 0
        except InvalidOperation:
            return False

    @property
    def is_converted_line(self):
        """True when this line's entered unit normalises to man and must be
        sent to FBR in kg."""
        return self.quantity_in_kg is not None

    def fbr_quantity_and_uom(self):
        """(quantity, uoM) to place in the FBR payload. Uses the frozen
        snapshot for man lines (kg + "KG"); every other line is returned
        exactly as stored so its payload stays byte-for-byte unchanged."""
        if self.is_converted_line:
            return self.quantity_in_kg, _fbr_unit(self.entered_unit) or "KG"
        return self.quantity, self.uom

    @property
    def display_quantity(self):
        """Quantity shown wherever the portal must match what went to FBR
        (detail pages, list views): kg for a converted man line, the entered
        quantity otherwise. Totals never read this, so money is unaffected."""
        return self.quantity_in_kg if self.is_converted_line else self.quantity

    @property
    def display_uom(self):
        """Lower-case "kg" for a converted man line, the stored UoM verbatim
        otherwise."""
        return "kg" if self.is_converted_line else self.uom

    def __str__(self):
        return self.product_description
