"""Dashboard "Invoiced Amount / Tax Payable — Last 30 Days" cards.

Regression guard for the empty-headline bug (intcomma output fed into
floatformat, which silently returns '' on a comma-formatted string) and for
the card/stat consistency contract: all 30-day figures share
the same queryset definition — grouped by invoice_date, FBR-failed invoices
excluded, scoped to the logged-in owner's company — and both amount cards
(invoiced total and tax total) are computed over exactly that same set.
"""

from datetime import timedelta
from decimal import Decimal

from django.contrib.auth import get_user_model
from django.template import Context, Template
from django.test import TestCase
from django.urls import reverse
from django.utils import timezone

from companies.models import Company
from invoices.models import Invoice

FAILED_STATUSES = [
    Invoice.Status.REJECTED,
    Invoice.Status.FAILED,
    Invoice.Status.NOT_CONFIRMED,
]


def make_invoice(company, ref, day, total, status=Invoice.Status.ACCEPTED,
                 tax=Decimal("0.00")):
    return Invoice.objects.create(
        company=company,
        invoice_ref_no=ref,
        invoice_date=day,
        buyer_ntn_cnic="1234567",
        buyer_business_name="Buyer Co",
        buyer_registration_type="Registered",
        buyer_province="Punjab",
        buyer_address="Road",
        status=status,
        subtotal=total,
        sales_tax_total=tax,
        grand_total=total,
    )


class DashboardInvoicedValueTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user(
            email="dash-owner@example.com", password="A-strong-password-123"
        )
        self.company = Company.objects.create(
            owner=self.user,
            legal_name="Dashboard Traders",
            ntn="8885801",
            address="Main Road",
            province="Punjab",
        )
        self.client.force_login(self.user)
        self.today = timezone.localdate()

    def get(self):
        response = self.client.get(reverse("accounts:dashboard"))
        self.assertEqual(response.status_code, 200)
        return response

    def test_stat_cards_link_to_their_invoice_views(self):
        response = self.get()
        self.assertContains(response, f'href="{reverse("invoices:list")}"')
        self.assertContains(response, f'href="{reverse("invoices:submitted")}"')
        self.assertContains(response, f'href="{reverse("invoices:rejected")}"')

    def test_no_invoices_shows_pkr_zero(self):
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("0.00"))
        self.assertEqual(response.context["period_tax_total"], Decimal("0.00"))
        self.assertContains(response, "PKR 0.00")

    def test_headline_formats_with_separators_and_two_decimals(self):
        # The exact screenshot case: 39,040.00 + 352,000.00 = 391,040.00.
        make_invoice(
            self.company, "DASH-1", self.today - timedelta(days=3), Decimal("39040.00")
        )
        make_invoice(
            self.company, "DASH-2", self.today - timedelta(days=1), Decimal("352000.00")
        )
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("391040.00"))
        self.assertContains(response, "PKR 391,040.00")
        # The bug was intcomma -> floatformat printing nothing after "PKR".
        self.assertNotIn("PKR </p>", response.content.decode())

    def test_window_uses_invoice_date_and_includes_today(self):
        make_invoice(self.company, "EDGE-IN", self.today - timedelta(days=29), Decimal("500.00"))
        make_invoice(
            self.company, "EDGE-OUT", self.today - timedelta(days=30), Decimal("999.00")
        )
        response = self.get()
        # Only the invoice inside the 30-day window counts.
        self.assertEqual(response.context["period_total"], Decimal("500.00"))

    def test_backdated_agent_invoice_ignores_created_at(self):
        # An invoice dated 60 days ago but created right now is outside the
        # window: the card tracks the invoice business date, not the sync day.
        make_invoice(
            self.company, "OLD-DATE", self.today - timedelta(days=60), Decimal("7000.00")
        )
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("0.00"))
        self.assertEqual(response.context["count_delta"], 0)

    def test_failed_invoices_excluded_from_value_but_counted_in_cards(self):
        make_invoice(
            self.company, "OK-1", self.today, Decimal("1000.00")
        )
        for status in FAILED_STATUSES:
            make_invoice(
                self.company,
                f"BAD-{status}",
                self.today,
                Decimal("5000.00"),
                status=status,
            )
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("1000.00"))
        self.assertEqual(response.context["rejected_count"], len(FAILED_STATUSES))
        self.assertEqual(response.context["total_invoices"], 1 + len(FAILED_STATUSES))
        # The tax card must match: failed invoices never contribute either.
        self.assertEqual(response.context["period_tax_total"], Decimal("0.00"))
        self.assertEqual(response.context["period_invoice_count"], 1)

    def test_other_clients_never_counted(self):
        other_user = get_user_model().objects.create_user(
            email="other-owner@example.com", password="A-strong-password-123"
        )
        other_company = Company.objects.create(
            owner=other_user,
            legal_name="Other Traders",
            ntn="7776665",
            address="Other Road",
            province="Sindh",
        )
        make_invoice(other_company, "OTHER-1", self.today, Decimal("999999.00"))
        make_invoice(self.company, "MINE-1", self.today, Decimal("1000.00"))
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("1000.00"))

    def test_both_cards_share_the_same_window_and_invoice_set(self):
        make_invoice(self.company, "C-1", self.today - timedelta(days=10),
                     Decimal("1200.50"), tax=Decimal("180.08"))
        make_invoice(self.company, "C-2", self.today - timedelta(days=10),
                     Decimal("800.00"), tax=Decimal("120.00"))
        make_invoice(self.company, "C-3", self.today - timedelta(days=2),
                     Decimal("4300.25"), tax=Decimal("645.04"))
        # Outside the window — must move neither card.
        make_invoice(self.company, "C-OUT", self.today - timedelta(days=40),
                     Decimal("9000.00"), tax=Decimal("1350.00"))
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("6300.75"))
        self.assertEqual(response.context["period_tax_total"], Decimal("945.12"))
        self.assertEqual(response.context["period_invoice_count"], 3)
        # Rendered with thousands separators and exactly two decimals.
        self.assertContains(response, "PKR 6,300.75")
        self.assertContains(response, "PKR 945.12")
        self.assertContains(response, "3 invoices")

    def test_tax_card_excludes_failed_invoices(self):
        make_invoice(self.company, "T-OK", self.today, Decimal("1000.00"),
                     tax=Decimal("150.00"))
        make_invoice(self.company, "T-BAD", self.today, Decimal("5000.00"),
                     tax=Decimal("750.00"), status=Invoice.Status.REJECTED)
        response = self.get()
        self.assertEqual(response.context["period_tax_total"], Decimal("150.00"))

    def test_drafts_and_validated_count_as_invoiced_value(self):
        make_invoice(
            self.company, "DR-1", self.today, Decimal("100.00"), status=Invoice.Status.DRAFT
        )
        make_invoice(
            self.company,
            "VA-1",
            self.today,
            Decimal("200.00"),
            status=Invoice.Status.VALIDATED,
        )
        response = self.get()
        self.assertEqual(response.context["period_total"], Decimal("300.00"))

    def test_delta_badge_shares_the_window_definition(self):
        make_invoice(self.company, "CUR-1", self.today, Decimal("10.00"))
        make_invoice(
            self.company, "PREV-1", self.today - timedelta(days=35), Decimal("10.00")
        )
        make_invoice(
            self.company,
            "PREV-BAD",
            self.today - timedelta(days=35),
            Decimal("10.00"),
            status=Invoice.Status.REJECTED,
        )
        response = self.get()
        # 1 in the current window vs 1 in the previous one (the rejected
        # invoice is excluded from both), so the badge stays at +0.
        self.assertEqual(response.context["count_delta"], 0)


class HeadlineFilterChainTests(TestCase):
    """The rendering contract itself: intcomma on a quantized Decimal is the
    final output — piping it through floatformat silently yields ''."""

    def test_intcomma_then_floatformat_drops_the_value(self):
        total = Decimal("391040.00")
        broken = Template("{% load humanize %}PKR {{ t|intcomma|floatformat:2 }}").render(
            Context({"t": total})
        )
        self.assertEqual(broken, "PKR ")
        fixed = Template("{% load humanize %}PKR {{ t|intcomma }}").render(
            Context({"t": total})
        )
        self.assertEqual(fixed, "PKR 391,040.00")

    def test_quantized_zero_renders_zero_not_empty(self):
        rendered = Template("{% load humanize %}PKR {{ t|intcomma }}").render(
            Context({"t": Decimal("0.00")})
        )
        self.assertEqual(rendered, "PKR 0.00")
