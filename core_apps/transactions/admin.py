from django.contrib import admin

from .models import Transaction


@admin.register(Transaction)
class TransactionAdmin(admin.ModelAdmin):
    list_display = ["reference", "transaction_type", "channel", "amount", "currency", "account", "counterparty_account",
                    "status", "created_at"]
    list_filter = ["transaction_type", "channel", "status", "currency"]
    search_fields = ["reference", "account__account_number", "counterparty_account__account_number"]
    date_hierarchy = "created_at"

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in Transaction._meta.fields]  # ledger rows are immutable

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
