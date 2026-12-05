"""Tests for the Invoice Settings page (template choice + field toggles).

Covers the server-side contract of PART A2/B3: whitelist validation of the
template choice, required fields that can never be turned off, only-diffs
storage, unknown keys ignored, company-owner scoping, and the live preview
endpoint (auth, bad template, real-template rendering with unsaved toggles
and zero database residue).
"""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from companies.models import Company
from invoices.fields import OPTIONAL_KEYS, resolve_visibility
from invoices.models import Invoice

User = None  # set in setUp via get_user_model() (custom email-only model)


def _owner_company(owner, legal_name, ntn):
    # NTN is unique per company on the model, so every fixture passes its own.
    return Company.objects.create(
        owner=owner,
        legal_name=legal_name,
        ntn=ntn,
        address="9 Test Lane",
        province="Punjab",
    )


class InvoiceSettingsPageTests(TestCase):
    def setUp(self):
        global User
        User = get_user_model()
        self.owner = User.objects.create_user(
            email="inv-settings-owner@example.com",
            password="A-strong-password-123",
        )
        self.other = User.objects.create_user(
            email="inv-settings-other@example.com",
            password="A-strong-password-123",
        )
        self.company = _owner_company(self.owner, "Toggle Co", "7000111")
        self.other_company = _owner_company(self.other, "Other Toggle Co", "7000112")
        self.url = reverse("companies:invoice_settings")

    def _post(self, template="template_1", on=(), client=None):
        """Simulate the page's form post: every optional toggle is present
        (checked ones as "on", unchecked absent) plus the template choice."""
        data = {"invoice_template": template}
        for key in on:
            data[key] = "on"
        return (client or self.client).post(self.url, data)

    # ---- access control -------------------------------------------------
    def test_anonymous_is_redirected_to_login(self):
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/login/", response.headers["Location"].lower())

    def test_page_renders_for_owner(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        content = response.content.decode()
        self.assertIn("Invoice Template", content)
        self.assertIn("Invoice Fields", content)
        self.assertIn("template_2", content)

    def test_required_fields_render_locked_and_unpostable(self):
        # Required toggles are disabled inputs (browsers never submit them)
        # and carry the FBR tooltip.
        self.client.force_login(self.owner)
        content = self.client.get(self.url).content.decode()
        self.assertIn("Required by FBR", content)
        for key in ("company_ntn", "units", "fbr_qr", "value_incl_tax", "footer_contact"):
            self.assertNotIn(f'name="{key}"', content)
        # The locked Invoxa contact line explains itself with its own
        # (non-legal) tooltip rather than claiming an FBR requirement.
        self.assertIn("keeps its Invoxa contact details", content)

    def test_post_fee_toggle_reflects_existing_column(self):
        # The moved control must show the company's pre-existing state.
        self.company.include_post_fee = True
        self.company.save(update_fields=["include_post_fee"])
        self.client.force_login(self.owner)
        content = self.client.get(self.url).content.decode()
        self.assertIn('data-field-key="post_fee" checked', content)

    # ---- template choice (A2) -------------------------------------------
    def test_new_company_defaults_to_template_1(self):
        self.assertEqual(self.company.invoice_template, "template_1")
        self.assertEqual(self.company.invoice_field_visibility, {})

    def test_valid_template_is_saved(self):
        self.client.force_login(self.owner)
        response = self._post(template="template_2", on=OPTIONAL_KEYS)
        self.assertEqual(response.status_code, 302)
        self.company.refresh_from_db()
        self.assertEqual(self.company.invoice_template, "template_2")

    def test_invalid_template_is_rejected_and_changes_nothing(self):
        self.client.force_login(self.owner)
        self._post(template="../../etc/passwd", on=OPTIONAL_KEYS)
        self.company.refresh_from_db()
        self.assertEqual(self.company.invoice_template, "template_1")

    # ---- field toggles (B3) ---------------------------------------------
    def test_only_diffs_from_defaults_are_stored(self):
        self.client.force_login(self.owner)
        # Everything on: identical to the registry defaults -> empty JSON.
        self._post(on=OPTIONAL_KEYS)
        self.company.refresh_from_db()
        self.assertEqual(self.company.invoice_field_visibility, {})
        # One column off -> exactly that one diff.
        on = set(OPTIONAL_KEYS) - {"uom"}
        self._post(on=on)
        self.company.refresh_from_db()
        self.assertEqual(self.company.invoice_field_visibility, {"uom": False})
        # Back on -> diff removed again.
        self._post(on=OPTIONAL_KEYS)
        self.company.refresh_from_db()
        self.assertEqual(self.company.invoice_field_visibility, {})

    def test_required_fields_cannot_be_turned_off(self):
        self.client.force_login(self.owner)
        # Even a crafted POST that omits required keys (they are never
        # rendered as inputs) leaves them visible at render time...
        self._post(on=())
        self.company.refresh_from_db()
        show = resolve_visibility(self.company)
        self.assertTrue(show["company_ntn"])
        self.assertTrue(show["units"])
        self.assertTrue(show["fbr_qr"])
        # ...and a crafted POST that explicitly tries to switch one off is
        # ignored by clean_overrides.
        response = self.client.post(
            self.url,
            {"invoice_template": "template_1", "fbr_qr": "on", "units": "off"},
        )
        self.assertEqual(response.status_code, 302)
        self.company.refresh_from_db()
        self.assertNotIn("units", self.company.invoice_field_visibility)
        self.assertTrue(resolve_visibility(self.company)["units"])

    def test_unknown_keys_are_ignored(self):
        self.client.force_login(self.owner)
        self.client.post(
            self.url,
            {
                "invoice_template": "template_1",
                "not_a_real_field": "on",
                "<script>": "1",
            },
        )
        self.company.refresh_from_db()
        self.assertNotIn("not_a_real_field", self.company.invoice_field_visibility)
        self.assertNotIn("<script>", self.company.invoice_field_visibility)

    def test_post_fee_writes_the_existing_column_not_the_json(self):
        self.client.force_login(self.owner)
        self._post(on={"post_fee"})
        self.company.refresh_from_db()
        self.assertTrue(self.company.include_post_fee)
        self.assertNotIn("post_fee", self.company.invoice_field_visibility)

    def test_other_users_post_never_touches_another_company(self):
        self.client.force_login(self.other)
        self._post(template="template_2", on=OPTIONAL_KEYS)
        self.company.refresh_from_db()
        self.other_company.refresh_from_db()
        self.assertEqual(self.company.invoice_template, "template_1")
        self.assertEqual(self.company.invoice_field_visibility, {})
        self.assertEqual(self.other_company.invoice_template, "template_2")


class InvoicePreviewTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner = User.objects.create_user(
            email="inv-preview-owner@example.com",
            password="A-strong-password-123",
        )
        self.company = _owner_company(self.owner, "Preview Co", "7000222")
        self.url = reverse("companies:invoice_template_preview")

    def test_requires_login(self):
        response = self.client.get(self.url, {"template": "template_1"})
        self.assertEqual(response.status_code, 302)

    def test_unknown_template_is_rejected(self):
        self.client.force_login(self.owner)
        response = self.client.get(self.url, {"template": "template_99"})
        self.assertEqual(response.status_code, 400)

    def test_preview_returns_200_html_and_allows_same_origin_framing(self):
        # The Invoice Settings page embeds the preview in popover/modal
        # iframes: the site default (X-Frame-Options: DENY) must be relaxed
        # to SAMEORIGIN on THIS route only, and the response must be HTML
        # (PDFs in small iframes are unreliable).
        self.client.force_login(self.owner)
        for template in ("template_1", "template_2"):
            response = self.client.get(self.url, {"template": template})
            self.assertEqual(response.status_code, 200)
            self.assertEqual(response["Content-Type"], "text/html; charset=utf-8")
            self.assertEqual(response["X-Frame-Options"], "SAMEORIGIN")
            body = response.content.decode()
            self.assertIn("<img ", body)
            self.assertIn("data:image/png;base64,", body)

    def test_preview_pdf_format_available_for_new_tab_link(self):
        self.client.force_login(self.owner)
        response = self.client.get(
            self.url, {"template": "template_1", "format": "pdf"}
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response["Content-Type"], "application/pdf")
        self.assertTrue(response["Content-Disposition"].startswith("inline;"))
        self.assertTrue(response.content.startswith(b"%PDF"))

    def test_preview_leaves_nothing_in_the_database(self):
        self.client.force_login(self.owner)
        before = Invoice.objects.count()
        response = self.client.get(self.url, {"template": "template_2"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(Invoice.objects.count(), before)
        self.assertFalse(
            Invoice.objects.filter(invoice_ref_no="PREVIEW-1").exists()
        )

    def test_preview_reflects_unsaved_toggle_state(self):
        from invoices.test_templates_and_fields import _pdf_text

        self.client.force_login(self.owner)
        on = self.client.get(
            self.url,
            {"template": "template_2", "format": "pdf", "f_amount_in_words": "1"},
        )
        self.assertIn("Amount in Words", _pdf_text(on.content))
        off = self.client.get(
            self.url,
            {"template": "template_2", "format": "pdf", "f_amount_in_words": "0"},
        )
        self.assertNotIn("Amount in Words", _pdf_text(off.content))
