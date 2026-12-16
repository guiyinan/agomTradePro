# 统一财经数据源中台与统一注册表说明

> 更新日期：2026-04-19
> 适用版本：AgomTradePro 0.7.0

---

## 1. 先说结论

系统里现在有两层容易混淆的概念：

1. `统一财经数据源中台`
负责“配什么源”。

2. `统一注册表`
负责“运行时怎么选源”。

两者不是重复建设，而是分工不同。

---

## 2. 一句话定义

### 2.1 统一财经数据源中台

统一财经数据源中台是配置层。

它的职责是：

- 存储数据源条目
- 管理启用状态、优先级、密钥、连接参数
- 给前端设置页、API、SDK、MCP 提供统一入口
- 给运行时层提供配置来源

当前主配置模型：

- `apps.macro.infrastructure.models.DataSourceConfig`

典型字段：

- `source_type`
- `priority`
- `is_active`
- `api_key`
- `http_url`
- `extra_config`

例子：

- Tushare 的第三方代理地址放在 `http_url`
- QMT 的本地连接参数放在 `extra_config`

### 2.2 统一注册表

统一注册表是运行时调度层。

它的职责是：

- 注册所有可用 provider
- 按“能力”而不是按“站点名”分发请求
- 按优先级排序
- 记录健康状态
- 失败时自动 failover
- 触发熔断和恢复

核心实现：

- `apps.data_center.infrastructure.registries.source_registry.SourceRegistry`
- `apps.data_center.provider_runtime`

---

## 3. 为什么要拆成两层

如果只有配置层，没有注册表：

- 每个业务模块都会自己判断“先调谁、挂了换谁”
- failover 逻辑会散落在 `equity / fund / backtest / market_data`
- 健康状态无法统一观测

如果只有注册表，没有配置层：

- 数据源参数只能写在 settings 或代码里
- 前端、API、MCP 无法统一管理
- 运维和管理员无法在线修改

所以必须拆成：

- 配置层：统一财经数据源中台
- 运行时层：统一注册表

---

## 4. 当前架构图

```mermaid
flowchart TD
    A["前端设置页 / API / SDK / MCP"] --> B["DataSourceConfig<br/>统一财经数据源中台"]
    B --> C["registry_factory<br/>运行时装配"]
    C --> D["SourceRegistry<br/>统一注册表"]

    D --> E["EastMoney Provider"]
    D --> F["QMT Provider"]
    D --> G["AKShare Provider"]
    D --> H["Tushare Provider"]

    I["market_data / equity / backtest 等业务调用"] --> D
```

---

## 5. 统一注册表到底在注册什么

注册表不关心“这是东财还是 QMT”本身。

它只关心每个 provider 支持什么能力。

当前能力枚举定义在：

- `apps.data_center.domain.enums.DataCapability`

主要包括：

- `REALTIME_QUOTE`
- `HISTORICAL_PRICE`
- `TECHNICAL_FACTORS`
- `CAPITAL_FLOW`
- `STOCK_NEWS`

每个 provider 只需要实现统一协议：

- `apps.data_center.domain.protocols.ProviderProtocol`

这样业务模块调用时，只需要表达“我要实时行情”，不用直接写死“必须调某个站点”。

---

## 6. 运行时是怎么工作的

以“获取实时行情”为例。

### 6.1 请求进入

业务层或接口层发起请求，例如：

- `get_realtime_quotes`

它只声明需要：

- `DataCapability.REALTIME_QUOTE`

### 6.2 注册表选源

`SourceRegistry` 会：

1. 找出所有支持 `REALTIME_QUOTE` 的 provider
2. 按优先级排序
3. 先调优先级最高的 provider
4. 如果异常或返回空结果，则自动尝试下一个
5. 记录成功/失败次数
6. 连续失败达到阈值后打开熔断

### 6.3 结果返回

只要某个 provider 返回了有效结果，调用方就拿到标准化后的领域对象。

调用方不需要知道底层到底是：

- 东方财富
- QMT
- AKShare
- Tushare

---

## 7. 当前 provider 排布

当前 `data_center` 注册工厂的主线路是：

1. 东方财富
2. QMT
3. AKShare 通用
4. Tushare

说明：

- 东方财富是主行情源
- QMT 是本地终端行情源
- AKShare 是通用备用源
- Tushare 主要承担准实时/日线级备用

实际注册顺序和优先级以运行时配置为准。

---

## 8. QMT 放在哪一层

QMT 现在只接入了“行情 provider”这一层，不接交易。

## 2026-04-12 补充：个股详情页的数据中台收口

- `equity/detail` 相关读取链路统一优先走 `apps.data_center` 仓储，不再直接依赖 EastMoney 个股主数据回退。
- 数据中台仓储新增股票代码 alias / canonical 解析，`300502.SZ`、`300502`、`300502.XSHE` 这类代码会先归一到同一 canonical code 再查价格、估值、财务、新闻、资金流与行情快照。
- 个股详情页实时价格前端入口统一切到 `/api/data-center/prices/quotes/`，避免页面直接绕过数据中台访问 `realtime` 路由。

## 2026-04-13 补充：代码别名与 legacy fallback 边界

- 显式带交易所后缀的代码（如 `000001.SZ`）不再向其他交易所做宽匹配，避免被错误扩展成 `000001.SH` 这类跨市场资产。
- 无后缀代码（如 `300502`）仍允许通过 alias / 推断后缀解析到 canonical code，继续兼容旧接口入参。
- `equity` 仓储在优先读取 data center 财务/估值事实失败时，仍保留对本地 legacy `FinancialDataModel / ValuationModel` 的兜底读取，保证资产分析与历史集成测试场景不中断。
- 分时读取优先使用 data center 行情快照；若快照不可用或测试场景下不允许访问数据库，则自动回退到原有 AKShare 主备链路。

也就是说，QMT 目前属于：

- `统一注册表` 管理的一个 provider

而不是：

- 独立的交易通道子系统

当前支持能力：

- 实时行情
- 技术快照
- 日线历史 K 线

当前不包含：

- 下单
- 撤单
- 持仓同步
- 成交回报
- 账户查询

---

## 9. 页面语义边界

统一数据源的用户入口已经收口到：

- `/data-center/providers/`
- `/data-center/monitor/`

两页顶部统一目录都按 3 类固定展示：

- `公开数据`
- `授权数据`
- `本地终端`

### 9.1 财经数据源配置页

这个页面只负责：

- 管理 `DataSourceConfig`
- 展示系统内置宏观源
- 提示哪些 Provider 已被策略引用但仍待配置
- 展示运行时 provider 健康状态与快速测试

顶部统一目录仍然可以展示纯运行时 Provider，但必须明确标注：

- 它会显示在左侧只读列表
- 它的状态联调入口在本页下方“运行时状态与快速测试”区域

例如：

- `EastMoney` 属于运行时已注册的公共 Provider，应显示为“运行时已注册”，并明确“会显示在左侧只读列表”
- `Tushare` 在 `failover` / `tushare` 默认策略下，如果还没有 `DataSourceConfig`，应显示为“待配置”，并直接出现在左侧“待补配置 / 只读 Provider”分区

其中：

- `/data-center/providers/` 负责配置与目录说明
- `/data-center/monitor/` 负责运行状态与快速测试
- 每条真实 Provider 记录都带“测试连接”动作，探针日志从 `/api/data-center/providers/{id}/test/` 返回

如果未来要做 QMT 交易，应该新增 broker/trading adapter，而不是继续堆进 `data_center` provider。

---

## 9. 为什么 QMT 配置放在数据源中台

因为 QMT 行情本质上仍然是“财经数据来源”。

所以它的配置适合放在统一财经数据源中台里，例如：

- `source_type = qmt`
- `priority = 15`
- `is_active = true`
- `extra_config = {"client_path": "...", "data_dir": "..."}`

这样做的好处：

- 前端设置页统一
- API / SDK / MCP 统一
- 运维入口统一
- registry 可以直接读取数据库配置注册 provider

---

## 10. Tushare 与 QMT 的配置差异

### 10.1 Tushare

关键配置：

- `api_key`
- `http_url`

说明：

- `http_url` 用来下发到 `pro._DataApi__http_url`
- 适配第三方 Tushare 代理源

### 10.2 QMT

关键配置：

- `extra_config`

常见参数：

- `client_path`
- `data_dir`
- `dividend_type`

说明：

- QMT 行情通常是本地终端连接，不走远程 token 模式
- 所以一般不依赖 `api_key / api_secret`

---

## 11. 当前边界约束

### 11.1 `macro` 模块

承担配置中心入口职责：

- 数据源配置表
- 设置页
- 配置 API
- SDK / MCP 配置入口

### 11.2 `data_center` 模块

承担运行时行情调度职责：

- provider 协议
- registry
- failover
- 熔断
- 健康状态

### 11.3 不要混用

不要把下面两件事写在一起：

- “配置数据源条目”
- “业务代码里自己手写主备切换”

正确方式是：

- 配置进中台
- 运行时交给统一注册表

---

## 12. 典型调用链

### 12.1 Tushare 第三方代理

1. 管理员可以在数据源中台配置多条 `tushare`，例如官方 SDK、SDK 路径中转、统一中继；
   每条配置使用唯一名称和独立优先级
2. 填写 `api_key`
3. 填写 `http_url`
4. 按代理协议选择请求模式：
   - 默认 `sdk_path`：系统把 `http_url` 写入 `pro._DataApi__http_url`；SDK 固定向该地址
     POST，并在 JSON 请求体的 `api_name` 字段声明接口名
   - 统一中继 `unified_relay`：在 `extra_config` 写入
     `{"tushare_request_mode": "unified_relay"}`
5. `unified_relay` 会把所有 API 统一 POST 到配置的 `http_url`，并使用同一凭据发送
   标准 `token` 与 `X-API-Key`；凭据不得写进 URL、`extra_config`、代码或日志
6. 未识别的请求模式必须失败关闭，不得自动猜测代理协议
7. 每条配置只使用本行保存的 Token、URL 和请求模式；禁止从另一条 Tushare 配置读取模式
8. registry 首次按 `priority` 调度；一条线路成功后，在同一数据能力下优先复用该线路，
   失败则继续尝试其他激活线路
9. 已由既有健康记录器落库的最近成功时间，会在进程重启或 registry 刷新后恢复偏好；
   不同 `source_type` 之间的优先级槽位不会被同类线路粘滞重排

### 12.2 QMT 行情源

1. 管理员在数据源中台配置 `qmt`
2. 在 `extra_config` 填本地 XtQuant 参数
3. `registry_factory` 读取激活的 `qmt` 条目
4. 注册 `QMTGateway`
5. 业务请求实时行情时，统一注册表按优先级调度 QMT

---

## 13. 设计收益

这套拆分的实际收益是：

- 数据源接入标准化
- 前端/API/SDK/MCP 入口统一
- 业务模块不再硬编码主备切换
- 新增 provider 成本变低
- 健康状态和故障转移可观测

对当前项目尤其重要，因为后续还会继续扩：

- Wind
- Choice
- 更多本地终端源
- 可能的 broker/trading adapter

---

## 14. 未来建议

### 14.1 配置域命名继续收口

目前配置模型还在 `macro` 模块中，名字历史上叫“宏观数据源配置”，但实际已经承载“统一财经数据源中台”职责。

后续建议在命名口径上继续统一成：

- 财经数据源配置
- 数据源中台

### 14.2 QMT 交易能力单独建模

如果后续接交易，不建议沿用当前 provider 协议直接扩。

建议单独建立：

- Broker Protocol
- Order Adapter
- Account Adapter
- Trade Event Sync

### 14.3 provider 能力继续细分

未来可继续细分能力，例如：

- `ETF_REALTIME_QUOTE`
- `INDEX_REALTIME_QUOTE`
- `FUND_NAV`
- `FUTURES_QUOTE`

这样统一注册表会更精确。

---

## 15. 相关代码入口

配置层：

- `apps.macro.infrastructure.models.DataSourceConfig`
- `apps.macro.interface.views.config_api`
- `core/templates/data_center/providers.html`

运行时层：

- `apps.data_center.provider_runtime`
- `apps.data_center.infrastructure.registries.source_registry`
- `apps.data_center.domain.protocols.ProviderProtocol`

资产主数据解析层：

- `apps.data_center.infrastructure.models.AssetMasterModel`
- `apps.data_center.infrastructure.models.AssetAliasModel`
- `apps.data_center.infrastructure.repositories.AssetRepository`
- `apps.data_center.application.use_cases.ResolveAssetUseCase`

当前 provider：

- `apps.data_center.infrastructure.gateways.akshare_eastmoney_gateway`
- `apps.data_center.infrastructure.gateways.akshare_general_gateway`
- `apps.data_center.infrastructure.gateways.tushare_gateway`
- `apps.data_center.infrastructure.gateways.qmt_gateway`

### 15.1 资产代码与简称收口原则

从 2026-04-19 起，股票 / ETF / 基金 / 指数的代码归一化与简称解析，应以
`apps.data_center` 中的 `AssetMaster + AssetAlias` 作为统一主数据入口。

执行规则：

- 页面、API、SDK、MCP 不应各自维护独立的 `code -> name` 逻辑
- 读取资产名称时，优先走 `AssetRepository` / `ResolveAssetUseCase`
- 迁移期允许从 `equity_stock_info`、`rotation_asset_class`、`asset_pool_entry` 等旧表回填
- 只要旧表成功解析出名称，就应优先补入 `data_center_asset_master`
- 历史快照若仅存了代码，没有简称，允许按 canonical code 从 `data_center` 回填显示名称

目标是让系统内所有资产展示共享同一份 canonical asset master，避免同一资产在不同页面出现名称不一致、空名称或只显示代码。

### 15.2 主数据补数命令

统一补齐入口：

```bash
python manage.py backfill_asset_master
python manage.py backfill_asset_master --codes 601899.SH 510300 --include-remote
```

执行规则：

- 资产主数据补数统一由 `apps.data_center` 负责，页面与业务模块不得各自实现跨表补名
- 默认先扫本地旧表：`equity_stock_info`、`fund_info`、`fund_holding`、`rotation_asset_class`、`asset_pool_entry`
- `--include-remote` 只在本地仍缺失名称时触发远程证券元数据补齐，并回写 `data_center_asset_master`
- 补数时同步写入 alias，保证裸代码、旧格式代码与 canonical code 稳定收口到同一资产
- 页面请求内的兜底补齐仅使用本地旧表；批量补缺口由命令承担远程补数责任
- 对 ETF，按规范代码在首笔写入前核对各来源与现有主表。轮动的商品或债券分类描述投资方向，不能覆盖 ETF 身份。
  ETF 类型或名称线索与候选类型冲突时，原请求列入 `unresolved_codes`，跳过该代码的主表、别名和远程补名。
  已有 ETF 的上市状态及来源信息保持原样。名称只能暴露矛盾，修正存量类型须另核上市资料，回补结果不授予研究或交易资格。

---

## 16. 最后一句

统一财经数据源中台解决的是“怎么配”。

统一注册表解决的是“运行时怎么选、怎么切、怎么观察”。

两者一起，才是完整的统一数据源架构。
