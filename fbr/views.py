"""Admin-only FBR connection management and sandbox scenario testing.

Every view here is restricted to Django staff users. Anonymous users are
redirected to login; authenticated non-staff users receive 403 Permission
Denied — scenario testing can never be reached by company/customer users.
"""

from functools import wraps

from django.contrib import messages
from django.contrib.auth.decorators import login_required
from django.core.exceptions import PermissionDenied
from django.http import JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.views.decorators.http import require_POST

from companies.models import Company

from .models import AdminAuditLog, FBRScenarioTest
from .scenario_tests import (
    available_scenarios,
    is_allowed_scenario_id,
    mark_connection_verified,
    run_scenario_test,
)


def admin_required(view_func):
    """Staff-only access: anonymous -> login, authenticated non-staff -> 403."""

    @wraps(view_func)
    @login_required
    def _wrapped(request, *args, **kwargs):
        if not request.user.is_staff:
            raise PermissionDenied
        return view_func(request, *args, **kwargs)

    return _wrapped


@admin_required
def connection_list(request):
    """Admin -> FBR Connections: every company connection and its status."""
    companies = Company.objects.all().select_related("owner")
    query = (request.GET.get("q") or "").strip()
    if query:
        companies = companies.filter(legal_name__icontains=query) | companies.filter(
            ntn__icontains=query
        )
    return render(
        request,
        "fbr/connection_list.html",
        {"companies": companies, "query": query},
    )


@admin_required
def connection_detail(request, company_id):
    company = get_object_or_404(Company, pk=company_id)

    # Latest scenario test per scenario for the status column.
    latest_by_scenario = {}
    for test in FBRScenarioTest.objects.filter(company=company).only(
        "scenario_id", "status", "tested_at"
    ):
        latest_by_scenario.setdefault(test.scenario_id, test)

    scenarios = available_scenarios()
    for scenario in scenarios:
        latest = latest_by_scenario.get(scenario["id"])
        scenario["latest_status"] = latest.status if latest else ""
        scenario["latest_at"] = latest.tested_at if latest else None

    return render(
        request,
        "fbr/connection_detail.html",
        {
            "company": company,
            "scenarios": scenarios,
            "is_sandbox": company.fbr_environment == Company.FBREnvironment.SANDBOX,
            "recent_tests": FBRScenarioTest.objects.filter(company=company)
            .select_related("tested_by")[:25],
            "audit_entries": AdminAuditLog.objects.filter(company=company)
            .select_related("admin_user")[:25],
            "fbr_token_saved": bool(company.fbr_api_token),
        },
    )


@admin_required
@require_POST
def scenario_test_run(request, company_id):
    """Run ONE scenario test (validate then post) against the FBR sandbox.

    Called once per selected scenario by the admin UI so progress and
    per-scenario results stream back independently. The FBR endpoint is
    never taken from the request — the service hard-wires the sandbox URLs.
    """
    company = get_object_or_404(Company, pk=company_id)
    scenario_id = (request.POST.get("scenario_id") or "").strip().upper()
    if not is_allowed_scenario_id(scenario_id):
        return JsonResponse(
            {
                "ok": False,
                "scenario_id": scenario_id,
                "error": "Unknown scenario id.",
            },
            status=400,
        )
    result = run_scenario_test(company, scenario_id, request.user)
    passed = result.status == FBRScenarioTest.Status.PASSED
    return JsonResponse(
        {
            "ok": passed,
            "scenario_id": scenario_id,
            "status": result.status,
            "stage": result.stage,
            "invoice_ref_no": result.invoice_ref_no,
            "fbr_invoice_number": result.fbr_invoice_number,
            "error": result.error_message,
            "validation_response": result.validation_response,
            "posting_response": result.posting_response,
        }
    )


@admin_required
@require_POST
def connection_verify(request, company_id):
    """Explicit admin verification of a company's FBR connection."""
    company = get_object_or_404(Company, pk=company_id)
    mark_connection_verified(company, request.user)
    messages.success(
        request, f"{company.legal_name}: connection marked as verified."
    )
    return redirect("fbr:connection_detail", company_id=company.pk)
