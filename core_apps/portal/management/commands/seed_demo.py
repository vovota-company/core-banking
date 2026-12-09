from datetime import date
from decimal import Decimal
from io import BytesIO

from django.conf import settings
from django.core.files.base import ContentFile
from django.core.management.base import BaseCommand, CommandError
from PIL import Image, ImageDraw

from core_apps.accounts.models import BankAccount
from core_apps.accounts.services import link_mobile_user
from core_apps.customers.models import Customer, KYCCase
from core_apps.ledger.services import ensure_default_chart
from core_apps.transactions import services as txn
from core_apps.transactions.models import Transaction
from core_apps.users.models import Branch, User

DEMO_PASSWORD = "Demo!Passw0rd#2026"
ROLES = ["teller", "head_teller", "customer_service", "kyc_analyst", "compliance_officer", "mlro", "branch_manager",
         "head_operations", "payments_officer", "treasury_dealer", "credit_officer", "credit_manager", "finance_officer", "cfo",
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
        if not User.objects.filter(email="admin@marov.test").exists():
            User.objects.create_superuser(email="admin@marov.test", password=DEMO_PASSWORD, branch=ho,
                                          first_name="Django", last_name="Admin")
        teller = User.objects.get(email="teller@marov.test")
        banker = User.objects.get(email="customer.service@marov.test")
        for i, (fn, ln) in enumerate([("Aline", "Ndayisenga"), ("Jean", "Niyonzima")], 1):
            email = f"customer{i}@marov.test"
            if Customer.objects.filter(email=email).exists():
                continue
            # 1. banker onboards the customer at the branch (CIF + KYC with ID and signature pictures)
            c = Customer.objects.create(first_name=fn, last_name=ln, email=email, country="BI",
                                        date_of_birth=date(1990, i, 1), branch=bjm, created_by=banker)
            case = KYCCase(
                customer=c, status=KYCCase.Status.VERIFIED, id_type="national_id", id_number=f"NID-00{i}",
                address="Bujumbura", occupation="Trader", source_of_funds="Salary", expected_activity="Savings",
                captured_by=banker, branch=bjm, reviewed_by=User.objects.get(email="kyc.analyst@marov.test"),
                decided_by=User.objects.get(email="compliance.officer@marov.test"), risk_rating="low",
                documents_verified=True, screening_result="clear", next_review_date=date(date.today().year + 3, 1, 1))
            case.id_document_image.save("id.png", ContentFile(_picture(f"NATIONAL ID  NID-00{i}  {fn} {ln}")),
                                        save=False)
            case.signature_image.save("sig.png", ContentFile(_picture(f"{fn[0]}. {ln}", (360, 120))), save=False)
            case.save()
            acct = BankAccount.objects.create(customer=c, currency="USD", account_type="savings")
            # 2. customer registers in the mobile app with the same email; 3. banker links it
            mobile = User.objects.create_user(email=email, password=DEMO_PASSWORD, first_name=fn, last_name=ln,
                                              is_email_verified=True, country="BI")
            link_mobile_user(account=acct, email=email, banker=banker)
            # 4. opening cash deposit at the counter (shows in the customer's mobile history)
            txn.deposit(account_id=acct.pk, amount=Decimal("1000.00"), actor=teller, description="Opening deposit",
                        channel=Transaction.Channel.TELLER)
            assert mobile.mobile_accounts.filter(pk=acct.pk).exists()
        from core_apps.lending.models import LoanProduct

        if not LoanProduct.objects.exists():
            LoanProduct.objects.create(code="SME-USD", name="SME working capital", currency="USD", annual_rate=Decimal("14"),
                                       min_amount=Decimal("500"), max_amount=Decimal("100000"), min_term=3, max_term=36,
                                       fee_percent=Decimal("1"), penalty_rate=Decimal("24"),
                                       created_by=User.objects.get(email="credit.manager@marov.test"))
            LoanProduct.objects.create(code="SAL-USD", name="Salary loan", currency="USD", annual_rate=Decimal("16"),
                                       method="declining", min_amount=Decimal("100"), max_amount=Decimal("20000"),
                                       min_term=3, max_term=48, fee_percent=Decimal("1.5"), penalty_rate=Decimal("24"),
                                       created_by=User.objects.get(email="credit.manager@marov.test"))
        from core_apps.treasury.models import FxRate
        from core_apps.treasury.services import publish_rate

        if not FxRate.objects.exists():
            dealer = User.objects.get(email="treasury.dealer@marov.test")
            publish_rate(dealer=dealer, currency="USD", mid=Decimal("2900"), spread_percent=Decimal("1"))
            publish_rate(dealer=dealer, currency="EUR", mid=Decimal("3150"), spread_percent=Decimal("1.5"))
        self.stdout.write(self.style.SUCCESS(
            f"Demo data ready. Staff logins: <role>@marov.test (e.g. teller@marov.test) / password {DEMO_PASSWORD}. "
            f"Mobile logins: customer1@marov.test, customer2@marov.test / same password. "
            f"Django admin (/admin/): admin@marov.test / same password."))


def _picture(text: str, size=(640, 400)) -> bytes:
    img = Image.new("RGB", size, "white")
    draw = ImageDraw.Draw(img)
    draw.rectangle([4, 4, size[0] - 5, size[1] - 5], outline="black", width=3)
    draw.text((24, size[1] // 2 - 6), text, fill="black")
    buf = BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()
