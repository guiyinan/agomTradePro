"""Pure Domain cases for source identity, explicit validity, limits, and falsification."""

from __future__ import annotations

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from apps.risk_center.domain.m1_rebalance_risk_policy import (
    M1RiskCondition,
    M1RiskObservation,
    M1RiskPolicyPublishCommand,
    M1RiskPolicyRevision,
    M1RiskSourceSnapshot,
    RiskApplicability,
    RiskConditionOutcome,
    RiskQualificationState,
    evaluate_falsification,
    qualify_revision,
    validate_publish_command,
)

KNOWN_AT = datetime(2026, 10, 25, 3, 0, tzinfo=UTC)
EFFECTIVE_FROM = datetime(2026, 10, 26, 0, 0, tzinfo=UTC)
EFFECTIVE_UNTIL = datetime(2026, 12, 31, 0, 0, tzinfo=UTC)


@pytest.mark.parametrize(
    ("state", "limit", "reason", "error"),
    [
        ("applicable", Decimal(1), None, "exact RiskApplicability"),
        (RiskApplicability.APPLICABLE, Decimal("NaN"), None, "finite Decimal"),
        (RiskApplicability.APPLICABLE, Decimal("101"), None, "0..100"),
        (RiskApplicability.APPLICABLE, Decimal(1), "off", "cannot carry"),
        (RiskApplicability.NOT_APPLICABLE, Decimal(0), "off", "numeric limit"),
        (RiskApplicability.NOT_APPLICABLE, None, " ", "owner-supplied reason"),
        (RiskApplicability.UNKNOWN, Decimal(0), None, "inferred numeric limit"),
        (RiskApplicability.UNKNOWN, None, "off", "cannot claim not-applicability"),
    ],
)
def test_owner_conditions_distinguish_unknown_exempt_and_numeric_limits(
    state, limit, reason, error
):
    with pytest.raises((TypeError, ValueError), match=error):
        M1RiskCondition(state, limit, reason)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"account_id": False}, "account_id"),
        ({"account_owner_user_id": 0}, "account_owner_user_id"),
        ({"account_type": "paper"}, "account_type"),
        ({"account_is_active": 1}, "account_is_active"),
        ({"strategy_selection_state": "default"}, "unsupported strategy selection"),
        ({"strategy_version": False}, "strategy_version"),
        ({"account_stop_loss_pct": "5"}, "account_stop_loss_pct"),
        ({"strategy_max_single_position_pct": Decimal(101)}, "0..100"),
        ({"account_invalid_limit_fields": [1]}, "exact tuple"),
        ({"account_invalid_limit_fields": ("stop_loss_pct",) * 2}, "duplicate"),
        ({"position_rule_source_json": {}}, "must be str"),
        ({"strategy_id": 7}, "confirmed_unconfigured"),
        ({"strategy_selection_state": "configured"}, "requires an exact strategy_id"),
    ],
)
def test_source_snapshot_rejects_malformed_account_strategy_or_limit(changes, reason) -> None:
    with pytest.raises((TypeError, ValueError), match=reason):
        replace(_source_snapshot(), **changes)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"risk_policy_version": " "}, "version is required"),
        ({"account_id": False}, "account_id"),
        ({"actor_user_id": 0}, "actor_user_id"),
        ({"reason": ""}, "owner reason"),
        ({"account_id": 702}, "identities differ"),
        ({"effective_from": EFFECTIVE_UNTIL}, "must precede"),
        ({"known_at": EFFECTIVE_UNTIL}, "real known_at"),
        ({"known_at": datetime(2026, 10, 25)}, "timezone-aware"),
        ({"revocation_state": "pending"}, "revocation_state"),
        ({"revocation_reason": "unverified"}, "cannot carry audit event"),
        ({"revocation_state": "revoked"}, "audit effective_at"),
        ({"revocation_state": "revoked", "revoked_at": EFFECTIVE_FROM}, "real audit actor"),
        (
            {"revocation_state": "revoked", "revoked_at": EFFECTIVE_FROM, "revoked_by_user_id": 77},
            "non-empty audit reason",
        ),
        ({"revocation_state": "unknown", "revoked_by_user_id": False}, "positive or None"),
        ({"revocation_state": "unknown", "revocation_reason": " "}, "non-empty when present"),
    ],
)
def test_persisted_revision_requires_consistent_owner_window_and_revocation_audit(changes, reason):
    with pytest.raises(ValueError, match=reason):
        replace(_revision(), **changes)


@pytest.mark.parametrize(
    ("changes", "reason"),
    [
        ({"account_id": 702}, "RISK_SOURCE_ACCOUNT_MISMATCH"),
        ({"actor_user_id": 78}, "RISK_SOURCE_ACTOR_MISMATCH"),
        ({"effective_until": EFFECTIVE_FROM}, "RISK_POLICY_EFFECTIVE_WINDOW_INVALID"),
        ({"reason": " "}, "RISK_POLICY_OWNER_REASON_REQUIRED"),
    ],
)
def test_publish_command_rejects_missing_authority_or_validity(changes, reason) -> None:
    assert validate_publish_command(replace(_publish_command(), **changes)) == (reason,)


def _source_snapshot(
    *, account_stop_loss_pct: Decimal | None = Decimal("8")
) -> M1RiskSourceSnapshot:
    """Build an exact manual-account source with no Strategy selected."""

    return M1RiskSourceSnapshot(
        account_id=701,
        account_owner_user_id=77,
        account_type="simulated",
        account_is_active=True,
        account_max_single_position_pct=Decimal("20"),
        account_max_total_position_pct=Decimal("95"),
        account_stop_loss_pct=account_stop_loss_pct,
        strategy_selection_state="confirmed_unconfigured",
        strategy_id=None,
        strategy_version=None,
        strategy_max_single_position_pct=None,
        strategy_max_total_position_pct=None,
        strategy_stop_loss_pct=None,
        position_rule_id=None,
        position_rule_source_json=None,
    )


def _revision(
    *,
    source: M1RiskSourceSnapshot | None = None,
    revoked_at: datetime | None = None,
    revoked_by_user_id: int | None = None,
    revocation_reason: str | None = None,
) -> M1RiskPolicyRevision:
    """Create an explicit version independent of strategy_version and timestamps."""

    selected_source = source or _source_snapshot()
    return M1RiskPolicyRevision(
        risk_policy_version="1b83f7a7-2182-41f8-a741-7edcd0d993ec",
        account_id=selected_source.account_id,
        actor_user_id=77,
        effective_from=EFFECTIVE_FROM,
        effective_until=EFFECTIVE_UNTIL,
        known_at=KNOWN_AT,
        reason="Owner approved an M1-only preview policy.",
        max_single_position=M1RiskCondition(RiskApplicability.APPLICABLE, Decimal("19")),
        max_total_position=M1RiskCondition(RiskApplicability.APPLICABLE, Decimal("90")),
        max_stop_loss=M1RiskCondition(RiskApplicability.APPLICABLE, Decimal("7")),
        source_snapshot=selected_source,
        revocation_state=(
            "unknown"
            if revoked_at is not None and revoked_by_user_id is None
            else "revoked" if revoked_at is not None else "not_revoked"
        ),
        revoked_at=revoked_at,
        revoked_by_user_id=revoked_by_user_id,
        revocation_reason=revocation_reason,
    )


def _publish_command(
    *,
    source: M1RiskSourceSnapshot | None = None,
    max_single_position: M1RiskCondition | None = None,
) -> M1RiskPolicyPublishCommand:
    """Build an owner command whose limits do not widen current numeric caps."""

    selected_source = source or _source_snapshot()
    return M1RiskPolicyPublishCommand(
        account_id=selected_source.account_id,
        actor_user_id=77,
        effective_from=EFFECTIVE_FROM,
        effective_until=EFFECTIVE_UNTIL,
        reason="Owner approved an M1-only preview policy.",
        max_single_position=max_single_position
        or M1RiskCondition(RiskApplicability.APPLICABLE, Decimal("19")),
        max_total_position=M1RiskCondition(RiskApplicability.APPLICABLE, Decimal("90")),
        max_stop_loss=M1RiskCondition(RiskApplicability.APPLICABLE, Decimal("7")),
        source_snapshot=selected_source,
    )


@pytest.mark.parametrize(
    ("applicability", "limit", "reason", "exception", "message"),
    [
        ("unknown", None, None, TypeError, "exact RiskApplicability"),
        (RiskApplicability.APPLICABLE, Decimal("NaN"), None, ValueError, "finite Decimal"),
        (RiskApplicability.APPLICABLE, Decimal("101"), None, ValueError, "within 0..100"),
        (RiskApplicability.APPLICABLE, Decimal("2"), "override", ValueError, "cannot carry"),
        (RiskApplicability.NOT_APPLICABLE, Decimal("0"), "unused", ValueError, "numeric limit"),
        (RiskApplicability.NOT_APPLICABLE, None, " ", ValueError, "owner-supplied reason"),
        (RiskApplicability.UNKNOWN, Decimal("0"), None, ValueError, "inferred numeric limit"),
        (RiskApplicability.UNKNOWN, None, "unused", ValueError, "cannot claim"),
    ],
)
def test_condition_separates_applicable_unknown_and_owner_exemptions(
    applicability: RiskApplicability | str,
    limit: Decimal | None,
    reason: str | None,
    exception: type[Exception],
    message: str,
) -> None:
    with pytest.raises(exception, match=message):
        M1RiskCondition(applicability, limit, reason)


@pytest.mark.parametrize(
    ("changes", "exception", "message"),
    [
        ({"account_id": True}, ValueError, "account_id"),
        ({"account_owner_user_id": 0}, ValueError, "account_owner_user_id"),
        ({"account_type": "paper"}, ValueError, "account_type"),
        ({"account_is_active": 1}, TypeError, "account_is_active"),
        ({"strategy_selection_state": ""}, ValueError, "selection state"),
        ({"strategy_version": -1}, ValueError, "strategy_version"),
        ({"position_rule_source_json": {}}, TypeError, "position_rule_source_json"),
        ({"strategy_id": 7}, ValueError, "confirmed_unconfigured"),
        ({"strategy_selection_state": "configured"}, ValueError, "exact strategy_id"),
        ({"account_stop_loss_pct": Decimal("Infinity")}, ValueError, "finite Decimal"),
        ({"account_stop_loss_pct": Decimal("-0.01")}, ValueError, "within 0..100"),
        ({"account_invalid_limit_fields": []}, TypeError, "exact tuple"),
        (
            {"account_invalid_limit_fields": ("stop_loss_pct", "stop_loss_pct")},
            ValueError,
            "duplicate",
        ),
    ],
)
def test_invalid_source_facts_cannot_enter_an_owner_revision(
    changes: dict[str, object], exception: type[Exception], message: str
) -> None:
    with pytest.raises(exception, match=message):
        replace(_source_snapshot(), **changes)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"risk_policy_version": " "}, "risk_policy_version"),
        ({"account_id": 0}, "account_id"),
        ({"actor_user_id": 0}, "actor_user_id"),
        ({"reason": ""}, "owner reason"),
        ({"account_id": 702}, "identities differ"),
        ({"effective_until": EFFECTIVE_FROM}, "must precede"),
        ({"known_at": EFFECTIVE_UNTIL}, "cannot precede"),
        ({"revocation_state": "withdrawn"}, "revocation_state"),
        ({"revoked_at": EFFECTIVE_FROM}, "cannot carry audit"),
        ({"revocation_state": "revoked"}, "audit effective_at"),
        (
            {"revocation_state": "revoked", "revoked_at": KNOWN_AT, "revoked_by_user_id": 0},
            "real audit actor",
        ),
        (
            {"revocation_state": "revoked", "revoked_at": KNOWN_AT, "revoked_by_user_id": 77},
            "non-empty audit reason",
        ),
        ({"revocation_state": "unknown", "revoked_by_user_id": -1}, "revocation actor"),
        ({"revocation_state": "unknown", "revocation_reason": " "}, "revocation reason"),
    ],
)
def test_persisted_revision_rejects_invalid_ownership_windows_and_revocations(
    changes: dict[str, object], message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        replace(_revision(), **changes)


def test_missing_source_evidence_names_each_blocker_and_preserves_revocation_uncertainty() -> None:
    unknown = replace(
        _source_snapshot(),
        account_owner_user_id=None,
        account_type="unknown",
        account_is_active=None,
        strategy_selection_state="unavailable",
    )
    assert unknown.unknown_source_reasons() == (
        "ACCOUNT_OWNER_SOURCE_UNKNOWN",
        "ACCOUNT_TYPE_SOURCE_UNKNOWN",
        "ACCOUNT_ACTIVE_SOURCE_NOT_VALID",
        "STRATEGY_SELECTION_SOURCE_UNKNOWN",
    )
    real = replace(
        _source_snapshot(),
        account_type="real",
        strategy_selection_state="configured",
        strategy_id=1,
        position_rule_id=2,
    )
    assert real.unknown_source_reasons() == (
        "ACCOUNT_TYPE_NOT_SIMULATED",
        "POSITION_RULE_SOURCE_UNKNOWN",
    )
    revision = replace(_revision(), revocation_state="unknown", revoked_at=KNOWN_AT)
    assert revision.revocation_state == "unknown" and revision.revoked_at == KNOWN_AT


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"dimension": "position_size"}, "unsupported M1 risk dimension"),
        (
            {"applicability": RiskApplicability.APPLICABLE, "observed_pct": Decimal("NaN")},
            "finite Decimal",
        ),
        (
            {"applicability": RiskApplicability.UNKNOWN, "observed_pct": Decimal("0")},
            "cannot carry a value",
        ),
    ],
)
def test_runtime_observations_do_not_infer_risk_percentages(
    changes: dict[str, object], message: str
) -> None:
    observation = M1RiskObservation("max_single_position", RiskApplicability.UNKNOWN, None)
    with pytest.raises(ValueError, match=message):
        replace(observation, **changes)


def test_runtime_observation_requires_an_explicit_applicability_state() -> None:
    with pytest.raises(TypeError, match="exact RiskApplicability"):
        M1RiskObservation("max_single_position", "unknown", None)


@pytest.mark.parametrize(
    ("changes", "source_changes", "blocker"),
    [
        ({"account_id": 702}, {}, "RISK_SOURCE_ACCOUNT_MISMATCH"),
        ({}, {"account_type": "real"}, "RISK_SOURCE_ACCOUNT_TYPE_NOT_SIMULATED"),
        ({}, {"account_is_active": False}, "RISK_SOURCE_ACCOUNT_NOT_ACTIVE"),
        ({"effective_until": EFFECTIVE_FROM}, {}, "RISK_POLICY_EFFECTIVE_WINDOW_INVALID"),
        ({"reason": " "}, {}, "RISK_POLICY_OWNER_REASON_REQUIRED"),
    ],
)
def test_owner_publication_returns_the_precise_source_or_decision_blocker(
    changes: dict[str, object], source_changes: dict[str, object], blocker: str
) -> None:
    command = _publish_command(source=replace(_source_snapshot(), **source_changes))
    assert validate_publish_command(replace(command, **changes)) == (blocker,)


def test_owner_m1_revision_qualifies_only_inside_explicit_aware_window() -> None:
    """The stored risk version and effective window are independent of old rule fields."""

    source = _source_snapshot()
    revision = _revision(source=source)
    at_start = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=EFFECTIVE_FROM,
        current_source=source,
    )
    at_end = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=EFFECTIVE_UNTIL,
        current_source=source,
    )

    assert revision.risk_policy_version != str(source.strategy_version)
    assert at_start.state is RiskQualificationState.QUALIFIED
    assert at_start.ready_for_buy is True
    assert at_end.state is RiskQualificationState.NOT_EFFECTIVE
    assert at_end.ready_for_buy is False


def test_source_content_change_invalidates_the_published_revision() -> None:
    """A changed account risk value invalidates this exact owner-reviewed snapshot."""

    qualification = qualify_revision(
        revision=_revision(),
        account_id=701,
        as_of=EFFECTIVE_FROM + timedelta(days=1),
        current_source=replace(
            _source_snapshot(),
            account_max_total_position_pct=Decimal("94"),
        ),
    )

    assert qualification.state is RiskQualificationState.SOURCE_CHANGED
    assert qualification.reason_codes == ("M1_RISK_POLICY_SOURCE_CHANGED",)
    assert qualification.ready_for_buy is False


def test_account_owner_change_invalidates_the_previous_owner_revision() -> None:
    """A transfer cannot make an old actor's owner decision valid for a new owner."""

    qualification = qualify_revision(
        revision=_revision(),
        account_id=701,
        as_of=EFFECTIVE_FROM + timedelta(days=1),
        current_source=replace(_source_snapshot(), account_owner_user_id=78),
    )

    assert qualification.state is RiskQualificationState.SOURCE_CHANGED
    assert qualification.reason_codes == ("M1_RISK_POLICY_OWNER_SOURCE_CHANGED",)
    assert qualification.ready_for_buy is False
    assert qualification.revision is None


def test_revision_from_another_account_is_not_exposed() -> None:
    """An unrelated persisted revision cannot disclose its version or dates."""

    qualification = qualify_revision(
        revision=replace(
            _revision(),
            account_id=702,
            source_snapshot=replace(_source_snapshot(), account_id=702),
        ),
        account_id=701,
        as_of=EFFECTIVE_FROM + timedelta(days=1),
        current_source=_source_snapshot(),
    )

    assert qualification.state is RiskQualificationState.SOURCE_CHANGED
    assert qualification.reason_codes == ("M1_RISK_POLICY_ACCOUNT_MISMATCH",)
    assert qualification.revision is None
    assert qualification.ready_for_buy is False


def test_null_stop_loss_remains_unknown_even_when_policy_has_an_explicit_value() -> None:
    """A new M1 rule never rewrites a legacy SQL NULL into zero or disabled."""

    source = _source_snapshot(account_stop_loss_pct=None)
    qualification = qualify_revision(
        revision=_revision(source=source),
        account_id=701,
        as_of=EFFECTIVE_FROM + timedelta(days=1),
        current_source=source,
    )

    assert qualification.state is RiskQualificationState.UNKNOWN
    assert "ACCOUNT_STOP_LOSS_SOURCE_UNKNOWN" in qualification.reason_codes
    assert qualification.ready_for_buy is False


def test_explicit_owner_not_applicable_is_distinct_from_unknown() -> None:
    """A reasoned owner declaration is retained as N/A, not inferred from NULL."""

    explicit_na = M1RiskCondition(
        applicability=RiskApplicability.NOT_APPLICABLE,
        limit_pct=None,
        not_applicable_reason="The owner excludes this dimension from this M1 policy.",
    )
    explicit_unknown = M1RiskCondition(
        applicability=RiskApplicability.UNKNOWN,
        limit_pct=None,
    )
    assert explicit_na.applicability is RiskApplicability.NOT_APPLICABLE
    assert explicit_unknown.applicability is RiskApplicability.UNKNOWN
    assert explicit_na != explicit_unknown


def test_unconfigured_legacy_stop_loss_is_not_required_for_an_empty_plan() -> None:
    """A true N/A stop-loss state preserves legacy NULL without inventing a limit."""

    source = _source_snapshot(account_stop_loss_pct=None)
    revision = replace(
        _revision(source=source),
        max_stop_loss=M1RiskCondition(
            applicability=RiskApplicability.NOT_APPLICABLE,
            limit_pct=None,
            not_applicable_reason="No existing holdings are in scope for stop-loss measurement.",
        ),
    )
    qualification = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=EFFECTIVE_FROM,
        current_source=source,
    )
    result = evaluate_falsification(
        qualification=qualification,
        observations=(
            M1RiskObservation(
                dimension="max_single_position",
                applicability=RiskApplicability.NOT_APPLICABLE,
                observed_pct=None,
            ),
            M1RiskObservation(
                dimension="max_total_position",
                applicability=RiskApplicability.NOT_APPLICABLE,
                observed_pct=None,
            ),
            M1RiskObservation(
                dimension="max_stop_loss",
                applicability=RiskApplicability.NOT_APPLICABLE,
                observed_pct=None,
            ),
        ),
    )

    assert source.account_stop_loss_pct is None
    assert qualification.state is RiskQualificationState.QUALIFIED
    assert result.status == "not_applicable"
    assert result.conditions[2].policy_applicability is RiskApplicability.NOT_APPLICABLE
    assert result.conditions[2].observation_applicability is RiskApplicability.NOT_APPLICABLE
    assert result.conditions[2].outcome is RiskConditionOutcome.NOT_APPLICABLE


def test_explicit_n_a_keeps_its_status_when_runtime_has_a_buy_observation() -> None:
    """N/A is valid only for a dimension with no configured legacy limit."""

    source = replace(_source_snapshot(), account_max_single_position_pct=None)
    revision = replace(
        _revision(source=source),
        max_single_position=M1RiskCondition(
            applicability=RiskApplicability.NOT_APPLICABLE,
            limit_pct=None,
            not_applicable_reason="This dimension was left unconfigured at publication.",
        ),
    )
    qualification = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=EFFECTIVE_FROM,
        current_source=source,
    )
    result = evaluate_falsification(
        qualification=qualification,
        observations=(
            M1RiskObservation(
                dimension="max_single_position",
                applicability=RiskApplicability.APPLICABLE,
                observed_pct=Decimal("10"),
            ),
            M1RiskObservation(
                dimension="max_total_position",
                applicability=RiskApplicability.APPLICABLE,
                observed_pct=Decimal("80"),
            ),
            M1RiskObservation(
                dimension="max_stop_loss",
                applicability=RiskApplicability.NOT_APPLICABLE,
                observed_pct=None,
            ),
        ),
    )

    assert qualification.state is RiskQualificationState.QUALIFIED
    assert result.status == "not_falsified"
    assert result.conditions[0].policy_applicability is RiskApplicability.NOT_APPLICABLE
    assert result.conditions[0].observation_applicability is RiskApplicability.APPLICABLE
    assert result.conditions[0].threshold_pct is None
    assert result.conditions[0].outcome is RiskConditionOutcome.NOT_APPLICABLE


def test_owner_cannot_declare_configured_account_cap_not_applicable() -> None:
    """A configured hard cap must be represented in the new revision contract."""

    command = _publish_command(
        max_single_position=M1RiskCondition(
            applicability=RiskApplicability.NOT_APPLICABLE,
            limit_pct=None,
            not_applicable_reason="Owner says this dimension is outside M1.",
        )
    )

    assert validate_publish_command(command) == (
        "M1_POLICY_OMITS_CONFIGURED_MAX_SINGLE_POSITION_LIMIT",
    )


def test_all_not_applicable_policy_is_not_a_qualified_buy_policy() -> None:
    """Three N/A assertions cannot produce an empty version that passes BUY."""

    source = replace(
        _source_snapshot(account_stop_loss_pct=None),
        account_max_single_position_pct=None,
        account_max_total_position_pct=None,
    )
    na = M1RiskCondition(
        applicability=RiskApplicability.NOT_APPLICABLE,
        limit_pct=None,
        not_applicable_reason="Owner confirms this limit is not configured.",
    )
    command = replace(
        _publish_command(source=source),
        max_single_position=na,
        max_total_position=na,
        max_stop_loss=na,
    )
    revision = replace(
        _revision(source=source),
        max_single_position=na,
        max_total_position=na,
        max_stop_loss=na,
    )
    qualification = qualify_revision(
        revision=revision,
        account_id=source.account_id,
        as_of=EFFECTIVE_FROM,
        current_source=source,
    )

    assert "M1_POLICY_HAS_NO_APPLICABLE_LIMITS" in validate_publish_command(command)
    assert qualification.state is RiskQualificationState.UNKNOWN
    assert qualification.ready_for_buy is False
    assert "M1_RISK_POLICY_HAS_NO_APPLICABLE_LIMITS" in qualification.reason_codes


def test_qualification_and_falsification_reject_persisted_n_a_over_known_cap() -> None:
    """Persisted or forged N/A cannot hide an existing numeric account cap."""

    source = _source_snapshot()
    revision = replace(
        _revision(source=source),
        max_single_position=M1RiskCondition(
            applicability=RiskApplicability.NOT_APPLICABLE,
            limit_pct=None,
            not_applicable_reason="Forged N/A must not cover the account cap.",
        ),
    )
    qualification = qualify_revision(
        revision=revision,
        account_id=source.account_id,
        as_of=EFFECTIVE_FROM,
        current_source=source,
    )
    falsification = evaluate_falsification(
        qualification=qualification,
        observations=(
            M1RiskObservation(
                "max_single_position",
                RiskApplicability.APPLICABLE,
                Decimal("10"),
            ),
            M1RiskObservation(
                "max_total_position",
                RiskApplicability.APPLICABLE,
                Decimal("80"),
            ),
            M1RiskObservation(
                "max_stop_loss",
                RiskApplicability.APPLICABLE,
                Decimal("2"),
            ),
        ),
    )

    assert qualification.state is RiskQualificationState.UNKNOWN
    assert "M1_POLICY_OMITS_CONFIGURED_MAX_SINGLE_POSITION_LIMIT" in qualification.reason_codes
    assert falsification.status == "unknown"
    assert falsification.conditions[0].outcome is RiskConditionOutcome.UNKNOWN
    assert falsification.conditions[0].predicate == (
        "configured_legacy_limit_must_be_covered_by_m1_policy"
    )


def test_publish_validation_rejects_widening_a_known_account_cap() -> None:
    """The additive M1 policy cannot set a looser cap than any known baseline."""

    command = _publish_command(
        max_single_position=M1RiskCondition(
            RiskApplicability.APPLICABLE,
            Decimal("20.001"),
        )
    )

    assert validate_publish_command(command) == ("M1_POLICY_WIDENS_MAX_SINGLE_POSITION_LIMIT",)


def test_publish_validation_requires_the_authenticated_owner_source() -> None:
    """A typed command cannot bind one user's authorization to another account owner."""

    command = replace(
        _publish_command(),
        source_snapshot=replace(_source_snapshot(), account_owner_user_id=78),
    )

    assert validate_publish_command(command) == ("RISK_SOURCE_ACTOR_MISMATCH",)


def test_falsification_reports_real_threshold_observations_and_blocking_event() -> None:
    """The bound predicate exposes its threshold, measured percentage, and result."""

    source = _source_snapshot()
    qualification = qualify_revision(
        revision=_revision(source=source),
        account_id=701,
        as_of=EFFECTIVE_FROM + timedelta(days=1),
        current_source=source,
    )
    result = evaluate_falsification(
        qualification=qualification,
        observations=(
            M1RiskObservation(
                "max_single_position",
                RiskApplicability.APPLICABLE,
                Decimal("21"),
            ),
            M1RiskObservation(
                "max_total_position",
                RiskApplicability.APPLICABLE,
                Decimal("80"),
            ),
            M1RiskObservation(
                "max_stop_loss",
                RiskApplicability.APPLICABLE,
                Decimal("2"),
            ),
        ),
    )

    assert result.status == "falsified"
    assert result.conditions[0].predicate == "target_single_position_pct <= limit_pct"
    assert result.conditions[0].threshold_pct == Decimal("19")
    assert result.conditions[0].observed_pct == Decimal("21")
    assert result.conditions[0].outcome is RiskConditionOutcome.FALSIFIED
    assert "M1_RISK_FALSIFICATION_TRIGGERED" in result.reason_codes


def test_missing_runtime_observation_keeps_falsification_unknown() -> None:
    """A known policy version with missing measurements cannot make a BUY ready."""

    source = _source_snapshot()
    qualification = qualify_revision(
        revision=_revision(source=source),
        account_id=701,
        as_of=EFFECTIVE_FROM + timedelta(days=1),
        current_source=source,
    )
    result = evaluate_falsification(qualification=qualification, observations=())

    assert result.status == "unknown"
    assert all(item.outcome is RiskConditionOutcome.UNKNOWN for item in result.conditions)


def test_revocation_is_an_audit_event_and_never_mutates_revision_content() -> None:
    """An appended revocation event invalidates the version from its audit time."""

    revoked_at = EFFECTIVE_FROM + timedelta(days=2)
    revision = _revision(
        revoked_at=revoked_at,
        revoked_by_user_id=88,
        revocation_reason="The owner replaced this policy after reviewing new inputs.",
    )
    qualification = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=revoked_at,
        current_source=revision.source_snapshot,
    )
    before_revocation = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=revoked_at - timedelta(microseconds=1),
        current_source=revision.source_snapshot,
    )

    assert qualification.state is RiskQualificationState.REVOKED
    assert qualification.ready_for_buy is False
    assert before_revocation.state is RiskQualificationState.QUALIFIED
    assert revision.risk_policy_version == "1b83f7a7-2182-41f8-a741-7edcd0d993ec"


def test_revocation_audit_with_lost_actor_fails_closed() -> None:
    """SET_NULL audit cleanup cannot turn a revoked version back into a live one."""

    revoked_at = EFFECTIVE_FROM + timedelta(days=2)
    revision = _revision(
        revoked_at=revoked_at,
        revoked_by_user_id=None,
        revocation_reason="The event remains but its actor FK was removed.",
    )
    qualification = qualify_revision(
        revision=revision,
        account_id=701,
        as_of=revoked_at,
        current_source=revision.source_snapshot,
    )

    assert qualification.state is RiskQualificationState.UNKNOWN
    assert qualification.reason_codes == ("M1_RISK_POLICY_REVOCATION_SOURCE_UNKNOWN",)
    assert qualification.ready_for_buy is False


def test_naive_policy_clock_is_rejected() -> None:
    """Every persisted and observed policy timestamp remains timezone-aware."""

    with pytest.raises(ValueError, match="effective_from must be timezone-aware"):
        replace(_revision(), effective_from=datetime(2026, 10, 26, 0, 0))
