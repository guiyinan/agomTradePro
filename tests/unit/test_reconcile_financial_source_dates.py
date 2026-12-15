"""Date-only comparisons do not qualify an issuer, override a source or transfer authority."""

from copy import deepcopy
from uuid import uuid4

import pytest

from scripts import reconcile_financial_source_dates as review

OFFICIAL = "2026-10-30"
HISTORY = "2026-10-28"


def pair():
    rows = []
    binding = {"scope": "a" * 64, "market": "b" * 64}
    for slot, role in enumerate(("Main", "Balance")):
        rows.append(
            {
                "slot": slot,
                "asset": "000001.SZ",
                "role": role,
                "attempts": 1,
                "audit": slot + 1,
                "request_id": str(uuid4()),
                "notice": OFFICIAL,
                "params_sha256": str(slot + 1) * 64,
                "ciphertext_sha256": str(slot + 3) * 64,
                "body_sha256": str(slot + 5) * 64,
                "binding": review.canonical_sha256(binding),
                "began": f"2026-12-15T10:00:0{slot*2}+00:00",
                "completed": f"2026-12-15T10:00:0{slot*2+1}+00:00",
            }
        )
    return rows, binding


def checked(rows, binding):
    return review.compare_dates(
        rows, binding, {"000001.SZ": OFFICIAL}, ["000001.SZ"], "2026-09-30", HISTORY
    )


def test_exact_reproduction_of_the_early_main_notice_does_not_advance_availability():
    rows, binding = pair()
    rows[0]["notice"] = HISTORY
    before = deepcopy(rows)
    (result,) = checked(rows, binding)
    assert rows == before
    assert result["main_notice"] == HISTORY and result["balance_notice"] == OFFICIAL
    assert result["issuer_notice"] == OFFICIAL
    assert result["disagreements"] == ["historical", "Main"]
    assert result["historical_available_at_reusable"] is False
    assert "available_at" not in result


def test_even_a_new_matching_pair_cannot_rehabilitate_the_old_clock():
    rows, binding = pair()
    (result,) = checked(rows, binding)
    assert result["disagreements"] == ["historical"]
    assert result["historical_available_at_reusable"] is False


def test_no_majority_vote_and_no_borrowed_date():
    rows, binding = pair()
    for row in rows:
        row["notice"] = HISTORY
    (result,) = checked(rows, binding)
    assert result["disagreements"] == ["historical", "Main", "Balance"]
    rows[1].pop("notice")
    rows[1].update(blocked=True, parse_error="AssertionError", parse_line=19)
    (result,) = checked(rows, binding)
    assert result["balance_notice"] is None and result["unverified"] == ["Balance"]
    assert result["disagreements"] == ["historical", "Main"]


@pytest.mark.parametrize(
    "field,value",
    [
        ("attempts", True),
        ("attempts", 2),
        ("slot", False),
        ("slot", 1),
        ("audit", True),
        ("audit", 2),
        ("body_sha256", ""),
        ("asset", "000002.SZ"),
        ("role", "Balance"),
        ("request_id", "none"),
        ("binding", "a" * 64),
        ("notice", None),
        ("notice", "20261030"),
        ("notice", "2026-09-29"),
        ("notice", "2027-01-01"),
        ("notice", "2026-10-30 00:00:00"),
        ("completed", "2026-12-15T10:00:01"),
        ("began", "2026-12-15T11:00:00+00:00"),
        ("blocked", True),
        ("blocked", 0),
    ],
)
def test_unbound_or_ambiguous_input_fails(field, value):
    rows, binding = pair()
    rows[0][field] = value
    with pytest.raises(ValueError):
        checked(rows, binding)


@pytest.mark.parametrize("key", ["request_id", "params_sha256", "ciphertext_sha256"])
def test_reused_observation_fails(key):
    rows, binding = pair()
    rows[0][key] = rows[1][key]
    with pytest.raises(ValueError):
        checked(rows, binding)


def test_unpaired_and_different_independent_receipts_are_rejected():
    rows, binding = pair()
    with pytest.raises(ValueError):
        checked(rows[:1], binding)
    proof = {
        "count": 2,
        "audits": 2,
        "read_only": "on",
        "level": "repeatable read",
        "pid": 35,
        "records_sha256": review.canonical_sha256(rows),
        "market": binding["market"],
    }
    review.verify_readback(proof, rows, binding)
    for k, v in (
        ("read_only", "off"),
        ("level", "read committed"),
        ("count", 1),
        ("audits", 0),
        ("pid", True),
        ("market", "c" * 64),
        ("records_sha256", "f" * 64),
    ):
        with pytest.raises(ValueError):
            review.verify_readback({**proof, k: v}, rows, binding)
    rows[0]["notice"] = HISTORY
    with pytest.raises(ValueError):
        review.verify_readback(proof, rows, binding)


def dns_block():
    rows, binding = pair()
    for name in ("notice", "body_sha256", "ciphertext_sha256"):
        rows[1].pop(name)
    rows[1].update(blocked=True, egress_error="EGRESS_DNS_TIMEOUT")
    return rows, binding


def test_a_blocked_request_is_never_a_body_or_a_date():
    rows, binding = dns_block()
    (result,) = checked(rows, binding)
    assert result["balance_notice"] is None
    assert result["unverified"] == ["Balance"]
    assert result["disagreements"] == ["historical"]


@pytest.mark.parametrize(
    "field, value",
    [
        ("blocked", False),
        ("egress_error", "other"),
        ("notice", OFFICIAL),
        ("body_sha256", "a" * 64),
        ("ciphertext_sha256", "b" * 64),
        ("values", {}),
    ],
)
def test_blocked_requests_cannot_supply_ambiguous_evidence(field, value):
    rows, binding = dns_block()
    rows[1][field] = value
    with pytest.raises(ValueError):
        checked(rows, binding)


def test_resuming_requires_the_original_failed_slot_and_all_prior_audits():
    rows = [row for _ in range(9) for row in pair()[0]] + dns_block()[0]
    binding = {"routes": {"Main": [11], "Balance": [10]}}
    audits = []
    for i, r in enumerate(rows):
        r.update(slot=i, audit=i + 100)
        audits.append(
            {
                "id": r["audit"],
                "request_id": r["request_id"],
                "attempt": 1,
                "provider_id": 5,
                "dataset_key": "equity.financial.fact",
                "rule_id": binding["routes"][r["role"]][0],
                "outcome": "blocked" if i == 19 else "success",
                "error_code": r.get("egress_error", ""),
                "created_at": r["completed"],
            }
        )
    keys = ("slot", "role", "asset", "params_sha256", "request_id", "began", "binding")
    journal = {"counts": [20, 19, 19], "audits": audits, "last": {k: rows[-1][k] for k in keys}}
    review._verify_interruption(journal, rows, binding, 5)
    for pos, key, val in (
        (19, "outcome", "success"),
        (19, "error_code", ""),
        (0, "id", 101),
        (4, "attempt", 2),
        (8, "rule_id", 10),
        (1, "provider_id", 7),
    ):
        changed = deepcopy(journal)
        changed["audits"][pos][key] = val
        with pytest.raises(ValueError):
            review._verify_interruption(changed, rows, binding, 5)
    journal["last"]["request_id"] = str(uuid4())
    with pytest.raises(ValueError):
        review._verify_interruption(journal, rows, binding, 5)


def test_transport_timeout_is_spent_but_not_a_response_or_dns_block():
    rows, binding = dns_block()
    rows[1]["egress_error"] = "EGRESS_TIMEOUT"
    (result,) = checked(rows, binding)
    assert result["balance_notice"] is None and result["unverified"] == ["Balance"]
    for key, val in [
        ("notice", OFFICIAL),
        ("body_sha256", "c" * 64),
        ("values", {}),
        ("attempts", 2),
    ]:
        altered = deepcopy(rows)
        altered[1][key] = val
        with pytest.raises(ValueError):
            checked(altered, binding)


def test_second_resume_proves_all_attempts_and_does_not_rename_timeouts():
    rows = []
    audits = []
    routes = {"Main": [11], "Balance": [10]}
    for i in range(180):
        r = pair()[0][i % 2]
        r.update(slot=i, audit=500 + i)
        error = ""
        outcome = "success"
        if i in (19, 49, 107, 121, 141, 151, 163, 179):
            error = "EGRESS_TIMEOUT" if i == 179 else "EGRESS_DNS_TIMEOUT"
            outcome = "failed" if i == 179 else "blocked"
            for key in ("notice", "body_sha256", "ciphertext_sha256"):
                r.pop(key)
            r.update(blocked=True, egress_error=error)
        rows.append(r)
        audits.append(
            {
                "id": r["audit"],
                "request_id": r["request_id"],
                "attempt": 1,
                "provider_id": 3,
                "dataset_key": "equity.financial.fact",
                "rule_id": routes[r["role"]][0],
                "outcome": outcome,
                "error_code": error,
                "created_at": r["completed"],
            }
        )
    last = {
        k: rows[-1][k]
        for k in ("slot", "role", "asset", "params_sha256", "request_id", "began", "binding")
    }
    journal = {"counts": [180, 172, 172], "last": last, "audits": audits}
    binding = {"routes": routes}
    review._verify_interruption(journal, rows, binding, 3, length=180)
    for pos, key, value in (
        (179, "error_code", "EGRESS_DNS_TIMEOUT"),
        (179, "outcome", "blocked"),
        (27, "attempt", 2),
        (49, "outcome", "success"),
        (163, "rule_id", 11),
    ):
        altered = deepcopy(journal)
        altered["audits"][pos][key] = value
        with pytest.raises(ValueError):
            review._verify_interruption(altered, rows, binding, 3, length=180)
    with pytest.raises(ValueError):
        review._verify_interruption(
            {**journal, "counts": [180, 173, 173]}, rows, binding, 3, length=180
        )
    with pytest.raises(ValueError):
        review._verify_interruption(journal, rows[:-1], binding, 3, length=180)


@pytest.mark.parametrize(
    "completed, accepted",
    [
        ("2026-10-29T15:59:59.999999+00:00", False),
        ("2026-10-29T16:00:00+00:00", True),
        ("2026-10-30T00:00:00+00:00", True),
    ],
)
def test_shanghai_midnight_bounds_observation_without_shifting_disclosures(
    completed: str, accepted: bool
) -> None:
    rows, binding = pair()
    rows[0].update(
        notice=HISTORY,
        began="2026-10-29T15:59:56+00:00",
        completed="2026-10-29T15:59:57+00:00",
    )
    rows[1].update(began="2026-10-29T15:59:58+00:00", completed=completed)
    original = deepcopy(rows)
    if accepted:
        (result,) = checked(rows, binding)
        assert result["main_notice"] == HISTORY
        assert result["balance_notice"] == result["issuer_notice"] == OFFICIAL
        assert result["disagreements"] == ["historical", "Main"]
        assert result["historical_available_at_reusable"] is False
        assert "available_at" not in result
    else:
        with pytest.raises(ValueError, match="Notice outside observation"):
            checked(rows, binding)
    assert rows == original
