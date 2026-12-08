from django.contrib import admin

from .models import Customer, KYCCase


@admin.register(Customer)
class CustomerAdmin(admin.ModelAdmin):
    list_display = ["cif_number", "first_name", "last_name", "email", "phone_number", "branch"]
    search_fields = ["cif_number", "email", "first_name", "last_name", "phone_number"]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in Customer._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(KYCCase)
class KYCCaseAdmin(admin.ModelAdmin):
    list_display = ["reference", "customer", "status", "risk_rating", "screening_result", "next_review_date"]
    list_filter = ["status", "risk_rating"]
    search_fields = ["reference", "customer__email", "id_number"]

    def get_readonly_fields(self, request, obj=None):
        return [f.name for f in KYCCase._meta.fields]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
