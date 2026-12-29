"""Financial publication policy3 source provenance contracts."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest

from apps.data_center import financial_source_time_composition
from apps.data_center.application.publication_utils import publication_member_from_reference
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.infrastructure.financial_decision_evidence_codec import (
    decode_financial_decision_evidence,
)
from apps.data_center.infrastructure.financial_fact_repository import (
    FinancialFactProvenanceConflictError,
    _financial_publication_reference,
)
from apps.data_center.infrastructure.financial_source_policy import (
    requires_verified_financial_source_evidence,
)
from apps.data_center.infrastructure.models import FinancialFactModel
from apps.data_center.infrastructure.publication_fact_evidence import (
    publication_fact_reference_for_dataset,
)
from apps.data_center.infrastructure.publication_member_store import (
    _fact_hash_when_provenance_matches,
)
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from tests.component.data_center.test_financial_source_provenance import (
    _decision_projection,
    _decision_transport_extra,
)

ANNOUNCED_AT = datetime(2026, 9, 10, 8, 0, tzinfo=UTC)
AVAILABLE_AT = ANNOUNCED_AT + timedelta(minutes=5)
FETCHED_AT = AVAILABLE_AT + timedelta(minutes=5)
PUBLISHED_AT = FETCHED_AT + timedelta(minutes=5)
FINANCIAL_DATASET = "equity.financial.fact"
SOURCE_HASH = "a" * 64


def _row(
    *,
    announced_at: datetime | None = ANNOUNCED_AT,
    available_at: datetime | None = AVAILABLE_AT,
    fetched_at: datetime | None = FETCHED_AT,
    source_record_id: str = "provider-record-1",
    raw_payload_hash: str = SOURCE_HASH,
    extra: dict[str, object] | None = None,
) -> FinancialFactModel:
    """Build an unsaved ORM row with explicit source provenance fields."""

    return FinancialFactModel(
        pk=1,
        asset_code="000001.SZ",
        period_end=date(2026, 6, 30),
        period_type="quarterly",
        metric_code="revenue",
        value=Decimal("123.4500"),
        unit="CNY",
        source="provider-main",
        report_date=date(2026, 9, 9),
        fetched_at=fetched_at,
        extra=extra if extra is not None else {"raw_payload_scope": "record_response_body"},
        source_record_id=source_record_id,
        raw_payload_hash=raw_payload_hash,
        announced_at=announced_at,
        available_at=available_at,
    )


def _policy(version: str, required_evidence: tuple[str, ...]) -> PublicationPolicy:
    """Build a financial policy with the requested immutable version."""

    return PublicationPolicy(
        dataset=DatasetKey(FINANCIAL_DATASET, "1.0", "1.0"),
        minimum_coverage_ratio=1.0,
        allow_partial=True,
        conflict_action="quarantine",
        required_evidence=required_evidence,
        retention_days=3650,
        policy_version=version,
    )


def _policy3() -> PublicationPolicy:
    """Return the strict financial policy3 evidence contract."""

    return _policy(
        "3",
        (
            "source",
            "observed_at",
            "available_at",
            "fetched_at",
            "payload_hash",
            "fact_content_hash",
            "source_record_id",
            "published_at",
            "raw_payload_hash",
            "raw_payload_scope",
        ),
    )


def _policy2() -> PublicationPolicy:
    """Return the archived versioned contract that used normalized fallback evidence."""

    return _policy(
        "2",
        (
            "source",
            "observed_at",
            "available_at",
            "fetched_at",
            "payload_hash",
            "fact_content_hash",
        ),
    )


def _bound_row(*, date_only: bool = False) -> FinancialFactModel:
    announced = ANNOUNCED_AT.replace(hour=0) if date_only else ANNOUNCED_AT
    available = announced + timedelta(days=1) if date_only else AVAILABLE_AT
    projection = _decision_projection(announced_at=announced, available_at=available)
    original = projection["artifact_reference"]
    assert isinstance(original, dict)
    original["body_scope"] = "record_response_body"
    if date_only:
        witness = projection["source_time_witness"]
        assert isinstance(witness, dict)
        witness.update(
            availability_basis="provider_date_next_session", source_time_precision="date"
        )
    row = _row(
        announced_at=announced,
        available_at=available,
        fetched_at=available + timedelta(minutes=5),
        extra={
            **_decision_transport_extra(projection),
            "raw_payload_scope": "record_response_body",
        },
    )
    row.report_date = announced.date()
    row.decision_evidence = projection
    return row


def test_source_timestamp_requirement_does_not_depend_on_other_evidence_keys(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        PublicationPolicyRepository, "get_active", lambda *_: _policy("3", ("published_at",))
    )
    assert requires_verified_financial_source_evidence()


def test_policy3_accepts_only_original_financial_source_evidence(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify the exact row at selection and independently again at member replay."""
    row = _bound_row()
    expected = decode_financial_decision_evidence(row.decision_evidence)
    assert expected is not None
    monkeypatch.setattr(
        financial_source_time_composition,
        "verify_retained_financial_source_time_evidence",
        lambda decision: decision == expected,
    )
    reference = _financial_publication_reference(row, True, lambda decision: decision == expected)
    assert reference.source_record_id == "provider-record-1"
    assert reference.raw_payload_hash == SOURCE_HASH
    assert reference.raw_payload_scope == "record_response_body"
    assert reference.source_published_at == ANNOUNCED_AT
    validate_publication_evidence(_policy3(), [reference], published_at=PUBLISHED_AT)
    member = publication_member_from_reference(
        reference, member_id="one", publication_id="original", dataset_key=FINANCIAL_DATASET
    )
    assert (
        publication_fact_reference_for_dataset(
            row, dataset_key=FINANCIAL_DATASET, require_verified_source_evidence=True
        )
        == reference
    )
    assert _fact_hash_when_provenance_matches((member,), row) == reference.fact_content_hash
    monkeypatch.setattr(
        financial_source_time_composition,
        "verify_retained_financial_source_time_evidence",
        lambda _: False,
    )
    assert _fact_hash_when_provenance_matches((member,), row) is None
    with pytest.raises(FinancialFactProvenanceConflictError, match="independently reverified"):
        publication_fact_reference_for_dataset(
            row, dataset_key=FINANCIAL_DATASET, require_verified_source_evidence=True
        )


def test_unregistered_exact_timestamp_cannot_rely_only_on_a_caller_verifier() -> None:
    """A permissive callback cannot admit an unregistered source to strict publication."""
    row = _bound_row()
    with pytest.raises(FinancialFactProvenanceConflictError, match="independently reverified"):
        _financial_publication_reference(row, True, lambda _: True)


def test_verified_date_only_source_is_never_an_exact_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    row = _bound_row(date_only=True)
    monkeypatch.setattr(
        financial_source_time_composition,
        "verify_retained_financial_source_time_evidence",
        lambda _: True,
    )
    monkeypatch.setattr(row, "published_at", row.announced_at, raising=False)
    legacy = _financial_publication_reference(row, False, lambda _: True)
    assert legacy.source_published_at is None
    day_member = publication_member_from_reference(
        legacy, member_id="one", publication_id="original", dataset_key=FINANCIAL_DATASET
    )
    assert _fact_hash_when_provenance_matches((day_member,), row) == legacy.fact_content_hash
    forged = replace(day_member, source_published_at=row.announced_at)
    assert _fact_hash_when_provenance_matches((forged,), row) is None
    with pytest.raises(FinancialFactProvenanceConflictError, match="exact"):
        _financial_publication_reference(row, True, lambda _: True)
    with pytest.raises(FinancialFactProvenanceConflictError, match="exact"):
        publication_fact_reference_for_dataset(
            row, dataset_key=FINANCIAL_DATASET, require_verified_source_evidence=True
        )


@pytest.mark.parametrize(
    "damage", ["missing", "clock", "provider", "notice", "scope", "body", "count"]
)
def test_direct_publication_and_replay_reject_unbound_source_time(
    damage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    row = _bound_row()
    if damage == "missing":
        row.decision_evidence = {}
    elif damage == "clock":
        row.announced_at = ANNOUNCED_AT - timedelta(minutes=1)
    elif damage == "provider":
        row.source = "unrelated"
    elif damage == "notice":
        row.report_date = ANNOUNCED_AT.date() - timedelta(days=1)
    elif damage == "scope":
        row.extra["raw_payload_scope"] = "batch_response_body"
    elif damage == "body":
        row.raw_payload_hash = "c" * 64
    elif damage == "count":
        row.extra["financial_source_time_matched_row_count"] = True
    monkeypatch.setattr(
        financial_source_time_composition,
        "verify_retained_financial_source_time_evidence",
        lambda _: True,
    )
    legacy = publication_fact_reference_for_dataset(row, dataset_key=FINANCIAL_DATASET)
    forged = publication_member_from_reference(
        replace(legacy, source_published_at=row.announced_at),
        member_id="one",
        publication_id="forged",
        dataset_key=FINANCIAL_DATASET,
    )
    assert _fact_hash_when_provenance_matches((forged,), row) is None
    with pytest.raises(FinancialFactProvenanceConflictError):
        publication_fact_reference_for_dataset(
            row, dataset_key=FINANCIAL_DATASET, require_verified_source_evidence=True
        )


def test_policy3_rejects_missing_source_record_id_without_natural_key_fallback() -> None:
    """A blank source record ID cannot be replaced with the natural key."""

    with pytest.raises(ValueError, match="source_record_id"):
        publication_fact_reference_for_dataset(
            _row(source_record_id=""),
            dataset_key=FINANCIAL_DATASET,
            require_verified_source_evidence=True,
        )


def test_policy3_rejects_missing_raw_hash_without_normalized_row_fallback() -> None:
    """A blank raw hash cannot be replaced with the normalized row digest."""

    with pytest.raises(ValueError, match="raw_payload_hash"):
        publication_fact_reference_for_dataset(
            _row(raw_payload_hash=""),
            dataset_key=FINANCIAL_DATASET,
            require_verified_source_evidence=True,
        )


def test_policy3_rejects_announcement_after_source_availability() -> None:
    """A source announcement after availability is an impossible witness."""

    with pytest.raises(ValueError, match="announced_at"):
        publication_fact_reference_for_dataset(
            _row(announced_at=AVAILABLE_AT + timedelta(seconds=1)),
            dataset_key=FINANCIAL_DATASET,
            require_verified_source_evidence=True,
        )


def test_policy2_keeps_normalized_fallback_for_legacy_rows() -> None:
    """Archived policy2 can still read rows written before source provenance."""

    row = _row(
        announced_at=None,
        source_record_id="",
        raw_payload_hash="",
        extra={},
    )
    reference = publication_fact_reference_for_dataset(row, dataset_key=FINANCIAL_DATASET)

    assert reference.source_record_id == reference.natural_key
    assert reference.raw_payload_hash
    assert reference.source_published_at is None
    assert reference.raw_payload_scope == ""
    validate_publication_evidence(_policy2(), [reference], published_at=PUBLISHED_AT)
