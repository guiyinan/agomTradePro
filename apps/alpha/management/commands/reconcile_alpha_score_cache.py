"""Report potential inconsistencies in existing Alpha scores without changing them."""

import json
from argparse import ArgumentParser
from datetime import date
from typing import Any

from django.core.management.base import BaseCommand, CommandError

from apps.alpha.infrastructure.cache_reconciliation import reconcile_score_cache


class Command(BaseCommand):
    """Inspect a bounded page of Qlib caches on an offline snapshot."""

    help = "Inspect one day of Qlib caches (read-only). Use next_after_id for the next page."

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Require an explicit trading date and allow bounded keyset pagination."""
        parser.add_argument("--trade-date", required=True, help="YYYY-MM-DD")
        parser.add_argument("--after-id", type=int, default=0)
        parser.add_argument("--limit", type=int, default=100, help="Rows per page (1-500)")

    def handle(self, *args: Any, **options: Any) -> None:
        """Print one report. A successful read does not imply clean records."""
        raw = options.get("trade_date")
        if not isinstance(raw, str):
            raise CommandError("--trade-date must use YYYY-MM-DD")
        try:
            day = date.fromisoformat(raw)
        except ValueError as exc:
            raise CommandError("--trade-date must use YYYY-MM-DD") from exc
        if day.isoformat() != raw:
            raise CommandError("--trade-date must use YYYY-MM-DD")
        try:
            report = reconcile_score_cache(
                trade_date=day, after_id=options["after_id"], limit=options["limit"]
            )
        except ValueError as exc:
            raise CommandError("Invalid cache input, --after-id or --limit") from exc
        self.stdout.write(json.dumps(report, sort_keys=True))
