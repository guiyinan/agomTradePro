"""Compose the existing observation use case over a verified public research snapshot."""

from __future__ import annotations

import os
from datetime import date
from pathlib import Path

from apps.research.application.etf_activity import EtfPoolActivityReport, ObserveEtfPoolActivity
from apps.research.infrastructure.etf_activity_sources import UnavailableShareReader
from apps.research.infrastructure.etf_public_snapshot import load_public_day
from core.exceptions import DataValidationError


def read_public_etf_activity(day: date | None) -> EtfPoolActivityReport:
    """Return a cross-checked historical observation or a bounded source error."""
    directory = os.environ.get("CAL05_ETF_SNAPSHOT_DIR")
    if not directory:
        raise DataValidationError(code="SNAPSHOT_UNCONFIGURED")
    try:
        source = load_public_day(Path(directory), day)
        report = ObserveEtfPoolActivity(
            memberships=source,
            sessions=source,
            turnover=source,
            shares=UnavailableShareReader(),
            scale=source,
            config=source.config,
        ).execute(source.config.version, source.day, source.snapshot_at)
    except (OSError, ValueError, KeyError, TypeError, IndexError) as error:
        raise DataValidationError(code="SNAPSHOT_UNAVAILABLE") from error
    if report.pool.status != "complete" or report.pool.valid_members != len(source.scale):
        raise DataValidationError(code="SNAPSHOT_COVERAGE")
    if (
        report.pool.ratio != source.expected_multiple
        or report.pool.activity != source.expected_level
    ):
        raise DataValidationError(code="SNAPSHOT_MISMATCH")
    return report
