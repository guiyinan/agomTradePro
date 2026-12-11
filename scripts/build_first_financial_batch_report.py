"""Assemble retained first-ten trial and deployment proofs without provider or database access."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
from datetime import UTC, datetime, timedelta
from pathlib import Path

from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES
from apps.data_center.infrastructure.financial_first_batch_release import (
    FIRST_BATCH_REPORT_SCHEMAS,
    copy_first_batch_graph,
    read_first_batch_json,
    validate_first_batch_report,
)


def build_report(
    *,
    trial: Path,
    trial_sha256: str,
    backup_restore: Path,
    compatibility: Path,
    environment: Path,
    identity_report: Path,
    candidate_ci_runs: Path,
    output_dir: Path,
    now: datetime | None = None,
) -> Path:
    """Copy actual native readback and deployment proofs into one portable, bounded graph."""
    source = read_first_batch_json(trial.parent, trial.name, trial_sha256)
    identity = read_first_batch_json(identity_report.parent, identity_report.name)
    slices = source.get("slices")
    if not isinstance(slices, list) or any(not isinstance(row, dict) for row in slices):
        raise ValueError("FIRST_BATCH_TRIAL_INVALID")
    report: dict[str, object] = {
        **{
            key: identity.get(key)
            for key in (
                "candidate_sha",
                "candidate_image_id",
                "target_trade_date",
                "universe_sha256",
                "provider_identities_sha256",
                "database_identity_sha256",
                "started_at",
                "finished_at",
            )
        },
        "schema": FIRST_BATCH_REPORT_SCHEMAS["first_financial_batch"],
        "kind": "first_financial_batch",
        "outcome": "success",
        "evidence_mode": "isolated_first_ten",
        "batch_scope_sha256": source.get("scope_sha256"),
        "asset_codes": [row.get("asset_code") for row in slices if isinstance(row, dict)],
        "maximum_securities": FINANCIAL_BATCH_SECURITIES,
        "maximum_physical_attempts": 2 * FINANCIAL_BATCH_SECURITIES,
        "candidate_ci_runs": read_first_batch_json(
            candidate_ci_runs.parent, candidate_ci_runs.name
        ),
    }
    output_dir.mkdir(parents=True, exist_ok=False)
    try:
        total = 0
        for kind, path in (
            ("trial", trial),
            ("backup_restore", backup_restore),
            ("compatibility", compatibility),
            ("environment", environment),
        ):
            destination = output_dir / kind
            destination.mkdir()
            digest, size = copy_first_batch_graph(path, destination)
            total += size
            if total > 64 * 1024 * 1024:
                raise ValueError("FIRST_BATCH_BUNDLE_SIZE_LIMIT")
            if kind == "trial" and digest != trial_sha256:
                raise ValueError("FIRST_BATCH_TRIAL_CHANGED")
            report[kind] = {"path": f"{kind}/{path.name}", "sha256": digest}
        validate_first_batch_report(
            report, output_dir, now=now or datetime.now(UTC), max_age=timedelta(hours=24)
        )
        target = output_dir / "first-financial-batch.json"
        with target.open("xb") as stream:
            stream.write((json.dumps(report, sort_keys=True, indent=2) + "\n").encode())
            stream.flush()
            os.fsync(stream.fileno())
        return target
    except (OSError, ValueError, TypeError):
        shutil.rmtree(output_dir)
        raise


def main() -> int:
    """Assemble proofs only; this command grants no production or full-market authority."""
    parser = argparse.ArgumentParser(description=__doc__)
    for name in (
        "trial",
        "backup-restore",
        "compatibility",
        "environment",
        "identity-report",
        "candidate-ci-runs",
        "output-dir",
    ):
        parser.add_argument(f"--{name}", type=Path, required=True)
    parser.add_argument("--trial-sha256", required=True)
    args = parser.parse_args()
    path = build_report(
        trial=args.trial,
        trial_sha256=args.trial_sha256,
        backup_restore=args.backup_restore,
        compatibility=args.compatibility,
        environment=args.environment,
        identity_report=args.identity_report,
        candidate_ci_runs=args.candidate_ci_runs,
        output_dir=args.output_dir,
    )
    print(
        json.dumps({"report": str(path), "sha256": hashlib.sha256(path.read_bytes()).hexdigest()})
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
