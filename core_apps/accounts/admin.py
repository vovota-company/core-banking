from django.contrib import admin

from .models import BankAccount


@admin.register(BankAccount)
class BankAccountAdmin(admin.ModelAdmin):
    """Read-only: accounts are opened, linked and restricted through the staff portal (maker/checker + audit)."""

    list_display = ["account_number", "customer", "mobile_user", "account_type", "currency", "balance", "status",
                    "created_at"]
    list_filter = ["status", "currency", "account_type"]
    search_fields = ["account_number", "customer__email", "customer__cif_number", "mobile_user__email", "name"]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in BankAccount._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
