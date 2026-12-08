"""Accounts belong to a Customer (CIF); a mobile login is linked separately, one per account."""

import django.db.models.deletion
from django.conf import settings
from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [
        ("accounts", "0002_initial"),
        ("customers", "0003_customer_cif"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.RenameField("bankaccount", "owner", "legacy_owner"),
        migrations.AlterField(
            model_name="bankaccount", name="legacy_owner",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                    to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="bankaccount", name="customer",
            field=models.ForeignKey(null=True, help_text="The legal account holder (CIF)",
                                    on_delete=django.db.models.deletion.PROTECT, related_name="accounts",
                                    to="customers.customer"),
        ),
        migrations.AddField(
            model_name="bankaccount", name="mobile_user",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="mobile_accounts", to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="bankaccount", name="mobile_linked_at",
            field=models.DateTimeField(blank=True, null=True),
        ),
        migrations.AddField(
            model_name="bankaccount", name="mobile_linked_by",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="+", to=settings.AUTH_USER_MODEL),
        ),
    ]
