"""Tests for the WorkstationName feature: auto-listing on agent uploads,
company-admin UI scoping/validation, and old-agent backward compatibility."""

from django.contrib.auth import get_user_model
from django.test import TestCase
from django.urls import reverse

from integrations.tests import BulkImportAPITestCase, _valid_invoice_payload

from .models import Company, WorkstationName


class AutoListOnUploadTests(BulkImportAPITestCase):
    def _upload(self, key, **overrides):
        payload = _valid_invoice_payload(key, **overrides)
        return self._post(
            {"invoices": [payload]},
            api_key=self.credential_a.key,
            secret=self.secret_a,
        )

    def test_first_upload_creates_blank_row_and_records_username(self):
        response = self._upload("WS-0001")
        self.assertEqual(response.status_code, 200)
        row = WorkstationName.objects.get(company=self.company_a, source_ip="192.168.1.20")
        self.assertEqual(row.display_name, "")
        self.assertEqual(row.last_seen_username, "DESKTOP-1\\jdoe")

    def test_later_upload_keeps_assigned_name_and_updates_username(self):
        self._upload("WS-0010")
        row = WorkstationName.objects.get(company=self.company_a, source_ip="192.168.1.20")
        row.display_name = "Shop Floor PC 1"
        row.save()
        self._upload("WS-0011", agent_windows_username="DESKTOP-9\\alice")
        row.refresh_from_db()
        self.assertEqual(row.display_name, "Shop Floor PC 1")
        self.assertEqual(row.last_seen_username, "DESKTOP-9\\alice")

    def test_old_agent_without_identity_fields_still_succeeds(self):
        payload = _valid_invoice_payload("WS-OLD")
        del payload["agent_local_ip"]
        del payload["agent_windows_username"]
        response = self._post(
            {"invoices": [payload]}, api_key=self.credential_a.key, secret=self.secret_a
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["status"], "created")
        self.assertEqual(WorkstationName.objects.count(), 0)

    def test_bad_ip_value_never_blocks_upload(self):
        response = self._upload("WS-BAD", agent_local_ip="   ")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["results"][0]["status"], "created")
        self.assertEqual(WorkstationName.objects.count(), 0)


class WorkstationViewsTests(TestCase):
    def setUp(self):
        User = get_user_model()
        self.owner_a = User.objects.create_user(
            email="ws-owner-a@example.com", password="A-strong-password-123"
        )
        self.owner_b = User.objects.create_user(
            email="ws-owner-b@example.com", password="B-strong-password-123"
        )
        self.outsider = User.objects.create_user(
            email="ws-outsider@example.com", password="C-strong-password-123"
        )
        self.company_a = Company.objects.create(
            owner=self.owner_a, legal_name="WS Company A", ntn="9000001",
            address="A Road", province="Sindh",
        )
        self.company_b = Company.objects.create(
            owner=self.owner_b, legal_name="WS Company B", ntn="9000002",
            address="B Road", province="Punjab",
        )
        # Same IP listed under two companies: rows and names stay separate.
        self.row_a = WorkstationName.objects.create(
            company=self.company_a, source_ip="192.168.1.10"
        )
        self.row_b = WorkstationName.objects.create(
            company=self.company_b, source_ip="192.168.1.10"
        )
        self.url = reverse("companies:workstations")

    def test_owner_sees_only_own_company_rows(self):
        self.client.force_login(self.owner_a)
        response = self.client.get(self.url)
        self.assertEqual(response.status_code, 200)
        self.assertEqual(list(response.context["rows"]), [self.row_a])

    def test_owner_can_save_name_whitespace_is_stripped(self):
        self.client.force_login(self.owner_a)
        response = self.client.post(self.url, {"pk": self.row_a.pk, "display_name": "  Front Desk  "})
        self.assertEqual(response.status_code, 302)
        self.row_a.refresh_from_db()
        self.assertEqual(self.row_a.display_name, "Front Desk")

    def test_blank_name_means_no_label(self):
        self.client.force_login(self.owner_a)
        self.row_a.display_name = "Old Name"
        self.row_a.save()
        self.client.post(self.url, {"pk": self.row_a.pk, "display_name": ""})
        self.row_a.refresh_from_db()
        self.assertEqual(self.row_a.display_name, "")

    def test_overlong_name_is_rejected_and_row_unchanged(self):
        self.client.force_login(self.owner_a)
        self.client.post(self.url, {"pk": self.row_a.pk, "display_name": "x" * 61})
        self.row_a.refresh_from_db()
        self.assertEqual(self.row_a.display_name, "")

    def test_delete_removes_row(self):
        self.client.force_login(self.owner_a)
        response = self.client.post(
            reverse("companies:workstation_delete", args=[self.row_a.pk])
        )
        self.assertEqual(response.status_code, 302)
        self.assertFalse(WorkstationName.objects.filter(pk=self.row_a.pk).exists())

    def test_other_company_admin_and_non_owners_cannot_view_or_edit(self):
        # Company B's admin only ever sees B's rows and cannot touch A's.
        self.client.force_login(self.owner_b)
        response = self.client.get(self.url)
        self.assertEqual(list(response.context["rows"]), [self.row_b])
        save = self.client.post(self.url, {"pk": self.row_a.pk, "display_name": "Hijacked"})
        self.assertEqual(save.status_code, 404)
        delete = self.client.post(
            reverse("companies:workstation_delete", args=[self.row_a.pk])
        )
        self.assertEqual(delete.status_code, 404)
        self.row_a.refresh_from_db()
        self.assertEqual(self.row_a.display_name, "")
        # A user who owns no company cannot reach the page at all.
        self.client.force_login(self.outsider)
        self.assertEqual(self.client.get(self.url).status_code, 404)
        # Anonymous visitors are redirected to login.
        self.client.logout()
        self.assertEqual(self.client.get(self.url).status_code, 302)
