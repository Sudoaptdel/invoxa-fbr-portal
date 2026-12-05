from django import forms

from fbr.validators import NTN_OR_CNIC

from .models import Customer


class CustomerForm(forms.ModelForm):
    def clean_ntn_cnic(self):
        # Customer NTN/CNIC flows into invoice buyer data, so it follows the
        # same alphanumeric string rule as seller/buyer NTN/CNIC.
        ntn_cnic = self.cleaned_data["ntn_cnic"].strip()
        if ntn_cnic and not NTN_OR_CNIC.match(ntn_cnic):
            raise forms.ValidationError(
                "NTN/CNIC can contain only letters and numbers."
            )
        return ntn_cnic

    class Meta:
        model = Customer
        fields = [
            "business_name",
            "contact_person",
            "email",
            "ntn_cnic",
            "registration_type",
            "strn",
            "province",
            "address",
            "is_active",
        ]
        labels = {
            "business_name": "Business Name",
            "contact_person": "Contact Person",
            "email": "Email",
            "ntn_cnic": "NTN / CNIC",
            "registration_type": "Registration Type",
            "strn": "STRN",
            "province": "Province",
            "address": "Address",
            "is_active": "Active",
        }
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}
