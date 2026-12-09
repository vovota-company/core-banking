from datetime import date as date_cls, timedelta

from django.core.management.base import BaseCommand, CommandError
from django.utils import timezone

from core_apps.common.exceptions import BankingError
from core_apps.eod import services
from core_apps.portal.rbac import has_perm
from core_apps.users.models import User


class Command(BaseCommand):
    help = ("Close business days in order up to yesterday (or --date). Run nightly from cron / Windows Task Scheduler "
            "with the email of a Head of Operations account: python manage.py run_eod --user ops@bank.bi")

    def add_arguments(self, parser):
        parser.add_argument("--user", required=True, help="Staff member with the eod.run permission")
        parser.add_argument("--date", help="Close up to and including this date (YYYY-MM-DD); default yesterday")

    def handle(self, *args, user, date=None, **o):
        actor = User.objects.filter(email__iexact=user).first()
        if actor is None or not has_perm(actor, "eod.run"):
            raise CommandError(f"{user} cannot run the end of day (needs eod.run).")
        until = date_cls.fromisoformat(date) if date else timezone.localdate() - timedelta(days=1)
        day = services.next_day_to_close(first=until)
        if day > until:
            self.stdout.write(f"Nothing to close (next day is {day}).")
            return
        while day <= until:
            try:
                bd = services.run(day=day, actor=actor)
            except BankingError as exc:
                raise CommandError(f"{day}: {exc.detail}")
            self.stdout.write(self.style.SUCCESS(f"{bd.date} closed: {bd.steps}"))
            day += timedelta(days=1)
