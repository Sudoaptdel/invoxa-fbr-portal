from django.conf import settings
from django.db import models


class Company(models.Model):
    class FBREnvironment(models.TextChoices):
        SANDBOX = "sandbox", "Sandbox"
        PRODUCTION = "production", "Production"

    class InvoiceTemplate(models.TextChoices):
        # template_1 = the classic portal layout (invoices/pdf_template1.py);
        # template_2 = the minimalist AHMAD-7 layout (invoices/pdf_template2.py).
        # Resolved at render time — the choice is never stored per invoice.
        TEMPLATE_1 = "template_1", "Template 1"
        TEMPLATE_2 = "template_2", "Template 2"

    class ConnectionStatus(models.TextChoices):
        PENDING_VERIFICATION = "pending_verification", "Pending Verification"
        VERIFIED = "verified", "Verified"
        FAILED = "failed", "Failed"
        INACTIVE = "inactive", "Inactive"

    owner = models.OneToOneField(
        settings.AUTH_USER_MODEL, on_delete=models.PROTECT, related_name="company"
    )
    legal_name = models.CharField(max_length=200)
    ntn = models.CharField(max_length=20, unique=True)
    # Sales Tax Registration Number, printed on the invoice PDF only.
    strn = models.CharField(max_length=20, blank=True, null=True)
    address = models.TextField()
    province = models.CharField(max_length=80)
    # Optional logo printed on the invoice PDF header; never required.
    logo = models.ImageField(upload_to="company_logos/", blank=True, null=True)
    is_active = models.BooleanField(default=False)
    fbr_environment = models.CharField(
        max_length=20, choices=FBREnvironment.choices, default=FBREnvironment.SANDBOX
    )
    fbr_api_token = models.CharField(max_length=500, blank=True, default="")
    # PDF-only option: prints a fixed "Post Fee" line in the invoice totals
    # block (see invoices.pdf). Never affects stored totals or FBR payloads.
    include_post_fee = models.BooleanField(default=False)
    # Which PDF layout this company's invoices render with (Invoice
    # Settings). Applied at render time to every PDF; existing companies
    # stay on the classic Template 1.
    invoice_template = models.CharField(
        max_length=20,
        choices=InvoiceTemplate.choices,
        default=InvoiceTemplate.TEMPLATE_1,
    )
    # Per-field display overrides for the printed invoice, keyed by the
    # registry in invoices.fields (INVOICE_FIELDS). Only values that differ
    # from the registry default are stored; unknown/missing keys fall back
    # to the default and required fields are always forced on at render
    # time. Display-only: never changes calculations, totals or FBR payloads.
    invoice_field_visibility = models.JSONField(default=dict, blank=True)
    # Catalog entries disabled for this company. An absent entry (including
    # catalog entries added later) is enabled, so existing/new companies keep
    # the complete picker by default.
    disabled_sale_types = models.JSONField(default=list, blank=True)
    connection_status = models.CharField(
        max_length=30,
        choices=ConnectionStatus.choices,
        default=ConnectionStatus.PENDING_VERIFICATION,
    )
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["legal_name"]
        indexes = [models.Index(fields=["ntn"]), models.Index(fields=["is_active"])]

    def __str__(self):
        return self.legal_name


class WorkstationName(models.Model):
    """A company-assigned friendly label for one source PC.

    The Windows bulk-import agent reports the PC's local IP and Windows
    username with every invoice; this table lets a company name those
    machines (e.g. "Shop Floor PC 1") so the invoice PDF can print
    "Created by : <Assigned Name>". Rows are auto-listed on upload with a
    blank name — the admin only has to type the label. Display-only:
    never used for authentication or authorization.
    """

    company = models.ForeignKey(
        Company, on_delete=models.CASCADE, related_name="workstation_names"
    )
    # The agent-reported LAN address (same max length as Invoice.agent_local_ip).
    source_ip = models.CharField(max_length=45, db_index=True)
    # Blank means "no label yet" — the PDF then prints nothing.
    display_name = models.CharField(max_length=60, blank=True, default="")
    last_seen_username = models.CharField(max_length=150, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["company", "source_ip"],
                name="unique_workstation_per_company",
            )
        ]
        ordering = ["source_ip"]

    def __str__(self):
        return f"{self.display_name or self.source_ip} ({self.company_id})"

    @classmethod
    def note_sighting(cls, company, source_ip, username=""):
        """Record that an upload arrived from `source_ip`; never raises.

        Creates a blank-named row the first time a (company, IP) pair is
        seen so the admin only has to assign a name, and keeps
        `last_seen_username` current. Bad or missing values are ignored —
        this must never fail or block an invoice upload.
        """
        try:
            ip = _truncate_like(source_ip, 45)
            if not ip:
                return None
            seen = _truncate_like(username, 150)
            row, created = cls.objects.get_or_create(
                company=company, source_ip=ip, defaults={"last_seen_username": seen}
            )
            if not created and row.last_seen_username != seen:
                row.last_seen_username = seen
                row.save(update_fields=["last_seen_username", "updated_at"])
            return row
        except Exception:
            # Deliberately silent: workstation bookkeeping must never
            # interfere with an invoice sync.
            return None


def _truncate_like(value, max_length):
    text = "" if value is None else str(value).strip()
    return text[:max_length]
