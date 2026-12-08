from django.core.management.base import BaseCommand

from core_apps.ledger.services import ensure_default_chart


class Command(BaseCommand):
    help = "Create the default chart of accounts (safe to re-run). Finance should review it before go-live."

    def handle(self, *args, **opts):
        ensure_default_chart()
        self.stdout.write(self.style.SUCCESS("Default chart of accounts is in place."))
