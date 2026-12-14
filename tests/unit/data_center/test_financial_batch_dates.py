"""The date contract cannot grant exact publication times or another market lane."""

from dataclasses import replace
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from apps.data_center.domain.control_plane import PublicationFactReference
from apps.data_center.domain.financial_batch_dates import (
    FirstBatchDateContract,
    NoticeProof,
)
from apps.data_center.domain.publication_evidence import validate_publication_evidence
from tests.unit.data_center.test_first_financial_batch_admission import _first_ten_production_policy

NOW = datetime(2026, 12, 14, tzinfo=UTC)
AVAILABLE = datetime(2026, 12, 11, 1, 30, tzinfo=UTC)
RUN = UUID(int=3)
SCOPE = "a" * 64


def _contract():
    proofs = tuple(
        NoticeProof(
            reference=PublicationFactReference(
                natural_key=f"ISSUER{(i+1)//8}:{i}",
                source="feed",
                source_record_id=str(i),
                fact_pk=str(i + 1),
                fact_table="financial",
                observed_at=AVAILABLE,
                available_at=AVAILABLE,
                fetched_at=NOW,
                raw_payload_hash="b" * 64,
                raw_payload_scope="batch_response_body",
                fact_content_hash="c" * 64,
            ),
            notice_date=date(2026, 12, 10),
            writer_run_id=UUID(int=1) if i < 39 else RUN,
        )
        for i in range(79)
    )
    return FirstBatchDateContract(SCOPE, RUN, UUID(int=1), proofs)


def test_notice_proof_cannot_substitute_an_instant_or_change_active_policy():
    contract = _contract()
    active = _first_ten_production_policy()
    refs = tuple(p.reference for p in contract.proofs)
    policy = contract.policy_for(active, "batch-" + SCOPE, str(RUN), refs[::-1])
    validate_publication_evidence(policy, refs, published_at=NOW)
    assert policy.identity != active.identity
    assert all(r.source_published_at is None for r in refs)
    with pytest.raises(ValueError, match="published_at"):
        validate_publication_evidence(active, refs, published_at=NOW)
    assert contract.digest == replace(contract, proofs=contract.proofs[::-1]).digest
    assert (
        contract.digest
        != replace(
            contract,
            proofs=(
                replace(contract.proofs[0], notice_date=date(2026, 12, 9)),
                *contract.proofs[1:],
            ),
        ).digest
    )


@pytest.mark.parametrize(
    "change",
    [
        "current",
        "foreign",
        "another_run",
        "drift",
        "missing",
        "duplicate",
        "time",
        "available",
        "value",
        "audit",
    ],
)
def test_date_policy_rejects_substitution_before_staging(change):
    contract = _contract()
    active = _first_ten_production_policy()
    refs = [p.reference for p in contract.proofs]
    key, run = "batch-" + SCOPE, str(RUN)
    if change == "current":
        key = "current"
    if change == "foreign":
        key = "batch-" + "d" * 64
    if change == "another_run":
        run = str(UUID(int=4))
    if change == "drift":
        active = replace(active, retention_days=3660)
    if change == "missing":
        refs.pop()
    if change == "duplicate":
        refs[0] = refs[1]
    if change == "time":
        refs[0] = replace(refs[0], source_published_at=AVAILABLE)
    if change == "available":
        refs[0] = replace(refs[0], available_at=NOW)
    if change == "value":
        refs[0] = replace(refs[0], fact_content_hash="e" * 64)
    if change == "audit":
        refs[0] = replace(refs[0], raw_payload_hash="e" * 64)
    with pytest.raises(ValueError):
        contract.policy_for(active, key, run, refs)


@pytest.mark.parametrize(
    "change", ["writer", "mixed", "date", "naive", "issuer", "count", "duplicate"]
)
def test_closed_batch_shape(change):
    contract = _contract()
    proofs = list(contract.proofs)
    if change == "writer":
        proofs[0] = replace(proofs[0], writer_run_id=UUID(int=4))
    if change == "mixed":
        proofs[0] = replace(proofs[0], writer_run_id=RUN)
        proofs[-1] = replace(proofs[-1], writer_run_id=UUID(int=1))
    if change == "date":
        proofs[0] = replace(proofs[0], notice_date=AVAILABLE.date())
    if change == "naive":
        proofs[0] = replace(proofs[0], notice_date=NOW)
    if change == "issuer":
        proofs[0] = replace(
            proofs[0], reference=replace(proofs[0].reference, natural_key="foreign:0")
        )
    if change == "count":
        proofs.pop()
    if change == "duplicate":
        proofs[0] = proofs[1]
    with pytest.raises(ValueError):
        replace(contract, proofs=tuple(proofs))


def test_historical_source_cannot_acquire_or_claim():
    from apps.data_center.infrastructure.financial_first_batch_runtime import FirstFinancialBatch
    from core.exceptions import DataValidationError

    native = FirstFinancialBatch.__new__(FirstFinancialBatch)
    native._historical_source = True
    with pytest.raises(DataValidationError, match="restart"):
        native.run_batch()
    with pytest.raises(DataValidationError, match="execution authority"):
        native.check_authority(None)
    with pytest.raises(DataValidationError, match="claim"):
        native.claim_guard(None, None)


def test_date_replay_rejects_any_unsealed_or_live_request(monkeypatch):
    from unittest.mock import Mock

    from apps.data_center.infrastructure import financial_date_scope as scope
    from core.exceptions import DataValidationError
    from tests.unit.data_center.test_first_financial_batch_admission import _binding

    active = _first_ten_production_policy()
    repo = Mock()
    repo.get_active.return_value = active
    monkeypatch.setattr(scope, "PublicationPolicyRepository", lambda: repo)
    binding = replace(_binding("isolated"), publication_policy_sha256=active.content_hash)
    inputs = scope.NativeBatchInputs(
        "a" * 64,
        "batch",
        binding.candidate_sha,
        None,
        "f" * 64,
        "actor",
        frozenset(),
        tuple(range(10)),
    )
    monkeypatch.setattr(
        scope,
        "first_batch_scope",
        lambda data: scope.SOURCE_SCOPE if data.candidate_sha == scope.SOURCE_COMMIT else "",
    )
    scope.require_sealed_date_replay(binding, inputs, 10, scope.ORIGINAL_TRIAL, 0)
    for env, count, digest, budget in (
        ("production", 10, scope.ORIGINAL_TRIAL, 0),
        ("isolated", 9, scope.ORIGINAL_TRIAL, 0),
        ("isolated", 10, "d" * 64, 0),
        ("isolated", 10, scope.ORIGINAL_TRIAL, 1),
        ("isolated", 10, scope.ORIGINAL_TRIAL, False),
    ):
        with pytest.raises(DataValidationError):
            scope.require_sealed_date_replay(
                binding.for_environment(env), inputs, count, digest, budget
            )
    repo.get_active.return_value = replace(active, conflict_action="block")
    with pytest.raises(DataValidationError):
        scope.require_sealed_date_replay(binding, inputs, 10, scope.ORIGINAL_TRIAL, 0)


def _candidate(contract):
    from apps.data_center.application.current_publication_candidate import (
        CurrentPublicationDataset,
        CurrentPublicationPreview,
        build_current_publication_candidate_snapshot,
    )

    refs = tuple(
        sorted((item.reference for item in contract.proofs), key=lambda ref: ref.natural_key)
    )
    codes = tuple(sorted({ref.natural_key.split(":")[0] for ref in refs}))
    policy = contract.policy_for(_first_ten_production_policy(), "batch-" + SCOPE, str(RUN), refs)
    key = policy.dataset.value
    candidate = build_current_publication_candidate_snapshot(
        dataset=CurrentPublicationDataset(key, "financial", "date-test"),
        publication_key="batch-" + SCOPE,
        asset_codes=codes,
        references=refs,
        preview=CurrentPublicationPreview(key, 10, 10, 79, (), (), AVAILABLE, AVAILABLE),
        policy=policy,
        published_at=NOW,
        run_id=str(RUN),
        scope_exclusions=(),
        suspension_scope_allowed=False,
    )
    header = candidate.publication
    return replace(
        candidate,
        publication=replace(
            header, coverage=replace(header.coverage, requested_count=100, missing_count=21)
        ),
    )


def test_activation_requires_the_proof_and_locked_policy(monkeypatch):
    from unittest.mock import Mock

    from apps.data_center.domain.publication_snapshot_policy import (
        validate_publication_snapshot_policy,
    )
    from apps.data_center.infrastructure import publication_activation_repository as activation
    from apps.data_center.infrastructure.financial_capacity_publisher_runtime import (
        AtomicFinancialPolicyV3Publisher,
    )

    proof = _contract()
    candidate = _candidate(proof)
    repo = Mock()
    active = _first_ten_production_policy()
    repo.get_locked_active.return_value = active
    monkeypatch.setattr(activation, "PublicationPolicyRepository", lambda: repo)
    check = activation.DjangoPublicationActivationRepository._validate_policy_snapshot
    header = candidate.publication
    check(header, candidate.members, NOW, proof)
    repo.get_locked_active.assert_called_once_with("equity.financial.fact")
    with pytest.raises(activation.PublicationActivationError):
        check(header, candidate.members, NOW)
    with pytest.raises(ValueError):
        validate_publication_snapshot_policy(candidate.policy, header, members=candidate.members)
    with pytest.raises(ValueError):
        activation.DjangoPublicationActivationRepository(date_contract=proof)
    with pytest.raises(ValueError):
        AtomicFinancialPolicyV3Publisher(date_contract=proof)
    for invalid in (
        replace(header, publication_key="current"),
        replace(header, run_id=str(UUID(int=9))),
        replace(header, coverage=replace(header.coverage, requested_count=90, missing_count=11)),
    ):
        with pytest.raises(activation.PublicationActivationError):
            check(invalid, candidate.members, NOW, proof)
    repo.get_locked_active.return_value = replace(active, retention_days=1)
    with pytest.raises(activation.PublicationActivationError):
        check(header, candidate.members, NOW, proof)


def test_release_command_has_no_acquire_mode():
    from django.core.management.base import CommandError

    from apps.data_center.management.commands.recover_first_financial_publication import Command

    parser = Command().create_parser("manage.py", "recover_first_financial_publication")
    with pytest.raises(CommandError, match="invalid choice"):
        parser.parse_args(["run"])
