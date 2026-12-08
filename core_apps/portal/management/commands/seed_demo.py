from datetime import date
from decimal import Decimal

from django.conf import settings
from django.core.management.base import BaseCommand, CommandError

from core_apps.accounts.models import BankAccount
from core_apps.customers.models import KYCCase
from core_apps.ledger.services import ensure_default_chart
from core_apps.transactions import services as txn
from core_apps.users.models import Branch, User

DEMO_PASSWORD = "Demo!Passw0rd#2026"
ROLES = ["teller", "customer_service", "kyc_analyst", "compliance_officer", "mlro", "branch_manager",
         "head_operations", "payments_officer", "treasury_dealer", "credit_officer", "finance_officer", "cfo",
         "risk_officer", "internal_auditor", "ceo", "system_admin", "security_admin"]


class Command(BaseCommand):
    help = "Create demo branches, one staff user per role and sample customers. Development only."

    def handle(self, *a, **o):
        if not settings.DEBUG:
            raise CommandError("seed_demo only runs with DEBUG=True.")
        ensure_default_chart()
        ho, _ = Branch.objects.get_or_create(code="HO", defaults={"name": "Head Office", "is_head_office": True})
        bjm, _ = Branch.objects.get_or_create(code="BJM", defaults={"name": "Bujumbura Main"})
        for role in ROLES:
            email = f"{role.replace('_', '.')}@marov.test"
            if not User.objects.filter(email=email).exists():
                head = role in {"head_operations", "cfo", "ceo", "system_admin", "security_admin", "finance_officer",
                                "risk_officer", "internal_auditor", "treasury_dealer", "mlro"}
                User.objects.create_user(email=email, password=DEMO_PASSWORD, role=role, branch=ho if head else bjm,
                                         first_name=role.replace("_", " ").title(), last_name="Demo",
                                         is_email_verified=True)
        banker = User.objects.get(email="teller@marov.test")
        for i, (fn, ln) in enumerate([("Aline", "Ndayisenga"), ("Jean", "Niyonzima")], 1):
            email = f"customer{i}@marov.test"
            if User.objects.filter(email=email).exists():
                continue
            c = User.objects.create_user(email=email, password=DEMO_PASSWORD, first_name=fn, last_name=ln,
                                         is_email_verified=True, country="BI", date_of_birth=date(1990, i, 1))
            KYCCase.objects.create(
                customer=c, status=KYCCase.Status.VERIFIED, id_type="national_id", id_number=f"NID-00{i}",
                address="Bujumbura", occupation="Trader", source_of_funds="Salary", expected_activity="Savings",
                captured_by=banker, branch=bjm, reviewed_by=User.objects.get(email="kyc.analyst@marov.test"),
                decided_by=User.objects.get(email="compliance.officer@marov.test"), risk_rating="low",
                documents_verified=True, screening_result="clear", next_review_date=date(date.today().year + 3, 1, 1))
            acct = BankAccount.objects.create(owner=c, currency="USD", account_type="savings")
            txn.deposit(account_id=acct.pk, amount=Decimal("1000.00"), actor=banker, description="Opening deposit")
        self.stdout.write(self.style.SUCCESS(
            f"Demo data ready. Staff logins: <role>@marov.test (e.g. teller@marov.test) / password {DEMO_PASSWORD}"))
