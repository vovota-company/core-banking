from django.contrib import admin
from django.contrib.auth.admin import UserAdmin as DjangoUserAdmin

from .forms import AdminUserChangeForm, AdminUserCreationForm
from .models import Branch, OneTimePassword, User


@admin.register(User)
class UserAdmin(DjangoUserAdmin):
    form = AdminUserChangeForm
    add_form = AdminUserCreationForm
    ordering = ["-created_at"]
    list_display = ["email", "first_name", "last_name", "role", "branch", "is_email_verified", "is_active", "is_staff"]
    list_filter = ["role", "is_email_verified", "is_active", "is_staff"]
    search_fields = ["email", "first_name", "last_name", "phone_number"]
    readonly_fields = ["created_at", "updated_at", "last_login"]
    fieldsets = (
        (None, {"fields": ("email", "password")}),
        ("Personal info", {"fields": ("first_name", "last_name", "phone_number", "country", "date_of_birth")}),
        ("Access", {"fields": ("role", "branch", "must_change_password", "is_active", "is_staff", "is_superuser", "is_email_verified",
                               "groups", "user_permissions")}),
        ("Dates", {"fields": ("last_login", "created_at", "updated_at")}),
    )
    add_fieldsets = (
        (None, {"classes": ("wide",),
                "fields": ("email", "first_name", "last_name", "password1", "password2")}),
    )


@admin.register(OneTimePassword)
class OneTimePasswordAdmin(admin.ModelAdmin):
    list_display = ["user", "purpose", "is_used", "attempts", "expires_at", "created_at"]
    list_filter = ["purpose", "is_used"]
    readonly_fields = [f.name for f in OneTimePassword._meta.fields]

    def has_add_permission(self, request):
        return False


@admin.register(Branch)
class BranchAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "is_head_office", "is_active"]
    search_fields = ["code", "name"]
