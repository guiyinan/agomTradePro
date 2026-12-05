"""Select an independently reviewed scope report for one financial capacity environment."""

from __future__ import annotations

import json
from argparse import ArgumentParser
from collections.abc import Mapping
from getpass import getpass
from pathlib import Path
from uuid import UUID

from django.conf import settings
from django.contrib.auth import authenticate, get_user_model
from django.core.management.base import BaseCommand, CommandError
from django.db import DatabaseError
from django.utils import timezone

from apps.data_center.application.financial_capacity_contracts import FinancialCapacityWorkflowError
from apps.data_center.application.financial_scope_capacity_import import (
    FinancialScopeCapacityImportError,
)
from apps.data_center.application.financial_scope_capacity_input import (
    FinancialScopeCapacityInputError,
    install_financial_scope_manifest_pointer,
)
from apps.data_center.infrastructure.financial_capacity_build_identity import (
    FileFinancialCapacityBuildIdentitySource,
)
from apps.data_center.infrastructure.financial_scope_capacity_import_authority import (
    DjangoFinancialScopeCapacityImportAuthoritySource,
)
from apps.data_center.infrastructure.financial_scope_discovery_governance import (
    DjangoFinancialScopeManifestReviewSource,
)
from apps.data_center.infrastructure.financial_scope_manifest_current_pointer import (
    DjangoFinancialScopeManifestCurrentPointerSource,
)

_MAX_REPORT_BYTES = 16 * 1024 * 1024


class Command(BaseCommand):
    """Select an isolated report file or an existing production import after operator authentication."""

    help = "Select a reviewed scope report from an isolated file or a sealed production import."

    def add_arguments(self, parser: ArgumentParser) -> None:
        """Require an exact report file and a separately authenticated superuser actor."""

        source = parser.add_mutually_exclusive_group(required=True)
        source.add_argument("--report-file", type=Path, help="Reviewed isolated report")
        source.add_argument("--production-import-id", type=UUID, help="Sealed production import")
        parser.add_argument(
            "--expected-revision",
            type=int,
            help="Current production pointer revision (0 for first selection)",
        )
        parser.add_argument("--actor", required=True, help="Username of the governance superuser")

    def handle(
        self,
        *args: object,
        report_file: Path | None,
        actor: str,
        production_import_id: UUID | None = None,
        expected_revision: int | None = None,
        **options: object,
    ) -> str:
        """Verify the running candidate and review events before atomically moving the pointer."""

        if production_import_id is not None:
            if report_file is not None or expected_revision is None or expected_revision < 0:
                raise CommandError(
                    "production scope selection requires its import ID and expected revision"
                )
            actor_name = self._authenticate_actor(actor)
            try:
                pointer = (
                    DjangoFinancialScopeCapacityImportAuthoritySource().install_reviewed_pointer(
                        import_id=production_import_id,
                        expected_revision=expected_revision,
                        actor=actor_name,
                    )
                )
            except (FinancialScopeCapacityImportError, FinancialScopeCapacityInputError) as exc:
                raise CommandError(exc.code.lower()) from None
            except FinancialCapacityWorkflowError as exc:
                raise CommandError(str(exc)) from None
            except DatabaseError:
                raise CommandError(
                    "financial capacity scope pointer database unavailable"
                ) from None
            return f"Selected production financial scope revision {pointer.revision} ({pointer.report_sha256})."
        if expected_revision is not None or report_file is None:
            raise CommandError("isolated scope selection requires its reviewed report file")
        actor_name = self._authenticate_actor(actor)
        if report_file.is_symlink() or not report_file.is_file():
            raise CommandError("financial scope report file is unavailable")
        try:
            content = report_file.read_bytes()
        except OSError as exc:
            raise CommandError("financial scope report file cannot be read") from exc
        if not content or len(content) > _MAX_REPORT_BYTES:
            raise CommandError("financial scope report file size is invalid")
        try:
            report_payload: object = json.loads(content.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise CommandError("financial scope report JSON is invalid") from exc
        if not isinstance(report_payload, Mapping):
            raise CommandError("financial scope report must be a JSON object")
        candidate_sha = report_payload.get("candidate_sha")
        if type(candidate_sha) is not str:
            raise CommandError("financial scope report candidate identity is invalid")
        try:
            source_commit = FileFinancialCapacityBuildIdentitySource(
                Path(settings.AGOM_BUILD_IDENTITY_PATH)
            ).source_commit()
        except (OSError, RuntimeError, TypeError, ValueError) as exc:
            raise CommandError("financial scope runtime build identity is unavailable") from exc
        if candidate_sha != source_commit:
            raise CommandError("financial scope report does not match the running build identity")
        try:
            pointer = install_financial_scope_manifest_pointer(
                pointer_source=DjangoFinancialScopeManifestCurrentPointerSource(),
                review_source=DjangoFinancialScopeManifestReviewSource(),
                report_payload=report_payload,
                environment="isolated",
                updated_by=actor_name,
                now=timezone.now(),
            )
        except FinancialScopeCapacityInputError as exc:
            raise CommandError(exc.code.lower()) from None
        message = (
            "Installed reviewed isolated financial scope pointer "
            f"revision {pointer.revision} ({pointer.report_sha256})."
        )
        self.stdout.write(self.style.SUCCESS(message))
        return message

    @staticmethod
    def _authenticate_actor(actor: str) -> str:
        """Require a valid interactive Django superuser without logging credentials."""

        user_model = get_user_model()
        try:
            password = getpass("Superuser password: ")
        except (EOFError, OSError) as exc:
            raise CommandError(
                "financial scope pointer requires interactive superuser auth"
            ) from exc
        user = authenticate(
            request=None,
            **{user_model.USERNAME_FIELD: actor, "password": password},
        )
        if user is None or user.is_superuser is not True:
            raise CommandError("financial scope pointer requires a Django superuser")
        return user.get_username()


__all__ = ["Command"]
