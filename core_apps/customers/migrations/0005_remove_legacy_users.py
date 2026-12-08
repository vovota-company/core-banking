"""Step 3 of 3: drop the old user links and remove placeholder logins.

Staff onboarding used to create a login with no usable password for every customer. Those rows blocked
the customer from registering in the mobile app with their own email. Their data now lives in Customer,
so unreferenced placeholders that never signed in are removed.
"""

import django.db.models.deletion
from django.db import migrations, models, transaction


def remove_placeholders(apps, schema_editor):
    User = apps.get_model("users", "User")
    for user in User.objects.filter(role="customer", last_login__isnull=True, password__startswith="!"):
        try:
            with transaction.atomic():
                user.delete()
        except Exception:  # still referenced somewhere (e.g. an AML alert): keep it
            pass


class Migration(migrations.Migration):
    dependencies = [
        ("customers", "0004_copy_users_to_customers"),
        ("accounts", "0004_remove_legacy_owner"),
    ]

    operations = [
        migrations.RemoveField("kyccase", "legacy_user"),
        migrations.RemoveField("kyccase", "legacy_duplicate_of"),
        migrations.AlterField(
            model_name="kyccase", name="customer",
            field=models.ForeignKey(on_delete=django.db.models.deletion.PROTECT, related_name="kyc_cases",
                                    to="customers.customer"),
        ),
        migrations.RunPython(remove_placeholders, migrations.RunPython.noop),
    ]
