"""Offline DATA-02 report types, canonical bytes and member identity digests."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import TypeAlias

from apps.data_center.domain.contracts import PublicationPolicy
from apps.data_center.domain.control_plane import PublicationFactReference, PublicationScopeBlock
from apps.data_center.domain.numeric_tolerance import (
    NumericToleranceComparison,
    NumericTolerancePolicy,
    NumericTolerancePolicyV2,
)

TolerancePolicy: TypeAlias = NumericTolerancePolicy | NumericTolerancePolicyV2


def evidence_utc_text(value: datetime) -> str:
    """Use the same UTC representation for approvals and evidence timestamps."""

    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _optional_time_text(value: datetime | None) -> str | None:
    return value.isoformat() if value is not None else None


def _reference_to_dict(reference: PublicationFactReference) -> dict[str, object]:
    return {
        "available_at": _optional_time_text(reference.available_at),
        "fact_content_hash": reference.fact_content_hash,
        "fact_pk": reference.fact_pk,
        "fact_table": reference.fact_table,
        "fetched_at": _optional_time_text(reference.fetched_at),
        "natural_key": reference.natural_key,
        "observed_at": reference.observed_at.isoformat(),
        "quality_status": reference.quality_status,
        "raw_payload_hash": reference.raw_payload_hash,
        "raw_payload_scope": reference.raw_payload_scope,
        "revision_number": reference.revision_number,
        "source": reference.source,
        "source_published_at": _optional_time_text(reference.source_published_at),
        "source_record_id": reference.source_record_id,
    }


def member_identity_hash(members: tuple[PublicationFactReference, ...]) -> str:
    """Hash the canonical ordered member representations used in the report."""

    payload = [_reference_to_dict(member) for member in members]
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


@dataclass(frozen=True, slots=True)
class Data02PublicationToleranceDataset:
    """One Publication and its complete numeric reconciliation evidence."""

    dataset_key: str
    observed_at: datetime
    reference_source: str
    observed_source: str
    reference_snapshot_hash: str
    observed_snapshot_hash: str
    publication_id: str
    publication_hash: str
    published_at: datetime
    member_count: int
    covered_asset_count: int
    covered_asset_codes_hash: str
    publication_policy: PublicationPolicy
    tolerance_policy: TolerancePolicy
    tolerance_approval: dict[str, str]
    members: tuple[PublicationFactReference, ...]
    member_identity_hash: str
    comparisons: tuple[NumericToleranceComparison, ...]
    scope_blocks: tuple[PublicationScopeBlock, ...] = ()

    @property
    def breach_count(self) -> int:
        """Return the number of field comparisons outside both tolerances."""

        return sum(comparison.breached for comparison in self.comparisons)

    def to_dict(self) -> dict[str, object]:
        """Return deterministic, source- and policy-bound dataset evidence."""

        return {
            "breach_count": self.breach_count,
            "comparisons": [comparison.to_dict() for comparison in self.comparisons],
            "dataset_key": self.dataset_key,
            "covered_asset_codes_hash": self.covered_asset_codes_hash,
            "member_identity_hash": self.member_identity_hash,
            "members": [_reference_to_dict(member) for member in self.members],
            "observed_at": evidence_utc_text(self.observed_at),
            "observed_snapshot_hash": self.observed_snapshot_hash,
            "observed_source": self.observed_source,
            "publication": {
                "covered_asset_count": self.covered_asset_count,
                "member_count": self.member_count,
                "policy_identity": self.publication_policy.identity,
                "published_at": evidence_utc_text(self.published_at),
                "publication_hash": self.publication_hash,
                "publication_id": self.publication_id,
                **(
                    {"scope_blocks": [block.to_dict() for block in self.scope_blocks]}
                    if self.scope_blocks
                    else {}
                ),
            },
            "publication_policy": {
                "content_hash": self.publication_policy.content_hash,
                "identity": self.publication_policy.identity,
            },
            "reconciliation_passed": self.breach_count == 0,
            "reference_snapshot_hash": self.reference_snapshot_hash,
            "reference_source": self.reference_source,
            "tolerance_policy": {
                "content_hash": self.tolerance_policy.content_hash,
                "fields": [field.to_dict() for field in self.tolerance_policy.fields],
                "identity": self.tolerance_policy.identity,
                "policy_version": self.tolerance_policy.policy_version,
                "rule": self.tolerance_policy.rule,
                "approval": dict(self.tolerance_approval),
                **(
                    {"selector": self.tolerance_policy.selector}
                    if isinstance(self.tolerance_policy, NumericTolerancePolicyV2)
                    else {}
                ),
            },
        }


@dataclass(frozen=True, slots=True)
class Data02PublicationToleranceEvidence:
    """Exact four-Publication report that cannot authorize production."""

    candidate: dict[str, str]
    captured_at: datetime
    denominator: int
    universe_hash: str
    policy_registry_sha256: str
    datasets: tuple[Data02PublicationToleranceDataset, ...]
    format_version: int = 1
    prepare_receipt_sha256: str | None = None

    @property
    def breach_count(self) -> int:
        """Return the total number of governed field breaches."""

        return sum(dataset.breach_count for dataset in self.datasets)

    @property
    def reconciliation_passed(self) -> bool:
        """Return whether every comparison is within its bound policy."""

        return self.breach_count == 0

    def to_dict(self) -> dict[str, object]:
        """Return canonical evidence without implying runtime enablement."""

        return {
            "breach_count": self.breach_count,
            "candidate": dict(self.candidate),
            "captured_at": evidence_utc_text(self.captured_at),
            "datasets": [dataset.to_dict() for dataset in self.datasets],
            "evidence_scope": "data02_four_publication_numeric_tolerance",
            "production_claim": False,
            "production_ready": False,
            "policy_registry_sha256": self.policy_registry_sha256,
            **(
                {"prepare_receipt_sha256": self.prepare_receipt_sha256}
                if self.prepare_receipt_sha256 is not None
                else {}
            ),
            "read_mode": "select_only",
            "reconciliation_passed": self.reconciliation_passed,
            "runtime_enablement": "not_authorized",
            "schema_version": f"data02-four-publication-tolerance-evidence.v{self.format_version}",
            "universe": {
                "denominator": self.denominator,
                "universe_hash": self.universe_hash,
            },
        }


def serialize_data02_publication_tolerance_evidence(
    report: Data02PublicationToleranceEvidence,
) -> bytes:
    """Serialize canonical four-Publication tolerance evidence bytes."""

    return json.dumps(
        report.to_dict(),
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
        allow_nan=False,
    ).encode("utf-8")


def data02_publication_tolerance_artifact_sha256(payload: bytes) -> str:
    """Return the content address for canonical tolerance evidence."""

    return hashlib.sha256(payload).hexdigest()
