from django.contrib import admin

from .models import BankAccount


@admin.register(BankAccount)
class BankAccountAdmin(admin.ModelAdmin):
    list_display = ["account_number", "owner", "account_type", "currency", "balance", "status", "created_at"]
    list_filter = ["status", "currency", "account_type"]
    search_fields = ["account_number", "owner__email", "name"]
    readonly_fields = ["account_number", "balance", "created_at", "updated_at"]
    raw_id_fields = ["owner"]
