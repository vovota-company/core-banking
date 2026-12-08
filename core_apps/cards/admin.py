from django.contrib import admin

from .models import Card


@admin.register(Card)
class CardAdmin(admin.ModelAdmin):
    list_display = ["masked_number", "card_type", "account", "status", "daily_limit", "created_at"]
    list_filter = ["card_type", "status"]
    search_fields = ["account__account_number", "account__owner__email", "cardholder_name"]
    exclude = ["card_number", "cvv_hash"]
    readonly_fields = ["created_at", "updated_at"]
