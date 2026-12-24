"""Immutable inputs to a source-bound, point-in-time valuation read."""

from __future__ import annotations

import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from datetime import UTC, date, datetime
from hashlib import sha256
from typing import Protocol

from .control_plane import PublicationFactReference
from .entities import RawAuditReference
from .protocols import ValuationFactRepositoryProtocol


@dataclass(frozen=True)
class ValuationCapture:
    """Independently pinned raw record, response body and exact ingestion audit."""

    body_hash: str
    landing_digest: str
    audit: RawAuditReference


@dataclass(frozen=True)
class ValuationSelection:
    """Server-resolved evidence for all selected dates; never built from display input."""

    asset_code: str
    source: str
    cutoff: datetime
    start: date
    references: tuple[PublicationFactReference, ...]
    captures: tuple[ValuationCapture, ...]


def valuation_reference_digest(references: Sequence[PublicationFactReference]) -> str:
    """Commit every field of the reviewed revisions, independent of ordering and UTC offset."""
    rows = [
        {
            key: value.astimezone(UTC).isoformat() if isinstance(value, datetime) else value
            for key, value in asdict(ref).items()
        }
        for ref in sorted(references, key=lambda item: item.fact_pk)
    ]
    payload = json.dumps(
        rows, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
    )
    return sha256(payload.encode()).hexdigest()


@dataclass(frozen=True)
class VerifiedValuationDay:
    """Display inputs carried separately from canonical rounded fact columns."""

    trade_date: date
    pe: float
    pb: float
    pe_basis: str
    reference: PublicationFactReference


class ValuationHistoryPort(ValuationFactRepositoryProtocol, Protocol):
    """Additional internal read capability of the canonical valuation port."""

    def resolve_valuation_selection(
        self, scope: ValuationSelection, expected_reference_digest: str
    ) -> ValuationSelection:
        """Recover exact publication references only under an independently reviewed digest."""
        ...

    def read_verified_valuation_history(
        self, selection: ValuationSelection
    ) -> tuple[VerifiedValuationDay, ...]:
        """Read exact, visible, evidence-bound observations or reject the selection."""
        ...
