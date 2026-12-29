"""Reproduce or check the repository's approved same-provider D1 comparison rules."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from apps.data_center.infrastructure.data02_numeric_registry import REGISTRY, load_reviewed_matrix


def main() -> int:
    """Check the registry by default or explicitly regenerate the projection."""
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--write", action="store_true", help="write the verified registry projection"
    )
    args = parser.parse_args()
    reviewed = load_reviewed_matrix()
    if args.write:
        REGISTRY.write_bytes(reviewed.registry)
    if REGISTRY.read_bytes().replace(b"\r\n", b"\n") != reviewed.registry:
        parser.error("registry drift: review the matrix before regenerating")
    print(
        "Offline same-source policies verified",
        {key: len(fields) for key, fields in reviewed.fields.items()},
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
