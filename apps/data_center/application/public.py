"""Stable Data Center Application Public Ports.

Business applications may import this module, but must not import Data Center
ORM models, repositories or provider adapters.  The functions intentionally
return plain DTO-shaped values for the current migration bridge; new callers
can use the typed contracts in :mod:`apps.data_center.domain.contracts`.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from datetime import date, datetime
from functools import wraps
from typing import Any, ParamSpec, TypeVar, cast

from apps.data_center.application.dtos import MacroSeriesResponse, SyncResult
from apps.data_center.application.market_thermometer import CalculateMarketThermometerUseCase
from apps.data_center.application.on_demand import OnDemandDataCenterService
from apps.data_center.application.public_protocols import (
    AlphaPriceCoverageSyncProtocol,
    MacroProjectionRepositoryProtocol,
)
from apps.data_center.application.published_equity_context import (
    get_published_equity_analysis_context_payloads,
    get_published_equity_context_payloads,
)
from apps.data_center.application.query_services import (
    get_latest_macro_indicator_value,
    get_publication_member_fact_pks,
    list_latest_published_macro_indicator_payloads,
    query_macro_fact_series,
    query_published_a_share_behavior_payload,
    query_published_fund_nav_series,
    query_published_macro_fact_series,
)
from apps.data_center.application.reliability_use_cases import (
    RepairDecisionDataReliabilityUseCase,
)
from apps.data_center.application.use_cases import (
    QueryMacroSeriesUseCase,
    SyncFinancialUseCase,
    SyncMacroBatchUseCase,
    SyncMacroUseCase,
    SyncValuationUseCase,
)
from apps.data_center.composition import (
    backfill_asset_master_codes,
    build_model_market_data_service,
    build_provider_registry_for_repo,
    build_tushare_client,
    fetch_rss_feed,
    get_akshare_eastmoney_gateway,
    get_akshare_module,
    get_alpha_price_coverage_sync_service,
    get_asset_repository,
    get_capital_flow_repository,
    get_data_owner_registry_repository,
    get_dataset_contract_repository,
    get_fund_nav_repository,
    get_macro_projection_repository,
    get_news_repository,
    get_price_bar_repository,
    get_provider_binding_repository,
    get_provider_config_repository,
    get_provider_registry,
    get_publication_policy_repository,
    get_quote_snapshot_repository,
    get_raw_audit_repository,
    get_reconciliation_evidence_repository,
    get_sector_membership_repository,
    get_valuation_fact_repository,
    make_reconciliation_evidence_recorder,
    probe_rss_feed,
)
from apps.data_center.domain.contracts import (
    DataOwnerRegistration,
    DatasetContract,
    ProviderBinding,
    PublicationPolicy,
)
from apps.data_center.domain.entities import NewsFact
from apps.data_center.domain.macro_semantics import (
    is_direct_consumer_input_allowed as _is_direct_consumer_input_allowed,
)
from apps.data_center.domain.model_market_data import ModelMarketDataPort
from apps.data_center.domain.protocols import (
    AssetRepositoryProtocol,
    CapitalFlowRepositoryProtocol,
    FundNavRepositoryProtocol,
    NewsRepositoryProtocol,
    PriceBarRepositoryProtocol,
    ProviderConfigRepositoryProtocol,
    ProviderRegistryProtocol,
    QuoteSnapshotRepositoryProtocol,
    RawAuditRepositoryProtocol,
    SectorMembershipRepositoryProtocol,
)
from apps.data_center.domain.reconciliation import ReconciliationEvidence, ReconciliationReport
from apps.data_center.domain.valuation_history import ValuationHistoryPort
from apps.data_center.execution_quote_composition import get_execution_quote


def get_macro_projection_repository_port() -> MacroProjectionRepositoryProtocol:
    """Return the Data Center-owned macro administrative projection port.

    The concrete repository remains behind the application public boundary;
    this compatibility seam is temporary until the macro UI is fully typed.
    """

    return get_macro_projection_repository()


def record_reconciliation_evidence(
    report: ReconciliationReport,
    *,
    legacy_snapshot_hash: str,
    canonical_snapshot_hash: str,
    evidence_id: str | None = None,
    observed_at: datetime | None = None,
) -> ReconciliationEvidence:
    """Persist maintenance-only shadow evidence behind an Application Port."""

    return make_reconciliation_evidence_recorder().execute(
        report,
        legacy_snapshot_hash=legacy_snapshot_hash,
        canonical_snapshot_hash=canonical_snapshot_hash,
        evidence_id=evidence_id,
        observed_at=observed_at,
    )


def get_latest_reconciliation_evidence(dataset_key: str) -> ReconciliationEvidence | None:
    """Return the newest shadow evidence for operational readiness checks."""

    return get_reconciliation_evidence_repository().get_latest(dataset_key)


def list_active_dataset_contracts() -> list[DatasetContract]:
    """Return the active version of every persisted Dataset Contract."""

    return get_dataset_contract_repository().list_active()


def get_active_dataset_contract(dataset_key: str) -> DatasetContract | None:
    """Return one active Dataset Contract or ``None`` when unregistered."""

    return get_dataset_contract_repository().get_active(dataset_key)


def list_active_provider_bindings(dataset_key: str | None = None) -> list[ProviderBinding]:
    """Return active provider bindings for a dataset or the full catalog."""

    return get_provider_binding_repository().list_active(dataset_key)


def get_active_publication_policy(dataset_key: str) -> PublicationPolicy | None:
    """Return the active publication policy for one dataset."""

    return get_publication_policy_repository().get_active(dataset_key)


def list_active_publication_policies() -> list[PublicationPolicy]:
    """Return all active Dataset Publication Policies in stable order."""

    return get_publication_policy_repository().list_active()


def list_active_data_owner_registrations() -> list[DataOwnerRegistration]:
    """Return active Data Center ownership registrations."""

    return get_data_owner_registry_repository().list_active()


def get_asset_repository_port() -> AssetRepositoryProtocol:
    """Return the canonical asset-master/alias query port."""

    return get_asset_repository()


def get_akshare_module_port() -> Any:
    """Return the configured AKShare module behind the public transport port."""

    return get_akshare_module()


def get_akshare_eastmoney_gateway_port() -> object:
    """Return the Data Center-owned EastMoney market gateway."""

    return get_akshare_eastmoney_gateway()


def backfill_asset_master_codes_port(
    asset_codes: list[str],
    *,
    include_remote: bool = True,
) -> object:
    """Backfill canonical asset identities through the Application boundary."""

    return backfill_asset_master_codes(asset_codes, include_remote=include_remote)


def is_direct_macro_input_allowed(
    extra: dict[str, Any] | None,
    *,
    consumer: str,
) -> bool:
    """Read the canonical macro semantic policy through the public port."""

    return _is_direct_consumer_input_allowed(extra, consumer=consumer)


def get_fund_nav_repository_port() -> FundNavRepositoryProtocol:
    """Return the typed canonical fund-NAV port for other applications."""

    return get_fund_nav_repository()


def get_price_bar_repository_port() -> PriceBarRepositoryProtocol:
    """Return the typed canonical OHLCV port for other applications."""

    return get_price_bar_repository()


def get_quote_snapshot_repository_port() -> QuoteSnapshotRepositoryProtocol:
    """Return the typed canonical quote-snapshot port."""

    return get_quote_snapshot_repository()


def get_provider_config_repository_port() -> ProviderConfigRepositoryProtocol:
    """Return the typed provider configuration port."""

    return get_provider_config_repository()


def persist_provider_credentials(
    provider_id: int,
    *,
    api_key: str | None,
    api_secret: str | None,
) -> str:
    """Persist provider secrets through the Data Center application port."""

    return get_provider_config_repository().persist_credentials(
        provider_id,
        api_key=api_key,
        api_secret=api_secret,
    )


def get_active_provider_selection_by_source(
    source_type: str,
) -> tuple[int, str] | None:
    """Return the highest-priority active provider through the public port."""

    from apps.data_center.application.interface_services import (
        get_active_provider_selection_by_source as _get_selection,
    )

    return _get_selection(source_type)


def get_alpha_price_coverage_sync_service_port() -> AlphaPriceCoverageSyncProtocol:
    """Return the Alpha price-coverage maintenance service through its public port."""

    return cast(AlphaPriceCoverageSyncProtocol, get_alpha_price_coverage_sync_service())


def get_active_provider_id_by_source(source_type: str) -> int | None:
    """Return the active provider id through the public port."""

    from apps.data_center.application.interface_services import (
        get_active_provider_id_by_source as _get_provider_id,
    )

    return _get_provider_id(source_type)


def make_sync_financial_use_case() -> SyncFinancialUseCase:
    """Build the canonical financial synchronization use case."""

    from apps.data_center.application.interface_services import (
        make_sync_financial_use_case as _make_use_case,
    )

    return _make_use_case()


def make_sync_valuation_use_case() -> SyncValuationUseCase:
    """Build the canonical valuation synchronization use case."""

    from apps.data_center.application.interface_services import (
        make_sync_valuation_use_case as _make_use_case,
    )

    return _make_use_case()


def make_sync_macro_use_case() -> SyncMacroUseCase:
    """Build the canonical macro synchronization use case."""

    from apps.data_center.application.interface_services import (
        make_sync_macro_use_case as _make_use_case,
    )

    return _make_use_case()


def make_sync_macro_batch_use_case() -> SyncMacroBatchUseCase:
    """Build the provider-selected macro batch synchronization use case."""

    from apps.data_center.application.interface_services import (
        make_sync_macro_batch_use_case as _make_use_case,
    )

    return _make_use_case()


def make_query_macro_series_use_case() -> QueryMacroSeriesUseCase:
    """Build the canonical macro query use case."""

    from apps.data_center.application.interface_services import (
        make_query_macro_series_use_case as _make_use_case,
    )

    return _make_use_case()


def make_calculate_market_thermometer_use_case() -> CalculateMarketThermometerUseCase:
    """Build the market-thermometer calculation use case."""

    from apps.data_center.application.interface_services import (
        make_calculate_market_thermometer_use_case as _make_use_case,
    )

    return _make_use_case()


def make_on_demand_data_center_service() -> OnDemandDataCenterService:
    """Build the canonical single-asset Data Center service."""

    from apps.data_center.application.interface_services import (
        make_on_demand_data_center_service as _make_service,
    )

    return _make_service()


def make_decision_repair_use_case(user: Any) -> RepairDecisionDataReliabilityUseCase:
    """Build the decision-data repair use case through the public port."""

    from apps.data_center.application.interface_services import (
        make_decision_repair_use_case as _make_use_case,
    )

    return _make_use_case(user)


def sync_market_news_for_sentiment(*, limit: int = 100) -> SyncResult:
    """Refresh broad-market news through the canonical provider port."""

    from apps.data_center.application.interface_services import (
        sync_market_news_for_sentiment as _sync_news,
    )

    return _sync_news(limit=limit)


def load_macro_governance_payload() -> dict[str, Any]:
    """Return the macro governance summary through the public port."""

    from apps.data_center.application.interface_services import (
        load_macro_governance_payload as _load_payload,
    )

    return _load_payload()


def get_provider_registry_port() -> ProviderRegistryProtocol:
    """Return the canonical provider registry port."""

    return get_provider_registry()


def build_provider_registry_port(
    repository: ProviderConfigRepositoryProtocol,
) -> ProviderRegistryProtocol:
    """Build an isolated provider registry from an injected config port."""

    return build_provider_registry_for_repo(repository)


def get_raw_audit_repository_port() -> RawAuditRepositoryProtocol:
    """Return the raw-fetch audit port."""

    return get_raw_audit_repository()


def get_valuation_fact_repository_port() -> ValuationHistoryPort:
    """Return the typed canonical valuation-fact port."""

    return get_valuation_fact_repository()


def get_sector_membership_repository_port() -> SectorMembershipRepositoryProtocol:
    """Return the canonical sector-membership query port."""

    return get_sector_membership_repository()


def get_news_repository_port() -> NewsRepositoryProtocol:
    """Return the canonical news-fact query port."""

    return get_news_repository()


def fetch_rss_news_feed(
    *,
    url: str,
    source_name: str,
    timeout_seconds: int = 30,
    retry_times: int = 3,
    proxy_config: dict[str, str] | None = None,
    user_agent: str = "AgomTradePro-RSS-Bot/1.0",
) -> list[NewsFact]:
    """Fetch one external RSS feed through the Data Center transport port."""

    return fetch_rss_feed(
        url=url,
        source_name=source_name,
        timeout_seconds=timeout_seconds,
        retry_times=retry_times,
        proxy_config=proxy_config,
        user_agent=user_agent,
    )


def probe_rss_news_feed(
    *,
    url: str,
    source_name: str,
    timeout_seconds: int = 30,
    retry_times: int = 1,
    proxy_config: dict[str, str] | None = None,
    user_agent: str = "AgomTradePro-RSS-Bot/1.0",
) -> None:
    """Probe one external RSS source through the Data Center transport port."""

    probe_rss_feed(
        url=url,
        source_name=source_name,
        timeout_seconds=timeout_seconds,
        retry_times=retry_times,
        proxy_config=proxy_config,
        user_agent=user_agent,
    )


def get_market_thermometer_payload(
    *,
    user_id: int | None = None,
    use_personal_thresholds: bool = True,
) -> dict[str, Any]:
    """Return a freshness-aware market thermometer payload through the public port.

    The optional user scope only controls presentation thresholds; the underlying
    observation and reliability gate remain owned by Data Center.
    """

    from apps.data_center.application.interface_services import load_market_thermometer_payload

    return load_market_thermometer_payload(
        user_id=user_id,
        use_personal_thresholds=use_personal_thresholds,
    )


def get_current_market_thermometer_payload() -> dict[str, Any]:
    """Return the freshness-aware, non-personal market thermometer payload."""

    return get_market_thermometer_payload(use_personal_thresholds=False)


def get_capital_flow_repository_port() -> CapitalFlowRepositoryProtocol:
    """Return the canonical capital-flow query port."""

    return get_capital_flow_repository()


def get_tushare_client(*, token: str | None = None, http_url: str | None = None) -> object:
    """Return the Data Center-owned Tushare transport for migration adapters."""

    return build_tushare_client(token=token, http_url=http_url)


def get_macro_indicator_value(indicator_code: str) -> float | None:
    """Read one canonical macro value."""

    return get_latest_macro_indicator_value(indicator_code)


def list_latest_macro_values(limit: int = 50) -> list[dict[str, Any]]:
    """Read latest canonical macro values for a bounded consumer snapshot."""

    from apps.data_center.application.query_services import (
        list_latest_macro_indicator_payloads as _list_latest_macro_indicator_payloads,
    )

    return _list_latest_macro_indicator_payloads(limit=limit)


def fetch_close_price_series(
    *,
    asset_code: str,
    start_date: date,
    end_date: date,
    limit: int = 5000,
) -> list[tuple[date, float]]:
    """Read historical canonical closes through the public price port."""

    from apps.data_center.application.query_services import (
        fetch_close_price_series as _fetch_close_price_series,
    )

    return _fetch_close_price_series(
        asset_code=asset_code,
        start_date=start_date,
        end_date=end_date,
        limit=limit,
    )


def fetch_close_prices(
    *,
    asset_code: str,
    start_date: date,
    end_date: date,
) -> list[float] | None:
    """Read historical canonical closes through the public price port."""

    from apps.data_center.application.query_services import (
        fetch_close_prices as _fetch_close_prices,
    )

    return _fetch_close_prices(
        asset_code=asset_code,
        start_date=start_date,
        end_date=end_date,
    )


def get_data_center_diagnostic_summary() -> dict[str, int]:
    """Read diagnostic counts through the Data Center public port."""

    from apps.data_center.application.query_services import (
        get_data_center_diagnostic_summary as _get_summary,
    )

    return _get_summary()


def macro_fact_exists_on_or_before(reporting_period: date) -> bool:
    """Check canonical macro coverage at an explicit historical boundary."""

    from apps.data_center.application.query_services import (
        macro_fact_exists_on_or_before as _macro_fact_exists_on_or_before,
    )

    return _macro_fact_exists_on_or_before(reporting_period)


def list_latest_published_macro_values(limit: int = 50) -> list[dict[str, Any]]:
    """Read fresh, member-bound macro values for current-facing consumers."""

    return list_latest_published_macro_indicator_payloads(limit=limit)


def list_published_macro_indicator_summaries(limit: int = 50) -> list[dict[str, Any]]:
    """Return frontend indicator summaries backed only by published macro facts.

    The legacy macro indicator service is still available for historical and
    maintenance screens.  Current-facing pages use this port so a non-empty
    raw latest fact cannot be presented as a usable indicator value.
    """

    if isinstance(limit, bool) or not isinstance(limit, int) or limit <= 0:
        raise ValueError("limit must be a positive integer")

    metadata = get_macro_runtime_metadata()
    summaries: list[dict[str, Any]] = []
    for row in list_latest_published_macro_values(limit=limit):
        code = str(row.get("indicator_code") or "").strip()
        if not code:
            continue
        raw_value = row.get("value")
        if isinstance(raw_value, bool) or not isinstance(raw_value, (int, float, str)):
            continue
        try:
            value = float(raw_value)
        except (TypeError, ValueError):
            continue
        if not math.isfinite(value):
            continue
        catalog = metadata.get(code, {})
        summaries.append(
            {
                "code": code,
                "name": str(catalog.get("name") or code),
                "category": str(catalog.get("category") or "其他"),
                "latest_value": value,
                "unit": str(catalog.get("unit") or row.get("unit") or ""),
                "latest_date": str(row.get("reporting_period") or ""),
                "observed_at": str(row.get("reporting_period") or ""),
                "source": str(row.get("source") or ""),
                "publication_id": row.get("publication_id"),
                "freshness_status": row.get("freshness_status") or "fresh",
                "must_not_use_for_decision": bool(row.get("must_not_use_for_decision")),
                "blocked_reason": str(row.get("blocked_reason") or ""),
            }
        )
    return summaries


def get_macro_fact_series(
    indicator_code: str,
    *,
    start: date | None = None,
    end: date | None = None,
    limit: int = 500,
    use_pit: bool = False,
    source: str | None = None,
) -> list[dict[str, Any]]:
    """Read canonical macro facts with optional publication-time boundaries."""

    return query_macro_fact_series(
        indicator_code,
        start=start,
        end=end,
        limit=limit,
        use_pit=use_pit,
        source=source,
    )


def get_published_macro_fact_series(
    indicator_code: str,
    *,
    publication_key: str | None = None,
    start: date | None = None,
    end: date | None = None,
    limit: int = 500,
) -> dict[str, object]:
    """Read a decision-facing macro series behind a publication gate."""

    return query_published_macro_fact_series(
        indicator_code,
        publication_key=publication_key,
        start=start,
        end=end,
        limit=limit,
    )


def get_published_macro_series_response(
    indicator_code: str,
    *,
    publication_key: str | None = None,
    start: date | None = None,
    end: date | None = None,
    limit: int = 500,
    source: str | None = None,
) -> MacroSeriesResponse:
    """Return a publication-bound macro series response for app consumers."""

    from apps.data_center.application.dtos import MacroSeriesRequest, MacroSeriesResponse
    from apps.data_center.application.interface_services import make_query_macro_series_use_case

    normalized_code = str(indicator_code or "").strip()
    gate_key = publication_key or normalized_code
    gate = get_current_publication_freshness_gate("macro.fact", gate_key)
    blocked_reason = str((gate or {}).get("blocked_reason") or "canonical_publication_missing")
    publication_id = (gate or {}).get("publication_id")
    if (
        not normalized_code
        or gate is None
        or bool(gate.get("must_not_use_for_decision"))
        or not isinstance(publication_id, str)
        or not publication_id
    ):
        return MacroSeriesResponse(
            indicator_code=normalized_code,
            name_cn=normalized_code,
            period_type="",
            data_source="data_center_publication",
            freshness_status=str((gate or {}).get("freshness_status") or "missing"),
            decision_grade="blocked",
            must_not_use_for_decision=True,
            blocked_reason=blocked_reason,
        )

    member_pks = get_publication_member_fact_pks(
        publication_id,
        dataset_key="macro.fact",
        expected_fact_table="data_center_macro_fact",
    )
    if not member_pks:
        return MacroSeriesResponse(
            indicator_code=normalized_code,
            name_cn=normalized_code,
            period_type="",
            data_source="data_center_publication",
            freshness_status="missing",
            decision_grade="blocked",
            must_not_use_for_decision=True,
            blocked_reason="canonical_publication_members_missing",
        )

    return make_query_macro_series_use_case().execute(
        MacroSeriesRequest(
            indicator_code=normalized_code,
            start=start,
            end=end,
            limit=limit,
            source=source,
            fact_pks=list(member_pks),
        )
    )


def get_published_fund_nav_series(
    fund_code: str,
    *,
    publication_key: str = "current",
    start: date | None = None,
    end: date | None = None,
    limit: int | None = None,
) -> dict[str, object]:
    """Read decision-facing fund NAV facts behind a publication gate."""

    return query_published_fund_nav_series(
        fund_code,
        publication_key=publication_key,
        start=start,
        end=end,
        limit=limit,
    )


def sync_fund_nav_from_active_provider(
    fund_code: str,
    *,
    start: date,
    end: date,
) -> dict[str, object]:
    """Synchronize fund NAV through the active Data Center provider route.

    This is the compatibility port for legacy fund callers.  Provider
    selection is capability-based and priority-ordered, so callers do not
    reach a Tushare adapter directly when another active ``fund_nav`` source
    (for example AKShare) is available.
    """

    from apps.data_center.application.dtos import SyncFundNavRequest
    from apps.data_center.application.interface_services import make_sync_fund_nav_use_case
    from apps.data_center.domain.enums import DataCapability

    provider_repo = get_provider_config_repository()
    registry = get_provider_registry()
    active_configs = sorted(
        provider_repo.list_active(),
        key=lambda config: (config.priority, config.id or 0),
    )
    use_case: Any | None = None
    last_result: dict[str, object] | None = None
    attempted_provider = False

    for config in active_configs:
        if config.id is None:
            continue
        provider = registry.get_by_id(config.id)
        if provider is None or not provider.supports(DataCapability.FUND_NAV):
            continue
        attempted_provider = True
        if use_case is None:
            use_case = make_sync_fund_nav_use_case()
        try:
            result = use_case.execute(
                SyncFundNavRequest(
                    provider_id=config.id,
                    fund_code=fund_code,
                    start=start,
                    end=end,
                )
            )
        except Exception as exc:
            last_result = {
                "domain": "fund_nav",
                "provider_name": provider.provider_name(),
                "stored_count": 0,
                "status": "failed",
                "error_message": f"provider_sync_failed:{type(exc).__name__}",
            }
            continue

        last_result = result.to_dict()
        if result.stored_count > 0:
            return last_result

    if last_result is not None:
        if not str(last_result.get("error_message") or "").strip():
            last_result["error_message"] = "active fund NAV providers returned no canonical facts"
        return last_result
    return {
        "domain": "fund_nav",
        "provider_name": "",
        "stored_count": 0,
        "status": "blocked" if not attempted_provider else "noop",
        "error_message": "no active provider supports fund_nav",
    }


from . import public_published_queries as _published_queries  # noqa: E402

_PublicP = ParamSpec("_PublicP")
_PublicR = TypeVar("_PublicR")


def _sync_published_query_dependencies(target_name: str) -> None:
    """Keep the legacy public monkeypatch surface across the split module."""

    split_globals = vars(_published_queries)
    for name, value in tuple(globals().items()):
        if name == target_name or name not in split_globals:
            continue
        if getattr(value, "_published_query_target", None) is not None:
            value = getattr(value, "__wrapped__", value)
        setattr(_published_queries, name, value)


def _bind_published_query(
    target_name: str,
    target: Callable[_PublicP, _PublicR],
) -> Callable[_PublicP, _PublicR]:
    """Bind a split query implementation while retaining its public signature."""

    @wraps(target)
    def _bound(*args: _PublicP.args, **kwargs: _PublicP.kwargs) -> _PublicR:
        _sync_published_query_dependencies(target_name)
        return target(*args, **kwargs)

    setattr(_bound, "_published_query_target", target_name)  # noqa: B010
    return _bound


get_current_publication_freshness_gate = _bind_published_query(
    "get_current_publication_freshness_gate",
    _published_queries.get_current_publication_freshness_gate,
)
get_decision_publication_gate = _bind_published_query(
    "get_decision_publication_gate", _published_queries.get_decision_publication_gate
)
get_published_quote_payloads = _bind_published_query(
    "get_published_quote_payloads", _published_queries.get_published_quote_payloads
)
get_published_latest_quote_payload = _bind_published_query(
    "get_published_latest_quote_payload", _published_queries.get_published_latest_quote_payload
)
get_published_quote_series = _bind_published_query(
    "get_published_quote_series", _published_queries.get_published_quote_series
)
get_published_price_bar_series = _bind_published_query(
    "get_published_price_bar_series", _published_queries.get_published_price_bar_series
)
get_published_sector_memberships = _bind_published_query(
    "get_published_sector_memberships", _published_queries.get_published_sector_memberships
)
get_published_market_news = _bind_published_query(
    "get_published_market_news", _published_queries.get_published_market_news
)
get_published_capital_flow_series = _bind_published_query(
    "get_published_capital_flow_series", _published_queries.get_published_capital_flow_series
)
get_published_financial_facts = _bind_published_query(
    "get_published_financial_facts", _published_queries.get_published_financial_facts
)
get_published_financial_facts_for_decision = _bind_published_query(
    "get_published_financial_facts_for_decision",
    _published_queries.get_published_financial_facts_for_decision,
)
get_published_financial_facts_for_decision_at = _bind_published_query(
    "get_published_financial_facts_for_decision_at",
    _published_queries.get_published_financial_facts_for_decision_at,
)
get_published_valuation_facts = _bind_published_query(
    "get_published_valuation_facts", _published_queries.get_published_valuation_facts
)
get_published_valuation_facts_for_decision = _bind_published_query(
    "get_published_valuation_facts_for_decision",
    _published_queries.get_published_valuation_facts_for_decision,
)
get_macro_indicator_catalog = _bind_published_query(
    "get_macro_indicator_catalog", _published_queries.get_macro_indicator_catalog
)
list_active_data_sources = _bind_published_query(
    "list_active_data_sources", _published_queries.list_active_data_sources
)
save_data_source_configuration = _bind_published_query(
    "save_data_source_configuration", _published_queries.save_data_source_configuration
)
update_asset_display_name = _bind_published_query(
    "update_asset_display_name", _published_queries.update_asset_display_name
)
save_macro_facts = _bind_published_query("save_macro_facts", _published_queries.save_macro_facts)
list_macro_facts_by_original_unit = _bind_published_query(
    "list_macro_facts_by_original_unit", _published_queries.list_macro_facts_by_original_unit
)
get_macro_runtime_metadata = _bind_published_query(
    "get_macro_runtime_metadata", _published_queries.get_macro_runtime_metadata
)
get_provider_settings_payload = _bind_published_query(
    "get_provider_settings_payload", _published_queries.get_provider_settings_payload
)
list_macro_indicator_codes = _bind_published_query(
    "list_macro_indicator_codes", _published_queries.list_macro_indicator_codes
)
get_market_breadth_snapshot = _bind_published_query(
    "get_market_breadth_snapshot", _published_queries.get_market_breadth_snapshot
)
get_active_stock_fact_coverage_payload = _bind_published_query(
    "get_active_stock_fact_coverage_payload",
    _published_queries.get_active_stock_fact_coverage_payload,
)
get_decision_data_readiness_payload = _bind_published_query(
    "get_decision_data_readiness_payload", _published_queries.get_decision_data_readiness_payload
)
get_decision_provider_capability_health_payload = _bind_published_query(
    "get_decision_provider_capability_health_payload",
    _published_queries.get_decision_provider_capability_health_payload,
)
resolve_asset_payload = _bind_published_query(
    "resolve_asset_payload", _published_queries.resolve_asset_payload
)
list_active_stock_codes = _bind_published_query(
    "list_active_stock_codes", _published_queries.list_active_stock_codes
)
list_price_covered_codes = _bind_published_query(
    "list_price_covered_codes", _published_queries.list_price_covered_codes
)
list_valuation_covered_codes = _bind_published_query(
    "list_valuation_covered_codes", _published_queries.list_valuation_covered_codes
)
list_published_price_covered_codes = _bind_published_query(
    "list_published_price_covered_codes", _published_queries.list_published_price_covered_codes
)
list_published_valuation_covered_codes = _bind_published_query(
    "list_published_valuation_covered_codes",
    _published_queries.list_published_valuation_covered_codes,
)
get_financial_facts = _bind_published_query(
    "get_financial_facts", _published_queries.get_financial_facts
)
get_financial_facts_for_decision = _bind_published_query(
    "get_financial_facts_for_decision",
    _published_queries.get_financial_facts_for_decision,
)
get_financial_facts_for_decision_at = _bind_published_query(
    "get_financial_facts_for_decision_at",
    _published_queries.get_financial_facts_for_decision_at,
)
get_valuation_facts = _bind_published_query(
    "get_valuation_facts", _published_queries.get_valuation_facts
)
get_latest_quote_payloads = _bind_published_query(
    "get_latest_quote_payloads", _published_queries.get_latest_quote_payloads
)
get_price_bar_series = _bind_published_query(
    "get_price_bar_series", _published_queries.get_price_bar_series
)
get_current_publication = _bind_published_query(
    "get_current_publication", _published_queries.get_current_publication
)
get_publication_as_of = _bind_published_query(
    "get_publication_as_of", _published_queries.get_publication_as_of
)
__all__ = [
    "get_model_market_data_port",
    "MacroProjectionRepositoryProtocol",
    "backfill_asset_master_codes_port",
    "get_asset_repository_port",
    "get_active_dataset_contract",
    "get_active_publication_policy",
    "get_financial_facts",
    "get_financial_facts_for_decision",
    "get_financial_facts_for_decision_at",
    "get_akshare_eastmoney_gateway_port",
    "get_akshare_module_port",
    "get_current_publication",
    "get_current_publication_freshness_gate",
    "get_execution_quote",
    "get_decision_publication_gate",
    "list_active_data_owner_registrations",
    "list_active_dataset_contracts",
    "list_active_provider_bindings",
    "list_active_publication_policies",
    "get_fund_nav_repository_port",
    "get_macro_fact_series",
    "is_direct_macro_input_allowed",
    "get_macro_indicator_catalog",
    "get_macro_runtime_metadata",
    "get_provider_settings_payload",
    "get_macro_projection_repository_port",
    "list_macro_indicator_codes",
    "get_macro_indicator_value",
    "get_market_breadth_snapshot",
    "get_latest_quote_payloads",
    "get_latest_reconciliation_evidence",
    "query_published_a_share_behavior_payload",
    "get_price_bar_series",
    "get_price_bar_repository_port",
    "get_quote_snapshot_repository_port",
    "get_sector_membership_repository_port",
    "get_news_repository_port",
    "fetch_rss_news_feed",
    "probe_rss_news_feed",
    "get_current_market_thermometer_payload",
    "get_market_thermometer_payload",
    "get_active_stock_fact_coverage_payload",
    "get_decision_data_readiness_payload",
    "get_decision_provider_capability_health_payload",
    "resolve_asset_payload",
    "get_capital_flow_repository_port",
    "get_provider_config_repository_port",
    "persist_provider_credentials",
    "get_alpha_price_coverage_sync_service_port",
    "get_active_provider_selection_by_source",
    "get_active_provider_id_by_source",
    "make_sync_financial_use_case",
    "make_sync_valuation_use_case",
    "make_sync_macro_use_case",
    "make_sync_macro_batch_use_case",
    "make_query_macro_series_use_case",
    "make_calculate_market_thermometer_use_case",
    "make_on_demand_data_center_service",
    "make_decision_repair_use_case",
    "sync_market_news_for_sentiment",
    "load_macro_governance_payload",
    "get_provider_registry_port",
    "build_provider_registry_port",
    "get_publication_as_of",
    "get_publication_member_fact_pks",
    "get_published_macro_fact_series",
    "get_published_macro_series_response",
    "get_published_market_news",
    "get_published_capital_flow_series",
    "get_published_financial_facts",
    "get_published_financial_facts_for_decision",
    "get_published_financial_facts_for_decision_at",
    "get_published_equity_context_payloads",
    "get_published_equity_analysis_context_payloads",
    "get_published_latest_quote_payload",
    "get_published_fund_nav_series",
    "sync_fund_nav_from_active_provider",
    "get_published_price_bar_series",
    "get_published_quote_payloads",
    "get_published_quote_series",
    "get_published_sector_memberships",
    "get_published_valuation_facts",
    "get_published_valuation_facts_for_decision",
    "record_reconciliation_evidence",
    "get_valuation_facts",
    "get_valuation_fact_repository_port",
    "get_raw_audit_repository_port",
    "get_tushare_client",
    "list_active_stock_codes",
    "list_active_data_sources",
    "list_latest_macro_values",
    "fetch_close_price_series",
    "fetch_close_prices",
    "get_data_center_diagnostic_summary",
    "macro_fact_exists_on_or_before",
    "list_latest_published_macro_values",
    "list_published_macro_indicator_summaries",
    "list_macro_facts_by_original_unit",
    "list_price_covered_codes",
    "list_valuation_covered_codes",
    "list_published_price_covered_codes",
    "list_published_valuation_covered_codes",
    "update_asset_display_name",
    "save_macro_facts",
]


def get_model_market_data_port() -> ModelMarketDataPort:
    """Return normalized model inputs; Data Center owns routing and failover."""
    return build_model_market_data_service()
