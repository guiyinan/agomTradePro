"""Public Risk Center composition for the R7 standalone policy approval."""

from apps.risk_center.application.r7_policy_approval import SUBJECT_SHA256, R7Subject
from apps.risk_center.infrastructure.r7_policy_audit import (
    delegated_grant,
    inspect_grant,
    prepare_review,
    read_grant,
    review,
)
from core.integration.r7_policy import R7Owner, configure_r7_owner


def install_r7_policy_owner() -> None:
    """Publish the authoritative operations without reading or writing financial records."""
    configure_r7_owner(
        R7Owner(
            SUBJECT_SHA256,
            R7Subject.parse,
            review,
            inspect_grant,
            read_grant,
            prepare_review,
            delegated_grant,
        )
    )
