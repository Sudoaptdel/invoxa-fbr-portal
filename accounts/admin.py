from django.contrib import admin
from django.contrib.auth.admin import UserAdmin
from django.db import transaction

from .models import User


def set_account_status(modeladmin, request, queryset, status):
    with transaction.atomic():
        for user in queryset.select_related("company"):
            user.account_status = status
            user.save(update_fields=["account_status", "updated_at"])
            if hasattr(user, "company"):
                user.company.is_active = status == User.AccountStatus.ACTIVE
                user.company.save(update_fields=["is_active", "updated_at"])


@admin.action(description="Approve selected applications")
def approve_accounts(modeladmin, request, queryset):
    queryset.filter(is_email_verified=True).update(
        account_status=User.AccountStatus.APPROVED
    )


@admin.action(description="Activate selected accounts")
def activate_accounts(modeladmin, request, queryset):
    set_account_status(
        modeladmin,
        request,
        queryset.filter(account_status=User.AccountStatus.APPROVED),
        User.AccountStatus.ACTIVE,
    )


@admin.action(description="Suspend selected accounts")
def suspend_accounts(modeladmin, request, queryset):
    set_account_status(modeladmin, request, queryset, User.AccountStatus.SUSPENDED)


@admin.action(description="Reject selected applications")
def reject_accounts(modeladmin, request, queryset):
    set_account_status(modeladmin, request, queryset, User.AccountStatus.REJECTED)


@admin.action(description="Disable selected accounts")
def disable_accounts(modeladmin, request, queryset):
    set_account_status(modeladmin, request, queryset, User.AccountStatus.DISABLED)


@admin.register(User)
class PortalUserAdmin(UserAdmin):
    model = User
    ordering = ("email",)
    list_display = ("email", "account_status", "is_email_verified", "is_staff")
    actions = [
        approve_accounts,
        activate_accounts,
        suspend_accounts,
        reject_accounts,
        disable_accounts,
    ]
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        (
            "Profile",
            {
                "fields": (
                    "first_name",
                    "last_name",
                    "account_status",
                    "is_email_verified",
                )
            },
        ),
        (
            "Permissions",
            {
                "fields": (
                    "is_active",
                    "is_staff",
                    "is_superuser",
                    "groups",
                    "user_permissions",
                )
            },
        ),
    )
    add_fieldsets = (
        (
            (
                None,
                {
                    "classes": ("wide",),
                    "fields": (
                        "email",
                        "password1",
                        "password2",
                        "is_staff",
                        "is_superuser",
                    ),
                },
            )
        ),
    )
