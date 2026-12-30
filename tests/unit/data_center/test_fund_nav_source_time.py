"""NAV availability is retained only after explicit source verification."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import cast
from uuid import UUID, uuid4

import pytest
from django.core.exceptions import ValidationError
from django.db import transaction

from apps.data_center.application.personal_research_nav_originals import (
    NavIngestionAudit,
    NavIngestionReplay,
)
from apps.data_center.domain.entities import (
    FundNavFact,
    RawAudit,
    RawAuditReference,
    raw_audit_content_hash,
)
from apps.data_center.infrastructure.fund_nav_repository import FundNavRepository
from apps.data_center.infrastructure.models import FundNavFactModel, RawAuditModel
from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
from core.exceptions import DataFetchError
from tests.unit.data_center.test_personal_research_nav_originals import ingestion

AVAILABLE = datetime(2026, 8, 3, 12, tzinfo=UTC)
FETCHED = datetime(2026, 8, 4, 12, tzinfo=UTC)


def _fact() -> FundNavFact:
    return FundNavFact(
        fund_code="F000001",
        nav_date=date(2026, 8, 3),
        nav=1.234,
        source="test-provider",
        fetched_at=FETCHED,
        available_at=AVAILABLE,
        source_record_id="record-1",
        raw_payload_hash="e" * 64,
    )


class _Verifier:
    """Test double for a trusted original-response replay boundary."""

    def verify(self, fact: FundNavFact) -> bool:
        return fact == _fact()


@pytest.mark.parametrize("field", ["nav", "acc_nav"])
def test_nav_hydration_rejects_inexact_storage_conversion(field: str) -> None:
    row = FundNavFactModel(
        fund_code="TEST",
        nav_date=AVAILABLE.date(),
        source="test-provider",
        fetched_at=FETCHED,
        nav=Decimal("1.234567"),
        acc_nav=Decimal("2.345678"),
        daily_return=Decimal("-0.000001"),
    )
    fact = FundNavRepository._from_model(row)
    assert (fact.nav, fact.acc_nav, fact.daily_return) == (1.234567, 2.345678, -0.000001)
    setattr(row, field, Decimal("999999999999.123456"))
    with pytest.raises(DataFetchError) as failure:
        FundNavRepository._from_model(row)
    assert failure.value.code == "FUND_NAV_PRECISION_LOSS"


@pytest.mark.parametrize("case", ["naive", "future", "early", "missing_id", "bad_hash"])
def test_nav_rejects_invalid_availability(case: str) -> None:
    fact = _fact()
    changes = {
        "naive": {"available_at": AVAILABLE.replace(tzinfo=None)},
        "future": {"available_at": datetime(2026, 8, 5, tzinfo=UTC)},
        "early": {"available_at": datetime(2026, 8, 2, 12, tzinfo=UTC)},
        "missing_id": {"source_record_id": ""},
        "bad_hash": {"raw_payload_hash": "not-a-digest"},
    }
    with pytest.raises(ValueError, match="availability"):
        replace(fact, **changes[case])


@pytest.mark.django_db
def test_nav_verified_clock_round_trips_and_is_bound_to_publication() -> None:
    fact = _fact()
    repository = FundNavRepository(source_time_verifier=_Verifier())
    assert repository.bulk_upsert([fact]) == 1
    (restored,) = repository.get_series(fact.fund_code)
    assert restored == fact
    (reference,) = repository.list_publication_candidates([fact])
    assert reference.available_at == AVAILABLE
    assert reference.fetched_at == FETCHED
    assert reference.source_record_id == fact.source_record_id
    assert reference.raw_payload_hash == fact.raw_payload_hash
    assert repository.bulk_upsert([fact]) == 1


@pytest.mark.django_db
def test_nav_unverified_or_changed_clock_never_writes() -> None:
    fact = _fact()
    with pytest.raises(ValueError, match="unverified"):
        FundNavRepository().bulk_upsert([fact])
    with pytest.raises(ValueError, match="unverified"):
        FundNavRepository(_Verifier()).bulk_upsert([replace(fact, nav=2.0)])
    assert not FundNavFactModel.objects.exists()


@pytest.mark.django_db
def test_nav_legacy_cannot_downgrade_or_promote_published_row() -> None:
    fact = _fact()
    legacy = replace(fact, available_at=None, source_record_id="", raw_payload_hash="")
    repository = FundNavRepository(_Verifier())
    repository.bulk_upsert([legacy])
    with pytest.raises(ValueError, match="legacy_row_requires_revision"):
        repository.bulk_upsert([fact])
    FundNavFactModel.objects.all().delete()
    repository.bulk_upsert([fact])
    with pytest.raises(ValueError, match="verified_row_conflict"):
        repository.bulk_upsert([legacy])
    row = FundNavFactModel.objects.get()
    assert row.available_at == AVAILABLE and row.raw_payload_hash == fact.raw_payload_hash


@pytest.mark.django_db
def test_nav_failed_batch_rolls_back_prior_rows() -> None:
    fact = _fact()
    legacy = replace(fact, available_at=None, source_record_id="", raw_payload_hash="")
    repository = FundNavRepository(_Verifier())
    repository.bulk_upsert([legacy])
    other = replace(legacy, fund_code="F000002")
    with pytest.raises(ValueError, match="legacy_row_requires_revision"):
        repository.bulk_upsert([other, fact])
    assert FundNavFactModel.objects.count() == 1


@pytest.mark.django_db
def test_nav_legacy_source_reference_cannot_be_overwritten() -> None:
    fact = _fact()
    row = FundNavFactModel.objects.create(
        fund_code=fact.fund_code,
        nav_date=fact.nav_date,
        source=fact.source,
        nav=fact.nav,
        source_record_id=fact.source_record_id,
        raw_payload_hash=fact.raw_payload_hash,
    )
    legacy = replace(fact, available_at=None, source_record_id="", raw_payload_hash="", nav=2.0)
    with pytest.raises(ValueError, match="verified_row_conflict"):
        FundNavRepository().bulk_upsert([legacy])
    row.refresh_from_db()
    assert row.raw_payload_hash == fact.raw_payload_hash and float(row.nav) == fact.nav


@pytest.mark.django_db
@pytest.mark.parametrize("field", ["nav", "acc_nav", "daily_return"])
def test_nav_database_rounding_rejects_entire_verified_batch(field: str) -> None:
    first = _fact()
    second = replace(first, fund_code="F000002", **{field: 1.2345678})

    class _ExactVerifier:
        def verify(self, fact: FundNavFact) -> bool:
            return fact in (first, second)

    with pytest.raises(ValueError, match="verified_roundtrip_mismatch"):
        FundNavRepository(_ExactVerifier()).bulk_upsert([first, second])
    assert not FundNavFactModel.objects.exists()


def test_nav_accepts_the_local_midnight_boundary_and_rejects_the_previous_day() -> None:
    fact = _fact()
    midnight = datetime(2026, 8, 2, 16, tzinfo=UTC)
    assert replace(fact, available_at=midnight).available_at == midnight
    with pytest.raises(ValueError, match="availability"):
        replace(fact, available_at=datetime(2026, 8, 2, 15, 59, 59, tzinfo=UTC))


@pytest.mark.parametrize(
    "changes",
    [
        {"fund_code": ""},
        {"nav": 0.0},
        {"nav": True},
        {"acc_nav": -1.0},
        {"acc_nav": float("inf")},
        {"daily_return": float("nan")},
        {"daily_return": False},
    ],
)
def test_nav_value_validation_preserves_source_constraints(changes: dict[str, object]) -> None:
    with pytest.raises(ValueError, match="FundNavFact"):
        replace(_fact(), **changes)


@pytest.mark.django_db
@pytest.mark.parametrize("verdict", [1, "rejected", {"verified": False}])
def test_nav_verifier_requires_explicit_success_for_the_whole_batch(verdict: object) -> None:
    class InvalidVerdict:
        def verify(self, fact: FundNavFact) -> bool:
            return True if fact.fund_code == "F000001" else cast(bool, verdict)

    with pytest.raises(ValueError, match="fund_nav_source_time_unverified"):
        FundNavRepository(InvalidVerdict()).bulk_upsert(
            [_fact(), replace(_fact(), fund_code="F000002")]
        )
    assert not FundNavFactModel.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("name", "bad"),
    [
        ("source_record_id", ""),
        ("source_record_id", "  "),
        ("raw_payload_hash", ""),
        ("raw_payload_hash", "F" * 64),
        ("raw_payload_hash", "0" * 63),
        ("available_at", FETCHED + timedelta(seconds=1)),
    ],
)
def test_nav_malformed_historical_clock_never_becomes_publication_evidence(
    name: str, bad: object
) -> None:
    fact = _fact()
    repo = FundNavRepository(_Verifier())
    assert repo.bulk_upsert([fact]) == 1
    assert FundNavFactModel.objects.filter(fund_code=fact.fund_code).update(**{name: bad}) == 1
    actual = repo.get_latest(fact.fund_code)
    assert actual is not None and actual.available_at is None
    with pytest.raises(ValueError, match="fund_nav_source_time_unverified"):
        repo.list_publication_candidates([fact])


def _audit(fact: FundNavFact, **changes: object) -> RawAuditReference:
    audit = RawAudit(
        provider_name=fact.source,
        capability="fund_nav",
        status="ok",
        request_params={"code": fact.fund_code},
        row_count=1,
        fetched_at=fact.fetched_at,
        response_payload_hash=fact.raw_payload_hash,
        run_id=str(uuid4()),
        ingested_run_id=str(uuid4()),
    )
    return RawAuditRepository().log(replace(audit, **changes)).exact_reference()


@pytest.mark.django_db
def test_nav_ingestion_follows_the_authenticated_raw_audit() -> None:
    fact = _fact()
    ref = _audit(fact)
    repo = FundNavRepository(_Verifier(), reopen_audit=lambda f: ref if f == fact else None)
    assert repo.bulk_upsert([fact]) == 1
    row = FundNavFactModel.objects.get()
    assert row.ingested_run_id == UUID(ref.ingested_run_id) != UUID(ref.run_id)
    assert repo.bulk_upsert([fact]) == 1
    assert FundNavFactModel.objects.count() == 1
    assert len(repo.list_publication_candidates([fact])) == 1
    other = _audit(fact)
    drift = FundNavRepository(_Verifier(), reopen_audit=lambda f: other)
    for check in (drift.bulk_upsert, drift.list_publication_candidates):
        with pytest.raises(ValueError, match="fund_nav_ingestion"):
            check([fact])
    row.refresh_from_db()
    assert row.ingested_run_id == UUID(ref.ingested_run_id)


@pytest.mark.django_db
@pytest.mark.parametrize(
    "changes",
    [
        {"provider_name": "other"},
        {"capability": "quote"},
        {"status": "error"},
        {"row_count": 0},
        {"redacted": False},
        {"fetched_at": FETCHED + timedelta(microseconds=1)},
        {"response_payload_hash": "0" * 64},
        {"run_id": str(UUID(int=0))},
        {"ingested_run_id": str(UUID(int=0))},
    ],
)
def test_nav_ingestion_requires_the_exact_successful_response(changes) -> None:
    fact = _fact()
    if changes.get("redacted") is False:
        with pytest.raises(ValidationError, match="must be marked redacted"):
            _audit(fact, **changes)
        # An already corrupt audit can carry a matching content digest.
        ref = _audit(fact)
        original = RawAuditRepository().get_by_id(ref.raw_audit_id)
        assert original is not None
        digest = raw_audit_content_hash(replace(original, redacted=False))
        assert (
            RawAuditModel.objects.filter(pk=ref.raw_audit_id).update(
                redacted=False, content_hash=digest
            )
            == 1
        )
        ref = replace(ref, content_hash=digest)
    else:
        ref = _audit(fact, **changes)
    with pytest.raises(ValueError, match="fund_nav_ingestion"):
        FundNavRepository(_Verifier(), reopen_audit=lambda f: ref).bulk_upsert([fact])
    assert not FundNavFactModel.objects.exists()


@pytest.mark.django_db
def test_nav_ingestion_cannot_promote_unbound_rows_or_use_tampered_audits() -> None:
    fact = _fact()
    ref = _audit(fact)
    with pytest.raises(ValueError, match="fund_nav_source_time_unverified"):
        FundNavRepository(reopen_audit=lambda f: ref).bulk_upsert([fact])
    for bad in (
        None,
        replace(ref, version="2"),
        replace(ref, run_id=str(uuid4())),
        replace(ref, ingested_run_id=str(uuid4())),
        replace(ref, raw_audit_id="0" + ref.raw_audit_id),
    ):
        with pytest.raises(ValueError, match="fund_nav_ingestion"):
            FundNavRepository(_Verifier(), reopen_audit=lambda f, pin=bad: pin).bulk_upsert([fact])
    assert not FundNavFactModel.objects.exists()
    repo = FundNavRepository(_Verifier(), reopen_audit=lambda f: ref)
    legacy = replace(fact, available_at=None, source_record_id="", raw_payload_hash="")
    with pytest.raises(ValueError, match="fund_nav_ingestion"):
        repo.bulk_upsert([legacy])
    FundNavRepository(_Verifier()).bulk_upsert([fact])
    with pytest.raises(ValueError, match="fund_nav_ingestion"):
        repo.bulk_upsert([fact])
    assert FundNavFactModel.objects.get().ingested_run_id is None
    RawAuditModel.objects.filter(pk=ref.raw_audit_id).update(request_params={"code": "other"})
    with pytest.raises(ValueError, match="fund_nav_ingestion_audit"):
        repo.bulk_upsert([fact])


@pytest.mark.django_db
def test_nav_ingestion_duplicate_or_changed_audit_rolls_back_batch() -> None:
    first = _fact()
    second = replace(first, fund_code="F000002")
    ref = _audit(first)

    class Both:
        def verify(self, fact: FundNavFact) -> bool:
            return fact in (first, second)

    repo = FundNavRepository(Both(), reopen_audit=lambda f: ref)
    with pytest.raises(ValueError, match="fund_nav_ingestion"):
        repo.bulk_upsert([first, second])
    assert not FundNavFactModel.objects.exists()
    pins = iter([ref, _audit(first)])
    with pytest.raises(ValueError, match="fund_nav_ingestion"):
        FundNavRepository(Both(), reopen_audit=lambda f: next(pins)).bulk_upsert([first])
    assert not FundNavFactModel.objects.exists()


def _research_batch(material=ingestion):
    source, archive = material()
    rows = NavIngestionReplay(source, archive).facts
    actual = {}
    requests = []
    for primary, fact, request in zip(source.primaries, rows, source.requests[:10], strict=True):
        pin = _audit(fact)
        actual[primary.request_id] = NavIngestionAudit(pin, fact.raw_payload_hash)
        requests.append(replace(request, audit_ref=pin.raw_audit_id, audit_hash=pin.content_hash))
    source = replace(source, requests=(*requests, *source.requests[10:]))
    custody = type(archive)(source, actual)
    replay = NavIngestionReplay(source, custody)
    return replay, custody, FundNavRepository(replay, reopen_audit=replay.reopen_audit)


@pytest.mark.django_db
@pytest.mark.parametrize("fault", ["partial", "duplicate", "no_audit", "other_audit", "revoked"])
def test_research_ingestion_rejects_unbound_batches(fault):
    replay, custody, repo = _research_batch()
    rows = list(replay.facts)
    if fault == "partial":
        rows = rows[:1]
    elif fault == "duplicate":
        rows.append(rows[0])
    elif fault == "no_audit":
        repo = FundNavRepository(replay)
    elif fault == "other_audit":
        other = _audit(rows[-1])
        repo = FundNavRepository(
            replay, reopen_audit=lambda f: other if f == rows[-1] else replay.reopen_audit(f)
        )
    elif fault == "revoked":
        custody.scope = None
    with pytest.raises(ValueError):
        repo.bulk_upsert(rows)
    assert not FundNavFactModel.objects.exists()


@pytest.mark.django_db
def test_research_ingestion_resolves_real_fact_keys_in_frozen_order():
    replay, custody, repo = _research_batch()
    with transaction.atomic():
        assert repo.bulk_upsert(list(reversed(replay.facts))) == 10
        bound = repo.resolve_ingested_group()
        assert len(bound) == 10
        for row, fact in zip(bound, replay.facts, strict=True):
            stored = FundNavFactModel.objects.get(pk=row.fact_id)
            pin = custody.audits[row.primary.request_id].reference
            assert stored.fund_code == fact.fund_code == row.primary.fund_code
            assert row.fact_nav_decimal == stored.nav == row.primary.nav_decimal
            assert row.raw_payload_hash == stored.raw_payload_hash != row.primary.body_hash
            assert row.raw_audit_hash == pin.content_hash and row.raw_audit_id == pin.raw_audit_id
            assert row.run_id == pin.run_id != pin.ingested_run_id
            assert row.ingested_run_id == str(stored.ingested_run_id) == pin.ingested_run_id
        refs = repo.list_publication_candidates(replay.facts)
        assert [row.fact_content_hash for row in bound] == [r.fact_content_hash for r in refs]
        assert repo.bulk_upsert(list(replay.facts)) == 10
        assert repo.resolve_ingested_group() == bound
        assert FundNavFactModel.objects.count() == 10
    with pytest.raises(ValueError):
        repo.list_publication_candidates(replay.facts[:-1])


@pytest.mark.django_db(transaction=True)
def test_research_ingestion_cannot_commit_before_candidate_readback():
    replay, _, repo = _research_batch()
    assert not transaction.get_connection().in_atomic_block
    with pytest.raises(ValueError, match="fund_nav_ingestion_batch_unbound"):
        repo.bulk_upsert(list(replay.facts))
    with pytest.raises(ValueError, match="fund_nav_ingestion_batch_unbound"):
        repo.resolve_ingested_group()
    assert not FundNavFactModel.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("mode", ["count", "late", "group"])
def test_research_ingestion_cannot_leave_nine_rows_on_rejected_reuse(mode):
    replay, _, repo = _research_batch()
    rows = list(replay.facts)
    with transaction.atomic():
        repo.bulk_upsert(rows)
        FundNavFactModel.objects.exclude(fund_code=rows[-1].fund_code).delete()
        FundNavFactModel.objects.update(quality_status="rejected")
    original = FundNavFactModel.objects.get().pk
    # The caller may catch an error to record it and commit its outer transaction.
    with transaction.atomic():
        with pytest.raises(ValueError, match="fund_nav_ingestion_candidate_conflict"):
            if mode == "group":
                repo.ingest_research_group()
            else:
                repo.bulk_upsert(rows)
            if mode == "late":
                repo.resolve_ingested_group()
    assert list(FundNavFactModel.objects.values_list("pk", "quality_status")) == [
        (original, "rejected")
    ]


@pytest.mark.django_db(transaction=True)
def test_research_ingestion_returns_the_whole_batch_before_commit():
    replay, _, repo = _research_batch()
    with pytest.raises(ValueError, match="fund_nav_ingestion_batch_unbound"):
        repo.ingest_research_group()
    with transaction.atomic():
        with pytest.raises(ValueError, match="fund_nav_ingestion_batch_unbound"):
            FundNavRepository().ingest_research_group()
        bound = repo.ingest_research_group()
        assert bound == repo.resolve_ingested_group()
        assert tuple(b.primary for b in bound) == replay.primaries
        assert repo.ingest_research_group() == bound
    assert FundNavFactModel.objects.count() == 10


@pytest.mark.django_db
@pytest.mark.parametrize("fault", ["revoked", "lost", "quality", "wrong_run", "wrong_time"])
def test_research_ingestion_late_conflict_rolls_back_all_rows(fault):
    replay, custody, repo = _research_batch()
    with pytest.raises(ValueError), transaction.atomic():
        repo.bulk_upsert(list(replay.facts))
        last = FundNavFactModel.objects.filter(fund_code=replay.facts[-1].fund_code)
        if fault == "revoked":
            custody.request_scope = None
        elif fault == "lost":
            last.delete()
        elif fault == "quality":
            last.update(quality_status="rejected")
        elif fault == "wrong_run":
            last.update(ingested_run_id=uuid4())
        elif fault == "wrong_time":
            last.update(fetched_at=replay.facts[-1].fetched_at + timedelta(seconds=1))
        repo.resolve_ingested_group()
    assert not FundNavFactModel.objects.exists()


@pytest.mark.django_db
def test_l1_research_ingestion_keeps_bound_separate_and_audited():
    from tests.unit.data_center.test_personal_research_nav_originals import l1_ingestion

    replay, _, repo = _research_batch(l1_ingestion)
    first = replay.facts[0]
    with transaction.atomic():
        bindings = repo.ingest_research_group()
        assert len(bindings) == 10
        row = FundNavFactModel.objects.get(pk=bindings[0].fact_id)
        assert row.nav_date == date(2026, 12, 18) and row.available_at is None
        assert row.fetched_at == first.fetched_at and row.extra == first.extra
        assert row.source_record_id == first.source_record_id
        assert bindings == repo.resolve_ingested_group()
        with pytest.raises(ValueError):
            FundNavRepository().bulk_upsert([first])
        row.extra["l1_available_by"] = row.fetched_at.isoformat()
        row.save(update_fields=["extra"])
        with pytest.raises(ValueError):
            repo.resolve_ingested_group()
