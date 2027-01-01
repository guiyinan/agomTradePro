"""The dedicated 2026 Q3 close-only lane. No catalog mutation or implicit approval."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import date, datetime, timedelta
from uuid import UUID

from .contracts import DatasetKey, PublicationPolicy
from .control_plane import CanonicalPublication, PublicationFactReference, PublicationMember
from .financial_batch_dates import REVIEWED_POLICY_SHA256
from .financial_next_session_availability import ExchangeSessionOpeningPhase
from .financial_next_session_witness import FinancialNextSessionSourceTimeWitnessV3
from .market_time import (
    CN_MARKET_OPEN,
    CN_MARKET_TIMEZONE,
    cn_market_date_from_observation,
    cn_market_session_close_utc,
)

# Independent evidence contract. The only accepted active v3 is checked by its
# complete catalog digest. Future catalog changes require a new review.
Q3_DATE_POLICY = PublicationPolicy(
    dataset=DatasetKey("equity.financial.fact", "1.0", "1.0"),
    minimum_coverage_ratio=1.0,
    allow_partial=False,
    conflict_action="block",
    required_evidence=(
        "source",
        "observed_at",
        "available_at",
        "fetched_at",
        "payload_hash",
        "fact_content_hash",
        "source_record_id",
        "raw_payload_hash",
        "raw_payload_scope",
    ),
    retention_days=3650,
    policy_version="personal-daily-2026q3-date-v1",
)
Q3_END = date(2026, 9, 30)
# C2 section 48 binds the calendar response window, never the age of a Q3 fact.
Q3_CALENDAR_SECONDS = 3600


def require_continuous_open(witness: FinancialNextSessionSourceTimeWitnessV3) -> None:
    """Narrow the already calendar-resolved V3 witness to the reviewed successor rule."""
    witness.__post_init__()
    available = witness.availability
    rule = available.opening_rule
    if (
        rule.exchange not in ("SSE", "SZSE")
        or rule.phase is not ExchangeSessionOpeningPhase.CONTINUOUS_AUCTION
        or rule.timezone_name != "Asia/Shanghai"
        or rule.local_open_time != CN_MARKET_OPEN
        or available.calendar.response_max_age_seconds != Q3_CALENDAR_SECONDS
        or available.next_session <= available.source_date
        or available.available_at
        != datetime.combine(available.next_session, CN_MARKET_OPEN, CN_MARKET_TIMEZONE)
    ):
        raise ValueError("Q3 requires the next continuous session at 09:30 Shanghai")


@dataclass(frozen=True, slots=True)
class ResearchDateContract:
    """Exact evidence to compare with the independent issuer seal, never an authorization."""

    publication_key: str
    run_id: UUID
    verified_at: datetime
    rule_sha256: str
    evidence_sha256: str
    references: tuple[PublicationFactReference, ...]

    def __post_init__(self) -> None:
        if (
            not re.fullmatch("research-q3-[0-9a-f]{64}", self.publication_key)
            or type(self.run_id) is not UUID
            or not self.run_id.int
            or type(self.verified_at) is not datetime
            or self.verified_at.utcoffset() != timedelta(0)
            or not all(
                re.fullmatch("[a-f0-9]{64}", h) for h in (self.rule_sha256, self.evidence_sha256)
            )
            or type(self.references) is not tuple
            or len(self.references) != 140
            or len({r.fact_pk for r in self.references}) != 140
            or len({r.natural_key for r in self.references}) != 140
        ):
            raise ValueError("Invalid research date binding")
        groups: dict[str, set[str]] = {}
        for ref in self.references:
            code, period, _, metric, _ = ref.natural_key.split(":")
            if (
                type(ref) is not PublicationFactReference
                or period != Q3_END.isoformat()
                or ref.source_published_at is not None
                or ref.observed_at != ref.available_at
                or ref.fetched_at is None
                or not ref.observed_at <= ref.fetched_at <= self.verified_at
                or ref.observed_at.astimezone(CN_MARKET_TIMEZONE).time() != CN_MARKET_OPEN
            ):
                raise ValueError("Invalid research date member")
            groups.setdefault(code, set()).add(metric)
        if (
            len(groups) != 14
            or len(set.union(*groups.values())) != 10
            or any(len(g) != 10 for g in groups.values())
        ):
            raise ValueError("Incomplete research date coverage")

    def seal(self) -> dict[str, str]:
        """Return the fields pinned by the independent settlement transaction."""
        return {
            "policy": Q3_DATE_POLICY.identity,
            "key": self.publication_key,
            "rule": self.rule_sha256,
            "evidence": self.evidence_sha256,
            "verified_at": self.verified_at.isoformat(),
            "run": str(self.run_id),
        }

    def policy_for(
        self,
        active: PublicationPolicy,
        key: str,
        run_id: str,
        items: Sequence[PublicationFactReference | PublicationMember],
    ) -> PublicationPolicy:
        """Check the real active identity and compare every approved original field."""
        self.__post_init__()
        if (
            type(active) is not PublicationPolicy
            or active.content_hash != REVIEWED_POLICY_SHA256
            or key != self.publication_key
            or run_id != str(self.run_id)
            or len(items) != 140
        ):
            raise ValueError("Wrong research date policy, scope or writer")
        self._check_members(items)
        return Q3_DATE_POLICY

    def _check_members(self, items: Sequence[PublicationFactReference | PublicationMember]) -> None:
        refs = {ref.fact_pk: ref for ref in self.references}
        for item in items:
            ref = refs.pop(item.fact_pk, None)
            if ref is None or any(
                getattr(item, f.name) != getattr(ref, f.name)
                for f in fields(PublicationFactReference)
            ):
                raise ValueError("Different research date member")

    def validate_snapshot(
        self, p: CanonicalPublication, members: Sequence[PublicationMember]
    ) -> None:
        """Require one complete publication with no partial, pool or writer substitution."""
        self.__post_init__()
        self._check_members(members)
        c = p.coverage
        if (
            p.policy_version != Q3_DATE_POLICY.identity
            or p.publication_key != self.publication_key
            or p.run_id != str(self.run_id)
            or p.scope_blocks
            or p.conflict_count
            or c.conflict_count
            or c.missing_count
            or c.generated_at < self.verified_at
            or (p.published_at is not None and c.generated_at > p.published_at)
            or not c.requested_count
            == c.selected_count
            == c.eligible_count
            == p.member_count
            == len(members)
            == 140
        ):
            raise ValueError("Research date coverage differs")

    def require_daily_cutoff(self, at: datetime) -> None:
        """Only a completed Shanghai daily cutoff can consume this evidence."""
        if at < self.verified_at or at < cn_market_session_close_utc(
            cn_market_date_from_observation(at)
        ):
            raise ValueError("Research dates cannot authorize an intraday read")
