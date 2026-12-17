"""Pure rules for manual-execution recommendation matching and confirmation."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from math import isfinite
from typing import Literal


@dataclass(frozen=True, slots=True)
class ExecutionMatchCandidate:
    """One recommendation that could explain an imported execution."""

    recommendation_id: str
    match_confidence: float

    def __post_init__(self) -> None:
        """Require one bounded recommendation identity and explicit confidence."""

        if (
            type(self.recommendation_id) is not str
            or not self.recommendation_id
            or self.recommendation_id.strip() != self.recommendation_id
            or len(self.recommendation_id) > 64
        ):
            raise ValueError("recommendation_id is invalid")
        if (
            isinstance(self.match_confidence, bool)
            or not isinstance(self.match_confidence, (int, float))
            or not isfinite(self.match_confidence)
            or not 0.0 <= self.match_confidence <= 1.0
        ):
            raise ValueError("match_confidence is invalid")


@dataclass(frozen=True, slots=True)
class ManualExecutionMatchAssessment:
    """A non-authoritative match or ambiguity that requires human confirmation."""

    match_method: Literal["auto", "ambiguous", "manual_only"]
    recommendation_id: str
    candidate_recommendation_ids: tuple[str, ...]
    match_confidence: float


def assess_manual_execution_candidates(
    candidates: Sequence[ExecutionMatchCandidate],
) -> ManualExecutionMatchAssessment:
    """Preserve zero, one, or many candidates without claiming user adoption."""

    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        raise ValueError("candidates must be a typed sequence")
    checked: list[ExecutionMatchCandidate] = []
    for candidate in candidates:
        if type(candidate) is not ExecutionMatchCandidate:
            raise ValueError("candidate must be an ExecutionMatchCandidate")
        candidate.__post_init__()
        checked.append(candidate)
    identifiers = tuple(candidate.recommendation_id for candidate in checked)
    if len(set(identifiers)) != len(identifiers):
        raise ValueError("candidate recommendation identities must be unique")
    if not checked:
        return ManualExecutionMatchAssessment("manual_only", "", (), 0.0)
    if len(checked) == 1:
        candidate = checked[0]
        return ManualExecutionMatchAssessment(
            "auto",
            candidate.recommendation_id,
            identifiers,
            candidate.match_confidence,
        )
    return ManualExecutionMatchAssessment("ambiguous", "", identifiers, 0.0)


def execution_link_match_status(
    *,
    match_method: str,
    confirmed_by_id: int | None,
    confirmed_at: datetime | None,
) -> str:
    """Project persisted match and confirmation fields into a stable review state."""

    if match_method == "auto":
        return "heuristic_unconfirmed"
    if match_method == "ambiguous":
        return "ambiguous"
    if match_method == "manual_only":
        return "manual_only"
    if match_method == "manual":
        if (
            isinstance(confirmed_by_id, int)
            and not isinstance(confirmed_by_id, bool)
            and confirmed_by_id > 0
            and confirmed_at is not None
        ):
            return "manual_confirmed"
        return "manual_unconfirmed"
    return "unknown"


__all__ = [
    "ExecutionMatchCandidate",
    "ManualExecutionMatchAssessment",
    "assess_manual_execution_candidates",
    "execution_link_match_status",
]
