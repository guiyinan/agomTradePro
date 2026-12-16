"""The ten-security retry must not write a predecessor's facts a second time."""

from datetime import date
from types import SimpleNamespace
from uuid import uuid4

import pytest

from apps.data_center.infrastructure import financial_first_batch_continuation as resume
from apps.data_center.infrastructure.financial_native_batch_readback import check_keys
from core.exceptions import DataValidationError


def test_only_unwritten_members_are_reserved() -> None:
    """The five existing issuers consume no new requests or writer ordinals."""
    inputs = resume.NativeBatchInputs(
        "index",
        "workflow",
        "candidate",
        None,
        "manifest",
        "operator",
        frozenset(),
        tuple(
            SimpleNamespace(
                item=resume.FinancialPublicationSlice(f"{i:06d}.SZ", date(2026, 10, 30))
            )
            for i in range(10)
        ),
    )
    prefix = tuple(SimpleNamespace(evidence=inputs.members[i].item) for i in range(5))
    pending = resume.pending_inputs(inputs, prefix)
    assert pending.members == inputs.members[5:]
    assert pending.sha256 == inputs.sha256
    assert pending.manifest_sha256 != inputs.manifest_sha256
    assert resume.pending_inputs(inputs, ()) == inputs
    with pytest.raises(DataValidationError):
        resume.pending_inputs(inputs, prefix[::-1])


@pytest.mark.parametrize(
    "name",
    [
        "canonical_value",
        "source_value",
        "canonical_unit",
        "source_unit",
        "notice_date",
        "available_at",
        "endpoint",
        "native_row_id",
        "qualification",
        "source_field",
    ],
)
def test_each_disclosed_value_must_match_both_approvals(name: str) -> None:
    row = {name: "expected", "qualification": "current"}
    original = {**row, "qualification": "prior"}
    resume.check_disclosures([row], (original,), (row,))
    with pytest.raises(DataValidationError):
        resume.check_disclosures([{**row, name: "other"}], (original,), (row,))
    if name != "qualification":
        with pytest.raises(DataValidationError):
            resume.check_disclosures([row], ({**original, name: "other"},), (row,))


def test_occupied_keys_are_an_exact_unpublished_set() -> None:
    run = uuid4()
    expected = {"eps": 1, "net": 2}
    rows = [("eps", 1, run, 1), ("net", 2, run, 1)]
    check_keys(rows, expected, run)
    for changed in (
        rows[:-1],
        rows + rows[:1],
        rows + [("net", 3, run, 2)],
        [("eps", 1, uuid4(), 1), rows[1]],
        [("eps", 1, run, 2), rows[1]],
        [("eps", 2, run, 1), ("net", 1, run, 1)],
    ):
        with pytest.raises(DataValidationError):
            check_keys(changed, expected, run)


@pytest.mark.parametrize("interrupt", ["", "settled", "in_flight", "failed", "occupied"])
def test_five_pending_slices_resume_only_after_a_settled_checkpoint(
    monkeypatch: pytest.MonkeyPatch, interrupt: str
) -> None:
    """Restart after two completed commits without reissuing those four requests."""
    from contextlib import nullcontext
    from dataclasses import replace
    from unittest.mock import Mock

    from apps.data_center.application.financial_capacity_models import (
        FinancialCapacitySliceAttempt,
        NativeFinancialCapacityEvidence,
        NativeFinancialEndpointEvidence,
    )
    from apps.data_center.application.financial_slice_sync import FinancialSliceSyncResult
    from apps.data_center.infrastructure import financial_first_batch_runtime as module

    runtime = module.FirstFinancialBatch.__new__(module.FirstFinancialBatch)
    members = tuple(
        SimpleNamespace(item=resume.FinancialPublicationSlice(f"{i:06d}.SZ", date(2026, 10, 30)))
        for i in range(10)
    )
    runtime._first_inputs = resume.NativeBatchInputs(
        "index", "workflow", "candidate", None, "manifest", "operator", frozenset(), members
    )
    runtime.reused = tuple(SimpleNamespace(evidence=m.item) for m in members[:5])
    runtime._reviewed = runtime._retained = runtime.retained_source_run = None
    runtime._reviewed_replay = False
    runtime._production_attempt = 3
    runtime.approval_digest = "1" * 64
    runtime.binding = SimpleNamespace(environment="production", provider_id=1)
    runtime.checkpoints = Mock()
    runtime.checkpoints.get.return_value = None
    runtime.preflight_manifest = Mock()
    runtime.check_authority = Mock()
    runtime._require_unoccupied = Mock()
    monkeypatch.setattr(module.transaction, "atomic", nullcontext)

    def persist(cp, expected_revision=0):
        nonlocal interrupt
        assert cp.revision == expected_revision
        saved = replace(
            cp, revision=expected_revision + 1, evidence_append=None, evidence_previous_sha256=None
        )
        runtime.checkpoints.get.return_value = saved
        if saved.next_slice_index == 2 and (
            (interrupt in ("settled", "occupied") and saved.in_flight_slice_index is None)
            or (interrupt == "in_flight" and saved.in_flight_slice_index == 2)
        ):
            interrupt = ""
            raise InterruptedError
        return saved

    runtime.checkpoints.create.side_effect = persist
    runtime.checkpoints.save.side_effect = persist
    calls = []

    def execute(*, binding, item, run_id):
        cp = runtime.checkpoints.get.return_value
        assert cp.total_provider_request_budget == 10
        assert cp.reserved_provider_requests == 2 * (len(calls) + 1)
        assert cp.in_flight_slice_index == len(calls)
        if interrupt == "failed" and len(calls) == 2:
            failure = FinancialSliceSyncResult(
                "failed", "akshare", 1, "akshare", 1, 0, 1, 0, 2, 0, "preflight_failed", 0, 2
            )
            return FinancialCapacitySliceAttempt(failure, None, 0, 1, "preflight_failed")
        calls.append(item)

        def original():
            return NativeFinancialEndpointEvidence(str(uuid4()), str(uuid4()), "2" * 64, 10)

        ev = NativeFinancialCapacityEvidence(
            item.asset_code,
            item.announcement_date,
            original(),
            original(),
            "3" * 64,
            "4" * 64,
            ("eps", "net"),
            8,
            1,
            len(calls) - 1,
        )
        result = FinancialSliceSyncResult(
            "partial",
            "akshare",
            1,
            "akshare",
            1,
            0,
            1,
            8,
            2,
            1,
            "financial_native_batch_metric_gaps",
            2,
            2,
        )
        return FinancialCapacitySliceAttempt(result, ev, 2, 1, "financial_native_batch_metric_gaps")

    runtime.execute = execute
    if interrupt == "failed":
        failed = runtime.run_batch()
        assert failed.status == "failed" and failed.evidence_count == 2
        assert failed.stored == 16 and failed.observed_provider_requests == 4
        assert runtime.run_batch() == failed and len(calls) == 2
        return
    if interrupt:
        in_flight = interrupt == "in_flight"
        occupied = interrupt == "occupied"
        with pytest.raises(InterruptedError):
            runtime.run_batch()
        if occupied:
            before = runtime.checkpoints.get.return_value
            runtime._require_unoccupied.side_effect = DataValidationError(
                "Occupied", code="financial_native_batch_key_occupied"
            )
            with pytest.raises(DataValidationError, match="Occupied"):
                runtime.run_batch()
            runtime._require_unoccupied.assert_called_with(members[7])
            assert runtime.checkpoints.get.return_value == before
            assert before.reserved_provider_requests == before.observed_provider_requests == 4
            assert before.in_flight_slice_index is None and len(calls) == 2
            return
        if in_flight:
            with pytest.raises(DataValidationError, match="reservation already exists"):
                runtime.run_batch()
            assert len(calls) == 2
            return
    done = runtime.run_batch()
    assert runtime.run_batch() == done
    assert (
        done.status == "partial" and done.blocked_reason == "financial_native_batch_scope_complete"
    )
    assert done.observed_provider_requests == 10 and done.stored == 40
    assert done.evidence_count == 5 and done.atomic_fact_write_count == 5
    assert calls == [m.item for m in members[5:]]
    runtime.checkpoints.create.assert_called_once()


def test_only_exact_approved_predecessor_pks_can_enter_batch(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Reject even a different fact by a writer included in this same ten-security batch."""
    from apps.data_center.infrastructure import financial_capacity_publisher_runtime as publisher
    from core.exceptions import DataFetchError

    run = uuid4()
    old = uuid4()
    retained = SimpleNamespace(
        evidence=SimpleNamespace(asset_code="000025.SZ"), run_id=old, rows=[{"fact_pk": 17}]
    )
    native = SimpleNamespace(reused=(retained,))
    policy = publisher.AtomicFinancialPolicyV3Publisher(
        native_capacity=native, batch_scope_sha256="a" * 64, batch_authority=lambda p: None
    )

    def entry(asset, pk):
        return SimpleNamespace(
            fact_table="financial",
            fact_pk=str(pk),
            natural_key=asset + ":eps",
            fact_content_hash=str(pk) * 32,
        )

    members = (entry("000025.SZ", 17), entry("000158.SZ", 18))
    owners = {("financial", "17"): str(old), ("financial", "18"): str(run)}
    hashes = {(m.fact_table, m.fact_pk): m.fact_content_hash for m in members}
    monkeypatch.setattr(
        publisher, "publication_fact_content_hashes_and_ingested_runs", lambda m: (hashes, owners)
    )
    policy._validate_member_ingestion_lineage(members, run)
    with monkeypatch.context() as drift:
        drift.setitem(hashes, ("financial", "17"), "f" * 64)
        with pytest.raises(DataFetchError):
            policy._validate_member_ingestion_lineage(members, run)
    for changed in (members[1:], (entry("000158.SZ", 17), members[1])):
        with pytest.raises(DataFetchError):
            policy._validate_member_ingestion_lineage(changed, run)
    with pytest.raises(DataFetchError):
        publisher.AtomicFinancialPolicyV3Publisher()._validate_member_ingestion_lineage(
            members, run
        )
    owners["financial", "18"] = str(old)
    with pytest.raises(DataFetchError):
        policy._validate_member_ingestion_lineage(members, run)
