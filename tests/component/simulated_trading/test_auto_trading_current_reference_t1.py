"""Exercise automatic orders through the guarded current-reference ledger path."""

from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from cryptography.fernet import Fernet
from django.conf import settings
from django.contrib.auth import get_user_model
from django.contrib.auth.base_user import AbstractBaseUser
from django.db import DatabaseError, connection, models, transaction
from django.db.models import Model
from django.test import override_settings
from django.urls import reverse
from rest_framework.test import APIClient

import apps.simulated_trading.application.auto_trading_engine as auto_engine_module
import apps.simulated_trading.application.facade as facade_module
import apps.simulated_trading.application.interface_services as interface_services
from apps.config_center.application.runtime_public import activate_runtime_profile_patch
from apps.config_center.infrastructure.models import (
    RuntimeConfigProfileModel,
    RuntimeConfigRevisionModel,
    RuntimeConfigSnapshotModel,
    RuntimeConfigValueModel,
)
from apps.data_center.application.instrument_reference_snapshot import (
    SaveInstrumentReferenceSnapshotUseCase,
)
from apps.data_center.domain.instrument_reference_snapshot import (
    InstrumentReferenceSnapshotContent,
    InstrumentReferenceSnapshotRecord,
)
from apps.data_center.domain.sina_quote_capture import (
    SinaQuoteCapture,
    build_sina_quote_request_url,
    parse_sina_quote_capture,
)
from apps.data_center.infrastructure.instrument_reference_snapshot_repository import (
    DjangoInstrumentReferenceSnapshotRepository,
)
from apps.data_center.infrastructure.models import PriceBarModel
from apps.risk_center.application.trade_guard import PreTradeRiskCheckResult
from apps.risk_center.domain.execution_settlement_v3 import (
    ExecutionSettlementBundleV3,
    SettlementBasis,
    SettlementPolicyV1,
)
from apps.risk_center.domain.execution_submission_v2 import ExecutionSubmissionRuleV2
from apps.risk_center.domain.execution_trading_constraints import (
    AShareExecutionRule,
    ExecutionQuantityConstraint,
    SellOddLotMode,
)
from apps.risk_center.domain.price_submission_range import (
    PriceRoundingMode,
    PriceSubmissionRangeRule,
    PriceSubmissionStage,
)
from apps.risk_center.infrastructure.ashare_execution_rule_repository import (
    DjangoAShareExecutionRuleRepository,
)
from apps.simulated_trading import (
    execution_current_reference_composition as current_reference_module,
)
from apps.simulated_trading import owner_order_submission_composition as order_submission_module
from apps.simulated_trading.application.corporate_action_tax_cash_coverage import (
    TaxCashCoverageStatus,
)
from apps.simulated_trading.application.fee_policy_v2 import (
    CreateFeePolicyVersionUseCase,
    FeePolicyVersionCommand,
)
from apps.simulated_trading.application.ports import PositionExitAdvice
from apps.simulated_trading.domain.auto_trading_outcomes import AutoTradingOutcome
from apps.simulated_trading.domain.execution_current_reference import (
    ExecutionInstrumentIdentityEvidenceV2,
    SimulatedSettlementPlanBindingV3,
)
from apps.simulated_trading.domain.execution_fee_policy_v2 import (
    FeeApplicability,
    FeePolicyAccountScope,
    FeeTransactionCase,
    SimulatedFeePolicyV2,
)
from apps.simulated_trading.domain.execution_settlement_uow import SimulatedTradeSide
from apps.simulated_trading.execution_settlement_composition import (
    build_configured_tax_cash_coverage_reader,
)
from apps.simulated_trading.infrastructure.automatic_trading_invocation_models import (
    AutomaticTradingInvocationModel,
)
from apps.simulated_trading.infrastructure.execution_settlement_plan_binding_repository import (
    build_simulated_trade_execution_receipt,
)
from apps.simulated_trading.infrastructure.fee_policy_v2_repository import (
    DjangoFeePolicyV2Repository,
)
from apps.simulated_trading.infrastructure.models import (
    PositionModel,
    SimulatedAccountModel,
    SimulatedOrderReservationModel,
    SimulatedTradeModel,
)
from apps.simulated_trading.owner_order_submission_composition import (
    SINA_SUBMISSION_POLICIES_KEY,
)
from apps.strategy.application import execution_gateway
from apps.strategy.application.execution_gateway import ExecutionResult, SignalInfo
from shared.config.secrets import get_secrets
from tests.component.data_center.test_instrument_reference_snapshot_repository import (
    persisted_source_snapshot as persisted_source_snapshot,
)
from tests.support.account_authority_generation_flush import (  # noqa: F401
    preserve_account_authority_generation,
)
from tests.support.ash03_auto_calendar_clock_v2 import (
    advance_auto_uow_fixture_clocks,
    advance_auto_uow_fixture_read_clock,
    freeze_auto_uow_fixture_clocks_native,
)
from tests.support.ash03_auto_calendar_fixture import (
    FormalCalendarFixture,
    persist_auto_uow_formal_calendar,
)
from tests.support.ash03_auto_uow_fixture import (
    AutoCurrentReferenceUowFixture,
    _runtime_public_write_clock,
    build_auto_current_reference_uow_fixture,
)
from tests.support.ash07_synthetic_auto_risk import (
    install_synthetic_auto_risk_service,
)
from tests.support.native_postgres_database import assert_native_postgres_test_database
from tests.support.simulated_tax_model_native_account import create_public_nonstaff_tax_owner_seed
from tests.support.simulated_tax_model_native_sources import isolated_task_channels
from tests.unit.risk_center.test_local_simulated_market_provider import (
    _body,
    _policy,
)

pytestmark = pytest.mark.django_db(transaction=True)

AS_OF = datetime(2026, 10, 16, 2, 0, tzinfo=UTC)
KNOWLEDGE_AT = datetime(2026, 10, 16, 1, 59, 50, tzinfo=UTC)
TRADE_DATE = date(2026, 10, 16)
ASSET_CODE = "600000.SH"
SOURCE_CODE = "600000.SH"
ASSET_NAME = "Fixture bank"
SECURITY_ID = "SH.ASH03.AUTO.CALLER"
RULE_SOURCE = "ash03-auto-caller-local-rule"
PRICE_SOURCE = "ash03-auto-caller-historical-bar"
BUY_INVOCATION_KEY = "ash03-auto-qualified-t1-buy"


def _owner_session_client(owner_id: int) -> tuple[APIClient, str]:
    """Authenticate the actual persisted owner through Django Session and CSRF."""

    owner = cast(
        AbstractBaseUser,
        get_user_model()._default_manager.get(pk=owner_id),
    )
    client = APIClient(enforce_csrf_checks=True)
    login_page = client.get(
        reverse("admin:login"),
        secure=True,
        HTTP_ORIGIN="https://testserver",
    )
    assert login_page.status_code == 200
    csrf_token = client.cookies[settings.CSRF_COOKIE_NAME].value
    client.force_login(owner)
    return client, csrf_token


def _post_owner_auto_trading_run(
    client: APIClient,
    csrf_token: str,
    *,
    account_id: int,
    invocation_key: str,
) -> Any:
    """POST the owner-scoped auto-trading API with the exact retry key."""

    response = client.post(
        reverse("api_simulated_trading:auto-trading-run"),
        {"trade_date": TRADE_DATE.isoformat(), "account_ids": [account_id]},
        format="json",
        secure=True,
        HTTP_IDEMPOTENCY_KEY=invocation_key,
        HTTP_X_CSRFTOKEN=csrf_token,
        HTTP_ORIGIN="https://testserver",
    )
    assert response["Content-Type"].startswith("application/json")
    return response


def _post_owner_order_operation(
    client: APIClient,
    csrf_token: str,
    *,
    operation: str,
    account_id: int,
    body: dict[str, object],
    order_key: str | None = None,
) -> Any:
    """POST one real owner order operation with its account and optional key."""

    kwargs: dict[str, object] = {"account_id": account_id}
    if order_key is not None:
        kwargs["order_key"] = order_key
    response = client.post(
        reverse(f"api_simulated_trading:{operation}", kwargs=kwargs),
        body,
        format="json",
        secure=True,
        HTTP_X_CSRFTOKEN=csrf_token,
        HTTP_ORIGIN="https://testserver",
    )
    assert response["Content-Type"].startswith("application/json")
    return response


def _configure_paper_sina_capture(
    monkeypatch: pytest.MonkeyPatch,
    context: _QualifiedCallerContext,
    *,
    configure_policy: bool = True,
    status: str = "00",
    source_time: str = "09:59:59",
    current_price: str = "9.95",
    previous_close: str = "9.98",
) -> list[SinaQuoteCapture]:
    """Configure the real local policy reader and retain one synthetic Sina response."""

    if configure_policy:
        base_rule = context.uow.rule_bundle.execution_submission_v2.execution_rule_v1
        policy = replace(
            _policy(),
            security_id=SECURITY_ID,
            asset_code=ASSET_CODE,
            market=base_rule.market,
            board=base_rule.board,
            effective_from=TRADE_DATE,
            effective_until=TRADE_DATE,
            content_hash="",
        )
        with _runtime_public_write_clock():
            activate_runtime_profile_patch(
                environment="development",
                patch={SINA_SUBMISSION_POLICIES_KEY: {"policies": [policy.to_payload()]}},
                actor="test-owner-auto-stop-loss-source",
                reason="explicit synthetic paper-market fixture",
            )

    captures: list[SinaQuoteCapture] = []

    def capture(asset_code: str) -> SinaQuoteCapture:
        """Return one exact local response body and its independent capture clock."""

        assert asset_code == ASSET_CODE
        request_url = build_sina_quote_request_url(asset_code)
        completed_at = AS_OF - timedelta(milliseconds=100)
        source_body = _body(
            status=status,
            source_date=TRADE_DATE.isoformat(),
            source_time=source_time,
            bid="9.94" if current_price == "9.95" else current_price,
            ask=current_price,
        ).decode("gb18030")
        prefix, remainder = source_body.split('"', maxsplit=1)
        quote_text, suffix = remainder.split('"', maxsplit=1)
        fields = quote_text.split(",")
        fields[2] = previous_close
        fields[3] = current_price
        current_decimal = Decimal(current_price)
        previous_decimal = Decimal(previous_close)
        fields[4] = str(max(previous_decimal, current_decimal))
        fields[5] = str(min(previous_decimal, current_decimal))
        fields[6] = "9.94" if current_price == "9.95" else current_price
        fields[7] = current_price
        response = parse_sina_quote_capture(
            asset_code=asset_code,
            requested_url=request_url,
            final_url=request_url,
            request_started_at=completed_at - timedelta(milliseconds=200),
            response_completed_at=completed_at,
            http_status=200,
            http_date="Fri, 16 Oct 2026 01:59:59 GMT",
            content_type="application/javascript; charset=GB18030",
            charset="GB18030",
            content_encoding=None,
            body=f'{prefix}"{",".join(fields)}"{suffix}'.encode("gb18030"),
        )
        captures.append(response)
        return response

    monkeypatch.setattr(order_submission_module, "capture_sina_quote", capture)
    return captures


@dataclass(frozen=True, slots=True)
class _QualifiedCallerContext:
    """Hold one persisted source selector, formal calendar, and account scope."""

    account: SimulatedAccountModel
    owner_id: int
    source: InstrumentReferenceSnapshotRecord
    calendar: FormalCalendarFixture
    uow: AutoCurrentReferenceUowFixture


@pytest.fixture(autouse=True)
def _freeze_auto_fixture_knowledge_clocks(
    monkeypatch: pytest.MonkeyPatch, django_db_use_migrations: bool
) -> None:
    """Freeze persisted fixture knowledge before source and account fixtures run."""

    if not django_db_use_migrations or connection.vendor != "postgresql":
        pytest.skip("qualified automatic caller proof requires migrated native PostgreSQL")
    assert_native_postgres_test_database()
    assert freeze_auto_uow_fixture_clocks_native(monkeypatch) == KNOWLEDGE_AT


@pytest.fixture
def _clear_runtime_profile_history(
    _freeze_auto_fixture_knowledge_clocks: None,
) -> Iterator[None]:
    """Isolate G7 profile history after the native-test-database guard.

    Limited-app UOW flushes can leave Config Center profile rows while this
    fixture rebuilds the current reference profile at its historical cutoff.
    Clear only participating profile-history tables before and after that setup.
    """

    del _freeze_auto_fixture_knowledge_clocks

    def clear_rows() -> None:
        RuntimeConfigValueModel._default_manager.all().delete()
        RuntimeConfigRevisionModel._default_manager.all().delete()
        RuntimeConfigSnapshotModel._default_manager.all().delete()
        RuntimeConfigProfileModel._default_manager.all().delete()

    clear_rows()
    try:
        yield
    finally:
        clear_rows()


@pytest.fixture
def qualified_caller_context(
    monkeypatch: pytest.MonkeyPatch,
    _clear_runtime_profile_history: None,
    persisted_source_snapshot: tuple[
        DjangoInstrumentReferenceSnapshotRepository,
        InstrumentReferenceSnapshotContent,
    ],
) -> _QualifiedCallerContext:
    """Persist exact local evidence and compose real readers without using providers."""

    del _clear_runtime_profile_history
    source_repository, source_content = persisted_source_snapshot
    source_record = SaveInstrumentReferenceSnapshotUseCase(source_repository).execute(
        source_content
    )
    classification = source_content.classify_security(SOURCE_CODE)
    assert classification is not None
    assert classification.blocked_reason is None
    assert classification.rule_market is not None
    assert classification.board is not None

    calendar = persist_auto_uow_formal_calendar(
        as_of=AS_OF,
        exchange=classification.source_exchange,
        timezone_name="Asia/Shanghai",
        advance_clock=lambda: advance_auto_uow_fixture_read_clock(monkeypatch, as_of=AS_OF),
    )
    assert calendar.market_session == TRADE_DATE
    assert calendar.next_open_session == date(2026, 10, 19)

    with (
        isolated_task_channels(),
        override_settings(ROOT_URLCONF="tests.support.ash07_owner_source_test_urls"),
        monkeypatch.context() as account_setup,
    ):
        account_setup.setenv("AGOMTRADEPRO_ENCRYPTION_KEY", Fernet.generate_key().decode("ascii"))
        get_secrets.cache_clear()
        try:
            owner_seed = create_public_nonstaff_tax_owner_seed(as_of=AS_OF)
        finally:
            get_secrets.cache_clear()
    account = owner_seed.account
    owner_id = owner_seed.owner.pk
    assert type(account.pk) is int
    assert type(owner_id) is int

    bundle = _seed_rule_bundle(
        security_id=SECURITY_ID,
        market=classification.rule_market,
        board=classification.board,
    )
    _seed_fee_policy(
        account_id=account.pk,
        market=classification.rule_market,
        board=classification.board,
    )
    _seed_historical_price()

    settings_module = str(os.environ.get("DJANGO_SETTINGS_MODULE") or "").strip()
    runtime_environment = "production" if settings_module.endswith(".production") else "development"
    uow = build_auto_current_reference_uow_fixture(
        source_snapshot=source_record,
        account_id=account.pk,
        user_id=owner_id,
        security_id=SECURITY_ID,
        asset_code=ASSET_CODE,
        source_code=SOURCE_CODE,
        runtime_environment=runtime_environment,
        exchange_timezone="Asia/Shanghai",
        as_of=AS_OF,
    )
    assert uow.as_of == AS_OF
    identity = uow.read_identity_evidence()
    assert type(identity) is ExecutionInstrumentIdentityEvidenceV2
    identity.validate_at(as_of=AS_OF)
    assert identity.selection.purpose == "normal_simulated_current_reference"
    assert identity.source_evidence.source_observed_at is None
    assert identity.source_evidence.source_available_at is None
    assert identity.source_evidence.must_not_use_for_decision is True
    assert identity.source_evidence.must_not_execute is True
    assert uow.market_session == TRADE_DATE
    assert uow.rule_bundle.content_hash == bundle.content_hash
    # Risk sizing uses the explicitly synthetic historical position mark; the
    # separate stop-loss/order quote remains the capture configured per case.
    install_synthetic_auto_risk_service(
        monkeypatch=monkeypatch,
        account_id=account.pk,
        owner_id=owner_id,
        asset_code=ASSET_CODE,
        security_id=SECURITY_ID,
        valuation_price=Decimal("100.0000"),
        as_of=AS_OF,
        business_date=TRADE_DATE,
        execution_session=calendar.market_session,
    )

    advance_auto_uow_fixture_clocks(monkeypatch, as_of=AS_OF)
    return _QualifiedCallerContext(
        account=account,
        owner_id=owner_id,
        source=source_record,
        calendar=calendar,
        uow=uow,
    )


class _OneAssetPoolRepository:
    """Expose one synthetic candidate while keeping the production Engine caller."""

    def list_investable_assets(
        self,
        asset_type: str,
        min_score: float,
        limit: int,
    ) -> list[dict[str, object]]:
        """Return one candidate only for the expected bounded equity query."""

        assert (asset_type, min_score, limit) == ("equity", 60.0, 20)
        return [
            {
                "asset_code": ASSET_CODE,
                "asset_name": ASSET_NAME,
                "asset_type": "equity",
                "score": 100.0,
            }
        ]

    def get_latest_pool_type(self, asset_code: str) -> str | None:
        """Return the exact fixture-owned pool category."""

        assert asset_code == ASSET_CODE
        return "investable"

    def summarize_pool_counts(self, asset_type: str | None = None) -> dict[str, int]:
        """Return the minimal summary consumed by the application service."""

        del asset_type
        return {"investable": 1, "prohibited": 0, "watch": 0, "candidate": 0}


class _NoCandidatePoolRepository:
    """Return no BUY work for the SELL rollback cases."""

    def list_investable_assets(
        self,
        asset_type: str,
        min_score: float,
        limit: int,
    ) -> list[dict[str, object]]:
        """Return an empty owned pool for the exact Engine request."""

        assert (asset_type, min_score, limit) == ("equity", 60.0, 20)
        return []

    def get_latest_pool_type(self, asset_code: str) -> str | None:
        """No candidate asset has a pool category in the SELL cases."""

        del asset_code
        return None

    def summarize_pool_counts(self, asset_type: str | None = None) -> dict[str, int]:
        """Return a stable empty-pool summary."""

        del asset_type
        return {"investable": 0, "prohibited": 0, "watch": 0, "candidate": 0}


class _ValidSignalRepository:
    """Supply one explicit synthetic BUY signal to the actual pool query service."""

    def get_valid_signal_summaries(
        self,
        asset_codes: list[str] | None = None,
    ) -> list[dict[str, object]]:
        """Return an exact signal for the requested fixture security."""

        if asset_codes is not None and ASSET_CODE not in asset_codes:
            return []
        return [{"asset_code": ASSET_CODE, "signal_id": 7201, "logic_desc": "fixture"}]

    def get_signal_snapshot(self, signal_id: int) -> dict[str, object] | None:
        """Return a valid row only for the fixture's signal id."""

        return {"signal_id": signal_id, "is_valid": True} if signal_id == 7201 else None

    def get_signal_invalidation_payload(self, signal_id: int) -> tuple[str | None, str]:
        """Report no invalidation for the exact owned signal."""

        assert signal_id == 7201
        return None, ""


class _EmptySignalRepository:
    """Keep the SELL cases free of any follow-up BUY candidate."""

    def get_valid_signal_summaries(
        self,
        asset_codes: list[str] | None = None,
    ) -> list[dict[str, object]]:
        """Return no signals after the empty pool read."""

        del asset_codes
        return []

    def get_signal_snapshot(self, signal_id: int) -> dict[str, object] | None:
        """No signal snapshot exists in these SELL-only cases."""

        del signal_id
        return None

    def get_signal_invalidation_payload(self, signal_id: int) -> tuple[str | None, str]:
        """No signal invalidation exists in these SELL-only cases."""

        del signal_id
        return None, ""


class _PassingRiskPolicyReader:
    """Replace only the independent pre-trade policy result for one BUY case."""

    def execute(
        self,
        *,
        account_id: int,
        symbol: str,
        side: str,
        quantity: float,
        price: float,
        account_equity: float,
        total_position_value: float,
        cash_balance: float | None = None,
        current_symbol_position_value: float = 0.0,
    ) -> PreTradeRiskCheckResult:
        """Pass only the exact, predeclared fixture order and account snapshot."""

        assert account_id > 0
        assert symbol == ASSET_CODE
        assert side == "buy"
        assert quantity == 200.0
        assert price == 100.0
        assert account_equity == 100_000.0
        assert total_position_value == 0.0
        assert cash_balance == 100_000.0
        assert current_symbol_position_value == 0.0
        return PreTradeRiskCheckResult(passed=True)


class _StrategyBinding:
    """Represent a real account with either no strategy or one selected strategy."""

    def __init__(self, strategy_id: int | None) -> None:
        """Bind a deterministic strategy selection for the caller branch."""

        self._strategy_id = strategy_id

    def get_active_strategy_id(self, account_id: int) -> int | None:
        """Return the test's strategy choice for the persisted account."""

        assert account_id > 0
        return self._strategy_id


class _NeverSellAdvisor:
    """Return no upstream advice so the Engine's local stop-loss rule can run."""

    def get_exit_advices(
        self,
        account_id: int,
        positions: list[object],
        as_of_date: date,
    ) -> list[PositionExitAdvice]:
        """Return no advice for the exact fixture account and session."""

        assert account_id > 0
        assert as_of_date == TRADE_DATE
        assert all(getattr(position, "asset_code", None) == ASSET_CODE for position in positions)
        return []


class _AlwaysSellAdvisor:
    """Supply one exact legacy exit advice while leaving the Engine and writer real."""

    def get_exit_advices(
        self,
        account_id: int,
        positions: list[object],
        as_of_date: date,
    ) -> list[PositionExitAdvice]:
        """Request the full existing fixture holding at the current run date."""

        assert account_id > 0
        assert as_of_date == TRADE_DATE
        assert positions
        return [
            PositionExitAdvice(
                asset_code=ASSET_CODE,
                should_exit=True,
                reason_code="ASH03_AUTO_SELL_ROLLBACK",
                reason_text="fixture-owned legacy sell advice",
                source="tests.component.simulated_trading",
            )
        ]


class _OneSellStrategyGateway:
    """Return one typed strategy SELL signal for the alternate actual Engine path."""

    def execute_for_account(
        self,
        *,
        strategy_id: int,
        account_id: int,
        as_of_date: date,
    ) -> ExecutionResult:
        """Return one full-position signal for the fixture strategy and session."""

        assert strategy_id == 91
        assert account_id > 0
        assert as_of_date == TRADE_DATE
        return ExecutionResult(
            success=True,
            signals=[
                SignalInfo(
                    signal_id=None,
                    asset_code=ASSET_CODE,
                    asset_name=ASSET_NAME,
                    action="sell",
                    quantity=1000,
                    confidence=1.0,
                    reason="fixture strategy sell",
                )
            ],
        )


def _build_real_auto_caller(
    monkeypatch: pytest.MonkeyPatch,
    *,
    include_buy_candidate: bool,
    strategy_id: int | None,
    legacy_exit: bool,
) -> None:
    """Replace upstream pool, signal, risk, and advice reads only."""

    pool_factory: Callable[[], object] = (
        _OneAssetPoolRepository if include_buy_candidate else _NoCandidatePoolRepository
    )
    signal_factory: Callable[[], object] = (
        _ValidSignalRepository if include_buy_candidate else _EmptySignalRepository
    )
    monkeypatch.setattr(interface_services, "get_asset_pool_query_repository", pool_factory)
    monkeypatch.setattr(interface_services, "get_signal_repository", signal_factory)
    monkeypatch.setattr(auto_engine_module, "EvaluatePreTradeRiskUseCase", _PassingRiskPolicyReader)
    monkeypatch.setattr(
        facade_module,
        "get_simulated_trading_facade",
        lambda: _StrategyBinding(strategy_id),
    )
    monkeypatch.setattr(
        interface_services,
        "build_decision_rhythm_exit_advisor",
        lambda: _AlwaysSellAdvisor() if legacy_exit else _NeverSellAdvisor(),
    )
    if strategy_id is not None:
        monkeypatch.setattr(
            execution_gateway,
            "get_strategy_execution_gateway",
            lambda: _OneSellStrategyGateway(),
        )


def _create_account(
    *,
    current_market_value: Decimal = Decimal("0.00"),
    total_value: Decimal = Decimal("100000.00"),
) -> SimulatedAccountModel:
    """Create one complete simulated account for real repository and owner reads."""

    owner = get_user_model()._default_manager.create_user(username=f"ash03-auto-{uuid4().hex}")
    account = SimulatedAccountModel._default_manager.create(
        user=owner,
        account_name=f"ASH03 Auto {uuid4().hex[:12]}",
        account_type="simulated",
        initial_capital=Decimal("100000.00"),
        current_cash=Decimal("100000.00"),
        cash_known=True,
        cash_reconciliation_status="simulated_ledger",
        current_market_value=current_market_value,
        total_value=total_value,
        max_position_pct=20.0,
        max_total_position_pct=95.0,
        auto_trading_enabled=True,
        is_active=True,
    )
    assert account.cash_known is True
    assert account.cash_reconciliation_status == "simulated_ledger"
    return account


class _FixedRiskClock:
    """Return the fixture's exact Risk V3 knowledge-write timestamp."""

    def now(self) -> datetime:
        """Return the UTC instant preceding the execution cutoff."""

        return KNOWLEDGE_AT


def _seed_rule_bundle(
    *,
    security_id: str,
    market: str,
    board: str,
    price_tick: Decimal = Decimal("0.01"),
) -> ExecutionSettlementBundleV3:
    """Persist an exact test-only Risk V3 rule bundle at its supplied price tick."""

    rule_id = f"ash03-auto-rule-{uuid4().hex}"
    source_available_at = AS_OF - timedelta(hours=1)
    effective_from = AS_OF - timedelta(minutes=30)
    valid_until = AS_OF + timedelta(days=30)
    base_rule = AShareExecutionRule(
        rule_id=rule_id,
        rule_version="1",
        security_id=security_id,
        market=market,
        board=board,
        buy_quantity=ExecutionQuantityConstraint(
            minimum=Decimal("100"), step=Decimal("100"), maximum=Decimal("100000")
        ),
        sell_quantity=ExecutionQuantityConstraint(
            minimum=Decimal("100"), step=Decimal("100"), maximum=Decimal("100000")
        ),
        sell_odd_lot_mode=SellOddLotMode.FORBID,
        price_tick=price_tick,
        rule_source_id=RULE_SOURCE,
        rule_source_version="fixture-v1",
        rule_source_hash="a" * 64,
        source_observed_at=AS_OF - timedelta(hours=2),
        source_available_at=source_available_at,
        effective_from=effective_from,
        valid_until=valid_until,
    )
    submission_rule = ExecutionSubmissionRuleV2(
        execution_rule_v1=base_rule,
        price_submission_range=PriceSubmissionRangeRule(
            market=market,
            board=board,
            price_tick=price_tick,
            buy_deviation_ratio=Decimal("0.02"),
            sell_deviation_ratio=Decimal("0.02"),
            buy_widening_ticks=10,
            sell_widening_ticks=10,
            minimum_distance_ticks=1,
            lower_floor_ticks=1,
            rounding_mode=PriceRoundingMode.HALF_UP,
        ),
        allowed_stages=(PriceSubmissionStage.CONTINUOUS,),
    )
    policy = SettlementPolicyV1(
        policy_id=f"{rule_id}-settlement",
        policy_version="1",
        security_id=security_id,
        market=market,
        board=board,
        settlement_basis=SettlementBasis.CN_OPEN_MARKET_SESSIONS,
        settlement_lag_sessions=1,
        bound_execution_rule_v2_hash=submission_rule.content_hash,
        source_id=f"{rule_id}-source",
        source_version="fixture-v1",
        source_hash="b" * 64,
        source_observed_at=AS_OF - timedelta(hours=2),
        source_available_at=source_available_at,
        effective_from=effective_from,
        valid_until=valid_until,
    )
    bundle = ExecutionSettlementBundleV3(
        bundle_id=f"{rule_id}-bundle",
        bundle_version="1",
        execution_submission_v2=submission_rule,
        settlement_policy_v1=policy,
    )
    imported = DjangoAShareExecutionRuleRepository(
        clock=_FixedRiskClock()
    ).import_settlement_bundles(bundles=(bundle,))
    assert imported.inserted_count == 1
    return bundle


def _seed_fee_policy(*, account_id: int, market: str, board: str) -> None:
    """Persist one exact BUY and SELL Fee V2 policy through its public use case."""

    applicability = FeeApplicability.APPLIES
    cases = tuple(
        FeeTransactionCase(
            asset_type="equity",
            market=market,
            board=board,
            side=side,
            commission=applicability,
            transfer_fee=applicability,
            stamp_duty=(
                applicability
                if side is SimulatedTradeSide.SELL
                else FeeApplicability.NOT_APPLICABLE
            ),
            slippage=applicability,
        )
        for side in (SimulatedTradeSide.BUY, SimulatedTradeSide.SELL)
    )
    token = uuid4().hex
    command = FeePolicyVersionCommand(
        config_name=f"ASH03 auto Fee {token[:20]}",
        asset_type="equity",
        commission_rate_buy=0.0003,
        commission_rate_sell=0.0003,
        min_commission=5.0,
        stamp_duty_rate=0.0005,
        transfer_fee_rate=0.00002,
        min_transfer_fee=0.0,
        slippage_rate=0.001,
        policy_id=f"ash03-auto-fee-{token}",
        policy_version=1,
        account_scope=FeePolicyAccountScope.ALL_SIMULATED_ACCOUNTS,
        effective_from=AS_OF - timedelta(days=1),
        valid_until=AS_OF + timedelta(days=30),
        transaction_cases=cases,
        description="fixture-owned exact cases for a qualified automatic caller",
    )
    policy = CreateFeePolicyVersionUseCase(
        repository=DjangoFeePolicyV2Repository(using="default"),
    ).execute(command)
    assert policy.policy_id == command.policy_id
    assert policy.recorded_at <= AS_OF
    assert account_id > 0


def _seed_historical_price() -> None:
    """Persist an exact same-session historical bar used by the real price service."""

    PriceBarModel._default_manager.create(
        asset_code=ASSET_CODE,
        bar_date=TRADE_DATE,
        freq="1d",
        adjustment="none",
        open=Decimal("100.0000"),
        high=Decimal("100.0000"),
        low=Decimal("100.0000"),
        close=Decimal("100.0000"),
        volume=Decimal("1000000.00"),
        amount=Decimal("100000000.00"),
        source=PRICE_SOURCE,
        quality_status="accepted",
    )


def _persist_sell_position(account: SimulatedAccountModel) -> PositionModel:
    """Create a fully known, exactly sellable prior holding for caller cases."""

    return PositionModel._default_manager.create(
        account=account,
        asset_code=ASSET_CODE,
        asset_name=ASSET_NAME,
        asset_type="equity",
        quantity=Decimal("1000.000000"),
        available_quantity=Decimal("1000.000000"),
        available_quantity_known=True,
        avg_cost=Decimal("90.0000"),
        total_cost=Decimal("90000.00"),
        cost_basis_known=True,
        current_price=Decimal("100.0000"),
        market_value=Decimal("100000.00"),
        valuation_known=True,
        unrealized_pnl=Decimal("10000.00"),
        unrealized_pnl_pct=11.1111,
        first_buy_date=TRADE_DATE - timedelta(days=1),
        first_buy_date_known=True,
    )


def _persist_stop_loss_position(account: SimulatedAccountModel) -> PositionModel:
    """Persist a known loss that crosses the owner's configured stop threshold."""

    account.current_market_value = Decimal("100000.00")
    account.total_value = Decimal("200000.00")
    account.stop_loss_pct = 10.0
    account.save(update_fields=("current_market_value", "total_value", "stop_loss_pct"))
    position = _persist_sell_position(account)
    position.avg_cost = Decimal("125.0000")
    position.total_cost = Decimal("125000.00")
    position.unrealized_pnl = Decimal("-25000.00")
    position.unrealized_pnl_pct = -20.0
    position.save(update_fields=("avg_cost", "total_cost", "unrealized_pnl", "unrealized_pnl_pct"))
    return position


def _owner_http_account_result(payload: dict[str, Any], account_id: int) -> dict[str, Any]:
    """Return the serialized result for one exact account in the HTTP response."""

    results = payload.get("results")
    assert type(results) is dict
    account_result = results.get(str(account_id))
    assert type(account_result) is dict
    return account_result


@pytest.mark.parametrize("caller", ["account_stop_loss", "strategy"])
def test_owner_http_positive_sell_uses_real_uow_and_replays_without_duplicate(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
    caller: str,
) -> None:
    """Execute a persisted owner's stop-loss or strategy SELL through HTTP and replay."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    assert account.is_active is True
    assert account.auto_trading_enabled is True
    position = _persist_stop_loss_position(account)
    assert account.stop_loss_pct == 10.0
    assert position.valuation_known is True
    assert position.cost_basis_known is True
    assert position.avg_cost == Decimal("125.0000")
    assert position.total_cost == Decimal("125000.00")
    assert position.unrealized_pnl == Decimal("-25000.00")
    assert position.unrealized_pnl_pct == -20.0

    paper_captures: list[SinaQuoteCapture] = []
    if caller == "account_stop_loss":
        paper_captures = _configure_paper_sina_capture(monkeypatch, qualified_caller_context)

    strategy_id = 91 if caller == "strategy" else None
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=strategy_id,
        legacy_exit=False,
    )
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)
    invocation_key = f"ash03-owner-http-sell-{caller}-{uuid4().hex}"

    first_response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )
    assert first_response.status_code == 200, first_response.content
    first_payload = first_response.json()
    first_account_result = _owner_http_account_result(first_payload, account_id)
    assert first_payload["outcome"] == "success"
    assert first_payload["stored"] == 1
    assert first_payload["summary"]["total_sell_count"] == 1
    assert first_account_result["outcome"] == "success"
    assert first_account_result["sell_count"] == 1
    assert first_account_result["confirmed_trade_count"] == 1
    assert first_account_result["stored"] == 1
    assert first_account_result["issues"] == []

    invocation = AutomaticTradingInvocationModel._default_manager.get(
        namespace=f"http:user:{qualified_caller_context.owner_id}",
        invocation_key=invocation_key,
    )
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.request_payload["account_ids"] == [account_id]
    assert invocation.trade_date == TRADE_DATE
    assert invocation.account_ids == [account_id]
    assert invocation.outcome_payload is not None

    trade = SimulatedTradeModel._default_manager.get(
        account_id=account_id,
        asset_code=ASSET_CODE,
        action="sell",
    )
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 1
    assert trade.status == "executed"
    assert trade.quantity == Decimal("1000.000000")
    expected_price = Decimal("9.9500") if caller == "account_stop_loss" else Decimal("100.0000")
    expected_amount = Decimal("9950.00") if caller == "account_stop_loss" else Decimal("100000.00")
    expected_commission = Decimal("5.00") if caller == "account_stop_loss" else Decimal("30.00")
    expected_transfer_fee = Decimal("0.20") if caller == "account_stop_loss" else Decimal("2.00")
    expected_stamp_duty = Decimal("4.98") if caller == "account_stop_loss" else Decimal("50.00")
    expected_slippage = Decimal("9.95") if caller == "account_stop_loss" else Decimal("100.00")
    expected_total_cost = Decimal("20.13") if caller == "account_stop_loss" else Decimal("182.00")
    expected_cash = Decimal("109929.87") if caller == "account_stop_loss" else Decimal("199818.00")
    assert trade.price == expected_price
    assert trade.amount == expected_amount
    assert trade.order_date == TRADE_DATE
    assert trade.execution_date == TRADE_DATE
    assert trade.idempotency_key == f"auto:{invocation.invocation_id.hex}:1:sell"
    assert trade.request_payload_hash is not None
    assert trade.fee_amounts_known is True
    assert trade.commission == expected_commission
    assert trade.transfer_fee == expected_transfer_fee
    assert trade.stamp_duty == expected_stamp_duty
    assert trade.slippage == expected_slippage
    assert trade.total_cost == expected_total_cost
    expected_pnl = Decimal("-115070.13") if caller == "account_stop_loss" else Decimal("-25182.00")
    assert trade.realized_pnl == expected_pnl
    assert trade.cost_basis_known is True
    assert trade.settlement_market_session == TRADE_DATE
    assert trade.settlement_plan_binding_version == 3
    assert trade.settlement_status is None
    assert trade.settlement_release_date is None
    if caller == "account_stop_loss":
        assert "账户止损" in trade.reason

    receipt = build_simulated_trade_execution_receipt(trade)
    assert receipt.trade_id == trade.pk
    assert receipt.account_id == account_id
    assert receipt.idempotency_key == trade.idempotency_key
    assert receipt.request_payload_hash == trade.request_payload_hash
    assert receipt.side is SimulatedTradeSide.SELL
    assert receipt.asset_code == ASSET_CODE
    assert receipt.quantity == Decimal("1000.000000")
    assert receipt.price == expected_price
    assert receipt.amount == expected_amount
    assert receipt.commission == expected_commission
    assert receipt.transfer_fee == expected_transfer_fee
    assert receipt.stamp_duty == expected_stamp_duty
    assert receipt.slippage == expected_slippage
    assert receipt.total_cost == expected_total_cost
    assert receipt.settlement_status is None
    assert receipt.settlement_release_date is None
    assert receipt.replayed is False

    binding = SimulatedSettlementPlanBindingV3.from_payload(trade.settlement_plan_binding_payload)
    assert binding.content_hash == trade.settlement_plan_binding_hash
    source_evidence = binding.identity_evidence.source_evidence
    assert binding.identity_evidence.selection.purpose == "normal_simulated_current_reference"
    assert source_evidence.source_observed_at is None
    assert source_evidence.source_available_at is None
    assert source_evidence.must_not_use_for_decision is True
    assert source_evidence.must_not_execute is True
    if caller == "account_stop_loss":
        assert len(paper_captures) == 1
        quote = paper_captures[0].quote
        assert quote is not None
        assert quote.asset_code == ASSET_CODE
        assert quote.last_price == Decimal("9.95")
        assert quote.source_observed_at == AS_OF - timedelta(seconds=1)
        market_audit = binding.local_market_audit
        assert market_audit is not None
        audit_payload = market_audit.to_payload()
        evidence = cast(dict[str, Any], audit_payload["evidence"])
        assert evidence["schema"] == "local-simulated-stop-loss-market-audit.v1"
        assert evidence["purpose"] == "local_simulation_only"
        retained_source = cast(dict[str, Any], evidence["retained_source"])
        capture_payload = cast(dict[str, Any], retained_source["capture"])
        assert capture_payload["body_sha256"] == paper_captures[0].body_sha256
        market_bundle = cast(dict[str, Any], evidence["market_bundle"])
        assert market_bundle["purpose"] == "local_simulation_only"
        assert market_bundle["market_available_at_basis"] == (
            "local_response_completed_at_not_vendor_published_at"
        )
        qualification = cast(dict[str, Any], evidence["qualification"])
        assert qualification["purpose"] == "local_simulation_only"
        assert qualification["decision_scope"] == "automatic_account_stop_loss"
        assert qualification["freshness"] == "fresh"
        assert qualification["reliability"] == "vendor_reported_with_explicit_simulation_policy"
        assert qualification["must_not_use_for_decision"] is True
        assert qualification["must_not_execute"] is True
        assert qualification["execution_authority"] is False
        assert qualification["global_identity_restrictions"] == {
            "must_not_use_for_decision": True,
            "must_not_execute": True,
        }
        assert qualification["local_market_permission"] == {
            "purpose": "local_simulation_only",
            "must_not_use_for_decision": False,
            "must_not_execute": True,
            "execution_authority": False,
        }

    assert not PositionModel._default_manager.filter(
        account_id=account_id,
        asset_code=ASSET_CODE,
    ).exists()
    account.refresh_from_db()
    assert account.current_cash == expected_cash
    assert account.current_market_value == Decimal("0.00")
    assert account.total_value == expected_cash
    assert account.current_cash + account.current_market_value == account.total_value
    assert account.total_trades == 1
    assert account.winning_trades == 0

    replay_response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )
    assert replay_response.status_code == 200, replay_response.content
    assert replay_response.json() == first_payload
    assert len(paper_captures) == (1 if caller == "account_stop_loss" else 0)
    invocation.refresh_from_db()
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.account_ids == [account_id]
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 1
    replayed_trade = SimulatedTradeModel._default_manager.get(pk=trade.pk)
    assert replayed_trade.idempotency_key == f"auto:{invocation.invocation_id.hex}:1:sell"
    assert replayed_trade.realized_pnl == trade.realized_pnl
    assert replayed_trade.cost_basis_known is True
    assert replayed_trade.settlement_market_session == TRADE_DATE
    assert not PositionModel._default_manager.filter(
        account_id=account_id,
        asset_code=ASSET_CODE,
    ).exists()
    account.refresh_from_db()
    assert account.current_cash == expected_cash
    assert account.current_market_value == Decimal("0.00")
    assert account.total_value == expected_cash
    assert account.total_trades == 1
    assert account.winning_trades == 0


def test_owner_http_stop_loss_uses_recovered_sina_price_instead_of_stale_mark(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
) -> None:
    """A recovered source quote must suppress a stop-loss based on an old mark."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    position = _persist_sell_position(account)
    account.stop_loss_pct = 10.0
    account.current_market_value = Decimal("80000.00")
    account.total_value = Decimal("180000.00")
    account.save(update_fields=("stop_loss_pct", "current_market_value", "total_value"))
    position.avg_cost = Decimal("100.0000")
    position.total_cost = Decimal("100000.00")
    position.current_price = Decimal("80.0000")
    position.market_value = Decimal("80000.00")
    position.unrealized_pnl = Decimal("-20000.00")
    position.unrealized_pnl_pct = -20.0
    position.save(
        update_fields=(
            "avg_cost",
            "total_cost",
            "current_price",
            "market_value",
            "unrealized_pnl",
            "unrealized_pnl_pct",
        )
    )
    captures = _configure_paper_sina_capture(
        monkeypatch,
        qualified_caller_context,
        current_price="95.00",
        previous_close="100.00",
    )
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=None,
        legacy_exit=False,
    )
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)
    invocation_key = f"ash03-owner-http-recovered-stop-loss-{uuid4().hex}"

    first_response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )
    assert first_response.status_code == 200, first_response.content
    first_payload = first_response.json()
    first_result = _owner_http_account_result(first_payload, account_id)
    assert first_result["sell_count"] == 0
    assert first_result["confirmed_trade_count"] == 0
    assert first_result["stored"] == 0
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 0
    assert len(captures) == 1
    quote = captures[0].quote
    assert quote is not None
    assert quote.last_price == Decimal("95.00")
    assert quote.source_observed_at == AS_OF - timedelta(seconds=1)

    position.refresh_from_db()
    account.refresh_from_db()
    assert position.quantity == Decimal("1000.000000")
    assert position.available_quantity == Decimal("1000.000000")
    assert position.current_price == Decimal("80.0000")
    assert position.market_value == Decimal("80000.00")
    assert account.current_cash == Decimal("100000.00")
    assert account.current_market_value == Decimal("80000.00")
    assert account.total_value == Decimal("180000.00")
    assert account.total_trades == 0

    replay = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )
    assert replay.status_code == 200, replay.content
    assert replay.json() == first_payload
    assert len(captures) == 1
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 0
    position.refresh_from_db()
    account.refresh_from_db()
    assert position.quantity == Decimal("1000.000000")
    assert account.current_cash == Decimal("100000.00")
    assert account.current_market_value == Decimal("80000.00")
    assert account.total_value == Decimal("180000.00")
    assert account.total_trades == 0


def test_owner_http_stop_loss_rejects_foreign_account_before_quote_capture(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
) -> None:
    """Owner scope rejection must happen before the stop-loss market provider runs."""

    captures = _configure_paper_sina_capture(monkeypatch, qualified_caller_context)
    foreign_account = _create_account()
    foreign_position = _persist_stop_loss_position(foreign_account)
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)
    invocation_key = f"ash03-owner-http-foreign-stop-loss-{uuid4().hex}"

    response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=foreign_account.pk,
        invocation_key=invocation_key,
    )

    assert response.status_code == 403, response.content
    assert response.json()["code"] == "AUTO_TRADING_SCOPE_REJECTED"
    assert captures == []
    assert SimulatedTradeModel._default_manager.filter(account_id=foreign_account.pk).count() == 0
    foreign_account.refresh_from_db()
    foreign_position.refresh_from_db()
    assert foreign_account.current_cash == Decimal("100000.00")
    assert foreign_account.current_market_value == Decimal("100000.00")
    assert foreign_account.total_value == Decimal("200000.00")
    assert foreign_account.total_trades == 0
    assert foreign_position.quantity == Decimal("1000.000000")
    assert foreign_position.available_quantity == Decimal("1000.000000")


@pytest.mark.parametrize(
    ("late_change", "expected_issue_code"),
    [
        ("threshold_removed", "AUTO_STOP_LOSS_THRESHOLD_INVALID"),
        ("threshold_zero", "AUTO_STOP_LOSS_THRESHOLD_INVALID"),
        ("cost_basis", "AUTO_STOP_LOSS_TRIGGER_NO_LONGER_MET"),
        ("position_quantity", "AUTO_STOP_LOSS_POSITION_CHANGED"),
    ],
)
def test_owner_http_stop_loss_rechecks_locked_trigger_after_quote_capture(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
    late_change: str,
    expected_issue_code: str,
) -> None:
    """Stop-loss execution blocks when locked trigger inputs change after capture."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    assert account.auto_trading_enabled is True
    position = _persist_stop_loss_position(account)
    assert account.stop_loss_pct == 10.0
    captures = _configure_paper_sina_capture(monkeypatch, qualified_caller_context)
    original_capture = order_submission_module.capture_sina_quote
    post_capture_state: list[tuple[object, ...]] = []

    def capture_then_change_locked_inputs(asset_code: str) -> SinaQuoteCapture:
        """Change one persisted trigger fact after Engine read it, before UOW lock."""

        capture = original_capture(asset_code)
        selected_account = SimulatedAccountModel._default_manager.get(pk=account_id)
        selected_position = PositionModel._default_manager.get(
            account_id=account_id,
            asset_code=ASSET_CODE,
        )
        if late_change == "threshold_removed":
            selected_account.stop_loss_pct = None
            selected_account.save(update_fields=("stop_loss_pct",))
        elif late_change == "threshold_zero":
            selected_account.stop_loss_pct = 0.0
            selected_account.save(update_fields=("stop_loss_pct",))
        elif late_change == "cost_basis":
            selected_position.avg_cost = Decimal("9.0000")
            selected_position.total_cost = Decimal("9000.00")
            selected_position.unrealized_pnl = Decimal("91000.00")
            selected_position.unrealized_pnl_pct = 1011.1111
            selected_position.save(
                update_fields=(
                    "avg_cost",
                    "total_cost",
                    "unrealized_pnl",
                    "unrealized_pnl_pct",
                )
            )
        elif late_change == "position_quantity":
            selected_position.quantity = Decimal("1100.000000")
            selected_position.available_quantity = Decimal("1100.000000")
            selected_position.total_cost = Decimal("137500.00")
            selected_position.market_value = Decimal("110000.00")
            selected_position.unrealized_pnl = Decimal("-27500.00")
            selected_position.save(
                update_fields=(
                    "quantity",
                    "available_quantity",
                    "total_cost",
                    "market_value",
                    "unrealized_pnl",
                )
            )
            selected_account.current_market_value = Decimal("110000.00")
            selected_account.total_value = Decimal("210000.00")
            selected_account.save(update_fields=("current_market_value", "total_value"))
        else:
            raise AssertionError(f"unexpected late-change case {late_change!r}")

        selected_account.refresh_from_db()
        selected_position.refresh_from_db()
        post_capture_state.append(
            (
                selected_account.current_cash,
                selected_account.current_market_value,
                selected_account.total_value,
                selected_account.total_trades,
                selected_account.auto_trading_enabled,
                selected_account.stop_loss_pct,
                selected_position.quantity,
                selected_position.available_quantity,
                selected_position.available_quantity_known,
                selected_position.avg_cost,
                selected_position.total_cost,
                selected_position.current_price,
                selected_position.market_value,
                selected_position.unrealized_pnl,
                selected_position.unrealized_pnl_pct,
            )
        )
        return capture

    monkeypatch.setattr(
        order_submission_module,
        "capture_sina_quote",
        capture_then_change_locked_inputs,
    )
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=None,
        legacy_exit=False,
    )
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)
    invocation_key = f"ash03-owner-http-stop-loss-late-{late_change}-{uuid4().hex}"
    before_trade_count = SimulatedTradeModel._default_manager.filter(account_id=account_id).count()
    before_reservation_count = SimulatedOrderReservationModel._default_manager.filter(
        account_id=account_id
    ).count()

    response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )

    assert response.status_code == 200, response.content
    payload = response.json()
    result = _owner_http_account_result(payload, account_id)
    assert payload["outcome"] == "blocked"
    assert payload["stored"] == 0
    assert result["outcome"] == "blocked"
    assert result["sell_count"] == 0
    assert result["confirmed_trade_count"] == 0
    assert result["stored"] == 0
    assert [issue["code"] for issue in result["issues"]] == [expected_issue_code]
    assert len(captures) == 1
    assert len(post_capture_state) == 1
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == (
        before_trade_count
    )
    assert (
        SimulatedOrderReservationModel._default_manager.filter(account_id=account_id).count()
        == before_reservation_count
    )

    account.refresh_from_db()
    position.refresh_from_db()
    assert (
        account.current_cash,
        account.current_market_value,
        account.total_value,
        account.total_trades,
        account.auto_trading_enabled,
        account.stop_loss_pct,
        position.quantity,
        position.available_quantity,
        position.available_quantity_known,
        position.avg_cost,
        position.total_cost,
        position.current_price,
        position.market_value,
        position.unrealized_pnl,
        position.unrealized_pnl_pct,
    ) == post_capture_state[0]


def test_owner_http_stop_loss_cannot_consume_active_sell_reservation(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
) -> None:
    """A full-position stop-loss must preserve an existing owner SELL hold."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    position = _persist_stop_loss_position(account)
    captures = _configure_paper_sina_capture(monkeypatch, qualified_caller_context)
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)

    preview = _post_owner_order_operation(
        client,
        csrf_token,
        operation="order-preview",
        account_id=account_id,
        body={
            "asset_code": ASSET_CODE,
            "asset_name": ASSET_NAME,
            "side": "sell",
            "quantity": "200",
            "limit_price": "9.95",
        },
    )
    assert preview.status_code == 200, preview.data
    continuation = preview.data["continuation"]["input"]
    order_key = continuation["order_key"]
    confirm = _post_owner_order_operation(
        client,
        csrf_token,
        operation="order-confirm",
        account_id=account_id,
        body={"preview_token": continuation["preview_token"], "confirmed": True},
        order_key=order_key,
    )
    assert confirm.status_code == 200, confirm.data
    reservation = SimulatedOrderReservationModel._default_manager.get(
        pk=confirm.data["order_id"],
        account_id=account_id,
    )
    assert reservation.status == SimulatedOrderReservationModel.STATUS_ACTIVE
    assert reservation.side == "sell"
    assert reservation.shares_reserved == Decimal("200.000000")
    assert reservation.shares_consumed == Decimal("0.000000")
    assert reservation.shares_released == Decimal("0.000000")
    position.refresh_from_db()
    assert position.quantity == Decimal("1000.000000")
    assert position.available_quantity == Decimal("1000.000000")
    assert reservation.source_sellable_quantity == Decimal("1000.000000")
    assert position.available_quantity - reservation.shares_reserved == Decimal("800.000000")
    assert len(captures) == 1

    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=None,
        legacy_exit=False,
    )
    invocation_key = f"ash03-owner-http-held-stop-loss-{uuid4().hex}"
    before_trade_count = SimulatedTradeModel._default_manager.filter(account_id=account_id).count()
    account.refresh_from_db()
    position.refresh_from_db()
    before_cash = account.current_cash
    before_quantity = position.quantity
    before_available = position.available_quantity

    first_response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )
    assert first_response.status_code == 200, first_response.content
    first_payload = first_response.json()
    result = _owner_http_account_result(first_payload, account_id)
    assert first_payload["outcome"] == "blocked"
    assert first_payload["stored"] == 0
    assert result["outcome"] == "blocked"
    assert result["sell_count"] == 0
    assert result["confirmed_trade_count"] == 0
    assert result["stored"] == 0
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == (
        before_trade_count
    )
    assert len(captures) == 2
    reservation.refresh_from_db()
    assert reservation.status == SimulatedOrderReservationModel.STATUS_ACTIVE
    assert reservation.shares_reserved == Decimal("200.000000")
    assert reservation.shares_consumed == Decimal("0.000000")
    assert reservation.shares_released == Decimal("0.000000")
    position.refresh_from_db()
    account.refresh_from_db()
    assert position.quantity == before_quantity
    assert position.available_quantity == before_available
    assert account.current_cash == before_cash
    assert account.current_market_value == Decimal("100000.00")
    assert account.total_value == Decimal("200000.00")
    assert account.total_trades == 0

    replay = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )
    assert replay.status_code == 200, replay.content
    assert replay.json() == first_payload
    assert len(captures) == 2
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == (
        before_trade_count
    )
    reservation.refresh_from_db()
    position.refresh_from_db()
    account.refresh_from_db()
    assert reservation.status == SimulatedOrderReservationModel.STATUS_ACTIVE
    assert reservation.shares_reserved == Decimal("200.000000")
    assert position.quantity == before_quantity
    assert position.available_quantity == before_available
    assert account.current_cash == before_cash
    assert account.total_trades == 0


@pytest.mark.parametrize(
    "source_case",
    ["stale", "future", "unknown_vendor_status", "unknown_source_clock", "missing_policy"],
)
def test_owner_http_stop_loss_blocks_unqualified_source_without_financial_changes(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
    source_case: str,
) -> None:
    """Unqualified live-source evidence must block the real owner SELL path."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    position = _persist_stop_loss_position(account)
    source_time = "09:59:59"
    status = "00"
    configure_policy = True
    if source_case == "stale":
        source_time = "09:53:00"
    elif source_case == "future":
        source_time = "10:01:00"
    elif source_case == "unknown_vendor_status":
        status = "??"
    elif source_case == "unknown_source_clock":
        source_time = ""
    elif source_case == "missing_policy":
        configure_policy = False
    else:
        raise AssertionError(f"unexpected source case {source_case!r}")
    captures = _configure_paper_sina_capture(
        monkeypatch,
        qualified_caller_context,
        configure_policy=configure_policy,
        status=status,
        source_time=source_time,
    )
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=None,
        legacy_exit=False,
    )
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)
    invocation_key = f"ash03-owner-http-unqualified-source-{source_case}-{uuid4().hex}"
    before = (
        account.current_cash,
        account.current_market_value,
        account.total_value,
        position.quantity,
        position.available_quantity,
        position.market_value,
        SimulatedTradeModel._default_manager.filter(account_id=account_id).count(),
    )

    response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )

    assert response.status_code == 200, response.content
    result = _owner_http_account_result(response.json(), account_id)
    assert result["outcome"] == "blocked"
    assert result["sell_count"] == 0
    assert result["confirmed_trade_count"] == 0
    assert result["stored"] == 0
    assert [issue["code"] for issue in result["issues"]] == ["AUTO_STOP_LOSS_MARKET_UNAVAILABLE"]
    assert len(captures) == (0 if source_case == "missing_policy" else 1)
    position.refresh_from_db()
    account.refresh_from_db()
    assert (
        account.current_cash,
        account.current_market_value,
        account.total_value,
        position.quantity,
        position.available_quantity,
        position.market_value,
        SimulatedTradeModel._default_manager.filter(account_id=account_id).count(),
    ) == before
    assert account.total_trades == 0


@pytest.mark.parametrize(
    ("blocked_case", "expected_issue_code"),
    [
        ("unknown_sellability", "SELLABLE_BALANCE_UNKNOWN"),
        ("missing_sell_fee", "AUTO_TRADE_SETTLEMENT_PREFLIGHT_BLOCKED"),
        ("missing_source_identity", "AUTO_TRADE_IDENTITY_UNAVAILABLE"),
    ],
)
def test_owner_http_blocked_sell_preserves_financial_state(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
    blocked_case: str,
    expected_issue_code: str,
) -> None:
    """Reject unknown SELL inputs through the owner HTTP path before ledger effects."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    assert account.is_active is True
    assert account.auto_trading_enabled is True
    position = _persist_stop_loss_position(account)
    if blocked_case == "unknown_sellability":
        position.available_quantity_known = False
        position.save(update_fields=("available_quantity_known",))
    elif blocked_case == "missing_sell_fee":
        original_fee_lookup = DjangoFeePolicyV2Repository.get_execution_fee_policy

        def missing_sell_fee(
            repository: DjangoFeePolicyV2Repository,
            *,
            account_id: int,
            user_id: int,
            asset_type: str,
            market: str,
            board: str,
            side: SimulatedTradeSide,
            as_of: datetime,
        ) -> SimulatedFeePolicyV2 | None:
            """Hide only the exact SELL policy so the ordinary UoW must block."""

            if side is SimulatedTradeSide.SELL:
                return None
            return original_fee_lookup(
                repository,
                account_id=account_id,
                user_id=user_id,
                asset_type=asset_type,
                market=market,
                board=board,
                side=side,
                as_of=as_of,
            )

        monkeypatch.setattr(
            DjangoFeePolicyV2Repository,
            "get_execution_fee_policy",
            missing_sell_fee,
        )
    else:

        def missing_source_snapshot(
            *, snapshot_id: UUID
        ) -> InstrumentReferenceSnapshotRecord | None:
            """Make the pinned local source row unavailable without provider calls."""

            del snapshot_id
            return None

        monkeypatch.setattr(
            current_reference_module,
            "read_instrument_reference_snapshot",
            missing_source_snapshot,
        )

    _configure_paper_sina_capture(monkeypatch, qualified_caller_context)

    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=None,
        legacy_exit=False,
    )
    client, csrf_token = _owner_session_client(qualified_caller_context.owner_id)
    invocation_key = f"ash03-owner-http-block-{blocked_case}-{uuid4().hex}"
    response = _post_owner_auto_trading_run(
        client,
        csrf_token,
        account_id=account_id,
        invocation_key=invocation_key,
    )

    assert response.status_code == 200, response.content
    payload = response.json()
    result = _owner_http_account_result(payload, account_id)
    assert payload["outcome"] == "blocked"
    assert payload["stored"] == 0
    assert result["outcome"] == "blocked"
    assert result["sell_count"] == 0
    assert result["confirmed_trade_count"] == 0
    assert result["stored"] == 0
    assert [issue["code"] for issue in result["issues"]] == [expected_issue_code]

    invocation = AutomaticTradingInvocationModel._default_manager.get(
        namespace=f"http:user:{qualified_caller_context.owner_id}",
        invocation_key=invocation_key,
    )
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.account_ids == [account_id]
    assert invocation.outcome_payload is not None
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 0
    position.refresh_from_db()
    assert position.quantity == Decimal("1000.000000")
    assert position.available_quantity == Decimal("1000.000000")
    assert position.available_quantity_known is (blocked_case != "unknown_sellability")
    assert position.total_cost == Decimal("125000.00")
    assert position.market_value == Decimal("100000.00")
    account.refresh_from_db()
    assert account.current_cash == Decimal("100000.00")
    assert account.current_market_value == Decimal("100000.00")
    assert account.total_value == Decimal("200000.00")
    assert account.total_trades == 0


@pytest.mark.parametrize("caller", ["legacy", "strategy"])
def test_auto_caller_positive_sell_uses_real_uow_and_replays_without_duplicate(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
    caller: str,
) -> None:
    """Settle a fixture-only SELL through the real Engine and replay its exact invocation."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    account.current_market_value = Decimal("100000.00")
    account.total_value = Decimal("200000.00")
    account.save(update_fields=("current_market_value", "total_value"))
    _persist_sell_position(account)

    strategy_id = 91 if caller == "strategy" else None
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=strategy_id,
        legacy_exit=caller == "legacy",
    )
    invocation_key = f"ash03-auto-qualified-sell-success-{caller}"
    outcome = interface_services.run_auto_trading_for_scope(
        trade_date=TRADE_DATE,
        account_ids=(account_id,),
        invocation_key=invocation_key,
    )

    account_outcome = outcome.accounts[0]
    assert outcome.outcome is AutoTradingOutcome.SUCCESS
    assert account_outcome.outcome is AutoTradingOutcome.SUCCESS
    assert account_outcome.issues == ()
    assert outcome.requested_account_ids == (account_id,)
    assert account_outcome.buy_count == 0
    assert account_outcome.sell_count == 1
    assert account_outcome.confirmed_trade_count == 1
    assert account_outcome.stored == 1

    invocation = AutomaticTradingInvocationModel._default_manager.get(
        namespace="internal:simulated-auto",
        invocation_key=invocation_key,
    )
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.account_ids == [account_id]
    assert invocation.trade_date == TRADE_DATE
    assert invocation.outcome_payload == outcome.to_payload()

    trade = SimulatedTradeModel._default_manager.get(
        account_id=account_id,
        asset_code=ASSET_CODE,
        action="sell",
    )
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 1
    assert trade.status == "executed"
    assert trade.quantity == Decimal("1000.000000")
    assert trade.price == Decimal("100.0000")
    assert trade.amount == Decimal("100000.00")
    assert trade.order_date == TRADE_DATE
    assert trade.execution_date == TRADE_DATE
    assert trade.idempotency_key == f"auto:{invocation.invocation_id.hex}:1:sell"
    assert trade.request_payload_hash is not None
    assert trade.fee_amounts_known is True
    assert trade.commission == Decimal("30.00")
    assert trade.transfer_fee == Decimal("2.00")
    assert trade.stamp_duty == Decimal("50.00")
    assert trade.slippage == Decimal("100.00")
    assert trade.total_cost == Decimal("182.00")
    assert trade.realized_pnl == Decimal("9818.00")
    assert trade.cost_basis_known is True
    assert trade.settlement_market_session == TRADE_DATE
    assert trade.settlement_plan_binding_version == 3
    assert trade.settlement_status is None
    assert trade.settlement_release_date is None

    receipt = build_simulated_trade_execution_receipt(trade)
    assert receipt.trade_id == trade.pk
    assert receipt.account_id == account_id
    assert receipt.idempotency_key == trade.idempotency_key
    assert receipt.request_payload_hash == trade.request_payload_hash
    assert receipt.side is SimulatedTradeSide.SELL
    assert receipt.asset_code == ASSET_CODE
    assert receipt.quantity == Decimal("1000.000000")
    assert receipt.price == Decimal("100.0000")
    assert receipt.amount == Decimal("100000.00")
    assert receipt.commission == Decimal("30.00")
    assert receipt.transfer_fee == Decimal("2.00")
    assert receipt.stamp_duty == Decimal("50.00")
    assert receipt.slippage == Decimal("100.00")
    assert receipt.total_cost == Decimal("182.00")
    assert receipt.settlement_status is None
    assert receipt.settlement_release_date is None
    assert receipt.replayed is False

    assert not PositionModel._default_manager.filter(
        account_id=account_id,
        asset_code=ASSET_CODE,
    ).exists()
    account.refresh_from_db()
    assert account.current_cash == Decimal("199818.00")
    assert account.current_market_value == Decimal("0.00")
    assert account.total_value == Decimal("199818.00")
    assert account.current_cash + account.current_market_value == account.total_value
    assert account.total_trades == 1
    assert account.winning_trades == 1

    replayed_outcome = interface_services.run_auto_trading_for_scope(
        trade_date=TRADE_DATE,
        account_ids=(account_id,),
        invocation_key=invocation_key,
    )
    assert replayed_outcome == outcome
    invocation.refresh_from_db()
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.outcome_payload == outcome.to_payload()
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == 1
    replayed_trade = SimulatedTradeModel._default_manager.get(pk=trade.pk)
    assert replayed_trade.idempotency_key == f"auto:{invocation.invocation_id.hex}:1:sell"
    assert replayed_trade.realized_pnl == trade.realized_pnl
    assert replayed_trade.cost_basis_known is True
    assert replayed_trade.settlement_market_session == TRADE_DATE
    assert not PositionModel._default_manager.filter(
        account_id=account_id,
        asset_code=ASSET_CODE,
    ).exists()
    account.refresh_from_db()
    assert account.current_cash == Decimal("199818.00")
    assert account.current_market_value == Decimal("0.00")
    assert account.total_value == Decimal("199818.00")
    assert account.total_trades == 1
    assert account.winning_trades == 1


def test_auto_caller_new_buy_uses_real_uow_and_keeps_t1_shares_unavailable(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
) -> None:
    """Run the real guarded Engine caller and retain T+1 settlement in its ledger."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    with transaction.atomic(using="default"):
        coverage = build_configured_tax_cash_coverage_reader(using="default").read_locked(
            physical_account_id=account_id,
            owner_user_id=qualified_caller_context.owner_id,
            using="default",
        )
    assert coverage.coverage_status is TaxCashCoverageStatus.COMPLETE
    assert coverage.tax_cash_unavailable == Decimal("0")
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=True,
        strategy_id=None,
        legacy_exit=False,
    )
    outcome = interface_services.run_auto_trading_for_scope(
        trade_date=TRADE_DATE,
        account_ids=(account_id,),
        invocation_key=BUY_INVOCATION_KEY,
    )

    account_outcome = outcome.accounts[0]
    assert outcome.requested_account_ids == (account_id,)
    assert account_outcome.buy_count == 1
    assert account_outcome.sell_count == 0
    assert account_outcome.confirmed_trade_count == 1
    assert account_outcome.stored == 1

    invocation = AutomaticTradingInvocationModel._default_manager.get(
        namespace="internal:simulated-auto",
        invocation_key=BUY_INVOCATION_KEY,
    )
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.account_ids == [account_id]
    assert invocation.trade_date == TRADE_DATE

    trade = SimulatedTradeModel._default_manager.get(account_id=account_id)
    assert trade.action == "buy"
    assert trade.status == "executed"
    assert trade.asset_code == ASSET_CODE
    assert trade.quantity == Decimal("200.000000")
    assert trade.execution_date == TRADE_DATE
    assert trade.idempotency_key == f"auto:{invocation.invocation_id.hex}:1:buy"
    assert trade.fee_amounts_known is True
    assert trade.cost_basis_known is True
    assert trade.settlement_plan_binding_version == 3
    assert trade.settlement_status == "pending"
    assert trade.settlement_market_session == TRADE_DATE
    assert trade.settlement_lag_sessions == 1
    assert trade.settlement_release_date == date(2026, 10, 19)

    position = PositionModel._default_manager.get(account_id=account_id, asset_code=ASSET_CODE)
    assert position.quantity == Decimal("200.000000")
    assert position.available_quantity_known is True
    assert position.available_quantity == Decimal("0.000000")

    binding = SimulatedSettlementPlanBindingV3.from_payload(trade.settlement_plan_binding_payload)
    source_evidence = binding.identity_evidence.source_evidence
    assert binding.identity_evidence.selection.purpose == "normal_simulated_current_reference"
    assert source_evidence.source_observed_at is None
    assert source_evidence.source_available_at is None
    assert source_evidence.must_not_use_for_decision is True
    assert source_evidence.must_not_execute is True


@pytest.mark.parametrize("caller", ["legacy", "strategy"])
def test_auto_caller_sell_account_write_failure_rolls_back_real_uow(
    monkeypatch: pytest.MonkeyPatch,
    qualified_caller_context: _QualifiedCallerContext,
    caller: str,
) -> None:
    """Fail the actual account-row write and retain the whole prior SELL ledger."""

    account = qualified_caller_context.account
    account_id = account.pk
    assert type(account_id) is int
    account.current_market_value = Decimal("100000.00")
    account.total_value = Decimal("200000.00")
    account.save(update_fields=("current_market_value", "total_value"))
    position = _persist_sell_position(account)

    strategy_id = 91 if caller == "strategy" else None
    _build_real_auto_caller(
        monkeypatch,
        include_buy_candidate=False,
        strategy_id=strategy_id,
        legacy_exit=caller == "legacy",
    )
    invocation_key = f"ash03-auto-qualified-sell-{caller}"
    attempted_account_writes: list[int] = []
    failure_injected = False
    original_save_base = cast(Callable[..., None], models.Model.save_base)

    def fail_target_account_save(
        instance: Model,
        *args: object,
        **kwargs: object,
    ) -> None:
        """Raise at the true account ORM write after the UoW starts its transaction."""

        nonlocal failure_injected
        if isinstance(instance, SimulatedAccountModel) and instance.pk == account_id:
            if not failure_injected:
                attempted_account_writes.append(account_id)
                failure_injected = True
                raise DatabaseError("injected automatic SELL account-row failure")
        original_save_base(instance, *args, **kwargs)

    monkeypatch.setattr(Model, "save_base", fail_target_account_save)
    before_trade_count = SimulatedTradeModel._default_manager.filter(account_id=account_id).count()

    outcome = interface_services.run_auto_trading_for_scope(
        trade_date=TRADE_DATE,
        account_ids=(account_id,),
        invocation_key=invocation_key,
    )

    account_outcome = outcome.accounts[0]
    assert attempted_account_writes == [account_id]
    assert account_outcome.sell_count == 0
    assert account_outcome.confirmed_trade_count == 0
    assert SimulatedTradeModel._default_manager.filter(account_id=account_id).count() == (
        before_trade_count
    )
    assert not SimulatedTradeModel._default_manager.filter(
        account_id=account_id,
        asset_code=ASSET_CODE,
        action="sell",
    ).exists()

    position.refresh_from_db()
    assert position.quantity == Decimal("1000.000000")
    assert position.available_quantity == Decimal("1000.000000")
    assert position.total_cost == Decimal("90000.00")
    assert position.market_value == Decimal("100000.00")
    account.refresh_from_db()
    assert account.current_cash == Decimal("100000.00")
    assert account.current_market_value == Decimal("100000.00")
    assert account.total_value == Decimal("200000.00")

    invocation = AutomaticTradingInvocationModel._default_manager.get(
        namespace="internal:simulated-auto",
        invocation_key=invocation_key,
    )
    assert invocation.state == AutomaticTradingInvocationModel.STATE_FINISHED
    assert invocation.account_ids == [account_id]
