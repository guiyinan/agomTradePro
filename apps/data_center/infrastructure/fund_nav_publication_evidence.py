"""Exact NAV row and audit evidence used by the fund repository."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from decimal import Decimal
from types import MethodType
from typing import Protocol
from uuid import UUID

from django.db import transaction

from apps.data_center.application.personal_research_nav_group import NavExecutionBinding
from apps.data_center.application.personal_research_nav_originals import NavIngestionReplay
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import FundNavFact, RawAuditReference, raw_audit_content_hash
from apps.data_center.domain.fund_nav import unique_fund_nav_facts
from apps.data_center.infrastructure.models import FundNavFactModel
from core.exceptions import DataFetchError
from shared.numeric import safe_float

from . import publication_fact_evidence
from .provider_state_repositories import RawAuditRepository


def _exact_nav_number(value: Decimal | float) -> float:
    converted = safe_float(value)
    if (
        isinstance(value, bool)
        or converted is None
        or Decimal(str(converted)) != Decimal(str(value))
    ):
        raise DataFetchError(code="FUND_NAV_PRECISION_LOSS")
    return converted


class FundNavSourceTimeVerifier(Protocol):
    """Replay retained source evidence and bind its actual time to the exact NAV row."""

    def verify(self, fact: FundNavFact) -> bool:
        """Verify source identity, value, date, availability and original payload hash."""
        ...


class _FundNavPublicationEvidence:
    """Bind the persisted NAV, its original audit and the publication candidate."""

    def __init__(
        self,
        source_time_verifier: FundNavSourceTimeVerifier | None = None,
        *,
        reopen_audit: Callable[[FundNavFact], RawAuditReference | None] | None = None,
    ) -> None:
        """Require independent original verification and, for bound writes, audit replay.

        The approved ingest controller must authenticate the exact request, row,
        source record and run for this fact. Never infer a run from its timestamp.
        """
        self._source_time_verifier = source_time_verifier
        self._reopen_audit = reopen_audit

    def _require_research_batch(self, facts: Sequence[FundNavFact]) -> None:
        replay = self._source_time_verifier
        if isinstance(replay, NavIngestionReplay):
            if (
                type(self._reopen_audit) is not MethodType
                or self._reopen_audit != replay.reopen_audit
                or not transaction.get_connection().in_atomic_block
            ):
                raise ValueError("fund_nav_ingestion_batch_unbound")
            replay.require_batch(facts)

    def _verified_bound(self, fact: FundNavFact) -> bool:
        verifier = self._source_time_verifier
        return (
            type(verifier) is NavIngestionReplay
            and fact.available_at is None
            and "l1_available_by" in fact.extra
            and verifier.verify(fact) is True
        )

    def _ingestion(self, fact: FundNavFact) -> RawAuditReference | None:
        if self._reopen_audit is None:
            return None
        if fact.available_at is None and not self._verified_bound(fact):
            raise ValueError("fund_nav_ingestion_clock_missing")
        pin = self._reopen_audit(fact)
        if type(pin) is not RawAuditReference:
            raise ValueError("fund_nav_ingestion_audit_missing")
        audit = RawAuditRepository().get_by_id(pin.raw_audit_id)
        if (
            audit is None
            or not audit.run_id
            or not audit.ingested_run_id
            or not audit.content_hash
            or audit.exact_reference() != pin
            or not UUID(audit.run_id).int
            or not UUID(audit.ingested_run_id).int
            or raw_audit_content_hash(audit) != pin.content_hash
            or audit.status != "ok"
            or audit.redacted is not True
            or audit.row_count <= 0
            or audit.capability != "fund_nav"
            or audit.provider_name != fact.source
            or audit.fetched_at != fact.fetched_at
            or audit.response_payload_hash != fact.raw_payload_hash
        ):
            raise ValueError("fund_nav_ingestion_audit_mismatch")
        return pin

    @staticmethod
    def _from_model(m: FundNavFactModel) -> FundNavFact:
        available = publication_fact_evidence.nav_source_time(m)
        return FundNavFact(
            fund_code=m.fund_code,
            nav_date=m.nav_date,
            nav=_exact_nav_number(m.nav),
            acc_nav=_exact_nav_number(m.acc_nav) if m.acc_nav is not None else None,
            daily_return=_exact_nav_number(m.daily_return) if m.daily_return is not None else None,
            source=m.source,
            fetched_at=m.fetched_at,
            extra=m.extra or {},
            available_at=available,
            source_record_id=m.source_record_id if available is not None else "",
            raw_payload_hash=m.raw_payload_hash if available is not None else "",
        )

    def _candidates(
        self, facts: Sequence[FundNavFact]
    ) -> list[tuple[PublicationFactReference, RawAuditReference | None, Decimal]]:
        self._require_research_batch(facts)
        references: list[tuple[PublicationFactReference, RawAuditReference | None, Decimal]] = []
        seen: set[str] = set()
        for fact in unique_fund_nav_facts(facts):
            pin = self._ingestion(fact)
            candidates = FundNavFactModel._default_manager.all()
            if pin is not None:
                candidates = candidates.using("default")
            row = (
                candidates.filter(
                    fund_code=fact.fund_code,
                    nav_date=fact.nav_date,
                    source=fact.source,
                )
                .order_by("id")
                .first()
            )
            if pin is not None:
                if (
                    row is None
                    or row.ingested_run_id != UUID(pin.ingested_run_id)
                    or pin.raw_audit_id in seen
                    or self._source_time_verifier is None
                    or self._source_time_verifier.verify(fact) is not True
                ):
                    raise ValueError("fund_nav_ingestion_candidate_conflict")
                seen.add(pin.raw_audit_id)
            if row is None:
                continue
            reference = publication_fact_evidence.publication_fact_reference_for_dataset(
                row, dataset_key="fund.nav"
            )
            # Legacy lookups may omit provenance but must still identify the exact amounts.
            if fact.available_at is not None or fact.source_record_id or fact.raw_payload_hash:
                matches = publication_fact_evidence.nav_row_matches(row, fact)
            else:
                matches = publication_fact_evidence.nav_values_match(row, fact)
            if not matches:
                raise ValueError("fund_nav_candidate_mismatch")
            references.append((reference, pin, row.nav))
        self._require_research_batch(facts)
        return references

    def resolve_ingested_group(self) -> tuple[NavExecutionBinding, ...]:
        """Reopen stored facts in the caller's fenced transaction, without issuing a release."""
        replay = self._source_time_verifier
        if type(replay) is not NavIngestionReplay:
            raise ValueError("fund_nav_ingestion_batch_unbound")
        facts = replay.facts
        candidates = self._candidates(facts)
        result = []
        for primary, fact, (ref, pin, nav) in zip(replay.primaries, facts, candidates, strict=True):
            if (
                pin is None
                or nav != primary.nav_decimal
                or ref.quality_status != "accepted"
                or ref.source != primary.source
                or ref.source_record_id != primary.source_record_id
                or ref.raw_payload_hash != fact.raw_payload_hash
                or ref.fetched_at != primary.fetched_at
                or ref.available_at != fact.available_at
            ):
                raise ValueError("fund_nav_ingestion_candidate_conflict")
            result.append(
                NavExecutionBinding(
                    primary=primary,
                    run_id=pin.run_id,
                    ingested_run_id=pin.ingested_run_id,
                    raw_audit_id=pin.raw_audit_id,
                    raw_audit_hash=pin.content_hash,
                    fact_id=ref.fact_pk,
                    raw_payload_hash=ref.raw_payload_hash,
                    fact_content_hash=ref.fact_content_hash,
                    fact_nav_decimal=nav,
                )
            )
        if len({b.fact_id for b in result}) != len(facts):
            raise ValueError("fund_nav_ingestion_candidate_conflict")
        return tuple(result)
