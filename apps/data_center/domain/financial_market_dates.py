"""Financial notice precision for isolated, complete-market candidates only."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass, replace
from datetime import date, datetime, timedelta
from decimal import Decimal
from uuid import UUID

from .contracts import PublicationPolicy
from .control_plane import PublicationFactReference
from .entities import FinancialFact
from .enums import FinancialPeriodType, MarketExchange
from .financial_batch_dates import REVIEWED_POLICY_SHA256
from .financial_next_session_availability import resolve_financial_next_session_availability
from .financial_next_session_witness import (
    FinancialNextSessionAvailabilityReference,
    FinancialNextSessionSourceTimeWitnessV3,
)
from .financial_numeric_catalog import (
    FinancialNumericCatalogEntry,
    resolve_financial_numeric_source_qualification,
)
from .financial_numeric_evidence import NativeFinancialMetricObservation
from .financial_scope_discovery import (
    FinancialScopeDiscoveryAsset,
    FinancialScopeDiscoveryCandidate,
    latest_source_time,
)
from .formal_exchange_calendar_publication import (
    CalendarFormalPublicationRecord,
    CalendarPublicationPointerExpectation,
    validate_current_calendar_publication,
)
from .market_time import cn_market_date_from_observation
from .numeric_tolerance import NumericTolerancePolicyV2
from .security_disclosure_event import SecurityDisclosureListingEntry

MARKET_DATE_REHEARSAL_VERSION = "market-date-isolated-v1"
_SHA = re.compile("[0-9a-f]{64}")


@dataclass(frozen=True, slots=True)
class MarketFiling:
    """Independent issuer document and exchange listing after original-body review."""

    asset_code: str
    period_end: date
    period_type: FinancialPeriodType
    exchange: str
    notice_date: date
    announcement_id: str
    listing_sha256: str
    document_sha256: str
    known_at: datetime
    szse_listing: SecurityDisclosureListingEntry | None = None

    def validate_listing_identity(self) -> None:
        """Bind the SZSE notice to annId, never the listing or attachment UUID."""
        if (
            type(self.announcement_id) is not str
            or not self.announcement_id
            or self.announcement_id.strip() != self.announcement_id
        ):
            raise ValueError("Invalid issuer listing identity")
        entry = self.szse_listing
        if self.exchange != MarketExchange.SZSE.value:
            if entry is not None:
                raise ValueError("Unexpected SZSE issuer listing for another exchange")
            return
        if type(entry) is not SecurityDisclosureListingEntry:
            raise ValueError("Missing official SZSE issuer listing")
        entry.__post_init__()
        if (
            self.announcement_id != str(entry.announcement_id)
            or self.notice_date != entry.published_on
        ):
            raise ValueError("SZSE issuer listing identity or notice date differs")

    def validate_review_window(self, as_of: datetime) -> None:
        """Check when the original was known without inferring a release instant."""
        if (
            type(self.notice_date) is not date
            or type(self.known_at) is not datetime
            or type(as_of) is not datetime
            or self.known_at.utcoffset() != timedelta(0)
            or as_of.utcoffset() != timedelta(0)
            or self.known_at > as_of
            or cn_market_date_from_observation(self.known_at) < self.notice_date
        ):
            raise ValueError("Invalid market issuer filing review window")

    def validate(self, item: FinancialScopeDiscoveryAsset, as_of: datetime) -> None:
        """Disallow a provider date conflict even if the numbers agree."""
        self.validate_review_window(as_of)
        self.validate_listing_identity()
        suffix = {
            MarketExchange.SZSE.value: "SZ",
            MarketExchange.SSE.value: "SH",
            MarketExchange.BSE.value: "BJ",
        }.get(self.exchange)
        if (
            self.asset_code != item.asset_code
            or self.asset_code[-2:] != suffix
            or type(self.period_end) is not date
            or type(self.period_type) is not FinancialPeriodType
            or self.notice_date != item.announcement_date
            or self.period_end > self.notice_date
            or f"akshare:{self.asset_code}:{self.period_end}:{self.notice_date}"
            not in item.native_row_ids
            or not _SHA.fullmatch(self.listing_sha256)
            or not _SHA.fullmatch(self.document_sha256)
            or self.listing_sha256 == self.document_sha256
        ):
            raise ValueError("Market issuer filing, period or notice date conflict")


@dataclass(frozen=True, slots=True)
class MarketCalendar:
    """Formal publication and pointer captured together at a single cutoff."""

    record: CalendarFormalPublicationRecord
    pointer: CalendarPublicationPointerExpectation

    def verify_resolution(
        self,
        original: MarketCalendar,
        availability: FinancialNextSessionAvailabilityReference,
        as_of: datetime,
    ) -> None:
        """Reproduce the original resolution and check the current opening independently."""
        resolved = resolve_financial_next_session_availability(
            source_date=availability.source_date,
            known_at=availability.known_at,
            calendar_record=original.record,
            calendar_pointer=original.pointer,
            opening_rule=availability.opening_rule,
        )
        if (
            FinancialNextSessionAvailabilityReference.from_resolved_availability(resolved)
            != availability
        ):
            raise ValueError("Market calendar no longer matches the original opening")
        if original is self:
            return
        old, new = original.record, self.record
        if (
            new.published_at <= availability.known_at
            or new.activation_id == old.activation_id
            or new.seal.dataset != old.seal.dataset
            or new.seal.policy_identity != old.seal.policy_identity
            or new.seal.calendar_response_max_age_seconds
            != old.seal.calendar_response_max_age_seconds
        ):
            raise ValueError("Invalid market calendar renewal or policy change")
        current = resolve_financial_next_session_availability(
            source_date=availability.source_date,
            known_at=as_of,
            calendar_record=new,
            calendar_pointer=self.pointer,
            opening_rule=availability.opening_rule,
        )
        if (
            current.next_session != resolved.next_session
            or current.available_at != resolved.available_at
        ):
            raise ValueError("Renewed market calendar changes the original opening")


@dataclass(frozen=True, slots=True)
class MarketStoredFact:
    """An independently reopened native row and the identity of its original write."""

    fact_pk: int
    revision: int
    writer: UUID
    content_hash: str
    fact: FinancialFact

    def verify(
        self,
        reference: PublicationFactReference,
        witness: FinancialNextSessionSourceTimeWitnessV3,
        observation: NativeFinancialMetricObservation,
        writer: UUID,
        as_of: datetime,
    ) -> None:
        """Bind the member to its database clock, separately from response completion."""
        fact = self.fact
        if type(fact) is not FinancialFact:
            raise ValueError("A reopened native financial fact is required")
        fact.__post_init__()
        row = witness.financial_row
        source = fact.source_evidence
        decision = fact.decision_evidence
        if (
            type(self.fact_pk) is not int
            or self.fact_pk <= 0
            or str(self.fact_pk) != reference.fact_pk
            or type(self.revision) is not int
            or self.revision != reference.revision_number
            or type(self.writer) is not UUID
            or self.writer != writer
            or self.content_hash != reference.fact_content_hash
            or not _SHA.fullmatch(self.content_hash)
            or fact.asset_code != row.asset_code
            or fact.period_end != row.period_end
            or fact.period_type is not row.period_type
            or fact.metric_code != row.metric_code
            or fact.source != reference.source
            or fact.report_date != row.notice_date
            or fact.available_at != witness.available_at
            or fact.numeric_schema != "native-decimal-v2"
            or fact.numeric_evidence != observation
            or source is None
            or source.announced_at is not None
            or source.source_record_id != reference.source_record_id
            or source.raw_payload_hash != reference.raw_payload_hash
            or decision is None
            or decision.source_time_witness_v3 != witness
            or decision.artifact_reference != row.artifact_reference
        ):
            raise ValueError("Market member differs from the stored native row")
        if (
            type(fact.fetched_at) is not datetime
            or fact.fetched_at.utcoffset() != timedelta(0)
            or fact.fetched_at != reference.fetched_at
            or not witness.known_at <= fact.fetched_at <= as_of
        ):
            raise ValueError("Market storage clock differs from its row or witness cutoff")


@dataclass(frozen=True, slots=True)
class MarketDateFact:
    """A native reference with its original V3 and verified issuer qualification."""

    reference: PublicationFactReference
    witness: FinancialNextSessionSourceTimeWitnessV3
    stored: MarketStoredFact
    unit: str
    issuer_sha256: str
    observation: NativeFinancialMetricObservation
    entry: FinancialNumericCatalogEntry
    context: tuple[tuple[str, str | bool | int | Decimal], ...]
    issuer_value: Decimal

    def _verify_qualification(self, as_of: datetime) -> None:
        if (
            type(self.entry) is not FinancialNumericCatalogEntry
            or type(self.observation) is not NativeFinancialMetricObservation
        ):
            raise ValueError("A complete numeric catalog and observation are required")
        self.entry.__post_init__()
        self.observation.__post_init__()
        q = self.entry.qualification
        source = self.observation
        contract = source.contract
        row = self.witness.financial_row
        if (
            q.contract != contract
            or self.issuer_sha256 not in q.source_applicability.split()
            or contract.canonical_unit != self.unit
            or contract.metric_code != row.metric_code
            or contract.dataset_key != row.artifact_reference.evidence.request_scope.dataset_key
            or contract.provider != self.reference.source
            or source.native_row_id != row.native_row_id
            or source.body_sha256 != self.reference.raw_payload_hash
            or type(self.issuer_value) is not Decimal
            or not self.issuer_value.is_finite()
            or Decimal(source.canonical_value) != self.issuer_value
            or len(dict(self.context)) != len(self.context)
            or len(self.entry.owner_events) != 1
        ):
            raise ValueError("Numeric source, qualification, or exact issuer amount differs")
        if (
            resolve_financial_numeric_source_qualification(
                (self.entry,),
                contract_identity=source.contract_identity,
                endpoint=q.endpoint,
                source_response_completed_at=row.artifact_reference.evidence.response_completed_at,
                source_context=dict(self.context),
                known_at=as_of,
            )
            != q
        ):
            raise ValueError("Market numeric source is outside its applied qualification")

    def numeric_seal(self) -> list[object]:
        """Include the exact value, source context, catalog row and its persisted apply identity."""
        (event,) = self.entry.owner_events
        return [
            self.observation.content_hash,
            self.entry.qualification.content_hash,
            str(self.entry.entry_id),
            self.entry.recorded_at.isoformat(),
            self.entry.capture_recorded_at.isoformat(),
            str(event.event_id),
            event.actor_id,
            event.event_at.isoformat(),
            event.recorded_at.isoformat(),
            str(self.issuer_value),
            sorted((k, type(v).__name__, str(v)) for k, v in self.context),
        ]

    def verify(self, filing: MarketFiling, writer: UUID, unit: str, as_of: datetime) -> None:
        """Check all date, period, provenance and clock joins before constructing members."""
        ref = self.reference
        witness = self.witness
        if (
            type(ref) is not PublicationFactReference
            or type(witness) is not FinancialNextSessionSourceTimeWitnessV3
            or not witness.is_temporally_available_at(as_of)
        ):
            raise ValueError("Unusable market witness")
        row = witness.financial_row
        raw = row.artifact_reference.evidence
        key = f"{filing.asset_code}:{filing.period_end}:{filing.period_type.value}:{row.metric_code}:{ref.source}"
        if (
            type(self.stored) is not MarketStoredFact
            or self.unit != unit
            or self.issuer_sha256 != filing.document_sha256
            or row.asset_code != filing.asset_code
            or row.period_end != filing.period_end
            or row.period_type is not filing.period_type
            or row.notice_date != filing.notice_date
            or witness.availability.calendar.exchange != filing.exchange
            or ref.natural_key != key
            or ref.source != "akshare"
            or raw.request_scope.provider_name != ref.source
            or ref.fact_table != "data_center_financial_fact"
            or not re.fullmatch("[1-9][0-9]*", ref.fact_pk)
            or type(ref.revision_number) is not int
            or ref.revision_number != 1
            or ref.source_published_at is not None
            or ref.observed_at != witness.available_at
            or ref.available_at != witness.available_at
            or ref.quality_status != "accepted"
            or ref.source_record_id != row.native_row_id
            or ref.raw_payload_hash != raw.body_sha256
            or ref.raw_payload_scope != raw.body_scope.value
            or not _SHA.fullmatch(ref.fact_content_hash)
        ):
            raise ValueError("Market date fact differs from the verified native row")
        self._verify_qualification(as_of)
        self.stored.verify(ref, witness, self.observation, writer, as_of)


@dataclass(frozen=True, slots=True)
class MarketDateContract:
    """Validate a full discovery scope against independent evidence, without activation."""

    policy: PublicationPolicy
    references: tuple[PublicationFactReference, ...]
    evidence_sha256: str

    @classmethod
    def verify(
        cls,
        *,
        scope: FinancialScopeDiscoveryCandidate,
        active_codes: tuple[str, ...],
        active_policy: PublicationPolicy,
        matrix: NumericTolerancePolicyV2,
        run_id: UUID,
        as_of: datetime,
        filings: tuple[MarketFiling, ...],
        facts: tuple[MarketDateFact, ...],
        calendars: tuple[MarketCalendar, ...],
        resolution_calendars: tuple[MarketCalendar, ...] = (),
    ) -> MarketDateContract:
        """Recheck the entire active asset by governed metric matrix under a pinned baseline."""
        if (
            type(active_policy) is not PublicationPolicy
            or active_policy.content_hash != REVIEWED_POLICY_SHA256
        ):
            raise ValueError("Market notice scope or baseline drift")
        refs, evidence_sha256 = cls.verify_inputs(
            scope=scope,
            active_codes=active_codes,
            active_policy=active_policy,
            matrix=matrix,
            run_id=run_id,
            as_of=as_of,
            filings=filings,
            facts=facts,
            calendars=calendars,
            resolution_calendars=resolution_calendars,
        )
        policy = replace(
            active_policy,
            policy_version=MARKET_DATE_REHEARSAL_VERSION,
            allow_partial=False,
            conflict_action="block",
            required_evidence=tuple(
                k for k in active_policy.required_evidence if k != "published_at"
            ),
        )
        return cls(policy, refs, evidence_sha256)

    @staticmethod
    def verify_inputs(
        *,
        scope: FinancialScopeDiscoveryCandidate,
        active_codes: tuple[str, ...],
        active_policy: PublicationPolicy,
        matrix: NumericTolerancePolicyV2,
        run_id: UUID,
        as_of: datetime,
        filings: tuple[MarketFiling, ...],
        facts: tuple[MarketDateFact, ...],
        calendars: tuple[MarketCalendar, ...],
        resolution_calendars: tuple[MarketCalendar, ...] = (),
    ) -> tuple[tuple[PublicationFactReference, ...], str]:
        """Verify the original evidence only. This never issues a policy or a publication."""
        if (
            type(active_policy) is not PublicationPolicy
            or type(scope) is not FinancialScopeDiscoveryCandidate
            or type(run_id) is not UUID
            or type(matrix) is not NumericTolerancePolicyV2
            or matrix.dataset_key != active_policy.dataset.value
            or scope.asset_codes != active_codes
            or as_of.utcoffset() != timedelta(0)
            or scope.generated_at > as_of
            or len(filings) != len(active_codes)
            or len(facts) != len(active_codes) * len(matrix.fields)
        ):
            raise ValueError("Market notice scope or baseline drift")
        scope.__post_init__()
        by_asset = {f.asset_code: f for f in filings}
        if (
            set(by_asset) != set(active_codes)
            or len({(f.exchange, f.announcement_id) for f in filings}) != len(filings)
            or len({f.document_sha256 for f in filings}) != len(filings)
        ):
            raise ValueError("Incomplete or repeated issuer filing")
        by_exchange = {c.record.seal.exchange: c for c in calendars}
        if len(calendars) != len(by_exchange) or set(by_exchange) != {f.exchange for f in filings}:
            raise ValueError("Missing or repeated market calendar")
        for calendar in calendars:
            validate_current_calendar_publication(calendar.record, calendar.pointer, as_of=as_of)
        originals = {c.record.publication_id: c for c in resolution_calendars}
        current_ids = {c.record.publication_id for c in calendars}
        required = {f.witness.availability.calendar.publication_id for f in facts} - current_ids
        if (
            len(current_ids) != len(calendars)
            or len(originals) != len(resolution_calendars)
            or originals.keys() != required
        ):
            raise ValueError("Missing, repeated or unrelated market resolution calendars")
        captures: set[str] = set()
        audits: set[int] = set()
        for item in scope.items:
            item.__post_init__()
            if max(
                item.response_completed_at
            ) > scope.generated_at or item.available_at != latest_source_time(
                item.announcement_date
            ):
                raise ValueError("Discovery clocks differ from their source")
            captures.update((item.financial_capture_id, item.source_time_capture_id))
            audits.update((item.financial_raw_audit_id, item.source_time_raw_audit_id))
            by_asset[item.asset_code].validate(item, as_of)
        listings = tuple(f.szse_listing for f in filings if f.szse_listing is not None)
        if len({UUID(row.listing_id) for row in listings}) != len(listings) or len(
            {UUID(row.source_document_id) for row in listings}
        ) != len(listings):
            raise ValueError("Incomplete or repeated SZSE listing or PDF identity")
        if len(captures) != 2 * len(active_codes) or len(audits) != len(captures):
            raise ValueError("Repeated discovery evidence")
        ordered = sorted(facts, key=lambda fact: fact.reference.natural_key)
        refs = tuple(f.reference for f in ordered)
        matrix.validate_member_coverage(tuple((ref.natural_key, ref.source) for ref in refs))
        if len({ref.fact_pk for ref in refs}) != len(refs) or {
            ref.natural_key.split(":")[0] for ref in refs
        } != set(active_codes):
            raise ValueError("Market facts differ from active coverage")
        if len({f.entry.entry_id for f in facts}) != len(facts) or len(
            {ev.event_id for f in facts for ev in f.entry.owner_events}
        ) != len(facts):
            raise ValueError("Repeated or missing market catalog entry or approval event")
        units = {field.field_name: field.unit for field in matrix.fields}
        digest = hashlib.sha256()
        for exchange, calendar in sorted(by_exchange.items()):
            pointer = calendar.pointer
            digest.update(
                json.dumps(
                    [
                        exchange,
                        pointer.pointer_id,
                        pointer.publication_id,
                        pointer.activation_id,
                        pointer.publication_hash,
                        calendar.record.published_at.isoformat(),
                    ],
                    separators=(",", ":"),
                ).encode()
            )
        seen: dict[UUID, str] = {}
        checked: set[FinancialNextSessionAvailabilityReference] = set()
        for fact in ordered:
            ref = fact.reference
            asset, _, _, metric, _ = ref.natural_key.split(":")
            filing = by_asset[asset]
            fact.verify(filing, run_id, units[metric], as_of)
            completed = fact.witness.financial_row.artifact_reference.evidence.response_completed_at
            if completed < scope.generated_at:
                raise ValueError("Native response completed before the frozen discovery scope")
            capture = fact.witness.financial_row.artifact_reference.capture_id
            if str(capture) in captures or seen.setdefault(capture, asset) != asset:
                raise ValueError("Native writer reused discovery or foreign capture")
            availability = fact.witness.availability
            if availability not in checked:
                calendar = by_exchange[filing.exchange]
                original = originals.get(availability.calendar.publication_id, calendar)
                calendar.verify_resolution(original, availability, as_of)
                checked.add(availability)
            digest.update(
                json.dumps(
                    [
                        ref.natural_key,
                        ref.fact_pk,
                        ref.fact_content_hash,
                        completed.isoformat(),
                        fact.stored.fact.fetched_at.isoformat(),
                        filing.exchange,
                        filing.announcement_id,
                        filing.szse_listing.to_manifest_payload() if filing.szse_listing else None,
                        filing.listing_sha256,
                        filing.document_sha256,
                        filing.known_at.isoformat(),
                        fact.numeric_seal(),
                        fact.witness.to_dict()["witness_sha256"],
                    ],
                    separators=(",", ":"),
                ).encode()
            )
        return refs, digest.hexdigest()
