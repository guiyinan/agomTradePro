"""CAL-04 persistence tests: point-in-time reads, revisions and immutability."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from django.core.exceptions import ValidationError
from django.db import DatabaseError, connection, transaction

from apps.research.domain.etf_activity import EtfActivityError, MembershipEvidence, ShareObservation
from apps.research.infrastructure.etf_activity_models import (
    EtfMembershipEvidenceModel,
    EtfShareObservationModel,
    EtfShareSnapshotModel,
)
from apps.research.infrastructure.etf_activity_repository import DjangoEtfActivityRepository
from apps.research.infrastructure.sse_etf_share_parser import SseShareSnapshot

pytestmark = pytest.mark.django_db

DAY = date(2024, 4, 30)
T0 = datetime(2026, 11, 11, tzinfo=UTC)
SHA_A, SHA_B = "a" * 64, "b" * 64


def _snap(avail: datetime, vols: dict[str, float | None]) -> SseShareSnapshot:
    return SseShareSnapshot(
        DAY,
        tuple(ShareObservation(c, DAY, v, "10k_shares", DAY, avail) for c, v in vols.items()),
        tuple(c for c, v in vols.items() if v is None),
    )


def _store(repo: DjangoEtfActivityRepository, snap: SseShareSnapshot, sha: str) -> int:
    return repo.store_share_snapshot(
        snap,
        exchange="SSE",
        source_sha256=sha,
        parser_version="p1",
        first_seen_at=T0,
        recorded_at=T0,
    )


def test_store_is_idempotent_and_round_trips_unknown_shares() -> None:
    repo = DjangoEtfActivityRepository()
    snap = _snap(T0, {"510050": 100.5, "510300": None})
    first = _store(repo, snap, SHA_A)
    assert _store(repo, snap, SHA_A) == first
    assert EtfShareSnapshotModel.objects.count() == 1
    rows = {r.etf_id: r for r in repo.read_shares(["510050", "510300"], DAY, DAY, T0)}
    assert rows["510050"].shares == 100.5 and rows["510050"].unit == "10k_shares"
    assert rows["510300"].shares is None


def test_point_in_time_read_picks_latest_version_available_then() -> None:
    repo = DjangoEtfActivityRepository()
    _store(repo, _snap(T0, {"A": 10.0}), SHA_A)
    _store(repo, _snap(T0 + timedelta(days=5), {"A": 99.0}), SHA_B)
    before = repo.read_shares(["A"], DAY, DAY, T0 + timedelta(days=1))
    after = repo.read_shares(["A"], DAY, DAY, T0 + timedelta(days=6))
    assert [r.shares for r in before] == [10.0]
    assert [r.shares for r in after] == [99.0]
    assert repo.read_shares(["A"], DAY, DAY, T0 - timedelta(days=1)) == []


def test_membership_append_only_and_idempotent() -> None:
    repo = DjangoEtfActivityRepository()
    ev = [MembershipEvidence("A", date(2025, 12, 31), T0, "H1", True, True)]
    assert (
        repo.store_membership("p", ev, source_sha256=SHA_A, first_seen_at=T0, recorded_at=T0) == 1
    )
    assert (
        repo.store_membership("p", ev, source_sha256=SHA_A, first_seen_at=T0, recorded_at=T0) == 0
    )
    got = repo.read_membership("p")
    assert [(m.etf_id, m.required, m.available_at) for m in got] == [("A", True, T0)]
    assert repo.read_membership("other") == []


def test_invalid_inputs_are_rejected() -> None:
    repo = DjangoEtfActivityRepository()
    with pytest.raises(EtfActivityError):
        _store(repo, _snap(T0, {"A": 1.0}), "short")
    with pytest.raises(EtfActivityError):
        repo.read_shares(["A"], DAY, DAY, datetime(2026, 1, 1))
    with pytest.raises(EtfActivityError):
        repo.store_membership(" ", [], source_sha256=SHA_A, first_seen_at=T0, recorded_at=T0)


def test_orm_and_sql_mutation_are_rejected() -> None:
    repo = DjangoEtfActivityRepository()
    _store(repo, _snap(T0, {"A": 1.0}), SHA_A)
    ev = [MembershipEvidence("A", date(2025, 12, 31), T0, "H1", True, True)]
    repo.store_membership("p", ev, source_sha256=SHA_A, first_seen_at=T0, recorded_at=T0)
    header = EtfShareSnapshotModel.objects.get()
    with pytest.raises(ValidationError):
        EtfShareSnapshotModel.objects.all().update(unit="x")
    with pytest.raises(ValidationError):
        header.delete()
    header.unit = "changed"
    with pytest.raises(ValidationError):
        header.save()
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("UPDATE research_etf_share_observation SET etf_id = 'Z'")
    with pytest.raises(DatabaseError), transaction.atomic(), connection.cursor() as cursor:
        cursor.execute("DELETE FROM research_etf_membership_evidence")
    assert EtfShareObservationModel.objects.get().etf_id == "A"
    assert EtfMembershipEvidenceModel.objects.count() == 1
