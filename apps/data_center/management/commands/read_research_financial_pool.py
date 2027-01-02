"""Read one published 302+140 research pool in a separate restricted F-reader process."""

from __future__ import annotations

import inspect
import json
import os
import re
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import cast

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.db import DatabaseError
from django.utils.module_loading import import_string

from apps.data_center.research_financial_pool_read_composition import (
    ResearchFinancialReadContext,
    read_research_financial_pool,
)


class Command(BaseCommand):
    """Run the formal independent pool comparison and emit its non-crediting receipt."""

    help = (
        "Read an already published 302+140 research pool on the F reader login using a "
        "SHA-256-pinned loader callable that returns ResearchFinancialReadContext."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Require a dotted loader path and the independent SHA-256 of its source file."""
        parser.add_argument("--loader", required=True, help="Dotted module:callable path")
        parser.add_argument("--loader-sha256", required=True)

    def handle(self, *args: object, **options: object) -> str | None:
        """Verify loader bytes, run formal comparisons and return the JSON receipt."""
        del args
        raw_loader, raw_pin = options.get("loader"), options.get("loader_sha256")
        if (
            not isinstance(raw_loader, str)
            or not raw_loader
            or ":" not in raw_loader
            or not isinstance(raw_pin, str)
            or re.fullmatch(r"[0-9a-f]{64}", raw_pin) is None
        ):
            raise CommandError("A module:callable --loader and --loader-sha256 pin are required.")
        dotted = raw_loader.replace(":", ".")
        try:
            loader = cast(Callable[[], object], import_string(dotted))
        except (ImportError, AttributeError, ValueError) as error:
            raise CommandError("The research readback loader cannot be imported.") from error
        if not callable(loader):
            raise CommandError("The research readback loader is not callable.")
        try:
            source = Path(inspect.getfile(loader)).resolve(strict=True)
            digest = sha256(source.read_bytes()).hexdigest()
        except OSError as error:
            raise CommandError(
                "The research readback loader source file is unavailable."
            ) from error
        if digest != raw_pin:
            raise CommandError("The research readback loader source SHA-256 differs from its pin.")

        try:
            context = loader()
            if not isinstance(context, ResearchFinancialReadContext):
                raise ValueError("Loader must return a ResearchFinancialReadContext.")
            result = read_research_financial_pool(context)
        except (DatabaseError, OSError, TypeError, ValueError) as error:
            raise CommandError(f"Research pool independent readback failed: {error}") from error

        release = result.release
        report = json.dumps(
            {
                "outcome": "success",
                "pid": os.getpid(),
                "session": result.session.isoformat(),
                "cutoff": result.cutoff.isoformat(),
                "activation_id": release.request.activation_id,
                "publication_key": release.scope.publication_key,
                "publication_id": release.request.candidate_publication_id,
                "publication_hash": release.request.candidate_publication_hash,
                "journal_head": result.market.journal_head,
                "members": result.comparison.members,
                "market_fields": 302,
                "financial_fields": 140,
                "compared_fields": result.comparison.compared_fields,
                "must_not_use_for_decision": result.must_not_use_for_decision,
                "days_credited": result.days_credited,
            },
            sort_keys=True,
            ensure_ascii=True,
            allow_nan=False,
        )
        return report
