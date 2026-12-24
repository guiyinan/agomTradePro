"""Immutable inputs to a source-bound, point-in-time valuation read."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime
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

    def read_verified_valuation_history(
        self, selection: ValuationSelection
    ) -> tuple[VerifiedValuationDay, ...]:
        """Read exact, visible, evidence-bound observations or reject the selection."""
        ...
