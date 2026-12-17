"""Golden rules for imported-execution match ambiguity and review states."""

from datetime import UTC, datetime

import pytest

from apps.decision_rhythm.application.execution_link_matching import (
    assess_imported_execution_candidates,
)
from apps.decision_rhythm.domain.execution_link_matching import (
    ExecutionMatchCandidate,
    assess_manual_execution_candidates,
    execution_link_match_status,
)


def test_zero_one_and_many_candidates_have_distinct_non_authoritative_states() -> None:
    empty = assess_manual_execution_candidates([])
    single = assess_manual_execution_candidates([ExecutionMatchCandidate("rec-a", 0.9)])
    multiple = assess_manual_execution_candidates(
        [ExecutionMatchCandidate("rec-a", 0.9), ExecutionMatchCandidate("rec-b", 0.8)]
    )

    assert empty.match_method == "manual_only"
    assert empty.candidate_recommendation_ids == ()
    assert single.match_method == "auto"
    assert single.recommendation_id == "rec-a"
    assert single.candidate_recommendation_ids == ("rec-a",)
    assert multiple.match_method == "ambiguous"
    assert multiple.recommendation_id == ""
    assert multiple.candidate_recommendation_ids == ("rec-a", "rec-b")
    assert multiple.match_confidence == 0.0


def test_duplicate_candidates_and_invalid_confidence_fail_closed() -> None:
    with pytest.raises(ValueError, match="unique"):
        assess_manual_execution_candidates(
            [ExecutionMatchCandidate("rec-a", 0.9), ExecutionMatchCandidate("rec-a", 0.8)]
        )
    with pytest.raises(ValueError, match="confidence"):
        ExecutionMatchCandidate("rec-a", float("nan"))
    with pytest.raises(ValueError, match="recommendation_id"):
        ExecutionMatchCandidate(" ", 0.9)


def test_application_boundary_narrows_legacy_candidate_mappings() -> None:
    result = assess_imported_execution_candidates([{"recommendation_id": "rec-legacy"}])

    assert result.recommendation_id == "rec-legacy"
    assert result.match_confidence == 0.85
    with pytest.raises(TypeError, match="mapping"):
        assess_imported_execution_candidates(["invalid"])  # type: ignore[list-item]
    with pytest.raises(ValueError, match="numeric"):
        assess_imported_execution_candidates(
            [{"recommendation_id": "rec-a", "match_confidence": "bad"}]
        )


@pytest.mark.parametrize(
    ("method", "confirmed_by", "confirmed_at", "expected"),
    [
        ("auto", None, None, "heuristic_unconfirmed"),
        ("ambiguous", None, None, "ambiguous"),
        ("manual_only", None, None, "manual_only"),
        ("manual", 7, datetime.now(UTC), "manual_confirmed"),
        ("manual", None, None, "manual_unconfirmed"),
        ("legacy_unknown", None, None, "unknown"),
    ],
)
def test_review_status_exposes_confirmation_and_unknown_methods(
    method: str,
    confirmed_by: int | None,
    confirmed_at: datetime | None,
    expected: str,
) -> None:
    assert (
        execution_link_match_status(
            match_method=method,
            confirmed_by_id=confirmed_by,
            confirmed_at=confirmed_at,
        )
        == expected
    )
