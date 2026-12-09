from django.core.management.base import BaseCommand, CommandError

from core_apps.portal.audit import audit
from core_apps.portal.models import StaffMFA
from core_apps.users.models import User


class Command(BaseCommand):
    help = "Remove a staff member's authenticator enrolment (lost phone). They enrol again at next sign-in. " \
           "For privileged accounts that the System Administrator screen cannot reset."

    def add_arguments(self, parser):
        parser.add_argument("email")

    def handle(self, *args, email, **o):
        user = User.objects.filter(email__iexact=email.strip()).first()
        if user is None:
            raise CommandError(f"No user {email}.")
        deleted, _ = StaffMFA.objects.filter(user=user).delete()
        audit(None, "staff_mfa_reset", object_type="user", object_id=str(user.pk),
              detail=f"{user.email} (server command)")
        self.stdout.write(self.style.SUCCESS(f"MFA reset for {user.email}." if deleted else
                                             f"{user.email} had no MFA enrolment."))
