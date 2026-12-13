"""CAL-04 read-only composition over existing Data Center read ports."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from django.db import DatabaseError, connections, transaction

from apps.data_center.application.exchange_calendar import (
    ExchangeCalendarSnapshotRepositoryPort,
    ReadExchangeCalendarSnapshotUseCase,
)
from apps.data_center.application.public import get_price_bar_repository_port
from apps.data_center.application.research_data_foundation import (
    ResearchDataFoundationFacade,
    get_research_data_foundation_facade,
)
from apps.data_center.domain.exchange_calendar import ExchangeCalendarSnapshotReference
from apps.data_center.domain.market_time import cn_market_session_close_utc
from apps.data_center.domain.pit import KnowledgeScope
from apps.data_center.domain.protocols import PriceBarRepositoryProtocol
from apps.data_center.exchange_calendar_read_composition import (
    build_exchange_calendar_snapshot_reader,
)
from apps.research.application.etf_activity import ObserveEtfPoolActivity
from apps.research.domain.etf_activity import ActivityConfig, EtfActivityError
from apps.research.infrastructure.etf_activity_sources import (
    DataCenterMembershipReader,
    DataCenterSessionReader,
    DataCenterTurnoverReader,
    UnavailableScaleReader,
    UnavailableShareReader,
)

CAL04_CONFIG_VERSION = "CAL04-SSE300-20261212-V1"
"""Frozen first-pass observation parameter identity."""

_SHANGHAI = ZoneInfo("Asia/Shanghai")
_LOCAL_DATABASE_HOSTS = frozenset(("", "localhost", "127.0.0.1", "::1"))


@dataclass(frozen=True, slots=True)
class EtfActivityObservationRequest:
    """Exact, operator-supplied PIT identities required for one observation."""

    pool_id: str
    group_revision: int
    required_member_ids: tuple[str, ...]
    target_session: date
    known_at: datetime
    config_version: str
    calendar_reference: ExchangeCalendarSnapshotReference

    def __post_init__(self) -> None:
        """Reject unbound, late, duplicate, or non-preregistered requests."""
        if not self.pool_id or self.pool_id != self.pool_id.strip():
            raise EtfActivityError("POOL_ID_MISSING")
        if type(self.group_revision) is not int or self.group_revision < 1:
            raise EtfActivityError("MEMBERSHIP_REVISION_INVALID")
        if (
            not self.required_member_ids
            or len(set(self.required_member_ids)) != len(self.required_member_ids)
            or any(
                not item
                or item != item.strip()
                or len(item) > 40
                or any(character.isspace() for character in item)
                for item in self.required_member_ids
            )
        ):
            raise EtfActivityError("MEMBERSHIP_ROSTER_INVALID")
        if type(self.target_session) is not date:
            raise EtfActivityError("TARGET_SESSION_INVALID")
        if (
            self.known_at.tzinfo is None
            or self.known_at.utcoffset() != timedelta(0)
            or self.known_at.astimezone(_SHANGHAI).date() != self.target_session
            or self.known_at.astimezone(_SHANGHAI).time().replace(tzinfo=None) != time(18)
        ):
            raise EtfActivityError("KNOWN_AT_NOT_CAL04_CUTOFF")
        if self.known_at < cn_market_session_close_utc(self.target_session):
            raise EtfActivityError("KNOWN_AT_PRECEDES_TARGET_CLOSE")
        if self.config_version != CAL04_CONFIG_VERSION:
            raise EtfActivityError("CONFIG_VERSION_NOT_PREREGISTERED")
        if not isinstance(self.calendar_reference, ExchangeCalendarSnapshotReference):
            raise EtfActivityError("CALENDAR_REFERENCE_INVALID")
        if self.calendar_reference.exchange != "SSE":
            raise EtfActivityError("CALENDAR_EXCHANGE_NOT_PREREGISTERED")
        if not (
            self.calendar_reference.coverage_start
            <= self.target_session
            <= self.calendar_reference.coverage_end
        ):
            raise EtfActivityError("CALENDAR_REFERENCE_DOES_NOT_COVER_TARGET")


def build_observe_etf_pool_activity(
    request: EtfActivityObservationRequest,
    *,
    membership_facade: ResearchDataFoundationFacade | None = None,
    price_bars: PriceBarRepositoryProtocol | None = None,
    calendar_repository: ExchangeCalendarSnapshotRepositoryPort | None = None,
) -> ObserveEtfPoolActivity:
    """Compose the existing use case with canonical Data Center read-only ports.

    Optional ports exist for isolated synthetic contract tests. Runtime defaults only
    read existing price bars, PIT memberships, and the exact supplied calendar
    snapshot. Share and lagged-scale readers remain explicitly unavailable.
    """
    membership_port = (
        membership_facade
        if membership_facade is not None
        else get_research_data_foundation_facade()
    )
    price_bar_port = price_bars if price_bars is not None else get_price_bar_repository_port()
    calendar_reader = (
        ReadExchangeCalendarSnapshotUseCase(calendar_repository)
        if calendar_repository is not None
        else build_exchange_calendar_snapshot_reader()
    )
    memberships = DataCenterMembershipReader(
        facade=membership_port,
        group_revision=request.group_revision,
        required=frozenset(request.required_member_ids),
        knowledge_scope=KnowledgeScope.SYSTEM,
    )
    sessions = DataCenterSessionReader(
        calendar=calendar_reader,
        reference=request.calendar_reference,
        known_at=request.known_at,
    )
    return ObserveEtfPoolActivity(
        memberships=memberships,
        sessions=sessions,
        turnover=DataCenterTurnoverReader(price_bar_port),
        shares=UnavailableShareReader(),
        scale=UnavailableScaleReader(),
        config=ActivityConfig(
            version=request.config_version,
        ),
    )


@contextmanager
def data_center_read_only_transaction() -> Iterator[None]:
    """Run a local read-only unit of work or reject unsupported database targets."""
    connection = connections["default"]
    if connection.in_atomic_block:
        raise DatabaseError("CAL-04 requires an outermost read-only database transaction")
    if connection.vendor == "sqlite":
        database_name = str(connection.settings_dict.get("NAME", ""))
        if database_name.startswith(("\\\\", "//")):
            raise DatabaseError("CAL-04 refuses a remote SQLite database path")
        if database_name != ":memory:" and not (
            database_name.startswith("file:") and "mode=memory" in database_name
        ):
            local_database_path = Path(database_name).expanduser().resolve()
            if not local_database_path.is_file():
                raise DatabaseError("CAL-04 refuses to create a missing SQLite database")
        with connection.cursor() as cursor:
            cursor.execute("PRAGMA query_only")
            row = cursor.fetchone()
            if row is None:
                raise DatabaseError("CAL-04 could not confirm SQLite read-only state")
            previous_query_only = int(row[0])
            cursor.execute("PRAGMA query_only = ON")
        try:
            with transaction.atomic(using="default"):
                yield
        finally:
            if connection.connection is not None:
                with connection.cursor() as cursor:
                    cursor.execute(f"PRAGMA query_only = {previous_query_only}")
        return
    if connection.vendor == "postgresql":
        host = connection.settings_dict.get("HOST", "")
        if not isinstance(host, str) or (
            host not in _LOCAL_DATABASE_HOSTS and not Path(host).is_absolute()
        ):
            raise DatabaseError("CAL-04 refuses a non-local PostgreSQL database")
        with transaction.atomic(using="default"):
            with connection.cursor() as cursor:
                cursor.execute("SET TRANSACTION READ ONLY")
            yield
        return
    raise DatabaseError("CAL-04 supports only local SQLite or PostgreSQL read-only sessions")


def request_binding_payload(request: EtfActivityObservationRequest) -> dict[str, object]:
    """Return the full caller-supplied identity and denominator for audit output."""
    return {
        "pool_id": request.pool_id,
        "group_revision": request.group_revision,
        "required_member_ids": list(request.required_member_ids),
        "expected_members": len(request.required_member_ids),
        "target_session": request.target_session.isoformat(),
        "known_at": request.known_at.astimezone(UTC).isoformat(),
        "config_version": request.config_version,
        "calendar_reference": request.calendar_reference.to_payload(),
        "knowledge_scope": KnowledgeScope.SYSTEM.value,
    }
