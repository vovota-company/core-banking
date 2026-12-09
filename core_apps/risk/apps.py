from django.apps import AppConfig


class RiskConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.risk"
    label = "risk"
    verbose_name = "Risk register"

    def ready(self):
        from . import approval_handlers  # noqa: F401
