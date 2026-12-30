"""Isolated PostgreSQL only. The grant, close data and independent service are synthetic."""

import os
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connections, transaction
from django.db.backends.postgresql.base import DatabaseWrapper

from apps.account.infrastructure import account_authority_generation as account
from apps.audit.application.data_fetch_audit import AppendDataFetchAuditObservationUseCase
from apps.audit.domain.system_audit_event import AuditScopeRef
from apps.audit.infrastructure.system_audit_event_outbox_coordinator import (
    DjangoSystemAuditEventOutboxCoordinator,
)
from apps.audit.infrastructure.system_audit_models import SystemAuditEventModel
from apps.audit.infrastructure.system_audit_outbox_models import SystemAuditOutboxModel
from apps.data_center.application.personal_research_nav_execution import (
    NavDatabaseIdentity,
    NavExecutionError,
    nav_database_binding_hash,
)
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.application.personal_research_quote import quote_settlement
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.infrastructure.fact_and_operational_models import (
    RawAuditModel,
    RawPayloadModel,
    SyncExecutionIdentityModel,
)
from apps.data_center.infrastructure.personal_research_quote_writer import (
    QuoteSettlementUnconfirmed,
    execute_research_quotes,
    reopen_research_quotes,
)
from apps.data_center.infrastructure.quote_snapshot_models import QuoteSnapshotModel
from tests.component.account.test_account_authority_generation_postgres import (
    _EXPECTED_TABLES,
    _read_rr_proof,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    isolated_nav as isolated_nav,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    reader_settings as reader_settings,
)
from tests.unit.data_center.test_personal_research_quote import plan
from tests.unit.test_review_personal_quote import _ROW, _capture

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]

TABLES = (
    SyncExecutionIdentityModel,
    RawPayloadModel,
    QuoteSnapshotModel,
    SystemAuditEventModel,
    SystemAuditOutboxModel,
)


@pytest.fixture
def quote_db(isolated_nav, reader_settings):
    admin, db, original = isolated_nav
    assert admin.get_autocommit() and db.settings_dict["HOST"] == "127.0.0.1"
    role = admin.ops.quote_name(db.settings_dict["USER"])
    reader = admin.ops.quote_name(reader_settings["USER"])
    book = replace(plan()[0].book, pointer_id=original.pointer_id)
    assert original.publication_key == book.publication_key
    sql = Path("docs/deployment/data02-research-quote-postgres.sql").read_text(encoding="utf8")
    with admin.schema_editor() as editor:
        for t in TABLES:
            editor.create_model(t)
    try:
        with transaction.atomic(using=admin.alias), admin.cursor() as c:
            c.execute(
                f"REVOKE EXECUTE ON FUNCTION research_nav.apply_change(uuid,text),research_nav.lock_scope() FROM {role}"
            )
            for name in _EXPECTED_TABLES:
                c.execute(
                    f"REVOKE INSERT,UPDATE,DELETE ON public.{admin.ops.quote_name(name)} FROM {role}"
                )
            c.execute(
                "UPDATE research_nav.scope SET policy=%s,writer=%s",
                (book.digest, "unavailable_nav_writer"),
            )
            c.execute(sql)
            c.execute(
                "INSERT INTO research_quote.binding(policy,writer,reader) VALUES (%s,%s,%s)",
                [book.digest, db.settings_dict["USER"], reader_settings["USER"]],
            )
            c.execute(f"GRANT USAGE ON SCHEMA research_quote TO {role},{reader}")
            c.execute(f"GRANT SELECT ON ALL TABLES IN SCHEMA research_quote TO {role},{reader}")
            c.execute(
                f"GRANT EXECUTE ON FUNCTION research_quote.lock_scope(),research_quote.apply_quotes(uuid,text) TO {role}"
            )
            for model in (*TABLES, RawAuditModel):
                name = model._meta.db_table
                c.execute(f"GRANT SELECT ON public.{name} TO {reader}")
                c.execute(f"GRANT SELECT,INSERT ON public.{name} TO {role}")
                field = model._meta.pk.column
                if field == "id":
                    c.execute(f"GRANT USAGE ON SEQUENCE public.{name}_id_seq TO {role}")
            for model in (QuoteSnapshotModel, SystemAuditEventModel, SystemAuditOutboxModel):
                c.execute(
                    f"GRANT UPDATE ({model._meta.pk.column}) ON public.{model._meta.db_table} TO {role}"
                )
        yield Controller(admin, db, book, reader_settings)
    finally:
        with admin.cursor() as c:
            c.execute("DROP SCHEMA IF EXISTS research_quote CASCADE")
        with admin.schema_editor() as editor:
            for model in reversed(TABLES):
                editor.delete_model(model)


class Controller:
    """Disposable fixture issuing independent permission from a different PID."""

    def __init__(self, admin, db, book, reader):
        self.admin, self.db, self.book, self.reader = admin, db, book, reader
        self.reserved = set()
        self.confirmed = []
        self.mode = "ok"
        self.history = ()
        self.writer = AppendDataFetchAuditObservationUseCase(
            DjangoSystemAuditEventOutboxCoordinator(), self
        )
        with db.cursor() as c:
            c.execute("""SELECT ctl.system_identifier::text,d.oid::bigint,d.datname,current_user,
                         clock_timestamp() FROM pg_control_system() ctl CROSS JOIN pg_database d
                          WHERE d.datname=current_database()""")
            sysid, oid, name, role, now = c.fetchone()
        day = cn_market_date_from_observation(now)
        close = cn_market_session_close_utc(day)
        if now < close + timedelta(minutes=1):
            pytest.skip("Requires an actual PostgreSQL Shanghai post-close clock")
        m, _ = plan()
        b = replace(
            m.binding, target=NavDatabaseIdentity("local", sysid, oid, name), writer_role=role
        )
        binding = replace(b, binding_hash=nav_database_binding_hash(b))
        captures = []
        receipts = []
        for i, r in enumerate(m.scope.receipts):
            at = close + timedelta(seconds=i + 2)
            cap = _capture(
                {**_ROW, "f12": r.asset_code[:6], "f13": i % 2, "f124": int(at.timestamp())}
            )
            cap = replace(cap, response_completed_at=at)
            receipts.append(
                replace(
                    r,
                    session=day,
                    requested_at=at - timedelta(seconds=1),
                    completed_at=at,
                    body_sha256=cap.body_sha256,
                    audits=(replace(r.audits[0], created_at=at),),
                )
            )
            captures.append(cap)
        self.captures = tuple(captures)
        self.root = replace(
            m,
            binding=binding,
            book=book,
            process_id=os.getpid(),
            reader_role=reader["USER"],
            valid_from=now,
            valid_until=now + timedelta(minutes=10),
            scope=replace(m.scope, session=day, receipts=tuple(receipts)),
        )

    def get_scope(self, *, as_of):
        assert self.root.valid_from <= as_of < self.root.valid_until
        return AuditScopeRef(self.book.tenant_id, self.book.owner_id)

    def account_fence(self):
        return account.caller_owned_account_authority_generation_fence(self.proof)

    def resolve(self, op, identity):
        assert op == self.root.operation_id
        self.grant = replace(
            self.root,
            history=self.history,
            backend_pid=identity.backend_pid,
            transaction_id=identity.transaction_xid,
            account_generation=identity.generation,
        )
        return self.grant

    def authenticate(self, m, obs, captures, writer):
        return (
            m == self.grant
            and m.history == self.history
            and writer is self.writer
            and obs.backend_pid == m.backend_pid
            and obs.transaction_xid == m.transaction_id
            and obs.role == m.binding.writer_role
            and captures == self.captures
        )

    def reserve(self, m, obs):
        if m.operation_id in self.reserved:
            return False
        self.reserved.add(m.operation_id)
        return True

    def release(self, m, obs, settlement):
        assert self.authenticate(m, obs, self.captures, self.writer)
        assert m.operation_id in self.reserved
        assert self.admin.get_autocommit() and self.admin.connection is not self.db.connection
        assembled = quote_settlement(
            self.grant, self.captures, settlement.staged, settlement.events, obs.observed_at
        )
        assert assembled == settlement
        row = assembled.replay.rows[-1]
        with self.admin.cursor() as c:
            c.execute(
                "SELECT pg_backend_pid(),(SELECT count(*) FROM public.data_center_quote_snapshot)"
            )
            pid, n = c.fetchone()
            assert pid != m.backend_pid and n == 0
            if self.mode == "refuse":
                return False
            xid = m.transaction_id if self.mode != "xid" else str(int(m.transaction_id) + 1)
            c.execute(
                """INSERT INTO research_quote.approval
                        (operation_id,writer,backend_pid,xid,payload,digest,manifest)
                         VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    UUID(m.operation_id),
                    obs.role,
                    m.backend_pid,
                    xid,
                    row.payload,
                    row.digest,
                    assembled.manifest,
                ),
            )
        return True

    @contextmanager
    def independent_reader(self):
        db = DatabaseWrapper(deepcopy(self.reader), alias="default")
        try:
            connections["default"] = db
            if self.mode == "missing":
                with self.admin.cursor() as c:
                    c.execute(
                        "DELETE FROM public.audit_system_outbox WHERE outbox_id=(SELECT outbox_id FROM public.audit_system_outbox LIMIT 1)"
                    )
            yield
        finally:
            db.close()
            connections["default"] = self.db

    def confirm(self, m, s, at):
        assert self.root.valid_from <= at < self.root.valid_until
        assert replay_nav_ledger(self.book, (*self.history, s.batch)) == s.replay
        self.confirmed.append(m.operation_id)
        self.history += (s.batch,)
        self.sealed = (m, self.captures, s, self.history)
        return True

    def reopen(self, operation_id):
        assert self.confirmed == [operation_id]
        return self.sealed

    def run(self):
        self.proof = _read_rr_proof("default")
        return execute_research_quotes(
            operation_id=self.root.operation_id,
            authority=self,
            capture_fence=account.capture_active_account_authority_physical_provider_identity,
            audit_writer=self.writer,
            captures=self.captures,
        )

    def counts(self):
        with self.admin.cursor() as c:
            result = []
            for table in (
                *(x._meta.db_table for x in (*TABLES, RawAuditModel)),
                "research_quote.staged",
                "research_nav.journal",
                "research_nav.audit",
                "research_nav.outbox",
            ):
                c.execute(f"SELECT count(*) FROM {table}")
                result.append(c.fetchone()[0])
            c.execute("SELECT publication_id FROM public.data_center_canonical_publication_pointer")
            assert c.fetchall() == [(None,)]
            return result


def test_cold_reader_observes_exact_quote_budget_and_no_publication(quote_db):
    t = quote_db
    commit = t.run()
    assert t.confirmed == [t.root.operation_id]
    assert len(commit.batch.charges) == len(set(commit.batch.charges)) == 24
    assert t.counts() == [24, 24, 24, 24, 24, 24, 24, 1, 1, 1]
    assert len({i.ingested_run_id for i in commit.staged.identities}) == 24
    assert all(
        a.ingested_run_id == i.ingested_run_id == fact.ingested_run_id
        and a.run_id == i.run_id == p.run_id
        for i, fact, p, a in zip(
            commit.staged.identities,
            commit.staged.quotes,
            commit.staged.payloads,
            commit.staged.audits,
            strict=True,
        )
    )
    assert reopen_research_quotes(operation_id=t.root.operation_id, archive=t) == commit
    assert t.confirmed == [t.root.operation_id] and t.reserved == {t.root.operation_id}
    assert t.counts() == [24, 24, 24, 24, 24, 24, 24, 1, 1, 1]
    t.root = replace(t.root, operation_id=str(uuid4()), receipt_id="next", audit_id="later")
    with pytest.raises(NavExecutionError, match="budget"):
        t.run()
    assert len(t.reserved) == 1
    t.sealed = (*t.sealed[:3], ())
    with pytest.raises(NavExecutionError, match="prefix"):
        reopen_research_quotes(operation_id=commit.batch.operation_id, archive=t)


@pytest.mark.parametrize("fault", ["refuse", "xid", "missing"])
def test_native_only_exact_approved_batch_can_be_confirmed(quote_db, fault):
    t = quote_db
    t.mode = fault
    with pytest.raises(QuoteSettlementUnconfirmed):
        t.run()
    assert not t.confirmed and t.reserved == {t.root.operation_id}
    if fault == "missing":
        assert t.counts() == [24, 24, 24, 24, 23, 24, 24, 1, 1, 1]
    else:
        assert t.counts() == [0] * 10


@pytest.mark.parametrize("distinct", [True, False])
def test_native_grants_do_not_allow_an_unmetered_batch(quote_db, distinct):
    t = quote_db
    expected = "unsettled" if distinct else "invalid quote group"
    with pytest.raises(DatabaseError, match=expected):
        with transaction.atomic(), t.db.cursor() as c:
            c.execute(
                """INSERT INTO public.data_center_quote_snapshot
                (asset_code,snapshot_at,fetched_at,current_price,source,extra,
                 contract_version,schema_version,source_record_id,raw_payload_hash,
                 quality_status,revision_number,ingested_run_id)
                SELECT n::text,now(),now(),1,'test','{}','v','v',n::text,'x','accepted',1,
                        CASE WHEN %s THEN gen_random_uuid() ELSE %s::uuid END
                FROM generate_series(1,24) AS n""",
                [distinct, uuid4()],
            )
    assert t.counts() == [0] * 10


def test_dedicated_writer_cannot_keep_orphan_identity_or_relabel_outbox(quote_db):
    t = quote_db
    with pytest.raises(DatabaseError, match="unsettled"):
        with transaction.atomic(), t.db.cursor() as c:
            c.execute(
                """INSERT INTO public.data_center_sync_execution_identity
                (identity_hash, run_id, ingested_run_id, batch_id, dataset_key, provider_name)
                VALUES (%s,%s,%s,%s,%s,%s)""",
                ["a" * 64, uuid4(), uuid4(), uuid4(), "equity.quote.snapshot", "test"],
            )
    assert t.counts() == [0] * 10
    with pytest.raises(DatabaseError, match="immutable"):
        with transaction.atomic(), t.db.cursor() as c:
            c.execute("UPDATE public.audit_system_outbox SET outbox_id=gen_random_uuid()")
