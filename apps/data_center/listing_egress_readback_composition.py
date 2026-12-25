"""Public composition for a single, independently reopened issuer request audit."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from apps.data_center.infrastructure.listing_egress_readback import (
    ListingAuditCursor,
    verify_persisted_listing_attempt,
)


def _identity(value: str) -> bool:
    return type(value) is str and bool(value) and value.strip() == value


@dataclass(frozen=True, slots=True, repr=False)
class ListingAuditTarget:
    """Expected writer identity and read role from the authenticated deployment binding."""

    instance_id: str
    system_identifier: str
    database_name: str
    reader_role: str
    database_oid: int
    writer_pid: int

    def __post_init__(self) -> None:
        """Reject incomplete bindings before performing the read."""
        if (
            not all(_identity(x) for x in (self.instance_id, self.database_name, self.reader_role))
            or type(self.system_identifier) is not str
            or re.fullmatch("[1-9][0-9]{0,19}", self.system_identifier) is None
            or any(type(n) is not int or n <= 0 for n in (self.database_oid, self.writer_pid))
        ):
            raise ValueError("listing audit target")


@dataclass(frozen=True, slots=True, repr=False)
class ListingAuditReader:
    """Use a cursor and instance identity attested together by the independent connector.

    The connector must distinguish clones, authenticate a restricted reader, and
    provide a fresh snapshot of the original, fully visible audit table.
    """

    instance_id: str
    cursor: ListingAuditCursor

    def verify(
        self,
        *,
        target: ListingAuditTarget,
        request_id: UUID,
        row_id: int,
        provider_id: int,
        dataset_key: str,
        target_host: str,
        region: str,
        completed_at: datetime,
        sealed_at: datetime,
    ) -> None:
        """Check the external instance binding and delegate the independent read."""
        if (
            type(target) is not ListingAuditTarget
            or not _identity(self.instance_id)
            or self.instance_id != target.instance_id
        ):
            raise ValueError("unbound audit instance")
        verify_persisted_listing_attempt(
            self.cursor,
            database_oid=target.database_oid,
            writer_pid=target.writer_pid,
            system_identifier=target.system_identifier,
            database_name=target.database_name,
            reader_role=target.reader_role,
            request_id=request_id,
            row_id=row_id,
            provider_id=provider_id,
            dataset_key=dataset_key,
            target_host=target_host,
            region=region,
            completed_at=completed_at,
            sealed_at=sealed_at,
        )
