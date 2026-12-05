from django import forms

from fbr.validators import NTN_OR_CNIC
from integrations.models import AVAILABLE_SCOPES

from .models import Company, WorkstationName


class CompanySettingsForm(forms.ModelForm):
    # Optional company logo for the invoice PDF header; PNG/JPG only.
    logo = forms.ImageField(
        required=False,
        label="Company Logo",
        widget=forms.ClearableFileInput(attrs={"accept": "image/png,image/jpeg"}),
        help_text="Recommended size: 50 \u00d7 50 px. Optional.",
    )
    # NOTE: the old "Include Post Fee" checkbox lived here. It moved to the
    # Invoice Settings page (companies:invoice_settings), where it renders as
    # the Post Fee toggle backed by the very same Company.include_post_fee
    # column — one source of truth, existing state untouched.
    class Meta:
        model = Company
        fields = [
            "legal_name",
            "ntn",
            "strn",
            "address",
            "province",
            "logo",
        ]
        labels = {
            "legal_name": "Business Name",
            "ntn": "NTN",
            "strn": "STRN",
            "address": "Address",
            "province": "Province",
        }
        widgets = {"address": forms.Textarea(attrs={"rows": 3})}

    def clean_ntn(self):
        # NTN/CNIC can contain letters (e.g. "I329682"); reject anything
        # that is not purely alphanumeric instead of silently rewriting it.
        ntn = self.cleaned_data["ntn"].strip()
        if ntn and not NTN_OR_CNIC.match(ntn):
            raise forms.ValidationError(
                "NTN/CNIC can contain only letters and numbers."
            )
        return ntn

    def clean_logo(self):
        logo = self.cleaned_data.get("logo")
        # None/False means "unchanged" or "cleared" — nothing to validate.
        if logo in (None, False):
            return logo
        if getattr(logo, "content_type", "") not in {"image/png", "image/jpeg"}:
            raise forms.ValidationError("Only PNG or JPG images are accepted.")
        if logo.size > 1024 * 1024:
            raise forms.ValidationError("The logo must be 1 MB or smaller.")
        return logo


class FBRConnectionForm(forms.ModelForm):
    # Write-only token input: never rendered back to the browser.
    fbr_api_token = forms.CharField(
        required=False,
        label="FBR API Token",
        widget=forms.PasswordInput(
            attrs={"autocomplete": "off", "class": "pr-10"}
        ),
        help_text="Leave blank to keep the currently saved token.",
    )

    class Meta:
        model = Company
        fields = ["fbr_environment"]
        labels = {"fbr_environment": "FBR Environment"}

    def save(self, commit=True):
        token = (self.cleaned_data.get("fbr_api_token") or "").strip()
        changed = False
        if token:
            self.instance.fbr_api_token = token
            changed = True
        if "fbr_environment" in self.changed_data:
            changed = True
        if changed:
            # New/changed credentials must be re-verified by an administrator;
            # saving credentials alone never verifies the connection.
            self.instance.connection_status = Company.ConnectionStatus.PENDING_VERIFICATION
        return super().save(commit)


class GenerateAPICredentialForm(forms.Form):
    label = forms.CharField(
        max_length=100,
        required=False,
        label="Key label",
        help_text="Optional name to tell keys apart, e.g. \"Desktop Agent\".",
    )
    scopes = forms.MultipleChoiceField(
        choices=AVAILABLE_SCOPES,
        widget=forms.CheckboxSelectMultiple,
        label="Scopes",
    )


class WorkstationNameForm(forms.ModelForm):
    """Edit the friendly label of one source PC. Blank means "no label";
    CharField.strip=True handles whitespace. Max length comes from the
    model (60) and is enforced here on save."""

    class Meta:
        model = WorkstationName
        fields = ["display_name"]
        widgets = {
            "display_name": forms.TextInput(
                attrs={"maxlength": "60", "placeholder": "e.g. Shop Floor PC 1"}
            )
        }
