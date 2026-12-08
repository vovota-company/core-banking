from django.contrib import admin

from .models import ChartAccount, Journal, JournalLine


@admin.register(ChartAccount)
class ChartAccountAdmin(admin.ModelAdmin):
    list_display = ["code", "name", "category", "is_active", "is_system"]
    list_filter = ["category", "is_active"]


class LineInline(admin.TabularInline):
    model = JournalLine
    extra = 0
    can_delete = False

    def has_add_permission(self, request, obj=None):
        return False

    def has_change_permission(self, request, obj=None):
        return False


@admin.register(Journal)
class JournalAdmin(admin.ModelAdmin):
    list_display = ["reference", "source", "currency", "posting_date", "source_ref"]
    list_filter = ["source", "currency"]
    search_fields = ["reference", "source_ref"]
    inlines = [LineInline]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False
