from django.apps import AppConfig


class MandatesConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.mandates"
    label = "mandates"
    verbose_name = "Account mandates and signatories"

    def ready(self):
        from . import approval_handlers  # noqa: F401
