"""Immutable upstream Research runner specifications; separate from registration receipts."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import UTC, datetime

from django.db import connections, models
from django.db.models.functions import Now
from django.utils import timezone

from apps.macro_factor.domain.temporal_runner_spec import MacroFactorRunnerSpec
from apps.research.infrastructure.r3_macro_factor_runner_spec_codec import (
    decode_spec_owner_definition,
)
from shared.infrastructure.django_readonly import ReadOnlyManager, ReadOnlyMixin


class R3RunnerSpecOwnerModel(ReadOnlyMixin, models.Model):
    """A single immutable V1 owner body and its externally supplied provenance."""

    objects = ReadOnlyManager()
    spec_id = models.CharField(max_length=192)
    spec_version = models.PositiveIntegerField()
    registered_at = models.DateTimeField()
    known_at = models.DateTimeField()
    recorded_at = models.DateTimeField(db_default=Now())
    valid_until = models.DateTimeField()
    authority_ref = models.CharField(max_length=192)
    authority_sha256 = models.CharField(max_length=64)
    content_hash = models.CharField(max_length=64, unique=True)
    payload = models.JSONField()

    class Meta:
        db_table = "research_r3_runner_spec_owner"
        base_manager_name = "objects"
        default_manager_name = "objects"
        constraints = [
            models.UniqueConstraint(
                fields=["spec_id", "spec_version"], name="r3_spec_owner_identity"
            ),
            models.CheckConstraint(
                condition=models.Q(
                    registered_at__lte=models.F("known_at"),
                    known_at__lte=models.F("recorded_at"),
                    recorded_at__lt=models.F("valid_until"),
                ),
                name="r3_spec_owner_window",
            ),
            models.CheckConstraint(
                condition=models.Q(
                    spec_id__regex=r"^\S{1,192}$",
                    spec_version__gt=0,
                    authority_ref__regex=r"^\S{1,192}$",
                    authority_sha256__regex=r"^[0-9a-f]{64}$",
                    content_hash__regex=r"^[0-9a-f]{64}$",
                ),
                name="r3_spec_owner_format",
            ),
        ]

    def binding_hash(self) -> str:
        """Compute the header pin for comparison with an independent caller-held value."""
        times = [
            x.astimezone(UTC).isoformat(timespec="microseconds")
            for x in (self.registered_at, self.known_at, self.recorded_at, self.valid_until)
        ]
        header = [
            "research_r3_runner_spec_owner.v1",
            self.spec_id,
            self.spec_version,
            self.authority_ref,
            self.authority_sha256,
            self.content_hash,
            *times,
        ]
        return hashlib.sha256(
            json.dumps(header, separators=(",", ":"), ensure_ascii=False).encode()
        ).hexdigest()


@dataclass(frozen=True, slots=True, kw_only=True)
class R3RunnerSpecOwnerReader:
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
        self, *, spec_id: str, spec_version: int, as_of: datetime
    ) -> MacroFactorRunnerSpec | None:
        """Lock one exact row, reconstitute its strict body and compare all anchors."""
        if not connections[self.using].in_atomic_block:
            raise RuntimeError("Owner catalog reads require an active transaction")
        if timezone.is_naive(as_of) or as_of > timezone.now():
            raise ValueError("Invalid owner catalog cutoff")
        if type(spec_id) is not str or not re.fullmatch(r"\S{1,192}", spec_id):
            return None
        if type(spec_version) is not int or not 0 < spec_version <= 2147483647:
            return None
        row = (
            R3RunnerSpecOwnerModel.objects.using(self.using)
            .select_for_update()
            .filter(
                spec_id=spec_id,
                spec_version=spec_version,
                recorded_at__lte=as_of,
                valid_until__gt=as_of,
            )
            .first()
        )
        if row is None or row.binding_hash() != self.expected_binding_hash:
            return None
        body = decode_spec_owner_definition(row.payload)
        if (
            body.run_key != spec_id
            or body.run_version != spec_version
            or body.registered_at != row.registered_at
            or body.content_hash != row.content_hash
            or row.recorded_at >= min(fold.selection_as_of for fold in body.plan.outer_folds)
        ):
            raise ValueError("Owner body differs from the bound catalog row")
        return body
