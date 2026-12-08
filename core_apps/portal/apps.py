from django.apps import AppConfig


class PortalConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.portal"
    label = "portal"

    def ready(self):
        from . import signals  # noqa: F401
