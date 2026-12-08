import django.db.models.deletion
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0003_customer_and_mobile_link"),
        ("customers", "0004_copy_users_to_customers"),
    ]

    operations = [
        migrations.RemoveField("bankaccount", "legacy_owner"),
        migrations.AlterField(
            model_name="bankaccount", name="customer",
            field=models.ForeignKey(help_text="The legal account holder (CIF)",
                                    on_delete=django.db.models.deletion.PROTECT, related_name="accounts",
                                    to="customers.customer"),
        ),
    ]
