"""Read the retained CAL-04 public trial, never live prices or SYSTEM history."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time
from hashlib import sha256
from pathlib import Path, PureWindowsPath
from zoneinfo import ZoneInfo

from apps.research.domain.etf_activity import (
    ActivityConfig,
    MembershipEvidence,
    TurnoverObservation,
)
from core.exceptions import DataValidationError
from shared.numeric import safe_float

# §13.26 pins one immutable research artifact. Never trust a replacement manifest
# or open paths supplied by the manifest (some refer to the original machine).
_INDEX_DIGEST = "85041b14430b31e02e9d2aa87d1d763295afeb227c8da34109608d04d8f03798"


def _verified(path: Path, digest: str) -> bytes:
    if not path.is_file() or path.stat().st_size > 8_000_000:
        raise DataValidationError(code="SNAPSHOT_UNAVAILABLE")
    body = path.read_bytes()
    if sha256(body).hexdigest() != digest:
        raise DataValidationError(code="SNAPSHOT_CHANGED")
    return body


def _file_hashes(entries: Mapping[str, str]) -> dict[str, str]:
    return {PureWindowsPath(name).name: digest for name, digest in entries.items()}


@dataclass(frozen=True, slots=True)
class PublicDay:
    """Supply only the requested day's admitted members and preceding SSE window."""

    config: ActivityConfig
    day: date
    snapshot_at: datetime
    sessions: tuple[date, ...]
    evidence: tuple[MembershipEvidence, ...]
    observations: tuple[TurnoverObservation, ...]
    scale: Mapping[str, float | None]
    expected_multiple: float | None
    expected_level: str

    def read_membership(self, pool_id: str, known_at: datetime) -> Sequence[MembershipEvidence]:
        """Return admissions bounded by the historical session, not the snapshot date."""
        if pool_id != self.config.version or known_at != self.snapshot_at:
            raise DataValidationError(code="SNAPSHOT_SCOPE_CHANGED")
        return self.evidence

    def read_sessions(self, through: date) -> Sequence[date]:
        """Return the comparable sessions for this observation only."""
        return tuple(day for day in self.sessions if day <= through)

    def read_turnover(
        self, etf_ids: Sequence[str], start: date, end: date
    ) -> Sequence[TurnoverObservation]:
        """Read actual daily yuan amounts, including across share conversions."""
        return tuple(
            row
            for row in self.observations
            if row.etf_id in etf_ids and start <= row.session_on <= end
        )

    def read_lagged_scale(
        self, etf_ids: Sequence[str], known_at: datetime
    ) -> Mapping[str, float | None]:
        """Use only year-end assets from already disclosed reports for coverage."""
        if known_at != self.snapshot_at:
            raise DataValidationError(code="SNAPSHOT_SCOPE_CHANGED")
        return {code: self.scale.get(code) for code in etf_ids}


def _daily_amounts(
    root: Path,
    inputs: Mapping[str, str],
    receipts: Mapping[str, datetime],
    code: str,
    window: tuple[date, ...],
) -> tuple[TurnoverObservation, ...]:
    amounts: dict[date, TurnoverObservation] = {}
    for suffix in ("days-0-750.json", "days--2800--1.json"):
        name = f"{code}-{suffix}"
        bars = json.loads(_verified(root / name, inputs[name]))
        if bars["code"] != code:
            raise DataValidationError(code="SNAPSHOT_MISMATCH")
        for bar in bars["kline"]:
            session = date.fromisoformat(str(bar[0]))
            if session not in window:
                continue
            amount = safe_float(bar[-1])
            if session in amounts and amounts[session].turnover != amount:
                raise DataValidationError(code="SNAPSHOT_BAR_CONFLICT")
            amounts.setdefault(session, TurnoverObservation(code, session, amount, receipts[name]))
    return tuple(amounts.values())


def load_public_day(root: Path, requested: date | None) -> PublicDay:
    """Verify the trial, reconstruct its ports and retain a separate scoring cross-check."""
    if not root.is_absolute() or str(root).startswith("//") or root.drive.startswith("\\\\"):
        raise DataValidationError(code="SNAPSHOT_UNAVAILABLE")
    index = json.loads(_verified(root / "index.json", _INDEX_DIGEST))
    hashes = _file_hashes(index["sha256"])
    result = json.loads(_verified(root / "result.json", hashes["result.json"]))
    daily = json.loads(_verified(root / "daily.json", result["observation_file"]))
    day = requested or date.fromisoformat(result["last"])
    if day > date.fromisoformat(result["last"]):
        raise DataValidationError(code="AFTER_SNAPSHOT")
    saved = next((row for row in daily if row["day"] == day.isoformat()), None)
    if saved is None:
        raise DataValidationError(code="DAY_NOT_OBSERVED")
    spec = json.loads(_verified(root / "spec.json", result["spec"]))
    inputs = _file_hashes(spec["inputs"])
    config = ActivityConfig(version=spec["id"])
    sessions = json.loads(_verified(root / "calendar.json", inputs["calendar.json"]))
    end = sessions.index(day.isoformat())
    window = tuple(
        date.fromisoformat(s) for s in sessions[end - config.baseline_sessions : end + 1]
    )
    receipts = {
        row["name"]: datetime.fromisoformat(row["recorded"])
        for line in _verified(root / "receipts.jsonl", hashes["receipts.jsonl"]).splitlines()
        if (row := json.loads(line)).get("status") == 200 and "-days-" in row["name"]
    }
    evidence = []
    for report in json.loads(_verified(root / "holdings.json", inputs["holdings.json"])):
        admit = date.fromisoformat(report["admit"])
        if admit <= day and report["matches"]:
            evidence.append(
                MembershipEvidence(
                    report["code"],
                    date.fromisoformat(report["year"] + "-12-31"),
                    datetime.combine(admit, time.min, ZoneInfo("Asia/Shanghai")),
                    "中央汇金投资有限责任公司",
                    True,
                    True,
                )
            )
    # §13.26 stores the last disclosed annual NAV for each member, not current AUM.
    scale = {code: safe_float(value) for code, value in saved["nav"].items()}
    if set(scale) != {member.etf_id for member in evidence}:
        raise DataValidationError(code="SNAPSHOT_COVERAGE")
    observations = tuple(
        row for code in scale for row in _daily_amounts(root, inputs, receipts, code, window)
    )
    return PublicDay(
        config,
        day,
        datetime.fromisoformat(result["snapshot_at"]),
        window,
        tuple(evidence),
        observations,
        scale,
        safe_float(saved["activity"]["ratio"]),
        saved["activity"]["activity"],
    )
