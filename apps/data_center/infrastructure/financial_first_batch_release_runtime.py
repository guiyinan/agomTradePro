"""Re-run bounded release validation at the authenticated production approval boundary."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from datetime import datetime, timedelta
from pathlib import Path

from django.conf import settings
from django.utils import timezone

from apps.data_center.application.financial_capacity_models import FinancialCapacityBinding
from apps.data_center.infrastructure.financial_first_batch_evidence import first_batch_scope
from apps.data_center.infrastructure.financial_first_batch_release import (
    FIRST_BATCH_CAPABILITIES,
    FIRST_BATCH_PROFILE,
    FIRST_BATCH_REPORT_SCHEMAS,
    first_batch_graph_digest,
    first_batch_policy,
    first_batch_reference,
    read_first_batch_json,
    validate_first_batch_manifest,
    validate_first_batch_report,
)
from apps.data_center.infrastructure.financial_native_batch_inputs import NativeBatchInputs
from core.exceptions import DataValidationError
from shared.release_rehearsal_file_io import read_regular_file


def verify_bounded_first_batch_release(
    *,
    bundle: Path,
    approved_manifest_sha256: str,
    inputs: NativeBatchInputs,
    binding: FinancialCapacityBinding,
    image_id: str,
    trial_sha256: str | None,
    expires_at: datetime | None,
) -> str:
    """Require the same independently read trial, current candidate and live official CI.

    The validator runs from the verified deployed build with a bounded subprocess;
    no caller-supplied validator result or success flag authorizes this writer.
    """
    filename = "release-rehearsal-manifest.json"
    try:
        raw = read_regular_file(bundle, filename, 1024 * 1024)
        if hashlib.sha256(raw).hexdigest() != approved_manifest_sha256:
            raise ValueError("manifest digest changed")
        manifest = read_first_batch_json(bundle, filename, approved_manifest_sha256)
        codes = validate_first_batch_manifest(manifest)
        policy = first_batch_policy(
            Path(settings.BASE_DIR) / "governance/release_rehearsal_policy.json"
        )
        if (
            manifest.get("candidate_sha") != binding.candidate_sha
            or manifest.get("candidate_image_id") != image_id
            or manifest.get("batch_scope_sha256") != first_batch_scope(inputs)
            or codes != tuple(member.item.asset_code for member in inputs.members)
        ):
            raise ValueError("batch or runtime differs")
        references = manifest.get("reports")
        if not isinstance(references, list):
            raise ValueError("missing reports")
        reports: dict[str, dict[str, object]] = {}
        paths: dict[str, Path] = {}
        for reference in references:
            if not isinstance(reference, dict) or not isinstance(reference.get("kind"), str):
                raise ValueError("invalid report")
            kind = reference["kind"]
            if kind not in FIRST_BATCH_REPORT_SCHEMAS or kind in reports:
                raise ValueError("invalid report set")
            reports[kind] = first_batch_reference(
                bundle, {k: reference.get(k) for k in ("path", "sha256")}
            )
            paths[kind] = bundle / str(reference.get("path"))
        if set(reports) != set(FIRST_BATCH_REPORT_SCHEMAS):
            raise ValueError("incomplete reports")
        now = timezone.now()
        report = reports["first_financial_batch"]
        trial = report.get("trial")
        if not isinstance(trial, dict) or not trial_sha256 or trial.get("sha256") != trial_sha256:
            raise ValueError("independently pinned trial differs")
        validate_first_batch_report(
            report, paths["first_financial_batch"].parent, now=now, max_age=timedelta(hours=24)
        )
        # An approval cannot outlive the evidence that justified its creation.
        if expires_at is None or expires_at.utcoffset() is None:
            raise ValueError("missing approval expiry")
        if any(
            expires_at > datetime.fromisoformat(str(r.get("finished_at"))) + timedelta(hours=24)
            for r in reports.values()
        ):
            raise ValueError("approval outlives release evidence")
        regression = reports["candidate_regression_evidence"]
        graph_digest = first_batch_graph_digest(bundle, filename)
        argv = [
            sys.executable,
            "-m",
            "scripts.validate_release_rehearsal",
            "--profile",
            FIRST_BATCH_PROFILE,
            "--manifest",
            str(bundle / filename),
            "--expected-batch-scope-sha256",
            first_batch_scope(inputs),
        ]
        for option, value in (
            ("candidate", binding.candidate_sha),
            ("candidate-image-id", image_id),
            ("target-date", manifest.get("target_trade_date")),
            ("universe-sha256", manifest.get("universe_sha256")),
            ("provider-identities-sha256", manifest.get("provider_identities_sha256")),
            (
                "provider-settings-raw-file-sha256",
                manifest.get("provider_settings_raw_file_sha256"),
            ),
            (
                "provider-settings-canonical-payload-sha256",
                manifest.get("provider_settings_canonical_payload_sha256"),
            ),
            ("github-repository", policy.get("github_repository")),
            ("github-run-id", regression.get("github_run_id")),
        ):
            argv.extend((f"--expected-{option}", str(value)))
        result = subprocess.run(
            argv, cwd=settings.BASE_DIR, capture_output=True, text=True, timeout=180, check=False
        )
        if result.returncode != 0 or len(result.stdout) > 64 * 1024:
            raise ValueError("release validator did not pass")
        summary = json.loads(result.stdout)
        if (
            not isinstance(summary, dict)
            or summary.get("outcome") != "success"
            or summary.get("profile") != FIRST_BATCH_PROFILE
            or summary.get("capabilities") != FIRST_BATCH_CAPABILITIES
            or summary.get("batch_scope_sha256") != first_batch_scope(inputs)
            or summary.get("candidate_sha") != binding.candidate_sha
        ):
            raise ValueError("unexpected validator result")
        valid_until = datetime.fromisoformat(str(summary.get("valid_until")))
        if (
            valid_until.utcoffset() is None
            or timezone.now() >= valid_until
            or expires_at > valid_until
        ):
            raise ValueError("approval outlives a safety proof or official CI")
        # Reopen the exact graph after the independent process, before recording authority.
        if (
            read_regular_file(bundle, filename, 1024 * 1024) != raw
            or first_batch_graph_digest(bundle, filename) != graph_digest
        ):
            raise ValueError("release manifest changed during validation")
        for reference in references:
            if isinstance(reference, dict):
                first_batch_reference(bundle, {k: reference.get(k) for k in ("path", "sha256")})
    except (OSError, ValueError, TypeError, subprocess.TimeoutExpired) as exc:
        raise DataValidationError(
            "The first-ten release evidence, safety checks or official CI did not validate.",
            code="financial_first_batch_release_invalid",
        ) from exc
    return approved_manifest_sha256
