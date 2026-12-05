from django import forms
from django.contrib.auth import get_user_model
from django.contrib.auth.forms import AuthenticationForm
from django.contrib.auth.password_validation import validate_password

from companies.models import Company


class RegistrationForm(forms.ModelForm):
    password = forms.CharField(widget=forms.PasswordInput, label="Password")
    password_confirmation = forms.CharField(
        widget=forms.PasswordInput, label="Password Confirmation"
    )
    legal_name = forms.CharField(max_length=200, label="Legal Name")
    ntn = forms.CharField(max_length=20, label="NTN")
    address = forms.CharField(widget=forms.Textarea, label="Address")
    province = forms.CharField(max_length=80, label="Province")

    class Meta:
        model = get_user_model()
        fields = ["email", "first_name", "last_name"]
        labels = {
            "email": "Email",
            "first_name": "First Name",
            "last_name": "Last Name",
        }

    def clean_email(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email:
            user = get_user_model().objects.filter(email__iexact=email).first()
            if user and user.is_email_verified:
                raise forms.ValidationError("This email is already registered.")
        return email

    def clean_ntn(self):
        ntn = (self.cleaned_data.get("ntn") or "").strip()
        email = (self.cleaned_data.get("email") or "").strip().lower()
        unverified_user = (
            get_user_model()
            .objects.filter(email__iexact=email, is_email_verified=False)
            .first()
            if email
            else None
        )
        if ntn:
            qs = Company.objects.filter(ntn__iexact=ntn)
            if unverified_user:
                qs = qs.exclude(owner=unverified_user)
            if qs.exists():
                raise forms.ValidationError(
                    "This NTN is already registered by another company."
                )
        return ntn

    def clean(self):
        cleaned_data = super().clean()
        if cleaned_data.get("password") != cleaned_data.get("password_confirmation"):
            raise forms.ValidationError("The passwords do not match.")
        if cleaned_data.get("password"):
            validate_password(cleaned_data["password"], self.instance)
        return cleaned_data

    def validate_unique(self):
        email = (self.cleaned_data.get("email") or "").strip().lower()
        if email:
            existing = (
                get_user_model()
                .objects.filter(email__iexact=email, is_email_verified=False)
                .first()
            )
            if existing:
                exclude = self._get_validation_exclusions()
                exclude.add("email")
                try:
                    self.instance.validate_unique(exclude=exclude)
                except forms.ValidationError as e:
                    self._update_errors(e)
                return
        super().validate_unique()

    def save(self, commit=True):
        email = self.cleaned_data["email"]
        existing_user = (
            get_user_model()
            .objects.filter(email__iexact=email, is_email_verified=False)
            .first()
        )
        if existing_user:
            user = existing_user
            user.first_name = self.cleaned_data["first_name"]
            user.last_name = self.cleaned_data["last_name"]
        else:
            user = super().save(commit=False)

        user.set_password(self.cleaned_data["password"])
        user.account_status = user.AccountStatus.PENDING_VERIFICATION
        if commit:
            user.save()
            Company.objects.update_or_create(
                owner=user,
                defaults={
                    "legal_name": self.cleaned_data["legal_name"],
                    "ntn": self.cleaned_data["ntn"],
                    "address": self.cleaned_data["address"],
                    "province": self.cleaned_data["province"],
                },
            )
        return user


class OTPVerificationForm(forms.Form):
    code = forms.CharField(
        min_length=6,
        max_length=6,
        strip=True,
        label="Verification code",
        help_text="Enter the six-digit code sent to your email.",
    )

    def clean_code(self):
        code = self.cleaned_data["code"]
        if not code.isdigit():
            raise forms.ValidationError("Enter the six-digit code from your email.")
        return code


class EmailAuthenticationForm(AuthenticationForm):
    username = forms.EmailField(label="Email address")

    def confirm_login_allowed(self, user):
        super().confirm_login_allowed(user)
        if not user.is_email_verified:
            raise forms.ValidationError(
                "Verify your email address before signing in.", code="email_unverified"
            )
        blocked = {
            user.AccountStatus.SUSPENDED,
            user.AccountStatus.REJECTED,
            user.AccountStatus.DISABLED,
        }
        if user.account_status in blocked:
            raise forms.ValidationError(
                "This account is not currently available.", code="inactive_account"
            )
