# AgomTradePro 全面测试策略（2026-02）

> 目标：让系统“可演示”升级为“可验收、可发布、可回滚”。
>
> 最近更新：2026-07-24

## 1. 范围与原则

1. 业务核心优先：Regime + Policy 双重过滤链路必须优先保障。  
2. 架构分层验证：Domain/Application/Infrastructure/Interface 分层测试，不跨层替代。  
3. 工程护栏前置：配置唯一来源、两阶段入库、环境无关测试作为门禁。  
4. 验收指标量化：所有结论以可计算指标输出，不接受“主观通过”。
5. 关键链路失败关闭：`数据 → 决策快照 → 风险检查 → 订单审批 → Agent 执行 → 回报对账` 必须有独立发布阻断集合。

## 2. 测试分层模型

1. L0 静态质量层  
- 内容：ruff/black/mypy、基础安全扫描、依赖检查。  
- 目标：快速阻断低级问题。

2. L1 单元层  
- 内容：Domain 规则、算法、边界值、容错分支。  
- 资产：`tests/unit/`；禁止 ORM、Django client、transaction 和测试数据库。

3. L2 组件层  
- 内容：use_case + repository + serializer/view 契约。  
- 资产：`tests/component/`；需要 ORM、Django client、transaction 或 migration 的测试必须归入本层或更高层。

4. L3 集成层  
- 内容：模块内/模块间流程（policy/regime/backtest/audit/decision_platform）。  
- 资产：`tests/integration/`。

关键可靠性子层：

- 内容：跨层验证数据时点、决策证据、风险停止、订单幂等、Agent 不确定状态和对账恢复。
- 资产：`tests/critical/`。
- 约束：PR 使用 SQLite + Fake Agent；不得连接真实 QMT、Redis 或外部数据源。

5. L4 API 合同层  
- 内容：OpenAPI、鉴权、状态码、字段契约、兼容性。  
- 资产：`tests/uat/test_api_naming_compliance.py` + 新增合同测试集。

6. L5 E2E 层  
- 内容：真实浏览器关键路径与关键动作断言。  
- 资产：`tests/playwright/tests/smoke/test_critical_paths.py`、`tests/playwright/tests/uat/test_user_journeys.py`。

7. L6 UAT 层  
- 内容：旅程 A-E、手工可用性、视觉一致性、缺陷分级验收。  
- 资产：`tests/uat/run_uat.py`、`tests/uat/uat_acceptance_checklist.md`。

8. L7 生产守护层  
- 内容：上线后冒烟、关键任务、监控告警、回滚演练。

## 3. 质量门禁（Release Gates）

### 3.1 PR Gate（10~15 分钟）

日常纯说明文档提交适用 [Git 工作流的变更成本规则](../GIT_WORKFLOW.md#控制变更成本)：
仅 `README.md` / `docs/**/*.md` 可省略 Fast Feedback 的运行测试与全量 mypy，
保留治理、一致性、架构和安全检查。机器证据及配置不属于此范围；手动验证和 RC 保持完整路径。
下列运行门禁适用于代码及其他未获简化的变更，时间为目标而非已测量的保证。

必须通过：

1. Guardrail 回归（含 policy/regime 关键集）。  
2. 变更影响范围单元测试。  
3. 关键 API 合同测试（至少覆盖本次改动接口）。
4. `tests/critical/` 关键可靠性集合（SQLite + Fake Agent）。
5. 新增生产 App 必须有显式测试映射；未知 App 触发保守扩大范围。

建议命令：

```bash
pytest -q \
  tests/guardrails/test_logic_guardrails.py \
  tests/integration/policy/test_policy_integration.py \
  tests/integration/policy/test_policy_api_contract.py \
  tests/unit/policy/test_fetch_rss_use_case.py \
  tests/unit/regime/test_config_threshold_regression.py
```

### 3.2 Nightly Gate（30~60 分钟）

必须通过：

1. 全量 `tests/unit`。  
2. 核心 `tests/integration`。  
3. Playwright smoke。
4. `tests/critical/` 关键可靠性集合。
5. PostgreSQL 16 空库完整迁移后运行关键可靠性与研究完整性迁移测试。

### 3.3 RC Gate（发布前）

通过条件（全部满足）：

1. 关键旅程通过率 >= 90%。  
2. 主导航 404 = 0。  
3. P0 缺陷 = 0。  
4. P1 缺陷 <= 2。  
5. API 命名规范覆盖率 = 100%。
6. `Critical Reliability` 独立步骤全部通过。
7. 关键迁移测试通过；候选版本必须引用最近一次成功的 PostgreSQL Nightly 证据。

### 3.4 Post-Deploy Gate（上线后 30 分钟）

必须通过：

1. `/api/health/` 正常。  
2. 核心读写路径可用（policy/signal/backtest 最小流程）。  
3. Celery 关键任务执行成功。  
4. 告警链路可触发。  

任一失败：立即触发回滚流程。

### 3.5 真实 QMT 发布前现场门禁

真实 QMT 不进入普通 PR CI，也不能由 Fake Agent 结果替代。实盘激活前必须：

1. 记录券商、QMT、Python、`xtquant` 和账户类型版本矩阵。
2. 运行 Agent preflight 与只读探针，确认 `read_only=true`、`submitted_order=false`、`canceled_order=false`、`ready=true`。
3. 券商权限未开通、探针断线或版本矩阵缺失时，阻止实盘激活，但不阻止代码合并。
4. 报单、撤单、部分成交、callback、断线与重启恢复必须在券商仿真环境另行授权验收。

## 4. E2E/UAT 执行方案

## 4.1 旅程覆盖

1. A 新用户入门。  
2. B 研究与选标的。  
3. C 决策与执行。  
4. D 交易与持仓。  
5. E 复盘与运营。

## 4.2 每条旅程三类断言

1. 功能断言：页面/动作完成。  
2. 数据断言：前端结果与数据库/API 一致。  
3. 风控断言：Regime/Policy 约束真实生效。

## 4.3 执行命令

```bash
# 1) Playwright smoke（显式起 Django server + base-url + 最小执行数校验）
python scripts/run_live_server_pytest.py --suite-name smoke --port 8010 --base-url http://127.0.0.1:8010 --junitxml reports/quality/local-smoke.xml --min-tests 10 -- tests/playwright/tests/smoke -q --browser chromium

# 2) UAT journeys（同上，禁止 live server 不可达时整组 skip）
python scripts/run_live_server_pytest.py --suite-name uat --port 8011 --base-url http://127.0.0.1:8011 --junitxml reports/quality/local-uat.xml --min-tests 20 -- tests/playwright/tests/uat -q --browser chromium

# 3) UAT API 命名和路由一致性
pytest -q tests/uat/test_api_naming_compliance.py tests/uat/test_route_baseline_consistency.py
```

### 4.4 正式库快照回归约束

1. 禁止把 `pytest` 直接指向正在运行的正式 `db.sqlite3`，避免测试写入污染 live 数据。
2. 需要使用正式数据验证时，先复制 `db.sqlite3` 生成快照，再通过 `DATABASE_URL=sqlite:///...` 拉起隔离实例。
3. Playwright 回归必须显式传入 `--base-url`，并确保全局测试配置与运行时 base URL 同步，避免误打到默认 `localhost:8000`。
4. 允许在快照库中重置测试账号口令或补齐只影响测试的配置，但不得回写正式库。
5. RC/Nightly/本地浏览器回归统一通过 `scripts/run_live_server_pytest.py` 管理 Django server 生命周期；CI 中 live server 不可达必须 fail，不允许以整组 skip 通过门禁。

### 2026-04-18 测试基础设施收口

1. `rc-gate.yml` 的 Journey Tests 改为显式启动 Django server，并强制校验最小执行数，避免 server 未起时整组 skip 仍然通过。
2. `nightly-tests.yml` 的 Playwright smoke 移除 `|| true`，失败直接暴露。
3. `consistency-check.yml` 的 route check 改为 `python scripts/check_routes.py --strict`，不再保留过时的 baseline=35 容忍逻辑。
4. 新增 `scripts/run_full_regression.py` 作为本地统一回归入口，串起一致性、架构、安全、后端矩阵、浏览器矩阵和 RC 等价子集。
5. `tests/uat/run_uat.py` 接入统一 live-server helper，避免仓库内残留第二条旧的假绿执行路径。

## 5. 风险与整改优先级

P0（立即修）：

1. PostgreSQL 关键可靠性 Job 已在候选 `578064409b8269e440ba7edbf9c480aa7d9917ff` 的 Nightly run `32276242287` 成功；后续候选仍不得跳过最近一次成功证据。该 Job 不等于生产 restore/RTO/RPO 或 live rollback。
2. 真实 QMT 只读探针被券商外部 XtQuant 权限阻断，权限开通前保持实盘禁用。

P1（本迭代修）：

1. 监控 `tests/critical/` 首次建库耗时，避免 PR Fast Feedback 超过 45 分钟上限。
2. 新增生产 App 时同步维护测试映射和 RTM，防止长期依赖全量回退。

P2（持续优化）：

1. 视觉一致性自动化程度提升。  
2. 性能与容量测试纳入固定周期。

## 6. 角色与责任

1. Dev：补测试、修缺陷、维护合同兼容。  
2. QA：维护 UAT 旅程与缺陷基线、出具验收结论。  
3. Tech Lead：把关发布门禁、审批豁免。  
4. Product：确认业务验收标准与优先级。

## 7. 执行节奏（4 周）

1. 第 1 周：修 UAT runner 可信度与路由基线。  
2. 第 2 周：补 API 合同测试和 PR/Nightly 门禁。  
3. 第 3 周：补旅程深断言（数据+风控）。  
4. 第 4 周：执行 RC Gate + UAT 签字 + 发布演练。

## 8. 交付物清单

1. 本文档：`docs/testing/master-test-strategy-2026-02.md`。
2. 追踪矩阵：`docs/testing/requirements-traceability-matrix-2026-02.md`。
3. 每次发布的测试证据包：日志、报告、截图、缺陷清单。

## 9. 测试执行记录

### 2026-12-17 无数据库快速套件的收集与校验

默认入口 `python scripts/run_fast_tests.py` 仍读取 `governance/test_tier_inventory.json` 的 `fast_files`。每个 pytest 工作进程从 `tests/unit` 遍历一次，只收集清单列出的文件。每个进程先核对启动时清单的 SHA-256，再核对实际收集的文件集合。清单重复、内容变化、缺少或多出测试文件均阻断。数据库标记和夹具检查继续生效。自定义清单沿用逐文件传参。

CI 仍在两个工作进程中执行完整套件，120 秒预算包含 pytest 启动、收集、执行和退出。修改收集方式时应比对完整用例 ID 和顺序，并以同一提交的 CI 外层耗时验收。本次本机对照基线 `2e0821499`，847 个文件、14,103 个用例的 ID 与顺序一致。原件与复验索引位于本机 `.tmp/ci17-fast/.tmp/RESULT.md`。

### 2026-07-24 分层测试与 TDD 反馈环收口

1. 建立 `.coveragerc`、`governance/testing_quality_baseline.json`、`governance/test_tier_inventory.json` 和测试 ID 迁移映射四个机器真源。
2. 将 158 个数据库型测试从 `tests/unit/` 迁到 `tests/component/`，Unit DB 文件占比降至 `1.37%`。
3. fast suite 由清单驱动并显式阻止数据库初始化；本地 `3500 passed / 40.06s`，门限 120 秒。
4. 覆盖率 ratchet 达到仓库 `80.1%`、所有业务模块 ≥70%、金融核心/执行/风控模块 ≥80%、全部 Domain ≥90%。
5. Playwright 通过统一 live-server runner 验收：smoke `33 passed`、UAT `74 passed`，无跳过、失败或错误。
6. 分层中央回归：Unit `5169 passed`、Component `1707 passed / 4 skipped`、API+Migration `565 passed`、Integration `958 passed / 13 deselected`、Django E2E `97 passed`、App-local `288 passed`。
7. Guardrail + Critical `165 passed`；固定 TUI/Terminal/SDK/SSL 回归分别为 `194 / 11 / 22 / 2 passed`。

详细证据、已知非阻断项和回滚点见 `docs/archive/plans/testing-improvement-plan-2026-07-24.md`。

### 2026-07-22 关键可靠性测试收口

#### 门禁与测试资产

1. 智能选择器补齐 `broker_execution`、`operational_readiness`、`risk_center`、`portfolio`、`research`、`valuation`、`config_center`，未知生产 App 保守回退全量。
2. 新增 `tests/critical/` 三组稳定、无外部网络依赖的关键链路测试。
3. 新增研究完整性迁移测试，验证 11 个迁移节点、物理约束/索引/外键和历史所有权转移。
4. PR、Nightly、RC 均接入关键可靠性门禁；Nightly 增加独立 PostgreSQL 16 Job。

#### 本地验证

| 测试集 | 结果 | 耗时 |
|---|---:|---:|
| 选择器自测 | 49 passed | 0.61s |
| SQLite + Fake Agent 关键集合 | 18 passed | 83.40s |
| 研究完整性迁移 | 3 passed | 101.54s |
| 相关模块单元/API/集成 | 133 passed | 163.76s |
| 架构工具与边界护栏 | 18 passed | 31.21s |

PostgreSQL Job 已在当前候选上完成 GitHub Nightly 实际取证（Critical Reliability job success，custom backup/隔离 restore、迁移和关键回归 artifact 可复核）。这不替代生产 restore/RTO/RPO、维护态 rollback 或全市场数据验收。真实 QMT 只读探针因券商外部 XtQuant 权限返回 `QMT_SERVER_NOT_ALLOWED`，因此继续保持实盘禁用。

### 2026-03-30 测试基线收口

#### 基础设施修复

1. `pytest.ini` 默认收集范围从仅 `tests/` 扩展到 `tests/` + `apps/`，避免 `apps/*/tests` 被漏跑。
2. `tests/uat/run_uat.py` 改为基于 `--junitxml` 解析真实结果，不再使用占位统计。
3. UAT runner 现在同时执行 `tests/uat/test_api_naming_compliance.py` 与 `tests/uat/test_route_baseline_consistency.py`。
4. 路由基线将 `policy/manage` 的标准入口修正为 `/policy/workbench/`。

#### 用例质量修复

1. `tests/playwright/tests/uat/test_user_journeys.py` 中多处 `assert True`/仅校验非 404 的断言已替换为页面可用性、关键区块和错误页检测。
2. `tests/playwright/tests/smoke/test_critical_paths.py` 增加页面正文非空、错误页排除等最小可用性断言。
3. `tests/e2e/test_navigation_404.py` 改为校验成功/重定向状态与目标，而不再只判断“不是 404”。
4. `tests/uat/test_api_naming_compliance.py` 增加前端源码中的 API 调用路径扫描，防止页面层绕过 `/api/` 约定。

#### 定向验证

```bash
pytest tests/uat/test_route_baseline_consistency.py tests/e2e/test_navigation_404.py tests/uat/test_api_naming_compliance.py -q
pytest --collect-only apps/share/tests tests/unit/data_center apps/dashboard/tests -q
python tests/uat/run_uat.py --generate-report
```

结果：

1. 定向契约/导航测试通过。
2. `apps/share/tests`、`tests/unit/data_center`、`apps/dashboard/tests` 已可被默认收集。
3. UAT runner 可生成报告文件，统计来源改为真实 JUnit XML。

#### 正式库快照回归

```bash
pytest tests/playwright/tests/smoke/test_critical_paths.py --base-url http://127.0.0.1:8001 -q
pytest tests/playwright/tests/uat/test_user_journeys.py --base-url http://127.0.0.1:8001 -q
```

结果：

1. 基于正式库快照的隔离实例 `8001` 上，Playwright smoke `28 passed`。
2. 修复 `tests/playwright/conftest.py` 后，`--base-url` 会同步覆盖全局 `config.base_url`，不再误打默认 `8000`。
3. 基于正式库快照的 Playwright UAT `31 passed`，验证真实数据下的登录、导航和关键旅程可用。

### 2026-03-28 Strategy 页面保存回归

#### 覆盖新增

新增页面级回归测试：`tests/integration/strategy/test_strategy_page_save_flow.py`

覆盖场景：

1. `/strategy/create/` 可创建策略并保存规则、脚本配置。
2. `/strategy/<id>/edit/` 可保存修改并替换规则、脚本配置。
3. 编辑页清空脚本后会删除旧 `ScriptConfigModel`，不再残留历史脚本。
4. 多个策略允许复用相同脚本内容，不再因 `script_hash` 全局唯一而保存失败。
5. 非法规则 JSON 会返回 400，且编辑过程保持原子性，不会删掉旧规则。

#### 执行结果

```bash
pytest tests/integration/strategy/test_strategy_page_save_flow.py -q
```

结果：`5 passed`

### 2026-03-28 多模块一致性回归

#### 覆盖新增

新增回归测试：

1. `tests/integration/strategy/test_strategy_binding_consistency.py`
2. `tests/unit/test_beta_gate_activation_consistency.py`
3. `tests/unit/test_regime_activation_consistency.py`
4. `tests/integration/account/test_registration_consistency.py`
5. `tests/unit/domain/test_prompt_init_command_consistency.py`
6. `tests/guardrails/test_consistency_write_guardrails.py`

覆盖场景：

1. 策略绑定/解绑失败时不破坏原激活状态。
2. Beta Gate 创建、编辑、激活失败时保持单一激活配置。
3. Regime 激活失败不污染状态，缓存仅在事务提交后失效。
4. 注册失败时 `User/Profile/Portfolio` 与默认账户整体回滚。
5. Prompt 强制覆盖失败时保留旧模板/链配置，不再 delete-then-create。
6. `beta_gate` 允许不同 `risk_profile` 各保留一个激活配置，但拒绝同画像重复激活。
7. `regime` 数据库层拒绝多个激活阈值配置。

#### 审计记录

同步文档：`docs/development/consistency-audit-2026-03-28.md`

### 2026-04-19 Nightly Smoke 空态契约补充

#### 原则调整

Nightly Playwright smoke 默认针对“刚迁移完成、未预灌业务数据”的数据库执行，因此页面级契约必须接受两类合法状态：

1. **数据态**：核心业务卡片/图表/列表正常渲染；
2. **空态**：页面骨架、标题、核心操作控件仍可用，并出现明确的空态提示。

#### 当前已纳入空态契约的页面

1. `macro/data`
2. `regime/dashboard`
3. `signal/manage`
4. `audit/report_list`
5. `filter/dashboard`
6. `rotation/assets`

#### 边界

- 这不是放宽为“返回 200 即通过”；
- smoke 仍需验证页面 shell、标题、关键按钮/选择器和可见空态文案；
- 任何 404/500、错误壳页、主控件缺失、空态文案缺失，都应继续判定失败。

### 2026-03-30 Alpha Dashboard 用户隔离回归

#### 覆盖新增

新增回归测试：

1. `apps/dashboard/tests/test_alpha_queries.py`
2. `apps/dashboard/tests/test_alpha_views.py`

覆盖场景：

1. `AlphaVisualizationQuery.execute()` 必须将当前登录用户透传给 `AlphaService.get_stock_scores(...)`。
2. `GET /api/dashboard/alpha/stocks/` 必须使用 `request.user` 读取用户级 Alpha 缓存。
3. Dashboard 因子面板必须与股票列表使用同一用户上下文，避免页面列表有数据但侧边因子为空。
4. 当前序 Provider 失败、后序只有过期缓存时，系统必须回退到最佳 `degraded` 结果，而不是返回空白列表。

### 2026-02-24 V3.4-RC1 测试执行

#### 执行结果汇总

| 层级 | 测试集 | 通过 | 失败 | 通过率 |
|------|--------|------|------|--------|
| L0 | 静态质量 | - | - | ⚠️ 有警告（代码风格问题） |
| L1 | 单元测试 | 1,345 | 0 | 100% |
| L3 | 集成测试 | 35 | 0 | 100% |
| L3 | Guardrails | 9 | 0 | 100% |
| L4 | 路由基线 | 2 | 0 | 100% |
| L4 | API命名规范 | 10 | 0 | 100% |
| L5 | Smoke 测试 | 16 | 0 | 100% |
| L6 | UAT 旅程 | 31 | 0 | 100% |
| **总计** | - | **1,448** | **0** | **100%** |

#### RC Gate 检查结果

| 条件 | 要求 | 实际 | 状态 |
|------|------|------|------|
| 关键旅程通过率 | >= 90% | **100%** (47/47) | ✅ 通过 |
| 主导航 404 | = 0 | **0** | ✅ 通过 |
| P0 缺陷 | = 0 | **0** | ✅ 通过 |
| P1 缺陷 | <= 2 | **0** | ✅ 通过 |
| API 命名规范覆盖率 | = 100% | **100%** | ✅ 通过 |

#### 修复记录

1. **DEF-001 (P2)**: 修复 `test_check_quota_exhausted` 竞态条件
   - 文件: `apps/decision_rhythm/domain/entities.py`
   - 修改: `_calculate_period_end()` 接受可选 `now` 参数

2. **DEF-002 (P1)**: 修复 22 个 API 路由命名规范问题
   - 文件: `apps/regime/interface/urls.py`, `apps/macro/interface/urls.py`, `apps/signal/interface/urls.py`, `apps/sentiment/interface/urls.py`
   - 修改: 统一移除路由名称的 `api_` 前缀

#### 结论

**✅ V3.4-RC1 通过 RC Gate，可进入 RC 阶段**  
