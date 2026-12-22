import django.db.models.functions.datetime
from django.apps.registry import Apps
from django.db import migrations, models
from django.db.backends.base.schema import BaseDatabaseSchemaEditor
from django.db.migrations.exceptions import IrreversibleError


def protect(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Install the database immutability guard."""
    if schema_editor.connection.vendor == "sqlite":
        for op in ("UPDATE", "DELETE"):
            schema_editor.execute(
                f"""CREATE TRIGGER mf_source_owner_deny_{op.lower()} BEFORE {op} ON data_center_macro_source_owner
            BEGIN SELECT RAISE(ABORT, 'immutable owner definition'); END"""
            )
        schema_editor.execute(
            """CREATE TRIGGER mf_source_owner_deny_replace BEFORE INSERT ON data_center_macro_source_owner
            WHEN EXISTS (SELECT 1 FROM data_center_macro_source_owner WHERE id=NEW.id OR content_hash=NEW.content_hash
            OR (source_id=NEW.source_id AND source_version=NEW.source_version))
            BEGIN SELECT RAISE(ABORT, 'duplicate owner definition'); END"""
        )
    elif schema_editor.connection.vendor == "postgresql":
        schema_editor.execute("""CREATE FUNCTION mf_source_owner_deny() RETURNS trigger AS $$
            BEGIN RAISE EXCEPTION 'immutable owner definition' USING ERRCODE = '23514'; END;
            $$ LANGUAGE plpgsql""")
        schema_editor.execute(
            """CREATE TRIGGER mf_source_owner_immutable BEFORE UPDATE OR DELETE
            ON data_center_macro_source_owner FOR EACH ROW EXECUTE FUNCTION mf_source_owner_deny()"""
        )
    else:
        raise NotImplementedError("Owner catalog requires SQLite or PostgreSQL")


def preserve_owner_history(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Reserve the table through DROP and refuse reversal if any definition exists."""
    connection = schema_editor.connection
    if not connection.in_atomic_block or not connection.features.can_rollback_ddl:
        raise IrreversibleError("Owner reversal requires an atomic schema transaction.")
    model = apps.get_model("data_center", "MacroFactorSourceOwnerModel")
    table = schema_editor.quote_name(model._meta.db_table)
    with connection.cursor() as cursor:
        if connection.vendor == "postgresql":
            # A transaction snapshot taken before the lock could miss a racing insert.
            cursor.execute("SHOW transaction_isolation")
            if cursor.fetchone() != ("read committed",):
                raise IrreversibleError("Owner reversal requires READ COMMITTED.")
            cursor.execute(f"LOCK TABLE {table} IN ACCESS EXCLUSIVE MODE")
            cursor.execute("SELECT row_security_active(%s::regclass)", [table])
            if cursor.fetchone() != (False,):
                raise IrreversibleError("Owner reversal requires visibility of all rows.")
        elif connection.vendor == "sqlite":
            # Reserve a writer in a deferred transaction without firing any row trigger.
            cursor.execute(f"UPDATE {table} SET id=id WHERE 0")
        else:
            raise IrreversibleError("Unsupported owner catalog backend.")
        cursor.execute(f"SELECT 1 FROM {table} LIMIT 1")
        if cursor.fetchone() is not None:
            raise IrreversibleError("Cannot drop a nonempty owner catalog.")


def unprotect(apps: Apps, schema_editor: BaseDatabaseSchemaEditor) -> None:
    """Remove triggers only after locking an empty catalog."""
    preserve_owner_history(apps, schema_editor)
    if schema_editor.connection.vendor == "sqlite":
        for op in ("update", "delete", "replace"):
            schema_editor.execute(f"DROP TRIGGER mf_source_owner_deny_{op}")
    elif schema_editor.connection.vendor == "postgresql":
        schema_editor.execute(
            "DROP TRIGGER mf_source_owner_immutable ON data_center_macro_source_owner"
        )
        schema_editor.execute("DROP FUNCTION mf_source_owner_deny()")


class Migration(migrations.Migration):
    atomic = True

    dependencies = [
        ("data_center", "0120_financial_single_owner_policy_stage"),
    ]

    operations = [
        migrations.CreateModel(
            name="MacroFactorSourceOwnerModel",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True, primary_key=True, serialize=False, verbose_name="ID"
                    ),
                ),
                ("source_id", models.CharField(max_length=192)),
                ("source_version", models.CharField(max_length=192)),
                ("registered_at", models.DateTimeField()),
                ("known_at", models.DateTimeField()),
                (
                    "recorded_at",
                    models.DateTimeField(db_default=django.db.models.functions.datetime.Now()),
                ),
                ("valid_until", models.DateTimeField()),
                ("authority_ref", models.CharField(max_length=192)),
                ("authority_sha256", models.CharField(max_length=64)),
                ("content_hash", models.CharField(max_length=64, unique=True)),
                ("payload", models.JSONField()),
            ],
            options={
                "db_table": "data_center_macro_source_owner",
                "base_manager_name": "objects",
                "default_manager_name": "objects",
                "constraints": [
                    models.UniqueConstraint(
                        fields=("source_id", "source_version"), name="mf_source_owner_identity"
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("known_at__lte", models.F("recorded_at")),
                            ("recorded_at__lt", models.F("valid_until")),
                            ("registered_at__lte", models.F("known_at")),
                        ),
                        name="mf_source_owner_window",
                    ),
                    models.CheckConstraint(
                        condition=models.Q(
                            ("authority_ref__regex", "^\\S{1,192}$"),
                            ("authority_sha256__regex", "^[0-9a-f]{64}$"),
                            ("content_hash__regex", "^[0-9a-f]{64}$"),
                            ("source_id__regex", "^\\S{1,192}$"),
                            ("source_version__regex", "^\\S{1,192}$"),
                        ),
                        name="mf_source_owner_format",
                    ),
                ],
                "indexes": [],
            },
        ),
        migrations.RunPython(protect, unprotect),
    ]
