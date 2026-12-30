"""Canonical fund NAV fact persistence."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from uuid import UUID

from django.db import transaction
from django.db.models import Max

from apps.data_center.application.personal_research_nav_group import NavExecutionBinding
from apps.data_center.application.personal_research_nav_originals import NavIngestionReplay
from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import FundNavFact, RawAuditReference
from apps.data_center.domain.fund_nav import unique_fund_nav_facts
from apps.data_center.infrastructure.models import FundNavFactModel

from . import publication_fact_evidence
from .fund_nav_publication_evidence import FundNavSourceTimeVerifier as FundNavSourceTimeVerifier
from .fund_nav_publication_evidence import (
    _FundNavPublicationEvidence,
)


class FundNavRepository(_FundNavPublicationEvidence):
    """ORM-backed repository for fund NAV facts."""

    def get_series(
        self,
        fund_code: str,
        start: date | None = None,
        end: date | None = None,
        fact_pks: Sequence[str] | None = None,
    ) -> list[FundNavFact]:
        qs = FundNavFactModel.objects.filter(fund_code=fund_code)
        if fact_pks is not None:
            qs = qs.filter(pk__in=list(fact_pks))
        if start:
            qs = qs.filter(nav_date__gte=start)
        if end:
            qs = qs.filter(nav_date__lte=end)
        return [self._from_model(m) for m in qs.order_by("-nav_date")]

    def get_latest(self, fund_code: str) -> FundNavFact | None:
        m = FundNavFactModel.objects.filter(fund_code=fund_code).order_by("-nav_date").first()
        return self._from_model(m) if m else None

    def get_latest_date(self) -> date | None:
        """Return the newest canonical NAV date across the fund universe."""

        value = FundNavFactModel._default_manager.aggregate(latest=Max("nav_date"))["latest"]
        return value if isinstance(value, date) else None

    def bulk_upsert(self, facts: list[FundNavFact]) -> int:
        """Persist verified clocks only on new rows and protect existing evidence."""
        self._persist_batch(facts)
        return len(facts)

    def ingest_research_group(self) -> tuple[NavExecutionBinding, ...]:
        """Return all ten resolved rows inside the approved caller's write transaction."""
        replay = self._source_time_verifier
        if type(replay) is not NavIngestionReplay:
            raise ValueError("fund_nav_ingestion_batch_unbound")
        return self._persist_batch(replay.facts)

    def _persist_batch(self, facts: Sequence[FundNavFact]) -> tuple[NavExecutionBinding, ...]:
        self._require_research_batch(facts)
        unique = unique_fund_nav_facts(facts)
        for fact in facts:
            if ("l1_available_by" in fact.extra or "l1_nav_proof_hash" in fact.extra) and (
                type(self._source_time_verifier) is not NavIngestionReplay
                or self._source_time_verifier.verify(fact) is not True
            ):
                raise ValueError("fund_nav_unverified_personal_evidence")
            if fact.available_at is not None or self._verified_bound(fact):
                if (
                    self._source_time_verifier is None
                    or self._source_time_verifier.verify(fact) is not True
                ):
                    raise ValueError("fund_nav_source_time_unverified")
            elif fact.source_record_id or fact.raw_payload_hash:
                raise ValueError("fund_nav_source_time_missing")
        with transaction.atomic():
            retained: dict[str, tuple[FundNavFact, RawAuditReference]] = {}
            for fact in unique:
                pin = self._ingestion(fact)
                run = None
                if pin is not None:
                    if pin.raw_audit_id in retained:
                        raise ValueError("fund_nav_ingestion_audit_reused")
                    retained[pin.raw_audit_id] = (fact, pin)
                    run = UUID(pin.ingested_run_id)
                locked = FundNavFactModel.objects.select_for_update()
                if pin is not None:
                    locked = locked.using("default")
                row, created = locked.get_or_create(
                    fund_code=fact.fund_code,
                    nav_date=fact.nav_date,
                    source=fact.source,
                    defaults={
                        "ingested_run_id": run,
                        "nav": fact.nav,
                        "acc_nav": fact.acc_nav,
                        "daily_return": fact.daily_return,
                        "extra": fact.extra,
                        "available_at": fact.available_at,
                        "source_record_id": fact.source_record_id,
                        "raw_payload_hash": fact.raw_payload_hash,
                    },
                )
                if run is not None and row.ingested_run_id != run:
                    raise ValueError("fund_nav_ingestion_conflict")
                if created:
                    if fact.available_at is not None or pin is not None:
                        # auto_now_add otherwise replaces the verified acquisition clock.
                        rows = FundNavFactModel.objects.filter(pk=row.pk)
                        if pin is not None:
                            rows = rows.using("default")
                        rows.update(fetched_at=fact.fetched_at)
                        row.refresh_from_db(using="default" if pin is not None else None)
                        if run is not None and row.ingested_run_id != run:
                            raise ValueError("fund_nav_ingestion_conflict")
                        if not publication_fact_evidence.nav_row_matches(row, fact):
                            raise ValueError("fund_nav_verified_roundtrip_mismatch")
                    continue
                if row.available_at is not None or row.source_record_id or row.raw_payload_hash:
                    if not publication_fact_evidence.nav_row_matches(row, fact):
                        raise ValueError("fund_nav_verified_row_conflict")
                    continue
                if fact.available_at is not None or pin is not None:
                    # Changing a previously published row would invalidate its content hash.
                    raise ValueError("fund_nav_legacy_row_requires_revision")
                row.nav = fact.nav
                row.acc_nav = fact.acc_nav
                row.daily_return = fact.daily_return
                row.extra = fact.extra
                row.save(update_fields=("nav", "acc_nav", "daily_return", "extra"))
            for bound, expected in retained.values():
                if self._ingestion(bound) != expected:
                    raise ValueError("fund_nav_ingestion_audit_changed")
            if isinstance(self._source_time_verifier, NavIngestionReplay):
                # Resolve before releasing this savepoint, even for count-only callers.
                # A rejected existing member must roll back the other nine inserts.
                return self.resolve_ingested_group()
        return ()

    def list_publication_candidates(
        self, facts: Sequence[FundNavFact]
    ) -> list[PublicationFactReference]:
        """Resolve persisted NAV rows to exact publication member references."""

        return [ref for ref, _, _ in self._candidates(facts)]


__all__ = ["FundNavRepository"]
