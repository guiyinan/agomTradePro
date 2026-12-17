"""Canonical fund NAV fact persistence."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from typing import Protocol

from django.db import transaction
from django.db.models import Max

from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import FundNavFact
from apps.data_center.domain.market_time import cn_market_date_from_observation
from apps.data_center.infrastructure.models import FundNavFactModel

from .publication_fact_evidence import publication_fact_reference_for_dataset


class FundNavSourceTimeVerifier(Protocol):
    """Replay retained source evidence and bind its actual time to the exact NAV row."""

    def verify(self, fact: FundNavFact) -> bool:
        """Verify source identity, value, date, availability and original payload hash."""
        ...


class FundNavRepository:
    """ORM-backed repository for fund NAV facts."""

    def __init__(self, source_time_verifier: FundNavSourceTimeVerifier | None = None) -> None:
        """Require an explicit original-evidence verifier for source availability."""
        self._source_time_verifier = source_time_verifier

    @staticmethod
    def _from_model(m: FundNavFactModel) -> FundNavFact:
        available = m.available_at
        if available is not None and (
            not m.source_record_id
            or len(m.raw_payload_hash) != 64
            or any(c not in "0123456789abcdef" for c in m.raw_payload_hash)
            or available.tzinfo is None
            or m.fetched_at.tzinfo is None
            or available > m.fetched_at
            or cn_market_date_from_observation(available) < m.nav_date
        ):
            # Historical invalid clocks remain subject to the publication read gate.
            available = None
        return FundNavFact(
            fund_code=m.fund_code,
            nav_date=m.nav_date,
            nav=float(m.nav),
            acc_nav=float(m.acc_nav) if m.acc_nav is not None else None,
            daily_return=float(m.daily_return) if m.daily_return is not None else None,
            source=m.source,
            fetched_at=m.fetched_at,
            extra=m.extra or {},
            available_at=available,
            source_record_id=m.source_record_id if available is not None else "",
            raw_payload_hash=m.raw_payload_hash if available is not None else "",
        )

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
        for fact in facts:
            if fact.available_at is not None:
                if self._source_time_verifier is None or not self._source_time_verifier.verify(
                    fact
                ):
                    raise ValueError("fund_nav_source_time_unverified")
            elif fact.source_record_id or fact.raw_payload_hash:
                raise ValueError("fund_nav_source_time_missing")
        with transaction.atomic():
            for fact in facts:
                row, created = FundNavFactModel.objects.select_for_update().get_or_create(
                    fund_code=fact.fund_code,
                    nav_date=fact.nav_date,
                    source=fact.source,
                    defaults={
                        "nav": fact.nav,
                        "acc_nav": fact.acc_nav,
                        "daily_return": fact.daily_return,
                        "extra": fact.extra,
                        "available_at": fact.available_at,
                        "source_record_id": fact.source_record_id,
                        "raw_payload_hash": fact.raw_payload_hash,
                    },
                )
                if created:
                    if fact.available_at is not None:
                        # auto_now_add otherwise replaces the verified acquisition clock.
                        FundNavFactModel.objects.filter(pk=row.pk).update(
                            fetched_at=fact.fetched_at
                        )
                        row.refresh_from_db()
                        if not self._matches_verified(row, fact):
                            raise ValueError("fund_nav_verified_roundtrip_mismatch")
                    continue
                if row.available_at is not None or row.source_record_id or row.raw_payload_hash:
                    if not self._matches_verified(row, fact):
                        raise ValueError("fund_nav_verified_row_conflict")
                    continue
                if fact.available_at is not None:
                    # Changing a previously published row would invalidate its content hash.
                    raise ValueError("fund_nav_legacy_row_requires_revision")
                row.nav = fact.nav
                row.acc_nav = fact.acc_nav
                row.daily_return = fact.daily_return
                row.extra = fact.extra
                row.save(update_fields=("nav", "acc_nav", "daily_return", "extra"))
        return len(facts)

    @staticmethod
    def _matches_verified(row: FundNavFactModel, fact: FundNavFact) -> bool:
        def exact(value: Decimal | float | None) -> Decimal | None:
            return Decimal(str(value)) if value is not None else None

        return (
            fact.available_at == row.available_at
            and fact.fetched_at == row.fetched_at
            and fact.source_record_id == row.source_record_id
            and fact.raw_payload_hash == row.raw_payload_hash
            and exact(fact.nav) == exact(row.nav)
            and exact(fact.acc_nav) == exact(row.acc_nav)
            and exact(fact.daily_return) == exact(row.daily_return)
            and fact.extra == row.extra
        )

    def list_publication_candidates(
        self, facts: Sequence[FundNavFact]
    ) -> list[PublicationFactReference]:
        """Resolve persisted NAV rows to exact publication member references."""

        references: list[PublicationFactReference] = []
        seen_fact_pks: set[str] = set()
        for fact in facts:
            row = (
                FundNavFactModel._default_manager.filter(
                    fund_code=fact.fund_code,
                    nav_date=fact.nav_date,
                    source=fact.source,
                )
                .order_by("id")
                .first()
            )
            if row is None or str(row.pk) in seen_fact_pks:
                continue
            fact_pk = str(row.pk)
            seen_fact_pks.add(fact_pk)
            references.append(
                publication_fact_reference_for_dataset(
                    row,
                    dataset_key="fund.nav",
                )
            )
        return references


__all__ = ["FundNavRepository"]
