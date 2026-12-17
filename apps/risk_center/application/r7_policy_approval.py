"""Exact R7 approval subject for the standalone historical-analogy pilot."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from datetime import datetime
from typing import Final

from core.integration.r7_policy import R7SubjectData

# Trust anchor for the R7 slice of strat-01-selection-2026-12-16.json.
# It identifies the review subject only. It confers no approval.
SUBJECT_SHA256: Final = "394861d36ebf8079e886dd309d2a6694c1ec2e4eedd1b72d12247847523cd0e6"
CAPABILITY: Final = "risk_center.scenario_governance.r7_sample_policy"


def canonical(value: object) -> str:
    """Serialize the exact selection deterministically, independent of database key order."""
    return json.dumps(
        value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )


@dataclass(frozen=True, slots=True)
class R7Subject(R7SubjectData):
    """Metadata read exclusively from the pinned subject, never from request headers."""

    @classmethod
    def parse(cls, payload: object) -> R7Subject:
        """Verify every byte of the normalized subject before trusting any field."""
        body = canonical(payload)
        if hashlib.sha256(body.encode()).hexdigest() != SUBJECT_SHA256:
            raise ValueError("unrecognized R7 selection fingerprint")
        data = json.loads(body)
        selected = data["selection"]
        scenario = selected["scenario"]
        params = selected["draft_policy_parameters"]
        return cls(
            body,
            scenario["key"],
            scenario["revision_id"],
            scenario["revision_hash"],
            scenario["version"],
            data["policy_id"],
            params["policy_version"],
            selected["scope"]["content_hash"],
            selected["draft_policy_definition_hash"],
            datetime.fromisoformat(params["activated_at"]),
            datetime.fromisoformat(params["valid_until"]),
        )
