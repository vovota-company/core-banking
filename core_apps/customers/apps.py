from django.apps import AppConfig


class CustomersConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.customers"
    label = "customers"

    def ready(self):
        from . import approval_handlers  # noqa: F401
