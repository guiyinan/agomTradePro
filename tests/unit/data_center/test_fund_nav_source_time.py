"""NAV availability is retained only after explicit source verification."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import cast

import pytest

from apps.data_center.domain.entities import FundNavFact
from apps.data_center.infrastructure.fund_nav_repository import FundNavRepository
from apps.data_center.infrastructure.models import FundNavFactModel
from core.exceptions import DataFetchError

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
