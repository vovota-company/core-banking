"""Stop storing full card numbers: keep a keyed hash (for uniqueness) and the last four digits."""

import hashlib
import hmac

from django.conf import settings
from django.db import migrations, models


def forward(apps, schema_editor):
    Card = apps.get_model("cards", "Card")
    key = (getattr(settings, "CARD_PAN_HASH_KEY", "") or settings.SECRET_KEY).encode()
    for card in Card.objects.all():
        card.pan_hash = hmac.new(key, card.card_number.encode(), hashlib.sha256).hexdigest()
        card.last4 = card.card_number[-4:]
        card.save(update_fields=["pan_hash", "last4"])


class Migration(migrations.Migration):
    dependencies = [("cards", "0001_initial")]

    operations = [
        migrations.AddField("card", "pan_hash", models.CharField(default="", editable=False, max_length=64)),
        migrations.AddField("card", "last4", models.CharField(default="", editable=False, max_length=4)),
        migrations.RunPython(forward, migrations.RunPython.noop),
        migrations.RemoveField("card", "card_number"),
        migrations.AlterField("card", "pan_hash", models.CharField(editable=False, max_length=64, unique=True)),
        migrations.AlterField("card", "last4", models.CharField(editable=False, max_length=4)),
    ]
