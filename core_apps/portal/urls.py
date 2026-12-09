from django.urls import path

from . import mfa_views, views

app_name = "portal"

urlpatterns = [
    path("", views.dashboard, name="dashboard"),
    path("login/", views.StaffLoginView.as_view(), name="login"),
    path("logout/", views.StaffLogoutView.as_view(), name="logout"),
    path("password/", views.password_change, name="password_change"),
    path("mfa/", mfa_views.verify, name="mfa"),
    path("mfa/setup/", mfa_views.setup, name="mfa_setup"),
    path("mfa/security/", mfa_views.manage, name="mfa_manage"),
    path("mfa/recovery-codes/", mfa_views.regenerate, name="mfa_regenerate"),
    path("users/<uuid:pk>/mfa-reset/", views.user_mfa_reset, name="user_mfa_reset"),
    path("users/", views.users, name="users"),
    path("users/new/", views.user_create, name="user_create"),
    path("users/<uuid:pk>/edit/", views.user_edit, name="user_edit"),
    path("users/<uuid:pk>/toggle/", views.user_toggle, name="user_toggle"),
    path("users/<uuid:pk>/reset/", views.user_reset, name="user_reset"),
    path("audit/", views.audit_trail, name="audit"),
    path("audit/verify/", views.audit_verify, name="audit_verify"),
    path("audit/export/", views.audit_export, name="audit_export"),
    path("matrix/", views.matrix, name="matrix"),
]
