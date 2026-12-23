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
