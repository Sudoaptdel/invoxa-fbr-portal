from django import forms

from unit_conversion import DEFAULT_KG_PER_MAN, normalize_unit

from .models import Product


# Suggestion list for the UoM combo. These are hints only: the field stays a
# free-typed <input list=...> so any value saves exactly as today. "man" is
# the newly supported cotton-trade unit whose kg weight is per-product.
UOM_SUGGESTIONS = [
    "Numbers, pieces, units",
    "Kg",
    "Liter",
    "man",
]


class ProductForm(forms.ModelForm):
    # Rendered as its own number input; shown only when the UoM normalises
    # to man. Required-ness is decided in clean() from the UoM, not here.
    kg_per_man = forms.DecimalField(
        label="Kg per man",
        required=False,
        max_digits=10,
        decimal_places=3,
        initial=DEFAULT_KG_PER_MAN,
        widget=forms.NumberInput(
            attrs={
                "step": "0.001",
                "min": "0.001",
                "inputmode": "decimal",
                "class": "kg-per-man-input",
            }
        ),
        help_text="Weight of 1 man in kg, e.g. 40 or 37.324.",
    )

    class Meta:
        model = Product
        fields = [
            "item_code",
            "item_name",
            "item_type",
            "hs_code",
            "uom",
            "kg_per_man",
            "purchase_price",
            "sale_price",
            "is_active",
        ]
        widgets = {
            # Editable combo: dropdown of suggestions that still allows free
            # typing (a datalist never restricts the value). Saving works for
            # any text, exactly as it did with the plain text input before.
            "uom": forms.TextInput(attrs={"list": "uom-suggestions", "autocomplete": "off"}),
        }
        labels = {
            "item_code": "Item Code",
            "item_name": "Item Name",
            "item_type": "Item Type",
            "hs_code": "HS Code",
            "uom": "UoM",
            "purchase_price": "Purchase Price",
            "sale_price": "Sale Price",
            "is_active": "Active",
        }

    def clean_uom(self):
        # Trim only; every value remains acceptable (no restriction added).
        return (self.cleaned_data.get("uom") or "").strip()

    def clean(self):
        cleaned = super().clean()
        uom = cleaned.get("uom") or ""
        kg_per_man = cleaned.get("kg_per_man")
        if normalize_unit(uom) is not None:
            # A man product must carry a positive weight per man.
            if kg_per_man is None:
                self.add_error(
                    "kg_per_man", "Enter the weight of 1 man in kg."
                )
            elif kg_per_man <= 0:
                self.add_error(
                    "kg_per_man", "Kg per man must be greater than zero."
                )
        else:
            # Any other unit stores no factor at all.
            cleaned["kg_per_man"] = None
        return cleaned
