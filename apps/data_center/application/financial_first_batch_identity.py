"""Run and request identities for the reviewed ten-security financial workflow."""

from uuid import UUID, uuid5

from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES

FIRST_BATCH_WORKFLOW = "data02-first-financial-batch"
RECOVERY_WORKFLOW = FIRST_BATCH_WORKFLOW + ":retained"
REVIEWED_REPLAY_WORKFLOW = FIRST_BATCH_WORKFLOW + ":reviewed-replay"
CONTINUED_REPLAY_WORKFLOW = REVIEWED_REPLAY_WORKFLOW + ":continued"
COMPLETED_REPLAY_WORKFLOW = REVIEWED_REPLAY_WORKFLOW + ":completed"


def recovery_run_id(source: UUID) -> UUID:
    """A sealed first-pair acquisition owns one isolated recovery run."""
    return uuid5(source, "financial.first-ten-isolated-recovery.v1")


def reviewed_replay_run_id(source: UUID) -> UUID:
    """Identify a fresh isolated writer by the terminated issuer-review run."""
    return uuid5(source, "financial-first-ten-reviewed-replay.v1")


def retained_run_matches(writer: UUID, acquisition: UUID, reviewed_source: UUID | None) -> bool:
    """Require the physical acquisition and writer to belong to the approved run chain."""
    if reviewed_source is None:
        return writer == recovery_run_id(acquisition)
    if writer != reviewed_replay_run_id(reviewed_source):
        return False
    return any(
        reviewed_source
        in (
            origin,
            reviewed_replay_run_id(origin),
            reviewed_replay_run_id(reviewed_replay_run_id(origin)),
        )
        for origin in (acquisition, recovery_run_id(acquisition))
    )


def retained_prefix_length(
    workflow: str, stage: str, environment: str, count: int, budget: int
) -> int:
    """Count already acquired pairs for an isolated ten-security checkpoint."""
    if (
        stage != "reviewed_batch"
        or environment != "isolated"
        or count != FINANCIAL_BATCH_SECURITIES
    ):
        return 0
    if workflow == RECOVERY_WORKFLOW and budget == 2 * (count - 1):
        return 1
    if workflow == COMPLETED_REPLAY_WORKFLOW and budget == 0:
        return count
    if (
        workflow in (REVIEWED_REPLAY_WORKFLOW, CONTINUED_REPLAY_WORKFLOW)
        and 0 <= budget <= 2 * (count - 2)
        and budget % 2 == 0
    ):
        return count - budget // 2
    return 0
