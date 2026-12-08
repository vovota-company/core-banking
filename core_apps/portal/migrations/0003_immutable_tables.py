"""Database-level protection: audit, ledger, teller-audit and AML-note tables refuse UPDATE and DELETE (SQLite)."""

from django.db import migrations

TABLES = ["portal_auditevent", "ledger_journal", "ledger_journalline", "teller_telleraction", "aml_amlnote"]


def create(apps, schema_editor):
    if schema_editor.connection.vendor != "sqlite":
        return
    for t in TABLES:
        for op in ("UPDATE", "DELETE"):
            schema_editor.execute(
                f"CREATE TRIGGER IF NOT EXISTS {t}_no_{op.lower()} BEFORE {op} ON {t} "
                f"BEGIN SELECT RAISE(ABORT, '{t} is append-only'); END;")


def drop(apps, schema_editor):
    if schema_editor.connection.vendor != "sqlite":
        return
    for t in TABLES:
        for op in ("update", "delete"):
            schema_editor.execute(f"DROP TRIGGER IF EXISTS {t}_no_{op};")


class Migration(migrations.Migration):
    dependencies = [
        ("portal", "0002_initial"), ("ledger", "0002_initial"), ("teller", "0002_initial"), ("aml", "0002_initial"),
    ]
    operations = [migrations.RunPython(create, drop)]
