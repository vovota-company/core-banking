from django.contrib import admin

from .models import Payment


@admin.register(Payment)
class PaymentAdmin(admin.ModelAdmin):
    list_display = ["reference", "direction", "status", "amount", "currency", "debtor_name", "creditor_name",
                    "created_at"]
    list_filter = ["direction", "status", "currency"]
    search_fields = ["reference", "message_id", "end_to_end_id", "uetr"]

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
