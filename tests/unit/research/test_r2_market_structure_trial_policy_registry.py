"""Unit contracts for the Research-owned R2 trial-policy registry."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import create_autospec

import pytest

from apps.data_center.application.control_plane import CanonicalPublicationRepositoryPort
from apps.data_center.application.publication_utils import member_reference, publication_hash
from apps.data_center.domain.control_plane import (
    CanonicalPublication,
    CoverageSnapshot,
    PublicationMember,
    PublicationState,
)
from apps.research.application.r2_market_structure_trial_policy_registry import (
    R2TrialPolicyRegistryUnavailable,
    RegisterR2MarketStructureTrialPolicy,
    RegisterR2MarketStructureTrialPolicyCommand,
)
from apps.research.domain.r2_market_structure_trial_monitoring import (
    R2MarketStructureTrialPolicy,
)
from apps.research.domain.r2_market_structure_trial_policy_registry import (
    PersistedR2MarketStructureTrialPolicy,
)
from apps.research.infrastructure.r2_market_structure_trial_monitoring_codec import (
    encode_r2_trial_policy,
)
from apps.research.infrastructure.r2_market_structure_trial_policy_codec import (
    R2TrialPolicyRegistryCodecError,
    decode_r2_trial_policy_record,
    encode_r2_trial_policy_record,
)
from apps.research.r2_market_structure_trial_policy_composition import (
    R2RehearsalRelease,
    _RehearsalDefinitionReader,
)
from tests.unit.research.r2_market_structure_trial_monitoring_factories import (
    NOW,
    build_r2_scenario,
)

LEDGER_TIME = NOW - timedelta(days=30, hours=12)
CUTOFF = NOW - timedelta(days=30, hours=18)
P2_POLICY_IDENTITY = f"p2:r2:{'a' * 64}"


@pytest.mark.parametrize(
    "invalid",
    [
        "",
        "missing series",
        "other asset",
        "other release",
        "missing group",
        "missing member",
        "duplicate member",
        "cross scope",
        "wrong revision",
        "noncanonical revision",
        "unicode revision",
        "wrong source",
        "missing availability",
        "future availability",
        "missing fetched at",
        "future fetched at",
        "future source publication",
        "future other role clock",
        "missing as-of",
        "recorded at selection",
        "recorded after selection",
        "observed after recording",
        "fetched after recording",
        "available after recording",
        "published after recording",
        "legacy publication",
        "reused member id",
        "reused PIT row",
        "superseded",
        "reinstated",
        "changed during read",
        "member appended during read",
    ],
)
def test_rehearsal_requires_one_complete_candidate(tmp_path: Path, invalid: str) -> None:
    dataset = "research.market_structure_rehearsal.v1"
    selection = build_r2_scenario().policy.selection_as_of
    recorded = selection - timedelta(days=2)
    available = recorded - timedelta(seconds=1)
    facts: list[tuple[str, str, str, datetime | None]] = [
        (
            "asset_group:equity",
            "data_center_asset_group_revision",
            "group-source",
            available,
        ),
        (
            "member:equity|r1|asset",
            "data_center_pit_fact_version",
            "group-source",
            available,
        ),
        ("actor:actor", "data_center_investor_actor_definition", "source", available),
        ("flow:flow", "data_center_investor_flow_definition", "source", available),
        ("series:series", "data_center_market_structure_series", "source", available),
        ("observation:asset", "data_center_pit_fact_version", "source", available),
        (
            "calendar:calendar",
            "data_center_market_structure_period_calendar",
            "source",
            available,
        ),
    ]
    if invalid == "missing series":
        facts = [row for row in facts if row[0] != "series:series"]
    if invalid == "other asset":
        facts.append(("observation:another", "data_center_pit_fact_version", "source", available))
    if invalid == "missing group":
        facts = [row for row in facts if not row[0].startswith("asset_group:")]
    if invalid == "missing member":
        facts = [row for row in facts if not row[0].startswith("member:")]
    if invalid == "duplicate member":
        facts.append(
            (
                "member:equity|r1|asset",
                "data_center_pit_fact_version",
                "group-source",
                available,
            )
        )
    if invalid == "cross scope":
        facts = [
            (
                "member:another_group|r1|asset" if row[0].startswith("member:") else row[0],
                row[1],
                row[2],
                row[3],
            )
            for row in facts
        ]
    if invalid == "wrong revision":
        facts.extend(
            (
                (
                    "member:equity|r2|another",
                    "data_center_pit_fact_version",
                    "group-source",
                    available,
                ),
                ("observation:another", "data_center_pit_fact_version", "source", available),
            )
        )
    if invalid in {"noncanonical revision", "unicode revision"}:
        revision = "r01" if invalid == "noncanonical revision" else "r１"
        facts = [
            (
                f"member:equity|{revision}|asset" if row[0].startswith("member:") else row[0],
                row[1],
                row[2],
                row[3],
            )
            for row in facts
        ]
    if invalid == "wrong source":
        facts = [
            (row[0], row[1], "other-source" if row[0].startswith("member:") else row[2], row[3])
            for row in facts
        ]
    if invalid == "missing availability":
        facts = [
            (row[0], row[1], row[2], None if row[0].startswith("member:") else row[3])
            for row in facts
        ]
    if invalid == "future availability":
        facts = [
            (
                row[0],
                row[1],
                row[2],
                NOW + timedelta(seconds=1) if row[0].startswith("member:") else row[3],
            )
            for row in facts
        ]
    members = [
        PublicationMember(
            member_id=f"member-{i}",
            publication_id="release",
            dataset_key=dataset,
            natural_key=key,
            source=source,
            source_record_id=key,
            fact_table=table,
            fact_pk=str(i),
            observed_at=recorded,
            available_at=available_at,
            fetched_at=available_at,
            source_published_at=available_at,
            raw_payload_hash="a" * 64,
            fact_content_hash="b" * 64,
        )
        for i, (key, table, source, available_at) in enumerate(sorted(facts))
    ]
    if invalid in {"missing fetched at", "future fetched at", "future source publication"}:
        member_index = next(
            i for i, row in enumerate(members) if row.natural_key.startswith("member:")
        )
        if invalid == "missing fetched at":
            members[member_index] = replace(members[member_index], fetched_at=None)
        elif invalid == "future fetched at":
            members[member_index] = replace(
                members[member_index], fetched_at=NOW + timedelta(seconds=1)
            )
        else:
            members[member_index] = replace(
                members[member_index], source_published_at=NOW + timedelta(seconds=1)
            )
    if invalid == "future other role clock":
        actor_index = next(i for i, row in enumerate(members) if row.natural_key == "actor:actor")
        members[actor_index] = replace(members[actor_index], fetched_at=NOW + timedelta(seconds=1))
    if invalid == "recorded at selection":
        recorded = selection
    if invalid == "recorded after selection":
        recorded = selection + timedelta(seconds=1)
    late = recorded + timedelta(seconds=1)
    if invalid == "observed after recording":
        members[0] = replace(members[0], observed_at=late)
    if invalid == "fetched after recording":
        members[0] = replace(members[0], fetched_at=late)
    if invalid == "available after recording":
        members[0] = replace(members[0], available_at=late)
    if invalid == "published after recording":
        members[0] = replace(members[0], source_published_at=late)
    if invalid == "other release":
        members[-1] = replace(members[-1], publication_id="another")
    if invalid == "reused member id":
        members[-1] = replace(members[-1], member_id=members[0].member_id)
    if invalid == "reused PIT row":
        member = next(row for row in members if row.natural_key.startswith("member:"))
        members = [
            (
                replace(row, fact_pk=member.fact_pk)
                if row.natural_key.startswith("observation:")
                else row
            )
            for row in members
        ]
    policy_identity = (
        "legacy-publication" if invalid == "legacy publication" else P2_POLICY_IDENTITY
    )
    references = [member_reference(row) for row in members]
    digest = (
        publication_hash(references)
        if invalid == "legacy publication"
        else publication_hash(references, policy_identity=policy_identity)
    )
    count = len(members)
    root = CanonicalPublication(
        "release",
        dataset,
        "key",
        policy_identity,
        PublicationState.CANDIDATE,
        "owner",
        digest,
        CoverageSnapshot("coverage", "release", count, count, count, generated_at=recorded),
        count,
        as_of=None if invalid == "missing as-of" else selection,
        superseded_at=NOW if invalid == "superseded" else None,
        reinstated_at=NOW if invalid == "reinstated" else None,
        must_not_use_for_decision=True,
    )
    repository = create_autospec(CanonicalPublicationRepositoryPort, instance=True)
    repository.get_by_id.return_value = root
    repository.list_members.return_value = members
    if invalid == "changed during read":
        repository.get_by_id.side_effect = [root, replace(root, published_at=NOW)]
    if invalid == "member appended during read":
        extra = replace(members[0], member_id="late", natural_key="actor:late", fact_pk="late")
        repository.list_members.side_effect = [members, [*members, extra]]
    if not invalid:
        repository.list_members.side_effect = [members, list(reversed(members))]

    def read() -> R2RehearsalRelease:
        return R2RehearsalRelease.from_candidate(
            repository,
            publication_id="release",
            expected_hash=digest,
            definition_path=tmp_path / "policy.json",
            definition_sha256="b" * 64,
        )

    if invalid:
        with pytest.raises(R2TrialPolicyRegistryUnavailable, match="R2"):
            read()
    else:
        release = read()
        assert release.taxonomy.reference.publication_hash == digest
        assert release.calendar.reference.publication_hash == digest
        assert release.calendar.projection_hash != release.taxonomy.projection_hash
        assert release.calendar.reference.publication_version == root.policy_version
        assert release.selection_as_of == selection
        policy = replace(
            build_r2_scenario().policy,
            taxonomy_publication_ref=release.taxonomy.reference,
            calendar_publication_ref=release.calendar.reference,
            taxonomy_projection_seal=release.taxonomy,
            calendar_projection_seal=release.calendar,
        )
        assert release.taxonomy.recorded_at == release.calendar.recorded_at == recorded
        raw = json.dumps(encode_r2_trial_policy(policy), sort_keys=True).encode("utf-8")
        release.definition_path.write_bytes(raw)
        pinned = replace(release, definition_sha256=hashlib.sha256(raw).hexdigest())
        store = _Store()
        receipt = RegisterR2MarketStructureTrialPolicy(
            definition_provider=_RehearsalDefinitionReader(pinned, store.unit_of_work_key),
            store=store,
            clock=_Clock(),
        ).execute(_command(policy))
        assert store.rows == [receipt]
        assert receipt.policy == policy
        assert recorded <= policy.registered_at <= receipt.ledger_recorded_at < selection


def test_rehearsal_owner_policy_must_match_group_snapshot_as_of(tmp_path: Path) -> None:
    policy = build_r2_scenario().policy
    taxonomy = policy.taxonomy_projection_seal
    calendar_ref = replace(
        policy.calendar_publication_ref,
        owner=taxonomy.reference.owner,
        publication_version=taxonomy.reference.publication_version,
        publication_id=taxonomy.reference.publication_id,
        publication_hash=taxonomy.reference.publication_hash,
    )
    calendar = replace(policy.calendar_projection_seal, reference=calendar_ref)
    policy = replace(
        policy,
        calendar_publication_ref=calendar_ref,
        calendar_projection_seal=calendar,
    )
    raw = json.dumps(encode_r2_trial_policy(policy), sort_keys=True).encode("utf-8")
    definition_path = tmp_path / "policy.json"
    definition_path.write_bytes(raw)
    exact = R2RehearsalRelease(
        definition_path,
        hashlib.sha256(raw).hexdigest(),
        taxonomy,
        calendar,
        selection_as_of=policy.selection_as_of,
    )
    reader = _RehearsalDefinitionReader(exact, "unit:r2")
    assert (
        reader.get_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            as_of=policy.selection_as_of,
        )
        == policy
    )

    wrong_as_of = replace(exact, selection_as_of=policy.selection_as_of + timedelta(seconds=1))
    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="selection as-of"):
        _RehearsalDefinitionReader(wrong_as_of, "unit:r2").get_exact(
            policy_id=policy.policy_id,
            policy_version=policy.policy_version,
            as_of=policy.selection_as_of,
        )
    assert (
        reader.get_exact(
            policy_id=policy.policy_id,
            policy_version="wrong-version",
            as_of=policy.selection_as_of,
        )
        is None
    )


def test_versioned_publication_hash_binds_pit_clocks_and_origin() -> None:
    member = PublicationMember(
        member_id="member-1",
        publication_id="release",
        dataset_key="research.market_structure_rehearsal.v1",
        natural_key="member:equity|r1|asset",
        source="group-source",
        source_record_id="source-row-1",
        fact_table="data_center_pit_fact_version",
        fact_pk="fact-1",
        observed_at=NOW,
        available_at=NOW - timedelta(hours=2),
        fetched_at=NOW - timedelta(hours=1),
        source_published_at=NOW - timedelta(days=1),
        raw_payload_hash="a" * 64,
        fact_content_hash="b" * 64,
    )
    legacy_hash = publication_hash([member_reference(member)])
    p2_hash = publication_hash([member_reference(member)], policy_identity=P2_POLICY_IDENTITY)

    for field, value in (
        ("available_at", NOW - timedelta(hours=3)),
        ("fetched_at", NOW - timedelta(minutes=30)),
        ("source_published_at", NOW - timedelta(days=2)),
        ("source_record_id", "different-source-row"),
        ("fact_content_hash", "c" * 64),
    ):
        mutated = replace(member, **{field: value})
        assert publication_hash([member_reference(mutated)]) == legacy_hash
        assert (
            publication_hash([member_reference(mutated)], policy_identity=P2_POLICY_IDENTITY)
            != p2_hash
        )


class _Clock:
    def __init__(self, now: datetime = LEDGER_TIME, *, key: str = "test:r2") -> None:
        self.value = now
        self.key = key
        self.calls = 0

    @property
    def unit_of_work_key(self) -> str:
        return self.key

    def now(self) -> datetime:
        self.calls += 1
        return self.value


class _Owner:
    def __init__(
        self,
        policy: R2MarketStructureTrialPolicy | None,
        *,
        key: str = "test:r2",
    ) -> None:
        self.policy = policy
        self.key = key
        self.calls: list[datetime] = []
        self.replacement: R2MarketStructureTrialPolicy | None = None
        self.error: Exception | None = None

    @property
    def unit_of_work_key(self) -> str:
        return self.key

    def get_exact(
        self,
        *,
        policy_id: str,
        policy_version: str,
        as_of: datetime,
    ) -> R2MarketStructureTrialPolicy | None:
        del policy_id, policy_version
        self.calls.append(as_of)
        if self.error is not None:
            raise self.error
        if len(self.calls) == 2 and self.replacement is not None:
            return deepcopy(self.replacement)
        return deepcopy(self.policy)


class _Store:
    def __init__(self, *, key: str = "test:r2") -> None:
        self.key = key
        self.rows: list[PersistedR2MarketStructureTrialPolicy] = []
        self.pending: list[PersistedR2MarketStructureTrialPolicy] = []
        self.atomic_depth = 0
        self.append_calls = 0
        self.substitute: PersistedR2MarketStructureTrialPolicy | None = None

    @property
    def unit_of_work_key(self) -> str:
        return self.key

    @contextmanager
    def atomic(self) -> Iterator[None]:
        self.atomic_depth += 1
        try:
            yield
        except Exception:
            self.pending.clear()
            raise
        else:
            self.rows.extend(self.pending)
            self.pending.clear()
        finally:
            self.atomic_depth -= 1

    def append(
        self, record: PersistedR2MarketStructureTrialPolicy
    ) -> PersistedR2MarketStructureTrialPolicy:
        assert self.atomic_depth == 1
        self.append_calls += 1
        self.pending.append(record)
        return self.substitute or record


def _command(
    policy: R2MarketStructureTrialPolicy,
) -> RegisterR2MarketStructureTrialPolicyCommand:
    return RegisterR2MarketStructureTrialPolicyCommand(
        policy_id=policy.policy_id,
        policy_version=policy.policy_version,
        as_of=CUTOFF,
    )


def _use_case(
    *,
    policy: R2MarketStructureTrialPolicy | None = None,
    owner: _Owner | None = None,
    store: _Store | None = None,
    clock: _Clock | None = None,
) -> tuple[RegisterR2MarketStructureTrialPolicy, _Owner, _Store, _Clock]:
    selected = policy or build_r2_scenario().policy
    selected_owner = owner or _Owner(selected)
    selected_store = store or _Store()
    selected_clock = clock or _Clock()
    return (
        RegisterR2MarketStructureTrialPolicy(
            definition_provider=selected_owner,
            store=selected_store,
            clock=selected_clock,
        ),
        selected_owner,
        selected_store,
        selected_clock,
    )


def test_registration_command_is_strictly_id_only_and_live_sealed() -> None:
    policy = build_r2_scenario().policy
    command = _command(policy)

    assert tuple(command.__dataclass_fields__) == (
        "policy_id",
        "policy_version",
        "as_of",
    )
    object.__setattr__(command, "policy_id", "")
    with pytest.raises(ValueError, match="policy_id"):
        command.__post_init__()


def test_registration_double_reads_owner_and_uses_trusted_clock() -> None:
    policy = build_r2_scenario().policy
    use_case, owner, store, clock = _use_case(policy=policy)

    record = use_case.execute(_command(policy))

    assert owner.calls == [CUTOFF, LEDGER_TIME]
    assert clock.calls == 1
    assert record.policy == policy
    assert record.ledger_recorded_at == LEDGER_TIME
    assert store.rows == [record]
    assert (
        record.research_only,
        record.must_not_publish_current,
        record.must_not_use_for_decision,
        record.must_not_execute,
    ) == (True, True, True, True)


@pytest.mark.parametrize("field,value", [("policy_id", ""), ("as_of", object())])
def test_mutated_command_is_rejected_before_reads_or_writes(field: str, value: object) -> None:
    policy = build_r2_scenario().policy
    use_case, owner, store, clock = _use_case(policy=policy)
    command = _command(policy)
    object.__setattr__(command, field, value)

    with pytest.raises(R2TrialPolicyRegistryUnavailable):
        use_case.execute(command)

    assert owner.calls == []
    assert clock.calls == 0
    assert store.append_calls == 0
    assert store.rows == []


def test_command_subclass_with_noop_validator_is_rejected_before_reads() -> None:
    policy = build_r2_scenario().policy
    use_case, owner, store, clock = _use_case(policy=policy)

    class _Subcommand(RegisterR2MarketStructureTrialPolicyCommand):
        def __post_init__(self) -> None:
            pass

    command = _Subcommand(policy.policy_id, policy.policy_version, CUTOFF)

    with pytest.raises(R2TrialPolicyRegistryUnavailable):
        use_case.execute(command)

    assert owner.calls == []
    assert clock.calls == 0
    assert store.rows == []


def test_future_cutoff_owner_failure_and_missing_owner_are_zero_write() -> None:
    policy = build_r2_scenario().policy
    for owner, command, clock in (
        (
            _Owner(policy),
            replace(_command(policy), as_of=LEDGER_TIME + timedelta(seconds=1)),
            _Clock(),
        ),
        (_Owner(None), _command(policy), _Clock()),
        (_Owner(policy), _command(policy), _Clock()),
    ):
        if owner.policy is not None and command.as_of == CUTOFF:
            owner.error = OSError("owner offline")
        store = _Store()
        use_case, _, _, _ = _use_case(owner=owner, store=store, clock=clock)
        with pytest.raises(R2TrialPolicyRegistryUnavailable):
            use_case.execute(command)
        assert store.rows == []
        assert store.append_calls == 0


def test_owner_replacement_rolls_back_without_winner() -> None:
    policy = build_r2_scenario().policy
    owner = _Owner(policy)
    owner.replacement = replace(policy, expected_label_set_hash="f" * 64)
    store = _Store()
    use_case, _, _, _ = _use_case(owner=owner, store=store)

    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="changed"):
        use_case.execute(_command(policy))

    assert len(owner.calls) == 2
    assert store.append_calls == 0
    assert store.rows == []


def test_live_policy_mutation_and_uow_drift_are_zero_write() -> None:
    policy = build_r2_scenario().policy
    object.__setattr__(policy, "expected_label_set_hash", "0" * 64)
    store = _Store()
    use_case, owner, _, _ = _use_case(policy=policy, store=store)
    with pytest.raises(R2TrialPolicyRegistryUnavailable):
        use_case.execute(_command(policy))
    assert len(owner.calls) == 1
    assert store.rows == []

    fresh = build_r2_scenario().policy
    owner = _Owner(fresh)
    use_case, _, store, _ = _use_case(owner=owner)
    owner.key = "test:replaced"
    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="UoW"):
        use_case.execute(_command(fresh))
    assert owner.calls == []
    assert store.rows == []


def test_store_substitution_after_append_rolls_back() -> None:
    policy = build_r2_scenario().policy
    store = _Store()
    use_case, _, _, _ = _use_case(policy=policy, store=store)
    store.substitute = PersistedR2MarketStructureTrialPolicy.create(
        policy=policy,
        ledger_recorded_at=LEDGER_TIME + timedelta(seconds=1),
    )

    with pytest.raises(R2TrialPolicyRegistryUnavailable, match="substituted"):
        use_case.execute(_command(policy))

    assert store.append_calls == 1
    assert store.rows == []


def test_record_codec_roundtrip_is_canonical_and_strict() -> None:
    record = PersistedR2MarketStructureTrialPolicy.create(
        policy=build_r2_scenario().policy,
        ledger_recorded_at=LEDGER_TIME,
    )
    payload = encode_r2_trial_policy_record(record)

    assert decode_r2_trial_policy_record(payload) == record
    payload["extra"] = True
    with pytest.raises(R2TrialPolicyRegistryCodecError):
        decode_r2_trial_policy_record(payload)


def test_codec_rejects_live_seal_and_safety_tampering() -> None:
    record = PersistedR2MarketStructureTrialPolicy.create(
        policy=build_r2_scenario().policy,
        ledger_recorded_at=LEDGER_TIME,
    )
    payload = encode_r2_trial_policy_record(record)
    payload["must_not_publish_current"] = False
    with pytest.raises(R2TrialPolicyRegistryCodecError):
        decode_r2_trial_policy_record(payload)

    object.__setattr__(record.policy, "expected_label_set_hash", "f" * 64)
    with pytest.raises(R2TrialPolicyRegistryCodecError):
        encode_r2_trial_policy_record(record)
