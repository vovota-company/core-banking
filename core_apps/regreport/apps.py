from django.apps import AppConfig


class RegReportConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.regreport"
    label = "regreport"
    verbose_name = "Regulatory reporting"

    def ready(self):
        from . import approval_handlers  # noqa: F401
