from django.apps import AppConfig


class VaultConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.vault"
    label = "vault"
    verbose_name = "Branch cash vault"

    def ready(self):
        from . import approval_handlers  # noqa: F401
