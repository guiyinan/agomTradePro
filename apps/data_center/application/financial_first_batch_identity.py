"""Run and request identities for the reviewed ten-security financial workflow."""

from uuid import UUID, uuid5

from apps.data_center.domain.publication_lanes import FINANCIAL_BATCH_SECURITIES

FIRST_BATCH_WORKFLOW = "data02-first-financial-batch"
RECOVERY_WORKFLOW = FIRST_BATCH_WORKFLOW + ":retained"
REVIEWED_REPLAY_WORKFLOW = FIRST_BATCH_WORKFLOW + ":reviewed-replay"
CONTINUED_REPLAY_WORKFLOW = REVIEWED_REPLAY_WORKFLOW + ":continued"
COMPLETED_REPLAY_WORKFLOW = REVIEWED_REPLAY_WORKFLOW + ":completed"
_PRODUCTION_ATTEMPT_PREFIX = FIRST_BATCH_WORKFLOW + ":production-attempt-"
MAX_PRODUCTION_ATTEMPTS = 9


def production_attempt_workflow(attempt: int) -> str:
    """Name the production checkpoint of one Owner-approved first-ten attempt.

    Attempt 1 keeps the original workflow identity. A later attempt gets its
    own durable ledger so a terminally failed production run stays history.
    """
    if type(attempt) is not int or not 1 <= attempt <= MAX_PRODUCTION_ATTEMPTS:
        raise ValueError("production first-ten attempt is outside its bound")
    return FIRST_BATCH_WORKFLOW if attempt == 1 else f"{_PRODUCTION_ATTEMPT_PREFIX}{attempt}"


def production_attempt_of(workflow: str) -> int | None:
    """Return the attempt number of a production first-ten checkpoint, or None."""
    if workflow == FIRST_BATCH_WORKFLOW:
        return 1
    if not workflow.startswith(_PRODUCTION_ATTEMPT_PREFIX):
        return None
    suffix = workflow.removeprefix(_PRODUCTION_ATTEMPT_PREFIX)
    if not suffix.isdigit() or suffix != str(int(suffix)):
        return None
    attempt = int(suffix)
    return attempt if 2 <= attempt <= MAX_PRODUCTION_ATTEMPTS else None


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
