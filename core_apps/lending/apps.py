from django.apps import AppConfig


class LendingConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.lending"
    label = "lending"
    verbose_name = "Lending and credit"

    def ready(self):
        from . import approval_handlers  # noqa: F401
