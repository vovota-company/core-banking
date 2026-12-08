from django.apps import AppConfig


class TellerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.teller"
    label = "teller"

    def ready(self):
        from . import approval_handlers  # noqa: F401
