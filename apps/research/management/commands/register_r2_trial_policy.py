"""Protected R2 trial-policy registration. No client-supplied files or business fields."""

from __future__ import annotations

import json

from django.core.management.base import BaseCommand, CommandError, CommandParser

from apps.research.application.r2_market_structure_trial_policy_registry import (
    R2TrialPolicyRegistryUnavailable,
)
from apps.research.r2_registration_composition import register_authorized_r2


class Command(BaseCommand):
    """Verify the installed approval, rolling back unless explicitly confirmed."""

    help = "Rehearse R2 registration, or --apply --confirm the exact approval SHA-256."

    def add_arguments(self, parser: CommandParser) -> None:
        """Allow only an explicit commit and its confirmation digest."""
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--confirm")

    def handle(self, *args: object, **options: object) -> str:
        """Return a review fingerprint or a committed immutable receipt."""
        confirm = options.get("confirm")
        if (options.get("apply") is True) != (confirm is not None) or (
            confirm is not None and not isinstance(confirm, str)
        ):
            raise CommandError("Supply --apply and --confirm together.")
        try:
            result = register_authorized_r2(confirm=confirm)
        except R2TrialPolicyRegistryUnavailable as exc:
            raise CommandError(str(exc)) from exc
        except (TypeError, ValueError, KeyError) as exc:
            raise CommandError("Invalid R2 release evidence") from exc
        return json.dumps(result, sort_keys=True)
