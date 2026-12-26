# AgomTradePro 证据治理与决策硬闸改造计划

> 跨工作流执行顺序与授权/停止线见 [`release-blocker-closure-execution-plan-2026-08-29.md`](release-blocker-closure-execution-plan-2026-08-29.md)；该编排不替代真实 root、owner 或 reviewer。

> 执行状态（2026-08-13）：**M0 进行中，外部写面、Transition Plan 内部 writer、65 个显式高风险输出及 18 个动态 query/GET/presenter 面已冻结；M1 Domain、append-only persistence、staff-only exact read API、Operator Spec lifecycle、Risk Center approval provider、Research↔Risk read composition、人工 subject/审批写入面代码与首批 legacy adapters 已完成**。当前工作分支为 `dev/plan-closure-by-priority`；归档与排期基线提交为 `919a9cea7`。本状态只证明下列已列出的仓库交付，不代表用户/租户 owner-scoped API、写入面的完整项目 runtime/component 证明、其余 App 输出 adapter、TUI、Portfolio、Broker 或生产硬切换已经完成。

### 2026-08-15：旧计划收口后的 Evidence 接管范围

`GOV-01` 已清空旧计划审查队列，但不关闭生产证据门禁。以下残余由本计划继续承接：

- 账户业绩/估值与统一账本：`account-performance`、`account-refactor` 的 owner scope、source freshness/identity/content hash、exact-current、真实回填与 rollback 证明归 `EVID-01/EVID-03`；破坏性迁移同时受 `DATA-01/02/03` 约束。
- 决策工作台与 Alpha 退出：`workflow-upgrade`、`alpha-exit-loop` 的 legacy writer、Transition Plan receipt、执行前重验与审批授权归 `EVID-03`，不因旧实施计划归档而开放执行。
- Alpha 首页及用户面：`alpha-homepage` 的 PIT/OOS、owner/receipt 与 consumer 证明继续由 Strategy/Evidence 处理；页面迁移和角色化 UAT 由 `web-to-tui-m5` 处理。

上述映射只调整计划归属，不把本地 API、缓存或单元测试升级为可信生产 Evidence；全局 execution deny、owner/tenant authority 与 PostgreSQL 证据要求保持不变。

## 0. 分阶段实施记录

### 2026-08-12：M0 基线与 M1 Domain / persistence 首批

已完成：

- 在独立 `dev/plan-closure-by-priority` 分支开始实施，并把完成计划归档、活跃计划优先级和索引修正作为独立基线提交。
- 新增 [`ADR-0007`](../architecture/adr-0007-evidence-envelope-and-decision-gates.md)，明确 Research、Data Center/Signal、Risk Center、Portfolio、Broker Execution 与 TUI 的 owner/接口矩阵，以及决策写入口冻结原则。
- 新增 `governance/decision_write_surfaces.json` 与机器门禁，冻结 54 个 Decision Rhythm、Portfolio、Broker Execution、Simulated Trading、Strategy HTTP 写入口、15 个 SDK 写方法、25 个发布态 TUI 决策流 action、23 个发布态 mutation/AI/admin action，以及 32 个可能影响决策或仓位的 MCP 写能力；发布图 SHA 漂移、新增旁路或陈旧登记均阻断。
- 同一写面门禁现冻结 Transition Plan 的 10 个内部 writer：默认仍启用的 6 个 Decision Rhythm legacy build/save/upsert/status/approval-request 路径（含审批结果对 plan 的连带状态写入），以及 4 个 Portfolio canonical build/validate/save/approve 路径。每项固定 ownership、mutation semantic、默认启用状态、legacy replacement 与关键 AST call；新增未登记 writer、陈旧 symbol 或写调用漂移均阻断。这只冻结现状，不批准 legacy 原地 upsert。
- 新增 Research Domain `evidence_contracts.py`，落地 `ClaimKind`、`MethodKind`、`GovernanceState`、唯一有序的 `DecisionPermission`、`DependencyFlag`、`ArtifactRef`、`EvidenceOperatorSpec`、`TrackRecordSnapshot`、`GovernanceGrant` 与 `EvidenceEnvelope`。
- 实现 fail-closed 传播：权限取严格交集，lineage/不确定性依赖取并集，必要输入 stale/missing/PIT 未验证、Promotion/monitoring/Track Record 缺失或过期、精确 artifact 不匹配和 `n=0` 均降为 `DISPLAY_ONLY`。
- 兼容布尔值只由权限派生；旧输出只能生成非持久化 `legacy_unverified + DISPLAY_ONLY` Envelope。
- 新增 19 个纯 Domain 测试；补充 Operator Spec、Track Record、Envelope 的 canonical hash 重算和构造后篡改阻断、naive datetime、非有限 Decimal 及倒置有效期拒绝；隔离项目外部插件后 `19 passed`，Domain/codec standalone strict mypy 为 `0 errors`。
- 新增 schema-only、zero-seed 的 migration `0026_evidence_ledgers`，建立 Operator Spec、Track Record 与 Envelope 三个 immutable ledger；identity/content/header hash、clock check 与 PIT index 均落在数据库 schema。
- 新增 strict codec、公共 exact/PIT reader 和私有 token/claim append store；instance/QuerySet/manager 的 save/update/delete/bulk/conflict-update/raw shortcut 均 fail closed，exact replay 幂等，identity fork、payload/header/hash 漂移均阻断。
- 新增 `governance/evidence_output_surfaces.json` 与机器门禁，首批冻结 41 个高风险决策输出（11 个直接影响仓位）；12 个 legacy boolean、14 个 legacy ungated、15 个 research-only 输出均明确标为尚未接入统一 Evidence，不以登记冒充完成。
- 将 write-surface freeze 与 Evidence output inventory 两条守卫接入常规 consistency-check CI，并由 governance wiring 自检强制保留命令，避免仅靠人工单独运行。
- 新增 Research Application exact-read port/facade、composition root 与三个只读 HTTP detail endpoint；Operator Spec、Track Record 和 Envelope 均强制 identity/version、预期 content hash 与非未来的 timezone-aware `as_of`，Envelope 额外强制应用级 `output_owner`。
- 只读 HTTP 面严格限定已认证 staff，写方法全部 405，miss 使用统一非枚举 404；由于当前 Evidence artifact `owner` 表示应用/能力而非用户或租户，本批没有伪造 owner-scoped 授权语义。
- 公共仓储同时注入权威 server clock 并拒绝 future PIT cutoff，确保绕过 HTTP 直接调用 Application/Repository 也不能查询未来证据。
- 新增 Operator Spec definition、Risk Center approval receipt 与 activated record 的 immutable lifecycle；调用方 mutation command 只能提交 spec/approval 的 ID、版本和 `as_of`，claim/method/权限/actor/supersession 均只能来自可信 definition provider 与 Risk Center Application port。
- 激活在同一事务内双读 definition/approval 防漂移，并原子追加 approval receipt 与 activation；exact/PIT read 会重放完整 supersession chain，fork、orphan、cycle、断链、空 active ledger 和 future cutoff 均失败关闭。
- migration `0027_evidence_operator_spec_lifecycle` 为 schema-only/zero-seed；数据库唯一约束同时阻断并发双 root 和同一 predecessor 的双 successor，append-only ORM guard 继续覆盖直接 create/bulk/mutation/delete shortcut；没有新增公开 HTTP writer。
- 新增紧凑 `EvidenceSummaryDTO` Application 合同，固定输出 artifact/envelope/operator hashes、分类、治理状态、权限、blockers、依赖与有效期；`must_not_use_for_decision` / `must_not_execute` 只从 Envelope 派生，并将 Track Record 明确区分为 `not_required / unavailable / empty / available`，为后续 TUI Evidence Strip 保留正确语义。

### 2026-08-13：M1 Risk Center approval provider 首批

已完成：

- 新增 Risk Center 专用 immutable approval subject / record 与 canonical hash；没有把字段不足的 Scenario Governance audit 或 `AgentProposal` 冒充 Operator Spec 审批真源。
- 审批命令只接受 subject/approval ID、版本和 `as_of`；批准者来自 server-authenticated actor，必须是 human staff，并同时以 actor ID 与 user ID 禁止自审批；签发时间只取 Risk Center server clock。
- 新增 Application exact/hash/PIT/definition selector facade；未来 cutoff、签发前、过期、identity/hash/definition/supersession 不匹配均失败关闭。
- 新增 append-only subject/approval ledger、strict codec、typed redundant headers、first-winner 唯一约束与 raw tamper 检测；migration `0007_evidence_operator_spec_approvals` 为 schema-only、zero-seed，无跨 App ORM FK、无公开 HTTP writer。
- 新增 Research Application adapter 与 Django composition：只通过 Risk Center Application query facade 读取 exact approval，不直接导入 Risk ORM；adapter 二次校验 owner/capability/approval/operator/definition/supersession selector，并把 Risk approval record hash 固定为 Research receipt 的外部真源。
- composition 只暴露 ID-only activation 和 exact/active PIT reads，不暴露 Risk append repository 或 actor 注入；在人工 subject/审批写入面未提供时仍 fail closed。

仍未完成：

- Risk Center 的 subject 注册/人工审核入口及生产 actor 注入；PostgreSQL 真实并发 first-winner 验证。
- 各 App 输出 adapter、M2–M5 与生产硬切换证据仍未完成。

本阶段验证：

- 纯 Domain/Application/codec：`10 passed`，standalone strict mypy `0 errors`。
- Django 5.1/SQLite component：`6 passed`；migration forward/reverse/re-forward 全通过且 zero seed，migration drift 无变化，最小 Django check `0 issues`。
- 架构扫描：`2640 files / 0 violations`；Black、isort 与 `git diff --check` 通过。
- Research↔Risk adapter 纯单元：`3 passed`；adapter/test standalone strict mypy `0 errors`；Black、isort 与 `git diff --check` 通过。
- 未验证：标准项目 pytest-django runtime 与 PostgreSQL 真实并发竞争。

### 2026-08-13：M1 Data Center legacy adapter 首批

已完成：

- 为 `QuoteResponse` 增加 Research Application adapter；adapter 从 quote 全字段生成 canonical content hash，使用源 `snapshot_at` 作为 artifact version，并拒绝 naive/future 时间、future fetch、非有限数值和非法 freshness window。
- 旧 quote 只生成非持久化 `legacy_unverified + DISPLAY_ONLY` Envelope；`EvidenceSummaryDTO.from_legacy_envelope` 会重建并精确比对标准 legacy wrapper，禁止伪造 Operator Spec、治理状态、权限、lineage 或 blocker。
- Evidence 输出清单将且仅将 `QuoteResponse` 标为 `legacy_evidence_wrapped_display_only`；其余 40 个输出的未接入状态不变。这个状态不等于正式 Evidence 集成，也不授予任何决策或执行权限。

仍未完成：

- Quote 真实 Operator Spec 激活、持久化 Envelope、owner-scoped API 与 consumer 接线；其余 Data Center、Regime、Policy、Pulse、Alpha、Signal、R1–R8、Strategy/Portfolio adapters。

本阶段验证：

- adapter、summary 与 inventory 聚合纯测试：`19 passed`；standalone strict mypy `0 errors`；Black、isort、`py_compile`、inventory CLI 与 `git diff --check` 通过。

### 2026-08-13：M1 Broker approval snapshot legacy adapter

已完成：

- 为实际位于人工批准到券商提交边界的 `OrderApprovalSnapshot` 增加 content-bound legacy adapter；复用现有 approval digest，绑定账户、Agent、资产/市场、方向/订单类型、数量/限价/金额、有效期、Risk policy/snapshot、approval mode 与 recommendation/signal IDs 全字段。
- adapter 对 aware expiry/evaluation clock、正且有限的 Decimal、数量×价格金额勾稽、canonical JSON object、严格有序唯一 source IDs 和 exact enum/type 失败关闭。
- 输出始终为 `legacy_unverified + DISPLAY_ONLY`，`must_not_use_for_decision` 与 `must_not_execute` 恒真；没有接入或修改 Broker 批准/提交授权链，也不替代现有 approval digest。
- Evidence inventory 仅把 `OrderApprovalSnapshot` 与此前 `QuoteResponse` 标为 wrapped；41 个 surface、11 个 direct-position 与 32 个 marker 分母不变。
- Broker Domain 类型到 Research 数据投影的转换位于 `core/integration`，Research Application 不直接依赖 Broker App；带 allowlist 的 module-cycle gate 保持 207 条边、0 cycle。

本阶段验证：

- adapter 与 inventory 聚合纯测试 `22 passed`；inventory guard 为 `41 / 11 / 32`。
- 两个目标文件 standalone strict mypy `0 errors`；Black、isort、`py_compile` 与 diff check 通过。

### 2026-08-13：M0 Broker 动态输出面冻结

已完成：

- 在既有 41 个显式 Evidence 输出清单之外，精确登记 `BrokerExecutionQueryService` 的 8 个 `dict[str, Any]` 查询方法，以及实际发布这些查询结果的 8 个 GET handler。
- 守卫通过 AST 独立发现这 16 个动态面；新增未登记 query/GET、删除后遗留登记或 symbol 漂移均失败关闭，避免动态 payload 绕开基于 dataclass/字段的原有发现规则。
- 本步骤只冻结迁移分母，不把 legacy dict 响应标为 Evidence 集成，也不授予决策、批准或执行权限。

仍未完成：

- 16 个 Broker 动态响应的 typed contract、Evidence Envelope/summary adapter、consumer 接线与执行硬闸重验；其余 App 的动态 dict/TypedDict/interface/query payload 及 raw/governed MCP 输出语义仍待盘点。

本阶段验证：

- `python scripts/check_evidence_output_surfaces.py`：通过，显式输出 `41`、direct-position `11`、marker-discovered `32`、Broker dynamic `16`。
- 专属纯测试 `8 passed`；守卫与测试 standalone strict mypy `0 errors`；Black、isort、`py_compile`、JSON parse 与 diff check 通过。

### 2026-08-13：M0 R1–R6 研究输出分母扩展

已完成：

- 代码反查补登记 13 个可静态、诚实分类的 R1–R6 结果面：R1 baseline preflight/trial，R2/R4/R5/R6 research-control preflight，R3 governed read/macro-factor assessment，R5 fixed-income preview/portfolio risk/relative-value assessment，以及 R6 active projection/qualification assessment。
- 所有新增结果均保持 `indirect + not_evidence_integrated_research_only`；登记只冻结迁移分母，不代表 Operator Spec、Envelope、summary、consumer 或决策许可已经接入。
- 动态面新增两个无 HTTP route 的 internal presenter：Macro Factor 与 Fixed Income 的 `dict[str, object]` 投影。机器守卫验证精确 symbol 与返回类型，不把它们冒充公开 API。
- `OperatingForecastVersion` 可在同一实例混合 observation、human assumption 与 model inference；`DatedMacroFactorOutput` 又由角色区分 current estimate/forward forecast，因此没有强塞进当前单值 `claim_kind/method_kind`，留待 inventory discriminator/composite schema 扩展。

仍未完成：

- R7/R8 及 Broker 以外其他动态 dict/TypedDict/query/interface 发布面；R1/R3 上述 mixed/variant 类型的 schema 表达。
- 54 个显式输出中的绝大多数仍无正式 Evidence adapter/持久化/consumer binding，所有新增研究结果仍不得用于当前决策或执行。
- raw/governed MCP 语义仍须独立冻结；审计已发现 TUI read-action bridge 与 Broker native read 是优先绕行面。

本阶段验证：

- `python scripts/check_evidence_output_surfaces.py`：通过，显式输出 `54`、direct-position `11`、marker-discovered `45`、动态面 `18`。
- 专属纯测试 `9 passed`；`py_compile` 通过。完整格式、类型、架构与 diff 检查随本阶段提交执行。

### 2026-08-13：M0 MCP P0 输出语义冻结

已完成：

- 新增独立 `governance/mcp_evidence_output_surfaces.json`，先冻结 18 个最高优先 MCP 发布面：11 个带 research/decision Evidence 语义 tag 的 read、6 个 Broker native read，以及可展开全部发布态 read action 的 `terminal.read.user_action_result`。
- 每项精确绑定 capability key、executor kind/ref、raw alias、canonical output-schema SHA、发布语义与当前 gate state；新增、删除、alias/schema/executor 漂移均失败关闭。
- `equity.read.research_snapshot` 虽带 `mcp:decision_evidence`，但没有完整 Evidence Summary/Envelope/Operator/Track Record 合同，机器状态明确记为 `semantic_tag_overclaims_contract`，不把标签当完成证明。
- TUI bridge 闭包必须先经过 runtime metadata normalization：当前 published graph 为 430 actions / 408 read，430 个 `raw_debug=true`、0 个 `evidence_binding`；raw graph SHA 与 read-key SHA 均冻结。随后已将 `terminal.read.user_action_result` manifest 关闭，并让 handler 直调在 POST 前返回稳定 `mcp_evidence_binding_required`，因此 408 个未绑定 read action 当前全部对 MCP result bridge fail-closed；普通 TUI/search/schema 与其调试 payload 不变。
- 新 guard 已接入 consistency-check workflow，并纳入 governance wiring 自检。

仍未完成：

- 本批 `integrated_count=0`；18 个面均未因此取得 Evidence 决策或执行许可。Terminal result bridge 已安全暂停；只有 metadata binding、runtime Evidence Summary 校验与 MCP 白名单投影全部完成后才能重新启用。随后迁移 6 个 Broker native 与 11 个 tagged read。
- 审计识别的其余 28 个首批 marker 高风险 read 尚待登记，之后仍需完成剩余 read-like capability 的 raw/governed 语义分类与等价性门禁。
- `QuoteResponse` 与 `OrderApprovalSnapshot` 虽已有 legacy adapter，但运行时 Data Center/Broker MCP 链尚未接入这些 adapter。

本阶段验证：

- `python scripts/check_mcp_evidence_output_surfaces.py`：通过，surfaces `18`、tagged reads `11`、Broker native `6`、integrated `0`。
- 专属纯测试 `6 passed`；其余格式、类型、架构、governance wiring 和 diff 检查随本阶段提交执行。

### 2026-08-13：M0 Terminal MCP 未绑定 read bridge kill switch

已完成：

- `terminal.read.user_action_result` 已从 MCP discovery/call 面禁用；handler 保留第二道 fail-closed，schema 为 read 但没有 Evidence binding 时不发起 action POST，稳定抛出 `mcp_evidence_binding_required`。
- 修正 TUI action coverage guard 的假阳性：disabled bridge 不再把 published read action 计为 reachable；当前 read bridge count 为 `0`、blocked read actions 为 `408`。
- 保留普通 TUI 的 `raw_debug` 默认、`run_action` envelope、generated/published graph 字节和 action search/schema。只删除 raw response 仍会经 view model 发布无 Evidence 结论，因此没有采用该不完整方案。

仍未完成：

- 首个受控恢复批次必须同时实现 metadata `evidence_binding` schema、Agent schema 发布、runtime `evidence_summary` exact 校验及 MCP 白名单投影（永不返回完整 debug），并同步两张 operation graph 后才可重新启用。
- 6 个 Broker native、11 个 tagged read 及其余 marker/read-like capability 的正式 Evidence 接入仍未完成。

本阶段验证：

- MCP Evidence freeze 与 coverage/handler 专属聚合：`12 passed, 3 skipped`；skip 为当前隔离运行未加载 core-only MCP fixture，不是断言失败。

### 2026-08-13：M0 Broker MCP 决策语义 read kill switch

已完成：

- 逐项反查 6 个 Broker native read：overview 发布 readiness/待审批金额/kill switch/现金与仓位对账差异；order catalog/detail 发布审批链、订单状态和 action availability；reconciliation 发布订单/成交/现金/仓位差异。这 4 项已从 MCP discovery/call 面禁用。
- `connection_status` 进一步核出 freshness 假阳性：它直接发布持久化 `qmt_connected/status/last_heartbeat_at`，没有复用已有 90 秒 heartbeat freshness 或 blocker，因此也已禁用。历史 `audit_catalog` 的动态 before/after 可嵌完整订单/审批与 credential/Agent 结果，在 typed discriminated 白名单完成前同样禁用。
- MCP semantic guard 强制 6 个 `blocked_unbound_native_dynamic` 在未完成 typed contract、summary/Envelope 与 consumer 校验前保持 disabled；连同 Terminal bridge，当前 18 个 P0 面中 disabled=`7`、integrated=`0`。
- HTTP、TUI、SDK 与 Broker 写/审批链未改，避免关闭正式运维入口；本批只关闭缺 Evidence 的 MCP 旁路。

仍未完成：

- Order detail 只能在 exact、未过期、LIMIT、来源/金额/risk JSON 完整且 approval digest 闭合时复用现有 approval snapshot legacy adapter；catalog、overview、reconciliation 需要各自新的 typed contract 与 display-only Evidence summary，不能套用单订单 adapter。
- Connection 需补 heartbeat freshness、derived connected、stable blocker 与 typed projection；audit before/after 需白名单和有界化。完成运行时接线与测试后才可逐项恢复 disabled capability。

本阶段验证：

- MCP semantic freeze 与专属 disabled-state 测试随本阶段提交执行；完整项目 Broker HTTP/component 未改也未重跑。

### 2026-08-13：M1 Strategy DecisionResult legacy adapter

已完成：

- 新增纯 Application projection，把单个 Strategy `DecisionResult` 的 action、reason、有效期与 confidence 绑定到 canonical content hash；只接受规范 action、排序去重的非空 reason codes、aware 且未过期的有效期，以及 `[0,1]` 内有限 confidence。
- adapter 固定生成 `legacy_unverified + research_only + display_only` summary，始终发布 `must_not_use_for_decision=true`、`must_not_execute=true`；旧 `ALLOW` 不会因此成为 Evidence 授权或交易许可。
- production Strategy/Broker consumer 尚未接线；本批只提供可复核的兼容投影，不改变现有执行路径。

仍未完成：

- 补真实 Operator Spec、持久化 Envelope/Track Record、consumer binding 与执行时二次核验；在此之前 inventory 只能标记为 display-only wrapper。
- 11 个 tagged research/decision MCP read 同样尚无 Evidence；暂停它们属于生产可见服务降级，安全审查要求取得用户明确授权，本轮未绕过、未修改其 manifest。

本阶段验证：

- Strategy adapter 与 Evidence contract/summary 聚合 `28 passed`；standalone strict mypy 2 files `0 issues`；architecture delta `0` violations。

### 2026-08-13：M0 R7–R8 输出分母扩展

已完成：

- 新增 R7 持久结果、晋级后监控与 family lifecycle snapshot 3 个输出面，以及 R8 research report、assembly、run bundle、canonical portfolio snapshot、execution feedback 5 个输出面。
- 扩充既有 R7/R8 输出的 exact required fields；run bundle 以 `composite_fields=result+lifecycle_root` 明确复合合同，canonical snapshot/feedback 如实分类为 `not_evidence_integrated_governed_input`，不冒充 research-only 或 Evidence integrated。
- 机器分母现为 62 个显式面、11 个直接仓位面、53 个 marker 面、18 个动态面；新增/字段漂移/composite 漂移均 fail closed。

仍未完成：

- 这只是 R1–R8 分母冻结；R7/R8 仍需真实 Operator Spec、Envelope/Track Record、持久化 lineage 与 consumer binding。
- mixed/variant 类型、Broker 以外其余动态 dict/TypedDict/interface/query payload 与 11 个 tagged MCP read 仍待后续批次。

本阶段验证：

- inventory guard 通过；Evidence inventory + Strategy adapter/contracts 聚合 `39 passed`；py_compile、Black/isort 与 diff-check 通过。

### 2026-08-13：M1 Strategy OrderIntent legacy adapter

已完成：

- 新增独立的纯 Research Application projection，完整绑定 Strategy `OrderIntent` 顶层身份、方向、数量、限价、时效、幂等键、状态与时间，以及 Decision、Sizing 和 Risk Snapshot 的全部业务字段；调用方只能提供冻结的 tuple/Decimal/datetime 数据，adapter 不导入 repository、orchestrator 或执行 provider。
- 数量必须与 sizing 数量一致；ID/枚举/文本有界，Decimal 必须有限，confidence 在 `[0,1]`，价格/名义金额/风险限额与交易次数按现有领域约束失败关闭；`created_at <= updated_at <= evaluated_at < decision_valid_until` 且全部时间必须 aware。
- canonical hash 对等价 Decimal 尾零与等价时区保持稳定；artifact version 同时绑定 content hash，因此 `DRAFT→SENT` 即使旧 repository 没有刷新 `updated_at` 也会产生新身份。
- 输出固定为 `legacy_unverified + research_only + display_only`，`must_not_use_for_decision=true`、`must_not_execute=true`。现有 `ExecutionOrchestrator` 及 broker submission 链没有接入或改变，旧 `ALLOW` 绝不因本 wrapper 获得授权。
- inventory 仅把完整 Domain `OrderIntent` 标为 `legacy_evidence_wrapped_display_only`；有损的 `OrderIntentResponseDTO` 继续保持未集成，不能从缺失有效期、完整 sizing/risk 的 DTO 反推 Evidence。

仍未完成：

- production consumer/composition、正式 Operator Spec、持久化 Envelope/Track Record 与执行前 exact revalidation；当前 canonical planner flag 和旧 Strategy 直提交流程均未切换。
- `DecisionPolicyEngine` 的普通 DENY 在 OrderIntent 持久化前返回且没有 validity；adapter 不为其补造有效期，只有外部已提供未来 canonical validity 的完整投影才可包装。

本阶段验证：

- OrderIntent/Decision adapter 与 Evidence contract/summary 聚合 `46 passed`；Evidence inventory guard 为 `62 / 11 / 53 / 18`；architecture delta `0` boundary/audit violations；生产 adapter standalone strict mypy `0 issues`；Black/isort 与 diff-check 通过。

### 2026-08-13：Equity research snapshot 四入口唯一归并

已完成：

- 将原 MCP handler 内的 7 次 SDK/API 请求、evidence presence、nested freshness 和全局 readiness 归并迁入纯 Equity Application use case；Application 只依赖 Protocol，Data Center publication-only readers 与 core strict readiness 在顶层 composition 注入。
- 新增 authenticated、GET-only REST `/api/equity/research-snapshot/{stock_code}/`，严格拒绝未知参数/越界 limit/不安全 identifier；SDK 新增单一方法，MCP handler 只做一次 SDK 调用并原样返回服务端 envelope，Agent 继续沿既有 capability route。
- 更新 current-data 机器合同，明确 Application 是 freshness/阻断语义唯一 owner，REST/SDK/MCP 不再各自拼结论；`equity.read.research_snapshot` 仍保持 `semantic_tag_overclaims_contract`，没有误报 Evidence integrated，也没有禁用 11 个 tagged reads。

仍未完成：

- 当前本机没有符合项目声明的 Django 5.2 + DRF + Celery 完整 runtime；专属 API tests 已写但未执行。可用 `agomwiki` 仅 Django 4.2，且缺 Celery，不能作为正式证明。
- 补正式 EvidenceSummary/Envelope 与 consumer binding 后，才能移除 semantic overclaim；四入口收口本身不授予决策或执行权限。

本阶段验证：

- Application + SDK/MCP 专属聚合 `39 passed`；current-data contract `46 surfaces` PASS；architecture delta `0` violations；Black/isort/diff-check PASS。API runtime 测试明确列为未验证项。

### 2026-08-13：Strategy execution preview 真实发布面 fail-closed

已完成：

- 代码审计确认 inventory 中旧 `EvaluateExecutionResponseDTO` 没有 production caller；真实 `/api/strategy/execution/evaluate/` 原先在 Interface 直接拼 dict，并在缺 `current_price` 时使用 `100.0`、缺真实 Regime 时使用 target/`Unknown` 与固定 confidence=`0.8`，随后可能发布 `can_execute=true`。
- 新增纯 Strategy Application `ExecutionPreviewRequest/Policy/Result`，Interface 只做 serializer 输入与 settings policy 装配；行情、信号、Regime、账户快照的完整数值与各自源观测时间全部必填，不再合成当前价格/状态/账户事实。
- 四类源时间均须 timezone-aware、不得来自未来并分别满足 5 分钟/15 分钟/1 日/5 分钟 freshness；过期或非法输入稳定失败关闭。真实 current Regime/confidence 直接送入 Domain engine，不再把 target Regime 当 current。
- 即使 Domain 返回 `allow` 且 PreTradeRiskGate 通过，Application 仍固定 `research_only + display_only + can_execute=false + must_not_use_for_decision=true + must_not_execute=true`，并发布稳定 blocker；本 endpoint 是 sandbox preview，不再冒充执行授权。
- 将真实 `ExecutionPreviewResult` 补入 Evidence 输出分母并如实标为 `not_evidence_integrated_research_only`；旧零调用 DTO 的原状态不变。机器分母由 `62/11/53/18` 修正为 `63/12/53/18`，没有把显式阻断冒充 legacy Evidence wrapper。

仍未完成：

- 为 preview 建立正式 Operator Spec/Envelope/Track Record 与 EvidenceSummary 后，才能考虑 advisory/decision permission；当前无条件禁止执行。
- `AdvisorOrderIntent` 已确认流向 Broker live draft，不能只加 display-only adapter；后续必须同步硬阻断该 consumer 或完成正式生产 Evidence。真实 Portfolio canonical `TransitionPlan/OrderDraft` 尚未进入本 inventory，须先修分母，再处理旧 Transition DTO/审批链。

本阶段验证：

- 纯 Application `8 passed`；current-data guard `47 surfaces`；Evidence inventory `63 / 12 / 53 / 18`；architecture delta `0` boundary/audit violations；生产 Application standalone strict mypy `0 issues`；Black/isort/diff-check 通过。
- API/serializer 测试已补，但当前系统 Python 缺 Django，普通 pytest 还先被损坏的 Playwright entry point 阻断；禁用自动插件后仍因缺 Django 无法加载，因此不计为通过。`py_compile` 也因既存 `__pycache__` 权限拒绝未作为证明。

### 2026-08-13：Portfolio canonical transition 输出分母校正

已完成：

- 只读核对真实 `/api/portfolio/transition-plans/*` 链后，补登记此前 inventory 漏掉的 `apps.portfolio.domain.entities.TransitionPlan` 与 `OrderDraft`；两者都直接影响仓位，不能用多个零 production caller 的旧 Decision Rhythm DTO 替代真实分母。
- `TransitionPlan` 冻结身份、账户、decision/portfolio/target snapshot refs、as-of/expiry、现金、状态/version、orders/constraints 与 `metadata`（包含 planning policy version）；`OrderDraft` 冻结资产、方向、数量、参考价格、费用、状态、剩余数量与约束。三个复合字段由 guard 继续要求存在。
- 两项均如实分类为 `not_evidence_integrated_legacy_ungated`。当前 create/get/approve/submit REST 均生产可达；submit 只校验 `APPROVED + 未过期` 后返回 `execution_handoff`，尚无 Broker 调用，但也没有 Evidence/must-not-execute 语义，不能标 wrapped 或 research-only。
- 旧 Application `ExecutionPreviewDTO/TransitionOrderDTO/PortfolioTransitionPlanDTO` 没有 production 构造；旧 Domain TransitionPlan/Order 仍有读/审批消费者，故本批不删除旧登记，也不把旧 Domain 类误标 dead。

仍未完成：

- canonical approve/submit 必须绑定并重验 immutable payload hash、contract family、decision/portfolio/target/prices/market facts/policy version 与正式 Evidence；`DECISION_SNAPSHOT_REQUIRED` 当前默认 false，不能据可选校验宣称硬门禁完成。
- submit 在 Evidence 完成前应转为明确 display-only handoff 或硬阻断；这属于生产可见行为收缩，需作为独立批次实施与验收。TUI 生成的 detail GET 参数类型也需另批修正。

本阶段验证：

- inventory 专属 `12 passed`；机器分母 `65 / 14 / 53 / 18`；diff-check 通过。本批仅修改治理 inventory、测试和文档，没有改变 Portfolio 运行行为。

### 2026-08-13：Portfolio canonical transition 账户边界与 submit 硬阻断

已完成：

- canonical create/detail/approve/submit 四个 REST 入口不再只检查 `IsAuthenticated`：create 的 `account_id` 必须是当前用户实际拥有的数字账户，后续三个入口先读取 plan，再用 plan.account_id 复核同一 ownership；跨账户访问稳定返回 403，非数字 legacy account identity 不再被猜测映射。
- `SubmitApprovedPlanUseCase` 保留 not-found/status/expiry 前置校验，但在当前未接正式 Evidence 时固定失败关闭，`APPROVED` 计划也不能再从 API 获得 `execution_handoff`。该链原本没有 Broker 真调用，因此本批不撤销订单或外部交易，只关闭了一个语义上过度声明的 handoff 发布面。
- create 与 approve 仍保留用于生成/审核不可执行计划；旧 Decision Rhythm plan 链与 `AdvisorOrderIntent` live-draft consumer 未在本批改动。

仍未完成：

- 只有在 canonical payload hash、contract family、decision/portfolio/target/prices/market facts/policy version、正式 Operator Spec/Envelope/Track Record 与调用者授权全部 exact 重验后，submit 才能恢复。
- `DECISION_SNAPSHOT_REQUIRED` 仍默认 false；创建和审批目前只是计划生命周期，不是 Evidence 硬门禁。完整 Django API/component 因当前环境缺 Django 未执行，跨账户与 blocked handoff API 测试已写、待合格 runtime 复跑。

本阶段验证：

- 纯 Application submit gate `4 passed`；Decision write freeze `10 / 54 / 15 / 25 / 23 / 32`；architecture delta `0` boundary/audit violations；Application standalone strict mypy `0 issues`；Black/isort/diff-check 通过。

### 2026-08-13：Advisor intent → Broker live draft consumer 硬阻断

已完成：

- 代码核对确认 `AdvisorOrderIntent` 会经当前服务端 advisor sheet、`PreviewOrCreateAdvisorLiveOrdersUseCase` 与 `CreateLiveOrdersFromAdvisorExecutionPlanUseCase` 转成 Broker live-order draft；此前只做 preview digest、服务端 risk recheck 和后续审批，未绑定 Operator Spec/Envelope/Track Record/EvidenceSummary。
- 保留只读 preview，但固定发布 `commit_allowed=false`、`display_only=true`、`must_not_use_for_decision=true`、`must_not_execute=true` 与稳定 blocker `advisor_order_intent_evidence_not_integrated`；Classic Broker workbench 在该标志为 false 时不再展示“确认生成草稿”按钮。
- commit 分支在调用 order creator 前返回稳定 conflict；底层 plan converter 同样独立 fail closed，内部直调也不能绕过。原先无效 `valid_until` 静默补 30 分钟的路径不再可达，未用伪造窗口冒充有效证据。
- inventory 将 `AdvisorOrderIntent` 从 `not_evidence_integrated_legacy_ungated` 改为新的、如实的 `not_evidence_integrated_hard_blocked`；分母仍为 `65/14/53/18`，没有把 hard block 声称成 Evidence integrated 或 legacy wrapper。

仍未完成：

- 只有在完整 advisor payload、source recommendation/signal、risk/data-as-of、有效期、账户授权与正式 Evidence graph 全部 exact 绑定并在 consumer 重验后，才可恢复 draft commit。
- 本批不改变普通 advisor sheet 阅读，也不处理旧 Decision Rhythm approval/read 链。Django component/API 仍需在项目声明的 Django runtime 复跑；当前环境只有纯 Application/inventory 测试可执行。

本阶段验证：

- 纯 Application + inventory `17 passed`；Evidence inventory `65 / 14 / 53 / 18`；Decision write freeze `10 / 54 / 15 / 25 / 23 / 32`；architecture delta `0` boundary violations；Black/isort/py_compile/diff-check 通过。
- 项目 mypy 配置在当前环境因缺 `mypy_django_plugin` 不能完整加载；隔离 strict 对该历史大文件仍报告 5 个未改区域的 `no-any-return`，增量脚本报告 `0 regressions`，但不把它记为全文件 strict 通过。Django component/API 同样因当前环境缺 Django 未执行。

### 2026-08-13：Broker connection current-data 与执行时钟硬闸

已完成：

- 核对确认正式 `/api/broker-execution/connections/` 与 SDK 原先直接发布 persisted `qmt_connected/status/last_heartbeat_at`，而 90 秒 freshness 只存在于 admin onboarding；更关键的是 `last_heartbeat_at` 是服务端接收时间，不是 Agent 源观测时间，旧值可被包装成当前连接。
- Agent heartbeat `1.0` 新增可选、timezone-aware `observed_at`；服务端在既有 `health_snapshot` 分别保存 `source_observed_at` 与 server `received_at`，无需 migration。旧 Agent 缺该字段仍可被接收，但 effective connection 固定 degraded，不能领取订单。
- 新增纯 Domain 双时钟规则与 Application typed projection：source 与 receipt 必须有时区、顺序为 `source <= receipt <= evaluated` 且都在 90 秒窗口；缺失、未来、过期、inactive、offline 或 reported disconnected 均发布稳定 blockers、`must_not_use_for_decision=true`、`must_not_execute=true`，且不覆盖原始时间。
- connections 与 QMT onboarding 共用同一投影；SDK 继续一跳原样保留 current markers。普通用户连接响应不再暴露 owner/binding `user_id`，admin credential 投影仍保持原权限边界。lease 在读取数据库状态后再次重验同一 source/receipt 时钟规则，手工或陈旧 `qmt_connected=true` 不能绕过。
- 新增 `broker_execution.connection_status` current-data 机器合同；总数升为 `48 surfaces`。Broker MCP connection/read 能力继续 `enabled=false`，本批没有据 HTTP/SDK 修复提前恢复 MCP identity/permission/Evidence 语义。

仍未完成：

- 完整 Django component/API 需要项目声明的 Django runtime 复跑；生产 Windows Agent 也必须升级后重新产生 fresh heartbeat，不能把兼容接收旧 heartbeat 当成连接验收。
- connection 只是运维 current-data 合同，不是 EvidenceSummary，也不授权决策/执行；Broker overview/order/reconciliation/audit MCP 仍须各自 typed projection、权限与 Evidence 收口。

本阶段验证：

- pure connection/Agent `30 passed`；SDK `4 passed`；MCP disabled assertion `1 passed`；current-data guard `48 surfaces`；architecture delta `0` boundary violations；新 Domain/Application strict mypy `0 issues`；Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Broker overview 完整 current-evidence READY 门禁

已完成：

- 代码复核确认原 `build_overview()` 会用任一持久化 `online + qmt_connected` Agent 把页面判为 READY，并以查询时 `generated_at` 包装结果；它没有验证 active binding 的逐账户覆盖、Broker snapshot 新鲜度或 latest reconciliation 是否精确绑定同一 snapshot。
- Infrastructure 现在只返回 actor-scoped 原始事实：active bindings、最新 snapshot、最新 reconciliation 及其 snapshot identity、开放订单、kill switch、告警、差异和 daily report 原 `generated_at`；它不再生成 `today_readiness`，查询时钟也不再冒充源观测时钟。
- 新增纯 Application typed projector。READY 必须同时满足：每个 active binding 的 auto execution 开启、对应 Agent 双时钟连接 fresh、snapshot 在该 binding SLA 内、completed reconciliation 精确绑定同一 snapshot id 与 captured time、开放订单未过期且非异常状态，以及无 kill switch、P0/P1 alert、execution exception 或 reconciliation difference。
- 输出固定发布 `evaluated_at/evidence_complete/must_not_use_for_decision/must_not_execute/blocker_codes/source_times`；STOPPED 优先于 OFFLINE，其他阻断为 REVIEW。SDK 保持单次 GET 原样保留这些字段；`broker_execution.read.overview` MCP 继续 `enabled=false`，本批没有恢复最终调用者身份或 EvidenceSummary。
- 单账户 live-execution readiness 也补用相同 source/receipt 90 秒规则；旧 `qmt_connected=true` 不能在 overview、resume evidence 或 Agent lease 任一处绕过 freshness。

仍未完成：

- 这只是 Broker operational current-evidence，不是正式 Evidence Envelope、Track Record 或 Risk Authorization；order/reconciliation/audit typed summary 和四节点 receipt 重验仍未完成。
- 完整 Django component/API 仍需在项目声明的 Django runtime 复跑；生产 Windows Agent、snapshot 与 reconciliation 必须重新产生真实 fresh evidence，不能用本地构造测试替代。

本阶段验证：

- overview/connection 纯测试 `29 passed`；SDK `4 passed`；MCP disabled assertion `1 passed`；current-data guard `49 surfaces`；新增 Application strict mypy `0 issues`，Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Broker live-order 四节点 Evidence 硬暂停

已完成：

- 代码核对确认 Advisor HTTP create 已被上一批阻断，但内部 `CreateLiveOrderFromExecutionPlanUseCase` 与 repository 仍能创建 `WAITING_APPROVAL`；更严重的是存量或旧批次订单可仅凭普通 risk JSON、recommendation IDs 与 approval digest，经 approve → Agent lease → submitting 进入实盘。approval digest 只证明 14 个订单字段未漂移，不包含 Operator Spec、Envelope、Track Record、Risk Authorization、Portfolio attestation 或 owner-bound plan receipt。
- 新增唯一 fail-closed gate，在 create、approve、lease、submitting 四个 advancement checkpoint 双层阻断 Application 和 repository 直调；不接受配置、环境变量或 warning-only bypass。Agent poll 返回稳定空订单与 blocker，闸上线时遗留 lease 也不能 ack 到 submitting。
- approve preview 继续只读但固定 `commit_allowed=false/display_only/must_not_execute`；reject、cancel、kill switch、对账和所有只读面保持可用。MCP `broker_execution.approve.order` 标记 disabled；TUI 保留 approval/advisor preview 与风险降低操作，移除 approve/advisor-draft commit action；SDK ABI 保留，由后端稳定 409。
- 新增独立机器 guard 并接入 consistency-check，冻结 4 个 checkpoint、MCP disabled 与 TUI commit=0；任何 checkpoint marker、disabled 状态或风险降低 action 漂移都会阻断 CI。

仍未完成：

- 本批是明确的实盘新提交功能收缩，不是正式 Evidence 集成。恢复 create/approve/lease/submitting 前，必须先实现 owner-bound append-only Evidence、Risk Authorization、exact plan/attestation receipt，并在四节点做 current/exact 重验；不得用现有 caller-controlled JSON 或 digest 冒充。
- 已存在 SUBMITTED/PARTIALLY_FILLED/FILLED 的订单不回退、不自动撤单；风险降低与对账继续工作。完整 Django API/component/critical/fake-Agent runtime 因当前环境缺 Django/Celery 未运行，必须在合格项目 runtime 补验状态零副作用与稳定 409。

本阶段验证：

- 纯 hard-gate/advisor/Agent/domain 聚合 `39 passed`；MCP disabled/catalog `5 passed`；Broker gate、decision-write freeze、MCP Evidence freeze、全仓 architecture scan（2661 files / 0 violations）、Black/isort/py_compile/diff-check 通过。项目 mypy 因缺 `mypy_django_plugin` 仅证明增量 regressions 为 0；完整 broker_execution unit 与 TUI component 因当前环境缺 Celery/Django 未执行，不计为通过。全局 governance consistency 仍被本批未修改的既存 `core/integration` infrastructure import 基线差异（0→4）阻断，未通过抬高基线掩盖。

### 2026-08-13：Broker order detail legacy Evidence 只读收口

已完成：

- 抽出唯一 canonical `approval_snapshot_for_order`，审批、Agent ACK 与读取投影共用同一 14 字段 digest；读取时重新构造 snapshot、重算 lowercase SHA-256，并要求 legacy Evidence `output_content_hash` 与 persisted approval digest exact 一致。
- 新增 frozen Application 投影：无论 approval Evidence 是否可验证，结果均固定 `display_only / must_not_use_for_decision / must_not_execute`。过期、缺字段、金额不闭合、非 canonical risk JSON、source IDs 或 digest 漂移均发布稳定 blocker，绝不升级为执行授权。
- 将生命周期可迁移性与当前 actor 的角色/账户授权拆成两个字段；raw `risk_snapshot` 仅发布 content hash，Broker event 任意 payload 被删除，events/fills 采用字段白名单，畸形 transport 行发布 blocker。
- SDK 保留上述 markers；MCP 仅恢复 `broker_execution.read.order_detail`，handler 再做 closed projection，output schema 每层 `additionalProperties=false`。overview、order catalog、connection、reconciliation、audit 5 个动态读继续 disabled；18 个 P0 面仍明确 `integrated=0`，本项只标记 `legacy_evidence_wrapped_display_only_native`。

仍未完成：

- legacy wrapper 没有 activated Operator Spec、Track Record、Risk Authorization 或 owner-bound plan receipt，不能用于 approve/lease/submitting，四节点硬暂停保持不变。MCP 使用配置 SDK 身份，`actor_authorization` 只说明该服务身份的账户权限，不代表最终自然人授权。
- 完整 Django API/component、Celery Application boundary 和 core-only MCP dispatcher 因当前 runtime 缺 Django/Celery/MCP 包未完整执行；HTTP 账户隔离和零写入需在合格项目 runtime 复验。audit 任意 before/after、reconciliation expected/actual、order catalog 动态 risk 仍按下一阶段分别收口。

本阶段验证：

- Broker projector/domain `32 passed`；SDK `5 passed`；MCP closed projection `5 passed`；MCP semantic guard `9 passed`，统计 `18 / disabled 6 / integrated 0`；全仓 architecture scan（2662 files / 0 violations）、Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Broker audit 动态字段白名单与脱敏

已完成：

- 代码核对确认 audit repository 原样返回 `before/after/reason/request_id/actor/resource_id`，且 Agent command `result` 为外部 Agent 可控任意 JSON；`view` 角色覆盖 analyst/read_only，因此仅禁用 MCP 不能保护 HTTP、SDK 与 Classic read。
- 新增纯 Application audit projector：按固定 action/resource family 投影有界状态字段，未知 writer 或未知 command type 只返回元数据与稳定 blocker。动态 command 明确登记 cancel/full_sync × completed/failed，不使用前缀泛化放行。
- 统一删除 actor id/username、resource/request id、reason、IP、UA、credential、token/secret/password、risk snapshot、approval digest、recommendation IDs、broker order id 与完整 Agent result；订单 audit 只留状态、版本、成交数量及状态时间，其他 family 只留最小安全状态。
- QueryService 使用单一 aware 评估时钟，顶层及逐事件固定 `display_only / must_not_execute / must_not_use_for_decision`；SDK 原样保留这些 redaction markers。MCP audit 继续 disabled，本批不改变 Evidence inventory 的 `integrated=0`。

仍未完成：

- 本批是 legacy audit read-model 安全收窄，不是正式 Evidence/Audit receipt。14 个 writer 的 AST/schema 机器清单尚未独立固化，后续新增 writer 仍需在 CI 增加 closed-world guard；完整 Django HTTP/component 与 Classic 页面需合格 runtime 回归。
- reconciliation 与 order catalog 仍有任意 JSON/权限语义待收口；正式 Evidence/Risk/plan receipts 与四节点 exact current 重验仍未完成。

本阶段验证：

- audit projector `6 passed`；Broker SDK `6 passed`；MCP semantic freeze PASS（18 / disabled 6 / integrated 0）；全仓 architecture scan（2663 files / 0 violations）、Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Broker reconciliation typed current-evidence 只读收口

已完成：

- 将 repository 原样 `summary/expected/actual` JSON 收敛为纯 Application typed projector；固定 run status、四维 dimension、P0/P1 severity 与 difference status，未知/legacy值整批 fail-closed，不发布局部 raw JSON。
- 保留 snapshot source time 并校验 `snapshot_captured_at <= started_at <= completed_at <= evaluated_at`；查询时钟仅用于评估，不回填源时点。run completion、resolution 与 difference status 必须互相一致。
- 强制四维计数、`summary.difference_count` 与实际差异条数守恒，`p0_auto_stop` 与 P0 差异精确一致，`(dimension,difference_key)` 唯一；expected/actual 仅允许 order/fill/cash/position 各自精确字段与有限 Decimal 文本。
- 计算 canonical content hash；resolved summary 只保留 resolution identity，不发布 operator reason/resolved_by。顶层及逐 run 固定 `display_only / must_not_execute / must_not_use_for_decision`，SDK 原样保留。MCP reconciliation 继续 disabled，`integrated=0` 不变。

仍未完成：

- 这是 operational reconciliation display-only projection，不是正式 Evidence Envelope/Track Record/Risk Authorization。生产 `total_asset` 目前只进入 run_key、未形成差异比较；Overview 尚未显式绑定 snapshot row `created_at`，需后续 source contract 扩展。
- Django HTTP/component、真实 PostgreSQL run/difference 持久化与并发 resolution 未在当前 runtime 验证；MCP 恢复需另批 closed schema/handler 与最终调用者身份语义，不能因 typed 投影自动启用。

本阶段验证：

- reconciliation projector `6 passed`；Broker SDK `7 passed`；MCP semantic freeze PASS（18 / disabled 6 / integrated 0）；全仓 architecture scan（2664 files / 0 violations）、Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Broker order catalog actor-aware display-only 收口

已完成：

- 将订单目录从 30 字段动态 payload 收敛为有界摘要，移除 agent、approval digest、broker order id、failure message、source IDs 与 raw risk JSON；仅保留 canonical risk content hash，详细审批/事件/成交身份留在已治理的 order detail。
- 严格校验 UUID、16 态生命周期、BUY/SELL、LIMIT、有限 Decimal、positive version、aware datetime，并要求 `created <= updated <= evaluated`、submitted/expires 不早于 created、filled quantity 不超过 quantity；任一异常关闭全部 effective action。
- 将旧 `action_availability` 明确保留为 lifecycle-only 兼容别名，同时新增 lifecycle、actor role/account authorization、Evidence gate 与 effective action 四层。approve 因正式 receipt 未集成固定 false；reject/cancel 仅在生命周期、角色与账户授权同时允许时可见。
- QueryService 使用单一 trusted now，并按 `(account_id, action)` 缓存访问检查，权限查询上限由逐行 3N 收敛为每账户 3A。顶层/逐行均固定 display-only/must_not_execute，MCP order catalog 继续 disabled。

仍未完成：

- `has_account_access` 当前对 reject 只要求任意 active grant、没有独立 can_reject 字段；本批忠实投影现有策略，未擅自改变产品授权模型，需后续 RBAC/账户授权决策。目录 API 对未知 status 从静默空结果改为 400，是有意 fail-closed 兼容变化。
- 正式 Evidence/Risk/plan receipts 未完成，approve/create/lease/submitting 总闸保持关闭；Django API/component、Classic 模板 effective_actions 切换与固定 query-count 验证待合格 runtime 补验。

本阶段验证：

- catalog + order-detail 纯测试 `40 passed`；Broker SDK `8 passed`；MCP semantic freeze PASS（18 / disabled 6 / integrated 0）；全仓 architecture scan（2665 files / 0 violations）、Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Broker execution authorization 本地合同冻结

- 新增 Broker Domain 自有、零跨 App import 的 exact authorization artifact ref、scope 与 inactive receipt contract；固定绑定账户、Portfolio plan/approval、Broker approval snapshot、Research output/envelope/operator/track record、Risk authorization、policy benchmark 及五方有效期。
- scope 与 receipt 使用 UTF-8 canonical JSON、UTC `Z` 和 lowercase SHA-256；订单 identity 必须是 canonical UUID，Portfolio/Risk/Research/Broker owner 与 artifact type 不可替换，最终有效期只能等于所有上游窗口的最小值。
- receipt contract 只接受 Evidence 与 Risk 都为 `execution_eligible` 的结构，但 `activation_available=false`、`must_not_execute=true` 固定不变；相邻 supersession 必须绑定 exact previous hash、同账户/订单并推进 server clock。当前不提供 issuer、provider、store、API 或 consumer，四节点总闸继续保持关闭。
- 代码核对确认尚缺两个 owner 真源：Portfolio Domain 的 plan content hash/approval receipt/exact provider，以及 Risk Center 的 account+plan+order scoped authorization。现有 Portfolio Infrastructure hash、Research legacy summary、Broker approval digest 与 Risk Operator Spec approval 均不能冒充这些真源。

未完成：

- Portfolio `TransitionPlanApprovalReceipt`、Domain canonical plan hash 和 exact/PIT provider；Risk Center `BrokerOrderRiskAuthorization`、policy/actor/validity/supersession 与 append-only first-winner ledger。
- Broker Application 双读签发/重验、append-only repository、四节点 current/exact 校验与存量订单 `DECISION_REVIEW_REQUIRED` 迁移；没有这些交付前不得切换 `broker_order_evidence_integrated()`。

验证：

- 本地 contract + 既有 hard-gate 聚合 `22 passed`；standalone strict mypy `0 errors`；全仓 architecture scan（2666 files / 0 violations）、Black/isort/py_compile/diff-check 通过。未新增 Django/数据库面，因此本阶段没有声称 PostgreSQL first-winner 或生产授权证明。

### 2026-08-13：Portfolio canonical plan integrity 与 inactive approval 合同

- 将 `portfolio_canonical_v1` 的 payload、JSON bytes 与 SHA-256 算法从 Infrastructure 提升为 Portfolio Domain 唯一真源，严格保持既有字段、数组顺序、Decimal 字符串、原时区 offset、`ensure_ascii` 等历史字节语义，避免对存量 canonical 行做无声明 schema 漂移。
- Portfolio repository 保存复用 Domain hash；get、idempotent replay 和 approve 会从当前 ORM payload 重建 Domain 并与 stored `immutable_payload_hash` 做 exact compare，空 hash、失配或旁路篡改均失败关闭，不做静默回填。生命周期 status 变化不进入 immutable payload hash。
- 新增 strict receipt-eligibility 校验与 Portfolio-owned `TransitionPlanApprovalReceipt`：绑定 plan/version/hash、账户、decision snapshot、human staff actor、server time 与 plan expiry；但 `execution_permission=inactive`、`must_not_execute=true` 和稳定 blocker 固定不变，不接 ORM/API/submit/Broker。
- `portfolio_canonical_v1` 仍没有 plan identity、decision/portfolio/target snapshot 内容哈希及完整 policy artifact；后续如补这些字段必须新增 canonical v2 family/decoder，不能覆盖 v1 算法。存量空/错 hash 只能审计后重建新 plan，不得给当前可变行补背书。

未完成：

- Portfolio approval append-only ledger、可信 actor/clock Application command、exact/PIT provider、两人复核与 PostgreSQL first-winner；现有 caller-less approve 不自动签发 receipt。
- Risk Center order authorization、Broker issuer/revalidator 和四节点 exact current 校验仍未实现，Portfolio submit 与 Broker 总闸继续关闭。

验证：

- Domain integrity/receipt 与 submit hard-gate 聚合 `15 passed`；standalone strict mypy `0 errors`；全仓 architecture scan（2667 files / 0 violations）、Black/isort/py_compile/diff-check 通过。模块循环扫描确认本批无新增跨 App import，但共享工作区当前既存总边数/预算和 `account,portfolio,simulated_trading,strategy` cycle 仍超 allowlist，未通过抬高基线掩盖。

### 2026-08-13：Risk Center Broker order authorization Domain 合同

- 新增 Risk Center owner 的 `BrokerOrderRiskScope`、双人 approval subject 与 authorization record；零跨 App import，独立于现有只服务 Operator Spec activation 的审批 capability，避免把 Research spec approval 语义冒充订单风险授权。
- scope 精确绑定 account、Broker execution scope hash、Portfolio plan/hash/approval、order identity/version/hash、Risk policy id/version/hash 及四方有效期；订单 ID 必须 canonical UUID，所有 hash 只能是 lowercase SHA-256，本地 scope hash 对任一上游替换都会变化。
- subject 必须由 human staff 请求，record 必须由另一名 human staff 批准，同时比较 actor ID 与 user ID 禁止自批；有效期只能等于 plan/order/policy/execution scope 的最小值，PIT 采用 `issued_at <= as_of < valid_until`。
- authorization authority/capability/version 与 `permission_cap=execution_eligible` 固定；相邻 supersession 必须绑定 exact previous hash、同账户/订单并推进时钟。若风险不允许则不得签发 authorization，不能生成降级记录后仍被 Broker 当许可。

未完成：

- Risk policy artifact/provider、ID-only register/approve/get-exact Application、可信 server clock/双读防漂移、append-only subject/record ledger、current-head first-winner/CAS 与 PostgreSQL 并发证明。
- 本 Domain contract 没有签发或激活运行面；Broker receipt issuer/revalidator 与四节点 exact current 校验未接入，`broker_order_evidence_integrated()` 继续为 false。

验证：

- Risk contract、Broker inactive contract 与 hard-gate 聚合 `33 passed`；standalone strict mypy `0 errors`；全仓 architecture scan（2668 files / 0 violations）、Black/isort/py_compile/diff-check 通过。

### 2026-08-13：Risk Center Broker order authorization Application 合同

- 增加 consumer-owned Broker execution scope 与 Risk policy typed provider DTO/Protocol；Risk Application 不导入 Broker/Portfolio/Research Infrastructure，跨 owner 适配留在 composition root。
- subject register 与 authorization approve 写命令只接受 ID/version，刻意不接 caller `as_of`、account、hash、permission 或有效期；两个写用例在私有 repository atomic 内只取一次 Risk server clock，所有 scope/policy/actor/permission/validity 均来自可信 provider 和构造注入。
- register 对 Broker scope 与 Risk policy 各做首末双读、账户闭合和 current-head predecessor 绑定；approve 除双读 subject 外还重新双读并重建当前 scope/policy，注册后任一上游被替换、过期或 supersede 均失败关闭。
- repository Protocol 固定 immutable subject/authorization first-winner、logical account+order head、append CAS 与 exact identity/hash/PIT read；read facade 返回后再次重放 Domain hash、identity、version和 `issued <= as_of < valid_until`。

未完成：

- 本批使用 pure fake repository/provider 验证合同；尚无 Risk policy生产真源、Broker scope composition、Django append-only model/codec/repository、人工接口或 PostgreSQL current-head 并发 CAS。
- Domain 追加 `execution_scope_id` 作为 ID-only selector，不改变 Broker总闸；没有上述真实 owner/provider与持久化前仍不能签发生产 authorization。

验证：

- Risk Domain/Application、Broker inactive contract 与 hard-gate 聚合 `39 passed`；standalone strict mypy `0 errors`；全仓 architecture scan（2669 files / 0 violations）、Black/isort/py_compile/diff-check 通过。

#### Application first-winner/current-head 复核修正

- 后续只读验收发现首版 register/approve 会用新 server clock 重建 candidate，导致跨时钟幂等 replay 不可达；现改为 winner 存在时先重放 exact type/hash 与稳定 selector/source/actor，再直接返回 immutable first winner，只有新 identity 才构造新 candidate。
- approve 现在强制 repository subject first winner 与 trusted provider subject 完全相等；缺失或替换均拒绝，不能只信外部 subject provider。
- 保留历史 exact identity/hash/PIT read，同时新增 current-for-scope closed selector：逐项核对 execution scope/account/plan/order/policy identity/hash，并要求返回 record 等于该 cutoff 的 logical current head；已 supersede 但未过期的旧 authorization 不再可被执行 consumer 复活。
- 新增跨时钟 subject/approval replay、缺失 persisted subject 和 superseded old head 回归；Risk+Broker gate 聚合更新为 `41 passed`，全仓 architecture scan 为 2671 files / 0 violations。持久化 CAS 仍未完成，当前继续不可用于生产签发。

### 2026-08-13：Risk Broker authorization append-only persistence

- 新增 Risk Center 独立私有 UOW/token 与 exact insert claim、subject/authorization 两张 append-only ledger、strict codec 和 repository；不复用 Operator Spec approval 的私有写 authority，Model/QuerySet/bulk/raw/delete/update 旁路均 fail-closed。
- subject 与 authorization 同时保存 canonical payload、identity hash、content hash、冗余 headers 与 ledger header hash；restore 会重建 Domain 并逐项比对，payload/header/FK/clock/authority 任一篡改都按 corruption 失败。
- DB 约束固定单 root、每个 predecessor 单 successor、subject 单 authorization，以及 owner/capability/permission/human-staff/clock；repository append 在写前核对 logical current head，并把 expected predecessor 作为 CAS 语义，陈旧 predecessor 不得形成 fork。
- 新增 `0008_broker_order_risk_authorizations` schema-only/zero-seed migration，不回填或伪造任何历史订单授权；Risk model export 已接入，但无 Admin/API/composition/人工入口。

未完成与验证边界：

- component 测试已覆盖 exact append/PIT/codec、私有 UOW/mutation guard、successor/current head、future/tamper、schema-only 与 stale predecessor，但当前默认及 bundled Python 均缺 Django/pytest-django，未执行测试断言或 migration forward/reverse；不能将其计为通过。
- Black/isort/py_compile/diff-check、standalone mypy（ignore missing Django；codec/repository 0 issues）与全仓 architecture scan（2672 files / 0 violations）通过。PostgreSQL first-winner真实并发、Risk policy/scope production provider、人工审批与 Broker consumer仍未完成，总闸继续关闭。

#### Persistence chain/current-head 复核修正

- 只读验收发现首版 `get_current_head` 先按冗余 account/order header 过滤，坏 successor 的 selector header 被旁路篡改后可能从查询消失并复活旧 head；同时只找“未被引用”不足以证明单根、前驱存在、同链、时钟前向和全记录可达。
- current-head 现先 restore cutoff 前全部 authorization 并验证 payload/header seal，再按 Domain scope identity 分链；强制恰好一 root、每个 predecessor 存在于同链、issued clock 严格递增、无 fork/cycle/disconnected，最后才返回唯一 logical head。
- append 捕获 IntegrityError 后改为用 authorization identity/content/subject 四个唯一锚点恢复，并且只有 restored record 与 exact candidate 完全相等才允许幂等返回；不再按 ID 返回另一 first winner，也不再重新读取漂移 server clock。
- restore 增加 `persisted_at >= recorded_at`，并新增 successor selector header 直改与 stale predecessor 测试。静态验证、standalone mypy 和 architecture（2673 files / 0 violations）通过；Django component 与真实 PostgreSQL 双事务 race 仍未执行，故不能宣称数据库并发已验证。

### 2026-08-13：Portfolio inactive plan approval Application workflow

- 新增 Portfolio Application-owned `TransitionPlanDefinition` 与 inactive subject，精确封存 canonical-v1 plan content hash、账户、decision snapshot、human actor、server clock 和 plan expiry；所有对象固定 `execution_permission=inactive` 与 `must_not_execute=true`。
- register/approve 写命令只接受 subject/plan/receipt 的 ID/version，不接 caller hash、account、actor、clock 或 permission；actor由认证 composition构造注入，repository提供单一 server clock与私有 atomic。
- register 对 trusted plan provider 双读并核 persisted subject first winner；approve 对 persisted subject和绑定 plan各双读，禁止相同 user自批，跨 server clock重试直接返回原 subject/receipt first winner，不重建时钟漂移candidate。
- exact read按 receipt identity/hash/PIT重放 Domain hash与inactive状态；旧 `ValidateTransitionPlanUseCase`、repository approve、plan status/approved_at、Submit hard-gate和Broker均未接线，避免 caller-less legacy approval 被包装成 authoritative receipt。

#### 2026-08-13 subject seal 与两人复核修正

- 只读复核发现首版 receipt 只绑定 plan，没有把 persisted subject 自身封入 hash；现已补入 subject id/version/content hash、requester identity，并在 winner replay 与 exact read 中同时闭合 subject 和 plan selector，阻断同一 plan 下多 subject 互换。
- 两人复核从只比较 `user_id` 修正为 `actor_id` 与 `user_id` 任一相同均拒绝；register/approve winner replay 只允许原 requester/approver，其他 actor 必须走独立 exact read，不能借 approve 命令取回他人的 first winner。
- receipt 显式封存 `plan_status_at_issue=APPROVED`，但 canonical-v1 plan hash 有意不含可变 status，因此该字段只是签发时的 inactive 审计快照，不是内容寻址的 lifecycle approval event，不能用于恢复 submit/Broker 执行。

未完成与验证：

- 本批仍只有 Domain/Application 与 pure fake；Portfolio exact Django provider、独立private-UOW subject/receipt ledger、codec/migration、人工接口或PG first-winner另批提交。
- subject-seal 专属 Domain/Application `19 passed`；standalone strict mypy `0 errors`；architecture scan（2677 files / 0 violations）、Black/py_compile/diff-check通过。receipt保持inactive；缺 owner 的内容寻址 lifecycle approval event，不能满足Broker plan approval ref。

### 2026-08-13：Portfolio inactive approval append-only persistence

- 新增 Portfolio 独立 private UOW/token 与 exact insert claim、subject/receipt 两张 append-only ledger、strict canonical codec、first-winner repository 与 exact identity/hash/PIT reader；Model/QuerySet/bulk/raw/delete/update 旁路均 fail-closed。
- receipt 的 OneToOne 记录命名为 `subject_record`，与业务 `subject_id` 分离；ORM header/ledger seal 冗余核验 subject id/version/content hash、requester、approver、plan selector 与 `plan_status_at_issue`，防止 FK/JSON/header 任一替换。
- exact definition provider 只接受 canonical、stored hash exact、当前 status=APPROVED 且 `approved_at <= as_of < expires_at` 的 plan，并以 authoritative `approved_at` 作为 definition recorded_at；不再把 plan 创建时间洗成审批发生时间。
- migration `0017_transition_plan_inactive_approvals` 仅有两张表、约束与索引，AST 确认无 RunPython/RunSQL，zero-seed；旧 approve/submit、人工 HTTP 与 Broker 未接线。

未完成与验证：

- Django 5.2 最小 app registry/model check 证实 receipt 同时存在 `subject_record` 与业务 subject identity 字段；SQLite schema-editor exact append/codec/PIT 往返 `True / 1 subject / 1 receipt`。两项非 ORM production 文件 standalone strict mypy 通过，architecture 2677 files / 0 violations，Black/compileall/diff-check通过。
- 完整 `manage.py check/makemigrations --check` 被该 Django 5.2 环境缺 Celery 阻断；标准 pytest-django component、migration forward/reverse、PostgreSQL first-winner 并发和人工 actor composition 未验证。status 仍不是 canonical-v1 content hash 的一部分，receipt保持inactive，不能供执行授权。

### 2026-08-13：Risk-owned Broker execution policy Domain contract

- 代码复核确认现有 `AccountRiskPolicyModel`、floor/template/exception 与 `ResolvedRiskPolicy` 均为可变/即时对象，没有 exact version、统一 PIT source snapshot、content hash、activation/validity、supersession 或 execution-eligible authority；禁止用 `updated_at`、audit JSON 或临时 resolved dict hash 冒充 trusted provider。
- 新增 Risk-owned `BrokerOrderExecutionRiskControls` 与 `BrokerOrderExecutionRiskPolicy`：完整绑定 7 项有限 Decimal 风险比例、exact bool、排序唯一 exclusions、账户、source snapshot identity/hash、recorded/activated/valid clock、predecessor 与固定 authority/schema/permission。
- canonical JSON 使用 UTC `Z` 与 Decimal normalized text；任一 source/control/clock/authority 替换均改变 hash，successor必须绑定同账户 exact predecessor并推进 recorded clock。
- 本批只有 Domain contract 和 pure tests，不读现有 mutable policy表、不提供 active provider/ledger/API；zero-seed状态继续让 `RegisterBrokerOrderRiskAuthorizationSubject` 返回 unavailable，Broker四节点总闸不变。

未完成与验证：

- 新 Domain + Risk authorization + Broker inactive contract/hard-gate 聚合 `48 passed`；standalone strict mypy `0 errors`，architecture 2678 files / 0 violations，Black/isort/diff-check通过。
- 待独立实现 source snapshot、ID-only activation、append-only policy ledger/codec/current-head provider与PG并发；生产 source bundle 必须闭合 floor/template/account override/有效global+account exceptions，fallback未持久化时必须阻断。

### 2026-08-13：Broker order approval owner artifact

- 新增 Broker Domain 自有的 immutable approval artifact，精确绑定 canonical `client_order_id` UUID、positive order version、完整 `OrderApprovalSnapshot`、既有 `build_approval_digest`、账户、server-authenticated 批准人 identity/user/role、批准时点和 snapshot expiry。
- snapshot 进入工件前重验 exact enum/tuple/finite Decimal/canonical risk JSON、`estimated_amount == quantity * limit_price`、非空 recommendation lineage 及 aware validity；任一订单事实、source、actor、clock 或 seal 漂移都会改变 content hash 或失败关闭。
- 工件固定 `activation_available=false`、`must_not_execute=true`，不读取 ORM、不接 Application/四节点 consumer，也不把旧 approval digest 冒充 Portfolio、Research、Risk 或最终 Broker execution authorization。

未完成与验证：

- append-only artifact ledger、exact/PIT provider、Broker pre-risk scope、跨 owner composition 和 issuer 尚未实现；create/approve/lease/submitting 总闸保持关闭。
- 专属纯 Domain `21 passed`；standalone strict mypy、Black/isort/py_compile/diff-check通过。标准项目 pytest/mypy 仍受当前环境缺 Playwright 与 mypy Django plugin 阻断，本批没有声明 Django/PostgreSQL/生产验证。

### 2026-08-13：Risk execution policy Application workflow

- 新增只接受 policy/source ID+version 的激活命令；账户、controls、source hashes、validity、actor、server clock与predecessor全部来自可信 source provider、认证 composition与private repository，不接受调用方提交的内容或权限。
- source snapshot 不只封最终 controls，而是按固定顺序精确绑定 floor、template、account override、global exceptions、account exceptions 五类 component identity/version/hash/knowledge clock；snapshot validity 必须等于所有 component 窗口交集，fallback 或缺项不得伪造成完整 source。
- 激活在单一 server cutoff 对 source 首末双读，repository logical account head 决定 predecessor；successor重放 Domain相邻链规则，immutable activation seal另行绑定 human-staff actor与policy hash。相同identity跨时钟只允许原actor取回first winner。
- 提供给 Risk authorization 的 consumer-owned projection 只有在 exact policy identity仍为cutoff下logical current head且active时才返回；已supersede但未过期的旧policy返回None，expired head也不会回退旧版本。

未完成与验证：

- 本批只有Application协议与pure fake；五类source snapshot的Django生产器、append-only policy ledger/codec/repository、composition与真实PG root/successor race尚未实现，不能签发生产Risk authorization。
- Risk policy、Risk authorization、Broker inactive contract与两层hard-gate聚合 `66 passed`；standalone strict mypy、Black/isort/py_compile、architecture（2680 files / 0 violations）与diff-check通过。标准项目pytest/mypy环境缺项仍按未验证记录，Broker总闸继续false。

### 2026-08-13：Broker order approval artifact append-only persistence

- 新增 Broker 独立 private-UOW/exact insert claim、append-only ORM model、strict canonical codec与repository；identity、canonical order+version、identity/content hash任一唯一锚出现不同first winner即冲突，不用 `ignore_conflicts` 或update-on-conflict吞掉分叉。
- canonical payload与owner/type/schema、账户、order version、approval digest、actor identity/user/role、批准/有效/记录时钟、identity/content hash及ledger header seal逐项复核；QuerySet/Model/bulk/raw/update/delete路径均失败关闭。
- exact reader只提供 historical PIT：同时要求 `recorded_at <= as_of` 与 `approved_at <= as_of < valid_until`，不会把artifact非空或未过期解释为current execution authorization。migration `0008_order_approval_artifact`只有CreateModel，禁止RunPython/RunSQL且zero-seed。
- Django 5.2最小schema-editor往返发现并修复 `auto_now_add`数据库墙钟与authoritative repository clock漂移：`persisted_at`现由private repository显式写入并必须exact等于recorded_at；实测 `Django 5.2.10 / 1 row / exact PIT True / must_not_execute True`。

未完成与验证：

- 纯Domain回归 `21 passed`，strict codec roundtrip、Black/isort/compile/diff与architecture（2686 files / 0 violations）通过；完整pytest-django component、migration forward/reverse与PostgreSQL first-winner并发仍未执行。
- 这是Broker owner历史工件账本，不是Risk scope或最终Broker receipt；order-plan/policy/Evidence/benchmark绑定仍缺，create/approve/lease/submitting保持硬暂停。

### 2026-08-13：Risk execution policy append-only persistence

- 新增 Risk Center独立private-UOW/exact insert claim、完整五类source bundle ledger与actor-bound activation ledger；source identity只做first-winner，同内容不同source identity可合法共存，不能用content hash错误合并不同owner记录。
- activation同时封存完整policy与activation(actor seal) canonical payload，以FK和冗余headers闭合source identity/hash、账户、controls、validity；单账户单root、每predecessor单successor，append用repository-derived current head做CAS。
- `get_current_head` 先restore cutoff前全ledger再按Domain account分链，验证单root、同链前驱、clock前向、无fork/cycle/disconnected；identity/current PIT provider拒绝superseded旧policy，expired head不回退 predecessor。
- Application写流程在同一atomic、source首末双读相等后先exact-idempotent append source，再创建/重放activation winner；source或activation append返回替换值都稳定Conflict。migration `0009_broker_order_execution_policies`仅CreateModel，禁止RunPython/RunSQL且zero-seed。
- 两表`persisted_at`由private repository写authoritative transaction clock并exact等于recorded_at；Django 5.2.10最小schema-editor实测 `1 source / 1 activation / current head True`。

未完成与验证：

- Domain/Application `25 passed`；Black/isort/py_compile/diff、makemigrations drift与architecture（2686 files / 0 violations）通过。时钟修复后的完整pytest-django component与migration forward/reverse尚未跑，PostgreSQL root/successor双事务race仍未验证。
- 仍缺从floor/template/account override/global+account exceptions生成可信exact source snapshot的production composition；本migration不seed、不回填，故不会凭现有mutable policy自动授权。Risk authorization和Broker四节点总闸继续关闭。

#### Ledger contract audit修正

- 只读复核实证0008/0009后`makemigrations --check`会提出无意义constraint重建：Broker artifact model的owner/check Q deconstruct顺序与migration不同，Risk 既有authorization model同样偏离0008 state。现将model表达对齐既有migration，并把Broker `persisted_at == recorded_at`同时纳入model与0008 DB check，而非只依赖restore。
- Risk execution policy provider此前把actor-bound `activation.content_hash`错误投影成`policy_content_hash`；现拆为`policy_content_hash=policy.content_hash`与`policy_activation_hash=activation.content_hash`，并让Risk authorization scope、canonical codec/hash全链同时绑定二者，既不丢actor seal也不混淆策略内容身份。
- Risk/Broker hard-gate聚合`53 passed`，Black/isort/py_compile与architecture（2688 files / 0 violations）通过。完整项目migration drift复跑在Django5.2环境加载`account`时因缺`cryptography`阻断，未将该环境问题写成no-drift通过；PG并发和source identity双selector篡改的closed-world检测仍待后续修正。

#### Risk policy source identity closed-world修正

- source first-winner和activation source binding不再先按可篡改的冗余 identity headers筛选；repository先restore完整source ledger并核对canonical payload、identity/header/ledger seals，再按Domain identity选winner。即使数据库里同时改动source id/version与identity seal，坏行也不能从查询集合中隐身后允许原identity再次append。
- component回归新增双selector raw tamper场景，并同步修正policy provider对`policy_content_hash`与`policy_activation_hash`的双seal断言。该修正不改变zero-seed、Risk authorization availability或Broker执行总闸。

### 2026-08-13：Broker pre-Risk inactive scope 合同与 Application workflow

- 新增 Broker-owned、零跨 App import 的 `BrokerPreRiskExecutionScope`，精确封存 Portfolio plan、inactive approval receipt/subject 与 Broker order approval artifact 的 identity、version、content hash、有效期和订单批准时冻结的 Risk policy version；scope 的有效期只能等于三源窗口最小值。
- 该对象明确不是最终 execution authorization：permission 固定 `inactive`，`activation_available=false`、`must_not_execute=true`，并固定保留 Portfolio 执行审批 inactive、Broker order artifact inactive、plan/order binding 未证明、Portfolio/Broker account namespace 未证明、Risk policy identity 未绑定五个 blocker。没有把 Portfolio 字符串账户号转换成 Broker 整数账户号，也没有把历史 inactive receipt 升级为 current execution permission。
- Application 注册命令只接受 scope、plan、receipt、order artifact 的 ID/version；在单一 Broker server cutoff 对三个 owner projection 各首末双读，验证 receipt 精确绑定 plan，并由 repository logical `(broker_account_id, order_artifact_id)` head 派生 predecessor。相同 identity 仅在 first winner 仍为当前本地候选 head 时幂等重放，其他 scope 形成 exact supersession 链。
- 提供 historical exact/PIT reader 与带 plan/order/receipt identity+hash 的本地 current-head reader；这里的 `current` 只表示 Broker pre-Risk candidate ledger 的逻辑 head，不代表 Portfolio approval、Risk authorization 或生产执行 authority 当前有效。

未完成与验证：

- 纯 Domain/Application `36 passed`；standalone strict mypy 两个生产文件 `0 errors`，Black/isort/py_compile/diff-check与architecture（2688 files / 0 violations）通过；当前环境未安装ruff，项目mypy plugin仍缺失。
- 尚无 pre-Risk append-only ORM/codec/repository、Portfolio public composition、Portfolio↔Broker account owner binding或Risk adapter。后续 Risk adapter在本scope固定inactive时必须返回None；最终Broker issuer、Research/benchmark refs、四节点exact current重验和PostgreSQL并发均未完成，总闸继续false。

### 2026-08-13：Broker pre-Risk append-only persistence

- 新增独立private-UOW/exact insert claim、append-only model、strict canonical codec与repository；scope identity/content first-winner、每`(broker_account_id, order_artifact_id)`单root和每predecessor单successor由唯一约束与root claim封闭，migration `0009_pre_risk_execution_scope`仅CreateModel、无RunPython/RunSQL且zero-seed。
- repository所有安全关键读先按cutoff读取并restore完整visible ledger，逐行验证canonical payload、冗余headers、root claim、ledger seal及`persisted_at == recorded_at`，再按Domain account/order或identity/content分组；不再先信任可篡改的数据库selector。
- full-chain current head验证单root、predecessor存在、相邻successor同账户/订单且时钟前进、无fork/cycle/disconnected；链构建不会预先丢弃过期节点，expired successor只会使current返回None，不会回退或复活仍未过期的旧root。
- component覆盖已写入双account/order header篡改、双scope identity/content header篡改、first-winner/CAS、append-only绕行、payload/header/ledger/persistence clock、PIT与expired successor；Django 5.2.10最小schema-editor真实往返为`1 row / inactive / must_not_execute=True`，model/migration deconstruct核对为constraints/indexes/24 fields全部一致。

未完成与验证：

- Black/isort/py_compile/diff-check、standalone mypy（无Django stubs环境仅关闭ORM subclass Any/no-any-return）与architecture delta `0 violations`通过；默认Python无Django，完整pytest-django component未执行，PostgreSQL root/successor并发race未验证。
- Risk active provider不能消费这个固定inactive scope：Risk port只有ID/version，而Broker current reader要求完整closed selector，且新增Risk→Broker import会与既有Broker→Risk形成循环。本阶段不增加永远None的伪adapter；等待未来独立active scope/owner facade。Portfolio账户namespace binding、Research/benchmark、最终issuer与四节点重验继续未完成，总闸false。

### 2026-08-13：Broker/Portfolio 账户命名空间绑定 Domain 合同

- 新增 Broker-owned、零跨 App import 的账户命名空间绑定合同，分别保留 Broker `int` 账户 ID 与 Portfolio `str` 账户 ID；禁止通过 `int()` / `str()` 转换猜测两个 namespace 等价。
- binding 以独立 identity hash 和 content hash 封存 owner、identity/version、两侧 source owner/artifact type/id/version/content hash、human-staff 断言人双身份、签发/记录/有效期和 predecessor；账户身份真源固定归 `account/account_identity_snapshot`，Portfolio 仅消费字符串 namespace，不能用 plan 自签账户归属。任一 source 或 namespace 替换都会改变封印。
- 相邻 successor 必须绑定 exact predecessor、保持同一 Broker account logical subject 并推进 recorded clock。permission 固定 `inactive`，`activation_available=false`、`must_not_execute=true`，并保留两侧 owner provider 与人工 approval 未集成三个 blocker。

未完成与验证：

- 纯 Domain `47 passed`；standalone strict mypy、Black/isort/py_compile 与源码 AST 零跨 App 依赖检查通过。
- 当前只冻结 owner contract；尚无 Application ID-only 双读、append-only ledger、两侧真实 source provider、人工签发入口或 PostgreSQL first-winner。它不能消除 pre-Risk scope 的 namespace blocker，也不授权 Risk/Broker 执行；Plan→Order binding、benchmark、Research active aggregate、最终 issuer 与四节点重验仍待后续独立阶段，总闸继续 false。

### 2026-08-13：Broker Plan→Order inactive binding Domain 合同

- 新增 Broker-owned Plan→Order content-addressed seal，精确绑定 Portfolio canonical-v1 plan identity/version/hash、inactive approval receipt/subject seal、order ordinal 与该 ordinal 的 canonical-v1 单行 JSON bytes/hash，以及 Broker order approval artifact identity/content/approval digest/version。
- 绑定固定校验 Portfolio plan owner/type、receipt owner/capability 与 Broker artifact owner/type；三份 source expiry 全部进入 content hash，binding 的 `valid_until` 必须等于三者最小值，不能由 caller 延长或缩短。
- canonical-v1 单行继续使用历史 `json.dumps(..., sort_keys=True, separators=(",", ":"))` 字节语义，包括默认 ASCII escaping；这不会修改既有 plan-v1 hash，也不以资产、方向、数量近似推断映射。
- successor 必须绑定 exact predecessor，并保持 plan id/version、order ordinal、Broker order artifact id 和 Broker account logical subject。permission 固定 `inactive`，`activation_available=false`、`must_not_execute=true`，仍保留 execution inactive 与账户 namespace 未验证 blocker。

未完成与验证：

- 纯 Domain `59 passed`；standalone strict mypy、Black/isort/py_compile与AST零跨 App import检查通过。
- 当前仅冻结合同；尚无 owner provider、ID-only双读Application、append-only ledger或真实plan-order签发记录。它不能解除现有pre-Risk blocker；账户owner workflow、benchmark、Research active aggregate、最终issuer与四节点重验继续待办，总闸false。

### 2026-08-13：Broker/Account namespace binding Application workflow

- 增加 Broker consumer-owned 两侧 exact-current source DTO/Protocol；Broker source 固定为 `broker_execution/broker_account_identity_snapshot`，Portfolio 字符串 namespace 的账户身份 source 固定归 `account/account_identity_snapshot`。写命令只接受 binding 与两侧 source 的 ID/version，不接受 account、hash、owner、状态、permission 或时钟。
- register 在单一 Broker server cutoff 对两侧 source 首末双读，要求 exact type/identity/hash、aware validity、同一个正数 `owner_user_id`、`account_type=real` 且两侧 active；owner/account 状态由 source 提供，caller 不能升级。
- Application 使用 server-auth human-staff actor、repository first-winner 与 predecessor CAS；相同 identity 只允许原 actor 跨时钟幂等，current inactive read 闭合两侧 owner/type/id/version/hash、namespace/account、owner user、real/active 状态和 binding hash。
- Domain binding 同步封存 `owner_user_id`、固定 real account 与 source active 标志并纳入 content hash；successor 不得更换 Broker account 或 owner。

未完成与验证：

- Domain+Application 纯测试 `74 passed`；standalone strict mypy 两个生产文件、Black/isort/py_compile/diff-check通过。
- 现有 BrokerAccountBinding 和 unified account 仍是 mutable row，尚无上述两个 immutable source ledger/provider；因此真实 composition 不能签发 binding。本阶段只有协议与pure fake，仍固定inactive，后续须先补Account/Broker owner source、append-only binding ledger、人工入口和PostgreSQL并发，pre-Risk blocker与总闸不变。

### 2026-08-13：Broker/Account namespace binding append-only ledger

- 新增 binding strict codec、私有UOW/exact insert claim与append-only ORM；identity、root和predecessor first-winner及logical-head CAS封闭同一Broker账户链，精确幂等以完整Domain对象为准。
- repository先closed-world恢复全部记录并复核canonical payload、两侧source/header、actor、identity/content/ledger/root/link/persisted clock seals，再做exact/PIT/current selector匹配；orphan/fork/cross-account/clock倒置或双selector篡改均fail closed，最终expired successor不回退旧binding。
- `0011_portfolio_broker_account_binding`依赖0010，仅schema/zero-seed，无RunPython/RunSQL；permission仍固定inactive，未接真实Account/Broker source composition、API或执行闸。

未完成与验证：

- Domain/Application回归 `74 passed`；py_compile、Black/isort/diff-check、codec strict mypy与architecture `2723 files / 0 violations`通过。root用Django 5.2.10最小schema-editor补验zero-seed、append与exact round-trip通过。
- 当前Django5.2环境无pytest，完整component与migration drift未取得最终结果；PostgreSQL并发CAS未验证。真实facade/raw provider/key service/composition/actor仍缺，namespace/pre-Risk blocker与总闸不变。

### 2026-08-13：Portfolio policy benchmark snapshot Domain 合同

- 新增 Portfolio-owned、零跨 App import 的 policy benchmark snapshot candidate；封存 Account identity、Portfolio planning-policy activation、Portfolio benchmark definition 三个 exact source ref（owner/type/id/version/hash/recorded/validity），账户 namespace/字符串 ID、owner user、base currency、live inception/observed/recorded clock 与 predecessor。
- benchmark components 使用 exact finite `Decimal`、唯一代码与从 0 连续 ordinal；拒绝 float、bool、NaN/Infinity、负零、重复/乱序和权重不守恒，不做自动归一、四舍五入或运行时配置洗白。本 v1 固定 `cash_weight=0`，component 权重必须精确合计 1。
- snapshot `valid_until` 必须等于三个 owner source 的最小有效期，且只允许 `inception <= observed <= recorded < valid_until`；任一 source 在 recorded clock 尚不可知都会阻断。identity/content hash与相邻same-account successor规则已固定。
- 当前 planning policy active row、simulated-trading FloatField benchmark配置和临时行情都不是这些owner source；不能现场hash后冒充正式policy benchmark或每日valuation。permission固定inactive，四个blocker、`activation_available=false`与`must_not_execute=true`不可升级。

未完成与验证：

- 纯Domain `27 passed`；standalone strict mypy、Black/isort与AST零跨App/framework import检查通过。
- 尚缺Account identity、planning-policy activation和benchmark-definition owner合同/ledger/provider，也没有daily benchmark valuation、审批、Application/ORM或Broker issuer接线；本合同不能授予执行权限，总闸继续false。

### 2026-08-13：Portfolio policy benchmark definition Domain 合同

- 新增完整benchmark methodology definition，而不是把现有`code + float weight`列表改名：冻结ordered constituent code、price identifier、currency与exact Decimal weight（总和严格为1），base currency、valuation timezone/cutoff、evaluation window、price/FX最大陈旧度及missing price/FX=`fail_closed`。
- 强制五类exact owner methodology ref全部存在并按固定顺序封存：trading calendar、price fixing、FX fixing、corporate action、cost/tax；每个ref绑定owner/type/id/version/hash/recorded/validity。definition记录时全部source必须已knowable，有效期严格取五源最小值。
- identity/content hash覆盖所有组件、方法ref、窗口/陈旧度/缺失策略与时钟。合同固定definition-only、三项blocker、`activation_available=false`、`must_not_execute=true`，刻意不包含status/active/approved字段。

未完成与验证：

- benchmark definition + inactive snapshot组合 `34 passed`；standalone strict mypy、Black/isort/py_compile/diff-check和零跨App/framework import通过。
- 五类methodology目前只有consumer ref合同，尚无各owner ledger/exact provider；benchmark definition activation、daily valuation与approval也未完成。不得把现有R8 calendar、mutable component rows或临时行情直接投影成这些source。

### 2026-08-13：Portfolio benchmark trading-calendar methodology Domain 合同

- 新增Portfolio owner的benchmark valuation calendar methodology，而非复用R8 monitoring calendar或Data Center原始市场日历事实。合同冻结methodology identity/version、market calendar code、IANA timezone、coverage与逐日完整membership。
- 日期必须逐日连续、ordinal从0连续；valuation day必须有local open/close/cutoff且`open < close <= cutoff`，non-valuation day三项必须全空。标准库`zoneinfo`校验DST：nonexistent local time拒绝，ambiguous time必须显式fold=1，普通时间禁止非规范fold。
- recorded/valid clock要求发布早于coverage且有效期覆盖完整日历；identity/content hash封存全部day membership与cutoff。permission固定`methodology_definition_only`、`activation_available=false`、`must_not_execute=true`，不包含status/current/active。

未完成与验证：

- 纯Domain `8 passed`；strict mypy、Black/isort/compileall/diff-check与architecture `2728 files / 0 violations`通过；当前环境无ruff。
- 尚无calendar methodology ledger/两人activation/current provider；price/FX fixing、corporate-action、cost/tax其余四类owner methodology也未建立。五类均有exact-current activation前不得激活benchmark definition或生产daily valuation，总闸不变。

### 2026-08-13：Portfolio benchmark trading-calendar methodology ledger

- 新增strict codec、私有UOW/exact insert claim与append-onlyORM；identity/content first-winner仅允许精确幂等，save/update/delete/bulk/raw写绕过全部阻断。
- repository在selector匹配前closed-world恢复全表，复核完整逐日membership、DST fold、authority/header、identity/content/ledger与recorded/valid/persisted clock seals，再提供historical exact/PIT。Domain没有successor/current/activation，本账本也不自行发明这些语义。
- `0021_policy_benchmark_trading_calendar`仅CreateModel，依赖0020，zero-seed且无RunPython/RunSQL；不回填R8 calendar或Data Center市场事实。

未完成与验证：

- Django5.2.10 SQLite隔离component `7 passed`，Domain回归 `8 passed`；architecture `2734 files / 0 violations`，Black/isort/compileall/diff-check通过。mypy regression=0但环境缺mypy_django_plugin，PG并发未验证。
- 两人activation/current provider未完成；price/FX fixing、corporate-action、cost/tax其余四类methodology仍缺。benchmark definition/daily valuation不得提前active，总闸不变。

### 2026-08-13：Portfolio benchmark price-fixing methodology Domain 合同

- 新增Portfolio owner的price-fixing methodology，固定price field为`close/nav/settlement`显式枚举、adjustment basis v1仅`unadjusted`；封存price identifier namespace、venue、IANA timezone/local cutoff与有序exact source refs。
- source priority ordinal必须连续且每个source owner/type/id/version/hash/recorded/validity精确；`source_failure_policy=block`、`automatic_fallback=false`、positive stale threshold和`missing_price_policy=fail_closed`固定，禁止把非空旧价或自动fallback洗成成功。
- IANA/DST local cutoff、source recorded/min-validity与methodology recorded/validity进入canonical identity/content hash；permission固定definition-only、activation false、must-not-execute，不含status/current。

未完成与验证：

- 纯Domain `10 passed`；strict mypy、Black/isort/compileall/diff-check与architecture 0 violations通过，当前环境无ruff。
- price-fixing ledger/两人activation/current provider未完成；FX fixing、corporate-action、cost/tax三类methodology仍缺。benchmark definition和daily valuation不得提前active，总闸不变。

### 2026-08-13：Portfolio benchmark price-fixing methodology ledger

- 新增strict codec、私有UOW/exact insert claim与append-onlyORM；identity/content first-winner仅允许精确幂等，update/delete/bulk/raw写绕过全部阻断。
- repository在selector匹配前closed-world恢复全表，复核source refs、IANA/DST cutoff、authority/header、identity/content/ledger/persisted clock seals，再提供historical exact/PIT；Domain没有successor/current/activation，本账本不自行发明。
- `0022_policy_benchmark_price_fixing`仅CreateModel，依赖0021，zero-seed且无RunPython/RunSQL；不回填行情provider、mutable config或临时price facts。

未完成与验证：

- Django5.2.10 SQLite隔离component `8 passed`；architecture 0 violations，Black/isort/compileall/diff-check与codec strict mypy通过。项目mypy regression=0但环境缺plugin，PostgreSQL并发未验证。
- 两人activation/current provider未完成；FX fixing、corporate-action、cost/tax三类methodology仍缺，benchmark definition/daily valuation不得提前active。

### 2026-08-13：Portfolio benchmark FX-fixing methodology Domain 合同

- 新增Portfolio owner的FX-fixing methodology，精确封存base/quote currency、currency pair、`quote_per_base / base_per_quote`报价方向与显式inverse授权；v1 triangulation固定prohibited且不得携带pivot currency。
- IANA timezone/local cutoff逐日DST校验；有序唯一exact source refs、positive stale threshold、`source_failure=block`与`missing_fx=fail_closed`固定，source最早有效期和methodology clock进入canonical identity/content hash。
- permission固定definition-only/inactive、activation false、must-not-execute，不包含status/current；禁止自动倒数、自动三角换汇或旧非空FX洗白。

未完成与验证：

- 纯Domain `8 passed`；strict mypy、Black/isort/compile/diff-check与architecture 0 violations通过。
- FX ledger/两人activation/current provider未完成；corporate-action与cost/tax两类methodology仍缺。五类exact-current activation闭合前benchmark definition/daily valuation不得active。

### 2026-08-13：Portfolio benchmark FX-fixing methodology ledger

- 新增 strict codec、私有 UOW/exact insert claim 与 append-only ORM；methodology identity、identity/content hash 及 content first-winner只允许精确幂等，save/update/delete/bulk/raw写绕过均 fail closed。
- repository 在 selector 匹配前 closed-world 恢复全部 row，复核完整 currency pair/方向、ordered source refs、IANA/DST cutoff、authority/header、source/identity/content/ledger seals与recorded/valid/persisted clock，再提供 historical exact/PIT；Domain没有successor/current/activation，本账本不扩张语义。
- `0023_policy_benchmark_fx_fixing`只创建空表并依赖`0022`，无RunPython/RunSQL，不回填mutable FX配置、临时汇率或历史行情。

未完成与验证：

- Django 5.2.16 SQLite隔离component `7 passed`，Domain回归 `8 passed`；migration/runtime state组件比对、ruff、Black/isort、architecture（2754 files / 0 violations）与diff-check通过。
- 本阶段首次 app-wide migration 检查暴露的既有transition approval约束/时钟问题已在下一独立阶段修复；项目mypy plugin环境缺`mypy_django_plugin`，PostgreSQL并发first-winner未验证。两人activation/current provider、corporate-action与cost/tax两类methodology仍缺，benchmark不得提前active。

### 2026-08-13：Portfolio benchmark corporate-action methodology Domain 合同

- 新增Portfolio owner的corporate-action methodology definition，固定闭合`cash_dividend / stock_dividend / split / reverse_split / rights_issue`五类v1事件矩阵；定义本身不承载任何单次公司行动事实，也不发布current或activation。
- 现金分红仅在除权时确认一次应收与内部收益，支付日只结算应收、不二次计收益；送股在除权时一次确认应收股份与价格调整，支付日不二次调整；拆股/并股只调整数量和参考价且不制造收益。配股缺exact条款和投资者选择证据时固定阻断，不能推断参与或放弃。
- 方法学只接受`unadjusted`价格输入并固定`exact_event_once`；duplicate/pre-adjusted input、未知事件、缺失行动、source failure与非交易日全部fail closed。有序exact owner refs、issuer-market本地业务日、IANA timezone/cutoff逐日DST检查及source最早有效期进入canonical identity/content hash。
- permission固定`methodology_definition_only`、`activation_available=false`、`must_not_execute=true`；有序source列表不自动授予fallback，也不能把mutable event payload投影成正式事实。

未完成与验证：

- 纯Domain `9 passed`；standalone strict mypy、Black/isort、py_compile/diff-check与architecture（2758 files / 0 violations）通过。
- corporate-action ledger、两人activation/current provider和cost/tax methodology仍未完成；单次公司行动事实的owner ledger/provider也不在本阶段。五类exact-current activation闭合前benchmark definition/daily valuation不得active，总闸不变。

### 2026-08-13：Portfolio benchmark corporate-action methodology ledger

- 新增 strict codec、私有UOW/exact insert claim与append-only ORM；methodology identity、identity/content hash和content first-winner只允许精确幂等，save/update/delete/bulk/raw写绕过全部拒绝。
- repository在selector匹配前closed-world恢复全表，逐行复核五类closed event matrix、有序source refs、IANA/DST cutoff、防重复/unknown/missing策略、authority/header/identity/content/ledger seals及`persisted_at == recorded_at`，之后才提供historical exact/PIT。
- Domain没有successor/current/activation，repository也不增加这些接口；`0025_policy_benchmark_corporate_action`只创建一张空表并依赖`0024`，无RunPython/RunSQL，不回填mutable event payload、历史公司行动或现有行情。

未完成与验证：

- Django 5.2.16 SQLite component `9 passed`；Portfolio `makemigrations --check --dry-run`为`No changes detected`，ruff、Black/isort、architecture（2762 files / 0 violations）与diff-check通过。
- PostgreSQL first-winner race、完整项目回归和mypy plugin未验证；两人activation/current provider及单次公司行动owner fact ledger/provider仍缺。账本只保存definition，不使benchmark或执行链active。

### 2026-08-13：Portfolio benchmark cost/tax methodology Domain 合同

- 新增Portfolio owner的cost/tax methodology definition；不内嵌任何司法辖区税率或费用默认值，而是要求fee与tax exact owner definition逐项一一绑定并封存asset scope、jurisdiction、买卖方向、计费基数、确认时点、币种、rate/fixed/min/max形态、精度、rounding increment与mode。
- 所有rate/amount使用exact finite Decimal canonical text，拒绝float/bool、NaN/Infinity、负值与负零；显式owner rule可以发布零值，但缺source、未知asset/fee/tax、缺FX或source failure绝不静默转零、估算或自动fallback。
- 现金分红只允许在gross entitlement确认一次，支付日固定只结算、不二次收费；其他公司行动固定`exact_event_once`，already-net input和重复coverage均阻断。业务日直接复用exact benchmark trading-calendar date，币种转换只接受exact benchmark FX fixing，避免另造本地时钟或汇率语义。
- 每条rule必须与同ordinal exact source的kind/code/asset scope/jurisdiction完全一致；有序source最早有效期进入canonical identity/content hash。permission固定definition-only、activation false、must-not-execute。

未完成与验证：

- 纯Domain `46 passed`；standalone strict mypy、Black/isort与diff-check通过；相邻architecture扫描为2762 files / 0 violations。
- cost/tax ledger、两人activation/current provider和真实fee/tax owner definition producers未完成；本阶段不背书任何测试fixture费率，也不激活benchmark definition/daily valuation，总闸不变。

### 2026-08-13：Portfolio benchmark cost/tax methodology ledger

- 新增 strict codec、私有UOW/exact insert claim与append-only ORM；methodology identity、identity/content hash与content first-winner只允许精确幂等，save/update/delete/bulk/raw写绕过全部拒绝。
- repository在selector前closed-world恢复全表，复核fee/tax source与rule一一对应、Decimal canonical shape、scope/jurisdiction/event/side/basis/timing/currency/precision/rounding、fail-closed与防重复策略，以及authority/header/source/rule/identity/content/ledger/clock seals，再提供historical exact/PIT。
- fee/tax source/rule计数守恒同时由DB CHECK约束；`persisted_at == authoritative recorded_at`由DB和restore双重校验。`0026_policy_benchmark_cost_tax`只创建空表并依赖`0025`，无RunPython/RunSQL，不回填测试fixture费率、mutable配置或历史交易费用。
- Domain没有successor/current/activation，repository也不新增这些接口；该账本只封存定义，不让显式零费率或任何规则获得执行authority。

未完成与验证：

- Django 5.2.16 SQLite component `12 passed`；Portfolio `makemigrations --check --dry-run`为`No changes detected`，ruff、Black/isort、architecture（2765 files / 0 violations）与diff-check通过。
- PostgreSQL first-winner race、完整项目回归和mypy plugin未验证；真实fee/tax definition producers及统一五源两人activation/current provider仍缺，benchmark definition/daily valuation和执行总闸保持inactive。

### 2026-08-13：Portfolio benchmark methodology bundle activation Domain 合同

- 新增统一五源bundle activation，而非为calendar/price/FX/corporate-action/cost-tax建立五条可独立切换的current head；bundle按固定顺序封存benchmark definition原有五个exact methodology refs及canonical bundle hash，避免切换期间出现半新半旧组合。
- subject精确绑定benchmark definition ID/version/identity hash/content hash/recorded/validity和完整五源bundle；requester必须server-authenticated human staff。activation由第二名server human staff签发，并按actor ID与user ID双重禁止自批。
- root不得声明predecessor；successor保持同一definition ID logical benchmark，可替换definition version/content和五源refs，但必须精确绑定前一activation content hash，request/issue时钟严格前进。validity严格等于definition与五源最早有效期。
- activation固定Portfolio owner/capability/schema、permission=`benchmark_configuration_only`；只声明`activates_configuration_bundle=true`，同时固定`daily_valuation_authority=false`、`broker_execution_authority=false`与`must_not_execute=true`。原`PolicyBenchmarkMethodologyRef` schema不改，activation不冒充methodology ref或改写历史definition hash。

未完成与验证：

- 纯Domain `11 passed`；standalone strict mypy、Black/isort、architecture（2766 files / 0 violations）与diff-check通过。
- 尚无ID-only Application双读、subject/activation ledger、exact-current provider、真实staff composition或daily valuation；统一bundle合同本身不解除benchmark definition blocker或执行总闸。

### 2026-08-13：Portfolio benchmark methodology bundle activation Application workflow

- 新增ID-only subject注册、第二人审批、historical exact read与closed-current read；写命令不接收hash、methodology payload、actor、permission、时钟或predecessor，全部由owner provider、server actor与repository authoritative clock提供。
- 注册与审批在单一cutoff内对benchmark definition及固定五源methodology graph首末双读；subject和activation first-winner均绑定原actor，logical head必须属于同一definition，predecessor只由repository派生并由append CAS复核。
- 审批在Application边界稳定拒绝同actor ID或同user ID自批；current read同时要求historical exact activation、logical current head和五源exact-current graph一致。来源消失返回不可用，identity/content替换按corruption fail closed。
- workflow继续固定`benchmark_configuration_only`、`daily_valuation_authority=false`、`broker_execution_authority=false`和`must_not_execute=true`；不修改原methodology ref schema，也不把configuration activation解释为daily valuation或执行授权。


- Domain/Application纯测试 `20 passed`；standalone strict mypy、Black/isort、architecture与diff-check通过。
- 当前仅Protocol与pure fake；subject/activation append-only ledger、五类真实owner current readers、staff composition、daily valuation snapshot与PostgreSQL first-winner尚未完成，benchmark和Broker总闸保持inactive。

### 2026-08-13：Portfolio benchmark methodology bundle activation append-only ledger

- 新增subject/activation双账本、strict codec和私有UOW/exact insert claim；subject与activation identity均first-winner，每definition单root、每predecessor单successor，append以logical-head CAS拒绝fork、orphan和cross-definition替换。
- repository在任何identity/PIT/current selector前closed-world恢复两表，逐行复核完整definition与固定五源bundle、requester/approver、FK subject、canonical payload、identity/content/header/ledger seals及`persisted_at == recorded_at`。双selector或source/header篡改不能让坏行隐身。
- direct save/raw、QuerySet update/delete、bulk create/update等写绕过全部阻断；historical exact与logical-current读取分离，最终head过期不回退旧activation。`0027_policy_benchmark_methodology_activation`只创建两张空表，无RunPython/RunSQL/backfill。
- 账本继续封存`benchmark_configuration_only + daily_valuation_authority=false + broker_execution_authority=false + must_not_execute=true`，不接真实owner readers、staff composition、daily valuation或Broker gate。


- Django 5.2隔离SQLite component `13 passed`；Portfolio `makemigrations --check --dry-run`为`No changes detected`；增量mypy `0 regressions`，ruff、Black/isort、architecture（2772 files / 0 violations）与diff-check通过。
- 完整项目迁移测试曾在建库阶段超时，改用本批两表schema-editor隔离验证；PostgreSQL双事务root/predecessor race、真实五源owner current providers与生产staff composition仍未验证，总闸保持inactive。

### 2026-08-13：Portfolio inactive approval authoritative persistence clock 修复

- 修复既有 transition-plan inactive approval subject/receipt 使用 ORM wall-clock `auto_now_add` 写 `persisted_at`、但restore又拿它与注入的 authoritative `recorded_at`比较而导致合法新记录自判腐败的问题；repository现在显式写入 `persisted_at == recorded_at`，restore要求精确等值。
- runtime model与`0017`既有constraint deconstruction顺序对齐；新增`0024_align_transition_approval_persistence_clock`仅把两列改为显式DateTimeField并增加两项数据库等值约束，不回填、不生成业务记录。

未完成与验证：

- Django 5.2.16 SQLite隔离 persistence `5 passed`；Portfolio `makemigrations --check --dry-run`恢复`No changes detected`，ruff、Black/isort与diff-check通过。
- PostgreSQL migration/race及全项目回归未验证；本修复不改变inactive/must-not-execute，不连接旧审批入口或Broker执行闸。



### 2026-08-13：Portfolio policy benchmark definition append-only ledger

- 新增 definition strict codec、私有 UOW/exact insert claim 和 append-only ORM 账本；identity/content first-winner 只允许精确幂等，save/update/delete/bulk/raw 写绕过全部拒绝。
- repository 在按 identity/content selector 匹配前先 closed-world 恢复全表，逐行复核 canonical payload、Decimal 文本、ordered constituents/methodology refs、分段 hash、authority/header/identity/content/ledger seals，以及 recorded/valid/persisted clock；双 selector header 篡改不能让坏行隐身。
- 只发布 historical exact/PIT 读取；definition 仍固定 `definition_only + must_not_execute`，本阶段没有自行发明 current/activation facade。`0020_policy_benchmark_definition` 仅 `CreateModel`、zero-seed，无 `RunPython/RunSQL`，不背书现有 Float 配置。

未完成与验证：

- Django 5.2.10 + SQLite 隔离 component `11 passed`，Domain 回归 `7 passed`；migration/runtime model state 精确一致，architecture `2723 files / 0 violations`，Black/isort/compileall/diff-check 与 codec strict mypy 通过。
- PostgreSQL 并发 first-winner、完整项目 `makemigrations --check` 和全目标 mypy plugin/ruff 未验证；五类 methodology owner provider、definition activation、daily valuation、审批与 Broker issuer 仍未完成，总闸不变。

### 2026-08-13：Broker Plan→Order binding Application workflow

- 新增 Broker consumer-owned 的 exact Portfolio plan-order row、inactive receipt与Broker order artifact DTO/Protocol；写命令只接受 binding、plan/version/ordinal、receipt和artifact的ID/version，不接受hash、账户、row、时钟、permission或predecessor。
- register 在单一Broker server cutoff对三源首末双读，逐项复核固定owner/type/schema、plan/receipt/account闭合、canonical-v1 ordinal row bytes/hash、artifact identity/content/digest与inactive markers；Portfolio字符串账户和Broker整数账户分别保留，不做转换或近似匹配。
- predecessor只能由repository同一plan id/version/ordinal/order artifact logical head派生；first-winner与append返回必须exact，历史exact/PIT和closed-current读会闭合plan/receipt/subject/row/artifact全部selector。当前账户namespace未证明，因此Domain blocker继续保留。

未完成与验证：

- Domain+Application `90 passed`；standalone strict mypy、Black/isort/compileall与Application零Portfolio/Infrastructure import检查通过。
- 三个owner public reader仍未实现：Portfolio plan provider尚未公开Application facade且需owner内派生ordinal row，receipt/artifact现有read均为hash-heavy或Infrastructure私有并丢recorded clock。当前只有协议+pure fake，没有真实composition、binding ledger或签发记录，总闸不变。

### 2026-08-13：Broker Plan→Order binding append-only ledger

- 新增strict codec、私有UOW/exact insert claim与append-only ORM；logical subject固定为`plan id/version + order ordinal + order artifact id`，每subject单root、每predecessor单successor，append使用logical-head CAS并仅允许完整Domain对象精确幂等。
- 账本同时封存canonical-v1原始order-row JSON字节、row content hash与canonical byte hash；repository closed-world恢复全部记录后复核三方source、raw bytes/header、identity/content/root/link/ledger/persisted clock seals，再做exact/PIT/current selector匹配。orphan/fork/cross-subject/clock倒置、双selector篡改与row字节漂移全部fail closed，expired successor不回退旧binding。
- `0012_plan_order_binding`依赖0011，仅schema/zero-seed，无RunPython/RunSQL；仍固定inactive、保留namespace blocker，不接owner adapters/composition/API或执行闸。

未完成与验证：

- Domain/Application回归 `90 passed`；py_compile、Black/isort/diff-check、codec strict mypy与architecture `2728 files / 0 violations`通过。root用Django5.2.10最小schema-editor补验zero-seed、append与exact round-trip通过。
- Django5.2环境无pytest，完整component/migration drift和PostgreSQL并发CAS未验证；三个owner public reader/composition/真实签发仍缺，pre-Risk与执行总闸不变。

### 2026-08-13：Portfolio exact-active transition plan order owner reader

- 新增Portfolio Application owner reader，ID-only query仅含plan ID/version、order ordinal与调用方cutoff；provider Protocol由owner返回exact approved definition，reader不自行调用`now()`，不接受caller hash/account/row/permission。
- Portfolio owner从canonical-v1 plan payload中投影指定ordinal的严格canonical JSON与SHA-256，并发布plan identity/content/account、recorded/valid clock及固定`portfolio/transition_plan_definition` authority；ordinal越界、未批准/未记录/已过期、type或selector替换均fail closed。
- 本reader定义“指定immutable plan identity/version在cutoff已记录且未过期”，不声称logical latest/current head；无Infrastructure/Broker/composition/API依赖，可供Plan→Order与pre-Risk后续薄adapter复用。

未完成与验证：

- 新增及相邻纯测试 `29 passed`；Black/isort、standalone strict mypy、py_compile/diff-check与Application架构依赖测试通过，当前解释器无ruff。
- owner Infrastructure factory/公共composition尚未接线；Portfolio inactive receipt与Broker order artifact仍缺ID-only owner reader，Plan→Order真实三源双读与签发尚不可用，总闸不变。

### 2026-08-13：Portfolio inactive approval receipt ID-only owner reader

- 新增Portfolio Application ID-only receipt query，只接受receipt ID/version与PIT cutoff；owner repository提供identity winner，caller不提交hash、subject/plan/account、permission或时钟，既有hash-heavy exact facade继续只作历史审计。
- reader重验exact Domain类型、receipt/subject/plan/account/decision snapshot全部sealed anchors与content hash；`recorded_at`严格取封存`issued_at`，执行`recorded_at <= as_of < valid_until`，固定owner/capability/schema/approved state、inactive blocker、`execution_permission=inactive`和`must_not_execute=true`。
- 空content hash或type/identity替换不能依赖Domain自动修复，统一fail closed；不提供logical current/head，只表达指定immutable receipt在cutoff已记录且未过期。

未完成与验证：

- 新增及相邻纯测试 `29 passed`；strict mypy、Black/isort、py_compile、AST架构与diff-check通过，当前解释器无ruff。
- owner Infrastructure factory/composition尚未接线；Plan→Order三源仅剩Broker artifact owner reader需接真实repository，真实签发与执行总闸仍关闭。

### 2026-08-13：Broker order approval artifact ID-only owner reader

- 新增Broker Application ID-only artifact query，仅接受artifact ID/version与PIT cutoff；identity-winner repository返回artifact及独立sealed `recorded_at`，caller不提交hash/account/permission/clock，旧hash-heavy历史reader保持不变。
- DTO封存identity/content hash、account/order version、approval digest、risk policy version、approved/recorded/valid clocks与固定Broker owner/type/schema、approval-evidence-only/inactive markers。严格`approved_at <= recorded_at < valid_until`和`recorded_at <= as_of < valid_until`，批准后但落库前不可见。
- repository type/identity替换fail closed；reader无Infrastructure/composition/ORM依赖，可由Plan→Order和pre-Risk薄adapter复用。

未完成与验证：

- 纯测试 `20 passed`；strict mypy、ruff、Black/isort、py_compile、AST架构和diff-check通过。
- identity-winner Infrastructure实现及owner factory/composition尚未接线；三源owner reader合同虽已齐，但真实同cutoff双读/签发未完成，总闸不变。

### 2026-08-13：Plan→Order Portfolio owner reader adapters/composition

- 新增Portfolio owner adapters：plan reader复用`DjangoExactTransitionPlanDefinitionProvider`并原样传递exact identity/version/PIT cutoff；receipt adapter只暴露identity winner，不暴露append、writer或hash-heavy historical read。
- 公共runtime只包含两个Application reader facade；composition模块顶层不导入Infrastructure，仅在显式Django builder内延迟装配并原样传递database alias。注入factory缺失或返回None时fail closed，不把exact historical命名为current。
- 该runtime可供Plan→Order/pre-Risk薄adapter复用，仍只表达exact immutable source在cutoff已记录且未过期，不做跨App签发或执行授权。

未完成与验证：

- 纯factory与既有reader测试 `25 passed`；strict mypy、Black/isort、py_compile/diff-check及architecture delta 0 violations通过。
- Django5.2 ORM component已编写但当前系统Python无Django/pytest-django，未执行；Broker artifact owner runtime与跨App fail-closed registry尚未接入同一composition，真实三源签发与总闸不变。

### 2026-08-13：Plan→Order Broker artifact owner adapter/composition

- 新增Broker identity-winner repository adapter，先全量restore sealed artifact model再按ID/version匹配；PIT严格使用权威row `recorded_at <= as_of < artifact.valid_until`，保留artifact原始`approved_at`，不调用旧hash-heavy `get_exact`。
- 双selector SQL篡改仍会在closed-world restore/header seal处失败；naive/future cutoff fail closed。app-root factory只暴露read-only owner reader graph，不暴露append/atomic/get_exact写面。

未完成与验证：

- Application+composition纯测试 `22 passed`，Django5.2 SQLite隔离component `4 passed`；ruff、strict mypy、Black/isort、py_compile/diff-check通过。
- 全仓component启动约54秒无输出后终止；跨App fail-closed registry/Plan→Order三源composition尚未实现，执行总闸不变。

### 2026-08-13：Portfolio planning policy definition Domain 合同

- 将 planning policy 的不可变定义语义从 legacy ORM `status` selector 中分离：新 Portfolio-owned definition 只封存 policy ID/version、positive buy lot size，以及 fee、slippage、minimum rebalance、max asset weight、max volume participation 五个 exact finite Decimal。
- Decimal 使用无 exponent 的canonical plain text，拒绝float/bool、NaN/Infinity、负零与越界；max weight/participation限制在 `(0,1]`，其他三项允许exact zero但不允许负数。recorded/validity与identity/content hash全部进入合同。
- definition 固定 `definition_only` 与 `must_not_execute=true`，刻意不包含 `status/current/activation/supersession`；旧 `PortfolioPlanningPolicyModel.status=active` 可被Admin/QuerySet改变，只能视为legacy runtime selector，不能投影成正式activation。

未完成与验证：

- 纯Domain `75 passed`；standalone strict mypy、Black/isort/compileall与零跨App/framework import检查通过。
- Benchmark definition需另行覆盖日历、FX/价格fixing、公司行动、缺价/陈旧度、费用税费与评估窗口，不能用现有component+weight缩水冒充。

### 2026-08-13：Portfolio planning policy definition append-only ledger

- 新增strict canonical codec、独立Portfolio ORM model、私有UOW/exact insert claim和first-winner repository；直接save/save_base(raw)、QuerySet update/bulk update、bulk create、instance/query delete全部阻断。
- 模型冗余封存authority/schema/permission、policy identity、全部lot/Decimal定义、recorded/valid clocks、canonical payload、identity/content hash与ledger header seal；`persisted_at`必须aware且exact等于server `recorded_at`。
- append和exact/PIT读都先closed-world恢复整个ledger，再按Domain identity/content selector匹配；同时篡改policy tuple、identity hash和content hash不会让坏行隐身或允许二次插入。first-winner只有exact candidate可幂等返回。
- `0018_planning_policy_definition`只创建空表，无RunPython/RunSQL/backfill；它不读取或升级legacy mutable policy，也不提供current/activation语义。

未完成与验证：

- Domain纯测试 `75 passed`；Django 5.2.10 SQLite隔离schema-editor zero-seed→append→exact PIT→drop往返通过；agent隔离组件 `13 passed`，migration/runtime state逐字段、索引、约束一致；Black/isort/compileall/diff-check、codec strict mypy与架构扫描 `2706 files / 0 violations`通过。
- 完整`manage.py makemigrations --check`因Django 5.2环境缺Celery无法启动，未验证；PostgreSQL并发first-winner未验证。activation subject/record persistence、真实composition和legacy迁移仍未完成。

### 2026-08-13：Portfolio planning policy activation Domain 合同

- 新增 Portfolio-owned 的 exact definition activation subject/record：subject 封存policy ID/version、definition identity/content hash、definition recorded clock、server requester、请求时钟、有效期与前序activation hash；activation再封存完整subject、第二名server approver与issued clock。
- requester与approver都必须是human staff，并同时按actor ID与user ID禁止自批。请求时definition必须已knowable且未过期；activation有效期严格等于definition/subject有效期，issued clock必须落在subject窗口内。
- activation固定authority=`portfolio/planning_policy_activation`、permission=`policy_configuration_only`与`must_not_execute=true`。它只证明一个规划配置被两人激活，不是Portfolio计划审批、Risk授权或Broker执行许可。
- successor必须保持同一logical policy，精确绑定前序activation content hash且issued clock严格前进；真正的single-head/fork约束留给后续append-only repository。

未完成与验证：

- PlanningPolicy definition + activation Domain组合 `83 passed`；standalone strict mypy、Black/isort/py_compile/diff-check和零跨App/framework import通过。
- 仅Domain合同完成；definition ledger正在独立收口，activation尚无Application ID-only workflow、subject/activation ledger、exact/current provider或legacy status迁移。不得用本合同解除benchmark、plan、pre-Risk或Broker总闸。

### 2026-08-13：Portfolio planning policy activation Application workflow

- 新增两个ID-only写命令：subject注册只接subject/policy identity，approval只接subject/activation identity；hash、definition字段、actor与时间均来自trusted provider、server actor和repository clock。
- 注册在同一server cutoff首末双读exact definition，读取logical current activation head并由repository派生predecessor；first-winner重放仅允许原requester，换actor、definition drift或append替换稳定fail closed。
- approval先读取persisted subject first winner，再对subject与definition各做首末双读；第二名human staff由Domain按actor/user双重非自批校验，append以predecessor CAS闭合。跨时钟幂等只允许原approver，历史/被supersede/过期activation不会被current reader复活。
- closed-current读要求activation ID/version/content、policy ID/version与definition content hash全selector相等，并额外核对logical head；Application无ORM、Infrastructure或跨App implementation import。

未完成与验证：

- definition + activation Domain/Application组合 `92 passed`；standalone strict mypy、Black/isort/py_compile/diff-check通过。
- 当前仅Protocol与pure fake。definition ledger尚在收口，activation subject/record repository、真实composition、actor interface与PostgreSQL first-winner均未完成；legacy status、benchmark和执行总闸不变。

### 2026-08-13：Portfolio planning policy activation append-only ledger

- 新增subject与activation双账本、strict codec、私有UOW/exact insert claim；subject/activation各自first-winner，每policy单root、每predecessor单child，append使用logical-head CAS并拒绝fork、orphan、cross-policy与非前进时钟。
- repository先closed-world恢复全部subject/activation并复核FK、canonical payload、冗余header、identity/content、ledger和persisted clock seals，再做identity/PIT/current匹配；同时篡改selector header不能隐藏坏行。
- exact/PIT/current-head区分历史与有效状态；最终head过期只返回None，不回退旧activation。直接save/raw/update/bulk/delete全部阻断，Domain两人审批仍按actor/user拒绝self approval。
- `0019_planning_policy_activation`只创建两张空表，依赖0018，无RunPython/RunSQL/backfill；legacy mutable status完全未接入。

未完成与验证：

- Django 5.2.10 SQLite隔离组件 `15 passed`，activation Domain/Application回归 `17 passed`；model system checks、migration/runtime state、architecture `2716 files / 0 violations`、Black/isort/compileall/diff-check及codec strict mypy通过。
- PostgreSQL root/predecessor并发race未验证；完整manage.py drift因环境缺Celery未跑，已用migration state精确对照；ruff未安装。真实composition、actor interface、legacy迁移及benchmark消费仍未完成。

### 2026-08-13：Account-owned account identity snapshot Domain 合同

- 新增 Account-owned、零跨 App import 的 canonical账户identity evidence：Portfolio消费的字符串账户namespace/ID与底层unified账户namespace/整数ID分别保留，只建立provenance，不做字符串/整数转换或身份猜测。
- snapshot封存source ID/version、underlying mutable source ID/version/content hash、正数owner user、固定real+active、underlying source时钟、Account policy TTL、issued/recorded时钟与predecessor；`valid_until`必须等于underlying source与TTL的最小值。
- provenance显式区分`authoritative`与`manual_reclaim`。曾被legacy migration默认分配user的账户只能走manual reclaim，并必须绑定Account-owned reclaim receipt owner/type/id/version/hash；当前非空user_id不能自动获得背书。
- identity/content hash和same-account successor规则已固定；permission=`identity_evidence_only`、status=`inactive`、provider blocker、`activation_available=false`与`must_not_execute=true`不可升级。

未完成与验证：

- 纯Domain `61 passed`；standalone strict mypy、Black/isort/py_compile/diff-check与零跨App import通过。
- 现有simulated-trading账户行仍mutable且user历史可能受默认回填污染；尚无trusted raw provider、ID-only发行workflow、reclaim receipt、append-only ledger或exact/current facade，不能作为namespace binding真实source，总闸不变。

### 2026-08-13：Account-owned raw identity source Domain 合同

- 新增 Account owner 的 raw identity source evidence，分别封存字符串 Account namespace/ID 与整数 underlying unified provenance，禁止通过类型转换推断同一身份；row source 以 owner/type/id/version/content hash 进入 canonical seal。
- owner assignment 改为 `authoritative / legacy_default / unknown` 三态。authoritative 必须有 Account owner-assignment exact evidence与正数owner；legacy-default必须有legacy marker且不得声称owner；unknown不得携带owner/evidence，也不能被下游静默当成authoritative。
- observed/recorded、row validity、TTL与有效期最小值全部使用aware clock；identity/content hash、相邻predecessor与同logical subject supersession已冻结。inactive/expired successor仍是链head，不允许回退旧source；合同固定`source_evidence_only + inactive + must_not_execute`。

未完成与验证：

- 纯Domain `27 passed`；standalone strict mypy、ruff、Black/isort、py_compile/diff-check与零跨App/framework import通过。
- 尚无raw capture Application、append-only ledger、simulated-trading observation adapter或owner-assignment provider；`0013`默认user回填不能被当前mutable row洗白。manual reclaim receipt需在raw artifact可验证后另做两人制owner合同，总闸不变。

### 2026-08-13：Account raw identity source Application workflow

- 新增ID-only capture命令与consumer-owned exact unified-row observation、Account assignment-evidence DTO/Protocol；caller不能提交owner、hash、assignment state、clock、permission或predecessor。
- Application在同一server cutoff对row observation与assignment evidence首末双读，以human-staff actor、repository authoritative clock、first-winner和logical predecessor CAS封存raw source；相同identity跨时钟仅原actor可幂等。
- authoritative必须精确绑定正数owner与row seal；legacy-default只有exact legacy marker才可封存且owner必须为空；unknown或legacy缺marker均Unavailable并保持零写。inactive real row可诚实记录，non-real拒绝；exact/PIT/full-selector current reader均保持inactive。

未完成与验证：

- Application纯测试 `13 passed`，Domain+Application `40 passed`；strict mypy、ruff、Black/isort、py_compile/diff-check与AST无Django/ORM/simulated-infrastructure检查通过。
- 尚无raw append-only ledger、simulated-trading observation adapter、assignment evidence owner provider、composition或actor interface。现mutable row仍不能直接供Account snapshot/reclaim与namespace binding签发，总闸不变。

### 2026-08-13：Account raw identity source append-only ledger

- 新增strict codec、私有UOW/exact insert claim与append-only ORM；source identity与字符串logical account单root/每predecessor单successor，append以repository head做CAS并仅允许完整Domain对象精确幂等。
- repository closed-world恢复全表后复核authoritative/legacy/unknown assignment矩阵、row/evidence refs、actor binding、identity/content/root/link/header/ledger/persisted clock seals，再做exact/PIT/current selector匹配；inactive或expired successor仍是head，不回退旧source。
- `0038_account_identity_raw_source_ledger`仅CreateModel/constraints/index，依赖0037，无RunPython/RunSQL/backfill；不把mutable simulated row或0013默认user自动变成证据。

未完成与验证：

- Account-only Django5.2.16 SQLite component `11 passed`；`makemigrations account --check --dry-run`显示No changes，strict mypy、ruff、Black/isort、py_compile/diff-check通过。
- 全仓pytest启动超过60秒无输出后终止；真实0038 migrate与PostgreSQL并发race未验证。simulated adapter、assignment evidence provider、composition与actor interface仍缺，Account snapshot/reclaim和namespace binding不能真实签发。

### 2026-08-13：Account-owned account identity snapshot Application workflow

- 新增普通Issue与legacy Reclaim两个ID-only命令：调用方只能提交snapshot/raw source identity，reclaim额外提交receipt identity；account、owner、hash、provenance、clock与permission均由trusted providers、server actor和repository派生。
- 普通Issue遇到legacy default-user source直接Unavailable且零写入。Reclaim必须在同一server cutoff首末双读raw source和exact Account-owned reclaim receipt；receipt需绑定raw source全部identity/hash、账户namespace/ID、底层整数ID和server actor，nullable legacy owner不会被静默信任。
- 写入封存human-staff actor，first-winner跨时钟重放仅允许原actor；同一字符串Account identity的successor predecessor由repository logical head派生并CAS。Account字符串ID与底层整数provenance从不cast。
- exact/PIT与closed-current reader复核完整authority/schema、provenance/receipt、underlying source、owner/real/active及logical head；superseded snapshot不复活，所有结果仍identity-evidence-only/inactive/must-not-execute。

未完成与验证：

- Account identity Domain/Application组合 `95 passed`；strict mypy、Black/isort/ruff/compileall/diff-check及Application无Infrastructure/跨App implementation import检查通过。
- 当前仍只有Protocol与pure fake；simulated-trading raw adapter、manual reclaim receipt owner ledger/provider、Account snapshot账本、composition、真实actor入口和PG并发未完成，不能供Broker namespace binding真实签发。

### 2026-08-13：Account identity snapshot append-only ledger

- 新增actor-bound snapshot账本、strict codec、私有UOW/exact insert claim；封存完整provenance、manual reclaim receipt refs、underlying source、owner/real/active、identity/content/header/actor-binding/ledger/persisted clock seals。
- 每个字符串Account namespace/ID只允许单root、每predecessor单successor；append按logical head CAS，closed-world全表restore后再做identity/hash/PIT/current匹配，拒绝orphan/fork/selector隐藏和clock倒置。最终head过期不回退旧snapshot。
- 直接save/save_base(raw)、update/bulk update/create及instance/query delete全部阻断。`0037_account_identity_snapshot_ledger`仅CreateModel/constraints/index，依赖0036，无RunPython/RunSQL/backfill；不会把legacy默认user或mutable simulated account自动写成可信证据。

未完成与验证：

- Django 5.2.10 minimal SQLite zero-seed→append→exact PIT→drop往返通过；Django5.2.16环境的Black/isort/ruff/compileall及3生产文件standalone strict mypy通过。共享完整pytest-django组件启动超过33秒无结果后按边界终止，因此组件断言尚无最终通过证明。
- 主Python缺Django/stubs时mypy仅报6个subclass-Any环境假阳性；完整makemigrations/migrate和PostgreSQL并发未验证。raw adapter、manual reclaim receipt owner ledger/provider、composition与真实actor仍缺，不能接namespace binding。

### 2026-08-13：Broker-owned broker account identity snapshot Domain 合同

- 新增 Broker-owned identity evidence，精确封存Broker整数account namespace/ID、正数owner user、固定real+active、Account-owned identity source owner/type/id/version/hash/字符串namespace/账户ID/owner/real-active，以及Broker binding revision/content与Agent identity/version/content/owner。
- Account字符串ID与Broker整数ID只分别保留，不做cast或相等比较；但Account source owner user、Broker binding owner、Agent owner必须全部与snapshot owner一致，任一替换失败关闭。
- QMT broker account reference不写明文，也不接受plain SHA-256；只允许带key ID的`hmac-sha256`或`blake2b-keyed-256` digest。heartbeat、credential与连接readiness不进入identity合同，避免把短时运行状态冒充长期身份。
- snapshot有效期严格取Account source有效期与Broker TTL最小值，封存issued/recorded、binding revision与predecessor；identity/content hash及same Broker account+owner successor规则已固定。authority=`identity_evidence_only`、permission=`inactive`、`activation_available=false`、`must_not_execute=true`。

未完成与验证：

- 纯Domain `34 passed`；standalone strict mypy、Black/isort/py_compile/diff-check与零跨App import通过。
- 现有Broker binding/Agent仍mutable，尚无Account exact facade、Broker trusted raw provider、keyed digest service、ID-only issuance、append-only ledger或exact/current reader；本合同不能供namespace binding真实composition，总闸不变。

### 2026-08-13：Broker account identity snapshot Application workflow

- 新增ID-only发行命令：只接snapshot identity、Account source identity与Broker整数account selector，不接受account owner、hash、clock、QMT reference或permission。Account exact source和Broker binding/Agent raw projection均在同一server cutoff首末双读。
- Account consumer DTO保留字符串namespace/ID、owner/real/active/hash/PIT/current；Broker raw DTO保留独立整数namespace/ID、binding revision/hash/owner、Agent identity/hash/owner与broker category。两类ID分别封存，从不cast或相等比较；三处owner必须一致。
- QMT原值只允许作为trusted raw DTO中的non-empty exact bytes进入注入的keyed digest service；Domain、persisted record、current selector与输出只保留algorithm/key ID/digest，测试证明明文不进入snapshot payload。plain SHA或digest类型替换fail closed。
- server human-staff actor、first-winner跨时钟原actor重放、logical-head predecessor CAS、exact/PIT与closed-current完整selector均已编排；结果固定inactive/must-not-execute。

未完成与验证：

- Broker account identity Domain/Application组合 `54 passed`；strict mypy、Black/isort/py_compile/diff-check与架构扫描 `2706 files / 0 violations`通过；当前环境无ruff，未验证该项。
- 仅Protocol+pure fake；真实Account facade、Broker binding/Agent raw provider、keyed digest key service、snapshot账本/composition、actor入口与PG并发未完成，不能供namespace binding真实签发或解除总闸。

### 2026-08-13：Broker account identity snapshot append-only ledger

- 新增actor-bound snapshot账本、strict codec、私有UOW/exact insert claim；封存Broker整数namespace/ID、Account source完整ref、binding revision/hash/owner、Agent identity/hash/owner、keyed QMT digest、authority与全部clock/header/identity/content/ledger seals。
- 每个Broker namespace+整数account只允许单root、每predecessor单successor；repository closed-world恢复全表后验证单链、orphan/fork/cross-account/clock，再做identity/hash/PIT/current匹配。最终expired successor不回退旧snapshot，双selector header篡改不能隐藏坏行。
- 直接save/save_base(raw)、update/bulk update/create及instance/query delete全部阻断。`0010_broker_account_identity_snapshot`依赖0009且只CreateModel，无RunPython/RunSQL/backfill；mutable binding/Agent/QMT reference不会被自动升级。

未完成与验证：

- 主线Django 5.2.10 minimal SQLite zero-seed→append→exact PIT→drop往返通过；Black/isort/py_compile/diff-check通过，组件测试文件覆盖写绕过、expired head、selector tamper与closed-world异常。
- 完整component pytest、migration state/full drift、Infrastructure strict mypy与ruff未取得最终证明；PostgreSQL并发未验证。真实Account facade、Broker raw provider、keyed digest key service、composition与actor入口仍未完成，不能接namespace binding或总闸。

### 2026-08-13：M0 Transition Plan legacy writer 隔离首批

已完成：

- 代码审计确认 legacy 与 canonical repository 共用 `decision_portfolio_transition_plan` 表，但 orders、snapshot、expiry、idempotency 与 approval 生命周期契约不兼容，不能把 replacement 当作可直接互换的实现；本批保持 `PORTFOLIO_CANONICAL_PLANNER_ENABLED` 默认关闭，不切路由、不改 TUI/SDK/MCP payload。
- 补登记此前漏掉的 `ExecutionApprovalRequestRepository.update_status`：它会在 plan-linked approval approve/reject 时连带更新 plan 状态和 `approval_request_id`。Transition Plan writer 分母由 9 修正为 10（legacy 6、canonical 4）。
- 6 个 legacy writer 在 canonical 模式下统一 fail-closed；审批状态入口仅在 `model.transition_plan is not None` 时阻断，普通 unified/legacy recommendation 审批不受影响。机器守卫同时验证这个条件分支，避免只在函数其他位置出现 guard 的假阳性。
- approve/reject Interface 只捕获专用 `LegacyTransitionPlanWriteDisabledError` 并返回稳定 409；其他 `ValueError` 不被误报为切换冲突。

仍未完成：

- 存量 family 分类审计、PostgreSQL 并发、owner/snapshot/policy/人工审批验收仍未完成；同表 schema family 与 cross-family read/write 首批防线已完成，但不得据此翻转 canonical planner 默认开关。
- 当前 Python runtime 缺 Django 与 mypy Django plugin；新 API/ORM 行为测试已写但未在完整项目 runtime 执行，PostgreSQL 并发与零副作用阻断也待 CI/项目环境验证。

本阶段验证：

- writer freeze 专属纯测试 `8 passed`；CLI 为 Transition Plan writers `10`、HTTP `54`、SDK `15`、TUI decision `25`、TUI mutation `23`、MCP position-write `32`。
- Architecture delta/full verify 均 `0 violations`；module audit `207 edges / 0 cycles`；Black、isort、`py_compile`、JSON 与 diff check 通过。
- `check_mypy_regression.py` 报 `Mypy regressions: 0`，但项目 mypy plugin 因环境缺 `mypy_django_plugin` 未启动；API 测试加载阶段因缺 Django 未执行，不计为通过。

### 2026-08-13：M0 Transition Plan 同表 contract-family 隔离

已完成：

- 为共用的 `decision_portfolio_transition_plan` 增加 nullable、indexed `plan_contract_family`，仅允许 `decision_rhythm_legacy_v1` 与 `portfolio_canonical_v1`；migration `0016` 只有一个 `AddField`，无 `RunPython/RunSQL`、无 default、无存量回填。
- legacy repository 的所有新写入显式标记 legacy family；存量 `NULL/blank` 仅按保守 legacy 兼容读取，任何已标 canonical 行在 decode、overwrite、status update、approval create/update 前失败关闭。
- canonical repository 的新写入显式标记 canonical family，并以 `plan_id` 与 `idempotency_key` 双身份加锁查询；read/replay/approve 只接受 canonical family，拒绝消费 legacy 或未分类 payload。
- 共享 family 规则放在 `core/integration`，没有让 Portfolio 反向依赖 Decision Rhythm；一次中间实现被 module-cycle gate 抓到并撤销，最终恢复为原有 207 条 App 边、0 cycle。

仍未完成：

- 存量 `NULL` 行的受控分类/审计迁移、cross-family attempt 指标与日志、PostgreSQL first-winner 并发验证；当前 canonical `select_for_update` 对不存在行不能替代数据库并发 first-winner 证据。
- 完整 Django runtime 下 migration forward/reverse、legacy/canonical repository round-trip 与 cross-family 零副作用 component 测试尚未运行；canonical flag 继续默认关闭，路由/TUI/SDK/MCP 未切换。

本阶段验证：

- family/migration 静态规则与 writer freeze 聚合纯测试 `16 passed`；migration AST 证明单一 nullable `AddField` 且无数据操作。
- Architecture delta/full verify 均 `0 violations`；module audit `207 edges / 0 cycles`；writer freeze 仍为 `10 / 54 / 15 / 25 / 23 / 32`。
- Black、isort、`py_compile` 与 diff check 通过；`check_mypy_regression.py` 因缺 Django plugin 只报告 regressions `0`，不作为完整 mypy 通过证明。

### 2026-08-13：M1 Risk Center 人工 subject / 审批写入面

已完成：

- 新增只接受 subject/operator ID 与版本的 subject 注册用例；可信 definition 由 Research Infrastructure 按 canonical Operator Spec 与 activation chain 解析，调用方不能提交 definition hash、权限或 supersession。
- subject 与 approval 分两次 append-only 写入，分别保留服务端注册/审批时钟；已有 exact subject 可幂等重放，first-winner 冲突和知识时钟倒置均失败关闭。
- composition root 只从 Django `request.user` 构造 human staff actor；注册人和审批人同时按 actor ID 与 user ID 禁止自审批。
- 增加 SessionAuthentication、CSRF、authenticated staff、POST-only 的注册/审批端点；serializer 精确拒绝 caller 提交 actor、hash、`as_of` 或任何未声明字段，Interface 不直接导入 ORM。

仍未完成：

- 当前默认 Python 缺 DRF，备用环境又不满足项目 Django/Celery 声明，因此新增 HTTP 与数据库 component 测试尚未在完整项目 runtime 取得通过证明；不得把纯测试当作生产 HTTP 验收。
- PostgreSQL 真实并发 first-winner、用户/租户 owner scope、生产角色治理和真实人工审核记录仍待完成。

本阶段验证：

- 纯 Application 测试 `13 passed`；architecture delta 与全量 architecture verify 均为 `0 boundary / 0 audit violations`。
- 4 个非 DRF 生产文件 standalone strict mypy `0 issues`；13 个目标文件 Black/isort 通过，compileall 通过。
- 未验证：完整项目 DRF/API/component、DRF 项目级 mypy、PostgreSQL 并发。跨 App approval projection 已移入 `core/integration` composition root，Research Application 只保留数据型投影和自身 Protocol；带 allowlist 的 module-cycle gate 恢复为 207 条边、0 cycle。

仍未完成：

- M0 尚需扩展 R7/R8、Broker 以外其余动态 dict/TypedDict/interface/query payload、mixed/variant 分类，以及其余 MCP read 的 raw/governed 语义；owner/接口矩阵、HTTP/SDK/TUI/MCP 写入口、10 个 Transition Plan 内部 writer、54 个显式高风险输出、18 个动态 query/GET/presenter 面及 18 个 MCP P0 发布面已冻结。
- M1 的用户/租户 scope 模型与 owner-scoped 授权、人工审批写入面的完整项目 runtime/component 证明、并发 first-winner PostgreSQL 验证和其余 App Application adapter 仍未完成；staff-only exact read API、Operator Spec lifecycle、Risk Center approval provider、Research↔Risk read composition、人工 subject/审批写入面代码，以及 Data Center quote/Broker approval snapshot 两个 legacy adapter 已完成。
- M2–M5 全部交付及真实生产切换证据。

本阶段验证：

- `python scripts/check_decision_write_surface_freeze.py`：通过，Transition Plan writers `10`、HTTP `54`、SDK `15`、TUI decision `25`、TUI mutation `23`、MCP position-write `32`。
- `python scripts/check_evidence_output_surfaces.py`：通过，outputs `54`、direct-position `11`、marker-discovered `45`、dynamic `18`；最新专属纯 Python `9 passed`。
- Domain 与 freeze guard 聚合纯测试：`22 passed`。
- Django 5.1/SQLite 内存库逐项执行 persistence component 场景：`8 passed`；覆盖 exact replay/fork、三模型 ORM mutation/delete shortcut、raw SQL tamper、公共 reader 写隔离与 future PIT 拒绝。
- Django 4.2/DRF 3.16 最小 settings 下 exact read API/facade：`18 passed`；覆盖 staff 权限、精确 selector、未来 cutoff、非枚举 404、三类 payload 和全部写方法 405。
- Operator Spec lifecycle 纯 Domain/Application/codec 与 migration 静态测试：`11 passed`、standalone strict mypy `0 errors`；Django 5.1/SQLite lifecycle component 场景：`3 passed`，覆盖原子激活/幂等读取、空 ledger/直接 ORM 写阻断及数据库级并发 root/child fork 拒绝。
- `EvidenceSummaryDTO` 纯 Application 测试：`5 passed`、standalone strict mypy `0 errors`；覆盖四种 Track Record 可用态及 operator/track substitution 拒绝。
- `black --check`、`isort --check-only`、`compileall` 与 `git diff --check`：通过；Domain/codec standalone strict mypy：`0 errors`。
- 未验证：当前机器没有同时具备完整项目依赖与 pytest-django 的 runtime，标准项目 settings 下的 component/API pytest、完整 `manage.py check`、`makemigrations --check`、PostgreSQL 并发 first-winner 与真实 Risk Center provider 集成仍待项目 runtime/CI 和后续批次执行。

## 一、目标与既定决策

把现有分散的 PIT、freshness、Promotion、OOS、`must_not_execute`、Scoreboard 和人工证伪能力，统一成贯穿研究输出、TUI、组合决策和执行的硬约束。

已确定：

- 覆盖 R1–R8 及 Regime、Policy、Pulse、Alpha、Signal、Strategy 等全部决策链路。
- 正式切换后立即硬阻断，不保留“只警示仍可执行”的生产模式。
- 所有既有模型和研究输出初始均为 `SHADOW`，不继承旧权限。
- 任何增加主动风险或人工 Override 都必须签署不可变理由和证伪条件。
- 每个账户只有一个事前确定的主政策基准。
- 采用保守风险额度；所有阈值存在 Risk Center 数据库中，版本化、可审计，代码无默认金融参数。
- 不修改现有 R1–R8 的 `blocked/research-only` 结论，也不通过回填伪造历史证据。

## 二、核心架构与公共合同

### 1. Research：统一输出级 Evidence Envelope

在 Research Domain 建立正交合同，不增加单一 `evidence_tier`：

- `ClaimKind`：`OBSERVATION / DERIVED / ESTIMATE / FORECAST / RECOMMENDATION`
- `MethodKind`：`IDENTITY / DETERMINISTIC / STATISTICAL / SIMULATION / HUMAN_JUDGMENT`
- `GovernanceState`：`RESEARCH_ONLY / PROMOTED / DEGRADED / RETIRED / BLOCKED`
- `DecisionPermission`：`DISPLAY_ONLY / ADVISORY / DECISION_ELIGIBLE / EXECUTION_ELIGIBLE`
- `DependencyFlag`：估计输入、预测输入、模拟输入、人工判断输入
- reliability 直接复用现有 fresh/stale/missing/conflict 等合同，不另造一套状态。

核心不可变对象：

- `ArtifactRef`：owner、类型、ID、版本、内容哈希。
- `EvidenceOperatorSpec`：声明输出 claim/method、研究 family、必需输入、PIT/freshness 条件、最大权限和 Track Record 政策。
- `EvidenceEnvelope`：输出分类、治理状态、有效权限、完整 lineage、依赖 flags、Track Record 引用、blockers、有效期和哈希。
- `TrackRecordSnapshot`：绑定精确 artifact 版本、target、horizon、样本政策和评估时点。

传播规则：

- lineage 和不确定性依赖取并集。
- 只有 `DecisionPermission` 是有序轴，取算子上限、必需输入、当前 Promotion、监控和 Track Record 中最严格者。
- 任一必要输入 stale、missing、conflict、PIT 失败或 hash 不符，输出降为 `DISPLAY_ONLY`。
- Promotion 不向下游自动继承。
- claim/method 由已激活的 Operator Spec 决定，调用方不能填写。
- Track Record 不得跨模型版本、target 或 horizon 借用。
- `valid_until` 取输入、Promotion、监控、Track Record 和算子合同最早到期时间。
- 兼容布尔字段统一由 Envelope 派生，禁止出现互相矛盾的双真源。

例如 R8：

```text
claim_kind       = RECOMMENDATION
method_kind      = DETERMINISTIC
dependency_flags = ESTIMATED_INPUT + FORECAST_INPUT
permission       = 所有上游和自身证据的最严格交集
```

Research 新增 append-only Operator Spec、生命周期、Track Record、Envelope 和 Lineage 表；外部 App 只保存 identity/hash，不建跨 App ORM 外键。迁移为 schema-only、zero-seed、zero-backfill。

### 2. Track Record

统一快照至少包含：

- artifact/version/hash、target、horizon、样本政策；
- OOS 窗口、评估时点和有效期；
- eligible、resolved、unresolved、censored、invalidated 完整分母；
- `n_eff`、coverage、市场状态覆盖；
- 主指标、单位、方向、事前基准、skill delta、置信区间；
- drift、Promotion、原始 outcome 引用和内容哈希。

约束：

- 分母状态必须完整守恒。
- `n_eff` 不得超过可评分样本。
- `eligible=0` 时不得生成绩效或置信区间。
- 决策时固定当时可见的 Track Record；未来成绩不能回写历史 Envelope。
- Signal/Data Center 保留原始事实，Audit 负责计算，Research 封存可用于决策的版本化快照。
- 现有 Forecast Scoreboard 继续作为诊断页面，不能直接作为 Risk Gate 真源。

指标按能力分别定义：

- R1/R3：MAE、RMSE、WAPE、修订误差、相对简单基准改善。
- R4：风险预测兑现误差和目标风险偏差。
- R5：金样本对账与扣成本相对价值表现分开。
- R6：log loss、balanced accuracy、持续期和转移校准。
- R7：Brier、log loss、校准和相对基准 skill。
- R8：扣成本主动收益、跟踪误差、回撤、换手和成本。
- R2 默认为描述性能力，不包装成预测。

### 3. TUI Evidence Strip

TUI metadata 墁加：

```json
{
  "evidence_binding": {
    "mode": "required",
    "claim_kind": "forecast",
    "track_record": "required"
  }
}
```

规则：

- 所有影响决策的 primary action 必须声明证据绑定。
- `FORECAST/RECOMMENDATION` 必须绑定 Track Record。
- 证据缺失、损坏或版本不匹配时，整个结果进入 blocked view，不允许正常展示后继续操作。
- Evidence Strip 固定放在标题之后、业务结果之前，不可关闭或折叠；必须同时使用文字和颜色。
- `n=0` 显示“无已兑现样本外记录；仅供研究展示；不得据此增加仓位或执行交易”。
- 查询失败显示“历史记录不可核验”，不能冒充 `n=0`。
- 现有把行数、字段数称为“当前证据”的文案改为“结果规模”。
- 自定义 renderer 也必须由 Workbench 外壳统一包裹 Evidence Strip。

所有决策输出 DTO 内嵌紧凑 `EvidenceSummaryDTO`；详细信息通过认证、owner-scoped 的只读 Evidence API 查询。旧读客户端保持兼容，旧执行客户端缺少新 receipt 时返回稳定 blocker code 并拒绝执行。

### 4. Risk Center：证据授权与主动风险额度

新增版本化数据库对象：

- `AuthorizationTier`：`SHADOW / ADVISORY / LIMITED / QUALIFIED`
- `EvidenceRiskAuthorizationPolicy`
- `EvidenceRiskAuthorizationReceipt`
- `RiskBudgetReservation/Event`
- 可从事件重建的预算余额投影

升级规则：

- 所有 artifact 切换时统一为 `SHADOW`。
- 升级必须同时满足 Evidence policy、有效 Promotion、健康监控，并由有权限用户显式批准；不自动升级。
- 证据过期、漂移、版本变化、证伪或 lineage 不完整时自动降级。
- `SHADOW/ADVISORY` 的模型归因主动风险额度均为 0。

首个数据库策略 `evidence-risk-conservative-v1`：

| 条件/额度 | LIMITED | QUALIFIED |
|---|---:|---:|
| `n_eff` | ≥24 | ≥60 |
| Coverage | ≥70% | ≥85% |
| 市场状态覆盖 | ≥2 | ≥3 |
| 相对基准 skill | 90% CI 下界 ≥0 | 95% CI 下界 >0 |
| 健康监控期 | ≥30天 | ≥90天 |
| 单 artifact 主动权重增量 | 2% NAV | 5% NAV |
| 同 research family 合计 | 5% NAV | 10% NAV |
| 单资产主动偏离增量 | 1% NAV | 2% NAV |
| 年化 Tracking Error 增量 | 0.50% | 1.50% |
| 单日相关换手 | 3% NAV | 8% NAV |

V1 不允许模型增加杠杆。最终限制始终取证据额度、账户政策、全局风险 Floor、Broker 限制和市场流动性限制中的最小值。

多个模型共同产生一个计划时，V1 将完整风险增量分别计入每个 artifact 和 family，调用方不能自行填写归因比例。计划批准时原子预约额度，成交后转为已消费额度，取消、拒绝、过期时释放，防止拆单绕过。

所有阈值通过受治理的 Application Use Case/TUI 管理并落库，保存 actor、理由、版本、内容哈希、生效时间和 supersedes 引用；运行时无代码 fallback，缺少 active policy 即阻断。

### 5. Portfolio、Signal 与 Broker 硬闸

Portfolio 新增不可变 `DecisionRationaleAttestation`：

- plan及其 payload hash；
-账户、决策和组合快照；
- 政策基准快照；
- 人工理由、投资假设；
- 结构化证伪条件和人工描述；
- review_by；
- Evidence 和授权 receipt 引用；
- `human/ai_assisted` 来源；
- 签署人、服务器时间、版本和内容哈希。

规则：

- 任何增加主动风险或人工 Override 必须签署。
- AI 可以提供独立草稿，但人工理由字段必须由用户填写并显式签署。
- 原记录不可编辑；修正只能 supersede。已生成 Broker 批准订单后必须重建计划。
- Override 只能覆盖系统的软建议，不能覆盖 Evidence 权限、`n=0`、SHADOW、过期/缺失证据、基准缺失、kill switch、现金约束或硬风控上限。
- 人工独立计划可以走现有账户风险政策，但不得继承或一键复制 SHADOW/ADVISORY 输出的目标权重。

纯风险降低按指标判断，不按 BUY/SELL 文本判断。缺少协方差时仅允许严格 safe harbor：减少或关闭已有多头、不新开仓、不加仓、不做空、不减少现金、不在同一计划复投卖出资金。

Signal 的证伪检查改为三态：

```text
TRIGGERED / CLEAR / INDETERMINATE
```

缺数据或 provider 不可用必须返回 `INDETERMINATE`，不能伪装为 CLEAR。Portfolio 保存 append-only 检查 receipt 和复核案件；Task Monitor 只调度、聚合和告警，不拥有业务判断。

Broker Order 必须绑定：

- plan ID/hash；
- attestation ID/hash；
- authorization receipt ID/hash；
- benchmark snapshot；
-有效期。

在创建、人工批准、Agent lease 和 submitting 四个节点重新核验。证伪、过期或授权失效时，未提交订单进入 `DECISION_REVIEW_REQUIRED`；已提交或已成交订单只产生 P0 人工复核，不自动撤单或平仓。

### 6. 账户级 Policy Benchmark

Portfolio 新增独立的长期政策基准，不能复用当前配置候选或现有可覆盖 benchmark component。

每个账户同时只能有一个 active 主基准，定义锁定：

- 资产代理、目标权重、现金和 fallback；
- 生效时间、基础币种；
- 再平衡日历和节假日规则；
- 估值时钟、价格和 FX fixing；
- 费用、滑点、税费；
- 现金收益率；
- 公司行动；
- 缺价和最大陈旧度；
- 主比较指标及评估窗口。

定义和每日影子估值账本均 append-only。修改只能开启新 epoch，不回写历史；新 epoch 重新开始裁决窗口。

估值规则：

- 入金/出金属于外部现金流，通过单位份额中和。
- 股息、利息和现金利息属于内部收益。
- 拆并股调整数量但不制造收益。
- 实盘和基准使用相同币种、估值截止时间、共同有效日期和可比成本。
- 缺关键价格、FX 或公司行动时 fail closed。
- Live shadow 不做历史可信回填；历史 replay 独立标记并绑定 PIT manifest。
- 无 active 政策基准的账户不得授权新增主动风险。

Audit 展示扣成本 TWR、主动收益、波动、下行风险、最大回撤、Tracking Error、Information Ratio、换手和成本。系统只陈述指定期间是否观察到净增益，不自动宣称“有/无 alpha”。

### 2026-08-13：Account owner assignment evidence Domain 合同

- 新增Account-owned两人制assignment evidence，显式区分字符串canonical Account identity与整数SimulatedTrading row provenance，禁止cast推断身份；raw row observation与creation/migration/manual-reclaim精确receipt均绑定owner/type/id/version/hash。
- authoritative assignment必须由claimant本人声明并由另一名human staff按actor ID与user ID双重隔离审批；legacy-default不得声称owner，且只能绑定exact migration receipt。issued/approved/recorded/valid时钟与identity/content hash全部封存。
- 相邻successor保持同一Account、underlying row与row-observation identity，精确绑定predecessor并推进version/clock。合同固定`evidence_only + inactive + must_not_execute`，不提供激活或执行权限。

未完成与验证：

- 纯Domain `25 passed`；standalone strict mypy、Black/isort、architecture（2750 files / 0 violations）与diff-check通过。项目mypy配置因环境缺`mypy_django_plugin`未直接运行。
- 尚无ID-only Application workflow、assignment ledger/provider、simulated observation adapter、人工接口或composition；现有mutable account row与0013默认user仍不能获得owner背书，总闸不变。

### 2026-08-13：Account raw-source assignment evidence 类型收口

- raw identity source 不再为 `legacy_default` 接受旧的专用 artifact type；authoritative 与 legacy-default 均只接受 Account owner 的正式 `account_owner_assignment_evidence`，由 `assignment_state` 表达语义差异，避免跨层 adapter 改写类型或伪造 hash/header。
- 同步收紧 Domain、Application DTO、ORM constraint 与 zero-seed `0038` migration state；authoritative 仍必须携带正数 owner，legacy-default 仍禁止声称 owner，unknown 仍禁止携带任何 assignment evidence。
- `0038` 尚无 seed/backfill 或生产 composition，因此本次是未激活合同的前向修正，不升级任何 mutable account row，也不为历史 `0013` 默认用户生成证据。

未完成与验证：

- raw-source Domain/Application 纯测试 `40 passed`；standalone strict mypy、Black/isort 与 diff-check 通过。当前默认 Python 缺 Django，完整 migration state/no-drift 与 Django component 未在本环境复跑。
- 正式两人 assignment Application 的 subject/evidence 双账本、exact migration/manual-reclaim provenance provider、SimulatedTrading observation adapter 和 composition 仍未完成；无 exact provenance 时必须零写，总闸不变。

### 2026-08-13：Account owner assignment 两阶段 Application workflow

- 新增 ID-only subject 注册与 staff 审批用例。注册命令只携 evidence、row observation 与 provenance receipt 的 ID/version；claimant 只能来自 exact-current Account provenance receipt，不能由命令或审批者代填。审批者只来自当前 server-authenticated human-staff actor，并按 actor ID 与 user ID 双重禁止自批。
- Application 在同一 repository transaction 与单一 authoritative cutoff 内，对 exact row observation、provenance receipt 和 persisted subject 首末双读；provider 缺失、过期、替换、二读漂移、legacy 缺 exact migration receipt均在 append 前 fail closed。first-winner replay绑定原 claimant/approver，successor predecessor由 logical head 推导并交给 repository CAS。
- subject 对完整 row、receipt、claimant 与时钟建立 canonical content hash，最终 Domain Evidence显式封存 `subject_content_hash`；exact/current readers补齐 exact command validation，superseded head或语义selector替换不能作为current返回。
- 最终 Evidence仍固定 `evidence_only + inactive + must_not_execute`，该流程仅封存账户owner事实，不提供账户激活、Broker namespace绑定或执行权限。

未完成与验证：

- Domain/Application 纯测试 `37 passed`；standalone strict mypy、Black/isort、architecture（2754 files / 0 violations）与diff-check通过。
- subject/evidence append-only ledger、owner-side exact creation/migration/manual-reclaim receipt ledgers/providers、SimulatedTrading row observation adapter、composition与认证Interface仍未完成；`0013`无逐账户migration receipt，legacy路径默认保持Unavailable/零写，总闸不变。

### 2026-08-13：Account owner assignment subject/evidence append-only ledger

- 新增独立subject/evidence两表账本：subject完整封存exact row observation、Account provenance receipt、claimant与requested/valid clock，并对identity、row binding、provenance binding和canonical content建立first-winner；Evidence以OneToOne FK和独立`subject_content_hash`双重绑定获批subject，不能把同一plan/account事实下的另一个申请替换进来。
- repository只在私有UOW/exact insert claim内允许写入；save/update/delete/bulk/raw全部阻断。Evidence同一Account字符串identity、underlying整数row及row observation logical chain只允许单root和单predecessor successor，append使用current-head CAS。
- 所有identity/hash/PIT/current读取都先closed-world恢复完整subject表，再恢复完整Evidence表并复核canonical payload、actor、provenance、FK、header/identity/content/ledger seals及`persisted_at == authoritative recorded_at`，之后才按selector和cutoff分链；过期或inactive的最终successor仍是logical head，不回退旧记录。
- `0039_account_owner_assignment_evidence_ledger`只创建两张空表并依赖`0038`，无RunPython/RunSQL，不为mutable account row或`0013`默认user补写任何subject/Evidence。

未完成与验证：

- Django 5.2.16 SQLite component `12 passed`；Account `makemigrations --check --dry-run`为`No changes detected`，ruff、Black/isort、architecture（2762 files / 0 violations）与diff-check通过。
- PostgreSQL双事务root/predecessor race、完整项目回归及全目标mypy plugin仍未验证；owner-side creation/migration/manual-reclaim receipt provider、SimulatedTrading observation adapter、composition和认证Interface均未完成。账本固定inactive/evidence-only，不解除namespace或执行总闸。

### 2026-08-13：Account physical account-row observation Domain 合同

- 新增Account-owned immutable physical-row observation，逐项封存canonical字符串Account identity、整数underlying row provenance、exact SimulatedTrading raw-source ref，以及row当前nullable user、原始account type、active状态与created/updated时钟；字符串与整数namespace不做cast。
- 无论row_user_id为空或已有值，`owner_assignment_state`都固定为`unknown`；当前user、staff/system标记或历史`0013`默认回填不能被本合同解释成authoritative owner。该合同只提供后续provenance receipt/assignment workflow可精确引用的物理事实锚。
- observed/recorded、raw-source validity和TTL进入canonical hash，validity取严格最早值；同一logical row successor必须推进observation/raw-source version和时钟并绑定前序hash。PIT final head若inactive或过期返回None，绝不回退旧active行。
- 合同固定`evidence_only + inactive + must_not_execute`与provider blocker；它不是owner assignment evidence、账户激活或Broker execution identity。


- 纯Domain `25 passed`；standalone strict mypy、ruff、Black/isort、architecture（2768 files / 0 violations）与diff-check通过。
- 尚无ID-only capture Application、append-only observation ledger、SimulatedTrading typed row provider、creation/manual-reclaim/migration provenance receipt或composition；mutable row与历史默认user继续不可签发owner evidence，总闸不变。

### 2026-08-13：Account physical account-row observation Application workflow

- 新增8字段ID-only capture selector，只接受observation/raw source/Account字符串/underlying整数身份；hash、nullable row user、raw account type、active、row时钟、actor、server cutoff与predecessor都不能由调用方填写。
- consumer-owned exact physical Simulated row DTO逐项保留nullable user、原始account type/active、row created/updated、source identity/content/validity；assignment state继续固定unknown，不把当前user或real/active瞬时状态解释为owner。
- capture在单一repository cutoff对raw row首末双读，server human-staff actor绑定first-winner replay；logical head和predecessor由repository读取并交给append CAS。exact historical PIT与closed-current reader分离，inactive/expired final head不回退旧记录。
- Application仅依赖Domain与注入Protocol，无ORM或跨App implementation import；结果继续固定inactive/evidence-only/must-not-execute。


- Domain/Application纯测试 `40 passed`；standalone strict mypy、ruff、Black/isort与architecture（2772 files / 0 violations）通过。
- 当前仅Protocol+pure fake；append-only observation ledger、SimulatedTrading owner adapter/composition、真实staff actor与creation/manual-reclaim/migration provenance receipt仍未完成，owner assignment和执行总闸不变。

### 2026-08-13：Account physical account-row observation append-only ledger

- 新增strict codec、单表append-only model与私有UOW/exact insert claim；observation identity/content、raw-source identity和logical physical row root/predecessor均first-winner，append以current-head CAS拒绝fork与orphan。
- repository在任何identity/hash/PIT/current selector前closed-world恢复全表，复核raw row/source、captured actor、canonical payload、identity/content/root/predecessor/header/ledger seals及`persisted_at == recorded_at`；双selector/header篡改不能隐藏坏行或重放旧head。
- direct save/raw、QuerySet update/delete、bulk create/update全部阻断；historical exact与logical current分离，final inactive或expired observation不回退旧记录。`0040_physical_account_row_observation_ledger`仅CreateModel、zero-seed，无RunPython/RunSQL，不回填SimulatedAccount历史行。
- 账本固定unknown owner、inactive/evidence-only/must-not-execute；不接SimulatedTrading adapter、provenance签发、owner assignment或Broker execution identity。


- Django 5.2 `--no-migrations` SQLite component `21 passed`；Account `makemigrations --check --dry-run`为`No changes detected`；增量mypy `0 regressions`，ruff、Black/isort、architecture（2777 files / 0 violations）与diff-check通过。
- 真实0040 migrate/rollback、PostgreSQL双事务root/predecessor race、SimulatedTrading typed provider/composition和生产staff actor未验证；无exact owner provenance receipt时assignment继续零写，总闸不变。

### 2026-08-13：Account owner-assignment provenance receipt Domain 合同

- 新增单一closed discriminated Account receipt，统一封存`creation / manual_reclaim / migration`三类claimant-side provenance；共享identity、物理row、clock、hash和successor规则，只由branch invariant映射固定artifact type与语义，避免三套类型漂移。
- receipt精确绑定Account-owned `physical_account_row_observation`的owner/type/id/version/identity/content hash、row validity，以及Account字符串identity和underlying整数row identity；可选helper会对完整Physical observation做exact重验。
- creation/manual reclaim为authoritative claimant声明，assigned owner必须等于claimant user；migration只允许当前human-staff reviewer声明`legacy_default`且assigned owner恒为None。它不追认`0013`执行者、first superuser/system user或当前row user为历史owner。
- issued/recorded/valid时钟与row有效期闭合，canonical identity/content hash、root/successor与PIT final过期不回退完成；固定`evidence_only + inactive + activation_available=false + must_not_execute=true`。第二人审批仍由后续owner-assignment Evidence workflow持有，不塞进claimant receipt形成伪两人制。


- provenance+physical-row Domain组合 `57 passed`；standalone strict mypy、ruff、Black/isort、architecture（2773 files / 0 violations）与diff-check通过。
- 尚无provenance receipt Application、append-only ledger、真实creation/manual-reclaim/migration签发入口/provider或与现assignment DTO的adapter；没有exact receipt时legacy/owner assignment继续Unavailable并零写，总闸不变。

### 2026-08-13：Account owner-assignment provenance receipt Application workflow

- 新增5字段ID-only签发命令，只接受receipt ID/version、closed provenance kind和physical observation ID/version；hash、账户、owner、row事实、actor、clock、validity与predecessor均由trusted owner source和server边界提供。
- exact-current Physical observation provider在同一repository cutoff首末双读；creation/manual-reclaim使用当前authenticated claimant，migration只允许当前human-staff legacy reviewer且不会声称owner。row source缺失、过期、替换或二读漂移均在append前fail closed。
- persisted wrapper封存原authenticated issuer，跨时钟first-winner仅允许同actor replay；logical receipt head与predecessor由repository派生并以append CAS闭合。historical exact PIT和full-selector closed-current inactive readers分离，superseded/expired final head不回退。
- Application复用Account assignment稳定错误taxonomy，只依赖Domain与注入Protocol，无ORM或跨App implementation import；所有receipt继续inactive/evidence-only/must-not-execute。


- provenance/physical Domain+Application组合 `75 passed`；增量mypy `0 regressions`，ruff、Black/isort与diff-check通过。
- 当前仅Protocol+pure fake；append-only provenance ledger、真实physical row owner provider/composition、认证签发入口和assignment consumer adapter仍未完成。`0013`没有逐账户receipt，legacy路径继续Unavailable/零写。

### 2026-08-13：SimulatedTrading simulated-account row source Domain 合同

- 新增SimulatedTrading-owned immutable row source，固定owner/type/schema并精确封存source ID/version、canonical Account字符串identity、underlying整数row identity，以及nullable row user、原始account type/active、created/updated时钟；字符串与整数不做cast。
- owner assignment state固定unknown，不携带owner/provenance claim；当前user、`0013`默认回填、staff/system标记或mutable row状态不能由本合同升级为Account owner evidence。
- observed/recorded、source validity与TTL进入canonical hash并取严格最早有效期；显式`is_present/is_tombstone`表达row删除，不用缺行或请求时钟伪造事实。successor绑定前序hash、同logical row、推进source version与时钟且row clock不倒退。
- PIT final source若inactive、tombstone或expired返回None且不回退旧版本；固定`evidence_only + inactive + activation_available=false + must_not_execute=true`，不直接实现Account consumer adapter或签发owner assignment。


- 纯Domain `29 passed`；standalone strict mypy、ruff、Black/isort、architecture（2780 files / 0 violations）与diff-check通过。
- 尚无Application capture、append-only source ledger、覆盖所有SimulatedAccount create/update/delete路径的事务性writer、Account adapter/composition或历史backfill；禁止用`str(pk)`、`updated_at`、请求`now()`、临时hash/TTL冒充本source，总闸不变。

### 2026-08-13：SimulatedTrading simulated-account row source Application workflow

- 新增6字段ID-only capture selector，只接受source ID/version、canonical Account字符串identity与underlying整数row identity；hash、nullable row user、raw account type/active/row clocks、actor、validity和predecessor均来自typed owner observation与server边界。
- consumer-owned raw observation必须已经携带owner-issued observation ID/version/content hash、observed_at和source validity；Application只原样封存，不允许从`updated_at`、请求`now()`、ORM pk或临时JSON计算这些authority字段。
- capture在单一repository cutoff首末双读raw observation，server human-staff actor绑定first-winner；logical head/predecessor由repository派生并交给append CAS。historical exact PIT与closed-current reader分离，final inactive、tombstone或expired不回退旧source。
- Application只依赖SimulatedTrading Domain与注入Protocol，无ORM或跨App implementation import；结果继续unknown-owner/inactive/evidence-only/must-not-execute。


- Domain/Application组合 `47 passed`；增量mypy `0 regressions`，ruff、Black/isort、architecture（2779 files / 0 violations）与diff-check通过。
- 当前仅Protocol+pure fake；append-only source ledger、统一覆盖create/update/delete的owner writer、production adapter/composition和Account physical observation映射仍未完成，任何provider缺失必须Unavailable/零写。

### 2026-08-13：Account owner-assignment provenance receipt append-only ledger

- 新增单表strict codec/model/repository，完整封存receipt identity/content、physical-row exact binding、claimant/issuer、authority/header/ledger与authoritative persisted clock seals；issuer必须与Domain claimant逐字段一致。
- 私有UOW与exact insert claim阻断direct save、raw save、update/delete、bulk路径；`(receipt_id, receipt_version)` first-winner、每`receipt_id`单root、每predecessor单successor，并以repository CAS闭合相邻链。
- 所有winner/exact/PIT/current与append冲突恢复均先closed-world恢复全表canonical payload和冗余seals，再按Domain selector过滤。current读取返回最终recorded successor，即使其已过期也不回退旧receipt。
- `0041_account_owner_assignment_provenance_receipt_ledger`只含`CreateModel`，zero-seed且无`RunPython/RunSQL`；迁移ModelState与live model逐字段、index、constraint同构验证通过。

验证与剩余边界：

- Django 5.2隔离组件 `10 passed`；既有provenance Domain/Application回归 `50 passed`；standalone strict mypy三生产文件0 issues，ruff、Black/isort、architecture（2782 files / 0 violations）与diff-check通过。
- PostgreSQL双事务root/predecessor race、真实`0041` migrate/rollback、production physical-row provider/composition、认证签发入口及assignment consumer adapter仍未完成；账本固定inactive/evidence-only，`0013`历史默认user不得回填或自动签发，总执行闸不变。

### 2026-08-13：SimulatedTrading simulated-account row source append-only ledger

- 新增SimulatedTrading owner单表strict codec/model/repository，封存nullable row user、raw account type/active/presence/tombstone、row/source/TTL clocks，以及identity/content、actor、row-fact、header/ledger与persisted-clock seals。
- 私有UOW/exact insert claim阻断direct/raw save、update/delete和bulk路径；`(source_id, source_version)`first-winner、完整logical-row selector单root、每predecessor单successor，并以current-head CAS闭合相邻revision。
- winner/exact/PIT/current和append冲突恢复均先closed-world恢复全表后再过滤；final inactive/tombstone/expired head不回退。`0021`仅`CreateModel`、zero-seed且无`RunPython/RunSQL`，migration state与live model同构。

验证与剩余边界：

- Django 5.2隔离组件 `3 passed`；既有Domain/Application回归 `47 passed`；standalone strict mypy三生产文件0 issues，ruff、Black/isort、architecture（2785 files / 0 violations）与diff-check通过。
- PostgreSQL双事务race、真实0021 migrate/rollback、统一覆盖SimulatedAccount create/update/delete的owner writer与raw observation provider未完成，因此production ledger保持zero-seed。下一可诚实阶段是owner侧Account physical-row provider：只能消费本ledger exact/current事实，空账本稳定返回None，不能从mutable ORM row临时发明hash/clock/validity。

### 2026-08-13：SimulatedTrading owner-side Account physical-row provider

- 新增owner-side read-only adapter：同一PIT先按`source_id/source_version`读取first winner，再按完整logical-row selector读取最终head；只有两者exact相等且source仍present、非tombstone、active、未过期时，才逐字段无改写映射为Account consumer DTO。
- final bad/expired successor、missing winner/head或winner已被supersede均返回None，不回退旧source；selector被owner repository替换时稳定报corruption。adapter不暴露append/UOW，也不从`SimulatedAccountModel.pk/updated_at`、请求clock或现场JSON发明authority字段。
- composition保留在SimulatedTrading owner侧，避免Account反向import SimulatedTrading形成app cycle；当前zero-seed ledger下provider诚实返回None，Account capture继续零写。

验证与剩余边界：

- provider pure tests `3 passed`；ruff、py_compile、architecture（2786 files / 0 violations）通过。
- owner raw observation/outbox与全create/update/delete事务writer仍未完成，故尚无production source rows；真实composition启动回归因本隔离环境缺Celery未执行。总执行闸与所有inactive权限保持不变。

### 2026-08-13：SimulatedTrading raw account-row observation Domain

- 新增 owner-owned immutable raw observation：精确封存 observation id/version/hash、物理row PK、nullable row user、原始account type、active/presence/tombstone、row create/update clock、owner observed clock与validity；固定`evidence_only/inactive/must_not_execute`，不声明账户owner或执行权限。
- root/successor合同要求同一observation id、row PK和row created clock，version、row updated与observed clock单调推进并精确绑定predecessor hash。PIT resolver返回最终可知raw head；最终tombstone/inactive仍保留为raw事实，最终过期则返回None且不回退旧head。
- 本阶段不把请求clock、consumer `recorded_at/TTL`或mutable ORM `updated_at`冒充owner issuance，也不从既有行自动回填。consumer source v1虽然读取raw `content_hash`，但尚未把它封进source envelope；后续必须新增source v2精确绑定raw hash，禁止静默改写v1。

验证与剩余边界：

- pure Domain tests `23 passed`；strict mypy、ruff、Black/isort、py_compile与architecture（2787 files / 0 violations）通过。
- owner Application、append-only raw ledger、exact-current provider/outbox，以及覆盖repository/gateway/portfolio writer、position valuation反写、Admin、management与delete tombstone的同事务writer均未完成；production source ledger继续zero-seed，总闸不变。

### 2026-08-13：SimulatedTrading raw account-row observation Application

- 新增 owner Application append/read contract：future owner writer只可提交exact Domain observation；`observation_version`固定承担owner transaction/outbox event identity，重试复用同version、另一已提交mutation必须使用新version。没有HTTP散乱row/hash/clock command。
- persisted envelope独立封存repository authoritative `recorded_at`，不修改owner `observed_at/valid_until/content_hash`。record use case以单一server clock完成identity first-winner、logical-head predecessor CAS、root/successor校验及append返回exact复核。
- exact PIT与closed-current read分离：tombstone/inactive可作为raw历史事实读取；current必须exact winner等于logical final head，superseded或final expired均None且不回退。

验证与剩余边界：

- Domain/Application组合 tests `31 passed`；strict mypy、ruff、Black/isort、py_compile与architecture（2788 files / 0 violations）通过。
- 当前仅Protocol+pure fake；append-only raw ledger、owner exact adapter/source v2 raw-hash binding与全writer同事务outbox仍未完成，production继续zero-seed且总闸不变。

### 2026-08-13：SimulatedTrading raw account-row observation ledger

- 新增strict codec、无mutable-row FK的单表append-only ledger与Application Repository实现；canonical payload、identity/content、fixed authority、row/clock、record/ledger及persisted-clock seals均在restore时闭合校验。
- private UOW/exact insert claim阻断instance/queryset/bulk/raw写删旁路；identity first-winner、每`(observation_id,row_pk)`单root、predecessor单successor与CAS完成。所有read先closed-world恢复全表再做selector/PIT，最终tombstone/expired logical head不回退旧版本。
- `0022`为schema-only、zero-seed单CreateModel迁移，无RunPython/RunSQL；UTC codec把等价offset统一为canonical `Z`，`recorded_at==persisted_at`由DB constraint与restore双重校验。

验证与剩余边界：

- Django 5.2 isolated component tests `5 passed`；codec/repository strict mypy、ruff、Black/isort、py_compile、migration state与architecture（2791 files / 0 violations）通过。
- PostgreSQL并发first-winner、真实0022 migrate/rollback、raw owner exact provider/source v2和全部账户writer同事务outbox仍未完成；账本保持zero-seed，既有行不回填，总闸不变。

### 2026-08-13：SimulatedTrading raw-bound account-row source v2 Domain

- 新建与v1完全隔离的`simulated_account_row_v2 / simulated-account-row.v2`合同；不改v1 canonical payload、hash或ledger，v1 consumer不会误收v2。
- v2显式封存raw observation的固定owner/type/schema、ID/version、identity/content hash、observed/valid clock和raw predecessor hash，全部进入source content hash。
- source ID/version强制等于raw observation ID/version，`observed_at`和`source_valid_until`强制原样绑定raw clock，`valid_until`只能取raw validity与server TTL的最早时点，禁止identity alias和请求时钟洗白。
- v2 root要求source与raw predecessor均为None；successor同时绑定前一v2 source content hash与前一raw observation content hash，两条CAS链不混用。PIT final inactive、tombstone或expired均不回退旧source。

验证与剩余边界：

- pure Domain tests `41 passed`；standalone strict mypy、ruff、Black/isort与architecture（2793 files / 0 violations）通过。
- 当前仅Domain；Application capture/exact-current raw revalidation、独立0023 zero-seed ledger、owner adapter、Account v2 consumer和全writer同事务outbox仍未完成。不允许v2查不到时fallback v1，生产仍zero-seed，总闸不变。

### 2026-08-13：SimulatedTrading raw-bound account-row source v2 Application

- 新增v2独立ID/hash-only capture；command只接受source/raw同源ID/version、expected raw content hash和Account/underlying选择子，row payload、hash、clock、validity与predecessor均不由caller提供。
- consumer-owned raw DTO会重建owner Domain observation，闭合固定owner/type/schema、identity/content/predecessor hash、row facts与owner clocks；provider只能返回exact identity/hash且等于logical final raw head的PIT事实。
- capture以单一server cutoff首末双读raw owner source，在私有UOW内处理first-winner、source logical head与predecessor CAS；root/successor同时检验source链与raw链相邻性。
- historical exact与current读面分离；current不仅要求source为final head，还会重读其封存raw identity/hash并要求raw仍为final head。raw已前进、source投影滞后、tombstone、inactive或expired均fail closed且不回退。

验证与剩余边界：

- Domain/Application组合 `56 passed`；standalone strict mypy、ruff、Black/isort与architecture（2793 files / 0 violations）通过。
- 当前仅Protocol+pure fake；0023 zero-seed ledger、raw owner adapter、Account v2 provider/composition和全writer同事务outbox仍未完成。v1仅保留historical兼容，不得作current fallback，总闸不变。

### 2026-08-13：SimulatedTrading raw-bound account-row source v2 ledger

- 新增独立strict codec、无v1/raw外键的单表append-only model与Application Repository实现；canonical payload与DB header双写闭合，raw binding、row fact、logical binding、clock、record与ledger seals全部restore重验。
- private UOW/exact insert claim阻断instance/raw、QuerySet update/delete和bulk create旁路；source identity、raw binding、logical root与predecessor均first-winner，append用current-head CAS拒绝fork/orphan。
- winner/exact/PIT/current和IntegrityError恢复都先closed-world恢复完整v2表，再按Domain selector过滤；无关行或双selector篡改不能隐身。final tombstone/inactive/expired logical head不回退。
- `0023_simulated_account_row_source_v2_ledger`仅`CreateModel`，依赖0022，zero-seed且无`RunPython/RunSQL`；不Alter/复用0021，不回填v1或mutable account rows。

验证与剩余边界：

- Django 5.2 isolated component `5 passed`；Domain/Application回归 `56 passed`；codec/repository strict mypy、ruff、Black/isort、architecture（2796 files / 0 violations）与module-cycle（206 edges / 0 cycles）通过。
- PostgreSQL并发race、真实0023 migrate/rollback、raw-ledger owner adapter、Account v2 consumer/provider和全writer同事务outbox仍未完成；production v2账本保持zero-seed，v1不作current fallback，总闸不变。

### 2026-08-13：SimulatedTrading raw observation → source v2 owner provider

- 新增owner-side只读adapter：在同一PIT先取raw observation identity first winner，再取`(observation_id, row_pk)` logical final head；只有两者exact同一record才继续。
- observation ID/version/content hash/row PK与recorded/observed/valid clocks逐项闭合，无改写映射为v2 consumer DTO；tombstone作为owner raw事实可读，missing、superseded、expired或future cutoff返回None且不回退。
- raw ledger的type/selector/closed-world腐败稳定翻译为v2 corruption；composition仅构造read-only provider，不暴露`append/atomic/now`，不构造Capture或writer graph。

验证与剩余边界：

- owner provider unit tests `8 passed`；strict mypy、ruff、Black/isort、architecture（2798 files / 0 violations）与module-cycle（206 edges / 0 cycles）通过。
- raw ledger与v2 source ledger均仍zero-seed；Account v2 consumer/provider、production canonical account selector与全writer同事务raw outbox仍未完成，因此provider当前诚实fail closed，总闸不变。

### 2026-08-13：Account physical-row observation v2 Domain

- 新增独立`physical_account_row_observation_v2`/`physical-account-row-observation.v2`，不修改或fallback既有v1；Account原样封存Simulated source v2与raw observation两层owner/type/schema、identity/content/predecessor hashes、知识时钟、有效期和present/tombstone事实。
- Domain重算source与raw两层canonical content hash，修复source v2此前仅校验raw hash格式、无法证明hash与封存行事实一致的缺口；root要求Account/source/raw三重predecessor均为空，successor逐层精确绑定前序hash。
- 三层时序与有效期固定为raw observed/valid、source recorded/effective valid、Account recorded/effective valid；final inactive、tombstone或expired均不回退旧active head，v1/v2类型替换fail closed。

验证与剩余边界：

- raw/source-v2/Account-v2 Domain回归`101 passed`；strict mypy、ruff、Black/isort与architecture（2799 files / 0 violations）通过。
- Account v2 Application、0042独立zero-seed ledger、Simulated owner-side provider与全writer同事务raw outbox仍未完成；既有provenance receipt仍只消费v1，执行总闸不变。

### 2026-08-13：Account physical-row observation v2 Application

- 新增ID/hash-only capture，用consumer-owned typed DTO完整接收source v2与raw observation headers/hashes/clocks/presence；provider分离`get_exact_final`与`get_exact_current`，前者允许terminal事实进入Account successor，后者只发布live decision read。
- Capture在同一Account server cutoff对source首末双读，first-winner replay绑定原actor，logical head派生三重predecessor并由repository CAS；exact PIT与full-observation closed-current reader分离，source/raw projection lag、substitution与final terminal均fail closed且不回退。
- Application保持零ORM/零跨App implementation import，不复用v1 DTO或table，也不提供任何执行权限。

验证与剩余边界：

- Account v2 Domain/Application pure tests `43 passed`；strict mypy、ruff、Black/isort通过。
- 0042独立zero-seed ledger、Simulated owner-side v2 provider/composition、production canonical selector和全writer同事务raw outbox仍缺；既有provenance v1与执行总闸不变。

### 2026-08-13：Account physical-row observation v2 ledger

- 新增独立strict codec、append-only model与closed-world repository；canonical payload与Account/source/raw/row/clock/actor/record/ledger冗余seals逐项复核，任何非目标行或selector header篡改也fail closed。
- private UOW/exact insert claim阻断direct save、update/delete、bulk/raw路径；identity first-winner、source binding、单root与单predecessor successor CAS由数据库约束和repository双层闭合，final terminal/expired head不回退。
- `0042_physical_account_row_observation_v2_ledger`仅CreateModel、zero-seed、无RunPython/RunSQL，不修改0040 v1表或历史行。

验证与剩余边界：

- Django 5.2 isolated SQLite component `2 passed`；Account v2 Domain/Application与owner provider pure回归`52 passed`；ruff、Black/isort、architecture（2805 files / 0 violations）通过。
- PostgreSQL并发race、真实0042 migrate/rollback、owner provider composition接入与全writer同事务raw outbox仍未完成；production账本保持zero-seed，provenance v1和执行总闸不变。

### 2026-08-13：SimulatedTrading source v2 → Account v2 owner provider

- 新增owner-side只读adapter：source v2 identity first winner必须与同PIT完整logical final head exact一致，才逐字段原样映射Account consumer DTO；ID/version/content hash、source/raw双层headers/link、row与三层时钟/validity均不改写。
- `get_exact_final`允许inactive/tombstone终态作为Account successor输入，`get_exact_current`仅对present、active、非tombstone、未过期head返回；missing、superseded、expired/future或projection substitution均None/Corruption且不回退。
- 独立composition仅构造read-only provider，不暴露source/raw ledger UOW、append、clock或Capture/writer graph；Account Application不import Simulated Infrastructure。

验证与剩余边界：

- owner provider unit tests `9 passed`；strict mypy、ruff、Black/isort、architecture（2805 files / 0 violations）与module-cycle（206 edges / 0 cycles）通过。
- source/raw/Account v2三账本仍zero-seed；production canonical account selector、Account composition wiring与全writer同事务raw outbox仍未完成，因此provider诚实返回None，总闸不变。

### 2026-08-13：SimulatedAccount raw mutation writer 安全前置

- raw Application新增typed physical-row mutation DTO与repository `database_alias/get_physical_row_head`契约；Django repository先closed-world恢复全账本，再跨opaque observation ID解析同一row的final head，防止新stream制造第二root。
- 新增transaction-bound writer：显式要求owner外层同DB alias事务，opaque observation ID作为稳定row stream、mutation version作为retry-stable event；create/update/delete分别构造present root、present successor与tombstone successor，并通过raw first-winner/predecessor CAS追加。
- 本批未接任何`SimulatedAccountModel`生产写入口、Admin、cascade或任务，未开启seed；缺owner外层transaction时稳定Conflict，不用post-save/on_commit或请求时钟伪造owner事实。

验证与剩余边界：

- raw Application/writer unit `11 passed`；Django 5.2 raw repository component `5 passed`；ruff、Black/isort通过。
- 上线前仍需一次性原子切换所有账户create/update/reset/delete、position valuation反写、gateway/portfolio、Admin、management与User cascade，并封死QuerySet/bulk/raw旁路；部分接入会让旧raw head被误报current，因此三账本继续zero-seed，总闸不变。

### 2026-08-13：Account v2 自动证据 recorder 语义修正

- Account physical-row v2不再复用v1 human-staff actor，改为独立fixed service recorder：`kind=service`、`is_automated=true`、`role=evidence_projector`；自动raw/source outbox无需伪造人工staff身份。
- Persisted envelope、strict codec、0042 model/migration与repository headers/seals统一改为`recorded_by`，recorder ID/service name/role/kind/automated状态全部进入recorder binding、record与ledger seal；DB fixed constraint拒绝human或非自动recording。
- 这只修正“谁记录技术证据”的provenance，不改变Account/source/raw owner、不声明owner assignment、不提升evidence-only/inactive权限，也不授予执行资格；v1人工actor合同保持不动。

验证与剩余边界：

- Account v2 Domain/Application pure `43 passed`、Django 5.2 component `2 passed`；strict mypy、ruff、Black/isort与diff-check通过。
- 0042仍为未部署zero-seed最终schema；production pipeline、canonical identity输入与全writer原子cutover仍未完成，总闸不变。

### 2026-08-13：SimulatedAccount 三账本 Evidence Pipeline 安全前置

- 新增未激活的Infrastructure pipeline，在调用方已经开启的同alias外层事务中固定按raw observation → source v2 → Account v2顺序投影；create/update/delete共用同一条编排，delete tombstone不会被降级成旧present版本。
- pipeline把raw observation ID/version/content hash原样交给source v2，再把source content hash原样交给Account v2；返回值逐阶段要求exact Domain type并重跑不变量，adapter替换对象稳定报corruption，不允许fallback v1。
- canonical-form Account namespace/string ID与underlying integer identity保持为显式`UnverifiedCanonicalAccountReference`，pipeline只校验shape及其与physical row selector闭合，绝不把typed input冒充Account owner authority，也不通过`str(pk)`或`int(account_id)`推导身份。pipeline不重复声明Account capture内部的service recorder，避免制造无法独立证明的provenance。

验证与剩余边界：

- pipeline unit `8 passed`；strict mypy、ruff、Black/isort、architecture（2807 files / 0 violations）与diff-check通过。缺外层事务时三阶段零调用；source失败不会调用Account阶段；每阶段返回对象替换均fail closed。
- 本批没有composition、model hook、Admin/cascade、任务或生产writer接线；typed canonical Account reference仍由未来Account-owner exact provider提供，当前不可由caller自报进入production。三账本继续zero-seed，总执行闸不变。

### 2026-08-13：Account owner-assignment claimant provenance receipt v2 Domain

- 新增独立v2 claimant receipt，固定绑定Account physical-row v2 owner/type/schema、ID/version/identity/content/predecessor、recorded/valid clock，以及source/raw content hashes、row user与active/present/tombstone事实；validator重新执行完整physical v2不变量并逐字段闭合，拒绝v1对象或仅格式正确的替代hash。
- `claimed_owner`与`legacy_default_claim`明确只是human claimant声明，不使用`authoritative`命名。creation要求claimant=claimed owner=live row user；manual reclaim只能claim claimant自己但不冒充旧row user；migration只能由human staff reviewer声明legacy default且owner保持空。
- 新签发只允许exact live row；terminal/expired head只保留历史审计语义并且不回退旧claim。receipt固定`evidence_only/inactive/must_not_execute`，不能发布authoritative identity；root/successor同时绑定receipt predecessor与相邻physical v2 row predecessor，issued/recorded clock必须推进。

验证与剩余边界：

- pure unit `22 passed`；strict mypy、ruff、Black/isort、architecture（2808 files / 0 violations）与diff-check通过。
- 本批仅Domain；ID/hash-only Application、0043 zero-seed ledger、独立staff approval evidence v2与authoritative canonical identity provider仍未完成，production pipeline不得接受caller自报身份，总闸不变。

### 2026-08-13：Account owner-assignment claimant provenance receipt v2 Application

- 新增严格6字段ID/hash-only issuance command，只接受receipt ID/version/kind与physical v2 observation ID/version/expected content hash；account、claimed owner、row payload、permission、validity和业务时钟全部由exact-current owner source、authenticated actor与server clock派生。
- issuance在repository UOW内用同一cutoff首末双读完整physical v2，重跑Account/source/raw三层hash与selector；creation/manual/migration actor矩阵在Application入口及Domain双重校验。first-winner replay绑定原authenticated actor与logical head，successor predecessor由repository head派生并交给append CAS。
- exact与closed-current reader均重新读取physical v2 exact-current head；upstream supersede、terminal、expiry或hash替换立即返回不可用/腐败，不回退v1或旧receipt。Application只签发claimant receipt，不发布authoritative Account identity。

验证与剩余边界：

- pure Application unit `9 passed`；strict mypy、ruff、Black/isort、architecture（2809 files / 0 violations）与diff-check通过。
- 本批仍只有Protocol+pure fakes；0043 zero-seed ledger、owner provider/composition、独立staff approval evidence v2与authoritative canonical identity provider仍未完成，production pipeline与writer cutover继续禁用。

### 2026-08-13：Account owner-assignment claimant provenance receipt v2 ledger

- 新增独立0043 append-only单表账本，strict codec封存完整physical/source/raw v2 row reference、claimant与authenticated issuer、fixed inactive authority、canonical payload、identity/content、row/actor/header/record/ledger seals和authoritative persisted clock；0043只CreateModel且zero-seed，不回填v1或mutable账户行。
- repository private UOW/exact insert claim阻断直接save、raw、update、delete与bulk路径；receipt identity first-winner、每receipt ID单root及每predecessor单successor由数据库unique与Application CAS共同闭合。root claim只绑定domain-separated logical receipt ID，不含候选content/version，竞争root必碰撞。
- exact/PIT/head与IntegrityError恢复均先按PK恢复并校验全表，再按canonical receipt selector和recorded cutoff分链；冗余ID/header双篡改不能隐藏successor并复活旧head。expired final successor不回退旧receipt。

验证与剩余边界：

- Django 5.2 isolated SQLite component `5 passed`，覆盖codec、first-winner/root/successor CAS、expiry no-fallback、全mutation guards、closed-world selector tamper与schema-only migration；migration/model state autodetect无漂移。strict mypy（隔离环境关闭Django第三方Any伪诊断）、ruff、Black/isort、architecture（2812 files / 0 violations）与diff-check通过。
- PostgreSQL双事务root/successor race与真实0043 migrate/rollback尚未验证；owner provider/composition、独立staff approval evidence v2与authoritative canonical identity provider仍未完成，production pipeline/writer继续禁用，总闸不变。

### 2026-08-13：Account owner-assignment staff approval evidence v2 Domain

- 新增独立v2 subject与staff approval evidence。subject持有并重新验证完整physical-row v2与claimant provenance receipt v2，只表示待审批claim；最终Evidence必须由不同actor ID且不同user ID的当前human staff approver签署，claimant receipt本身不会被提升成authority。
- `claimed_owner`经独立审批后才映射为`authoritative`且owner必须等于claimant；`legacy_default_claim`只映射为owner为空的`legacy_default`。Account字符串identity与underlying整数identity各有candidate-independent、domain-separated root claim，禁止双向多重映射。
- approval TTL可以缩短但不能延长两个upstream的最早有效期；Evidence successor精确绑定前序Evidence，并在physical或receipt推进时要求其predecessor精确闭合。最终过期或失效head不回退旧Evidence，固定`evidence_only/inactive/must_not_execute`。

验证与剩余边界：

- pure Domain unit `28 passed`；strict mypy、ruff、Black/isort、architecture（2813 files / 0 violations）与diff-check通过。
- 本批仅Domain；两阶段Application、0044 subject/evidence append-only账本、双向current provider与PostgreSQL并发尚未完成，因此production pipeline仍只能接收unverified canonical reference，全writer cutover与执行总闸保持禁用。

### 2026-08-13：Account owner-assignment staff approval evidence v2 Application

- 新增两阶段Application：注册命令只携带evidence、physical-v2与claimant-receipt-v2的ID/version/expected hash；审批命令只携带evidence ID/version与expected subject hash。账户、owner、权限、payload、approver和时钟均不能由caller提交。
- subject注册与staff审批都在repository UOW内使用同一server cutoff首末双读physical与receipt exact-current owner source。审批者由composition构造注入，必须human staff且actor ID/user ID均与claimant不同；换approver不得重放他人的first winner。
- 审批同时读取Account字符串identity与underlying整数identity两个logical head，必须双空或精确同一record；split head稳定报corruption。append用前序content hash CAS。历史exact reader与current reader分离；current还会重验双head及两个upstream final current，supersede/terminal/expiry不回退旧Evidence且无v1 fallback。

验证与剩余边界：

- Application unit `8 passed`，Domain+Application合跑`36 passed`；strict mypy、ruff、Black/isort、architecture（2814 files / 0 violations）与diff-check通过。
- 本批只有Protocol与pure fakes；0044 subject/evidence账本、数据库双root唯一约束、authoritative current provider/composition及PostgreSQL竞争测试仍缺，production pipeline和全writer cutover继续禁用。

### 2026-08-13：Account owner-assignment staff approval evidence v2 strict codec

- 新增独立strict codec，完整嵌套编码subject、physical-row v2、claimant provenance receipt v2与最终staff Evidence，不把上游对象压缩为caller提供的header/hash。decode会重建并重新执行三层physical与receipt/Evidence Domain不变量。
- 顶层与嵌套字段采用exact mapping/type、UTC `Z`与canonical encode→decode→encode相等校验；unknown key、非canonical datetime、bool/int替换以及physical/receipt/subject嵌套篡改均fail closed。

验证与剩余边界：

- codec unit `9 passed`；strict mypy、ruff、Black/isort与diff-check通过。
- 本批没有ORM/model/repository/migration；0044双表schema、双root DB约束、closed-world repository/component/PG race与authoritative provider仍未完成，不能把codec视为可签发或可查询账本。

### 2026-08-13：Account owner-assignment staff approval evidence v2 0044 schema

- 新增0044 schema-only双表：subject表封存完整canonical payload及physical/receipt exact headers；Evidence通过OneToOne PROTECT精确绑定subject，并封存approval、mapping、fixed authority、record与ledger seals。两表均使用私有UOW/exact insert claim，instance/QuerySet/bulk/raw update/delete路径固定阻断。
- Evidence root同时持有`account_root_claim_hash`与`underlying_root_claim_hash`，两列分别partial unique；successor必须两列均空并持有unique predecessor。DB check强制root/successor形态互斥、fixed v2 authority、staff approver与persisted clock；0044只有两项CreateModel且zero-seed。

验证与剩余边界：

- Django 5.2 isolated SQLite model/component `4 passed`，system check、ruff、Black/isort、architecture（2816 files / 0 violations）与diff-check通过。isolated设置刻意禁用migration modules，因此`makemigrations --check`只报告环境不支持、未作为no-drift证据。
- 本批没有repository；canonical payload/header/seal的restore、closed-world exact/PIT/双head链、IntegrityError恢复、真实0044 migrate/rollback与PostgreSQL四类竞争仍未验证，authoritative provider与production pipeline继续禁用。

### 2026-08-13：Account owner-assignment staff approval evidence v2 repository

- 新增Django repository，精确实现两阶段Application的8个Protocol方法。每次subject/evidence winner、exact/PIT、Account head、underlying head与append冲突恢复都先恢复全表canonical payload并逐列复核upstream/subject/approver/mapping/fixed authority/record/ledger seals和persisted clock，再按Domain selector分链；冗余header篡改不能隐藏successor。
- Account字符串identity与underlying整数identity分别构建完整单root链，验证predecessor存在、相邻successor、无fork/cycle/disconnect，逻辑head即使过期也不回退旧值。append要求两个方向的当前head精确相同并执行predecessor CAS；IntegrityError只在所有锚点恢复为exact candidate时幂等返回。
- 同步修正0044 migration的nested `Q` state表示，使migration state与当前两模型约束精确一致，不改变数据库约束语义或增加数据操作。

验证与剩余边界：

- Django 5.2 isolated models+repository component `9 passed`，完整Domain/Application/codec pure `45 passed`；ruff、Black/isort、architecture（2817 files / 0 violations）、migration state与diff-check通过。
- PostgreSQL双事务同Account、同underlying、交叉映射及同predecessor四类race、真实0044 migrate/rollback、authoritative current provider/composition仍未验证；因此账本zero-seed且production pipeline仍不得把caller reference视为权威，writer cutover继续禁用。

### 2026-08-13：Account authoritative mapping v2 read-only facade

- 新增Account Application只读facade：caller只能提交underlying namespace/id与aware PIT cutoff。facade先读Evidence v2最终underlying head，再委托既有current reader重验Account/underlying双head、physical-v2及claimant receipt-v2的最终current状态。
- 输出只包含canonical Account↔underlying mapping、approved owner与Evidence ID/version/content hash/validity；权限固定`identity_mapping_only`、`inactive`、`execution_allowed=false`。`legacy_default`、missing、superseded、terminal、expired或任一上游替换均返回None或稳定corruption，无v1/caller fallback。

验证与剩余边界：

- pure unit `11 passed`；strict mypy、ruff、Black/isort、architecture（2818 files / 0 violations）与diff-check通过。
- 本批不做production composition也不修改pipeline。首次create仍有硬循环：authoritative mapping依赖已存在physical-v2，而physical-v2 pipeline又需要canonical Account reference。在Account owner发布先于physical row的canonical identity allocation/creation artifact前，不得用`str(pk)`、caller自报或本facade自证解循环；production writer、pipeline与执行总闸保持禁用。

### 2026-08-13：Account canonical creation allocation/binding Domain

- 新增Account-owned `CanonicalAccountCreationAllocation`：在physical row存在前由server allocator保留opaque canonical Account ID。自助请求者必须是authenticated human `account_creator`且与requested row user一致；allocation不包含尚未存在的underlying row ID，request fingerprint只用于幂等，不得生成Account ID。
- 新增一次性`CanonicalAccountCreationBinding`：完整重验allocation与Physical-v2 live root，强制Account label、underlying row、row user、raw account type逐项一致，并产生candidate-independent Account/underlying双claim hash。非root、terminal、过期allocation或任一替换均拒绝。
- allocation固定`identity_allocation_only`，binding固定`identity_binding_evidence_only + pending_owner_approval`；两者都是`inactive`、`activation_available=false`、`must_not_execute=true`，不代替后续claimant声明、独立staff owner approval或执行激活。

验证与剩余边界：

- pure Domain unit `5 passed`；strict mypy、ruff、Black/isort、architecture（2819 files / 0 violations）与diff-check通过。
- 本批仅Domain，既有Physical-v2 canonical payload尚未封存allocation exact header，claimant creation receipt也未绑定creation binding。必须继续完成ID-only Application、allocation/binding append-only ledger、source/Physical/receipt新schema及全writer同alias原子cutover；在此之前现pipeline仍不得接受unverified caller reference，三账本zero-seed与执行总闸不变。

### 2026-08-13：Account canonical creation allocation/binding Application

- allocation命令仅携带allocation ID/version、request fingerprint和业务account type，不接受canonical Account ID、user、clock或权限。authenticated requester、opaque Account ID generator、allocator service、authoritative clock与validity TTL全部由composition注入；`(requester, fingerprint)` first-winner可跨时钟幂等重放，identity或request替换稳定conflict。
- binding命令仅携带binding、allocation与Physical-v2的ID/version/expected hash。用例在同一server cutoff首末双读exact-current-unconsumed allocation与exact-final Physical-v2 root，先核对allocation/Account/underlying/physical四个唯一锚，再用四锚幂等append；已消费allocation、source漂移、selector替换或不同first winner均fail closed。

验证与剩余边界：

- Domain+Application pure unit `9 passed`；strict mypy、ruff、Black/isort、architecture（2820 files / 0 violations）与diff-check通过。
- 本批仅Application Protocol与pure fakes；无ORM/ledger/composition，也未把allocation exact header纳入Physical-v2 canonical schema或把creation binding纳入claimant receipt。在后续新schema、allocation/binding账本及全writer同alias原子cutover前，现pipeline、production writer与执行总闸保持禁用。

### 2026-08-13：Account canonical creation strict codec

- Allocation codec完整编码/解码requester、allocator service、Account identity、request fingerprint、fixed authority、时钟及identity/content hashes；Binding codec嵌套完整Allocation与Physical-v2 canonical payload，解码时重建并重跑两层Domain不变量，不把上游压缩为caller提供的hash。
- 顶层及嵌套对象使用exact keys/types、UTC `Z`与encode→decode→encode canonical相等校验；unknown/missing key、bool伪int、非canonical clock、nested allocation/physical/claim/seal替换均fail closed。

验证与剩余边界：

- codec unit `12 passed`；strict mypy、ruff、Black/isort与diff-check通过。
- 本批无ORM/model/repository/migration/composition；0045 allocation/binding schema、closed-world repository/component、Physical-v2 allocation seal、claimant creation binding与全writer原子cutover仍缺，pipeline和执行总闸保持禁用。

### 2026-08-13：Account canonical creation 0045 schema

- 新增0045 schema-only双表：Allocation表封存canonical payload、requester/allocator、fixed authority及identity/content/record/ledger seals；Binding表以OneToOne PROTECT唯一消费allocation，并封存完整canonical payload、Physical root header、binder及对应seals。两表都使用private UOW/exact insert claim，instance/QuerySet/bulk/raw update/delete路径固定阻断。
- DB约束阻断allocation identity、canonical Account ID、`(requester actor/user, request fingerprint)`重复；Binding阻断allocation、Account claim、underlying claim和Physical content重放。fixed authority、self-service user一致、service role与`persisted_at == allocated_at/recorded_at`时钟封印也下沉到DB check。

验证与剩余边界：

- Django 5.2 isolated model/component `3 passed`，覆盖private claim/mutation guards、关键unique/check与0045 migration state/zero-seed；py_compile、ruff、Black/isort、architecture（2822 files / 0 violations）与diff-check通过。
- 0045只有两项CreateModel，无RunPython/RunSQL。本批尚无repository；canonical payload/header/seal restore、closed-world exact/current/first-winner、IntegrityError exact replay、真实migrate/rollback与PostgreSQL同allocation/Account/underlying/Physical竞争仍未验证，Physical allocation seal、claimant binding和pipeline/writer保持禁用。

### 2026-08-13：Account canonical creation repository

- 新增Django repository，精确实现Application全部Protocol：allocation identity/request/exact/current-unconsumed/append与binding identity/any-four-anchor/exact/append。每次读取、append前冲突复原都先恢复全表Allocation与Binding canonical payload，重建Domain后逐列核对requester/recorder/fixed/clock/hash/seals及OneToOne关系，再做PIT/selector。
- current-unconsumed只在exact allocation已记录、未过期且全账本中没有任一binding消费时返回；最终消费/过期不回退。append使用同DB alias事务、private UOW/exact claim及savepoint；IntegrityError仅在所有唯一锚恢复为exact candidate时幂等返回，否则稳定conflict。Binding append同时重验allocation仍current-unconsumed且allocation/Account/underlying/Physical四锚未被占用。

验证与剩余边界：

- Django 5.2 isolated models+repository component `9 passed`，其中repository `6 passed`，覆盖roundtrip/request/exact/PIT、consume no-fallback、four anchors、allocation/binding first-winner、header/canonical tamper及双表rollback。strict mypy（隔离follow-imports）、ruff、Black/isort、py_compile、architecture（2823 files / 0 violations）与diff-check通过。
- PostgreSQL双事务同allocation identity、request idempotency、Account claim、underlying claim、Physical root及同一消费竞争、真实0045 migrate/rollback尚未验证。更重要的是，现有Physical-v2未封存allocation exact header，claimant creation receipt未封存binding，因此账本zero-seed且pipeline/production writer/执行总闸继续禁用。

### 2026-08-13：Account allocated Physical-v3 creation-root Domain

- 新增独立`AllocatedPhysicalAccountRowObservationV3`，以组合而非修改/继承v2的方式完整封存exact `CanonicalAccountCreationAllocation`与exact `PhysicalAccountRowObservationV2`。固定owner/type/schema、`evidence_only/inactive/must_not_execute`，不改动0042、0045的既有payload或hash。
- 本批只定义creation-root分支：`identity_anchor_kind=creation_allocation`，不存在binding字段；inner Physical-v2、source-v2及raw observation的predecessor必须全空，row必须live/present/non-tombstone。Account label、underlying namespace、row user和raw account type必须逐项与allocation一致，recorded/valid时钟取allocation、Physical与Account TTL的严格交集。
- identity/content hash封存完整nested allocation与Physical-v2 canonical payload，非格式正确的header替代；PIT helper在recorded前/有效期后返回None且无fallback。root可先于durable Binding-v2产生，因此解除“Physical要封存allocation，Binding又在Physical之后产生”的循环。

验证与剩余边界：

- pure Domain unit `28 passed`；strict mypy、ruff、Black/isort、architecture（2824 files / 0 violations）与diff-check通过。
- 本批不定义update/delete successor，因为它们必须先依赖尚未实现的durable `CanonicalAccountCreationBindingV2`；也尚无Application/codec/ledger/provider。旧Physical-v2/claimant receipt-v2/staff Evidence-v2仅作历史或nested技术证据，不做authoritative fallback；pipeline、production writer与执行总闸保持禁用。

### 2026-08-13：Account durable canonical creation Binding-v2 Domain

- 新增独立`CanonicalAccountCreationBindingV2`，完整持有并重验exact allocation v1与exact allocated Physical-v3 creation root，不复用0045短TTL Binding-v1。Account/underlying双claim、root v3 identity/content、inner Physical-v2、source-v2及raw observation content hashes、binder service及签发时钟全部进入canonical hash。
- Binding-v2只要求在`recorded_at`时allocation和root v3已记录且未过期；提交后不发布`valid_until/current`能力，Account ID↔underlying row的耐久一一映射不因上游短TTL而失效或允许复用。决策当前性仍由当前Physical-v3与后续owner Evidence-v3判定。
- root allocation、Account label、underlying ID、row user/type、v3/v2/source/raw hash及双claim任一替换都fail closed。固定`identity_binding_evidence_only/inactive/bound_pending_owner_approval/unknown`、`activation_available=false`、`must_not_execute=true`，不构成owner approval或execution authority。

验证与剩余边界：

- pure Domain unit `10 passed`；strict mypy、ruff、Black/isort、architecture（2825 files / 0 violations）与diff-check通过。
- 本批仅Domain，无Application/codec/model/repository/migration/provider；Physical-v3 update/delete successor尚未实现。旧Binding-v1仅保留为创建时兼容/审计合同，不得用作durable update/delete anchor或自动升级旧receipt/Evidence-v2；pipeline/writer/执行总闸保持禁用。

### 2026-08-13：Account durable canonical creation Binding-v2 Application

- 新增ID/hash-only binding用例：命令只携带binding、allocation与allocated Physical-v3 root的ID/version/expected hash，不接受Account/underlying claim、binder、clock、payload或权限。Account exact-current-unconsumed allocation与Physical-v3 exact-final root均由owner provider读取。
- 用例以单一server cutoff在原子边界前后双读两个upstream，要求allocation、root、Account/underlying双claim以及v3/v2/source/raw全部hash逐项一致；server service binder与repository authoritative clock构造candidate，identity first-winner和allocation/Account/underlying/root四锚共同闭合幂等与冲突。
- exact reader只按`recorded_at <= as_of`发布永久identity-binding evidence的历史可知性，不用已过期allocation/root回退，也不把`inactive/bound_pending_owner_approval`解释为current owner或execution authority。旧0045 Binding-v1不进入本Protocol，也没有v1 fallback。

验证与未完成：

- Domain+Application纯测试`29 passed`；ruff、Black/isort、strict mypy、architecture（2826 files / 0 violations）与diff-check通过。
- 本批仅Application Protocol与pure fakes；durable Binding-v2独立codec/ledger/provider、跨0045 Binding-v1与Binding-v2的一次性allocation消费约束、Physical-v3 Application/账本、claimant receipt-v3、staff Evidence-v3及全writer同alias原子cutover仍缺。pipeline、production writer与执行总闸保持禁用。

### 2026-08-14：Account allocated Physical-v3 creation-root Application

- 新增ID/hash-only creation-root capture：命令只携带v3 observation、allocation与Physical-v2的ID/version/expected hash，不接受Account/underlying identity、row facts、TTL、clock、recorder或nested payload。
- 首次append以单一server cutoff双读exact-current-unconsumed allocation与exact-final Physical-v2 root，并在repository UOW内复核identity winner与完整allocation/Account/underlying/Physical root anchors；独立fixed automated `allocated_physical_creation_projector` recorder避免把技术投影冒充canonical binder。
- winner replay先校验命令全部selectors、projector和logical head，不再要求allocation仍未消费或upstream仍live；因此同一create事务后续Binding-v2消费allocation后，Physical-v3幂等重试仍能返回原winner。exact PIT与closed-current严格要求exact hash/head，过期或替换不回退v2或旧root。

验证与未完成：

- Physical-v3 Domain/Application、Binding-v2 Domain/Application组合纯测试`61 passed`；ruff、Black/isort、strict mypy、architecture（2827 files / 0 violations）与diff-check通过。
- 本批仅Application Protocol与pure fakes；0046 Physical-v3 root ledger、0047跨Binding-v1/v2统一consumption claim、durable Binding-v2 ledger/provider、Physical-v3 update/delete successor、receipt/Evidence-v3与全writer同alias原子cutover仍缺。pipeline与执行总闸保持禁用。

### 2026-08-14：Account durable canonical creation Binding-v2 strict codec

- 新增独立Binding-v2 strict codec，完整嵌套allocation、allocated Physical-v3 root及其Physical-v2/source/raw canonical payload与service binder；不把格式正确的ID/hash投影当作上游对象，也不复用0045 Binding-v1 codec/schema。
- 顶层与每层nested payload均执行exact keys/types、UTC `Z`、bool伪int拒绝、Domain重建和encode→decode→encode canonical相等；任一allocation/root/physical/source/raw/claim/recorder/clock/fixed authority/hash替换都fail closed。

验证与未完成：

- codec unit `48 passed`；ruff、Black/isort、strict mypy与diff-check通过。
- 本批没有model/repository/migration/provider；0047统一consumption claim与Binding-v2 ledger、跨v1/v2并发、真实migrate/rollback仍缺，codec不得被视为可签发或可消费allocation的账本。

### 2026-08-14：Account allocated Physical-v3 creation-root 0046 ledger

- 新增独立0046 schema-only单表账本，完整封存nested allocation + Physical-v2/source/raw canonical payload与独立`allocated_physical_creation_projector` recorder；identity、allocation、Account、underlying与Physical root五类锚分别由DB unique和domain-separated claim hash防重。
- model使用private non-nestable UOW、exact insert claim及instance/QuerySet/bulk/raw mutation/delete阻断；repository在winner、head、exact/PIT与IntegrityError恢复前先restore全表，逐列复核canonical/header/allocation/physical/projector/fixed/clock/record/ledger seals。冗余Account或selector header被SQL篡改时不能隐藏坏root。
- root-only CAS拒绝predecessor；logical head在过期后仍保持最终root，不回退或生成第二root。`persisted_at == recorded_at`由DB check与restore共同封印；0046仅CreateModel且zero-seed，不改0042/0045 canonical bytes或回填mutable row。

验证与未完成：

- Django 5.2 isolated component `4 passed`，覆盖roundtrip/first-winner/PIT、完整五锚head、私有UOW/写删改旁路、closed-world header tamper以及migration字段/constraint/index同构与zero-seed；ruff、Black/isort、py_compile、隔离strict mypy、architecture（2831 files / 0 violations）及diff-check通过。
- PostgreSQL五锚并发、真实0046 migrate/rollback与全项目回归尚未验证。更关键的0047统一consumption claim + Binding-v2 ledger仍缺，因此0046只提供创建根证据，不消费allocation，不允许pipeline/production writer或执行总闸开启。

### 2026-08-14：Account canonical creation unified Consumption Claim Domain

- 新增Account-owned统一消费合同，服务Binding-v1与Binding-v2共享allocation消费与Account/underlying/Physical排他。Claim完整持有并重验exact allocation与exact consumer，但canonical payload只嵌完整allocation及非递归consumer ref，避免claim↔consumer hash循环。
- 分支矩阵固定：v1 consumer必须是exact 0045 Binding-v1且`physical_v3_root_content_hash=None`；v2 consumer必须是exact durable Binding-v2且root hash精确等于其allocated Physical-v3 creation root。两分支均重算Physical-v2 hash、Account/underlying raw keys与candidate-independent claim hashes。
- claim与consumer强制使用同一`recorded_at`，allocation在该时点必须有效；固定`evidence_only/inactive/must_not_execute`，只证明一次性消费与永久mapping anchors，不构成owner approval、current physical状态或execution authority。

验证与未完成：

- pure Domain unit `30 passed`；strict mypy、ruff、Black/isort、architecture（2832 files / 0 violations）与diff-check通过。
- 本批仅Domain；strict codec、0047 expand schema、v1 dual-write/backfill审计、Binding-v2 repository与0048 NOT NULL contract仍缺。生产是否zero-seed尚未逐alias验证，不能据本地fresh migration假设空表或直接启用v2 writer。

### 2026-08-14：Account canonical creation unified Consumption Claim strict codec

- 新增strict codec，完整decode nested allocation；consumer因claim canonical只持非递归ref，由repository先按ref恢复完整Binding-v1/v2，再以`decode(payload, consumer=...)`注入并逐项核对owner/type/schema/id/version/identity/content hash。
- 顶层、allocation与consumer ref均使用exact keys/types、UTC `Z`、固定false/true语义与encode→decode→encode canonical相等；unknown/missing、bool伪int、generation/consumer替换、Account/underlying/Physical/root/clock/hash篡改均fail closed。

验证与未完成：

- codec unit `32 passed`；strict mypy、ruff、Black/isort与diff-check通过。
- 本批无model/repository/migration；0047 expand、closed-world consumer恢复、v1 dual-write/backfill与0048 contract仍缺，不构成跨版本数据库排他证明。

### 2026-08-14：Account canonical creation consumption 0047 expand schema

- 新增0047纯expand migration：创建统一Consumption Claim与durable Binding-v2两张append-only表，并只给旧Binding-v1添加nullable `consumption_claim` OneToOne PROTECT FK。migration仅`CreateModel + CreateModel + AddField`，无RunPython/RunSQL、无回填且不启用v2 writer。
- Claim表以allocation OneToOne、Account raw key、underlying raw key、Physical-v2 hash及v2条件Physical-v3 root hash提供跨generation原始锚唯一性；branch DB check固定v1无root/v2有root，fixed authority与`persisted_at == recorded_at`下沉数据库。完整claim authority字段与allocation/consumer/fixed/record/ledger seals预留给closed-world repository。
- Binding-v2表以Claim OneToOne、allocation FK、0046 creation-root OneToOne闭合，完整封存v3/v2/source/raw hashes、Account/underlying claims、service binder与fixed/persisted clocks；model及两表均使用private UOW/exact insert claim和全mutation/delete guard。

验证与未完成：

- Django 5.2 isolated new+0045 component `6 passed`，覆盖schema state与migration字段/constraint同构、zero-seed、private guard、cross-anchor unique、branch/clock DB check及旧v1 nullable expand；ruff、Black/isort、py_compile、architecture（2834 files / 0 violations）与diff-check通过。
- nullable expand不是生产排他证明：v1 repository尚未dual-write统一Claim，既有0045数据尚未逐alias盘点或backfill，Binding-v2 repository尚未实现，0048 NOT NULL contract与PostgreSQL v1/v2交叉竞争仍缺。旧v1和新v2 writer都保持禁用，pipeline/执行总闸不变。

### 2026-08-14：Account canonical creation unified Claim Application workflows

- Binding-v1保持既有ID/hash-only命令和Domain/codec bytes不变；两代Consumption Claim身份都由exact allocation identity与consumer generation确定性派生，不接受caller任选claim token。两条路径都先读取并验证Binding+Claim first-winner，再访问current-unconsumed上游，确保allocation已消费或上游已过期后仍可精确重放原winner。
- 无winner时先按server cutoff读取上游，进入repository atomic后取得authoritative `recorded_at`、按该时点重查winner并二读上游；Binding与Claim以完全相同的`recorded_at`构建。Application Protocol移除单Binding append语义，改为跨generation claim-anchor读取及Binding+Claim原子pair append，返回值仍保持原Binding对象。
- v1 claim identity resolver、v1/v2 Persisted pair及replay校验均封存allocation、consumer、Account/underlying raw key、Physical-v2和v2 creation-root矩阵；任一claim selector、binder、source或append pair替换均fail closed。

验证与未完成：

- Binding-v1、Binding-v2、Consumption Domain/codec聚合pure tests `85 passed`；Ruff、Black/isort、standalone strict mypy与architecture（2834 files / 0 violations）通过。
- 本批仍仅Application Protocol+pure fakes；0045旧repository尚未实现Claim dual-write，0047 Binding-v2/Claim closed-world repository、逐alias inventory/backfill、0048 NOT NULL contract和PostgreSQL v1/v2交叉竞争仍缺。production composition/writer、pipeline与执行总闸继续禁用。

### 2026-08-14：Account canonical creation Binding-v2 unified Claim repository

- 新增0047 production repository，所有winner/exact/anchor/append路径先closed-world恢复allocation、0046 creation root、Binding-v1、Binding-v2与Consumption Claim，再以完整consumer重建非递归claim canonical payload；任何非目标行、FK、canonical/header/seal或claim-link篡改都会使全次读取fail closed。
- winner返回强类型Binding-v2+Claim pair；claim anchor按identity、allocation、consumer、Account、underlying、Physical-v2及Physical-v3任一独立锚判占用。0048前的legacy Binding-v1 null-claim FK被显式视为已占用，绝不因尚未backfill而重新消费。
- append要求private同alias transaction，先锁全allocation父行以闭合空claim并发窗口，核对exact allocation/root与所有raw anchors后按Claim→Binding-v2顺序双写；IntegrityError只允许完整pair exact replay，其余均稳定Conflict且双表回滚。

验证与未完成：

- Django 5.2 isolated repository component `8 passed`，与0045/0047 schema/repository组合 `17 passed`；覆盖pair roundtrip/PIT、永久exact、9类anchor、legacy占用、非目标tamper、private/nested UOW、selector substitution、claim-link tamper与事务rollback。Ruff、Black/isort、py_compile及isolated strict mypy通过。
- 旧Binding-v1 repository仍未dual-write统一Claim；逐alias inventory/backfill、0048 NOT NULL contract与PostgreSQL v1/v2双事务竞争尚未完成。因此本repository仍为dormant production implementation，不注册composition、不启用writer/pipeline/执行总闸。

### 2026-08-14：Account Binding-v1 unified Claim dual-write repository

- 旧0045 repository现与0047统一Claim表共享同一alias、同一outer transaction和双private UOW；allocation、request、binding及claim读取全部先closed-world恢复allocation、Binding-v1/v2、0046 root与Claims，legacy null-FK可作为历史exact evidence读取，但winner replay明确Corruption且绝不伪造Claim。
- current-unconsumed allocation同时检查所有unified Claims与未backfill legacy Binding；任一generation已消费均返回None。新Binding-v1写入口只接受Binding+Claim pair，旧null-claim append seam稳定拒绝；append先锁共同allocation父行，再核对跨generation anchors，按Claim→Binding-v1顺序双写并设置nullable FK，IntegrityError仅允许完整pair exact replay。
- 0047兼容期保留legacy null-FK占用检测，供inventory/backfill前fail closed；新写必须非null。historical exact Binding读仍按recorded knowledge保留，不因上游TTL过期回退或消失。

验证与未完成：

- Django 5.2 isolated v1 repository `6 passed`，与Binding-v2/0047组合 `17 passed`；覆盖allocation回归、pair append/replay/PIT、8类anchor、current-unconsumed、legacy占用、nested tamper、三表rollback及header/canonical fail-closed。Ruff、Black/isort、py_compile、isolated strict mypy与architecture（2835 files / 0 violations）通过。

### 2026-08-14：Account canonical creation consumption 逐 alias 盘点与回填预览

- 新增显式database alias的只读盘点服务；PostgreSQL使用`REPEATABLE READ READ ONLY`，SQLite明确标记只具本地降级证据。盘点要求0045/0046/0047精确migration名称，并逐表核验当前model全部列、nullability、命名Unique/Check约束和FK后才进行closed-world canonical restore。
- 报告冻结五账本count/PK区间/authoritative clock区间、v1 null/non-null claim链接、跨generation anchor碰撞与稳定SHA-256；未知alias、伪migration名、缺列/约束/FK或任一非目标坏行均fail closed。
- 新增Binding-v1 deterministic backfill预览：在单一一致性快照中重建候选Claim并检测全部anchor冲突，不修改旧Binding bytes或任何数据库行。由于当前Claim schema只有历史`recorded_at/persisted_at`，尚未建模真实`backfilled_at`与maintenance writer-freeze，写模式稳定阻断，避免把今天插入的Claim洗成历史时点已存在。
- Django 5.2 isolated component `10 passed`；Ruff、Black/isort与standalone strict mypy通过。没有访问任何生产alias，未取得生产row count、zero-seed、writer freeze或0048 readiness证据；0048、回填写入和v1/v2 PostgreSQL交叉竞争继续阻断。

### 2026-08-14：Account canonical creation consumption 运维命令边界

- 新增inventory与Binding-v1 backfill两个management command；都要求显式database alias并输出稳定单行JSON，batch-size目前明确标记为reserved/all-or-nothing，不伪装已实施分批事务。
- Inventory可发布只读报告，但`--require-0048-ready`即使本地结构和计数合格也会因缺writer-freeze稳定失败。Backfill默认仅dry-run；`--write`先校验lowercase inventory SHA与PostgreSQL backend，随后仍无条件以`writer_freeze_proof_unavailable`阻断，写服务保持不可达。
- 纯命令测试`14 passed`，Ruff、Black/isort、standalone strict mypy与architecture（2839 files / 0 violations）通过。命令不接Celery/Task Monitor，不提供0048、生产回填或writer cutover授权。

### 2026-08-14：Account canonical creation consumption writer-freeze 前置

- 新增database-scoped transaction advisory lock；Binding-v1与Binding-v2 repository的每个atomic writer UOW在PostgreSQL事务内取得同一signed-bigint shared lock，maintenance未来使用同key exclusive lock，避免只靠“空claim预查”宣称跨代排他。
- Exclusive maintenance默认只允许PostgreSQL；SQLite必须显式开启test degradation，且不构成生产或并发证明。当前backfill仍在进入任何写事务前稳定阻断，因此尚未取得exclusive lock，也不存在shared→exclusive升级死锁路径。
- 两repository与lock组件组合`18 passed`；Ruff、Black/isort、standalone strict mypy通过。尚未做真实PostgreSQL两连接阻塞/竞争测试，writer-freeze只完成代码前置，不足以解除backfill/0048阻断。

### 2026-08-14：Account canonical creation consumption knowledge clock expand

- 保留Claim Domain `recorded_at == consumer.recorded_at`及全部canonical payload/hash/seals不变；新增0048纯AddField migration：nullable、indexed `knowledge_at`只表达系统真实获得Claim的时点，无RunPython/RunSQL、无seed、无NOT NULL/contract。
- v1/v2 live双写令`knowledge_at == recorded_at`；restore要求aware且不早于业务recorded clock。winner、claim anchor与allocation current-unconsumed的PIT visibility改按knowledge clock，延迟知识在`as_of < knowledge_at`时不可见，NULL/naive/clock rollback会使closed world fail closed而不是回退旧状态。
- Inventory与dry-run preflight现在要求0048精确migration名；运维CLI的readiness语义从特定“0048 contract”改为generic future contract，保留旧flag仅作兼容alias。组件`29 passed`、命令`14 passed`、architecture 2840/0，Ruff/Black/isort/strict mypy通过。
- 既有Claim迁移后保持NULL且不可发布；真实knowledge backfill、exclusive maintenance、NOT NULL/clock Check contract与PG迁移往返仍未完成。完整`makemigrations --check`被当前隔离环境缺Celery阻断，migration/model state已由Django5.2 component精确比对。

### 2026-08-14：Account canonical creation consumption knowledge backfill engine

- Backfill service现区分三类过渡态：已链接Claim但knowledge NULL、legacy Binding-v1 FK NULL且已有exact Claim、以及完全无Claim。专用transitional closed-world只允许knowledge恰为NULL，其余canonical bytes、seals、FK与跨代anchors仍完整恢复；常规reader保持NULL即corruption。
- 写路径不经shared writer UOW升级，而是在唯一outer transaction开头直接取得同key exclusive advisory lock；随后在锁内复核0047/0048、取得PostgreSQL `clock_timestamp()`，再以完整PK/identity/content/allocation/consumer anchors做NULL CAS。新Claim保留历史Domain recorded/persisted bytes，只把真实运行时钟写入knowledge_at；Binding-v1链接CAS还用EXISTS重验Claim generation与consumer hashes，任一rowcount异常整批回滚。
- Service默认仍无写授权；调用方必须注入exact write-authorization，production command继续稳定阻断。SQLite写只允许显式component degradation。组合组件`34 passed`，Ruff/Black/isort、standalone strict mypy与architecture 2840/0通过。
- 尚无production alias inventory SHA授权实现、真实PG双连接shared/exclusive阻塞测试或实际回填签字；因此不生成NOT NULL/check contract migration，不把engine存在解释为生产可运行。
- 代码现在具备dormant双代写路径，但生产各alias的0045存量尚未盘点或backfill，0048 contract与PostgreSQL v1/v2交叉竞争仍缺；因此composition/writer/pipeline继续禁用，不能宣称生产排他已闭合。

### 2026-08-14：Account owner-assignment creation claimant receipt v3 0049账本

- 新增独立0049 append-only Receipt-v3账本，完整封存durable Binding-v2、allocation、allocated Physical-v3、Physical-v2/source/raw、Account/underlying claims、claimant/issuer、authority/header/chain/record/ledger seals与authoritative persisted clock。Binding-v2使用`PROTECT`外键，successor使用self `OneToOne(PROTECT)`；root按`receipt_id`唯一，predecessor以exact content hash相邻CAS。
- 所有read/append先恢复整个Receipt-v3表并验证每个receipt chain，再通过Consumption repository恢复完整allocation/root/v1/v2/Claim closed world；Binding-v2只有在Receipt记录时点已经由非NULL且不晚于该时点的Claim `knowledge_at`获知才可签发，查询时点不能向后洗白该前置知识。
- 0049仅包含schema操作且zero-seed，无RunPython/RunSQL或旧v1/v2/mutable row回填。Django5.2 isolated component `7 passed`，覆盖roundtrip/PIT、private append、NULL/late knowledge、无关header篡改、IntegrityError savepoint、过期successor最终头不回退及migration边界；Ruff、Black/isort、py_compile、repository strict mypy与architecture 2846/0通过。
- 未完成真实PostgreSQL双事务竞争、真实0049 migrate/rollback、owner provider/composition与production actor入口；账本和所有上游账本仍zero-seed，不能视为authoritative identity已上线。

### 2026-08-14：Account owner-assignment staff approval Evidence v3 Domain

- 新增creation-only subject与staff approval Evidence-v3。Subject重新验证exact Receipt-v3、Binding-v2与allocated Physical-v3，并把receipt/binding/creation-root identity/content、Account/underlying claim及Physical/source/raw content共11项显式seal写入canonical hash；任一重复header替换均fail closed。
- 最终Evidence只允许独立human staff approver，按actor ID与user ID双维禁止自批；approved authoritative owner必须等于Receipt-v3 claimant。Account字符串identity与underlying整数identity使用不同domain且candidate-independent的root hashes，Evidence固定`evidence_only + inactive + must_not_execute`。
- 本合同root-only且不接manual reclaim/migration/successor；historical exact在recorded后永久保留，current才要求subject/receipt/root TTL。Receipt-v3与Evidence-v3 pure组合`33 passed`，Ruff、strict mypy与architecture 2846/0通过。
- 仍缺Evidence-v3 Application/codec/0050账本、authoritative current mapping facade、独立staff composition与production入口；不得把Domain对象或Receipt-v3 claimant声明直接提升为账户owner authority。

### 2026-08-14：Account owner-assignment staff approval Evidence v3 Application

- 新增ID/hash-only Subject-v3注册与staff审批用例。Subject注册先重放历史first winner；新注册以单一server cutoff双读exact-current Receipt-v3与allocated Physical-v3，并封存exact durable Binding-v2及11项上游seals。审批者只来自当前authenticated human-staff provider，caller不能提交owner、approver、payload、permission或时钟。
- 审批在同一UOW中双读subject、Receipt-v3、Physical-v3和approver；按actor ID与user ID双维禁止自批，并要求Account/underlying双mapping root同时为空后原子append root-only Evidence。winner-first重放绑定原approver，历史exact在recorded后永久读，closed-current才重验双root及Receipt/Physical当前状态；无v2 fallback或Application→Infrastructure依赖。
- Application pure `7 passed`，Receipt-v3/Evidence-v3 Domain+Application组合`48 passed`；历史winner不依赖当前approver，且新写在authoritative `recorded_at`再次复核upstream、approver与双heads；Ruff、Black/isort、strict mypy及architecture 2848/0通过。仍缺0050双表repository、production provider/composition、PG双root竞争与真实staff入口。

### 2026-08-14：Account owner-assignment staff approval Evidence v3 strict codec

- 新增公开Subject-v3与Evidence-v3严格codec。Subject decoder完整重建Receipt-v3、Binding-v2与allocated Physical-v3；Evidence decoder再重建完整Subject和approver，不把上游对象压缩为外部header。两者均执行exact keys/types、UTC-Z、fixed booleans、Domain hash/seal重算与encode→decode→encode canonical equality。
- codec pure `24 passed`，与Application组合`30 passed`；Ruff、Black/isort与strict mypy通过。无ORM/model/migration；0050账本必须使用公开Subject decoder，并逐行闭合Receipt→Binding→Physical FK与Consumption Claim knowledge。

### 2026-08-14：Account owner-assignment staff approval Evidence v3 0050双表账本

- 新增独立Subject-v3与Evidence-v3 append-only双表。Subject以`PROTECT` FK分别绑定exact Receipt-v3、Binding-v2和allocated Physical-v3，持久化11项显式upstream seals、账户/underlying selectors、claimant与receipt/root clocks；Evidence以OneToOne Subject FK封存独立staff approver、authoritative owner、双mapping root和approval clocks，不提供predecessor/successor字段。
- Repository每次read/append先完整恢复全部Subject/Evidence canonical rows，再逐Subject调用0049 Receipt closed-world与Consumption Claim knowledge重验，并核对Receipt→Binding、Subject→Binding/root、Binding→root的每一条FK和nested Domain对象。Subject/evidence first-winner、Receipt/Subject单消费、Account/underlying各自unique root、private UOW、inner savepoint exact replay及全部mutation guards闭合；上游taxonomy统一翻译为Account corruption。
- 0050直接依赖0049且仅schema operations，zero-seed、无RunPython/RunSQL/旧Evidence回填。Django5.2 isolated本批component `4 passed`，与0049组合`11 passed`；覆盖permanent exact、exact replay、private guard、future cutoff、无关header tamper、NULL Claim knowledge与migration边界。Ruff、Black/isort、py_compile、repository strict mypy、Django check及architecture 2850/0通过。
- 尚未做真实0050 migrate/rollback、PostgreSQL双连接同Subject/双mapping/Receipt-successor竞争、production owner/Physical providers、staff composition与authoritative mapping facade；zero-seed且执行总闸不变。

### 2026-08-14：Account authoritative mapping v3 read-only facade

- 新增纯Application只读facade，caller只提交underlying namespace/id与aware PIT。facade先读取0050最终underlying Evidence-v3 root，再仅以evidence ID/version/content hash调用current reader，要求服务端current结果与head exact equality后才投影canonical Account identity、underlying row与owner user。
- 输出固定`identity_mapping_only + inactive + execution_allowed=false`；缺失、legacy-only无v3 head、expired、upstream superseded、双root不一致或任何非authoritative状态均返回None，不回退Evidence-v2或mutable Account row。pure `6 passed`，Ruff、Black/isort、strict mypy及architecture 2851/0通过。
- facade尚未组装production provider；最小诚实composition可完全使用Account 0046/0047/0049/0050 repositories与Application exact/current usecases，不能反向import SimulatedTrading造成app cycle。现Receipt/Physical current command仍携完整对象，composition需exact-first适配，未来再独立收窄为ID/hash-only。

### 2026-08-14：Account Evidence-v3 Account-only只读composition

- 新增Account app-root只读组装点，统一以同一database alias组装0047/0048 durable Binding-v2、0046 allocated Physical-v3、0049 Receipt-v3与0050 Evidence-v3 repositories。Physical-v3与Receipt-v3均先用ID/version/hash读取exact Domain对象，再交给现有full-object current use case复核最终逻辑头；不存在scalar签名冒充或v1 fallback。
- Binding/Physical专属异常在只读边界翻译为公共Account owner-assignment taxonomy：Unavailable保持不可用，Conflict/Corruption统一fail closed为Corruption。最终只公开current Evidence-v3 reader与authoritative mapping v3 facade，不公开atomic、append、actor或approval能力，也不import SimulatedTrading，避免形成反向app依赖。
- composition与mapping pure组合`18 passed`；真实Django5.2空账本组件`1 passed`，证明zero-seed 0046/0047/0049/0050图稳定返回None；Ruff、Black/isort、strict mypy与architecture 2852/0通过。
- 这只完成production可构造的只读图，不代表存在authority数据。所有相关账本仍zero-seed；真实staff认证/审批写入口、SimulatedAccount全writer同事务cutover、knowledge backfill/contract、PostgreSQL迁移与双连接竞争仍未完成，execution总闸不变。Receipt/Physical current command的full-object形状保留为后续独立API收窄债务。

### 2026-08-14：Account Physical/Receipt-v3 current ID/hash-only边界

- 将allocated Physical-v3与claimant Receipt-v3的current commands从caller提交完整Domain对象收窄为`id + version + expected_content_hash + as_of`。Application在服务端先执行exact PIT恢复并重验canonical对象，再从该对象派生logical-head、TTL、Binding与Physical selectors；caller不能再注入expected object。
- Account-only composition同步改为把scalar selector直接交给current readers；Physical provider仍保留独立exact方法供Receipt协议使用，Receipt current构造器仍保留Binding-v2 provider依赖。final terminal/expired/superseded head仍返回None且不回退旧版本。
- Application/Evidence/composition/mapping定向pure `41 passed`；0049/0050与真实composition组件链`12 passed`；Ruff、Black/isort、3 production files strict mypy及architecture 2852/0通过。
- 无schema/migration变化，也未扩大到write/approval。zero-seed、staff认证入口、knowledge backfill/contract、PostgreSQL竞争与SimulatedAccount全writer cutover仍是production authority前置，execution总闸不变。

### 2026-08-14：Account owner-assignment v3 actor authority Application合同

- 新增纯Application请求principal与exact-current Account actor authority合同。principal只携server-authenticated principal ID、user ID、authentication-context hash及有效窗；每次`get_current(as_of)`都重新调用注入的authority reader，不缓存或冻结`request.user` actor，因此Receipt/Evidence workflow的cutoff/recorded-at二读仍能发现撤权、停用、会话失效或RBAC漂移。
- claimant仅接受current authenticated+active且nonstaff/nonsuperuser authority，并固定投影`account_owner_claimant`；approver必须同时为current active staff与normalized Account admin，固定投影`account_owner_assignment_approver`。selector/hash/future-recorded替换报公共corruption，诚实的revoked/inactive/expired返回None。
- actor authority与Receipt/Evidence Application定向pure `32 passed`；Ruff、Black/isort、strict mypy及architecture 2853/0通过。Domain/Application双维防自批仍为最终两人边界。
- 本批仅Protocol/DTO/provider规则与fakes，不含Django ORM authority reader、request principal adapter、write composition或HTTP/TUI入口。mutable User/Profile row不能被现场hash冒充owner-issued exact authority；在正式Account actor source与专属审批权限适配完成前，不得接写路由或称production staff authorization已上线。

### 2026-08-14：Account owner-assignment actor authority source v3 Domain

- 新增Account-owned纯Domain actor-authority source，独立于账户owner identity。合同封存source identity、opaque principal与非敏感authentication-context exact refs/hashes、User/RBAC source refs/hashes、stable actor ID、authenticated/active/staff/superuser/canonical role facts，以及principal/source/TTL三重有效期。cookie、session key、token、CSRF或password hash均不进入字段，context hash只能引用未来owner-issued sealed authentication evidence。
- 固定`attestation_only + inactive + execution_allowed=false + must_not_execute=true`。identity/content及principal/context/user/RBAC/facts/clock/chain/fixed/record seals均domain-separated；root claim绑定actor_id。同session successor固定principal/user/context/actor并精确绑定前序hash，且要求`previous.recorded_at < successor.source_recorded_at <= issued_at <= recorded_at`，阻断后来写入的回填事实。
- terminal revoked/deactivated记录不可再接successor；新session/context不能接旧链。Domain仅提供historical knowable与单记录`is_temporally_current_at`，明确不声称logical head；repository未来必须以final head判current，terminal/expired不得回退旧授权。
- source Domain与actor Application、Receipt/Evidence定向pure `65 passed`；Ruff、Black/isort、2 production files strict mypy及architecture 2854/0通过。同步收紧Application：approver只接受owner source已封存的exact canonical`admin`，不再现场归一化角色别名。
- 本批没有Application capture、strict codec、append-only ledger、Django User/RBAC/auth-context原始provider或request adapter。现mutable User/Profile/session不能现场拼hash充当source；在这些owner链路与zero-seed ledger闭合前，staff write composition和路由保持缺失，execution不开放。

### 2026-08-14：Account actor authority source v3 Application workflow

- 新增纯Application capture/exact/current合同。写命令只携source、principal及三项上游authority artifact的ID/version/expected content hash；authentication context、User authority与RBAC authority必须由单一原子bundle provider在同一PIT返回，禁止顺序拼接三次可撕裂的mutable读取，也不接收cookie、session key、token、CSRF或password hash。
- 新写在同一repository UOW内先查first winner；无winner时以server cutoff首末双读完整bundle，再取authoritative recorded clock并做第三次bundle重验与final-head复核。same-session successor精确绑定前head hash并调用Domain相邻validator；terminal head不可续接，新session必须新root。winner重放不再读取当前会话、User/RBAC或recorder，撤权/过期后仍可永久幂等返回历史winner。
- exact reader仅按recorded knowledge提供历史版本；current reader先scalar exact恢复，再同时要求source temporal window、owner bundle仍exact-current且事实未漂移、repository final head exact equality。terminal、expired、superseded或上游不可用均返回None，绝不回退旧授权。terminal source保留真实`is_authenticated`事实，授权阻断由`authority_state`完成，避免把RBAC/staff撤权伪造成会话登出。
- Domain+Application pure `40 passed`；Ruff、Black/isort、2 production files strict mypy及architecture 2855/0通过。本批仍只有Protocol/DTO与pure fakes：无strict codec、append-only ledger/migration、真实atomic authority bundle provider、Django request adapter、staff write composition或HTTP/TUI路由；mutable User/Profile/session仍不得现场hash冒充owner artifact，execution继续关闭。

### 2026-08-14：Account actor authority source v3 strict codec

- 新增独立strict codec，按Domain dataclass完整字段集编码并重建principal/auth-context、User/RBAC refs、authority facts、全部aware clocks、root/predecessor、fixed semantics、identity/content及十类domain-separated seals。decoder要求exact mapping/key集合、exact scalar类型、UTC-Z microseconds，并在恢复Domain后执行encode-equality，未知/缺失字段、bool伪int、非规范时钟及任一hash/seal篡改均fail closed。
- codec定向pure `28 passed`，Domain/Application/codec组合`68 passed`；Ruff、Black/isort及strict mypy通过。本批不含model/repository/migration，也不改变zero-seed、authority bundle provider缺失和write/execution关闭状态；codec只能验证已封存payload，不能把mutable session/User/Profile现场hash升级为owner truth。

### 2026-08-14：Account actor authority source v3 0051 schema与append guards

- 新增0051 schema-only迁移，依赖0050且严格只有两个`CreateModel`、无RunPython/RunSQL/seed。独立root-lock表以`source_id + root_claim_hash`形成candidate-independent锁锚；ledger以PROTECT FK绑定该锚和self OneToOne predecessor，完整持久化Domain字段/canonical payload、service recorder、recorder binding/ledger seals及persisted clock。
- 两表都使用private non-nestable UOW/exact insert claim，并阻断save/update/bulk/raw/delete绕写；DB约束固定inactive/attestation-only/nonexecution与automated recorder，校验authority state闭集、current必须authenticated+active、root/successor XOR、clock上下界和`persisted_at=recorded_at`。`source_id+version`、root/predecessor/content/seals保持唯一，chain index按source+recorded clock建立。
- isolated Django5.2 model component `3 passed`；Ruff、Black/isort、pycompile、3 production files增量mypy 0 regressions及architecture 2857/0通过。本批尚无repository/closed-world restore/append CAS/IntegrityError replay，也没有PostgreSQL空root与same-predecessor双连接竞争证明；因此0051仍是zero-seed schema/guard，不是可用authority账本或production授权。

### 2026-08-14：Account actor authority source v3 0051 repository

- 新增Django repository，精确实现Application atomic/clock/first-winner/exact PIT/final-head/append协议。首次append在private UOW内以exact claim创建candidate-independent source/root anchor，再`select_for_update`该anchor；append整体位于inner savepoint，因CAS/校验失败即使被调用方在外层UOW捕获，也不会提交孤儿anchor。same-source successor以final predecessor content hash做CAS，IntegrityError只接受完整Persisted record exact replay。
- 每次selector先恢复整张ledger和全部anchors，再应用recorded-at PIT。restore以strict codec重建Domain，逐列核canonical payload、service recorder、content-bound recorder seal、ledger seal与persisted clock；逐source验证single root、anchor root claim、PROTECT predecessor、相邻Domain successor、无fork/cycle/orphan/disconnect。`get_current_head`始终返回最终knowable head，即使terminal或expired，也不回退旧current。
- isolated Django5.2 model+repository component `7 passed`，覆盖zero-seed/root replay/PIT/exact、terminal successor/expiry no-fallback、private UOW/CAS及caller-caught rollback、无关selector前full-table tamper；Ruff、Black/isort、pycompile、focused strict mypy及architecture 2858/0通过。真实PostgreSQL空root/same-predecessor双连接race、真实owner auth/User/RBAC ledgers与atomic bundle provider仍未完成，因此0051继续zero-seed且staff/write/execution入口关闭。

### 2026-08-14：Account actor authority raw-source v3 Domain primitives

- 在Account Domain内新增仅供三种owner raw authority artifacts复用的frozen/slots primitives：exact source ID/version、`observed_at <= recorded_at < valid_until` aware clock、root/predecessor XOR chain，以及canonical UTC-Z、domain-separated hash和固定inactive/attestation-only/nonexecution header validator。业务语义未下沉`shared/`，也没有用单一kind+nullable矩阵混合auth-context/User/RBAC三种不同撤权规则。
- pure `10 passed`；Ruff、Black/isort、strict mypy及architecture 2859/0通过。该模块不是raw source artifact、ledger、provider或request adapter；下一步仍须分别定义auth-context、User authority与RBAC authority concrete Domains，之后才可建立各自zero-seed ledgers与atomic aggregate provider。mutable session/User/Profile现场hash继续禁止。

### 2026-08-14：Account auth-context/User/RBAC raw authority source v3 Domains

- 新增三个独立Account-owned concrete artifacts并复用raw-source primitives，不使用nullable discriminator。Authentication Context封存opaque source/session identity、principal/user/stable actor、真实authenticated/revoked事实与authenticated clock，字段集合显式排除cookie/session key/token/CSRF/password；User Authority封存active/staff/superuser与current/deactivated；RBAC Authority只接受现Account schema的7个canonical roles与current/revoked，不import或现场调用Application role normalization。
- 三种artifact均固定inactive/attestation-only/nonexecution，identity/root hash显式包含owner/artifact/schema并按各自domain分离；完整principal/user/RBAC/facts/clock/chain/fixed/record/content seals和canonical nested payload。相邻successor精确绑定前序content、固定各自root identity并推进version/observation/record clock；auth-context还冻结authenticated_at。revoked/deactivated为terminal，historical knowable永久而temporal-current明确不代表ledger head。
- primitives+三Domain pure `85 passed`；Ruff、Black/isort、3 production files strict mypy及architecture 2862/0通过。本批仍无strict codecs、append-only raw ledgers、Django immutable source writers、atomic bundle provider或request adapter；不能从mutable session/User/Profile即席构造这些Domain对象，也未启用staff composition、route或execution。

### 2026-08-14：Account auth-context/User/RBAC raw authority source v3 strict codecs

- 为三种concrete raw authority artifacts分别新增strict codec；每个codec完整编码/恢复nested identity、clock、chain及所有专属facts、fixed header、identity/content与domain seals。decoder要求top/nested exact mapping与key集合、exact scalar类型（bool/int不互认）、canonical UTC-Z microseconds，恢复后调用各自Domain重验并要求encode equality；RBAC role不做fallback/normalize。
- 未知/缺失/非字符串key、非mapping、非规范时钟、root/predecessor XOR、fixed semantics、role/state及任一hash/seal篡改均fail closed。codec测试合计`100 passed`，三Domain+codec组合`175 passed`；Ruff、Black/isort、3 production files strict mypy及architecture 2865/0通过。
- 本批仍无raw models/repositories/migrations或immutable Django writers。strict codec只验证已有owner payload，不能把live session/User/Profile读取转换为可审计的observed/recorded/valid evidence；atomic aggregate provider、request adapter、staff composition与execution继续关闭。

### 2026-08-14：Account actor authority raw-source v3 Application primitives

- 新增三种raw authority source共用的纯Application边界：统一Unavailable/Conflict/Corruption taxonomy、只含`source_id/source_version/expected_content_hash/as_of`的exact/current标量selector，以及固定`service/account_actor_authority_raw_recorder/automated`语义的frozen recorder。公共模块不引用任一具体Domain artifact，也不包含provider、capture command、repository或ORM。
- 定向pure `22 passed`；Ruff、Black/isort、strict mypy及AST Application边界检查通过。该小批只冻结后续三个typed read/repository合同的共同语言；没有采集mutable session/User/Profile、没有生成source version/clock/facts，也没有raw ledger、atomic bundle、request adapter或staff write入口，execution继续关闭。

### 2026-08-14：Account auth-context/User/RBAC raw authority v3 Application read contracts

- 为三个concrete raw artifacts分别新增纯Application Persisted wrapper、typed Repository Protocol与scalar GetExact/GetCurrent readers。Protocol冻结private atomic/server clock、identity first-winner、source logical final head、exact hash PIT、predecessor CAS append形状，但本批不提供capture command、provider或实现；Persisted wrapper将exact Domain source与固定自动service recorder一起重验。
- GetExact仅在repository返回的版本已由`recorded_at`可知且ID/version/hash完全匹配时永久返回；repository泄漏未来行、类型或selector替换均为Corruption。GetCurrent在exact基础上要求temporal current及最终Persisted head完全相等；source、同version hash或recorder替换为Corruption，revoked/deactivated、expired或superseded均None且不回退旧head。
- 三合同定向pure `29 passed`，primitives+三个Domains/codecs/Application组合`236 passed`；Ruff、Black/isort、3 production files strict mypy及architecture 2869/0通过。仍无raw Django models/repositories/migration、mutable source capture、version allocator或atomic bundle；append仅为Dormant Protocol surface，staff/request/execution均未开放。

### 2026-08-14：Account auth-context/User/RBAC raw authority v3 0052 schema与guards

- 新增0052 schema-only迁移并依赖0051；建立三套彼此独立的candidate-independent source/root anchor与concrete ledger，共六个`CreateModel`，随后仅追加同批FK、索引与约束操作，无RunPython/RunSQL/seed/backfill。没有使用kind+nullable discriminator，也没有FK到mutable Session/User/Profile；fresh schema六表均为zero-seed。
- 三种ledger分别完整投影strict Domain的identity/clock/chain、专属facts与seal，并共同封存fixed header、canonical payload、自动service recorder、content-bound recorder seal、ledger seal及persisted clock。anchor PROTECT、self predecessor OneToOne PROTECT；数据库约束固定artifact/state/clock/root-XOR、positive user、RBAC 7-role allowlist、source identity与root/predecessor uniqueness。私有非嵌套UOW/exact claim与save/save_base/raw/queryset/bulk/delete guards覆盖六个模型，字段集合显式排除session key/data、cookie、CSRF、password/hash与token。
- isolated Django5.2与0051模型组件合计`19 passed`；Django check、Ruff、Black/isort、official增量mypy 0 regressions及architecture 2870/0通过。`makemigrations --check`只报告既有Physical-v2 constraint state重投影，无0052 drift。尚无三个Django repositories/closed-world restore/CAS replay、真实PostgreSQL migrate/race、immutable lifecycle writers或atomic bundle，0052保持zero-seed且staff/request/execution关闭。

### 2026-08-14：Account auth-context/User/RBAC raw authority v3 0052 repositories

- 为三套0052 concrete ledgers分别新增Django repository并精确实现各自Application Protocol。每个repository以显式alias、private nonnested atomic和whole-append savepoint工作；root append在inner savepoint exact-create candidate-independent anchor后`select_for_update`，再锁定并恢复该artifact全部anchors/rows，避免空链双root与调用方捕获失败后遗留孤儿anchor。
- closed-world在任何winner/exact/head/append selector前以strict codec恢复canonical Domain，逐列核facts/fixed/seals、完整历史service recorder、content-bound recorder seal、ledger seal和persisted clock；图校验single root、anchor binding、PROTECT predecessor、Domain adjacent successor、无fork/cycle/orphan/disconnect及terminal无后继。PIT只以recorded-at可知性筛选，logical head即使revoked/deactivated/expired仍返回最终head，由Application current reader返回None，绝不回退旧授权。
- 三repo component合计`14 passed`；与0052 model组件合跑`30 passed`，覆盖root/replay/exact/PIT、successor与terminal no-fallback、无关行raw SQL tamper、private/nested UOW、wrong CAS和caller-caught rollback。Ruff、Black/isort、official增量mypy 0 regressions及architecture 2873/0通过。真实PostgreSQL空root/same-predecessor双连接race、0052实际生产migrate、Django lifecycle writers、source version allocator与atomic bundle provider仍未完成；三账继续zero-seed且staff/request/execution关闭。

### 2026-08-14：Account RBAC authority mutation v3 dormant fact-outbox合同

- 新增纯Application编排合同，并只注入一个`AccountRbacAuthorityMutationV3UnitOfWork`。该UOW未来必须在同alias、同一事务内统一拥有稳定mutation→source identity解析、Profile锁/CAS、0052 winner/head/append和server clock；用例先查first winner，历史exact replay不再读取当前Profile，首次写才核Profile与final head、执行CAS、构造Domain root/successor并在append后复核winner/head/Profile。
- command只接target user、server-issued mutation ID与七角色closed-set中的exact role；拒绝大小写、别名、首尾空白和fallback normalization。当前实现明确标记dormant，不存在concrete UOW、composition或生产调用点。
- final head即使TTL已过仍是唯一合法predecessor，可由owner追加fresh successor；只有revoked terminal阻断同epoch后继，current读取仍对expired head返回None且不回退。定向pure`13 passed`，Ruff、Black/isort、strict mypy及architecture 2874/0通过。该artifact目前只是authority fact-outbox编排合同，不是owner mutation provenance receipt：尚未持久化证明mutation ID→source ID/version映射，也未封存issuer、mutation kind或exact old/new Profile hashes；不得接Profile写入口、注册/setup/signal或staff route，0052继续zero-seed，atomic bundle与execution总闸仍关闭。

### 2026-08-14：Account RBAC mutation binding v3 Domain合同

- 新增纯Domain binding基座：Profile exact old/new refs（profile id/version/content hash）、独立authenticated active staff + canonical `admin` human operator authority ref、固定automated service recorder，以及`bootstrap|role_change|revoke|reactivate`四类状态机。epoch初始/重新激活链、binding ledger chain与raw authority-source chain分域封存；source identity/content/record三重hash、operator/issuer/clock/chain seals与PIT exact selector均闭合，固定inactive/attestation-only/nonexecution。
- pure`16 passed`、Ruff/Black/isort、strict mypy、official增量mypy 0 regressions及architecture 2875/0通过。仍仅是Domain合同：没有codec、0053模型/迁移、closed-world repository、mutation-id持久issuer、Profile anchor/version ledger或同alias concrete UOW；现存Profile不得用updated_at补历史，旧role写入口/注册/setup/signal与所有staff routes继续保持未接，execution仍关闭。

### 2026-08-14：Account RBAC mutation binding v3 strict codec

- 新增strict canonical codec，完整嵌套恢复epoch、old/new Profile refs、human operator authority、service issuer、binding/raw-source双链与全部transition/source/clock/chain/fixed/record seals；exact key集合、bool/int、UTC-Z microseconds、Domain重验与encode equality使未知键、替换、跨链篡改和非canonical时间 fail closed。
- codec unit`18 passed`，Ruff、Black/isort、strict mypy、official增量mypy 0 regressions及architecture 2876/0通过。codec只证明payload封存形状，不证明operator source或mutable Profile真实性；尚无0053 schema/repository/UOW/lifecycle writer，zero-seed与execution总闸保持不变。

### 2026-08-14：Account RBAC mutation binding v3 Application读合同

- 新增ID/version/hash/PIT selector、Persisted binding wrapper与typed repository Protocol；Exact reader只返回`recorded_at <= as_of`的同一mutation/source/hash，Current reader再要求`new_authority_state=current`、TTL窗口与最终head exact equality。revoked/expired/superseded不回退，future row、selector/hash/type替换统一Corruption。
- 定向pure`4 passed`、Ruff、Black/isort、strict mypy、official增量mypy 0 regressions及architecture 2877/0通过。仍是dormant read/persistence合同：无binding codec之外的Django repository、0053 schema、capture/issuer/profile UOW或生产入口，zero-seed与execution继续关闭。

### 2026-08-14：Account RBAC mutation binding v3 0053 schema-only基座

- 新增0053 schema-only迁移（依赖0052），建立独立RBAC source epoch anchor、exact Profile authority anchor/version ledger与mutation binding ledger；migration含四个`CreateModel`及必要FK/索引/约束操作，无RunPython/RunSQL/默认记录/存量回填。binding以PROTECT FK闭合epoch与0052 raw RBAC source，self OneToOne predecessor防分叉，并分别持久化binding-chain与raw-authority-chain refs。
- binding逐列封存mutation kind、old/new Profile identity/version/content refs、human staff+canonical admin operator facts/source refs、service issuer、时钟、fixed inactive/attestation-only/nonexecution、canonical payload、全部Domain seals与ledger seal；Profile version表为未来owner CAS提供稳定版本，严禁使用既有Profile `updated_at`冒充历史。
- isolated Django5.2 model/component `9 passed`；与0052 raw-source model组件合计`25 passed`，Django check、Ruff、Black/isort、official增量mypy 0 regressions、py_compile、architecture 2878/0与diff-check通过。真实PostgreSQL migrate/race、closed-world binding repository、mutation-id持久issuer/UOW、mutable Profile/User/operator lifecycle接线与生产入口仍未完成；0053保持zero-seed，旧role写入口、注册/setup/signal、staff route和execution总闸不变。

### 2026-08-14：Account RBAC mutation binding v3 dormant closed-world repository

- 新增同alias、private non-nestable UOW的0053 repository：winner/exact/head/append均先恢复全部epoch、Profile anchor/version、binding和0052 RBAC raw-source rows，再按`recorded_at`执行PIT selector。raw source canonical codec、fixed recorder、content-bound recorder/ledger seals、binding逐列投影、Profile exact refs与双链图均在selector前核验；坏行、缺FK、anchor/profile孤儿、fork/cycle/disconnect、source-chain substitution和未来隐藏篡改统一fail closed。
- append要求锁定既有epoch、inner savepoint、exact predecessor CAS与IntegrityError exact replay；`get_current_head`保留terminal/expired最终head，不回退旧current。定向repository component `4 passed`，与0053 model、Domain/codec组合`47 passed`；Ruff、Black/isort、py_compile、official增量mypy 0 regressions及architecture 2879/0通过。
- 本批仍是dormant persistence合同：0053空epoch/真实Profile version需未来同一owner UOW提供，未接mutable Profile/User/operator、mutation-id issuer、production role route或staff composition；未取得真实PostgreSQL空链/同predecessor竞争证据，zero-seed与execution总闸继续保持。

### 2026-08-14：Account RBAC mutation binding v3 dormant Application writer contract

- 新增ID/hash-only `AccountRbacAuthorityMutationBindingV3Command`、server-issued identity resolver与单一typed `AccountRbacAuthorityMutationBindingV3UnitOfWork`。写用例在同一注入UOW内先取server clock并解析稳定mutation/epoch identity，再查first winner；命中时只重验已持久binding并直接replay，不读取Profile、operator或live raw source。未命中时按final predecessor（过期但非revoked head仍可续接）读取完整old/new Profile refs、human staff+canonical-admin operator authority与0052 raw RBAC source exact/current，校验source role/subject/epoch闭合，构造完整Persisted binding并以predecessor CAS append，随后复核winner/head。
- 定向writer unit `7 passed`；与既有Domain/codec/read contract/0053 model+repository组合 `54 passed`；Ruff、Black/isort、py_compile、official增量mypy `0 regressions`、architecture `2879/0` 与diff-check通过。Application仅依赖Protocol/Domain，未导入ORM或Infrastructure。
- 本批明确仍为dormant orchestration contract：没有concrete Profile mutation receipt/version issuer、mutable User/Profile/operator lifecycle的同alias实现、0053跨epoch reactivation的PostgreSQL闭环或任何production route/composition；命令不得自行伪造source identity、facts或clock。生产写入口、staff approval、bundle/provider与execution总闸继续关闭，真实PostgreSQL空链/竞争仍待独立验收。

### 2026-08-15：Account authority component evidence runner correction

- 复核发现 RBAC mutation binding、RBAC/User raw authority 与 actor raw model 的 schema-editor component 原先没有显式持有 pytest-django 的数据库解锁边界，直接按仓库默认 settings 运行会出现 `Database access not allowed`，不能把历史计数当作可复现证据。
- 八组测试统一改为在 fixture 内注入 `django_db_blocker.unblock()`，不依赖 pytest-django 自动建表，保持自建 schema 的 zero-seed 语义；使用 `--ds=tests.settings_account_actor_authority_source_v3 --confcutdir=tests/component/account` 重跑，合计 `50 passed`，其中 mutation-binding repository `4 passed`；配套 dormant writer unit `20 passed`。
- 该批只修复 SQLite/no-migrations 组件证据边界，不新增 production writer、不回填 0052/0053、也不宣称 PostgreSQL 空链/同 predecessor race；真实 lifecycle mutation issuer、Profile version UOW、atomic bundle、owner/operator scope 与 execution 继续关闭。

### 2026-08-15：Evidence owner/tenant scope read contract

- 新增纯 Application `EvidenceScopeGrant`、trusted `EvidenceScopeProvider` 与
  `EvidenceScopeAuthorizer`，scope grant 精确封存 actor、tenant、account、目标
  artifact、状态、`recorded_at`/`valid_until` 和 content hash；scope provider 缺失、
  future/stale、revoked、artifact substitution 或 hash tamper 均 fail closed。
- `EvidenceReadFacade` 现在可通过显式注入的 authorizer，在三类 exact read 触碰
  repository 前执行 artifact-level scope gate；未注入时保持既有 staff-only compatibility
  path，未新增路由、ORM、User/Profile 查询或任何写/执行权限。scope contract unit 与
  既有 facade 回归 `12 passed`；新增强制注入 authorizer 的 `ScopedEvidenceReadFacade`，
  避免 owner-scoped composition 忘记安装 gate；增量 mypy/architecture/format/py_compile
  通过。
- 这只是 owner/tenant scope 的本地 Application 合同，不是生产 owner provider、租户
  真源、PostgreSQL current-head/并发证明或人工授权；当前 API 仍 staff-only，Evidence
  hard gate、审批、写入和 execution 总闸继续关闭。

### 2026-08-15：Evidence owner/tenant authority source contract

- 新增纯 Domain `EvidenceScopeSourceV1`，把未来可信 scope source 的最小不可变语义
  固定为 owner、tenant、account、actor 与 exact artifact refs；permission 固定为
  `read_only`，`must_not_execute=true`、`execution_allowed=false`，source content/hash
  不得包含 session/cookie/token/password 等秘密，也不读取 mutable User/Profile/session。
- source 以 candidate-independent root claim 开始，successor 必须绑定 exact predecessor、
  保持 scope identity 不漂移并推进 recorded clock；历史 PIT 只按 recorded knowledge 读取，
  temporal current 受 active/valid window 约束，revoked/expired 不回退旧版本。纯 scope
  Domain/Application/facade 回归 `30 passed`，增量 mypy、architecture、Black/isort、compile
  与 diff-check 通过。
- 这只是 source 语义合同；没有创建 owner/tenant ledger、真实 provider、PostgreSQL
  current-head/并发证明、人工授权或 production route。现有 Django User/session、Account
  owner mapping 与 inactive authority ledger 均不能冒充真源，Evidence hard gate、写入和
  execution 继续关闭。

### 2026-08-15：Evidence owner/tenant authority source strict codec

- 新增 strict `EvidenceScopeSourceV1` codec，完整重建 source 与 nested `ArtifactRef`；
  payload 使用 exact key set/type、canonical UTC `Z` microseconds 和 lowercase SHA-256，
  `identity_hash`/`content_hash`、root/successor、fixed read-only/non-execution semantics
  均由 Domain 重算并复验。未知键、缺键、bool/int 替换、非 canonical 时钟、nested ref、
  chain/hash/fixed tamper 和非 mapping payload 全部 fail closed。
- scope/source/facade codec 回归 `42 passed`；4 个生产文件增量 mypy 无回归，architecture
  audit `0 violations`，Black/isort、compile 和 diff-check 通过。
- 该批仍只是 canonical persistence contract，未创建 ledger/repository/provider，未读取
  mutable User/session/tenant rows，也未接 API、人工授权或 production route；Evidence hard
  gate、写入和 execution 继续关闭。

### 2026-08-15：Evidence owner/tenant authority source Application readers

- 新增 dormant pure Application `GetExactEvidenceScopeSourceV1` 与
  `GetCurrentEvidenceScopeSourceV1` readers。命令只接受 source ID/version、expected content
  hash 与 aware PIT；repository port 要求先完成全表 canonical restore，再返回 exact row 或
  final logical head。exact reader 重新校验 Domain、selector、content hash 与 recorded PIT，
  因而保留 recorded knowledge 之后的历史读取，即使 source validity window 已过期。
- current reader 先做 exact read，再要求 temporal current、final head、稳定 scope identity
  与完整对象/hash 相等；缺失、过期、revoked、已被 successor 替换的候选均返回 `None`，不
  回退旧 active predecessor；future row、类型替换、scope substitution 或 Domain/hash
  tamper 统一 fail closed。source Application/codec/Domain/facade 定向回归 `52 passed`，
  增量 mypy `0 regressions`、architecture audit `0 violations`、Black/isort、compile 与
  diff-check 通过。
- 这是只读 Application 合同，不是 concrete repository 或可信 source provider。当前没有
  owner/tenant immutable ledger、User/session/tenant ORM 取证、PostgreSQL current-head/并发
  证明、人工授权或 production route；Evidence hard gate、写入和 execution 总闸继续关闭。

### 2026-08-15：Evidence owner/tenant authority source schema-only ledger

- 新增零种子 `research_evidence_scope_source_v1` append-only ORM 基座与
  `apps/research/migrations/0028_evidence_scope_source_v1.py`。表逐列保存 Domain/codec 所需的
  scope identity、nested artifact ref、status、recorded/valid clocks、root/supersedes 与
  predecessor、fixed read-only/non-execution flags、canonical payload 及 identity/content
  hashes；数据库约束固定 clock、status、fixed header 与 root/successor XOR，predecessor 使用
  `PROTECT`，所有 save/update/bulk/raw/delete shortcut 继续由 Research evidence guard 拒绝。
- migration 只有一个 `CreateModel`，没有 `RunPython`、`RunSQL` 或默认/现场数据；隔离 SQLite
  schema component `4 passed`，source Application/codec/Domain/facade 与该基座合计 `56 passed`，
  `manage.py check`、`makemigrations --check`、增量 mypy `0 regressions`、architecture audit
  `0 violations`、Black/isort、compile 与 diff-check 通过。
- 这是持久化 schema/guard contract，不是可用的 source provider 或写入闭环。当前没有
  repository full-world restore/append CAS、可信 owner/tenant immutable lifecycle、
  User/session/tenant 取证、PostgreSQL current-head/并发、人工授权或 production route；
  Evidence hard gate、写入和 execution 总闸继续关闭。

### 2026-08-15：Evidence owner/tenant authority source repository

- 新增 `DjangoEvidenceScopeSourceV1Repository` 与 private
  `_DjangoEvidenceScopeSourceV1Store`。public exact/PIT/current-head 读取和 private root/successor
  append 都先恢复整张 ledger，再执行 selector；strict codec、逐列 header、scope identity、
  predecessor FK、单 root/无 fork/orphan/cycle/disconnect、successor Domain validator 和
  recorded PIT 均 fail closed。current-head 即使 terminal/expired 也返回最终 head，Application
  再返回 `None`，不会回退旧 active predecessor。
- private store 只在 repository-owned atomic 与 evidence insert claim 内写入；root/successor
  predecessor CAS、unique collision exact replay、不同内容 conflict、失败事务回滚均有 component
  证据。repository component `6 passed`，与 schema `10 passed`，source Application/codec/Domain/
  facade/plan registry 组合回归 `66 passed`；增量 mypy `0 regressions`、architecture audit
  `0 violations`、Black/isort、compile 与 diff-check 通过。
- 该批仍只是本地 repository/schema contract，不是生产 source provider。尚未取得 PostgreSQL
  空链并发/回滚证据，也没有可信 owner/tenant immutable lifecycle、User/session/tenant 取证、
  人工授权或 production composition；Evidence hard gate、写入和 execution 总闸继续关闭。

### 2026-08-15：Evidence owner/tenant authority source dormant provider adapter

- 新增 `EvidenceScopeSourceV1Provider`。它只接受服务端签发的 source ID/version/content hash
  selector，并通过既有 current Application reader 完整重验 exact source、artifact identity、
  recorded PIT、temporal validity 与最终 head，之后才投影为 `EvidenceScopeGrant`；缺 selector、
  source/artifact substitution、reader unavailable/corruption、revoked/expired source 均 fail
  closed。provider unit `15 passed`，source Domain/codec/Application/schema/repository/facade 组合
  回归 `79 passed`。
- 该 adapter 是 dormant Application contract，不读取 mutable Django User、session、tenant 或
  request，不生成 selector，不提供 writer、人工授权或 route，也不把 source content hash 冒充
  grant projection hash。可信 owner/tenant immutable lifecycle/provider composition、PostgreSQL
  空链并发、production composition、Evidence hard gate、写入和 execution 继续关闭。

### 2026-08-15：EVID-01 下一 slice exit audit

- 对 ScopeSourceV1 的 Domain、strict codec、Application reader、zero-seed ledger、closed-world
  repository 与 dormant provider，以及 Account actor-authority raw ledgers 做了闭环审计。
- 结论：当前仓库没有比 dormant provider 更强、且不依赖真实 immutable owner/tenant lifecycle
  selector issuer、同 alias atomic bundle 和 PostgreSQL 空链/current-head 竞争证据的安全下一小批。
  不新增只按 alias 组装的胶水，避免把零种子账本包装成 production authority。
- EVID-01 继续 active；production owner/tenant read、人工授权、Evidence hard gate、写入和
  execution 保持关闭。下一阶段必须先建立可信 owner/tenant source lifecycle/provider 与其
  deployment/PG 证据，再组装 production read path。

### 2026-08-15：EVID-01 authority provider exception boundary hardening

- 复核发现 owner-scoped scope authorizer 以及 dormant ScopeSourceV1 selector/reader adapter
  对未知数据库、RBAC 或 provider 异常没有统一分类；这会让内部错误穿透 scoped facade，不能
  满足 authority unavailable 时稳定 fail-closed 的边界。现已将未知 `Exception` 统一转换为
  脱敏的 `EvidenceScopeUnavailable`，已知 corruption/unavailable 仍保持既有分类，不捕获
  `BaseException`，也不把异常当作授权成功或 fallback。
- 新增 selector、reader、authorizer 的异常回归与消息脱敏断言；scope-source 单元集为
  `68 passed`，Black/isort、增量 mypy、architecture/audit delta 与 diff-check 通过。
- 这只是本地异常边界加固，不是 owner/tenant authority source：仍没有 immutable lifecycle、
  server-issued selector、同 alias atomic bundle、生产 composition、PostgreSQL race/rollback、
  人工授权或 production route；EVID-01、Evidence hard gate、写入和 execution 继续关闭。

### 2026-08-15：Macro sizing residual output moved into Evidence EVID-03

- 原 Macro sizing 外包任务书的实现资产已完成仓库范围对账，但其 `SizingContextOutput` 同时
  影响直接仓位建议，现登记进 `governance/evidence_output_surfaces.json`：
  `position_impact=direct`、`current_gate_state=not_evidence_integrated_hard_blocked`。当前
  required fields 仅冻结现有 output shape，不把 `calculated_at` 误认成 source observation。
- `EVID-03` 后续必须由可信 source/provider 补齐 source observation time、identity/content
  hash、config/version binding、owner scope、freshness 与 exact-current revalidation；在这些
  证据具备前，SizingContext 不得进入 Evidence-governed input、审批或 execution path。

### 2026-08-13：跨 App 决策读边界与模块循环收口

- Portfolio transition-plan API 不再直接 import SimulatedTrading Application；账户访问由 owner 在启动时注册到 app-neutral registry。registry 缺失时稳定返回 `503`，不会因解耦而绕过账户权限。
- Broker order-detail 不再直接 import Research Application。Research app-root 只注册纯 legacy approval Evidence projector；Broker 对返回字段集合、hash、clock、permission 与 deny markers 做闭合校验，未注册时发布稳定 blocker `broker_order_approval_evidence_provider_unavailable`。
- Account cold-start command 通过 Django app registry 解析 Strategy models，移除 Account→Strategy 静态依赖而不改变初始化步骤或数据。
- 模块依赖治理基线只向下收紧到 `206` edges：`0` bidirectional pairs、`0` cycle components；Account outbound `12`、Strategy inbound `3`，所有全局和 per-app 预算均无 exceeded/stale。

未完成与验证：

- legacy Broker Evidence registry/projector/order-detail 局部测试 `33 passed`；app-neutral Portfolio access registry纯测试已写。Black/isort、AST/py_compile、diff-check和module-cycle guard通过。
- 当前默认Python缺Django/Celery且pytest自动插件缺Playwright，Portfolio API与Account command的完整Django回归未在本环境执行；生产执行总闸和所有inactive合同均未改变。

### 2026-08-14：Evidence composition boundary 与 governance consistency 收口

- 将 Operator Spec approval 的 concrete Django 组装移入 Risk Center-owned `apps/risk_center/evidence_operator_spec_approval_composition.py`，将 lifecycle 的 concrete 组装移入 Research-owned `apps/research/evidence_operator_spec_lifecycle_composition.py`。`core/integration` 仅保留不含 infrastructure import 的兼容导出，Risk Center Interface 直接依赖自己的 composition root。
- 这修复了 governance consistency 唯一失败项 `core_integration_infrastructure_import_growth`（旧的 0→4 concrete imports），不抬高 baseline、不把跨 App ORM 组装下沉到 Application；架构边界与审计扫描均为 0 violations。
- 定向 Application/API 单元回归 `24 passed`；四组 Django component 共收集 `10` 个测试，但在当前环境执行超过 180 秒超时，未计为通过。Data Center catalog `validated=10 datasets`、legacy fact guard、current-data `49 surfaces` 与 Celery `87 registered task(s)` 均通过。
- 本地验证：`python scripts/check_governance_consistency.py`、`python scripts/verify_architecture.py --include-audit --format text` 均通过。生产人工审核、PostgreSQL 并发和真实数据仍未完成，Evidence/decision hard gate 与 execution 总闸保持不变。

### 2026-08-14：Evidence composition Django component contract 回归

- 修正 approval write-flow 测试对 raw subject timestamp tamper 的断言：subject ledger seal 失效必须先于 approval 时序检查，不能把篡改误报成 `predates` 业务时序错误；生产恢复顺序保持 fail closed，不改实现。
- Risk Center/Research 五组隔离 component（`--no-migrations`）合计 `22 passed`。这只证明 SQLite/no-migrations 下的软件恢复与篡改合同；真实迁移、PostgreSQL 并发、生产人工审批、真实数据与 Evidence hard gate 仍未完成，execution 总闸继续关闭。

### 2026-08-15：Account Physical v2 migration-state drift correction

- VPS candidate deploy exposed a repeatable Django warning that account models had changes
  not reflected in migrations. `python manage.py makemigrations --check --dry-run` reproduced
  one drift: `acct_phys_v2_fixed_ck` was structurally equivalent but serialized differently
  between `PhysicalAccountRowObservationV2Model` and migration `0042`.
- Added schema-only `account.0054_normalize_physical_v2_fixed_constraint` (remove/add the
  same named CHECK; no data operation, seed or backfill). `makemigrations --check --dry-run`
  now reports `No changes detected`; `manage.py check` passes. Isolated SQLite forward,
  reverse and re-forward of `0054` all passed.
- This removes the model-state warning for the next deployment, but does not claim that
  production PostgreSQL migration/rollback or Evidence owner authority is complete; the
  production hard gate and execution deny remain unchanged.

## 三、实施阶段

### M0：冻结与设计收口

- 新建独立计划文档、ADR 和 owner/接口矩阵。
- 从当前干净主线另开 `dev/` 分支；不触碰现有未提交的 Dashboard/Research 测试改动。
- 冻结新增旁路决策、计划更新和 Broker 裸执行入口。
- 盘点所有能影响仓位的输出、TUI action、SDK/MCP入口和旧 Transition Plan 写路径。

### M1：Evidence Contract 与账本

- 实现 Domain 合同、传播算法、append-only ORM 和只读 API。
- 为 Data Center、Regime、Policy、Pulse、Alpha、Signal、R1–R8、Strategy/Portfolio 建立 Application adapter。
- 实现 Operator Spec 和风险策略的数据库注册、审批、激活流程。
- 旧输出生成非持久化兼容 Envelope：`legacy_unverified + DISPLAY_ONLY`。
- 不改变现有结果表和 canonical hash。

### M2：Track Record 与 TUI

- 先以 R7 完成首个端到端 Track Record，再验证 R8 的“确定性算法+预测输入”传播。
- 依次接入 R1/R3/R6、R2/R4/R5 和现有生产决策模块。
- 更新 TUI schema、compiler、runtime 和 Workbench renderer。
- 所有决策 primary action 通过编译和运行时 Evidence Binding 检查后，才允许进入切换清单。

### M3：Policy Benchmark

- 建立账户基准定义、生命周期、每日估值和再平衡回执。
- 增加账户 TUI 配置与显式批准流程。
- 首次激活后从 live inception 开始影子净值，不回填历史。
- Audit 仅在共同日期、时钟、币种和 coverage 对齐后开放比较。

### M4：Attestation、Risk Gate 与 Broker

- 将 `decision_rhythm` 旧计划写路径改为 Portfolio Application facade，禁止原地修改 payload。
- 实现签署、主动风险计算、预算预约、证伪复核案件。
- 将 receipt/hash 纳入 Broker approval digest，在四个执行节点重验。
- 更新 Signal/Portfolio/Benchmark Celery outcome 契约以及 Task Monitor 告警投影。
- 完成旧 SDK 的只读兼容和执行阻断错误码。

### M5：生产硬切换

- 切换前冻结新审批、打开 Broker kill switch、暂停 Agent lease，并运行只读预检。
- 应用 schema-only migration，注册并激活数据库 Operator Spec 和保守风险策略；所有 artifact 初始化为 SHADOW。
- 无新 receipt 的 `WAITING_APPROVAL/READY/LEASED` 订单转为 `DECISION_REVIEW_REQUIRED` 并释放租约。
- 已提交、部分成交和已成交订单保留原状态；现有持仓标记 `legacy_unattributed/SHADOW`，允许安全减仓但不能基于旧信号加仓。
- Web、Worker、Agent 同版本部署并完成 smoke/reconciliation 后解除 kill switch。
- 正式环境没有 warning-only 或绕过开关；回滚只能重新打开 kill switch，不能回退到可绕过新门禁的旧执行路径。
- Append-only 账本永久保留，不随 UI 或调度回滚删除。

## 四、测试与验收

### 测试包

- Domain：分类正交、传播、hash/clock、permission 交集、Promotion 不继承、版本/horizon 隔离。
- Track Record：完整分母、`n=0`、`n_eff`、未来证据、基准与 CI、漂移和版本错配。
- Risk：主动权重、TE、换手、family 聚合、拆单、并发额度争抢和 safe harbor。
- Persistence：ORM/QuerySet/bulk/raw update/delete 绕过、并发 first-winner、幂等与 fork/tamper。
- Benchmark：入金出金收益中性、股息利息、拆股、成本、再平衡、节假日、缺价和 FX 阻断。
- E2E：Plan → 签署 → 授权 → Broker批准 → lease → submitting → fill → 额度结算。
- 失效场景：审批后 Promotion 过期、freshness 下降、基准换版、证伪触发，提交前全部阻断。
- TUI：所有 view type 永久显示 Strip，`n=0` 与 unavailable 区分，键盘/屏幕阅读器和三种 viewport 可用。
- Migration：zero-seed、zero-backfill、往返迁移、旧计划和订单状态转换。
- 性能：批量 Evidence resolve，无 TUI N+1；Broker 提交只读本地 receipt，不调用外部网络。

必须运行相关 Portfolio/Risk/Broker/Signal/Task Monitor 测试、架构 guard、增量 mypy、TUI compiler/JS/build，以及项目规定的 TUI、Terminal、SDK、SSL 最小回归包。新增任务同步登记 `celery_task_contracts.json`，current/latest 基准接口登记 `current_data_contracts.json`。

### 最终验收

- 任意决策输出都能还原分类、数据 lineage、版本、Promotion、Track Record 和有效权限。
- `n=0`、SHADOW、ADVISORY、缺基准或证据不可核验时，无法通过任何系统入口增加模型归因风险。
- R8 明确显示“确定性优化方法+预测/估计输入”，不会制造虚假精确感。
- 每笔新增主动风险都绑定人工签署、证伪条件、风险授权和政策基准。
- 证伪触发会阻断新增风险并生成复核案件，但不会自动平仓。
- 每个账户从明确 inception 开始持续获得扣成本、同现金流口径的政策基准对照。
- 旧记录可读、不可伪装为已验证；旧客户端无法绕过新执行闸门。

## 五、明确假设

- Evidence 基础设施完成不等于 R1–R8 ready；真实 Publication、PIT、OOS、Promotion 和 consumer 验收仍须独立完成。
- 所有金融阈值、Operator Spec 和基准定义均以数据库 active version 为真源；无 active 记录时 fail closed。
- 不新增 Classic Django 业务页面、不新增 raw MCP tool、不创建 Docker 文件。
- 不把 Evidence 业务规则放入 `shared/`；Research 定义合同，Data Center/Audit 提供证据，Risk Center/Portfolio执行门禁，TUI负责强制展示。
- 历史 replay 与 live OOS 严格隔离，任何旧数据都不自动获得新证据等级。

## 2026-08-15 EVID-02 PostgreSQL 并发 harness 边界

- 新增 `tests/settings_evidence_scope_source_v1_postgres.py` 与
  `tests/component/research/test_evidence_scope_source_v1_postgres_concurrency.py`，仅针对
  `EvidenceScopeSourceV1` ledger 提供显式 opt-in 的 PostgreSQL 证据 harness。
- harness 覆盖空链 root first-winner、同 predecessor successor 单赢家，以及异常回滚后无残留行；URL
  必须是本地/测试服务且数据库名同时含 `evidence` 与 `test`，非空库、SQLite、VPS/生产 host 均拒绝。
- 默认运行保持 `3 skipped`；本轮未取得 disposable PostgreSQL 实际运行证据（Docker daemon 当前未能响应），
  因此 `EVID-02` 仍为 planned，不能把 SQLite 或测试收集结果写成 PostgreSQL 并发通过。

2026-08-15 追加尝试使用本机 `127.0.0.1:5432` 的临时 PostgreSQL 服务创建受约束的
`evidence_scope_test_20260815` 数据库；连接在 3 秒超时窗口内失败，数据库未创建，harness
未运行。该结果只确认当前本机 PostgreSQL/Docker 工具链仍不可用，不改变 `EVID-02` 的
planned 状态，也不将任何 SQLite、VPS 或生产库结果计为并发证据。

随后本机隔离 PostgreSQL 容器恢复可用后，修正 harness 缺少
`pytest.mark.django_db(transaction=True)` 的测试隔离声明，并让两个 successor 候选保持
同一 artifact identity、仅以不同 validity 窗口形成合法内容竞争。使用专用数据库
`evidence_scope_test_20260815`（容器 `postgres:18.4`，数据库创建前为空，测试后已删除）运行：

```text
AGOM_EVIDENCE_SCOPE_PG_CONCURRENCY_EVIDENCE=1
AGOM_EVIDENCE_SCOPE_PG_TEST_DATABASE_URL=postgresql://<local-test-user>@127.0.0.1:5432/evidence_scope_test_20260815
python -m pytest tests/component/research/test_evidence_scope_source_v1_postgres_concurrency.py -q --create-db --confcutdir=tests/component/research -p no:cacheprovider
... 3 passed in 207.58s ...
```

这是真实本机 PostgreSQL 的空 root first-winner、同 predecessor 单 successor 和 rollback/no-orphan
软件证据；不接触 VPS/生产库，也不证明生产 alias、owner/tenant lifecycle、人工授权、
publisher/runtime 或 execution gate。`EVID-02` 因此仍为 planned，仅关闭该本地 harness 子项。

## 2026-08-15 EVID-01 scope grant integrity hardening

`EvidenceScopeAuthorizer` 现在在接受 provider 返回的 grant 后重新执行完整的
`EvidenceScopeGrant` invariant，再核对 content hash；provider 不能通过替换 permission、
identity 或 scope 字段并重算 hash 来绕过 `read_only`/scope 合同。scope ID、version、actor、
tenant、account token 也统一要求严格字符串、无空白且长度不超过 192。

新增 permission substitution（重算 hash）和非法 token 回归。EVID scope/source/facade 全套
回归 `74 passed`，增量 mypy 无 regressions，Black/isort/diff-check 通过。该 slice 仍只是
本地 fail-closed authority boundary；没有 immutable owner/tenant lifecycle、真实 provider、
PostgreSQL 并发、人工授权或 production route，`EVID-01` 与 Evidence hard gate、写入和
execution 继续关闭。

## 2026-08-15 EVID-01 Application selector boundary hardening

统一 `EvidenceScopeSourceV1` Application reader 与 dormant provider selector 的 identity/version
令牌边界：`source_id`、`source_version` 必须是无空白、非空且不超过 192 字符的 bounded canonical
token。这样入口校验与 Domain、codec、repository 及 ORM `max_length=192` 保持一致；超长 selector
在读取或投影 grant 前即 fail closed，不会依赖后续层级补救。

新增 Application command 与 provider selector 的超长令牌回归；scope source Application/provider
聚焦回归 `78 passed`，Black/isort、增量 mypy、治理一致性和 diff-check 通过。此项只是本地输入
边界加固，不创建 selector issuer、immutable owner/tenant lifecycle、production composition 或
route；`EVID-01`、Evidence hard gate、写入和 execution 继续关闭。

## 2026-08-15 AUD-01 authority snapshot token boundary hardening

`SystemAuditAuthoritySnapshot` 的 actor、tenant、owner 与 role 现在共享 bounded canonical token
边界：必须非空、无首尾/内部空白且不超过 192 字符；authority content hash 在序列化前也执行
同一校验。这样 scope identity 不能通过异常空白或超长值进入 provider-issued snapshot，再由
重算 hash 掩盖输入不规范。

新增空白/超长 token 回归并保持 authority/provider 未接线、publisher `publisher_not_wired` 和
query fail-closed 语义不变。该 slice 只收紧本地 composition contract；没有 authenticated
authority source、tenant/owner lifecycle、durable publisher、production route 或审计运行时接入，
`AUD-01` 与 AUD-02/03 依赖状态不变。

同一边界已同步到 `SystemAuditReaderContext` 的直接 query contract：actor 与 role selector
不能通过空白或超长值绕过 canonical context 构造。query unit `14 passed`，与 composition、
outbox dispatch/metrics runtime 聚合回归 `46 passed`；这仍只是 dormant read contract，不能替代
真实 authenticated/RBAC authority source。

## 2026-08-15：Evidence hard-gate next-slice exit audit

对当前最高优先级的 Evidence/Broker 执行链做了只读复核，结论是本地没有可以安全开启终态的
production slice：

- `apps/broker_execution/application/evidence_gate.py` 的
  `broker_order_evidence_integrated()` 仍固定为 `False`，create/approve/lease/submitting
  四个节点继续 fail closed；这是当前保护行为，不是待绕过的测试门槛。
- `governance/evidence_output_surfaces.json` 的 66 个 surface 中，15 个直接影响仓位的
  surface 仍为 `integrated=0`；`SizingContextOutput`、`AdvisorOrderIntent`、TransitionPlan
  与 OrderDraft 没有可证明的 owner-scoped canonical Evidence/consumer binding。
- Risk Center 的本地 policy/approval ledger 与 SQLite component 不能替代 production
  composition；没有真实 Risk policy source、Broker execution scope、Portfolio exact plan/
  approval、Research execution-eligible Envelope/TrackRecord provider，且相关 production
  composition 尚未注册。
- Account owner/tenant authority 仍是 dormant、zero-seed raw ledger。禁止从 mutable
  User/Profile/session/request、数据库 alias 或现场 hash 推导 authority；本机 PostgreSQL
  first-winner/rollback harness 只证明 disposable local PostgreSQL 软件行为，不计作 VPS/生产
  alias 证据。

在当前候选 `dev/next-development@45281620a8739ee666a1b20e6c6511c0b8101111` / release
`20260815230537` 上，远端只读 inventory 进一步确认 auth-context、User authority、RBAC
authority、actor bundle 与 Evidence scope source ledger 均为 `0` 行。这证明 schema 没有 seed/
backfill，不证明 authority 已存在；对应 scope-provider 与 actor-authority application 回归为
`29 passed`，仍是 dormant read contract。

因此本轮不新增一层只按 alias 拼装的胶水，也不接 Broker issuer、execution consumer 或生产路由。
下一真实依赖固定为：不可变 tenant/owner lifecycle、authenticated staff/tenant/owner provider、
Research/Portfolio/Risk/Broker 同源 exact bundle，以及合格 staging/production PostgreSQL
并发与回滚证据。完成这些前，EVID-01/EVID-03、AUD-01、写入和 execution 总闸保持关闭。

## 2026-08-16：EVID-01 当前候选 authority inventory 复核

在当前 production candidate `e167ab2fc748e4c93d2622f93fa8cc75442b2bb6` /
release `20260816004134` 上，通过只读 PostgreSQL 查询复核了 0050–0053 migration 与
authority 账本行数。0050、0051、0052、0053 均已应用；auth-context、User/RBAC raw
authority、actor source、Evidence scope、subject/evidence/receipt 账本均为 `0` 行。
机器摘要见
[`evid-01-authority-inventory-2026-08-16.json`](../deployment/evid-01-authority-inventory-2026-08-16.json)。

这确认当前部署是 schema-ready/zero-seed，而不是已经存在可用的 owner/tenant authority。
不得从 mutable User/Profile/session/request、数据库 alias 或现场 hash 推导或回填 authority；
EVID-01、Evidence hard gate、写入和 execution 继续保持关闭。下一真实交付仍是 owner-issued
immutable lifecycle、authenticated scoped provider、同 alias exact bundle、人工授权和
production PostgreSQL 并发/回滚证据。

## 2026-08-16：EVID-01 scope grant owner binding hardening

`EvidenceScopeGrant` 现在显式保存 `owner_id`，并将其纳入 canonical content hash；
`EvidenceScopeSourceV1Provider` 从 immutable source 到 grant 的投影逐字段保留 owner，避免
scope grant 只绑定 actor/tenant/account 而丢失 owner 维度。scope/source 单元回归 `37 passed`，
与 Data Center structure/architecture guard 聚合 `46 passed`，增量 mypy regression 为 `0`。

这只是本地 owner identity/contract 加固，未创建 owner/tenant lifecycle、selector issuer 或
production composition，也未读取 mutable User/session/tenant；人工授权、PostgreSQL 并发与
Evidence hard gate、写入和 execution 继续关闭。

## 2026-08-16：Evidence hard-gate critical test contract alignment

CI 暴露的关键执行测试仍假设订单可以在 Evidence 未接入时审批、租赁或进入 Fake Agent
流程。现已将 `tests/critical/test_risk_and_order_safety.py` 与
`tests/critical/test_agent_and_recovery_safety.py` 对齐当前 fail-closed 合同：创建/审批/租赁
及 Fake Agent 入口稳定返回 Evidence 阻断，订单保持 `WAITING_APPROVAL`，不触发 broker、
snapshot、lease 或 fill 副作用。critical 回归 `13 passed`。

该 slice 只修正测试合同，没有放宽 `broker_order_evidence_integrated()`、没有创建生产
Evidence publisher/authority，也没有解除写入或 execution 总闸。全仓 mypy debt ceiling 和
module-cycle baseline 仍需独立治理，不能用提高基线或扩大 allowlist 冒充修复。

## 2026-08-16：EVID-01 scope grant nested artifact invariant hardening

`EvidenceScopeGrant` 与 `EvidenceScopeAuthorizer` 现在在 scoped boundary 重新执行嵌套
`ArtifactRef` 的完整 value-object invariant。这样 provider 即使原地篡改请求 artifact 并重算
grant content hash，也不能把非法 artifact identity 伪装成合法 owner-scoped grant；请求在进入
provider 前也会 fail closed。

新增 nested artifact mutation / provider hash-recompute 回归；scope/source/provider/facade focused
回归 `71 passed`，Black/isort、增量 mypy regression `0`、architecture/audit `0 violations`。
`ruff` 当前环境未安装，未将其记为通过。该 slice 仍只收紧本地 Evidence authority boundary，
不创建 immutable owner/tenant lifecycle、selector issuer、production composition 或 route；
EVID-01 仍 active，EVID-02/EVID-03、人工授权、PostgreSQL 生产证据、Evidence hard gate、写入和
execution 继续关闭。

## 2026-08-17：EVID-01 authority inventory candidate binding guard

当前候选 `443658d33159dd80a35b3001ae2c8505113e3fff` / release `20260816223921` 的
registry、cutover candidate、deployment preflight、VPS runtime verification 与只读
authority inventory 已一致。`tests/unit/test_evid_01_authority_inventory_evidence.py`
不再固定某一个历史文件，而是从当前 cutover candidate 唯一匹配 preflight、runtime 与
`evid-01-authority-inventory` artifact，并校验 preflight SHA、OCI revision、runtime image
及 `blocked_zero_seed_authority`/12 表全零状态；focused 回归 `1 passed`。

该 guard 只防止旧 release、旧 runtime 或旧 zero-seed inventory 串入当前候选，不创建或
回填 authority，不读取 User/Profile/session 现场状态，不接 production writer，也不改变
Evidence hard gate。immutable owner/tenant lifecycle、authenticated scoped provider、同
alias exact bundle、人工授权以及 PostgreSQL production race/rollback 证据仍缺，
`EVID-01` 保持 `active`，`EVID-02`/`EVID-03` 与写入/execution 继续关闭。

## 2026-08-19：EVID-02 offline PostgreSQL evidence collector/report contract

新增纯 Application `apps/research/application/evid_02_postgres_evidence.py`，以及
`scripts/record_evid_02_postgres_evidence.py`。collector 只接受固定
`tests/component/research/test_evidence_scope_source_v1_postgres_concurrency.py` 的机器结果，
严格校验本地/测试 PostgreSQL、disposable/empty-before、三项 root/successor/rollback
case 的逐项 facts、UTC 时间、完整 case 集和 secret 字段边界；报告由逐项结果推导，不能由
caller 自报 aggregate `passed`。报告明确标记 `offline_disposable_postgresql_software`、
`production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`，
并把 current-head read-only audit 与 human approval 缺口记录为 `not_collected`。

新增 `tests/unit/test_evid_02_postgres_evidence.py`，覆盖 deterministic canonical bytes/hash、
缺失/重复/未知 case、skip/inconsistent facts、SQLite/远程/production host、非 disposable
数据库、UTC/secret/unknown-field、不可伪造 human approval/head audit，以及 dry-run、
content-addressed append-only writer collision；focused 回归 `15 passed`。

该 slice 只完成 EVID-02 自动采集的离线报告合同，不连接 PostgreSQL、Risk Center approval
writer、VPS/production database 或真实审核人；不把 `EvidenceScopeSourceV1` harness 误称为
approval proof。`EVID-02` 仍为 `awaiting_production`，registry exit gate、EVID-01 authority
要求、Evidence hard gate、写入和 execution 继续保持 fail-closed。

## 2026-08-19：EVID-02 current-head/approval link audit contract

在离线采集报告之上新增纯 Application `apps/research/application/evid_02_head_audit.py`
与显式 dry-run/append-only CLI `scripts/record_evid_02_head_audit.py`。输入只接受外部捕获
的 `evid-02-head-audit-snapshot.v1`：严格校验 UTC-Z、PIT 截止、全链 root/predecessor/head、
分叉/孤儿/循环/未来行、approval→activation 的 exact operator/version/definition 绑定，
并拒绝未知键与秘密字段。报告固定为 `production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`、`human_approval_status=not_collected`；写入仅使用
内容寻址本地工件，默认不写且不触碰数据库或 approval writer。

新增 `tests/unit/test_evid_02_head_audit.py`，覆盖空账本、线性 head、缺失/漂移引用、分叉、
孤儿、断根、时钟回退、未来 PIT、未知/秘密字段、非 canonical 时间、稳定序列化与报告
内容哈希；EVID-02 离线报告与 head audit 合计 `29 passed`，增量 mypy、Ruff、Black、isort
通过，债务门禁需以命令最终输出为准。

该 slice 只完成“外部快照→fail-closed current-head 报告”的本地合同，不读取生产 PostgreSQL、
不接 Risk Center approval/activation writer、不生成真实并发/回滚或人工审批证据。`EVID-02`
仍为 `awaiting_production`，EVID-01 authority、生产双连接 first-winner/rollback、真实
approval owner/reviewer 与 Evidence hard gate 继续保持 fail-closed。

## 2026-08-19：EVID-01 当前 HEAD VPS authority inventory 只读验收

当前 `dev/next-development@0ad5df129fbc5d0d6c3030287a0a88c83b6ae871` 已按 code-only、保留
PostgreSQL/Redis 数据卷、Celery enabled 的 `-Upgrade` 流程发布为 release `20260819193755`，
镜像为 `sha256:571940d6198ebe4c2c6b1774d8c51b4893d708d9e7d5e057c3890525d045898c`。部署
verifier 对 Caddy domain/TLS、HTTPS health、容器、Django check、迁移/schema、TUI registry、
Qlib、Celery ping 与部署前 PostgreSQL backup 全部通过；报告为
`dist/remote-build-reports/remote-build-report-20260819193755.json`。

在同一 release/web 容器内以 PostgreSQL 只读查询复核 account 0050–0053 migration，并逐表
读取 EVID-01 约定的 12 张 authority/evidence ledger/root-lock 表；12 张表的 row count 均为
`0`。机器证据落盘于
[`docs/deployment/evid-01-authority-inventory-2026-08-19-1156.json`](../deployment/evid-01-authority-inventory-2026-08-19-1156.json)，
结果固定为 `blocked_zero_seed_authority`。

这一步只证明当前候选的运行身份、schema/migration 和 zero-seed 状态，不证明 authority
lifecycle、authenticated owner/tenant provider、同 alias bundle、人工授权、生产 writer 或
PostgreSQL race/rollback。严禁从 mutable User/Profile/session/request 现场 hash 或回填历史；
`EVID-01` 继续 `active`，Evidence hard gate、写入与 execution 继续 fail-closed。

## 2026-08-19：M5 candidate `20260819195103` / EVID-01 inventory 重绑验收

共享 candidate binding 已切换到 `dev/next-development@0ad5df129fbc5d0d6c3030287a0a88c83b6ae871`
、release `20260819195103`，并在 `governance/active_plan_registry.json` 的 M5 `next_gate`
中同步该 candidate。当前 VPS `current` 与 web/celery image 均为该 release；最新只读 verifier
确认 Caddy/TLS、HTTPS health、容器、Django check、迁移/schema、TUI registry、Qlib、Celery
ping、备份和 healthcheck 通过。

对同一 candidate 重新执行 PostgreSQL 只读盘点，account 0050–0053 均已应用，EVID-01 约定的
12 张 authority/evidence ledger/root-lock 表仍全部为 `0`。对应 runtime 与 inventory 工件为
[`vps-runtime-verification-2026-08-19-1210.json`](../deployment/vps-runtime-verification-2026-08-19-1210.json)
和 [`evid-01-authority-inventory-2026-08-19-1210.json`](../deployment/evid-01-authority-inventory-2026-08-19-1210.json)，
静态 candidate-binding 回归 `1 passed`。

这只是 candidate binding 与 zero-seed 只读验收；不代表 M5 角色化浏览器 UAT、写后 receipt/
refresh、14 日观察、restore/rollback 或 owner/reviewer 已完成，也不代表 EVID-01 的
authenticated owner/tenant lifecycle、同 alias bundle、人工授权、production writer 或
PostgreSQL race/rollback 已存在。`EVID-01`、M5、Evidence hard gate、写入和 execution 继续
fail-closed。

## 2026-08-19：EVID-01 offline authority-inventory report contract

新增纯 Application 合同
`apps/research/application/evid_01_authority_inventory.py` 与显式
`scripts/record_evid_01_authority_inventory.py`。输入仅是外部受控的
`evid-01-authority-inventory-snapshot.v1` JSON；解析器固定 production/PostgreSQL/public、
0050–0053 account migrations、12 张 authority/evidence/root-lock 表和 read-only 语义，
并对候选 commit/release、UTC-Z 微秒时间、非负严格整数、未知键及递归 secret 字段
fail-closed。报告由逐表 row count 确定性推导：全零为 `blocked_zero_seed_authority`，
任一非零为 `blocked_unverified_authority`；报告永远固定
`production_claim=false`、`production_ready=false`、`authority_ready=false`、
`runtime_enablement=not_authorized`。

命令默认只输出 canonical summary；仅显式 `--write --output-root` 才在本地内容寻址目录
追加 JSON 与 SHA-256 sidecar，重复写入 exact replay，不覆盖既有工件。新增
`tests/unit/test_evid_01_authority_inventory.py`，覆盖 zero/nonzero outcome、schema/type/
candidate/backend/time/secret tamper、无 ORM/网络边界、dry-run、append-only collision 与
重复写入；EVID-01 focused 回归为 `16 passed`，Ruff/Black/isort、增量 mypy、全量 debt
ceiling、governance consistency 均通过。

该 slice 只完成“外部快照→fail-closed 本地报告”合同，不连接 PostgreSQL/VPS，不读取或
回填 User/Profile/session，不创建 owner/tenant lifecycle、authenticated provider、人工
授权、production writer，也不提供 PostgreSQL 双连接 race/rollback 证据；因此不改变
registry 状态，`EVID-01` 继续 `active`，Evidence hard gate、写入与 execution 继续
保持 fail-closed。

## 2026-08-19：EVID-01 offline contract candidate deployment and observation

提交 `0c92cf6357ea2e33877319342745fb4eadde103f` 的四条必需 CI 已全部成功（Security、
Architecture、Consistency、Fast Feedback；Python 3.11/3.13 与完整 production mypy debt
ceiling 均通过）。随后按 code-only `-Upgrade`、保留 PostgreSQL/Redis 数据卷、启用 Celery
发布到 VPS，release `20260819210655`，镜像
`sha256:af5bb7953e42d7842151109edce1d6add7a9e12236c0a54e57273e6eaa493c2e`。部署 verifier
确认 Caddy/TLS、HTTPS health/ready `200`、web healthy、Celery worker/beat/ping、Django
check、迁移/schema、TUI registry、Qlib 与备份均通过；只读运行摘要见
[`vps-runtime-verification-2026-08-19-1334.json`](../deployment/vps-runtime-verification-2026-08-19-1334.json)。

在同一 release/web 容器中执行只读 PostgreSQL 查询，0050–0053 均已应用，EVID-01 约定
12 张 authority/evidence/root-lock 表全部为 `0` 行；原始快照见
[`evid-01-authority-inventory-snapshot-2026-08-19-1332.json`](../deployment/evid-01-authority-inventory-snapshot-2026-08-19-1332.json)，
旧版兼容验收工件见
[`evid-01-authority-inventory-2026-08-19-1332.json`](../deployment/evid-01-authority-inventory-2026-08-19-1332.json)，
新的 canonical report 内容寻址工件见
[`evid-01-authority-inventory/9d/9dc07b28dd278133a1f2dab078a0c2c3c06862fa9094a9e2e78c3143bcd5162d.json`](../deployment/evid-01-authority-inventory/9d/9dc07b28dd278133a1f2dab078a0c2c3c06862fa9094a9e2e78c3143bcd5162d.json)。

这次部署只验证该代码候选的运行身份、短时只读健康与 zero-seed；没有执行业务登录/写入、
authority backfill、destructive migration、restore/rollback 或人工审批。M5 的 registry/
cutover candidate 仍绑定此前的 TUI 候选，本非-TUI slice 不自动重绑观察窗口；ready 仍含既有
`etf_net_flow` degraded/stale 观察。authenticated owner/tenant lifecycle、同 alias bundle、
人工授权、production writer、角色化浏览器 UAT、14 日 telemetry、PostgreSQL race/rollback
和 Evidence hard gate 继续 fail-closed。

## 2026-08-20：当前候选 EVID-01/AUD-03 PostgreSQL 只读盘点

在当前 VPS release `20260820012016` 的 web 容器内，以只读 Django/PostgreSQL 查询复核了
account `0050`–`0054`、agent_runtime `0004` 与 audit `0012` migration；均已应用。EVID-01
约定的 authority/evidence/root-lock 表仍全部为 `0` 行，另观测到
`audit_system_outbox=0` 与 `audit_system_event=0`。本次没有创建、更新、删除、回填或触发
任何业务写入。

该证据只确认当前候选的 schema、zero-seed authority 状态和“当前没有 outbox backlog”；空
outbox 不能证明 durable publisher、dispatcher claim/delivery、authenticated owner/tenant
authority 或同 UOW 双写已接通。`EVID-01` 与 `AUD-01/AUD-03` 的生产 writer/authority、
PostgreSQL race/rollback、migration/restore/owner sign-off 仍保持 fail-closed。

## 2026-08-20：EVID-01 formal candidate VPS acceptance recheck

按当前 active registry 的正式候选
`f3881a04cf0b5d5bff5d2b7e5a6bf25d523667e2` / release `20260820043710` 直接运行
`scripts/deploy_vps_verify.py --expected-commit ...`，验证器明确拒绝候选绑定：远端当前实际
运行的是 `7cf7e984373af71b6f96b234cefb78b5f319d770` / release `20260820145119`，镜像
`sha256:6af515cee168cb4a406c158078f73eeab7e7931f331fbbff98b892f9ff701dca`。因此本轮没有
把当前运行版本的健康结果拼接到 `f388...`，也没有生成或写入伪造的
`vps-runtime-verification-*` / `evid-01-authority-inventory-*` 候选工件。

对远端当前实际版本（`7cf...`）另行完成只读复核：expected-commit verifier exit `0`；
Caddy/TLS、Django check、0050–0053 migration/schema、TUI registry、Qlib、备份、资源、
Celery worker/beat/ping 均通过；HTTPS `/api/health/`、`/api/ready/`、`/api/`、
认证后的 `/api/tui/`、`/api/policy/status/`、`/api/audit/health/`、
`/api/audit/metrics/` 均为 `200`。认证后的 `/api/terminal/runs/` 保持预期
`503 queued_runtime_not_wired`，`/api/regime/current/` 保持
`503 decision_runtime_blocked` 与 `must_not_use_for_decision=true`。同一远端 PostgreSQL
只读盘点（2026-08-20 08:42:33Z）确认 0050–0053 均已应用，EVID-01 约定的 12 张
authority/evidence/root-lock 表全部为 `0` 行。

这证明当前实际运行版本健康且 authority 仍 zero-seed，但不满足 formal `f388...` candidate
binding；`tests/unit/test_evid_01_authority_inventory_evidence.py` 仍诚实地失败（缺同
候选 runtime/inventory 工件）。在 release owner 明确重绑候选并重新取得同一 commit/release/
image/matrix 证据前，`EVID-01`、M5、AUD-01、写入与 execution 继续 fail-closed；本轮未做
业务写入、authority 回填、生产 restore/rollback、角色化 UAT、容量/chaos 或 owner/reviewer
签字。

## 2026-08-21：EVID-02 disposable PostgreSQL concurrency harness acceptance

在本机一次性 `postgres:16-alpine` 容器的空数据库
`evidence_scope_test_20260821` 中，使用隔离设置
`tests.settings_evidence_scope_source_v1_postgres`、显式测试开关和
`--confcutdir=tests/component/research` 运行固定并发套件：
`tests/component/research/test_evidence_scope_source_v1_postgres_concurrency.py`，结果为
`3 passed`（本次带 `--durations=0` 的 pytest 输出为 `15.48s`，进程墙钟
`2026-08-20T20:10:42.331802Z`–`2026-08-20T20:11:00.639474Z`）。空根 first-winner、同
predecessor successor first-winner 与 outer-transaction rollback 三项事实分别为
`(winner,conflict,rows)=(1,1,1)`、`(1,1,2)`、`(0,0,0)`；测试数据库已在取证后删除。

原始输入为
[`evid-02-postgres-concurrency-run-2026-08-21.json`](../deployment/evid-02-postgres-concurrency-run-2026-08-21.json)，
通过离线 recorder 生成的 canonical 内容寻址工件为
[`a27e193f53910cdb4395cc88d4d96fb04fcda71f2f191dbda7df2626299e6df8.json`](../deployment/evid-02-postgres/a2/a27e193f53910cdb4395cc88d4d96fb04fcda71f2f191dbda7df2626299e6df8.json)，
SHA-256 为 `a27e193f53910cdb4395cc88d4d96fb04fcda71f2f191dbda7df2626299e6df8`；
unit 合同与 head-audit 回归为 `29 passed`，dry-run 与 append-only 写入均成功。

该工件固定 `evidence_scope=offline_disposable_postgresql_software`、
`production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`；
它只证明本地 PostgreSQL 软件层的双连接 first-winner/rollback 合同，不读取既有 production
ledger，`head_audit` 与 `human_approval` 均保持 `not_collected`。因此 `EVID-02` 仍为
`awaiting_production`，真实 VPS PostgreSQL race/rollback、current-head snapshot、Risk
Center approval、owner/reviewer 签字和 Evidence hard gate 继续 fail-closed。

## 2026-08-21：EVID-02/STRAT-01 VPS 只读账本盘点

在当前 VPS 实际运行的 `dev/next-development` commit
`4c49dd8a247bf83984346984c1663842e670a2fe` / release `20260821024537` 的 web 容器内，
以 Django PostgreSQL connection 的只读 `SELECT COUNT(*)` 复核 EVID-02 approval/activation
相关表。`risk_center_evidence_operator_spec_subject`、
`risk_center_evidence_operator_spec_approval`、`research_evidence_operator_spec_approval`、
`research_activated_evidence_operator_spec`、`research_r6_activation_authorization`、
`research_evidence_operator_spec`、`research_evidence_track_record` 与
`research_evidence_envelope` 均为 `0` 行；同一运行态 `/api/health/` 与 `/api/ready/` 均为
`200`。空 rows 按既有 `evid-02-head-audit-snapshot.v1` 合同解析为 approval/activation
`empty`、无 current head，`human_approval_status=not_collected`。

同一只读盘点还检查了 STRAT-01 的 canonical ledger families：`research_r1_` 至
`research_r8_` 共 `65` 张表、`portfolio_r4_`/`portfolio_r5_`/`portfolio_r8_` 共 `7` 张表，
以及四张 `equity_forecast_baseline_*` 表，全部为零行；R1–R8 依赖的 Data Center actual/PIT、
macro-factor 与 market-structure calendar/series 表也全部为零。结构化盘点工件为
[`evid-02-strat-01-vps-readonly-inventory-2026-08-21.json`](../deployment/evid-02-strat-01-vps-readonly-inventory-2026-08-21.json)，
SHA-256 为 `09d628c3070068e621bc3550bd0d20a70669274c29977c3ddfbc5006fafbf0e5`。

这次验收只证明当前候选健康、schema 可读和 canonical owner/evidence 账本为空；没有创建、
更新、删除、回填、人工审批或 rollback，也没有把现有 Data Center facts 现场提升为 owner/
definition/policy 证据。因此 `EVID-02` 继续 `awaiting_production`，`STRAT-01` 继续等待
真实 owner/definition/policy/calendar/scope/qualification 登记；生产 first-winner、successor、
current-head、rollback、人工 reviewer 与 Evidence hard gate 仍保持 fail-closed。

## 2026-08-21：EVID-02/STRAT-01 current HEAD 只读盘点重绑

为避免把旧 release 的空账本结果误当成当前候选证据，在
`a428edaad5cf70e0c47a5649c5f867ae6aeabdd5` / `20260821060037` / image
`sha256:0b83684e05c77a0371e223f2b3250246307f17f3da7cc626608c29839cf01d7f` 上重新执行了
Django PostgreSQL `default` alias 的纯 `SELECT` 盘点。EVID-02 approval、activation 与
supporting tables 仍全部为 `0` 行，head audit 为 `empty/no-head`，人工审批为
`not_collected`；STRAT-01 的 Research R1–R8 `65` 张表、Portfolio R4/R5/R8 `7` 张表、
四张 Equity baseline 表及 Data Center actual/PIT/macro-factor/market-structure 依赖表也全部为
`0` 行。结构化工件为
[`evid-02-strat-01-vps-readonly-inventory-2026-08-21-head-a428edaad.json`](../deployment/evid-02-strat-01-vps-readonly-inventory-2026-08-21-head-a428edaad.json)，
SHA-256 为 `e93fdcef3591aece3d9d9412a9e58b288e9514a759e3a2fe048d2d85bf56f95b`。

本次没有创建、更新、删除、回填、审批或 rollback；结果只证明当前候选 schema 可读且真实 owner/
approval ledger 为空，不把 Data Center facts 现场提升为 owner evidence。`EVID-02` 继续
`awaiting_production`，`STRAT-01` 继续 `awaiting_production`，`EVID-03`、`STRAT-02/03` 与
Evidence hard gate 继续 fail-closed。

## 2026-08-23：EVID-02/STRAT-01 current candidate read-only inventory refresh

针对当前运行的 `4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release
`20260822134658`，在同一 PostgreSQL alias 内重新执行只读盘点。Account owner-assignment
target tables `9` 张全部为 `0` 行；Research R1–R8 `65` 张表、Portfolio R4/R5/R8
`8` 张表也全部为 `0` 行；明确的 operator/approval/promotion policy tables 仍为空，
`human_approval_status=not_collected`。运行态 health/readiness 均为 `200`，audit health
为 `200/OK`。结构化工件为
[`tar01-p0-readonly-ledger-inventory-2026-08-23-4cef9040.json`](../deployment/tar01-p0-readonly-ledger-inventory-2026-08-23-4cef9040.json)。
SHA-256 为 `7f4e859915e7e0a8399ee75558a12e660b34ef04000f29988291f59d47eaaa55`。

本轮只读盘点没有创建、更新、删除、回填、审批或 rollback；现有 Data Center facts/publications
没有被现场提升为 owner evidence。故 `EVID-02` 与 `STRAT-01` 仍分别为
`awaiting_production`，`EVID-03`、`STRAT-02/03` 与 Evidence hard gate 继续 fail-closed；
真实 owner/definition/policy/calendar/scope、PIT/OOS、canonical receipts、Promotion 与
consumer UAT 仍未具备生产证据。

## 2026-08-23：EVID-01 Research Evidence composition fail-closed 收口

复核发现 Research Evidence API 的默认 composition 只注入 `EvidenceReadFacade`，
staff-only permission 并不等于 artifact 的 owner/tenant scope。现已将
`apps/research/evidence_composition.py` 改为始终构造 `ScopedEvidenceReadFacade`，并注入
一个明确返回 `None` 的 `_UnwiredEvidenceScopeProvider`。在可信、不可变的
authenticated owner/tenant authority provider 接入前，未知 scope 不会触碰 Evidence
repository；API 继续返回稳定的 unavailable/not-found 语义，不会把 staff 身份升级为
owner grant，也不会新增写入或执行能力。

新增 `tests/unit/research/test_evidence_composition.py`，用不接 Django ORM 的 sentinel
repository 验证默认 composition 的 exact selector 在 scope 缺失时 fail-closed，repository
调用次数保持为零；Evidence scope/read/API 相关 focused 回归合计 `58 passed`。生产文件的
增量 mypy regression、debt ceiling、Ruff、Black、isort 与 diff-check 均通过。

这只是本地 composition 安全边界，不能宣称 EVID-01 完成：authenticated user/tenant/owner
authority source、同 alias bundle、人工授权、production provider/rollback 与 PostgreSQL
race 仍缺；VPS 不做重部署，Evidence hard gate 与 decision/execution 总闸保持
fail-closed。CLI/SDK 仍是服务器 API 的传输客户端，AI/provider/tool execution 必须在
服务器端完成，不能要求用户安装本地模型、provider runtime 或凭据。

## 2026-08-23：EVID-01 同 alias scope-source authorized composition contract

在既有 fail-closed composition 之上新增显式
`make_authorized_evidence_read_facade(selector_provider, using)`。它把严格的
`DjangoEvidenceScopeSourceV1Repository`、`GetCurrentEvidenceScopeSourceV1`、
`EvidenceScopeSourceV1Provider` 与 `DjangoEvidenceRepository` 组装到同一个 database alias；
selector provider 只能由外部权威组合注入 server-issued source ID/version/content hash，
composition 本身不读取 request、session、User/Profile 或 tenant mutable rows，也不创建
authority facts。默认 `make_evidence_read_facade()` 仍使用未接线 provider，在 scope 缺失时
于 Evidence repository 之前稳定返回 unavailable。

新增 composition 回归覆盖：默认无 provider 时 repository 调用数为零；注入 selector 后
scope/evidence 使用同一 alias、artifact/hash/时钟精确保留并允许继续到 Evidence read；相关
scope/source/facade/API 回归 `72 passed`，Black/isort/Ruff、增量 mypy 与 diff-check 通过。

该 slice 只完成可注入的同 alias composition contract，不代表 authenticated owner/tenant
lifecycle、selector issuer、atomic multi-source bundle、人工授权、production provider、
PostgreSQL production race/rollback 或 Evidence hard gate 已完成；zero-seed authority 与
全局写入/execution deny 保持不变。CLI/SDK 仍是服务器 API 的薄传输客户端，AI/provider/tool
execution 只在服务器端运行，用户不安装本地 Agent 或模型。

## 2026-08-23：EVID-01 composition candidate CI verification

候选 commit `91b18e0c4fadbd31989b0afd75f1550ea32f3bae` 的 GitHub Actions
`CI Fast Feedback` run `32591510019` 已完成：Python 3.11/3.13 targeted suite、无数据库
TDD suite、增量 Ruff/Black/isort/mypy/debt ceiling、TUI/runtime guards 与静态检查均为
成功；同一候选的 Architecture Layer Guard、Security Scan、Consistency Check 也均成功。

这只是仓库候选的自动化证据，不是生产部署或 authority 证据。authenticated owner/tenant
lifecycle、server-issued selector issuer、atomic multi-source bundle、人工授权、VPS
production UAT、PostgreSQL production race/rollback 与 Evidence hard gate 仍未完成；默认
composition 和所有无 authority 路径继续 fail-closed。CLI/SDK 仍只向服务器传输请求，AI、
provider、tool execution 不落到用户本地。

## 2026-08-23：EVID-01 Research Evidence append 时钟边界加固

只读审计发现两个 append-only Research ledger 仍接受调用方提供的 `recorded_at`，但未用 repository-owned server clock 拒绝未来时间；这会让未来 PIT 行污染后续历史读取。现已在
`apps/research/infrastructure/evidence_scope_source_v1_repository.py` 与
`apps/research/infrastructure/evidence_repository.py` 的 private append store 中加入统一边界：
先校验 repository clock 为 timezone-aware，再要求 `recorded_at <= server_now()`；未来时间抛稳定
Conflict，naive/unavailable server clock 抛稳定 Unavailable，均在任何 ORM insert 前失败，不重写
调用方时间或 hash。公开 PIT cutoff 也复用同一 validated clock。

组件回归新增覆盖 scope-source root future timestamp、Evidence operator/track/envelope 三类
future timestamp、naive/unavailable clock 与零落库；定向 Research component 合计 `20 passed`。
Ruff、Black、isort、增量 strict mypy、full debt ceiling 与 diff-check 均通过。为避免测试依赖完整
项目迁移，Evidence component 使用独立 in-memory SQLite schema fixture；这不构成 PostgreSQL
并发或生产运行证据。

该 slice 只收口 ledger 写入时钟，不新增 owner/tenant/authenticated authority、不伪造 selector
issuer、不实现同 alias Repeatable Read bundle，也不连接 VPS 或生产 writer。EVID-01、Evidence hard
gate、decision/execution 总闸保持 fail-closed；production PostgreSQL race/rollback、authority
lifecycle、provider/UAT、人工 sign-off 仍未完成。CLI/SDK 仍是服务器 API 的薄传输客户端，AI、
provider、MCP/tool execution 均在服务器端，用户不需要安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope selector authority identity binding

`EvidenceScopeSourceV1Selector` 现在必须携带 server-issued 的
`owner_id/tenant_id/account_id/actor_id`，`EvidenceScopeSourceV1Provider` 在授予 scope 前会将
这组 authority identity 与 exact scope source 逐字段比较；任一替换均稳定返回
`scope source authority selector substitution`，不会进入 Evidence repository。该切片只收紧
后续 authenticated issuer 的 typed contract，不从 User/Profile/session、mutable tenant rows 或
数据库 alias 推导身份，也不创建或回填 authority ledger。

新增 selector authority-substitution 回归；已有 scope/provider/composition focused tests 继续
覆盖 exact source/hash/artifact/PIT 语义。EVID-01、Evidence hard gate、同 alias atomic bundle、
真实 owner/user/tenant lifecycle、production provider、PostgreSQL race/rollback、UAT 与人工签署
仍未完成，默认 composition 和所有无 authority 路径继续 fail-closed。

## 2026-08-23：EVID-01 PostgreSQL actor-authority bundle read contract

新增 dormant Infrastructure composition
`DjangoAccountActorAuthorityInputBundleProviderV3`。它只接受明确的 PostgreSQL
database alias，在同一个外层 `transaction.atomic(using=...)` 中先执行
`SET TRANSACTION ISOLATION LEVEL REPEATABLE READ READ ONLY`，再复用现有 authentication-context、
Account-user 与 RBAC 三个 immutable raw-source current reader，按 ID/version/content-hash
selector 投影成 `ExactCurrentActorAuthorityInputBundleV3`。缺表、空 ledger、非 current、
跨 ledger user/actor 不一致、alias/type/hash 替换均 fail-closed；嵌套 transaction、SQLite
和其他 backend 也不被当作 authority snapshot。

该切片没有读取 mutable User/Profile/session/request，没有现场 hash，没有接入 Evidence
composition、HTTP/CLI route 或 production writer，也没有改变 zero-seed authority 状态。
focused unit `7 passed`；Ruff、Black、isort、增量 mypy 与 architecture boundary 均通过。
它只证明本地 PostgreSQL snapshot composition contract，不证明 authenticated owner/tenant
lifecycle issuer、生产 source seed、VPS/PG race/rollback、UAT 或人工签署；EVID-01 与
Evidence hard gate 继续 active/fail-closed。CLI/SDK 仍只向服务器提交请求，AI/provider/
MCP/tool execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 owner/tenant authority composition gate audit

对下一步接线进行了只读审计。actor-authority bundle 只封存 authentication-context、Account
user 与 RBAC 三个 immutable raw source，不能投影出 Evidence scope 所需的
`owner_id`、`tenant_id`、`account_id`。仓库当前也没有可验证的 owner/tenant lifecycle issuer、
selector receipt 或 production write route；`PortfolioObserverGrantModel` 等 mutable grant
不能作为历史 authority source，不能被现场 hash 成 Evidence scope。

因此本阶段不新增 scope 映射胶水，也不把 bundle provider 接入 Evidence/HTTP/CLI/Agent route。
默认 composition 继续在 repository 前 fail-closed。下一可解除门禁的证据必须来自同一服务端
生命周期：immutable owner/tenant/scope source、同 alias PostgreSQL 写入与回滚/并发观察、
角色化 UAT 及 owner/reviewer 签署；zero-seed、fake provider、当前 User/Profile/session 或
本地测试不能替代。CLI/API 仍是 B/S 薄传输客户端，AI、provider、MCP 与 Agent 执行均在
服务器端，用户不安装本地模型或 provider 软件。

## 2026-08-23：EVID-01 dormant scope-source winner-first replay

补齐 dormant `IssueEvidenceScopeSourceV1` 的幂等重放顺序：同一事务内先按
`source_id/source_version` 读取并严格恢复 immutable winner；winner 存在时只校验固定身份、状态、
记录时钟与 canonical seals，直接返回历史 winner，不再读取当前 owner/tenant observation 或要求
它仍是 logical head/current。只有没有 winner 的首次签发才读取 owner/tenant observation 两次，检查
漂移后进入 predecessor/CAS append。

新增纯 Application 回归 `4 passed`，覆盖已过期 winner 的历史重放、winner-first 零 observation 读取、
首次签发双读和 observation 漂移回滚。该模块仍是 dormant contract：没有接入 HTTP、CLI、Agent、
Evidence composition、mutable User/Profile/session 或生产 writer，也没有创建 owner/tenant authority
source。EVID-01、Evidence hard gate、production authority/UAT/PG race/rollback 与人工签署继续
fail-closed。CLI/API 仍只向服务器传输请求，AI/provider/MCP/tool execution 在服务器端，用户不安装
本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope observation content-hash selector

继续收紧 dormant scope-source issuance command：`IssueEvidenceScopeSourceV1Command` 现在必须携带
server-issued `expected_observation_content_hash`，provider exact-current 读取同时接收并返回该 selector，
Application 在任何 scope Domain 构造、predecessor 检查或 append 前逐项核对 observation ID/version/hash。
同 ID/version 的 authority facts 替换、伪造 content hash、未来/无效 observation 均稳定
fail-closed，不会写入 scope ledger。

生命周期回归更新为 `55 passed`（含 hash substitution、winner-first 与 existing scope read/provider
contract）；增量 Ruff/Black/isort/mypy 与 full debt ceiling 保持通过。该切片仍未创建 owner/tenant
lifecycle issuer，不读取 mutable User/Profile/session，不接 Evidence/HTTP/CLI/Agent 或 production writer；
EVID-01 继续 active/fail-closed。CLI/API 仍只把请求传到服务器，AI/provider/MCP/tool execution 在服务器端，
用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 next-slice exit audit

在 observation strict read repository/provider 完成后，对 ScopeSourceV1 的 Domain、strict codec、
Application exact/current readers、zero-seed ledger、closed-world repository、observation read seam、
same-alias Evidence facade 以及 Account actor-authority bundle 做了只读闭环审计。结论是：当前本地
read contract 已覆盖 selector ID/version/content hash、PIT/TTL、完整 restore、tamper/future/revoked/
expired fail-closed、same-alias wiring 与默认无 authority 时不触碰 Evidence repository。

因此本阶段不再新增 alias glue，也不把 Account actor bundle 映射为 Evidence 的 owner/tenant authority。
继续实现前必须先有独立 immutable owner/tenant/scope lifecycle（root/successor/revocation/expiry/receipt），
再有 server-issued selector provider 和同 alias atomic composition，最后才能接 authenticated route。
当前缺少这些 owner/tenant 事实源与授权，EVID-01 继续 `active/fail-closed`；这不是生产 authority、UAT
或人工签署。CLI/API 仍只向服务器传输请求，AI、模型、provider、MCP/tool execution 在服务器端，用户
不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope observation strict read repository/provider seam

新增 `DjangoEvidenceScopeSourceV1ObservationRepository`，实现 Application 的
`ExactCurrentEvidenceScopeSourceV1ObservationProvider` 只读端口。每次 selector 读取前，repository
先恢复整张 observation ledger，再用 strict codec 重建 DTO，并逐列核对 observation identity、
owner/tenant/account/actor、嵌套 ArtifactRef、status、时钟、canonical payload 与 content hash；
任何无关行的坏数据、未来记录、重复 identity/hash 或 canonical substitution 都不能被窄 selector
隐藏。只有 exact observation ID/version/content hash、`recorded_at <= as_of` 且 active/TTL-current
的记录返回；missing、revoked、expired、future cutoff 或服务器时钟不可用均 fail-closed/返回 None，
不回退旧版本或其他 successor。

isolated Django component 覆盖 zero-seed、exact round-trip、selector substitution、future/expired/
revoked、全表 tamper 与私有只读表面，共 `11 passed`；Ruff、Black、isort、增量 mypy regression
通过。该 slice 仍只是 dormant server-side read seam：没有 capture/append、owner/tenant lifecycle
issuer、User/Profile/session 读取、HTTP/CLI/Agent route、生产 authority 或 VPS 部署，不解除
EVID-01/Evidence hard gate。CLI/API 仍只向服务器传输请求，AI、provider、MCP/tool execution 均在
服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope observation strict codec

为 `EvidenceScopeSourceV1Observation` 增加独立 strict canonical codec，固定顶层与
`ArtifactRef` nested key 集合，拒绝未知/缺失 key、非 canonical token、伪 boolean/int、非 UTC-Z
微秒时钟、大小写错误 digest、nested substitution 与 secret 字段。编码前重新执行 Domain
不变量，解码后重新计算 observation content hash，并要求 encode/decode canonical round-trip。

scope observation codec、model、repository、lifecycle、provider、composition 聚合回归 `61 passed`；
增量 mypy regression `0`，Ruff、Black、isort 与 `git diff --check` 通过。此前 observation
ledger 的 `canonical_payload` 同步包含 `content_hash`，避免后续 repository restore 时 JSON 与
独立 row hash 脱节。

该 slice 仍是 dormant serialization boundary：不创建或推导 owner/tenant authority，不读取
User/Profile/session，不接 selector issuer、provider、writer、HTTP/CLI/Agent route，不回填或部署
VPS。EVID-01/Evidence hard gate 继续 active/fail-closed；CLI/API 只把请求传到服务器，AI、模型、
provider、MCP/tool execution 在服务器端，用户不安装本地软件。

## 2026-08-23：EVID-01 scope observation schema-only ledger

为 dormant `EvidenceScopeSourceV1Observation` DTO 增加独立的
`EvidenceScopeSourceV1ObservationModel` 与 `0029_evidence_scope_source_v1_observation_ledger`
迁移。迁移严格只包含一个 `CreateModel`，无 `RunPython`、`RunSQL`、默认值、seed 或回填；
表按 observation identity、content hash、status、artifact owner 与 `recorded_at < valid_until`
提供数据库约束，并复用 Research evidence 的 private exact-insert 与 append-only mutation guards。

isolated component 覆盖 zero-seed、字段/canonical payload round-trip、重复 identity/hash、
clock/status/artifact constraint，以及 save/update/bulk/raw/delete 绕过，结果 `5 passed`；
scope model/repository/lifecycle/provider/composition focused 回归 `52 passed`，
`makemigrations --check` 无漂移，增量 mypy、Ruff、Black、isort 与 `git diff --check` 通过。

该 slice 只是 schema/persistence boundary，不是 owner/tenant authority：没有 selector issuer、
immutable lifecycle source、User/Profile/session 读取、provider/writer、HTTP/CLI/Agent route，
不回填现有 mutable 数据、不部署或写入 VPS，也不解除 EVID-01/Evidence hard gate。CLI/API
仍只向服务器传输请求，AI、模型、provider、MCP/tool execution 均在服务器端，用户不安装
本地软件；后续 repository/codec 必须在任何 selector 前完整恢复 DTO、canonical payload 与
hash，且生产 authority/PG race/rollback/UAT/人工签署仍待独立门禁。

## 2026-08-23：EVID-01 Research scope ledger disposable PostgreSQL concurrency evidence

为补足 Research `EvidenceScopeSourceV1` repository 的数据库竞争证据，在现成的本地
`agomtradepro-tar02-pg` disposable PostgreSQL 16 测试容器中创建了专用空库
`evidence_scope_test_disposable`，并以显式
`AGOM_EVIDENCE_SCOPE_PG_CONCURRENCY_EVIDENCE=1` 与测试数据库 URL 运行
`tests/component/research/test_evidence_scope_source_v1_postgres_concurrency.py`。测试结果为
`3 passed in 66.82s`：空表两个不同 root 只允许一个提交、同一 predecessor 的两个 successor
只允许一个提交、外层异常回滚后 ledger 不留孤儿行。测试库随后已删除，未触碰其他本地数据库。

这只是隔离 PostgreSQL 的 repository/事务合同证据，不能替代 VPS/生产 PostgreSQL、真实
owner/tenant immutable lifecycle、server-issued selector、production writer、生产回滚/RTO、
角色化 UAT 或人工签署；没有部署、回填、审批或生产写入。EVID-01 与 Evidence hard gate
继续 active/fail-closed。CLI/API 仍是 B/S 薄传输客户端，AI、provider、MCP/tool execution
继续在服务器端运行，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 authorized Evidence composition same-alias guard

收紧 `make_authorized_evidence_read_facade()` 的 dormant composition 边界：注入的 selector provider、
`DjangoEvidenceScopeSourceV1Repository` 与 `DjangoEvidenceRepository` 现在都必须暴露
`unit_of_work_key`，且与显式 `using` 精确对应 `django:{using}`。using 非规范、selector provider
缺失/替换或跨 alias 时，在创建任一 repository、读取任何 Evidence 之前 fail-closed；这避免把
两个不同数据库事务的 selector 与 scope/evidence ledger 误称为同一原子组合。

新增 selector alias mismatch 回归；composition/provider/scope/repository focused `77 passed`，
增量 mypy、Ruff、Black、isort、governance、architecture 与 deterministic inventory 检查通过。
该 slice 仍只证明 dormant wiring contract，不创建 authenticated owner/tenant authority、selector
issuer、User/Profile/session 读取或 production writer，不接 HTTP/CLI/Agent，不替代 PostgreSQL
production race/rollback、VPS/UAT 或人工签署。EVID-01 与 Evidence hard gate 继续 active/fail-closed；
CLI/API 仍只把请求发送到服务器，AI、provider、MCP/tool execution 在服务器端，用户不安装本地
Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope-source lifecycle unit liveness guard

将同一 unit-of-work 约束从 constructor-time 扩展到 lifecycle 执行期间：Application 记录 provider
与 repository 的 canonical `unit_of_work_key`，并在 execute 入口、进入 repository-owned `atomic()`
后、server cutoff、winner/head/observation 每次关键读取之间、source append 前后逐次重验。运行期间
出现 alias/unit 替换、空白或非规范 key、provider/repository 重新绑定，都会以稳定 unavailable 失败；
append 后发生漂移也必须让外层事务回滚，不能留下孤儿 scope row。

新增构造边界、execute 前漂移、读取间漂移和 append 期间漂移/回滚回归；Research
lifecycle/application/provider/composition/repository focused `76 passed`，增量 mypy、Ruff、Black、
isort、governance 与 architecture 检查保持通过。该 slice 仍只证明 dormant transaction-identity
contract，不创建 owner/tenant authority，不读取 User/Profile/session，不接 HTTP/CLI/Agent 或生产
writer，不替代 PostgreSQL production race/rollback。EVID-01 与 Evidence hard gate 继续
active/fail-closed；CLI/API 仍只把请求传到服务器，AI、provider、MCP/tool execution 在服务器端，
用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope-source repository winner read port

补齐 dormant scope-source lifecycle 与 Django repository 之间的 typed seam：
`DjangoEvidenceScopeSourceV1Repository.get_winner()` 现在先执行完整 ledger restore/chain 校验，再按
`source_id/source_version` 和 `recorded_at <= as_of` 返回 immutable 首赢家；它不检查 validity TTL，
也不把 successor/final head 当成 winner，不会在历史重试时回退到其他 active 行。重复 identity、未来
row、损坏或断链仍在 selector 前 fail-closed。

新增 isolated component 覆盖 root+successor、过期首赢家历史重放和 head 不回退，repository focused
回归 `10 passed`。该修复只完善 dormant read/append contract，未接 owner/tenant lifecycle issuer、
mutable User/Profile/session、Evidence/HTTP/CLI/Agent route 或 production writer；EVID-01 继续
active/fail-closed，CLI/API 仍只向服务器传输请求，AI/provider/MCP/tool execution 在服务器端。

## 2026-08-23：EVID-01 scope-source lifecycle same-unit guard

在 dormant scope-source lifecycle 构造阶段增加同一服务端 unit-of-work 约束：观察 provider 与
append repository 都必须暴露非空 `unit_of_work_key`，且必须精确相等；缺失、类型替换或 alias
不一致都会在任何观察读取、head 查询或 append 前失败关闭。Django store 使用其 database alias
作为该 key，纯 Application fake 也必须显式声明测试 unit，避免把两个独立事务误称为原子
owner/tenant observation。

新增 alias mismatch 回归；scope lifecycle/application/provider/repository focused 回归 `71 passed`，
Ruff、Black、isort、增量 mypy 与 diff-check 通过。该 guard 只证明 dormant composition 的事务边界
合同，不创建 owner/tenant authority，不读取 User/Profile/session，不接 HTTP/CLI/Agent 或生产 writer，
不替代 PostgreSQL production race/rollback。EVID-01 与 Evidence hard gate 继续 active/fail-closed；
CLI/API 仍只向服务器传输请求，AI、provider、MCP/tool execution 全部在服务器端，用户不安装本地
Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 scope-source lifecycle Django append seam

将私有 Django scope-source store 对齐 dormant Application lifecycle 的 typed append 端口：支持
`expected_predecessor_hash` 与 `recorded_at`，在同一 repository-owned UOW 内解析并校验完整 ledger
中的 predecessor，要求记录时钟与 canonical source 一致且不晚于 server clock；旧的显式
`append_root/append_successor` 测试/组合入口继续保留为兼容 shim。store 同时提供 lifecycle 所需的
validated `now()`，因此 `IssueEvidenceScopeSourceV1` 可以在隔离 Django store 上真实走 root、successor、
CAS 与 winner-first replay，而不是落到 fake repository。

隔离 component 回归 `12 passed`；Research lifecycle/application/provider/composition 与 repository
组合回归 `70 passed`；Ruff、Black、isort、增量 mypy、full debt ceiling、governance consistency、
architecture delta 与 diff-check 均通过。该 slice 仍是 dormant/local SQLite contract：没有 owner/tenant
authority source、production selector issuer、HTTP/CLI/Agent route、mutable User/Profile/session 读取、
生产 writer、VPS 部署、PostgreSQL production race/rollback 或人工签署；EVID-01 与 Evidence hard gate
继续 active/fail-closed。CLI/API 仍只向服务器传输请求，AI、provider、MCP/tool execution 在服务器端，
用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 expired final predecessor successor policy

修正 dormant scope-source lifecycle 的 predecessor policy：最终 head 只需在当前 PIT 已知、
且状态仍为 `active`，即可作为新 successor 的 CAS predecessor；它是否已超过自身
`valid_until` 不再阻断新的 owner observation 写入。`revoked` 仍是 terminal，future head 仍
fail-closed，current read 仍由 final-head 与 temporal TTL 单独决定，不会回退到旧 active row。

新增 active-but-expired final-head successor 回归；lifecycle focused tests `7 passed`，Ruff、Black、
isort、增量 mypy regression 通过。该修正只澄清历史链续接与 current-read 的分离，不创建或回填
owner/tenant authority，不接 User/Profile/session、HTTP/CLI/Agent 或生产 writer；EVID-01 继续
active/fail-closed，CLI/API 仍只向服务器传输请求，AI、provider、MCP/tool execution 在服务器端，
用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-02 SELECT-only current-head snapshot normalizer

针对现有 VPS 只读盘点只能提供表计数、不能直接进入严格 current-head 审计输入的问题，新增
`evid-02-select-only-ledger-snapshot.v1` transport contract。纯 Application normalizer 要求
外部采集器提供 UTC/PIT、approval/activation 完整行、候选 commit/release、database alias、
query digest 与 `read_mode=select_only`；它拒绝未知字段、mutation/human-approval 声明、秘密字段、
未来行、错误链与非 canonical row 顺序，并将已验证行重建为既有
`evid-02-head-audit-snapshot.v1`。`scripts/record_evid_02_head_audit.py --input-format select-only`
显式完成该转换后，仍只生成本地 content-addressed report，默认 dry-run，绝不连接数据库或写入
approval/activation ledger。

新增 normalizer/recorder 回归，EVID-02 head-audit focused 为 `18 passed`；Black、isort、Ruff、
增量 mypy regression 与 full mypy debt ceiling 均通过。当前没有新的 VPS 快照在本 slice 落盘，
因此报告继续固定 `production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`、`human_approval_status=not_collected`；`EVID-02` 仍为
`awaiting_production`，真实 PostgreSQL current-head/rollback、production approval、owner/reviewer
签署与 Evidence hard gate 不解锁。CLI/API 仍是服务器端 AI 的薄传输客户端，不能要求用户安装本地
Agent、模型或 provider 软件。

## 2026-08-23：EVID-02 VPS current-head SELECT-only observation

在不部署、不迁移、不写库的前提下，对当前 VPS 运行候选
`4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` 执行了一次
同一 `default` PostgreSQL alias 的 `REPEATABLE READ READ ONLY` 查询。查询只投影
`research_evidence_operator_spec_approval` 与 `research_activated_evidence_operator_spec`
的 canonical 账本字段；两者均为零行，因此 head audit 为 `approval=empty`、
`activation=empty`，没有现场构造 approval、activation 或人工决定。

外部 SELECT envelope 保存在
[`docs/deployment/evid-02-select-only-vps-snapshot-2026-08-23-4cef9040.json`](../deployment/evid-02-select-only-vps-snapshot-2026-08-23-4cef9040.json)，
query SHA-256 为 `0735a5b16fee05f9b3fc07f564d56bea85467981b97bfc53234cf23bc9e00b6c`；
本地 normalizer 生成的 content-addressed report 为
[`dc03b94b2a454a3db500960d2abc19fd1f14f40affc1c045f40c77760fbd5c12`](../deployment/evid-02-head-audit/dc/dc03b94b2a454a3db500960d2abc19fd1f14f40affc1c045f40c77760fbd5c12.json)。
报告固定 `production_claim=false`、`production_ready=false`、
`human_approval_status=not_collected`、`runtime_enablement=not_authorized`；
该观测只关闭“当前候选账本是否为空”的事实采集子项，不能替代真实审批记录、生产
current-head/rollback 并发证据、owner/reviewer 签署或 Evidence hard gate，故 `EVID-02`
仍为 `awaiting_production`。CLI/API 仍只向服务器传输请求，AI/provider/MCP/tool execution
在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 当前 VPS authority inventory 只读复核

在不部署、不迁移、不写库的前提下，对当前运行候选
`4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` 读取同一
PostgreSQL `default` alias 的 `django_migrations` 与 12 张 authority/evidence/root-lock
表。0050–0053 已应用；authentication-context、User/RBAC raw authority、actor bundle、
Evidence scope、subject/evidence/receipt 账本均为零行。远端镜像 OCI revision 同为
`4cef9040cccc2127c3f8128c8d858bc7958df2a4`，没有把当前分支未部署的代码混入报告。

原始只读快照保存在
[`evid-01-authority-inventory-snapshot-2026-08-23-0810.json`](../deployment/evid-01-authority-inventory-snapshot-2026-08-23-0810.json)，
经既有离线 normalizer 生成 content-addressed report
[`3900c08b9054620f9b969f4bd5aab8097bb00ad1e3692e9aaeee66bda5cdf9b4`](../deployment/evid-01-authority-inventory/39/3900c08b9054620f9b969f4bd5aab8097bb00ad1e3692e9aaeee66bda5cdf9b4.json)。
报告固定 `blocked_zero_seed_authority`、`authority_ready=false`、
`production_claim=false`、`runtime_enablement=not_authorized`；该事实采集只确认
schema-ready/zero-seed，不把 Account actor bundle 映射为 Evidence owner/tenant，也不解除
EVID-01。继续实现仍需独立 immutable owner/tenant/scope lifecycle、server-issued selector
issuer、同 alias production composition、真实 PostgreSQL race/rollback 与人工授权；
CLI/API 仍只向服务器传输请求，AI、provider、MCP/tool execution 在服务器端，用户不安装
本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-02 disposable PostgreSQL concurrency recheck

按 active registry 的 safe `auto_collect` 条目，在现有本地
`agomtradepro-tar02-pg`（`postgres:16-alpine`）容器中显式设置
`DJANGO_SETTINGS_MODULE=tests.settings_evidence_scope_source_v1_postgres` 与
`AGOM_EVIDENCE_SCOPE_PG_CONCURRENCY_EVIDENCE=1`，为本次运行创建空的
`evidence_scope_test_20260823` 数据库，并执行
`tests/component/research/test_evidence_scope_source_v1_postgres_concurrency.py`。
结果为 `3 passed in 12.20s`：空 root 竞争只产生一个 winner、同 predecessor 竞争只产生一个
successor、外层异常回滚不留下孤儿行。测试使用的 test database 与专用数据库均已在本地
容器中清理；未触碰 VPS、生产 PostgreSQL、approval/activation 账本或人工决定。

随后以 `scripts/record_evid_02_postgres_evidence.py` 对既有 content-addressed harness
报告做 dry-run 校验，报告 digest 仍为
`a27e193f53910cdb4395cc88d4d96fb04fcda71f2f191dbda7df2626299e6df8`。本次重跑只是本地
PostgreSQL 软件合同复核，不产生新的生产 claim；`EVID-02` 仍为 `awaiting_production`，真实
approval/current-head/rollback、owner/reviewer 签署与 Evidence hard gate 不解锁。CLI/API
仍只向服务器传输请求，AI/provider/MCP/tool execution 在服务器端，用户不安装本地软件。

## 2026-08-23：EVID-01 Research unit acceptance recheck

在不改变生产代码或 authority 组合的前提下，完整运行 `tests/unit/research`，覆盖 Evidence
composition、scope provider/lifecycle/repository、read facades、R1–R8 readiness 与既有 Research
contracts；结果为 `860 passed in 178.19s`。这只证明当前仓库的 Research unit contracts 没有回归，
不把 unit fixtures 当作 owner/tenant authority，也不解除 EVID-01 的 production gate。独立
immutable owner/tenant lifecycle、server-issued selector issuer、production writer、VPS/UAT、
PostgreSQL production rollback/race 与人工 sign-off 仍待外部事实源；B/S CLI/API 仍只向服务器
传输请求，AI/provider/MCP/tool execution 在服务器端。

## 2026-08-23：审计健康只读复核（不解除 Evidence/AUD 门禁）

对现有公网 B/S 服务执行一次无写入 HTTPS GET `/api/audit/health/`，返回 `200` 且
`overall_status=OK`。失败计数为 `0`，数据库连接与审计表可访问，pending/due/claimed/
expired/failed outbox backlog 均为 `0`，operation logs 为 `555`。原始结构化响应及
body SHA-256=`db83db31700811c465d9b7ef76918aae5ef7e8f5c6a686f474e183a6c0cb8d83` 保存在
[`tar01-public-audit-health-readonly-2026-08-23.json`](../deployment/tar01-public-audit-health-readonly-2026-08-23.json)。

该事实只说明当前审计数据库/健康投影可达，不能证明 canonical durable publisher、
authenticated owner/tenant authority、final-acceptance MCP evidence receipt 或
decision-ready 可用；已持久化的 `MCP audit evidence write failed during final acceptance`
阻断不会因健康端点自动清除。未部署、未写 production、未创建 approval/activation、未改变
runtime state，`AUD-01`/`EVID-01` 与 global execution deny 继续 fail-closed；CLI/API 仍为
服务器端 AI 的薄传输客户端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：EVID-01 当前 HEAD bounded-slice 再审定

以当前 HEAD `eb57eddf016ca65c21d8c9915ca6d2182cfed07e` 复核 EVID-01 的可继续范围；本次
未修改生产代码、未部署 VPS、未写入生产数据库。EVID-01 相关 composition、scope
provider/lifecycle、observation、repository 与 authority-inventory targeted regression 共
`150 passed in 9.61s`；`check_active_plan_registry.py` 与 `check_governance_consistency.py` 均为 `0`
violations。既有生产快照仍显示 0050–0053 已应用，但 12 张 authority/evidence/root-lock
表全为 `0` 行，content-addressed report 固定
`blocked_zero_seed_authority`、`authority_ready=false`、`production_claim=false`、
`runtime_enablement=not_authorized`。

边界复核确认：`apps/research/evidence_composition.py` 的默认 facade 仍在 repository
读取前使用未接线 scope provider 并 fail-closed；authorized factory 只接受 server-issued
selector，并要求 scope-source、Evidence repository 与 selector 共享同一
`django:{using}`。`apps/account` 的 actor-authority bundle 只覆盖 authentication-context、
Account user 与 RBAC raw source，不能映射为 Evidence 的 `owner_id`/`tenant_id`/
`account_id`，也不能从 User/Profile/session/grant 现场派生 authority。当前没有新的安全
本地 slice：继续添加 alias glue 会重复已有合同，真正下一步必须由外部业务/授权先定义独立
immutable owner/tenant/scope lifecycle（root/successor/revocation/expiry/receipt）、
server-issued selector issuer、生产 writer 与 authenticated route，再做同 alias production
composition、PostgreSQL race/rollback 及 owner/reviewer sign-off。故 EVID-01 保持
`active`/fail-closed，AUD/Evidence hard gate 与全局 execution deny 不解除；B/S、CLI/API
仍只把请求发往服务器，AI/provider/MCP/tool execution 在服务器端，用户不安装本地 Agent、
模型或 provider 软件。

## 2026-08-23：EVID-02 当前候选 approval/current-head 新鲜只读复核

在仍运行的 `4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` /
image `sha256:cfaf17560df2f85cd8ba2f5db8226a9dd9fe1cce081f30175c2a08737b4908d8` 上，使用同一
PostgreSQL `default` alias 执行一个 `REPEATABLE READ READ ONLY` 事务。三张 EVID-02
canonical ledger 表均为空：`research_evidence_operator_spec=0`、
`research_evidence_operator_spec_approval=0`、
`research_activated_evidence_operator_spec=0`；因此 current head 仍为 `empty`。

结构化工件为
[`evid-02-select-only-vps-snapshot-2026-08-23-1336.json`](../deployment/evid-02-select-only-vps-snapshot-2026-08-23-1336.json)，
SHA-256 为 `3fea758393a9bf2ca2f449d3dabe1c0726388ee964a76a97e068139be8e028a1`，query digest 为
`3a47396d69bb546ba6adeecab49de351eff0889caa42b236f397ca3c0a97dd3d`。本次仅刷新真实
账本现状，没有创建 approval/activation、回滚或任何生产写入；
`EVID-02=awaiting_production`、`production_claim=false`、`production_ready=false`、
`human_approval_status=not_collected`、`runtime_enablement=not_authorized` 保持不变。
该空 head 观察不能替代真实审批、生产 PostgreSQL 并发/rollback 或 owner/reviewer 签署。

## 2026-08-23：当前分支计划验收与门禁复核

当前 `dev/next-development` 的 HEAD 为 `c03d3c037a25dddd36dda8d248cc3c148ff34537`，并与
`origin/dev/next-development` 同步。只读验收重新运行了注册表检查、治理一致性、Evidence
output-surface freeze、decision-write-surface freeze、TUI metadata source guard 和
TAR-01/M5 preflight：注册表/治理/冻结检查均为零违规，TUI source guard 为
`12 published/24 runtime screens`、`430/890 actions`、`0 violations`，TAR-01 为
`CONTRACT_COMPLETE` 且 `safety_ready=true`、`capacity_ready=false`，M5 readiness 仍为
`DENY`。本轮只回写验收记录，没有部署 VPS、生产写入或 runtime gate 变更。

这次复核没有发现可安全新增的 EVID-01 repository slice。12 张 authority/evidence/root-lock
表仍是 zero-seed；不能把 Account actor bundle 映射为 Evidence owner/tenant，也不能用本地
fixture、健康端点或只读账本替代 immutable authority、selector issuer、production writer、
PG race/rollback 和 owner/reviewer sign-off。故 EVID-01 继续 `active`/fail-closed，后续实现
必须等待独立 owner/tenant/scope 业务定义和授权输入；B/S、CLI/API 仍只向服务器提交请求，
AI/provider/MCP/tool execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-23：当前 HEAD 验收复核与 CI 收口

在不部署 VPS、不写生产数据库的前提下，对当前 `dev/next-development` HEAD
`07fd7c676946d1c7e5150ad57a5eee8f77cfcc8d` 做本地门禁复核。`check_active_plan_registry.py`
与 `check_governance_consistency.py` 均为 `0` violations；Evidence output surface、MCP
Evidence semantic surface 与 decision write surface freeze 均通过；TUI source guard 为
`12 published/24 runtime screens`、`430/890 actions`、`0 violations`。EVID 相关定向回归
为 `59 passed`，TUI/冻结定向回归为 `65 passed`，完整
`tests/unit/test_tui_workbench.py` 为 `257 passed in 258.39s`；当前 HEAD 的四条 push CI
均为成功。

本次验收没有发现新的安全 EVID-01 repository slice。生产 authority/evidence/root-lock
账本仍 zero-seed，故不能把本地合同、健康端点或只读账本升级为 immutable owner/tenant
authority、selector issuer、production writer、PostgreSQL production race/rollback 或
owner/reviewer sign-off。`EVID-01` 继续 `active`/fail-closed，TAR-01 仍
`capacity_ready=false`，M5 readiness 仍 `DENY`；B/S、CLI/API 继续只向服务器提交请求，
AI/provider/MCP/tool execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-01 authority 回滚历史与恢复授权

此前 `dev/next-development` 发现并回滚了当时尚未获得恢复授权的
`bc6760465` authority 草稿提交；可追溯 revert 为 `a11ee194449ee91cfb9abaef6fc7c54b962b4b73`，
并曾推送至 `origin/dev/next-development`。用户随后明确授权恢复该实现；恢复只代表代码与
schema 重新进入开发分支，不构成真实生产 receipt、PostgreSQL first-winner/revocation/rollback
或 owner/reviewer sign-off，也不作为生产验收证据。

回滚后只读复核结果：`check_active_plan_registry.py` 与
`check_governance_consistency.py` 均为 `0 violations`；TUI metadata source guard 为
`outcome=ok`、`0 violations`；Evidence composition/scope provider 定向回归为 `24 passed`；
针对 revert 的四条 push CI（Fast Feedback、Consistency Check、Architecture Layer Guard、
Security Scan）均成功。工作树仅保留既有 `.gitignore` 用户改动，无 authority 草稿或生产代码
改动。未部署 VPS、未执行 migration、未写生产、未改变 Evidence/global execution deny。

该历史复核证明回滚点的 fail-closed 基线有效；后续恢复实现仍不解除 `EVID-01`。必须继续完成
真实 root approval、生产 PostgreSQL race/rollback、同 alias 端到端验收和 owner/reviewer 双签；B/S、CLI/API
仍只向服务器提交请求，AI/provider/MCP/tool execution 在服务器端，用户不安装本地 Agent、
模型或 provider 软件。

## 2026-08-24：EVID-01 Evidence read composition 机器守卫

为继续收紧 EVID-01 的生产 read boundary，新增只读 AST guard
`scripts/check_evidence_scope_composition.py`，并接入 `.github/workflows/consistency-check.yml`。
它扫描 `apps/core/shared` 的 `2919` 个生产 Python 文件，禁止在
`apps/research/evidence_composition.py` 以外直接导入或实例化
`DjangoEvidenceRepository`、`DjangoEvidenceScopeSourceV1Repository`、
`EvidenceReadFacade` 或 `ScopedEvidenceReadFacade`；同时要求三个 staff-scoped Evidence
detail views 通过 `make_evidence_read_facade()` 进入默认 fail-closed composition。

本地验证：guard `Evidence scope composition guard passed`；composition/API focused regression
`23 passed`；Ruff、Black、isort 与 `check_mypy_regression.py` 均通过。该切片只增加机器证明，
不读取或创建 owner/tenant authority，不接 authenticated production writer/route，不执行
migration/生产写入，也不解除 zero-seed、Evidence hard gate 或 global execution deny。
后续仍需独立 immutable owner/tenant/scope lifecycle、server-issued selector issuer、生产
composition、PostgreSQL race/rollback 与 owner/reviewer sign-off；B/S、CLI/API 仍只向服务器
提交请求，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-02 当前候选新鲜 SELECT-only 只读复核

在不部署、不迁移、不写库的前提下，使用只读 SSH verifier 再次确认当前 VPS
运行候选为 `4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` /
image `sha256:cfaf17560df2f85cd8ba2f5db8226a9dd9fe1cce081f30175c2a08737b4908d8`；Caddy/TLS、
health、Django deploy check、迁移与 Data Center schema、TUI registry、QLib、容器资源、
healthcheck、Celery worker/beat/ping 均通过。随后在同一 `default` alias 的 PostgreSQL
`REPEATABLE READ READ ONLY` 事务中读取三张 canonical EVID-02 ledger 的安全字段；
`research_evidence_operator_spec_approval` 与 `research_activated_evidence_operator_spec`
均为 `0` 行（operator spec 也为空），current head 为 `empty`，没有构造或写入
approval/activation。

外部 envelope 为
[`evid-02-select-only-vps-snapshot-2026-08-24-4cef9040.json`](../deployment/evid-02-select-only-vps-snapshot-2026-08-24-4cef9040.json)，
input SHA-256=`962eb52c3a93fa39848777f12cf6acaad653d64c7b49a07cc5e889ffa0b2234c`，经既有
`record_evid_02_head_audit.py --input-format select-only --write` 生成 content-addressed
report [`894cce56837ad938da268b6b0c43f4f0dde01374d9efbba0176cfb1896d92225.json`](../deployment/evid-02-head-audit/89/894cce56837ad938da268b6b0c43f4f0dde01374d9efbba0176cfb1896d92225.json)。
报告固定 `production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`；
local `dev/next-development` HEAD 未部署，本次只读事实不能作为当前 HEAD production candidate，
也不能解除 EVID-02 `awaiting_production`、真实 first-winner/current-head/rollback、human
approval、owner/reviewer 或 Evidence hard gate。B/S、CLI/API 继续只向服务器提交请求，用户不安装本地
Agent、模型或 provider 软件。

## 2026-08-24：EVID-02 recorder 服务器端直接执行入口修复

复核发现 `python scripts/record_evid_02_postgres_evidence.py --help` 从仓库根目录直接调用时，
因脚本目录未把仓库根加入导入路径而抛出 `ModuleNotFoundError: apps`。现已在脚本启动边界
显式加入仓库根路径，并增加直接子进程 CLI 回归；`--help` 现在可在服务器端仓库 checkout
直接运行，focused recorder 回归为 `16 passed`。

该修复只改善 EVID-02 离线 auto_collect 工具的可执行性，不改变默认 dry-run、content-addressed
写入或 `production_claim=false` / `production_ready=false` / `runtime_enablement=not_authorized`
语义；没有连接 PostgreSQL/VPS、创建 approval/activation、执行生产写入或发明人工审批。EVID-02
仍为 `awaiting_production`，真实 PostgreSQL first-winner/current-head/rollback、人工审批与
owner/reviewer sign-off 仍未解锁；B/S、CLI/API 继续只向服务器提交请求，AI/provider/MCP/tool
execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-01 composition guard module-import hardening

在既有 Evidence read composition AST guard 的基础上，补充检测 module-only 绕过形式：
`import ...evidence_repository as ...` 与 `from ... import evidence_repository` 现在同样被拒绝，
而 `apps/research/infrastructure/` 内部实现之间的私有 repository helper import 仍被允许，避免
把 Domain/Application/Infrastructure 合法依赖误判为 route composition bypass。新增回归覆盖两种
语法，guard 实际扫描 `2921` 个 production Python 文件并通过，定向 guard 回归为 `21 passed`。

该切片只扩大生产 read boundary 的静态证明，不创建 immutable owner/tenant authority、不接
production writer/route、不访问 PostgreSQL/VPS，也不解除 zero-seed、Evidence hard gate 或
global execution deny；EVID-01 仍需外部 authority lifecycle、selector issuer、production
composition、PG race/rollback 与 owner/reviewer sign-off。
## 2026-08-24：EVID-01 独立 owner/tenant authority 与自动 scope 采集

用户明确授权继续实现后，新增 Account-owned `OwnerTenantAuthorityV1`。它不把现有
authentication/user/RBAC actor bundle 误当作 tenant/owner；root 只接受 exact-current
`AccountOwnerAssignmentEvidenceV3` 作为账户归属 seal，并要求另一名当前认证的 human staff
admin 显式批准 `tenant_id` 与稳定 `owner_id`。owner actor 与审批 actor/user 必须不同。
authority 账本只追加，支持 root、active successor、revocation 和 expiry；Account schema-only
migration `0055_owner_tenant_authority_v1` 不含 seed 或生产回填。数据库约束单 root、单
successor，current reader 总是读取最终 head，并重验上游 account assignment；撤销、过期或
账户归属提前失效后禁止回退旧 active 行。

新增 authenticated Account→Research composition：每次 Evidence read 或 ScopeSource issuance
先重验 request principal 的 Account actor authority，再重验 exact authority id/version/hash 的
active final head，并绑定 exact Research `ArtifactRef`。actor、artifact、hash 或
`django:{using}` alias 任一不一致均 fail closed。真实 authority 存在后，服务器可自动投影
content-addressed scope observation、调用现有 winner-first lifecycle 写入 scope source，再
签发 same-alias selector；自动化负责采集真实证据，但不能替人决定 tenant/owner，也不能自动
创建首个生产 trust root。

本轮本地结果：authority/core/composition/guard 与 Django 账本 component 合计 `24 passed`；
Account migration drift 为 `No changes detected`，增量 mypy `0` 回退、全量 mypy debt `0`，
Ruff、架构、注册表与治理一致性均为 `0` 违规。另修正了 Evidence composition boundary：
private ScopeSource writer 工厂只在 `apps/research/evidence_composition.py` 内导入
Infrastructure，跨 App authenticated builder 通过 `core/integration` 组合根调用公开的
Research root 工厂；scope guard 扫描
`2931` 个 production files、`0` violations。未部署 VPS、未执行 migration、未写生产、
未创建真实审批，也未解除 Evidence hard gate/global execution deny。`EVID-01` 继续 active；
剩余为受控部署 0055、真实独立 root approval、生产 PostgreSQL first-winner/successor/
revocation/rollback、同 alias 端到端验收和 owner/reviewer sign-off。

## 2026-08-24：EVID-01 composition root cycle guard 收口

CI 复核发现 Account composition 直接依赖 Research composition 会重新引入
`account/equity/research` app-level cycle。现将 authenticated owner-scoped Evidence read/scope
issuer 的跨 App 组装移入 `core/integration/owner_tenant_evidence_scope_v1.py`；Account 仅保留
Account-owned authority reader 的构造并将其以 typed 端口注入，Research Infrastructure 仍只由
Research composition root 访问。module-cycle guard
恢复为 `206` 条边、`0` cycle、预算 `0` 超限，Evidence composition guard 仍扫描 `2931` 个生产
文件且 `0` violations；authority/core/composition focused 回归、增量 mypy 与架构审计保持通过。
这只是仓库边界修复，不接 HTTP/CLI/Agent route，不执行 migration/生产写入，也不解除 EVID-01
的真实 root approval、PostgreSQL race/rollback、同 alias 端到端验收或 owner/reviewer sign-off。

## 2026-08-24：EVID-01 owner/tenant authority PostgreSQL 并发验收 harness

新增 `tests/component/account/test_owner_tenant_authority_v1_postgres_concurrency.py` 及专用
`tests/settings_owner_tenant_authority_v1_postgres.py` 隔离配置，覆盖空 root first-winner、同
predecessor successor first-winner、外层事务 rollback 无 orphan，以及 `0055` forward/reverse/
re-forward zero-seed。数据库 URL 只接受显式 opt-in 的本地/测试 PostgreSQL，数据库名必须包含
`authority` 与 `test`；缺少环境变量时测试明确 `4 skipped`。本机 disposable PostgreSQL 16
空库实际运行 `5 passed in 25.82s`（含 revoked terminal head no-fallback），测试数据库已清理；这只是本地 PostgreSQL 软件证据，
不把 SQLite、skip 或本机容器结果记为 VPS/production evidence。未连接 VPS、未执行生产
migration/写入，EVID-01 仍需真实生产 PG race/revocation/rollback 与 owner/reviewer sign-off。

## 2026-08-24：EVID-01 authority inventory v2 兼容性收口

只读 inventory parser 原先固定在 Account `0050–0053` 与 12 张旧 authority/evidence 表；
在 `0054_normalize_physical_v2_fixed_constraint`、`0055_owner_tenant_authority_v1` 和
`account_owner_tenant_authority_v1` 出现后会拒绝 canonical snapshot。现已保留 v1 parser/
report 及其历史 content hash，同时新增 v2 snapshot/report 分派，严格要求完整 `0050–0055`
顺序和 13 张表（含新 owner/tenant ledger）。新 ledger 非零只派生
`blocked_unverified_authority`，不会被计数提升为 authority；v1/v2 均固定
`production_claim=false`、`production_ready=false`、`authority_ready=false`、
`runtime_enablement=not_authorized`。

纯 inventory/CLI 回归 `18 passed`；Ruff、Black、isort、增量 mypy 与 full debt ceiling 均通过。
该切片只修复服务器端离线自动取证的 schema-version 兼容性，不读取 DB/VPS、不创建 authority、
不接 route/writer、不改变 registry gate。`EVID-01` 仍需受控生产 migration、独立 root approval、
same-alias authority/provider、PG revocation/rollback 与 owner/reviewer sign-off；B/S、CLI/API
仍只向服务器提交请求，AI/provider/MCP/tool execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-01 当前 VPS pre-0055 只读验收与中间态合同

在不部署、不执行 migration、不写生产数据库的前提下，通过只读 SSH 查询确认当前运行候选为
`4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` /
image `sha256:cfaf17560df2f85cd8ba2f5db8226a9dd9fe1cce081f30175c2a08737b4908d8`。
同一 `default` PostgreSQL alias 的 `django_migrations` 已应用 Account `0050`–`0054`，
`0055_owner_tenant_authority_v1` 尚不存在；12 张既有 authority/evidence/root-lock 表均为
`0` 行，新增 owner/tenant ledger 关系也不存在。公网只读 GET 同时确认 `/api/health/`、
`/api/ready/`、`/api/audit/health/` 为 `200`，`/api/decision-ready/` 为 `503` 且
`must_not_use_for_decision=true`，匿名 `/api/tui/` 为 `403`。原始状态摘要与响应 hashes
见 [`evid-01-current-vps-readonly-2026-08-24.json`](../deployment/evid-01-current-vps-readonly-2026-08-24.json)。

为使这个真实的 pre-0055 中间态可被离线 recorder 严格记录，而不是错误冒充 post-0055 zero-seed，
新增 `evid-01-authority-inventory-snapshot.v2-pre-0055` / matching report format；报告固定
`blocked_missing_owner_tenant_migration`、`production_claim=false`、`production_ready=false`、
`authority_ready=false`、`runtime_enablement=not_authorized`。快照与 content-addressed report
分别见 [`evid-01-authority-inventory-snapshot-2026-08-24-pre-0055.json`](../deployment/evid-01-authority-inventory-snapshot-2026-08-24-pre-0055.json)
与 [`0ad0a48982b8fe84788df2bbe7b0d851a2d484d773efab65637f85bbca01ce13.json`](../deployment/evid-01-authority-inventory/0a/0ad0a48982b8fe84788df2bbe7b0d851a2d484d773efab65637f85bbca01ce13.json)。
纯 inventory/CLI 回归 `20 passed`，增量 mypy 与 debt ceiling、Ruff/Black/isort 均通过。
这只补齐服务器端只读自动取证的版本边界，不接 production writer/route，不创建 approval/seed，
也不解除 EVID-01、Evidence hard gate 或 global execution deny；下一真实步骤仍需受控执行
`0055`、独立 root approval、生产 PostgreSQL first-winner/revocation/rollback、same-alias
端到端验收与 owner/reviewer 签署。B/S、CLI/API 仍只向服务器提交请求，AI/provider/MCP/tool
execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-01 post-0055 受控部署与只读验收

按用户授权仅执行一次 `dev/next-development` code-only `-Upgrade`，保留 PostgreSQL/Redis
数据卷并先生成 VPS PostgreSQL 备份；没有重复部署、没有手工写入 authority/evidence、没有
seed/backfill/approval。候选绑定为 `94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` /
release `20260824133504` / image
`sha256:1c560b5fed14964a008c278a88d9f3e3b144444a172ecc239d06cedbd76d6a3e`，部署 verifier、
迁移/schema、Django、TUI registry、Qlib=`pyqlib 0.9.7`、Caddy/TLS、Web/Worker/Beat 与
Celery ping 均通过。正常迁移应用 `account.0055_owner_tenant_authority_v1` 与
`research.0029_evidence_scope_source_v1_observation_ledger`；同一 `default` alias 的 13 张
authority/evidence 表全为 `0` 行。

独立公网只读探针确认 `/api/health/`、`/api/health/db/`、`/api/ready/`、
`/api/audit/health/` 均 `200`，审计 operation logs=`555`、failures/backlog/outbox gauges
全为 `0`；匿名 `/api/tui/`=`403`。`/api/decision-ready/` 保持 `503`，
`must_not_use_for_decision=true`，稳定原因仍是 `decision_runtime_blocked` /
`MCP audit evidence write failed during final acceptance`。部署与观察工件见
[`tar01-current-vps-deployment-acceptance-2026-08-24-94abd76e.json`](../deployment/tar01-current-vps-deployment-acceptance-2026-08-24-94abd76e.json)。

post-0055 inventory 使用同一只读快照生成 content-addressed 报告
[`55bb41f6129c30d42c8ec3041bc4e90b4ae5064e29409b83d8df6ea86bb7d680.json`](../deployment/evid-01-authority-inventory/55/55bb41f6129c30d42c8ec3041bc4e90b4ae5064e29409b83d8df6ea86bb7d680.json)，
结果固定为 `blocked_zero_seed_authority`、`authority_ready=false`、
`production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`。
因此本次只证明 schema 已在受控候选应用且运行健康，不把迁移、健康端点或零行账本升级为
immutable owner/tenant authority、selector issuer、生产 writer、PostgreSQL production
first-winner/revocation/rollback、角色化浏览器 UAT 或 owner/reviewer sign-off；EVID-01
继续 `active`/fail-closed，TAR-01 继续 `CONTRACT_COMPLETE/safety_ready=true/capacity_ready=false`，
全局 execution/decision gate 不变。B/S、CLI/API 仍只向服务器提交请求，AI/provider/MCP/tool
execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-02 当前 HEAD SELECT-only current-head 只读复核

在上一节 post-0055 受控部署候选上，使用同一 `default` PostgreSQL alias 执行一条
`REPEATABLE READ READ ONLY` 事务；查询只读取 EVID-02 approval/activation 账本及
`research_r6_activation_authorization` 行数，不触碰 writer，也不构造 approval、activation
或人工决定。候选绑定为 `94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` / release
`20260824133504`，server `as_of=2026-08-24T06:15:50.828234Z`，capture time
`2026-08-24T06:15:50.849865Z`，query digest
`8553cd8217b7e1e03b3140c1cc7eed9d33f07899650b7a5f4f933bb7cff47d40`。

`research_evidence_operator_spec_approval`、`research_activated_evidence_operator_spec` 与
`research_r6_activation_authorization` 均为 `0` 行；approval/activation current head 均为
`empty`。外部快照 [`evid-02-select-only-vps-snapshot-2026-08-24-94abd76e.json`](../deployment/evid-02-select-only-vps-snapshot-2026-08-24-94abd76e.json)
的 input SHA 为 `69814588d331087160224ac16758840f1b833c1787863a54f4c2418763bfb64f`，经
`record_evid_02_head_audit.py --input-format select-only --write` 生成报告
[`3513ea4582a73d2afccd5c2967008c4a8c17aa70d3a7039473947724c289e4fd.json`](../deployment/evid-02-head-audit/35/3513ea4582a73d2afccd5c2967008c4a8c17aa70d3a7039473947724c289e4fd.json)。
报告固定 `human_approval_status=not_collected`、`production_claim=false`、
`production_ready=false`、`runtime_enablement=not_authorized`。

本轮只是将只读 current-head 事实重新绑定到已部署候选，不解除 `EVID-02` 的
`awaiting_production`；真实 first-winner/current-head/rollback 并发、Risk Center approval、
owner/reviewer 签署与 Evidence hard gate 仍缺失。B/S、CLI/API 继续只向服务器提交请求，
AI/provider/MCP/tool execution 在服务器端，用户不安装本地 Agent、模型或 provider 软件。

## 2026-08-24：EVID-01 当前仓库合同复核

在不修改生产代码、不部署 VPS、不执行 migration 或生产写入的前提下，复跑当前
`dev/next-development` HEAD 的 EVID-01 定向合同：Account owner/tenant authority、core
authenticated composition、Research scope lifecycle/provider/observation、Evidence
composition guard 与 v2 authority inventory 共 `89 passed`；Account/Research component
repository/model 合同再通过 `36 passed in 156.20s`。`check_evidence_scope_composition.py`
扫描 `2931` 个生产 Python 文件并通过，active-plan registry 与 governance consistency
均为 `0` violations，`git diff --check` 通过。

本次没有发现可安全新增的本地 repository slice。证据只证明当前 fail-closed 边界与本地
合同完整，不升级为生产 authority：VPS post-0055 账本仍 zero-seed，生产 PostgreSQL
first-winner/successor/revocation/rollback、真实独立 root approval、same-alias 端到端
写读回执和 owner/reviewer sign-off 仍缺失；`EVID-01` 继续 `active`，global
execution/decision deny 不变。下一步仍是一次受控外部 authority/PG/UAT 验收，不应以本地
测试替代，也不应为此重复部署 VPS。

## 2026-08-24：EVID-01 canonical plan/index/registry 状态对齐

复核发现 post-0055 的详细验收记录已经存在，但 registry 总览、计划 README 与 `docs/INDEX.md`
仍将 `0055` 写成“下一步生产迁移”。现已统一绑定受控候选
`94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` / release `20260824133504`：Account `0055` 与
Research `0029` 已应用，13 张 authority/evidence 表仍为 zero-seed，报告仍固定
`blocked_zero_seed_authority`、`authority_ready=false`、`production_claim=false`、
`runtime_enablement=not_authorized`。本次只改治理摘要和索引文字，不部署、不迁移、不写生产，
也不改变 `EVID-01`/global execution deny；下一真实门仍是独立 root approval、生产 PostgreSQL
first-winner/successor/revocation/rollback、same-alias 端到端回执与 owner/reviewer 双签，
不重复部署 VPS。

## 2026-08-24：EVID-01 候选与当前 HEAD 漂移审定

对已部署候选 `94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` 与当前
`dev/next-development` HEAD `3900a064cf1e29406286db2450a020d346bc2afb` 做只读文件级比较：
`git diff --name-only 94abd76e..HEAD` 共 `45` 个文件，包含 `apps/` `9` 个、`config/` `1` 个、
`tests/` `2` 个、`docs/` `30` 个、`governance/` `2` 个和 `.gitleaks.toml` `1` 个。
其中 `apps/terminal`、TUI manifest 与测试是 TUX-02 repository slice，尚未重新绑定到 VPS；
分支 HEAD 与 origin 同步，最新四条 push CI（Architecture Layer Guard、Security Scan、
Consistency Check、CI Fast Feedback）均成功。

该检查证明本次不应把当前 HEAD 宣称为已部署候选：按“不频繁部署”要求不重新部署、不迁移、
不写生产，也不重绑 `94abd76e`。它不能解除 EVID-01：post-0055 的 13 张 authority/evidence
账本仍 zero-seed，独立 root approval、生产 PostgreSQL first-winner/successor/revocation/
rollback、same-alias 端到端写读回执与 owner/reviewer 签署仍缺失；`EVID-01` 继续
`active`/fail-closed，global execution/decision deny 不变。

## 2026-08-24：EVID-01 post-0055 候选低频只读复核（13:04–13:05 UTC）

在不部署、不执行 migration、不写入数据库的前提下，通过 SSH 只读复核同一受控候选
`94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` / `agomtradepro-web:20260824133504`：Web、
Celery worker/beat、PostgreSQL、Redis 与 Caddy 均在运行；公网 `/api/health/`、`/api/ready/`
和 `/api/audit/health/` 均为 `200`，`/api/decision-ready/` 为 `503`，明确
`must_not_use_for_decision=true`，原因仍为 `decision_runtime_blocked`。
Account `0050–0055` 与 Research `0029` 均已应用；同一 `default` PostgreSQL alias 的
13 张 authority/evidence 表逐表 `SELECT COUNT(*)` 均为 `0`。

本次快照 [`evid-01-authority-inventory-snapshot-2026-08-24-recheck-2105.json`](../deployment/evid-01-authority-inventory-snapshot-2026-08-24-recheck-2105.json)
经 `record_evid_01_authority_inventory.py --write` 生成 content-addressed 报告
[`39760173ab5aa8e4adfab03d088c62519e22e5b6cea40d78eaf2d5d0befd6372.json`](../deployment/evid-01-authority-inventory/39/39760173ab5aa8e4adfab03d088c62519e22e5b6cea40d78eaf2d5d0befd6372.json)，
结果固定为 `blocked_zero_seed_authority`、`authority_ready=false`、
`production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`。
这是新鲜只读运行事实，不是 authority seed/approval、PG race/rollback、same-alias 写读回执或
owner/reviewer 签署；全局 execution/decision deny 继续保持。

## 2026-08-24：EVID-01 authority/composition focused revalidation

在不修改生产代码、不部署 VPS、不执行 migration 或生产写入的前提下，复跑当前
`dev/next-development` HEAD 的 owner/tenant authority、scope selector/lifecycle/provider、
Evidence composition 与 audit-authority focused unit contracts，共 `93 passed in 2.83s`。
覆盖 Account authority root/successor/current-head 语义、Research scope codec/provider/lifecycle、
same-alias owner-scoped Evidence facade，以及缺 provider/身份替换时的 fail-closed 行为。

该回归只证明仓库合同仍稳定，不创建 owner/tenant seed，也不把 Account actor bundle 当作 Evidence
authority；VPS post-0055 的 13 张 authority/evidence ledger 仍 zero-seed，生产 PostgreSQL
first-winner/successor/revocation/rollback、独立 root approval、same-alias 端到端回执和
owner/reviewer sign-off 仍缺失。`EVID-01` 继续 `active`/fail-closed，global execution/decision
deny 不变，下一步仍需真实外部 authority/PG 验收而不是重复本地部署。

## 2026-08-24：EVID-01 受控候选与当前 HEAD 漂移最新复核

将已部署候选 `94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` 与当前同步的
`dev/next-development@271513f2abd6b03233a8a32b20259798603a71f0` 做文件级只读比较，共
`59` 个差异文件：`apps/` `9`、`config/` `1`、`tests/` `2`、`docs/` `44`、`governance/`
`2`、`.gitleaks.toml` `1`。全部非文档/治理差异均属于 TUX-02 的 TUI runtime injection、
manifest 或对应测试；没有 Evidence、Account、Research、Data Center 或 runtime backend
生产代码漂移。

因此按“不频繁部署 VPS”约束保持候选 `94abd76e` 不变，不把当前 HEAD 冒充已部署版本，也不
触发重复部署。该比较只证明候选绑定边界，不解除 EVID-01：13 张 authority/evidence ledger
仍 zero-seed，独立 root approval、生产 PostgreSQL first-winner/successor/revocation/
rollback、same-alias 端到端回执和 owner/reviewer sign-off 仍缺，global execution/decision
deny 继续保持。

## 2026-08-25：EVID-01 owner/tenant authority same-alias guard

补齐本地 composition contract 的一个 fail-closed 缺口：`GetCurrentOwnerTenantAuthorityV1`
现在显式暴露其 repository 的 `unit_of_work_key`，authenticated owner/tenant → Evidence
bridge 在组装 selector/Evidence repositories 之前要求 authority reader 与请求的
`django:{using}` 完全一致；注入其它 alias 的 reader 立即拒绝，避免跨 alias authority
与 Evidence 数据被拼接。新增 alias-mismatch 回归后，Account/Research/Core/Audit focused
contract 共 `94 passed`；Black/isort/Ruff、增量 mypy regression 与债务门禁通过。

该 slice 仍只证明仓库内 typed composition 边界：没有创建 owner/tenant seed、生产写入、
VPS 部署或人工批准；post-0055 候选的 13 张 authority/evidence ledger 仍 zero-seed，
独立 root approval、生产 PostgreSQL first-winner/successor/revocation/rollback、same-alias
端到端写读回执和 owner/reviewer sign-off 仍缺。`EVID-01` 继续 `active`/fail-closed，
global execution/decision deny 与 `/api/decision-ready/` 阻断不变。

## 2026-08-26：decision-ready 恢复依赖记录

仓库侧已修复 `sdk/agomtradepro_mcp/audit.py` 的嵌入式 audit sink 投递身份边界：本地 sink
现在与网络发送一样携带稳定的 `delivery_id`，并由 SDK contract test `12 passed` 覆盖。该修复
只解决 operation-log 写入的幂等身份缺口，不等于 durable final-acceptance receipt，也不生成
任何 owner/tenant authority 或 Evidence ledger 数据。

当前恢复仍必须取得真实生产证据：候选绑定的 durable MCP audit write/final-acceptance receipt、
独立 authenticated scoped authority、同 alias PostgreSQL 写读/first-winner/rollback 证据以及
owner/reviewer sign-off。`/api/audit/health/` 的 200、空 outbox 或本地/合成测试均不能替代这些
证据；未取得前不得清除 persisted runtime blocker、不得把 EVID-01 标为完成。

## 2026-08-29：当前生产候选 EVID-01/02 SELECT-only 账本重绑定

按 active registry 已登记的安全 `auto_collect`，对当前生产候选执行一次低频、候选绑定的
PostgreSQL 只读复核。先独立核对运行身份为
`45d7616d3c38a86853104f93dbd3f13bd9a48838` / release `20260826135953` / image
`sha256:c481bb88ac6547165bdebcd34573a6f0d69b042c93ce37136b8ea3b160a1ce66`，随后在部署 web
容器的 `default` alias 内使用单个 `REPEATABLE READ READ ONLY` 事务读取 Account
`0050–0055` migration 状态、13 张 canonical authority/evidence 表以及 EVID-02
operator/approval/activation 三张表。数据库 `as_of=2026-08-29T06:01:52.741324Z`，query
digest=`5210ae0eb068e07384d594efb5159ca32d2521c1fab567909090d093b350e466`；六项 migration
均已应用，全部 16 张目标表仍为 `0` 行。

原始合并快照见
[`evid-01-evid-02-select-only-bundle-2026-08-29-45d7616d.json`](../deployment/evid-01-evid-02-select-only-bundle-2026-08-29-45d7616d.json)，
SHA-256=`c1952a52ed9702cd06d6793aff1f6e99e45c1af04530d22db6293e421ec4386d`。EVID-01 严格输入
[`evid-01-authority-inventory-snapshot-2026-08-29-45d7616d.json`](../deployment/evid-01-authority-inventory-snapshot-2026-08-29-45d7616d.json)
派生 content-addressed report
[`6bb8ff13ed444ae7dcff0372f1a4f10ec92e342ffd1c0ee98445ba661b90959d.json`](../deployment/evid-01-authority-inventory/6b/6bb8ff13ed444ae7dcff0372f1a4f10ec92e342ffd1c0ee98445ba661b90959d.json)，
结果仍为 `blocked_zero_seed_authority`。EVID-02 严格输入
[`evid-02-select-only-vps-snapshot-2026-08-29-45d7616d.json`](../deployment/evid-02-select-only-vps-snapshot-2026-08-29-45d7616d.json)
派生 report
[`3a831184a258babd96a48d515eac8b7e7207fd3f1529ee09f067351f7d96444a.json`](../deployment/evid-02-head-audit/3a/3a831184a258babd96a48d515eac8b7e7207fd3f1529ee09f067351f7d96444a.json)，
approval/activation head 均为 `empty`、`human_approval_status=not_collected`。两个报告都固定
`production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`。

本轮未部署、未迁移、未创建或修改 authority/approval/activation，也未执行并发写 harness、
rollback 或代替人工签署。该新鲜事实只把 zero-seed/empty-head 阻断重绑定到当前生产候选；
EVID-01/02 继续 `awaiting_production`，下一真实门仍是独立 root/reviewer approval、生产
PostgreSQL first-winner/successor/revocation/rollback、same-alias 端到端回执与双签，全局
execution/decision deny 不变。

## 2026-08-29：部署后 EVID-01/02 SELECT-only 账本重绑定（09269c14）

精确授权部署完成后，在 release `20260829163806` / candidate
`09269c14db1024584913081db49919085f34d008` 上以单个 PostgreSQL
`REPEATABLE READ READ ONLY` 快照复核 authority/evidence、operator、approval 与 activation
账本。观察时间为 `2026-08-29T09:20:58.172893Z`；Account `0050–0055` 均已应用，13 张
canonical authority/evidence 表仍全部为 `0` 行，approval/activation head 仍为 `empty`，
`human_approval_status=not_collected`。

原始合并快照
[`evid-01-evid-02-select-only-bundle-2026-08-29-09269c14.json`](../deployment/evid-01-evid-02-select-only-bundle-2026-08-29-09269c14.json)
SHA-256=`2dfa68f1f185d5aa8f396c08266dd7d6fe3592a0d66b230feeb57805859adebc`。EVID-01
严格输入 SHA-256=`76d5869179a70a46491966a65a2c44741e77bf9fa09a83b6645dbc9591857081`，生成
[`23bbda2b41c8fc22e6cb27b74b9f3f35ea1ad59dfdb9a69125aca9702787693f.json`](../deployment/evid-01-authority-inventory/23/23bbda2b41c8fc22e6cb27b74b9f3f35ea1ad59dfdb9a69125aca9702787693f.json)，
outcome=`blocked_zero_seed_authority`。EVID-02 严格输入 SHA-256=
`7c673362c1d439cacb1bed7203b05de9fd56090c1e5ee1b60a87ec2c717b6793`，生成
[`67edbdc604cd60e25980b0bf89566f99e9314e2b937919bdeba88a7cfc900dad.json`](../deployment/evid-02-head-audit/67/67edbdc604cd60e25980b0bf89566f99e9314e2b937919bdeba88a7cfc900dad.json)。
两个 content-addressed artifact 的文件 SHA 均与文件名一致，并固定
`production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`。

本次只有候选绑定的 SELECT 观察，没有 authority seed、approval/activation 写入、并发 race、
rollback 或人工签署。EVID-01/02 状态不变；下一真实门是独立 root/reviewer 决策，以及获批的
PostgreSQL first-winner/successor/revocation/rollback 与 same-alias 端到端回执。

## 2026-08-30：最终 release EVID-01/02 SELECT-only 重绑定（36b72d2f）

按 active registry 的 `production auto_collect` 再次从当前运行态解析候选身份，确认 deployed
commit=`36b72d2fc01604afdb15d236a1e91d082fb62a5b`、release=`20260830071422`、image=
`sha256:09f6491440a4bc16934ac5544c793a0b5b9d22c8ec6f8ab35d61693b0121c94b`，OCI revision、
release symlink 与预期完全一致。在同一 Web 容器的 `default` PostgreSQL alias 中，以单个
`REPEATABLE READ READ ONLY` 事务读取 Account `0050–0055` migration、13 张 canonical
authority/evidence 表和 EVID-02 operator/approval/activation 三表；数据库
`as_of=2026-08-30T02:37:34.265883Z`，query digest=
`4bb264e8b33d023697913ee6a48abe54aaeffd269e809f17b3f4bfd51017e486`。六项 migration 均已
应用，全部 16 张目标表仍为 `0` 行。

原始合并快照
[`evid-01-evid-02-select-only-bundle-2026-08-30-36b72d2f.json`](../deployment/evid-01-evid-02-select-only-bundle-2026-08-30-36b72d2f.json)
SHA-256=`f7a26a5eb5db3fd31fb5d601e146120346f8681aaa7c2f8ca55308e982b3a0cd`。EVID-01 strict
snapshot SHA-256=`9ca06b4cc1b412e07b231732730bc31b10e4b0115f067f85555bbdf82c46e7f7`，生成
[`63c08dcb2d984da92f4b2dddd8e039fe3dafc79688c629e9e2f42d73adbf4d85.json`](../deployment/evid-01-authority-inventory/63/63c08dcb2d984da92f4b2dddd8e039fe3dafc79688c629e9e2f42d73adbf4d85.json)，
outcome=`blocked_zero_seed_authority`。EVID-02 SELECT-only snapshot SHA-256=
`467bb1f733790694ed083941c021b0f76267389f0b9852c0310032bd35e83ca4`，生成
[`c2fec726ef6903c8c941703f6afd9036190cb9c8be7a43ebe630667065ca6275.json`](../deployment/evid-02-head-audit/c2/c2fec726ef6903c8c941703f6afd9036190cb9c8be7a43ebe630667065ca6275.json)，
approval/activation 均为 `empty`，`human_approval_status=not_collected`。两个 artifact 的文件
SHA 与内容地址一致，并固定 `production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`。

本轮没有部署、迁移或生产写入，没有创建 authority、approval、activation，也没有执行生产
race、rollback 或人工签署。该 checkpoint 只把 zero-seed/empty-head 事实绑定到最终 release；
`EVID-01/02` 继续 `awaiting_production`，全局 execution/decision deny 不变。解除阻塞仍必须由
真实独立 root/reviewer 作出决定，并在精确授权下完成生产 PostgreSQL first-winner、successor、
revocation、rollback、same-alias 端到端回执与 owner/reviewer 双签；候选或 ledger 状态未变化前
不重复执行相同 inventory。

## 2026-08-30：EVID-01/02 五阶段审核入口与机器回传合同

最终 release 的 zero-seed/empty-head 事实现已形成候选绑定审核 preflight：
[`evid-strat-production-authorization-preflight-2026-08-30-36b72d2f.json`](../deployment/evid-strat-production-authorization-preflight-2026-08-30-36b72d2f.json)，
SHA-256=`8518c165c21395716497a320f23e232d2744e29bea1cec8281f50fd7d19787ae`。它把 EVID-01/02
拆为五个有序决定：Account 上游 assignment seal、owner/tenant authority root、Research evidence
scope、operator definition/approval/activation、生产 PostgreSQL acceptance。后续阶段不得绕过前置
current-head 与 receipt；本地 disposable PostgreSQL 合同不得冒充第五阶段生产验收。

审核团队使用
[`evid-01-evid-02-production-review-return-template-2026-08-30-36b72d2f.json`](../deployment/evid-01-evid-02-production-review-return-template-2026-08-30-36b72d2f.json)，
SHA-256=`e7055af3c6dc94893a1c2900c2fbc6fd783125b96d432cddfa3f691df05269a2`，并从
[`docs/reviews/release-36b72d2f/evidence-strategy/README.md`](../reviews/release-36b72d2f/evidence-strategy/README.md)
进入；动态清单为
[`review-checklist.json`](../reviews/release-36b72d2f/evidence-strategy/review-checklist.json)，final report 只接收于
[`reports/evidence-strategy/`](../reviews/release-36b72d2f/reports/evidence-strategy/README.md)。模板保持
`template_only=true`，其存在不构成审批。只有 final report 的候选、sidecar、真实生产身份、职责分离、
receipt、有效期、必填字段与阶段依赖全部验证通过，才能单独授权相应精确动作。

本 checkpoint 没有写入 authority/operator/approval/activation，没有运行生产 race/rollback，也没有
代签执行后验收；`EVID-01/02` 继续 `awaiting_production`，`EVID-03` 继续等待依赖，global
decision/execution deny 与 `execution_focus=null` 均不变。

## 2026-08-30 single-owner 回传处理

个人项目唯一真人 owner 授权（`PERSONAL-OWNER-36B72D2F-20260830-01`）替代多人身份与职责分离要求。
EVID 回传的 JSON、sidecar、候选和 zero-seed 事实有效，P1 决定因此登记为 `DEFER`；其余阶段继续等待
技术依赖。授权不生成 13 张 authority/evidence 表的任何行，也不生成 approval/activation head。
下一步不再等待第二名 reviewer，而是以真实 owner receipt 建立 canonical subject/authority 输入，
随后逐项运行 PostgreSQL race/revocation/rollback 和 same-alias 回执；执行 deny 保持不变。

## 2026-09-02 successor zero-seed revalidation

候选 `aa7127ff4d9f71555b0d0486314da5518bd2ac20` / release `20260901232812` 的同一 PostgreSQL
`REPEATABLE READ READ ONLY` 快照确认 Account migrations 0050–0055 已应用，13 张 canonical
authority/evidence 表仍全部 0 行；EVID-01 canonical report 为
[`0e6cac03cbc39507e614e2e3e0a9c4383ca5e421454b746505e2d3837b0c7a4d.json`](../deployment/evid-01-authority-inventory/0e/0e6cac03cbc39507e614e2e3e0a9c4383ca5e421454b746505e2d3837b0c7a4d.json)，
outcome=`blocked_zero_seed_authority`。三张 operator/approval/activation 表及 approval/activation heads 也为空；
EVID-02 canonical report 为
[`3533df8909220377ed8c6e8958d316afbc1ca892d41e3a4941658a1da140c598.json`](../deployment/evid-02-head-audit/35/3533df8909220377ed8c6e8958d316afbc1ca892d41e3a4941658a1da140c598.json)，
human approval=`not_collected`。

两份报告均固定 `production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`。
没有创建、修改、撤销 authority/approval/activation；EVID-01/02 继续 `awaiting_production`，EVID-03 继续
等待依赖。候选或 ledger 状态未改变前不再重复 inventory；下一真实输入仍是 owner 提供 canonical
subject/authority 和 reviewer decision，自动化不得从 single-owner 身份猜测 ledger row。

### 已登记的 repository fixture debt

扩大回归中的
`test_authority_inventory_is_read_only_zero_seed_and_content_addressed` 仍有一个早于本轮工件的固定 fixture
失败：tracked artifact/sidecar 的真实 SHA 为
`3900c08b9054620f9b969f4bd5aab8097bb00ad1e3692e9aaeee66bda5cdf9b4`。根因不是 serializer 漂移，
而是 source fixture 的 Git LF blob SHA=`d789b48e…28fb` 在 Windows `text=auto` checkout 后变成 CRLF raw
SHA=`bf648f39…4692`，进而重算出 `387772ae…28cd`。现有 artifact/sidecar 自身一致，本轮新
`0e6cac…` candidate artifact 也通过 recorder；因此不静默重写历史工件。
机器注册表曾登记 `EVID-04` 为唯一 repository focus：checked-in fixture test 只将 repository text
恢复为 Git-canonical LF bytes 后再调用原 strict parser；production parser/recorder 继续对外部原始 bytes 计算
provenance hash。修复必须保持 content-addressed 验证和 `production_claim=false`，不能以改断言、改生产
artifact 或抬基线消除失败。

EVID-04 已于 2026-09-02 完成：测试使用 `Path.read_text(encoding="utf-8").encode("utf-8")` 取得
Git-canonical LF fixture bytes，未修改 Application serializer、parser、recorder、snapshot 或历史 artifact。
原失败节点现为 `1 passed`；Black、isort、Ruff、active-plan registry 与 governance consistency 均通过。
`execution_focus` 回到 null。该修复只关闭跨平台 repository fixture debt，不改变 EVID-01/02 的 zero-seed、
human-approval 缺失或 production readiness 状态。

## 2026-09-06：EVID-05 canonical actor 接线整改

单一所有者内测 Goal 的只读调用链复核确认：`CaptureAccountOwnerAssignmentActorAuthoritySourceV3`
已有 writer，但没有生产 composition/command 调用；`ExactCurrentAccountActorAuthorityV3Reader`
只有请求侧 Protocol。`system_audit_authority_composition.py` 已使用 canonical input bundle provider
与 source repository，可复用，不能再把缺口全部归因于用户未填审批模板。

`EVID-05` 登记为唯一 repository focus，`EVID-01` 增加该前置。范围只包含 actor capture factory、
exact-current request adapter、默认无写入的显式 selector command 和对应测试；禁止用 User/Profile/
session 构造缺失 authority、创建新表、改历史证据或直接播种生产。命令必须复用已有 writer，
保持同数据库 alias、时间/身份/hash 精确核验、缺失/过期/撤销/漂移阻断，并验证 dry-run 零写入。

退出需 focused unit/component、Black/isort/Ruff、增量 mypy、全仓 debt、架构与治理检查通过。
这不是 EVID-01/02 的生产验收，也不更改 claimant/approver 分离规则；单一所有者运行时规则如需
调整，应另以真实 owner 决定和精确契约审查处理。SSH 当前握手失败，生产 authority head 状态仍未
重新验证；生产数据库、审批、决策门和 queued runtime 均未变更。

## 2026-09-06：EVID-05 implementation checkpoint

本切片新增四个生产文件：actor capture composition、exact-current request reader、strict request
parser 与 management command；四者复用同一 validated database alias 和 exact canonical source selectors。
默认 dry-run 只解析本地请求，不构造 writer、不访问数据库；显式 execute 才调用既有 canonical writer。
execute 可能只是 immutable historical winner replay，因此不能将 `upstream_authority_verified` 记为真实
上游新验证；`runtime_enabled` 保持 false。未播种生产数据，SSH/current candidate 仍未验证。

Root 已核对 focused 75 tests（3 个新增测试文件及既有 application/source repository/request-authority 测试）；
isort、Black、Ruff、增量 mypy（4 个文件，0 regression）、active registry 与 governance checks 通过。
Full architecture check（3015 files，0 boundary violations）与 mypy debt ceiling（0 errors）也已通过。
但 Luna 复核发现首次 capture 的真实事务组合仍有阻塞：writer 进入 repository.atomic 后调用 provider，
而现有 provider 要求独占外层 read-only repeatable-read transaction，故拒绝同 alias 的嵌套事务。
75 项测试尚未覆盖这一真实组合，不能据此声明写入入口可用。下一切片先补事务组合复现，再修正
捕获时的 snapshot/锁契约；必须保留 same alias、winner replay、upstream drift 检查和 CAS rollback。
另需核对 raw-source unavailable 到 actor-source unavailable 的异常边界。EVID-05 继续 active，EVID-01/02
生产状态不变。回滚点为移除新增 wiring/CLI 文件，既有 persistence/repository 保留。

事务复现已补入 `tests/component/account/test_account_actor_authority_capture_composition.py`：
`-k reaches_raw_factory_before_nested_outer_transaction_guard` 实际为 1 failed / 13 deselected，
real capture factory/provider 在 fake PostgreSQL transaction 中抛出 `authority bundle requires its own
outer transaction`，未到达 raw repository factory。此为尚待修复的 TDD 失败，不是生产 PG 证据。
不采用把全部读取搬到写事务之前的方案，因为其最后一次验证与 append 之间仍有 TOCTOU。
下一步评审 capture 专用的同 alias、canonical UOW 内 raw-ledger 锁定读取；独立 provider 的外层
read-only snapshot 契约保持不变。实现及真实 PostgreSQL 首次写入/重放/锁冲突验证尚未完成。

## 2026-09-07：EVID-05 PostgreSQL 实证修复

首次 capture 的事务冲突已修正：capture 专用 provider 校验同 alias 的 canonical UOW 和
READ COMMITTED，读取前以固定顺序取得六张 raw anchor/ledger 表的 SHARE NOWAIT 锁，锁保持到
actor 写事务结束；默认 provider 的独立只读 repeatable-read、嵌套拒绝及 alias 漂移事务前拒绝保留。
raw unavailable/corruption/conflict 在 Application 边界归一，缺失上游仍不能成为 current authority。

真实 PostgreSQL 又复现三个 raw repository 及 actor repository 对可空 predecessor 外连接执行
FOR UPDATE 的失败；现已对 ledger 使用 `of=("self",)`，anchor/root 继续单独锁定，所有账本行及
其前驱仍包含在 closed-world 行锁集合中。没有用 SQLite 结果代替这次数据库验证。

隔离 PostgreSQL 16.14 回归 12 passed：首次 capture/current read/replay、六表写冲突拒绝、锁保持到
append/commit、落库后异常回滚、旧隔离快照拒绝、raw revoke 使 current reader 失效。撤销测试随后
改为 capture 后一分钟发生，推进 repository clock 后单独复验 1 passed；其余 11 项未改变。
扩大 unit/component 为 95 passed；CLI 19 passed，实际 manage.py 默认入口输出 noop/dry_run。
11 个生产文件的增量 mypy 分批均为零回归，全仓 mypy debt=0；17 文件格式检查、3016 文件架构扫描
及治理一致性通过。测试库退出时 public base tables=0，本轮临时 PostgreSQL 容器已删除。

最后发现 Data Center 入口投影新增两份 PostgreSQL test_evidence；已审核为 Account-owned
adjacent_operational，官方脚本已重生成 1155 项投影，candidate-review=0。
规范化 [closure evidence](../testing/evid05-account-actor-capture-repository-closure-evidence-2026-09-07.json)
SHA=`470e5b15776bd4f1bdf8488827c49f4b223cc1ef317f88a9b0336dbd45db1714` 绑定 17 个源码/测试文件。
EVID-05 已满足 repository exit gate，注册表晋级 completed 并释放唯一 repository focus。
当前 VPS SSH 重试仍超时；生产数据、authority、approval、runtime、部署和观察窗口均未变更。
实际调用：`python manage.py capture_account_actor_authority --input <canonical-selector-json>` 默认只验证；
显式 `--execute` 才调用既有 writer，历史 replay 不代表 current authority 已通过。无需新增迁移。
本轮未创建 commit/push：工作树中的既有计划草稿与本次范围重叠，保留原始编辑供统一审阅。

### 2026-09-07 main 部署检查点

此前仓库检查点之后，SSH 已恢复；用户授权提交、合入 main 并部署。PR #19 的
`0e9f890e8185d897630fd937b5ffc220fd7830ce` 已部署为 `20260907170119`，
[部署证据](../deployment/main-vps-upgrade-2026-09-07-0e9f890e.json)记录完整 source/OCI/容器与
数据库核验。`capture_account_actor_authority --help` 在新镜像中通过，EVID-05 代码已部署。
本次没有执行 capture 写入、authority/approval 播种或策略 Promotion；EVID-01/02 的真实输入与
生产验收仍缺，EVID-03 继续等待依赖。部署成功不替代上述验收。


## 2026-09-10 EVID-06：真实认证来源发布入口

用户充分授权继续有界整改，并明确指定生产admin/user_id=1为项目所有者和人工审批账户；见[用户声明](../deployment/sprint-owner-admin-authorization-2026-09-10.json)。因此不再要求用户重复提供该身份。
主代理与Luna核实：login_view仅authenticate/login；token认证仅lookup/touch；三类raw-source只有reader/repository append契约。EVID-05只消费已有selector，不会生成缺失上游。此前“只缺真实输入”的判断不完整，存在可开发的publisher缺口。

EVID-06登记为唯一repository focus。新增显式authenticated POST，由真实服务端session/user/profile取得事实，使用同alias PostgreSQL事务追加三类raw root与actor source；不挂全局login hook，不接受客户端身份/角色/时间/授权字段，不播种owner/scope/approval，不变更账户角色或密码。源时间与session有效期必须保留，失败整体回滚。
最小验收包含匿名/过期session/停用用户/越权输入/CSRF/错误alias拒绝，实际HTTP到四类ledger落库、精确回读与中途失败回滚；补existing capture回归、mypy/debt、架构、路由、格式及治理检查。生产执行另做当前候选和备份动作包，EVID-01/02不随repository完成自动晋级。

同一 EVID-06 内按文件划分两个 Luna：一名负责生产实现和 PostgreSQL gateway 回归，另一名只负责独立 HTTP 测试文件；专用数据库由主代理串行运行，计划和验收仍归主代理。

后续已确认的单所有者契约差异：`CurrentAccountOwnerClaimantProviderV3` 拒绝 staff/superuser，
owner-assignment approver 校验、`OwnerTenantAuthorityV1` Domain 及数据库约束仍拒绝相同 actor/user。
这与现行个人项目单一真人规则及本次 admin 指定不一致，不应再记为“缺第二个人”。EVID-06 只发布
真实 actor 事实；其退出后需先形成有界、显式绑定单所有者策略的修正方案，保留已有封存证据的版本
与历史可验证性，同步下游契约、约束和测试，再执行 owner/scope 绑定。不能以虚构第二个主体或直接
删除全部职责分离检查绕过该差异。

### EVID-06 repository 验收完成

[规范化证据](../testing/evid06-authenticated-raw-publisher-closure-2026-09-10.json)
SHA=`03b011b8dce324836b9f5eaa390aa0c05dbe9eab7336de873e5c368d113d4454` 绑定 5 个生产文件、3 个测试文件及原始检查输出。
新增唯一用例 21 项（unit 7、真实 PostgreSQL 12、HTTP 2），既有 capture/reader/codec/command 回归 112 项通过。
初期 fixture 的 DB blocker、provisioning signal 和 HTTP fixture 导入问题均已修复；最终 HTTP 独立复跑 2 passed/222.60s。
测试使用实际登录、持久化 session、CSRF 和同 alias PostgreSQL；8 张 anchor/ledger 的部分追加失败全部回滚。
测试结束后只读核验专用库 public base tables=0。HTTP 使用最小测试路由和 middleware，不能代替完整站点 browser/UAT。

增量 mypy 5 文件零问题，全仓 mypy debt=0；8 文件 Black/isort/Ruff、3052 文件架构扫描、56 项 current-data、
治理 baseline v220 及 690 条严格路由检查全部通过。注册表 v82/backlog v59 将 EVID-06 置 completed 并释放 focus。
本地实现没有部署、生产 source 发布、owner/scope/approval 写入或 runtime enablement，EVID-01/02 仍待生产验收。
下一步只读核对实际 V3 composition 与 legacy evidence/OwnerTenantAuthorityV1 的版本边界，再登记有界单所有者兼容整改；
保留历史 seal/hash 和默认多人契约，不能以修改旧证据语义实现兼容。

### 单所有者后续边界复核

Luna 只读复核确认：当前 V3 composition 只组装 current reader，实际链为 Receipt V3 → Subject V3 → Evidence V3，
再进入 OwnerTenantAuthority V1 与 scope issuer。Receipt/Subject 的非 staff claimant 约束、Evidence 的不同 actor/user
约束及 OwnerTenantAuthority 的数据库 check 都属于封存语义，不能只替换 claimant provider 或使用 legacy assignment 类。
后续候选方案是独立 single-owner Receipt/Subject/Evidence 版本和 OwnerTenantAuthority V2 typed scope adapter；
复用 Binding V2、Physical V3 前仍须确认其完整字段契约。模式及 owner 授权选择必须由服务端提供并纳入新 seal，
不能来自请求体；旧 V3/V1 reader、hash 与表约束维持历史行为。

此为设计检查点，尚未新增实现单元或声称完成。下一次派工先缩小完整依赖图及迁移文件边界，明确旧 hash golden tests、
同真人审批、错身份/tenant/alias、认证失效、事务回滚和新 scope 消费测试，再登记唯一 repository focus。
这项修正比一个入口补丁大，不能据此承诺一周完成约 10 个生产单元。

## 2026-09-10 EVID-07：单所有者 authority/scope 完整兼容链

Goal 恢复后已读回 active；上一轮仅恢复操作未推进代码，本轮从 v82 与源文件重新核验后登记 EVID-07，
注册表 v83/backlog v60 为唯一状态真源。此单元完整退出门包括服务端来源绑定策略、新版本 assignment/authority、
真实 PostgreSQL 持久化与 scope 消费，不把一个 Domain policy 原语作为整体完成。

按依赖顺序实现：服务端策略及严格身份契约 → Receipt/Subject/Evidence 新版封存 → owner/tenant authority 与 typed scope →
配置/持久化/认证入口组装 → PostgreSQL 全链和旧版 golden hash 回归。先完整核查 Binding V2 与 Physical V3 的复用边界，
不可从旧版类偷偷放宽 staff/独立主体限制；owner 配置不得硬编码 admin 或 user_id=1。
Luna 负责有界生产实现，主代理负责集成、数据库串行验收、计划与 registry。其他 worker 只做只读证据核对。
阶段回滚点为保持旧组合默认入口，移除新组合的启用绑定；新增账本迁移不可通过删生产证据回滚。
生产部署、真实 owner/scope 写入与 EVID-01/02 验收仍另有精确前置；本单元不缩小 DATA-02 最终交付要求。

### 上游实际入口核验

已完整核对 Binding V2 / Physical V3 的字段约束：它们不含 staff/独立 approver 语义，仍可原样复用；
最早需要新版本的是 Receipt V3。Allocation 的 requested_row_user_id 必须等于真实创建 requester.user_id，
Physical 的 row_user_id 必须与之相同，policy 的 admin 指定不能覆盖这些账户归属事实。
`apps/simulated_trading/infrastructure/simulated_account_evidence_pipeline.py` 明确为 Unwired；
实际账户创建入口尚未连接 allocation → raw/source → Physical V2/V3 → Binding V2 的 canonical 写入。
这不是“缺用户授权”，而是 EVID-07 完整账户来源链的实施依赖：须在真实创建事务内接入流水线，
已有账户缺失的 creation provenance 不得事后补造。是否复用已有 reclaim 路径须另核对真实历史证据。

### Policy / current participants 第一片检查点

[源文件绑定证据](../testing/evid07-single-owner-policy-checkpoint-2026-09-10.json)记录纯 Domain policy 与
Application exact-current participant provider。真实同一管理员保持相同 actor/user 和真实 staff 状态；
策略、账户/tenant、认证来源均从 server binding 与注入 reader 校验，无默认 owner ID、无 scope 授予。
未来观测提前授权已用失败测试复现并修复；组合 68 passed（新增 Domain 31、Application 19、旧 V3 18）。
2 个生产文件增量 mypy 零问题、4 文件格式检查、3054 文件架构与治理、新鲜度 57 surfaces 通过。
全仓 mypy debt 在检查点时仍运行，原始输出 `var/evid07-initial-debt.txt`，exec session `16580`；
恢复时先轮询该 handle，不因无输出重启。EVID-07 保持 active，未部署、未进行生产 authority/approval 写入。
下一片实现新版本 Receipt/Subject/Evidence，并保留本节真实创建事务接线与持久化/scope 的完整退出条件。

上述不可变检查点落盘后，exec session `16580` 已实际 exit 0：`Full mypy debt ceiling passed: 0 errors in 0 files`。
该 handle 已结束，恢复时不要重复轮询或重启；原始输出仍在上述路径。历史 artifact 的 running_at_checkpoint 保留其原始时点。

### Receipt / 存储边界与创建事务续跑

上一 Goal turn 已产生 policy/provider 实现、68 项通过测试与全仓类型检查证据，属于 progress。
本次重新核验注册表与工作树后继续 EVID-07；工作树同期出现的 `.gitignore` 对 `docs/testing` 的修改保留，
不通过回退或强制加入文件改变该设置。检查点在本地继续保存，提交交接时须区分受跟踪文件与忽略产物。

真实 API 的路径已修正核对为 AccountListAPIView.post → CreateSimulatedAccountUseCase.execute →
DjangoSimulatedAccountRepository.save；`create_account_model_for_user` 是另一页面路径，不是此 API 的 writer。
新加的 policy strict codec 16 passed，增量 mypy 1 文件零问题，拒绝空 seal、来源/tenant 改写、bool user_id、
非规范时间和额外键。下一版 Receipt 将复用该 codec 的完整 policy payload。

主代理没有把 private UOW 推断成不可嵌套：真实 PostgreSQL 测试
`test_creation_uows_share_outer_commit_rollback_and_remain_reusable` 为 1 passed/28.61s。
同 alias outer atomic 内顺序进入 Physical V3 与 Consumption 的现有 atomic，临时 probe 写入先可见，
外层失败后归零；同实例重新提交成功。测试后专用库 public base tables=0。
原始输出 `var/evid07-outer-uow-postgres.txt` 与 `var/evid07-outer-uow-cleanup.json`。
这只证明两类 UOW/savepoint 生命周期兼容，不冒充完整 ledger append 或 API 全链验收；当前没有证据要求
为此新增 outer-UOW adapter。实际 ledger/current-reader 锁定仍在接线时逐项验收。

### Receipt V4 组合验收检查点

[本地规范化检查点](../testing/evid07-single-owner-receipt-checkpoint-2026-09-10.json)绑定本片 3 个生产文件、4 个测试文件及 freshness manifest。
Receipt V4 封存完整 policy、policy identity/content hash 与既有 Binding V2/Physical V3 图；同一链不能切换 policy、
tenant、owner 或账户，过期 current head 不回退。旧 V3 staff 拒绝及 literal golden hash 保持通过，旧来源文件对 HEAD diff 为空。
组合 158 passed（本片新增 70、既有契约 88），加上 PostgreSQL UOW 1 passed。两套 codec 拒绝跨版本替换、
修改 nested policy/actor/binding、空 seal、错误类型、额外键和非规范时刻。
3 文件最终增量 mypy 零问题，7 文件格式、3057 文件架构、58 surfaces freshness 和全仓治理通过。
全仓 debt 命令也已 exit 0 / zero errors；它启动早于本片全部文件定型，最后的 scoped mypy 覆盖全部 3 个新增生产文件。
本轮所有 exec test/type handles 均已结束，不需要恢复旧进程。EVID-07 保持 active，没有新部署或生产写入。
下一步是 durable policy/Receipt V4 writer、Subject/Evidence V4 及 typed owner-tenant scope，并在实际认证创建事务完成整链组装；
Domain/codec 通过不替代这个完整退出门。

### Durable policy 与真实 actor 读取接线

应用 Goal 再次读回 active，用户指定 admin/user_id=1 的授权持续有效。EVID-07 仍为唯一 repository focus。
本片把 policy 生命周期规则下沉至 Domain，并新增 PostgreSQL append-only ledger、模型注册及迁移 0056。
生命周期与模型聚合器契约组合 42 passed；真实 PG 对 0056 的 CreateModel 操作完成 apply/unapply/reapply，
1 passed/11.16s，字段和约束与运行时 Model 一致，结束后专用库 public base tables=0。
这不是整个历史迁移依赖图的完整 migrate 验收。`makemigrations account --check --dry-run` 无漂移。

新 `build_current_single_owner_participants_provider` 只组装 standalone current read，不是 authority writer。
现有普通 actor input provider 明确拒绝调用方已持有的同 alias 写事务；后续实际创建事务必须复用
capture-specific provider 的 actor UOW、raw-source locks 与 actor current-head CAS，不能把此读取工厂直接接入写入。
复核定位并整改默认 alias 的模型校验、间接私有 UOW 重入及持久化时刻未纳入 ledger seal 的问题；
最终 PG 仓储与真实 actor 组合回归仍需单独记录，不能从 migration 成功推断通过。

上述待验项随后完成：[durable policy 检查点](../testing/evid07-durable-policy-checkpoint-2026-09-10.json)
SHA-256 `05c55e5d553303553249df0b935cc7495939b3d3bc4acba1380449409d5a92b5`。
PostgreSQL 仓储 10 项与真实 actor 组合 1 项合计 11 passed/177.86s，另有上述 migration 1 passed；
最终专用库 public base tables=0。6 个生产文件增量 mypy 零回退，全仓 debt 命令实际 exit 0/zero errors；
全仓扫描启动早于 worker 文件定型，最终 scoped mypy 覆盖本片全部生产文件。11 文件 Black/isort/Ruff、
3060 文件/7 规则架构、58 surfaces freshness 与 governance v220 全部通过。
原始输出绑定在该本地 artifact，`docs/testing` 仍按用户现有 `.gitignore` 被忽略，没有 force-add。

真实组合测试使用独立本地 Django Session/User/RBAC 来源及合成测试 policy，证明相同真实 staff actor 的
双角色读取和 policy 撤销生效；没有宣称真实授权声明发布、HTTP owner 写入或生产绑定已完成。
尚需 server-owned policy publication、Receipt V4 持久化 writer、Subject/Evidence V4、owner-tenant typed scope，
以及真实认证账户创建事务的锁定来源重读、完整原子写入/回滚/重放验收。EVID-07 和应用 Goal 继续 active。
本片所有测试与类型检查 exec handles 均已结束，没有待恢复旧进程。

### 2026-09-11 Receipt V4 签发用例与持久化检查点

上一 Goal turn 为实际 progress；本轮继续同一 EVID-07 focus，未修改既有 V3 Domain/Application/Repository。
V4 新增 Issue/GetExact/GetCurrent 用例及严格参与者校验；持久化 record envelope 绑定完整 receipt、
真实 issued_by 和 `CurrentAccountActorAuthorityV3`，包含认证 context hash、actor source id/version/hash 与源时刻。
新表通过外键绑定 durable Binding V2、policy 与 actor source，并封存全部 payload、父 FK、前驱和时刻。
旧 first winner 可以作为历史证据回读；重复签发仍须重新校验当前 policy/actor，不能绕过撤销。
签发最终复读使用更新后的 server cutoff，TTL 从原始 issued_at 起算，不因读取耗时延长。

[规范化本地证据](../testing/evid07-authenticated-receipt-writer-checkpoint-2026-09-11.json)
SHA-256 `d82007cdd13a35c2a9fe1794193f199be316b8a27154aba09b43755c3b1b47d3`。
组合 unit 102 passed（本片 Application 17、record codec 26，另有 V4 Domain 和旧 V3 回归），模型聚合器 3 passed。
PostgreSQL 首组 5 passed/368.06s，额外 default-alias 查询哨兵及公开 ORM bypass 拒绝 1 passed/90.67s，
真实双事务 policy/receipt 并发 1 passed/74.89s，共 7 个数据库测试；最后专用库 public base tables=0。
并发测试实际观察 receipt 等待 policy writer 的原始 policy_id advisory key；撤销提交后，receipt 重读拒绝且零行写入。
此锁在任何 parent FOR UPDATE 之前获取，避免与 policy successor 的 FK 等待反向形成死锁。
append 仍以完整 durable head 做 CAS，不能通过忽略“未来 head”接受回溯分叉。

0057 migration 完成实际 PG CreateModel 的 apply/unapply/reapply、约束及 4 个 FK 验证；
`makemigrations account --check --dry-run` 无漂移。这不是整个历史迁移图的全量 migrate 验收。
6 个生产文件最终增量 mypy 零问题，full debt 命令实际 exit 0/zero errors；全仓扫描早于最终文档/格式定型，
最终 scoped check 覆盖全部本片生产文件。10 文件 Black/isort/Ruff、3064 文件/7 规则架构、58 surfaces freshness、
governance v220 均通过。原始输出已嵌入 artifact；当前 `.gitignore` 对 docs/testing 的忽略保持不变。

PG 使用真实本地 User/Profile/Session 和 raw-source publisher、实际 canonical repository append，
但创建 Domain 图是合成测试事实，时钟是显式固定测试时钟；不能据此声称真实账户创建接口或生产 provenance 已完成。
尚需 server-owned policy publication、用于写入的同 alias policy/raw/actor 锁定 composition、Subject/Evidence V4、
owner-tenant authority/typed scope 和实际认证账户创建事务整链验收。没有新增生产写入、部署、owner assignment 或审批记录。
EVID-07 与应用 Goal 保持 active；本轮所有测试和类型检查 handles 已终止，无需恢复旧进程。

### 2026-09-11 锁定签发与 Subject/Evidence V4 Domain

[本地检查点](../testing/evid07-locked-receipt-and-domain-checkpoint-2026-09-11.json)
SHA-256 `f5101377147700ae8279ab0620feb2a403dff31de1ce9e31403b7f39627d7c10`。
新 composition 在同 alias 外层事务中先按 receipt-id、原始 policy-id 获取 try-advisory locks，
再对 15 张证据表按确定顺序取得 EXCLUSIVE NOWAIT，随后执行真实 Issue 用例和来源复读。
锁覆盖六张 raw、actor root/ledger、五张 creation、policy 与 receipt；普通 SELECT 可继续，
并发写入和 SELECT FOR UPDATE 竞争时失败关闭，调用方可重试。仅 SHARE 表锁不能排除父行反向等待，
因此这里不使用 SHARE 作为整个签发事务的稳定性保障。actor capture-specific reader 复用同一个 actor UOW；
GetCurrent 本身不另开该 UOW，旧 Capture writer 和旧 V3 路径保持不变。

真实 PG 接线 4 passed/313.47s，覆盖签发/重放、外层回滚、已提交策略撤销与隔离级别拒绝；
另有真实 actor、Binding V2 父行 SELECT FOR UPDATE 竞争 1 passed/101.37s，
证明拒绝后可重试，并以 default-alias 查询哨兵验证签发和重放只访问选定 alias。
首组旧测试曾错误预期撤销重放抛 Unavailable；实际用例按既有契约抛 Conflict，修正断言后重跑通过。
全部 PG handle 已结束，专用测试库 public base tables=0。创建图和 policy 仍为明确合成测试事实，
身份来源来自真实本地 User/Profile/Session；这些结果不替代实际认证创建入口或生产 provenance。

Luna max 新增纯 Domain Subject/Evidence V4：完整封存 Receipt V4、Policy、Binding V2、Physical V3 及源 seals，
同一真实 staff owner 可以承担不同 claimant/approver 角色，UTC microsecond hash 独立版本化。
产物仍 inactive/evidence_only/must_not_execute，构造 Domain 对象不构成人工审批。
新 Domain 33 项与旧 V3、Receipt V4 Application 合并 67 passed，缺失 alias 的 typed failure 单测另 1 passed。
两个生产文件最终增量 mypy 零问题，full debt 零错误；6 文件 Black/isort/Ruff、3066 文件架构、
governance v220 与 59 surfaces freshness 通过。旧 V3 Domain/Application 对 HEAD diff 为空。

本片未部署或写生产，也未完成 EVID-07 退出门。整表锁暂时串行化证据 writer，尚无吞吐/负载验收。
后续仍需服务端授权声明发布、Subject/Evidence V4 编解码及 durable writer、owner-tenant authority/typed scope，
以及实际认证账户创建的完整原子图。独立 codec worker 正在同一 EVID-07 边界继续，未纳入本检查点验收。
应用 Goal 与 repository focus 保持 active/EVID-07。

### 2026-09-11 Subject/Evidence V4 持久化与审批用例接线

[本地检查点](../testing/evid07-evidence-v4-ledger-checkpoint-2026-09-11.json)
SHA-256 `9e07ed650a6511d3a11836fc0a72181e26913ef6d4b977636a63f899f680b8c5`。
V4 新增严格 Domain/record codec、Register/Approve/GetExact/GetCurrent 用例、Subject/Evidence
append-only 表与 migration 0058，以及同 alias 的锁定 facade。record 封存完整 Evidence 和认证 authority，
仓储核对 canonical payload、父 FK、身份/内容/ledger seals 和源时刻；过期 mapping 仍占用逻辑 root，
不能通过重新注册绕过唯一归属。历史读取保留已成立的事实，当前读取仍重验策略及身份。

组合 unit 136 passed/56.99s，包含新 Application、两类 codec、Domain、旧 V3 和模型结构回归。
真实 PostgreSQL 仓储 4 passed/585.10s，撤销/隔离级别/迁移 3 passed/343.33s，
Register→Approve→replay→current facade 2 passed/241.59s，共 9 项；最终专用库 public base tables=0。
覆盖外层事务回滚、已提交策略撤销、过期 root CAS、篡改检测、公开 ORM 写入拒绝与 default-alias 查询哨兵。
0058 在实际 PG 完成模型操作 apply/unapply/reapply、约束和外键检查；这不是全部历史迁移图验收。
锁定边界使用原始 policy-id try-advisory 和 17 张表的排序 EXCLUSIVE NOWAIT，并要求 READ COMMITTED，
避免旧快照在取得锁后仍读取撤销前状态。整表锁串行化 writer，尚无吞吐/生产负载验收。

8 个生产文件最终增量 mypy 零问题；full debt 零错误，执行早于 facade 最终加入，最终 scoped check 补齐其覆盖。
本片 11 文件及 facade 2 文件的 Black/isort/Ruff 通过；3072 文件/7 规则架构、governance v220、
59 surfaces freshness 均通过，account migration 无漂移。旧 Evidence V3、OwnerTenant V1 和旧 typed scope
对 HEAD diff 为空。原始输出和源文件哈希已嵌入上述 artifact，仍保留用户现有 docs/testing 忽略配置。

测试的创建图与 policy 是显式合成事实，身份使用实际本地 Session/User/Profile/raw publisher。
facade 消费服务端认证上下文，不替代最终 HTTP 认证与人工审批入口；本轮没有生产写入、部署或真实 owner 审批。

后续路线先处理所有权生命周期，再完成 typed scope 与真实创建整链：现有 actor TTL 为 5 分钟，
Receipt/Subject/Evidence 的 current validity 随之收窄；重新认证产生新 source/hash，不能刷新旧证据。
旧 OwnerTenant V1 续期又要求 assignment current，直接照搬会导致同账户失去续期入口。
因此 V2 需区分真实、可撤销的持久所有者决策与每次请求的新鲜认证；首次决策必须绑定当时有效的完整创建/审批事实，
后续 lease 只能由同一稳定 actor/user/tenant/account scope、当前未撤销决策和 fresh auth 派生。
这仍需具体 Domain 与 durable writer 验收；不得把过期 Evidence 标成 current、延长旧 hash 或捏造新审批。
服务端授权声明发布、持久 owner decision/lease、typed scope、实际认证创建原子图和生产退出门仍未完成。
应用 Goal 已再次读回 active；本片是 progress，EVID-07 仍为唯一 focus，未晋级单元。

### OwnerTenant V2 生命周期实施边界

后续 V2 使用独立显式 owner decision：首次签发在 V4 Evidence 仍 current 的窗口内，
双读完整证据、同一 policy 与 fresh admin；decision 的有效期取显式服务端期限和 policy 上限，
认证有效期只约束当次审批，不充当长期所有权期限。Domain 构造不能代替已认证审批操作。
旧 Evidence current/过期规则、root occupation、V1/V3 hashes 继续保持原样。

短期读权限复用 Research `EvidenceScopeSourceV1`，不再新增 lease ledger。
新 V2 integration 每次读取都须核对持久 decision、撤销状态、当前 policy、fresh 同 owner actor/user，
并重新观察真实账户行；单独持有旧 scope hash 不包含 decision/auth 来源，不能作为授权捷径。
live row 必须与历史 Binding 的 row_pk、row_user_id、account type 和 created_at 精确匹配；
updated_at 可以因正常账户活动前进，但不得覆盖历史创建事实，也不能将重新使用的主键视为旧账户。
实时观察只证明账户当前存在及归属状态，不建立创建 provenance 或 owner decision。

新 `CurrentAccountOwnershipReader` 在调用方同 alias 的 READ COMMITTED 事务内以 NOWAIT 锁住实际账户行，
返回独立的 row_created_at、row_updated_at、observed_at 及真实 nullable user/is_active；
缺行返回 None，非法类型、晚于读取时刻的源时间、锁竞争、非 PG 或未开启事务均失败关闭。
后续整链必须将此端口纳入相同事务与最终复读，不允许把一次返回对象跨请求缓存成长期权力。

decision root/显式撤销先实现，durable writer 和短期 scope 接线随后完成；
decision 到期或撤销后的重新授权仍需真实 owner action、current policy 和当前物理事实，
不能照搬 V1 的“过期 assignment 再审批”路径，也不能因本片尚未实现 successor 就宣称完整续期已交付。

上述 primitive 已完成[本地检查点](../testing/evid07-owner-v2-lifecycle-primitives-checkpoint-2026-09-11.json)，
SHA-256 `083ed9c416af611bfd564aab669b201749076bb1fdac7379756139e7b7b4e792`。
V2 Domain 14 passed/55.71s，实际行覆盖 233/238=97.90%，含分支的报告覆盖率为 97.0%，两者不混称。
组合旧 OwnerTenant V1、旧 scope V1、Evidence V4 与 live DTO 共 66 passed/26.09s。
live ownership 实际 PostgreSQL 2 passed/72.64s，验证 ownerless/inactive/missing 行、源时刻不替换、
默认 alias 哨兵、READ COMMITTED、真实竞争事务 NOWAIT 拒绝与重试；结束后专用库 public base tables=0。
最终 4 个生产文件增量 mypy 零问题；full debt 零错误，早于 Domain 最终定型，最终 scoped check 补齐覆盖。
7 文件 Black/isort/Ruff、3076 文件架构、governance v220、61 surfaces freshness、registry v83 零违规。
旧 V1/V3 及 scope V1 对 HEAD diff 为空，没有生产写入或部署。

当前 Domain root/撤销与 live row port 已定型；durable decision 与撤销 writer、显式重新授权、
V2 scope integration、真实创建及生产退出门仍未完成。严格 V2 codec worker 已开始同一 EVID-07 后续切片，
未纳入本检查点。Goal 为 active，本轮属于 progress；无需恢复旧测试进程。

### 2026-09-11 OwnerTenant V2 Application 与严格存储编码检查点

已形成[本地检查点](../testing/evid07-owner-v2-application-checkpoint-2026-09-11.json)，
SHA-256 `5a118e5c618b4ada116e2cec7f24ebb2057eb1068354bd6c4ee4950f74079ca4`。
Application 已覆盖首次签发、历史读取、当前请求重校验和显式撤销/重放；长期 decision 与当次认证期限分离。
旧 assignment 到期后，同一真实 owner 的新认证仅能重新读取既有未撤销 decision，不能形成新的首次审批。
当前读取核对真实账户归属、账户类型、创建时刻与更新时刻，并服从更短的 principal/participants 有效窗口。
签发在第二次输入读取后再次确认 V4 current；失效或替换拒绝落库。来源锁必须在同 alias 外层事务结束前保持，
最终复读不替代来源锁。独立 Luna 只读复核确认修补；新测试模拟第三次读取失效且 root 零写入。

Domain 和 record codec 均使用封闭字段集合、精确类型、UTC 微秒时间、完整嵌套 provenance 和认证来源校验。
最终组合回归 81 passed/222.81s；实际跨 App 账户读取适配器 PostgreSQL 1 passed/55.76s，专用库清理后 public base tables=0。
5 个生产文件最终增量 mypy 零问题；9 文件 Black/isort/Ruff 与 61 surfaces freshness 通过。
本片 full debt 零错误、3081 文件架构零违规、governance v220 零违规；这些广域检查早于最终复读修补，
最终修补由组合回归和 scoped mypy/格式/契约检查覆盖。旧 V1/V3/scope V1 对 HEAD diff 为空，V2 Domain 与前一检查点哈希一致。

本片 Application 使用内存事务仓储测试；真实 PG 仅验证实时账户适配器，不能作为 owner decision 持久化验收。
下一片实现 decision/revocation 模型、0059 迁移、封闭父图仓储和同事务认证 composition，随后验证显式重新授权、
Research scope V2 与真实认证创建整链。没有生产写入、部署或 owner 审批；EVID-07 尚未通过完整退出门。
应用 Goal 再次读回 active，无需恢复工具；本片为 progress，注册表 focus 与单元状态保持不变。

后续 durable ledger 切片已进入实现：Luna max 负责独立 root/revocation 模型、仓储和 0059 迁移，
主代理负责真实 PostgreSQL 验证。两账本模型已写入工作树；主代理已补 5 项仓储场景和 1 项迁移往返用例，
覆盖永久占位、到期撤销、历史 cutoff、父链/载荷/FK 篡改、外层回滚、默认 alias 哨兵与两连接竞争。
独立只读复核未发现测试设计缺陷，测试文件格式/Ruff 与语法检查通过；专用库 public base tables=0。
这些新增 PostgreSQL 用例尚未执行，仓储/迁移仍在实现，不能视为新的已验证检查点或单元退出证据。

下一轮已启动上述 6 项 PostgreSQL 首轮（原始输出 `var/evid07-owner-v2-ledger-postgres.txt`）；
运行期间进程与数据库事务均已确认存活，尚未取得通过结果，不因观察超时重启。
主代理同步补同 alias 的 OwnerTenant V2 facade，先取得完整来源锁再进入 actor UOW 与 Application；
新增 2 项实际 Session/publisher/physical 读取接线测试，以及 1 项其他真实管理员不得撤销原 owner 决策的测试。
后者在 UOW 内捕获异常、正常提交外层事务后验证零撤销行，要求 root/revocation 绑定校验发生在 INSERT 前。
独立审查确认嵌套 actor ContextVar 恢复和锁序；发现的未知 alias 与 actor source 异常映射已在 facade 修补，
仓储同类映射仍在由 Luna 完成。新增接线及这 3 项 PG 用例尚未执行；当前无新增验收声明或生产动作。

上述首轮账本/迁移 PostgreSQL 已完成：6 passed/1773.57s（约 29 分钟），原进程正常退出。
Luna 随后已完成并冻结 selector、撤销 INSERT 前绑定校验及 actor-source 异常映射；
主代理已串行启动 2 项实际认证接线和 1 项其他真实管理员撤销拒绝测试，输出为
`var/evid07-owner-v2-composition-postgres.txt`，尚未取得结果。
组合回归为 81 项生命周期/编码通过；模型结构清单漏登记 V2 导致的 1 项失败已补清单，3 项结构复测全部通过，
去重合计 84 项，不将初次已通过的 2 项结构重复计数。最终 5 个生产文件增量 mypy、全量 mypy debt、
9 文件格式、3084 文件/7 规则架构、61 surfaces freshness、governance v220、account migration drift 均零问题。
账本首轮早于最后的绑定/异常细化，后续 3 项负责验证固定实现及新增拒绝路径；最终检查点尚未生成，EVID-07 保持 active。

### 2026-09-11 V2 Research 接线边界复核（实现前）

账本切片最终 3 项 PostgreSQL 已完成：3 passed/1344.31s；专用库 public base tables=0。
已形成[持久账本检查点](../testing/evid07-owner-v2-ledger-checkpoint-2026-09-11.json)，
SHA-256 `c007785690ff06def95f8a6a56365c3c2489a29593861a9948771089d142b8e3`。
合计 9 项 PG、84 项去重 unit；先前最终静态检查及分轮验证顺序随原始日志封存。
实际 Session/source、同 alias live physical、其他真实管理员撤销拒绝已验证；
创建来源与 policy 仍是明确标记的本地 fixture，不能作为生产创建或人工审批证据。
本检查点解除本片源码冻结，后续接线另行验证；EVID-07 完整退出门仍未通过。

现有 `EvidenceScopeProvider.get_current_scope` 返回后，`EvidenceReadFacade` 才调用实际仓储；
仅替换 provider 不能让 Owner V2 来源锁覆盖 Evidence 读取，存在检查与读取之间的撤销竞态。
下一片需要 Account 公开的泛型 callback 事务入口，由 Core integration 在锁内完成实际 Research 查询；
Account 不引入 Research 依赖，两个仓储必须使用相同数据库 alias。无当前授权时不得触碰 Evidence 仓储。
结果须在锁内完整物化，不能返回 QuerySet、迭代器或供调用方稍后读取的 grant。
来源锁不能阻止墙钟到期；实际查询后、返回结果前仍须验证当前授权有效，覆盖查询跨越有效期的拒绝路径。

短期 scope 可以是当次请求派生的纯 DTO，不写入 V1 scope ledger，避免旧 V1 provider 仅凭持久 selector
绕过 V2 当前校验。绑定必须封存准确 decision、当前认证来源和服务端选择的完整 ArtifactRef；
当前观测时间与期限来自 V2 current，不能复用长期 decision 的历史 recorded_at 或扩大有效窗口。

授权时钟与证据查询截止时间必须分离：当前授权下读取历史证据不代表在历史时刻获得授权。
现有 EvidenceReadFacade 将同一个 as_of 同时传给授权与仓储，不能直接复用这一时钟耦合。
OperatorSpec/TrackRecord 的 artifact owner 固定为 research；Envelope 使用 output_owner，
因此统一要求所有 artifact owner 为 research 的建议尚不能采用，需保留完整 exact artifact 约束。
这些是源码复核结论与后续实现要求，尚无 V2 Research 接线通过声明，未改变单元退出状态。

后续 Account `with_current(command, operation)` 及公开 unit_of_work_key 已实现：来源锁和 actor UOW
覆盖同步 callback 与最终 current 复读；无授权不调用 callback，查询期间到期、认证替换、
物理字段变化、观测时钟倒退或有效窗口扩大均丢弃结果。Core 仍须负责具体 Evidence DTO 的物化与
更短 scope TTL 的返回前检查；泛型内部接口不向外签发可复用 grant。
首轮缺接口测试明确失败，最终 7 项 unit 通过/60.73s；1 个生产文件增量 mypy 零问题，
61 surfaces freshness 与 3 文件格式检查通过，全量 mypy debt 零错误。
实际 PostgreSQL 双连接 callback 来源锁测试已串行启动，原始输出为
`var/evid07-owner-v2-locked-read-postgres.txt`，尚无通过声明。
Luna 正在单一写入通道实现 Core V2 bridge、必要的 Research composition port 与新单测，
Account/PG 测试文件由主代理维护；该后续切片尚未形成完整检查点。

主代理又补实际跨 App PG 用例
`tests/component/research/test_owner_tenant_evidence_scope_v2_postgres.py`：实际 Session/current owner
经同 alias 读取真实 Research 仓储中、早于 owner decision 的历史证据；检查 SQL 发生在锁事务内，
默认 alias 不得访问，物理账户 user_id 清空后 Evidence 查询次数不再增加。
新用例格式检查通过，待 Core bridge 完成后串行运行，不能计作已通过测试。
复核实际 Envelope 仓储确认 expected_content_hash 是 envelope 自身哈希；output_artifact 的原始内容哈希
与之语义不同。V2 返回校验须比较 output 的四个身份字段加 envelope.content_hash，不能直接比较两个 ArtifactRef。

Account callback 独立只读审查未发现确定性生产缺陷；泛型入口仍依赖受信任 Core 物化返回值。
审查指出首版双连接 PG 用例捕获任意 DatabaseError 过宽，需要在原进程结束后收紧为 SQLSTATE 55P03
并复测，之后才封存最终锁证据。保留短 lock_timeout 以限制表级锁等待，不能仅依靠行级 NOWAIT。

首轮 callback 双连接 PG 正常结束：1 passed/675.52s，清理后 public base tables=0。
主代理随即将异常断言收紧为驱动 SQLSTATE `55P03`，启动同一用例最终复测，原始输出为
`var/evid07-owner-v2-locked-read-postgres-final.txt`；首轮通过不替代这一更精确的待验证结果。
Core 接线首稿已审查，Luna 正修补 current authority selector 一致性、每次时钟采样边界、
稳定脱敏异常映射及 request-local 来源绑定；Research 整合 PG 仍等待实现完成。

最终锁复测已完成：1 passed/665.17s，断言驱动 SQLSTATE 55P03 后才认可竞争锁拒绝，
callback 返回后另一连接重试成功；专用库 public base tables=0。
Research 公开 `make_evidence_read_repository` 已加入，主代理整合 PG 测试改由该入口构造同 alias 读取端口，
另补错误哈希和未来 evidence cutoff 零查询场景，格式检查通过；该整合用例尚未执行。
Core 时钟采样、异常与来源绑定修补仍在最终验证，未将本轮局部通过记为 EVID-07 完整退出。

### 2026-09-11 真实创建入口只读核对（后续接线依据）

实际 API 创建链是 `AccountListAPIView.post` → `CreateSimulatedAccountUseCase.execute` →
`DjangoSimulatedAccountRepository.save`。Mapper 本身未映射 user，但 save 会查询 User 并赋回，
因此不能把 Mapper 的局部缺项描述为默认创建路径实际丢失 user_id。
API 继承 core/settings/base.py 的 IsAuthenticated 默认权限，不能据 helper 未显式检查该属性就判定匿名可创建；
后续 Application 入口仍需独立验证真实认证主体，不能依赖 HTTP 层作为唯一校验。

已确认的缺口是仓储 User 查询、查重和写入隐式使用 default；创建用例没有回传数据库生成的完整物理时钟；
`apps/simulated_trading/infrastructure/simulated_account_evidence_pipeline.py` 明确为 Unwired。
后续有界接线须在同 alias 外层事务内完成 allocation、新物理行、raw/source-v2/Physical-v2、
allocated observation V3 和 Binding V2，保存真实新增行事实及稳定幂等映射；任何阶段失败整链回滚。
页面创建入口也需核对覆盖范围，不能让另一路新建绕过约定的 provenance。
禁止从既有账户名称或 created_at 猜测创建关联并回填；创建 POST 不自动生成代表显式审批的 Receipt V4。
服务端 recorder、actor 映射、指纹/幂等规则及 TTL 应沿用并核对现有配置/契约后确定，不能以测试 fixture 代替生产事实。
该只读分析尚未实施创建链修改，也未进行生产创建或审批。

### 2026-09-11 Research V2 接线组合验收（进行中）

Luna 交付 19 项新单测通过/112.31s，两个生产文件增量 mypy 通过；主代理独立时钟回退用例通过/7.60s。
实际 Account→Research PG 已启动，使用公开 Research composition 读取历史证据，尚未取得结果。
最终 3 个生产文件增量 mypy、full debt、3085 文件架构、governance、61 surfaces freshness 与 8 文件格式检查通过。

主代理新旧组合回归暴露 1 failed、71 passed、5 errors（226.76s）：
生产 Evidence composition guard 拒绝 Core 直接导入内部 evidence_reads 协议，应改用公开 EvidenceReadPort，
不能扩大门禁白名单。其余 5 项是默认 pytest 临时目录 WinError 5，后续以独立 workspace basetemp 复测，
不修改用户系统临时目录权限。当前 PG 保持原进程；结束后修补导入并验证最终版本。
已有架构/类型检查通过不能替代这一更具体的门禁，当前尚不生成接线通过检查点。
独立 workspace basetemp 环境复测已完成：5 passed、1 deselected/0.62s；五项临时目录错误已解除，
被排除的一项正是仍待导入修补的生产扫描，不能将这次环境复测称为全部门禁通过。

首轮实际 Account→Research PostgreSQL 集成已完成：1 passed/745.98s，专用库清理后 public base tables=0。
随后 Core 改用 Research 公开 EvidenceReadPort，并以类型别名保留既有端口名；没有扩大扫描白名单。
该导入修补的 Black/isort/Ruff 已通过。最终新单测与 composition guard、旧 V1 回归、增量 mypy、
full debt ceiling 及修补后实际 PG 正在复测，分别保留 `var/evid07-scope-v2-*-final.txt` 原始输出。
首轮 PG 结果对应导入修补之前的版本；未取得最终结果前不封存完整通过检查点。

修补后最终单测已完成：新 Account callback/Core V2/独立时钟回退及完整 composition guard
33 passed/213.31s；不重叠的旧 Core V1 与 Research scope/provider 回归 44 passed/2.14s，合计 77 项。
3 个生产文件增量 mypy 为 0 regressions，8 文件 Black/isort/Ruff 通过；full debt、最终架构及 PG 仍待结果。
Luna 同时补两个 SimulatedTrading public provider builder 的显式数据库 alias 传递前置；
此项不改变当前 Scope 三个生产文件，亦不表示真实创建或审批链已接通。

最终 full mypy debt ceiling 已通过（0 errors / 0 files），架构 3085 files / 0 violations、
61 surfaces freshness 与 governance 复测也全部通过。修补后的 Research PG 仍在原进程运行，
当前未生成最终接线检查点；最终证据脚本已改为要求修补后的 PG 和两个不重叠单测日志。

### 2026-09-11 真实创建接线的实施边界

只读核对确认可直接复用 allocation、raw/source-v2/Physical-v2 pipeline、allocated Physical-v3 和
Binding-v2 Application；主要新增面是 typed 实际行 writer 及跨模块 composition。
外层使用同一 alias 的事务，各阶段自行进入各自 private UOW/savepoint；不得提前进入同一 repository
的 private UOW 后再调用其 Application。失败必须连同新增账户、allocation、各证据及 consumption claim 回滚。

实际行 writer 只接受新账户（无既有主键），使用显式 alias 查询认证用户并插入，保存后刷新数据库事实，
按真实 pk/user_id/account_type/is_active/created_at/updated_at 与服务端 observed_at 构造 mutation。
不得用 start_date 替代物理时钟，不得通过名称或历史时间反推既有账户的创建关联。
请求标识与规范化参数 fingerprint 应分别定义：同一标识且同一内容才可重放，内容变更须冲突；
不能仅按 payload 永久合并不同的合法创建请求。正式 TTL/recorder 配置接入仍待 config_center 模式核对。
创建链仅生成身份与来源证据，不自动生成 Receipt、owner approval 或执行授权；HTTP 切换需在真实同库
创建、精确重放、每阶段回滚和默认 alias 零查询集成通过后单独验证用户主任务。

两个 public provider builder 的 alias 修补已由 Luna 冻结交付，主代理完成 diff 与 provider/repository
传递路径审查。Luna 定向 wiring 单测 18 passed/0.49s，两生产文件增量 mypy 0 regressions、
full debt 0 errors、Black/isort/Ruff 通过；这些单测使用 repository spy，不替代真实跨库集成。
下一写入切片为 typed new-only actual-row writer：要求 caller-owned atomic，同 alias 新增与刷新物理行，
局部 savepoint 保证调用方捕获错误后仍不能提交半行。暂不切换 HTTP 或发布审批证据。

### 2026-09-11 当前所有者到历史 Research 读取接线检查点

最终导入修补后的实际 PG 已完成：1 passed/1009.57s，专用库 public base tables=0。
与严格 SQLSTATE 55P03 的 Account callback PG 1 项合计两个不同范围用例；不重复计数首轮/重跑。
最终新旧单测合计 77 项，三生产文件增量 mypy、full debt、8 文件格式、架构、freshness 和治理检查通过。
证据已封存于 `docs/testing/evid07-owner-v2-research-scope-checkpoint-2026-09-11.json`，
SHA-256 `cfbac0050c2c4aa3fbe75a8b213129272c75b4efe9ef75d2b44db473013e36f2`。

该检查点验证锁内物化读取、当前授权与历史 PIT 分离、精确 artifact/hash、时钟失效拒绝，
以及真实 Session/物理所有权消失后零 Evidence 查询。创建 provenance、policy、历史证据发布时间仍为
明确的本地合成 fixture；固定时钟测试不证明真实 HTTP 延迟或生产吞吐。没有部署、生产创建或审批。
EVID-07 保持 active/exit_gate=false；接续实际创建 writer、完整同库幂等链、真实认证 HTTP 与显式审批/重新授权。

实际 row writer 的主代理 PG 用例已编写并通过格式检查，尚未执行：
`tests/component/account/test_canonical_account_creation_row_postgres.py` 使用实际 User/账户模型，
检查默认 alias 零查询、刷新后的数据库生成日期与物理时间、外层回滚，以及 INSERT 后观测时钟失效时
局部 savepoint 回滚（调用方捕获错误并提交外层仍无残留）。测试仅覆盖写入端口，未冒充整条 provenance 链。

配置只读核对确认可复用 Runtime Config definition 注册、typed public reader 和带 actor/reason 的
profile patch 激活入口。创建链专用 TTL/recorder 配置尚未存在；应注册并显式配置，缺失时拒绝，
不得静默硬编码业务默认值。现有 Config Center 仓储隐式 default，非 default 创建事务应注入预先解析
校验的 typed settings，不能在事务内跨库读取。namespace/schema/permission 等固定 Domain 契约不配置化。
UUID 生成器属于技术实现；幂等 allocation identity 按真实 actor/user/request key 派生，fingerprint
封存 key、payload schema 和规范化行为字段。同 key 内容变更拒绝，不同 key 不绕过同用户重名校验。

实际 new-only row writer PG 已完成：2 passed/67.37s（`var/evid07-creation-row-postgres.txt`），
两生产文件及测试源码 SHA 与启动前一致，专用库清理后 public base tables=0。
覆盖真实生成字段、default 零查询、inactive/missing User 拒绝、外层回滚，以及 INSERT 后时钟回退
的局部回滚；捕获异常后外层仍可正常提交且无残留。当前只读复核和 unit/静态收尾仍在进行，
尚不封存此写入端口完整检查点，更不将其视为 allocation→Binding→审批整链完成。

主代理四生产文件增量 mypy 暴露一个新增 arg-type：数值 exact-type guard 后 `float(value)`
仍被推断为 object；已交 Luna 显式收窄，禁止抬高债务基线。当前架构 3087 files / 0 violations、
治理 0 violations 通过，但不能据此宣告类型门禁通过。只读复核确认 inactive/clock 修补已存在，
旧版本审查中的两项结论已撤回；INSERT 异常映射的 mock 单测继续补齐。
后续幂等整链须明确请求级串行化或等效 first-winner 机制：既有 maintenance writer lock 是 shared，
不能单独作为重复创建互斥证明；需要并发重放测试而不只是顺序重放。

### 2026-09-11 实际新账户写入端口检查点

最终四文件增量 mypy 0 regressions、full debt 0 errors/0 files，组合单测 44 passed/0.74s
（18 alias wiring + 26 row writer，去重计数）、实际 PG 2 passed/67.37s，以及七文件格式、
架构和治理检查通过。检查点 `docs/testing/evid07-canonical-creation-row-checkpoint-2026-09-11.json`，
SHA-256 `04864e0ccf04ba413b671123ad3c33eb58ae8928356a9b4f4bf650d16126b65e`。
PG 后仅有格式和 guard 后显式 typing.cast 的类型收窄；运行时数值不变，最终 unit/类型门禁验证最终源码。
原始 mypy/full debt 的同一 arg-type 失败由最终结果取代，未修改债务基线。

此片证明真实物理写入和回滚，不证明完整认证会话、allocation→Binding 并发幂等或审批。
下一片采用单个完整配置包读取 typed creation settings，复用版本化 Config Center 激活入口，
再组合现有 Account/SimulatedTrading 阶段；EVID-07 和应用 Goal 继续 active，不切换生产/HTTP。

主代理进一步核对永久重放路径：Physical V2/V3 的 `GetExact` 最终调用包含 TTL 的 `is_knowable_at`，
只能用于首次捕获/绑定所需的有效来源读取；Binding V2 的精确读取才只按 recorded_at 判断永久可知。
已完成请求应从受服务端 requester/key/fingerprint 限定的 Binding winner/claim 闭图恢复映射，
再做 exact 验证；不能因旧 Physical TTL 过期走新建分支。重试方最初可能不知道 content_hash，
需安全的服务端 winner 发现入口，而非要求客户端猜 hash 或按名称找行。
已有 allocation 却缺完整 Binding 的遗留/不完整状态须明确处理，不能自动回填或新建掩盖；
正常新链任一失败应由外层事务一起回滚，不会以半完成 allocation 作为成功重放依据。

单快照配置初稿已加入完整 typed JSON 包、一次读取 bridge 和显式参数激活命令；未执行数据库激活。
主代理独立真实 Django CommandParser 测试 9 passed/0.49s，覆盖八项必填参数与 parse 后类型/字段
传递到一次激活调用，激活仍使用替身。Luna 的 decoder/bridge/命令单测与静态检查尚待完成。
主代理复现 `timedelta(seconds=10**12)` 可构造但与实际 UTC datetime 相加溢出，因此不能只校验
duration 自身范围；需按实际 server cutoff 验证 deadline，并在创建消费边界拒绝不可用有效期。

配置消费边界已加入 `deadline_at(cutoff)`：拒绝非精确 aware datetime，并将日期相加溢出
转换为配置错误；Core 单次读取后和激活命令写入前均按实际 UTC 时钟验证。激活数据库异常
输出稳定 CommandError 并抑制底层异常链。最终定向回归和类型检查仍由 Luna 执行，尚不宣告通过。
主代理另准备 `tests/component/account/creation_chain_postgres_fixture.py`：复用受 loopback/专用库
限制的 ownership fixture，按 FK 顺序建立八张空创建账本表（含闭图读取所需 V1 Binding），
没有合成创建、策略或审批记录。该 fixture 的 Black/isort/Ruff 已通过，实际整链 PG 尚待实现执行。

配置最终定向单测 49 passed/0.68s；首次四文件增量 mypy 检出 CLI 的五处
`options.get()` 到 typed DTO 的 `Any | None` 参数错误，正在改为先经过完整 payload decoder
再使用 typed settings，未抬高基线。此时配置检查点仍未通过全部门禁。
主代理已新增 `apps/simulated_trading/creation_composition.py`，公开构造实际 row writer、raw
writer 和 source-v2 capture，显式传递同一个 alias 与已解析的 settings，构造前验证 deadline。
该公开入口新增 10 项单测通过（0.50s），Black/isort/Ruff 通过，单文件增量 mypy
已完成且 0 regressions（`var/evid07-creation-composition-mypy.txt`）。
只读复核确认八张空 ledger 表集合与 FK 建表顺序正确；独立加载该 fixture 时须同时加载
`test_current_account_ownership_postgres` plugin。新入口和 fixture 尚未完成实际整链 PG 验证，
仍须接 Account allocation/physical/V3/Binding、请求互斥与永久重放，再接认证 HTTP。

CLI 已改为 `dict[str, object]` 完整 payload 先经 decoder，再消费 typed settings；修复后的
单测 49 passed/0.71s，旧增量/全量检查均报告同一五处 arg-type，修复后的最终类型检查待确认。
SimulatedTrading 公开入口只读审查未发现阻断性缺陷；当前架构检查 3091 files / 0 violations。
主代理新增并启动 `tests/component/account/test_actual_creation_chain_postgres.py`，使用真实
Application 依次写 allocation、实际账户行、raw、source、Physical V2、allocated V3、Binding/claim，
测试外层回滚清空全链后重新提交。测试输出在 `var/evid07-actual-creation-chain-postgres.txt`，
此时仍在执行，不能计作通过。这里 requester/fingerprint 是显式本地测试输入，尚未连接实际认证
HTTP，也没有声称并发幂等或永久重放已验证；没有生产写入、配置激活或实际审批。

修复后的四配置生产文件增量 mypy 已通过：`var/evid07-creation-settings-mypy-final2.txt`
显示 0 issues / 0 regressions，原五处 CLI arg-type 已消除；与公开组合入口的单文件结果合计
五个生产文件增量通过。全量 debt 最终结果仍待确认。PG 原进程仍在运行，专用库活动检查
显示 active 且 blocking PID 列表为空；继续等待原进程，不因安静输出重启测试。

### 2026-09-11 创建配置与实际创建链检查点

最终组合单测 59 passed/0.92s，实际 PG 1 passed/149.70s，测试库清理后 0 张 public base table。
五个生产文件增量 mypy、修复后的 full debt 0 errors/0 files、十文件格式、架构 3091/0 和
注册表检查通过。证据封存为 `docs/testing/evid07-creation-settings-and-chain-checkpoint-2026-09-11.json`，
SHA-256 `105a11c08a7f7cf91cea71e7f95aa409cd144c5fcf54860003e0acb98f3daada`。

已验证完整单快照配置、实际账户写入到 Binding/claim 的同库 Application 链、外层回滚与重建提交。
PG requester/fingerprint 仍是明确的本地测试输入，Account 组合尚用测试适配器；不代表认证 HTTP、
并发请求去重、永久请求重放、审批或生产退出门通过。fixture 提前导入产生一项 assert-rewrite warning，
该 fixture 没有断言，测试模块断言正常执行；保留原始日志。没有修改债务基线或生产配置。

后续 Luna 单写者负责 Account 公开组合入口及 Application 永久 winner 发现：核对服务端 requester、
allocation identity/version、fingerprint、账户类型与 Binding selector，已有不完整 allocation 应拒绝；
永久重放不重新依赖已过 TTL 的 Physical V2/V3。主代理负责将实际 PG 切换到公开入口，并继续请求互斥、
外层事务失败注入与真实认证 HTTP 接线。EVID-07/Goal 保持 active，其他生产退出门未晋级。

主代理已增加 `canonical_account_creation_request.py`：显式接收已解析行为字段，不新增业务默认值；
identity 仅由 actor/user/request key 派生，fingerprint 另封存版本和所有行为字段。相同 key 改内容
保留 allocation/Binding identity 并改变 fingerprint，不同 key/主体相互隔离；有限数值归一化，
服务器日期和数据库主键不进入请求身份。31 项定向单测通过（0.67s），格式通过，单文件增量
mypy 正在执行（`var/evid07-creation-request-mypy.txt`）。这些请求值仍须由真实认证入口构造；
DTO 不是认证证据，当前未切换 HTTP，也尚未接入请求互斥和已完成请求的永久恢复。

请求 DTO 单文件增量 mypy 已完成，0 regressions。主代理继续增加公开
`account_creation_transaction(using, user_id)` 边界：在 PostgreSQL READ COMMITTED 的外层事务内
先锁实际 active User 行，让同用户的创建/重放串行，并覆盖不同 key 的同名检查竞争；不同用户
不共用全局互斥。DatabaseError 退出事务后映射为已有创建不可用异常，任意 body 异常均回滚。
三个实际 PG 用例已启动，验证严格 SQLSTATE 55P03 竞争、不同用户并行、释放后重入、实际行失败
回滚/重试，以及缺失、inactive 和错误隔离级别拒绝。日志 `var/evid07-creation-transaction-postgres.txt`
和两文件增量 `var/evid07-creation-transaction-mypy.txt` 均尚待结果；不能视为最终并发幂等已通过。

用户事务边界实际 PG 已通过 3 项（155.41s），包含严格 SQLSTATE 55P03，同用户互斥/不同用户
独立、释放后重入、实际写入失败回滚与重试、缺失/inactive/错误隔离级别拒绝；两生产文件
增量 mypy 0 regressions，专用库清理 0 表。仍须在完整创建重放流程中证明并发 first-winner。
主代理增加 owner-scoped creation reader，并扩展公开 `SimulatedAccountCreationStages.account_reader`：
`name_exists` 保留 inactive 账户重名规则，`read_owned` 锁定当前 active 且 owner/type 精确匹配的
物理行；异主/缺失/inactive 返回 None，不能回退到历史创建行。三生产文件增量检查与实际 PG
正在执行（`var/evid07-creation-reader-mypy.txt` / `var/evid07-creation-reader-postgres.txt`）。
这次对 `creation_composition.py` 的扩展发生在上一检查点之后，上一 artifact 的源码 hash 仅证明
当时的版本；当前扩展待新验证封存。尚未变更 HTTP 或生产数据。

当前 owner reader 实际 PG 已通过 1 项（50.72s），三生产文件增量 mypy 0 regressions，专用库
清理后 0 表；验证了当前 owner/type/active 精确匹配、真实所有权转移后的旧用户拒绝，以及
inactive 名称仍占用。请求 DTO 与扩展后组合入口的联合单测 41 passed/1.06s（31 新请求 + 10
既有组合用例，不另重复计入历史总数）。本批全量 mypy debt 已启动，日志为
`var/evid07-creation-request-transaction-reader-debt.txt`，尚待完成。Account 公开组合及永久 winner
检查仍由 Luna 实施，生产编排、完整并发重放与认证 HTTP 尚未完成。

本批 Root 请求/事务/reader 全量 debt 已完成，0 errors/0 files；该检查先于后续 Core 与 Luna
Account 新实现，不替代它们的最终全量门禁。Core 编排 `core/integration/canonical_account_creation.py`
已写入：在同一用户锁事务内先查永久 Binding，匹配当前 owner/type/active 后恢复；全无历史时
先查同名，再执行 allocation→真实行→raw/source/Physical→root→Binding。两项实际 PG 用例已准备，
覆盖成功/重放、内容与名称冲突、测试时钟推进超过 Physical TTL 后的永久恢复、inactive 拒绝及
late Binding 注入失败后的全图回滚/同 key 重试；格式通过，尚未运行实际 PG，等 Account 入口定稿。

HTTP 只读核对确认 `/api/account/accounts/` 与 `/api/simulated-trading/accounts/` 最终指向同一个
AccountListAPIView；`X-Request-ID` 仅是 trace，不能充当新幂等键。接线需要独立 Idempotency-Key，
认证 user/actor 不得来自 body。`fee_config_id` 当前完全未消费，须拒绝无效输入或实际实现后才接受；
金额 Serializer 18 位与数据库 15 位不一致，必须对齐真实存储边界。成功实际 201，OpenAPI 却写200，
创建响应 created_at 为 null 而 schema 未声明可空，均需同步契约。Classic 创建、provisioning signal、
readiness 与 legacy migration 仍有其他写入口，不能视为已具有真实认证创建 provenance，不能补造历史。

Account 初稿已按审查补成 core 异常体系、精确 Repository Protocol 和 winner/claim recording-time
不晚于 cutoff 的校验。主代理统一格式后冻结本批源码，记录于
`var/evid07-creation-orchestration-source-before.json`，已启动两项实际 Core 编排 PG；Luna 期间只补
unit，不修改冻结生产文件。Core 单文件增量 mypy 已显示 0 regressions，全量 debt 与 PG 待完成。
另新增 `test_canonical_creation_concurrency_postgres.py`，用两个线程/数据库连接执行相同请求，
先观察 `pg_blocking_pids` 确认第二请求真实等待第一用户事务，再验证一份提交图与相同账户/Binding。
并发用例格式检查通过，尚未执行；继续保持一个 PG 通道，等当前两项完成后才串行运行。

当前完整全量 mypy 检出 Account facade 两处新增 attr-defined：`ConnectionDoesNotExist` 应从
`django.utils.connection` 导入，`CanonicalAccountCreationServiceRecorder` 应从其 Domain 定义模块
导入（Application 未显式导出）。已定位具体修补，等原 PG 进程结束再解除源码冻结，避免混淆
实际被测版本；不抬高债务基线，也不将此前 Root 边界批次的通过结果当成本批完整通过。

Core 实际整链 PG 已通过 2 项（298.46s）：创建/顺序重放、内容冲突、不同 key 同名拒绝、测试
时钟推进超过源 TTL 后永久恢复、inactive 拒绝，以及 late Binding 失败全图回滚/同 key 重试。
10 个被测源码 hash 与启动前一致，专用库清理 0 表。随后仅修正前述两处 import 来源，格式通过。
已另存修复后的 `var/evid07-creation-concurrency-source-before.json`，启动一个真实双连接并发用例，
最终 full debt 与架构检查并行；尚待结果。Luna 初版 18 单测通过，仍在补显式过期与单独 actor/user
替换断言，不能把初版数量当作最终联合结果。生产/HTTP 未启用，本批尚未封存最终检查点。

恢复执行核验：应用 Goal 工具读回为 active，无需再次设置或绕过 blocked。当前并发 PG 原进程
已结束并返回 0：1 passed（279.07s），确认实际双连接等待后只产生一份账户/Binding 提交图。
11 个冻结源码 hash 全部一致；专用测试库清理后 public_base_tables=0。最终全量 mypy debt
通过（0 errors / 0 files）；架构日志扫描 3099 文件，7 条规则、0 violations。架构原进程句柄
已不可用，此项依据持久化日志，不补称本次重新取得退出码。Luna 最终回报仍为 18 项单测通过，
两生产文件增量 mypy 0 regressions，已补独立 actor/user、selector 和显式 TTL 过期断言。
原始证据位于 var/evid07-creation-concurrency-postgres.txt、同前缀 source-after-check.json /
cleanup.json 及 var/evid07-creation-orchestration-debt-final.txt / architecture.txt。
本批最终联合证据封存、真实认证 HTTP 接入及生产退出门仍未完成，EVID-07 焦点不晋级。

创建编排检查点已封存：docs/testing/evid07-creation-orchestration-checkpoint-2026-09-11.json，
SHA-256 aee33d47b3eb841d940be9cd3bd719fbbfc79f0955cab1982c46f9f24b9d7f68。
最终联合 108 项单测（1.39s），本批实际 Core PG 共 3 项；9 生产文件增量类型覆盖、11 冻结
文件格式/静态检查与 v83 注册表检查均已记录。检查点显式区分顺序 PG 后两处 import 修正、
后续 serializer 改动与尚未执行的 HTTP，不扩大本地测试证明范围。

认证入口审查确认三种既有 backend。下片由 Luna 实现 credential→User/Profile 的实际认证
事务，Root 接 Core/HTTP 和串行 PG；普通账户创建不需要新造 authority source schema，Token/
内部签名不能冒充 Session 的 V3 authority evidence。显式 owner 审批仍需其真实证据链。
Root 同时补创建 Serializer 的已核实边界：金额改为数据库实际 15 位/2 小数，非空 fee_config_id
明确拒绝。新增测试先出现 4 个预期失败，修正后共 10 passed（0.49s）；导入格式已修正。
该两文件片的增量 mypy（34683）和全量 debt（81408）仍运行，不能套用前一检查点结果。

Serializer 增量 mypy 原进程已返回 0（1 source file / 0 regressions）；两文件 Black 复核、
isort、Ruff 通过，更新后的注册表投影检查仍为 0 violations。全量 debt 原进程 81408 已确认仍在
运行，继续读取同一进程，不因观察超时重复启动。认证事务 worker 开始下一片前须保留该范围边界。

Serializer 独立边界片全量 debt 原进程 81408 已返回 0 errors / 0 files，随后解除冻结开展 HTTP
接线。新增 identity-free CanonicalAccountCreationInput，只有认证事务返回的 requester 可绑定
actor/user；保留原 real/simulated 自动交易行为。Core HTTP 桥读取完整配置后进入 Account 认证
事务，再调用已验收创建链，缺配置不回退。AccountListAPIView 的两个既有 API 别名共用该桥，
新增独立 Idempotency-Key、首次 201 / 重放 200 / 冲突 409，响应 schema 同步 replayed 与可空
created_at；未知请求字段明确拒绝。生产未部署、未激活配置。

输入 DTO/Serializer 共 24 passed（0.61s），7 文件格式/lint 通过；两生产文件增量 mypy 原进程
90979 仍运行。Luna Account 认证事务仍在实现，因此 HTTP 新模块尚未完成导入/端到端验收。
已准备 tests/component/account/test_authenticated_creation_http_postgres.py 三个真实 Session/
CSRF 用例，使用显式专用 PG alias 并禁止 default SQL，尚未执行。接续必须补 Token/Internal
实际认证验证、同步客户端幂等键与原创建 API 回归，不能把当前接线当作 HTTP 已通过。

HTTP 输入片首轮增量 mypy 检出 Serializer.to_internal_value 的 no-any-return；已在 DRF 边界
用精确 dict 返回类型 cast 收窄，不加 ignore 或抬基线。复跑原进程 7129，日志
var/evid07-creation-http-input-mypy-final.txt；尚待终态。此前 90979 的失败不能记为通过。

HTTP 认证入口已由 Root 接管落盘，Luna 转为读取当前文件进行审查。根因是此前未取得可供
集成的实现；不将等待代理视作外部权限阻塞。当前两个认证文件不含旧草稿中的 Clock/
SupportedAuthenticator/_connection_for，审查必须针对当前源码。Session/Token 先锁 credential，
再锁同库 User/Profile；Internal 锁 User/Profile 后再次验签。三个后端都在退出前重新认证，
仅生成当前创建 requester，不发布 V3 Session authority，也不生成 owner approval。
3 个真实 Session/CSRF HTTP PG 用例已收集成功，19 文件 hash 已冻结，专用库启动前 0 表，
串行 PG 原进程 48562 正在运行（var/evid07-authenticated-http-postgres.txt）。

HTTP 输入两文件增量 mypy 复跑 7129 已通过 0 regressions。TUI 的 action-run→service→内部
executor 已补专用幂等键参数，浏览器首次提交/确认/失败重试共用键，新提交换键；不开放任意
header 或把 key 填进业务 body。适配器 3 passed（0.38s），真实浏览器单测 1 passed，另 2 个
相邻确认/表单生命周期用例通过。首轮 browser 测试的新提交触发既有 250ms 防双击保护，测试
显式等保护窗口并更改输入后通过；未降低业务断言。npm build:tui/check:tui 已通过。

SDK 两个账户创建入口显式要求 idempotency_key，客户端/BaseModule 专用参数向 Header 透传，
MCP 公开工具与治理 fallback/确认执行保留原键；保持原 account 字典返回形状。SDK client、
账户与 MCP owner 回归 57 passed（5.57s），不是生产认证取证。SDK client 的新增 import 触发
isort/Ruff 排序差异，已定位，待当前增量扫描后统一修正。15 文件增量 mypy 83461 和完整
TUI workbench 回归 51883 在运行；旧创建 API 的 SQLite 正向测试、Token/Internal 实际 HTTP
覆盖与最终 full debt/架构/证据封存仍需收口，不能套用旧检查点的通过范围。

当前 15 文件增量 mypy 83461 已终态失败：29 个类型错误均位于 6 个 SDK 文件（裸 dict 与动态
JSON 返回未收窄），不能将该门禁记为通过。Luna 已转为这 6 文件的有界修复写者，保留幂等键
行为与返回形状，不抬基线/加 ignore；Root 保持认证 PG 冻结，SDK 不属于本次 PG 被测源码。
另新增 TUI Application 身份透传/入口校验 4 passed（0.50s）；Account Request 边界 5 passed
（0.61s），覆盖无 backend、ForceAuthentication 拒绝及三已知 backend 的显式 alias 传递。
这些是边界单测，不是 Token/Internal 真实凭证证据。PG 原进程 48562 与 TUI 全包 51883 均
已确认仍活跃；只读 PG activity 显示 active、无 blocker，继续等待原进程，不重启测试。
PG 后需将 503 用户文案中的技术键名改为“重试本次提交”，并补剩余实际认证/旧API回归。

2026-09-11 续跑核验：应用 Goal 实际状态为 active，无需调用不存在的恢复接口。
PG 原进程 48562 已终态 exit 0：真实 Session/CSRF HTTP 3 passed（486.57s），
1 条夹具模块预导入的 assertion rewrite warning。19 个冻结文件哈希全部未变，核对结果见
`var/evid07-authenticated-http-source-comparison.json`；只读清理核验确认专用测试库 public
base tables 为 0，见 `var/evid07-authenticated-http-cleanup.json`。这仅证明本地真实 Session
创建链路，不是生产配置激活、Token/Internal 凭证验证或人工审批证据。

完整 TUI 回归原进程 51883 为 325 passed、1 failed；失败源于配置激活测试夹具缺少新增的
critical `account.creation_evidence.settings`。只补测试配置后，原单项复跑 55730 已终态
exit 0，1 passed（159.23s），见 `var/evid07-tui-runtime-fixture-final.txt`；未放宽生产
critical 配置规则，未声称修正后重新运行完整 326 项。SDK 六文件类型修复仍由 Luna 负责；
在其增量检查、剩余认证用例及整体门禁完成前，不晋级 EVID-07 或宣告冲刺完成。

续跑新增 `tests/component/account/test_authenticated_creation_credentials_postgres.py`：
5 个真实 Token/HMAC HTTP 用例覆盖创建/重放、禁用 MCP profile、只读及撤销 Token 拒绝，
以及真实创建图已写入后凭证/profile 失效时的事务末尾重验与整图回滚。凭证与 HMAC secret
均为专用本地测试值；配置仍通过显式测试 seam 注入，不代表生产配置或人工审批。
测试文件 Black/isort 格式化及 Ruff 检查通过；22 文件源码快照保存为
`var/evid07-credentials-source-before.json`。PG 串行进程 79982 已启动，日志
`var/evid07-credentials-postgres.txt`，只读 activity 确認后端 active 且无 blocker；仍在运行，
不能预记为通过。结束后必须核对源码哈希和测试库清理结果，再解除冻结。

本轮继续保留旧创建正向用例，先在其集成测试文件追加两个 URL alias 的缺键和缺配置拒绝
回归（共 4 项），验证校验先于配置读取、配置缺失返回 503 且不退回无证据的旧账户写入。
原进程 42978 正在执行，日志 `var/evid07-creation-http-failclosed-integration.txt`。
旧 SQLite 正向用例仍待真实 PG 业务断言迁移和别名重放验收后清理，不能记为全文件通过。
MCP 创建示例已补必填 idempotency_key，并说明兼容日期不改变服务端创建时间。

Root 负责的 HTTP/TUI/MCP 工具 11 个生产文件增量 mypy 原进程 62028 exit 0，
0 regressions/0 legacy errors；Black、isort、Ruff 均通过。架构原进程 43664 exit 0：
3103 files、7 rules、0 boundary violations，日志 `var/evid07-authenticated-creation-architecture.txt`。
注册表校验 exit 0，仍为 v83/49 units/45 paths/0 violations。完整生产类型债务原进程
90202 仍运行，日志 `var/evid07-authenticated-creation-full-debt.txt`，不能引用旧债务结果代替。
PG 79982、集成 42978、债务 90202 均已通过原句柄确认存活；不重复启动。

完整生产类型债务 90202 已终态 exit 0：0 errors in 0 files。集成首轮 42978 已终态
exit 1（2 failed、2 passed、3 deselected，202.87s）：新增夹具金额 100 低于既有最低值 1000，
配置缺失用例因此提前得到 400；缺键两项同样不能凭该次 400 证明目标分支。将两组金额改为
合法 10000 后，全 4 项原范围复跑进程 85619 已启动，日志
`var/evid07-creation-http-failclosed-integration-final.txt`，待真实结果，不降低生产校验。
PG 原进程 79982 仍活跃；保持其 22 文件冻结。Luna 六文件 scoped mypy 最终日志显示
0 regressions（`var/evid07-authenticated-http-tui-sdk-mypy-final.txt`），Root 已审阅返回形状
与类型改动；仍待 worker 交回实际测试结果和退出状态，不提前封存 SDK 验收。

本轮结果：85619 exit 0，4 passed、3 deselected（194.03s）；合法输入的缺键/缺配置两类
拒绝在两个实际路由均通过。79982 exit 0，5 passed（815.22s），仅一条夹具预导入 warning；
真实 Token/HMAC 创建、重放、profile 禁用、只读/撤销 Token 与事务末尾失效整图回滚通过。
22 个冻结源码哈希全部未变（`var/evid07-credentials-source-comparison.json`），专用库
public base tables=0（`var/evid07-credentials-cleanup.json`），据此解除该轮冻结。

Luna 交接确认没有活跃工具，旧 57 项并非修复后回归。Root 接手消除 client import 排序冲突
并修正示例缩进后，实际重跑 57 passed（3.76s），日志
`var/evid07-creation-sdk-key-tests-final.txt`；六文件 scoped mypy 67810 exit 0，0 regressions，
Black/isort/Ruff 均通过。SDK 保持原 account 字典返回和同提交 Header 幂等键。

随后将 503 用户文案改为“重试本次提交”；一文件类型复核 48375 运行中。为迁移旧正向业务
断言，新增既有 legacy row 的同 owner 冲突/不同 owner 同名两项，保留旧行无 provenance，
并让真实 Session 用例从 simulated-trading alias 创建、canonical alias 重放同一账户。
串行 PG 原进程 16869 正在运行这 3 项，日志 `var/evid07-creation-alias-postgres.txt`，
22 文件新快照 `var/evid07-creation-alias-source-before.json`；不得复用上一轮哈希或预记通过。

文案文件增量 mypy 48375 已 exit 0，1 file/0 regressions；最终完整债务复核已启动原进程
8496（`var/evid07-authenticated-creation-full-debt-final.txt`）。PG 16869 经原句柄长轮询
仍存活，继续冻结、不重启。下步 orchestration 审查还需明确首次 owner 审批晚于创建根 TTL
的合法路径：Receipt V4 当前要求 exact-current Physical V3，不能通过续期旧 seal 或伪造
新创建时间绕过；是否在明确的创建及所有权确认任务中原子组装，或复用现有合法后续流程，
须以实际契约核定。该问题未作为新增用户授权缺口，也未宣称已有解决方案。

### 真实认证创建与传输检查点

16869 已 exit 0：3 passed、2 deselected（430.59s），跨 alias 创建/重放及 legacy row 同名
隔离均通过；22 文件哈希未变，专用库 public base tables=0，核验文件为
`var/evid07-creation-alias-source-comparison.json` 与 `var/evid07-creation-alias-cleanup.json`。
8496 已 exit 0：最终 full mypy debt 0 errors/0 files。移除已迁入真实 PG 的四个旧 SQLite
创建正向测试后，86742 exit 0：两份完整集成文件 11 passed（155.93s）；保留所有读取合同，
不再以 force_login/SQLite 证明 canonical 创建。金额、归属、real/simulated、同名隔离与
409 冲突断言均在真实 PG 中验证，未恢复旧 400 契约。

[不可变检查点](../testing/evid07-authenticated-creation-transport-checkpoint-2026-09-11.json)
SHA-256：`7bb4078471d496449e0eb6836331b75e76010ee5535e8894e9a017df8af9574e`。
含 47 个选定源码哈希、三次 PG 分别冻结的快照/核对/清理、实际日志与精确限制。三次 PG
共 11 次执行、10 个独立用例；首次 Session case 在 alias 更新后再次验证。TUI 全包仍如实
记录 325 passed/1 fixture failure 加修复单项通过，不改写为修正后的全包复跑。

### 下一片：永久创建身份与当前物理观察分离

只读审查确认首次 V4 receipt 仍要求 exact-current Allocated Physical V3，旧捕获 TTL 到期后，
永久 Binding V2 的可重放性不能提供新的当前所有权事实；单纯增加 TTL 只推迟问题。
下一片先新增独立 `CanonicalAccountOwnershipReobservationV1`：引用永久 Binding V2 与新鲜
Physical V2，匹配 canonical/physical ID、原 user、类型、创建时间及不倒退的更新时间，
只封存 evidence_only/inactive 当前事实。旧 allocation/root/hash 保持原样，既有过期根仍不
可当 current。Luna 只写该 Domain 原语与其单测；Root 后续负责真实同 alias 重新观察、
持久化、新赋权组合版本边界及显式认证审批。该原语本身不构成 owner/tenant/scope 授权。
仍需 server-owned policy resolver/发布入口、Session-derived principal 接线及 Core Research
scope factory；普通账户 POST 不自动审批，Token/Internal 创建不冒充 Session raw authority。

Root 已在 SimulatedTrading 增加 `ReobserveExistingAccountRow` 与公开 composition，复用
`CurrentAccountOwnershipReader` 的实际行锁和既有 raw successor writer。服务只追加当前
观察，不调用账户 create/save，不改变源 created_at/updated_at；期望归属来自后续 Core
核验的永久 binding，命令本身不是认证证明。读前匹配身份、读后核对漂移和观察有效期，
两个 port 必须同 alias，缺少原 raw chain 时禁止补造 root。

新增 22 项 unit 通过（0.60s），初始 red 为缺少新模块；Ruff 的测试 dict 形式问题已修正，
五文件 Ruff 通过。三个生产文件 mypy 78704 exit 1：App 三个 for 循环重复使用 `value`，
引发 7 个类型错误；待当前 PG 完成并核对冻结后分别改成 token/identity/timestamp 变量，
不得抬基线。该类型门禁尚未通过。

实际 PG 两项测试从真实 Session 创建开始，验证当前 raw 观察不会改变物理行和永久创建
replay、外层回滚不留新观察，以及 legacy 无 raw chain 时拒绝。原进程 86605 正在运行，
日志 `var/evid07-row-reobservation-postgres.txt`；26 文件快照
`var/evid07-row-reobservation-source-before.json`。已确认原句柄存活、PG active 且无 blocker，
不重启、不改冻结源码。Luna 的 Domain 原语与此 PG 切片文件隔离，仍未据此发布任何权限。

### 重新观察切片验证结果与 Goal 恢复核验

用户执行 `/goal resume` 后，应用 `get_goal` 返回 `active`，无需也未尝试以重建 Goal
替代恢复。原冲刺顺序和 admin 所有者授权继续有效，EVID-07 仍未达到完整退出门。

原 PG 进程 86605 已 exit 0：2 passed、1 warning（157.96s）。26 个冻结文件全部未变，
核验见 `var/evid07-row-reobservation-source-comparison.json`；专用测试库清理后 public
base tables=0，见 `var/evid07-row-reobservation-cleanup.json`。这两项只证明 raw successor、
物理行不变、永久创建 replay、事务回滚和缺少历史 raw chain 时拒绝，不代表新证明已持久化。

冻结解除后，仅将 Application 循环变量拆为 token/identity/source-time 变量以修复类型推断。
最终 74343 exit 0：3 个生产文件增量 mypy 零错误、零回退，日志
`var/evid07-row-reobservation-mypy-final.txt`；98285 exit 0：22 unit passed（0.59s），日志
`var/evid07-row-reobservation-unit-final.txt`。PG 运行先于该变量重命名，不冒称随后再次运行。
新 Domain 原语仍待 Luna 交接；本切片全量债务门禁、Source/Physical 后续封存、显式审批、
policy resolver 和 Research scope 接线仍待完成，旧检查点的全量门禁不作为本切片结果。

Luna 已交接并冻结 Domain 原语与单测两文件：报告新增 31 tests passed、与 Binding/Physical
V2 联合回归 92 passed，Black/isort/Ruff 全过，单生产文件 mypy 零回退，无遗留运行句柄。
Root 架构检查 10443 exit 0：扫描 3106 文件、零边界违规；registry v83、49 units、零违规。
Root 合并两份新增单测的独立复核为 16492，日志
`var/evid07-reobservation-root-combined-unit.txt`；本切片全量类型债务检查为 98402，日志
`var/evid07-reobservation-full-debt.txt`。两者运行期间不宣称已经通过。

16492 已 exit 0，Root 独立合并复核 53 passed（1.04s）。98402 全量类型债务检查仍运行，
后续继续等待原句柄，不重启或将旧全量检查结果替代本次结果。

### 重观测封存边界与事务编排

98402 已 exit 0，`var/evid07-reobservation-full-debt.txt` 确认全量类型债务零错误。
该结果覆盖上一片，不包含随后新增 codec/Core 编排。Root 新增 reobservation v1 严格 codec，
先以缺少模块取得 red（28565 exit 1），再通过 25 项篡改/规范化/完整 roundtrip 单测
（25497 exit 0，1.00s）；50447 单生产文件 mypy exit 0，Black/isort/Ruff 全过。
日志分别为 `var/evid07-reobservation-codec-red.txt`、
`var/evid07-reobservation-codec-unit.txt`、`var/evid07-reobservation-codec-mypy.txt`。
codec 拒绝空 seal、身份替换、bool 伪装数值、未知/缺失字段、非规范时间及权限状态变化。
Physical record codec 的本地适配 recorder 只用于解析后丢弃，不写入数据库、不代表认证。

Luna 下一片限于 Core 同 alias 编排及单测：从 exact selector 读取永久 Binding，核对真实
服务端 requester，追加 Raw → Source V2 → Physical V2，然后返回 inactive proof。
不重新分配账户、消费 allocation 或重写旧 root。暂不增加独立 proof ledger：已有三层观察
和 Binding 持久化，proof 的完整载荷供后续版本化显式审批 receipt 嵌套封存。待真实 PG
成功及回滚测试通过才证明该事务链路，当前尚未据此宣称审批或 Research scope 已接通。

Root 已补公共 stage 的真实 PG 兼容性测试
`test_public_stages_persist_three_successors_and_roll_back_together`：从真实 Session 创建后的
exact Binding 开始，追加三层观察，构造并解码 proof，检查三 ledger 计数、整体回滚、旧
Binding/物理行不变及永久 replay。此测试暂不调用仍由 Luna 编写的新 Core，不冒称 Core
验收。进程 83331，日志 `var/evid07-three-stage-reobservation-postgres.txt`；28 文件冻结
快照为 `var/evid07-three-stage-reobservation-source-before.json`，等待原进程结果。

83331 已 exit 0：1 passed、1 fixture rewrite warning（89.83s），证实三个公开 stage 可追加
successor 并一同回滚。28 个冻结文件未变，见
`var/evid07-three-stage-reobservation-source-comparison.json`；专用库清理后 public base
tables=0，见 `var/evid07-three-stage-reobservation-cleanup.json`。源码冻结已解除。
这次 PG 使用真实服务器时钟，但没有等待旧创建 TTL 到期；“过期根仍可重观测”的 Domain
规则已有单测，不能以本项 PG 代替实际过期时间场景。Core 编排仍待 Luna 交接，整体审批
及 Research scope 尚未完成，EVID-07 状态不晋级。

新增 `[expired]` PG 场景（46903）将创建配置限定为测试 TTL 60 秒，随后以真实服务器时钟
等待 root 到期，断言旧 root/Physical 不再可用而永久 Binding 仍可知，再执行三层 successor
与回滚验证；未替换时间函数、未改旧 seal。日志
`var/evid07-expired-reobservation-postgres.txt`，28 文件快照
`var/evid07-expired-reobservation-source-before.json`。此进程尚待结果。

只读审批边界复核确认：Receipt V4、Subject V4、Owner V2 均强制旧具体类型和 embedded
creation root。不得把 Reobservation V1 适配成伪造的 V3；后续需独立 schema/hash 的明确
assignment-source/authority 路径，复用锁、读取与校验机制，避免复制整条旧链。普通重观测
仍不构成 approval。Root 已另备 Core PG 测试文件，检查 exact Binding、另一用户拒绝、
三层事务回滚与永久 replay；待 Luna 两文件冻结且当前 PG 结束后串行执行。

46903 exit 1（128.00s）：旧 root 已到期，但稍后记录的 Physical V2 尚未到期，失败在
`assert not old.is_current_at(cutoff)`，还未执行本项重观测。28 文件未变、测试库清理为零，
见同前缀 `source-comparison.json` / `cleanup.json`。未删除或放宽失效断言；改为真实等待
`max(root.valid_until, physical.valid_until)`，完整覆盖两者实际失效。复跑句柄 38452，日志
`var/evid07-expired-reobservation-final-postgres.txt`，28 文件快照
`var/evid07-expired-reobservation-final-source-before.json`；尚未宣称通过。

38452 已 exit 0：真实过期场景 1 passed、1 fixture rewrite warning（131.32s）。28 文件
哈希未变；36208 清理核验 exit 0，专用库 public base tables=0。旧 root 与 Physical 均实际
到期后，永久 Binding 仍可读取，三层当前观察、整体回滚及永久 replay 均通过。

[重观测公开服务检查点](../testing/evid07-current-ownership-reobservation-checkpoint-2026-09-11.json)
SHA-256：`219a55b50b1918369acd956a0611ce1df8aa9d267140474b83e3a8f5ef860b09`。
封存 53 项 Domain/raw 单测、25 项 codec 单测、三次成功 PG 的各自源码快照/日志/清理，
以及未隐藏的首次过期等待失败。当前选定 28 文件哈希复核一致。不包含仍未交接的 Core
编排验收，旧全量类型门禁也不冒称覆盖新增 codec/Core。审批、policy 与 Research 接线
仍未完成，未部署、未激活任何 owner authority。

### Core 重观测编排验收进行中

Root 已暂停 Luna 写入并接管 `core/integration/canonical_account_ownership_reobservation.py`
及其单测，保留已形成实现。修正模块说明：user-row transaction 不是认证；调用方必须
先完成真实认证。proof 使用实际最终封存时钟，而非复用较早的 Physical 记录时间。
Root 首次单测 8529 为 7 passed/2 fixture failures：篡改夹具替换字段却保留旧 seal，未进入
Core 就失败；重新封存测试用替代对象后，17321 为 9 passed。随后增加实际最终封存时间、
恰好到期与过期拒绝三项；首次边界日选择错误（夹具有效至15日，13日仍有效）已纠正，
5930 exit 0：最终 12 passed（0.80s），日志
`var/evid07-reobservation-core-clock-unit-final.txt`，旧失败日志保留。

49013 exit 0：Core 单生产文件增量 mypy 零错误/零回退。Black/isort/Ruff 通过。实际 Core
PG 1408 运行中，日志 `var/evid07-core-reobservation-postgres.txt`，30 文件快照
`var/evid07-core-reobservation-source-before.json`；范围为真实创建后 exact Binding 重观测、
另一实际用户拒绝、三 ledger 整体回滚、旧 Binding/账户不变及 replay。全量类型债务
16154 运行中，日志 `var/evid07-reobservation-core-full-debt.txt`，不提前宣称通过。

58563 架构检查 exit 0：3108 文件、零边界违规；registry v83/49 units/零违规。
1408 与 16154 原句柄仍存活；PG activity 亦确认 active、无 blocker。保持当前冻结并继续
等待原进程，不以日志静默推断终止或启动重复测试。

16154 已 exit 0：本片含 codec/Core 的全量类型债务零错误。1408 exit 1（241.24s）：Core
首次重观测和三 ledger=2 已通过，但创建第二个测试用户时沿用 helper 默认用户名，触发
`auth_user_username_key`，尚未走到另一用户拒绝/回滚断言。30 文件哈希未变，专用库清理
为零。仅将第二用户设为独立测试用户名 `evid07-other-owner`，全部业务断言保留。
复跑 93903，日志 `var/evid07-core-reobservation-final-postgres.txt`，30 文件新快照
`var/evid07-core-reobservation-final-source-before.json`；等待原句柄。

下一独立片交给 Luna：只读 server-owned policy binding resolver 与单测。仅接收服务端
account scope/user/cutoff，从 Infra 提供的当前 policy heads 中要求唯一匹配，返回已有
SingleOwnerPolicyBinding；空集合不授予权限，多匹配拒绝，替代scope/坏seal/过期拒绝。
此解析器不创建 policy、不认证、不激活权限，Root 后续接同 alias repository adapter。

93903 已 exit 0：Core 真实 PG 1 passed、1 fixture rewrite warning（75.42s），另一用户拒绝、
三层整体回滚、旧 Binding/账户不变及 replay 全部通过。30 文件哈希未变、专用库 public
base tables=0，见 `var/evid07-core-reobservation-final-source-comparison.json` 和
`var/evid07-core-reobservation-final-cleanup.json`。Core 本片验收为 12 unit + 1 actual PG、
scoped/full mypy 零回退/零债务、架构与registry零违规；冻结解除。该结果不声称已有生产
审批、policy 发布或 Research scope。

策略解析的 scope collision 必须跨 owner 检测：Infra 返回同一 canonical scope 的全部
current heads，不先按 owner_user_id 筛除其他 owner；Application 要求总数唯一后，再核对
可信用户身份。多 policy ID 或不同 owner 的同时活跃政策都不得用“选最新”解决。

Root 已增加 repository `get_current_for_scope(account_namespace, account_id, as_of)`：完整
恢复并校验 ledger，再逐 policy ID 取 PIT head；只返回当前匹配scope的head，不预先按
用户过滤。8 项单测通过（25501 exit 0，0.51s），覆盖跨owner冲突保留、撤销/过期head
不回退、历史cutoff、无匹配与非法输入。初始96446为方法尚不存在的red；37098增量mypy
exit 0，Black/isort/Ruff通过。日志`var/evid07-policy-scope-reader-unit.txt`和
`var/evid07-policy-scope-reader-mypy.txt`。旧Core全量mypy不冒称覆盖本新增method。

3022 正在真实PG验证两条同scope不同owner的policy都可见，撤销一条后不恢复旧head，
无匹配返回空集合；测试数据只是隔离库policy契约夹具，不代表真实授权来源或生产发布。
日志`var/evid07-policy-scope-postgres.txt`，8文件快照
`var/evid07-policy-scope-source-before.json`。上层resolver仍由Luna写入限定两文件。

3022 已 exit 0：1 actual PG passed（34.49s），8冻结文件哈希未变，专用库public base
tables=0。核验见 `var/evid07-policy-scope-source-comparison.json` 与
`var/evid07-policy-scope-cleanup.json`。冻结解除；此结果证明读取器保留冲突供上层拒绝，
不等于上层resolver已接通，也未创建生产policy或审批。

Root 已在既有 `single_owner_authority_policy_composition.py` 添加显式 alias 工厂
`build_current_single_owner_policy_resolver`，注入真实 scope reader；无新默认库、不打开
数据库、不发布policy。工厂定向测试句柄80520，日志
`var/evid07-policy-resolver-composition-unit.txt`；上层Application实现与单测仍待Luna交接，
再执行整合类型门禁及真实PG的唯一性/冲突拒绝验收。

80520 工厂单测已 exit 0：6 passed（0.56s）。Luna 已冻结交接上层resolver两文件，18 unit
passed（0.49s）及单文件mypy零回退，格式检查通过。Root review 去除无差别 Exception
吞错分支，保留明确Conflict及其他协议异常；相关单测已同步。Root整合77584 exit 0：
32 passed（0.78s），日志`var/evid07-policy-resolver-root-unit.txt`；22066 exit 0：3生产
文件增量mypy零错误/零回退，日志`var/evid07-policy-resolver-root-mypy.txt`。

92744 actual PG exit 0：1 passed（58.12s）。验证无policy返回None、唯一policy精确选中、
错用户拒绝、跨owner scope collision对双方均拒绝、撤销冲突head后恢复唯一选择。10个
冻结文件哈希未变、专用库public base tables=0；日志/快照/核对/清理见
`var/evid07-policy-resolver-postgres.txt`及同前缀source-before/source-comparison/cleanup。
全量类型债务53702仍运行，日志`var/evid07-policy-resolver-full-debt.txt`；freshness/registry
检查11098仍待结果。尚未发布生产policy、完成显式审批或接通Research scope。

53702 已 exit 0：策略解析整合全量mypy零错误。11098 exit 0：61项freshness合同及registry
v83零违规。随后开始独立的策略发布配置片，不以该旧全量结果覆盖新代码。

### 发布输入配置（不发布policy/authority）

新增独立关键配置 `account.single_owner_policy.publication_settings`，包含明确的指定
用户名、tenant/owner ID、声明来源id/version/hash及TTL；不包含user_id、认证context或
客户端mode。Luna settings两文件已冻结，38 unit及单文件mypy通过。Root加入Config Center
definition、一次读取完整active snapshot的Core桥接及显式管理命令
`activate_single_owner_policy_publication_settings`，只写该配置键，输出明确不发布policy/
不授予authority。声明hash只是来源内容证据，仍需后续发布流程验证实际声明来源及当前
认证User/Profile，不能冒充认证hash。未执行任何生产配置激活。

Root整合8432 exit 0：57 passed（0.69s），含settings、bridge、CLI；53855 exit 0：4生产
文件增量mypy零错误/零回退。定义回归7972最初7 passed/3 failures，旧测试清单漏掉此前
creation settings与本次publication settings两个关键JSON包；补齐显式测试值及缺失关键
配置错误清单后，45851 exit 0：10 passed（0.46s）。未放宽缺失配置拒绝语义。首次bridge
日志虽名为runtime-red，实际11 passed（0.76s），不记作失败red证据。
日志为`var/evid07-policy-publication-combined-unit.txt`、`var/evid07-policy-publication-root-mypy.txt`、
`var/evid07-policy-publication-definition-unit-final.txt`。全量mypy46039运行中，日志
`var/evid07-policy-publication-full-debt.txt`。新关键配置加入后，部署前必须提供完整显式
active profile值；本地测试夹具不代表生产profile已更新。

46039 已 exit 0：发布配置片全量mypy零错误；55338架构检查exit 0，3112文件、零违规。
后续声明来源片开始前解除生产冻结。实际代码复核：Config Center snapshot model 是普通
Django Model，不能只因docstring称immutable就当作防篡改证据；来源读取须每次验证原始
字节与明确selector hash，声明内容与当前认证事实分开。

现有admin指定声明原始1839字节与sidecar一致：
`2eac70f0b933b94875647890c26485d05f7e4d988b7e6e5d8e02c1773fcfdbb9`。
Root仅生成`var/evid07-owner-declaration-source-package.json`待导入包，source_id为
`sprint-owner-admin-authorization`、version为`2026-09-10`，保留原始bytes的base64及hash；
没有配置、认证或授予权限。Luna限两文件实现严格声明包parser：校验exact schema/keys、
canonical base64/字节hash、重复JSON键、指定用户元数据和aware声明时间，只暴露声明的
用户名/用户ID/记录时间，不将旧staff/superuser数据库观测投射成当前权限。发布流程仍需
真实认证、当前User/Profile及配置selector匹配，未经这些检查不得发行policy。

2026-09-11 来源读取接线：新增 Core
`get_active_owner_policy_authorization_source`，每次解码原始声明包并核对发布设置的
source ID/version/hash/username，拒绝未来声明时间、缺失包和被修改的原文字节。
此函数只验证传入设置的来源选择器，不证明设置仍处于激活状态；发布者必须在 append 前
复读配置与来源，并完成实际身份认证。没有写入生产配置或 authority。
Root 来源读取单测 50831 exit 0：16 passed（0.43s）；Black、isort、Ruff 均通过。
增量 mypy 49966 和全量 debt 29493 已启动，最近按同一 session 查询仍在运行，
尚不能记为通过。全量输出为 `var/evid07-authorization-source-full-debt.txt`。
来源配置定义、导入命令、真实认证的 policy 发布及后续版本化审批链仍未完成。

来源读取增量 mypy 49966 已 exit 0：1 file，零错误、零回退。
下一片已新增 `test_owner_policy_authorization_source_cli.py`，要求原始 BOM/CRLF 字节
保持、显式 SHA-256 校验、拒绝超大/缺失文件、仅更新来源配置且不授予权限。
63728 exit 1 的 red 证据是尚缺导入命令导致 collection ImportError，不能算业务断言验证。
全量 debt 29493 最近复查仍运行；在该扫描结束前暂不改生产文件，避免混淆其验证范围。

29493 后续 exit 0，全量 debt 零错误。解除该片冻结后，Root 增加声明导入命令
`import_owner_policy_authorization_source`，要求 file/expected-sha256/source-id/source-version/
environment/actor/reason；最多读取 64 KiB + 1 字节，显式验证原文 seal，仅激活来源 key。
Config Center 来源 key 为 NORMAL typed_json，缺失由发布来源读取拒绝，避免要求所有
无关 profile 必须携带声明；publication settings 仍是 CRITICAL。CLI actor 只是审计标签。
未实际执行配置激活或发布 policy。
53220 首次回归 26 passed/8 errors，错误为 Windows tmp_path PermissionError；使用工作区
独立 basetemp 后 50675 exit 0：34 passed（0.92s），日志
`var/evid07-source-import-unit-final.txt`。命令与测试 Black/isort/Ruff 通过。
新片 scoped mypy 73940、全量 debt 1718 仍在运行，分别输出到
`var/evid07-source-import-mypy.txt` 和 `var/evid07-source-import-full-debt.txt`，不能引用前片
全量通过替代本片验证。后续仍需真实认证的 policy 发布和版本化审批链。

73940 后续 exit 0：导入命令及配置定义两个生产文件增量 mypy 零错误、零回退。
73199 exit 0：声明 decoder + runtime reader + CLI 联合 72 passed（1.58s），日志
`var/evid07-source-combined-unit.txt`。此范围未访问生产或真实 PostgreSQL。
实际待导入包亦已用正式 decoder 校验：原始 1839 bytes SHA-256 一致，指定 admin/1，
只验证源内容而未激活任何 profile。1718 全量检查最近仍为 live，等待原 session 终态。
下一发布片复核已确认：现有认证事务只承诺 creation request，不能凭其 requester DTO
直接发行 policy；需明确发布入口的 Session 认证、当前 User/Profile 与声明一致性检查。
policy 仓储已有 policy-id CAS 锁，但 scope collision 读取不能替代并发发布的 scope 锁。
tenant_id/owner_id 来自显式发布设置，不能声称来自不含这两个字段的 Binding V2。

1718 已 exit 0：来源导入片全量 mypy 零错误。Luna 来源 decoder 正式交接，独立48项
单测与增量mypy通过，Root联合72项含这些用例，不重复累计。
下一发布片 Root 新增仓储 `lock_scope`，仅限 private UOW，按带域标识的 canonical JSON
namespace/account tuple 获取 PostgreSQL 事务锁。它仅提供排他能力，发布者仍必须锁后
复读 scope heads 并拒绝冲突；原 append 历史链语义没有变更。
49289 exit 0：锁边界与原reader共14 passed（0.58s）；17672 exit 0：仓储增量mypy零错误。
真实双连接排他/释放测试58632运行中，日志`var/evid07-scope-lock-postgres.txt`；选定仓储
与组件测试hash快照`var/evid07-scope-lock-source-before.json`，结束后还需比对及清理检查。
新片全量21990运行中，日志`var/evid07-scope-lock-full-debt.txt`。这些运行尚不能记为通过。

58632 后续 exit 0：真实 PostgreSQL 双连接范围锁测试 1 passed（159.42s），证明同scope
第二连接在持锁期间拿不到锁，事务退出后可获得锁。仓储/组件测试两文件前后hash一致，
见`var/evid07-scope-lock-source-comparison.json`。清理检查命令exit 0，结果保存在
`var/evid07-scope-lock-cleanup.txt`。这不是完整policy并发发布验收：发布者尚需锁后读冲突、
实际认证与配置重验证。21990全量mypy仍live，不将其记作已通过。

21990 已 exit 0：scope lock 片全量mypy零错误。Root新增
`apps/account/infrastructure/single_owner_policy_authentication.py`：真实Session凭据事务
包围额外的声明来源匹配和当前User/Profile检查，事务前后检查username/ID/active/staff/
有效admin角色及声明时间；只返回可信requester，不发布policy或审批。后续composition仍需
真实DRF认证及当前配置/账户scope检查，不能以此单元替代完整发布验收。
31905 exit 0：首批7单元通过；4665 exit 0：新增生产文件增量mypy零错误。
增加未来声明与凭据失败用例后的61194仍运行，日志`var/evid07-policy-auth-unit-final.txt`。
全量50576仍运行，日志`var/evid07-policy-auth-full-debt.txt`。真实Session/PG新入口集成尚未
验证；单元用隔离凭据边界验证补充条件，不宣称完成真实认证验证。

61194 后续 exit 0：9 passed（0.88s）。Root新增真实Session/CSRF组件测试
`test_single_owner_policy_authentication_postgres.py`，使用本地真实登录、持久Session和生产
认证事务，验证CSRF拒绝、已登录资格通过、最终staff失效导致写入回滚和logout拒绝。
该测试入口仅存在测试URLconf，不代表生产policy HTTP入口已接通。
42088运行中，日志`var/evid07-policy-auth-postgres.txt`；8文件hash快照
`var/evid07-policy-auth-source-before.json`，结束后须比较与检查测试库清理。
50576全量仍live。Luna已获Application publisher两文件任务，目前先写测试，待全量终态
再写生产；Root负责真实认证、exact Binding解析及客户端幂等键的服务端映射。
发布编排要求scope锁后双读完整settings/source并一致；首次policy不调用依赖已有policy的
CurrentSingleOwnerParticipantsProvider，不凭空构造actor权限事实。

50576 已 exit 0：身份事务片全量mypy零错误，已允许Luna写Application publisher。
Root新增 `policy_publication_authentication_composition.py`，要求精确Session authenticator，
委托真实身份事务，并在事务内重复成功后端的authenticate（含CSRF），不信任缓存身份。
96127 初次unit因pytest保留参数名request发生collection错误，改candidate后77799 exit 0：
5 passed（0.83s）；96042 exit 0：增量mypy零错误。该新composition全量检查尚待publisher
片稳定后统一执行，不以50576替代。
42088真实PG首轮exit 1：1 failed（304.84s），测试视图的settings属性覆盖DRF settings，
导致FORMAT_SUFFIX_KWARG/EXCEPTION_HANDLER AttributeError；尚未达到认证业务验证。
8文件hash比较保留在`var/evid07-policy-auth-source-comparison.json`；87860清理exit 0，
public_base_tables=0。测试属性改为publication_settings后，14914复跑中，日志
`var/evid07-policy-auth-postgres-final.txt`，新快照`var/evid07-policy-auth-final-source-before.json`。
生产认证逻辑没有为该测试失败放宽。

14914 后续 exit 0：真实Session/CSRF身份事务测试1 passed（67.27s），8个选定文件hash
全部一致，`var/evid07-policy-auth-final-source-comparison.json`；清理exit 0，结果
`var/evid07-policy-auth-final-cleanup.txt`。这证明生产身份事务在实际Session/PostgreSQL上的
资格检查与事务回滚，不代表policy HTTP发布、完整owner authority或生产验收完成。
Root新增 `policy_publication_binding_composition.py`，强制同alias PostgreSQL外层事务，
精确读取BindingV2并核对allocation请求人与行用户均匹配可信requester，再返回永久绑定。
不接受客户端直接指定owner scope，不将旧root TTL视为当前权限；tenant/owner仍由配置供给。
63512 exit 0：5 passed（0.63s）；Black/isort/Ruff通过。77415增量mypy已exit 0、零回退，日志
`var/evid07-policy-binding-mypy.txt`。新请求/绑定composition全量待Luna publisher稳定后统一
执行，不能复用此前全量结果。

Root新增 `single_owner_policy_publication_composition.py` 与 Core
`bound_single_owner_policy_publication.py`：真实认证事务包围exact Binding解析、内部publisher
与末尾绑定/配置重读。policy_id由真实user ID+幂等键派生，policy_version由规范化Binding
ID/version/hash派生；同键换binding保留policy ID但改变版本，由持久链冲突拒绝。
客户端命令不含user/owner/tenant/TTL或account scope。末尾还检查policy当前性，过期则回滚。
11806首批8单元通过；补末尾过期边界后62346 exit 0：9 passed（0.72s），日志
`var/evid07-bound-policy-unit-final.txt`。这些Core单元隔离publisher，不证明真实ledger发布。
67471首轮两生产文件增量mypy零错误；末尾当前性改动后24470复查中，日志
`var/evid07-bound-policy-mypy-final.txt`。Luna publisher仍在实现/完善最终时钟和来源复读，
统一全量与真实完整发布PG尚未执行，不能将当前接线计作EVID-07退出门完成。

24470后续exit 0：Core末尾当前性检查的两文件增量mypy零错误。
Root已准备 `test_bound_policy_publication_postgres.py`：真实Session创建永久账户后调用完整
Core与policy仓储，验证重放、不同key同scope冲突、同key换Binding冲突，以及append后
staff资格撤销/来源缺失的整笔policy回滚。仅ConfigCenter值读取是显式fixture边界，
该测试不宣称真实配置库或生产profile验证；尚未执行，等待Luna生产冻结。
另将仓储append统一为scope锁→policy-id锁，防止修订/撤销绕过publisher的范围排他。
新增显式scope锁/append隐式scope锁双模式PG用例，待统一验证；84750增量mypy已exit 0。
Luna正在完成publisher最终时钟/来源复读与单元验证，统一全量门禁尚待执行。

7140 exit 0：publisher、Core、身份/绑定composition、身份事务和scope读取/锁联合
75 passed（2.66s），日志`var/evid07-policy-publisher-combined-unit.txt`；选定6文件
Black/isort检查通过。Root已通知Luna生产冻结，基于当前16文件hash启动真实PG联合验证
99849（完整创建→发布链及显式/append两模式scope锁），日志`var/evid07-bound-policy-postgres.txt`，
快照`var/evid07-bound-policy-source-before.json`。结束后必须比较hash并检查测试库清理。
统一全量mypy2412运行中，日志`var/evid07-policy-publisher-full-debt.txt`；尚不能记为通过。

Root在生产冻结期间补 `test_single_owner_policy_api.py`：精确binding三字段、拒绝客户端
user/owner/tenant/account/policy/TTL/status/source注入、匿名JSON403契约。
26334 exit 1：预期red是尚无`single_owner_policy_api_views`模块的collection错误，
不是业务断言结果；日志`var/evid07-policy-api-red.txt`。生产API与路由尚未实现。
99849/2412复查仍live，继续原进程，不因暂时无日志重启。

2412 后续exit 0：发布器/Core/composition统一全量mypy零错误。Luna正式交接两文件，
33项publisher单元、scopedmypy/format通过，已包含Root联合75项，不重复累计。
Root新增正式`/api/account/authority/policy/publish/`（api_urls），Session-only、JSON-only，
只收binding三字段和显式Idempotency-Key，返回policy及authority_granted=false；环境按
已有创建入口的服务端settings-module约定选择，不允许客户端决定alias/environment。
69770 exit 0：API基础15项通过（0.64s）；93275初次两文件增量mypy零错误。
复核确认已有AccountOwnerAssignment异常继承ValueError而非全局Agom异常，新增显式映射：
冲突409，来源不可用/完整性失败503。新增真实路由解析和6类异常映射单元后84716运行中，
日志`var/evid07-policy-api-unit-final.txt`；映射后scoped复查输出
`var/evid07-policy-api-mypy-final.txt`。9343全量在映射补丁前启动，须待最终源码稳定后复验，
不能以该运行替代最终API门禁。99849原PG仍运行，选定16文件保持冻结；API新增文件/路由
不在原PG的验收范围内，后续须使用正式APIView做真实HTTP集成。

84716 exit 0：API 22 passed（8.80s）；64774 exit 0：最终API两文件增量mypy零错误。
99849终态exit 1：1 failed/2 passed（802.61s）。显式/append隐式scope双连接锁测试均通过；
完整发布case已通过首次publish与exact replay，随后在预期scope冲突处因测试视图只捕获
AgomTradeProException、漏接ValueError派生的AccountOwnerAssignmentConflict而失败。
16文件hash全部一致，`var/evid07-bound-policy-source-comparison.json`；清理exit 0、表数0。
测试视图补齐三种明确业务异常，不改生产冲突拒绝行为。新增正式APIView真实Session
组件 `test_policy_publication_api_postgres.py`，覆盖成功/重放/409/503和客户端字段拒绝；
ConfigCenter值仍为明确fixture边界，不是生产配置库验收。
64466正在串行跑修复后的Core发布case与正式API case，日志
`var/evid07-bound-policy-postgres-final.txt`；19文件快照
`var/evid07-bound-policy-final-source-before.json`。结束后须hash比较及清理检查。
9343已exit 0全量零错误，但因启动后曾补API异常映射，已启动最终稳定源码全量复验，日志
`var/evid07-policy-api-full-debt-final.txt`，尚不能宣称最后一轮完成。

59807 exit 0：架构扫描3122文件、7项边界规则、零违规，日志
`var/evid07-policy-publication-final-architecture.txt`。治理registry检查exit 0：v83、49 units、
45 paths、零违规，日志`var/evid07-policy-publication-final-registry.txt`；EVID-07仍sole focus。
64466真实发布/API与53976最终mypy最近复查仍live，未重启。
后续缺口只读复核：ReceiptV4期限min包含旧allocation/root/physical TTL，不能把其用于
长时间后首次审批。新版本应封存永久Binding与当前Reobservation，保持旧V4/旧哈希读规则；
Luna当前只读梳理receipt/subject的最小字段变化，尚未写新版本或授予任何权限。

续跑核实应用 Goal 为 active；admin/User ID 1 的既有明确指定继续有效。
53976 exit 0：上一轮完整 mypy 为零错误。64466 exit 1：1 passed/1 failed（443.10s）；
Core 发布事务完整 case 通过，正式 API 在额外字段拒绝路径触发 DRF ValidationError
列表无法构造 ReturnDict 的错误。19 文件哈希一致，比较记录
`var/evid07-bound-policy-final-source-comparison.json`；清理 exit 0，public base tables 为 0。
修复 serializer 自定义错误为字段字典，补齐错误读取和 malformed payload 的测试；
31569 exit 0，API 27 passed，日志 `var/evid07-policy-api-validation-unit.txt`。
修复后 scoped/full mypy 与正式 API 的单独真实 PG 回归继续运行，日志分别为
`var/evid07-policy-api-validation-mypy.txt`、`var/evid07-policy-api-validation-full-debt.txt`、
`var/evid07-policy-api-validation-postgres.txt`；未完成结果不计作通过。
Luna 已获限定四文件的 ReceiptV5/SubjectV5 Domain 与单元测试任务；旧 V4 保持原语义。
新版本用永久 Binding 与当前 Reobservation，期限允许缩短但不得超过当前 policy/proof。
这仍是本地实现与验收，未晋级 EVID-07，也未写入生产权限或代替真实人工审批。

30037 exit 0：serializer 修复后的全量 mypy debt ceiling 为零错误；69523 exit 0：
对应生产 API 文件增量 mypy 为零回归。Black、isort、Ruff 均通过。正式 API 单独真实 PG
回归 79332 的数据库后端仍为 active，继续等待原 handle，不以安静输出重启。
V5 后续路线按退出门拆为：先完成 ReceiptV5/SubjectV5 的纯 Domain 与旧哈希隔离；再新增
EvidenceV5 与 OwnerTenantAuthorityV3，不能让 V4/V2 reader 接受新版本；随后独立落 codec、
append-only model/migration/repository、Application current/revocation、真实 Session 组合和 typed
scope V3；最后串行执行迁移、原子 append/replay/rollback、跨版本替换拒绝及完整认证 owner-scope
PostgreSQL 验收。每一片只在自身证据通过后进入下一片，EVID-07 保持 active。

79332 exit 0：正式 policy API 的真实 Session/CSRF PostgreSQL 用例 1 passed（263.04s），
覆盖严格输入400、首次发布200、exact replay、scope冲突409及来源撤销503。19个冻结文件
hash全部一致，`var/evid07-policy-api-validation-source-comparison.json`；清理exit 0、表数0。
封存 active 检查点
`docs/testing/evid07-authenticated-policy-publication-checkpoint-2026-09-11.json`，明确 ConfigCenter
仍为测试 fixture、未激活生产配置、未创建 assignment/approval/authority。registry v83 再检
49 units、45 paths、零违规；该检查点不晋级 EVID-07。

Luna 已交接冻结 ReceiptV5/SubjectV5 两个 Domain 与两个单测文件。Root 首轮新旧兼容复核
17656 exit 0：125 passed（15.01s）；Root 单独 V5 复核为 58 passed，增量 mypy 两文件零回归，
Black/isort/Ruff 通过；31135 exit 0：架构扫描3124文件、7规则、零违规。
覆盖门禁5693 exit 1：ReceiptV5 70.6%、SubjectV5 86.6%、合计77.0%，未达到每个Domain
line>=90%的仓库目标，因此本片不封存、不晋级。已将精确 missing branches 回派 Luna，限定只补
两个 V5 测试文件，不得降低阈值、加 pragma、删除分支或放宽业务不变量。55808 全量 mypy
仍在原 handle；其结果只证明当时源码，测试补齐后仍须按最终稳定源码复验。

覆盖补强仅改两个测试文件，生产 Domain 未变。最终 V5 coverage 84 passed：ReceiptV5
99.4% line、SubjectV5 93.5% line、合计97.1%；新旧兼容151 passed，V4 golden hashes及旧拒绝
语义保持。55808 exit 0：全量 mypy debt ceiling 零错误；Black/isort/Ruff/py_compile通过。
封存 active 检查点
`docs/testing/evid07-reobservation-backed-v5-domain-checkpoint-2026-09-11.json`，SHA-256
`12c1db54501bdd4d96af2e070e7823dc1c3803de7b19a66353734796d619870c`；registry v83
再检零违规。该片只有纯 Domain 合同，尚无 durable reobservation/V5 ledger、EvidenceV5、
AuthorityV3 或 scope V3，因此 EVID-07 不晋级。

下一实现依赖已经核实：`CanonicalAccountOwnershipReobservationV1` 当前只有 Domain/codec，
没有 durable model/repository。ReceiptV5 不能把嵌入 JSON 当作未经父项复核的闭世界事实；
先补同 alias append-only reobservation ledger 和 exact/current parent validation，再进入
ReceiptV5/SubjectV5 persistence、EvidenceV5 与 AuthorityV3。

已将 durable reobservation ledger 作为下一有界 writer 片交给 Luna：限定 Application ledger
contracts/use cases、Infrastructure record codec/model/repository/composition、0060 migration、模型注册
和对应测试；禁止改 V5 Domain、旧 V4/V2、Core、policy/authority/Research/registry/docs。要求强父项
约束、同 alias 私有 UOW、完整 record/ledger seals、first-winner replay、historical exact PIT、current
Binding/PhysicalV2 head 复核及外层 rollback。Root 保留串行真实 PG、全量门禁与最终治理封存。

该 writer 片现已完成并由 Root 修复/验收。Luna 对具体 diff 指出 record envelope 缺少 seals、
future winner 未拒绝及异常体系未接入三项 P1；修复后 persisted contract 封存完整 Domain payload、
identity/content、record/ledger seals，已有 winner 必须满足 `recorded_at <= cutoff`，异常接入
`core.exceptions`。新增 append-only `CanonicalAccountOwnershipReobservationV1Model`，BindingV2 与
PhysicalV2 均为 `PROTECT` ForeignKey，未引入 OneToOne 或 predecessor/head 语义；`0060` 精确依赖
`0059`。repository 在同 alias 私有 UOW 中按 BindingV2→PhysicalV2→re-observation 锁定，使用现有
闭世界 repositories 恢复父证据，并在 proof 自身 `recorded_at` 证明 PhysicalV2 当时 logical head。
historical exact 只应用 `recorded_at <= as_of`，current Application reader 另行验证 proof TTL 与当前
PhysicalV2 logical head，二者不混用。

Core 已将 raw/source/PhysicalV2/re-observation append 置于原 `account_creation_transaction` 外层事务内。
最终聚焦测试 26 passed（154.69s）；专用 loopback PostgreSQL 2 passed（214.97s），覆盖 `0060`
apply/reverse/reapply、真实认证创建后的首次 durable append、exact replay、同一 Binding 的后继
re-observation、Physical successor 后旧 proof 的 historical exact 回读、错误 requester 拒绝和四 ledger
外层 rollback。测试库清理后 public base tables=0。7 个生产文件增量 mypy 零回归，全量 debt ceiling
0 errors，Black/isort/Ruff 通过，架构扫描3129文件/7规则/0违规；既有 policy/auth 19文件冻结哈希
全部未变。封存 active 检查点
`docs/testing/evid07-durable-ownership-reobservation-ledger-checkpoint-2026-09-11.json`，SHA-256
`fc579aa729af977c1bf8f83038f9ea081efd71d90c4cbc9b4e2392c7a680a372`。
本片未部署、未激活 ConfigCenter、未产生 assignment/approval/authority/交易；也尚未覆盖该新 ledger
自身双连接锁等待。下一片进入 ReceiptV5/SubjectV5 durable persistence，随后 EvidenceV5、AuthorityV3、
scope V3、revocation 与完整认证 PostgreSQL 图；EVID-07 继续 active，不晋级生产退出门。

ReceiptV5/SubjectV5 durable persistence 现已完成本地有界验收。新增 Application exact/current/first-winner
合同、两类严格 codec 与完整 record/ledger seals、append-only 双模型/仓储及 `0061`；Receipt 将 PolicyV1、
永久 BindingV2、durable ReobservationV1 作为 `PROTECT` 父项，Subject 将 exact Receipt/Binding/
Reobservation 图封存，旧 V4/V2 reader 未扩宽。Luna 只读复核发现并由 Root 修复父 FK 替换漏检、错误
alias 异常泄漏和 policy successor 点时竞态：Receipt 先取得与 Policy writer 相同的 identity advisory lock，
所有父锁加入 id/version/identity/content selector；Policy historical head 只纳入 `persisted_at <= as_of`
的当时可知记录，因此后来持久化的 backdated successor 不改写旧 Receipt parent proof。

稳定源码聚焦 unit 168 passed（63.17s）；专用 loopback PostgreSQL repository 2 passed（512.59s），
同一隔离 schema 覆盖 replay/successor/historical/future、第二连接 lock timeout、倒签 knowability、父 FK/
payload/scalar/seal tamper、append-only 与错误 alias。`0061` migration apply/reverse/reapply 的既有稳定结果
为 1 passed（279.08s），其模型/迁移源码此后未变；最终清理 public base tables=0。11 个生产文件增量
mypy 零回退、全量 debt 0 errors，Black/Ruff、无迁移漂移、架构3138文件/7规则/0违规、61项 freshness、
治理 baseline v220 与 registry v83 均通过。封存 active 检查点
`docs/testing/evid07-reobservation-backed-v5-ledgers-checkpoint-2026-09-11.json`，SHA-256
`b8cff0856af0e88847b02ae14f3033a98b46ec536dc2b91c9f7b64b8fe80114c`。
该片未部署、未激活 ConfigCenter、未创建生产 assignment/approval/authority/scope 或交易；下一片严格
进入 EvidenceV5，再做 AuthorityV3、typed scope V3、revocation 与完整认证 PostgreSQL 图。EVID-07
继续作为唯一 repository focus，不晋级 EVID-01/02。
## 2026-09-11：EVID-07 EvidenceV5 durable ledger 检查点

在 ReceiptV5/SubjectV5 durable graph 之上新增 EvidenceV5 的 immutable Domain root、Application
approve/exact/current 用例、严格 codec、record envelope、append-only Django model/repository 与
schema-only migration `0062`。EvidenceV5 只接受 exact SubjectV5，并封印当前 single-owner policy、
同一 staff owner 的 claimant/approver 角色、认证 actor-source V3、account/underlying 双 mapping；
`activation_available=false`、`must_not_execute=true` 保持固定。

[机器检查点](../testing/evid07-evidence-v5-ledger-checkpoint-2026-09-11.json)记录冻结源码 97 项 V5
unit、109 项 V4 兼容、1 项实际 PostgreSQL repository 与 1 项 migration 往返。实际 PG 验证
SubjectV5/actor-source 双父 FK、root first-winner/replay、expired historical exact、双 head、未来
cutoff 拒绝、append-only、payload/record seal 篡改闭锁；专用测试库清理后 public base tables 为 0。
7 个生产文件增量 mypy 和全量 debt 均为零错误，架构 3143 文件/7 条规则、治理 v220、61 个
freshness surface、active registry v83 均为 0 violations。

该片没有 authenticated same-alias composition、AuthorityV3、typed scope V3、revocation 或完整
owner-scope PostgreSQL 图，也没有部署、生产写入、人工审批回执或权限激活。下一片先接 EvidenceV5
composition，再按上述顺序继续；`EVID-07` 保持唯一 repository focus 和 `active`。

## 2026-09-12：EVID-07 authenticated owner-scope V3 repository closure

EVID-07 的 repository 退出门已完成。真实隔离 PostgreSQL 验收使用 Django `admin`/user_id=1、
Session/CSRF 和服务端发布的身份事实，贯通 raw actor source、canonical account、永久 Binding、
ownership re-observation、single-owner policy、ReceiptV5/SubjectV5/EvidenceV5、AuthorityV3 与
Research request-local scope V3。最终用例 1 passed（3214.98s），同时拒绝其他用户、错误 tenant、
V2 command 替换、客户端 `mode` 注入以及撤销后的再次读取；清理后 public base tables=0。

第二次失败运行还暴露并修复了 Research Evidence repository 在非 default alias 上调用 Django
uniqueness validation 时错误查询 default 数据库的问题。AuthorityV3 repository 随后按治理上限拆分，
主文件从 1334 个非空行降至 1109 行；相关 64 项回归通过，8 项显式 PostgreSQL 环境用例跳过。
最终全量 mypy debt 为 0，架构扫描 3154 文件/7 规则、治理 baseline v220、62 个 freshness surface
和 registry v84 均无违规。闭环证据见
[EVID-07 closure](../testing/evid07-authenticated-owner-scope-v3-closure-2026-09-12.json)，SHA-256
`e93ea02b35817a1a590c561d56b539c302b5c5a424626d1640a759d476cf1303`。

该完成状态只代表本地 repository 实现和隔离数据库验收。它没有创建生产 owner assignment、登录、
人工审批、执行权限、数据质量豁免或观察窗口。repository focus 已释放；按既定顺序继续 DATA-02 的
生产只读预检和具备真实输入的受控批次，再收集 EVID-01/02 的候选绑定审批证据，之后进入 AUD-03、TAR-05。

## 2026-09-15：EVID-09 生产候选与镜像回滚绑定复核

EVID-09 的三组隔离 PostgreSQL 测量、`f121000` 上的 27 阶段真实生命周期及独立六项恢复证据，
仍按 [实施记录](evid08-facade-write-performance-remediation-2026-09-13.md#20-第三组最终候选-postgresql-测量与剩余退出门)
与既有原件保留，不改写原观察时间。2026-09-15 的 DATA-12 代码升级后，实际生产 web
为 `891c40c57` / `20260915110952`、镜像
`sha256:554f816b6dd2a7155742d3260f1df3eab94864de7aec47c0e67ad5d5738c164d`；
容器 `running`、restart 0。`main@188bad8d6` 的后续文档合并不是另一部署。

[只读镜像绑定检查点](../deployment/evid09-rollback-binding-checkpoint-2026-09-15.json)
确认历史优化镜像 ID `sha256:b288b16a…` 和旧 pre-optimized ID `sha256:2ec2969b…`
已不可在该主机 inspect；保留的 EVID-09 兼容回滚标签指向 `6760c9aa` 的
`sha256:f5647b6d…`，直接上一版 web 标签则指向 `ba1605fa` 的 `sha256:d407e93e…`。
因此历史 seal 的“两个兼容镜像 pinned”不能当作当前 `891c40c57 → f121000` 的可执行
回滚计划，也不能从标签存在推导 `891c40c57 → 6760c9aa` 对现有数据安全。

本轮只执行 SSH `docker image inspect` / `docker images` / `docker inspect`；未改生产、未回滚、
未 restore、未重启。EVID-09 继续 `active`，唯一 repository focus 不变。下一步在任何 live exercise
前绑定精确现行/目标/恢复镜像与 release、核对备份及 Authority/Publication/Catalog 保留基线、
健康和停止线、TUI-02 观察重置影响与单一所有者对该 live rollback 的精确授权；无法满足时
保持 DEFER。DATA-02、EVID-01/02、AUD-03、TAR-05 的独立退出门不因本检查点改变。

## 2026-09-15：EVID-09 当前候选保护基线与新 current 漂移

在现行 891c40c57 / 20260915110952 healthy web 上，远端确认 current symlink、
Git commit、web image/container 后，使用 stdin-only docker exec 在
REPEATABLE READ READ ONLY PostgreSQL 快照复用旧指纹算法。四条 Authority 根
的 content hash 与 canonical payload hash、零撤销均逐项等于 2026-09-14
生产基线。14 条 Publication policy 与三组 Catalog 的 all-persisted-fields SHA
则不相等；10 条活动 policy 的业务字段及 identity 精确等于旧基线，三组 Catalog
Domain 值等于当前 reviewed projection，且四份治理投影在 f121000 → 891c40c57
间的 Git diff 为零。观察到 updated_at 更新至 2026-09-15，符合同步/重激活
路径；但仅凭这一点不得把全部字段摘要漂移称为“无变化”。

四个 published-current 元数据中，Financial/Price/Quote identity 未变，
market.news 已于 2026-09-15T03:00:32Z 真正发布新 current
584dfaa8-6f2b-596d-8866-4e5f1b2daa01，不能套用 2026-09-14 的
四项恒等基线。现有生产备份 postgres-20260915-051628.dump 的
154912289 bytes 与 SHA 0a1210ab…f7250a 已再度只读核验，创建时间在
News 新 current 之后；它未做 restore 验证。精确来源、摘要、差异与停止线见
[当前候选只读保护基线](../deployment/evid09-current-candidate-preservation-readonly-2026-09-15-891c40c57.json)。

本次没有业务 DML、远端诊断脚本落盘、容器重启、live rollback 或 database restore。
EVID-09 保持唯一 repository focus 且仍 active：先证明兼容目标镜像对四条
严格 policy 与新增 News current 的实际可读/可恢复性，绑定现行/目标/前进恢复
镜像和 TUI-02 重置代价、停止/恢复线及精确授权，之后才可考虑受控 live
exercise。该基线不能关闭 DATA-02/EVID-01/02/AUD-03/TAR-05 的生产门。

作为静态筛查，兼容目标 6760c9aa 与当前 891c40c57 的 Account/Data
Center/Config Center migration 目录、选定 Publication model/read/policy
文件及四份 Catalog/Policy 治理投影，精确 git diff --exit-code 为 0。
这只排除了所列范围的源码/迁移漂移；并未在含今日 News current 的隔离
恢复库上运行目标镜像，也不构成 live rollback 的授权或通过证据。

## 2026-09-15：EVID-09 现有备份的本机隔离验证入口

按 backup-vps-postgres 的 download-latest 只下载了已经存在的
postgres-20260915-051628.dump；VPS 没有创建新 dump、prune 或 restore。
本机文件位于 Git 忽略的任务专用目录，大小 154912289 bytes，SHA-256
0a1210ab…f7250a 与远端、同名 sidecar 和部署证据一致。远端与本机 PostgreSQL 16
的 pg_restore --list manifest SHA 同为 a143a55f…9021f564，TOC 有 7569 项。
[下载和隔离入口证据](../deployment/evid09-existing-backup-local-isolation-preflight-2026-09-15-891c40c57.json)
记录了操作边界与目标。Docker Desktop 已在本机启动；拟用的唯一一次性目标
为容器 evid09-compat-pg-891c40c57-20260915、库
evid09_compat_891c40c57，两个目标当前均不存在。

备份技能明确要求 owner 在 restore 前确认精确目标，因此这轮仅做归档下载、
hash/manifest 读取和目标不存在的 preflight，不执行本机或生产数据库 restore。
收到 owner 对上述一次性本机目标的显式确认后，才能在隔离库上验证兼容源码/
镜像读取四项严格 policy、四条根和今日 News current；即使隔离验证通过，
live image rollback 仍需另外绑定现行/目标/前进恢复与真实停止线。
EVID-09 维持 active，仓库唯一焦点不变。

同一 preflight 还只读审计了未纳入现行候选判断的历史 v9 隔离原件：
2026-09-15 02:37–02:49 UTC，在上一候选 ba1605fa 的旧 dump 克隆库中，
ba1605fa → 6760c9aa → ba1605fa 三阶段技术切换、HTTP health 200、
deployment/migration check 0 与 typed application reader 均真实通过，
生产身份未变、owned cleanup 已核验。原件 SHA eae558bf…d7071，
但原报告的 compatible_rollback_gate_passed 明确为 false。此技术
演练可以指导新候选的测试操作，不证明 891c40c57 的今日 News current
兼容，也不能跳过新 dump 的隔离验证或 owner 对本机 restore 目标的确认。

最后独立核对 f121000 已通过 27 阶段真实生命周期的优化代码到现行
891c40c57：Account、Simulated Trading Source V2、共享 immutable read
snapshot 及所列聚焦测试范围的 git diff --exit-code 为 0。
[当前候选保护基线原件](../deployment/evid09-current-candidate-preservation-readonly-2026-09-15-891c40c57.json)
记录了精确范围。这保留旧生命周期的 source relevance，避免仅因 DATA-12
后续部署就误判 EVID-09 实现源码漂移；但不生成新的现行候选生产运行时间，
也不补兼容镜像 rollback 退出证据。

## 2026-09-15：EVID-09 精确获批的本机 post-News 归档 restore

项目所有者在本任务中明确确认仅将已核验 dump 恢复至本机一次性容器
`evid09-compat-pg-891c40c57-20260915` 的库
`evid09_compat_891c40c57`。执行前重新核对本机 SHA-256
`0a1210ab…f7250a`、sidecar、容器/卷不存在及目标库 public 表为零。
PostgreSQL 16 容器以 `network=none`、零端口和只读归档挂载运行；
`pg_restore --no-owner --no-acl --exit-on-error` 的真实退出码为 0，
只写入该精确克隆库。写后在 `REPEATABLE READ READ ONLY` 中得到
561 张 public 表、511 条 Django migrations、四条 committed Authority 根/
零撤销、14 条 policy（10 活动）、三组 Catalog 10/15/10；
四条已发布 current 中的新 `market.news` ID/hash/03:00:32Z 与现行
生产只读检查点精确匹配。结构化来源与非生产边界见
[本机隔离 restore 检查点](../deployment/evid09-local-isolated-postnews-restore-2026-09-15-891c40c57.json)。

现有兼容镜像 `6760c9aa` 已以只读 SSH 流完整重导至本机，远端
`docker save`、本机 `docker image load` 均退出 0；首次中断导入造成
本机 missing snapshot 的失败已单独保留，损坏标签只在本机删除。
镜像可启动 Python，app 容器只读根加日志 tmpfs，共享隔离 PostgreSQL
容器的无网络 loopback，`default_transaction_read_only=on` 已核实。
完整 Django system check、`migrate --check` 及新 News current 的
Published Query 分别持续约 55/46/35 分钟，进程活跃但无最终结果；
达到本机有界等待线后，仅停止任务 app 容器，三个命令没有自然通过
退出码，不宣称目标 Django runtime 兼容。停前再次 READ ONLY 核对
四根/零撤销、10 活动策略与新 News current 精确匹配；app 临时容器
已移除，PG 容器已停止，专用卷与原 dump 均保留，可恢复复核。
生产没有 restore、重启、业务 DML、live rollback 或 TUI 观察重置；
EVID-09 继续 active，受控 live rollback 的镜像三元组、停线、TUI 代价
和精确授权仍独立缺失。结构化检查点附同名 SHA-256 sidecar。

## 2026-09-15：EVID-09 当前／目标／前进恢复镜像只读绑定

本轮以既有 VPS 用户／密码环境建立只读 SSH，会话没有执行部署脚本或生产写入。
2026-09-15T10:34:02Z 复核 production current symlink 指向
`source-20260915110952`，Git/manifest/运行中 web/OCI 均为
`891c40c57` / release `20260915110952` / image
`sha256:554f816b…c164d`；web 为 running、restart 0。当前 379 字节
manifest mode 0444、SHA-256 `b0b58b74…8b6bb6`，原始
`agomtradepro-web:20260915110952` 标签仍指向同一 image ID，故该
留存镜像和 release 可作为**前进恢复身份**绑定，但恢复动作尚未演练。

目标 `source-20260914021633` 的 379 字节 immutable manifest 仍在，
SHA-256 `b5fcfa71…54167`，记录 `6760c9aa` / image
`sha256:f5647b6d…dda7bf86fd`。其原始 `agomtradepro-web:20260914021633`
标签已消失；仅保留的 `agomtradepro-evid09-compatible-rollback:20260914021633`
别名与 manifest 的 image ID/OCI 精确相等。因此三方**身份**已绑定，
但目标 manifest tag 尚不能直接由 Compose 解析；任何 retag/切换必须进入
另行批准且精确核验 ID 的 live action envelope，不能由只读 preflight 代做。
[三元组 preflight 原件](../deployment/evid09-current-target-forward-binding-preflight-2026-09-15-891c40c57.json)
及 sidecar 记录远端 manifest hash、镜像标签/ID、停止线和无生产 mutation。

目标镜像在 owner 批准的 post-News 本机 clone 上的 Django system、迁移只读
检查和 `market.news` Published Query 仍缺自然通过退出码。上一轮单进程
`django.setup()` 约一小时也未收敛，任务 app 容器已移除；PG 容器停止，
已恢复的专用卷与原 dump 保留。目标技术兼容不能由 source diff、历史旧 dump
技术切换或当前镜像身份推定。TUI-02 当前 `2/10 DENY`、首样本/eligible 为 null；
切到旧 OCI 必然造成候选漂移，所有旧候选门和观察不得继承，旧 release 的
host-only protected query env 亦未核验。先取得目标镜像对新 clone 的真实应用
读结果、解决目标 tag 缺口、再做最新数据/备份/health/TUI 停线核对并取得
精确 live 授权；任何条件缺失保持 DENY。未执行 live rollback、前进恢复、
数据库 restore、生产重启或业务 DML，EVID-09 仍 active。

## 2026-09-15：EVID-09 目标 release 的只读 Compose／provenance DENY

沿用只读 SSH，在精确 `source-20260914021633` 上读取 `WEB_IMAGE` 并运行
`docker compose ... config --images`：dry-run 退出 0，却在四处解析出
`agomtradepro-web:20260914021633`，没有采用保留的兼容别名。前一三元组
检查点已确认该原始标签不可 inspect；Compose 配置能展开不等于镜像可用。
当前候选发布脚本 `scripts/remote_build_deploy_vps.py` 的 production SHA 与
本地 canonical LF SHA 同为 `90aa9961…393a9`，本地原始 CRLF 字节 SHA
`f5821412…27990e` 的差别仅是换行；`891c40c57→HEAD` 源码 diff=0。
该真实脚本在任何 deployment mutation 前强制要求 manifest 的
`agomtradepro-web:<release>` 原始标签可 inspect 且 ID/OCI 精确匹配。
本轮**未执行整个 verifier**；由已缺失标签与源码契约推断，当前标准
目标 release preflight 会在 mutation 前 fail-closed，不能靠别名或
`--env-file` override 跳过。

另以 `stat` 只读核对：目标旧 release 的
`deploy/prometheus-query.env` 不存在，现行 release 的同名 host-only env
为 mode 0600、127 字节；没有读取或输出凭据。这说明旧 OCI 目标不能
继承现行 TUI-02 protected HTTPS query 验收，任何 live 切换前须独立
恢复并重新核验目标 release 的 host-only 配置。精确 command status、
source/hash、停止线与无 mutation 见
[目标 release DENY 原件](../deployment/evid09-target-release-compose-preflight-deny-2026-09-15-891c40c57.json)
及 SHA sidecar。EVID-09 仍 active，目标 post-News clone 上的 Django/
migration/News 自然通过仍缺；retag、env 写入、live rollback、生产 restore、
TUI 观察重置均未执行。下一步先取得不缩小范围的真实目标运行时结果，
再准备需另行精确授权的原始 tag 与 query-env 操作包。

## 2026-09-15：EVID-09 目标 OCI 在 post-News 本机 clone 上的运行时兼容实证

owner 本任务内明确允许重启本机 Docker Desktop。管理命令
`docker desktop restart --timeout 180` 因启动窗口到期退出 1；该超时不是引擎
终态，随后 WSL distro 列举退出 0，Desktop 的新管理会话进入 `running`。
重启时旧只读镜像 inspect 的 EOF 只表示连接中断。目标本机 OCI 镜像
`sha256:f5647b6d…dda7bf86fd` / revision `6760c9aa`、精确 PG 容器、
专用卷与 dump 重新 inspect/hash 均与先前已核验身份一致；没有再运行 restore。

只启动一个任务 app 容器，使用 `core.settings.production` 与本机临时生成密钥，
根目录只读、`/tmp` 和应用日志 tmpfs、零端口、共享已获批 PG 容器的
无外网 loopback。app 到 `evid09_compat_891c40c57` 的真实 PostgreSQL 会话
显示 `default_transaction_read_only=on`。先用 30 秒 faulthandler 栈快照
测量目标 `django.setup()`；快照从 Daphne/Twisted、业务模型等模块导入
持续移动，最终打印完成标记并自然退出 0，不再把导入耗时误判为库锁。
随后独立 `python manage.py check --deploy` 退出 0（一项本机 HSTS
`security.W004` 警告、一项既有 silenced warning），
`python manage.py migrate --check --noinput` 退出 0，且 app DB 会话仍只读。

最后目标镜像的 Application 读进程也自然退出 0：四条严格 active policy
的业务字段与 `governance/publication_policies.json` 精确一致，四个 immutable
`p2` identity 与 2026-09-14 preservation 原件逐个一致；
`market.news/current` 的 ID `584dfaa8…daa01`、hash `c71a4f36…63e8f`、
冻结覆盖 `11/11` 与现行候选及克隆复核匹配。真实读时 gate 为 `fresh`、
`must_not_use_for_decision=false`，Published Query 返回 11 条成员；此 freshness
只声明在实际读样本时成立，不把它外推成后续日期的决策授权。读后
`REPEATABLE READ READ ONLY` 再得 561 表、511 migrations、14/10 policy、
四根/零撤销及相同 News ID/hash。任务 app 无持久挂载，已停止移除；原 PG
容器已安全停止，专用卷、原 dump 和兼容镜像继续保留，可复核。
[本机目标运行时兼容检查点](../deployment/evid09-target-postnews-isolated-runtime-compatibility-2026-09-15-891c40c57.json)
及 SHA sidecar 给出逐项自然 exit、读值、只读边界与最终状态，明确取代上文
“目标 Django runtime 尚无自然结果”的时点性缺口。

这只解除 **post-News clone 上目标 OCI 的列明技术兼容未知**，不等于生产
live rollback / 前进恢复、DATA-02 决策 readiness 或 EVID-09 完整 exit。
目标 release 的原始 `agomtradepro-web:20260914021633` tag 与 host-only
protected-query env 在 VPS 上仍缺；标准 Compose/provenance 前置继续 DENY。
下一个门是最新只读再绑现行/目标/前进恢复三元组、备份及
Authority/Policy/Catalog/News preservation 基线，量化 TUI-02 现行 `2/10
DENY` 观察重置代价，形成精确 retag/query-env/停线/恢复动作包并取得
owner 对 **live image rollback** 的另行授权；技术条件或授权缺一均不切换。
本轮没有生产 retag/env 写入、container 重建、database restore、live rollback、
TUI 观察重置或交易。EVID-09 仍是唯一 repository focus、状态 `active`。

## 2026-09-15：post-compat 生产动作前检仍 DENY

本机目标 runtime 自然通过后，再以已信任 host key 的只读 SSH 复核真实
生产绑定：现行仍是 `891c40c57` / `20260915110952`，运行 Web
image ID `sha256:554f816b…38c164d` 与 OCI revision 精确一致；
现行 `agomtradepro-web:20260915110952` 留存，作为前进恢复身份，
但前进恢复**尚未实际演练**。目标 `6760c9aa` / `20260914021633`
的 immutable manifest 与兼容别名同 ID/OCI；要求的原始
`agomtradepro-web:20260914021633` 仍不可 inspect，目标 release 的
host-only `deploy/prometheus-query.env` 仍不存在。现行 env 仅核验
0600/127 字节，未读取凭据。post-News dump 的远端 SHA 再核退出 0。

受信任公网 HTTPS 的四个只读停止线本轮为 health/db/ready `200 ok`、
decision-ready `503 blocked`，不是决策门解锁。TUI-02 现行候选仍
`2/10 DENY`、`first_retained_sample_at=null`、`eligible_at=null`；
`2026-09-29` 只属于现行名义观察终点，换旧 OCI 后不可继承旧 UAT、
cleanup、rollback 或观察，也不能凭空给替代候选指定 14 日终点。

源码核验还发现独立手动动作入口缺失：
`scripts/remote_build_deploy_vps.py` 仅提供 `fresh/upgrade`，内置
`rollback_deployment()` 是部署失败 trap，包含
`docker compose down --remove-orphans` 和 TUI registry 发布，不是
这次 EVID-09 可直接调用的受控 live image exercise。现行/目标
Compose 与 Caddyfile 源码 diff=0，也不自动修复 tag/env 缺口。
[post-compat 动作前检 DENY 原件](../deployment/evid09-postcompat-live-image-action-preflight-deny-2026-09-15-891c40c57.json)
及同名 SHA sidecar 固定此次命令事实和授权边界。

因此下一项安全仓库工作是独立、默认 dry-run、fail-closed 的受控镜像
演练入口及聚焦测试；在完成最新只读 preservation/backup/stop-line
复核和精确 owner 对生产 retag、query-env、服务切换、可接受停机及
TUI-02 候选重绑/重计时的另行授权前，不执行 live action。
不得借本机 Docker 重启许可或 clone restore 许可推导生产权限。
本次没有生产 retag、env 写入、Web 切换、数据库 restore、TUI reset
或真实 rollback/forward recovery；EVID-09 exit 仍 false。

## 2026-09-15：owner 授权后目标标签与受保护查询配置的有界修复

本轮新增独立入口 `scripts/evid09-controlled-image-exercise.sh`，默认
`--dry-run`，逐项核验现行 symlink、现行/目标不可变 manifest 的 SHA/0444/
身份、现行及目标兼容 alias 的 image ID/OCI、运行中 Web、现行查询文件
和留存 post-News dump SHA；原始目标 tag 或目标查询文件缺失则返回 DENY。
四项聚焦源契约测试和远端 `bash -n` 通过。未复用标准发布脚本的
`fresh/upgrade` 或其 `compose down --remove-orphans` 自动回退。

按本任务项目 owner 的授权，受信任 host key 的生产 dry-run 首次退出 1，
准确指出两项缺失；仅执行 `--repair-prerequisites`：先核对专用 alias 的
目标 ID/OCI，再复原 manifest 要求的原始 web tag 并重核身份；从现行
release 复制 host-only protected-query env 到目标 release，安装为 0600，
仅用 byte comparison 验证同源，不输出凭据。目标 Compose `config --quiet`
退出 0，后续远端 dry-run 退出 0；没有重建 Web/Caddy、移动 current、
restore PostgreSQL、业务 DML 或重置 TUI。新[修复检查点](../deployment/evid09-target-prerequisites-repair-2026-09-15-891c40c57.json)
及 SHA sidecar 是这次有界生产 mutation 的原件；上节 DENY 是修复前的
真实时点结论，保留不改写。

**live image exercise 仍 DENY。** 入口的 `--exercise` 分支在缺少真正
新鲜的 Authority/Policy/Catalog/News 保全、TLS/health/decision 503 停线、
受控 Web 切换与前进恢复实证绑定时显式拒绝，不把环境准备误称为完整
手动 rollback。TUI-02 仍绑定现行 OCI；一旦真的切换目标，旧观察和
UAT 不得继承，应重绑并重新取得真实首样本。EVID-09 保持 active，
生产数据库、交易与决策门禁都没有被本轮放行。

## 2026-09-15：目标镜像对新 News head 的生产只读隔离兼容

目标原始 tag/query env 已修复后，新的 `scripts/evid09_production_preservation_probe.py`
通过受信任 host key 的 SSH 流式运行于 VPS 主机，在 PostgreSQL 单次
`REPEATABLE READ READ ONLY` 事务中采集八组全字段 rowset 的 SHA/行数，
不传输或输出原行。首检在 `2026-09-15T15:48:06Z` 正确返回 `DENY_DRIFT`：
四根 Authority 的原 content hash 仍匹配、revocation 为 0、policy 14、
Catalog 10/15/10 不变，但 `market.news/current` 已于
`2026-09-15T06:15:10.4892Z` 发布新 ID `5713bdc5…773d`、hash
`aed230f1…5375` 和 12 个冻结成员。此前 post-News 本机 clone 仍是旧
ID `584dfaa8…aa01` / 11 成员，不能再充当生产新 head 的兼容证明。

为此形成[只读运行时动作前检](../deployment/evid09-target-current-news-readonly-runtime-action-preflight-2026-09-15-891c40c57.json)：
当前/目标/前进镜像和 dump 的远端 dry-run 再次退出 0，目标/现行 release
的 `DATABASE_URL`、`SECRET_KEY`、加密 key 仅经 SHA 比较同源；现行 Web
healthy。仅在目标精确 OCI 的临时容器中运行
`scripts/evid09_target_current_db_readonly_runtime.py`，共享现行 Web 的
network namespace，但零发布端口、无业务卷/镜像声明卷、只读根目录、
tmpfs 日志、已知外部 token 覆盖为空，并以 `PGOPTIONS` 强制 libpq
默认只读。首次探针在 Django `dictConfig` 前退出 1：镜像用户 UID/GID
1000 对 root 拥有的应用日志 tmpfs 无写权限。只调整**探针 tmpfs
属主**后，目标应用进程自然退出 0；DB 会话确认为默认只读、外层
repeatable-read/read-only 并在结束时 rollback。四项严格策略存在；
Application `get_current_publication` 精确读得新 ID/hash/12 coverage，
`get_published_market_news(limit=50)` 实际返回 12 条，本次读取为 `fresh`、
`must_not_use_for_decision=false`。该 freshness 只对
`2026-09-15T16:05:06.094210Z` 样本有效，不外推到未来 News 版本。

前后两份八组 rowset SHA 在 `15:48:06Z` 与 `16:05:49Z` 精确相等，
Authority 4/0、policy 14、Catalog 10/15/10、新 News head/12 成员保留；
临时容器已自动移除，现行 Web 仍 running/healthy 且 image ID/symlink
未变。HTTPS health/db/ready 仍 `200`、decision-ready 仍 `503`、
protected query 未认证仍 `401`；本轮未重新采集认证查询 200。
[生产新 News 只读兼容原件](../deployment/evid09-target-new-news-production-readonly-compatibility-2026-09-15-891c40c57.json)
及 SHA sidecar 明确隔离边界、两次失败与真实最终结果。

这关闭**目标 OCI 对本次新 News current 的生产只读 Application 兼容未知**，
不构成 live image rollback、前进恢复、TUI-02 重新绑定或 EVID-09 完整
exit。独立镜像入口的 `--exercise` 仍 fail-closed；下一步必须实现并测试
有界 Web 切换/前进恢复、动作前再查新 News 与保全/TLS 停止线，明确
TUI-02 candidate reset 的真实事件与留样起点，且不得继承旧观察。
没有生产 restore、业务 DML、Web/Caddy 重建、current symlink cutover、
交易或付费模型调用；EVID-09 保持唯一 repository focus、active。

## 2026-09-15：新 News 绑定保全、认证 HTTPS 与 Web Compose 语义前检

先把保全探针从固定 11 成员本机 clone 预期改为**显式三元组绑定**：
News publication ID、publication hash、member_count 必须同时给出且格式
合法；旧默认仍 fail-closed。六项聚焦测试验证新 head 精确匹配才通过、
旧默认和成员数漂移均拒绝。此次三元组来自上节目标 OCI 的生产只读兼容
原件，而非自动取一个“latest”来放行。最终格式化源码经已知 host key
的 SSH stdin 流式复采，`2026-09-15T16:28:58.173315Z` PostgreSQL 单次
`REPEATABLE READ READ ONLY; ROLLBACK` 得到 Authority 四根、零撤销、
14 policy、Catalog 10/15/10 与当前 News/12，八组 rowset SHA 全部和
上次前后基线一致，退出 0；下一次 News 自然推进即要求新目标 OCI 兼容
证明和新鲜采样，不能沿用此次 PASS。

新增独立受保护 HTTPS 停线探针只在 VPS 内存中读取 root-only 0600 的
`PROMETHEUS_QUERY_USER/PASSWORD`，不在进程参数、输出或本机文件中
放凭据，并使用默认 TLS 信任。`2026-09-15T16:29:02.755521Z` 的实际
未认证 query `401`、认证 `200/success`、留存 `web:8000 up=1`，
health/db/ready `200`、decision-ready `503`，退出 0；决策门没有清除。

新增 Web Compose 语义前检在 VPS 上分别只读渲染现行/目标的 Web 配置，
只规范化**镜像 tag 和只读 release manifest 挂载源**。两份规范化配置
SHA 同为 `0819d4dc…d68cb`，差异路径为空，七项启动时写入开关全为
`0`；未输出 Compose scalar 或 secret，没有改变容器。三项聚焦测试
验证其他环境值、卷或启动时写入开关漂移会 DENY。
[最终只读转场门禁原件](../deployment/evid09-fresh-readonly-transition-gates-2026-09-15-891c40c57.json)
及 SHA sidecar 固定上述源码 SHA、真实观察时间和仍未动作的边界。

这只关闭动作前的**本次**保全、认证 HTTPS 和 Web 配置隐含漂移未知；
它不是独立可执行的 live Web-only switch/forward recovery，也没有
重新绑定 TUI-02。现有 `--exercise` 继续显式 DENY，不信任调用方自设
的“已验证”布尔量。下一步需让独立 runner 自己紧邻动作复采这些门禁，
仅重建 Web、证明目标与前进恢复的实际运行身份/停线，记录真实两次
Web started_at 和 TUI-02 重绑/reset，不继承首样本或旧 UAT；无法证明
完整自动恢复就不开始切换。EVID-09 exit 仍 false。

## 2026-09-15：Web-only 前进恢复入口就绪，真实 TUI-02 样本阻止 live 演练

`scripts/evid09_live_image_preflight.py --dry-run` 于
`2026-09-15T17:28:31.992984Z` 再次只读 PASS：当前/目标精确镜像、
八组保全 SHA、新 News ID/hash/12 成员、目标 OCI 临时只读 Application、
Compose Web 语义、受保护 HTTPS 和 decision-ready 503 停线均无漂移。
这仍只是**动作前**通过，不是 rollback 验收。

独立 `scripts/evid09_web_only_image_exercise.sh` 已实现目标 Web-only
短时切换与现行镜像前进恢复，两个入口分别是 `--internal-exercise`
和 `--forward-recover`；只使用 `docker compose ... up -d --no-deps
--no-build --force-recreate web`，不重建 Caddy/PostgreSQL、移动 current
或 restore 数据库。独立 runner `scripts/evid09_web_only_action.py`
紧邻动作复采门禁、记录目标与恢复后的 Docker started_at、目标期间
八组保全及 TLS/up 停线，并使用与 shell stdin 分开的 root-only FIFO
下达前进恢复指令。EXIT trap 在超时/故障时恢复原镜像；FIFO 清理失败
也返回非零。隔离 Bash mock 和编排聚焦测试通过，**没有在生产执行**
切换或前进恢复；不能把代码就绪写成真实演练通过。

关键的新生产事实是原始迁移指标于 `17:17:34Z` 已有 4 条非空
候选相关序列；只读 `timestamp(raw_metric)` range 从现行 Web
`started_at=2026-09-15T03:22:24.378025Z` 排除旧 lookback 后，
首次真实留存 source sample 为 `2026-09-15T15:21:04.672000Z`，
完整 14 日最早到 `2026-09-29T15:21:04.672000Z`。
[原始样本与 live DENY 原件](../deployment/evid09-tui02-retained-observation-live-action-deny-2026-09-15-891c40c57.json)
及 SHA sidecar 保留两次真实探针时间。runner 已新增最终原始 vector
必须为 0 的硬检查；当前非空时即使传入 Web 中断/reset 接受标志也
不能开始切换。这样不以本次广义 owner 授权摧毁刚开始的 TUI-02
真实窗口。

TUI-02 尚未完成本候选 target/rules/retention/volume/restart 的最新
全项复核，因此本次只读 source 探针**不是** canonical retained
checkpoint，cutover evidence 的 `retained_observation` 仍为 null。
下一动作是只读复核监控门禁并绑定真实首样本、保护现行候选到精确
eligible instant。若未来确需 EVID-09 live 镜像演练，必须另行明确
接受重置这段窗口并按登记 collector 真实重绑；在此之前 EVID-09
维持 `active`、live DENY，旧 `--exercise` 入口也仍 DENY。

## 2026-09-15：TUI-02 真实窗口完成技术绑定，EVID live 门继续拒绝重置

前节 `retained_observation=null` 是原始样本刚发现时的时点状态。
随后最终源码的只读 TUI-02 监控探针在 `17:50:08.968663Z`
证明当前 Web 的 OCI/manifest 不变、Prometheus 固定 digest 且
自首样本前启动、restart=0、target up、18 条规则健康、
`3w/4GiB` 和持久卷正常、受保护 TLS 查询 401/200，
health/ready 200、decision-ready 503。复采的 raw source 仍精确
始于 `2026-09-15T15:21:04.672000Z`。
[TUI-02 canonical checkpoint](../deployment/tui02-production-observation-checkpoint-2026-09-15-891c40c57.json)
和 SHA sidecar 经 binder dry-run/写入均通过，cutover evidence
现绑定首样本与 `2026-09-29T15:21:04.672000Z` eligible instant。
readiness仍 `2/10 DENY`，并未提前验收14日、UAT或终审证据。

这项技术绑定提高了 EVID-09 live 演练的机会成本：目标镜像短时
切换也会改变候选并使当前留样失效。独立动作 runner 的原始 vector
非空 DENY 继续有效；现不启动生产切换、自动恢复或 observation
reset。EVID-09 的 shell/runner 代码测试通过而生产 live 证据仍缺，
保持唯一 repository focus 和 active；后续只能在不破坏本窗口的
其他 EVID-09 切片推进，或等到窗口完成后另作精确动作选择。

## 2026-09-15：Web-only 两段停止线 fail-closed 收紧

在不切换生产候选的 EVID-09 仓库切片中，先补三个失败用例，暴露原
编排可能接受**目标期的 `up` 样本作为恢复期新 scrape**、接受
早于目标 Web started_at 的保全报告，以及没有独立的恢复期账本/
HTTPS 原件。随后收紧 `scripts/evid09_web_only_action.py`：目标期
与前进恢复期各自要求八组 rowset 标签/行数/SHA、News ID/hash/
成员数、Authority 四根、候选与目标 commit、`REPEATABLE READ
READ ONLY; ROLLBACK`、零原行/DML，且保全和受保护 TLS 观察时间
不得早于**该期** Web started_at。两期 `web:8000 up=1` 样本也
必须各自不早于该期启动，旧样本不可跨期复用。恢复 Docker started_at
必须晚于已确认的目标 Web started_at。

目标期停止线失败时仍尝试原镜像前进恢复；只有恢复事件、独立恢复
期保全/TLS 和新鲜通用前检均真实通过，operator 才以退出码 1
输出 `DENY_TARGET_PERIOD_RECOVERED_CURRENT` 结构化检查点，
不把失败的目标期写成 live 成功。恢复期证据若自身不通过，只返回
DENY，不宣称已恢复。隔离 Bash mock 的 2 秒短测试预算在 WSL
启动竞态下出现一次预期 FIFO 超时，测试预算改为 10 秒并复测；
生产脚本的 180 秒超时与 EXIT trap 没有放宽。

[两段停止线代码检查点](../testing/evid09-web-only-two-interval-stopline-contract-2026-09-15-891c40c57.json)
及 SHA sidecar 固定 operator/shell/测试源码 hash、先红后绿和
58/58 完整 EVID-09 聚焦回归；Black/isort/Ruff、增量 mypy 与
全量零债务均通过。此证据只关闭**代码/隔离 mock** 的两段验证
缺口，绝不是生产 live rollback。TUI-02 当前原始观察已绑定，
Web-only live 入口继续在非空 raw vector 下拒绝；没有生产 Web
切换、数据库 restore、观察重置或签发新的 EVID/TUI approval。
EVID-09 保持 `active` 与唯一仓库焦点；后续 live 证据仍需真实
目标/恢复两段运行身份、保全、TLS 和 TUI reset/rebind 的精确动作。

## 2026-09-15：目标/恢复期 Docker Web 身份只读夹取

上一检查点虽把八组保全、受保护 HTTPS 与 `up` sample 绑定到
各期 Web `started_at`，却不能证明**探针运行中** Web 仍是该期
镜像：远端 shell 的 180 秒 EXIT 自动恢复可能与保全/HTTPS 采集
重叠。先补目标期和恢复期两例失败测试，旧编排均错误接受变更
镜像；再实现 `scripts/evid09_web_interval_identity_probe.py`，经
SSH stdin 只读执行 `docker inspect` 与容器内 manifest 的
`sha256sum`，只输出 image ID、Docker started_at、运行/健康状态、
挂载 manifest SHA 和采样时间，不输出 inspect JSON 或环境值。

`scripts/evid09_web_only_action.py` 现以精确源码 SHA 封住新探针，
目标与恢复各在保全/HTTPS 之前、之后夹取一次。四次样本必须
匹配该期 image ID、started_at、manifest SHA、healthy/running
及前后时间顺序；期间发生自动恢复或其他 Web 变更即 DENY，不会
把恢复镜像的报告误记为目标期。原始 TUI-02 非空 vector 前门和
生产 180 秒恢复超时没有放宽。

[代码/隔离检查点](../testing/evid09-web-interval-docker-identity-bracket-2026-09-15-891c40c57.json)
及 SHA sidecar 固定失败先行与源码 hash；新增 7 项聚焦测试，
完整 EVID-09 回归 65/65、Black/isort/Ruff、增量 mypy 均通过。
本检查点没有在生产执行目标切换或前进恢复；Docker 身份探针
仍未在真实目标期验证。TUI-02 的现行 retained 窗口保持不变，
EVID-09 `active`、exit false、无候选重绑/观察 reset/交易/数据库
restore。后续 live 动作必须在不摧毁当前窗口的独立精确决策后
才可能发生，不能以隔离 mock 代替真实两期取证。

## 2026-09-15：自动 EXIT 与独立手动前进恢复串行化

Web-only operator 的 FIFO 写入异常会在五秒后尝试独立
`--forward-recover`，但原目标 shell 的 EXIT trap 同时可能在恢复
相同 Web。此前 `forward_recover()` 没有跨进程锁，也没有恢复动作
之后重查原镜像是否已健康；两路 `compose up --force-recreate web`
可能互相争用。先新增失败的锁契约测试，再将唯一
`forward_recover()` 改为在已校验的现行 release **0444 不变
manifest inode** 上打开只读 fd 9，以 `flock -x -w 30` 串行。
锁在 trap-free 子 shell 中持有并在所有退出路径关闭，不创建
锁文件或改写 manifest。独立入口移除锁外的“已是现行 Web”
捷径；两路都在锁内重新查 exact image ID、running/healthy、
挂载 manifest SHA 与 current symlink，已有健康原镜像则输出
`already_current=true` 而不再次重建。

新增隔离 Bash 双进程并发测试：两路恢复各返回
`FORWARD_RECOVERED`，mock Web 只被重建一次，另一条在锁内
返回 already-current。完整 EVID-09 聚焦回归 67/67，`bash -n`、
Black/isort/Ruff 和增量 mypy 通过；生产 180 秒 FIFO 恢复时限、
仅 Web Compose 范围与 TUI-02 非空原始样本拒绝门均未放宽。
[串行恢复代码检查点](../testing/evid09-serialized-forward-recovery-contract-2026-09-15-891c40c57.json)
及 SHA sidecar 保留源码 hash 和隔离结果。现行 Web 没有执行
目标切换或恢复，锁在 VPS 的真实动作入口未验证；EVID-09
继续 `active`，TUI-02 retained 窗口未重置。无生产 restore、业务
DML、交易、候选重绑或 live rollback 声明。

## 2026-09-15：现行 VPS 新恢复 shell 的真实只读动作前检

用受信任 host key 的 SSH stdin 流式发送本地源码 SHA
`1de708cf…ed7cd1cbb1d0`，在现行 VPS 只运行
`bash -s -- --dry-run`。`2026-09-15T18:53:59.960098Z` 的
原始结果 exit 0，唯一 stdout marker 为 `DRY_RUN_ONLY exact
images/manifests/backup/query env/Compose/current Web checked; no
container changed`。按该**精确封存源码**的控制流，marker 之前
必须通过 `command -v flock`、现行/目标 image ID 与 OCI revision、
两份 0444 release manifest SHA、既有 dump SHA、0600 同源
protected query env、Compose quiet config，以及现行 Web image/
healthy/挂载 manifest；这些是该时点的新鲜条件，不保证日后
不会漂移。dry-run 并未打开 recovery-only 的只读锁 fd，
更没有让两路真实 VPS 进程竞争该锁。

[真实只读 preflight 原件](../deployment/evid09-current-web-only-shell-readonly-preflight-2026-09-15-891c40c57.json)
及 SHA sidecar 保留原始状态/时间/源码绑定与未验证边界。
本次没有 Web recreate、数据库 restore、业务 DML、生产
cutover 改写或 TUI-02 reset。EVID-09 仍 `active`、exit false；
现行 raw 观察非空时 live 入口继续 DENY。恢复串行代码的
本地模拟与这次真实只读 dry-run，合起来也不能替代生产
目标/恢复两段镜像身份、保全、TLS 和实际 TUI 重绑取证。

## 2026-09-15：交互恢复无证明时强制走独立入口

现行 `scripts/evid09_web_only_action.py` 先前只在 FIFO/SSH
恢复函数**抛异常**时调用独立 `--forward-recover`。如果原
目标 shell 返回非零、退出 0 却缺 `FORWARD_RECOVERED`，或
报告了错误 image ID，operator 直接 DENY，未尝试已有的
独立恢复入口；即使 EXIT trap 自己恢复成功但外层退出非零，
也失去第二条可验证取证路径。先补上述三类及“两路均失败”
的失败用例，旧编排四项均失败。

新 `_verified_forward_recovery` 只接受退出 0、**唯一**健康
且镜像 ID 与封存现行 tag 一致的 Docker 事件。交互路径
异常、非零、无/多事件或身份不符时，必须调用独立入口
一次并以同一合同核验；独立入口亦无证明则只返回 DENY，
不宣称已恢复。报告写明 `recovery_path=interactive` 或
`independent_manual`，但两期 stopline 与恢复后的全量
fresh preflight、镜像启动顺序、八组保全/TLS/new up 的
硬门一项也没有放宽。目标期已失败而独立恢复真实通过
时仍以 exit 1 输出 `DENY_TARGET_PERIOD_RECOVERED_CURRENT`。

[失败先行与代码检查点](../testing/evid09-interactive-recovery-fallback-contract-2026-09-15-891c40c57.json)
及 SHA sidecar 固定新 operator/test hash、20 项编排与
73 项完整 EVID 聚焦回归；Black/isort/Ruff、增量 mypy
通过。此前[生产 shell 只读前检](../deployment/evid09-current-web-only-shell-readonly-preflight-2026-09-15-891c40c57.json)
仅检验未改变的 shell，不能替代这个 operator 的生产
目标/恢复演练。当前 TUI-02 raw vector 非空继续拒绝 live
切换；无 Web recreate、生产恢复、候选 reset、DB restore、
业务 DML 或交易。EVID-09 `active`、exit false。

## 2026-09-15：当前候选 EVID-01/02 新旧台账只读再绑定

按 `EVID-01/02.auto_collect` 在当前 `891c40c57` / release
`20260915110952` 上只作受信任 SSH 与 PostgreSQL 单次
`REPEATABLE READ READ ONLY; ROLLBACK` 盘点。EVID-01 的
精确 33 表清单由现有 V1–V5 Account/Research 模型的
`db_table` 定义核对；Account 0050–0063 共 14 项迁移已
应用，Web 的 image ID、started_at、挂载 manifest SHA 和
current release 在事务前后不变。只返回各表 count，不输出
原行、密钥或 subject payload。

真正的新候选事实与历史 0055/13 表 zero-seed 不同：
`account_owner_tenant_authority_v3_ledger=4`、revocation=0；
ReceiptV5/SubjectV5/EvidenceV5 各 4 行，canonical BindingV2/
ReobservationV1 各 4，PhysicalV2 observation 为 8；旧
V1/V2 owner authority 与 V1–V4 owner-assignment 账本仍
为 0。actor-source V3 ledger/root-lock 为 30，context/user/
RBAC source V3 相关表为 19。**四行 V3/V5 只证明持久化行
存在**，不能单凭 count 宣称 exact authenticated user/tenant/
owner composition、root/receipt 真实 provenance、current-head
seal、production writer/rollback 或 Evidence decision-ready。

EVID-02 另在当前 Web image/started_at 前后不变的只读
事务中查三表：operator spec、spec approval、activated
operator spec 均为 0；本轮没有收集自然人 approval 或
first-winner/successor/rollback 结果。两份原始样本时间分别为
`19:11:44.126933Z` 与 `19:12:36.787425Z`，SQL SHA、
精确计数、候选和 fail-closed 解释固化在
[当前候选 EVID-01/02 只读盘点](../deployment/evid01-evid02-current-candidate-ledger-readonly-inventory-2026-09-15-891c40c57.json)
及 SHA sidecar。旧 EVID-01 离线 recorder 只覆盖到 0055，
不能拿它的旧结论代替新 V3/V5 exact-reader 验收。

下一安全 EVID-01 读门是核对这四个 V3/V5 root 的不可变
identity、来源和当前 head，并在有真实 owner/provenance
输入后执行候选绑定的 authenticated exact/current composition；
EVID-02 的 operator/approval/activation 与 PostgreSQL
竞争/恢复证据仍须真实形成。同一项目 owner 可履行治理角色，
但本盘点不生成其 receipt。EVID-01/02 均保持
`awaiting_production`；EVID-09 仍是唯一仓库焦点，TUI-02
观察、DATA-02/AUD 阻断和 decision 503 均未因计数改变。
无 authority/approval 创建、业务 DML、生产 restore、Web
切换或候选重绑。

## 2026-09-15：EVID-01 当前 V3/V5 head 与来源链只读红项

对同一 `891c40c57` / release `20260915110952`，再次在
`REPEATABLE READ READ ONLY; ROLLBACK` 中检查四条 AuthorityV3
root 的 EvidenceV5、SubjectV5、ReceiptV5、policy 与 actor-source
父链。候选 Web image ID/started_at 在两次事务前后不变；不输出
用户/账户原值或 payload。四条父链完整、引用哈希及账户/owner/
tenant 关联匹配，四条均无 successor/revocation；这里只检查
seal 格式，**未重算密码学 seal，也未运行 authenticated facade**。

时效是明确红项：2026-09-15T19:21:47.921543Z 的 PostgreSQL
源时钟下，AuthorityV3、EvidenceV5、ReceiptV5、actor-source V3
各自 current 数均为 `0/4`，四条 root 当前 head 为 `0/4`；
policy 为 `4/4`。四条 root 最迟在 2026-09-13T18:11:14.891812Z
失效，EvidenceV5 最迟 2026-09-13T18:01:06.641982Z，
receipt 与 actor-source 最迟 2026-09-13T19:00:27.880884Z。
actor-source 四条由自动化 recorder 记录，这是来源类别观察，
不是 owner approval 成立或伪造的证明。历史行存在不能替代
当前授权，不得延长旧时间戳或用旧 head 开 decision gate。

[当前 head 只读前检](../deployment/evid01-current-candidate-v3-v5-head-readonly-preflight-2026-09-15-891c40c57.json)
及 SHA sidecar 固定 SQL SHA、源时钟与聚合结果。EVID-01
继续 `awaiting_production`；下一门是取得真实 server-authenticated
owner/actor/provenance 输入及已授权的 configured-validity
V3/V5 生命周期，然后运行当前候选 exact/current composition 与
PostgreSQL 验收。EVID-02 三张 operator/approval/activation 表的
独立退出门未变；EVID-09 仍是唯一仓库焦点，当前 TUI-02
14 日留样不可被 live 镜像切换继承。本次没有 root/approval
写入、Web 重建、DB restore、业务 DML 或候选 reset。

## 2026-09-15：EVID-09 独立前进恢复锁只读前检

当前 EVID-09 Web-only shell 的 live `--forward-recover`
会在必要时执行 `docker compose ... --force-recreate web`，
不能当作生产只读锁检查；默认 `--dry-run` 又未打开恢复锁。
因此在唯一 EVID-09 repository focus 内增加
`--forward-recover-dry-run`：与 EXIT trap/手动恢复复用
同一 0444 release manifest inode 上的 read-only fd 9
和 `flock -x -w 30`，锁内重新核验现行 image/OCI、manifest、
`current` 指向及 healthy Web/mounted manifest/started_at；
在 owner live token 前退出，不执行 Compose up 或恢复。
operator 仍用固定 SHA 拒绝替换源码，已精确更新 shell
SHA，未移除校验。

失败先行新测试 2 项、初次完整聚焦回归 18 项 source-hash
drift 均如实保留并修复；隔离并发测试的后台 subshell
过早继承 parent EXIT 清理 trap 的偶发失败也在测试夹具
中隔离。最终 12 个 EVID-09 测试文件 **75/75 通过**，
增量 mypy 0 regressions、全量 mypy debt 0，Black/isort/
Ruff 和 Bash 语法通过。未修改 AuthorityV3 业务有效期。

以受信任 SSH stdin 运行本地未部署源码的只读模式，
当前 VPS 自然退出 0、输出
`FORWARD_RECOVERY_LOCK_DRY_RUN`；前后 Web image ID、
started_at、restart=0、running/healthy 与 `current`
指向均不变。这只验证当前候选的恢复锁/身份前置，
**没有**在 VPS 做并发锁竞争、目标镜像 interval、手动或
EXIT forward recovery，也没有部署新 shell。
[真实锁只读前检](../deployment/evid09-current-forward-recovery-lock-readonly-preflight-2026-09-15-891c40c57.json)
及 SHA sidecar 固定 shell/operator/test 摘要与结果。
当前 TUI-02 非空原始留样继续禁止 live Web 切换；
EVID-09 `active`、exit false，不能凭锁检查迁移到下一
repository focus。无生产 Web recreate、观察 reset、
DB restore、业务 DML、交易或提交。

## 2026-09-15：EVID-09 真实 VPS manifest flock 竞争只读检查点

接上一只读锁前检，在当前 `891c40c57` 的同一 0444
release manifest inode `2049:6094709` 上，以受信任 SSH
只打开两个 read-only fd。holder 于
`20:02:04.379813665Z` 对 fd 8 取得 exclusive advisory
`flock`，20 秒有界持有后在
`20:02:24.391655051Z` 自然释放；contender 在
`20:02:05.023194019Z` 对同一 inode 的 fd 7 作
`flock -n`，确切返回 `1=busy`。随后流式执行固定 SHA
的 `--forward-recover-dry-run`，自然退出 0、耗时
`20.025s`，输出仅为只读锁检查 marker；不把这个墙钟
时长冒充精确锁等待时长。holder/contender inode 一致、
source SHA 不变；Web image/start/restart=0/status/health
及 `current` symlink 前后相同。

首次本地 collector 因 Paramiko `readline` 返回 str 而
误作 bytes 解码，**没有**形成有效结果；该次 holder
句柄丢失后先在 `20:01:23.794500941Z` 对同一 inode
作 nonblocking 检查得 `0=free`，再开始这次有界检查，
不从本地错误推断远端完成。新
[VPS flock 竞争原件](../deployment/evid09-current-forward-recovery-flock-contention-readonly-2026-09-15-891c40c57.json)
及 SHA sidecar 固定源时间、两个 inode、退出码、
Web 身份夹取和失败边界。

这关闭的是 **VPS advisory-lock 竞争前置**，并非
目标/恢复镜像期间的真实停止线、configured-validity
AuthorityV3 生命周期、TUI-02 重绑或 EVID-09 完整
exit gate。TUI-02 的现行留样未重置，当前非空 raw
vector 仍拒绝 live 切换；EVID-09 `active` 且唯一
repository focus 不变。无 Compose recreate、manifest
字节写入、DB restore、业务 DML、交易、部署或提交。

## 2026-09-15：EVID-01/09 当前 actor-source V3 head 时效只读红项

对当前 `891c40c57` 以 `REPEATABLE READ READ ONLY;
ROLLBACK` 查询 Account actor-source V3 精确表，
Web image/start/restart/status/health 事务前后不变。
`30` 条持久化 source 均为逻辑 head 且
`authority_state=current`，但截至 PostgreSQL 源时钟
`2026-09-15T20:10:53.492240Z`，**现行时效 head 为
`0/30`**，认证/active 且四组 valid-until 皆未来的
head 亦为 `0/30`。最后 recorded_at 为
`2026-09-12T19:00:28.423098Z`、最大 valid_until 为
`2026-09-13T19:00:27.880884Z`；来源只有一名持久化
user 的历史链，但不输出 user/source ID 或 payload。
逻辑链末端不得当作当前 owner 身份或授权。

[actor-source 当前 head 原件](../deployment/evid01-evid09-current-actor-source-head-readonly-2026-09-15-891c40c57.json)
与 SHA sidecar 固定 SQL SHA、源时间和汇总。现有
`authority/raw/publish/` 是 `SessionAuthentication` +
CSRF 的 server-owned POST，仅接受空 JSON；它会真正
写入 raw source，不能以旧 source ID、客户端身份字段或
owner 的泛化授权代替当前有效会话。这里**没有**调查或
借用生产 session key、没有执行 capture POST、没有创建
新的 owner/tenant authority。EVID-09 configured-validity
生产生命周期和 EVID-01 exact-current acceptance 仍须真实
会话、源时钟、owner/account policy 及精确动作前检形成；
EVID-09 active/唯一 repository focus，EVID-01
awaiting_production。TUI-02 现行候选及 raw 留样未被重置。

## 2026-09-15：EVID-09 直接 shell 的 TUI-02 原始留样停止线

旧[动作前检](../deployment/evid09-postcompat-live-image-action-preflight-deny-2026-09-15-891c40c57.json)
是修复前时点：目标原始 tag、host-only query env 与独立手动入口后来均已
有界修复/实现，不应把该 DENY 当作当前缺口。当前唯一 Web-only operator 已在
live 入口前拒绝非空 raw vector；但其下层 shell 的 `--internal-exercise` 此前只
验证可由调用者设置的环境标志，直接调用可能绕过 operator 的原始留样保护。
在 EVID-09 唯一 repository focus 内补了 shell 自身的受保护 HTTPS 精确
`web_to_tui_migration_events_total` 即时向量检查：root-only 0600 credential
结构、HTTP 200、成功的 vector 类型与逐项 metric identity 全部符合，且结果
**零行**才允许切换；任何非空或查询不可用均在 `NEED_RECOVERY=1`、FIFO
创建和目标 Web Compose up 之前 DENY，不输出 secret/series 内容。新增
`--raw-observation-dry-run` 允许不带 live token 的同一停止线只读检查；手动
`--forward-recover` 与带 manifest flock 的恢复锁入口不变。operator 固定的
shell SHA 已更新为 `b34780230e8f984ea0a9644e332c3edefe95c8352e90a01f5b7c669d6a3705d6`。

受信任 known-host-key SSH stdin-only 只读模式在当前 `891c40c57` / release
`20260915110952` 于 `2026-09-15T20:27:52.052239Z` 退出 `1 DENY`；独立
原始源探针在 `20:28:11.836663Z` 读取认证 HTTPS 200 与精确 raw vector
**4** 行。Web image/start/restart/health、现行 symlink 和 manifest SHA
前后完全相同。原始 query values/labels 和凭据均未输出；没有提供 live token。
[直接 shell 停止线原件](../deployment/evid09-direct-shell-raw-observation-stopline-readonly-2026-09-15-891c40c57.json)
与 SHA sidecar 固定两个来源、源时刻、脚本 hash、实际 DENY 和身份夹取。

这仅关闭直接 shell 绕过观察停止线的代码风险，不是 live target/forward
recovery 证据。现行 TUI-02 自首样本 `2026-09-15T15:21:04.672000Z`
起的窗口不重置、不继承给旧 OCI；精确 14 日 eligible instant 仍为
`2026-09-29T15:21:04.672000Z`。EVID-09 configured-validity V3
当前有效 source head 仍为 `0/30`，新会话/真实 policy/源时钟与独立恢复
尚缺；EVID-09 active/唯一 repository focus、exit false，不提交、不部署，
不执行 live rollback、DB restore、业务 DML 或候选重绑定。

## 2026-09-16：EVID-09 configured-validity 与 Web-only 生产退出

在当前生产候选 `891c40c57` / `20260915110952` 上，真实 owner 的既有
authenticated Django session 仅以空 JSON 发布服务器派生 actor source；没有客户端
选择 identity、authority 或有效期。随后配置有效期生命周期按固定候选、镜像和 release
运行 27 个阶段，自然退出 0，外层 rollback 已验证，运行容器身份前后不变；未删除业务
数据、未 restore 数据库、未交易或调用付费模型。仓库只保留脱敏摘要与完整私有证明的
SHA，不复制会话或台账原值：[configured-validity 原件](../deployment/evid09-current-configured-validity-lifecycle-2026-09-16-891c40c57.json)。

当前 News 自然更新后，目标旧 OCI 先在生产数据库只读容器中重新验证 12 成员、四项严格
策略和 fresh/current 契约；新[只读转场门](../deployment/evid09-fresh-readonly-transition-gates-2026-09-16-891c40c57.json)
显式绑定 News ID/hash/count、八组 rowset、Compose 语义、TLS/health、受保护 query 和目标
Application 读取。Web-only 实演随后仅重建 Web：目标期从
`2026-09-16T07:22:09.796282Z` 开始，当前镜像通过交互式 forward recovery 于
`07:22:46.290749Z` 恢复。两期均由 image/start/manifest 前后夹取，并分别通过八组
rowset 保全、News identity、decision 503、TLS/health、认证 query 及各自启动后的新
`up=1` scrape。[实演原件](../deployment/evid09-web-only-live-image-exercise-2026-09-16-891c40c57.json)
确认 current symlink 未改，数据库未 restore，其他 Compose 服务未重建。

此前几次 fail-closed 尝试均真实恢复当前 Web，并暴露/修复前置事件多输出、长 SSH transport
和 scrape 时序问题；它们未被冒充为成功。最终成功后，TUI-02 旧 checkpoint 保留，按真实
最后恢复时间生成 reset artifact，再用真实 owner 访问一次 `/tui/` 产生非交易 entry 样本。
新 checkpoint 首样本为 `2026-09-16T07:31:34.667000Z`，精确 14 日 eligible instant 为
`2026-09-30T07:31:34.667000Z`。EVID-09 的仓库、configured-validity、admin/ledger rollback
和 Web-only recovery 退出门均已形成，状态改为 `completed`；EVID-01/02、DATA-02、AUD-03、
TUI-02 与 TAR-05 不因本单元完成而放行。

EVID-09 释放 repository lock 后，机器治理将新发现的 Config Center full-profile/public-snapshot
hash-scope 缺陷登记为唯一 repository 单元 `AUD-05`。该单元只负责失败优先的合同修复与
fail-closed corrective-profile activation 路径；不得原地改写 v14、回退到已 supersede 的 v13，
也不得把仓库完成等同于生产 profile 激活、Audit recovery 或 DATA-02 回填授权。

## 2026-12-13 EVID-01/02 本地身份、撤销与并发复核

三个离线入口 `record_evid_01_authority_inventory.py`、`record_evid_02_head_audit.py` 和 `record_evid_02_postgres_evidence.py` 拒绝嵌套重复字段。追加前复算内容摘要，重放须同时匹配原件与校验文件。单边缺失或字节冲突会报错，禁止事后补齐并认作通过。历史身份和链头样本回放保持原摘要，未升级为当前授权。

在独立空库 PostgreSQL 16.14 上运行六例。测试用户通过 V5 和 V3 取得受限读取，替换用户或租户均被拒绝，撤销后原读取失效。作用域账本的首条竞争、同前驱接续竞争和事务回滚三例沿用原报告格式。另以 `tests/component/research/test_evidence_scope_source_v1_postgres_head.py` 复用同一隔离前置，验证撤销生效或到达过期边界时不回退至仍在有效期内的旧版本。两个补充用例独立留证，未扩写原三例报告。

隔离样本不含真实审批。EVID-01 仍需实际候选上的用户、租户、Owner、账户授权和撤销验收及独立复核、签收。EVID-02 仍需把真实审核决定、审批链头和并发回滚证据绑定到该候选与范围。未写生产、未恢复 EVID-03。

**验收索引。** `dev/next-development` 基线 `d6d64caee`，三组代码、测试与模块地图合批候选 `95ed19a091e6`（上述文件的 git ls-files -s 输出 SHA-256 前 12 位），333 项回归通过。本机索引 `.tmp/parallel-strat-evid-cal-20261213/acceptance.json`，复核原件见 `scope1/`、`pg2/` 和 `final1head/`。回滚时撤回本事项代码并按保留的变更重新生成受影响投影，无生产或迁移操作。

## 2026-12-13 EVID-01/02 审批回执与激活账本并发复核

在单独的空 PostgreSQL 测试库运行 `tests/component/research/test_evidence_operator_spec_lifecycle_postgres.py`。两条独立数据库连接在同一链头读取后同步进入写入。完全相同的请求返回同一个结果，不同审批争首条和同一前驱的两项接续都只留下一个胜者。外层事务回滚保留原链头，四例均核对审批与激活成对，无孤立回执。

仅供临时库显式启用，沿用 `tests.settings_evidence_scope_source_v1_postgres`、原 PostgreSQL 测试开关和专用 URL，单独执行时使用 `--confcutdir=tests/component/research`。测试核对数据库身份及两表初始状态。审批和用户均为合成样本，原作用域三例报告保持独立。真实身份、实际审核决定与独立签收仍待绑定，未恢复 EVID-03。

**验收索引。** 开发基线 `f27d21bda`，在 DATA-02 交接提交 `0b89ea44f` 上整合。三组代码、测试和生成投影的合批候选 `a79d2ce4ecbd`（`git ls-files -s` 输出 SHA-256 前 12 位）。485 项合批回归通过，另有 PostgreSQL 16.14 四例通过，容器已移除。原件见 `suitepg/result.xml`。本机验收索引 `.tmp/parallel2-20261213/acceptance.json`。回滚时撤回本事项提交并重新生成受影响的投影。

## 2026-12-14 EVID-02 激活审批 cutoff 防护补充

复核发现激活用例虽将请求 `as_of` 传入审批查询，却未独立确认返回审批在该时点已签发且仍有效；查询适配器忽略 cutoff 时，晚于 cutoff 才签发的审批仍可在较晚服务器时间完成激活。应用层现校验审批值对象及 `issued_at <= as_of < valid_until`，不满足时在追加前失败关闭。新增回归先复现原缺口，再验证拒绝且零追加。

该修复仅补本地 PIT 边界。回归中的身份与审批仍为合成值；真实 reviewer 决定、实际 owner/root 与范围撤销、候选绑定的 PostgreSQL 证据和独立签收仍缺，EVID-01/02 保持 `awaiting_production`，没有声称生产验收或真实批准。

基线 `3ab6a28ea`，本事项源码与测试的 `git ls-files -s` 输出 SHA-256 前 16 位为 `a95def0526813788`。本机 `.tmp/lanes-1214/trust/.tmp/qa/` 的 `evid-approval-cutoff-red.txt` 和 `evid-targeted-regression.txt` 记录反例与 74 项回归。整合后使用独立空库复验，4 项并发与回滚测试通过，零跳过。见 `.tmp/lanes-1214/merge/.tmp/qa/evid-52iti5zh/pg.xml`。

## 2026-12-14 EVID-01/02 当前生产候选联合只读复核

本次生产身份为 release `20261213040612`、源码 SHA `b3b942eee5224840f5e10ae6cafc17448d02b240`、镜像 `sha256:4044e23f7ddc6a0e89a069c344207868a1d2e5b75254c50d927d28346514e920`。本机 `dev/next-development` 的 `abcaa83fc250116771e2bb533130be7bbe8d8e67` 是另一候选。PostgreSQL 16.15 只读事务采用 `REPEATABLE READ`，`transaction_read_only=on`，最后显式 `ROLLBACK`；查询前后 release 与镜像身份一致，未执行写入。

匿名汇总显示 actor-source 55 行、时点有效且认证激活的 actor head 1 个；Owner V3 13 行、时点有效 head 5 个、可连接的 actor/Owner head 1 个，revocation 0 行；Owner assignment V5 subject/evidence/receipt 各 13 行。Evidence operator approval、时点有效 approval 和 activation 均为 0 行。因此这些计数不能替代实际用户/tenant/account scope 的请求级生产 composition、撤销验证或独立 Owner/reviewer 签收，EVID-01/02 继续 `awaiting_production`。本次未执行生产审批、authority 写入或启用。

当前 `record_evid_01_authority_inventory.py` 的 V2 输入合同仍以 Owner Authority V1 和 assignment/evidence V3 表为范围，未包含本次实际发现的 Owner Authority V3 及 assignment/evidence/receipt V5 表；本次保留候选绑定的原始聚合，不用该旧范围生成 EVID-01 报告。EVID-02 本地离线单测属于机制证据，不替代本候选的真实审核决定及 PostgreSQL first-winner/successor/current-head/revocation/rollback 验收。

**验收索引。** 原件 `.tmp/joint-acceptance-20261214/production-identity-retry-01.json`（SHA-256 `a1892064c8dc1004b50dcd83daacc8d8d568c227b0fae4968a4125afe97cbdd9`）与 `.tmp/joint-acceptance-20261214/production-ledger-inventory-attempt-02.json`（SHA-256 `38e0d4cf1bd240ccd95d9c095d0c0f92b6ee45dc8adda91ca5235a6ce8103bbb`）；第一次数据库连接参数失败的原件保留在同目录 `production-ledger-inventory.json`，未执行查询。EVID/AUD/STRAT 离线回归在本机 `abcaa83fc` 上 `105 passed`，日志 `.tmp/joint-acceptance-20261214/evid-aud-strat-local-unit-abcaa83.log`（SHA-256 `d5c5a0d9b398d216943f6ca8c408ea3961bce5caad30bf7534d91ae32f6af5e8`）；未运行 PostgreSQL 并发验收。

## 2026-12-14 EVID-01/02 切换后身份与隔离验证

19:03:02（北京时间）单独复核 `edc21898fa23fbe1047aebaf4113966961b079e4`，镜像 `sha256:3fc23d5a2f2a1e8045ce5c7d4b4d179142b571714771cf5073bd92c2819fd224`。只读可重复读事务中，当前有效的 actor 头 1 条、具备 evidence_read 的 Owner 头 5 条，两者相连 1 条。授权撤销记录、操作员审批、激活均为 0 条。计数不能证明具体用户、租户、Owner 和账户的授权范围。汇总原件 `.tmp/audit-fast-1214/new-inventory-110347995756.json` 的 SHA-256 前 16 位为 `040954e7fcf84bbe`。

本机按源码版本分别隔离运行，使用合成输入。切换前 `b3b942eee` 快照的既有范围与单元回归共 32 项通过，首次因快照缺少测试临时目录失败，补目录后重跑。切换后 `edc21898f` 快照的 6 项 PostgreSQL 16.15 测试、73 项单测通过，覆盖审批竞争、后继、当前头、回滚与过期或撤销来源拒绝。开发版 `c660b197c` 分别通过 6、74 项，多出的用例对应激活时对审批类型、结构和指定时点有效期的独立检查。线上版本尚未包含该补强。原件在 `.tmp/evid-fast-1214/` 的 `production-b3-pytest*.log`、`production-edc-pg.log`、`production-edc-unit.log`、`evid-postgres.log`、`development-unit.log`。

仍需同一候选上真实范围及来源撤销验证、真实审核决定、独立复核和 Owner 签署。未生成审批或激活，两个单元保持 `awaiting_production`。

19:09:42 同版本单独查询 Evidence 的实际范围来源。只读事务返回 1 条当前 actor 与 Owner 授权关联，但 `research_evidence_scope_source_v1` 总行数为 0，按 actor、Owner、租户、账户四项匹配的有效范围头为 0。该表不能提供本轮真实读取或撤销样本。未创建范围记录。汇总及查询见 `.tmp/audit-fast-1214/scope-proof-111025336540.json`，SHA-256 前 16 位为 `ec632c4eda8ef977`。

### 2026-12-14 EVID-01 当前授权表清点

开发基线 `6787fbebf` 的离线记录器增加显式 V3 输入和报告。保留 V1、V2-pre-0055 与 V2 契约，V3 按顺序校验 Account 0050–0064 迁移，核对 25 张表，覆盖 Owner Authority V3 及撤销、分配 V5、历史版本和范围来源。缺表、缺迁移或跨版本替换均拒绝。该工具不连接生产库，也不授予权限。

23:44:04（北京时间）对 release `20261213152411` / `edc21898fa23fbe1047aebaf4113966961b079e4` 采集只读可重复读快照，前后源码、镜像及标签一致。15 项迁移均已应用，V5 主体、证据、回执和 Owner V3 授权各 13 条，Owner V3 撤销和 Evidence 范围来源均为 0。严格记录结果为 `blocked_unverified_authority`。重放得到同一摘要，未重复写入。仍缺真实范围、当前来源和撤销的请求级验收及签收。

本机 `.tmp/closure-night-1214/` 保留 `authority-154450812444.json`、`inventory-v3.json`、首次记录和回放日志。报告 SHA-256 为 `c8fe4d5bdabfbe28d874dd41b34e6321e7cf5d5a886d8cb337d4011ba950a39a`。旧实现两项新增测试失败见 `red.xml`，修改后记录器、历史证据和操作员生命周期共 37 项通过见 `green.xml`。

## 2026-12-17 EVID-01/02 合并验收准备包

本包只合并准备、采集和取证编排，不合并 canonical unit、退出门或签收。`EVID-01`、`EVID-02` 均继续保持 `awaiting_production`，分别形成结论；任一单元通过不得替代另一单元，也不恢复 `EVID-03`。本包与 DATA-02 并行期间只执行本地验证和生产只读采集，生产写入仍按各动作真实权限、审计和 Owner 授权分别放行。

### 共用冻结输入

一次执行只使用一组显式输入，并在采集前后核对：

- 候选身份：完整源码 SHA、release、OCI 镜像和运行环境；本地开发 SHA 不得与已部署候选混用。
- 业务范围：真实 user、tenant、owner、account、actor、权限和请求动作，以及 `as_of`、有效期和预期允许/拒绝结果。
- 人员决定：真实 Owner 授权、真实 reviewer 审批决定及复核角色身份；同一 Owner 可依既有个人项目授权兼任 owner/root/reviewer，但自动化不得代替真人作出审批或最终签收。只保存可核验引用，不在包内复制会话、凭证或密钥。
- 数据库与恢复：PostgreSQL 候选绑定、迁移状态、只读快照隔离级别、执行窗口、停止线和恢复点。隔离并发库必须为空且 disposable；其合成数据结果只证明软件机制。
- 证据索引：每份原始输入、规范化报告、日志和失败原件的路径与 SHA-256，以及它们所属的 unit、候选和采集时刻。

### 一次编排、两组独立证据

1. **本地预检。** 复用 `record_evid_01_authority_inventory.py` 的 V3 合同、`record_evid_02_head_audit.py` 的 SELECT-only/严格合同和 `record_evid_02_postgres_evidence.py` 的隔离 PostgreSQL 合同。无 `--write` 时只做 dry-run；追加本地证据时沿用 content-addressed writer，禁止覆盖或补写历史。
2. **同候选只读采集。** 一次冻结候选并采集 Account 0050–0064、25 张 EVID-01 表、actor/Owner 当前头和连接、scope 当前头与撤销、operator approval/activation 当前头。前后身份不一致、非只读或查询失败均保留原件并停止，不用空结果代验。
3. **真实输入门。** Owner 确认精确范围和授权，reviewer 本人而非自动化作出审批决定。现有 actor/Owner 计数不能代替 scope，合成审批不能代替真实决定；输入未齐时两个单元分别保持阻断。
4. **分动作验收。** EVID-01 验证请求级 user/tenant/owner/account composition、current source、越权拒绝和撤销后拒绝；EVID-02 验证真实审批绑定下的 first-winner、successor、current-head、撤销和 rollback。生产写动作逐次核对权限与审计，隔离 PostgreSQL 重放不能冒充生产退出。
5. **独立复验与签署。** 从原始字节重放规范化报告和摘要，独立技术复验检查范围、候选、时间及负例，再分别记录 EVID-01 和 EVID-02 的 Owner/reviewer 签收；同一 Owner 可按既有个人项目授权兼任角色，但不得由代理代签。共同索引只汇总引用，不生成共享 `passed`。

### 当前起点与阻断

现有最近只读输入绑定 release `20261213152411`、源码 `edc21898fa23fbe1047aebaf4113966961b079e4`、镜像 `sha256:3fc23d5a2f2a1e8045ce5c7d4b4d179142b571714771cf5073bd92c2819fd224`。V3 inventory 覆盖 Account 0050–0064 和 25 张表，严格记录结果为 `blocked_unverified_authority`；当时 `research_evidence_scope_source_v1`、匹配的有效 scope、operator approval 和 activation 均为 0。本地隔离 PostgreSQL 已覆盖范围来源和操作员审批的并发、接续、撤销与回滚，但身份和审批为合成样本。

这些输入只作为历史起点，不是 2026-12-17 的冻结执行候选。实际执行前必须重新核对生产身份与 DATA-02 窗口；若候选、范围或授权变化，整包重绑，禁止拼接不同候选的通过项。当前 EVID-01 缺真实 scope/current/revocation 请求级证据与签收，EVID-02 缺真实 reviewer 决定及同候选、同范围的审批并发和回滚证据与签收。

### 最小执行入口

```bash
python scripts/record_evid_01_authority_inventory.py --input <inventory-v3.json>
python scripts/record_evid_02_head_audit.py --input <select-only-capture.json> --input-format select-only
python scripts/record_evid_02_postgres_evidence.py --input <isolated-harness-result.json> --source-kind local_postgresql_harness
```

准备包完成的标准是共用输入、采集顺序、停止线、独立结果槽和恢复边界齐全；不代表任何生产退出门已通过。

## 2026-12-17 EVID-01/02 合并验收执行：技术证据通过、生产退出阻断

Owner 在本次会话授权执行验收。该授权允许按本包采集和验证，不代替技术退出门或最终 Owner/reviewer 签收；既有个人项目授权仍允许同一 Owner 兼任角色，但自动化不得代造真人审批。

**候选与只读事实。** 当前生产为 release `20261214162136`、源码 `7c8f46bae7cace7337b8d21c99b8df957773fd1e`、镜像 `sha256:38ec499672cb3b7e8e541ffeb3f4ee1665dd3f7c0dcf96be0df82ec5ab168196`，采集前后身份一致。PostgreSQL 16.15 事务为 `REPEATABLE READ READ ONLY` 并回滚。Account 0050–0064 和 25 张权限表齐全；有效 actor/Owner 连接为 1，但 scope 总行、有效 scope、匹配 scope 均为 0。Research operator spec、Risk subject/approval、Research approval receipt/activation 也均为 0；活跃 staff 为 1。原始只读快照 SHA-256 为 `811435610ec1a9afe9d38ffeea393c06a2275e870739d3cbc0148b95d933b996`。

**本地技术证据。** 三个离线记录器合同回归 65 项通过。独立空库 PostgreSQL 16 上，scope first-winner/successor/rollback、失效或撤销头、operator 幂等/竞争/接续/回滚共 9 项通过；真实 admin session 经 V5/V3 形成请求级 owner-scope 并拒绝替换的组件用例 1 项通过。临时容器已删除，合成身份和审批不记为生产事实。首轮容器初始化、采集模块路径和误用 SQLite settings 的准备失败均未计为通过；纠正后以上测试实际执行，未沿用旧绿结果。

**生产可执行性。** 部署源码复核确认：Research scope issuer 和 operator activation 没有业务 HTTP/CLI 调用方；Risk Center 两个审批写路由虽然存在，但视图未注入可信 definition provider，而 composition 在缺失时明确失败关闭。其 Domain 还禁止相同 actor/user 自批，不能以个人项目最终签收规则绕过实际写合同。故本轮没有合法路径创建真实 scope、定义、审批和激活，不以直接 SQL 或合成身份绕过。

**分项结论。** EVID-01 为 `blocked_unverified_authority`，规范化报告 SHA-256 `a00c726167737f59d90f7e42ad9ea5ce2d648f35de590d701ce7ca24b65f5593`；EVID-02 的 approval/activation 链为空且 `human_approval_status=not_collected`，报告 SHA-256 `7f1ce0c53531277812017adfe2babb7c7d5eb63d0b27e8acf1ba58525772b3e8`。两份 content-addressed 报告重放摘要一致，第二次均未重复写入。两个 canonical unit 继续保持 `awaiting_production`，未恢复 EVID-03。

Risk Center 默认 HTTP 组合的可信定义提供方缺失阻断另有 1 项组件契约复验通过。最终只读保全复查仍绑定上述候选，scope、Risk subject/approval、Research receipt/activation 全部保持 0；未执行业务 DML、部署、数据库恢复或 DATA-02 窗口变更。共同索引为 `.tmp/evid-acceptance-20261217/acceptance-index.json`，SHA-256 `8f32c30e36f22d0d64178fd14de50ae4dfd5a76db1cc662d28d868d2cc5acf71`；原始日志、JUnit、部署源码摘要和失败定位保留在同目录。

## 2026-12-18 EVID-01/02 生产接线开发候选

在既有 EVID 生产单元内完成与 DATA-02 路径不重叠的有界仓库前置，不改变唯一 repository focus 或单元状态。Risk Center 注册/审批视图经 Core composition 注入 Research 的可信定义提供方；Research 新增 session+CSRF、staff-only 的 ID-only activation API，并通过 Core 适配器复读 Risk 的精确审批。非自批 Domain 防线不变，未创建第二个模拟真人账号。

Evidence 三类 detail GET 不再使用无 selector 的默认 facade。Core 复用 active audited runtime 中的服务端 Account Authority V3 selector，核对真实登录用户与 actor/Owner 身份，按 canonical artifact 构造请求级 allowlist，再由 Account `with_current` 持锁复验读取、用户替换和撤销。该路径不回接 Owner Authority V1 空表，也不接受客户端选择权限、范围或前驱。

定向 HTTP 注册、审批、activation、幂等和负例共 3 项通过；真实 admin session 的 PostgreSQL V5/V3 图增加 HTTP 正读、其他 staff 替换拒绝及撤销后 404，1 项组件通过。扩大回归覆盖 Risk Domain/Application/repository、Research lifecycle/adapter 和 Core scope，已取得 60 项通过；两个旧 builder mock 引用修正后与组件组合复验共 8 项通过。标准迁移仓库复验 6 项通过，未用 `--no-migrations` 跳过 authority-generation 初始化。

mypy 增量与债务门、Ruff、Black、isort、完整及增量架构、module map、路由、文档/SDK 一致性均通过。治理复核曾拒绝 Core 新增 3 个 Infrastructure import；构造与 provisional read 已收回 Account/Research/Risk 各自 composition root，最终 governance violations=0，最终 HTTP 组合与 PostgreSQL V3 场景再次通过。引用方复核另将三个 detail view 的旧 facade mock 改为对应 owner-scoped reader 并校验登录用户传递，composition guard 同步要求逐视图专用 reader；相关 22 项单测及生产 guard 通过。Data Center architecture inventory 已按新增 current 文本引用重新生成，统一投影门通过。同 SHA CI 仍须独立取得。

本候选尚未部署，未改变生产候选或 DATA-02 窗口。即使接线部署完成，仍须以真实批准的 Operator Spec/Evidence 定义做正向生产验收；当前生产定义、真实审批和激活为 0，不能沿用测试 `sector-score` 或合成 reviewer 关闭 EVID-01/02。开发与验证原件位于 `.tmp/evid-wiring-20261217/`。

## 2026-12-19 EVID-01 生产核对与 S6 行情阻断

北京时间 17:57 的 PostgreSQL 只读可重复读快照前后均为 `20261214162136 / 7c8f46bae`。15 项迁移和 25 张表齐全，有效 actor 与 Owner 授权关联 1 条。17:59 同部署复查，Operator Spec、Track Record、Envelope 均为 0。V3 清点重放结果为 `blocked_unverified_authority`。新接线未部署，仍缺经批准的真实读取对象、请求级正读和越权及撤销拒绝、独立复核和签收。

另一个候选 `b0ae57c5a` 的 S6 尝试 `e87fc2dfc6c9487c8670c00e598c8430` 于 02:40 在 `provider_probe` 阻断。12 月 18 日估值 5,583/5,583，行情 5,578/5,583。隔离库同次图谱与探测的行情原文摘要一致，5 个缺口均有 `tushare.suspend_d` 全天停牌记录。固定样本命中 `688311.SH`，实得 49/50。完整范围预检现可提前识别该缺口，未更改正式抽样、验收阈值或旧尝试。目标日或原始输入变化后先按[发布预检](../development/quick-reference.md#发布预检与-s6-策略快照)复核，再按同一候选的发布要求重新预约。

本轮原件和命令摘要见 `.tmp/evid01-1219/index.json`。未重新派发供应商请求，未部署或写入生产业务数据。

## 2026-12-19 EVID-01 候选 S6 停牌补样与财务阶段超时

候选 `923e102fd6794cbfbbb60669123b0439ac03ec58` 通过 S6 定向测试 310 项、EVID 回归 66 项、五组同提交 CI 和 RC Gate。Publication PostgreSQL 运行 `50479434541` 的官方原件独立核验通过。以下为 VPS 新尝试 `147d70fde56140d3834a147247166951`，未复用旧尝试的行情或审批回执。

12 月 18 日全集 5,583 只，估值探测 5,583/5,583，日行情原文 5,578 只。缺口与全天停牌原文逐只相符，覆盖 `301611.SZ`、`600180.SH`、`603213.SH`、`603359.SH`、`688311.SH`。原样本保留 49 只，按固定规则以 `688011.SH` 替换 `688311.SH`。沪深北 50/50 只均有当日真实行情。探测共派发 14 次，行情和停牌原件与回放副本逐字节一致，停牌原文 SHA-256 为 `06125a9212848c34346d34237c4b8c44283293ffa6806b5694155ab1c4a37775`。

S6 已完成前 11 个阶段，包括回放、全市场容量、生产策略一致性、隔离写入和单只财务切片。北京时间 22:32，`financial_scope_capacity` 在 3,600 秒触发 `S6_STAGE_TIMEOUT`，未打包或签发交接回执。两次独立读取共需 11,166 次请求，现有节流下至少间隔 11,165 秒。按[发布预检](../development/quick-reference.md#发布预检与-s6-策略快照)调整外层等待须另建尝试，保留本次原件与派发记录。结束后磁盘可用 19.7 GiB，低于准备及构建前门槛 24 GiB。

21:29 生产只读核对仍为 `20261214162136 / 7c8f46bae`，有效授权关联 1 条，三类 Evidence 对象、审批、激活均为 0。清点两次均为 `blocked_unverified_authority`。另核对隔离库的 `decision_rhythm.0017`，新增的 `candidate_recommendation_ids` 必填且无数据库默认值，在服旧模型未提供该列。上线前须验证兼容回退镜像及迁移后交叉读写。未切换生产，未写入生产业务数据。EVID-01 保持 `awaiting_production`，仍需真实授权对象的生产正读、主体替换与撤销拒绝、独立复核和 Owner 签收。原件索引见 `.tmp/evid01-s6-halts/index.json`。

## 2026-12-20 EVID-01 候选 S6 完成与生产复核

候选 `923e102fd` 的新尝试 `4aca2800a0fc48f780d85a1e54c3240b` 将单阶段外层等待调至 21,600 秒。财务采集完成，打包只带入 13/14 份原文，因缺少停牌响应触发 `REHEARSAL_ARTIFACT_UNREADABLE`。已回收这轮及前一轮超时尝试的临时隔离资源，保留失败记录、审计导出、原件和镜像归档，已核对归档摘要。

修复打包对带类型的响应引用及正文摘要的识别后，候选 `d59e4093a58daada100bc3d37c30fe90f85907b0` 从头执行 `f197c806043c4f8aa30f9757b5f0c92a`。本地回归 529 通过、11 项平台相关跳过。同提交 6 组 CI 通过，其中 [RC Gate](https://github.com/guiyinan/agomTradePro/actions/runs/50542338041) 超时任务重跑通过，[PostgreSQL 契约](https://github.com/guiyinan/agomTradePro/actions/runs/50542382524) 的 7 份官方原件覆盖 71 项必测，授权读取与替换、撤销拒绝在隔离环境通过。

本轮外层等待 21,600 秒，探测预算仍为 1,800 秒。12 月 18 日估值覆盖 5,583 只，日行情 5,578 只，另 5 只逐只核实全天停牌。沿用 49 只并以 `688011.SH` 补替 `688311.SH`，沪深北真实行情 50/50。探测、回放和发布包的 14 份响应逐份一致，含停牌原文。全市场财务采集 5,583/5,583，11,166 次调用与审计、加密原件一一对应，无缺失、冲突或重复，未写入事实或发布表。

首次终验缺少 GitHub 认证。恢复验证器认证后按[恢复规程](../development/s6-rehearsal-recovery.md)从同一检查点续跑，探测和财务采集各执行一次。北京时间 11:38:16 完成 14/14 阶段及 10 份必需报告，独立验证与回执复读通过。版本 `20261220003745` 的交接回执 SHA-256 为 `3a0be6905db3896032442e4af5debb68d0f4fcfc079f013ddefd2c929dbd788f`，`deployable=false`。保留通过的隔离环境和镜像供复核，原件索引见 `.tmp/evid01-s6-halts/final/index.json`。使用前须按各报告时间复查 24 小时时效。

11:39 生产只读复核仍为 `20261214162136 / 7c8f46bae`。有效授权关联 1 条，Operator Spec、Track Record、Envelope、审批及激活均为 0，两次清点摘要一致，结果为 `blocked_unverified_authority`。未部署或改写生产业务数据。EVID-01 维持 `awaiting_production`。上线前仍需同迁移兼容回退镜像的独立 S6 回执及交叉读写验证。关闭前需用真实获批对象在生产验证授权读取、主体替换及撤销拒绝，并完成独立复核与 Owner 签收。

## 2026-12-20 EVID-01 可写回退与交叉读写

部署检查修复 `1989146cb66491e62695b59a48a83e7f6f94c2f0`。待应用 `decision_rhythm.0017` 时，现有应用模型缺少必填列会阻断未绑定兼容回退的升级。原检查漏检的两例已复现并转绿。部署、S6、EVID 合并回归 739 通过、13 项平台相关跳过，mypy 无新增错误，债务为 0。6 组同提交 CI 通过，含 [RC Gate](https://github.com/guiyinan/agomTradePro/actions/runs/50592599134) 及 [PostgreSQL 契约](https://github.com/guiyinan/agomTradePro/actions/runs/50592596080)，7 份原件覆盖全部 71 项必测。

在 VPS 独立内网的临时 PostgreSQL 16 中还原生产表结构、迁移记录及权限计数元数据，使用测试用户、模拟成交关联和独立密钥加密的配置行。首次用退役的 `923e102fd / 20261219182021` 验证流程，仅记为诊断。随后逐一验证在服 `7c8f46bae / 20261214162136`、候选 `d59e4093a / 20261220003745` 和备用 `823d0fa83 / 20261220081511` 的镜像身份。后两者的 Compose、Caddy 模板及迁移文件逐字节一致，业务代码相同，不能据此证明可以回退二者共有的业务缺陷。

验证器在写入第 601 条迁移记录前故意触发异常，新增三列与迁移记录一起回滚，恢复逻辑选回在服镜像，旧应用重新读写成功。正常提交后只增加 `0017`，恢复逻辑选择备用镜像，旧应用插入复现 PostgreSQL `23502`。在不同数据库连接间完成候选新增、备用读回并确认及新增、候选读回并更新、备用终读。存量行、候选清单、确认用户和时间、加密配置均匹配。临时库、网络及诊断镜像副本已回收，未切换生产服务。

备用尝试 `7539780a14ea412588f97481ef6dc5fd` 的 50/50 真实行情、5 只停牌及回放核验通过，后续 `full_universe_capacity` 报 `REHEARSAL_CAPACITY_QUOTE_SCOPE_INCOMPLETE`，没有独立交接回执。上述验证只证明指定镜像的读写兼容性。已将两轮退役 `923e102fd` 的四份镜像归档逐份双端核验后转存至 `.tmp/evid01-s6-halts/retained-images/`。本轮原件、失败记录与候选身份见 `.tmp/evid01-s6-halts/rollback/index.json`。

北京时间 14:45 只读复核仍为原在服版本。有效授权关联 1 条，三类 Evidence 对象、审批和激活均为 0。EVID-01 保持 `awaiting_production`，仍缺正式回退配对、生产真实授权读及替换与撤销拒绝、独立复核和 Owner 签收。

## 2026-12-21 EVID-01 全市场 S6 与兼容回退配对复验

北京时间 02:51:16，`1989146cb / 20261220155925` 的独立尝试 `5dfe6694b113493a8576682f152ffda0` 完成全部 14 阶段，阶段上限 21,600 秒，`success_evidence`，`deployable=false`。12 月 18 日全市场 5,583 只中有 5,578 条行情和 5 条停牌记录，保留原样本 49 只并以 `688011.SH` 补入 `688311.SH` 的名额，50 只均有真实收盘价。探测、回放、发布包中的 14 份响应逐一相符。财务采集 11,166 份，实际请求 11,168 次。

02:54 发布脚本独立复验候选和备用 `d59e4093a / 20261220003745` 的完整回执。各自绑定独立提交、镜像和 CI，待迁移项均只有 `decision_rhythm.0017`。按两版各 10 份必需报告、财务源响应、授权到期、GitHub 与 JUnit 时间核算，最早失效项均为 JUnit。共同窗口截至北京时间 12 月 21 日 05:59:49，候选单独截至 15:00:45。实际发布须当场重验，过期不得沿用本次结论。

02:59 上述实际镜像通过隔离 PostgreSQL 交叉读写。提交前故障注入回滚三列和迁移记录，原应用可读写。正常提交后记录从 600 增至 601，旧应用新增复现 `23502`，恢复逻辑选中备用。候选和备用跨连接核验存量、双向新增与更新、确认字段和加密配置。二者共享业务逻辑，回退仅验证该迁移的兼容性。临时验证库与网络已回收。旧 `b0ae` 归档已校验转存，`d59e` 从原 TAR 恢复后镜像 ID 一致。原件索引见 `.tmp/evid01-s6-halts/rollback/s6/index.json`。

02:55 只读盘点在服 `7c8f46bae / 20261214162136`，有效授权关联 1 条，匹配范围、三类 Evidence 对象、审批和激活均为 0。未切换在服版本，未写入生产库。EVID-01 保持 `awaiting_production`，待在实际候选上验证真实用户、租户、参与者、所有者与账户的当前来源授权读、身份替换与撤销拒绝，完成独立复核和 Owner 签收。

## 2026-12-22 EVID-01 主备复验、生产升级与授权盘点

北京时间 05:13:49，主版 `1989146cb / 20261221182126` 与先前完成的回退版 `d59e4093a / 20261221111555` 均已独立通过 CI 和完整 S6，分别绑定 GitHub 运行 `50785575034`、`50738014740`。两版各通过 14 阶段、10 份必需报告，阶段上限 21,600 秒。12 月 21 日估值 5,583 条，真实行情 5,575 条，保留 8 只停牌证据，样本中以 `688011.SH` 补入 `688311.SH` 的名额，50/50 通过。两版财务各采集 11,166 份，实际请求分别为 11,166 和 11,168 次。最早到期项为回退版 JUnit，共同窗口截至 12 月 22 日 14:05:37。准备失败及交易日切换失败原件分别留存，未拼接证据。

回退镜像临时卸载后从已校验的 TAR 恢复，镜像 ID 一致。05:23 隔离 PostgreSQL 验证了提交前故障回滚、提交后选择兼容版、主备双向读写和加密配置回读。05:45:13 生产升级和发布后检查均返回 0。生产保留 PostgreSQL 数据卷与数据目录配置，`decision_rhythm.0017` 已应用，迁移记录 600 → 601，`previous` 指向兼容版。Web、两个 Worker 和 Beat 均运行主版镜像 `sha256:e1b90b32381c…`，公网健康检查、Celery ping 通过。Beat 内存占用告警 81.7%，未见重启或 OOM。审计投递任务已启用，首轮无到期事件，6,062 条历史投递均能匹配回执，尚无新投递可验证。新备份清单 `/opt/agomtradepro/backups/meta/manifest-20261221-222548.txt` 已复核。回执、部署报告、失败尝试及授权盘点索引见 `.tmp/evid01-s6-halts/rollback/deploy-198/index.json`。

生产只读盘点匹配 1 条员工与 Owner 的 V3 授权关联，最早到期为北京时间 12 月 26 日 18:16:36。Evidence 范围、算子定义、跟踪记录、信封、审批及激活均为 0。三类匿名读取均返回 403。两次生成授权盘点摘要一致，结论为 `blocked_unverified_authority`。在服提交的 `append_operator_spec` 仅找到仓储定义，未找到业务调用方。EVID-01 保持 `awaiting_production`。须通过正式入口取得已批准对象、版本、审批引用和授权范围，验证真实用户、租户、参与者、Owner、账户在读取及审批边界的当前来源授权与替换、撤销拒绝，再完成独立复核和 Owner 签收。本轮未创建业务对象、撤销真实权限或代签。

## 2026-12-22 EVID-01 算子登记、独立审批与对象授权

本轮先接入可独立登记的算子定义。登记人须为持有 `research.add_evidenceoperatorspecmodel` 的在职员工，审批人为服务端当前 V3 绑定的另一位员工 Owner。两人各自登录，写请求使用本人会话、CSRF 和 JSON。登记人不得指定审批人、租户、账户、权限上限、来源哈希或服务器时间。跟踪记录和信封依赖真实业绩和血缘，本轮没有开放手工填数入口。

下表中 Research 路径以 `/api/research/evidence/` 为前缀。每次操作保留响应中的对象、版本和哈希，按原值传递。登记、审批、激活、授权和撤销成功返回 201，待审查看与授权读取返回 200。

| 操作 | 入口 | 输入和核对事项 |
| --- | --- | --- |
| 登记人提交 | POST `operator-specs/` | 输入 `operator_id`、`operator_version`、`research_family`、`output_artifact_type`、`claim_kind`、`method_kind`、`required_input_roles`、`dependency_flags` 和布尔值 `requires_track_record`。摘要版本按下文由服务端计算期限，其他版本另传带时区的 `valid_until`。枚举见 Research 的 `evidence_contracts.py`。定义与待审记录同事务写入，权限上限为 `display_only`。旧 Risk 登记入口仅允许原登记人精确重放。 |
| Owner 查看待审定义 | POST `operator-spec-reviews/` | 输入 `subject_id`、`subject_version`。逐项核对登记人、用途、输入、有效期、`definition_hash` 和 `subject_hash`。激活后此入口关闭。 |
| Owner 本人审批 | POST `/api/risk-center/evidence/operator-spec-approvals/` | 使用同一待审标识、版本与真实 `approval_id`、`approval_version`。核对回执中的待审哈希。未经本人批准时停在上一步。 |
| Owner 激活 | POST `operator-spec-activations/` | 传入算子标识、版本与审批标识、版本。核对定义哈希，保存激活回执的 `content_hash`。此时详情仍应拒绝读取。 |
| Owner 授权 | POST `operator-spec-grants/` | 传入算子标识、版本和激活回执哈希 `activation_hash`。仅授权当前绑定读取该版本，核对 `artifact`、`valid_until`、`must_not_execute`，保留授权回执的 `content_hash`。 |
| 本人核读 | GET `operator-specs/{operator_id}/versions/{operator_version}/` | 查询参数 `expected_content_hash` 取登记回执的 `definition.content_hash`，`as_of` 为带时区的读取时点。核对内容与登记一致，换人或换哈希应返回 404。 |
| 经批准的撤销 | POST `operator-spec-revocations/` | 授权参数加原授权回执哈希 `grant_hash`。撤销只追加终态，旧读取时点也应返回 404，同一绑定不可重授。不得为测试撤销在用权限。 |

出现 409 时复核当前身份、有效期、审批和版本，禁止用修改身份或哈希的方式重试。无需数据库迁移。回退时须保留新账本，旧版缺少显式对象授权校验，回退前须先阻断相应入口并复核读取拒绝。

隔离验收使用一次性 PostgreSQL 和两个独立登录会话。普通员工缺登记权限返回 403，赋予单项权限后可提交；本人自批、换人、换激活哈希、换授权哈希均被拒绝。授权落库后模拟服务端来源变化，整笔授权回滚。正常授权后读取成功，撤销后按原时点读取仍返回 404，重复撤销返回同一记录，重授被拒绝。原始 V3 来源撤销后审批重放也被拒绝。测试固定了服务端选择器与时钟，实际执行账户来源、审批、激活、授权和读取，禁止访问默认库。此前暴露的嵌套快照、跨库回读和错误对象哈希返回 500 问题均已修复。三类详情对错误哈希均返回 404。

本地原件见 `.tmp/evid01-create/index.json`，包括 88 项契约和仓储回归、12 项范围仓储验证、修复后 25 项读取与组合检查及 1 项 PostgreSQL 端到端测试，去重后 104 项。生产仍为 `awaiting_production`。本次未在 VPS 创建账号、对象或权限。新的候选需重新绑定发布证据，落实真实登记材料、本人审批和可撤销范围，在候选上完成真实验收、独立复核与 Owner 签收。

### 同日复核 · 读取结束时的授权与信封身份

在 `8afb30a4e` 的双账号 PostgreSQL 场景中，读取期间更换服务端授权来源仍会返回 200。三类详情现在均在 Account 完成当前来源复核后，再核对请求开始时选定的完整 V3 身份与范围。来源变化或不可用时丢弃结果并沿用 404。算子仍须在读取前后复核对象授权。信封按输出物的 Owner、类型、标识、版本及**信封自身**的内容哈希绑定，避免输出物哈希不同导致合法请求被拒绝。

本机隔离证据见 `.tmp/coord-1222-1747/index.json`。双账号 PostgreSQL 覆盖算子读取，跟踪记录和信封使用受控的 V3 来源与仓储测试。保留来源切换后错误返回 200 的原始失败。回退前应阻断受影响的读取入口。真实对象、业务审批及生产验收仍按上节执行。

补充复核中，读取 Account V3 当前身份或临时 Owner 记录时，已知来源异常会在进入授权回调前中断。三类详情现将不可用和来源冲突映射到同一 404，完整性异常沿用内部告警，外部不返回账户诊断。18 个离线异常注入反例覆盖三类对象、两种来源和三类错误。原件见 `.tmp/coord-1222-2200/evid/index.json`，不替代真实账户验收。

### 2026-12-23 写入时的授权异常与回滚

在 `e032d5d79` 上注入 Owner 来源损坏，提交和登记审批标的返回 500，其余五个操作将完整性故障归入 409。现由组合层在 Research 与 Risk 之间保留错误类别。七个操作遇到来源不可用或冲突返回 409，完整性故障返回 503，响应不携带账户诊断。缺少登记权限仍返回 403，撤销后读取仍返回 404。

99 项本地回归包含七个入口共 36 次故障请求，检查拒绝时没有 Evidence 写入。另在一次性 PostgreSQL 上用展示用途草案演练，分别在审批、激活、授权和撤销追加记录后注入故障，确认事务内记录增加、拒绝后恢复原计数，激活同时核对回执与激活表。原件索引见 `.tmp/coord-1223-0528/index.json`。回退前先暂停受影响的写入入口。草案和模拟故障仅用于隔离验证，真实登记、独立审批、生产验收与签收仍待完成。

### 2026-12-23 单人登记范围和独立演练准备

在服 `1989146cb / 20261221182126` 只读复查确认，`admin` 是唯一在职员工，具备当前 V3 Owner 绑定和登记权限。真实算子、审批及激活记录仍为空。Owner 允许同一账号分步处理**仅展示**的研究算子，须待真实定义提供后登记。现行提交、复核与 Risk 审批仍拒绝同人操作。后续仅能按实际身份记载单人例外，仍须核对精确业务定义、版本、权限上限、来源、有效期与撤销。不得作为独立复核签收、决策权限或交易授权。未以测试样例写入生产。

Owner 另行批准独立 S6 和按清单回收已结束演练的可再生资源。三组隔离库停机压缩并逐文件比对，保留冷副本和全部回执。五个退役工作区的 Git 对象均在本地可达，压缩保留工作区内容和 Git 元数据，构建产物留在原位。另五份已终止准备或受阻的源码快照核对原摘要后压缩。13 份归档复查通过，同卷可用空间从 15,689,949,184 增至 26,895,142,912 字节。保留全部 DATA-02 资源、主备版本及 14 份备份文件，四个业务容器重启计数为零。恢复时先核对归档清单和原候选身份，在隔离位置还原，禁止续跑已失效的尝试。

按上次 5,583 只估算，主备财务合计 22,332 次逻辑请求，最多 44,664 次物理尝试。实跑须按当次冻结数量重新计算。行情容量按上次 100 次每小时和 15% 余量计算，单窗峰值超过 85 即失败。此项为阶段实测门，其他阶段须单独核对。新快照落盘后仍需满足 24 GiB 空间门，并避开 DATA-02 的时间和额度。此次未启动真实供应商采集或部署。原件索引 `.tmp/coord-1223-1039/operations-index.json`，SHA-256 为 `de25977e61fb98b3bb1a8c4429f32b69c6920206f91394b08cd82a8246f4d225`。

**12 月 23 日 17:31（北京时间）统筹交接**　拟主版 `aa93b5ba0`、备版 `d533ee462` 各自通过 Linux 浅检出、只读快照和 12,081 个文件逐项回读。两版业务代码相同，不能证明共同缺陷可回退。Windows 路径及权限失败原件保留。VPS 同卷复测可用 26,858,274,816 字节，预留一份近期最大备份和单版工作区、快照后，预计距准备门仍差 39,841,792 字节。按上次备版退役后的净占用及主版准备至打包期间的同卷变化估算，距 DATA-02 保留线约差 1.59 GB，实跑须重新测量。生产只读查得 5,580 只。按上次隔离刷新后 5,583 只，两版财务发现、切片、图谱和行情各阶段上限合计 45,172 次，供应商持续额度未证实。

原收盘任务独占 18:15 预检与 20:30 目标窗口。统筹待实际交还、额度对账后再评估。若 23:00 起按上次含中断的 14 小时 53 分推算，会超过备版 PostgreSQL 证据的次日 13:35 时限，尚未预留失败回退。须先解决空间、独立额度和时间余量，过期证据按原 SHA 重取，再分别实跑 S6。只展示算子仍待真实定义。原件索引 `.tmp/coord-1223-1656/index.json`，SHA-256 为 `9aef5f0cd5cb89d4650b6f3c2b1cb87fdcc56153f3a9685ef8b55cccfb3765f2`。

#### 2026-12-23 EVID-01 个股估值历史分位首版

Owner 批准以「个股估值历史分位」作为首个真实研究展示对象，限单人登记例外。正式提交起 30 天，到期停用，不自动续期。算法沿用[现有历史图](../../apps/terminal/infrastructure/tui_metadata_runtime_injection_equity_analytics.py)与[分位算法](../../apps/equity/domain/services_valuation_repair.py)，参数来自现有实现。Owner 的批准范围不包括决策、自动执行、交易或代签独立复核。

**登记输入**　下方 JSON 按 UTF-8、键排序、无空白分隔符和原始字符串规范化。首版 `operator_version` 取 `v1-` 加规范化 JSON 的 SHA-256，得到 `v1-00f91206c20f98adb4f393b49d1dee842d10956429dfbd3382768345ba0aa73f`。配置中心的 `research.evidence.definition_contracts` 以此版本为键，值为下方完整对象。请求只传除 `contract` 外的八个顶层字段和版本，禁止传入 `valid_until`。有效期从首个正式提交时点计算 720 小时，重试沿用原截止时间。改变语义须重新定版。正式定义摘要由服务端绑定实际时间生成，不能用版本摘要替代。

```json
{
  "operator_id": "equity.valuation_percentile_history",
  "research_family": "equity_valuation",
  "output_artifact_type": "valuation_percentile_history",
  "claim_kind": "derived",
  "method_kind": "deterministic",
  "required_input_roles": [
    "valuation_config",
    "valuation_history"
  ],
  "dependency_flags": [],
  "requires_track_record": false,
  "contract": {
    "version": 1,
    "scope": "single_equity",
    "maximum_permission": "display_only",
    "validity_days_from_submission": 30,
    "auto_renew": false,
    "timezone": "Asia/Shanghai",
    "history": {
      "dataset": "data_center_valuation_fact",
      "calendar_lookback_days": 504,
      "maximum_points": 252,
      "minimum_points": 120,
      "revision": "available_at_and_observed_at_lte_cutoff_latest_known",
      "provider": "single_pinned",
      "quality": "accepted",
      "required": [
        "asset_code",
        "source",
        "val_date",
        "revision_number",
        "observed_at",
        "available_at",
        "raw_payload_hash",
        "market_cap",
        "pb"
      ],
      "pe_priority": [
        "pe_ttm",
        "pe_static"
      ]
    },
    "percentile": {
      "window": "expanding_including_current",
      "ties": "midrank_less_plus_half_equal_over_n",
      "pe_sample": "positive_only",
      "pb_sample": "positive_required",
      "invalid_pb_or_duplicate_date": "reject",
      "weights": {
        "pe": "0.60",
        "pb": "0.40"
      },
      "nonpositive_pe": "pe_null_composite_pb_only",
      "display_unit": "percent"
    },
    "decision": false,
    "execution": false
  }
}
```

**取数与输出**　绑定一只股票、单一来源和明确的查询时点 T。读取 Data Center 估值事实，保留股票代码、交易日、来源、原件摘要、修订号、观察时间及可用时间。以北京时间日期 D 为准，在 [D−504 天, D] 内只选 T 时已观测、已可用且质量合格的版本，按日取该来源当时可见的最高修订。日期重复、版本冲突或来源不可核对时停止，禁止跨来源拼凑。按日升序保留最后 252 条有效记录，少于 120 条不出图。历史图仅反映 T 时可见的历史，不声明逐日当时已知，不得作为回测信号。未经时点核验的现有图表不能直接作为合格证据。

市盈率优先取滚动十二个月值，仅在缺失时改用静态值并标明口径。两者都缺失或缺总市值时剔除该行。市净率缺失、非正、数值非有限或日期异常时阻断。每个点仅用保留序列开头至该点（含当日），分位为（严格更小的个数 + 相等个数的一半）除以样本数，首个有效值为 50%。市盈率仅统计正值，当日非正时该项留空，综合分位只取市净率分位。其余情况综合分位为 60% 市盈率分位加 40% 市净率分位。以百分数展示三列及合成方法，标明数据截至日、来源和过期状态。配置、来源和有效期须与登记版本核对，缺值不补零。

**撤销与回退**　仅登记不会产生审批、激活或读取权限。若已授予读取范围，按原算子、版本、激活摘要和授权摘要撤销，再核对当前和历史时点读取均被拒绝。未激活时不发授权。失败时回滚当次新增，保留既有定义和审计链。单人操作记录真实身份，仍不得伪造独立 Risk 审批。

在服版 `1989146cb` 只读核验未见激活的估值修复配置，定义、审批、激活均为零。抽查 `600519.SH` 在窗口内四个来源标签分别有 3、7、5、79 条，按已有时间戳、摘要及指标字段初筛后分别剩 0、6、4、0 条，均不满足样本门。现场版本缺少新提交入口，开发版现有提交入口拒绝同一 Owner。已离线核对正式序列化、仅展示上限、重试、到期、拒绝改期和 252 个分位点，未登记、激活或放行。原件见 `.tmp/coord-1223-2152/operator.json`、`definition.json` 和 `specCheck.log`。

#### 2026-12-23 估值历史的同源覆盖上限

北京时间 22:20 至 22:23，在服版 `1989146cb` 上分次执行只读、可重复读查询。在上述日期窗口按标的和单一来源分别去重计日，12,550 个组合中有 377 个达到 120 个原始日期，最多 414 日。要求记录质量合格、市盈率存在、市净率为正、总市值存在、已观测且已可用后，任一组合最多 6 日。另查原件摘要长度为 64 的交集，9,447 个组合至少有 1 日，仍无一达到 120 日。该初筛尚未逐件验证原文和修订链，6 日只是上限。最接近门槛的组合也至少还缺 114 日。

抽取观测时间、可用时间或摘要条件不全的 156,830 行，均缺可用时间和可核对的原件摘要。同期 26,416 条成功且已脱敏的估值审计记录没有响应正文摘要。现有审计内容摘要不能替代正文摘要，也不能用补录时间推定历史可用时点。补齐时须保留同一来源的真实历史原件、观测与可用时间、摘要和修订依据，重做逐日时点读取后再验证分位序列。本次没有追加供应商请求，未写入生产，30 天有效期尚未起算。

原件及查询见 `.tmp/coord-1223-2152/` 下的 `potential`、`historyBound`、`archiveSources` 与 `archiveCanonical` 四组 SQL 和 JSON。摘要索引 `sprint-proof.json` 的 SHA-256 为 `2d9389be3f45be95355590814589f093619fc56be1fc09a114cd4396a6c6283e`。

#### 2026-12-23 单人登记的授权来源与首份定义核对

北京时间 23:46:45 和 23:48:05 对在服 `1989146cb` 做两次只读核验。生产活动配置和最新快照各一份，按实际选择器的标识、版本和摘要只关联到一套 V3、身份来源、V5、主体、回执和单人策略。两次共有字段一致。唯一在职员工为当前 Owner，具备登记权限。策略、账户、租户与配置相符，在数据库内核对的声明正文摘要与策略一致。V3 和策略的截止时间较晚，但身份来源、V5 及审批均于北京时间 **12 月 26 日 18:16:36** 到期。续期、换版、授权来源变化或撤销后须重新核对，不能继承本次输入。定义、审批和激活仍各为零。

本机只读核对材料关联前述算子版本、生产版本及授权范围摘要。42 项离线反例均识别出变化或拒绝继续。该材料不授予权限。账户声明不能代替可撤销的算子例外记录，真实登录、当前授权链和封印仍须由正式入口重验。

开发版 `ba082f9b3` 的通用序列化与定义构造允许首份输入在同一版本号下改变研究系列、输出类型、输入角色、跟踪记录要求或到期时间。已有定义的重试拒绝五种变化。模拟客户端先计算截止时间、四秒后构造首份定义，有效期会短四秒。单人例外须在首提时按绑定的完整定义逐项比对，由服务器按首次提交时刻确定 720 小时，重试沿用原值。模拟同人提交仍被拒绝。未改变权限、审批或生产数据。首次离线启动误拦 Windows 事件循环的本机套接字，限定本机通信后复验通过。原件索引 `.tmp/coord-1223-2344/operator-preflight.json`，SHA-256 为 `8d39ea21f23302b12094b08e0f259b875a6b366b019cde0b664f8a8ec21337e9`。

#### 2026-12-24 登记返回前复核和原子回滚

基线 `a6ea58512` 在 Risk 返回前遇到审批对象刚好到期、预选 Owner 记录消失或来源完整性异常，首次提交、原请求重试、直接重放审批对象均可能返回 201。开发版现在在 Risk 返回后重读原选择器对应的预选 Owner，核对选择器、登记人和审批对象的有效区间。到期或来源丢失返回 409，完整性异常返回 503，响应不含内部诊断。首次失败回滚定义与审批对象，重试失败不更改原件。回退到旧代码前应先阻断受影响的登记与重放入口。

隔离 SQLite 复现 9 个错误成功响应，修复后 108 项回归均通过，包含上述 9 项。独立 PostgreSQL 16.15 测试在同一事务读到新增的两行后注入来源损坏，确认两行均回滚，再完成正常登记、审批、激活、授权与撤销。原件索引 `.tmp/coord-1224-0204/index.json`，SHA-256 为 `907425c77e20623077d593ce33f8972430a446ff82b6c4722ba7c9d0b93edd3f`。一次迁移耗时跨越改码的运行未计入。

预选 Owner 仅用于识别登记对象，不证明完整授权图当前有效。未开放同人审批或自助授权。首份定义及 720 小时期限的服务端绑定、可撤销的单人登记例外、同源历史覆盖和生产验收仍待完成。

#### 2026-12-24 首份定义与服务器期限绑定

基线 `599d46bab` 对摘要版本接受客户端自定期限，返回 201。开发版将 `v1-` 后接 64 位小写十六进制字符的版本留给完整定义。登记时通过配置中心读取已激活、摘要一致且时钟有效的快照，比对所有业务字段、算法及展示限制，以首次写入时间计算期限。登记重放、待审检查和审批均复核合同内容。配置变化导致内容失配时拒绝，撤下配置不能替代存量授权撤销。使用其他版本号不取得该版本的任何资格。回退前暂停相关登记与审批，避免旧版本重新接受客户端期限。

隔离 PostgreSQL 16.15 使用 604 项迁移的本地样本，按上文首版写入测试配置，验证 720 小时、重试、到期、配置撤下与事务回滚。登记人及预选 Owner 使用测试身份。另一项独立数据库测试覆盖既有双人审批、激活、授权、撤销和历史时点拒读。合计 140 个不同测试通过，无跳过，保留一条 pytest 断言重写警告。索引 `.tmp/coord-1224-0354/index.json`，SHA-256 为 `6f1e8e57d77ee5a6cb5b428a035feae5676f38b6c0f0d1cdd99ac204c293fdfe`。

快照读取限定默认数据库。生产尚未配置、登记或授权。可撤销的单人例外、同源历史覆盖、当前身份与权限链的现场验证、独立复核及签收仍待完成。

#### 2026-12-24 仅展示算子的单人登记与并发撤销

普通请求仍要求独立登记人。单人登记须在原请求中显式选择 `owner_registration_only`，并在[配置中心激活该版本的登记例外](../deployment/VPS_BUNDLE_DEPLOYMENT.md)。服务器核验已登录员工的登记权限、当前账户身份、V3 范围和单人策略，按完整定义及快照生成独立命名的登记回执。在当前身份核验返回后、事务提交前再核对例外和期限。撤销时发布保留原选择器但移除该例外的新快照，验证重试被拒绝。回退时保留旧快照的停用状态和已写入的审计记录。

**登记会占用该版本。** 单人回执不具备独立审批资格，不能转为普通待审对象，不授予读取、决策、交易或执行权限。需要独立审批时另行定版，使用原有双人流程。登记例外截止时间限制提交和重试，定义本身仍按首次提交计算 720 小时。生产启用前须核实当前身份链、例外来源与截止时间、合格历史覆盖及版本用途。

隔离 PostgreSQL 16.15 从 604 项迁移的测试库开始，以一个合成员工账号实际登录，使用真实时钟、V3 授权图、配置快照和上述首版内容。登记与重试共保留一份定义和一张回执，审批、激活与授权均为零。两个连接分别在首次写入和重试期间提交撤销，身份选择器不变，最终检查均拒绝，原有记录数保持不变。双人回归另库通过。前两次环境准备分别发现已有用户、账户资料重复创建，修正测试准备后复验通过。含契约、API 文档、MCP 和四项 PostgreSQL 验证共 352 项通过，无跳过，保留 Django 弃用和 pytest 断言重写两条警告。原件索引 `.tmp/coord-1224-0456/index.json`，SHA-256 为 `02f6d23e70babe1c8c176955291aeb16e99f32c41b45e81ba045e3efd77fa093`。

本轮仅有开发证据。生产未配置例外、未登记或授权，真实历史覆盖、现场验收、独立复核与签收未完成。

#### 2026-12-24 个股估值历史分位的原件核对

北京时间 05:57 至 06:01，在服版 `1989146cb` 逐来源只读核对。按当日向前 504 个自然日的闭区间统计，同一证券、同一来源达到 120 个原始日期的 377 个组合全部属于 `akshare`，均无可用时间。初筛同时要求质量合格、市盈率与总市值存在、市净率为正、已观测且已可用、摘要长度为 64。按交易日去重，`tencent` 最多 6 天，`tushare` 最多 4 天，另外两个来源均为零。该上限尚未验证原文与完整修订链。

初筛的 62,165 行均有来源记录标识，均无估值会话原件引用。28 份原件载荷未发现估值数据集或 `daily_basic` 正文，归档成员为零。两份估值候选清单各关联一条审计记录，仅有内容摘要，均无响应正文摘要。12 月 23 日 20:28 备份中，冻结池的 14 只股票有 3 个同源组合达到 120 个原始日期，初筛仍最多 6 天。未发现可用来补齐历史的留存原件。不得以抓取日志、当前回填时间或跨来源合并替代历史凭据。

展示验收前仍须核对同源原文、观察与可用时间及逐日修订。未请求供应商，未配置、登记或启动 30 天期限。备份只读解码，不计 DATA-02 当日覆盖或恢复。原件索引 `.tmp/coord-1224-0556/index.json`，SHA-256 为 `d4b8204cda5efccd6439af5df0ad9cf651e401067bf6509033f3669b1f24c7ca`。

#### 2026-12-24 长历史的时间与原件缺口

在服 `1989146cb`，北京时间 07:19 和 07:20 两次只读汇总。沿用上述区间，按单股至少 120 行筛出的 377 组 `akshare` 共 112,571 行，都标为质量合格，但均缺可用时间、原文摘要和来源记录标识。376 组至少有 120 行同时存在市盈率、正市净率和总市值，再要求已观测后单股最多 50 行。行数初筛不能代替交易日去重。以昨晚备份开始时间分组，之后抓取的 278 行覆盖 139 只股票，同样缺这些凭据。备份独立解码得到 112,293 行，与较早部分数量相符，未据此推断逐行相同。

在服 Web 和 Celery 工作者安装 AKShare 1.18.22，本机 1.18.21 的百度估值函数文件与二者字节一致。对同版适配器使用合成日历和模拟响应，单股 504 天窗口选取近三年、四个指标，模拟四次 GET。252 条记录经写入和历史读取后均无可用时间及原文摘要。次数不含日历、重定向和重试，不能作为账户额度。重复调用此路径不能补齐证据。后续须先核验同源原件和真实可用时点，再验证修订与逐日读取。未请求供应商，未回填或启动登记期限。

基线 `0180515fb` 的 Equity 兼容写入会用观察时间填充未知可用时间，现分开映射，规范事实回放维持原锁内核验。该缺陷与上面的数据缺口分别验证，不作生产归因。回退时同步恢复写入和契约，暂停受影响的兼容导入并按原件核验。SQLite 扩展回归 180 项、合成迁移库 PostgreSQL 135 项通过，均无跳过。证据索引 `.tmp/coord-1224-0716/facts.json`，SHA-256 为 `b3672b3a57a8c5a447ae859550615c2741bbe071a14deb02dfbcb5ca3672e885`。

#### 2026-12-24 仅展示首版的受限历史读取

**同源样本已满足本次隔离展示门槛，无需重复采集。** 前文最多 6 日的结论仅描述当时在服库与备份。新原件来自东方财富 `RPT_VALUEANALYSIS_DET` 的单次响应。贵州茅台 `600519.SH` 在北京时间 2026-12-24 08:18:39.193059 的查询窗口内有 335 个合格交易日（2025-08-07 至 2026-12-23），同一来源，无拼接。按首版保留最后 252 日逐点复算，市盈率、市净率和综合分位共 756 个值一致。可用时间始于本次原文接收完成的 2026-12-24 08:12:45.853045，只能展示查询时点可见的历史，不能推定逐日首发时间，不得用于回测、决策或交易。

隔离原件索引为本机 EVID-01 目录下的 `history-20261224-0812/EVID01-600519-20261224.zip`，SHA-256 为 `9e4fb6be37e84c11c22439f769c2fc3bee01337cbbd3c1618cc15623b3ae6add`。包内 `SHA256SUMS` 绑定正文、接收记录、交易日公告、逐日事实和复算结果。原件仅本机留存，本次验证不计 DATA-02 覆盖。

开发基线 `c031a6674` 沿 `get_valuation_fact_repository_port()` 增加 `read_verified_valuation_history`。证券、来源和查询时点限定可见修订，再按自然键取最高修订。每条事实须匹配独立固定的原件、审计及事实引用。仅识别东方财富估值分析的首版原件格式。按证券和交易日匹配原文，使用原始精度。保留常规仓储四位列，不从附加字段恢复精度。未核实的最高修订不能回退到低修订。

现有分位用例的 `execute_display` 只接受服务端解析的只读范围，核对首版、配置、查询时点和有效期，返回前复验。普通 `execute` 不变。未安装生产解析器，未开放路由。登记回执没有读取资格。接入前须由已有授权边界复核当前主体与独立读取资格，并从可信记录绑定完整事实引用、原件与审计引用、活动配置和最早失效时间。禁止从请求或待读行自行构造授权依据。

EVID-01 原会话在 SQLite 和独立 PostgreSQL 16.15 上使用测试绑定复核。PostgreSQL 应用 604 项迁移，定向测试 10 项通过、1 条警告，封存数据回读与原件及审计摘要一致，事务回滚后核对三表为空。2026-08-28 的市净率分位为 34%，综合分位为 49.08571429%。本机证据索引为 `read-c031a6674-0923/manifest.json`，同目录 `pg1.xml` 和 `pg1.sample.log` 留存测试和复算结果。

**生产资格仍缺。** 本次未验证生产时点可见性、配置、真实授权或并发撤销。正式接入后按新候选复核当前主体、来源、时点、撤销及独立签收。回退时保持解析器未安装，撤下本项受限入口和适配，不变更数据模型。

#### 2026-12-25 首版展示的独立读取绑定

本项基于 `5ff86119d` 在隔离副本开发，由 EVID-01 原会话负责读取组合、事实修订集合核对及定向回归，交共享整合窗口核对投影。Owner 要求保留首版，未安排独立登记人。禁止先走单人例外占用该版本。真实登记须由具备登记权限且不同于 Owner 的员工提交，Owner 本人复核审批并激活，再单独签发读取授权。首次提交开始计 720 小时，重试不续期。

内部入口 `core.integration.evidence_valuation_display.read_valuation_display` 仅接受已认证用户与精确展示查询。沿用默认数据库、V3 当前身份和算子读取边界，按当前时间重新核对独立提交人、Risk 原批准、激活头、读取授权头和活动配置。历史查询时点只筛选事实可见性。返回前再次解析，拒绝配置换版、撤销、过期或修订集合变化，短期身份观察刷新不延长本次期限。未新增 HTTP、MCP 或普通图表入口。

配置中心通过现有运行配置定义同步和配置快照发布流程管理可选的 `research.evidence.valuation_display`。缺省不配置。仅在双人流程及独立授权完成后，按经独立复核的入库清单发布，与 `research.evidence.definition_contracts` 和当前选择器同属一个有效快照。字段如下。

- `operator_id`、`contract_version` 使用本计划的首版定义，`activation_hash` 和 `grant_hash` 分别固定实际激活及独立授权的内容摘要。登记回执不可替代。
- `asset_code`、`source`、`cutoff` 指定精确证券、来源及带时区的可见时点。`expires_at` 为带时区的展示截止时间，同时受身份、授权、审批和定义的最早到期时间限制。
- `config_version` 和 `config_hash` 绑定已生效估值配置版本及完整领域参数。摘要按 UTF-8、键排序、无额外空格、不转义非 ASCII 的 JSON 计算 SHA-256，禁止缺省配置兜底。
- `reference_digest` 用 `valuation_reference_digest` 对独立审核的完整 `PublicationFactReference` 集合计算。按事实主键字符串排序，时间转为 UTC ISO 8601，保留全部字段。每项 `captures` 仅含 `body_hash`、`landing_digest` 及完整 `RawAuditReference` 字段组成的 `audit`。不放原文、凭据或账户资料。不得从请求、待查行或隔离库摘要自动签发生产绑定。迁入目标库后需复核该库的主键、修订、原件和审计引用。
- 撤销使用既有独立授权撤销入口及当前授权摘要，复核历史时点拒读、幂等撤销和禁止原链重授。紧急停用可发布移除展示配置的新快照，保留授权及审计历史，停用配置本身不证明授权已撤销。

本机隔离索引为 `.tmp/evid01-binding-1224/index.json`。SQLite 定向回归 63 项通过。PostgreSQL 16.15 在 604 项迁移的独立库，以两个测试员工会话经 CSRF 登录和正式写入口完成首版提交、幂等重试、复核、审批、激活、授权与撤销。用户未安排真实独立登记人。配置绑定缺失及非 Owner 读取均被拒绝。复用上述 335 日原件，经内部服务端组合得到最后 252 日，三组共 756 个分位值与封存结果一致。计算中换发相同内容的新快照或撤销授权，均未返回结果。撤销重试得到原结果，原链重授和历史查询被拒绝。前两次测试库准备分别因清空超时和重复创建测试账户资料失败，保留失败记录。测试使用隔离配置和本地原件，不代表目标库有相同的事实引用。

现场真实登记、独立审批、激活、授权和撤销回执、生产可见时点核对、独立复核及签收仍缺。隔离验证不启动真实期限，不计 DATA-02。

##### 原定义详情的受限展示

沿用 `GET /api/research/evidence/operator-specs/{operator_id}/versions/{operator_version}/`。不传 `view` 时保持原请求、认证和定义响应。显式传入 `view=valuation_percentile_history` 时，只允许当前 Owner 的员工登录会话，拒绝 Token、内部签名和混合凭据。必填的 `expected_content_hash` 与带时区的 `as_of` 只选择定义。证券、来源、原件、修订、事实截止时点及配置均由活动快照和内部读取服务绑定，拒绝客户端指定。此项不接入一般图表、MCP、决策或交易。

有效响应额外包含同名对象。对象内 `as_of` 为事实查询时点，`data_through` 为最后交易日，`expires_at` 为本次读取期限。逐点发布原始摘要、修订号、观测与可见时间及百分数，缺失 PE 分位为 null。始终仅展示、禁止决策和执行，响应不得缓存。选择器非法返回 400，非允许会话返回 403。配置缺失、无独立读取资格、授权失效或检测到绑定变化均返回不披露对象存在性的 404，不降级返回普通详情。停用展示可移除快照中的可选配置，真实撤销仍须走既有独立授权撤销入口。

本地隔离验证基线为 `02ba838e4`，索引为 `.tmp/evid01-binding-1224/display-02ba838e4/handoff.json`。复用原件与测试授权边界，未占用首版，未激活现场配置。合入开发分支时须统一核对 OpenAPI 及治理投影。真实独立登记、Owner 审批激活、独立授权、目标库复核、现场展示与撤销拒读、独立复核和签收仍为关闭前提。

## 2026-12-25 EVID-02 首胜与当前头复核

候选在同一事务内按算子串行化定义、审批、激活及相关读取授权变更。
等待锁后重新读取当前头和服务器时钟，复用首张有效记录并保留原期限。
审批和激活入口在最外层提交前复核主体、授权、当前头及有效期，失败时回滚。
历史时点查询继续保留。提交前复验不能保证物理提交瞬间仍未到期。

本地轻量与隔离 PostgreSQL 验证范围见本次候选交接。真实审核决定、当前授权、
候选绑定的独立签收及生产证据仍须由授权人员完成，EVID-02 保持阻断。

#### 2026-12-25 个人 Owner 闭环

Owner 决定仅为本计划 12 月 23 日「个股估值历史分位」精确首版取消登记与审批分人、验收另找复核人的要求。此决定覆盖前述同一首版的双人安排。真实身份、登记权限、V3 权威来源、审批、激活、单独读取授权、撤销和本人签收仍须留证。其他定义及其他业务线沿用各自的审批规则。本次不变更账户权威根的创建规则。

1. 在已激活配置中完整保留 `research.evidence.definition_contracts` 的首版定义。由配置中心在 `research.evidence.owner_registrations` 的相同版本下发布专用授权。只接受 `purpose` 为 `personal_owner_display_lifecycle_v1`、当前范围的 `scope_content_hash`、当前员工来源的 `actor_content_hash`、当前 Owner 策略的 `policy_content_hash` 和带时区的 `valid_until`。不得从请求推断这些字段。此前仅登记的授权及 `owner-display:` 回执均不可升级。无授权默认拒绝，缺证不占用首版。
2. Owner 登录具备登记权限的员工会话，按首版定义提交，不使用 `owner_registration_only`。核对返回的 `personal-display-v1:` 对象、版本及内容摘要。登记日起 720 小时，不自动续期，重复提交保留首次期限。身份、权限、策略、专项授权或数据的有效期可以更早结束。
3. 同一 Owner 对同一对象分别通过 Research 复核、Risk 审批、Research 激活和授权入口操作。保存登记人与审批人为同一主体的真实记录、定义、审批、激活与授权摘要。登记本身不赋予读取权。发布展示配置时保留原专项授权不变，按目标库重新核对原件、事实修订、审计、配置与查询时点。复用已封存的 335 条同源原件，保留最少 120 个有效观测、最近 252 点和全精度校验。只允许员工会话的显式历史展示，禁止交易、决策、执行及普通图表回退。
4. 验证授权前拒读、授权后展示、历史时点可见性及撤销后的拒读。仅撤销本次授权，按原授权摘要重试撤销，核对原链不可重授。保留真实审计证据并由 Owner 确认验收。移除专项授权可停用展示与新增批准，原范围的 Owner 仍可在有效期内撤销该授权。移除配置不代替撤销回执。

本次由 EVID-01 原会话在 `fe81bf7a3` 隔离副本改动 Research 编排、Risk 审批契约和配置说明，开发整合由 DATA-18 串行处理。隔离测试使用测试身份和封存数据，只证明代码路径。进入真实流程前须核实已交付版本、真实会话和有效配置。不得把旧候选、隔离授权、单人登记回执或聊天许可当作已完成的现场审批或签收。

针对 `2f27237b6` 的 Risk 审批回归，首次写入和返回已有审批前均按已封存的申请对象区分流程。普通申请只要 `actor_id` 或 `user_id` 任一相同即拒绝自批，不得借用个人授权。个人标识必须匹配原申请人、精确首版、当前有效的专项授权和原有效期，撤回授权或到期后不得重放既有审批。原 CI 用例保留，补测单标识冲突、同人重放和授权失效。该修复变更审批执行路径，须按整合后版本重验相关事务与个人 PG 全链，既有隔离结果只对应原版本。


#### 2026-12-25 个人首版配置发布与时点校验

基线 `eaa62c1b3`。配置管理员先确认目标环境已同步三项定义，核实当前 V3 选择器、员工来源、策略及其剩余有效期。通过配置中心 `activate_runtime_profile_corrective` 先预览，每次执行都须重新核准紧邻前版的 ID、版本、配置摘要和快照摘要，核对补丁文件与预览一致。命令校验前版绑定及非空操作人、原因，操作人文本不能证明发布权限，仍须受控执行身份、配置审批及操作审计。保存版本、发布引用、修订和前后摘要，用前后投影差异核对实际变更。修订的 `changed_keys` 包含承接的键，不能单独作为变更清单。

1. 完整保留其他有效配置、密钥引用、审计模式及实际 V3 选择器。先在 `research.evidence.definition_contracts` 和 `research.evidence.owner_registrations` 中加入本版定义和专项授权。补丁整体替换所给键的值，须显式合并保留同键下的其他版本。读取已激活快照比对原文，再按上节完成真实登记、审批、激活及单独授权。
2. 经目标库复核后单独发布 `research.evidence.valuation_display`。该键只容纳一组选择条件，已有其他有效展示时停止，不能覆盖。复核选择器和专项授权原文不变。配置换版改变审计来源标识，换版中途的在读请求应拒绝。首次登记的 720 小时不能延长 V3、策略或展示的有效期。改变授权截止文本或范围会改变绑定，不能重绑原首版。所有真实操作和撤销均须预留有效窗口。
3. 先按原授权摘要撤销并验证历史拒读、重放撤销和禁止重授。确认当前展示仍属本版后，用空对象停用展示，从专项授权映射只移除本版并回读。省略键会沿用旧值，空值 `null` 不符合类型，清配置不能替代撤销。失败时保留审计原件，按最新前版重新审批纠正，不能恢复已撤销资格。
4. 配置中心只校验这三项的 JSON 类型。使用前校验带明确偏移的时间原文，拒绝省略秒的小数、微秒以外的非零精度、越界分秒及未知偏移 `-00:00`，覆盖授权期限、查询时点、展示到期、逐点时间和行情原始回执。非法授权返回 409 且不占版，展示缺证返回 404，不返回部分数据。隔离内存验证只证明发布与校验路径，不能替代真实权限、目标数据库事务和签收。

目标选择前置条件见隔离只读记录 `ordinary1.json`（摘要前缀 `dd242f65`）。成员表为空时，两处普通历史查询均可见 335 行，按 2025 年末截日仍返回 99 行，均在该日后才收到。尚未据此证明对外路由可见性。不得照搬隔离导入到普通在服库。须选择隔离目标，或证明目标已有合法可见事实且普通读取零影响，重新核验目标主键、修订、原件与审计。不得共用 DATA-02 写入授权或改变普通查询口径。

**2026-12-26 目标库复核**　开发版 `582077b57` 的 `dc-valuations` 视图使用已封存的 335 日只读内存副本和模拟登录用户。发布成员为零时，省略 `mode` 与指定 `historical` 的 JSON 响应一致，均返回全部 335 日。截止日改为 2025 年末时返回 99 日。两种截止日下的记录均在对应截止日后抓取。这里的 `end` 只限制估值日期。SDK 默认指定 `published`，封存库缺少发布指针表，未验证该模式。不得据此推断现场可见性。普通库补入同批数据可能改变历史查询结果。原会话在取得目标绑定后须复核普通读取影响，再按上文选择目标。回读见 `.tmp/coord-1226-e1-route/route3.json`（SHA-256 前缀 `99d24ba270a3`）。

在开发版 `f81cb408b` 的内存副本中仅补建空发布指针表后，用仓库 SDK 模块和进程内 DRF 请求做了 8 组对照。默认 `published` 返回 HTTP 200、零行、`canonical_publication_missing` 和禁止决策标志。显式 `historical`、SDK 传入 `None` 或空字符串以及直接省略模式均返回同一批 335 日。后两种 SDK 调用均未发送模式参数。普通读取影响须覆盖历史路径。Research 的专用展示另按服务器配置、事实引用与当前授权核对，仍缺真实登记和验收。原封存件未改，结果见 `.tmp/coord-1226-e1-sdk/case1.json`（SHA-256 前缀 `36fa8a3038a1`）。

**登记前的时限和撤销检查**　独立读取资格仍须单独授予。请求内读票最长 30 秒，原始来源仍有效才可重新取票。隔离用例的 4 分钟为合成参数，720 小时只约束定义。以员工身份、认证、策略、V5 分配、V3 主体、专项授权、审批、激活、读取授权和展示配置中实际适用的最早失效时间为限。登记前先核实能在同一绑定窗口内完成两次配置发布、各项业务操作、独立回读及撤销。没有实测余量时保留首版。换届产生新主体摘要，不能接管原授权。已失效的活动记录无法补写撤销，拒读本身不证明撤销成功。

先保存原授权和激活摘要，正常展示后，在原主体和授权仍有效时按原摘要撤销。中断时先由获准的只读核验方按原 `source_id` 检查最新记录，核对撤销状态、前件和摘要，必要时同窗重放原撤销请求。保持身份、配置和其他读取前件有效，独立复查历史拒读并确认不能重授，再停用展示和移除本版专项配置。已过期、主体变更或无法确认原记录时停在证据缺口，不能把 404、自然过期或新主体的操作当作旧链撤销回执。

#### 2026-12-26 EVID-01 目标库身份核验中止

在开发版 `cb78e68b0` 协调期间，EVID-01 原会话于北京时间 09:02 核对目标环境。SSH 主机密钥匹配，随后时钟或部署路径检查拒绝。两次检查共用同一错误，无法确定失败阶段、管理查询是否到达或事务是否回滚。连接已关闭，独占窗口已交还。首道认领已用，不重放。未创建角色、未读取目标统计，`b9a764b5` 的非执行 `EXPLAIN` 和实际计数均为零。见 `.tmp/coord-1226-e1-role/managed-window-return.json`（`74d9bae5`）。

原会话在取得新的可信时源和路径依据后，由统筹重新协调独占窗口，独立复核新输入。分开记录前后两次部署核验、数据库身份及回滚确认。时间精度和往返耗时造成的整个不确定区间均须严格在正负 4 秒以内。最小权限、目标绑定和回收方案须另过复核，获准的查询范围仍限一次固定非执行计划，禁止实际计数。

本机空库返回四行并确认回滚。夹具将库 OID 预期为整数而失败，保留该失败。原生 JSON 返回字符串，离线比对证实两版摘要算法均保留原类型。分阶段时钟检查仅通过离线验证，不能据此登记或签收。见 `.tmp/e1-preflight-1226/` 下 `identity_local_0920/verification7.json`（`097753ca`）与 `clock_review_0926/index.json`（`686cb4fa`）。

**12 月 26 日身份预检的离线拒绝检查**　新增 `scripts/evid01_identity_preflight.py`，按前置部署、目标库身份、后置部署的顺序检查。把采样精度、往返时段和可信时源误差一并计入，触及正负 4 秒即拒绝。发出意图后，只有完整匹配本次标识的四行回执能确认回滚，后续身份或部署校验失败仍保留该回执。11 项单测覆盖缺证、错序、时钟边界、路径和部署变化、回执丢失等，完整轨迹最多返回 `OFFLINE_ONLY`。验收索引见 `.tmp/data18-integration-e1-489be9e22/index.json`。

调用方仍须独立验证可信时源、目标与入口、未用尝试、有效授权和通道，并核对身份行与实际窗口。此模块不执行连接或查询，未接入现场。09:02 中止结论和不重放要求不变。若撤回，移除本次离线模块及对应单测，保留中止记录和原始证据，继续阻断现场动作。
