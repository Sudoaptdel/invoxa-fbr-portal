from datetime import date, timedelta
from decimal import Decimal

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import views as auth_views
from django.contrib.auth import get_user_model
from django.contrib.auth.decorators import login_required
from django.db.models import DecimalField, Sum, Value
from django.db.models.functions import Coalesce
from django.shortcuts import redirect, render
from django.urls import reverse_lazy
from django.utils import timezone
from django.views.decorators.http import require_http_methods

from .forms import EmailAuthenticationForm, OTPVerificationForm, RegistrationForm
from .models import EmailVerificationOTP
from .rate_limits import (
    RATE_LIMIT_MESSAGE,
    otp_rate_limited,
    record_reset_request,
    reset_rate_limited,
)
from .services import issue_email_verification_otp, verify_email_otp

from fbr.models import FBRSubmission
from invoices.models import Invoice


def landing(request):
    return render(request, "accounts/landing.html")


def setup_guide(request):
    """Public 'Getting Started' onboarding page (animated step-by-step guide)."""
    return render(request, "accounts/setup_guide.html")


def register(request):
    if request.user.is_authenticated:
        return redirect("accounts:dashboard")
    if request.method == "POST":
        form = RegistrationForm(request.POST)
        # Rate-limit OTP requests per submitted email before anything sends.
        if otp_rate_limited(request.POST.get("email", "")):
            form.add_error(None, RATE_LIMIT_MESSAGE)
            return render(request, "accounts/register.html", {"form": form}, status=429)
        if form.is_valid():
            user = form.save()
            issue_email_verification_otp(user)
            request.session["verification_user_id"] = user.pk
            return redirect("accounts:verify_email")
    else:
        form = RegistrationForm()
    return render(request, "accounts/register.html", {"form": form})


def verify_email(request):
    if request.user.is_authenticated:
        return redirect("accounts:dashboard")
    user_id = request.session.get("verification_user_id")
    email_param = (
        (request.GET.get("email") or request.POST.get("email") or "").strip().lower()
    )
    user = get_user_model().objects.filter(pk=user_id).first() if user_id else None
    if not user and email_param:
        user = (
            get_user_model()
            .objects.filter(email__iexact=email_param, is_email_verified=False)
            .first()
        )
        if user:
            request.session["verification_user_id"] = user.pk

    if user is None:
        if user_id:
            request.session.pop("verification_user_id", None)
            if not email_param:
                messages.error(
                    request, "Verification expired. Please register a new account."
                )
                return redirect("accounts:register")
        return render(
            request,
            "accounts/verify_email.html",
            {"form": OTPVerificationForm(), "email": None},
        )

    otp = EmailVerificationOTP.objects.filter(user=user).order_by("-created_at").first()
    if request.method == "POST":
        form = OTPVerificationForm(request.POST)
        if form.is_valid() and otp and verify_email_otp(otp, form.cleaned_data["code"]):
            user.is_email_verified = True
            user.account_status = user.AccountStatus.PENDING_APPROVAL
            user.save(
                update_fields=["is_email_verified", "account_status", "updated_at"]
            )
            request.session.pop("verification_user_id", None)
            return render(request, "accounts/verification_complete.html")
        if not form.errors:
            form.add_error(
                "code",
                "That code is invalid, expired, or has reached its attempt limit.",
            )
    else:
        form = OTPVerificationForm()
    return render(
        request, "accounts/verify_email.html", {"form": form, "email": user.email}
    )


def resend_verification_code(request):
    if request.user.is_authenticated:
        return redirect("accounts:dashboard")

    email = (
        (request.POST.get("email") or request.GET.get("email") or "").strip().lower()
    )
    user_id = request.session.get("verification_user_id")
    user = get_user_model().objects.filter(pk=user_id).first() if user_id else None

    if not user and email:
        user = (
            get_user_model()
            .objects.filter(email__iexact=email, is_email_verified=False)
            .first()
        )

    if user is None:
        if user_id and not email:
            request.session.pop("verification_user_id", None)
            messages.error(
                request, "Verification expired. Please register a new account."
            )
            return redirect("accounts:register")
        if email:
            already_verified = (
                get_user_model()
                .objects.filter(email__iexact=email, is_email_verified=True)
                .exists()
            )
            if already_verified:
                messages.info(
                    request, "This email address is already verified. Please sign in."
                )
                return redirect("accounts:login")
        messages.error(
            request,
            "No unverified account found for that email address. Please register a new account.",
        )
        return redirect("accounts:verify_email")

    if user.is_email_verified:
        messages.info(request, "Your email is already verified. Please sign in.")
        return redirect("accounts:login")

    if otp_rate_limited(user.email):
        messages.error(request, RATE_LIMIT_MESSAGE)
        return render(
            request,
            "accounts/verify_email.html",
            {"form": OTPVerificationForm(), "email": user.email},
            status=429,
        )

    issue_email_verification_otp(user)
    request.session["verification_user_id"] = user.pk
    messages.success(request, f"A new verification code has been sent to {user.email}.")
    return redirect("accounts:verify_email")


class LoginView(auth_views.LoginView):
    template_name = "accounts/login.html"
    authentication_form = EmailAuthenticationForm
    redirect_authenticated_user = True


@login_required
def dashboard(request):
    company = getattr(request.user, "company", None)
    invoices = (
        Invoice.objects.filter(company=company) if company else Invoice.objects.none()
    )
    submissions = (
        FBRSubmission.objects.filter(company=company)
        if company
        else FBRSubmission.objects.none()
    )

    today = timezone.localdate()
    window_start = today - timedelta(days=29)
    prev_window_start = today - timedelta(days=59)

    # Every "last 30 days" figure (amount cards, delta badge) shares one
    # definition: grouped by invoice_date — the business date on
    # the invoice itself, not created_at, because agent-synced batches land
    # days after the invoices they record — and excludes FBR-failed
    # invoices, which are not invoiced value (they still surface in the
    # "Rejected / failed" card and the activity feed).
    failed_statuses = [
        Invoice.Status.REJECTED,
        Invoice.Status.FAILED,
        Invoice.Status.NOT_CONFIRMED,
    ]
    period_invoices = invoices.exclude(status__in=failed_statuses).filter(
        invoice_date__gte=window_start
    )

    # --- Stat cards ---------------------------------------------------
    total_invoices = invoices.count()
    current_window = period_invoices.count()
    previous_window = (
        invoices.exclude(status__in=failed_statuses)
        .filter(invoice_date__gte=prev_window_start, invoice_date__lt=window_start)
        .count()
    )
    count_delta = current_window - previous_window

    accepted_count = invoices.filter(status=Invoice.Status.ACCEPTED).count()
    rejected_count = invoices.filter(status__in=failed_statuses).count()
    accepted_pct = round(accepted_count * 100 / total_invoices) if total_invoices else 0
    rejected_pct = round(rejected_count * 100 / total_invoices) if total_invoices else 0

    # --- Amount cards (invoiced amount + tax payable, last 30 days) ----
    # Both totals come from the SAME period_invoices queryset in one
    # database aggregate, so the cards always agree with each other and
    # with the delta badge. Tax uses sales_tax_total — the same field the
    # "Tax" column of the Recent invoices table shows.
    # Coalesce + explicit DecimalField output_field: an empty window makes
    # Sum return None, and SQLite stores decimals as text/integer, so the
    # type must be pinned instead of trusting the driver.
    money = DecimalField(max_digits=16, decimal_places=2)
    period_totals = period_invoices.aggregate(
        total=Coalesce(Sum("grand_total", output_field=money), Value(Decimal("0.00"), output_field=money), output_field=money),
        tax_total=Coalesce(Sum("sales_tax_total", output_field=money), Value(Decimal("0.00"), output_field=money), output_field=money),
    )
    # quantize only for display: cards always show two decimals even when
    # stored amounts carry up to six.
    period_total = period_totals["total"].quantize(Decimal("0.01"))
    period_tax_total = period_totals["tax_total"].quantize(Decimal("0.01"))

    # --- Recent invoices table ----------------------------------------
    recent_invoices = invoices.order_by("-created_at")[:6]

    # --- Activity feed (last 7 days, grouped by day) ------------------
    recent_submissions = submissions.select_related("invoice").filter(
        created_at__date__gte=today - timedelta(days=6)
    )
    by_day = {}
    for sub in recent_submissions:
        by_day.setdefault(sub.created_at.date(), []).append(sub)
    activity_days = []
    for day in sorted(by_day, reverse=True):
        items = []
        for sub in by_day[day]:
            if sub.kind == FBRSubmission.Kind.SUBMIT:
                action, outcome = (
                    "submitted to FBR",
                    sub.submission_status or "no response",
                )
            else:
                action, outcome = "validated", sub.validation_status or "no response"
            items.append(
                {
                    "time": sub.created_at.strftime("%H:%M"),
                    "ref": sub.invoice.invoice_ref_no or f"Invoice #{sub.invoice_id}",
                    "action": action,
                    "outcome": outcome.replace("_", " "),
                }
            )
        if day == today:
            label = "Today"
        elif day == today - timedelta(days=1):
            label = "Yesterday"
        else:
            label = day.strftime("%d %b")
        activity_days.append({"label": label, "items": items})

    # --- Right panel ---------------------------------------------------
    last_submission = (
        submissions.filter(kind=FBRSubmission.Kind.SUBMIT).order_by("-created_at").first()
    )
    environment = (
        getattr(company, "fbr_environment", "sandbox") if company else "sandbox"
    )

    return render(
        request,
        "accounts/dashboard.html",
        {
            "company": company,
            "total_invoices": total_invoices,
            "count_delta": count_delta,
            "accepted_count": accepted_count,
            "accepted_pct": accepted_pct,
            "rejected_count": rejected_count,
            "rejected_pct": rejected_pct,
            "period_total": period_total,
            "period_tax_total": period_tax_total,
            "period_invoice_count": current_window,
            "window_start": window_start,
            "today": today,
            "recent_invoices": recent_invoices,
            "activity_days": activity_days,
            "last_submission": last_submission,
            "environment": environment,
            "fbr_configured": bool(company and company.fbr_api_token),
        },
    )


@login_required
@require_http_methods(["GET", "POST"])
def password_change(request):
    if request.method == "POST":
        form = auth_views.PasswordChangeForm(request.user, request.POST)
        if form.is_valid():
            form.save()
            return redirect("accounts:password_change_done")
    else:
        form = auth_views.PasswordChangeForm(request.user)
    return render(request, "accounts/password_change.html", {"form": form})


class _RedirectAuthenticatedMixin:
    """Send already-authenticated users away from auth-only pages."""

    def dispatch(self, request, *args, **kwargs):
        if request.user.is_authenticated:
            return redirect("accounts:dashboard")
        return super().dispatch(request, *args, **kwargs)


class PasswordResetView(_RedirectAuthenticatedMixin, auth_views.PasswordResetView):
    template_name = "accounts/password_reset.html"
    html_email_template_name = "emails/password_reset.html"
    extra_email_context = {
        "logo_url": settings.EMAIL_BASE_URL
        + settings.STATIC_URL
        + "img/invoxa_logo.png",
    }
    success_url = reverse_lazy("accounts:password_reset_done")

    def form_valid(self, form):
        # Rate limit per submitted email BEFORE any reset email is sent.
        # The limit applies whether or not the account exists, so the
        # response never reveals account existence.
        email = (form.cleaned_data.get("email") or "").strip().lower()
        if reset_rate_limited(email):
            form.add_error(None, RATE_LIMIT_MESSAGE)
            response = self.form_invalid(form)
            response.status_code = 429
            return response
        record_reset_request(email)
        # Product decision (explicitly accepted trade-off): tell the user
        # when no account matches, instead of the generic silent redirect.
        if not get_user_model().objects.filter(email__iexact=email).exists():
            form.add_error("email", "Email doesn't exist")
            return self.form_invalid(form)
        return super().form_valid(form)


class PasswordResetDoneView(
    _RedirectAuthenticatedMixin, auth_views.PasswordResetDoneView
):
    pass


class PasswordResetConfirmView(
    _RedirectAuthenticatedMixin, auth_views.PasswordResetConfirmView
):
    # Django's default reverses the un-namespaced 'password_reset_complete';
    # this project only registers it under the 'accounts' namespace.
    success_url = reverse_lazy("accounts:password_reset_complete")


class PasswordResetCompleteView(
    _RedirectAuthenticatedMixin, auth_views.PasswordResetCompleteView
):
    pass


@login_required
def compliance(request):
    return render(request, "accounts/compliance.html")
