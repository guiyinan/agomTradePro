"""Dedicated publication boundaries for confirmed personal research operations."""

from uuid import UUID

import pytest

from apps.data_center.application.publication_activation import (
    PublicationActivationError,
    PublicationActivationGroupCandidate,
    PublicationActivationGroupRequest,
)
from apps.data_center.domain.raw_audit_manifest import CURRENT_MARKET_PUBLICATION_DATASETS


def _group(keys):
    return PublicationActivationGroupRequest(
        "reviewed",
        tuple(
            PublicationActivationGroupCandidate(dataset, key, str(UUID(int=n)), "a" * 64)
            for n, (dataset, key) in enumerate(
                zip(sorted(CURRENT_MARKET_PUBLICATION_DATASETS), keys, strict=True), start=1
            )
        ),
    )


def test_research_activation_needs_one_exact_nonempty_table_operation():
    key = "research-" + str(UUID(int=4))
    assert len(_group([key] * 3).candidates) == 3
    for other in ("current", "research-" + str(UUID(int=5))):
        with pytest.raises(PublicationActivationError):
            _group([key, key, other])
    for bad in ("research-" + str(UUID(int=0)), "research-not-an-operation", key + "0"):
        with pytest.raises(PublicationActivationError):
            _group([bad] * 3)
    assert len(_group(["current"] * 3).candidates) == 3


def test_unscoped_store_cannot_publish_or_expose_research_rows():
    from apps.data_center.infrastructure.control_plane_repositories import (
        CanonicalPublicationRepository,
    )
    from apps.data_center.infrastructure.publication_group_activation_repository import (
        DjangoPublicationActivationGroupRepository,
    )

    key = "research-" + str(UUID(int=4))
    with pytest.raises(PublicationActivationError, match="confirmed operation"):
        DjangoPublicationActivationGroupRepository().activate_candidate_group(
            _group([key] * 3), audit_writer=None, authority_fence=None, authority_proof=None
        )
    for dataset in CURRENT_MARKET_PUBLICATION_DATASETS:
        assert CanonicalPublicationRepository().get_current(dataset, key) is None


def test_confirmed_bar_members_bind_both_batches_and_the_complete_frozen_pool():
    from dataclasses import replace
    from pathlib import Path
    from types import SimpleNamespace
    from uuid import uuid4

    from apps.data_center.application.current_publication_candidate import CurrentPublicationDataset
    from apps.data_center.application.current_publication_rebuild import (
        CurrentPublicationRebuildUseCase,
    )
    from apps.data_center.application.personal_research_nav_execution import NavExecutionError
    from apps.data_center.infrastructure import research_table_facts as tables
    from apps.data_center.infrastructure.control_plane_repositories import (
        CanonicalPublicationRepository,
    )
    from apps.data_center.infrastructure.publication_fact_evidence import (
        publication_fact_reference_for_dataset,
    )
    from apps.data_center.infrastructure.publication_member_store import (
        _fact_hash_when_provenance_matches,
    )
    from apps.data_center.infrastructure.research_market_publication import _Selection
    from apps.data_center.infrastructure.research_market_read import ResearchFact
    from apps.data_center.infrastructure.research_market_source import check_research_members
    from apps.data_center.management.commands.initialize_data_center_catalog import (
        _load_contracts,
        _load_policies,
    )
    from tests.unit.data_center.test_research_close_tables import (
        _CUTOFF,
        decode_close_tables,
        sample,
    )

    members, scope, captures, closes = sample()
    decoded = decode_close_tables(members, scope, captures, closes, _CUTOFF)
    rows = []
    bars = {}
    dataset = scope.price.value
    for slot in (0, 1):
        receipt = scope.receipts[slot]
        identity = SimpleNamespace(
            provider_name=scope.provider_name, run_id=str(uuid4()), ingested_run_id=str(uuid4())
        )
        raw = tables.RetainProviderResponsePayloadUseCase(
            SimpleNamespace(save=lambda value: value)
        ).execute(
            captures[slot],
            provider_name=identity.provider_name,
            dataset_key=dataset,
            api_name=receipt.api_name,
            request_params={"trade_date": receipt.session_key},
            run_id=identity.run_id,
        )
        batch = tables._stored_price(SimpleNamespace(scope=scope), slot, identity, decoded)
        audit = tables._expected_audit(
            receipt, identity, raw, tuple(row.asset_code for row in batch), receipt.completed_at
        )
        original = replace(
            audit, raw_audit_id=str(slot + 1), content_hash=tables.raw_audit_content_hash(audit)
        ).exact_reference()
        for row in batch:
            row.pk = len(rows) + 1
            row.fetched_at = receipt.completed_at
            bars[str(row.pk)] = row
            ref = publication_fact_reference_for_dataset(row, dataset_key=dataset)
            assert ref.raw_payload_scope == ""
            rows.append(
                SimpleNamespace(
                    asset_code=row.asset_code,
                    bar=ResearchFact(
                        replace(ref, raw_payload_scope="batch_response_body"), original
                    ),
                )
            )
    market = SimpleNamespace(rows=tuple(rows))
    selector = _Selection(dataset, market, ())
    contracts = {c.key.value: c for c in _load_contracts(Path("governance/dataset_contracts.json"))}
    policies = {
        p.dataset.value: p
        for p in _load_policies(Path("governance/publication_policies.json"), contracts)
    }
    op = "research-" + str(uuid4())
    candidate = CurrentPublicationRebuildUseCase(
        dataset=CurrentPublicationDataset(dataset, rows[0].bar.reference.fact_table, "test"),
        candidate_repository=selector,
        publication_repository=CanonicalPublicationRepository(),
        policy_repository=SimpleNamespace(get_active=policies.__getitem__),
        publication_key=op,
    ).prepare_candidate(
        asset_codes=selector.codes,
        published_at=_CUTOFF,
        run_id=str(uuid4()),
        required_observation_date=scope.session,
    )
    chosen = candidate.members
    assert len(chosen) == 24 and len({m.raw_payload_hash for m in chosen}) == 2
    assert all(_fact_hash_when_provenance_matches([m], bars[m.fact_pk]) is None for m in chosen)
    datasets = frozenset((dataset,))
    assert len(check_research_members(market, chosen, datasets)) == 24
    for changed in (
        chosen[:-1],
        (*chosen[:-1], chosen[0]),
        (*chosen[:-1], replace(chosen[-1], raw_payload_hash="b" * 64)),
        (*chosen[:-1], replace(chosen[-1], raw_payload_scope="")),
    ):
        with pytest.raises(NavExecutionError, match="confirmed originals"):
            check_research_members(market, changed, datasets)
    with pytest.raises(NavExecutionError, match="incomplete research pool"):
        selector.list_current_publication_candidates(selector.codes[:-1])
