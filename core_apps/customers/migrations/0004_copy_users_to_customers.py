"""Step 2 of 3: copy every customer user that owns an account or KYC case into a Customer (CIF) row.

A user who had a real password and a verified email (a self-registered online-banking user) keeps access:
their accounts are linked to them as mobile user. Staff-captured customers (no usable password) get no link;
a banker links them once they register in the mobile app with the same email.
"""

from django.db import migrations
from django.utils import timezone


def forward(apps, schema_editor):
    Customer = apps.get_model("customers", "Customer")
    KYCCase = apps.get_model("customers", "KYCCase")
    BankAccount = apps.get_model("accounts", "BankAccount")
    made = {}

    def customer_for(user, case=None):
        if user.pk in made:
            return made[user.pk]
        email = user.email.strip().lower()
        cust = Customer.objects.filter(email__iexact=email).first() or Customer.objects.create(
            first_name=user.first_name or "-", last_name=user.last_name or "-", email=email,
            phone_number=user.phone_number, country=user.country, date_of_birth=user.date_of_birth,
            branch_id=getattr(case, "branch_id", None), created_by_id=getattr(case, "captured_by_id", None))
        made[user.pk] = cust
        return cust

    for case in KYCCase.objects.select_related("legacy_user", "legacy_duplicate_of").order_by("created_at"):
        case.customer = customer_for(case.legacy_user, case)
        if case.legacy_duplicate_of_id:
            case.duplicate_of = customer_for(case.legacy_duplicate_of)
        case.save(update_fields=["customer", "duplicate_of"])

    for acct in BankAccount.objects.select_related("legacy_owner"):
        user = acct.legacy_owner
        acct.customer = customer_for(user)
        fields = ["customer"]
        if user.role == "customer" and user.is_email_verified and user.password and not user.password.startswith("!"):
            acct.mobile_user, acct.mobile_linked_at = user, timezone.now()
            fields += ["mobile_user", "mobile_linked_at"]
        acct.save(update_fields=fields)


class Migration(migrations.Migration):
    dependencies = [
        ("customers", "0003_customer_cif"),
        ("accounts", "0003_customer_and_mobile_link"),
    ]

    operations = [migrations.RunPython(forward, migrations.RunPython.noop)]
