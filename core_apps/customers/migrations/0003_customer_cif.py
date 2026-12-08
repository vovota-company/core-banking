"""Split the bank's customer record (CIF) from logins, and add KYC document images.

Step 1 of 3: create Customer, keep the old user links under legacy_* names so data can be copied.
"""

import django.core.validators
import django.db.models.deletion
import django.db.models.functions.text
from django.conf import settings
from django.db import migrations, models

import core_apps.customers.models


class Migration(migrations.Migration):
    dependencies = [
        ("customers", "0002_initial"),
        ("users", "0001_initial"),
        migrations.swappable_dependency(settings.AUTH_USER_MODEL),
    ]

    operations = [
        migrations.CreateModel(
            name="Customer",
            fields=[
                ("id", models.UUIDField(default=__import__("uuid").uuid4, editable=False, primary_key=True,
                                        serialize=False)),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("cif_number", models.CharField(default=core_apps.customers.models.new_cif, editable=False,
                                                max_length=12, unique=True)),
                ("first_name", models.CharField(max_length=60)),
                ("last_name", models.CharField(max_length=60)),
                ("email", models.EmailField(
                    help_text="Captured at onboarding; a mobile login must use exactly this address.",
                    max_length=254)),
                ("phone_number", models.CharField(blank=True, max_length=16, validators=[
                    django.core.validators.RegexValidator(
                        "^\\+?[0-9]{7,15}$", "Enter a valid phone number (7-15 digits, optional leading +).")])),
                ("country", models.CharField(blank=True, max_length=2)),
                ("date_of_birth", models.DateField(blank=True, null=True)),
                ("branch", models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.PROTECT,
                                             related_name="+", to="users.branch")),
                ("created_by", models.ForeignKey(blank=True, null=True,
                                                 on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                                 to=settings.AUTH_USER_MODEL)),
            ],
            options={
                "ordering": ["last_name", "first_name"],
                "constraints": [models.UniqueConstraint(django.db.models.functions.text.Lower("email"),
                                                        name="customer_email_unique_ci")],
            },
        ),
        migrations.RenameField("kyccase", "customer", "legacy_user"),
        migrations.RenameField("kyccase", "duplicate_of", "legacy_duplicate_of"),
        migrations.AlterField(
            model_name="kyccase", name="legacy_user",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT, related_name="+",
                                    to=settings.AUTH_USER_MODEL),
        ),
        migrations.AddField(
            model_name="kyccase", name="customer",
            field=models.ForeignKey(null=True, on_delete=django.db.models.deletion.PROTECT,
                                    related_name="kyc_cases", to="customers.customer"),
        ),
        migrations.AddField(
            model_name="kyccase", name="duplicate_of",
            field=models.ForeignKey(blank=True, null=True, on_delete=django.db.models.deletion.SET_NULL,
                                    related_name="+", to="customers.customer"),
        ),
        migrations.AddField(
            model_name="kyccase", name="id_document_image",
            field=models.ImageField(blank=True, help_text="Photo or scan of the national ID card or passport",
                                    upload_to=core_apps.customers.models.kyc_upload_path),
        ),
        migrations.AddField(
            model_name="kyccase", name="signature_image",
            field=models.ImageField(blank=True,
                                    help_text="Specimen signature, used by tellers to verify withdrawals",
                                    upload_to=core_apps.customers.models.kyc_upload_path),
        ),
    ]
