"""Repository inputs for the audited offline numeric comparison."""

from pathlib import Path

from apps.data_center.application.data02_numeric_matrix import (
    ReviewedNumericMatrix,
    compile_numeric_matrix,
)

ROOT = Path(__file__).resolve().parents[3]
MATRIX = ROOT / "governance" / "data02_numeric_field_matrix.json"
APPROVAL_LOG = ROOT / "docs/reviews/owner-scope-freeze-2026-10-18/approval-log.md"
REGISTRY = ROOT / "governance/data02_numeric_tolerance_policies.json"


def load_reviewed_matrix() -> ReviewedNumericMatrix:
    """Compile the fixed repository inputs, without a caller override."""
    return compile_numeric_matrix(MATRIX.read_bytes(), approval_log=APPROVAL_LOG.read_bytes())
