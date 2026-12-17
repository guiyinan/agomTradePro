"""Application boundary for imported-execution recommendation candidates."""

from collections.abc import Mapping, Sequence

from apps.decision_rhythm.domain.execution_link_matching import (
    ExecutionMatchCandidate,
    ManualExecutionMatchAssessment,
    assess_manual_execution_candidates,
)
from shared.numeric import safe_float


def assess_imported_execution_candidates(
    candidates: Sequence[Mapping[str, object]],
) -> ManualExecutionMatchAssessment:
    """Narrow legacy repository mappings before applying manual-match Domain rules."""

    if not isinstance(candidates, Sequence) or isinstance(candidates, (str, bytes)):
        raise ValueError("execution candidates must be a sequence of mappings")
    narrowed: list[ExecutionMatchCandidate] = []
    for raw in candidates:
        if not isinstance(raw, Mapping):
            raise TypeError("execution candidate must be a mapping")
        recommendation_id = raw.get("recommendation_id")
        if not isinstance(recommendation_id, str):
            raise ValueError("execution candidate recommendation_id must be text")
        raw_confidence = raw.get("match_confidence")
        confidence = 0.85 if raw_confidence is None else safe_float(raw_confidence)
        if confidence is None:
            raise ValueError("execution candidate confidence must be numeric")
        narrowed.append(ExecutionMatchCandidate(recommendation_id, confidence))
    return assess_manual_execution_candidates(narrowed)


__all__ = ["assess_imported_execution_candidates"]
