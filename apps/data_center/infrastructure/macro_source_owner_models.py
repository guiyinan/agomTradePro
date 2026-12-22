"""Immutable upstream Data Center macro source definitions; separate from registration receipts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import connections, models
from django.db.models.functions import Now
from django.utils import timezone

from apps.data_center.domain.macro_factor_research_source import MacroFactorResearchSourceDefinition
from apps.data_center.infrastructure.macro_factor_research_source_codec import (
    decode_source_owner_definition,
)
from shared.infrastructure.django_readonly import ReadOnlyManager, ReadOnlyMixin


class MacroFactorSourceOwnerModel(ReadOnlyMixin, models.Model):
    """A single immutable V1 owner body and its externally supplied provenance."""

    objects = ReadOnlyManager()
    source_id = models.CharField(max_length=192)
    source_version = models.CharField(max_length=192)
    registered_at = models.DateTimeField()
    known_at = models.DateTimeField()
    recorded_at = models.DateTimeField(db_default=Now())
    valid_until = models.DateTimeField()
    authority_ref = models.CharField(max_length=192)
    authority_sha256 = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64, unique=True)
    payload = models.JSONField()

    class Meta:
        db_table = "data_center_macro_source_owner"
        base_manager_name = "objects"
        default_manager_name = "objects"
        constraints = [
            models.UniqueConstraint(
                fields=["source_id", "source_version"], name="mf_source_owner_identity"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    registered_at__lte=models.F("known_at"),
                    known_at__lte=models.F("recorded_at"),
                    recorded_at__lt=models.F("valid_until"),
                ),
                name="mf_source_owner_window",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    source_id__regex=r"^\S{1,192}$",
                    source_version__regex=r"^\S{1,192}$",
                    authority_ref__regex=r"^\S{1,192}$",
                    authority_sha256__regex=r"^[0-9a-f]{64}$",
                    content_hash__regex=r"^[0-9a-f]{64}$",
                ),
                name="mf_source_owner_format",
            ),
        ]

    def binding_hash(self) -> str:
        """Compute the header pin for comparison with an independent caller-held value."""
        times = [
            x.astimezone(UTC).isoformat(timespec="microseconds")
            for x in (self.registered_at, self.known_at, self.recorded_at, self.valid_until)
        ]
        header = [
            "data_center_macro_source_owner.v1",
            self.source_id,
            self.source_version,
            self.authority_ref,
            self.authority_sha256,
            self.content_hash,
            *times,
        ]
        return hashlib.sha256(
            json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class MacroFactorSourceOwnerReader:
    """Exact, transaction-bound V1 provider. No registration or latest fallback."""

    expected_binding_hash: str
    using: str = "default"

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[0-9a-f]{64}", self.expected_binding_hash) or not self.using.strip():
            raise ValueError("Expected catalog binding and alias are required")

    @property
    def unit_of_work_key(self) -> str:
        """Bind to the same alias as the registration adapter."""
        return f"django:{self.using}"

    def get_exact(
        self, *, source_id: str, source_version: str, expected_content_hash: str, as_of: datetime
    ) -> MacroFactorResearchSourceDefinition | None:
        """Lock one exact row, reconstitute its strict body and compare all anchors."""
        if not connections[self.using].in_atomic_block:
            raise RuntimeError("Owner catalog reads require an active transaction")
        if timezone.is_naive(as_of) or as_of > timezone.now():
            raise ValueError("Invalid owner catalog cutoff")
        if type(source_id) is not str or not re.fullmatch(r"\S{1,192}", source_id):
            return None
        if type(source_version) is not str or not re.fullmatch(r"\S{1,192}", source_version):
            return None
        row = (
            MacroFactorSourceOwnerModel.objects.using(self.using)
            .select_for_update()
            .filter(
                source_id=source_id,
                source_version=source_version,
                recorded_at__lte=as_of,
                valid_until__gt=as_of,
            )
            .first()
        )
        if (
            row is None
            or row.binding_hash() != self.expected_binding_hash
            or row.content_hash != expected_content_hash
        ):
            return None
        body = decode_source_owner_definition(row.payload)
        if (
            body.source_id != source_id
            or body.source_version != source_version
            or body.registered_at != row.registered_at
            or body.content_hash != row.content_hash
            or row.valid_until > body.valid_until
        ):
            raise ValueError("Owner body differs from the bound catalog row")
        return body
