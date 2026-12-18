"""Import R2 PIT sources only. Publication activation remains separately authorized."""

from __future__ import annotations

import json
from decimal import InvalidOperation

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.data_center.infrastructure.market_structure_snapshot import (
    import_market_structure_history,
)


class Command(BaseCommand):
    """Rehearse or append one authenticated historical archive."""

    help = "Verify a mounted R2 history bundle. Default rolls back. Never activates a publication."

    def add_arguments(self, parser: CommandParser) -> None:
        """Select a content digest without accepting caller-selected files or trust keys."""
        parser.add_argument("fingerprint")
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--confirm")

    def handle(self, *args: object, **options: object) -> str:
        """Return the stable import fingerprint and actual storage outcome."""
        fingerprint = options["fingerprint"]
        apply = options.get("apply") is True
        if not isinstance(fingerprint, str) or options.get("confirm") != (
            fingerprint if apply else None
        ):
            raise CommandError(
                "Supply --apply and --confirm with the exact archive fingerprint together."
            )
        try:
            result = import_market_structure_history(fingerprint, apply=apply)
        except (
            ValueError,
            TypeError,
            KeyError,
            AttributeError,
            InvalidOperation,
            OverflowError,
        ) as exc:
            raise CommandError("R2 history evidence invalid or incomplete") from exc
        return json.dumps(result, sort_keys=True)
