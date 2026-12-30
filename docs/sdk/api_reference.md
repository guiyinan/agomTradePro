# AgomTradePro SDK API Reference

Complete API reference for the AgomTradePro Python SDK.

## AgomTradeProClient

### Constructor

```python
AgomTradeProClient(
    base_url: str = "http://localhost:8000",
    api_token: str | None = None,
    username: str | None = None,
    password: str | None = None,
    timeout: int = 30,
    max_retries: int = 3,
    config: ClientConfig | None = None
)
```

### Methods

| Method | Description |
|--------|-------------|
| `get(endpoint, params)` | Send GET request |
| `post(endpoint, data, json)` | Send POST request |
| `post_once(endpoint, data, json, files)` | Send a POST with built-in retries and redirects disabled |
| `put(endpoint, data, json)` | Send PUT request |
| `patch(endpoint, data, json)` | Send PATCH request |
| `delete(endpoint, params)` | Send DELETE request |
| `close()` | Close HTTP session |

`post_once` uses an isolated temporary session and keeps the existing JSON and
error handling. A timeout or server error can leave the write outcome unknown;
reconcile before resubmitting. An injected `RequestTransport` controls its own
retry and redirect policy. This method does not provide durable idempotency.
Ordinary `post` retains its existing retry behavior.

## Regime Module

```python
client.regime.get_current() -> RegimeState
client.regime.calculate(as_of_date, growth_indicator, inflation_indicator) -> RegimeState
client.regime.history(start_date, end_date, limit) -> list[RegimeState]
client.regime.get_regime_distribution(start_date, end_date) -> dict[RegimeType, int]
```

### RegimeState

| Attribute | Type | Description |
|-----------|------|-------------|
| `dominant_regime` | `RegimeType` | Recovery/Overheat/Stagflation/Repression |
| `observed_at` | `date` | Observation date |
| `growth_level` | `str` | up/down/neutral |
| `inflation_level` | `str` | up/down/neutral |
| `growth_indicator` | `str` | Indicator name |
| `inflation_indicator` | `str` | Indicator name |
| `growth_value` | `float | None` | Indicator value |
| `inflation_value` | `float | None` | Indicator value |

## Policy reads

Use `client.policy.get_event(event_id)` for one positive integer ID. The SDK reads the workbench detail, checks the returned identity and retains the reported event date. History, status events and workbench rows raise `AgomTradeProAPIError` for missing or invalid event dates. Unrecognized event types are reported as `unknown`.

`get_workbench_items()` returns the filtered total even on an empty page. `get_workbench_summary()` maps the global gate, heat and sentiment scores and keeps `effective_today_count` separate from new events. Check `must_not_use_for_decision`, `requires_manual_approval` and `blocked_reason` on both the summary and `get_workbench_bootstrap()["summary"]`. A feed fetch time alone cannot qualify a classification for decisions.

## Signal Module

```python
client.signal.list(status, asset_code, limit, offset) -> list[InvestmentSignal]
client.signal.get(signal_id) -> InvestmentSignal
client.signal.create(asset_code, logic_desc, invalidation_logic, threshold) -> InvestmentSignal
client.signal.approve(signal_id, approver) -> InvestmentSignal
client.signal.reject(signal_id, reason) -> InvestmentSignal
client.signal.invalidate(signal_id, reason) -> InvestmentSignal
client.signal.check_eligibility(asset_code, logic_desc, target_regime) -> dict
```

### InvestmentSignal

| Attribute | Type | Description |
|-----------|------|-------------|
| `id` | `int` | Signal ID |
| `asset_code` | `str` | Asset code |
| `logic_desc` | `str` | Logic description |
| `status` | `SignalStatus` | pending/approved/rejected/invalidated |
| `created_at` | `datetime` | Creation time |
| `invalidation_logic` | `str | None` | Invalidation logic |
| `invalidation_threshold` | `float | None` | Invalidation threshold |

## Data Center Module

```python
client.data_center.list_indicators(active_only=False) -> list[dict]
client.data_center.get_indicator(indicator_code) -> dict
client.data_center.create_indicator(payload) -> dict
client.data_center.update_indicator(indicator_code, payload) -> dict
client.data_center.delete_indicator(indicator_code) -> dict
client.data_center.list_indicator_unit_rules(indicator_code) -> list[dict]
client.data_center.get_indicator_unit_rule(indicator_code, rule_id) -> dict
client.data_center.create_indicator_unit_rule(indicator_code, payload) -> dict
client.data_center.update_indicator_unit_rule(indicator_code, rule_id, payload) -> dict
client.data_center.delete_indicator_unit_rule(indicator_code, rule_id) -> dict
client.data_center.get_macro_series(indicator_code, start, end, limit, source) -> dict
client.data_center.sync_macro(payload) -> dict
```

### Indicator Governance Payload

| Attribute | Type | Description |
|-----------|------|-------------|
| `code` | `str` | Indicator code |
| `name_cn` | `str` | Chinese display name |
| `default_period_type` | `str` | Canonical period code |
| `default_rule` | `dict \| None` | Default active unit-rule summary |

## Backtest Module

```python
client.backtest.run(strategy_name, start_date, end_date, initial_capital, params) -> BacktestResult
client.backtest.get_result(backtest_id) -> BacktestResult
client.backtest.list(strategy_name, status, limit) -> list[BacktestResult]
client.backtest.list_backtests(strategy_name, status, limit) -> list[BacktestResult]
client.backtest.delete_result(backtest_id) -> None
client.backtest.get_equity_curve(backtest_id) -> list[dict]
```

`client.backtest.list()` is the preferred public method. `list_backtests()` is retained for backward compatibility.

### BacktestResult

| Attribute | Type | Description |
|-----------|------|-------------|
| `id` | `int` | Backtest ID |
| `status` | `str` | Status |
| `total_return` | `float` | Total return |
| `annual_return` | `float` | Annual return |
| `max_drawdown` | `float` | Max drawdown |
| `sharpe_ratio` | `float | None` | Sharpe ratio |

## Account Module

```python
client.account.list_accounts(account_type=None, active_only=True, limit=100) -> list[dict]
client.account.get_account(account_id) -> dict
client.account.create_account(name, initial_capital, account_type="simulated", ...) -> dict
client.account.get_account_positions(account_id, asset_code=None) -> list[dict]
client.account.get_account_performance(account_id, start_date=None, end_date=None) -> dict
client.account.get_portfolios(limit) -> list[Portfolio]
client.account.get_portfolio(portfolio_id) -> Portfolio
client.account.get_positions(portfolio_id, asset_code, limit) -> list[Position]
client.account.create_position(portfolio_id, asset_code, quantity, price) -> Position
client.account.update_position(position_id, quantity, price) -> Position
client.account.delete_position(position_id) -> None
```

Unified account methods are the canonical public surface. `portfolio` methods are compatibility helpers for the legacy account ledger.

Canonical REST paths for these methods are under `/api/account/accounts/*`. The module-native `/api/simulated-trading/accounts/*` endpoints remain available as implementation-aligned aliases.

### Portfolio

| Attribute | Type | Description |
|-----------|------|-------------|
| `id` | `int` | Portfolio ID |
| `name` | `str` | Portfolio name |
| `total_value` | `float` | Total value |
| `cash` | `float` | Cash |
| `positions` | `list[Position]` | Positions |

### Trading Cost Config

```python
client.account.get_trading_cost_configs(limit) -> list[dict]
client.account.get_trading_cost_config(config_id) -> dict
client.account.create_trading_cost_config(portfolio_id, min_commission, commission_rate, stamp_duty_rate, transfer_fee_rate) -> dict
client.account.update_trading_cost_config(config_id, commission_rate, min_commission, stamp_duty_rate, transfer_fee_rate, is_active) -> dict
client.account.delete_trading_cost_config(config_id) -> None
client.account.calculate_trading_cost(config_id, action, amount, is_shanghai) -> dict
```

| Field | Type | Default | Description |
|-------|------|---------|-------------|
| `commission_rate` | `float` | 0.00025 | 佣金率（万2.5） |
| `min_commission` | `float` | required | 最低佣金（元，按券商配置显式提供） |
| `stamp_duty_rate` | `float` | 0.001 | 印花税率（千1，仅卖出） |
| `transfer_fee_rate` | `float` | 0.00002 | 过户费率（万0.2，沪市双向） |

## Simulated Trading Module

```python
client.simulated_trading.list_accounts(status=None, account_type=None, limit=100) -> list
client.simulated_trading.get_account(account_id) -> dict
client.simulated_trading.create_account(name, initial_capital, start_date, account_type="simulated") -> dict
client.simulated_trading.execute_trade(account_id, asset_code, side, quantity, price, *, asset_type, idempotency_key) -> dict
client.simulated_trading.get_positions(account_id, asset_code) -> list
client.simulated_trading.get_performance(account_id, start_date, end_date) -> dict
client.simulated_trading.reset_account(account_id, new_initial_capital) -> dict
client.simulated_trading.close_position(account_id, asset_code, close_shares, close_price, *, idempotency_key) -> dict
client.simulated_trading.run_daily_inspection(account_id, strategy_id, inspection_date) -> dict
client.simulated_trading.list_daily_inspections(account_id, limit, inspection_date) -> dict
```

当前 `execute_trade` 仅用于普通模拟账户的 A 股 `equity` 手动交易；`price` 必填，`asset_type` 与 `idempotency_key` 为必填关键字参数，网络重试必须复用同一键。详见 [当前身份用途的普通模拟手动交易](../api/a-share-simulated-current-reference-manual.md)。

`close_position` 必须显式给出整数股数、十进制字符串价格和稳定键；旧两参数调用需迁移。单次请求不会自动重试或跟随重定向；结果未知时保留原意图和键，核对后显式重试。成功必须包含绑定同一交易的完整回执与 `replayed`，不能仅凭 HTTP 200 判断完成。

账户级组合风险报告、已审批压力情景目录和退出压力运行目前没有 SDK 专用方法。服务端路由要求 `SessionAuthentication`；Token 认证不能调用。现有 `AgomTradeProClient(username=..., password=...)` 登录模式会保留 Django 会话并为 POST 附加 CSRF，可以按下例使用已公开的通用请求方法；这仍受服务端账户读取/Owner 权限校验。

```python
client = AgomTradeProClient(username=owner_username, password=owner_password)
report = client.get("api/simulated-trading/accounts/42/portfolio-risk/")
options = client.get("api/simulated-trading/accounts/42/portfolio-risk/scenarios/")
result = client.post(
    "api/simulated-trading/accounts/42/portfolio-risk/pressure-run/",
    json={"scenario_version_id": options["options"][0]["value"], "confirmed": True},
    idempotency_key=stable_run_key,
)
```

运行只可由账户 Owner 发起，必须先明确确认，并对同一输入重用稳定幂等键。已有 `client.risk_center` 情景 API 管理 Risk Center 情景版本，并不等同于按模拟账户运行压力核对。

`unknown` 表示信息不能确认，`expired` 表示有效期不覆盖核对时点，`partial` 表示覆盖不完整；这些状态不能补成零或完整值。`must_not_use_for_decision: true` 表示不得据此作决策。压力结果始终是 `simulation_only` 且 `must_not_execute: true`。通用 `client.get(...)` 返回报告 JSON 字典，不按来源字段做类型筛选；若存在，可选 `sources[].clock_evidence_proof` 会随响应保留。证明的策略截止时间不替代来源时钟，供应方未提供的 `available_at`、`valid_until` 仍为 `null`。收盘快照模式只表达报价时点报告状态，`full_session_state: "unknown"` 不可当作全天交易所状态。

## Equity Module

```python
client.equity.get_stock_score(stock_code, as_of_date) -> dict
client.equity.list_stocks(sector, min_score, limit) -> list
client.equity.get_stock_detail(stock_code) -> dict
client.equity.get_recommendations(regime, limit) -> list
client.equity.analyze_stock(stock_code, as_of_date) -> dict
client.equity.get_financials(stock_code, report_type, limit) -> list
client.equity.get_valuation(stock_code, as_of_date) -> dict
```

## Fund Module

```python
client.fund.get_fund_score(fund_code, as_of_date) -> dict
client.fund.rank_funds(regime="Recovery", max_count=50) -> list[dict]
client.fund.screen_funds(regime=None, custom_types=None, custom_styles=None, min_scale=None, limit=30) -> dict
client.fund.list_funds(fund_type, min_score, limit) -> list
client.fund.get_fund_detail(fund_code) -> dict
client.fund.get_recommendations(regime, fund_type, limit) -> list
client.fund.analyze_fund(fund_code, report_date=None, *, as_of_date=None) -> dict
client.fund.get_nav_history(fund_code, start_date=None, end_date=None, limit=100) -> list[dict]
client.fund.get_performance(fund_code, period) -> dict
client.fund.get_holdings(fund_code, report_date=None, *, as_of_date=None) -> list
```

Fund module canonical notes:

- `fund_code` accepts legacy SDK input like `000001.OF`, but the SDK normalizes it to the backend canonical six-digit code before calling `/api/fund/*`.
- `get_fund_detail()` unwraps the API payload and returns the `fund` object directly.
- `get_nav_history()` unwraps `nav_data`.
- `get_holdings()` unwraps `holdings`.
- `analyze_fund()` and `get_holdings()` prefer `report_date`; `as_of_date` is compatibility-only.
- `list_funds()` is a compatibility wrapper over current ranking results, not a dedicated `/funds/` resource endpoint.

## Sector Module

```python
client.sector.list_sectors(limit) -> list
client.sector.get_sector_score(sector_name, as_of_date) -> dict
client.sector.get_recommendations(regime, limit) -> list
client.sector.analyze_sector(sector_name, as_of_date) -> dict
client.sector.get_sector_stocks(sector_name, order_by, limit) -> list
client.sector.get_hot_sectors(limit) -> list
client.sector.compare_sectors(sector_names) -> dict
```

## Strategy Module

```python
client.strategy.list_strategies(status, limit) -> list
client.strategy.get_strategy(strategy_id) -> dict
client.strategy.create_strategy(name, strategy_type, description, params) -> dict
client.strategy.execute_strategy(strategy_id, as_of_date) -> dict
client.strategy.bind_portfolio_strategy(portfolio_id, strategy_id) -> dict
client.strategy.unbind_portfolio_strategy(portfolio_id) -> dict
client.strategy.get_strategy_performance(strategy_id, start_date, end_date) -> dict
client.strategy.get_strategy_signals(strategy_id, status, limit) -> list
client.strategy.get_strategy_positions(strategy_id) -> list
client.strategy.list_position_rules(strategy_id, is_active, limit) -> list
client.strategy.get_position_rule(rule_id) -> dict
client.strategy.create_position_rule(...) -> dict
client.strategy.update_position_rule(rule_id, **updates) -> dict
client.strategy.evaluate_position_rule(rule_id, context) -> dict
client.strategy.get_strategy_position_rule(strategy_id) -> dict
client.strategy.evaluate_strategy_position_management(strategy_id, context) -> dict
```

## Dashboard Module

```python
client.dashboard.alpha_stocks(
    top_n=10,
    portfolio_id=None,
    pool_mode=None,
) -> dict
client.dashboard.alpha_refresh(
    top_n=10,
    portfolio_id=None,
    pool_mode=None,
) -> dict
client.dashboard.alpha_history(portfolio_id=None, trade_date=None, stock_code=None, stage=None, source=None) -> dict
client.dashboard.alpha_history_detail(run_id) -> dict
client.dashboard.alpha_provider_status() -> dict
client.dashboard.alpha_coverage() -> dict
client.dashboard.alpha_ic_trends() -> dict
```

`pool_mode` 支持：

| Value | Description |
|-------|-------------|
| `strict_valuation` | 严格估值覆盖池。仅筛选当前市场内且最新估值覆盖完整的股票。 |
| `market` | 市场可交易池。优先从资产主数据选当前可交易 A 股。 |
| `price_covered` | 价格覆盖池。仅筛选本地价格库已覆盖的股票。 |

Dashboard Alpha contract 约束：

- `client.dashboard.alpha_stocks()` 返回真实候选时，`contract.recommendation_ready=true`
- `client.dashboard.alpha_refresh()` 只会排队触发 scoped Alpha 推理，不直接返回推荐
- 当 `contract.must_not_treat_as_recommendation=true` 时，调用方不得把返回内容当成当前有效推荐

### Alpha Trigger Module

```python
client.alpha_trigger.list_triggers() -> list[dict]
client.alpha_trigger.get_trigger(trigger_id) -> dict
client.alpha_trigger.create_trigger(payload) -> dict
client.alpha_trigger.list_candidates() -> list[dict]
client.alpha_trigger.get_candidate(candidate_id) -> dict
client.alpha_trigger.update_candidate_status(candidate_id, status) -> dict
```

`status` 支持：`WATCH` / `CANDIDATE` / `ACTIONABLE` / `EXECUTED` / `CANCELLED`

### Decision Rhythm Module

```python
client.decision_rhythm.list_quotas() -> list[dict]
client.decision_rhythm.list_cooldowns() -> list[dict]
client.decision_rhythm.list_requests() -> list[dict]
client.decision_rhythm.submit(payload) -> dict
client.decision_rhythm.submit_batch(payload) -> dict
client.decision_rhythm.summary(payload=None) -> dict
client.decision_rhythm.trend_data(payload=None) -> dict
client.decision_rhythm.reset_quota(payload) -> dict
client.decision_rhythm.update_quota(payload) -> dict
client.decision_rhythm.execute_request(request_id, payload) -> dict
client.decision_rhythm.cancel_request(request_id, reason=None) -> dict
client.decision_rhythm.get_request(request_id) -> dict
```

### Decision Workflow Module

```python
client.decision_workflow.precheck(candidate_id) -> dict
client.decision_workflow.list_recommendations(
    account_id,
    status=None,
    user_action=None,
    security_code=None,
    recommendation_id=None,
    include_ignored=False,
    page=1,
    page_size=20,
) -> dict
client.decision_workflow.refresh_recommendations(
    account_id=None,
    security_codes=None,
    force=False,
    async_mode=True,
) -> dict
client.decision_workflow.apply_recommendation_action(
    recommendation_id,
    action,
    account_id=None,
    note=None,
) -> dict
client.decision_workflow.generate_transition_plan(
    account_id,
    recommendation_ids=None,
) -> dict
client.decision_workflow.get_transition_plan(plan_id) -> dict
client.decision_workflow.update_transition_plan(
    plan_id,
    orders,
) -> dict
client.decision_workflow.preview_execution(
    account_id,
    plan_id=None,
    recommendation_id=None,
    create_request=False,
    market_price=None,
) -> dict
client.decision_workflow.get_funnel_context(
    trade_id="unknown",
    backtest_id=None,
) -> dict
```

`action` 支持：`watch` / `adopt` / `ignore` / `pending`

Transition-plan orders returned by `generate_transition_plan()` and
`get_transition_plan()` include the backend decision contract:

| Field | Type | Description |
|-------|------|-------------|
| `thesis` | `str` | 投资论点或执行摘要 |
| `risk_summary` | `str` | 关键风险/证伪摘要 |
| `reward_risk` | `dict` | 标准收益风险比，含 `entry_price`、`take_profit_price`、`stop_loss_price`、`upside_pct`、`downside_pct`、`ratio` |
| `data_asof` | `str` | 推荐/计划所依据数据时间 |

`update_transition_plan()` accepts order patches such as
`execution_price` / `take_profit_price` / `stop_loss_price` /
`invalidation_rule` / `invalidation_description` / `review_by`; the backend
recalculates `reward_risk` after price changes.

`client.decision_workflow.get_funnel_context()` 返回的 `data["step3_sectors"]` 额外包含：

| Field | Type | Description |
|-------|------|-------------|
| `rotation_data_source` | `str \| null` | `fresh_generation` / `stored_signal` / `stored_signal_fallback` |
| `rotation_is_stale` | `bool` | `true` 表示实时重算失败，当前回退到已落库旧信号 |
| `rotation_warning_message` | `str \| null` | 面向用户的降级提示 |
| `rotation_signal_date` | `str \| null` | 当前展示轮动信号的日期 |

### Pulse Module

```python
client.pulse.get_current() -> dict
client.pulse.get_history(limit=30) -> list[dict]
client.pulse.calculate() -> dict
client.pulse.get_navigator() -> dict
client.pulse.get_action_recommendation() -> dict
```

## Realtime Module

```python
client.realtime.get_price(asset_code) -> dict
client.realtime.get_multiple_prices(asset_codes) -> dict
client.realtime.get_price_history(asset_code, period, limit) -> list
client.realtime.get_market_summary() -> dict
client.realtime.get_sector_performance() -> list
client.realtime.get_top_movers_payload(direction, limit) -> dict
client.realtime.get_top_movers(direction, limit) -> list
client.realtime.list_alerts(status, limit) -> list
client.realtime.create_alert(asset_code, condition, threshold, message) -> dict
client.realtime.delete_alert(alert_id) -> None
```

`get_top_movers_payload()` retains the complete monitored-scope contract, including
`outcome`, fresh-price counts, rankable/unrankable change-percent counts, reliability,
freshness, `must_not_use_for_decision`, and `blocked_reason` for HTTP 200 responses,
including partial and blocked states. Missing or non-finite change percentages are
excluded from ranking without marking the underlying price stale. An
unresolved monitored scope returns HTTP 503; `ServerError.response` carries its null
counts and blocking evidence. The legacy list method returns rows only when the scope
and ranking metrics are complete, reliable, fresh, and explicitly allowed for decision use; otherwise it
raises an SDK exception with the full response attached. The governed MCP capability
preserves the same fields and keeps `movers`/`total_count` aliases for compatibility.

## Data Center Module

```python
client.data_center.list_providers() -> list[dict]
client.data_center.get_provider(provider_id) -> dict
client.data_center.create_provider(payload) -> dict
client.data_center.update_provider(provider_id, payload, partial=True) -> dict
client.data_center.delete_provider(provider_id) -> dict
client.data_center.test_provider_connection(provider_id) -> dict
client.data_center.get_provider_status() -> list[dict]
client.data_center.get_macro_series(indicator_code, start, end, limit, source) -> dict
client.data_center.get_price_history(asset_code, start, end, freq, adjustment, limit) -> dict
client.data_center.get_latest_quotes(asset_code) -> dict
client.data_center.get_fund_nav(fund_code, start, end, limit) -> dict
client.data_center.get_financials(asset_code, limit) -> dict
client.data_center.get_valuations(asset_code, start, end, limit) -> dict
client.data_center.get_news(asset_code, limit) -> dict
client.data_center.get_capital_flows(asset_code, period, limit) -> dict
```

### Quote Snapshot (dict)

| Key | Type | Description |
|-----|------|-------------|
| `stock_code` | `str` | Stock code (Tushare format) |
| `price` | `str` | Current price |
| `change` | `str \| None` | Price change |
| `change_pct` | `float \| None` | Change percentage |
| `volume` | `int \| None` | Volume |
| `amount` | `str \| None` | Turnover amount |
| `turnover_rate` | `float \| None` | Turnover rate |
| `source` | `str` | Provider name |

### Provider Status (dict)

| Key | Type | Description |
|-----|------|-------------|
| `provider_name` | `str` | Provider name |
| `capability` | `str` | realtime_quote/capital_flow/stock_news/technical_factors |
| `status` | `str` | healthy/degraded/circuit_open/unknown |
| `consecutive_failures` | `int` | Consecutive failure count |
| `avg_latency_ms` | `float \| None` | Average latency |

## Exceptions

| Exception | Description | HTTP Status |
|-----------|-------------|-------------|
| `AgomTradeProAPIError` | Base API error | - |
| `AuthenticationError` | Invalid credentials | 401, 403 |
| `ValidationError` | Invalid request data | 400 |
| `NotFoundError` | Resource not found | 404 |
| `ConflictError` | Resource conflict | 409 |
| `RateLimitError` | Rate limit exceeded | 429 |
| `ServerError` | Server error | 5xx |
| `ConnectionError` | Network error | - |
| `TimeoutError` | Request timeout | - |
| `ConfigurationError` | Invalid configuration | - |

## Type Aliases

```python
# Regime types
RegimeType = Literal["Recovery", "Overheat", "Stagflation", "Deflation"]
GrowthLevel = Literal["up", "down", "neutral"]
InflationLevel = Literal["up", "down", "neutral"]

# Signal types
SignalStatus = Literal["pending", "approved", "rejected", "invalidated"]

# Policy types
PolicyGear = Literal["stimulus", "neutral", "tightening", "unclassified"]
```

Policy status and Agent context publish the effective classification in `current_level`.
Its compatibility field `current_gear` maps an observed P0 to `neutral`, P1 to
`tightening`, P2 and P3 to `stimulus`, and PX to `unclassified`. With no
effective observation, the default level is P0 and its gear is `unclassified`.
Read `requires_manual_approval`, `must_not_use_for_decision` and `blocked_reason`
alongside the gear. PX requires manual review even when an observation is present.
P2 and P3 also require review. The SDK keeps these restrictions when a response
omits a flag or sets it to false. Conflicting classifications and observations
after the query cutoff produce an unclassified, blocked result. A stale source
or a reported block reason also prevents decision use. The MCP policy resource
displays these restrictions alongside the observation date.

The workbench summary keeps the feed's last fetch time for compatibility.
That timestamp alone cannot establish an effective policy observation.
Reading the summary, bootstrap or ingestion settings returns model defaults
when the singleton is absent. Only an explicit configuration update saves it.


Company-action owner readbacks retain nullable tax coverage and valuation clocks. If a caller passes through `reference_returns`, preserve `status=unknown`, null amounts, `source_observed_at=null` and `must_not_use_for_decision=true`. Complete rows describe a gross, unreinvested fixed record-date reference holding using currently known original sources; they do not grant account return, available cash or financial permission. See [the owner readback contract](../api/a-share-simulated-current-reference-manual.md#公司行动读回与登记日参考持仓). No dedicated SDK/MCP workflow wrapper is introduced; existing generic TUI bridges retain server authorization and explicit confirmation.
