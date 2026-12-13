#!/usr/bin/env python
"""Validate and optionally append a local EVID-01 inventory report.

The command accepts an externally captured snapshot only.  It never connects
to PostgreSQL, Django, a VPS, or a production writer.  Without ``--write`` it
is a dry run; writing is append-only and content-addressed under the supplied
local evidence root.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

_PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(_PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(_PROJECT_ROOT))

from apps.research.application.evid_01_authority_inventory import (
    Evid01AuthorityInventoryError,
    build_evid_01_authority_inventory_report,
    evid_01_authority_inventory_artifact_sha256,
    parse_evid_01_authority_inventory_snapshot,
    serialize_evid_01_authority_inventory_report,
)
from scripts.evid_content_addressed_writer import (
    ContentAddressedArtifactError,
    append_content_addressed_pair,
)


def _parser() -> argparse.ArgumentParser:
    """Build the read-only inventory recorder CLI."""

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", required=True, type=Path, help="captured snapshot JSON path")
    parser.add_argument(
        "--output-root",
        type=Path,
        help="local content-addressed evidence root; required with --write",
    )
    parser.add_argument("--write", action="store_true", help="append locally; default is dry-run")
    return parser


def _append(root: Path, digest: str, payload: bytes) -> tuple[Path, bool]:
    """Append one report without overwriting an existing content address."""

    try:
        return append_content_addressed_pair(
            root,
            namespace="evid-01-authority-inventory",
            digest=digest,
            payload=payload,
        )
    except ContentAddressedArtifactError as exc:
        raise Evid01AuthorityInventoryError(str(exc)) from exc


def main() -> int:
    """Validate one snapshot and optionally write a local report."""

    args = _parser().parse_args()
    snapshot = parse_evid_01_authority_inventory_snapshot(args.input.read_bytes())
    report = build_evid_01_authority_inventory_report(snapshot)
    payload = serialize_evid_01_authority_inventory_report(report)
    digest = evid_01_authority_inventory_artifact_sha256(payload)
    result: dict[str, object] = {
        "artifact_sha256": digest,
        "authority_ready": False,
        "outcome": report.outcome.value,
        "production_claim": False,
        "production_ready": False,
        "runtime_enablement": "not_authorized",
        "written": False,
    }
    if args.write:
        if args.output_root is None:
            raise Evid01AuthorityInventoryError("--output-root is required with --write")
        path, created = _append(args.output_root, digest, payload)
        result["path"] = str(path)
        result["written"] = created
    print(json.dumps(result, ensure_ascii=True, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
