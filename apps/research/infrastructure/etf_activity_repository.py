"""Django persistence for CAL-04 evidence; implements the Application reader Protocols."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal

from django.db import IntegrityError, transaction

from apps.research.domain.etf_activity import EtfActivityError, MembershipEvidence, ShareObservation
from apps.research.infrastructure.etf_activity_models import (
    EtfMembershipEvidenceModel,
    EtfShareObservationModel,
    EtfShareSnapshotModel,
)
from apps.research.infrastructure.sse_etf_share_parser import SseShareSnapshot


def _require_aware(value: datetime, code: str) -> None:
    if value.tzinfo is None or value.utcoffset() is None:
        raise EtfActivityError(code)


class DjangoEtfActivityRepository:
    """Append-only store and point-in-time reader for ETF shares and memberships."""

    def store_share_snapshot(
        self,
        snapshot: SseShareSnapshot,
        *,
        exchange: str,
        source_sha256: str,
        parser_version: str,
        first_seen_at: datetime,
        recorded_at: datetime,
    ) -> int:
        """Persist one validated snapshot version and return its id.

        Re-storing the identical version (same exchange, session and source digest)
        returns the existing id; a different digest is a new revision row.
        """
        _require_aware(first_seen_at, "CLOCK_NAIVE")
        _require_aware(recorded_at, "CLOCK_NAIVE")
        if not snapshot.observations or len(source_sha256) != 64:
            raise EtfActivityError("SNAPSHOT_INVALID")
        first = snapshot.observations[0]
        key = {
            "exchange": exchange,
            "session_on": snapshot.session_on,
            "source_sha256": source_sha256,
        }
        existing = EtfShareSnapshotModel.objects.filter(**key).first()
        if existing is not None:
            return int(existing.pk)
        try:
            with transaction.atomic():
                header = EtfShareSnapshotModel.objects.create(
                    **key,
                    unit=first.unit,
                    row_count=len(snapshot.observations),
                    parser_version=parser_version,
                    available_at=first.available_at,
                    first_seen_at=first_seen_at,
                    recorded_at=recorded_at,
                )
                EtfShareObservationModel.objects.bulk_create(
                    [
                        EtfShareObservationModel(
                            snapshot=header,
                            etf_id=o.etf_id,
                            shares=None if o.shares is None else Decimal(repr(o.shares)),
                        )
                        for o in snapshot.observations
                    ]
                )
        except IntegrityError:
            raced = EtfShareSnapshotModel.objects.filter(**key).first()
            if raced is None:
                raise
            return int(raced.pk)
        return int(header.pk)

    def read_shares(
        self, etf_ids: Sequence[str], start: date, end: date, known_at: datetime
    ) -> Sequence[ShareObservation]:
        """Return, per session, the latest snapshot version available at ``known_at``."""
        _require_aware(known_at, "KNOWN_AT_NAIVE")
        headers = (
            EtfShareSnapshotModel.objects.filter(
                session_on__gte=start, session_on__lte=end, available_at__lte=known_at
            )
            .order_by("session_on", "available_at", "id")
            .all()
        )
        latest: dict[date, EtfShareSnapshotModel] = {}
        for header in headers:
            latest[header.session_on] = header
        out: list[ShareObservation] = []
        for session_on, header in latest.items():
            rows = EtfShareObservationModel.objects.filter(
                snapshot=header, etf_id__in=list(etf_ids)
            )
            out.extend(
                ShareObservation(
                    etf_id=row.etf_id,
                    session_on=session_on,
                    shares=None if row.shares is None else float(row.shares),
                    unit=header.unit,
                    source_as_of=session_on,
                    available_at=header.available_at,
                )
                for row in rows
            )
        return out

    def store_membership(
        self,
        pool_id: str,
        evidence: Sequence[MembershipEvidence],
        *,
        source_sha256: str,
        first_seen_at: datetime,
        recorded_at: datetime,
    ) -> int:
        """Append membership disclosures; identical versions are skipped. Returns inserted."""
        _require_aware(first_seen_at, "CLOCK_NAIVE")
        _require_aware(recorded_at, "CLOCK_NAIVE")
        if not pool_id.strip() or len(source_sha256) != 64:
            raise EtfActivityError("MEMBERSHIP_INVALID")
        inserted = 0
        with transaction.atomic():
            for item in evidence:
                identity = {
                    "pool_id": pool_id,
                    "etf_id": item.etf_id,
                    "holder_entity_id": item.holder_entity_id,
                    "report_period_end": item.report_period_end,
                    "source_sha256": source_sha256,
                }
                if EtfMembershipEvidenceModel.objects.filter(**identity).exists():
                    continue
                EtfMembershipEvidenceModel.objects.create(
                    **identity,
                    covers_complete_report=item.covers_complete_report,
                    required=item.required,
                    available_at=item.available_at,
                    first_seen_at=first_seen_at,
                    recorded_at=recorded_at,
                )
                inserted += 1
        return inserted

    def read_membership(self, pool_id: str) -> Sequence[MembershipEvidence]:
        """Return every stored disclosure of the pool; the use case filters by time."""
        return [
            MembershipEvidence(
                etf_id=row.etf_id,
                report_period_end=row.report_period_end,
                available_at=row.available_at,
                holder_entity_id=row.holder_entity_id,
                covers_complete_report=row.covers_complete_report,
                required=row.required,
            )
            for row in EtfMembershipEvidenceModel.objects.filter(pool_id=pool_id).order_by("id")
        ]
