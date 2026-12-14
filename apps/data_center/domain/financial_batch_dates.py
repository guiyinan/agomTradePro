"""Date precision for the one reviewed financial continuation, never market current."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date
from uuid import UUID

from .contracts import DatasetKey, PublicationPolicy
from .control_plane import CanonicalPublication, PublicationFactReference, PublicationMember
from .market_time import cn_market_date_from_observation

# This evidence law is independent of the policy stored in the live catalog.
# A new catalog revision requires a new review, even for a stricter change.
REVIEWED_POLICY_SHA256 = "971dd7442efce7fa0afb7279aff25af6f8a4c61a7a4989357aadfe23c450d6ec"
DATE_POLICY = PublicationPolicy(
    dataset=DatasetKey("equity.financial.fact", "1.0", "1.0"),
    minimum_coverage_ratio=1.0,
    allow_partial=True,
    conflict_action="quarantine",
    required_evidence=(
        "source",
        "observed_at",
        "available_at",
        "fetched_at",
        "payload_hash",
        "fact_content_hash",
        "source_record_id",
        "raw_payload_hash",
        "raw_payload_scope",
    ),
    retention_days=3650,
    policy_version="first-ten-date-v1",
)


@dataclass(frozen=True, slots=True)
class NoticeProof:
    """Join a fully verified native V3 reference to its raw notice day and real writer."""

    reference: PublicationFactReference
    notice_date: date
    writer_run_id: UUID


@dataclass(frozen=True, slots=True)
class FirstBatchDateContract:
    """Require an exact date witness for each field in a disjoint two-writer batch."""

    scope_sha256: str
    run_id: UUID
    predecessor: UUID
    proofs: tuple[NoticeProof, ...]

    def __post_init__(self) -> None:
        """Require full coverage of the original fact set and conservative availability."""
        if (
            not re.fullmatch("[0-9a-f]{64}", self.scope_sha256)
            or type(self.run_id) is not UUID
            or type(self.predecessor) is not UUID
            or self.run_id == self.predecessor
            or type(self.proofs) is not tuple
            or len(self.proofs) != 79
            or len({p.reference.fact_pk for p in self.proofs}) != 79
            or len({p.reference.natural_key for p in self.proofs}) != 79
        ):
            raise ValueError("Incomplete date evidence for the first financial batch")
        issuers: dict[str, UUID] = {}
        for proof in self.proofs:
            ref = proof.reference
            asset = ref.natural_key.split(":", 1)[0]
            if (
                not asset
                or proof.writer_run_id not in (self.predecessor, self.run_id)
                or issuers.setdefault(asset, proof.writer_run_id) != proof.writer_run_id
                or ref.source_published_at is not None
                or ref.available_at is None
                or type(proof.notice_date) is not date
                or cn_market_date_from_observation(ref.available_at) <= proof.notice_date
            ):
                raise ValueError("Invalid financial notice witness or writer")
        if (
            len(issuers) != 10
            or sum(writer == self.predecessor for writer in issuers.values()) != 5
            or sum(p.writer_run_id == self.predecessor for p in self.proofs) != 39
        ):
            raise ValueError("Financial notice evidence crosses the approved writer boundary")

    @property
    def digest(self) -> str:
        """Seal the precision rule, old scope and verified dates under the new approval."""
        payload = [
            DATE_POLICY.identity,
            REVIEWED_POLICY_SHA256,
            self.scope_sha256,
            str(self.run_id),
            str(self.predecessor),
            "native-v3-notice-date-next-session",
            sorted(
                (
                    p.reference.fact_pk,
                    p.reference.natural_key,
                    str(p.writer_run_id),
                    p.reference.fact_content_hash,
                    p.notice_date.isoformat(),
                    p.reference.available_at.isoformat() if p.reference.available_at else None,
                )
                for p in self.proofs
            ),
        ]
        return hashlib.sha256(json.dumps(payload, separators=(",", ":")).encode()).hexdigest()

    def policy_for(
        self,
        active: PublicationPolicy,
        key: str,
        run_id: str,
        items: Sequence[PublicationFactReference | PublicationMember],
    ) -> PublicationPolicy:
        """Check the live catalog and the entire sealed selection before using date precision."""
        if active.content_hash != REVIEWED_POLICY_SHA256:
            raise ValueError("The source publication policy changed")
        self._verify(key, run_id, items)
        return DATE_POLICY

    def validate_snapshot(
        self, publication: CanonicalPublication, members: Sequence[PublicationMember]
    ) -> None:
        """Forbid this contract outside the approved complete batch with its original gaps."""
        if (
            publication.policy_version != DATE_POLICY.identity
            or publication.coverage.requested_count != 100
            or publication.coverage.missing_count != 21
            or publication.coverage.conflict_count != 0
        ):
            raise ValueError("The original financial date coverage changed")
        self._verify(publication.publication_key, publication.run_id, members)

    def _verify(
        self, key: str, run_id: str, items: Sequence[PublicationFactReference | PublicationMember]
    ) -> None:
        expected = {p.reference.fact_pk: p.reference for p in self.proofs}
        if (
            key != "batch-" + self.scope_sha256
            or run_id != str(self.run_id)
            or len(items) != len(expected)
        ):
            raise ValueError("The date contract is restricted to its original batch")
        for item in items:
            ref = expected.pop(item.fact_pk, None)
            if ref is None or any(
                getattr(item, f.name) != getattr(ref, f.name)
                for f in fields(PublicationFactReference)
            ):
                raise ValueError("The financial reference differs from its notice proof")
