"""Dedicated local PostgreSQL roles. No normal migration or provider I/O."""

import os
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connections, transaction
from django.db.backends.postgresql.base import DatabaseWrapper

from apps.account.infrastructure import account_authority_generation as account
from apps.data_center.application.current_publication_staging import (
    CurrentPublicationStageRawAuditBinding,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavExecutionError,
    nav_database_binding_hash,
)
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.application.research_table_settlement import TableMandate, settle_tables
from apps.data_center.infrastructure.candidate_raw_audit_metadata_resolver import (
    DjangoCandidateRawAuditMetadataResolver,
)
from apps.data_center.infrastructure.fact_and_operational_models import (
    RawAuditModel,
    ValuationFactModel,
)
from apps.data_center.infrastructure.models import PriceBarModel
from apps.data_center.infrastructure.price_bar_repository import PriceBarRepository
from apps.data_center.infrastructure.research_market_read import read_confirmed_research_market
from apps.data_center.infrastructure.research_table_writer import (
    TableSettlementUnconfirmed,
    execute_research_tables,
    reopen_research_tables,
)
from tests.component.account.test_account_authority_generation_postgres import (
    _EXPECTED_TABLES,
    _read_rr_proof,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    TABLES as NAV_READS,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    isolated_nav as isolated_nav,
)
from tests.component.data_center.test_personal_research_nav_writer_postgres import (
    reader_settings as reader_settings,
)
from tests.component.data_center.test_personal_research_quote_postgres import TABLES
from tests.component.data_center.test_personal_research_quote_postgres import quote_db as quote_db
from tests.unit.data_center.test_research_close_tables import sample

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]

FACTS = (PriceBarModel, ValuationFactModel)


def _role(settings, kind):
    conf = deepcopy(settings)
    conf.update(USER=f"close_{kind}_{uuid4().hex}", PASSWORD=uuid4().hex)
    return conf


@pytest.fixture
def tables_db(quote_db):
    q = quote_db
    admin = q.admin
    before = q.db
    assert connections["default"] is before and admin.get_autocommit()
    assert (
        before.settings_dict["HOST"] == "127.0.0.1"
        and before.settings_dict["NAME"] == "evid06_authority_test"
    )
    configs = [_role(before.settings_dict, k) for k in ("stage", "reader", "approval")]
    writer, reader, issuer = [admin.ops.quote_name(x["USER"]) for x in configs]
    sql = Path("docs/deployment/data02-research-tables-postgres.sql").read_text("utf8")
    with admin.schema_editor() as editor:
        for model in FACTS:
            editor.create_model(model)
    db = DatabaseWrapper(configs[0], alias="default")
    approval = DatabaseWrapper(configs[2], alias="table_approval")
    issued = False
    try:
        with transaction.atomic(using=admin.alias), admin.cursor() as c:
            c.execute(sql)
            for role, cfg in zip((writer, reader, issuer), configs, strict=True):
                c.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{cfg['PASSWORD']}'")
                c.execute(f"GRANT USAGE ON SCHEMA research_tables TO {role}")
            c.execute(
                "INSERT INTO research_tables.binding(policy,writer,reader,issuer) VALUES (%s,%s,%s,%s)",
                [q.book.digest, *(x["USER"] for x in configs)],
            )
            c.execute(f"GRANT INSERT ON research_tables.approval TO {issuer}")
            c.execute(
                f"GRANT USAGE ON SCHEMA public,research_quote,research_nav TO {writer},{reader}"
            )
            c.execute(
                f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {writer},{reader}"
            )
            c.execute(
                f"GRANT EXECUTE ON FUNCTION public.account_authority_generation_lock() TO {writer}"
            )
            c.execute(f"GRANT SELECT ON public.account_authority_generation TO {writer}")
            for t in _EXPECTED_TABLES:
                c.execute(f"GRANT SELECT ON public.{admin.ops.quote_name(t)} TO {writer}")
            c.execute(
                f"GRANT SELECT ON ALL TABLES IN SCHEMA research_tables,research_nav TO {writer},{reader}"
            )
            c.execute(
                f"GRANT EXECUTE ON FUNCTION research_tables.lock_scope(),research_tables.apply_tables(uuid,text) TO {writer}"
            )
            for model in dict.fromkeys((*TABLES, *NAV_READS, *FACTS)):
                c.execute(f"GRANT SELECT ON public.{model._meta.db_table} TO {reader},{writer}")
            for model in (*TABLES, RawAuditModel, *FACTS):
                name = model._meta.db_table
                if name == "data_center_quote_snapshot":
                    continue
                c.execute(f"GRANT INSERT ON public.{name} TO {writer}")
                if model._meta.pk.column == "id":
                    c.execute(f"GRANT USAGE ON SEQUENCE public.{name}_id_seq TO {writer}")
                if name in ("audit_system_event", "audit_system_outbox"):
                    c.execute(
                        f"GRANT UPDATE ({model._meta.pk.column}) ON public.{name} TO {writer}"
                    )
        issued = True
        prior = q.run()
        connections["default"] = db
        db.ensure_connection()
        approval.ensure_connection()
        yield Controller(q, db, configs[1], approval, prior)
    finally:
        connections["default"] = before
        db.close()
        approval.close()
        if issued:
            with admin.cursor() as c:
                for role in (writer, reader, issuer):
                    c.execute(f"DROP OWNED BY {role}")
                    c.execute(f"DROP ROLE {role}")
                c.execute("DROP SCHEMA research_tables CASCADE")
        with admin.schema_editor() as editor:
            for t in reversed(FACTS):
                editor.delete_model(t)


class Quotes:
    def __init__(self, q):
        self.q = q

    def reopen(self, operation_id):
        return self.q.reopen(operation_id)

    @contextmanager
    def independent_reader(self):
        saved = connections["default"]
        try:
            with self.q.independent_reader():
                yield
        finally:
            connections["default"] = saved


class Controller:
    def __init__(self, quotes, db, reader, approval, prior):
        self.q = quotes
        self.archived_quotes = Quotes(quotes)
        self.db, self.reader, self.approval = db, reader, approval
        self.prior = prior
        self.fault = ""
        self.reserved = set()
        self.confirmed = []
        self.pids = []
        self.history = quotes.history
        a = quotes.root
        b = replace(a.binding, writer_role=db.settings_dict["USER"])
        self.binding = replace(b, binding_hash=nav_database_binding_hash(b))
        _, self.scope, self.captures, _ = sample(a.scope.session, a.book.pool)
        self.id = str(uuid4())

    def account_fence(self):
        return account.caller_owned_account_authority_generation_fence(self.proof)

    def resolve(self, op, identity):
        assert op == self.id
        self.grant = TableMandate(
            book=self.q.book,
            binding=self.binding,
            history=self.history,
            scope=self.scope,
            actor=self.q.root.actor,
            reader_role=self.reader["USER"],
            issuer_role=self.approval.settings_dict["USER"],
            operation_id=op,
            receipt_id="tables-" + op,
            audit_id="audit-" + op,
            authorization_hash="3" * 64,
            quote_operation_id=self.prior.batch.operation_id,
            account_generation=identity.generation,
            process_id=os.getpid(),
            backend_pid=identity.backend_pid,
            transaction_id=identity.transaction_xid,
            valid_from=self.q.root.valid_from,
            valid_until=self.q.root.valid_until,
        )
        return self.grant

    def authenticate(self, m, obs, captures, writer, quotes):
        return (
            m == self.grant
            and self.prior == quotes
            and m.history == self.history
            and obs.backend_pid == m.backend_pid
            and obs.transaction_xid == m.transaction_id
            and writer is self.q.writer
            and captures == self.captures
            and not (self.fault == "revoked" and self.reserved)
        )

    def reserve(self, m, obs):
        if self.reserved:
            return False
        self.reserved.add(m.operation_id)
        return True

    def release(self, m, obs, s):
        assert self.authenticate(m, obs, self.captures, self.q.writer, self.prior)
        assert self.reserved == {m.operation_id}
        assert self.approval.get_autocommit()
        assert settle_tables(m, self.captures, self.prior, s.evidence, obs.observed_at) == s
        if self.fault == "refuse":
            return False
        with self.approval.cursor() as c:
            c.execute(
                "SELECT current_user,pg_backend_pid(),has_table_privilege('research_tables.approval','UPDATE')"
            )
            role, pid, update = c.fetchone()
            assert pid != m.backend_pid and role == m.issuer_role and not update
            self.pids = [pid, m.backend_pid]
            row = s.replay.rows[-1]
            c.execute(
                """INSERT INTO research_tables.approval
              (operation_id,writer,backend_pid,xid,payload,digest,manifest)
              VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    UUID(m.operation_id),
                    m.binding.writer_role,
                    m.backend_pid,
                    m.transaction_id if self.fault != "xid" else str(int(m.transaction_id) + 1),
                    row.payload,
                    row.digest,
                    s.manifest,
                ),
            )
        return True

    @contextmanager
    def independent_reader(self):
        reader = DatabaseWrapper(deepcopy(self.reader), alias="default")
        saved = connections["default"]
        try:
            connections["default"] = reader
            if self.fault == "lost":
                raise ConnectionError("receipt lost")
            with reader.cursor() as c:
                c.execute("SELECT pg_backend_pid(),current_user")
                pid, role = c.fetchone()
                assert role == self.reader["USER"]
                self.pids.append(pid)
            yield
        finally:
            reader.close()
            connections["default"] = saved

    def confirm(self, m, s, at):
        assert m.valid_from <= at < m.valid_until
        assert replay_nav_ledger(m.book, (*self.history, s.batch)) == s.replay
        assert len(set(self.pids)) == 3
        self.history += (s.batch,)
        self.confirmed.append(m.operation_id)
        self.sealed = m, self.captures, s, self.history
        self.q.sealed = (*self.q.sealed[:3], self.history)
        return True

    def reopen(self, operation_id):
        assert self.confirmed == [operation_id]
        return self.sealed

    def run(self):
        self.proof = _read_rr_proof("default")
        return execute_research_tables(
            operation_id=self.id,
            quote_operation_id=self.prior.batch.operation_id,
            quote_archive=self.archived_quotes,
            captures=self.captures,
            authority=self,
            capture_fence=account.capture_active_account_authority_physical_provider_identity,
            audit_writer=self.q.writer,
        )

    def counts(self):
        with self.q.admin.cursor() as c:
            numbers = []
            for model in FACTS:
                c.execute(f"SELECT count(*) FROM public.{model._meta.db_table}")
                numbers.append(c.fetchone()[0])
        return (*numbers, *self.q.counts())


def test_three_sources_append_once_and_reopen_all_62_charges(tables_db):
    t = tables_db
    settlement = t.run()
    assert len(settlement.batch.charges) == 38
    assert len({a.item_hash for e in t.history for a in e.charges}) == 62
    assert t.counts() == (24, 14, 27, 27, 24, 27, 27, 27, 24, 2, 2, 2)
    assert (
        reopen_research_tables(operation_id=t.id, archive=t, quote_archive=t.archived_quotes)
        == settlement
    )
    assert len(set(t.pids)) == 4 and t.confirmed == [t.id] and t.reserved == {t.id}

    # Generic daily processing has a different original, no approved fund_daily authority.
    codes = tuple(row.code for row in settlement.decoded.bars)
    with t.independent_reader():
        generic = PriceBarRepository().list_current_publication_candidates(codes)
    assert len(generic) == 24 and all(x.raw_payload_scope == "" for x in generic)
    read = read_confirmed_research_market(
        operation_id=t.id, archive=t, quote_archive=t.archived_quotes
    )
    assert (read.day, read.quote_operation_id, read.table_operation_id) == (
        t.scope.session,
        t.prior.batch.operation_id,
        t.id,
    )
    assert read.journal_head == settlement.replay.rows[-1].digest
    assert read.must_not_use_for_decision is True
    assert tuple(v.asset_code for v in read.rows) == codes
    assert len({r.reference.fact_pk for r in (v.bar for v in read.rows)}) == 24
    assert sum(row.valuation is not None for row in read.rows) == 14
    by_origin = [0, 0, 0]
    for member in read.rows:
        assert member.bar.reference.raw_payload_scope == "batch_response_body"
        assert member.quote.reference.raw_payload_scope == "record_response_body"
        assert member.quote.audit in t.prior.staged.audits
        code = member.asset_code
        slot = 0 if member.valuation is not None else 1
        bar = member.bar
        by_origin[slot] += 1
        assert bar.reference.source_record_id.startswith(
            "tushare:daily:" if not slot else "tushare:fund_daily:"
        )
        assert bar.audit == settlement.evidence[slot].audit
        assert bar.reference.raw_payload_hash == t.scope.receipts[slot].body_sha256
        assert bar.reference.source_record_id == next(
            x.source_record_id for x in settlement.decoded.bars if x.code == code
        )
        if member.valuation:
            by_origin[2] += 1
            assert member.valuation.audit == settlement.evidence[2].audit
            assert member.valuation.reference.raw_payload_scope == "batch_response_body"
    assert by_origin == [14, 10, 14]
    # A group activation requires an unambiguous ingestion/source pair per original.
    with t.independent_reader():
        resolver = DjangoCandidateRawAuditMetadataResolver()
        for dataset, facts, returned, count in (
            ("equity.quote.snapshot", [x.quote for x in read.rows], read.quote_audits, 24),
            ("equity.price.bar", [x.bar for x in read.rows], read.price_audits, 2),
            (
                "equity.valuation.fact",
                [x.valuation for x in read.rows if x.valuation],
                read.valuation_audits,
                1,
            ),
        ):
            bindings = tuple(
                dict.fromkeys(
                    CurrentPublicationStageRawAuditBinding(f.audit, f.reference.source)
                    for f in facts
                )
            )
            assert set(returned) == set(bindings) and len(returned) == len(bindings)
            resolved = resolver.resolve(bindings, dataset_key=dataset)
            assert len(resolved) == count
            pairs = {
                (ref.ingested_run_id, binding.expected_source_type)
                for binding, ref in zip(bindings, resolved, strict=True)
            }
            assert len(pairs) == count
            assert len({ref.run_id for ref in resolved}) == count
    assert t.confirmed == [t.id] and t.counts() == (24, 14, 27, 27, 24, 27, 27, 27, 24, 2, 2, 2)
    t.id = str(uuid4())
    with pytest.raises(NavExecutionError, match="already charged"):
        t.run()
    assert len(t.reserved) == 1 and t.counts() == (24, 14, 27, 27, 24, 27, 27, 27, 24, 2, 2, 2)


@pytest.mark.parametrize("fault", ["revoked", "refuse", "xid", "lost"])
def test_all_or_preserve_reservation(tables_db, fault):
    t = tables_db
    t.fault = fault
    with pytest.raises(TableSettlementUnconfirmed) as stopped:
        t.run()
    cause = stopped.value.__cause__
    if fault == "xid":
        assert isinstance(cause, DatabaseError)
        assert getattr(cause.__cause__, "sqlstate", None) == "P0002"
    elif fault == "lost":
        assert isinstance(cause, ConnectionError) and str(cause) == "receipt lost"
    else:
        assert isinstance(cause, NavExecutionError)
        assert str(cause) == (
            "closing authority differs" if fault == "revoked" else "table approval unavailable"
        )
    assert not t.confirmed and t.reserved == {t.id}
    assert t.counts() == (
        (24, 14, 27, 27, 24, 27, 27, 27, 24, 2, 2, 2)
        if fault == "lost"
        else (0, 0, 24, 24, 24, 24, 24, 24, 24, 1, 1, 1)
    )


def test_originals_required_and_standalone_inserts_never_commit(tables_db):
    t = tables_db
    t.q.sealed = (*t.q.sealed[:3], ())
    with pytest.raises(NavExecutionError, match="prefix"):
        t.run()
    assert not t.reserved
    with pytest.raises(DatabaseError, match="unsettled"):
        with transaction.atomic(), t.db.cursor() as c:
            c.execute("""INSERT INTO public.data_center_sync_execution_identity
                    (run_id,ingested_run_id,batch_id,dataset_key,provider_name,identity_hash)
                    SELECT gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),
                    dataset_key,provider_name,repeat('e',64)
                    FROM public.data_center_sync_execution_identity LIMIT 1""")
    with pytest.raises(DatabaseError), transaction.atomic(), t.db.cursor() as c:
        c.execute("UPDATE public.data_center_quote_snapshot SET asset_code='not-allowed'")
    assert t.counts() == (0, 0, 24, 24, 24, 24, 24, 24, 24, 1, 1, 1)
