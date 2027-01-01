"""Offline checks only. No submitted approvals or synthetic production authorizations."""

from dataclasses import replace
from uuid import UUID, uuid5

import pytest

from apps.data_center.application.personal_research_financial import validate_q3_history
from apps.data_center.application.personal_research_nav_ledger import replay_nav_ledger
from apps.data_center.application.research_financial_settlement import (
    financial_debits,
    require_native_policy,
    require_unused_q3,
)
from core.exceptions import DataValidationError
from tests.unit.data_center.test_personal_research_nav_ledger import BOOK, FIRST, batch
from tests.unit.data_center.test_research_financial_publication import (
    _scope,
    financial_scope_and_read,
)


def test_exact_keys_from_verified_research_inputs_without_policy_override():
    s, read = financial_scope_and_read()
    with pytest.raises(ValueError, match="published_at"):
        require_native_policy(read.binding, read.active_policy)
    items = financial_debits(s, read)
    assert len(items) == len({x.charge for x in items}) == 140
    assert len({x.fact_pk for x in items}) == 140
    assert all(
        x.charge.period == s.book.q3_period and x.charge.unit == s.book.q3_unit for x in items
    )
    assert len({x.raw_audit_id for x in items}) == 28
    assert financial_debits(s, replace(read, facts=read.facts[::-1])) == items
    with pytest.raises(ValueError):
        financial_debits(s, replace(read, facts=read.facts[:-1]))
    f, g, *rest = read.facts
    with pytest.raises(ValueError):
        financial_debits(
            s,
            replace(
                read,
                facts=(replace(f, stored=replace(f.stored, fact_pk=g.stored.fact_pk)), g, *rest),
            ),
        )


def test_after_q_t_n_preserves_each_prefix_and_does_not_refund_q3():
    q = batch("quote", 24)
    daily = batch("daily_bar", 24)
    t = replace(
        daily,
        operation_id=str(UUID(int=701)),
        receipt_id="receipt-t",
        audit_id="audit-t",
        charges=daily.charges + batch("valuation", 14).charges,
    )
    n = replace(
        FIRST, meter=replace(FIRST.meter, quote_count=24, daily_bar_count=24, valuation_count=14)
    )
    history = (q, t, n)
    prior = require_unused_q3(_scope(), history)
    f = replace(
        batch("q3", 140),
        operation_id=str(UUID(int=702)),
        receipt_id="receipt-f",
        audit_id="audit-f",
    )
    final = validate_q3_history(_scope(), f, (*history, f))
    for i in range(4):
        assert final.rows[:i] == replay_nav_ledger(BOOK, history[:i]).rows
    assert final.head == prior.head and final.charged == prior.charged and len(final.rows) == 4
    with pytest.raises(ValueError):
        require_unused_q3(_scope(), (*history, f))
    with pytest.raises(ValueError):
        require_unused_q3(_scope(), (*history, replace(f, charges=f.charges[:1])))


def test_invalid_or_missing_operation_stops_before_any_account_or_db_action():
    from apps.data_center.infrastructure.research_financial_import import ingest_research_financial

    with pytest.raises(ValueError):
        ingest_research_financial(operation_id="", authority=None, capture_fence=None)


@pytest.mark.parametrize("stage", ["claim", "forecast"])
def test_preparation_requires_a_real_operation_before_access(stage):
    from apps.data_center.infrastructure import research_financial_import as imp

    with pytest.raises(ValueError, match="independent PostgreSQL"):
        kwargs = {"operation_id": "", "authority": None, "capture_fence": None}
        if stage == "claim":
            imp.claim_research_financial(index_path=None, **kwargs)
        else:
            imp.forecast_research_financial(**kwargs)


def test_q3_claim_all_members_before_any_forecast_and_no_second_run(monkeypatch):
    from apps.data_center.infrastructure import financial_native_batch_progress as progress
    from apps.data_center.infrastructure import research_financial_claim as c

    scope, read = financial_scope_and_read(continuous=True)
    run = c.new_research_run(read.run_id, "8" * 64, read.binding, read.as_of)
    batches = {}

    class Memory:
        def get_by_idempotency_key(self, key):
            return batches.get(key)

        def save(self, batch):
            batches[batch.idempotency_key] = batch
            return batch

    monkeypatch.setattr(progress, "SyncBatchRepository", Memory)
    c.reserve_issuers(run, scope.period_end)
    assert run.requested == len(batches) == 14 and not run.succeeded
    assert sum(b.requested for b in batches.values()) == 140
    for i, b in enumerate(batches.values()):
        assert b.batch_id == str(uuid5(read.run_id, f"financial-native:{i}"))
        assert b.state.value == "running" and b.window_start == b.window_end == scope.period_end
    with pytest.raises(DataValidationError, match="already been claimed"):
        c.reserve_issuers(run, scope.period_end)
    assert len(batches) == 14


def test_verified_forecasts_use_exact_14_issuer_ordinals_before_run_progress(monkeypatch):
    from apps.data_center.infrastructure import financial_native_batch_progress as progress
    from apps.data_center.infrastructure import research_financial_claim as c

    scope, read = financial_scope_and_read(continuous=True)
    cursors = []

    class Memory:
        def save(self, checkpoint):
            cursors.append(checkpoint)
            return checkpoint

    monkeypatch.setattr(progress, "SyncCheckpointRepository", Memory)
    run = c.new_research_run(read.run_id, "8" * 64, read.binding, read.as_of)
    for ordinal, pair in enumerate(read.pairs):
        item = pair.evidence
        proposed = tuple(
            x.stored.fact for x in read.facts if x.stored.fact.asset_code == item.asset_code
        )
        forecast = c.slice_forecast(
            run, ordinal, pair.plan.discovery_plan, item.announcement_date, scope.metrics, proposed
        )
        assert forecast.facts_sha256 == item.forecast_sha256
        forecast.record(selected_count=len(proposed))
        cursor = cursors[-1]
        assert cursor.processed == 10 and cursor.cursor_value == forecast.facts_sha256
        assert cursor.checkpoint_id == str(
            uuid5(uuid5(read.run_id, f"financial-native:{ordinal}"), "prewrite-forecast")
        )
        with pytest.raises(ValueError):
            c.slice_forecast(
                run,
                ordinal,
                pair.plan.discovery_plan,
                item.announcement_date,
                scope.metrics,
                proposed[:-1],
            )
    assert len(cursors) == 14 and not run.succeeded and not run.stored


@pytest.mark.parametrize("matches", [0, 2])
def test_ambiguous_or_missing_attempt_stops_before_any_replay(monkeypatch, matches):
    from types import SimpleNamespace

    from apps.data_center.infrastructure import research_financial_claim as c

    key = UUID(int=1)
    duplicate = object()
    observed = []

    class Query:
        def filter(self, *, request_id):
            observed.append(request_id)
            return [duplicate] * matches

    monkeypatch.setattr(c, "EgressRequestAuditModel", SimpleNamespace(objects=Query()))
    monkeypatch.setattr(c, "DjangoFinancialE1RequestProjector", lambda **_kwargs: None)
    missing = SimpleNamespace(
        retention=SimpleNamespace(reference=SimpleNamespace(capture_id=key), audit=None)
    )
    m = SimpleNamespace(capacity=SimpleNamespace(deployment_region="test"))
    with pytest.raises(ValueError, match="physical research acquisition"):
        c.require_physical_pair(m, None, None, (missing, None), None)
    assert observed == [key]


def test_q3_preparation_does_not_enter_custody_if_claim_is_absent(monkeypatch):
    from contextlib import contextmanager
    from types import SimpleNamespace

    from apps.data_center.infrastructure import research_financial_claim as c
    from apps.data_center.infrastructure import research_financial_import as imp

    calls = []

    @contextmanager
    def scope_only(*args):
        yield SimpleNamespace(scope=SimpleNamespace(publication_key="test-book")), None, None

    class Missing:
        def select_for_update(self):
            calls.append("lock")
            return self

        def get(self, *, workflow_id):
            assert workflow_id == "test-book"
            raise LookupError("absent")

    monkeypatch.setattr(imp, "_session", scope_only)
    monkeypatch.setattr(
        c, "FinancialPublicationCapacityWorkflowModel", SimpleNamespace(objects=Missing())
    )
    with pytest.raises(LookupError, match="absent"):
        imp.forecast_research_financial(operation_id="", authority=None, capture_fence=None)
    assert calls == ["lock"]


def test_native_preparation_checkpoint_roundtrip_keeps_all_28_reserved():
    from types import SimpleNamespace

    from apps.data_center.application.financial_capacity_models import (
        FinancialPublicationSlice,
        _manifest_sha256,
    )
    from apps.data_center.infrastructure import research_financial_claim as c
    from apps.data_center.infrastructure.financial_capacity_checkpoint_codec import (
        _checkpoint_from_payload,
        _checkpoint_to_payload,
    )

    scope, read = financial_scope_and_read(continuous=True)
    items = tuple(
        FinancialPublicationSlice(x.evidence.asset_code, x.evidence.announcement_date)
        for x in read.pairs
    )
    inputs = SimpleNamespace(
        members=tuple(SimpleNamespace(item=x) for x in items),
        manifest_sha256=_manifest_sha256(items),
        workflow_id="test",
    )
    # Structural input for codec coverage only. Not a mandate or an authority.
    fields = SimpleNamespace(
        scope=scope,
        capacity=read.binding,
        operation_id="operation",
        run_id=read.run_id,
        binding=scope.binding,
        history=(),
        issuer_role="issuer",
        authorization_hash="test",
        receipt_id="test",
        audit_id="test",
        account_generation=1,
        index_sha256="test",
        discovery_manifest_sha256="test",
        matrix_identity="test",
        date_rule_sha256=None,
    )
    cp = c._initial(fields, inputs, read.as_of)
    assert cp.workflow_id == scope.publication_key and cp.manifest == items
    assert cp.reserved_provider_requests == 28 and cp.observed_provider_requests == 0
    with pytest.raises(ValueError, match="unverified physical pairs"):
        c._sealed(cp, read.as_of, 27)
    for revision, stage in enumerate((cp, c._sealed(cp, read.as_of, 28)), 1):
        before = replace(stage, revision=revision)
        reopened = _checkpoint_from_payload(_checkpoint_to_payload(before))
        assert reopened == replace(before, manifest=())
        assert (
            reopened.stored == reopened.next_slice_index == 0 and reopened.capacity_receipt is None
        )
        assert reopened.reserved_provider_requests == 28 and reopened.status != "success"
