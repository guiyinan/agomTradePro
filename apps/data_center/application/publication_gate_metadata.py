"""Stable metadata projection for current-publication decision gates."""

from __future__ import annotations

from collections.abc import Callable

from apps.data_center.domain.contracts import DatasetContractAmbiguousError, PublicationPolicy
from apps.data_center.domain.control_plane import CanonicalPublication
from apps.data_center.domain.execution_quotes import CURRENT_ACTIVE_CONTRACT_RESOLUTION
from apps.data_center.domain.protocols import DatasetContractRepositoryProtocol


def publication_gate_metadata(
    publication: CanonicalPublication,
    *,
    requested_dataset_key: str,
    requested_publication_key: str,
) -> dict[str, object]:
    """Project publication identity, scope, policy, and business outcome."""

    publication_as_of = publication.as_of
    gate: dict[str, object] = {
        "publication_id": publication.publication_id,
        "dataset_key": getattr(publication, "dataset_key", requested_dataset_key),
        "publication_key": getattr(publication, "publication_key", requested_publication_key),
        "publication_hash": publication.publication_hash,
        "published_at": publication.published_at.isoformat() if publication.published_at else None,
        "as_of": publication_as_of.isoformat() if publication_as_of else None,
        "must_not_use_for_decision": publication.must_not_use_for_decision,
        "blocked_reason": publication.blocked_reason,
        "policy_identity": publication.policy_version,
        "policy_version": publication.policy_version,
        "selected_source": publication.selected_source,
        "publication_run_id": publication.run_id,
        "coverage_requested_count": publication.coverage.requested_count,
        "coverage_eligible_count": publication.coverage.eligible_count,
        "coverage_selected_count": publication.coverage.selected_count,
        "coverage_missing_count": publication.coverage.missing_count,
        "publication_outcome": ("partial" if publication.coverage.missing_count else "success"),
    }
    if requested_publication_key == "execution":
        gate.update(
            contract_version="",
            schema_version="",
            contract_resolution=CURRENT_ACTIVE_CONTRACT_RESOLUTION,
            execution_freshness_seconds=None,
        )
    return gate


def publication_freshness_seconds(
    gate: dict[str, object],
    *,
    dataset_key: str,
    publication_key: str,
    active_policy: PublicationPolicy | None,
    repository: Callable[[], DatasetContractRepositoryProtocol],
) -> int | None:
    """Select the active contract TTL and record exact execution metadata or a blocking reason."""

    try:
        contract_repository = repository()
        if publication_key == "execution":
            contract = contract_repository.get_active_for_execution(dataset_key)
        else:
            contract = contract_repository.get_active(dataset_key)
    except (OverflowError, TypeError, ValueError) as error:
        if publication_key != "execution":
            raise
        gate.update(
            must_not_use_for_decision=True,
            blocked_reason=(
                "execution_catalog_contract_ambiguous"
                if isinstance(error, DatasetContractAmbiguousError)
                else "execution_catalog_contract_invalid"
            ),
            freshness_status="invalid",
        )
        return None
    if publication_key == "execution":
        if active_policy is None or (
            contract is not None and contract.key != active_policy.dataset
        ):
            gate.update(
                must_not_use_for_decision=True,
                blocked_reason="execution_contract_policy_version_mismatch",
                freshness_status="invalid",
            )
            return None
        max_age_seconds = contract.execution_freshness_seconds if contract is not None else None
        gate.update(
            contract_version=(contract.key.contract_version if contract is not None else ""),
            schema_version=(contract.key.schema_version if contract is not None else ""),
            contract_resolution=CURRENT_ACTIVE_CONTRACT_RESOLUTION,
            execution_freshness_seconds=max_age_seconds,
        )
    else:
        max_age_seconds = contract.freshness_seconds if contract is not None else None
    if max_age_seconds is None:
        gate.update(
            must_not_use_for_decision=True,
            blocked_reason="publication_freshness_policy_missing",
            freshness_status="unverified",
        )
        return None
    return max_age_seconds


__all__ = ["publication_freshness_seconds", "publication_gate_metadata"]
