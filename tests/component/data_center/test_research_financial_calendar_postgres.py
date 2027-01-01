"""Real, disposable EVID-06 PostgreSQL roles. No calendar or financial approvals."""

from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from django.db import DatabaseError, connections, transaction
from django.db.backends.postgresql.base import DatabaseWrapper

from apps.data_center.application.calendar_catalog_bootstrap import CALENDAR_DATASET_KEY
from apps.data_center.application.formal_exchange_calendar_publication import (
    CalendarFormalPublicationApplicationError,
    ReadCurrentExchangeCalendarPublicationQuery,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavDatabaseIdentity,
    nav_database_binding_hash,
)
from apps.data_center.application.publication_activation import PublicationActivationError
from apps.data_center.calendar_publication_operations_composition import (
    read_current_exchange_calendar_at,
    read_current_exchange_calendar_reference,
)
from apps.data_center.infrastructure.fact_and_operational_models import (
    ExchangeCalendarSnapshotFactModel,
    RawPayloadModel,
)
from apps.data_center.infrastructure.financial_fact_models import FinancialFactModel
from apps.data_center.infrastructure.formal_exchange_calendar_publication_support import (
    _PUBLICATION_MODELS,
)
from apps.data_center.infrastructure.personal_research_nav_store import require_restricted_nav_role
from apps.data_center.infrastructure.personal_research_nav_writer import _reader_snapshot
from apps.data_center.infrastructure.publication_activation_repository import (
    _require_publisher_locks,
)
from apps.data_center.infrastructure.publication_rollback_models import CoverageSnapshotModel
from apps.data_center.infrastructure.research_financial_calendar import research_calendar
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    isolated_nav as isolated_nav,
)
from tests.component.data_center.test_research_close_tables_postgres import _role
from tests.unit.data_center.test_personal_research_nav_execution import fixture

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]
_EXTRA = (
    RawPayloadModel,
    ExchangeCalendarSnapshotFactModel,
    CoverageSnapshotModel,
    FinancialFactModel,
)
_EVIDENCE = ("public.data_center_raw_audit", "public.data_center_dataset_publication_policy")
_TABLES = ",".join(f"public.{model._meta.db_table}" for model in _PUBLICATION_MODELS)


@pytest.fixture
def calendar_roles(isolated_nav):
    admin, before, book = isolated_nav
    assert admin.pg_version // 10000 == 16
    configs = [_role(before.settings_dict, k) for k in ("writer", "publisher", "reader", "issuer")]
    configs[2]["OPTIONS"] = {
        **configs[2].get("OPTIONS", {}),
        "options": "-c default_transaction_read_only=on -c statement_timeout=5000",
    }
    roles = [admin.ops.quote_name(x["USER"]) for x in configs]
    holders = ",".join(roles[:3])
    dbs = [DatabaseWrapper(x, alias="default") for x in configs]
    directory = Path("docs/deployment")
    with admin.schema_editor() as editor:
        for model in _EXTRA:
            editor.create_model(model)
    installed = False
    try:
        with transaction.atomic(using=admin.alias), admin.cursor() as c:
            for suffix in ("financial", "financial-import"):
                c.execute((directory / f"data02-research-{suffix}-postgres.sql").read_text("utf8"))
            for role, cfg in zip(roles, configs, strict=True):
                c.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{cfg['PASSWORD']}'")
                c.execute(f"GRANT USAGE ON SCHEMA public,research_nav,research_financial TO {role}")
            c.execute(
                "INSERT INTO research_financial.binding(policy,writer,publisher,reader,issuer) VALUES (%s,%s,%s,%s,%s)",
                [book.digest, *(cfg["USER"] for cfg in configs)],
            )
            c.execute(f"GRANT SELECT ON {_TABLES} TO {holders}")
            c.execute(f"GRANT SELECT ON public.data_center_raw_audit TO {roles[1]}")
            c.execute(f"GRANT EXECUTE ON FUNCTION research_financial.lock_calendar() TO {holders}")
            c.execute(f"GRANT EXECUTE ON FUNCTION research_financial.lock_import() TO {roles[0]}")
            c.execute(
                f"GRANT EXECUTE ON FUNCTION research_nav.lock_financial_scope() TO {roles[1]}"
            )
            c.execute(f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {roles[2]}")
        installed = True
        yield admin, dbs, book
    finally:
        connections["default"] = before
        for db in dbs:
            db.close()
        if installed:
            with transaction.atomic(using=admin.alias), admin.cursor() as c:
                c.execute("DROP SCHEMA research_financial CASCADE")
                c.execute("DROP FUNCTION research_nav.lock_financial_scope()")
                for role in roles:
                    c.execute(f"DROP OWNED BY {role}")
                    c.execute(f"DROP ROLE {role}")
        with admin.schema_editor() as editor:
            for model in reversed(_EXTRA):
                editor.delete_model(model)


def _state(exc):
    driver = exc.value.__cause__
    return getattr(driver, "sqlstate", None) or driver.pgcode


def _mode(db):
    with db.cursor() as c:
        c.execute(
            "SELECT current_setting('transaction_isolation'), current_setting('transaction_read_only')"
        )
        return c.fetchone()


def test_q3_calendar_locks_and_independent_reader(calendar_roles):
    admin, dbs, book = calendar_roles
    writer, publisher, reader, issuer = dbs
    with admin.cursor() as c:
        c.execute(
            "SELECT system_identifier::text, oid::bigint, datname FROM pg_control_system() CROSS JOIN pg_database WHERE datname=current_database()"
        )
        target = NavDatabaseIdentity("ephemeral", *c.fetchone())
    binding = replace(
        fixture()[2], target=target, writer_role=publisher.settings_dict["USER"], pool=book.pool
    )
    read = SimpleNamespace(
        binding=replace(binding, binding_hash=nav_database_binding_hash(binding)),
        reader_role=reader.settings_dict["USER"],
    )
    pids = []
    for db in (writer, publisher, reader):
        connections["default"] = db
        with pytest.raises(DatabaseError) as denied, transaction.atomic(), db.cursor() as c:
            c.execute("SELECT 1 FROM public.data_center_canonical_publication_pointer FOR UPDATE")
        assert _state(denied) == ("25006" if db is reader else "42501")
        if db is reader:
            with _reader_snapshot(read, pids[1], publisher):
                assert _mode(reader) == ("repeatable read", "on")
        with transaction.atomic(), db.cursor() as c:
            assert _mode(db) == ("read committed", "on" if db is reader else "off")
            require_restricted_nav_role()
            c.execute(
                """SELECT count(*)=8 AND bool_and(
                      has_table_privilege(rel, 'SELECT')
                      AND NOT has_table_privilege(rel, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                      AND NOT has_any_column_privilege(rel, 'INSERT,UPDATE'))
                   FROM unnest(%s::text[]) AS tables(rel)""",
                [_TABLES.split(",")],
            )
            assert c.fetchone() == (True,)
            if db is not reader:
                c.execute(
                    "SELECT research_financial.lock_import()"
                    if db is writer
                    else "SELECT research_nav.lock_financial_scope()"
                )
                assert c.fetchone() == (book.digest,)
            c.execute("SELECT pg_backend_pid(),clock_timestamp()")
            pid, cutoff = c.fetchone()
            pids.append(pid)
            # No pointer was published. Reach its real missing-data refusal, never fabricate one.
            query = ReadCurrentExchangeCalendarPublicationQuery(CALENDAR_DATASET_KEY, "SSE", cutoff)
            with (
                research_calendar(book.digest, db.settings_dict["USER"]),
                pytest.raises(CalendarFormalPublicationApplicationError) as absent,
            ):
                read_current_exchange_calendar_reference(query)
            assert absent.value.code == "CALENDAR_CURRENT_PUBLICATION_MISSING"
            if db is writer:
                with (
                    pytest.raises(DatabaseError) as busy,
                    transaction.atomic(using=admin.alias),
                    admin.cursor() as other,
                ):
                    other.execute(
                        "LOCK TABLE public.data_center_canonical_publication_pointer IN ROW SHARE MODE NOWAIT"
                    )
                assert _state(busy) == "55P03"
            if db is publisher:
                _require_publisher_locks(binding.writer_role)
                for table in _EVIDENCE:
                    c.execute(
                        """SELECT has_table_privilege(%s, 'SELECT')
                                  AND NOT has_table_privilege(%s, 'INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                                  AND NOT has_any_column_privilege(%s, 'INSERT,UPDATE')""",
                        [table] * 3,
                    )
                    assert c.fetchone() == (True,)
                    with (
                        pytest.raises(DatabaseError) as blocked,
                        transaction.atomic(using=admin.alias),
                        admin.cursor() as other,
                    ):
                        other.execute(f"LOCK TABLE {table} IN ROW SHARE MODE NOWAIT")
                    assert _state(blocked) == "55P03"
                transaction.set_rollback(True)
        with transaction.atomic(using=admin.alias), admin.cursor() as other:
            other.execute(
                f"LOCK TABLE {_TABLES},public.data_center_raw_audit IN ROW EXCLUSIVE MODE NOWAIT"
            )
        if db is publisher:
            with (
                transaction.atomic(),
                pytest.raises(PublicationActivationError, match="publisher locks"),
            ):
                _require_publisher_locks(binding.writer_role)
    assert len(set(pids)) == 3
    with (
        research_calendar(book.digest, read.reader_role),
        pytest.raises(CalendarFormalPublicationApplicationError) as absent,
    ):
        read_current_exchange_calendar_at(query)
    assert absent.value.code == "CALENDAR_CURRENT_PUBLICATION_MISSING"
    with _reader_snapshot(read, pids[1], publisher):
        assert _mode(reader) == ("repeatable read", "on")
    connections["default"] = issuer
    with pytest.raises(DatabaseError) as denied, transaction.atomic(), issuer.cursor() as c:
        c.execute("SELECT research_financial.lock_calendar()")
    assert _state(denied) == "42501"
