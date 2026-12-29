"""Immutable member persistence and exact normalized fact evidence reads."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import replace
from uuid import UUID

from django.db import models, transaction

from apps.data_center.application.publication_utils import (
    current_publication_id_for_hash,
    member_reference,
    publication_hash,
)
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    PublicationMember,
    PublicationState,
)
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.domain.publication_snapshot_policy import validate_publication_snapshot_policy

from .financial_decision_evidence_codec import (
    FinancialDecisionEvidenceCodecError,
    decode_financial_decision_evidence,
)
from .financial_fact_write_guard import FinancialFactProvenanceConflictError
from .market_structure_snapshot import MARKET_STRUCTURE_DATASET, verify_market_structure_members
from .models import FinancialFactModel, PriceBarModel
from .price_session_evidence import verified_price_session_pks
from .publication_fact_evidence import financial_v3_body_scope, stored_fact_evidence
from .publication_fact_identity import (
    build_publication_fact_identity,
    publication_fact_model_registry,
)
from .publication_models import (
    CanonicalPublicationModel,
    CanonicalPublicationPointerModel,
    CoverageSnapshotModel,
    PublicationMemberModel,
)
from .publication_policy_repository import PublicationPolicyRepository

_MAX_BIG_AUTO_FIELD_PK: int = (1 << 63) - 1


def guard_nav_slot(
    publication: CanonicalPublication, members: Sequence[PublicationMember]
) -> CanonicalPublication | None:
    """Serialize first writes and acknowledge only a verified unactivated retry."""
    if publication.published_at is None:
        raise ValueError("Published publication requires published_at")
    # A first insert has no publication row to lock. The atomic writer already
    # holds the policy lock for p2. Legacy NAV writes need the same fence.
    policy = None
    if not publication.policy_version.startswith("p2:"):
        policy = PublicationPolicyRepository().get_locked_active(publication.dataset_key)
        if policy is None or policy.identity != publication.policy_version:
            raise ValueError("Publication active policy changed before publication commit")
        validate_publication_snapshot_policy(policy, publication, members=members)

    # A retry must match both the upsert key and the unique scope/hash slot.
    # Looking up the digest alone would allow a damaged header to be rewritten.
    slot = models.Q(
        dataset_key=publication.dataset_key,
        publication_key=publication.publication_key,
        publication_hash=publication.publication_hash,
    )
    row = (
        CanonicalPublicationModel._default_manager.select_for_update()
        .filter(slot | models.Q(publication_id=UUID(publication.publication_id)))
        .first()
    )
    if row is None:
        if policy is not None:
            validate_publication_evidence(policy, members, published_at=publication.published_at)
        return None
    # get_current is intentionally pointer-only. This receipt must never
    # activate the snapshot or advance its original run and timestamps.
    full_id = current_publication_id_for_hash(
        publication.dataset_key, publication.publication_key, publication.publication_hash
    )
    if (
        str(row.publication_id) != publication.publication_id
        or row.publication_hash != publication.publication_hash
        or (publication.publication_id == full_id) != (publication.coverage.missing_count == 0)
        or row.state != PublicationState.PUBLISHED.value
        or row.members_sealed_at is not None
        or row.member_manifest_hash
        or row.superseded_at is not None
        or row.reinstated_at is not None
        or row.must_not_use_for_decision
        or row.blocked_reason
        or row.published_at is None
        or row.published_at > publication.published_at
        or CanonicalPublicationPointerModel._default_manager.filter(
            dataset_key=row.dataset_key, publication_key=row.publication_key
        ).exists()
    ):
        raise ValueError("fund_nav_replay_scope_mismatch")
    original = row.to_domain()
    coverage = (
        CoverageSnapshotModel._default_manager.select_for_update()
        .filter(publication_id=row.publication_id)
        .first()
    )
    expected = replace(publication.coverage, generated_at=row.published_at)
    # The header reconstructs coverage_id from publication_id. Check the real
    # coverage row separately before comparing that normalized read model.
    if coverage is None or coverage.to_domain() != expected:
        raise ValueError("fund_nav_replay_scope_mismatch")
    if original != replace(
        publication,
        coverage=replace(expected, coverage_id=publication.publication_id),
        run_id=original.run_id,
        published_at=row.published_at,
    ):
        raise ValueError("fund_nav_replay_scope_mismatch")
    frozen = PublicationMemberModel._default_manager.select_for_update().filter(
        publication_id=row.publication_id
    )
    if {item.to_domain() for item in frozen} != set(members):
        raise ValueError("fund_nav_replay_scope_mismatch")
    if policy is not None:
        validate_publication_evidence(policy, members, published_at=row.published_at)
    return original


def lock_rollback_target(target_id: UUID) -> CanonicalPublicationModel | None:
    """Lock a rollback target and prove NAV facts on both restore and replay."""
    headers = CanonicalPublicationModel._default_manager.select_for_update().filter(
        publication_id=target_id
    )
    other = headers.exclude(dataset_key="fund.nav").first()
    if other is not None:
        return other

    # Match the NAV writer's fact -> header -> member lock order. Discover
    # keys without locks, then reject any change while waiting for the facts.
    rows = PublicationMemberModel._default_manager.filter(publication_id=target_id).order_by(
        "member_id"
    )
    try:
        members = tuple(row.to_domain() for row in rows)
        if any(member.dataset_key != "fund.nav" for member in members):
            raise ValueError("Unexpected rollback member dataset")
        hashes = publication_fact_content_hashes(members, lock_rows=True)
    except (TypeError, ValueError) as exc:
        raise ValueError("fund_nav_rollback_evidence_mismatch") from exc

    target = headers.filter(dataset_key="fund.nav").first()
    if target is None:
        return None
    if (
        not members
        or len(members) != target.member_count
        or len(hashes) != len(members)
        or any(hashes.get((m.fact_table, m.fact_pk)) != m.fact_content_hash for m in members)
        or tuple(row.to_domain() for row in rows.select_for_update()) != members
    ):
        raise ValueError("fund_nav_rollback_evidence_mismatch")
    references = [member_reference(m) for m in sorted(members, key=lambda m: m.natural_key)]
    version = target.policy_version
    digest = publication_hash(
        references, policy_identity=version if version.startswith("p2:") else None
    )
    if target.scope_blocks or target.publication_hash != digest:
        raise ValueError("fund_nav_rollback_evidence_mismatch")
    return target


def require_generic_publication_writer(dataset_key: str) -> None:
    """Reject datasets that require a dedicated writer before generic persistence."""
    if dataset_key == "equity.price.limit":
        raise ValueError("Price-limit publications require their dedicated reference writer")
    if dataset_key == MARKET_STRUCTURE_DATASET:
        raise ValueError("R2 publication requires audited candidate activation")


@transaction.atomic
def add_immutable_publication_member(member: PublicationMember) -> PublicationMember:
    """Append or replay exact frozen content, never overwriting an existing member."""

    publication = (
        CanonicalPublicationModel._default_manager.select_for_update()
        .filter(publication_id=UUID(member.publication_id))
        .first()
    )
    if publication is None:
        raise ValueError("Publication member parent does not exist")
    if (
        publication.state != PublicationState.CANDIDATE.value
        or publication.members_sealed_at is not None
    ):
        raise ValueError("Publication member set is sealed")
    row, _created = PublicationMemberModel._default_manager.get_or_create(
        publication_id=UUID(member.publication_id),
        natural_key=member.natural_key,
        defaults={
            "member_id": UUID(member.member_id),
            "dataset_key": member.dataset_key,
            "source": member.source,
            "source_record_id": member.source_record_id,
            "fact_table": member.fact_table,
            "fact_pk": member.fact_pk,
            "observed_at": member.observed_at,
            "raw_payload_hash": member.raw_payload_hash,
            "quality_status": member.quality_status,
            "revision_number": member.revision_number,
            "available_at": member.available_at,
            "fetched_at": member.fetched_at,
            "source_published_at": member.source_published_at,
            "raw_payload_scope": member.raw_payload_scope,
            "fact_content_hash": member.fact_content_hash,
        },
    )
    restored = row.to_domain()
    if restored != member:
        raise ValueError("Publication member content is immutable")
    return restored


def publication_fact_content_hashes(
    members: Sequence[PublicationMember],
    *,
    lock_rows: bool = False,
) -> dict[tuple[str, str], str]:
    """Bind each frozen member to its exact stored fact, never to claimed provenance."""

    hashes, _ingested_run_ids = publication_fact_content_hashes_and_ingested_runs(
        members,
        lock_rows=lock_rows,
    )
    return hashes


def publication_fact_content_hashes_and_ingested_runs(
    members: Sequence[PublicationMember],
    *,
    lock_rows: bool = False,
) -> tuple[dict[tuple[str, str], str], dict[tuple[str, str], str | None]]:
    """Read exact fact hashes and ingestion identities with the same bounded queries."""

    if any(m.dataset_key == MARKET_STRUCTURE_DATASET for m in members):
        exact = verify_market_structure_members(members, lock_rows=lock_rows)
        return exact, dict.fromkeys(exact)

    dataset_models = publication_fact_model_registry()
    registry: dict[str, type[models.Model]] = {
        model._meta.db_table: model for model in dataset_models.values()
    }
    keys: dict[str, set[int]] = defaultdict(set)
    members_by_fact: dict[tuple[str, int], list[PublicationMember]] = defaultdict(list)
    for member in members:
        expected_model = dataset_models.get(member.dataset_key)
        if expected_model is None or member.fact_table != expected_model._meta.db_table:
            raise ValueError("Publication fact table is not registered")
        fact_pk = _normalize_fact_pk(member.fact_pk)
        keys[member.fact_table].add(fact_pk)
        members_by_fact[(member.fact_table, fact_pk)].append(member)
    hashes: dict[tuple[str, str], str] = {}
    ingested_run_ids: dict[tuple[str, str], str | None] = {}
    for table in sorted(keys):
        query = registry[table]._default_manager.all().order_by("pk")
        if lock_rows:
            query = query.select_for_update()
        rows = query.in_bulk(sorted(keys[table]))
        verified_prices = (
            verified_price_session_pks(
                row
                for pk, row in rows.items()
                if isinstance(row, PriceBarModel)
                and any(m.raw_payload_scope for m in members_by_fact[(table, pk)])
            )
            if registry[table] is PriceBarModel
            else set()
        )
        for pk, row in rows.items():
            ingested_run_id: object = getattr(row, "ingested_run_id", None)
            if ingested_run_id is not None and not isinstance(ingested_run_id, UUID):
                raise ValueError("Publication fact ingested_run_id is not a UUID")
            ingested_run_ids[(table, str(pk))] = (
                str(ingested_run_id) if isinstance(ingested_run_id, UUID) else None
            )
            matching = members_by_fact[(table, pk)]
            digest = _fact_hash_when_provenance_matches(
                matching, row, verified_price=pk in verified_prices
            )
            if digest is not None:
                hashes[(table, str(pk))] = digest
    return hashes, ingested_run_ids


def _normalize_fact_pk(fact_pk: str) -> int:
    """Convert one persisted integer primary key, rejecting ambiguous text."""

    if not isinstance(fact_pk, str) or not fact_pk or not fact_pk.isascii():
        raise ValueError("Publication fact primary key must be canonical decimal text")
    if not fact_pk.isdecimal() or (len(fact_pk) > 1 and fact_pk.startswith("0")):
        raise ValueError("Publication fact primary key must be canonical decimal text")
    normalized = int(fact_pk)
    if normalized < 1 or normalized > _MAX_BIG_AUTO_FIELD_PK or str(normalized) != fact_pk:
        raise ValueError("Publication fact primary key must be a positive integer")
    return normalized


def _fact_hash_when_provenance_matches(
    members: Sequence[PublicationMember],
    row: models.Model,
    *,
    verified_price: bool = False,
) -> str | None:
    """Hash once, rejecting matching-hash members with invented provenance."""

    try:
        identity = build_publication_fact_identity(members[0].dataset_key, row)
        evidence = stored_fact_evidence(
            row,
            require_verified_source_evidence=(
                members[0].dataset_key == "equity.financial.fact"
                and any(member.source_published_at is not None for member in members)
            ),
        )
        body_scope = evidence.raw_payload_scope
        if isinstance(row, PriceBarModel) and verified_price:
            body_scope = "batch_response_body"
        if (
            isinstance(row, FinancialFactModel)
            and row.numeric_schema == "native-decimal-v2"
            and any(member.raw_payload_scope for member in members)
        ):
            decision = decode_financial_decision_evidence(row.decision_evidence)
            if decision is not None and decision.source_time_witness_v3 is not None:
                body_scope = financial_v3_body_scope(row, decision)
    except (
        FinancialDecisionEvidenceCodecError,
        FinancialFactProvenanceConflictError,
        AttributeError,
        IndexError,
        TypeError,
        ValueError,
    ):
        return None
    for member in members:
        if member.fact_content_hash != evidence.fact_content_hash:
            continue
        # An older member can still carry the empty scope originally stored with the row.
        expected_scope = body_scope if member.raw_payload_scope else evidence.raw_payload_scope
        if (
            member.natural_key != identity.natural_key
            or member.source != identity.source
            or member.source_record_id != identity.source_record_id
            or member.observed_at != identity.observed_at
            or member.raw_payload_hash != identity.raw_payload_hash
            or member.quality_status != identity.quality_status
            or member.revision_number != identity.revision_number
            or member.available_at != evidence.available_at
            or member.fetched_at != evidence.fetched_at
            or member.source_published_at != evidence.source_published_at
            or member.raw_payload_scope != expected_scope
        ):
            return None
    return evidence.fact_content_hash
