"""Reconcile an isolated recovery and its exact delivered audit before production approval."""

from __future__ import annotations

import hashlib
import re
from datetime import datetime, timedelta
from pathlib import Path
from uuid import NAMESPACE_URL, UUID, uuid5

from django.utils import timezone

from apps.data_center.domain.financial_batch_dates import DATE_POLICY
from apps.data_center.infrastructure.financial_date_publication import DateRecovery
from apps.data_center.infrastructure.financial_date_scope import SOURCE_RUN
from apps.data_center.infrastructure.financial_first_batch_authority import read_trial_file
from core.exceptions import DataValidationError
from core.integration.data_center_audit import AuditOutcome, publication_audit_event_id


def verify_date_rehearsal(
    recovery: DateRecovery, path: Path, digest: str, expires_at: datetime
) -> str:
    """Demand the independently pinned readback and delivery for the exact new build."""
    receipt = read_trial_file(path, digest)
    snapshot = receipt.get("readback")
    delivery = receipt.get("delivery")
    if (
        not isinstance(snapshot, dict)
        or not isinstance(delivery, dict)
        or recovery.request.is_isolated
    ):
        raise DataValidationError(
            "Production requires the exact completed isolated date rehearsal."
        )
    identity = recovery.identity()
    pid = snapshot.get("snapshot_reader_pid")
    locked = snapshot.get("locked_reader_pid")
    published = datetime.fromisoformat(str(snapshot.get("published_at")))
    delivered = datetime.fromisoformat(str(delivery.get("published_at")))
    now = timezone.now()
    if (
        type(pid) is not int
        or type(locked) is not int
        or min(pid, locked) <= 0
        or pid == locked
        or snapshot.get("snapshot_read_only") is not True
        or snapshot.get("current_before") != snapshot.get("current_after")
        or published.utcoffset() is None
        or delivered.utcoffset() is None
        or expires_at.utcoffset() is None
        or not published <= delivered <= now < expires_at <= published + timedelta(hours=24)
        or any(
            not re.fullmatch("[0-9a-f]{64}", str(snapshot.get(k)))
            for k in (
                "current_before",
                "isolation_sha256",
                "approval_sha256",
                "outbox_payload_sha256",
            )
        )
        or snapshot.get("outbox_payload_sha256") != snapshot.get("audit_content_hash")
        or str(UUID(str(snapshot.get("outbox_id")))) != snapshot.get("outbox_id")
    ):
        raise DataValidationError("The isolated snapshot identities, authority or clocks differ.")
    publication_id = str(identity["publication_id"])
    event = publication_audit_event_id(
        run_id=str(SOURCE_RUN),
        ingested_run_id=str(SOURCE_RUN),
        dataset_key=DATE_POLICY.dataset.value,
        publication_id=publication_id,
        outcome=AuditOutcome.PUBLISHED,
    )
    expected = {
        **identity,
        "outcome": "success",
        "field_coverage": "partial",
        "reused_fields": 39,
        "new_fields": 40,
        "securities_written": 10,
        "required_fields": 100,
        "published_fields": 79,
        "missing_fields": 21,
        "member_manifest_sha256": identity["publication_hash"],
        "activation_id": str(
            uuid5(NAMESPACE_URL, f"agomtradepro:financial-capacity-activation:{SOURCE_RUN}")
        ),
        "audit_event_id": event,
    }
    if any(
        type(snapshot.get(k)) is not type(v) or snapshot.get(k) != v for k, v in expected.items()
    ):
        raise DataValidationError("The sealed rehearsal did not publish this exact first batch.")
    event_key = f"data-publication:{SOURCE_RUN}:{SOURCE_RUN}:{publication_id}:{AuditOutcome.PUBLISHED.value}"
    delivery_id = (
        "audit-delivery:" + hashlib.sha256(f"{event}\x001\x00{event_key}".encode()).hexdigest()
    )
    if (
        delivery.get("status") != "delivered"
        or delivery.get("event") != event
        or delivery.get("version") != "1"
        or delivery.get("outbox_id") != snapshot["outbox_id"]
        or delivery.get("content") != snapshot["audit_content_hash"]
        or delivery.get("delivery_id") != delivery_id
        or delivery.get("key_digest") != hashlib.sha256(event_key.encode()).hexdigest()
    ):
        raise DataValidationError("The delivered publication audit does not match the rehearsal.")
    return digest
