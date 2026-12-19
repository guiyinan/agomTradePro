"""P2 integration against six real Data Center tables, with no supplier calls."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.data_center.application.control_plane import PublishCanonicalDatasetUseCase
from apps.data_center.application.publication_utils import publication_hash
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    CoverageSnapshot,
    PublicationMember,
    PublicationState,
)
from apps.data_center.domain.market_structure import (
    InvestorActorDefinition,
    MarketStructurePeriodCalendar,
    MarketStructureSeriesDefinition,
)
from apps.data_center.domain.market_structure_governance import MarketStructureMeasureConcept
from apps.data_center.domain.publication_snapshot_policy import publication_selected_source_summary
from apps.data_center.domain.research_data_foundation import (
    AssetGroupRevision,
    InvestorFlowDefinition,
    InvestorFlowMeasureKind,
)
from apps.data_center.infrastructure.control_plane_repositories import (
    CanonicalPublicationRepository,
)
from apps.data_center.infrastructure.market_structure_models import (
    InvestorActorDefinitionModel,
    MarketStructurePeriodCalendarModel,
    MarketStructureSeriesDefinitionModel,
)
from apps.data_center.infrastructure.market_structure_repository import (
    MarketStructureResearchRepository,
)
from apps.data_center.infrastructure.models import AssetMasterModel
from apps.data_center.infrastructure.pit_models import PITFactVersionModel
from apps.data_center.infrastructure.publication_policy_repository import (
    PublicationPolicyRepository,
)
from apps.data_center.infrastructure.research_data_foundation_models import (
    AssetGroupRevisionModel,
    InvestorFlowDefinitionModel,
)
from apps.data_center.infrastructure.research_data_foundation_repository import (
    ResearchDataFoundationRepository,
)

pytestmark = pytest.mark.django_db(
    transaction=True, available_apps=["apps.data_center", "apps.audit"]
)


def test_market_structure_publication_roundtrip_and_forgery(tmp_path, monkeypatch) -> None:
    from apps.data_center.infrastructure.market_structure_snapshot import (
        history_publication_references,
        market_structure_references,
    )

    origin = datetime(2022, 1, 1, tzinfo=UTC)
    month = origin + timedelta(days=27)
    data = ResearchDataFoundationRepository(clock=lambda: month + timedelta(days=1))
    gov = MarketStructureResearchRepository()
    data.save_asset_group_revision(AssetGroupRevision("group", 1, "Group", "exchange", origin))
    AssetMasterModel.objects.create(
        code="688999.SH", name="Sample", asset_type="stock", exchange="SSE"
    )
    gov.save_actor_definition(
        InvestorActorDefinition(
            "taxonomy", 1, "margin", "Margin", "exchange", "rev", origin, origin
        )
    )
    kind = InvestorFlowMeasureKind.CAPITAL_BALANCE
    data.save_investor_flow_definition(
        InvestorFlowDefinition(
            "balance", 1, "margin", "Margin", kind, "CNY", "monthly", "exchange", origin, False
        )
    )
    gov.save_series_definition(
        MarketStructureSeriesDefinition(
            "balance",
            1,
            "balance",
            1,
            "taxonomy",
            1,
            "margin",
            MarketStructureMeasureConcept.STOCK,
            kind,
            "CNY",
            "monthly",
            "exchange",
            "rev",
            origin,
            False,
            origin,
        )
    )
    gov.save_period_calendar(
        MarketStructurePeriodCalendar("calendar", 1, "monthly", "exchange", "rev", origin, (month,))
    )
    import hashlib
    import json

    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
    from django.core.management import call_command
    from django.core.management.base import CommandError

    from apps.data_center.infrastructure import market_structure_archive as archive
    from apps.data_center.infrastructure.market_structure_snapshot import _definition

    monkeypatch.setattr(archive, "_ROOT", tmp_path)
    issuer, witness = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
    for key, name in [(issuer, "import"), (witness, "capture")]:
        (tmp_path / f"{name}.pub").write_bytes(key.public_key().public_bytes_raw())

    def encode(obj):
        return json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode()

    raw = b"historical exchange report"
    digest = hashlib.sha256(raw).hexdigest()
    body = tmp_path / (digest + ".raw")
    body.write_bytes(raw)
    stamp = month.isoformat()
    event = {
        "source": "exchange",
        "locator": "exchange/20220128",
        "sha256": digest,
        "published_at": stamp,
        "fetched_at": (month + timedelta(hours=2)).isoformat(),
    }

    def capture():
        return {
            "event": event,
            "signature": witness.sign(b"agomtradepro:r2:capture:v1\x00" + encode(event)).hex(),
        }

    models = (
        InvestorActorDefinitionModel,
        MarketStructureSeriesDefinitionModel,
        MarketStructurePeriodCalendarModel,
        AssetGroupRevisionModel,
        InvestorFlowDefinitionModel,
    )
    defs = [_definition(m.objects.get()) for m in models]
    common = {
        "effective_at": stamp,
        "effective_to": None,
        "available_at": stamp,
        "revision_number": 1,
        "source": "exchange",
    }
    member = dict(**common, group_code="group", group_revision=1, asset_code="688999.SH")
    flow = dict(
        **common,
        flow_code="balance",
        definition_version=1,
        actor_code="margin",
        actor_name="Margin",
        scope_type="asset",
        scope_code="688999.SH",
        value="12",
        measure_kind=kind.value,
        unit="CNY",
        frequency="monthly",
        is_proxy=False,
        proxy_target_actor_code="",
        proxy_methodology_ref="",
    )
    batch = {
        "approved_at": (timezone.now() - timedelta(minutes=1)).isoformat(),
        "expires_at": (timezone.now() + timedelta(minutes=10)).isoformat(),
        "definitions": [[r.fact_table, int(r.fact_pk), r.fact_content_hash] for r in defs],
        "captures": [capture()],
        "facts": [
            {"capture": 0, "cutoff": "2022-02-08T10:00:00+00:00", "payload": p}
            for p in (member, flow)
        ],
    }

    def seal():
        signed = encode(batch)
        sha = hashlib.sha256(signed).hexdigest()
        (tmp_path / (sha + ".json")).write_bytes(signed)
        (tmp_path / (sha + ".sig")).write_bytes(
            issuer.sign(b"agomtradepro:r2:import:v1\x00" + signed)
        )
        return sha

    def run(*args):
        return json.loads(call_command("import_r2_history", seal(), *args))

    from contextlib import contextmanager

    from django.db import transaction

    from apps.data_center.infrastructure import market_structure_snapshot as snapshot

    write_lock = snapshot.publication_fact_write_lock
    clean_exits = []

    @contextmanager
    def observed_lock(*args, **kwargs):
        with write_lock(*args, **kwargs):
            yield
            clean_exits.append(not transaction.get_rollback())

    with monkeypatch.context() as patch:
        patch.setattr(snapshot, "publication_fact_write_lock", observed_lock)
        assert run()["outcome"] == "preview"
    assert clean_exits == [True]
    assert not PITFactVersionModel.objects.exists()
    with pytest.raises(CommandError):
        run("--apply", "--confirm", "0" * 64)

    def denied():
        with pytest.raises(CommandError):
            run("--apply", "--confirm", seal())
        assert not PITFactVersionModel.objects.exists()

    original_pub = (tmp_path / "capture.pub").read_bytes()
    (tmp_path / "capture.pub").write_bytes((tmp_path / "import.pub").read_bytes())
    denied()
    (tmp_path / "capture.pub").write_bytes(original_pub)
    body.write_bytes(b"other")
    denied()
    body.write_bytes(raw)
    original = event["fetched_at"]
    event["fetched_at"] = "2022-01-29T00:00:00+00:00"
    denied()  # The import key cannot rewrite a capture.
    for invalid in (
        "2022-02-09T00:00:00+00:00",
        "2022-01-27T00:00:00+00:00",
        "2022-01-28T00:00:00",
    ):
        event["fetched_at"] = invalid
        batch["captures"] = [capture()]
        denied()
    event["fetched_at"] = original
    batch["captures"] = [capture()]
    flow["value"] = "NaN"
    denied()
    flow["value"] = "12"
    flow["actor_name"] = "Another"
    denied()
    flow["actor_name"] = "Margin"
    batch["definitions"][0][2] = "0" * 64
    denied()
    batch["definitions"][0][2] = defs[0].fact_content_hash
    receipt = run("--apply", "--confirm", seal())
    assert receipt["outcome"] == "stored"
    assert run("--apply", "--confirm", seal())["outcome"] == "noop"
    assert PITFactVersionModel.objects.count() == 2
    ids = [(m._meta.db_table, m.objects.get().pk) for m in models]
    pit = PITFactVersionModel._meta.db_table
    ids.extend((pit, r.pk) for r in PITFactVersionModel.objects.all())
    obs = PITFactVersionModel.objects.get(payload__flow_code="balance")
    refs = market_structure_references(ids)
    assert obs.ingested_at > datetime.fromisoformat(original)
    assert all(
        r.fetched_at == datetime.fromisoformat(original) and r.raw_payload_hash == digest
        for r in refs
        if r.fact_table == pit
    )
    body.write_bytes(b"changed")
    with pytest.raises(ValueError):
        market_structure_references(ids)
    body.write_bytes(raw)
    assert len(refs) == 7
    assert history_publication_references(seal()) == refs
    with pytest.raises(ValueError):
        history_publication_references("f" * 64)
    fingerprint = seal()
    sig_path = tmp_path / (fingerprint + ".sig")
    sig = sig_path.read_bytes()
    sig_path.write_bytes(bytes(64))
    with pytest.raises(ValueError):
        history_publication_references(fingerprint)
    sig_path.write_bytes(sig)
    flow["value"] = "15"
    with pytest.raises(CommandError):
        run("--apply", "--confirm", seal())
    assert PITFactVersionModel.objects.count() == 2
    flow["value"] = "12"
    assert history_publication_references(seal()) == refs
    dataset = "research.market_structure.v1"
    policy = PublicationPolicy(
        DatasetKey(dataset, "1", "1"),
        1.0,
        False,
        "block",
        ("observed_at", "available_at", "fetched_at", "fact_content_hash"),
        365,
        "1",
    )
    PublicationPolicyRepository().save(policy)
    identity = str(uuid4())
    members = tuple(
        PublicationMember(
            member_id=str(uuid4()), publication_id=identity, dataset_key=dataset, **vars(r)
        )
        for r in refs
    )
    now = timezone.now()
    root = CanonicalPublication(
        identity,
        dataset,
        "group",
        policy.identity,
        PublicationState.PUBLISHED,
        publication_selected_source_summary(members),
        publication_hash(refs, policy_identity=policy.identity),
        CoverageSnapshot(str(uuid4()), identity, 7, 7, 7, generated_at=now),
        7,
        as_of=now,
        published_at=now,
    )
    repo = CanonicalPublicationRepository()
    writer = PublishCanonicalDatasetUseCase(repo)
    with pytest.raises(ValueError, match="R2 publication requires audited candidate activation"):
        repo._save_unchecked(root)
    with pytest.raises(ValueError):
        market_structure_references(ids[:-1])
    with pytest.raises(ValueError):
        market_structure_references([*ids, ("account_user", 1)])
    with pytest.raises(ValueError):
        repo.publish_with_members(replace(root, policy_version="legacy"), members)
    with pytest.raises(ValueError):
        repo.publish_with_members(replace(root, publication_key="other"), members)
    for change in [
        {"source": "substituted"},
        {"natural_key": "actor:wrong"},
        {"available_at": month},
        {"fact_content_hash": "e" * 64},
    ]:
        fake = replace(members[0], **change)
        with pytest.raises(ValueError):
            repo.get_fact_content_hashes((fake, *members[1:]))
    assert repo.get_current(dataset, "group") is None
    from apps.data_center.application.publication_activation import (
        PublicationActivationError,
        PublicationActivationRequest,
    )
    from apps.data_center.domain.entities import RawAudit
    from apps.data_center.infrastructure.provider_state_repositories import RawAuditRepository
    from apps.data_center.infrastructure.publication_activation_repository import (
        DjangoPublicationActivationRepository,
    )
    from apps.data_center.infrastructure.publication_models import CanonicalPublicationPointerModel
    from tests.component.data_center.test_publication_activation import (
        _activate,
        _audit_observation,
        _AuditWriter,
    )

    with pytest.raises(ValueError):
        writer.execute(root, policy=policy, members=members)
    activation = DjangoPublicationActivationRepository()
    candidate = replace(
        root, state=PublicationState.CANDIDATE, published_at=None, run_id=str(uuid4())
    )
    for wrong in [
        replace(candidate, publication_key="wrong"),
        replace(candidate, policy_version="legacy"),
    ]:
        with pytest.raises(PublicationActivationError):
            activation.stage_candidate_with_members(wrong, members)
    activation.stage_candidate_with_members(candidate, members)
    assert repo.get_current(dataset, "group") is None
    assert (
        CanonicalPublicationPointerModel.objects.get(
            dataset_key=dataset, publication_key="group"
        ).publication_id
        is None
    )

    def request(digest: str) -> PublicationActivationRequest:
        raw = RawAuditRepository().log(
            RawAudit(
                provider_name=root.selected_source,
                capability=dataset,
                request_params={"group": "group"},
                status="ok",
                row_count=len(members),
                fetched_at=timezone.now(),
                run_id=candidate.run_id,
                ingested_run_id=str(uuid4()),
                response_payload_hash=digest,
                schema_fingerprint="b" * 64,
                parser_version="r2-test",
            )
        )
        return PublicationActivationRequest(
            dataset,
            "group",
            identity,
            candidate.publication_hash,
            "test-activation",
            _audit_observation(candidate, raw),
        )

    with pytest.raises(PublicationActivationError):
        _activate(request("c" * 64), _AuditWriter())
    req = request(root.publication_hash)
    with pytest.raises(RuntimeError, match="required audit"):
        _activate(req, _AuditWriter(fail=True))
    assert repo.get_current(dataset, "group") is None
    audit = _AuditWriter()
    _activate(req, audit)
    assert audit.calls == [("test-activation", identity)]
    assert repo.get_current(dataset, "group").publication_hash == root.publication_hash
    assert repo.list_members(identity) == list(members)
    assert len(repo.get_fact_content_hashes(members)) == 7
    _activate(req, audit)
    assert repo.get_current(dataset, "group").publication_id == identity
    with pytest.raises(ValidationError, match="Append-only"):
        PITFactVersionModel.objects.filter(pk=obs.pk).update(payload={**obs.payload, "value": "99"})
    changed = replace(members[0], source_record_id="wrong")
    with pytest.raises(ValueError, match="provenance"):
        repo.get_fact_content_hashes((changed, *members[1:]))
