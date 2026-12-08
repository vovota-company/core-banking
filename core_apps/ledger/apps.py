from django.apps import AppConfig


class LedgerConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.ledger"
    label = "ledger"

    def ready(self):
        from . import approval_handlers  # noqa: F401
