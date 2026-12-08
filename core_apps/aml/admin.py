from django.contrib import admin

from .models import AMLAlert


@admin.register(AMLAlert)
class AMLAlertAdmin(admin.ModelAdmin):
    """Deliberately hidden from Django admin: AML data is restricted to compliance roles (FRS 5.3)."""

    def has_module_permission(self, request):
        return False
