from __future__ import annotations

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta

import pytest

from apps.data_center.application.publication_sync import PublishFundNavBatchUseCase
from apps.data_center.domain.contracts import DatasetKey, PublicationPolicy
from apps.data_center.domain.control_plane import CanonicalPublication, PublicationFactReference
from apps.data_center.domain.entities import FundNavFact
from apps.data_center.infrastructure.fundamental_fact_repositories import FundNavRepository
from apps.data_center.infrastructure.models import FundNavFactModel

PUBLISHED_AT = datetime(2026, 8, 4, 12, 0, tzinfo=UTC)


class _CandidateRepository:
    def __init__(self, references: list[PublicationFactReference]) -> None:
        self.references = references

    def list_publication_candidates(self, _facts):
        return list(self.references)


class _PolicyRepository:
    def get_active(self, _dataset_key: str):
        return PublicationPolicy(
            dataset=DatasetKey("fund.nav", "1.0", "1.0"),
            minimum_coverage_ratio=0.99,
            allow_partial=True,
            conflict_action="block",
            required_evidence=("source", "observed_at", "payload_hash"),
            retention_days=1825,
        )


class _PartialPolicy(_PolicyRepository):
    def get_active(self, dataset_key: str) -> PublicationPolicy:
        return replace(super().get_active(dataset_key), minimum_coverage_ratio=0.5)


class _PublicationRepository:
    def __init__(self) -> None:
        self.current: CanonicalPublication | None = None
        self.published: list[tuple[CanonicalPublication, tuple[object, ...]]] = []

    def get_current(self, _dataset_key: str, _publication_key: str):
        return self.current

    def publish_with_members(self, publication, members):
        self.current = publication
        self.published.append((publication, members))
        return publication

    def list_members(self, publication_id):
        return next(
            (
                members
                for publication, members in self.published
                if publication.publication_id == publication_id
            ),
            (),
        )


def _fact(fund_code: str, nav_date: date) -> FundNavFact:
    return FundNavFact(
        fund_code=fund_code,
        nav_date=nav_date,
        nav=1.234,
        source="provider-main",
        fetched_at=PUBLISHED_AT,
    )


def _reference(fund_code: str, nav_date: date, fact_pk: str) -> PublicationFactReference:
    return PublicationFactReference(
        natural_key=f"{fund_code}:{nav_date.isoformat()}:provider-main",
        source="provider-main",
        source_record_id=f"{fund_code}:{nav_date.isoformat()}",
        fact_table="data_center_fund_nav_fact",
        fact_pk=fact_pk,
        observed_at=datetime(nav_date.year, nav_date.month, nav_date.day, tzinfo=UTC),
        raw_payload_hash="d" * 64,
    )


def test_fund_nav_publication_uses_nav_date_as_of_and_exact_members() -> None:
    nav_date = date(2026, 8, 3)
    facts = [_fact("F000001", nav_date), _fact("F000002", nav_date)]
    repository = _PublicationRepository()
    use_case = PublishFundNavBatchUseCase(
        fact_repository=_CandidateRepository(
            [_reference("F000001", nav_date, "201"), _reference("F000002", nav_date, "202")]
        ),
        publication_repository=repository,
        policy_repository=_PolicyRepository(),
    )

    publication = use_case.execute(facts, provider_name="provider-main", published_at=PUBLISHED_AT)

    assert publication is not None
    assert publication.as_of == datetime(2026, 8, 3, tzinfo=UTC)
    assert publication.as_of != facts[0].fetched_at
    assert publication.coverage.selected_count == 2
    assert publication.coverage.missing_count == 0
    assert {member.fact_pk for member in repository.published[0][1]} == {"201", "202"}


def test_fund_nav_publication_is_idempotent_for_same_snapshot() -> None:
    nav_date = date(2026, 8, 3)
    facts = [_fact("F000001", nav_date)]
    repository = _PublicationRepository()
    use_case = PublishFundNavBatchUseCase(
        fact_repository=_CandidateRepository([_reference("F000001", nav_date, "201")]),
        publication_repository=repository,
        policy_repository=_PolicyRepository(),
    )

    first = use_case.execute(facts, provider_name="provider-main", published_at=PUBLISHED_AT)
    second = use_case.execute(facts, provider_name="provider-main", published_at=PUBLISHED_AT)

    assert first is second
    assert len(repository.published) == 1


def test_fund_nav_publication_fails_closed_below_coverage_policy() -> None:
    nav_date = date(2026, 8, 3)
    facts = [_fact("F000001", nav_date), _fact("F000002", nav_date)]
    use_case = PublishFundNavBatchUseCase(
        fact_repository=_CandidateRepository([_reference("F000001", nav_date, "201")]),
        publication_repository=_PublicationRepository(),
        policy_repository=_PolicyRepository(),
    )

    with pytest.raises(ValueError, match="coverage"):
        use_case.execute(facts, provider_name="provider-main", published_at=PUBLISHED_AT)


def _publisher(candidates, repository, *, partial: bool = False) -> PublishFundNavBatchUseCase:
    return PublishFundNavBatchUseCase(
        fact_repository=candidates,
        publication_repository=repository,
        policy_repository=_PartialPolicy() if partial else _PolicyRepository(),
    )


@pytest.mark.parametrize("version", ["legacy", "nav-v2"])
@pytest.mark.parametrize("change", ["code", "date", "source"])
def test_fund_nav_partial_replay_binds_full_request(version, change):
    from types import SimpleNamespace

    day = date(2026, 8, 3)
    first, missing = (_fact(code, day) for code in ("F000001", "F000002"))
    changed = {
        "code": replace(missing, fund_code="F000003"),
        "date": replace(missing, nav_date=day - timedelta(days=1)),
        "source": replace(missing, source="provider-other"),
    }[change]
    reference = replace(
        _reference(first.fund_code, day, "1"),
        raw_payload_scope="batch_response_body",
        fact_content_hash="a" * 64,
        available_at=PUBLISHED_AT - timedelta(hours=2),
        fetched_at=PUBLISHED_AT - timedelta(hours=1),
    )
    policy = replace(_PartialPolicy().get_active("fund.nav"), policy_version=version)

    def publisher(repo):
        return PublishFundNavBatchUseCase(
            fact_repository=_CandidateRepository([reference]),
            publication_repository=repo,
            policy_repository=SimpleNamespace(get_active=lambda _: policy),
        )

    repo = _PublicationRepository()
    use = publisher(repo)
    options = {"provider_name": first.source, "published_at": PUBLISHED_AT}
    original = use.execute([first, missing], **options)
    assert original is not None and original.coverage.coverage_ratio == 0.5
    assert use.execute([missing, first, first], **options) is original
    independent = publisher(_PublicationRepository())
    reordered = independent.execute([missing, first, missing], **options)
    assert reordered.publication_id == original.publication_id
    with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
        use.execute([first, changed], **options)
    assert repo.current is original and len(repo.published) == 1
    other = publisher(_PublicationRepository()).execute([first, changed], **options)
    assert other.publication_hash == original.publication_hash
    assert other.publication_id != original.publication_id
    assert other.scope_blocks == original.scope_blocks == ()


@pytest.mark.django_db
@pytest.mark.parametrize(
    "partial,drift",
    [
        (True, "disabled"),
        (True, "replaced"),
        (True, "stricter"),
        (True, "evidence"),
        (False, "disabled"),
        (False, "replaced"),
        (False, "evidence"),
    ],
)
def test_fund_nav_write_rechecks_policy_before_first_insert(partial, drift):
    from apps.data_center.infrastructure.catalog_models import DatasetPublicationPolicyModel
    from apps.data_center.infrastructure.control_plane_repositories import (
        CanonicalPublicationRepository,
    )
    from apps.data_center.infrastructure.publication_models import CanonicalPublicationModel
    from apps.data_center.infrastructure.publication_policy_repository import (
        PublicationPolicyRepository,
    )

    day = date(2026, 8, 3)
    first, missing = (_fact(code, day) for code in ("F000001", "F000002"))
    policies = PublicationPolicyRepository()
    original = policies.save(_PartialPolicy().get_active("fund.nav"))

    class ChangingPolicy:
        def get_active(self, dataset_key):
            snapshot = policies.get_active(dataset_key)
            assert snapshot == original
            if drift == "disabled":
                DatasetPublicationPolicyModel.objects.filter(dataset_key=dataset_key).update(
                    active=False
                )
            elif drift == "replaced":
                policies.save(replace(original, policy_version="nav-v2"))
            elif drift == "evidence":
                DatasetPublicationPolicyModel.objects.filter(dataset_key=dataset_key).update(
                    required_evidence=[*original.required_evidence, "available_at"]
                )
            else:
                DatasetPublicationPolicyModel.objects.filter(dataset_key=dataset_key).update(
                    minimum_coverage_ratio=1.0
                )
            return snapshot

    use = PublishFundNavBatchUseCase(
        fact_repository=_CandidateRepository([_reference(first.fund_code, day, "1")]),
        publication_repository=CanonicalPublicationRepository(),
        policy_repository=ChangingPolicy(),
    )
    with pytest.raises(
        ValueError,
        match="active policy changed|coverage is below policy|missing required available_at",
    ):
        batch = [first, missing] if partial else [first]
        use.execute(batch, provider_name=first.source, published_at=PUBLISHED_AT)
    assert not CanonicalPublicationModel.objects.filter(dataset_key="fund.nav").exists()


@pytest.mark.django_db
@pytest.mark.parametrize("partial", [False, True], ids=["full", "partial"])
@pytest.mark.parametrize(
    "case",
    [
        "retry",
        "exact",
        "p2_retry",
        "empty_pointer",
        "wrong_pointer",
        "sealed",
        "superseded",
        "blocked",
        "reinstated",
        "coverage",
        "member",
        "hash",
        "future",
    ],
)
def test_nav_unactivated_retry_never_advances_snapshot(case, partial):
    from uuid import UUID

    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.data_center.infrastructure.control_plane_repositories import (
        CanonicalPublicationRepository,
    )
    from apps.data_center.infrastructure.publication_models import (
        CanonicalPublicationModel,
        CanonicalPublicationPointerModel,
        CoverageSnapshotModel,
        PublicationMemberModel,
    )
    from apps.data_center.infrastructure.publication_policy_repository import (
        PublicationPolicyRepository,
    )

    day = date(2026, 8, 3)
    first, missing = (_fact(code, day) for code in ("F000001", "F000002"))
    fact = FundNavFactModel.objects.create(
        fund_code=first.fund_code,
        nav_date=day,
        nav=first.nav,
        source=first.source,
        source_record_id="nav-1",
        raw_payload_hash="e" * 64,
    )
    FundNavFactModel.objects.filter(pk=fact.pk).update(fetched_at=PUBLISHED_AT)
    repo = CanonicalPublicationRepository()
    policies = PublicationPolicyRepository()
    policy = _PartialPolicy().get_active("fund.nav")
    policies.save(replace(policy, policy_version="nav-v2") if case == "p2_retry" else policy)
    use = PublishFundNavBatchUseCase(
        fact_repository=FundNavRepository(), publication_repository=repo, policy_repository=policies
    )
    later = PUBLISHED_AT + timedelta(minutes=1)
    batch = [first, missing] if partial else [first]
    initial = use.execute(
        batch,
        provider_name=first.source,
        run_id=str(UUID(int=1)),
        published_at=later,
    )
    assert repo.get_current("fund.nav", "current") is None
    scope = {"publication_id": initial.publication_id}
    if case in {"empty_pointer", "wrong_pointer"}:
        CanonicalPublicationPointerModel.objects.create(
            dataset_key="fund.nav",
            publication_key="current",
            publication_id=initial.publication_id if case == "wrong_pointer" else None,
            publication_hash="f" * 64 if case == "wrong_pointer" else "",
        )
    elif case == "coverage":
        CoverageSnapshotModel.objects.filter(**scope).update(generated_at=PUBLISHED_AT)
    elif case == "member":
        PublicationMemberModel.objects.filter(**scope).update(source_record_id="tampered")
    elif case == "hash":
        CanonicalPublicationModel.objects.filter(**scope).update(publication_hash="b" * 64)
    elif case not in {"retry", "exact", "p2_retry", "future"}:
        change = {
            "sealed": {"members_sealed_at": later},
            "superseded": {"state": "superseded", "superseded_at": later},
            "blocked": {"state": "blocked", "blocked_reason": "withdrawn"},
            "reinstated": {"reinstated_at": later},
        }
        CanonicalPublicationModel.objects.filter(**scope).update(**change[case])
    options = {
        "provider_name": first.source,
        "run_id": str(UUID(int=2)),
        "published_at": PUBLISHED_AT if case == "future" else later + timedelta(minutes=1),
    }

    def snapshot():
        return [
            list(model.objects.order_by("pk").values())
            for model in (
                CanonicalPublicationModel,
                CoverageSnapshotModel,
                PublicationMemberModel,
                CanonicalPublicationPointerModel,
            )
        ]

    before = snapshot()
    repeated = [*reversed(batch), first]
    with CaptureQueriesContext(connection) as queries:
        if case in {"exact", "p2_retry"}:
            assert (
                use.execute(
                    repeated,
                    provider_name=first.source,
                    run_id=initial.run_id,
                    published_at=later,
                )
                == initial
            )
            if case == "p2_retry":
                with pytest.raises(ValueError, match="Versioned publication identity is immutable"):
                    use.execute(batch, **options)
        elif case == "retry":
            assert use.execute(repeated, **options) == initial
        else:
            with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
                use.execute(batch, **options)
    assert snapshot() == before
    assert not any(
        q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries
    )
    assert repo.get_current("fund.nav", "current") is None


@pytest.mark.django_db
def test_full_nav_new_facts_supersede_without_rewriting_history():
    from apps.data_center.application.publication_utils import current_publication_id_for_hash
    from apps.data_center.infrastructure.control_plane_repositories import (
        CanonicalPublicationRepository,
    )
    from apps.data_center.infrastructure.publication_models import CoverageSnapshotModel
    from apps.data_center.infrastructure.publication_policy_repository import (
        PublicationPolicyRepository,
    )

    repo = CanonicalPublicationRepository()
    policies = PublicationPolicyRepository()
    policies.save(_PolicyRepository().get_active("fund.nav"))
    publisher = PublishFundNavBatchUseCase(
        fact_repository=FundNavRepository(), publication_repository=repo, policy_repository=policies
    )
    first = _fact("F000001", date(2026, 8, 3))
    second = replace(first, nav_date=date(2026, 8, 4), nav=1.245)
    for fact in [first, second]:
        row = FundNavFactModel.objects.create(
            fund_code=fact.fund_code,
            nav_date=fact.nav_date,
            nav=fact.nav,
            source=fact.source,
            raw_payload_hash="a" * 64,
            source_record_id=fact.nav_date.isoformat(),
        )
        FundNavFactModel.objects.filter(pk=row.pk).update(fetched_at=PUBLISHED_AT)
    old = publisher.execute([first], provider_name=first.source, published_at=PUBLISHED_AT)
    assert old.publication_id == current_publication_id_for_hash(
        "fund.nav", "current", old.publication_hash
    )
    members = repo.list_members(old.publication_id)
    coverage = CoverageSnapshotModel.objects.get(publication_id=old.publication_id).to_domain()
    later = PUBLISHED_AT + timedelta(minutes=1)
    with pytest.raises(ValueError, match="must be later"):
        publisher.execute([second], provider_name=first.source, published_at=PUBLISHED_AT)
    assert repo.get_by_id(old.publication_id) == old
    new = publisher.execute([second], provider_name=first.source, published_at=later)
    assert new.publication_id != old.publication_id and new.publication_hash != old.publication_hash
    with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
        publisher.execute(
            [first], provider_name=first.source, published_at=later + timedelta(minutes=1)
        )
    history = repo.get_by_id(old.publication_id)
    assert history.state.value == "superseded" and history.superseded_at == later
    assert replace(history, state=old.state, superseded_at=None) == old
    assert repo.list_members(old.publication_id) == members
    assert (
        CoverageSnapshotModel.objects.get(publication_id=old.publication_id).to_domain() == coverage
    )
    assert repo.get_by_id(new.publication_id) == new
    assert repo.get_current("fund.nav", "current") is None


@pytest.mark.django_db
@pytest.mark.parametrize("legacy", [False, True])
def test_fund_nav_partial_replay_roundtrip_preserves_persisted_rows(legacy):
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    from apps.data_center.application.publication_utils import current_publication_id_for_hash
    from apps.data_center.infrastructure.control_plane_repositories import (
        CanonicalPublicationRepository,
    )
    from apps.data_center.infrastructure.publication_models import (
        CanonicalPublicationModel,
        CanonicalPublicationPointerModel,
        CoverageSnapshotModel,
    )
    from apps.data_center.infrastructure.publication_policy_repository import (
        PublicationPolicyRepository,
    )

    day = date(2026, 8, 3)
    first, missing, other = (_fact(code, day) for code in ("F000001", "F000002", "F000003"))
    FundNavFactModel.objects.create(
        fund_code=first.fund_code,
        nav_date=day,
        nav=first.nav,
        source=first.source,
        source_record_id="nav-1",
        raw_payload_hash="e" * 64,
    )
    FundNavFactModel.objects.filter(fund_code=first.fund_code).update(fetched_at=PUBLISHED_AT)
    repo = CanonicalPublicationRepository()
    PublicationPolicyRepository().save(_PartialPolicy().get_active("fund.nav"))
    use = _publisher(FundNavRepository(), repo, partial=True)
    initial = use.execute(
        [first] if legacy else [first, missing],
        provider_name=first.source,
        published_at=PUBLISHED_AT,
    )
    old_id = current_publication_id_for_hash("fund.nav", "current", initial.publication_hash)
    assert (initial.publication_id == old_id) is legacy
    if legacy:
        # Old partial snapshots used exactly the same ID and members as a full snapshot.
        CanonicalPublicationModel.objects.filter(publication_id=old_id).update(
            coverage_requested_count=2, coverage_missing_count=1
        )
        CoverageSnapshotModel.objects.filter(publication_id=old_id).update(
            requested_count=2, missing_count=1
        )
    pointer = CanonicalPublicationPointerModel.objects.create(
        dataset_key="fund.nav",
        publication_key="current",
        publication_id=initial.publication_id,
        publication_hash=initial.publication_hash,
    )
    current = repo.get_current("fund.nav", "current")
    assert current.coverage.coverage_id == initial.publication_id
    assert current.coverage.missing_count == 1
    members = repo.list_members(current.publication_id)
    assert len(members) == 1
    options = {"provider_name": first.source, "published_at": PUBLISHED_AT + timedelta(minutes=1)}
    with CaptureQueriesContext(connection) as reads:
        if legacy:
            with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
                use.execute([first, missing], **options)
        else:
            assert use.execute([missing, first, first], **options) == current
        with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
            use.execute([first, other], **options)
    assert all(q["sql"].lstrip().upper().startswith("SELECT ") for q in reads)
    assert repo.get_current("fund.nav", "current") == current
    # A missing current pointer does not release the dataset/key/hash constraint.
    pointer.delete()
    with CaptureQueriesContext(connection) as detached:
        if legacy:
            with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
                use.execute([first, missing], **options)
        else:
            assert use.execute([first, missing], **options) == current
        for facts in ([first, other], [first]):
            with pytest.raises(ValueError, match="fund_nav_replay_scope_mismatch"):
                use.execute(facts, **options)
    assert not any(
        q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in detached
    )
    assert repo.get_by_id(initial.publication_id) == current
    assert repo.list_members(current.publication_id) == members
    assert CanonicalPublicationModel.objects.filter(dataset_key="fund.nav").count() == 1


def test_fund_nav_replay_checks_new_requested_coverage() -> None:
    day = date(2026, 8, 3)
    first, missing = (_fact(code, day) for code in ("F000001", "F000002"))
    repo = _PublicationRepository()
    publish = _publisher(_CandidateRepository([_reference(first.fund_code, day, "1")]), repo)
    current = publish.execute([first], provider_name=first.source, published_at=PUBLISHED_AT)
    assert current is not None and current.coverage.requested_count == 1
    with pytest.raises(ValueError, match="coverage"):
        publish.execute([first, missing], provider_name=first.source, published_at=PUBLISHED_AT)
    assert repo.current is current and len(repo.published) == 1


@pytest.mark.parametrize(
    "case", ["code", "source", "date", "observed", "alias", "changed", "same_pk"]
)
def test_fund_nav_rejects_unbound_publication_candidates(case: str) -> None:
    day = date(2026, 8, 3)
    first, other = (_fact(code, day) for code in ("F000001", "F000002"))
    reference = _reference(first.fund_code, day, "1")
    alternate = _reference(other.fund_code, day, "1")
    refs = {
        "code": [alternate],
        "source": [replace(reference, source="other")],
        "date": [_reference(first.fund_code, day - timedelta(days=1), "1")],
        "observed": [replace(reference, observed_at=reference.observed_at - timedelta(days=1))],
        "alias": [reference, alternate],
        "changed": [reference, replace(reference, raw_payload_hash="f" * 64)],
        "same_pk": [reference, replace(reference, source_record_id="substitute")],
    }
    repo = _PublicationRepository()
    publish = _publisher(_CandidateRepository(refs[case]), repo, partial=True)
    with pytest.raises(ValueError, match="fund_nav_candidate"):
        publish.execute(
            [first, other] if case == "alias" else [first],
            provider_name=first.source,
            published_at=PUBLISHED_AT,
        )
    assert repo.current is None and not repo.published


def test_fund_nav_identical_duplicates_are_one_request() -> None:
    day = date(2026, 8, 3)
    first = _fact("F000001", day)
    reference = _reference(first.fund_code, day, "1")
    repo = _PublicationRepository()
    publish = _publisher(_CandidateRepository([reference, reference]), repo)
    result = publish.execute([first, first], provider_name=first.source, published_at=PUBLISHED_AT)
    assert result is not None and result.member_count == result.coverage.requested_count == 1


@pytest.mark.parametrize("field", ["nav", "acc_nav", "daily_return", "fetched_at", "extra"])
def test_fund_nav_conflicting_inputs_cannot_be_silently_deduplicated(field: str) -> None:
    day = date(2026, 8, 3)
    first = _fact("F000001", day)
    other = replace(
        first,
        **{
            field: {
                "extra": {"batch": "other"},
                "fetched_at": PUBLISHED_AT - timedelta(seconds=1),
            }.get(field, 2.0)
        },
    )
    repo = _PublicationRepository()
    publish = _publisher(_CandidateRepository([_reference(first.fund_code, day, "1")]), repo)
    with pytest.raises(ValueError, match="fund_nav_conflicting_input"):
        publish.execute([first, other], provider_name=first.source, published_at=PUBLISHED_AT)
    assert repo.current is None and not repo.published


@pytest.mark.django_db
def test_fund_nav_conflict_cannot_write_even_before_publication() -> None:
    first = _fact("F000001", date(2026, 8, 3))
    repo = FundNavRepository()
    with pytest.raises(ValueError, match="fund_nav_conflicting_input"):
        repo.bulk_upsert([first, replace(first, nav=1.987)])
    assert not FundNavFactModel.objects.exists()
    with pytest.raises(ValueError, match="fund_nav_conflicting_input"):
        repo.list_publication_candidates([first, replace(first, nav=1.987)])


@pytest.mark.django_db
def test_fund_nav_candidate_cannot_replace_fetched_amount() -> None:
    first = _fact("F000001", date(2026, 8, 3))
    candidate = FundNavRepository()
    assert candidate.bulk_upsert([first]) == 1
    FundNavFactModel.objects.filter(fund_code=first.fund_code).update(
        nav=1.987, fetched_at=PUBLISHED_AT
    )
    repo = _PublicationRepository()
    with pytest.raises(ValueError, match="fund_nav_candidate"):
        _publisher(candidate, repo).execute(
            [first], provider_name=first.source, published_at=PUBLISHED_AT
        )
    assert repo.current is None and not repo.published


@pytest.mark.parametrize("mismatch", ["missing", "key", "conflict", "eligible"])
def test_fund_nav_replay_rejects_inconsistent_coverage(mismatch: str) -> None:
    first = _fact("F000001", date(2026, 8, 3))
    missing = replace(first, fund_code="F000002")
    repo = _PublicationRepository()
    publish = _publisher(
        _CandidateRepository([_reference(first.fund_code, first.nav_date, "1")]), repo, partial=True
    )
    current = publish.execute(
        [first, missing], provider_name=first.source, published_at=PUBLISHED_AT
    )
    assert current is not None and current.coverage.missing_count == 1
    assert (
        publish.execute([first, missing], provider_name=first.source, published_at=PUBLISHED_AT)
        is current
    )
    if mismatch == "key":
        repo.current = replace(current, publication_key="other")
    else:
        fields = {
            "missing": {"missing_count": 0},
            "conflict": {"conflict_count": 1},
            "eligible": {"eligible_count": 2},
        }
        repo.current = replace(current, coverage=replace(current.coverage, **fields[mismatch]))
    with pytest.raises(ValueError, match="fund_nav_replay"):
        publish.execute([first, missing], provider_name=first.source, published_at=PUBLISHED_AT)
    assert len(repo.published) == 1


@pytest.mark.parametrize(
    "field", ["source_record_id", "raw_payload_hash", "available_at", "fetched_at"]
)
def test_fund_nav_timed_input_rejects_candidate_evidence_drift(field: str) -> None:
    first = replace(
        _fact("F000001", date(2026, 8, 3)),
        available_at=PUBLISHED_AT - timedelta(hours=1),
        source_record_id="original",
        raw_payload_hash="a" * 64,
    )
    ref = replace(
        _reference(first.fund_code, first.nav_date, "1"),
        available_at=first.available_at,
        fetched_at=first.fetched_at,
        source_record_id=first.source_record_id,
        raw_payload_hash=first.raw_payload_hash,
    )
    drift = {
        "raw_payload_hash": "b" * 64,
        "source_record_id": "different",
        "available_at": PUBLISHED_AT - timedelta(hours=2),
        "fetched_at": PUBLISHED_AT - timedelta(minutes=1),
    }
    repo = _PublicationRepository()
    publish = _publisher(_CandidateRepository([replace(ref, **{field: drift[field]})]), repo)
    with pytest.raises(ValueError, match="fund_nav_candidate"):
        publish.execute([first], provider_name=first.source, published_at=PUBLISHED_AT)
    assert repo.current is None and not repo.published


@pytest.mark.django_db
def test_fund_nav_timed_candidate_requires_whole_stored_row() -> None:
    first = replace(
        _fact("F000001", date(2026, 8, 3)),
        available_at=PUBLISHED_AT - timedelta(hours=1),
        source_record_id="original",
        raw_payload_hash="a" * 64,
    )

    class Verifier:
        def verify(self, fact: FundNavFact) -> bool:
            return fact == first

    candidate = FundNavRepository(Verifier())
    assert candidate.bulk_upsert([first]) == 1
    repo = _PublicationRepository()
    publisher = _publisher(candidate, repo)
    current = publisher.execute([first], provider_name=first.source, published_at=PUBLISHED_AT)
    assert current is not None
    FundNavFactModel.objects.filter(fund_code=first.fund_code).update(extra={"other": 1})
    with pytest.raises(ValueError, match="fund_nav_candidate"):
        publisher.execute([first], provider_name=first.source, published_at=PUBLISHED_AT)
    assert repo.current is current and len(repo.published) == 1


@pytest.mark.django_db
def test_fund_nav_repository_candidate_preserves_nav_date_observation() -> None:
    nav_date = date(2026, 8, 3)
    row = FundNavFactModel.objects.create(
        fund_code="F000001",
        nav_date=nav_date,
        nav=1.234,
        source="provider-main",
        source_record_id="nav-1",
        raw_payload_hash="e" * 64,
    )

    references = FundNavRepository().list_publication_candidates([_fact("F000001", nav_date)])

    assert len(references) == 1
    assert references[0].fact_pk == str(row.pk)
    assert references[0].source_record_id == "nav-1"
    assert references[0].raw_payload_hash == "e" * 64
    assert references[0].observed_at == datetime(2026, 8, 2, 16, tzinfo=UTC)
    assert references[0].observed_at != row.fetched_at


@pytest.mark.django_db
@pytest.mark.parametrize(
    "case",
    [
        "ok",
        "conflicting_source",
        "early",
        "changed",
        "missing_id",
        "missing_hash",
        "malformed_hash",
    ],
)
def test_current_nav_replays_verified_member_time_before_limit(monkeypatch, case: str) -> None:
    """Exercise stored NAV rows, the publication writer, digest check and public reader."""
    from types import SimpleNamespace

    from apps.data_center.application import query_services
    from apps.data_center.application.public import get_published_fund_nav_series

    code = "F000001"
    trade_day = date(2026, 8, 3)
    available = datetime(2026, 8, 3, 12, tzinfo=UTC)
    if case == "early":
        available = datetime(2026, 8, 2, 12, tzinfo=UTC)
    facts = [_fact(code, trade_day), _fact("F000002", trade_day)]
    if case == "conflicting_source":
        facts.append(replace(facts[0], source="provider-other", nav=1.555))
    for i, fact in enumerate(facts):
        FundNavFactModel.objects.create(
            fund_code=fact.fund_code,
            nav_date=fact.nav_date,
            source=fact.source,
            nav=fact.nav,
            available_at=available,
            source_record_id=f"fixture-{i}",
            raw_payload_hash="e" * 64,
        )
    FundNavFactModel.objects.filter(fund_code__in=[code, "F000002"]).update(fetched_at=PUBLISHED_AT)
    policy = replace(
        _PolicyRepository().get_active("fund.nav"),
        policy_version="test-timed",
        required_evidence=("source", "observed_at", "payload_hash", "available_at"),
    )
    policies = SimpleNamespace(get_active=lambda _: policy)
    repository = _PublicationRepository()
    reader = query_services.get_canonical_publication_repository()
    monkeypatch.setattr(
        repository, "get_fact_content_hashes", reader.get_fact_content_hashes, raising=False
    )
    monkeypatch.setattr(
        repository,
        "get_oldest_member_observed_at",
        lambda _: datetime(2026, 8, 2, 16, tzinfo=UTC),
        raising=False,
    )
    monkeypatch.setattr(query_services, "get_publication_policy_repository", lambda: policies)
    monkeypatch.setattr(query_services, "get_canonical_publication_repository", lambda: repository)
    monkeypatch.setattr(
        query_services,
        "get_dataset_contract_repository",
        lambda: SimpleNamespace(
            get_active=lambda _: SimpleNamespace(freshness_seconds=3650 * 86400)
        ),
    )
    publisher = PublishFundNavBatchUseCase(
        fact_repository=FundNavRepository(),
        publication_repository=repository,
        policy_repository=policies,
    )
    if case in {"early", "missing_id", "missing_hash", "malformed_hash"}:
        if case == "missing_id":
            FundNavFactModel.objects.filter(fund_code=code).update(source_record_id="")
        if case == "missing_hash":
            FundNavFactModel.objects.filter(fund_code=code).update(raw_payload_hash="")
        if case == "malformed_hash":
            FundNavFactModel.objects.filter(fund_code=code).update(raw_payload_hash="z" * 64)
        with pytest.raises(ValueError, match="fund_nav_source_time_unverified"):
            publisher.execute(facts, provider_name="provider-main", published_at=PUBLISHED_AT)
        assert repository.current is None and not repository.published
        denied = get_published_fund_nav_series(code, limit=1)
        assert denied["must_not_use_for_decision"] is True and denied["rows"] == []
        return
    assert publisher.execute(facts, provider_name="provider-main", published_at=PUBLISHED_AT)
    if case == "changed":
        FundNavFactModel.objects.filter(fund_code="F000002").update(nav=9)
    payload = get_published_fund_nav_series(code, limit=1)
    if case == "ok":
        assert payload["must_not_use_for_decision"] is False
        (row,) = payload["rows"]
        assert row["fund_code"] == code and row["nav"] == 1.234
        assert row["available_at"] == available.isoformat()
        assert row["available_at"] != row["fetched_at"]
    else:
        assert payload["must_not_use_for_decision"] is True and payload["rows"] == []
        if case != "changed":
            assert payload["blocked_reason"] == "fund_nav_member_conflict"
