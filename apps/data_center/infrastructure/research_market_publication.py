"""Controlled publication and independent re-read of one confirmed research market."""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from typing import Literal

from django.db import transaction

from apps.data_center.application.current_publication_candidate import CurrentPublicationDataset
from apps.data_center.application.current_publication_evidence import (
    current_publication_evidence_blocked_reason,
)
from apps.data_center.application.current_publication_rebuild import (
    CurrentPublicationRebuildUseCase,
)
from apps.data_center.application.current_publication_staging import (
    CurrentPublicationStageCommand,
    CurrentPublicationStagedCandidate,
    CurrentPublicationStageRawAuditBinding,
    CurrentPublicationStagingUseCase,
)
from apps.data_center.application.personal_research_nav_execution import _require, _uuid
from apps.data_center.application.publication_activation import (
    ActivateCanonicalPublicationGroupUseCase,
    PublicationActivationAuthorityFence,
    PublicationActivationGroupAuditWriter,
    PublicationActivationGroupRequest,
)
from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    publication_member_manifest_hash,
)
from apps.data_center.application.research_table_settlement import TableMandate
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    PublicationFactReference,
    PublicationMember,
)
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.domain.raw_audit_manifest import CandidateRawAuditManifest
from core.integration.data_center_audit import AuditScopeRef, read_data_center_audit_snapshot

from .candidate_raw_audit_manifest_repository import DjangoCandidateRawAuditManifestRepository
from .candidate_raw_audit_metadata_resolver import DjangoCandidateRawAuditMetadataResolver
from .catalog_runtime_repositories import DatasetContractRepository
from .control_plane_repositories import CanonicalPublicationRepository
from .current_publication_staging_repository import DjangoCurrentPublicationStagingRepository
from .personal_research_quote_writer import QuoteHistoryReader
from .publication_group_activation_repository import DjangoPublicationActivationGroupRepository
from .publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    CoverageSnapshotModel,
)
from .publication_policy_repository import PublicationPolicyRepository
from .research_market_read import ConfirmedResearchMarket, _open_confirmed_market
from .research_market_source import ResearchMarketSource, check_research_members, research_facts
from .research_table_writer import TableHistoryReader


@dataclass(frozen=True, slots=True)
class PublishedResearchMarket:
    """One matched publication group. The underlying research-only restriction still applies."""

    market: ConfirmedResearchMarket
    publications: tuple[CanonicalPublication, ...]
    members: tuple[PublicationMember, ...]

    @property
    def must_not_use_for_decision(self) -> Literal[True]:
        """This dedicated publication never grants decision or trading privileges."""
        return self.market.must_not_use_for_decision


@dataclass(frozen=True, slots=True)
class _Selection:
    dataset: str
    market: ConfirmedResearchMarket
    audits: tuple[CurrentPublicationStageRawAuditBinding, ...]

    @property
    def codes(self) -> tuple[str, ...]:
        return tuple(
            sorted(
                r.asset_code
                for r in self.market.rows
                if self.dataset != "equity.valuation.fact" or r.valuation is not None
            )
        )

    def _references(self, asset_codes: tuple[str, ...]) -> list[PublicationFactReference]:
        _require(asset_codes == self.codes, "incomplete research pool")
        return sorted(
            (f.reference for f in research_facts(self.market, self.dataset)),
            key=lambda ref: ref.natural_key,
        )

    def list_current_publication_candidates(
        self, asset_codes: tuple[str, ...]
    ) -> list[PublicationFactReference]:
        """Select only the already-confirmed operation, never query latest prices."""
        _require(self.dataset != "equity.valuation.fact", "valuation audit source missing")
        return self._references(asset_codes)

    def list_audited_valuation_candidates(
        self,
        asset_codes: tuple[str, ...],
        audit_sources: Mapping[str, str],
        observation_date: date | None,
    ) -> list[PublicationFactReference]:
        """Restrict valuation to the exact original daily_basic batch."""
        _require(
            self.dataset == "equity.valuation.fact"
            and observation_date == self.market.day
            and audit_sources
            == {a.reference.ingested_run_id: a.expected_source_type for a in self.audits},
            "research valuation lineage mismatch",
        )
        return self._references(asset_codes)


def _selections(market: ConfirmedResearchMarket) -> tuple[_Selection, ...]:
    return (
        _Selection("equity.quote.snapshot", market, market.quote_audits),
        _Selection("equity.price.bar", market, market.price_audits),
        _Selection("equity.valuation.fact", market, market.valuation_audits),
    )


def stage_research_market(
    *,
    operation_id: str,
    archive: TableHistoryReader,
    quote_archive: QuoteHistoryReader,
    run_id: str,
    task_attempt_id: str,
    created_by: str,
) -> tuple[CurrentPublicationStagedCandidate, ...]:
    """Atomically stage the entire applicable pool under its isolated table operation."""
    _require(_uuid(run_id), "invalid research staging run")
    source = ResearchMarketSource(operation_id, archive, quote_archive)
    with transaction.atomic(using="default", durable=True):
        at = source.verify()
        store = DjangoCurrentPublicationStagingRepository(research=source)
        staged = []
        for selection in _selections(source.market):
            key = selection.dataset
            table = research_facts(source.market, key)[0].reference.fact_table
            staging = CurrentPublicationStagingUseCase(
                rebuilder=CurrentPublicationRebuildUseCase(
                    dataset=CurrentPublicationDataset(key, table, created_by),
                    candidate_repository=selection,
                    publication_repository=CanonicalPublicationRepository(),
                    policy_repository=PublicationPolicyRepository(),
                    publication_key=source.key,
                ),
                raw_audit_resolver=DjangoCandidateRawAuditMetadataResolver(),
                repository=store,
            )
            staged.append(
                staging.execute(
                    CurrentPublicationStageCommand(
                        selection.codes,
                        at,
                        run_id,
                        task_attempt_id,
                        selection.audits,
                        required_observation_date=source.market.day,
                        require_price_session_original=key == "equity.price.bar",
                        expected_valuation_gaps=() if key == "equity.valuation.fact" else None,
                    )
                )
            )
        source.check_archives()
        return tuple(staged)


def activate_research_market(
    *,
    operation_id: str,
    archive: TableHistoryReader,
    quote_archive: QuoteHistoryReader,
    request: PublicationActivationGroupRequest,
    audit_writer: PublicationActivationGroupAuditWriter,
    authority_fence: PublicationActivationAuthorityFence,
    authority_proof: object,
) -> tuple[CanonicalPublication, ...]:
    """Consume an independently approved request through the standard full Account fence."""
    source = ResearchMarketSource(operation_id, archive, quote_archive)
    return ActivateCanonicalPublicationGroupUseCase(
        DjangoPublicationActivationGroupRepository(research=source)
    ).execute(
        request,
        audit_writer=audit_writer,
        authority_fence=authority_fence,
        authority_proof=authority_proof,
    )


def _verify_manifest(
    pub: CanonicalPublication, selection: _Selection, scope: AuditScopeRef, at: datetime
) -> CandidateRawAuditManifest:
    manifest = DjangoCandidateRawAuditManifestRepository().get_by_publication_id(pub.publication_id)
    if manifest is None:
        raise ValueError("research publication manifest missing")
    _require(
        manifest.publication_id == pub.publication_id
        and manifest.publication_hash == pub.publication_hash
        and manifest.dataset_key == pub.dataset_key
        and manifest.publication_key == pub.publication_key
        and manifest.run_id == pub.run_id
        and manifest.raw_audits
        == DjangoCandidateRawAuditMetadataResolver().resolve(
            selection.audits, dataset_key=selection.dataset
        ),
        "research raw audit manifest differs",
    )
    matches = [
        pair.event
        for pair in read_data_center_audit_snapshot(
            stream_id=f"data.publication:{pub.dataset_key}", scope=scope, using="default", as_of=at
        )
        if pair.event.correlations.publication_id == pub.publication_id
    ]
    expected_refs = (
        (
            "candidate_raw_audit_manifest",
            manifest.manifest_id,
            manifest.manifest_version,
            manifest.manifest_hash,
        ),
        *(("raw_audit", r.raw_audit_id, r.version, r.content_hash) for r in manifest.raw_audits),
        ("canonical_publication", pub.publication_id, pub.policy_version, pub.publication_hash),
    )
    _require(
        len(matches) == 1
        and tuple(
            (r.artifact_type, r.artifact_id, r.artifact_version, r.content_hash)
            for r in matches[0].evidence_refs
        )
        == expected_refs
        and matches[0].event_type == "data.publication.published"
        and matches[0].publication_id == pub.publication_id
        and matches[0].dataset_key == pub.dataset_key
        and matches[0].recorded_at == pub.published_at
        and matches[0].occurred_at == pub.as_of
        and matches[0].correlations.run_id == pub.run_id
        and matches[0].detail.get("publication_key") == pub.publication_key
        and matches[0].detail.get("publication_hash") == pub.publication_hash
        and matches[0].detail.get("raw_audit_manifest")
        == {
            "manifest_id": manifest.manifest_id,
            "manifest_version": manifest.manifest_version,
            "manifest_hash": manifest.manifest_hash,
            "raw_audit_count": manifest.raw_audit_count,
            "raw_audit_hash": manifest.raw_audit_hash,
        },
        "research publication audit mismatch",
    )
    return manifest


def _read_group(
    market: ConfirmedResearchMarket, m: TableMandate, as_of: datetime, at: datetime
) -> PublishedResearchMarket:
    key = "research-" + market.table_operation_id
    publications = []
    all_members: list[PublicationMember] = []
    group = set()
    for selection in _selections(market):
        dataset = selection.dataset
        pointer = CanonicalPublicationPointerModel._default_manager.using("default").get(
            dataset_key=dataset, publication_key=key
        )
        if (
            not pointer.activation_id
            or pointer.publication_id is None
            or not pointer.publication_hash
        ):
            raise ValueError("research pointer missing")
        row = CanonicalPublicationModel._default_manager.using("default").get(
            dataset_key=dataset,
            publication_key=key,
            publication_id=pointer.publication_id,
            publication_hash=pointer.publication_hash,
        )
        pub = row.to_domain()
        members = tuple(CanonicalPublicationRepository().list_members(pub.publication_id))
        hashes = check_research_members(market, members, frozenset((dataset,)))
        policy = PublicationPolicyRepository().get_active(dataset)
        contract = DatasetContractRepository().get_active_for_execution(dataset)
        coverage = CoverageSnapshotModel._default_manager.using("default").get(
            publication_id=row.publication_id
        )
        size = len(selection.codes)
        _require(
            policy is not None
            and policy.uses_versioned_evidence
            and contract is not None
            and policy.dataset == contract.key
            and bool(pub.run_id)
            and not pub.scope_blocks
            and not pub.conflict_count
            and row.members_sealed_at is not None
            and pub.published_at is not None
            and row.members_sealed_at <= pub.published_at
            and pub.publication_id
            == current_publication_id_for_hash(dataset, key, pub.publication_hash)
            and row.member_manifest_hash
            == publication_member_manifest_hash(members, policy_identity=pub.policy_version)
            and size
            == coverage.requested_count
            == coverage.eligible_count
            == coverage.selected_count
            == pub.coverage.requested_count
            == pub.coverage.eligible_count
            == pub.coverage.selected_count
            and coverage.missing_count
            == coverage.conflict_count
            == pub.coverage.missing_count
            == pub.coverage.conflict_count
            == 0,
            "research publication identity, policy, seal or coverage differs",
        )
        reason = current_publication_evidence_blocked_reason(
            pub, policy=policy, members=members, fact_content_hashes=hashes, knowledge_cutoff=as_of
        )
        _require(reason is None, reason or "research publication blocked")
        manifest = _verify_manifest(
            pub, selection, AuditScopeRef(m.book.tenant_id, m.book.owner_id), at
        )
        group.add((pointer.activation_id, pub.run_id, pub.published_at, manifest.task_attempt_id))
        publications.append(pub)
        all_members.extend(members)
    _require(len(group) == 1, "research pointers belong to different activations")
    return PublishedResearchMarket(market, tuple(publications), tuple(all_members))


@contextmanager
def open_published_research_market(
    *,
    operation_id: str,
    archive: TableHistoryReader,
    quote_archive: QuoteHistoryReader,
    as_of: datetime,
) -> Iterator[PublishedResearchMarket]:
    """Consume the three effective pointers inside one independent, read-only T snapshot."""
    with _open_confirmed_market(
        operation_id=operation_id, archive=archive, quote_archive=quote_archive
    ) as (market, m, at):
        _require(
            as_of.utcoffset() is not None
            and as_of <= at
            and cn_market_date_from_observation(as_of) == market.day,
            "research cutoff is not knowable for the requested session",
        )
        yield _read_group(market, m, as_of, at)
