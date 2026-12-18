"""Canonical real-time quote snapshot persistence."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import UTC, date, timedelta

from django.db.models import Q

from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.entities import QuoteSnapshot
from apps.data_center.domain.market_time import cn_market_date_start_utc
from apps.data_center.infrastructure._repository_helpers import _resolve_asset_code_candidates
from apps.data_center.infrastructure.models import QuoteSnapshotModel

from .publication_fact_evidence import publication_fact_reference_for_dataset
from .publication_fact_write_lock import publication_fact_write_lock
from .published_fact_versions import (
    _publication_fact_lock_token,
    latest_fact_revisions,
    latest_versioned_rows_for_assets,
    upsert_publication_safe_facts,
)
from .quote_snapshot_orm_mapper import (
    quote_snapshot_from_model,
    quote_snapshots_to_models,
)

_NATURAL_KEY = ("asset_code", "snapshot_at", "source")


class QuoteSnapshotRepository:
    """ORM-backed repository for real-time quote snapshots."""

    @property
    def unit_of_work_key(self) -> str:
        """Return the fixed transaction identity used by this repository."""

        return "django:default"

    def get_latest(
        self,
        asset_code: str,
        fact_pks: Sequence[str] | None = None,
    ) -> QuoteSnapshot | None:
        """Return the newest observation, respecting any frozen publication scope."""
        for candidate in _resolve_asset_code_candidates(asset_code):
            qs = QuoteSnapshotModel.objects.filter(asset_code=candidate)
            if fact_pks is not None:
                qs = qs.filter(pk__in=list(fact_pks))
            m = qs.order_by("-snapshot_at", "-revision_number", "-pk").first()
            if m is not None:
                return quote_snapshot_from_model(m)
        return None

    def get_series(
        self,
        asset_code: str,
        snapshot_date: date | None = None,
        limit: int = 500,
        fact_pks: Sequence[str] | None = None,
    ) -> list[QuoteSnapshot]:
        """Return latest revisions or the exact rows pinned by a publication."""
        for candidate in _resolve_asset_code_candidates(asset_code):
            qs = QuoteSnapshotModel.objects.filter(asset_code=candidate)
            if fact_pks is not None:
                qs = qs.filter(pk__in=list(fact_pks))
            else:
                qs = latest_fact_revisions(QuoteSnapshotModel, _NATURAL_KEY).filter(
                    asset_code=candidate
                )
            if snapshot_date is not None:
                qs = qs.filter(snapshot_at__date=snapshot_date)
            rows = list(qs.order_by("-snapshot_at")[:limit])
            if rows:
                return [quote_snapshot_from_model(m) for m in rows]
        return []

    def bulk_upsert(self, quotes: list[QuoteSnapshot]) -> int:
        """Persist new observations without mutating any publication-referenced row."""

        rows = quote_snapshots_to_models(quotes)
        return upsert_publication_safe_facts(
            QuoteSnapshotModel,
            rows,
            natural_key=_NATURAL_KEY,
            update_fields=(
                "current_price",
                "fetched_at",
                "open",
                "high",
                "low",
                "prev_close",
                "volume",
                "amount",
                "bid",
                "ask",
                "change_pct",
                "source_record_id",
                "raw_payload_hash",
                "extra",
                "contract_version",
                "schema_version",
                "ingested_run_id",
            ),
        )

    def append_new_batch(self, quotes: list[QuoteSnapshot]) -> int:
        """Append only previously absent natural keys in the caller's transaction."""

        if not quotes:
            raise ValueError("Quote append batch cannot be empty")
        if any(quote.snapshot_at.tzinfo is not UTC for quote in quotes):
            raise ValueError("Quote append requires canonical UTC observation clocks")
        rows = quote_snapshots_to_models(quotes)
        keys = [(row.asset_code, row.snapshot_at, row.source) for row in rows]
        if len(set(keys)) != len(keys):
            raise ValueError("Quote append batch contains duplicate natural keys")
        tokens = tuple(_publication_fact_lock_token(row, natural_key=_NATURAL_KEY) for row in rows)
        with publication_fact_write_lock(QuoteSnapshotModel, natural_key_tokens=tokens):
            scope = Q()
            for asset_code, snapshot_at, source in keys:
                scope |= Q(asset_code=asset_code, snapshot_at=snapshot_at, source=source)
            existing = list(
                QuoteSnapshotModel._default_manager.select_for_update()
                .filter(scope)
                .order_by("pk")
                .values_list("pk", flat=True)
            )
            if existing:
                raise ValueError("Quote append batch contains an existing natural key")
            QuoteSnapshotModel._default_manager.bulk_create(rows, batch_size=500)
        return len(rows)

    def list_publication_candidates(
        self, quotes: Sequence[QuoteSnapshot]
    ) -> list[PublicationFactReference]:
        """Resolve persisted quotes to exact fact references.

        The source ``snapshot_at`` is preserved as ``observed_at``.  The
        ingestion ``fetched_at`` field is evidence of retrieval only and never
        becomes the realtime observation boundary.
        """

        references: list[PublicationFactReference] = []
        seen_fact_pks: set[str] = set()
        for quote in quotes:
            row = (
                QuoteSnapshotModel._default_manager.filter(
                    asset_code=quote.asset_code,
                    snapshot_at=quote.snapshot_at,
                    source=quote.source,
                )
                .order_by("-revision_number", "-id")
                .first()
            )
            if row is None or str(row.pk) in seen_fact_pks:
                continue
            fact_pk = str(row.pk)
            seen_fact_pks.add(fact_pk)
            references.append(_quote_snapshot_publication_reference(row))
        return references

    def list_latest_for_asset_codes(
        self,
        asset_codes: tuple[str, ...],
    ) -> list[QuoteSnapshot]:
        """Return one deterministic latest source snapshot per requested asset."""

        return [quote_snapshot_from_model(row) for row in _latest_quote_rows(asset_codes)]

    def list_current_publication_candidates(
        self,
        asset_codes: tuple[str, ...],
    ) -> list[PublicationFactReference]:
        """Select the latest immutable quote fact for every requested asset."""

        return [
            _quote_snapshot_publication_reference(row) for row in _latest_quote_rows(asset_codes)
        ]

    def list_asset_codes_with_observation_on_date(
        self,
        asset_codes: tuple[str, ...],
        observation_date: date,
    ) -> tuple[str, ...]:
        """Return requested assets with any persisted observation on one China-market date."""

        if not asset_codes:
            return ()
        observed_from = cn_market_date_start_utc(observation_date)
        observed_until = cn_market_date_start_utc(observation_date + timedelta(days=1))
        rows = QuoteSnapshotModel._default_manager.filter(
            asset_code__in=asset_codes,
            snapshot_at__gte=observed_from,
            snapshot_at__lt=observed_until,
        ).values_list("asset_code", flat=True)
        return tuple(sorted({str(asset_code) for asset_code in rows}))


def _latest_quote_rows(asset_codes: tuple[str, ...]) -> list[QuoteSnapshotModel]:
    """Return one exact latest-revision row per requested asset in a single query."""

    return latest_versioned_rows_for_assets(
        QuoteSnapshotModel,
        natural_key=_NATURAL_KEY,
        asset_codes=asset_codes,
        observation_field="snapshot_at",
        asset_order=("-snapshot_at", "-fetched_at", "-revision_number", "-id"),
    )


def _quote_snapshot_publication_reference(
    row: QuoteSnapshotModel,
) -> PublicationFactReference:
    """Create the exact persisted evidence reference for one quote row."""

    return publication_fact_reference_for_dataset(
        row,
        dataset_key="equity.quote.snapshot",
    )


__all__ = ["QuoteSnapshotRepository"]
