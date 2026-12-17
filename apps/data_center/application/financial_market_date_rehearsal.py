"""Build and recheck isolated full-market date candidates without a publication port."""

from __future__ import annotations

import hashlib
import json
from dataclasses import asdict, dataclass, fields, replace
from datetime import datetime
from decimal import Decimal
from typing import Protocol
from uuid import UUID

from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.financial_e1_execution_plan import FinancialE1PinnedExecutionPlan
from apps.data_center.domain.financial_market_dates import (
    MarketCalendar,
    MarketDateContract,
    MarketDateFact,
    MarketFiling,
)
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryBinding,
    FinancialScopeDiscoveryCandidate,
)
from apps.data_center.domain.numeric_tolerance import NumericTolerancePolicyV2

from .current_publication_candidate import (
    CurrentPublicationCandidateSnapshot,
    CurrentPublicationDataset,
    CurrentPublicationPreview,
    build_current_publication_candidate_snapshot,
)
from .financial_capacity_models import FinancialCapacityBinding, NativeFinancialCapacityEvidence


@dataclass(frozen=True, slots=True)
class MarketNativePair:
    """Two distinct execution originals, in the roles established by the pinned plan."""

    plan: FinancialE1PinnedExecutionPlan
    evidence: NativeFinancialCapacityEvidence

    def verify_ledger(self, facts: list[MarketDateFact]) -> dict[str, object]:
        """Compare the independently pinned file and reproduce the writer's forecast."""
        pin = self.plan
        if type(pin) is not FinancialE1PinnedExecutionPlan:
            raise ValueError("A separately pinned market execution plan is required")
        pin.__post_init__()
        pin.official_source_profile_pin.__post_init__()
        plan = pin.discovery_plan
        plan.__post_init__()
        item = self.evidence
        item.__post_init__()
        if item.plan_sha256 != pin.plan_file_sha256:
            raise ValueError("Market ledger and independently pinned plan differ")
        # Recreate the native writer's forecast_digest from verified observations,
        # without relying on a stored forecast or rounding its decimal representation.
        rows = []
        for fact in facts:
            row = fact.witness.financial_row
            artifact = row.artifact_reference
            rows.append(
                (
                    row.asset_code,
                    row.period_end.isoformat(),
                    row.period_type.value,
                    row.metric_code,
                    fact.reference.source,
                    str(Decimal(fact.observation.canonical_value)),
                    fact.unit,
                    row.native_row_id,
                    str(artifact.capture_id),
                    artifact.body_sha256,
                    fact.witness.available_at.isoformat(),
                )
            )
        encoded = json.dumps(sorted(rows), separators=(",", ":")).encode()
        if hashlib.sha256(encoded).hexdigest() != item.forecast_sha256:
            raise ValueError("Market facts differ from the native forecast")
        return {
            "ledger": item.to_dict(),
            "account": pin.simulated_account_id,
            "profile": asdict(pin.official_source_profile_pin),
            "selection": plan.selection_sha256,
            "main_notice": plan.main_notice_contract.content_hash,
        }


@dataclass(frozen=True, slots=True)
class MarketDateBackend:
    """Database session that actually reopened the evidence for one comparison."""

    pid: int
    database: str
    database_oid: int
    role: str
    session_role: str

    def __post_init__(self) -> None:
        """Require a concrete backend and database identity."""
        if any(type(v) is not int or v <= 0 for v in (self.pid, self.database_oid)) or any(
            type(s) is not str or not s.strip()
            for s in (self.database, self.role, self.session_role)
        ):
            raise ValueError("Invalid market evidence reader identity")


class MarketDateEvidenceReader(Protocol):
    """Trusted read port for a fresh retained-body, approval and row comparison."""

    def reopen(self, read: MarketDateRead) -> MarketDateBackend:
        """Reject a mismatch and return the verified session only after all checks pass."""
        ...


@dataclass(frozen=True, slots=True)
class MarketDateRead:
    """One isolated input set and the evidence reader supplied by trusted composition."""

    binding: FinancialCapacityBinding
    scope: FinancialScopeDiscoveryCandidate
    active_codes: tuple[str, ...]
    active_policy: PublicationPolicy
    matrix: NumericTolerancePolicyV2
    run_id: UUID
    as_of: datetime
    filings: tuple[MarketFiling, ...]
    facts: tuple[MarketDateFact, ...]
    calendars: tuple[MarketCalendar, ...]
    pairs: tuple[MarketNativePair, ...]
    reader: MarketDateEvidenceReader
    resolution_calendars: tuple[MarketCalendar, ...] = ()

    def verify_pairs(self) -> list[dict[str, object]]:
        """Bind each qualified observation to its original endpoint, audit and manifest ordinal."""
        if len(self.pairs) != len(self.active_codes):
            raise ValueError("Incomplete market execution evidence")
        groups: dict[str, list[MarketDateFact]] = {code: [] for code in self.active_codes}
        for fact in self.facts:
            groups[fact.witness.financial_row.asset_code].append(fact)
        captures: set[str] = set()
        audits = {
            str(n)
            for i in self.scope.items
            for n in (i.financial_raw_audit_id, i.source_time_raw_audit_id)
        }
        sealed: list[dict[str, object]] = []
        accounts: set[int] = set()
        plans: set[str] = set()
        for ordinal, pair in enumerate(
            sorted(self.pairs, key=lambda p: p.evidence.manifest_ordinal)
        ):
            code = self.active_codes[ordinal]
            group = groups[code]
            sealed.append(pair.verify_ledger(group))
            plan, item = pair.plan.discovery_plan, pair.evidence
            accounts.add(pair.plan.simulated_account_id)
            if len(accounts) != 1 or item.plan_sha256 in plans:
                raise ValueError("Mixed market accounts or repeated execution plan")
            plans.add(item.plan_sha256)
            if (
                item.asset_code != code
                or item.manifest_ordinal != ordinal
                or item.missing_metrics
                or item.stored != len(group)
                or item.announcement_date != self.scope.items[ordinal].announcement_date
                or plan.provider_id != self.binding.provider_id
                or plan.provider_name != self.binding.provider_name
                or plan.asset_code != code
                or set(plan.qualification_identities)
                != {f.entry.qualification.identity for f in group}
            ):
                raise ValueError("Market native plan, ledger, or endpoint coverage changed")
            endpoints = {
                plan.main_request.endpoint: item.main,
                plan.balance_request.endpoint: item.balance,
            }
            if {f.entry.qualification.endpoint for f in group} != endpoints.keys():
                raise ValueError("Both native endpoint witnesses are required")
            for endpoint in endpoints.values():
                if endpoint.capture_id in captures or endpoint.raw_audit_id in audits:
                    raise ValueError("Reused native endpoint capture or audit")
                captures.add(endpoint.capture_id)
                audits.add(endpoint.raw_audit_id)
            for fact in group:
                witness = fact.witness
                row = witness.financial_row
                calendar = witness.availability.calendar
                artifact = row.artifact_reference
                original = endpoints[fact.entry.qualification.endpoint]
                if (
                    plan.period_end != row.period_end
                    or plan.exchange != calendar.exchange
                    or plan.calendar_dataset_key != calendar.dataset_key
                    or str(artifact.capture_id) != original.capture_id
                    or artifact.body_sha256 != original.body_sha256
                    or artifact.body_size_bytes != original.body_size_bytes
                ):
                    raise ValueError("Native original differs from its qualified endpoint")
        return sealed


@dataclass(frozen=True, slots=True)
class MarketDateRehearsal:
    """Comparison material only, never a capacity receipt or production approval."""

    snapshot: CurrentPublicationCandidateSnapshot
    digest: str
    backend: MarketDateBackend


def rehearse_market_dates(read: MarketDateRead) -> MarketDateRehearsal:
    """Require isolated discovery and execution identities before preparing a candidate."""
    binding = read.binding
    if (
        type(binding) is not FinancialCapacityBinding
        or binding.environment != "isolated"
        or not binding.execution_identity_sha256
        or binding.publication_policy_sha256 != read.active_policy.content_hash
        or any(
            getattr(read.scope.binding, f.name) != getattr(binding, f.name)
            for f in fields(FinancialScopeDiscoveryBinding)
        )
    ):
        raise ValueError("Market date rehearsal requires the exact isolated capacity binding")
    binding.__post_init__()
    proof = MarketDateContract.verify(
        scope=read.scope,
        active_codes=read.active_codes,
        active_policy=read.active_policy,
        matrix=read.matrix,
        run_id=read.run_id,
        as_of=read.as_of,
        filings=read.filings,
        facts=read.facts,
        calendars=read.calendars,
        resolution_calendars=read.resolution_calendars,
    )
    pairs = read.verify_pairs()
    refs = proof.references
    count = len(read.active_codes)
    dataset = CurrentPublicationDataset(
        proof.policy.dataset.value, refs[0].fact_table, "financial-market-date-rehearsal"
    )
    preview = CurrentPublicationPreview(
        dataset.dataset_key,
        count,
        count,
        len(refs),
        (),
        (),
        min(r.observed_at for r in refs),
        max(r.observed_at for r in refs),
    )
    snapshot = build_current_publication_candidate_snapshot(
        dataset=dataset,
        publication_key="current",
        asset_codes=read.active_codes,
        references=refs,
        preview=preview,
        policy=proof.policy,
        published_at=read.as_of,
        run_id=str(read.run_id),
        scope_exclusions=(),
        suspension_scope_allowed=False,
    )
    payload = [
        binding.to_dict(),
        read.scope.manifest_sha256,
        read.matrix.identity,
        str(read.run_id),
        read.as_of.isoformat(),
        proof.policy.identity,
        proof.evidence_sha256,
        pairs,
        snapshot.publication.publication_hash,
    ]
    digest = hashlib.sha256(
        json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()
    backend = read.reader.reopen(read)
    if type(backend) is not MarketDateBackend:
        raise ValueError("Market evidence reader did not verify a snapshot")
    return MarketDateRehearsal(snapshot, digest, backend)


def verify_market_date_readback(expected: MarketDateRehearsal, reopened: MarketDateRead) -> None:
    """Rebuild the entire evidence seal and member snapshot from a separate source read."""
    actual = rehearse_market_dates(reopened)
    if actual.digest != expected.digest or actual.snapshot != expected.snapshot:
        raise ValueError("Isolated market date readback differs from the candidate")
    if (
        actual.backend.pid == expected.backend.pid
        or replace(actual.backend, pid=expected.backend.pid) != expected.backend
    ):
        raise ValueError("An independent backend in the same database and role is required")
