"""CAL-04 pure Domain tests for daily ETF abnormal-activity observations."""

from __future__ import annotations

import math
from datetime import UTC, date, datetime, timedelta

import pytest

from apps.research.domain.etf_activity import (
    ACTOR_ATTRIBUTION,
    ActivityConfig,
    EtfActivityError,
    MemberActivity,
    MembershipEvidence,
    MemberStanding,
    ShareObservation,
    TurnoverObservation,
    active_buy_imbalance,
    assess_share_quality,
    classify_ratio,
    estimated_active_buy_amount,
    evaluate_pool_activity,
    member_activity,
    members_as_of,
)

CFG = ActivityConfig(version="t1")
SESSIONS = [date(2026, 1, 1) + timedelta(days=i) for i in range(25)]
TARGET = SESSIONS[22]
KNOWN = datetime(2026, 3, 1, tzinfo=UTC)


def _obs(etf: str, values: dict[date, float | None], late: set[date] | None = None):
    return [
        TurnoverObservation(
            etf,
            s,
            v,
            KNOWN + timedelta(days=1) if late and s in late else KNOWN - timedelta(days=30),
        )
        for s, v in values.items()
    ]


def _flat(etf: str, base: float, target: float) -> list[TurnoverObservation]:
    vals: dict[date, float | None] = dict.fromkeys(SESSIONS[:22], base)
    vals[TARGET] = target
    return _obs(etf, vals)


def test_ratio_thresholds_boundaries() -> None:
    assert classify_ratio(1.79, CFG) == "normal"
    assert classify_ratio(1.8, CFG) == "elevated"
    assert classify_ratio(2.99, CFG) == "elevated"
    assert classify_ratio(3.0, CFG) == "extreme"
    for bad in (None, math.nan, math.inf, -1.0):
        assert classify_ratio(bad, CFG) == "unknown"


def test_config_rejects_bad_thresholds() -> None:
    for kwargs in (
        {"version": " "},
        {"version": "x", "elevated_ratio": 3.0},
        {"version": "x", "min_scale_coverage": 0},
    ):
        with pytest.raises(EtfActivityError):
            ActivityConfig(**kwargs)


def test_baseline_excludes_target_day_and_uses_past_20() -> None:
    obs = _flat("A", 100.0, 300.0)
    # an old day outside the 20-session window must not matter
    obs = [o for o in obs if o.session_on != SESSIONS[0]] + _obs("A", {SESSIONS[0]: 1.0})
    got = member_activity("A", TARGET, obs, SESSIONS, KNOWN, CFG)
    assert got.baseline_mean == 100.0
    assert got.ratio == 3.0
    assert got.activity == "extreme"


def test_baseline_insufficient_or_invalid_is_unknown_not_zero() -> None:
    short = member_activity("A", SESSIONS[5], _flat("A", 100.0, 100.0), SESSIONS, KNOWN, CFG)
    assert (short.activity, short.reason) == ("unknown", "BASELINE_INSUFFICIENT")
    for bad in (None, 0.0, -5.0, math.nan):
        vals: dict[date, float | None] = dict.fromkeys(SESSIONS[:22], 100.0)
        vals[SESSIONS[10]] = bad
        vals[TARGET] = 200.0
        got = member_activity("A", TARGET, _obs("A", vals), SESSIONS, KNOWN, CFG)
        assert (got.activity, got.reason) == ("unknown", "BASELINE_INVALID")


def test_late_versions_are_not_used() -> None:
    vals: dict[date, float | None] = dict.fromkeys(SESSIONS[:22], 100.0)
    vals[TARGET] = 500.0
    late_target = member_activity("A", TARGET, _obs("A", vals, {TARGET}), SESSIONS, KNOWN, CFG)
    assert late_target.reason == "TARGET_UNAVAILABLE"
    late_base = member_activity("A", TARGET, _obs("A", vals, {SESSIONS[21]}), SESSIONS, KNOWN, CFG)
    assert late_base.reason == "BASELINE_INVALID"


def test_invalid_inputs_raise() -> None:
    with pytest.raises(EtfActivityError):
        member_activity("A", TARGET, [], SESSIONS[::-1], KNOWN, CFG)
    with pytest.raises(EtfActivityError):
        member_activity("A", date(2030, 1, 1), [], SESSIONS, KNOWN, CFG)
    with pytest.raises(EtfActivityError):
        member_activity("A", TARGET, [], SESSIONS, datetime(2026, 3, 1), CFG)
    with pytest.raises(EtfActivityError):
        member_activity(
            "A", TARGET, _flat("A", 1.0, 1.0) + _flat("A", 1.0, 1.0), SESSIONS, KNOWN, CFG
        )
    with pytest.raises(EtfActivityError):
        TurnoverObservation("A", TARGET, 1.0, datetime(2026, 1, 1))


def _pool(targets: dict[str, float], required: set[str] | None = None):
    req = set(targets) if required is None else required
    members = [MemberStanding(e, KNOWN, date(2025, 12, 31), e in req) for e in targets]
    acts = {
        e: member_activity(e, TARGET, _flat(e, 100.0, t), SESSIONS, KNOWN, CFG)
        for e, t in targets.items()
    }
    return members, acts


def test_incomplete_disclosure_preserves_the_subset_without_claiming_pool_coverage() -> None:
    evidence = [
        MembershipEvidence("A", date(2025, 6, 30), KNOWN, "H", True, True),
        MembershipEvidence("B", date(2025, 6, 30), KNOWN, "H", False, True),
        MembershipEvidence("A", date(2025, 12, 31), KNOWN + timedelta(days=1), "H", False, True),
    ]
    _, activities = _pool({"A": 400.0, "B": 400.0})
    scales = {"A": 1.0, "B": 1.0}
    result = evaluate_pool_activity(members_as_of(evidence, KNOWN), activities, scales, CFG)
    assert result.status == "partial" and result.activity == "unknown"
    assert result.ratio is None and result.partial_subset_ratio == 4.0
    assert result.scale_coverage is None and result.valid_member_share is None
    assert "MEMBERSHIP_DISCLOSURE_INCOMPLETE" in result.blocked_reasons
    visible = members_as_of([evidence[0], evidence[2]], KNOWN)
    assert evaluate_pool_activity(visible, activities, scales, CFG).status == "complete"


def test_complete_pool_reports_contribution_and_leave_one_out() -> None:
    members, acts = _pool({"A": 100.0, "B": 100.0, "C": 1000.0})
    scale = {"A": 10.0, "B": 10.0, "C": 10.0}
    got = evaluate_pool_activity(members, acts, scale, CFG)
    assert got.status == "complete"
    assert got.ratio == pytest.approx(1200 / 300)
    assert got.activity == "extreme"
    assert got.actor_attribution == ACTOR_ATTRIBUTION == "not_identifiable"
    assert got.max_member_contribution == pytest.approx(1000 / 1200)
    # excluding C leaves a normal pool, so the result is driven by one ETF
    loo = {i.excluded_etf_id: i.activity for i in got.leave_one_out}
    assert loo["C"] == "normal" and got.single_member_driven is True


def test_broad_move_is_not_single_member_driven() -> None:
    members, acts = _pool({"A": 400.0, "B": 400.0, "C": 400.0})
    got = evaluate_pool_activity(members, acts, {"A": 1.0, "B": 1.0, "C": 1.0}, CFG)
    assert got.activity == "extreme" and got.single_member_driven is False


def test_missing_required_member_blocks_full_judgement_and_keeps_denominator() -> None:
    members, acts = _pool({"A": 500.0, "B": 500.0})
    members.append(MemberStanding("C", KNOWN, date(2025, 12, 31), True))
    got = evaluate_pool_activity(members, acts, {"A": 1.0, "B": 1.0, "C": 1.0}, CFG)
    assert got.status == "partial" and got.activity == "unknown" and got.ratio is None
    assert got.expected_members == 3 and got.valid_members == 2
    assert got.missing_required == ("C",)
    assert got.partial_subset_ratio == pytest.approx(5.0)
    assert "REQUIRED_MEMBER_MISSING" in got.blocked_reasons


def test_unknown_scale_denominator_leaves_coverage_unknown() -> None:
    members, acts = _pool({"A": 100.0, "B": 100.0})
    got = evaluate_pool_activity(members, acts, {"A": 1.0, "B": None}, CFG)
    assert got.scale_coverage is None and got.status == "partial"
    assert "SCALE_COVERAGE_UNKNOWN" in got.blocked_reasons


def test_optional_missing_member_can_pass_at_ninety_percent_only() -> None:
    targets = {f"E{i}": 100.0 for i in range(10)}
    members, acts = _pool(targets, required=set())
    acts["E9"] = MemberActivity("E9", None, None, None, "unknown", "TARGET_UNAVAILABLE")
    scale = dict.fromkeys(targets, 1.0)
    ok = evaluate_pool_activity(members, acts, scale, CFG)
    assert ok.status == "complete" and ok.valid_member_share == 0.9
    acts["E8"] = MemberActivity("E8", None, None, None, "unknown", "TARGET_UNAVAILABLE")
    low = evaluate_pool_activity(members, acts, scale, CFG)
    assert low.status == "partial" and "VALID_MEMBER_SHARE_BELOW_GATE" in low.blocked_reasons


def test_all_members_invalid_is_unknown_and_empty_pool_rejected() -> None:
    members = [MemberStanding("A", KNOWN, date(2025, 1, 1), True)]
    bad = {"A": MemberActivity("A", None, None, None, "unknown", "X")}
    assert evaluate_pool_activity(members, bad, {"A": 1.0}, CFG).status == "unknown"
    with pytest.raises(EtfActivityError):
        evaluate_pool_activity([], {}, {}, CFG)
    with pytest.raises(EtfActivityError):
        evaluate_pool_activity(members + members, bad, {"A": 1.0}, CFG)


def _share(
    etf: str, day: date, shares: float | None, unit: str = "shares", as_of: date | None = None
):
    return ShareObservation(etf, day, shares, unit, as_of or day, KNOWN - timedelta(days=1))


def _share_pair(changes: dict[str, float | None], **kw: str):
    prev = {e: _share(e, SESSIONS[21], 1000.0) for e in changes}
    cur = {e: _share(e, TARGET, None if c is None else 1000.0 + c) for e, c in changes.items()}
    return list(changes), prev, cur


def test_share_change_ok_when_most_members_moved() -> None:
    ids, prev, cur = _share_pair({"A": 10.0, "B": -5.0, "C": 0.0, "D": 3.0})
    got = assess_share_quality(ids, prev, cur, KNOWN, CFG)
    assert got.quality == "ok" and got.share_change["B"] == -5.0 and got.unchanged_fraction == 0.25


def test_largely_unchanged_shares_suppress_estimates() -> None:
    ids, prev, cur = _share_pair({"A": 0.0, "B": 0.0, "C": 0.0, "D": 4.0})
    got = assess_share_quality(ids, prev, cur, KNOWN, CFG)
    assert got.quality == "needs_review" and got.share_change == {}
    assert got.reasons == ("SHARES_LARGELY_UNCHANGED",)


def test_share_pair_defects_make_quality_unknown() -> None:
    ids, prev, cur = _share_pair({"A": 1.0, "B": 2.0})
    cur["A"] = _share("A", TARGET, 1001.0, unit="10k_shares")
    assert assess_share_quality(ids, prev, cur, KNOWN, CFG).quality == "unknown"
    ids, prev, cur = _share_pair({"A": 1.0, "B": 2.0})
    cur["B"] = _share("B", TARGET, 1002.0, as_of=SESSIONS[21])  # stale source date
    assert assess_share_quality(ids, prev, cur, KNOWN, CFG).quality == "unknown"
    ids, prev, cur = _share_pair({"A": 1.0, "B": None})
    assert assess_share_quality(ids, prev, cur, KNOWN, CFG).quality == "unknown"
    with pytest.raises(EtfActivityError):
        assess_share_quality([], {}, {}, KNOWN, CFG)


def test_late_share_version_is_missing() -> None:
    ids, prev, cur = _share_pair({"A": 1.0, "B": 2.0})
    cur["A"] = ShareObservation("A", TARGET, 1001.0, "shares", TARGET, KNOWN + timedelta(days=1))
    assert assess_share_quality(ids, prev, cur, KNOWN, CFG).quality == "unknown"


def test_active_direction_golden_and_unknowns() -> None:
    imb = active_buy_imbalance(60.0, 40.0)
    assert imb == pytest.approx(0.2)
    assert estimated_active_buy_amount(imb, 1000.0) == pytest.approx(200.0)
    for outer, inner in (
        (0.0, 0.0),
        (None, 1.0),
        (1.0, None),
        (-1.0, 2.0),
        (math.nan, 1.0),
        (math.inf, 1.0),
    ):
        assert active_buy_imbalance(outer, inner) is None
    assert estimated_active_buy_amount(None, 10.0) is None
    assert estimated_active_buy_amount(1.5, 10.0) is None
    assert estimated_active_buy_amount(0.1, -1.0) is None


def test_membership_starts_at_disclosure_and_never_expires() -> None:
    disclosed = datetime(2026, 2, 1, tzinfo=UTC)
    ev = [
        MembershipEvidence("A", date(2025, 12, 31), disclosed, "H1", True, True),
        MembershipEvidence(
            "A", date(2026, 6, 30), disclosed + timedelta(days=200), "H1", True, False
        ),
        MembershipEvidence(
            "B", date(2025, 12, 31), disclosed + timedelta(days=1), "H1", False, False
        ),
    ]
    before = members_as_of(ev, disclosed - timedelta(days=1))
    assert before == ()  # report period end (2025-12-31) was not yet market-known
    at = members_as_of(ev, disclosed)
    assert [m.etf_id for m in at] == ["A"] and at[0].current_holding == "unknown"
    later = members_as_of(ev, disclosed + timedelta(days=300))
    assert [m.etf_id for m in later] == ["A", "B"]
    assert later[0].latest_report_period_end == date(2026, 6, 30) and later[0].required is True
    with pytest.raises(EtfActivityError):
        MembershipEvidence("A", date(2025, 12, 31), disclosed, " ", True, True)
    with pytest.raises(EtfActivityError):
        members_as_of(ev, datetime(2026, 1, 1))
