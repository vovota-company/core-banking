from django.contrib import admin

from .models import SuspiciousActivity


@admin.register(SuspiciousActivity)
class SuspiciousActivityAdmin(admin.ModelAdmin):
    list_display = ["activity_type", "user", "ip_address", "reviewed", "created_at"]
    list_filter = ["activity_type", "reviewed"]
    search_fields = ["user__email", "ip_address"]
    readonly_fields = ["activity_type", "user", "ip_address", "details", "created_at", "updated_at"]
    actions = ["mark_reviewed"]

    @admin.action(description="Mark selected as reviewed")
    def mark_reviewed(self, request, queryset):
        queryset.update(reviewed=True)
