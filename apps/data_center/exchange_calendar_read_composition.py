"""Data Center composition for reads of an exact, already stored calendar."""

from __future__ import annotations

from apps.data_center.application.exchange_calendar import ReadExchangeCalendarSnapshotUseCase
from apps.data_center.infrastructure.exchange_calendar_repository import (
    DjangoExchangeCalendarSnapshotRepository,
)


def build_exchange_calendar_snapshot_reader() -> ReadExchangeCalendarSnapshotUseCase:
    """Bind exact calendar reads without constructing a capture client or provider."""

    return ReadExchangeCalendarSnapshotUseCase(DjangoExchangeCalendarSnapshotRepository())
