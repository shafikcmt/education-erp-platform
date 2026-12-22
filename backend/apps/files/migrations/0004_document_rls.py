"""Standard RLS for generated documents (Phase 9 M7b). Reversal is refused."""

from django.db import migrations

from apps.core.db_operations import EnableTenantRLS, refuse_isolation_rollback


def _refuse(apps, schema_editor):  # type: ignore[no-untyped-def]
    refuse_isolation_rollback("generated document row-level security")


class Migration(migrations.Migration):
    dependencies = [("files", "0003_generateddocument")]
    operations = [
        EnableTenantRLS("files_generateddocument"),
        migrations.RunPython(migrations.RunPython.noop, _refuse),
    ]
