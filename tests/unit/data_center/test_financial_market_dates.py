"""Whole-market notice precision rehearsal, independent of batch approvals."""

import json
from dataclasses import asdict, fields, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from hashlib import sha256
from uuid import UUID, uuid4

import pytest

from apps.data_center.application.financial_capacity_models import (
    NativeFinancialCapacityEvidence,
    NativeFinancialEndpointEvidence,
)
from apps.data_center.application.financial_market_date_rehearsal import (
    MarketDateBackend,
    MarketDateRead,
    MarketNativePair,
    rehearse_market_dates,
    verify_market_date_readback,
)
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.control_plane import PublicationFactReference, PublicationState
from apps.data_center.domain.entities import FinancialFact
from apps.data_center.domain.financial_e1_execution_plan import (
    FinancialE1OfficialSourceProfilePin,
    FinancialE1PinnedExecutionPlan,
)
from apps.data_center.domain.financial_market_dates import (
    MarketCalendar,
    MarketDateFact,
    MarketFiling,
    MarketStoredFact,
)
from apps.data_center.domain.financial_next_session_availability import (
    resolve_financial_next_session_availability,
)
from apps.data_center.domain.financial_next_session_witness import (
    FinancialNextSessionAvailabilityReference,
    FinancialNextSessionSourceTimeWitnessV3,
)
from apps.data_center.domain.financial_numeric_evidence import NativeFinancialMetricObservation
from apps.data_center.domain.financial_scope_discovery import (
    FinancialScopeDiscoveryAsset,
    FinancialScopeDiscoveryAuthorization,
    FinancialScopeDiscoveryBinding,
    latest_source_time,
    make_candidate,
)
from apps.data_center.domain.financial_source_evidence import (
    FinancialFactDecisionEvidence,
    FinancialFactSourceEvidence,
)
from apps.data_center.domain.numeric_tolerance import (
    NumericToleranceFieldV2,
    NumericTolerancePolicyV2,
)
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from apps.data_center.domain.publication_snapshot_policy import validate_publication_snapshot_policy
from apps.data_center.domain.security_disclosure_event import SecurityDisclosureListingEntry
from apps.data_center.infrastructure.financial_e1_execution_plan_file import (
    load_pinned_financial_e1_plan,
)
from apps.data_center.infrastructure.financial_e1_recovery_binding import forecast_digest
from apps.data_center.infrastructure.financial_fact_hydration import market_stored_fact_from_model
from apps.data_center.infrastructure.financial_fact_write_guard import _model_from_fact
from apps.data_center.infrastructure.financial_response_body_store import _location_for
from tests.unit.data_center.test_financial_e1_discovery_replay import _plan
from tests.unit.data_center.test_financial_next_session_availability import _calendar, _opening_rule
from tests.unit.data_center.test_financial_next_session_witness import (
    KNOWN_AT,
    PERIOD_END,
    _witness,
)
from tests.unit.data_center.test_financial_numeric_catalog_adapter import _entry
from tests.unit.data_center.test_financial_numeric_source_qualification import (
    _contract,
    _qualification,
)
from tests.unit.data_center.test_financial_scope_capacity_import import _binding

NOTICE = date(2026, 11, 6)
MONDAY = date(2026, 11, 9)
ACTIVE = PublicationPolicy(
    DatasetKey("equity.financial.fact", "1.0", "1.0"),
    1.0,
    True,
    "quarantine",
    (
        "source",
        "observed_at",
        "available_at",
        "fetched_at",
        "payload_hash",
        "fact_content_hash",
        "source_record_id",
        "published_at",
        "raw_payload_hash",
        "raw_payload_scope",
    ),
    3650,
    "3",
)


def _digest(text):
    return sha256(text.encode()).hexdigest()


def _plan_bytes(plan, account, profile):
    return json.dumps(
        {
            "schema": "financial-e1-execution-plan.v3",
            "simulated_account_id": account,
            "provider_id": plan.provider_id,
            "provider_name": plan.provider_name,
            "dataset_key": plan.main_request.dataset_key,
            "asset_code": plan.asset_code,
            "period_end": plan.period_end.isoformat(),
            "exchange": plan.exchange,
            "calendar_dataset_key": plan.calendar_dataset_key,
            "main_endpoint": plan.main_request.endpoint,
            "balance_endpoint": plan.balance_request.endpoint,
            "qualification_identities": plan.qualification_identities,
            "official_source_profile_pin": asdict(profile),
        },
        sort_keys=True,
    ).encode()


def _stored_fact(witness, observation, reference):
    row = witness.financial_row
    return FinancialFact(
        asset_code=row.asset_code,
        period_end=row.period_end,
        period_type=row.period_type,
        metric_code=row.metric_code,
        value=Decimal(observation.canonical_value),
        unit=observation.contract.canonical_unit,
        source=reference.source,
        report_date=row.notice_date,
        available_at=witness.available_at,
        fetched_at=reference.fetched_at,
        source_evidence=FinancialFactSourceEvidence(
            None, row.native_row_id, row.artifact_reference.body_sha256
        ),
        decision_evidence=FinancialFactDecisionEvidence(
            row.artifact_reference,
            row.asset_code,
            row.period_end,
            row.native_row_id,
            source_time_witness_v3=witness,
        ),
        numeric_schema="native-decimal-v2",
        numeric_evidence=observation,
    )


class _SyntheticReader:
    """Model one isolated connection. Only the PostgreSQL suite reopens persisted rows."""

    def __init__(self, pid=1):
        self.backend = MarketDateBackend(pid, "fixture", 25, "test", "test")
        self.calls = []

    def reopen(self, read):
        self.calls.append((read.run_id, read.as_of, len(read.facts)))
        return self.backend


def _read(
    codes=("000001.SZ", "000002.SZ"),
    metrics=(("net_profit", "元"), ("roe", "%")),
    *,
    frozen_at=KNOWN_AT - timedelta(seconds=90),
    repeated_seed=False,
    seed_offset=0,
    period_end=PERIOD_END,
    period_type=None,
    main_fields=1,
    opening_factory=_opening_rule,
    calendar_ttl=600,
):
    binding = replace(
        _binding(),
        environment="isolated",
        isolation_attestation_sha256="a" * 64,
        publication_policy_sha256=ACTIVE.content_hash,
        execution_identity_sha256="2" * 64,
    )
    discovery = FinancialScopeDiscoveryBinding(
        **{f.name: getattr(binding, f.name) for f in fields(FinancialScopeDiscoveryBinding)}
    )
    authority = FinancialScopeDiscoveryAuthorization.for_universe(
        binding=discovery,
        asset_codes=codes,
        approval_id="fixture-only",
        approved_by="fixture-owner",
        recorded_by="fixture-recorder",
        event_id="fixture-event",
        receipt_sha256="e" * 64,
        approved_at=KNOWN_AT - timedelta(days=1),
        expires_at=KNOWN_AT + timedelta(days=1),
        maximum_logical_requests=len(codes) * 2,
        maximum_rows_per_asset=200,
    )
    matrix = NumericTolerancePolicyV2(
        ACTIVE.dataset.value,
        "test.v2",
        "absolute_or_relative",
        tuple(NumericToleranceFieldV2(metric, unit, "0", "0") for metric, unit in metrics),
        "financial_metric_code_v1",
    )
    run = uuid4()
    items, filings, facts = [], [], []
    calendars = {}
    pairs = []
    template = _plan()
    for i, code in enumerate(codes, 1):
        exchange = {"SZ": "SZSE", "BJ": "BSE", "SH": "SSE"}[code[-2:]]
        if exchange not in calendars:
            record, pointer = _calendar(
                exchange=exchange,
                start=NOTICE,
                end=MONDAY,
                open_dates=(MONDAY,),
                ttl_seconds=calendar_ttl,
            )
            rule = opening_factory(exchange=exchange)
            resolved = resolve_financial_next_session_availability(
                source_date=NOTICE,
                known_at=KNOWN_AT,
                calendar_record=record,
                calendar_pointer=pointer,
                opening_rule=rule,
            )
            calendars[exchange] = (
                MarketCalendar(record, pointer),
                FinancialNextSessionAvailabilityReference.from_resolved_availability(resolved),
                _witness(exchange=exchange, opening_rule=rule, ttl_seconds=calendar_ttl),
            )
        _, availability, base = calendars[exchange]
        row = base.financial_row
        if period_type is not None:
            ref = row.artifact_reference
            scope = replace(ref.evidence.response_scope, period_ends=(period_end,))
            ref = replace(ref, evidence=replace(ref.evidence, response_scope=scope))
            row = replace(
                row, period_end=period_end, period_type=period_type, artifact_reference=ref
            )
        raw = row.artifact_reference
        evidence = raw.evidence
        fetched = evidence.response_completed_at
        items.append(
            FinancialScopeDiscoveryAsset(
                code,
                NOTICE,
                latest_source_time(NOTICE),
                (f"akshare:{code}:{period_end}:{NOTICE}",),
                f"seed-{i}",
                _digest("seed" + code),
                2 if repeated_seed else seed_offset + 2 * i,
                f"time-{i}",
                _digest("time" + code),
                seed_offset + 2 * i + 1,
                (fetched - timedelta(minutes=1), fetched - timedelta(minutes=1)),
            )
        )
        document_id = str(UUID(int=1000 + i))
        listing = (
            SecurityDisclosureListingEntry(
                listing_id=str(UUID(int=i)),
                announcement_id=i,
                title="三季度报告",
                published_on=NOTICE,
                raw_publish_time=f"{NOTICE} 00:00:00",
                source_document_id=document_id,
                source_url=f"https://disc.static.szse.cn/test/{document_id}.pdf",
            )
            if exchange == "SZSE"
            else None
        )
        filings.append(
            MarketFiling(
                code,
                period_end,
                row.period_type,
                exchange,
                NOTICE,
                str(i) if listing else "fixture-" + code,
                _digest("index" + code),
                _digest("pdf" + code),
                fetched,
                szse_listing=listing,
            )
        )
        main_id, balance_id = uuid4(), uuid4()
        original = replace(
            raw,
            capture_id=main_id,
            location=_location_for(main_id),
            evidence=replace(
                evidence,
                body_sha256=_digest(code),
                request_scope=replace(evidence.request_scope, asset_code=code),
                response_scope=replace(evidence.response_scope, asset_codes=(code,)),
            ),
        )
        second = replace(
            original,
            capture_id=balance_id,
            location=_location_for(balance_id),
            evidence=replace(original.evidence, body_sha256=_digest("balance" + code)),
        )
        identities = []
        for ordinal, (metric, unit) in enumerate(metrics):
            original = original if ordinal < main_fields else second
            endpoint = (
                template.main_request.endpoint
                if ordinal < main_fields
                else template.balance_request.endpoint
            )
            contract = _contract(
                provider="akshare",
                dataset_key=ACTIVE.dataset.value,
                metric_code=metric,
                source_field="field_" + metric,
                canonical_unit=unit,
            )
            q = _qualification(
                contract=contract,
                endpoint=endpoint,
                source_applicability="issuer " + filings[-1].document_sha256,
            )
            identities.append(q.identity)
            entry = _entry(q)
            entry_id = uuid4()
            entry = replace(
                entry,
                entry_id=entry_id,
                owner_events=(replace(entry.owner_events[0], entry_id=entry_id, event_id=uuid4()),),
            )
            observation = NativeFinancialMetricObservation.from_raw_value(
                contract=contract,
                raw_value="1.25",
                source_field=contract.source_field,
                body_sha256=original.body_sha256,
                native_row_id=row.native_row_id,
            )
            key = f"{code}:{period_end}:{row.period_type.value}:{metric}:akshare"
            native = replace(
                row,
                asset_code=code,
                artifact_reference=original,
                metric_code=metric,
                notice_date=NOTICE,
            )
            witness = FinancialNextSessionSourceTimeWitnessV3(
                financial_row=native, availability=availability, governance=base.governance
            )
            reference = PublicationFactReference(
                key,
                "akshare",
                native.native_row_id,
                "data_center_financial_fact",
                str(len(facts) + 1),
                witness.available_at,
                original.body_sha256,
                available_at=witness.available_at,
                fetched_at=KNOWN_AT + timedelta(seconds=1),
                raw_payload_scope=evidence.body_scope.value,
                fact_content_hash=_digest(key),
            )
            facts.append(
                MarketDateFact(
                    reference,
                    witness,
                    MarketStoredFact(
                        int(reference.fact_pk),
                        1,
                        run,
                        reference.fact_content_hash,
                        _stored_fact(witness, observation, reference),
                    ),
                    unit,
                    filings[-1].document_sha256,
                    observation,
                    entry,
                    (("CURRENCY_LABEL", "unit.context.sample"),),
                    Decimal("1.25"),
                )
            )

        def endpoint_evidence(artifact, audit):
            return NativeFinancialEndpointEvidence(
                str(artifact.capture_id), str(audit), artifact.body_sha256, artifact.body_size_bytes
            )

        request = {"request_asset_code": code, "request_period_end": period_end}
        plan = replace(
            template,
            provider_id=binding.provider_id,
            asset_code=code,
            period_end=period_end,
            exchange=exchange,
            calendar_dataset_key=availability.calendar.dataset_key,
            qualification_identities=tuple(identities),
            main_request=replace(template.main_request, **request),
            balance_request=replace(template.balance_request, **request),
        )
        profile = FinancialE1OfficialSourceProfilePin(
            "fixture", "v1", exchange, "exchange", _digest(exchange)
        )
        pin = sha256(_plan_bytes(plan, 17, profile)).hexdigest()
        pinned = FinancialE1PinnedExecutionPlan(17, plan, profile, pin)
        evidence_pair = NativeFinancialCapacityEvidence(
            code,
            NOTICE,
            endpoint_evidence(
                facts[-len(metrics)].witness.financial_row.artifact_reference,
                2 * i + 2 * len(codes),
            ),
            endpoint_evidence(second, 2 * i + 2 * len(codes) + 1),
            pin,
            forecast_digest(tuple(f.stored.fact for f in facts[-len(metrics) :])),
            (),
            len(metrics),
            1,
            i - 1,
        )
        pairs.append(MarketNativePair(pinned, evidence_pair))
    scope = make_candidate(
        binding=discovery,
        authorization=authority,
        asset_codes=codes,
        items=tuple(items),
        generated_at=frozen_at,
    )
    return MarketDateRead(
        binding,
        scope,
        codes,
        ACTIVE,
        matrix,
        run,
        KNOWN_AT + timedelta(seconds=2),
        tuple(filings),
        tuple(facts),
        tuple(c[0] for c in calendars.values()),
        tuple(pairs),
        _SyntheticReader(),
    )


@pytest.mark.parametrize(
    "observed",
    [
        datetime(2026, 11, 5, 15, 59, 59, 999999, tzinfo=UTC),
        KNOWN_AT + timedelta(days=1),
    ],
)
def test_issuer_review_outside_notice_day_and_cutoff_is_blocked(observed):
    read = _read()
    first, other = read.filings
    changed = replace(read, filings=(replace(first, known_at=observed), other))
    with pytest.raises(ValueError, match="issuer filing"):
        rehearse_market_dates(changed)
    assert not read.reader.calls


def test_issuer_review_uses_china_date_and_keeps_original_session_clock():
    read = _read()
    first, other = read.filings
    start = datetime(2026, 11, 5, 16, tzinfo=UTC)
    original = rehearse_market_dates(read)
    for cutoff in (start, read.as_of):
        observed = replace(read, filings=(replace(first, known_at=cutoff), other))
        expected = rehearse_market_dates(observed)
        assert expected.snapshot.publication.published_at is None
        assert expected.snapshot.members == original.snapshot.members
        assert expected.digest != original.digest
        assert all(m.source_published_at is None for m in expected.snapshot.members)
        with pytest.raises(ValueError, match="readback differs"):
            verify_market_date_readback(expected, replace(read, reader=_SyntheticReader(2)))


def test_issuer_review_requires_utc_for_both_observation_and_cutoff():
    read = _read()
    filing = read.filings[0]
    with pytest.raises(ValueError, match="review window"):
        replace(filing, known_at=filing.known_at.replace(tzinfo=None)).validate_review_window(
            read.as_of
        )
    with pytest.raises(ValueError, match="review window"):
        filing.validate_review_window(read.as_of.replace(tzinfo=None))


def test_market_date_readback_rejects_same_backend():
    read = _read()
    expected = rehearse_market_dates(read)
    with pytest.raises(ValueError, match="independent"):
        verify_market_date_readback(expected, read)
    assert read.reader.calls == [(read.run_id, read.as_of, len(read.facts))] * 2


def _renewed(read, *, open_dates=(MONDAY,), minutes=65):
    cutoff = KNOWN_AT + timedelta(minutes=minutes)
    record, pointer = _calendar(
        exchange="SZSE",
        start=NOTICE,
        end=MONDAY,
        open_dates=open_dates,
        first_seen_at=cutoff - timedelta(minutes=4),
        recorded_at=cutoff - timedelta(minutes=3),
        published_at=cutoff - timedelta(minutes=2),
    )
    record = replace(record, activation_id="renewed-calendar")
    pointer = replace(pointer, activation_id=record.activation_id)
    return replace(
        read,
        as_of=cutoff,
        calendars=(MarketCalendar(record, pointer),),
        resolution_calendars=read.calendars,
    )


def test_renewal_preserves_original_market_witness_and_seals_current_pointer():
    initial = _read()
    renewed = _renewed(initial)
    candidate = rehearse_market_dates(renewed)
    assert candidate.snapshot.members == rehearse_market_dates(initial).snapshot.members
    assert renewed.facts == initial.facts
    assert candidate.snapshot.publication.published_at is None
    renewed.reader.backend = replace(candidate.backend, pid=candidate.backend.pid + 1)
    verify_market_date_readback(candidate, renewed)
    other = _renewed(initial)
    with pytest.raises(ValueError, match="differs from the candidate"):
        verify_market_date_readback(candidate, other)


def test_market_renewal_requires_both_exact_calendars_and_unchanged_next_session():
    original = _read()
    read = _renewed(original)
    (old,) = original.calendars
    changed = replace(old, pointer=replace(old.pointer, pointer_id=str(uuid4())))
    for invalid in (
        replace(read, resolution_calendars=()),
        replace(read, resolution_calendars=(old, old)),
        replace(read, resolution_calendars=(changed,)),
        replace(read, resolution_calendars=(old, *read.calendars)),
        replace(read, as_of=read.calendars[0].record.window.valid_until),
        _renewed(original, open_dates=(NOTICE + timedelta(days=1), MONDAY)),
        _renewed(original, minutes=1),
    ):
        with pytest.raises(ValueError):
            rehearse_market_dates(invalid)


@pytest.mark.parametrize("field", ["database", "database_oid", "role", "session_role"])
def test_market_date_readback_rejects_identity_drift(field):
    read = _read()
    expected = rehearse_market_dates(read)
    new = _SyntheticReader(2)
    new.backend = replace(new.backend, **{field: 26 if field == "database_oid" else "other"})
    with pytest.raises(ValueError, match="independent"):
        verify_market_date_readback(expected, replace(read, reader=new))


def test_market_date_requires_verified_evidence_on_both_reads():
    read = _read()
    candidate = rehearse_market_dates(read)
    other = _SyntheticReader(2)
    other.backend = None
    missing = replace(read, reader=other)
    with pytest.raises(ValueError, match="evidence reader"):
        rehearse_market_dates(missing)
    with pytest.raises(ValueError, match="evidence reader"):
        verify_market_date_readback(candidate, missing)
    assert len(other.calls) == 2


def test_rejects_discovery_after_freeze_and_native_before_freeze():
    with pytest.raises(ValueError, match="Discovery clocks"):
        rehearse_market_dates(_read(frozen_at=KNOWN_AT - timedelta(minutes=3)))
    with pytest.raises(ValueError, match="before the frozen"):
        rehearse_market_dates(_read(frozen_at=KNOWN_AT - timedelta(seconds=10)))
    with pytest.raises(ValueError, match="Repeated discovery"):
        rehearse_market_dates(_read(repeated_seed=True))
    read = _read()
    with pytest.raises(ValueError, match="Incomplete market execution"):
        rehearse_market_dates(replace(read, pairs=read.pairs[:-1]))
    with pytest.raises(ValueError, match="Both native endpoint"):
        rehearse_market_dates(_read(metrics=(("net_profit", "元"),)))


def test_database_insert_clock_survives_without_changing_the_original_response():
    read = _read()
    first = read.facts[0]
    completed = first.witness.financial_row.artifact_reference.evidence.response_completed_at
    stored = first.reference.fetched_at
    assert read.scope.generated_at < completed < first.witness.known_at < stored < read.as_of
    result = rehearse_market_dates(read)
    assert {m.fetched_at for m in result.snapshot.members} == {stored}
    assert all(m.source_published_at is None for m in result.snapshot.members)


def test_complete_market_notice_keeps_exact_clock_absent_and_blocks_generic_publication():
    read = _read()
    result = rehearse_market_dates(read)
    snapshot = result.snapshot
    assert snapshot.publication.state is PublicationState.CANDIDATE
    assert snapshot.publication.publication_key == "current"
    assert snapshot.publication.coverage.selected_count == 4
    assert snapshot.publication.published_at is None
    assert not snapshot.policy.allow_partial and snapshot.policy.conflict_action == "block"
    assert all(
        m.source_published_at is None and m.available_at.date() == MONDAY for m in snapshot.members
    )
    assert all(m.available_at > latest_source_time(NOTICE) for m in snapshot.members)
    with pytest.raises(ValueError, match="fetched_at is after publication"):
        validate_publication_evidence(ACTIVE, snapshot.members, published_at=KNOWN_AT)
    with pytest.raises(ValueError, match="missing required published_at"):
        validate_publication_evidence(ACTIVE, snapshot.members, published_at=read.as_of)
    with pytest.raises(ValueError, match="isolated"):
        validate_publication_snapshot_policy(
            snapshot.policy, snapshot.publication, members=snapshot.members
        )
    verify_market_date_readback(
        result, replace(read, facts=read.facts[::-1], reader=_SyntheticReader(2))
    )


@pytest.mark.parametrize("seconds", [-61, -1, 3])
def test_tampering_with_both_insert_clocks_cannot_move_the_witness_or_cutoff(seconds):
    read = _read()
    first = read.facts[0]
    when = KNOWN_AT + timedelta(seconds=seconds)
    changed = replace(
        first,
        reference=replace(first.reference, fetched_at=when),
        stored=replace(first.stored, fact=replace(first.stored.fact, fetched_at=when)),
    )
    with pytest.raises(ValueError, match="storage clock"):
        rehearse_market_dates(replace(read, facts=(changed, *read.facts[1:])))


def test_readback_detects_a_different_valid_insert_clock():
    read = _read()
    first = read.facts[0]
    when = KNOWN_AT + timedelta(milliseconds=500)
    changed = replace(
        first,
        reference=replace(first.reference, fetched_at=when),
        stored=replace(first.stored, fact=replace(first.stored.fact, fetched_at=when)),
    )
    reopened = replace(read, facts=(changed, *read.facts[1:]))
    expected = rehearse_market_dates(read)
    assert rehearse_market_dates(reopened).digest != expected.digest
    with pytest.raises(ValueError, match="readback"):
        verify_market_date_readback(expected, reopened)


def test_database_projection_binds_storage_identity_and_verified_values():
    read = _read()
    reopened = []
    for fact in read.facts:
        model = _model_from_fact(fact.stored.fact, ingested_run_id=read.run_id)
        with pytest.raises(ValueError, match="stored native"):
            market_stored_fact_from_model(model)
        model.pk = fact.stored.fact_pk
        model.fetched_at = fact.stored.fact.fetched_at
        stored = market_stored_fact_from_model(model)
        assert stored.fact == fact.stored.fact
        reopened.append(
            replace(
                fact,
                stored=stored,
                reference=replace(fact.reference, fact_content_hash=stored.content_hash),
            )
        )
    bound = replace(read, facts=tuple(reopened))
    assert len(rehearse_market_dates(bound).snapshot.members) == len(reopened)
    first = reopened[0]
    original = first.stored
    for altered in (
        replace(original, revision=2),
        replace(original, fact_pk=999),
        replace(original, writer=uuid4()),
        replace(original, content_hash="9" * 64),
        replace(original, fact=replace(original.fact, source_evidence=None)),
        replace(original, fact=replace(original.fact, decision_evidence=None)),
        replace(original, fact=replace(original.fact, report_date=MONDAY)),
        replace(original, fact=replace(original.fact, fetched_at=KNOWN_AT)),
        reopened[1].stored,
    ):
        with pytest.raises(ValueError):
            rehearse_market_dates(
                replace(bound, facts=(replace(first, stored=altered), *reopened[1:]))
            )


@pytest.mark.parametrize(
    "mutation",
    [
        lambda r: replace(r, binding=r.binding.for_environment("production")),
        lambda r: replace(r, binding=replace(r.binding, candidate_sha="b" * 40)),
        lambda r: replace(r, active_codes=r.active_codes[:-1]),
        lambda r: replace(r, active_policy=replace(ACTIVE, retention_days=1)),
        lambda r: replace(r, run_id=uuid4()),
        lambda r: replace(r, as_of=KNOWN_AT - timedelta(seconds=1)),
        lambda r: replace(r, as_of=KNOWN_AT + timedelta(days=1)),
        lambda r: replace(r, facts=r.facts[:-1]),
        lambda r: replace(r, facts=r.facts[:-1] + r.facts[:1]),
        lambda r: replace(r, calendars=()),
        lambda r: replace(
            r,
            calendars=(
                replace(
                    r.calendars[0], pointer=replace(r.calendars[0].pointer, pointer_id=str(uuid4()))
                ),
            ),
        ),
        lambda r: replace(r, filings=r.filings[:1] * 2),
        lambda r: replace(
            r,
            filings=(replace(r.filings[0], notice_date=NOTICE + timedelta(days=2)), *r.filings[1:]),
        ),
        lambda r: replace(r, filings=(replace(r.filings[0], exchange="SSE"), *r.filings[1:])),
        lambda r: replace(
            r, filings=(replace(r.filings[0], document_sha256="5" * 64), *r.filings[1:])
        ),
        lambda r: replace(r, facts=(replace(r.facts[0], unit="%"), *r.facts[1:])),
    ],
)
def test_scope_clock_issuer_and_writer_drift_block(mutation):
    with pytest.raises(ValueError):
        rehearse_market_dates(mutation(_read()))


@pytest.mark.parametrize(
    "changes",
    [
        {"fact_pk": "2"},
        {"fact_table": "other"},
        {"available_at": latest_source_time(NOTICE)},
        {"source_published_at": latest_source_time(NOTICE)},
        {"raw_payload_hash": "9" * 64},
        {"raw_payload_scope": "batch_response_body"},
        {"fetched_at": KNOWN_AT},
        {"source_record_id": "changed"},
        {"observed_at": KNOWN_AT},
        {"revision_number": 2},
        {"fact_content_hash": ""},
        {"quality_status": "quarantined"},
    ],
)
def test_only_exact_native_facts(changes):
    r = _read()
    first = r.facts[0]
    with pytest.raises(ValueError):
        rehearse_market_dates(
            replace(
                r,
                facts=(replace(first, reference=replace(first.reference, **changes)), *r.facts[1:]),
            )
        )


def test_each_exchange_requires_its_own_calendar_and_filing():
    read = _read(("000001.SZ", "600001.SH", "920001.BJ"))
    assert len(rehearse_market_dates(read).snapshot.members) == 6
    with pytest.raises(ValueError):
        rehearse_market_dates(replace(read, calendars=read.calendars[:-1]))


def test_readback_reseals_both_member_content_and_independent_evidence():
    r = _read()
    result = rehearse_market_dates(r)
    changed = replace(r.filings[0], listing_sha256="0" * 64)
    with pytest.raises(ValueError):
        verify_market_date_readback(result, replace(r, filings=(changed, *r.filings[1:])))
    first = r.facts[0]
    changed_fact = replace(first, reference=replace(first.reference, fact_content_hash="1" * 64))
    with pytest.raises(ValueError):
        verify_market_date_readback(result, replace(r, facts=(changed_fact, *r.facts[1:])))
    with pytest.raises(ValueError):
        verify_market_date_readback(replace(result, digest="0" * 64), r)


def test_rejects_source_substitution_revocation_value_and_audit_conflicts():
    read = _read()
    fact = read.facts[0]
    pair = read.pairs[0]
    other = read.pairs[1]
    for candidate in (
        replace(
            fact, entry=_entry(fact.entry.qualification, revoke_at=KNOWN_AT - timedelta(minutes=1))
        ),
        replace(fact, issuer_value=Decimal("1.24")),
        replace(fact, context=()),
        replace(fact, entry=read.facts[1].entry),
    ):
        with pytest.raises(ValueError):
            rehearse_market_dates(replace(read, facts=(candidate, *read.facts[1:])))
    original = pair.evidence
    for corrupt in (
        replace(
            original,
            balance=replace(original.balance, raw_audit_id=other.evidence.main.raw_audit_id),
        ),
        replace(original, main=original.balance, balance=original.main),
        replace(original, main=replace(original.main, body_sha256="3" * 64)),
        replace(original, announcement_date=NOTICE + timedelta(days=2)),
        replace(original, manifest_ordinal=1),
        replace(original, missing_metrics=("roe",)),
    ):
        with pytest.raises(ValueError):
            rehearse_market_dates(replace(read, pairs=(replace(pair, evidence=corrupt), other)))


@pytest.mark.parametrize("key", ["plan_sha256", "forecast_sha256"])
def test_rejects_another_issuers_ledger_digest_before_a_candidate_exists(key):
    read = _read()
    first, other = read.pairs
    foreign = getattr(other.evidence, key)
    assert foreign != getattr(first.evidence, key)
    altered = replace(first, evidence=replace(first.evidence, **{key: foreign}))
    with pytest.raises(ValueError, match="plan|forecast"):
        rehearse_market_dates(replace(read, pairs=(altered, other)))


def test_reopen_pinned_plans_and_verify_forecast_against_the_native_writer(tmp_path):
    read = _read()
    expected = rehearse_market_dates(read)
    pairs = []
    for pair in read.pairs:
        pin = pair.plan
        path = tmp_path / (pair.evidence.asset_code + ".json")
        body = _plan_bytes(
            pin.discovery_plan, pin.simulated_account_id, pin.official_source_profile_pin
        )
        path.write_bytes(body)
        reopened = load_pinned_financial_e1_plan(path, expected_sha256=pin.plan_file_sha256)
        assert reopened == pin
        pairs.append(MarketNativePair(reopened, pair.evidence))
        path.write_bytes(body + b" ")
        with pytest.raises(ValueError, match="external SHA-256"):
            load_pinned_financial_e1_plan(path, expected_sha256=pin.plan_file_sha256)
    verify_market_date_readback(
        expected, replace(read, pairs=tuple(reversed(pairs)), reader=_SyntheticReader(2))
    )


def test_plan_account_and_profile_must_survive_independent_readback():
    read = _read()
    expected = rehearse_market_dates(read)
    first, other = read.pairs
    pin = first.plan
    with pytest.raises(ValueError, match="account"):
        rehearse_market_dates(
            replace(read, pairs=(replace(first, plan=replace(pin, simulated_account_id=7)), other))
        )
    profile = replace(pin.official_source_profile_pin, profile_version="v2")
    changed = replace(first, plan=replace(pin, official_source_profile_pin=profile))
    with pytest.raises(ValueError):
        verify_market_date_readback(expected, replace(read, pairs=(changed, other)))


def test_changing_both_issuer_and_numeric_amounts_cannot_preserve_the_ledger():
    read = _read()
    first = read.facts[0]
    old = first.observation
    new = NativeFinancialMetricObservation.from_raw_value(
        contract=old.contract,
        raw_value="1.250000000000001",
        source_field=old.source_field,
        body_sha256=old.body_sha256,
        native_row_id=old.native_row_id,
    )
    revised = replace(first.stored, fact=_stored_fact(first.witness, new, first.reference))
    altered = replace(
        first, stored=revised, observation=new, issuer_value=Decimal(new.canonical_value)
    )
    with pytest.raises(ValueError, match="forecast"):
        rehearse_market_dates(replace(read, facts=(altered, *read.facts[1:])))


def test_rejects_a_repeated_execution_pin_even_if_the_ledger_repeats_it():
    read = _read()
    first, other = read.pairs
    digest = first.plan.plan_file_sha256
    changed = replace(
        other,
        plan=replace(other.plan, plan_file_sha256=digest),
        evidence=replace(other.evidence, plan_sha256=digest),
    )
    with pytest.raises(ValueError, match="repeated execution plan"):
        rehearse_market_dates(replace(read, pairs=(first, changed)))


def test_only_one_endpoint_changes_notice_even_when_both_amounts_match():
    read = _read()
    fact = read.facts[1]
    original = fact.witness
    c = read.calendars[0]
    different = NOTICE + timedelta(days=2)
    available = resolve_financial_next_session_availability(
        source_date=different,
        known_at=KNOWN_AT,
        calendar_record=c.record,
        calendar_pointer=c.pointer,
        opening_rule=original.availability.opening_rule,
    )
    assert available.available_at == original.available_at
    changed = FinancialNextSessionSourceTimeWitnessV3.from_resolved_availability(
        financial_row=replace(original.financial_row, notice_date=different),
        availability=available,
        governance=original.governance,
    )
    with pytest.raises(ValueError, match="native row"):
        rehearse_market_dates(
            replace(read, facts=(read.facts[0], replace(fact, witness=changed), *read.facts[2:]))
        )


@pytest.mark.parametrize(
    "bad",
    ["ec40d2d3-0cce-41ff-9f30-5d919e1c8e27", "0", "01", "1.0", "１２３", "123456789", 1, None],
)
def test_market_szse_announcement_must_match_the_official_listing(bad):
    """An attachment UUID or a different positive number cannot stand in for annId."""
    read = _read()
    first, other = read.filings
    with pytest.raises(ValueError, match="issuer listing"):
        rehearse_market_dates(replace(read, filings=(replace(first, announcement_id=bad), other)))
    assert not read.reader.calls


def test_szse_listing_binding_cannot_be_missing_reassigned_or_redated():
    read = _read(("000001.SZ", "600001.SH"))
    first, other = read.filings
    entry = first.szse_listing
    moved = replace(
        entry,
        published_on=NOTICE + timedelta(days=1),
        raw_publish_time=f"{NOTICE + timedelta(days=1)} 00:00:00",
    )
    for pair in (
        (replace(first, szse_listing=None), other),
        (replace(first, szse_listing=moved), other),
        (first, replace(other, szse_listing=entry)),
    ):
        with pytest.raises(ValueError, match="issuer listing"):
            rehearse_market_dates(replace(read, filings=pair))
    assert not read.reader.calls


def test_market_readback_seals_original_szse_row():
    read = _read()
    original = rehearse_market_dates(read)
    first, other = read.filings
    entry = first.szse_listing
    doc = str(uuid4())
    for changed in (
        replace(entry, listing_id=str(uuid4())),
        replace(entry, source_document_id=doc, source_url=f"https://disc.static.szse.cn/{doc}.pdf"),
        replace(entry, raw_publish_time=f"{NOTICE} 01:00:00"),
    ):
        reopened = replace(read, filings=(replace(first, szse_listing=changed), other))
        with pytest.raises(ValueError, match="readback differs"):
            verify_market_date_readback(original, reopened)


@pytest.mark.parametrize(
    ("field", "case_variant"),
    [("listing_id", False), ("listing_id", True), ("source_document_id", False)],
)
def test_market_rejects_reused_szse_identity_before_backend_read(field, case_variant):
    """Distinct annIds and amounts cannot legitimize a shared listing or PDF UUID."""
    read = _read()
    first, second = read.filings
    identity = "ec40d2d3-0cce-41ff-9f30-5d919e1c8e27"

    def altered(filing, value):
        changes = {field: value}
        if field == "source_document_id":
            changes["source_url"] = f"https://disc.static.szse.cn/{value}.pdf"
        return replace(filing, szse_listing=replace(filing.szse_listing, **changes))

    pair = (
        altered(first, identity),
        altered(second, identity.upper() if case_variant else identity),
    )
    with pytest.raises(ValueError, match="repeated SZSE"):
        rehearse_market_dates(replace(read, filings=pair))
    assert not read.reader.calls
