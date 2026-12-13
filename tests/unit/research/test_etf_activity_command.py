"""CAL-04 management-command input and local read-only session contracts."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from datetime import UTC, date, datetime, timedelta
from io import StringIO
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError

from apps.data_center.application.exchange_calendar import ExchangeCalendarSnapshotRepositoryPort
from apps.data_center.domain.entities import PriceBar
from apps.data_center.domain.exchange_calendar import ExchangeCalendarSnapshotReference
from apps.data_center.domain.pit import KnowledgeScope, PITFactVersion, PITQuality
from apps.data_center.domain.protocols import PriceBarRepositoryProtocol
from apps.data_center.domain.research_data_foundation import ASSET_GROUP_MEMBERSHIP_DATASET
from apps.research import etf_activity_composition as composition
from apps.research.management.commands import observe_etf_pool_activity as command_module

TARGET = date(2026, 12, 11)
KNOWN = datetime(2026, 12, 11, 10, tzinfo=UTC)
POOL = "SYNTHETIC_POOL"
MEMBERS = ("510050.SH", "510300.SH")


def _reference_payload() -> dict[str, object]:
    """Return a syntactically exact reference for a synthetic, not-found snapshot."""
    return {
        "snapshot_id": str(uuid4()),
        "exchange": "SSE",
        "coverage_start": "2026-10-01",
        "coverage_end": TARGET.isoformat(),
        "content_hash": f"sha256:{'a' * 64}",
        "record_digest": f"sha256:{'b' * 64}",
        "raw_payload_id": str(uuid4()),
        "raw_payload_hash": f"sha256:{'c' * 64}",
        "raw_record_digest": f"sha256:{'d' * 64}",
    }


def _request_payload() -> dict[str, object]:
    """Return one complete frozen CLI input with an explicit member denominator."""
    return {
        "schema_version": 1,
        "pool_id": POOL,
        "group_revision": 1,
        "required_member_ids": list(MEMBERS),
        "target_session": TARGET.isoformat(),
        "known_at": KNOWN.isoformat().replace("+00:00", "Z"),
        "config_version": "CAL04-SSE300-20261212-V1",
        "calendar_reference": _reference_payload(),
    }


def _membership(asset: str) -> PITFactVersion:
    """Build one synthetic verified member version available before cutoff."""
    disclosed = KNOWN - timedelta(days=30)
    return PITFactVersion(
        version_id=1,
        dataset=ASSET_GROUP_MEMBERSHIP_DATASET,
        business_key=f"{POOL}|r1|{asset}",
        effective_at=datetime(2025, 12, 31, tzinfo=UTC),
        effective_to=None,
        available_at=disclosed,
        ingested_at=disclosed + timedelta(hours=1),
        superseded_at=None,
        revision_number=0,
        source_record_id=f"synthetic-report-{asset}",
        content_hash="e" * 64,
        pit_quality=PITQuality.VERIFIED,
        payload={"asset_code": asset, "group_code": POOL, "group_revision": 1},
    )


class _MembershipFacade:
    def list_asset_group_memberships(self, **kwargs: object) -> list[PITFactVersion]:
        assert kwargs["group_code"] == POOL
        assert kwargs["group_revision"] == 1
        assert kwargs["as_of_time"] == KNOWN
        assert kwargs["knowledge_scope"] == KnowledgeScope.SYSTEM
        return [_membership(MEMBERS[0])]


class _PriceBars(PriceBarRepositoryProtocol):
    def get_bars_for_assets(
        self,
        asset_codes: Sequence[str],
        start: date | None = None,
        end: date | None = None,
        limit: int = 5000,
    ) -> Mapping[str, tuple[PriceBar, ...]]:
        raise AssertionError("membership roster mismatch must stop before turnover reads")


class _CalendarRepository(ExchangeCalendarSnapshotRepositoryPort):
    def get_exact(
        self,
        reference: ExchangeCalendarSnapshotReference,
        *,
        known_at: datetime,
    ) -> None:
        raise AssertionError("membership roster mismatch must stop before calendar reads")


def test_command_reports_blocked_denominator_without_claiming_later_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request_path = tmp_path / "cal04-input.json"
    request_path.write_text(json.dumps(_request_payload()), encoding="utf-8")
    output = StringIO()
    facade = _MembershipFacade()

    def build(request: composition.EtfActivityObservationRequest):
        return composition.build_observe_etf_pool_activity(
            request,
            membership_facade=cast(Any, facade),
            price_bars=_PriceBars(),
            calendar_repository=_CalendarRepository(),
        )

    monkeypatch.setattr(command_module, "build_observe_etf_pool_activity", build)
    monkeypatch.setattr(command_module, "data_center_read_only_transaction", nullcontext)
    call_command("observe_etf_pool_activity", input=str(request_path), stdout=output)

    result = json.loads(output.getvalue())
    assert result["outcome"] == "blocked"
    assert result["denominator"] == {
        "expected_members": 2,
        "observed_members": 1,
        "missing_member_ids": [MEMBERS[1]],
        "unexpected_member_ids": [],
    }
    assert result["reason_codes"] == ["MEMBERSHIP_ROSTER_MISMATCH"]
    assert result["source_calls_invoked"] == [
        "ResearchDataFoundationFacade.list_asset_group_memberships"
    ]
    assert result["read_only"] is True
    assert result["must_not_use_for_decision"] is True
    assert "LAGGED_ETF_SCALE_UNAVAILABLE" in result["source_gaps"]


@pytest.mark.parametrize(
    "raw",
    [
        '{"schema_version":1,"schema_version":1}',
        '{"schema_version":1,"unexpected":NaN}',
    ],
)
def test_command_rejects_duplicate_keys_and_non_finite_json(raw: str, tmp_path: Path) -> None:
    request_path = tmp_path / "invalid-cal04-input.json"
    request_path.write_text(raw, encoding="utf-8")
    with pytest.raises(CommandError, match="CAL04_INPUT_INVALID"):
        call_command("observe_etf_pool_activity", input=str(request_path), stdout=StringIO())


class _Cursor:
    def __init__(self, statements: list[str], first_row: tuple[int, ...] | None = (0,)) -> None:
        self.statements = statements
        self.first_row = first_row

    def execute(self, statement: str) -> None:
        self.statements.append(statement)

    def fetchone(self) -> tuple[int, ...] | None:
        return self.first_row

    def __enter__(self) -> _Cursor:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class _Connection:
    def __init__(self, vendor: str, name: str, host: str = "") -> None:
        self.vendor = vendor
        self.settings_dict = {"NAME": name, "HOST": host}
        self.in_atomic_block = False
        self.connection = object()
        self.statements: list[str] = []

    def cursor(self) -> _Cursor:
        return _Cursor(self.statements)


def test_read_only_context_enables_and_restores_sqlite_query_only(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Connection("sqlite", ":memory:")
    monkeypatch.setattr(composition, "connections", {"default": fake})
    monkeypatch.setattr(composition.transaction, "atomic", lambda **kwargs: nullcontext())

    with composition.data_center_read_only_transaction():
        pass

    assert fake.statements == [
        "PRAGMA query_only",
        "PRAGMA query_only = ON",
        "PRAGMA query_only = 0",
    ]


def test_read_only_context_restores_sqlite_mode_after_failure(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _Connection("sqlite", ":memory:")
    monkeypatch.setattr(composition, "connections", {"default": fake})
    monkeypatch.setattr(composition.transaction, "atomic", lambda **kwargs: nullcontext())

    with pytest.raises(RuntimeError):
        with composition.data_center_read_only_transaction():
            raise RuntimeError("synthetic failure")

    assert fake.statements[-1] == "PRAGMA query_only = 0"


def test_read_only_context_rejects_remote_databases_before_connecting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    remote_sqlite = _Connection("sqlite", "\\\\host\\share\\db.sqlite3")
    monkeypatch.setattr(composition, "connections", {"default": remote_sqlite})
    with pytest.raises(DatabaseError, match="remote SQLite"):
        with composition.data_center_read_only_transaction():
            pytest.fail("remote database must be rejected")
    assert remote_sqlite.statements == []

    remote_postgres = _Connection("postgresql", "research", "db.example.invalid")
    monkeypatch.setattr(composition, "connections", {"default": remote_postgres})
    with pytest.raises(DatabaseError, match="non-local PostgreSQL"):
        with composition.data_center_read_only_transaction():
            pytest.fail("remote database must be rejected")
    assert remote_postgres.statements == []
