from django.apps import AppConfig


class PaymentsConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.payments"
    label = "payments"
    verbose_name = "Payments (ISO 20022)"

    def ready(self):
        from . import approval_handlers  # noqa: F401
