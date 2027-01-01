"""Publish or read a single independently approved Q3 group on the restricted database."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from typing import TYPE_CHECKING, Literal
from uuid import UUID

from django.db import connection, connections

from apps.data_center.application.current_publication_candidate import (
    CurrentPublicationCandidateSnapshot,
)
from apps.data_center.application.current_publication_evidence import (
    current_publication_evidence_blocked_reason,
)
from apps.data_center.application.financial_numeric_qualification import (
    FinancialNumericVerificationPurpose as Purpose,
)
from apps.data_center.application.financial_v3_e1_verification import (
    FinancialV3FactVerificationRequest,
)
from apps.data_center.application.personal_research_financial import (
    ResearchFinancialAccess,
    validate_q3_history,
)
from apps.data_center.application.personal_research_nav_execution import NavExecutionError, _require
from apps.data_center.application.personal_research_nav_ledger import NavChange, SharedBatch
from apps.data_center.application.publication_activation import PublicationActivationAuthorityLease
from apps.data_center.application.publication_gate_metadata import publication_gate_metadata
from apps.data_center.application.publication_member_scope import PublicationReadScope
from apps.data_center.application.publication_query_bounds import publication_freshness_gate
from apps.data_center.application.publication_utils import (
    publication_member_manifest_hash,
)
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_source_evidence import FINANCIAL_FACT_DATASET_KEY as DATASET
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.infrastructure.financial_e1_governed_execution import (
    preflight_django_financial_e1_actor_simulated_account,
)
from apps.data_center.infrastructure.financial_fact_repository import FinancialFactRepository
from apps.data_center.infrastructure.financial_market_date_reader import (
    DjangoMarketDateEvidenceReader,
)
from apps.data_center.infrastructure.personal_research_nav_postgres_probe import _read_session
from apps.data_center.infrastructure.personal_research_nav_store import verify_nav_storage
from apps.data_center.infrastructure.personal_research_nav_writer import (
    _read_finished_at,
    _reader_snapshot,
)
from apps.data_center.infrastructure.publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
)

from .catalog_runtime_repositories import DatasetContractRepository
from .control_plane_repositories import CanonicalPublicationRepository
from .publication_policy_repository import PublicationPolicyRepository
from .research_financial_calendar import research_calendar

if TYPE_CHECKING:
    from apps.data_center.infrastructure.publication_activation_repository import (
        DjangoPublicationActivationRepository,
    )


def _reopen(
    access: ResearchFinancialAccess, phase: Literal["activate", "read"]
) -> tuple[tuple[NavChange | SharedBatch, ...], int]:
    r = access.release
    now = _read_finished_at()
    cutoff = access.evidence.as_of
    _require(
        cutoff <= now and r.batch.day <= cn_market_date_from_observation(cutoff),
        "future Q3 cutoff or charge",
    )
    approved, history, writer_pid = access.authority.reopen(
        r.request.activation_id,
        phase=phase,
        at=now,
        cutoff=cutoff,
    )
    _require(
        type(approved) is type(r)
        and approved == r
        and type(writer_pid) is int
        and writer_pid > 0
        and type(history) is tuple,
        "Q3 authorization or committed writer missing",
    )
    return history, writer_pid


def _verify_history(
    access: ResearchFinancialAccess,
    history: tuple[NavChange | SharedBatch, ...],
) -> str:
    r = access.release
    state = validate_q3_history(r.scope, r.batch, history)
    verify_nav_storage(r.scope.book, state)
    if r.date_contract is not None:
        # Read the exact issuer-signed manifest, never a claim made by the new reader.
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT a.manifest,a.approved_at FROM research_financial.approval a
                JOIN research_financial.binding b ON b.issuer=a.issuer AND b.writer=a.writer
                WHERE b.policy=%s AND b.publisher=%s AND b.reader=%s AND a.operation_id=%s""",
                [
                    r.scope.book.digest,
                    r.scope.binding.writer_role,
                    r.scope.reader_role,
                    UUID(r.batch.operation_id),
                ],
            )
            approval = cursor.fetchone()
        _require(
            approval is not None
            and r.date_contract.verified_at <= approval[1] <= access.evidence.as_of
            and sha256(approval[0].encode()).hexdigest() == r.batch.audit_hash
            and json.loads(approval[0]).get("daily_dates") == r.date_contract.seal(),
            "missing or different Q3 issuer date approval",
        )
    for row in history:
        if isinstance(row, SharedBatch):
            for charge in row.charges:
                _require(
                    access.authority.verify_external_write(r.scope.book, row, charge) is True,
                    "unconfirmed research charge",
                )
    linked = {
        access.authority.charge_for(
            r.batch.operation_id,
            code=f.stored.fact.asset_code,
            metric=f.stored.fact.metric_code,
            fact_pk=f.reference.fact_pk,
            content_hash=f.reference.fact_content_hash,
        )
        for f in access.evidence.facts
    }
    _require(
        len(linked) == 140 and linked == set(r.batch.charges),
        "financial charges do not match the exact facts",
    )
    return state.rows[-1].digest


def _reader(access: ResearchFinancialAccess) -> DjangoMarketDateEvidenceReader:
    reader = access.evidence.reader
    if type(reader) is not DjangoMarketDateEvidenceReader:
        raise ValueError("Q3 needs the original Django evidence reader")
    return reader


def stage_research_financial(
    repository: DjangoPublicationActivationRepository,
    access: ResearchFinancialAccess,
    lease: PublicationActivationAuthorityLease,
) -> None:
    """Run only inside the complete Account fence before the ordinary staging and CAS."""
    candidate = access.candidate()
    r, read = access.release, access.evidence
    s = r.scope
    _require(
        lease.tenant_id == s.book.tenant_id
        and lease.owner_id == s.book.owner_id
        and read.as_of <= lease.checked_at,
        "wrong research owner or clock",
    )
    with connection.cursor() as cursor:
        cursor.execute("SELECT research_nav.lock_financial_scope()")
        _require(cursor.fetchone() == (s.book.digest,), "Q3 account book lock differs")
    observed = _read_session(connections["default"], s.binding)
    _require(lease.checked_at <= observed.observed_at < lease.valid_until, "expired Q3 fence")
    history, writer_pid = _reopen(access, "activate")
    _require(writer_pid == observed.backend_pid, "publisher backend changed")
    _verify_history(access, history)
    if (
        CanonicalPublicationPointerModel.objects.filter(
            dataset_key=DATASET, publication_key=s.publication_key
        )
        .exclude(publication_id=None, publication_hash="", activation_id="")
        .exists()
    ):
        raise ValueError("Q3 release already claimed; independent readback required")
    inputs, pending = _reader(access).verify_research_inputs(read, r.index_sha256)
    guard = preflight_django_financial_e1_actor_simulated_account(
        expected_actor=inputs.operator,
        simulated_account_id=inputs.members[0].plan.simulated_account_id,
    )
    actual: list[PublicationFactReference] = []
    for code in s.codes:
        guard.assert_current()
        group = [(repo, fact) for repo, fact in pending if fact.asset_code == code]
        _require(len(group) == 10, "incomplete financial group")
        with research_calendar(s.book.digest, s.binding.writer_role):
            actual.extend(
                group[0][0].list_publication_candidates(
                    [fact for _, fact in group],
                    verification_request=FinancialV3FactVerificationRequest(
                        Purpose.CURRENT_PUBLICATION
                    ),
                )
            )
    guard.assert_current()
    _require(
        tuple(sorted(actual, key=lambda x: x.natural_key)) == candidate.references,
        "current financial verification changed the approved rows",
    )
    _require(
        repository.stage_candidate_with_members(candidate.publication, candidate.members)
        == candidate.publication,
        "Q3 staging drift",
    )
    pointer = CanonicalPublicationPointerModel.objects.select_for_update().get(
        dataset_key=DATASET, publication_key=s.publication_key
    )
    _require(
        pointer.publication_id is None
        and pointer.publication_hash == pointer.activation_id == ""
        and _read_finished_at() < lease.valid_until,
        "Q3 activation requires the original empty pointer",
    )


@dataclass(frozen=True)
class _Snapshot:
    pid: int
    writer_pid: int
    pointer: UUID
    updated_at: datetime
    head: str
    gate: dict[str, object]
    pending: list[tuple[FinancialFactRepository, FinancialFact]] = field(compare=False)


def _daily_gate(
    access: ResearchFinancialAccess, selected: PublicationReadScope
) -> dict[str, object]:
    """Consume the dedicated pointer with the unchanged catalog freshness and hash gates."""
    release, read = access.release, access.evidence
    key = release.scope.publication_key
    repo = CanonicalPublicationRepository()
    p = repo.get_current(DATASET, key)
    active = PublicationPolicyRepository().get_active(DATASET)
    catalog = DatasetContractRepository().get_active(DATASET)
    if (
        p is None
        or active is None
        or active != read.active_policy
        or catalog is None
        or catalog.key != active.dataset
        or catalog.freshness_seconds is None
        or p.publication_key != key
        or p.publication_id != release.request.candidate_publication_id
        or p.publication_hash != release.request.candidate_publication_hash
    ):
        raise ValueError("Q3 publication or catalog mismatch")
    members = tuple(repo.list_members(p.publication_id))
    reason = current_publication_evidence_blocked_reason(
        p,
        policy=active,
        members=members,
        fact_content_hashes=repo.get_fact_content_hashes(members),
        knowledge_cutoff=read.as_of,
        research_dates=release.date_contract,
    )
    if reason is not None:
        raise ValueError(reason)
    gate = publication_freshness_gate(
        publication_gate_metadata(p, requested_dataset_key=DATASET, requested_publication_key=key),
        observed_at=repo.get_oldest_member_observed_at(p.publication_id),
        publication_as_of=p.as_of,
        reference=read.as_of,
        max_age_seconds=catalog.freshness_seconds,
    )
    selected.members = members
    selected.blocks = p.scope_blocks
    selected.versioned_evidence = active.uses_versioned_evidence
    return gate


def _snapshot(
    access: ResearchFinancialAccess, candidate: CurrentPublicationCandidateSnapshot
) -> _Snapshot:
    from apps.data_center.application.query_services import _publication_gate

    r, read = access.release, access.evidence
    s = r.scope
    history, writer_pid = _reopen(access, "read")
    with _reader_snapshot(s, writer_pid) as stamp:
        with connection.cursor() as cursor:
            cursor.execute(
                """SELECT pg_catalog.pg_backend_pid(), pg_catalog.transaction_timestamp(),
                    NOT has_function_privilege('research_nav.lock_financial_scope()','EXECUTE'),
                    NOT has_table_privilege('public.data_center_financial_fact','INSERT,UPDATE,DELETE,TRUNCATE,TRIGGER')
                    AND NOT has_any_column_privilege('public.data_center_financial_fact','INSERT,UPDATE')"""
            )
            pid, started, no_lock, no_write = cursor.fetchone()
            _require(
                no_lock is True and no_write is True, "Q3 reader has publisher or fact privileges"
            )
        _require(read.as_of <= started <= stamp, "Q3 cutoff exceeds PostgreSQL snapshot")
        head = _verify_history(access, history)
        pointer = CanonicalPublicationPointerModel.objects.get(
            dataset_key=DATASET, publication_key=s.publication_key
        )
        request = r.request
        if (
            pointer.publication_id is None
            or str(pointer.publication_id) != request.candidate_publication_id
            or pointer.publication_hash != request.candidate_publication_hash
            or pointer.activation_id != request.activation_id
            or pointer.updated_at > read.as_of
        ):
            raise NavExecutionError("Q3 activation or pointer differs")
        selected = PublicationReadScope()
        gate = (
            _daily_gate(access, selected)
            if r.date_contract is not None
            else _publication_gate(DATASET, s.publication_key, now=read.as_of, read_scope=selected)
        )
        if (
            gate is None
            or gate.get("must_not_use_for_decision") is not False
            or not selected.versioned_evidence
        ):
            raise ValueError("Q3 current policy or freshness rejected this release")
        p = CanonicalPublicationModel.objects.get(publication_id=pointer.publication_id)
        _require(
            p.members_sealed_at is not None
            and p.members_sealed_at <= read.as_of
            and p.member_manifest_hash
            == publication_member_manifest_hash(selected.members, policy_identity=p.policy_version)
            and str(p.run_id) == str(read.run_id)
            and not selected.blocks
            and tuple(sorted(selected.members, key=lambda m: m.natural_key)) == candidate.members,
            "Q3 member seal differs",
        )
        _, pending = _reader(access).verify_research_inputs(read, r.index_sha256)
        return _Snapshot(
            pid, writer_pid, pointer.pointer_id, pointer.updated_at, head, gate, pending
        )


def read_research_financial_group(access: ResearchFinancialAccess) -> dict[str, dict[str, object]]:
    """Reopen the entire approved group once. History owns its separate RC transactions."""
    _require(type(access) is ResearchFinancialAccess, "missing research access")
    _require(
        connection.vendor == "postgresql"
        and not connection.in_atomic_block
        and connection.get_autocommit(),
        "independent PostgreSQL read required",
    )
    candidate = access.candidate()
    read = access.evidence
    before = _snapshot(access, candidate)
    reader = _reader(access)
    r = access.release.scope
    with research_calendar(r.book.digest, r.reader_role):
        reader._verify_current_calendars(read)
        request = FinancialV3FactVerificationRequest(
            Purpose.POINT_IN_TIME_READ, known_at=read.as_of
        )
        result: dict[str, dict[str, object]] = {}
        for code in access.release.scope.codes:
            group = [(repo, fact) for repo, fact in before.pending if fact.asset_code == code]
            pks = tuple(
                m.fact_pk for m in candidate.members if m.natural_key.split(":", 1)[0] == code
            )
            _require(len(group) == len(pks) == 10, "incomplete Q3 issuer")
            facts = group[0][0].get_facts(
                code,
                limit=10,
                end=cn_market_date_from_observation(read.as_of),
                fact_pks=pks,
                knowledge_cutoff=read.as_of,
                verification_request=request,
            )
            _require(
                len(facts) == 10
                and {f.metric_code: f for f in facts} == {f.metric_code: f for _, f in group},
                "Q3 PIT member drift",
            )
            result[code] = {
                **before.gate,
                "asset_code": code,
                "freshness_scope": "asset",
                "rows": [f.to_dict() for f in facts],
            }
        reader._verify_current_calendars(read)
    _require(_snapshot(access, candidate) == before, "research publication changed during read")
    return result
