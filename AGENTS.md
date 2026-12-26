# AGENTS.md - AgomTradePro 代理开发规则

> 本文件只保留所有代码代理必须常驻上下文的硬约束和文档路由。
> 详细设计、操作步骤与动态状态以链接文档和机器治理文件为准，禁止在此复制形成第二真源。

## 1. 使用方式与真源

- 本文件适用于整个仓库；子目录如有代理说明，只能补充局部规则，不得放宽本文件约束。
- 开始工作前按第 6 节路由读取相关规范；“必读”指适用条款与前置约束，不要求全文加载索引、主计划及历史验收记录。先用 `rg -n` 定位标题/符号，再读完整相关小节或定义；同一会话未变化的内容不重复读取。
- 大型治理 JSON 用解析器提取目标字段/单元及其依赖、退出门；源码读取须覆盖相关实体完整定义，不能为省上下文漏掉约束。命令完整日志落盘，上下文只返回退出码、结果摘要、失败定位与原件路径；不得倾倒 base64、整份报告或无关输出。
- 一个完整事项由一个开发会话负责，复核按需参与；收口后留下精简交接，后续独立事项优先新会话。读取、验证复用及协调遵循 `docs/GIT_WORKFLOW.md`“会话与上下文成本”；不因此中断已授权工作或降低门禁。
- 系统版本见 `docs/VERSION.md`；文档导航见 `docs/INDEX.md`。
- 动态治理规模的唯一真源是 `governance/governance_baseline.json`。
- 运行与开发依赖的唯一真源是 `pyproject.toml`。禁止手工编辑 `requirements-prod.txt`、`requirements-dev.txt`；使用 `python scripts/sync_dependency_projections.py` 生成投影。
- 模块结构地图 `governance/module_map.json` 是代码树的生成投影（同 requirements 投影模式），禁止手工编辑；变更模块结构后运行 `python scripts/build_module_map.py` 重新生成。
- `governance/data_dictionary.json` 与 `docs/architecture/DATA_DICTIONARY.md` 是 ORM 模型的生成投影，禁止手工编辑；模型变更后运行 `python scripts/build_data_dictionary.py`。

项目基线：Python 3.11+、Django 5.x、Celery + Redis；本地可用 SQLite，正式生产使用 PostgreSQL。

## 2. 四层架构红线

所有业务 App 遵循 `Domain → Application → Infrastructure / Interface` 的依赖方向。

### Domain (`apps/*/domain/`)

- 只允许 Python 标准库、`dataclasses`、`typing`、`enum`、`abc`。
- 禁止 `django`、Pandas、NumPy、Requests 和其他外部库。
- 金融实体、值对象、纯业务规则和算法放在此层；值对象优先使用 `@dataclass(frozen=True)`。

### Application (`apps/*/application/`)

- 只编排用例，通过 Protocol、Facade、Query Service、Provider Factory 或构造函数注入访问外部能力。
- 禁止导入 `*.infrastructure.models`、`*.infrastructure.repositories`，禁止任何 `.objects` ORM 访问，也不得用函数内延迟 import 绕过。
- 数据库查询应下沉到 Infrastructure Repository，由 Interface 或 composition root 组装实现后注入。
- 跨 App 优先调用对方公开的 Application UseCase / Service，不得直连其 Infrastructure。

### Infrastructure (`apps/*/infrastructure/`)

- 负责 ORM、Pandas、外部 API、缓存、文件和网络 I/O，并实现 Domain/Application 定义的 Protocol。
- 外部输入必须在进入 Domain/Application 前完成校验、标准化和类型收窄。
- 跨 App 依赖同样优先通过公开 Application 入口。现有单向 ORM 直连不代表新增代码获准照搬；机器门禁仅覆盖已登记规则，扫描通过不能替代模块边界审查。覆盖范围见 `docs/governance/ARCHITECTURE_GUARDRAILS.md`。

### Interface (`apps/*/interface/`)

- 只负责 HTTP/DRF 输入验证、用例调用和输出格式化，禁止业务逻辑。
- 禁止导入任何 `apps.*.infrastructure`；不得直接查 ORM。
- 不得通过 `resolve_model`、Django app registry 或动态导入间接加载 ORM；serializer 使用显式字段，写入通过 Application 入口交给 Infrastructure。

CI 会扫描新增行并拒绝以下结构回退：

```text
apps/*/domain/      import django / pandas / numpy / requests
apps/*/application/ import infrastructure models/repositories 或访问 .objects
apps/*/interface/   import apps.*.infrastructure
```

## 3. 模块边界

- `apps/` 承载有业务语义的完整模块；`shared/` 只承载 Protocol、通用算法、配置和无业务语义工具。
- `shared/` 禁止依赖 `apps/`，禁止放 Django Model、业务实体、业务规则和业务默认配置。
- 新增代码不得引入 App 级循环依赖。跨 App 协作优先使用 Protocol、Facade、Registry 或 Domain Event，不得互相 import implementation。
- `data_center` 只负责 provider 协议、注册、统一查询与标准化存储，不得反向依赖业务模块 Infrastructure。
- 全局运行配置归 `config_center`；账户身份归 `account`；组合、持仓和交易流水归 `portfolio`；风险规则与状态归 `risk_center`。

## 4. 通用编码硬约束

- 所有新增或修改的生产函数必须完整标注参数与返回类型；public 函数必须有 docstring。
- 禁止裸 `dict/list/tuple/set/Callable`；可空值显式使用 `T | None`。
- `Any` 只能停留在 JSON、ORM、动态导入和第三方 API 边界，进入 Domain/Application 前必须用 `TypedDict`、dataclass、Protocol、类型守卫或局部 `cast` 收窄。
- 禁止模块级/文件级 `ignore_errors` 和宽泛 `type: ignore`。生产 Python 改动必须通过增量 mypy 门禁，不能抬高债务基线来接受新错误。
- 密钥不得硬编码，统一通过 `shared.config.secrets.get_secrets()` 获取。
- 资产类型、指标代码、量纲规则等业务配置不得新增硬编码，应进入数据库并提供初始化或管理入口。
- Django 启用 `USE_TZ=True`：Domain 使用 `datetime.now(timezone.utc)`；Application/Infrastructure 可使用 `django.utils.timezone.now()`；禁止 naive datetime。
- 调用或测试跨模块实体前先阅读完整定义，核对必填字段、类型及 `date/datetime` 差异。
- 未知事件类型必须映射到专用 `UNKNOWN` 并记录日志，禁止伪装成已有业务事件。
- 外部数值使用 `shared.numeric.safe_float`；缺失值默认 `None`，业务默认值、字符清理和缩放必须显式声明。
- 使用 `core/exceptions.py` 的异常体系；禁止以裸 `Exception` 代替可识别的业务/应用异常。

## 5. 金融与数据正确性

- HP 滤波必须使用扩张窗口，只能在时点 `t` 使用 `series[:t+1]`，禁止全量滤波造成后视偏差。
- Kalman 参数定义在 Domain；技术实现位于 `shared/infrastructure/kalman_filter.py`。
- 投资信号必须包含明确的证伪逻辑和阈值，不能只描述看多/看空理由。
- 数据源必须支持 failover；切换前校验一致性（默认容差 1%），超限应告警，不能静默切换。
- 宏观数据必须包含单位。货币值转换为 catalog/rule 定义的 canonical unit 后存储，原始单位写入审计字段；禁止在业务代码新增单位映射。
- 宏观指标及量纲运行时真源：`IndicatorCatalog`、`IndicatorUnitRule`、`data_center_macro_fact`。
- `latest` 仅表示排序最新，不等于 `fresh/current`；决策数据必须保留源观测时间并发布 freshness、reliability、`must_not_use_for_decision` 和稳定阻断原因。
- 历史数据不得用请求/计算时间伪装为实时数据；failover 遇到 stale 结果必须继续尝试后续数据源。

## 6. 按改动类型加载专项规范

只有触发对应改动时才加载以下文档，并同步更新其治理清单或测试证据。

| 改动类型 | 必读真源 | 必做检查 |
| --- | --- | --- |
| Celery 批量写入/新鲜度任务 | `docs/development/celery-task-contract-guard.md` | 更新 `governance/celery_task_contracts.json`；运行 `python scripts/check_celery_task_contracts.py` |
| Data Center 引用或入口变化（含跨模块调用、脚本、测试与工作流） | `docs/development/engineering-guardrails.md` 生成投影检查 | 源码和测试齐备后，对拟提交内容运行 `python scripts/check_data_center_governance_projections.py`，覆盖架构、入口和模块地图。过期项用对应生成器更新并随事项提交，复验通过 |
| 模块结构/依赖/入口/路由变化 | `docs/architecture/MODULE_MAP.md` | 运行 `python scripts/build_module_map.py` 并通过 `python scripts/check_module_map.py` |
| `current/latest/realtime/summary` 决策数据 | `docs/development/data-freshness-contract-guard.md` | 更新 `governance/current_data_contracts.json`；运行 `python scripts/check_current_data_contracts.py` |
| 发布预检/S6 证据段或策略快照 | `governance/release_rehearsal_policy.json`；`docs/development/quick-reference.md` 发布预检节 | 新增必需报告须同步 `required_reports`、`build_release_rehearsal_manifest.py` 与 `validate_release_rehearsal.py`；S6 携带 `export_provider_settings_snapshot` 产出的快照 |
| TUI metadata/runtime/promotion | `docs/development/tui-user-facing-design-standard.md` | 同步 schema、metadata、compiler/runtime 与测试 |
| Classic Web 模板或 Web→TUI 迁移 | `docs/plans/web-to-tui-migration-plan-2026-07-25.md` | 同步迁移矩阵/配置；运行 `python scripts/web_template_migration_inventory.py --check` |
| Git 分支、提交和合并 | `docs/GIT_WORKFLOW.md` | 遵循下节的最小 Git 规则 |
| API/路由/外包交付质量 | `docs/development/outsourcing-work-guidelines.md` | 添加契约测试并检查所有引用方 |
| 业务含义不确定 | `docs/business/AgomTradePro_V3.4.md` | 先确认规则再实现 |
| 常用命令/API 入口 | `docs/development/quick-reference.md` | 仅作操作参考，不复制到本文件 |

### Celery 任务最低契约

- 在任务/Application 入口校验参数，不能依赖 HTTP Serializer。
- 发布规范化 `outcome`: `success/partial/noop/blocked/failed`；兼容字段 `success` 不能作为唯一依据。
- 统一统计 `requested/succeeded/failed/stored`；部分失败不得返回全成功，零写入必须说明原因。
- Task Monitor、指标和告警读取业务 `outcome`，不得只看 Celery 自身状态。

### TUI 与迁移最低契约

- `/tui/` 是面向用户的任务界面，不是 API 目录；一个 screen 只服务一个主任务并发布 `primary_task`、`primary_outcome`。
- P0 信息必须首屏可见；Token/Endpoint/Prompt 使用专门的可复制呈现语义；用户文案不得泄露 HTTP/API 实现细节。
- 非 dashboard 必须有 `default_action_key`；dashboard 必须有可执行 P0 panel。
- Web→TUI 迁移计划归档前，新业务主任务默认只进入 `/tui/`；Classic 页面只允许缺陷修复、兼容提示和迁移导流。

### Django Admin 最低契约

- Admin 继承 `TypedModelAdmin[ConcreteModel]`；表单继承 `TypedModelForm[ConcreteModel]`。
- 展示列使用 `@admin.display`，批量动作使用 `@admin.action`；禁止动态挂载 `short_description/admin_order_field`。
- Handler 精确标注 `HttpRequest`、`QuerySet[ConcreteModel]` 和返回类型；写入前验证用户已认证且主键非空。
- 每个 App 只保留一个真实 Admin 注册入口。

## 7. 测试、格式化与文档

- 采用 TDD 友好顺序：先确认实体/契约并补测试，再实现；Domain 层覆盖率目标不低于 90%。
- API 路由放 `api_urls.py`，页面路由放 `urls.py`。每个 API 端点应有 Content-Type 和状态码契约测试。
- CRUD 成对操作保持参数签名一致；路由重命名必须同步模板、JS、Python 引用，并添加渲染/契约测试。
- 修复问题时检查同类场景，不能只覆盖眼前样例。
- 代码改动后更新受影响的专项文档；不要修改与本次变更无关的状态性文档。
- 验收按完整业务事项合批：代码、对应测试、生成投影和专项说明一起交付；执行与复核期间保留本次原件和中间失败，一个事项维护一份精简结论/索引，记录每次真实候选身份；合批不允许跨候选拼接通过。
- 已结束事项的本机日志、截图、JUnit、运行脚本副本、重复源码快照和证据包（含失败原件）默认不要求永久保留或先归档，可在清理临时空间时删除；在办事项、其真实输入和在用环境继续保留。留存与清理记录遵循 `docs/GIT_WORKFLOW.md`“验收原件与提交范围”。仓库仅提交精简结论/索引，不使用 `git add -f` 批量提交生成证据包；正式发布必需报告仍遵守原契约。
- 格式化与静态检查使用 Black、isort、Ruff；测试范围应与风险成比例。

生产 Python 文件改动至少运行：

```bash
python scripts/check_mypy_regression.py <changed-production-python-files>
python scripts/check_mypy_debt_ceiling.py
```

仅当历史债务实际下降时才运行：

```bash
python scripts/check_mypy_debt_ceiling.py --write-baseline
```

涉及高风险链路时，按范围运行最小回归包：

```bash
pytest tests/unit/test_tui_workbench.py -q
pytest tests/unit/test_terminal_agent_service.py -q
pytest sdk/tests/test_sdk/test_client.py -q
pytest tests/unit/test_internal_ssl_redirect.py -q
```

## 8. Git 与工作拆分

- `main` 保持稳定；日常开发统一直接在长期分支 `dev/next-development` 上进行。除非用户另行要求，不再创建其他 `dev/*` 或 `codex/*` 分支；工作拆分使用独立 commit。
- 跨会话统筹先查 `governance/active_plan_registry.json` 的执行焦点、目标单元依赖与退出门，再读现有交接。同一目标只由主统筹派工。每个动作明确唯一执行方、占用资源、预期改变的验收结论和恢复条件。原定时任务独占已接管动作，巡检只查漏接和到期异常。阻塞条件未变时停止重复核查，转做能解除阻塞或交付独立成果的工作。见[综合计划 §3.3](docs/plans/release-blocker-closure-execution-plan-2026-08-29.md#六线协调与窗口交接)。
- 2026-10-22 Owner 批准业务事项合批验收和有界并行。共享 Source/index/Git 的整合、投影生成与提交保持短窗口串行；已登记的隔离开发、只读诊断及轻量测试可并行，重 QA 须隔离数据库、缓存、任务通道和端口并遵守资源预算。具体范围读取 registry 的 `execution_focus.parallel_preparation`，不得靠新增 active 或恢复 deferred 绕过边界。
- M1 最小闭环先行按 A 股主计划 §19.96 及 ASH-08 的 `early_delivery` 验收；不得把该范围通过写成整单元关闭或生产资格。
- 隔离副本不得长期替代正式开发分支；私有 Git 对象、pack 或 `.tmp` 中的代码不计正式交付。按完整小事项完成适用开发门禁后及时整合提交，具体执行与开发/发布门禁边界见 `docs/GIT_WORKFLOW.md`“开发成果落地与临时目录”节。
- 同分支推送前核对远端 SHA、将触发的 workflow 及其并发组。若新推送会取消仍需取证的运行，暂缓冲突推送，释放共享 Git 窗口供其他事项整合。已决定替换候选时，在新 SHA 上补齐累计变更所需检查，取消、漏触发或旧 SHA 的结果均不计通过。
- Commit 格式为 `<type>: <summary>`，主题使用简短英文；一个 commit 尽量只解决一件事。
- 不得无边界混合功能实现、架构重构、部署修复和治理文档。`terminal/tui`、`agent_runtime/sdk/mcp`、`deploy/vps`、`governance/docs` 应优先拆成独立主线或 commit 组。
- 一条主线连续两个以上提交仍在扩展边界时，在既有 plan/remediation 中更新目标、剩余、回归范围、风险和回滚点；已有事项不另建阶段文档或进度台账。
- 工作树可能包含用户改动：不要覆盖、回退或顺手格式化无关文件；禁止未经明确授权执行破坏性 Git 操作。

## 9. 完成与交接

- 用户面改动不仅要证明代码能跑，还要验证用户能完成主任务。
- 涉及 `terminal/tui/mcp/sdk/deploy` 时，最终交接必须列出：已完成项、未完成项、已验证测试、未验证风险。
- 不能运行的检查必须明确说明原因和影响，不能以“未报错”代替验证。
- 大型整改须明确完成标准。统筹汇报只列新增可用成果、阻塞变化、下一动作及执行方和触发条件。开发验证、在服验证与正式验收分开说明。无变化不重复报全表，用户指定的汇报和必要风险提示照常。

## 10. 环境约定

- Python 虚拟环境名为 `agomtradepro`。
- PowerShell 脚本内容使用英文。
- 2026-12-24 Owner 确认当前 VPS 尚未承载真实生产业务。清理时尽量删除闲置、重复或可重建的资料，无需为保留历史副本占用空间。先核对在用引用，保留运行依赖、凭据、在办验收的必要输入和有效恢复链。由当前占用 VPS 的会话统一执行并记录结果，真实生产启用后停止沿用此授权。
- Tushare 已包月。按任务需要直接使用套餐内接口，不因节省调用次数延后采集、补数或核验。遵守实际接口权限、限频及专项任务明确的请求上限、去重和审计要求，按需并行，避免重复出网。
