import re
from decimal import Decimal, InvalidOperation

from django import forms
from django.forms import inlineformset_factory

from fbr.reference_data import hs_uoms, sale_type_rates, sro_items, sro_schedules
from fbr.validators import NTN_OR_CNIC
from products.models import Product
from unit_conversion import DEFAULT_KG_PER_MAN, normalize_unit

from .date_rules import current_month_validation_message, get_current_month_range
from .models import (
    DECIMAL_PLACES,
    MAX_DIGITS,
    Invoice,
    InvoiceItem,
    format_decimal,
)
from .rate_calculations import (
    calculate_sales_tax,
    compute_third_schedule_line,
    parse_rate_description,
)
from .sale_types import (
    DEFAULT_SALE_TYPE,
    LEGACY_SALE_TYPE_CHOICES,
    SALE_TYPE_BY_NAME,
    THIRD_SCHEDULE_SALE_TYPE,
    enabled_sale_types,
    requires_unit_retail_price,
)

# FBR HS codes follow the 4-digit . 4-digit pattern (e.g. "8471.3000").
HS_CODE_RE = re.compile(r"^\d{4}\.\d{4}$")


class SaleTypeChoiceField(forms.ChoiceField):
    """Validate the pre-catalog standard-rate alias without displaying it."""

    def valid_value(self, value):
        return value == "Goods" or super().valid_value(value)


class FBRRateChoiceField(forms.ChoiceField):
    def valid_value(self, value):
        return (
            isinstance(value, str)
            and len(value) <= 120
            and not any(ord(character) < 32 for character in value)
        )


class InvoiceForm(forms.ModelForm):
    buyer_registration_type = forms.ChoiceField(
        label="Buyer Registration Type",
        choices=[
            ("", "Select buyer registration type"),
            ("Registered", "Registered"),
            ("Unregistered", "Unregistered"),
        ]
    )
    buyer_province = forms.ChoiceField(
        label="Buyer Province",
        choices=[
            ("", "Select buyer province"),
            ("Punjab", "Punjab"),
            ("Sindh", "Sindh"),
            ("Khyber Pakhtunkhwa", "Khyber Pakhtunkhwa"),
            ("Balochistan", "Balochistan"),
        ]
    )

    def __init__(self, *args, enforce_current_month=True, **kwargs):
        super().__init__(*args, **kwargs)
        self.enforce_current_month = enforce_current_month
        self.current_month = get_current_month_range()
        self.fields["invoice_date"].widget.attrs.update(
            {
                "min": self.current_month.start.isoformat(),
                "max": self.current_month.end.isoformat(),
                "data-current-month-error": current_month_validation_message(
                    self.current_month
                ),
            }
        )
        self.invoice_date_reset_for_current_month = False
        if not self.is_bound:
            if self.instance.pk:
                if not self.current_month.contains(self.instance.invoice_date):
                    # Opening an old Draft never writes to the database; the
                    # editor starts on today so a save must use this month.
                    self.initial["invoice_date"] = self.current_month.today
                    self.invoice_date_reset_for_current_month = True
            elif not self.initial.get("invoice_date"):
                self.initial["invoice_date"] = self.current_month.today

    def clean_invoice_date(self):
        invoice_date = self.cleaned_data["invoice_date"]
        if self.enforce_current_month and not self.current_month.contains(invoice_date):
            raise forms.ValidationError(
                current_month_validation_message(self.current_month)
            )
        return invoice_date

    def clean_buyer_ntn_cnic(self):
        # Buyer NTN/CNIC is an identifier (e.g. "I329682"), not a number;
        # keep it as a string and reject non-alphanumeric input.
        ntn_cnic = self.cleaned_data["buyer_ntn_cnic"].strip()
        if ntn_cnic and not NTN_OR_CNIC.match(ntn_cnic):
            raise forms.ValidationError(
                "Buyer NTN/CNIC can contain only letters and numbers."
            )
        return ntn_cnic

    def clean(self):
        cleaned = super().clean()
        registration_type = cleaned.get("buyer_registration_type")
        ntn_cnic = (cleaned.get("buyer_ntn_cnic") or "").strip()
        if registration_type == "Registered" and not ntn_cnic:
            # Unregistered buyers may omit NTN/CNIC; registered buyers cannot.
            self.add_error(
                "buyer_ntn_cnic",
                "Buyer NTN/CNIC is required for a registered buyer.",
            )
        return cleaned

    class Meta:
        model = Invoice
        fields = [
            "invoice_ref_no",
            "invoice_date",
            "invoice_type",
            "buyer_ntn_cnic",
            "buyer_business_name",
            "buyer_registration_type",
            "buyer_province",
            "buyer_strn",
            "buyer_address",
        ]
        widgets = {
            "invoice_date": forms.DateInput(attrs={"type": "date"}),
            "buyer_address": forms.TextInput(),
        }
        labels = {
            "invoice_ref_no": "Invoice Reference No",
            "invoice_date": "Invoice Date",
            "invoice_type": "Invoice Type",
            "buyer_ntn_cnic": "Buyer NTN/CNIC",
            "buyer_business_name": "Buyer Business Name",
            "buyer_address": "Buyer Address",
        }


class InvoiceItemForm(forms.ModelForm):
    # Fields the user actually types into. A line with nothing in any of them is
    # just an untouched extra row left on the page: the 0.00 defaults in the tax
    # and discount inputs must never turn it into a line that gets validated.
    USER_ENTERED_FIELDS = (
        "product_master",
        "sale_type",
        "hs_code",
        "product_description",
        "rate",
        "uom",
        "kg_per_man",
        "quantity",
        "unit_price",
    )

    product_master = forms.ModelChoiceField(
        queryset=Product.objects.none(), required=False, label="Item (from Master)"
    )
    sale_type = SaleTypeChoiceField(
        label="Sale Type",
        choices=[("", "Select sale type")],
    )
    hs_code = forms.CharField(
        label="HS Code",
        max_length=20,
        widget=forms.TextInput(
            attrs={
                # Suggestions come from the shared "hs-code-options" datalist,
                # but any manual value is accepted (not limited to the list).
                "list": "hs-code-options",
                "placeholder": "e.g. 8471.3000",
            }
        ),
    )
    rate = FBRRateChoiceField(
        label="Rate",
        choices=[
            ("", "Select rate (%)"),
            ("0", "0%"),
            ("5", "5%"),
            ("18", "18%"),
            # Stored and sent to FBR exactly as the literal string "Exempt".
            ("Exempt", "Exempt"),
        ]
    )
    uom = forms.ChoiceField(
        label="UoM",
        choices=[("", "Select UoM"), ("Numbers, pieces, units", "Each"), ("Kg", "Kg"), ("Liter", "Liter"), ("man", "Man (kg per man set per product)")]
    )
    # Per-line kg-per-man factor for "man" lines. Not a model field: it is
    # prefilled from the selected product (or typed on the line) and frozen
    # into the line snapshot in _post_clean. Hidden unless the unit is man.
    kg_per_man = forms.DecimalField(
        label="Kg per man",
        required=False,
        max_digits=10,
        decimal_places=3,
        widget=forms.NumberInput(
            attrs={"step": "0.001", "min": "0.001", "inputmode": "decimal"}
        ),
        help_text="Weight of 1 man in kg, e.g. 40 or 37.324.",
    )
    # Six places everywhere numeric, matching the model columns; Django
    # derives each input's step attribute from decimal_places, so these
    # accept 12.123456 (and the page's checkValidity() gate stays green).
    further_tax = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        initial=0,
        label="Further Tax",
    )
    extra_tax = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        initial=0,
        label="Extra Tax",
    )
    fed_payable = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        initial=0,
        label="FED Payable",
    )
    discount = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        initial=0,
        label="Discount",
    )
    sales_tax_withheld_at_source = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        initial=0,
        label="ST Withheld at Source",
    )
    fixed_notified_value_or_retail_price = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        initial=0,
        label="Fixed/Notified Value or Retail Price",
    )
    unit_retail_price = forms.DecimalField(
        required=False,
        decimal_places=DECIMAL_PLACES,
        max_digits=MAX_DIGITS,
        widget=forms.NumberInput(attrs={"step": "0.000001"}),
        label="Unit Retail Price",
    )
    sro_schedule_no = forms.CharField(
        label="SRO Schedule No",
        max_length=150,
        required=False,
        widget=forms.TextInput(
            attrs={
                # Suggestions come from the shared "sro-schedule-options"
                # datalist, but any manual value is accepted.
                "list": "sro-schedule-options",
                "placeholder": "e.g. SRO-01",
            }
        ),
    )
    sro_item_serial_no = forms.CharField(
        label="SRO Item Serial No",
        max_length=150,
        required=False,
        widget=forms.TextInput(
            attrs={
                # Suggestions come from the shared "sro-serial-options"
                # datalist, but any manual value is accepted.
                "list": "sro-serial-options",
                "placeholder": "e.g. 1",
            }
        ),
    )

    def __init__(
        self,
        *args,
        company=None,
        allow_disabled_sale_types=False,
        buyer_registration_type="",
        invoice_date=None,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)
        self.company = company
        self.allow_disabled_sale_types = allow_disabled_sale_types
        self.buyer_registration_type = buyer_registration_type or getattr(
            getattr(self.instance, "invoice", None), "buyer_registration_type", ""
        )
        self.invoice_date = invoice_date
        available = (
            SALE_TYPE_BY_NAME.values()
            if allow_disabled_sale_types or company is None
            else enabled_sale_types(company)
        )
        sale_type_choices = [("", "Select sale type")] + [
            (sale_type.name, sale_type.name) for sale_type in available
        ]
        if allow_disabled_sale_types:
            sale_type_choices.extend(
                choice
                for choice in LEGACY_SALE_TYPE_CHOICES
                if choice[0] not in {value for value, _label in sale_type_choices}
            )
        current_sale_type = (getattr(self.instance, "sale_type", "") or "").strip()
        if not current_sale_type and not self.initial.get("sale_type"):
            self.initial["sale_type"] = DEFAULT_SALE_TYPE.name
        if current_sale_type and current_sale_type not in {
            value for value, _label in sale_type_choices
        }:
            if (
                current_sale_type in SALE_TYPE_BY_NAME
                and company is not None
                and not allow_disabled_sale_types
            ):
                label = f"{current_sale_type} (disabled in settings)"
            else:
                label = current_sale_type
            sale_type_choices.append((current_sale_type, label))
        self.fields["sale_type"].choices = sale_type_choices
        self.fields["sale_type"].initial = DEFAULT_SALE_TYPE.name
        self.fields["sale_type"].widget.attrs[
            "data-retail-price-required-sale-type"
        ] = THIRD_SCHEDULE_SALE_TYPE
        if company is not None:
            self.fields["product_master"].queryset = Product.objects.filter(
                company=company, is_active=True
            ).order_by("item_name")
        if self.instance.pk and self.instance.rate not in (None, ""):
            # The model stores numeric rates as strings ("18.00") while the
            # ChoiceField options are plain strings ("0"/"5"/"18"), so the
            # saved option would render unselected on the edit form.
            # Normalise numeric values; keep "Exempt" exactly as stored.
            try:
                self.initial["rate"] = str(
                    Decimal(self.instance.rate).quantize(Decimal("1"))
                )
            except InvalidOperation:
                self.initial["rate"] = self.instance.rate
            if self.initial["rate"] not in {
                value for value, _label in self.fields["rate"].choices
            }:
                self.fields["rate"].choices = [
                    *self.fields["rate"].choices,
                    (self.initial["rate"], self.initial["rate"]),
                ]
        for field_name in [
            "unit_price",
            "further_tax",
            "extra_tax",
            "fed_payable",
            "discount",
            "sales_tax_withheld_at_source",
            "fixed_notified_value_or_retail_price",
            "unit_retail_price",
        ]:
            self.fields[field_name].required = False
        for field_name in [
            "value_sales_excluding_tax",
            "total_values",
        ]:
            self.fields[field_name].required = False
            self.fields[field_name].disabled = True

        # The columns now hold six places, so a stored 100 would reappear in
        # the edit form as "100.000000". Show the decimals that are actually
        # there instead (100.00 / 12.123456); ungrouped, because a number
        # input cannot contain commas.
        #
        # The initial stays a Decimal, not the trimmed string: the page renders
        # the zero-default money fields with value="0.00", and Django compares
        # that submitted Decimal against the initial to decide whether the form
        # changed. A string initial would never equal a Decimal, so an
        # untouched extra row looked "changed", got validated and blocked the
        # save with required errors. str(Decimal) renders the same text.
        for field_name in (
            "quantity",
            "unit_price",
            "value_sales_excluding_tax",
            "sales_tax",
            "total_values",
            "fixed_notified_value_or_retail_price",
            "sales_tax_withheld_at_source",
            "further_tax",
            "extra_tax",
            "fed_payable",
            "discount",
            "unit_retail_price",
        ):
            stored = getattr(self.instance, field_name, None)
            if stored is not None:
                self.initial[field_name] = Decimal(
                    format_decimal(stored, grouping=False)
                )
        self.initial["is_retail_price_tax_inclusive"] = (
            getattr(self.instance, "is_retail_price_tax_inclusive", False)
        )

        # Dynamically build UOM choices based on submitted or initial hs_code
        hs_code = ""
        uom_val = ""
        sale_type_value = ""
        rate_value = ""

        if self.is_bound and self.data:
            prefix_hs = self.add_prefix("hs_code")
            prefix_uom = self.add_prefix("uom")
            hs_code = (self.data.get(prefix_hs) or self.data.get("hs_code") or "").strip()
            uom_val = (self.data.get(prefix_uom) or self.data.get("uom") or "").strip()
            sale_type_value = (
                self.data.get(self.add_prefix("sale_type"))
                or self.data.get("sale_type")
                or ""
            ).strip()
            rate_value = (
                self.data.get(self.add_prefix("rate")) or self.data.get("rate") or ""
            ).strip()

        if not hs_code:
            hs_code = (
                self.initial.get("hs_code")
                or getattr(self.instance, "hs_code", "")
                or ""
            ).strip()
        if not sale_type_value:
            sale_type_value = (
                self.initial.get("sale_type")
                or getattr(self.instance, "sale_type", "")
                or ""
            ).strip()
        if not rate_value:
            rate_value = (
                self.initial.get("rate") or getattr(self.instance, "rate", "") or ""
            ).strip()
        if not uom_val:
            uom_val = (
                self.initial.get("uom")
                or getattr(self.instance, "uom", "")
                or ""
            ).strip()

        choices = [
            ("", "Select UoM"),
            ("Numbers, pieces, units", "Each"),
            ("Kg", "Kg"),
            ("Liter", "Liter"),
            # Cotton trade sells by the "man"; FBR does not know it, so the
            # line is converted to kg at submission using its kg-per-man
            # value (see unit_conversion).
            ("man", "Man (kg per man set per product)"),
        ]
        seen_values = {val for val, _label in choices}
        seen_values.add("Each")

        self.available_hs_uoms = None
        if hs_code and HS_CODE_RE.match(hs_code) and company is not None:
            self.available_hs_uoms = hs_uoms(company, hs_code, cache_only=True)
            for item in self.available_hs_uoms or []:
                desc = (item.get("description") or "").strip()
                if desc and desc not in seen_values:
                    choices.append((desc, desc))
                    seen_values.add(desc)

        if self.available_hs_uoms:
            fbr_units = {item["description"] for item in self.available_hs_uoms}
            choices = [("", "Select UoM")] + [
                (description, description) for description in sorted(fbr_units)
            ]
            if "KG" in fbr_units:
                choices.append(("man", "Man (kg per man set per product)"))
            if uom_val in fbr_units or (
                uom_val and normalize_unit(uom_val) is not None and "KG" in fbr_units
            ):
                if uom_val not in {value for value, _label in choices}:
                    choices.append((uom_val, uom_val))
        elif uom_val and uom_val not in {value for value, _label in choices}:
            choices.append((uom_val, uom_val))

        self.fields["uom"].choices = choices

        retail_price_required = requires_unit_retail_price(sale_type_value)
        self.fields["unit_retail_price"].required = retail_price_required
        if retail_price_required:
            self.fields["unit_retail_price"].widget.attrs["min"] = "0.000001"
        else:
            self.fields["unit_retail_price"].widget.attrs.pop("min", None)
        if retail_price_required:
            for field_name in (
                "value_sales_excluding_tax",
                "sales_tax",
                "total_values",
                "fixed_notified_value_or_retail_price",
                "further_tax",
                "extra_tax",
            ):
                self.fields[field_name].disabled = True
        if rate_value:
            self.fields["sales_tax"].required = (
                parse_rate_description(rate_value) is None
                and not requires_unit_retail_price(sale_type_value)
            )

        # Pre-fill the kg-per-man input for man lines so editing an existing
        # draft round-trips the factor already frozen on the line, and a fresh
        # man line starts at the suggested default (overridable + validated).
        uom_for_initial = uom_val or (self.initial.get("uom") or "")
        if normalize_unit(uom_for_initial) is not None:
            stored_factor = getattr(self.instance, "conversion_factor", None)
            if (
                getattr(self.instance, "entered_unit", "")
                and stored_factor not in (None, Decimal("1"))
            ):
                self.initial["kg_per_man"] = stored_factor
            elif "kg_per_man" not in self.initial:
                self.initial["kg_per_man"] = DEFAULT_KG_PER_MAN

    def clean(self):
        cleaned = super().clean()
        uom = cleaned.get("uom") or ""
        kg_per_man = cleaned.get("kg_per_man")
        sale_type = cleaned.get("sale_type") or ""
        rate = cleaned.get("rate") or ""
        quantity = cleaned.get("quantity")
        unit_price = cleaned.get("unit_price")
        if requires_unit_retail_price(sale_type):
            parsed_rate = parse_rate_description(rate)
            unit_retail_price = cleaned.get("unit_retail_price")
            if not parsed_rate or parsed_rate["kind"] != "percentage":
                self.add_error(
                    "rate",
                    "3rd Schedule Goods requires an FBR percentage rate.",
                )
            elif unit_retail_price is not None and unit_retail_price <= 0:
                self.add_error(
                    "unit_retail_price",
                    "Ensure this value is greater than or equal to 0.000001.",
                )
            elif (
                quantity is not None
                and unit_price is not None
                and unit_retail_price is not None
            ):
                calculated = compute_third_schedule_line(
                    unit_selling_price_excl_tax=unit_price,
                    quantity=quantity,
                    unit_retail_price=unit_retail_price,
                    is_retail_price_tax_inclusive=cleaned.get(
                        "is_retail_price_tax_inclusive", False
                    ),
                    tax_rate_percent=parsed_rate["percent"],
                    fed_payable=cleaned.get("fed_payable") or Decimal("0"),
                    discount=cleaned.get("discount") or Decimal("0"),
                )
                cleaned["value_sales_excluding_tax"] = calculated[
                    "value_sales_excluding_tax"
                ]
                cleaned["fixed_notified_value_or_retail_price"] = calculated[
                    "fixed_notified_value_or_retail_price"
                ]
                cleaned["sales_tax"] = calculated["sales_tax"]
                cleaned["further_tax"] = Decimal("0")
                cleaned["extra_tax"] = Decimal("0")
                cleaned["total_values"] = calculated["total_values"]
        else:
            cleaned["unit_retail_price"] = (
                cleaned.get("unit_retail_price") or Decimal("0")
            )
            cleaned["is_retail_price_tax_inclusive"] = False
            cleaned["fixed_notified_value_or_retail_price"] = cleaned[
                "unit_retail_price"
            ]
        if (
            not requires_unit_retail_price(sale_type)
            and rate
            and quantity is not None
            and unit_price is not None
        ):
            tax_quantity = quantity
            if normalize_unit(uom) is not None:
                kg_factor = cleaned.get("kg_per_man")
                product = cleaned.get("product_master")
                if kg_factor is None and product is not None:
                    kg_factor = product.kg_per_man
                if kg_factor is None:
                    kg_factor = DEFAULT_KG_PER_MAN
                tax_quantity *= kg_factor
            calculated_tax = calculate_sales_tax(
                rate_description=rate,
                value_excluding_tax=unit_price * quantity,
                quantity=tax_quantity,
            )
            if calculated_tax is None:
                if cleaned.get("sales_tax") is None:
                    self.add_error(
                        "sales_tax",
                        "Enter sales tax manually because this rate description is not recognized.",
                    )
            else:
                cleaned["sales_tax"] = calculated_tax.quantize(
                    Decimal(1).scaleb(-DECIMAL_PLACES)
                )
        if sale_type == "Cotton ginners":
            if self.buyer_registration_type != "Registered":
                self.add_error(
                    None,
                    "Cotton ginners requires a Registered buyer (FBR error 0100).",
                )
            applicable = cleaned.get("sales_tax")
            withheld = cleaned.get("sales_tax_withheld_at_source")
            if applicable is not None and withheld is not None:
                if withheld != applicable and withheld != Decimal("0"):
                    self.add_error(
                        "sales_tax_withheld_at_source",
                        "Cotton ginners: salesTaxWithheldAtSource must equal "
                        "salesTaxApplicable or be zero (FBR error 0050).",
                    )
        if not self.allow_disabled_sale_types:
            self._validate_fbr_rate_and_sros(cleaned)
        if normalize_unit(uom) is not None:
            # A man line must carry a positive kg-per-man to convert by.
            if kg_per_man is None:
                self.add_error(
                    "kg_per_man", "Enter the weight of 1 man in kg (e.g. 40)."
                )
            elif kg_per_man <= 0:
                self.add_error(
                    "kg_per_man", "Kg per man must be greater than zero."
                )
        return cleaned

    def _validate_fbr_rate_and_sros(self, cleaned):
        if not self.company or not cleaned.get("sale_type") or not self.invoice_date:
            return
        rate_id = self.data.get(self.add_prefix("rate_id"), "")
        try:
            rates = sale_type_rates(
                self.company,
                cleaned["sale_type"],
                self.company.province,
                self.invoice_date,
                cache_only=not bool(rate_id),
            )
        except Exception:
            return
        if rates is None or not rates:
            return
        selected_rate = next(
            (
                item
                for item in rates
                if item["id"] == rate_id
                and item["description"] == cleaned.get("rate")
            ),
            None,
        )
        if selected_rate is None:
            self.add_error("rate", "Select a rate returned for this sale type.")
            return

        try:
            schedules = sro_schedules(
                self.company,
                selected_rate["id"],
                self.company.province,
                self.invoice_date,
                cache_only=not bool(rate_id),
            )
        except Exception:
            return
        if schedules is None or not schedules:
            return
        schedule_id = self.data.get(self.add_prefix("sro_schedule_id"), "")
        selected_schedule = next(
            (
                item
                for item in schedules
                if item["id"] == schedule_id
                and item["description"] == cleaned.get("sro_schedule_no")
            ),
            None,
        )
        if selected_schedule is None:
            self.add_error("sro_schedule_no", "Select an SRO schedule returned by FBR.")
            return
        try:
            items = sro_items(
                self.company,
                selected_schedule["id"],
                self.invoice_date,
                cache_only=not bool(schedule_id),
            )
        except Exception:
            return
        if items is None or not items:
            return
        item_id = self.data.get(self.add_prefix("sro_item_id"), "")
        if not any(
            item["id"] == item_id
            and item["description"] == cleaned.get("sro_item_serial_no")
            for item in items
        ):
            self.add_error(
                "sro_item_serial_no", "Select an SRO item serial returned by FBR."
            )

    def _post_clean(self):
        super()._post_clean()
        # kg_per_man is not a model field, so carry it onto the instance as
        # the transient hint calculate_values() freezes into the snapshot.
        hint = self.cleaned_data.get("kg_per_man")
        # Agents and API callers may select the product without sending the
        # line's kg-per-man: the product's own value wins over nothing.
        if hint is None and normalize_unit(self.cleaned_data.get("uom") or "") is not None:
            product = self.cleaned_data.get("product_master")
            if product is not None and product.kg_per_man:
                hint = product.kg_per_man
        self.instance.kg_per_man_input = hint

    def _has_user_entry(self):
        """True when any field the user types into holds a submitted value."""
        for field_name in self.USER_ENTERED_FIELDS:
            field = self.fields.get(field_name)
            if field is None or field.disabled:
                continue
            raw = field.widget.value_from_datadict(
                self.data, self.files, self.add_prefix(field_name)
            )
            if isinstance(raw, (list, tuple)):
                raw = next((part for part in raw if (part or "").strip()), "")
            if str(raw or "").strip():
                return True
        return False

    def has_changed(self):
        # An empty extra line stays invisible: Django's empty_permitted check
        # only skips a form Django considers unchanged, and hand-cleared 0.00
        # defaults would otherwise count as a change on their own. A line the
        # user did start filling in is still compared normally, so it gets its
        # full validation.
        if self.is_bound and not self._has_user_entry():
            return False
        return super().has_changed()

    def clean_hs_code(self):
        # Manual entry is allowed; only enforce the FBR HS code shape.
        hs_code = self.cleaned_data["hs_code"].strip()
        if hs_code and not HS_CODE_RE.match(hs_code):
            raise forms.ValidationError(
                "HS code must look like 8471.3000 (4 digits, a dot, then 4 digits)."
            )
        return hs_code

    def clean_uom(self):
        uom = (self.cleaned_data.get("uom") or "").strip()
        if not uom:
            return uom

        hs_code = (
            self.cleaned_data.get("hs_code")
            or self.initial.get("hs_code")
            or getattr(self.instance, "hs_code", "")
            or ""
        ).strip()
        available = getattr(self, "available_hs_uoms", None)
        if (
            available is None
            and hs_code
            and HS_CODE_RE.match(hs_code)
            and self.company is not None
        ):
            available = hs_uoms(self.company, hs_code, cache_only=True)
        if available:
            valid_hs = {item.get("description", "").strip() for item in available}
            outgoing_uom = "KG" if normalize_unit(uom) is not None else uom
            if outgoing_uom in valid_hs:
                return uom
            raise forms.ValidationError("Select a valid UoM for this HS code.")

        valid_values = {val for val, _label in self.fields["uom"].choices}
        if uom in valid_values or uom == "Each" or normalize_unit(uom) is not None:
            return uom
        if hs_code and HS_CODE_RE.match(hs_code) and self.company is not None:
            # An unavailable reference lookup must not block the manual UoM path.
            return uom

        raise forms.ValidationError("Select a valid UoM for this HS code.")


    class Meta:
        model = InvoiceItem
        fields = [
            "product_description",
            "hs_code",
            "sale_type",
            "uom",
            "rate",
            "quantity",
            "unit_price",
            "unit_retail_price",
            "is_retail_price_tax_inclusive",
            "value_sales_excluding_tax",
            "sales_tax",
            "total_values",
            "fixed_notified_value_or_retail_price",
            "sales_tax_withheld_at_source",
            "further_tax",
            "extra_tax",
            "fed_payable",
            "discount",
            "sro_schedule_no",
            "sro_item_serial_no",
        ]
        widgets = {
            "product_description": forms.TextInput(),
        }
        labels = {
            "product_description": "Product Description",
            "unit_price": "Price/Unit",
            "quantity": "Quantity",
            "value_sales_excluding_tax": "Value Excl. Sales Tax",
            "sales_tax": "Sales Tax",
            "total_values": "Total Sales Value",
        }


InvoiceItemFormSet = inlineformset_factory(
    Invoice,
    InvoiceItem,
    form=InvoiceItemForm,
    extra=1,
    min_num=1,
    validate_min=True,
    can_delete=True,
)


class BulkImportForm(forms.Form):
    file = forms.FileField(label="CSV / Excel Invoice File")
