import getpass

from django.core.management.base import BaseCommand, CommandError
from django.core.exceptions import ValidationError
from django.contrib.auth.password_validation import validate_password

from core_apps.users.models import Branch, User


class Command(BaseCommand):
    help = "Create a bank employee (or the first system administrator) with a role and branch."

    def add_arguments(self, p):
        p.add_argument("email")
        p.add_argument("--role", required=True, choices=[r.value for r in User.Role if r.value != "customer"])
        p.add_argument("--branch", default="HO", help="Branch code (created if missing)")
        p.add_argument("--first-name", default="Staff")
        p.add_argument("--last-name", default="User")
        p.add_argument("--password", help="Omit to be prompted")

    def handle(self, *a, **o):
        email = o["email"].strip().lower()
        if User.objects.filter(email=email).exists():
            raise CommandError("A user with that email already exists.")
        password = o["password"] or getpass.getpass("Password: ")
        try:
            validate_password(password)
        except ValidationError as exc:
            raise CommandError("; ".join(exc.messages))
        branch, _ = Branch.objects.get_or_create(
            code=o["branch"].upper(), defaults={"name": o["branch"].upper(), "is_head_office": o["branch"].upper() == "HO"})
        User.objects.create_user(email=email, password=password, role=o["role"], branch=branch,
                                 first_name=o["first_name"], last_name=o["last_name"], is_email_verified=True)
        self.stdout.write(self.style.SUCCESS(f"Created {o['role']} {email} at branch {branch.code}."))
