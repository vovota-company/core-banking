from django.apps import AppConfig


class TreasuryConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.treasury"
    label = "treasury"
    verbose_name = "FX and treasury"

    def ready(self):
        from . import approval_handlers  # noqa: F401
