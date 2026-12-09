from django.apps import AppConfig


class EodConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "core_apps.eod"
    label = "eod"
    verbose_name = "End of day"
