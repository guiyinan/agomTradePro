"""Native PostgreSQL locks, uniqueness, concurrency, and rollback for ASH-10."""

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from decimal import Decimal
from threading import Barrier

import pytest
from django.conf import settings
from django.contrib.auth.models import User
from django.db import close_old_connections, connection, connections, transaction
from django.utils import timezone

from apps.decision_rhythm.infrastructure.models import (
    DecisionExecutionLinkModel,
    UnifiedRecommendationModel,
)
from apps.decision_rhythm.infrastructure.unified_repositories import (
    UnifiedRecommendationRepository,
)
from apps.simulated_trading.infrastructure.models import SimulatedAccountModel
from core.exceptions import BusinessLogicError
from core.integration.decision_execution_links import confirm_decision_execution_link

pytestmark = [
    pytest.mark.django_db(transaction=True),
    pytest.mark.skipif(
        settings.SETTINGS_MODULE != "core.settings.critical_postgres_test",
        reason="requires isolated native PostgreSQL for ASH-10 confirmation acceptance",
    ),
]


def _world(
    prefix: str,
) -> tuple[User, SimulatedAccountModel, DecisionExecutionLinkModel]:
    owner = User.objects.create_user(username=f"{prefix}-owner", password="test123")
    account = SimulatedAccountModel.objects.create(
        user=owner,
        account_name=prefix,
        account_type="simulated",
        initial_capital=Decimal("10000.00"),
        current_cash=Decimal("10000.00"),
        current_market_value=Decimal("0.00"),
        total_value=Decimal("10000.00"),
    )
    for suffix, score in (("a", 90.0), ("b", 80.0)):
        UnifiedRecommendationModel.objects.create(
            recommendation_id=f"{prefix}-{suffix}",
            account_id=str(account.pk),
            security_code="000001.SZ",
            side="BUY",
            composite_score=score,
            confidence=0.8,
        )
    link = DecisionExecutionLinkModel.objects.create(
        recommendation_id="",
        transaction_id=1000 + account.pk,
        account_id=str(account.pk),
        security_code="000001.SZ",
        actual_action="buy",
        match_method="ambiguous",
        candidate_recommendation_ids=[f"{prefix}-a", f"{prefix}-b"],
    )
    return owner, account, link


def _run_pair(
    calls: tuple[Callable[[], dict[str, object]], Callable[[], dict[str, object]]],
) -> tuple[list[dict[str, object]], list[Exception]]:
    barrier = Barrier(2)

    def invoke(call: Callable[[], dict[str, object]]) -> dict[str, object]:
        close_old_connections()
        barrier.wait(timeout=10)
        try:
            return call()
        finally:
            connections["default"].close()

    successes: list[dict[str, object]] = []
    errors: list[Exception] = []
    with ThreadPoolExecutor(max_workers=2) as pool:
        futures = [pool.submit(invoke, call) for call in calls]
        for future in futures:
            try:
                successes.append(future.result(timeout=30))
            except Exception as error:  # Test captures the competing business outcome.
                errors.append(error)
    return successes, errors


def test_same_candidate_concurrent_confirmation_is_one_idempotent_terminal_state(
    record_property: Callable[[str, object], None],
) -> None:
    owner, account, link = _world("pg-same")
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT column_name FROM information_schema.columns "
            "WHERE table_name='decision_execution_link' AND column_name IN "
            "('candidate_recommendation_ids','confirmed_by_id','confirmed_at')"
        )
        columns = {row[0] for row in cursor.fetchall()}
    assert columns == {"candidate_recommendation_ids", "confirmed_by_id", "confirmed_at"}

    def confirm() -> dict[str, object]:
        return confirm_decision_execution_link(
            current_user_id=owner.pk,
            is_admin=False,
            link_id=link.pk,
            recommendation_id="pg-same-a",
        )

    successes, errors = _run_pair((confirm, confirm))

    assert errors == []
    assert len(successes) == 2
    assert successes[0] == successes[1]
    link.refresh_from_db()
    recommendation = UnifiedRecommendationModel.objects.get(recommendation_id="pg-same-a")
    assert link.match_method == "manual"
    assert link.confirmed_by_id == owner.pk
    assert recommendation.user_action == "ADOPTED"
    record_property("postgres_database", connection.settings_dict["NAME"])
    record_property("same_candidate_receipts_equal", True)


def test_different_candidate_competition_has_one_winner_and_one_conflict() -> None:
    owner, account, link = _world("pg-different")

    def confirm_a() -> dict[str, object]:
        return confirm_decision_execution_link(
            current_user_id=owner.pk,
            is_admin=False,
            link_id=link.pk,
            recommendation_id="pg-different-a",
        )

    def confirm_b() -> dict[str, object]:
        return confirm_decision_execution_link(
            current_user_id=owner.pk,
            is_admin=False,
            link_id=link.pk,
            recommendation_id="pg-different-b",
        )

    successes, errors = _run_pair((confirm_a, confirm_b))

    assert len(successes) == 1
    assert len(errors) == 1
    assert isinstance(errors[0], BusinessLogicError)
    assert errors[0].code == "EXECUTION_LINK_ALREADY_CONFIRMED"
    link.refresh_from_db()
    assert link.recommendation_id == successes[0]["recommendation_id"]
    adopted = set(
        UnifiedRecommendationModel.objects.filter(user_action="ADOPTED").values_list(
            "recommendation_id", flat=True
        )
    )
    assert adopted == {successes[0]["recommendation_id"]}


def test_outer_rollback_restores_link_and_recommendation() -> None:
    owner, account, link = _world("pg-rollback")
    repository = UnifiedRecommendationRepository()

    class ForceRollback(RuntimeError):
        pass

    with pytest.raises(ForceRollback):
        with transaction.atomic():
            repository.confirm_execution_link(
                link_id=link.pk,
                account_ids=[str(account.pk)],
                actor_user_id=owner.pk,
                recommendation_id="pg-rollback-a",
                confirmed_at=timezone.now(),
            )
            raise ForceRollback

    link.refresh_from_db()
    recommendation = UnifiedRecommendationModel.objects.get(recommendation_id="pg-rollback-a")
    assert link.match_method == "ambiguous"
    assert link.recommendation_id == ""
    assert link.confirmed_by_id is None
    assert recommendation.user_action == "PENDING"


def test_second_link_cannot_create_a_second_terminal_attribution() -> None:
    owner, account, link = _world("pg-second")
    other = DecisionExecutionLinkModel.objects.create(
        recommendation_id="pg-second-b",
        transaction_id=link.transaction_id,
        account_id=link.account_id,
        security_code=link.security_code,
        actual_action="buy",
        match_method="auto",
        candidate_recommendation_ids=["pg-second-b"],
    )
    confirm_decision_execution_link(
        current_user_id=owner.pk,
        is_admin=False,
        link_id=link.pk,
        recommendation_id="pg-second-a",
    )

    with pytest.raises(BusinessLogicError, match="其他推荐"):
        confirm_decision_execution_link(
            current_user_id=owner.pk,
            is_admin=False,
            link_id=other.pk,
            recommendation_id="pg-second-b",
        )

    other.refresh_from_db()
    assert other.match_method == "auto"
    assert other.confirmed_by_id is None
    assert (
        DecisionExecutionLinkModel.objects.filter(
            transaction_id=link.transaction_id, match_method="manual"
        ).count()
        == 1
    )


def test_unique_conflict_rolls_back_ambiguous_source_row() -> None:
    owner, account, link = _world("pg-unique")
    DecisionExecutionLinkModel.objects.create(
        recommendation_id="pg-unique-a",
        transaction_id=link.transaction_id,
        account_id=link.account_id,
        security_code=link.security_code,
        actual_action="buy",
        match_method="auto",
        candidate_recommendation_ids=["pg-unique-a"],
    )

    with pytest.raises(BusinessLogicError) as captured:
        confirm_decision_execution_link(
            current_user_id=owner.pk,
            is_admin=False,
            link_id=link.pk,
            recommendation_id="pg-unique-a",
        )

    assert captured.value.code == "EXECUTION_LINK_CONFIRMATION_CONFLICT"
    link.refresh_from_db()
    assert link.match_method == "ambiguous"
    assert link.recommendation_id == ""
    assert link.confirmed_by_id is None
    assert (
        UnifiedRecommendationModel.objects.get(recommendation_id="pg-unique-a").user_action
        == "PENDING"
    )
