"""Disposable PostgreSQL only. No migrations, managed process or supplier."""

import json
import os
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import DatabaseError, connections, transaction
from django.db.backends.postgresql.base import DatabaseWrapper

from apps.account.infrastructure import account_authority_generation as account
from apps.data_center.application.personal_research_nav_execution import (
    NavDatabaseIdentity,
    NavExecutionAction,
    NavExecutionError,
    NavExecutionRequest,
    NavMeterKey,
    NavPublicationMember,
    nav_database_binding_hash,
    nav_execution_lease_hash,
    nav_execution_request_hash,
    nav_publication_members_hash,
)
from apps.data_center.application.personal_research_nav_group import (
    NavGroupError,
    NavSourceBatch,
    validate_personal_research_nav_group,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    SharedBatch,
    SharedCharge,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavIngestionAudit,
    NavIngestionReplay,
    NavOriginals,
)
from apps.data_center.application.publication_utils import (
    publication_member_from_reference,
    publication_member_manifest_hash,
)
from apps.data_center.domain.entities import raw_audit_content_hash
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)
from apps.data_center.infrastructure.catalog_models import (
    DatasetContractModel,
    DatasetPublicationPolicyModel,
)
from apps.data_center.infrastructure.fund_nav_repository import FundNavRepository
from apps.data_center.infrastructure.models import FundNavFactModel, RawAuditModel
from apps.data_center.infrastructure.personal_research_nav_reconciliation import (
    NavReservation,
    NavResolution,
    NavWitness,
    reconcile_research_nav,
)
from apps.data_center.infrastructure.personal_research_nav_writer import (
    NavMandate,
    NavSettlementUnconfirmed,
    execute_research_nav,
)
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from apps.data_center.infrastructure.publication_fact_evidence import (
    publication_fact_reference_for_dataset,
)
from apps.data_center.infrastructure.publication_rollback_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    PublicationMemberModel,
)
from core.exceptions import DataValidationError
from tests.component.account.test_account_authority_generation_postgres import _read_rr_proof
from tests.unit.data_center.test_personal_research_nav_execution import fixture, pool_for
from tests.unit.data_center.test_personal_research_nav_group import SyntheticTrust
from tests.unit.data_center.test_personal_research_nav_group import fixture as group_fixture
from tests.unit.data_center.test_personal_research_nav_ledger import BOOK
from tests.unit.data_center.test_personal_research_nav_originals import IngestArchive
from tests.unit.test_review_personal_etf_close import _calendar

pytest_plugins = ["tests.component.account.test_account_authority_generation_postgres"]
TABLES = (
    FundNavFactModel,
    RawAuditModel,
    DatasetContractModel,
    DatasetPublicationPolicyModel,
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    PublicationMemberModel,
)


@pytest.fixture
def isolated_nav(generation_alias, runtime_alias, request):
    admin = connections[generation_alias]
    settings = deepcopy(connections[runtime_alias].settings_dict)
    assert settings["HOST"] == "127.0.0.1" and settings["NAME"] == "evid06_authority_test"
    assert settings["USER"].startswith("acct_auth_runtime_")
    role = admin.ops.quote_name(settings["USER"])
    db = DatabaseWrapper(settings, alias="default")
    before = connections["default"]
    book = replace(BOOK, pointer_id=uuid4())
    if getattr(request, "param", None) == "daily_l1":
        frozen, *_ = group_fixture(date(2026, 12, 21), previous_open=date(2026, 12, 18))
        book = replace(book, pool=pool_for(frozen))
    sql = Path("docs/deployment/data02-research-nav-postgres.sql").read_text("utf8")
    with admin.schema_editor() as editor:
        for model in TABLES:
            editor.create_model(model)
    try:
        CanonicalPublicationPointerModel.objects.using(generation_alias).create(
            dataset_key="fund.nav", publication_key=book.publication_key, pointer_id=book.pointer_id
        )
        with transaction.atomic(using=generation_alias), admin.cursor() as cur:
            cur.execute(sql)
            cur.execute(
                "INSERT INTO research_nav.scope (policy,pointer_id,publication_key,writer) VALUES (%s,%s,%s,%s)",
                (book.digest, book.pointer_id, book.publication_key, settings["USER"]),
            )
            cur.execute(f"GRANT USAGE ON SCHEMA research_nav TO {role}")
            cur.execute(
                f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system(), research_nav.lock_scope(), research_nav.apply_change(uuid,text) TO {role}"
            )
            cur.execute(
                f"GRANT SELECT ON research_nav.scope, research_nav.journal, research_nav.audit, research_nav.outbox TO {role}"
            )
            for model in TABLES:
                cur.execute(f"GRANT SELECT ON public.{model._meta.db_table} TO {role}")
        connections["default"] = db
        db.ensure_connection()
        yield admin, db, book
    finally:
        db.close()
        connections["default"] = before
        with admin.cursor() as cur:
            cur.execute("DROP SCHEMA IF EXISTS research_nav CASCADE")
        with admin.schema_editor() as editor:
            for model in reversed(TABLES):
                editor.delete_model(model)


def test_no_direct_publication_or_unapproved_transition(isolated_nav):
    admin, db, book = isolated_nav
    with transaction.atomic(), db.cursor() as cur:
        cur.execute("SELECT research_nav.lock_scope()")
        assert cur.fetchone() == (book.digest,)
    for query in (
        "DELETE FROM research_nav.journal",
        "DELETE FROM research_nav.approval",
        "UPDATE public.data_center_canonical_publication_pointer SET activation_id='bad'",
        "SELECT research_nav.apply_change(gen_random_uuid(),'bad')",
    ):
        with pytest.raises(DatabaseError), transaction.atomic(), db.cursor() as cur:
            cur.execute(query)
    with admin.cursor() as cur:
        cur.execute("SELECT count(*) FROM research_nav.journal")
        assert cur.fetchone() == (0,)


@pytest.fixture
def reader_settings(isolated_nav):
    admin, db, _ = isolated_nav
    conf = deepcopy(db.settings_dict)
    conf.update(USER=f"nav_reader_{uuid4().hex}", PASSWORD=uuid4().hex)
    role = admin.ops.quote_name(conf["USER"])
    with transaction.atomic(using=admin.alias), admin.cursor() as cur:
        cur.execute(f"CREATE ROLE {role} LOGIN PASSWORD '{conf['PASSWORD']}'")
        cur.execute(f"GRANT USAGE ON SCHEMA public,research_nav TO {role}")
        cur.execute(f"GRANT EXECUTE ON FUNCTION pg_catalog.pg_control_system() TO {role}")
        cur.execute(
            f"GRANT SELECT ON research_nav.approval,research_nav.scope,research_nav.journal,research_nav.audit,research_nav.outbox TO {role}"
        )
        for model in TABLES:
            cur.execute(f"GRANT SELECT ON public.{model._meta.db_table} TO {role}")
    try:
        yield conf
    finally:
        with admin.cursor() as cur:
            cur.execute(f"DROP OWNED BY {role}")
            cur.execute(f"DROP ROLE {role}")


class _DailyEvidence:
    """The test authority attests the fixture calendar and its independent public rows."""

    def reopen_nav_calendar(self, frozen, exchange, cutoff):
        return _calendar(
            day=frozen.nav_date,
            exchange=exchange,
            previous_open=frozen.l1_previous_open[0],
            cutoff=cutoff,
        )

    def verify_latest_public_nav(self, batch, primary, link, row):
        return (
            batch.scope == self.scope
            and link in batch.availability
            and primary in batch.primaries
            and link.primary_request_id == primary.request_id
            and link.availability_evidence_id == row.evidence_id
        )


class _DailyArchive(_DailyEvidence, IngestArchive):
    pass


class _DailyTrust(_DailyEvidence, SyntheticTrust):
    pass


class SyntheticController:
    """Test-only approvals. All persisted facts and reads use native PostgreSQL."""

    def __init__(self, triplet, reader, *, mismatch=None):
        self.admin, self.db, self.book = triplet
        self.reader = reader
        self.history = ()
        self.external = None
        self.seen = set()
        self.pending = None
        self.lock_checked = False
        self.unknown = False
        self.read_count = 0
        self.mode = "normal"
        _, _, b, c, _, self.lease, _, _, self.meter, _, _ = fixture()
        with self.db.cursor() as cur:
            cur.execute(
                """SELECT ctl.system_identifier::text,d.oid::bigint,d.datname,current_user,clock_timestamp()
                 FROM pg_control_system() ctl CROSS JOIN pg_database d WHERE d.datname=current_database()"""
            )
            sysid, oid, name, user, now = cur.fetchone()
        day = cn_market_date_from_observation(now)
        close = cn_market_session_close_utc(day)
        if now < close + timedelta(minutes=1):
            pytest.skip("activation requires the actual PostgreSQL Shanghai post-close window")
        daily = self.book.pool != BOOK.pool
        prior = day - timedelta(days=3) if daily else None
        self.scope, requests, bindings, links, times, _ = group_fixture(day, previous_open=prior)
        times = replace(times, cutoff=close + timedelta(hours=9, microseconds=-1))
        originals = []
        pins = {}
        actual = []
        self.archive = {}
        target = NavDatabaseIdentity("ephemeral", sysid, oid, name)
        b = replace(b, target=target, writer_role=user, pool=self.book.pool)
        self.binding = replace(b, binding_hash=nav_database_binding_hash(b))
        self.evidence = replace(
            c, database=target, current_role=user, session_role=user, process_id=os.getpid()
        )
        self.alias = self.admin.alias
        freshness = 172800
        if daily:
            contracts = json.loads(Path("governance/dataset_contracts.json").read_text("utf8"))
            (nav_contract,) = (
                item for item in contracts["contracts"] if item["dataset_key"] == "fund.nav"
            )
            freshness = nav_contract["freshness_seconds"]
        DatasetContractModel.objects.using(self.alias).create(
            dataset_key="fund.nav",
            contract_version="1.0",
            schema_version="1.0",
            owner="fixture",
            frequency="daily",
            fields=[{"name": "nav", "value_type": "decimal"}],
            freshness_seconds=freshness,
        )
        self.members = []
        self.facts = []
        for i, member in enumerate(self.scope.members):
            original = bindings[i]
            raw = original.primary.body_hash
            run = uuid4()
            ingested = uuid4()
            audit = RawAuditModel.objects.using(self.alias).create(
                provider_name=member.source,
                capability="fund_nav",
                status="ok",
                row_count=1,
                response_payload_hash=raw,
                run_id=run,
                ingested_run_id=ingested,
                fetched_at=original.primary.fetched_at,
            )
            audit.content_hash = raw_audit_content_hash(RawAuditRepository._from_model(audit))
            audit.save(using=self.alias, update_fields=["content_hash"])
            pin = RawAuditRepository._from_model(audit).exact_reference()
            pins[original.primary.request_id] = NavIngestionAudit(pin, raw)
            originals.append(
                replace(requests[i], audit_ref=str(audit.pk), audit_hash=audit.content_hash)
            )

        originals = (*originals, requests[-1])
        batch = NavSourceBatch(
            self.scope,
            originals,
            tuple(b.primary for b in bindings),
            links,
            times.verified_at,
            times.cutoff,
        )
        custody = (_DailyArchive if daily else IngestArchive)(batch, pins.copy())
        replay = NavIngestionReplay(batch, custody)
        # Only this isolated fixture loader inserts facts. The publication
        # connection has no fact mutation permission.
        assert connections["default"] is self.db
        connections["default"] = self.admin
        try:
            repository = FundNavRepository(replay, reopen_audit=replay.reopen_audit)
            with transaction.atomic():
                ingested_group = repository.ingest_research_group()
                assert len(ingested_group) == 10
                if mismatch in ("revoked", "changed_run", "changed_payload"):
                    assert FundNavFactModel.objects.count() == 10
                    uid = batch.primaries[-1].request_id
                    prior = custody.audits.pop(uid)
                    if mismatch == "changed_run":
                        custody.audits[uid] = replace(
                            prior, reference=replace(prior.reference, ingested_run_id=str(uuid4()))
                        )
                    if mismatch == "changed_payload":
                        custody.audits[uid] = replace(prior, payload_hash="7" * 64)
                candidates = repository.list_publication_candidates(replay.facts)
                resolved = repository.resolve_ingested_group()
                assert ingested_group == resolved
        finally:
            connections["default"] = self.db
        for i, (member, candidate, original) in enumerate(
            zip(self.scope.members, candidates, bindings, strict=True)
        ):
            mapping = pins[original.primary.request_id]
            pin = mapping.reference
            raw = mapping.payload_hash
            run = UUID(pin.run_id)
            ingested = UUID(pin.ingested_run_id)
            fact = FundNavFactModel.objects.using(self.alias).get(pk=candidate.fact_pk)
            assert fact.ingested_run_id == ingested
            if i == 0 and mismatch:
                if mismatch == "nav":
                    fact.nav = Decimal("1.234568")
                elif mismatch == "record":
                    fact.source_record_id = "wrong-record"
                elif mismatch == "time":
                    fact.available_at += timedelta(seconds=1)
                else:
                    raise AssertionError(mismatch)
                fact.save(
                    using=self.alias, update_fields=["nav", "source_record_id", "available_at"]
                )
            ref = publication_fact_reference_for_dataset(fact, dataset_key="fund.nav")
            self.facts.append(ref)
            actual.append(
                replace(
                    original,
                    run_id=str(run),
                    ingested_run_id=str(ingested),
                    raw_audit_id=pin.raw_audit_id,
                    raw_audit_hash=pin.content_hash,
                    fact_id=str(fact.pk),
                    raw_payload_hash=raw,
                    fact_content_hash=ref.fact_content_hash,
                )
            )
            self.members.append(
                NavPublicationMember(
                    member.fund_code,
                    fact.nav_date,
                    member.source,
                    str(fact.pk),
                    ref.fact_content_hash,
                    pin.raw_audit_id,
                    pin.content_hash,
                    str(run),
                    str(ingested),
                    raw,
                )
            )

        # Negative cases above deliberately alter the row after the ingest transaction.
        if mismatch is None:
            assert resolved == tuple(actual)
            actual = resolved
        else:
            actual = tuple(actual)
        trust = (_DailyTrust if daily else SyntheticTrust)(self.scope, originals, actual, times)
        self.sources = (self.scope, originals, actual, links, times, trust)
        self.group = validate_personal_research_nav_group(*self.sources)
        self.lease = replace(self.lease, group_hash=self.group.manifest_hash)
        self.meter = replace(self.meter, group_hash=self.group.manifest_hash)

    def open_group(self, publication_id):
        return self.archive.get(publication_id)

    def policy(self, version):
        manager = DatasetPublicationPolicyModel.objects.using(self.alias)
        required = ["source", "observed_at", "available_at", "payload_hash"]
        if self.scope.l1_previous_open is not None:
            required.remove("available_at")
        manager.update(active=False)
        row, _ = manager.update_or_create(
            dataset_key="fund.nav",
            contract_version="1.0",
            schema_version="1.0",
            policy_version=version,
            defaults={
                "active": True,
                "minimum_coverage_ratio": 1.0,
                "allow_partial": False,
                "conflict_action": "block",
                "required_evidence": required,
                "retention_days": 10,
            },
        )
        return row.to_domain().identity

    def stage(self, version):
        identity = self.policy(version)
        uid = uuid4()
        members = tuple(
            publication_member_from_reference(
                ref, member_id=str(uuid4()), publication_id=str(uid), dataset_key="fund.nav"
            )
            for ref in self.facts
        )
        digest = publication_member_manifest_hash(members, policy_identity=identity)
        stamp = datetime.now(UTC)
        CanonicalPublicationModel.objects.using(self.alias).create(
            publication_id=uid,
            dataset_key="fund.nav",
            publication_key=self.book.publication_key,
            policy_version=identity,
            publication_hash=digest,
            member_count=10,
            member_manifest_hash=digest,
            coverage_requested_count=10,
            coverage_selected_count=10,
            coverage_eligible_count=10,
            as_of=stamp,
            members_sealed_at=stamp,
            selected_source="vendor",
        )
        for member in members:
            PublicationMemberModel.objects.using(self.alias).create(
                **{
                    field.name: getattr(member, field.name)
                    for field in PublicationMemberModel._meta.fields
                }
            )
        release = replace(
            fixture()[7].target,
            group_hash=self.group.manifest_hash,
            publication_id=str(uid),
            publication_hash=digest,
            nav_date=self.scope.nav_date,
            scope_hash=self.scope.scope_hash,
            pool_hash=self.book.pool.pool_hash,
            etf_hash=self.book.pool.etf_hash,
            l1_previous_open=self.scope.l1_previous_open,
            members=tuple(self.members),
            members_hash=nav_publication_members_hash(tuple(self.members)),
        )
        self.archive[str(uid)] = NavOriginals(release, *self.sources)
        return release

    def account_fence(self):
        return account.caller_owned_account_authority_generation_fence(self.proof)

    def run(self, target, *, rollback=False, op=None):
        self.proof = _read_rr_proof("default")
        self.target = target
        self.rollback = rollback
        return execute_research_nav(
            operation_id=op or str(uuid4()),
            authority=self,
            capture_fence=account.capture_active_account_authority_physical_provider_identity,
        )

    def reserve(self, op, identity):
        if op in self.seen or self.unknown:
            raise NavExecutionError("reserved")
        self.seen.add(op)
        state = replay_nav_ledger(self.book, self.history)
        action = NavExecutionAction.ROLLBACK if self.rollback else NavExecutionAction.ACTIVATE
        req = NavExecutionRequest(action, op, state.head.current, self.target)
        with self.db.cursor() as cur:
            cur.execute("SELECT clock_timestamp()")
            at = cur.fetchone()[0]
        lease = replace(
            self.lease,
            lease_id=str(uuid4()),
            scope_hash=self.scope.scope_hash,
            operation_id=op,
            action=action,
            request_hash=nav_execution_request_hash(req),
            process_id=os.getpid(),
            role=self.binding.writer_role,
            database_binding_hash=self.binding.binding_hash,
            account_generation=identity.generation,
            transaction_id=identity.transaction_xid,
            checked_at=at,
            acquired_at=at,
            valid_until=at + timedelta(minutes=2),
        )
        keys = tuple(
            NavMeterKey(m.fund_code, m.nav_date, m.source, m.fact_content_hash)
            for m in self.members
        )
        meter = replace(
            self.meter,
            scope_hash=self.scope.scope_hash,
            operation_id=op,
            action=action,
            receipt_id=str(uuid4()),
            receipt_hash=uuid4().hex + uuid4().hex,
            nav_keys=keys,
            prior_nav_keys=keys if state.charged else (),
            quote_count=int(self.external is not None),
            valuation_count=0,
            daily_bar_count=0,
            q3_total_count=int(self.external is not None),
            nav_date=self.scope.nav_date,
            charged_nav_count=0 if state.charged else 10,
        )
        activation = str(uuid4())
        if self.rollback:
            activation = self.history[-2].activation_id if self.target is not None else None
        self.pending = NavChange(
            self.scope, self.group, req, lease, meter, activation, str(uuid4()), at
        )
        return NavMandate(self.book, self.binding, self.history, self.pending, self.reader["USER"])

    def verify_external_write(self, book, batch, item):
        assert self.book == book and self.external == batch
        with self.db.cursor() as cursor:
            cursor.execute(
                "SELECT key FROM nav_fixture_writes WHERE category=%s AND auth=%s AND key=%s",
                (item.category, batch.authorization_hash, item.item_hash),
            )
            return cursor.fetchall() == [(item.item_hash,)]

    def authenticate(self, m, obs):
        assert m.history == self.history and m.pending == self.pending
        assert obs.backend_pid == self.db.connection.info.backend_pid
        if self.mode == "before_commit" and self.unknown:
            with self.db.cursor() as cur:
                cur.execute("SELECT count(*) FROM research_nav.journal")
                if cur.fetchone() == (1,):
                    cur.execute(
                        "UPDATE public.simulated_account_row_source_v2_ledger SET id=id WHERE id=-1"
                    )
        return replace(
            self.evidence,
            transaction_id=obs.transaction_xid,
            observed_at=obs.observed_at,
            lease_hash=nav_execution_lease_hash(m.pending.lease),
        )

    def release(self, op, observation, digest):
        if self.mode == "normal" and not self.lock_checked:
            other = DatabaseWrapper(deepcopy(self.db.settings_dict), alias="other")
            try:
                with other.cursor() as cur:
                    cur.execute("SET lock_timeout='300ms'")
                    with pytest.raises(DatabaseError) as failure:
                        cur.execute("SELECT research_nav.lock_scope()")
                    assert failure.value.__cause__.sqlstate == "55P03"
                    self.lock_checked = True
            finally:
                other.close()
        self.unknown = True
        self.reserved = NavReservation(
            str(uuid4()),
            NavMandate(self.book, self.binding, self.history, self.pending, self.reader["USER"]),
            observation.backend_pid,
            digest,
        )
        row = replay_nav_ledger(self.book, (*self.history, self.pending)).rows[-1]
        assert row.digest == digest and row.operation_id == op
        with self.admin.cursor() as cur:
            cur.execute(
                "INSERT INTO research_nav.approval VALUES (%s,%s,%s,%s)",
                (UUID(op), observation.backend_pid, row.payload, row.digest),
            )
        if self.mode == "generation":
            with self.db.cursor() as cur:
                cur.execute(
                    "UPDATE public.simulated_account_row_source_v2_ledger SET id=id WHERE id=-1"
                )
        if self.mode == "xid":
            self.db.connection.commit()
        return True

    @contextmanager
    def independent_reader(self):
        db = DatabaseWrapper(deepcopy(self.reader), alias="default")
        try:
            connections["default"] = db
            if self.mode == "lost":
                raise DatabaseError("reader unavailable")
            self.read_count += 1
            yield
        finally:
            db.close()
            connections["default"] = self.db

    def confirm(self, op, digest):
        if self.mode == "unconfirmed":
            return False
        with self.admin.cursor() as cur:
            cur.execute("SELECT digest FROM research_nav.journal WHERE operation_id=%s", [UUID(op)])
            assert cur.fetchone() == (digest,)
        self.history = (*self.history, self.pending)
        self.unknown = False
        return True


@pytest.mark.parametrize("isolated_nav", ["daily_l1"], indirect=True)
def test_native_l1_nav_readback_preserves_observed_bound(isolated_nav, reader_settings):
    controller = SyntheticController(isolated_nav, reader_settings)
    result = controller.run(controller.stage("daily-l1"))
    assert len(result.charged) == 10
    assert result.readback is not None and len(result.readback.rows) == 10
    prior, same_day, *_ = result.readback.rows
    assert prior.nav_date == controller.scope.l1_previous_open[0]
    assert prior.available_at is None
    assert prior.available_by == controller.sources[3][0].available_by
    assert prior.l1_proof_hash and prior.available_by <= result.readback.cutoff
    assert same_day.nav_date == controller.scope.nav_date
    assert same_day.available_at == controller.sources[3][1].available_at
    assert same_day.available_by is None


def test_native_nav_chain(isolated_nav, reader_settings):
    controller = SyntheticController(isolated_nav, reader_settings)
    first = controller.stage("v1")
    a = controller.run(first)
    assert len(a.charged) == 10 and a.head.current.publication == first
    assert a.readback is not None and a.readback.publication == first
    assert a.readback.operation_id == a.head.current.epoch
    assert a.readback.journal_digest == a.rows[-1].digest
    assert len(a.readback.rows) == 10
    assert a.readback.published_at <= a.readback.observed_at <= a.readback.cutoff
    with pytest.raises(NavExecutionError, match="reserved"):
        controller.run(first, op=a.head.current.epoch)
    empty = controller.run(None, rollback=True)
    assert empty.activation_id is None and empty.charged == a.charged
    assert empty.readback is None
    second = controller.stage("v2")
    b = controller.run(second)
    third = controller.stage("v3")
    c = controller.run(third)
    controller.policy("v2")
    d = controller.run(second, rollback=True)
    assert d.readback is None
    assert d.activation_id == b.activation_id != c.activation_id
    assert d.head.current.publication == second and d.charged == a.charged and len(d.rows) == 5
    assert controller.read_count == 5 and controller.lock_checked
    # Losing the independent prefix must block even though the current pointer still matches.
    previous = controller.history
    controller.history = ()
    fourth = controller.stage("v4")
    with pytest.raises(NavExecutionError):
        controller.run(fourth)
    controller.history = previous
    original = controller.archive[first.publication_id]
    controller.archive[first.publication_id] = controller.archive[fourth.publication_id]
    with pytest.raises(NavExecutionError):
        controller.run(fourth)
    controller.archive[first.publication_id] = original
    first_audit = RawAuditModel.objects.using(controller.alias).get(
        pk=int(first.members[0].raw_audit_id)
    )
    first_audit.row_count += 1
    first_audit.save(using=controller.alias, update_fields=["row_count"])
    with pytest.raises(NavExecutionError):
        controller.run(fourth)
    assert controller.read_count == 5


def test_native_failures_and_uncertain_commit(isolated_nav, reader_settings):
    admin, db, book = isolated_nav
    ctrl = SyntheticController(isolated_nav, reader_settings)
    item = ctrl.stage("v1")

    def assert_counts(expected):
        with admin.cursor() as cur:
            for table in ("journal", "audit", "outbox"):
                cur.execute(f"SELECT count(*) FROM research_nav.{table}")
                assert cur.fetchone() == (expected,)
        pointer = CanonicalPublicationPointerModel.objects.using(admin.alias).get(
            pointer_id=book.pointer_id
        )
        assert pointer.publication_id == (UUID(item.publication_id) if expected else None)

    correct = ctrl.binding
    wrong = replace(
        correct, target=replace(correct.target, database_oid=correct.target.database_oid + 1)
    )
    ctrl.binding = replace(wrong, binding_hash=nav_database_binding_hash(wrong))
    with pytest.raises(DataValidationError):
        ctrl.run(item)
    ctrl.binding = correct
    assert_counts(0)
    for mode in ("generation", "xid", "outbox", "before_commit"):
        ctrl.mode = mode
        if mode == "outbox":
            with admin.cursor() as cur:
                cur.execute(
                    "ALTER TABLE research_nav.outbox ADD CONSTRAINT refuse_fixture CHECK (false)"
                )
        with pytest.raises(NavSettlementUnconfirmed) as error:
            ctrl.run(item)
        if mode == "outbox":
            assert isinstance(error.value.__cause__, DatabaseError)
            with admin.cursor() as cur:
                cur.execute("ALTER TABLE research_nav.outbox DROP CONSTRAINT refuse_fixture")
        assert ctrl.unknown
        assert_counts(0)
        ctrl.unknown = False  # Only after this independent rollback check.
    ctrl.mode = "lost"
    with pytest.raises(NavSettlementUnconfirmed) as lost:
        ctrl.run(item)
    assert isinstance(lost.value.__cause__, DatabaseError)
    assert_counts(1)
    with pytest.raises(NavExecutionError, match="reserved"):
        ctrl.run(item)
    assert ctrl.read_count == 0 and not ctrl.history


def test_exact_external_charge_and_real_write_are_both_required(isolated_nav, reader_settings):
    admin, db, book = isolated_nav
    ctrl = SyntheticController(isolated_nav, reader_settings)
    item = ctrl.stage("v1")
    batch = SharedBatch(
        str(uuid4()),
        "external-original",
        "external-audit",
        ctrl.scope.nav_date,
        "d" * 64,
        "a" * 64,
        (
            SharedCharge("quote", "c" * 64),
            SharedCharge("q3", "b" * 64, book.q3_period, book.q3_unit),
        ),
    )
    ctrl.external = batch
    ctrl.history = (batch,)
    row = replay_nav_ledger(book, ctrl.history).rows[0]
    with admin.cursor() as cur:
        cur.execute(
            "INSERT INTO research_nav.journal VALUES (%s,%s,%s,%s,%s,%s,%s)",
            (
                row.sequence,
                UUID(row.operation_id),
                row.receipt_id,
                row.audit_id,
                row.previous_hash,
                row.payload,
                row.digest,
            ),
        )
        cur.execute(
            "INSERT INTO research_nav.audit (operation_id,audit_id,digest) VALUES (%s,%s,%s)",
            (UUID(row.operation_id), row.audit_id, row.digest),
        )
        cur.execute("INSERT INTO research_nav.outbox VALUES (%s,%s)", (row.audit_id, row.digest))
    with db.cursor() as cur:
        cur.execute("CREATE TEMP TABLE nav_fixture_writes(category text,auth text,key text)")
        cur.execute(
            "INSERT INTO nav_fixture_writes VALUES ('quote',%s,%s),('q3',%s,%s)",
            (
                batch.authorization_hash,
                batch.charges[0].item_hash,
                batch.authorization_hash,
                "f" * 64,
            ),
        )
    with pytest.raises(NavExecutionError):
        ctrl.run(item)
    assert not ctrl.unknown
    with db.cursor() as cur:
        cur.execute(
            "UPDATE nav_fixture_writes SET key=%s WHERE category='q3'", [batch.charges[1].item_hash]
        )
    state = ctrl.run(item)
    assert len(state.rows) == 2 and len(state.charged) == 10


class ReadOnlyReview:
    """Independent synthetic reservation and final outcome supplied outside the writer."""

    def __init__(self, controller, outcome):
        self.controller = controller
        self.reservation = controller.reserved
        m = self.reservation.mandate
        self.op = m.pending.request.operation_id
        self.outcome = outcome
        self.trace = []
        self.on_second = None
        self.opens = 0
        self.backend = controller.db.connection.info.backend_pid

    def open_group(self, publication_id):
        return self.controller.open_group(publication_id)

    def reopen(self, operation_id):
        assert operation_id == self.op
        self.opens += 1
        if self.opens == 2 and self.on_second:
            self.on_second()
        return self.reservation

    def witness(self, operation_id):
        if self.outcome is None:
            return None
        r = self.reservation
        m = r.mandate
        prior = replay_nav_ledger(m.book, m.history)
        previous = prior.rows[-1].digest if prior.rows else ""
        head = r.digest if self.outcome is NavResolution.COMMITTED else previous
        return NavWitness(
            "test-witness",
            r.reservation_id,
            operation_id,
            r.backend_pid,
            nav_execution_lease_hash(m.pending.lease),
            r.digest,
            head,
            self.outcome,
        )

    def _log(self, execute, sql, params, many, context):
        self.trace.append(sql.strip().lower())
        return execute(sql, params, many, context)

    @contextmanager
    def independent_reader(self):
        db = DatabaseWrapper(deepcopy(self.controller.reader), alias="default")
        before = connections["default"]
        try:
            connections["default"] = db
            db.ensure_connection()
            assert db.connection.info.backend_pid != self.backend
            with db.execute_wrapper(self._log):
                yield
        finally:
            db.close()
            connections["default"] = before

    def review(self):
        before = (self.controller.history, self.controller.unknown, set(self.controller.seen))
        self.opens = 0
        result = reconcile_research_nav(operation_id=self.op, source=self)
        assert before == (self.controller.history, self.controller.unknown, self.controller.seen)
        assert result.operation_id == self.op
        assert self.trace and all(
            query.startswith(
                (
                    "select",
                    "set ",
                    "show ",
                    "savepoint ",
                    "release savepoint",
                    "rollback to savepoint",
                )
            )
            for query in self.trace
        )
        assert not any(
            "select research_nav.apply_change(" in query
            or "select research_nav.lock_scope(" in query
            for query in self.trace
        )
        return result.outcome


def test_native_reconciliation_never_infers_rollback_from_absence(isolated_nav, reader_settings):
    admin, db, book = isolated_nav
    ctrl = SyntheticController(isolated_nav, reader_settings)
    first = ctrl.stage("v1")
    ctrl.mode = "outbox"
    with admin.cursor() as cur:
        cur.execute("ALTER TABLE research_nav.outbox ADD CONSTRAINT fail_review CHECK(false)")
    with pytest.raises(NavSettlementUnconfirmed):
        ctrl.run(first)
    review = ReadOnlyReview(ctrl, None)
    assert review.review() is NavResolution.PENDING
    review.outcome = NavResolution.COMMITTED
    assert review.review() is NavResolution.CONFLICT
    review.outcome = NavResolution.ROLLED_BACK
    assert review.review() is NavResolution.ROLLED_BACK
    with pytest.raises(NavExecutionError, match="reserved"):
        ctrl.run(first)
    with admin.cursor() as cur:
        cur.execute(
            "SELECT (SELECT count(*) FROM research_nav.approval),(SELECT count(*) FROM research_nav.journal)"
        )
        assert cur.fetchone() == (1, 0)


def test_native_reconcile_lost_reply_and_detect_corruption(isolated_nav, reader_settings):
    admin, db, book = isolated_nav
    ctrl = SyntheticController(isolated_nav, reader_settings)
    first = ctrl.stage("v1")
    ctrl.mode = "lost"
    with pytest.raises(NavSettlementUnconfirmed):
        ctrl.run(first)
    review = ReadOnlyReview(ctrl, NavResolution.COMMITTED)
    assert review.review() is NavResolution.COMMITTED
    assert review.opens == 2 and ctrl.unknown and not ctrl.history
    retained = ctrl.archive.pop(first.publication_id)
    assert review.review() is NavResolution.CONFLICT
    ctrl.archive[first.publication_id] = retained
    review.outcome = NavResolution.ROLLED_BACK
    assert review.review() is NavResolution.CONFLICT
    review.outcome = NavResolution.COMMITTED
    pointer = CanonicalPublicationPointerModel.objects.using(admin.alias).get(
        pointer_id=book.pointer_id
    )
    saved = pointer.activation_id
    pointer.activation_id = "drift"
    pointer.save(using=admin.alias, update_fields=["activation_id"])
    assert review.review() is NavResolution.CONFLICT
    pointer.activation_id = saved
    pointer.save(using=admin.alias, update_fields=["activation_id"])
    with admin.cursor() as cur:
        cur.execute("TRUNCATE research_nav.journal,research_nav.audit,research_nav.outbox")
    assert review.review() is NavResolution.CONFLICT
    assert ctrl.unknown and not ctrl.history


def test_native_lost_confirmation_and_concurrent_successor(isolated_nav, reader_settings):
    admin, db, book = isolated_nav
    ctrl = SyntheticController(isolated_nav, reader_settings)
    first = ctrl.stage("v1")
    ctrl.mode = "unconfirmed"
    with pytest.raises(NavSettlementUnconfirmed):
        ctrl.run(first)
    assert ctrl.read_count == 1
    review = ReadOnlyReview(ctrl, NavResolution.COMMITTED)
    assert review.review() is NavResolution.COMMITTED

    def append_concurrent_receipt():
        batch = SharedBatch(
            str(uuid4()),
            "later",
            "later-audit",
            ctrl.scope.nav_date,
            "d" * 64,
            "a" * 64,
            (SharedCharge("quote", "c" * 64),),
        )
        row = replay_nav_ledger(ctrl.book, (ctrl.pending, batch)).rows[-1]
        with transaction.atomic(using=admin.alias), admin.cursor() as cur:
            cur.execute("SELECT singleton FROM research_nav.scope FOR UPDATE")
            cur.execute(
                "INSERT INTO research_nav.journal VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (
                    row.sequence,
                    UUID(row.operation_id),
                    row.receipt_id,
                    row.audit_id,
                    row.previous_hash,
                    row.payload,
                    row.digest,
                ),
            )
            cur.execute(
                "INSERT INTO research_nav.audit(operation_id,audit_id,digest) VALUES (%s,%s,%s)",
                (UUID(row.operation_id), row.audit_id, row.digest),
            )
            cur.execute(
                "INSERT INTO research_nav.outbox VALUES (%s,%s)", (row.audit_id, row.digest)
            )

    review.on_second = append_concurrent_receipt
    assert review.review() is NavResolution.CONFLICT
    assert review.opens == 2 and ctrl.unknown


@pytest.mark.parametrize("mismatch", ["nav", "record", "time"])
def test_sealed_candidate_must_match_source_original(isolated_nav, reader_settings, mismatch):
    admin, db, book = isolated_nav
    ctrl = SyntheticController(isolated_nav, reader_settings, mismatch=mismatch)
    first = ctrl.stage("v1")
    with pytest.raises(NavExecutionError):
        ctrl.run(first)
    assert not ctrl.unknown
    with admin.cursor() as cur:
        cur.execute(
            "SELECT (SELECT count(*) FROM research_nav.approval),(SELECT count(*) FROM research_nav.journal)"
        )
        assert cur.fetchone() == (0, 0)


@pytest.mark.parametrize("fault", ["revoked", "changed_run", "changed_payload"])
def test_native_ingest_change_before_candidate_rolls_back_whole_group(
    isolated_nav, reader_settings, fault
):
    admin, db, book = isolated_nav
    pointers = CanonicalPublicationPointerModel.objects.using("default")
    before = pointers.values().get()
    assert before["pointer_id"] == book.pointer_id and before["publication_id"] is None
    with pytest.raises(NavGroupError, match="changed after verification"):
        SyntheticController(isolated_nav, reader_settings, mismatch=fault)
    assert connections["default"] is db
    assert RawAuditModel.objects.using(admin.alias).count() == 10
    assert not FundNavFactModel.objects.using(admin.alias).exists()
    assert not FundNavFactModel.objects.using("default").exists()
    assert pointers.values().get() == before
    assert not CanonicalPublicationModel.objects.using("default").exists()
    assert not PublicationMemberModel.objects.using("default").exists()
