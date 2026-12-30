# AgomTradePro API 参考文档

> **版本**: v1.1
> **更新**: 2026-03-31
> **Base URL**: `http://localhost:8000/api/`

---

## 概述

AgomTradePro 提供完整的 RESTful API，支持个人投研平台的全部功能，包括：
- 宏观数据采集与 Regime 判定
- 政策事件管理与投资信号验证
- 个股/板块/基金分析
- 回测引擎与事后审计
- 账户管理与风控体系
- AI 辅助分析与报告生成

---

## 目录

1. [宏观与数据中台 (Macro & Data Center)](#1-宏观与数据中台-macro--data-center)
2. [Regime 判定 (Regime)](#2-regime-判定-regime)
3. [政策管理 (Policy)](#3-政策管理-policy)
4. [投资信号 (Signal)](#4-投资信号-signal)
5. [个股分析 (Equity)](#5-个股分析-equity)
6. [板块分析 (Sector)](#6-板块分析-sector)
7. [基金分析 (Fund)](#7-基金分析-fund)
8. [回测引擎 (Backtest)](#8-回测引擎-backtest)
9. [账户管理 (Account)](#9-账户管理-account)
10. [审计分析 (Audit)](#10-审计分析-audit)
11. [AI 分析 (Prompt)](#11-ai-分析-prompt)
12. [筛选器 (Filter)](#12-筛选器-filter)
13. [市场数据 (Market Data)](#13-市场数据-market-data)
14. [自动模拟交易](#14-自动模拟交易)
15. [研究定义登记](#研究定义登记)
16. [宽基 ETF 活动](#宽基-etf-活动)

---

## 宽基 ETF 活动

登录用户通过会话读取 `GET /api/research/etf-activity/`。可传一个 `day`（YYYY-MM-DD），省略时选留存样本的最后交易日。样本覆盖 2014-03-27 至 2024-10-15 的已收录交易日。未知参数、日期无效或重复传参返回 JSON 400，未登录返回 JSON 403，不支持写入。

HTTP 200 时仍须检查 `outcome`。有效样本返回 `partial`，包含观察日、快照时点、成交倍数、成分贡献与证据限制。未配置留存目录、样本缺失或核验失败返回 `blocked` 和空行。两种结果的 `data.must_not_use_for_decision` 均为 `true`。读取不触发采集，成交放大不能证明资金方向或交易者身份。

## 研究定义登记

`POST /api/research/evidence/operator-specs/` 使用员工会话、CSRF 和登记权限。请求为 JSON，包含 `operator_id`、`operator_version`、`research_family`、`output_artifact_type`、`claim_kind`、`method_kind`、`required_input_roles`、`dependency_flags` 和布尔值 `requires_track_record`。

版本为 `v1-` 后接 64 位小写十六进制字符时，省略 `valid_until`。服务端从已激活的完整定义计算首提期限，重复提交保留原期限。其他版本还须传带时区的未来截止时间。请求不得夹带 `contract` 或权限。

普通登记的 201 返回定义与待审对象，登记后仍需独立审批。400 表示字段不符合契约，403 表示登录、权限或 CSRF 校验失败，409 表示当前来源不可用、版本不匹配或登记冲突，503 表示来源完整性等服务异常。

个人项目的「个股估值历史分位」首版由服务器核验当前 Owner、登记权限、精确定义和专项授权。按普通请求提交，不传 `owner_registration_only`。成功的个人闭环对象以 `personal-display-v1:` 开头。首次登记起算 720 小时，重试不延期。由同一 Owner 分别复核、审批、激活、授权、查看和撤销。仍须逐步使用已认证的员工会话，写操作须有 CSRF。其他定义仍需独立审批。详见[个人 Owner 验收范围](../../plans/evidence-governance-and-decision-hard-gate-remediation-plan-2026-08-12.md#2026-12-25-个人-owner-闭环)。

仅需留存单人登记记录时，可对上述摘要版本显式传入 JSON 布尔值 `owner_registration_only: true`。服务器须另有当前有效、逐版本绑定的单人例外。201 返回的 `subject_id` 以 `owner-display:` 开头，仅表示登记成功。此版本不能转为普通待审对象，不能凭此审批、激活、读取或执行。重试使用原请求，授权撤回、到期或快照更换后原回执不能重绑。省略此字段或传入 `false` 均走普通登记，失败时不会切换模式。

### 读取定义与估值历史分位

使用 `GET /api/research/evidence/operator-specs/{operator_id}/versions/{operator_version}/` 读取指定定义。查询参数 `expected_content_hash` 为 64 位小写十六进制内容摘要，`as_of` 为带时区的定义查询时点，不能晚于当前时间。省略 `view` 时只返回定义。

需要查看历史分位时，当前 Owner 须用员工登录会话显式传入 `view=valuation_percentile_history`。不得附带 Token 或内部签名。普通流程由另一位有权限的员工登记。匹配本次专项授权时，可由同一 Owner 登记和审批。两种流程均须激活后另行授权读取。服务端配置固定标的、来源和事实截止时点，客户端不能覆盖。

成功时，200 响应在原定义字段之外附加 `valuation_percentile_history`。其中 `as_of` 是事实截止时点，`data_through` 是最后一个交易日，`expires_at` 是读取期限。`points` 按交易日递增，分位值单位为百分数，范围 0 至 100，缺失的市盈率分位返回 `null`。这些数据仅供展示，禁止用于决策或交易。显式展示响应不得缓存。

参数不合法或重复时返回 400。展示请求的认证方式不符时返回 403。定义、配置或授权不可用时返回 404，不返回部分历史数据，也不会自动改为只读定义。

## 1. 宏观与数据中台 (Macro & Data Center)

### 1.1 宏观数据与治理 API

> **标准前缀**: `/api/data-center/`
> **说明**: 宏观事实、指标目录、量纲规则统一由 Data Center 提供；旧 macro API 已移除。

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/data-center/macro/series/` | GET | 查询宏观时序 |
| `/api/data-center/sync/macro/` | POST | 触发宏观同步 |
| `/api/data-center/indicators/` | GET/POST | 查询或创建指标目录 |
| `/api/data-center/indicators/{code}/` | GET/PATCH/DELETE | 管理单个指标 |
| `/api/data-center/indicators/{code}/unit-rules/` | GET/POST | 查询或创建量纲规则 |
| `/api/data-center/indicators/{code}/unit-rules/{rule_id}/` | GET/PATCH/DELETE | 管理单条量纲规则 |
| `/api/health/` | GET | 系统 liveness 健康检查 |
| `/api/ready/` | GET | 系统 readiness 检查（DB/Redis/Celery） |

#### 请求示例

```bash
# 查询宏观时序
GET /api/data-center/macro/series/?indicator_code=CN_PMI

# 触发宏观同步
POST /api/data-center/sync/macro/
{
  "provider_id": 1,
  "indicator_code": "CN_PMI"
}
```

#### 响应示例

```json
{
  "indicator_code": "CN_PMI",
  "series": [
    {
      "value": 50.8,
      "unit": "指数",
      "display_value": 50.8,
      "display_unit": "指数",
      "original_unit": "指数",
      "reporting_period": "2024-12-01",
      "period_type": "M",
      "published_at": "2024-12-31",
      "source": "akshare"
    }
  ]
}
```

---

## 1.5 数据中台模块 (Data Center)

> **标准前缀**: `/api/data-center/`
> **说明**: 统一 Provider 管理、标准事实表查询与同步入口。

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/data-center/providers/` | GET/POST | 列出或创建 Provider 配置 |
| `/api/data-center/providers/{id}/` | GET/PATCH/DELETE | 获取、更新或删除 Provider |
| `/api/data-center/providers/{id}/test/` | POST | 测试 Provider 连通性 |
| `/api/data-center/providers/status/` | GET | 获取 Provider 健康状态 |
| `/data-center/providers/` | GET | Provider 配置页 |
| `/data-center/monitor/` | GET | Provider 运行状态页 |
| `/api/data-center/assets/resolve/` | GET | 解析 canonical 资产代码 |
| `/api/data-center/macro/series/` | GET | 查询宏观时序 |
| `/api/data-center/prices/history/` | GET | 查询历史价格 |
| `/api/data-center/prices/quotes/` | GET | 查询最新行情 |
| `/api/data-center/funds/nav/` | GET | 查询基金净值时序 |
| `/api/data-center/financials/` | GET | 查询财务事实表 |
| `/api/data-center/valuations/` | GET | 查询估值事实表 |
| `/api/data-center/sectors/constituents/` | GET | 查询板块成分 |
| `/api/data-center/news/` | GET | 查询新闻事实表 |
| `/api/data-center/capital-flows/` | GET | 查询资金流事实表 |
| `/api/data-center/sync/macro/` | POST | 同步宏观事实 |
| `/api/data-center/sync/prices/` | POST | 同步历史价格 |
| `/api/data-center/sync/quotes/` | POST | 同步最新行情 |
| `/api/data-center/sync/funds/nav/` | POST | 同步基金净值 |
| `/api/data-center/sync/financials/` | POST | 同步财务事实 |
| `/api/data-center/sync/valuations/` | POST | 同步估值事实 |
| `/api/data-center/sync/sectors/constituents/` | POST | 同步板块成分 |
| `/api/data-center/sync/news/` | POST | 同步新闻 |
| `/api/data-center/sync/capital-flows/` | POST | 同步资金流 |
| `/api/data-center/financial-availability/governance/apply/` | POST | 由已授权 Owner 追加财务可用性规则或披露策略 |
| `/api/data-center/financial-availability/governance/revoke/` | POST | 由已授权 Owner 追加指定财务可用性记录的撤销事件 |
| `/api/data-center/exchange-calendars/snapshots/capture/` | POST | 采集单个交易所指定日期范围的未发布快照 |

#### 交易日历专项采集

沿用 Django 会话、CSRF 和日历发布权限。专项请求须在 JSON 中加入 `"capture_protocol": "calendar-close-v1"`，并携带 `X-Calendar-Intent` 请求头。普通请求两者均须省略。版本字段与工作进程不匹配时返回 `400`。意图头的值为 64 位小写十六进制摘要，只能选择受信控制器已批准的意图，不能创建意图或授予权限。正文匹配后，普通工作进程收到此头，或专用工作进程缺少有效标识时，返回 `503` 和 JSON 错误码 `CALENDAR_DISPATCH_UNVERIFIED`。

专项采集返回 `201` 后仍待独立核销。结果未知或核销未完成时保留占额，禁止重发、去掉请求头重试或转到普通工作进程。请求体、响应结构和核销条件见[交易日历 HTTP 操作合同](../../api/a-share-calendar-http.md)。

#### 请求示例

```bash
GET /api/data-center/financials/?asset_code=000001.SZ

POST /api/data-center/sync/macro/
{
  "provider_id": 2,
  "indicator_code": "CN_SHIBOR",
  "start": "2025-03-01",
  "end": "2025-03-15"
}
```

#### 财务可用性治理（Owner）

两个治理路由都使用 JSON `POST`。apply 请求包含版本化 `record` 和 `reason`；record
使用 `data_center.financial-availability-record.v1` schema，并提供 `record_id`、
`record_version`、`exchange`、`kind`、`recorded_at`、`content`、`source` 和
`content_sha256`。`kind` 仅接受 `opening_rule` 或 `disclosure_policy`。revoke 请求包含
精确 `target` 记录（`record_id`、`record_version`、`record_content_sha256`、
`apply_event_id`、`apply_event_sha256`）和 `reason`；未知字段会被拒绝。成功返回 HTTP 201
和本地 `owner_event`。

调用者必须使用已登录的 Django Session，并通过服务端 Owner 权限检查；浏览器 POST 须携带
CSRF。此路由只启用 `SessionAuthentication`，SDK/API key 不构成登录会话。

`owner_event` 仅证明这次本地治理配置操作；它不等同于 System Audit、来源原件证明、
数值目录资格或 E1 发布/决策资格。

财务事实保留旧格式的数值输出。原生精确格式通过 `numeric_schema: "native-decimal-v2"`
显式区分，`value` 为无损十进制字符串，并附 `numeric_evidence` 的原始字段、量纲和精度
证据；客户端不得先转为 float 再作精确对账。证据对象本身不授予决策资格，发布读取仍须
通过完整的来源、目录、时间和新鲜度门禁，缺失或复验失败不会按零返回。

---

## 2. Regime 判定 (Regime)

### 2.1 Regime API

> **注意**: 大部分端点需要认证
> **路由格式**: 统一使用 `/api/{module}/{endpoint}/` 格式
> **向后兼容**: 旧格式 `/api/{module}/api/{endpoint}/` 仍可用

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/regime/` | GET | 获取 Regime 历史记录 (需认证) |
| `/api/regime/{id}/` | GET | 获取指定 Regime 详情 (需认证) |
| `/api/regime/health/` | GET | Regime 模块健康检查 (需认证) |
| `/api/regime/current/` | GET | 获取当前 Regime 状态 (需认证) |
| `/api/regime/calculate/` | POST | 计算 Regime 判定 (需认证) |
| `/api/regime/history/` | GET | 获取 Regime 历史趋势 (需认证) |
| `/api/regime/distribution/` | GET | 获取 Regime 分布统计 (需认证) |
| `/regime/dashboard/` | GET | Regime 仪表盘页面 |

#### 请求示例

```bash
# 获取 Regime 列表 (需要认证)
GET /api/regime/
Authorization: Token your_api_token_here

# 获取当前 Regime (需要认证)
GET /api/regime/current/
Authorization: Token your_api_token_here

# 健康检查 (需要认证)
GET /api/regime/health/
```

---

## 3. 政策管理 (Policy)

### 3.1 政策事件 API

> **路由格式**: 统一使用 `/api/{module}/{endpoint}/` 格式
> **说明**: 仅文档化 canonical `/api/policy/` 前缀。

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/policy/events/` | GET | 获取政策事件列表 (需认证) |
| `/api/policy/events/{event_date}/` | GET | 获取指定日期政策事件 (需认证) |
| `/api/policy/events/{event_date}/` | PUT、DELETE | 更新或删除指定日期事件，精确选择时仅传一个正整数 `event_id` |
| `/api/policy/workbench/items/{event_id}/` | GET | 按事件 ID 获取单条详情，记录位于 `item` |
| `/api/policy/workbench/items/` | GET | 按筛选条件读取分页列表，`total` 表示筛选后总条数 |
| `/api/policy/workbench/summary/` | GET | 获取政策工作台摘要 |
| `/api/policy/workbench/bootstrap/` | GET | 获取摘要、默认列表与筛选选项 |
| `/api/policy/events/` | POST | 创建政策事件 (需认证) |
| `/policy/events/` | GET | 政策事件列表页 |
| `/policy/events/new/` | GET | 新增政策事件页面 |
| `/policy/events/{event_date}/` | GET | 兼容详情入口，当前重定向到 `/policy/workbench/` |
| `/api/policy/status/` | GET | 获取当前政策档位 |
| `/api/hedge/pairs/` | GET | 获取对冲配对 |
| `/api/hedge/actions/` | POST | 执行对冲相关计算/动作 |

状态截止日、历史区间、政策级别和精确事件 ID 等单值参数均只接受一个值。可选参数无需筛选时直接省略。显式空值、重复值和反向日期区间返回 JSON 400。工作台列表保留空的可选筛选项，拒绝重复的已声明参数和反向区间。

#### 请求示例

```bash
# 创建政策事件
POST /policy/events/new/
{
  "event_date": "2024-12-31",
  "level": "P1",
  "title": "央行降息",
  "description": "央行下调LPR利率25bp",
  "evidence_url": "https://..."
}
```

#### 响应示例

```json
{
  "id": 1,
  "event_date": "2024-12-31",
  "level": "P1",
  "title": "央行降息",
  "current_level": "P1",
  "is_p2": false,
  "is_p3": false
}
```

---

## 4. 投资信号 (Signal)

### 4.1 投资信号 API

> **注意**: 大部分端点需要认证

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/signal/` | GET/POST | 获取/创建投资信号 (需认证) |
| `/api/signal/active/` | GET | 获取已批准信号；兼容旧调用，推荐新调用使用 `/api/signal/?status=approved` (需认证) |
| `/api/signal/{id}/` | GET | 获取信号详情 (需认证) |
| `/api/signal/health/` | GET | 信号模块健康检查 (需认证) |
| `/signal/manage/` | GET | 信号管理页面 |

`GET /api/signal/` 和 `GET /api/signal/active/` 的筛选与分页参数均为单值。重复传入同名参数会返回 400，即使两个值相同或末值为空。多种筛选条件可以组合使用。

#### 请求示例

```bash
# 获取信号列表 (需要认证)
GET /api/signal/
Authorization: Token your_api_token_here

# 获取已批准信号 (推荐也可用 /api/signal/?status=approved)
GET /api/signal/active/
Authorization: Token your_api_token_here

# 健康检查 (需要认证)
GET /api/signal/health/
```

---

## 4.1 舆情分析 (Sentiment)

### 4.1.1 Sentiment API

> **注意**: 所有端点需要认证

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/sentiment/analyze/` | POST | 分析单条文本情感 |
| `/api/sentiment/batch-analyze/` | POST | 批量分析多条文本 |
| `/api/sentiment/index/` | GET | 获取情绪指数 |
| `/api/sentiment/index/range/` | GET | 获取日期范围内指数 |
| `/api/sentiment/index/recent/` | GET | 获取最近N天指数 |
| `/api/sentiment/health/` | GET | 健康检查 |
| `/sentiment/dashboard/` | GET | 舆情仪表盘页面 |

#### 请求示例

```bash
# 分析文本情感 (需要认证)
POST /api/sentiment/analyze/
Authorization: Token your_api_token_here
{
  "text": "市场今日大涨，投资者信心恢复",
  "source": "news"
}

# 获取情绪指数
GET /api/sentiment/index/?date=2024-12-31
```

---

## 5. 个股分析 (Equity)

### 5.1 个股分析 API

> **主路径**: `/api/equity/`
> **说明**: 仅文档化 canonical `/api/equity/` 前缀。

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/equity/screen/` | POST | 股票筛选 |
| `/api/equity/valuation/{stock_code}/` | GET | 估值分析 |
| `/api/equity/dcf/` | POST | DCF 绝对估值 |
| `/api/equity/regime-correlation/{stock_code}/` | GET | Regime 相关性分析 |
| `/api/equity/comprehensive-valuation/` | POST | 综合估值分析 |
| `/api/equity/multidim-screen/` | POST | 多维度筛选 |
| `/api/equity/pool/` | GET | 获取股票池 |
| `/api/equity/pool/refresh/` | POST | 刷新股票池 |

#### 请求示例

```bash
# 股票筛选
POST /api/equity/screen/
{
  "sector": "医药生物",
  "min_pe": 10,
  "max_pe": 30,
  "min_roe": 15,
  "min_revenue_growth": 10
}
```

#### 响应示例

```json
{
  "count": 25,
  "results": [
    {
      "stock_code": "600519.SH",
      "name": "贵州茅台",
      "sector": "食品饮料",
      "pe_ttm": 28.5,
      "pb": 8.2,
      "roe": 25.3,
      "revenue_growth": 15.2
    }
  ]
}
```

---

## 6. 板块分析 (Sector)

### 6.1 板块分析 API

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/sector/analyze/` | POST | 分析板块轮动 |
| `/api/sector/rotation/` | GET | 获取板块轮动推荐 |
| `/api/sector/update-data/` | POST | 更新板块数据 |

#### 请求示例

```bash
# 获取板块轮动
GET /api/sector/rotation/?window=20

# 获取板块表现
GET /api/sector/rotation/?regime=Recovery&top_n=10
```

---

## 7. 基金分析 (Fund)

### 7.1 基金分析 API

> **主路径**: `/api/fund/`
> **说明**: 仅文档化 canonical `/api/fund/` 前缀。

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/fund/` | GET | 基金 API 根路径（端点清单） |
| `/api/fund/screen/` | POST | 基金筛选 |
| `/api/fund/rank/` | GET | 基金排名 |
| `/api/fund/style/{fund_code}/` | GET | 分析基金风格 |
| `/api/fund/performance/calculate/` | POST | 计算基金业绩 |
| `/api/fund/info/{fund_code}/` | GET | 获取基金信息 |
| `/api/fund/nav/{fund_code}/` | GET | 获取基金净值 |
| `/api/fund/holding/{fund_code}/` | GET | 获取基金持仓 |
| `/api/fund/multidim-screen/` | POST | 多维度筛选 |

#### 请求示例

```bash
# 基金筛选
POST /api/fund/screen/
{
  "fund_type": "股票型",
  "min_annual_return": 10,
  "max_drawdown": 30,
  "min_sharpe": 0.5
}
```

---

## 8. 回测引擎 (Backtest)

### 8.1 回测 API

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/backtest/backtests/` | GET | 获取回测列表 |
| `/api/backtest/backtests/{id}/` | GET | 获取回测详情 |
| `/api/backtest/run/` | POST | 运行回测 |
| `/api/backtest/validate/` | POST | 验证策略 |

#### 请求示例

```bash
# 运行回测
POST /api/backtest/run/
{
  "start_date": "2020-01-01",
  "end_date": "2024-12-31",
  "rebalance_frequency": "monthly",
  "signals": ["000300.SH", "000905.SH"],
  "initial_capital": 1000000,
  "use_pit": true
}
```

#### 响应示例

```json
{
  "id": 1,
  "total_return": 85.5,
  "annualized_return": 16.8,
  "sharpe_ratio": 1.2,
  "max_drawdown": -18.5,
  "trade_count": 48
}
```

---

## 9. 账户管理 (Account)

### 9.1 账户 API

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/account/accounts/` | GET | 获取统一账户列表（canonical，支持 `account_type` 过滤） |
| `/api/account/accounts/` | POST | 创建统一账户（支持 `account_type`） |
| `/api/account/accounts/{id}/` | GET | 获取统一账户详情 |
| `/api/account/accounts/{id}/positions/` | GET | 获取统一账户持仓 |
| `/api/account/accounts/{id}/trades/` | GET | 获取统一账户交易记录 |
| `/api/account/accounts/{id}/performance/` | GET | 获取统一账户绩效摘要 |
| `/api/account/accounts/{id}/performance-report/` | GET | 获取统一账户区间业绩报告 |
| `/api/account/accounts/{id}/valuation-snapshot/` | GET | 获取统一账户时点估值表 |
| `/api/account/accounts/{id}/valuation-timeline/` | GET | 获取统一账户估值时间线 |
| `/api/account/accounts/{id}/benchmarks/` | GET/PUT | 获取或更新统一账户基准配置 |
| `/api/account/accounts/{id}/inspections/run/` | POST | 运行账户日更巡检并附带只读调仓预览 |
| `/api/simulated-trading/accounts/{id}/inspections/run/` | POST | 日更巡检兼容路由（SDK 仍使用此入口） |
| `/api/account/accounts/{id}/m1-risk-policy-revisions/` | POST | 当前账户 Owner 发布一个 M1 风险版本 |
| `/api/account/accounts/{id}/m1-risk-policy-revisions/{risk_policy_version}/revoke/` | POST | 当前账户 Owner 追加撤销指定 M1 风险版本 |
| `/api/simulated-trading/accounts/` | GET | 统一账户模块原生入口（与 canonical 等价） |
| `/api/account/portfolios/` | GET | 获取投资组合列表 |
| `/api/account/portfolios/{id}/` | GET | 获取组合详情 |
| `/api/account/positions/` | GET | 获取持仓列表 |
| `/api/account/transactions/` | GET/POST | 获取交易记录列表 / 创建交易记录 |
| `/api/account/transactions/{id}/` | GET | 获取交易记录详情 |
| `/api/account/capital-flows/` | GET | 获取资金流水 |
| `/api/account/profile/` | GET | 获取账户配置 |
| `/api/account/portfolios/{id}/allocation/` | GET | 获取资产配置 |
| `/api/account/health/` | GET | 账户健康检查 |

说明：
- `account_id + account_type` 是当前统一账户主口径，canonical 路径为 `/api/account/accounts/*`。
- `/api/simulated-trading/accounts/*` 是统一账户模块原生路径，功能与 canonical 对齐。
- `/api/account/portfolios/*` 保留为旧账本兼容入口。

### 9.2 交易费用可用性与响应契约

`/api/account/transactions/` 是现有交易记录入口：GET 返回当前用户范围内的分页列表，POST 创建交易；`/api/account/transactions/{id}/` 的 GET 返回当前用户范围内的单笔记录。创建请求中的 `portfolio` 是旧 Account `PortfolioModel` 主键，`position` 是旧 Account `PositionModel` 主键；这两个字段不接受 canonical `SimulatedAccount` / `account_id`。创建请求先验证组合归属，再检查可选持仓；当组合和持仓均不属于当前用户时，优先返回组合归属拒绝。费用字段随交易记录读写，不新增费用汇总 API。

创建请求中的 `commission`、`slippage`、`stamp_duty`、`transfer_fee` 均为可选非负金额。省略、`null` 或空字符串表示未知；显式 `0` 表示已知的零金额。客户端提交的 `*_known` 字段由服务端控制，会被忽略，不能用来声明费用已采集。

HTTP 创建和后台修正表单的费用最多接受两位小数，单项上限为 `99999999.99`。手工成交导入对已提供的费用按分使用 `ROUND_HALF_UP` 归一化，并在舍入后检查同一上限；例如 `0.005` 为 `0.01`，`0.004` 为已采集的 `0.00`。缺失或空白不参与舍入，原始导入文本保留在审计字段中。

响应中的金额和可用性标记按以下语义配对：

| `*_known` | 费用金额 | 含义 |
|---|---|---|
| `true` | JSON decimal 字符串（例如 "0.00"，包括零） | 已采集的实际费用 |
| `false` | `null` | 明确未采集；底层占位值不作为实际金额返回 |
| `null` | `null` | 可用状态未声明/未知（包括历史记录或未显式设置状态的记录） |

创建成功仍返回 HTTP `201`，保留现有响应字段并返回四项费用及只读 `*_known` 标记；响应不增加 `id`。`GET` 列表和详情返回相同的费用/标记语义。

| 状态码 | 边界 |
|---|---|
| `400` | 请求字段不合法，例如费用为负数，或组合/持仓引用无效。 |
| `403` | 已认证用户没有相应交易权限，或不能在目标组合/持仓下创建交易。 |
| `404` | 交易详情不存在或不属于当前用户；无效详情 ID 也按未找到处理。 |
| `405` | 该交易 API 不支持的 HTTP 方法；交易记录保持追加式，详情不支持 PATCH/DELETE。 |

后台“修正交易费用”入口允许逐项修正：留空表示保留该项原值和状态，输入 `0` 表示已知的零金额；至少提交一项费用。历史字段迁移只添加可空状态，不从旧占位值或估算值推断实际费用。迁移到账本时，已存在映射的交易按幂等规则跳过；对尚未映射的交易，只有四项 `*_known` 全部为 `true` 才迁移，否则跳过并计入未知费用跳过数。

这些费用值保留记录中的原始金额口径；当前接口不做币种换算或人民币归一。当前公开 Account 交易接口提供记录创建、列表和详情，不提供费用聚合端点。

### 9.3 M1 Risk Policy Revision and Daily Inspection Preview API

M1 风险版本仅绑定活动的模拟账户及其当前 Owner 提交的明确限额。发布时服务端从账户和当前
Owner 可见的策略/规则来源读取快照；请求中的操作者始终来自认证身份，不能由请求体指定。
`risk_policy_version` 是新风险版本身份，不能用旧策略/规则的 `strategy_version` 或
`legacy_rule_version` 代替。

#### 发布风险版本

```http
POST /api/account/accounts/{account_id}/m1-risk-policy-revisions/
Content-Type: application/json
Idempotency-Key: <owner-submission-key>
```

请求体使用扁平字段。`strategy_id` 可省略；若传入，必须是当前 Owner 可见的策略。三种风险条件都要显式声明：
`reason` 必填且最多 2000 字符；每个不适用原因最多 500 字符。

| 状态字段值 | 百分数字段 | 原因字段 | 含义 |
|---|---|---|---|
| `applicable` | 必填，0–100，最多 3 位小数 | 留空/省略 | Owner 提交可核验的百分比限制 |
| `not_applicable` | 留空/省略 | 必填，最多 500 字符 | 该维度有明确的不适用原因；存在已配置限制时不能这样省略 |
| `unknown` | 留空/省略 | 留空/省略 | 信息未知，不提供可执行限制；存在已配置限制时不能用它省略限制 |

```json
{
  "strategy_id": 17,
  "effective_from": "2026-10-27T09:30:00+08:00",
  "effective_until": "2026-12-31T15:00:00+08:00",
  "reason": "Reviewed the current account and strategy risk limits.",
  "max_single_position_applicability": "applicable",
  "max_single_position_limit_pct": "19",
  "max_total_position_applicability": "applicable",
  "max_total_position_limit_pct": "50",
  "max_stop_loss_applicability": "applicable",
  "max_stop_loss_limit_pct": "7"
}
```

`effective_from` 和 `effective_until` 必须是带时区的 ISO 8601 时间，且前者早于后者；发布不能追溯到
服务器记录的 `known_at` 之前。可适用限制不得放宽当前已配置的账户或策略限制。成功返回
`201 application/json`，包含 `risk_policy_version`、账户及有效期、实际 `known_at`、
`source_binding` 和初始 `risk_falsification`。`legacy_rule_version` 单独返回 `null`，不承载新版本身份。

#### 撤销风险版本

```http
POST /api/account/accounts/{account_id}/m1-risk-policy-revisions/{risk_policy_version}/revoke/
Content-Type: application/json
Idempotency-Key: <owner-revocation-key>

{"reason": "I withdraw this M1 risk decision."}
```

成功返回 `200 application/json`，包含指定版本、真实 `revoked_at`、认证 Owner 的
`revoked_by_user_id`、原因及 `revocation_status: "revoked"`。撤销以追加审计事件记录，不修改原风险版本。

发布和撤销都要求当前请求先通过账户 Owner 授权，再查幂等结果。`Idempotency-Key` 必填，长度为
1–192，不能含空白。授权仍有效时，同 Owner、账户、操作、键和相同请求体的重试重放原回执；发布重放
保留原版本和 `known_at`，撤销重放保留原审计回执。同键改请求体返回 `409`；用新键再次撤销已撤销版本也返回 `409`。

| 操作 | 状态码 | 边界 |
|---|---|---|
| 发布 | `201` | 已发布新版本，或对原始成功请求做授权后的匹配重放 |
| 发布 | `400` | 输入/时间窗/限制无效，或幂等键缺失、无效 |
| 发布 | `403` | 当前用户不是该活动模拟账户的 Owner，或账户来源不可用 |
| 发布 | `409` | 同键请求体冲突，或已绑定来源无法安全读取 |
| 撤销 | `200` | 已追加撤销审计，或对原始成功请求做授权后的匹配重放 |
| 撤销 | `400` | 原因或幂等键无效 |
| 撤销 | `403` | 当前用户不是该活动模拟账户的 Owner |
| 撤销 | `404` | 该账户下不存在指定风险版本 |
| 撤销 | `409` | 同键请求体冲突、版本已经撤销，或来源损坏 |

#### 普通账户巡检和只读调仓预览

```http
POST /api/account/accounts/{account_id}/inspections/run/
Content-Type: application/json

{
  "strategy_id": 17,
  "inspection_date": "2026-10-27",
  "auto_create_proposal": false
}
```

现有 SDK 兼容路径 `/api/simulated-trading/accounts/{account_id}/inspections/run/` 使用相同的请求字段。
`strategy_id`、`inspection_date`、`auto_create_proposal` 和 `temporary_target_weights` 均保持既有契约；
`auto_create_proposal` 默认 `false`。普通响应为 JSON，`reports[0].plan` 包含
`read_only: true`、`execution_submitted: false` 和 `risk_context`。预览不提交订单、不改持仓或现金；
显式开启既有 `auto_create_proposal` 只创建提案，不等于交易执行。临时目标通过
`temporary_target_weights` 提交时不能同时指定 `strategy_id`，也不能请求自动创建提案。

预览只在 M1 版本当前有效且其账户/策略来源仍匹配时返回 `qualified`。缺少、未知、过期、撤销或来源
变化均保留对应资格状态及阻断原因；不会用旧 `legacy_rule_version` 或零值代替未知风险，BUY 会保持阻断。

---

### 9.4 模拟账户组合风险报告与退出压力情景

以下接口使用 `/api/simulated-trading` 路由。三者都要求已登录会话（DRF `SessionAuthentication`）；两个 GET 要求目标模拟账户读取权限，压力 POST 要求该账户 Owner 权限。跨账户或无权访问返回 `403`。API Token 认证不满足这里的会话要求；SDK 的 `username/password` 模式会通过站点登录建立 Django 会话并附带 CSRF，可使用现有通用请求方法。当前 SDK 没有组合风险专用方法，MCP 服务器使用 API Token 且没有对应 capability。

| 端点 | 方法 | 描述 |
|---|---|---|
| `/api/simulated-trading/accounts/{account_id}/portfolio-risk/` | GET | 只读读取账户组合风险报告；不接受查询参数 |
| `/api/simulated-trading/accounts/{account_id}/portfolio-risk/scenarios/` | GET | 只读读取当前可选的已审批压力情景及其版本值；不接受查询参数 |
| `/api/simulated-trading/accounts/{account_id}/portfolio-risk/pressure-run/` | POST | 由账户 Owner 明确确认后运行一次模拟退出压力核对 |

两个 GET 接口只读取数据。空情景目录返回空列表，不会选用默认情景。压力运行只能通过专用 `/pressure-run/` 子资源提交。它只接受 `application/json`，请求体必须且只能包含 `scenario_version_id` 与字面值 `confirmed: true`，并要求 `Idempotency-Key`（1–192 个字符且不含空白）。由于使用浏览器会话，POST 还受 CSRF 校验。运行会记录压力核对结果，不提交订单、不释放预留、不更改现金或持仓；同一键绑定不同输入返回 `409`。

| 运行结果字段 | 含义 |
|---|---|
| `outcome` | `allowed`、`blocked`、`partial` 或 `unknown` 描述风险检查结果；HTTP `200` 不等同于交易许可 |
| `freshness` | `qualified_snapshot` 表示来源/规则通过本次报告配置的有效期核验；`expired` 表示有效期已过；`unknown` 表示无法确认 |
| `reliability` | `source_bound` 表示来源已绑定；`partial` 表示证据覆盖不完整；`unknown` 表示来源可靠性无法确认 |
| `must_not_use_for_decision` | `true` 时不得据此作决策。单个来源的限制也会原样保留，不能由客户端忽略 |
| `scope` / `must_not_execute` | 固定为 `simulation_only` / `true`；压力结果没有下单或实盘执行权限 |

`unknown`、`expired` 或 `partial` 不是零值或完整覆盖。来源禁止标记、用途限制或覆盖不足都必须继续显示为限制；不能因为 `outcome` 是 `allowed` 就把这些字段解释成交易许可。报告可以给出来源时点、用途和覆盖说明；普通界面不应展示内部证据哈希。

每项来源可选带有 `clock_evidence_proof`，用于解释该来源通过的受策略约束时钟证明；没有适用证明时字段可以省略。证明中的策略截止时间与来源自身时钟分开：`observed_at`、`observed_on`、`available_at`、`valid_until` 仍表示来源证据本身，未由供应方提供的 `available_at` 或 `valid_until` 保持 `null`，不能拿策略截止时间补写。若 `clock_evidence_mode` 为 `policy_bounded_close_snapshot_state`，`reported_trading_state: "TRADING"` 只描述报价时点，`full_session_state: "unknown"` 保留全天状态未知；`policy_acceptance_deadline` 是该模拟证明可用的最早策略边界，不代表供应方声明的失效时间，也不授予交易权限。

| 状态码 | 边界 |
|---|---|
| `200` | 报告或情景目录读取成功，或压力核对完成；仍需按业务结果字段解释 |
| `400` | 参数、确认、JSON 类型或幂等标识无效 |
| `403` | 未登录、账户超出读取范围，或非 Owner 请求运行压力核对 |
| `409` | 幂等键已绑定到不同压力输入 |
| `503` | 一致性读取或风险评估暂不可用；不会回退为通过 |
| `405` | 对只读报告/情景目录提交 POST，或对压力运行路由提交 GET 等不支持的方法 |

SDK 会话调用示例（`scenario_version_id` 应取自情景目录的 `value`；账户 Owner 必须先明确确认）：

```python
from agomtradepro import AgomTradeProClient

client = AgomTradeProClient(username=owner_username, password=owner_password)
report = client.get("api/simulated-trading/accounts/42/portfolio-risk/")
options = client.get("api/simulated-trading/accounts/42/portfolio-risk/scenarios/")
result = client.post(
    "api/simulated-trading/accounts/42/portfolio-risk/pressure-run/",
    json={"scenario_version_id": options["options"][0]["value"], "confirmed": True},
    idempotency_key=stable_run_key,
)
```

当前 SDK 没有组合风险专用方法，MCP 没有对应 capability；SDK 的 `risk_center` 情景管理与此处按账户运行退出压力核对是不同用途。OpenAPI 应在正式整合时通过 `python scripts/generate_openapi.py` 生成，并通过 `--check` 核对唯一版本化产物 `docs/testing/api/openapi.yaml`。

### 9.5 模拟调仓计划与逐笔订单旅程

以下计划接口只接受 Django 登录会话（DRF `SessionAuthentication`）；POST 还要求同源 CSRF。目标账户的 Owner 才能创建计划、申请人工复核、创建后继版本或发起单笔订单预览。获准查看的只读账户可使用 GET，但所有 POST 仍由服务端权限和当前计划资格复核。跨账户访问返回不泄露账户/计划是否存在的 `403`。API Token 与 SDK Token 模式不能直连这些 Session-only 计划路由。计划任务对应的 TUI actions 也标记 `session_auth_required`：通过通用 `/api/tui/actions/{action_key}/run/`（包括 MCP `terminal_execute_user_action`）时，外层 action-run 必须先验证真实 Django 会话；Token 请求在内部 executor 调用前返回 `403/tui_session_auth_required`，不会被升级成 SessionAuthentication。SDK 用户名/密码会话模式仍可按本节使用。

| 端点 | 方法 | 行为 |
|---|---|---|
| `/api/simulated-trading/accounts/{account_id}/rebalance-plans/` | GET | 列出最多 20 个当前用户可读的已保存版本；不接受查询参数 |
| 同上 | POST | 按当前服务端账户事实生成并保存一个版本；仅接受 `target_weights` 与 `reference_price_basis` |
| `/api/simulated-trading/accounts/{account_id}/rebalance-plans/{plan_id}/` | GET | 读取选定版本；必须提供 `plan_version` 和 `revision_hash`，没有“最新版本”别名 |
| `.../{plan_id}/review/` | POST | 针对精确版本提交人工复核申请；不批准计划，也不启用执行权限 |
| `.../{plan_id}/successor/` | POST | 在成交或账户事实变化后，按服务器重读结果显式生成后继版本；旧复核不会自动继承 |
| `.../{plan_id}/reconciliation/` | GET | 读取所选精确版本的真实成交、有效预留、释放数量及当前账户对账 |
| `.../{plan_id}/orders/{order_ordinal}/preview/` | POST | 按精确订单行和用户明确输入的数量/限价生成普通模拟订单预览；不会预留或成交 |

所有计划资源上的变更请求必须使用 `Idempotency-Key` 请求头，长度 1–128，首字符为字母或数字，其余仅可含字母、数字、点、下划线、冒号或连字符；重试须复用原键和原始输入。请求体不接受现金、持仓、价格、风险、费用、证券身份或订单方向等事实；数量和限价只表示用户意图，服务端会重新核对计划版本、来源、账户占用、费用和订单资格。单笔预览返回既有模拟订单确认 continuation；只有用户再次明确确认才会建立本地模拟订单预留。后续普通 Owner 确认使用 continuation 中的 `order_key` 和 `preview_token`，不再另造订单键：调用 `POST /api/simulated-trading/accounts/{account_id}/orders/by-key/{order_key}/confirm/`，请求体含 `preview_token`、`confirmed: true`，并保留原 `market_purpose`（如响应要求）。若确认结果不确定，先用同一 `order_key` 调用 `GET /api/simulated-trading/accounts/{account_id}/orders/by-key/{order_key}/` 查回原订单，不要重新预览或生成替代键。成交撮合与撤销仍使用现有 Owner 订单接口：`POST /api/simulated-trading/accounts/{account_id}/orders/{order_id}/match/` 只保存一笔按所选交易日的撮合决定；需另行明确调用 `POST /api/simulated-trading/accounts/{account_id}/orders/{order_id}/decisions/{decision_id}/apply/` 才会将已核对结果入账。`POST /api/simulated-trading/accounts/{account_id}/orders/{order_id}/cancel/` 只释放未成交的当前剩余预留；成交回执可用 `GET /api/simulated-trading/accounts/{account_id}/orders/{order_id}/fills/` 核对。Owner 写操作继续使用会话与 CSRF，并经过原 Owner、账户锁、来源及账本校验；计划不会自动连续提交多笔订单或把未成交 SELL 计作现金。

| 状态码 | 边界 |
|---|---|
| `200` | 读取、计划版本创建/复核申请或单笔预览响应完成；业务 outcome / plan capability 仍须按响应解释 |
| `400` | 请求字段、精确金额文本、确认值或 `Idempotency-Key` 无效 |
| `403` | 未登录、越权账户/计划，或没有写权限 |
| `404` | 精确计划版本不存在或不可读 |
| `409` | 版本/来源/资源已变化，或幂等键绑定了不同输入；先重新读取再决定下一步 |
| `503` | 当前服务/一致性读取不可用；不回退为许可 |
| `405` | 对只读路径执行写方法，或调用不支持的方法 |

Python SDK 的 `username/password` 会话模式可用通用 `get`/`post` 调用受支持端点并附带 CSRF；它没有计划专用方法。API Token 模式不能调用这些接口。MCP 没有计划管理、计划订单预览或计划执行 capability，也不能用普通 `trading.submit.simulated_order` 冒充计划绑定订单。OpenAPI 在正式整合时通过 `python scripts/generate_openapi.py` 生成，并通过 `--check` 核对唯一版本化产物 `docs/testing/api/openapi.yaml`。

### 9.6 持仓证券财报披露资料核对

`GET /api/simulated-trading/accounts/{account_id}/holding-disclosures/?asset_code=600000.SH` 要求真实 Django 登录会话，以及对活动模拟账户的读取权限和该证券的正持仓。Owner 与有效观察者均可读取；账户不可读、失活、不存在或未持有该精确证券统一返回 `404`。只接受一个不带首尾空白、最多 20 字符的 `asset_code`，不自动推断或补全证券代码；重复、额外、缺失或无效参数返回 `400` 和 `detail`。

正常完成读取返回 JSON `200`，业务结果仍须看 `outcome`（`partial` / `blocked`），不能仅凭状态码认定资料完整。根字段包括 `account_id`、`asset_code`、`as_of`（本次读取时间）、`scope: "simulation_only"`、`read_only: true`、`must_not_use_for_decision: true`、`must_not_execute: true`、`freshness`、`reliability`、`coverage_note`、`blocked_reason` 和 `rows`。来源自身禁止使用时返回 `blocked` 与稳定原因、空行；无资料时保持 `partial`，不能解释为没有公告。未登录或仅 API Token 认证返回 `403`；服务未组装返回 `503/detail`；不支持的写方法返回 `405`。

每行是当前发布成员中的一个财务指标，最多 20 条，并非 20 份公告。字段为 `asset_code/metric_code/value/unit/period_end/period_type/report_date/announced_at/available_at/fetched_at/source/source_record_id/raw_payload_hash`。报告日期保留日期精度，各源时间保留原始带时区值，缺失时间保持 `null`；空的可选证据标识统一为 `null`，非空坏哈希及未来或无时区时钟受阻。证据标识在传输契约中保留，普通 TUI 隐藏技术标识，首屏说明覆盖不完整和用途限制。

该读取不刷新 Provider、不启动任务、不发布事实、不写入资金/持仓/交易；不提供完整公告修订、公司行为历史、生效或到账日，也不计算现金、股份、税费。SDK 的 `username/password` 会话模式可通过通用 `get` 调用此路径，没有披露资料专用方法；API Token 模式及当前 MCP 不能调用。TUI 的 `simulated-trading.holding-disclosures` 也发布 `session_auth_required: true`，通用 action-run 在 executor 之前拒绝非会话认证，失败后清除上次资料。

## 10. 审计分析 (Audit)

### 10.1 审计 API

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/audit/reports/generate/` | POST | 生成审计/归因报告 |
| `/api/audit/summary/` | GET | 获取审计汇总 |
| `/api/audit/operation-logs/` | GET | 获取操作日志 |
| `/api/audit/decision-traces/` | GET | 获取决策轨迹 |

---

## 11. AI 分析 (Prompt)

### 11.1 AI 分析 API

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/chat/web/` | POST | 网页端统一聊天接口，供首页与 `AgomChatWidget` 复用 |
| `/api/prompt/chat` | POST | AI 对话 |
| `/api/prompt/chat/providers` | GET | 获取 AI 提供商列表 |
| `/api/prompt/chat/models` | GET | 获取 AI 模型列表 |
| `/api/prompt/signals/generate` | POST | 生成投资信号 |
| `/api/prompt/reports/generate` | POST | 生成分析报告 |
| `/api/prompt/chains/` | GET | 获取 Chain 列表 |
| `/api/prompt/templates/` | GET | 获取 Prompt 模板 |

补充文档：

- [Shared Web Chat API 文档](/D:/githv/agomTradePro/docs/api/web-chat-api.md)

#### 请求示例

```bash
# 网页端统一聊天
POST /api/chat/web/
{
  "message": "当前系统是什么状态",
  "session_id": "optional-session-id",
  "context": {
    "history": []
  }
}

# AI 对话
POST /api/prompt/chat/
{
  "provider": "openai",
  "model": "gpt-4",
  "messages": [
    {"role": "user", "content": "分析当前 Regime 并给出投资建议"}
  ]
}

# 生成报告
POST /api/prompt/report-generation/
{
  "template_id": "regime_analysis_report",
  "context": {"as_of_date": "2024-12-31"}
}
```

---

## 12. 筛选器 (Filter)

### 12.1 筛选器 API

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/filter/` | GET | 获取筛选器列表 |
| `/api/filter/get-data/` | POST | 获取已保存筛选/滤波数据 |
| `/api/filter/` | POST | 应用筛选器 |
| `/api/filter/health/` | GET | 筛选器健康检查 |

---

## 13. 决策工作流 (Decision Workflow)

### 13.1 决策工作流 API

> **注意**: 所有端点需要认证

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/decision-workflow/precheck/` | POST | 决策预检查 |
| `/api/decision/workspace/recommendations/` | GET | 获取统一推荐列表 |
| `/api/decision/workspace/recommendations/refresh/` | POST | 刷新统一推荐 |
| `/api/decision/workspace/recommendations/action/` | POST | 记录用户对推荐的动作 |
| `/api/decision/funnel/context/` | GET | 获取决策漏斗上下文 |

#### `/api/decision/funnel/context/` Step 3 补充字段

`data.step3_sectors` 除 `sector_recommendations` 和 `rotation_signals` 外，还返回轮动可靠性元数据：

| 字段 | 类型 | 说明 |
|------|------|------|
| `rotation_data_source` | string \| null | `fresh_generation` / `stored_signal` / `stored_signal_fallback` |
| `rotation_is_stale` | boolean | 是否回退到历史已落库 signal |
| `rotation_warning_message` | string \| null | 回退时给前端/Agent 的提示文案 |
| `rotation_signal_date` | string \| null | 当前轮动信号日期 |

### 13.2 决策预检查 API

`POST /api/decision-workflow/precheck/`

执行决策前的综合检查，包括 Beta Gate、配额、冷却期和候选状态。

#### 请求示例

```bash
POST /api/decision-workflow/precheck/
Authorization: Token your_api_token_here
{
  "candidate_id": "cand_xxx"
}
```

#### 响应示例

```json
{
  "success": true,
  "result": {
    "candidate_id": "cand_xxx",
    "beta_gate_passed": true,
    "quota_ok": true,
    "cooldown_ok": true,
    "candidate_valid": true,
    "warnings": [],
    "errors": []
  }
}
```

#### 检查项说明

| 检查项 | 说明 |
|--------|------|
| `beta_gate_passed` | 资产是否通过 Beta Gate（环境准入） |
| `quota_ok` | 配额是否充足（决策次数限制） |
| `cooldown_ok` | 是否在冷却期外 |
| `candidate_valid` | 候选状态是否仍有效（ACTIONABLE） |

---

## 14. 决策频率 (Decision Rhythm)

### 14.1 决策频率 API

> **注意**: 大部分端点需要认证

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/decision-rhythm/quotas/` | GET | 获取配额列表 |
| `/api/decision-rhythm/cooldowns/` | GET | 获取冷却期列表 |
| `/api/decision-rhythm/requests/` | GET | 获取决策请求列表 |
| `/api/decision-rhythm/requests/{request_id}/` | GET | 获取决策请求详情 |
| `/api/decision-rhythm/submit/` | POST | 提交决策请求 |
| `/api/decision-rhythm/submit-batch/` | POST | 批量提交决策请求 |
| `/api/decision-rhythm/requests/{request_id}/execute/` | POST | 执行决策请求 |
| `/api/decision-rhythm/requests/{request_id}/cancel/` | POST | 取消决策请求 |
| `/api/decision-rhythm/reset-quota/` | POST | 重置配额 |
| `/api/decision-rhythm/summary/` | GET/POST | 获取决策摘要 |
| `/api/decision-rhythm/trend-data/` | GET/POST | 获取趋势数据 |

### 14.2 提交决策请求 API

`POST /api/decision-rhythm/submit/`

#### 请求示例

```bash
POST /api/decision-rhythm/submit/
Authorization: Token your_api_token_here
{
  "asset_code": "000001.SH",
  "asset_class": "a_share",
  "direction": "BUY",
  "priority": "HIGH",
  "trigger_id": "cand_xxx",
  "candidate_id": "cand_xxx",
  "execution_target": "SIMULATED",
  "reason": "来源候选 cand_xxx",
  "expected_confidence": 0.78,
  "quota_period": "WEEKLY"
}
```

#### 新增字段说明（V3.4+）

| 字段 | 类型 | 说明 |
|------|------|------|
| `candidate_id` | string | 关联的 Alpha 候选 ID（可选） |
| `execution_target` | string | 执行目标：NONE/SIMULATED/ACCOUNT（可选，默认 NONE） |

### 14.3 执行决策请求 API

`POST /api/decision-rhythm/requests/{request_id}/execute/`

将已批准的决策请求执行到指定目标（模拟盘或账户持仓）。

> **权限要求**: 用户必须已登录；模拟盘执行还要求该用户拥有目标模拟账户。

#### 模拟盘执行请求

```bash
POST /api/decision-rhythm/requests/req_xxx/execute/
Authorization: Token your_api_token_here
{
  "target": "SIMULATED",
  "sim_account_id": 1,
  "asset_code": "000001.SH",
  "action": "buy",
  "quantity": 1000,
  "price": "12.3500",
  "reason": "按决策请求执行"
}
```

模拟盘 BUY/SELL 经当前身份用途的结算 UoW，价格按最多 12 位、4 位小数验证。决策请求 ID 派生稳定幂等键；重试同一请求不会重复记账。缺少当前身份、正式日历、Risk V3 或费用证据时阻断写入并返回 JSON 400；成交结果无法确定时返回 JSON 409，请保留原请求核对，不要创建另一笔请求重试。

#### 账户记录请求

```bash
POST /api/decision-rhythm/requests/req_xxx/execute/
Authorization: Token your_api_token_here
{
  "target": "ACCOUNT",
  "portfolio_id": 9,
  "asset_code": "000001.SH",
  "shares": 1000,
  "avg_cost": 12.35,
  "current_price": 12.35,
  "reason": "按决策请求落地持仓"
}
```

#### 执行成功响应

```json
{
  "success": true,
  "result": {
    "request_id": "req_xxx",
    "execution_status": "EXECUTED",
    "executed_at": "2026-03-01T10:00:00+08:00",
    "execution_ref": {
      "trade_id": "trd_xxx",
      "account_id": 1
    },
    "candidate_status": "EXECUTED"
  }
}
```

### 14.4 取消决策请求 API

`POST /api/decision-rhythm/requests/{request_id}/cancel/`

#### 请求示例

```bash
POST /api/decision-rhythm/requests/req_xxx/cancel/
Authorization: Token your_api_token_here
{
  "reason": "市场条件变化"
}
```

### 14.5 决策请求状态机

| 状态 | 说明 |
|------|------|
| `PENDING` | 待执行 |
| `EXECUTED` | 已执行 |
| `FAILED` | 执行失败 |
| `CANCELLED` | 已取消 |

---

## 错误码

| 状态码 | 描述 |
|--------|------|
| 200 | 成功 |
| 201 | 创建成功 |
| 400 | 请求参数错误 |
| 401 | 未授权 |
| 403 | 禁止访问 |
| 404 | 资源不存在 |
| 500 | 服务器错误 |

#### 错误响应示例

```json
{
  "error": "Validation Error",
  "detail": "Invalid asset_code format",
  "code": "invalid_asset_code"
}
```

---

## 认证

API 使用 Token 认证：

```bash
# 请求头
Authorization: Token your_api_token_here
```

---

## 13. 数据中台 (Data Center)

### 13.1 行情、新闻与资金流 API

> **标准前缀**: `/api/data-center/`
> **页面入口**: `/data-center/providers/`、`/data-center/monitor/`

统一数据中台是系统唯一数据接入层。行情、新闻、资金流、宏观、基金、财务与估值都从这里对外提供，旧 market-data API 前缀已彻底下线。

| 端点 | 方法 | 描述 |
|------|------|------|
| `/api/data-center/prices/quotes/?asset_code={asset_code}` | GET | 获取单个资产最新行情快照 |
| `/api/data-center/prices/history/?asset_code={asset_code}&start={date}` | GET | 获取历史行情 |
| `/api/data-center/capital-flows/?asset_code={asset_code}&start={date}&end={date}` | GET | 获取个股资金流向 |
| `/api/data-center/news/?asset_code={asset_code}&limit={limit}` | GET | 获取个股相关新闻 |
| `/api/data-center/providers/status/` | GET | 获取 Provider 运行状态 |
| `/api/data-center/sync/quotes/` | POST | 同步最新行情到标准表 |
| `/api/data-center/sync/capital-flows/` | POST | 同步资金流向到标准表 |
| `/api/data-center/sync/news/` | POST | 同步新闻到标准表 |

#### 请求示例

```bash
# 获取单个资产最新行情
GET /api/data-center/prices/quotes/?asset_code=000001.SZ

# 获取近 10 天资金流向
GET /api/data-center/capital-flows/?asset_code=000001.SZ&start=2026-03-26

# 获取最近新闻
GET /api/data-center/news/?asset_code=000001.SZ&limit=10

# 查看 Provider 运行状态
GET /api/data-center/providers/status/

# 同步资金流向
POST /api/data-center/sync/capital-flows/
{
  "provider_id": 1,
  "asset_code": "000001.SZ",
  "period": "5d"
}

# 同步新闻
POST /api/data-center/sync/news/
{
  "provider_id": 1,
  "asset_code": "000001.SZ",
  "limit": 20
}
```

#### 响应示例

```json
// GET /api/data-center/prices/quotes/?asset_code=000001.SZ
{
  "asset_code": "000001.SZ",
  "price": "15.50",
  "change": "0.30",
  "change_pct": 1.97,
  "volume": 1000000,
  "amount": "15500000",
  "turnover_rate": 3.2,
  "source": "eastmoney",
  "observed_at": "2026-04-05T09:35:00+08:00"
}

// GET /api/data-center/providers/status/
{
  "results": [
    {
      "provider_name": "eastmoney",
      "capability": "realtime_quote",
      "status": "healthy",
      "consecutive_failures": 0,
      "avg_latency_ms": 120.5
    },
    {
      "provider_name": "tushare",
      "capability": "historical_price",
      "status": "healthy",
      "consecutive_failures": 0,
      "avg_latency_ms": null
    }
  ]
}

// GET /api/data-center/capital-flows/?asset_code=000001.SZ&start=2026-03-26
{
  "asset_code": "000001.SZ",
  "total": 2,
  "data": [
    {
      "trade_date": "2026-04-04",
      "main_net_inflow": "1200000.00",
      "main_net_ratio": "2.10",
      "source": "eastmoney"
    }
  ]
}
```
  }
}
```

#### Failover 机制

系统注册 3 个数据源，按优先级自动切换：

| Provider | 优先级 | 能力 | 说明 |
|----------|--------|------|------|
| 东方财富 (eastmoney) | 10 | 行情/资金流/新闻/技术指标 | 主源，通过 AKShare 封装 |
| AKShare 通用 (akshare_general) | 20 | 行情/技术指标 | 备用 |
| Tushare (tushare) | 30 | 行情/技术指标 | 第三备用，日线级 |

- 单次请求失败自动尝试下一个 provider
- 连续失败 5 次触发熔断（300 秒后自动恢复）
- 交叉校验容差 1%，超过 5% 告警

---

## 14. 自动模拟交易

`POST /api/simulated-trading/auto-trading/run/` 需要认证，以及请求头
`Idempotency-Key`（1–128 字符，不含空白）。请求体可含 `trade_date`（`YYYY-MM-DD`）
和 `account_ids`。省略日期或账户范围时，首次执行会冻结解析结果；显式 `account_ids: []`
返回空范围 `noop`。普通用户只能操作当前有权访问的账户。

```http
POST /api/simulated-trading/auto-trading/run/
Content-Type: application/json
Idempotency-Key: <one-operation-key>

{"account_ids": []}
```

相同操作重试必须复用原键和原始参数；同键改变输入返回 `409`，缺失或无效键返回 `400`。
完成结果按原执行日重放。运行已开始但结果未知时阻止再次进入引擎；应核查原运行和账本，
不能换新键重做同一操作。HTTP `200` 仍须检查业务 `outcome`，写入数量不确定时 `stored`
为 `null`，不能当作零笔成交。

SDK 将键放入请求头；下面示例仅执行空账户范围：

```python
from uuid import uuid4

operation_key = uuid4().hex
result = client.simulated_trading.run_auto_trading(
    account_ids=[], idempotency_key=operation_key
)
```

MCP 能力 `trading.start.simulated_auto_trading` 同样要求 `idempotency_key`。
确认后重试沿用该键及已确认的账户清单；预览不执行交易。
自动 BUY/SELL 复用普通模拟结算 UoW、费用和 T+1 规则，结果未知或已知账户范围失效时
停止该账户后续处理。该入口不创建实盘执行授权。实现和测试边界见
[自动模拟交易说明](../../testing/a-share-automatic-ledger-invocation-2026-10-19.md)。

---

## 速率限制

- 每分钟最多 100 次请求
- 超过限制返回 429 状态码

---

## OpenAPI 文档

完整的 OpenAPI 3.0 规范文档请参考：
- **Swagger UI**: `/api/docs/`
- **ReDoc**: `/api/redoc/`
- **运行时规范**: `/api/schema/`
- **唯一版本化 OpenAPI YAML**: `docs/testing/api/openapi.yaml`

统一生成入口：`python scripts/generate_openapi.py`。用 `python scripts/generate_openapi.py --check`
只读检查与当前路由、serializer 是否一致；生成失败、产物缺失或漂移均返回非零。
需要 JSON 时使用 `python scripts/generate_openapi.py --format json --output tmp/openapi.json`，
临时导出不提交。默认使用 `core.settings.openapi` 的 PostgreSQL 元数据，无需业务数据库；
本地使用 SQLite 也可复现正式 YAML。生成与检查须保持相同依赖版本。
SQLite 临时导出可传 `--settings core.settings.development_sqlite`，但整数字段范围与格式可能不同，
不应据此覆盖正式 YAML。

---

**维护**: 本文档随项目更新同步更新
**反馈**: 如有问题请提交 Issue
