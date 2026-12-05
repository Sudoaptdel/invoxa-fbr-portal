from django.contrib.auth.views import (
    LogoutView,
    PasswordChangeDoneView,
)
from django.urls import path

from .views import (
    LoginView,
    PasswordResetCompleteView,
    PasswordResetConfirmView,
    PasswordResetDoneView,
    PasswordResetView,
    compliance,
    dashboard,
    landing,
    password_change,
    register,
    resend_verification_code,
    setup_guide,
    verify_email,
)

app_name = "accounts"
urlpatterns = [
    path("", landing, name="landing"),
    path("get-started/", setup_guide, name="setup_guide"),
    path("register/", register, name="register"),
    path("verify-email/", verify_email, name="verify_email"),
    path(
        "verify-email/resend/",
        resend_verification_code,
        name="resend_verification_code",
    ),
    path("login/", LoginView.as_view(), name="login"),
    path("logout/", LogoutView.as_view(), name="logout"),
    path("dashboard/", dashboard, name="dashboard"),
    path("password-change/", password_change, name="password_change"),
    path(
        "password-change/done/",
        PasswordChangeDoneView.as_view(),
        name="password_change_done",
    ),
    path("password-reset/", PasswordResetView.as_view(), name="password_reset"),
    path(
        "password-reset/done/",
        PasswordResetDoneView.as_view(),
        name="password_reset_done",
    ),
    path(
        "password-reset/confirm/<uidb64>/<token>/",
        PasswordResetConfirmView.as_view(),
        name="password_reset_confirm",
    ),
    path(
        "password-reset/complete/",
        PasswordResetCompleteView.as_view(),
        name="password_reset_complete",
    ),
    path("compliance/", compliance, name="compliance"),
]
