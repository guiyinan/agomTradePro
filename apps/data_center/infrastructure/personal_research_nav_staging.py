"""Prepare one invisible, independently approved NAV release in the isolated research DB."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import datetime
from typing import Protocol

from django.db import connections, router, transaction

from apps.data_center.application.current_publication_candidate import (
    CurrentPublicationCandidateSnapshot,
    CurrentPublicationDataset,
    CurrentPublicationPreview,
    build_current_publication_candidate_snapshot,
)
from apps.data_center.application.personal_research_nav_execution import (
    NavDatabaseBinding,
    NavExecutionError,
    NavPublication,
    _require,
    _utc,
    _validate_pool_shape,
    _validate_publication,
    nav_publication_members_hash,
    validate_research_database_binding,
)
from apps.data_center.application.personal_research_nav_group import (
    NavExecutionBinding,
    NavGroupEvidenceVerifier,
    NavGroupManifest,
    NavGroupTimes,
    NavSourceBatch,
    validate_personal_research_nav_group,
)
from apps.data_center.application.personal_research_nav_ledger import (
    NavChange,
    NavLedgerScope,
    SharedBatch,
    _validate_book,
    replay_nav_ledger,
)
from apps.data_center.application.personal_research_nav_originals import (
    NavIngestionReplay,
    NavIngestionVerifier,
    NavOriginals,
    nav_members_from_bindings,
)
from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.market_time import (
    cn_market_date_from_observation,
    cn_market_date_start_utc,
)
from apps.data_center.domain.publication_snapshot_policy import validate_publication_snapshot_policy

from .catalog_runtime_repositories import DatasetContractRepository
from .fund_nav_repository import FundNavRepository
from .personal_research_nav_postgres_probe import _read_session, _require_outer
from .personal_research_nav_store import require_nav, verify_nav_release, verify_nav_storage
from .publication_activation_repository import DjangoPublicationActivationRepository
from .publication_policy_repository import PublicationPolicyRepository
from .publication_rollback_models import CanonicalPublicationModel, CoverageSnapshotModel


@dataclass(frozen=True, slots=True)
class NavStageApproval:
    """Authenticated stage-only mandate. Neither an activation lease nor a caller assertion."""

    book: NavLedgerScope
    binding: NavDatabaseBinding
    history: tuple[NavChange | SharedBatch, ...]
    group: NavGroupManifest
    times: NavGroupTimes
    policy_identity: str
    authorization_hash: str
    execution_hash: str
    valid_until: datetime


class NavStageArchive(NavIngestionVerifier, NavGroupEvidenceVerifier, Protocol):
    """Reopen both original sources, the assigned ingestion audits and execution records."""

    @property
    def batch(self) -> NavSourceBatch:
        """Return the complete pre-ingestion batch for this registration."""
        ...


def _window(approval: NavStageApproval, batch: NavSourceBatch, at: datetime) -> None:
    _require(
        batch.scope.l1_previous_open is not None
        and cn_market_date_from_observation(at) == batch.scope.nav_date
        and batch.verified_at == approval.times.verified_at
        and batch.cutoff == approval.times.cutoff
        and _utc(approval.times.published_at) <= at <= _utc(batch.cutoff)
        and at < _utc(approval.valid_until),
        "NAV candidate is outside its approved window",
    )


def _candidate(
    approval: NavStageApproval,
    archive: NavStageArchive,
    bindings: tuple[NavExecutionBinding, ...],
    refs: tuple[PublicationFactReference, ...],
    policy: PublicationPolicy,
    at: datetime,
) -> tuple[CurrentPublicationCandidateSnapshot, NavPublication]:
    batch, book = archive.batch, approval.book
    scope = batch.scope
    _validate_book(book)
    validate_research_database_binding(approval.binding)
    _validate_pool_shape(book.pool, scope.members)
    _window(approval, batch, at)
    group = validate_personal_research_nav_group(
        scope, batch.requests, bindings, batch.availability, approval.times, archive
    )
    _require(
        group == approval.group
        and approval.binding.pool == book.pool
        and tuple(b.primary for b in bindings) == batch.primaries
        and policy.uses_versioned_evidence
        and policy.identity == approval.policy_identity,
        "NAV stage approval, group or active policy differs",
    )
    links = {a.primary_request_id: a for a in batch.availability}
    dataset = CurrentPublicationDataset("fund.nav", "data_center_fund_nav_fact", "research_nav")
    for ref, b in zip(refs, bindings, strict=True):
        p = b.primary
        _require(
            ref.natural_key == f"{p.fund_code}:{p.nav_date.isoformat()}:{p.source}"
            and ref.fact_table == dataset.fact_table
            and ref.fact_pk == b.fact_id
            and ref.quality_status == "accepted"
            and ref.fact_content_hash == b.fact_content_hash
            and ref.raw_payload_hash == b.raw_payload_hash
            and ref.source == p.source
            and ref.source_record_id == p.source_record_id
            and ref.observed_at == cn_market_date_start_utc(p.nav_date)
            and ref.fetched_at == p.fetched_at
            and ref.available_at == links[p.request_id].available_at,
            "persisted NAV reference differs from its original",
        )
    codes = tuple(m.fund_code for m in scope.members)
    covered = {b.primary.fund_code for b in bindings}
    observed = tuple(r.observed_at for r in refs)
    preview = CurrentPublicationPreview(
        dataset.dataset_key,
        len(codes),
        len(covered),
        len(refs),
        tuple(sorted(set(codes) - covered)),
        tuple(sorted(covered.difference(codes))),
        min(observed),
        max(observed),
    )
    snapshot = build_current_publication_candidate_snapshot(
        dataset=dataset,
        publication_key=book.publication_key,
        asset_codes=codes,
        references=refs,
        preview=preview,
        policy=policy,
        published_at=at,
        run_id="",
        scope_exclusions=(),
        suspension_scope_allowed=False,
    )
    pub = snapshot.publication
    validate_publication_snapshot_policy(policy, pub, members=snapshot.members)
    members = nav_members_from_bindings(bindings)
    release = NavPublication(
        publication_id=pub.publication_id,
        publication_hash=pub.publication_hash,
        scope_hash=scope.scope_hash,
        group_hash=group.manifest_hash,
        nav_date=scope.nav_date,
        members=members,
        members_hash=nav_publication_members_hash(members),
        pool_id=book.pool.pool_id,
        pool_hash=book.pool.pool_hash,
        etf_hash=book.pool.etf_hash,
        approval_id=scope.approval_id,
        authorization_hash=approval.authorization_hash,
        execution_hash=approval.execution_hash,
        l1_previous_open=scope.l1_previous_open,
    )
    _validate_publication(scope, book.pool, release)
    return snapshot, release


def _require_stage_role() -> None:
    # Only append candidates and seal their members. Never bootstrap a pointer.
    with connections["default"].cursor() as cur:
        cur.execute("""
            SELECT count(*)=13 AND bool_and(
                c.relkind='r' AND NOT c.relrowsecurity AND NOT c.relhassubclass
                AND NOT pg_has_role(c.relowner,'MEMBER')
                AND NOT has_schema_privilege(c.relnamespace,'CREATE')
                AND NOT has_table_privilege(c.oid,'DELETE,TRUNCATE,TRIGGER')
                AND (c.relname IN ('data_center_canonical_publication',
                    'data_center_coverage_snapshot','data_center_publication_member')
                    OR NOT has_any_column_privilege(c.oid,'INSERT'))
                AND NOT EXISTS (
                    SELECT FROM pg_catalog.pg_attribute a WHERE a.attrelid=c.oid
                    AND a.attnum>0 AND NOT a.attisdropped
                    AND NOT (c.relname='data_center_canonical_publication'
                             AND a.attname='members_sealed_at')
                    AND has_column_privilege(c.oid,a.attnum,'UPDATE'))
            ),
            NOT EXISTS(SELECT FROM pg_catalog.pg_auth_members WHERE member=current_user::regrole),
            NOT has_database_privilege(current_database(),'CREATE'),
            (SELECT writer<>current_user FROM ONLY research_nav.scope),
            NOT has_function_privilege('research_nav.apply_change(uuid,text)','EXECUTE'),
            NOT has_function_privilege('research_nav.lock_scope()','EXECUTE')
            FROM pg_catalog.pg_class c WHERE c.oid IN (
                'research_nav.scope'::regclass, 'research_nav.journal'::regclass,
                'research_nav.approval'::regclass, 'research_nav.audit'::regclass,
                'research_nav.outbox'::regclass, 'public.data_center_coverage_snapshot'::regclass,
                'public.data_center_canonical_publication_pointer'::regclass,
                'public.data_center_canonical_publication'::regclass,
                'public.data_center_publication_member'::regclass,
                'public.data_center_raw_audit'::regclass,
                'public.data_center_fund_nav_fact'::regclass,
                'public.data_center_dataset_contract'::regclass,
                'public.data_center_dataset_publication_policy'::regclass)
        """)
        require_nav(cur.fetchone() == (True,) * 6)


def _active_policy() -> PublicationPolicy:
    policy = PublicationPolicyRepository().get_active("fund.nav")
    contract = DatasetContractRepository().get_active_for_execution("fund.nav")
    if policy is None or contract is None or contract.key != policy.dataset:
        raise NavExecutionError("active NAV contract or publication policy differs")
    return policy


def stage_research_nav(
    *, archive: NavStageArchive, reopen_approval: Callable[[], NavStageApproval | None]
) -> NavPublication:
    """Seal only an invisible L1 candidate under a separate, authenticated preparation login.

    The trusted controller reopens the live, independently pinned approval and full history
    on every call. It must return None on missing or revoked authority. Activation still
    requires its own registration, lease, transaction and independent reconciliation.
    """
    approval = reopen_approval()
    if type(approval) is not NavStageApproval:
        raise NavExecutionError("independent NAV staging approval is missing")
    book, binding, batch = approval.book, approval.binding, archive.batch
    validate_research_database_binding(binding)
    require_nav(type(approval.history) is tuple)
    state = replay_nav_ledger(book, approval.history)
    db = connections["default"]
    require_nav(db.vendor == "postgresql" and not router.routers and db.get_autocommit())
    with transaction.atomic(using="default", durable=True):
        physical = _require_outer(db)
        with db.cursor() as cur:
            cur.execute("SET LOCAL search_path = pg_catalog, public, pg_temp")
            cur.execute("SELECT pg_catalog.pg_current_xact_id()")
        start = _read_session(db, binding)
        _window(approval, batch, start.observed_at)
        _require_stage_role()
        verify_nav_storage(book, state)
        replay = NavIngestionReplay(batch, archive)
        repo = FundNavRepository(replay, reopen_audit=replay.reopen_audit)
        bindings = repo.resolve_ingested_group()
        refs = tuple(repo.list_publication_candidates(replay.facts))
        policy = _active_policy()
        snapshot, release = _candidate(approval, archive, bindings, refs, policy, start.observed_at)
        require_nav(
            not CanonicalPublicationModel.objects.using("default")
            .filter(publication_id=release.publication_id)
            .exists()
        )

        def check_session() -> datetime:
            renewed = reopen_approval()
            require_nav(
                type(renewed) is NavStageApproval and renewed == approval and archive.batch == batch
            )
            require_nav(connections["default"] is db and _require_outer(db) is physical)
            now = _read_session(db, binding)
            require_nav(replace(now, observed_at=start.observed_at) == start)
            _window(approval, batch, now.observed_at)
            return now.observed_at

        before = check_session()
        require_nav(before >= start.observed_at)
        DjangoPublicationActivationRepository().stage_candidate_with_members(
            snapshot.publication, snapshot.members
        )
        sealed = check_session()
        require_nav(sealed >= before)
        coverage = CoverageSnapshotModel.objects.using("default").get(
            publication_id=release.publication_id
        )
        require_nav(coverage.to_domain() == snapshot.publication.coverage)
        originals = NavOriginals(
            release,
            batch.scope,
            batch.requests,
            bindings,
            batch.availability,
            approval.times,
            archive,
        )
        verify_nav_release(
            book, release, "candidate", sealed, active_policy=True, originals=originals
        )
        require_nav(
            validate_personal_research_nav_group(
                batch.scope, batch.requests, bindings, batch.availability, approval.times, archive
            )
            == approval.group
        )
        verify_nav_storage(book, state)
        _require_stage_role()
        require_nav(_active_policy() == policy and check_session() >= sealed)
    return release
