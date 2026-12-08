from django.contrib import admin

from .models import TellerAction


@admin.register(TellerAction)
class TellerActionAdmin(admin.ModelAdmin):
    list_display = ["audit_ref", "created_at", "teller_email", "action", "success", "account_number",
                    "transaction_reference", "amount", "currency"]
    list_filter = ["action", "success"]
    search_fields = ["audit_ref", "teller_email", "account_number", "transaction_reference", "customer_id_ref"]
    date_hierarchy = "created_at"

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in TellerAction._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
