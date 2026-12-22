"""Read-only ORM access for immutable, externally provisioned rows."""

from __future__ import annotations

from collections.abc import Collection, Iterable
from typing import NoReturn, TypeVar

from django.core.exceptions import ValidationError
from django.db import models

from shared.infrastructure.django_append_only import AppendOnlyManager, AppendOnlyQuerySet

_M = TypeVar("_M", bound=models.Model)


class ReadOnlyQuerySet(AppendOnlyQuerySet[_M]):
    """Block inserts in addition to all standard append-only guards."""

    def bulk_create(
        self,
        objs: Iterable[_M],
        batch_size: int | None = None,
        ignore_conflicts: bool = False,
        update_conflicts: bool = False,
        update_fields: Collection[str] | None = None,
        unique_fields: Collection[str] | None = None,
    ) -> NoReturn:
        """Reject bulk inserts including conflict updates."""
        raise ValidationError("Catalog rows are read-only.")


class ReadOnlyManager(AppendOnlyManager[_M]):
    """Preserve the database alias for read-only querysets."""

    def get_queryset(self) -> ReadOnlyQuerySet[_M]:
        """Select the guarded queryset for every alias."""
        return ReadOnlyQuerySet(self.model, using=self._db)


class ReadOnlyMixin:
    """Prevent direct instance and raw fixture writes from Django."""

    def save(self, *args: object, **kwargs: object) -> NoReturn:
        """Reject instance writes."""
        raise ValidationError("Catalog rows are read-only.")

    def save_base(self, *args: object, **kwargs: object) -> NoReturn:
        """Reject raw fixture writes."""
        raise ValidationError("Catalog rows are read-only.")

    def delete(self, *args: object, **kwargs: object) -> NoReturn:
        """Reject instance removal."""
        raise ValidationError("Catalog rows are read-only.")
