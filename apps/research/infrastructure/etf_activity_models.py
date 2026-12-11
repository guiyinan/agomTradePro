"""Append-only CAL-04 evidence: ETF share snapshots and pool membership disclosures.

Every row is an exact source version; a revision is a new row with its own source
digest and clocks, never an update. ``available_at`` is when the market could know the
version, ``first_seen_at`` when this system first obtained it and ``recorded_at`` when
it was persisted; none may be backfilled from another.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import NoReturn, TypeVar

from django.core.exceptions import ValidationError
from django.db import models
from django.db.models.base import ModelBase

from shared.infrastructure.django_append_only import AppendOnlyManager, AppendOnlyQuerySet

_ModelT = TypeVar("_ModelT", bound=models.Model)


class _EtfQuerySet(AppendOnlyQuerySet[_ModelT]):
    pass


class _EtfManager(AppendOnlyManager[_ModelT]):
    def get_queryset(self) -> _EtfQuerySet[_ModelT]:
        """Use identical guards through both default and base managers."""
        return _EtfQuerySet(self.model, using=self._db)


class _EtfImmutableModel(models.Model):
    objects = _EtfManager()

    class Meta:
        abstract = True
        base_manager_name = "objects"
        default_manager_name = "objects"

    def save(
        self,
        *,
        force_insert: bool | tuple[ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Allow only a fresh database-assigned identity."""
        if self.pk is not None or force_update or update_fields is not None:
            raise ValidationError("ETF activity evidence is immutable.")
        super().save(force_insert=force_insert, using=using)

    def save_base(
        self,
        raw: bool = False,
        force_insert: bool | tuple[ModelBase, ...] = False,
        force_update: bool = False,
        using: str | None = None,
        update_fields: Iterable[str] | None = None,
    ) -> None:
        """Reject raw fixture replacement and direct base-save mutation."""
        if raw or self.pk is not None or force_update or update_fields is not None:
            raise ValidationError("ETF activity evidence is immutable.")
        super().save_base(force_insert=force_insert, using=using)

    def delete(self, using: object | None = None, keep_parents: bool = False) -> NoReturn:
        """Never remove retained source evidence."""
        raise ValidationError("ETF activity evidence cannot be deleted.")


class EtfShareSnapshotModel(_EtfImmutableModel):
    """Header of one validated one-day exchange ETF total-share snapshot version."""

    exchange = models.CharField(max_length=16)
    session_on = models.DateField()
    unit = models.CharField(max_length=32)
    row_count = models.PositiveIntegerField()
    source_sha256 = models.CharField(max_length=64)
    parser_version = models.CharField(max_length=64)
    available_at = models.DateTimeField()
    first_seen_at = models.DateTimeField()
    recorded_at = models.DateTimeField()

    class Meta(_EtfImmutableModel.Meta):
        abstract = False
        db_table = "research_etf_share_snapshot"
        constraints = [
            models.UniqueConstraint(
                fields=["exchange", "session_on", "source_sha256"],
                name="retf_share_snapshot_version_uq",
            ),
            models.CheckConstraint(
                condition=models.Q(first_seen_at__lte=models.F("recorded_at")),
                name="retf_share_snapshot_clock_ck",
            ),
        ]
        indexes = [models.Index(fields=["exchange", "session_on", "available_at"])]


class EtfShareObservationModel(_EtfImmutableModel):
    """One ETF reading inside a snapshot; ``shares`` is null when unparsable."""

    snapshot = models.ForeignKey(
        EtfShareSnapshotModel, on_delete=models.PROTECT, related_name="observations"
    )
    etf_id = models.CharField(max_length=32)
    shares = models.DecimalField(max_digits=28, decimal_places=6, null=True)

    class Meta(_EtfImmutableModel.Meta):
        abstract = False
        db_table = "research_etf_share_observation"
        constraints = [
            models.UniqueConstraint(fields=["snapshot", "etf_id"], name="retf_share_obs_uq"),
            models.CheckConstraint(
                condition=models.Q(shares__isnull=True) | models.Q(shares__gt=0),
                name="retf_share_obs_positive_ck",
            ),
        ]


class EtfMembershipEvidenceModel(_EtfImmutableModel):
    """One formally disclosed holder record binding an ETF to an observation pool."""

    pool_id = models.CharField(max_length=64)
    etf_id = models.CharField(max_length=32)
    holder_entity_id = models.CharField(max_length=128)
    report_period_end = models.DateField()
    covers_complete_report = models.BooleanField()
    required = models.BooleanField()
    source_sha256 = models.CharField(max_length=64)
    available_at = models.DateTimeField()
    first_seen_at = models.DateTimeField()
    recorded_at = models.DateTimeField()

    class Meta(_EtfImmutableModel.Meta):
        abstract = False
        db_table = "research_etf_membership_evidence"
        constraints = [
            models.UniqueConstraint(
                fields=[
                    "pool_id",
                    "etf_id",
                    "holder_entity_id",
                    "report_period_end",
                    "source_sha256",
                ],
                name="retf_membership_version_uq",
            ),
        ]
        indexes = [models.Index(fields=["pool_id", "available_at"])]
