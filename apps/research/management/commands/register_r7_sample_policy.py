"""Preview, independently authorize and register one historical R7 sample policy."""

from __future__ import annotations

import getpass
import json
import warnings
from pathlib import Path
from typing import Any

from django.core.management.base import BaseCommand, CommandError, CommandParser
from django.core.signing import BadSignature
from django.db import transaction
from django.utils import timezone

from apps.research.application.r7_sample_policy import RegisterR7SamplePolicyCommand
from apps.research.r7_sample_policy_composition import build_django_r7_sample_policy_runtime
from core.integration.r7_policy import get_r7_owner


class Command(BaseCommand):
    """Use Risk Center staff authentication and explicit digest confirmation."""

    help = (
        "Preview a selection or propose, approve, inspect and register an exact R7 sample policy."
    )

    def add_arguments(self, parser: CommandParser) -> None:
        """Keep passwords out of command arguments."""
        modes = parser.add_mutually_exclusive_group(required=True)
        modes.add_argument("--selection", type=Path)
        modes.add_argument(
            "--prepare-review",
            action="store_true",
            help="Prepare the mounted, pinned R7 proposal as Risk Center. Never approves or registers.",
        )
        modes.add_argument("--review", metavar="PROPOSAL_UUID")
        modes.add_argument("--approve", metavar="PROPOSAL_UUID")
        modes.add_argument("--inspect", metavar="APPROVAL_UUID")
        modes.add_argument("--register", metavar="APPROVAL_UUID")
        modes.add_argument(
            "--delegated-register",
            metavar="PROPOSAL_UUID",
            help="Atomically execute the mounted Owner mandate with authenticated Owner credentials.",
        )
        parser.add_argument("--username")
        parser.add_argument("--propose", action="store_true")
        parser.add_argument("--confirm", metavar="REVIEWED_FINGERPRINT")

    def handle(self, *args: Any, **options: Any) -> None:
        """Default to a read-only preview and emit identifiers only on writes."""
        try:
            owner = get_r7_owner()
        except ValueError as exc:
            raise CommandError("R7 policy owner unavailable") from exc
        service = options["prepare_review"]
        if service and options["username"] is not None:
            raise CommandError("The proposal service does not accept a user identity")
        if not service and not options["username"]:
            raise CommandError("Human operations require --username")
        delegated = options["delegated_register"]
        writing = bool(
            service or delegated or options["propose"] or options["approve"] or options["register"]
        )
        if options["propose"] and not options["selection"]:
            raise CommandError("--propose requires --selection")
        if writing and options["confirm"] != owner.fingerprint:
            raise CommandError("Review the R7 subject before confirming its fingerprint")
        if not writing and options["confirm"] is not None:
            raise CommandError("Do not pass --confirm on a read")
        username = str(options["username"])
        try:
            if service:
                prepared = owner.prepare_review(options["confirm"])
                self.stdout.write(json.dumps(prepared, sort_keys=True))
                return
            subject = None
            if options["selection"]:
                data = json.loads(Path(options["selection"]).read_bytes())
                subject = owner.parse(data["choices"]["R7"])
            with warnings.catch_warnings():
                warnings.simplefilter("error", getpass.GetPassWarning)
                password = getpass.getpass("Risk Center password: ")
            with transaction.atomic(using="default"):
                identifier = options["inspect"] or options["register"]
                if identifier or delegated:
                    grant = (
                        owner.delegated_grant(delegated, username, password, options["confirm"])
                        if delegated
                        else owner.inspect_grant(str(identifier), username, password)
                    )
                    result = {
                        "authorization_id": grant.identifier,
                        "fingerprint": owner.fingerprint,
                        "owner_record_hash": grant.record_hash,
                        "policy_id": grant.subject.policy_id,
                        "policy_version": grant.subject.policy_version,
                        "scope_hash": grant.subject.scope_hash,
                        "definition_hash": grant.subject.definition_hash,
                    }
                    if grant.executor:
                        if not grant.mandate_id:
                            raise ValueError("R7 executor missing mandate")
                        result.update(
                            executor=grant.executor,
                            mandate_id=grant.mandate_id,
                            approved_by=grant.approved_by,
                        )
                    if options["register"] or delegated:
                        record = build_django_r7_sample_policy_runtime().register.execute(
                            RegisterR7SamplePolicyCommand(
                                grant.subject.policy_id,
                                grant.subject.policy_version,
                                grant.identifier,
                                "1",
                                timezone.now(),
                            )
                        )
                        result.update(
                            content_hash=record.content_hash,
                            recorded_at=record.recorded_at.isoformat(),
                        )
                else:
                    result = owner.review(
                        subject=subject,
                        proposal_id=options["approve"] or options["review"],
                        username=username,
                        password=password,
                        confirm=options["confirm"],
                    )
        except (
            getpass.GetPassWarning,
            OSError,
            EOFError,
            ValueError,
            KeyError,
            TypeError,
            BadSignature,
        ) as exc:
            raise CommandError("R7 owner or registration verification failed") from exc
        self.stdout.write(json.dumps(result, ensure_ascii=False, sort_keys=True))
