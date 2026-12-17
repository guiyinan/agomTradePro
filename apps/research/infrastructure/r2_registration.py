"""Server-owned R2 registration material and exact, locked ledger readback."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from apps.research.application.r2_market_structure_trial_policy_registry import (
    R2TrialPolicyRegistryUnavailable as Unavailable,
)
from apps.research.domain.r2_market_structure_trial_contracts import R2MarketStructureTrialPolicy
from apps.research.domain.r2_market_structure_trial_policy_registry import (
    PersistedR2MarketStructureTrialPolicy,
)
from apps.research.infrastructure.r2_market_structure_trial_monitoring_codec import (
    decode_r2_trial_policy,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_models import (
    R2MarketStructureTrialPolicyLedgerModel,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_repository import _restore_model

_AUTHORITY = Path("/etc/agomtradepro/research/r2")
_BUSINESS = Path(__file__).resolve().parents[3] / "docs/business/strategy-research"
_CN = ZoneInfo("Asia/Shanghai")


@dataclass(frozen=True)
class R2OwnerRelease:
    """A single signed approval for a policy, scope and historical cutoff manifest."""

    policy: R2MarketStructureTrialPolicy
    approval_id: str
    fingerprint: str
    group: str
    revision: int
    actors: frozenset[str]
    cutoffs: dict[str, datetime]
    members: dict[str, frozenset[str]]
    calendar_id: str
    etfs: frozenset[str]
    etf_series: str
    foreign_series: str
    foreign_scope: str
    lag_months: int


def _canonical(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def _read_release(raw: bytes, as_of: datetime) -> R2OwnerRelease:
    data = json.loads(raw)
    if _canonical(data) != raw:
        raise Unavailable("R2 requires canonical approval JSON")
    selection = json.loads((_BUSINESS / "strat-01-selection-2026-12-16.json").read_bytes())[
        "choices"
    ]["R2"]
    definition = (
        (_BUSINESS / "strat-01/r2-market-structure.md").read_bytes().replace(b"\r\n", b"\n")
    )
    spec = json.loads((_BUSINESS / "strat-01-r2-registration.json").read_bytes())
    scope = selection["selection"]
    cross = spec["cross_border"]
    expected_series = [
        cross["series"] if item["series_code"] == cross["replaces"] else item
        for item in scope["series"]
    ]
    if (
        expected_series == scope["series"]
        or type(cross["lag_months"]) is not int
        or cross["lag_months"] <= 0
    ):
        raise Unavailable("R2 cross-border profile differs")
    policy = decode_r2_trial_policy(data["policy"])
    if (
        set(data)
        != {
            "action",
            "owner",
            "approval_id",
            "definition_sha256",
            "group_revision",
            "periods",
            "policy",
            "expires_at",
        }
        or data["action"] != "register-strat-01-r2.v1"
        or data["owner"] != spec["owner"]
        or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", data["approval_id"])
        or data["definition_sha256"] != selection["definition_sha256"]
        or hashlib.sha256(definition).hexdigest() != data["definition_sha256"]
        or type(data["group_revision"]) is not int
        or data["group_revision"] < 1
        or (policy.policy_id, policy.policy_version) != (spec["policy_id"], spec["policy_version"])
        or policy.selection_as_of != datetime.fromisoformat(scope["target_selection_as_of"])
        or not policy.registered_at
        <= as_of
        < datetime.fromisoformat(data["expires_at"])
        <= policy.selection_as_of
        or not policy.is_active_at(policy.selection_as_of)
        or policy.active_until != datetime.fromisoformat(spec["active_until"])
        or policy.active_from != datetime.fromisoformat(spec["active_from"])
        or hashlib.sha256(_canonical(data["periods"])).hexdigest() != spec["periods_sha256"]
        or [item.payload() for item in policy.measure_semantics] != expected_series
    ):
        raise Unavailable("R2 approval identity, scope or validity differs")
    if (
        policy.minimum_observations_per_series_period
        != spec["minimum_observations_per_series_period"]
        or policy.minimum_monitoring_sample_count != spec["minimum_monitoring_sample_count"]
        or policy.maximum_monitoring_age_seconds != spec["maximum_monitoring_age_days"] * 86400
        or policy.multiple_testing.maximum_adjusted_p_value
        != Decimal(spec["maximum_adjusted_p_value"])
        or {
            r.metric_key.value: (r.trial_threshold, r.monitoring_threshold)
            for r in policy.metric_rules
        }
        != {k: (Decimal(v[0]), Decimal(v[1])) for k, v in spec["thresholds"].items()}
    ):
        raise Unavailable("R2 qualification rules differ from the approved definition")

    cutoffs: dict[str, datetime] = {}
    members: dict[str, frozenset[str]] = {}
    for period in policy.expected_periods:
        month = period.period_start.astimezone(_CN)
        end = (month + timedelta(days=32)).replace(day=1)
        key = period.period_id
        row = data["periods"][key]
        cutoff = datetime.fromisoformat(row["cutoff"]).astimezone(_CN)
        codes = frozenset(row["members"])
        if (
            month != datetime.fromisoformat(f"{key[:4]}-{key[4:]}-01T00:00:00+08:00")
            or period.period_end != end
            or cutoff > policy.registered_at
        ):
            raise Unavailable("R2 monthly scope or cutoff differs")
        cutoffs[key] = cutoff
        members[key] = codes
    if set(cutoffs) != set(data["periods"]):
        raise Unavailable("R2 needs the full monthly calendar")
    for cycle, planned in zip(policy.cycles, scope["cycles"], strict=True):
        if (
            cycle.cycle_id != planned["id"]
            or cycle.classification_version != scope["classification_version"]
            or cycle.cycle_start
            != datetime.fromisoformat(planned["start_inclusive"] + "-01T00:00:00+08:00")
            or cycle.cycle_end
            != datetime.fromisoformat(planned["end_exclusive"] + "-01T00:00:00+08:00")
            or len(cycle.expected_period_ids) < 24
        ):
            raise Unavailable("R2 cycle boundaries differ")
    return R2OwnerRelease(
        policy,
        data["approval_id"],
        hashlib.sha256(raw).hexdigest(),
        scope["group_code"],
        data["group_revision"],
        frozenset(scope["unobserved_taxonomy"])
        | frozenset(item.actor_code for item in policy.measure_semantics),
        cutoffs,
        members,
        spec["calendar_id"],
        frozenset(scope["etf_codes"]),
        spec["etf_series"],
        cross["series"]["series_code"],
        cross["scope_code"],
        cross["lag_months"],
    )


def read_r2_authorization(as_of: datetime) -> R2OwnerRelease:
    """Verify a detached, role-specific Owner signature, never a CLI-supplied trust key."""
    try:
        raw = (_AUTHORITY / "approval.json").read_bytes()
        key = Ed25519PublicKey.from_public_bytes((_AUTHORITY / "owner.pub").read_bytes())
        key.verify(
            (_AUTHORITY / "approval.sig").read_bytes(), b"agomtradepro:strat-01:r2:v1\x00" + raw
        )
        return _read_release(raw, as_of)
    except (
        OSError,
        InvalidSignature,
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        IndexError,
        OverflowError,
    ) as exc:
        raise Unavailable("R2 signed owner provider unavailable or invalid") from exc


def locked_r2_record(
    policy: R2MarketStructureTrialPolicy,
) -> PersistedR2MarketStructureTrialPolicy | None:
    """Read the registration receipt without granting future trial access."""
    row = (
        R2MarketStructureTrialPolicyLedgerModel._default_manager.using("default")
        .select_for_update()
        .filter(policy_id=policy.policy_id, policy_version=policy.policy_version)
        .first()
    )
    if row is None:
        return None
    record = _restore_model(row)
    if record.policy != policy:
        raise Unavailable("R2 policy version already has a different winner")
    return record
