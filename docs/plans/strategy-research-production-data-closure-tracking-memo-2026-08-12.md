# 策略研究真实数据与生产收口跟踪备忘录

> 2026-10-26 重构衔接：执行 [数据边界收敛与交付衔接计划](data-boundary-convergence-plan-2026-10-26.md) 中 REF-04/05：R4/R5 先纯机制去重，Regime 先真实 PIT 数据可行性与有界离线验证。STRAT-01/02 原定义登记/历史证据门继续；不把研究实验当生产资格，不恢复 STRAT-03 或完整 ASH-06。

> 跨工作流执行顺序与 STRAT-01/02/03 前置门见 [`release-blocker-closure-execution-plan-2026-08-29.md`](release-blocker-closure-execution-plan-2026-08-29.md)；业务定义与 PIT/OOS 历史不得由代理补造。

> 创建日期：2026-08-12  
> STRAT-01 暂停开发和重复巡检，等待真实输入或业务条件变化。恢复条件见 [§4.1](#41-strat-01-真实业务定义登记2026-12-27)，状态以[注册表](../../governance/active_plan_registry.json)为准。
> 适用范围：R1–R8 策略研究能力  
> 软件边界基线：软件侧 P0/P1 已终核为 0；当前 readiness 仍为 `BLOCKED`

## 1. 备忘结论

当前系统已经具备严格的证据校验、PIT 查询、append-only ledger、assessment、monitoring 与 fail-closed 能力，但**仅启动系统并采集普通业务数据，不会自动完成全部研究能力收口**。

以下是整个研究工作流的长期要求。STRAT-01 仅负责第 1 项，后续各项按各自依赖推进。

1. 登记真实且可版本化的 owner definition、policy、calendar、scope 与 qualification binding。
2. 将真实 Publication、PIT vintage、OOS、forecast outcome、reconciliation 等上游数据物化为 canonical receipt/ledger。
3. 建立受控的内部任务编排，驱动“采集 → 校验 → receipt → assessment → monitoring”，不得绕过 inert public mutation façade。
4. 积累满足窗口、周期、覆盖率和新鲜度要求的真实历史数据。
5. 完成人工 Promotion、上线授权与 consumer/UAT 验收。

完成上述工作后，证据评估和监控可以自动运行；缺失、过期、冲突或不可重放的数据仍应自动保持 `BLOCKED`。

## 2. 不可违反的收口原则

- 禁止用 fixture、常量、请求时间或下游结果快照伪造 owner evidence。
- 禁止把“latest”直接解释为“fresh/current”。
- 所有事实必须保留真实 `observed_at / available_at / recorded_at / valid_until`。
- 所有 PIT 查询必须先按 cutoff 过滤，再执行完整性、fork 和 hash-chain 校验。
- Public mutation façade 保持 inert；生产写入只能通过受控内部 composition、任务或管理员流程。
- Promotion、上线授权及 consumer 接入必须保留人工责任，不自动越权。
- 空库、证据缺失、owner 冲突或版本漂移必须零写并返回稳定 `BLOCKED`。

## 3. 分阶段收口要求

### A. STRAT-01 真实业务定义登记

- [ ] 为生产环境登记 R1–R8 所需的真实 definition、policy、calendar、scope、sample window 和 qualification binding。
- [ ] 每项登记均包含稳定 ID、version、content hash、有效期和 owner source receipt。
- [ ] 建立受控变更流程：新版本只能追加，不得覆盖历史版本。
- [ ] 对缺失、重叠有效期、同 identity 不同内容和 fork 建立告警。

### B. Canonical receipt 物化

- [ ] Data Center：Publication、PIT manifest、member/vintage、calendar projection。
- [ ] Signal：Forecast Ledger outcome、calibration sample、realization receipt。
- [ ] Regime：historical assignment definition、artifact 与 PIT fact receipt。
- [ ] Portfolio：returns/covariance、cost/liquidity/capacity、monitoring feedback receipt。
- [ ] Broker：execution cost、slippage、reconciliation numerator/denominator receipt。
- [ ] Audit：R2 outcome/fact、审计快照与外部对账证据。
- [ ] Research：Promotion/lifecycle、trial、monitoring、analogy/path raw evidence。

每个 receipt 必须能够从其 owner 真源重新构造并验证，不能只保存一个布尔结果或聚合分数。

### C. 受控自动编排

- [ ] 为每条链建立内部 ID-only command，不允许 caller 传入成品 evidence、score、probability 或 assessment。
- [ ] 所有 provider、clock、store 使用同一动态 UoW，并在事务内执行双读及 append 前最终复读。
- [ ] trusted server clock 与业务 PIT `as_of` 分离记录。
- [ ] 任务输出统一发布 `success / partial / noop / blocked / failed` 及 requested/succeeded/failed/stored 计数。
- [ ] 失败、零写和业务阻断接入 Task Monitor、告警和可追踪审计日志。
- [ ] 为任务设置安全重试与 exact winner replay，禁止重复写和静默 fork。

### D. 数据积累与质量门槛

- [ ] 明确每项能力的最小历史窗口、周期数、样本数和覆盖率。
- [ ] 监测缺失、censored、invalidated、estimated 和 stale 成员占比。
- [ ] 对 Publication 延迟、calendar 漂移、vintage 回填和 source replacement 建立告警。
- [ ] 达不到最小样本或覆盖率时保持 `BLOCKED`，不得降级为伪成功。
- [ ] 保存每次 assessment 使用的完整 member manifest，确保跨进程可重放。

### E. 人工决策与 consumer 验收

- [ ] Research owner 完成人工 Promotion/Retire/Rollback 审批。
- [ ] 风险、组合、信号和执行 consumer 分别签署只读 preflight/UAT 结果。
- [ ] 验证所有研究产物仍带 `research_only / must_not_publish_current / must_not_use_for_decision / must_not_execute`，直到正式授权事件生效。
- [ ] 完成回滚演练、权限复核、PostgreSQL 并发验证和备份恢复演练。
- [ ] 只有 owner、monitoring、authorization 与 consumer evidence 同时完整时，才能更新 readiness 状态。

## 4. R1–R8 跟踪矩阵

### 4.1 STRAT-01 真实业务定义登记（2026-12-27）

**截至 2026-12-28，Owner 待决业务事项为 0 项。** 保留 R1–R8 全部八项和 §4.4 的 8/8 退出标准。DATA-02 优先，STRAT-01 不阻断主线，不占用其采集配额、数据库、重测、发布或观察窗口。

**恢复条件。** 暂停开发、主动采集和重复巡检。仅当真实输入发生变化（如收到可核验的新原件、授权或适用范围变更），或下列业务条件成立时，Research 登记负责人才会同对应责任方复核受影响的项目。没有变化就继续暂停。恢复复核不自动启动开发、预演或生产登记，后续按 §4.4 合批办理。

| 业务事项 | 何时才提交 Owner | 届时需要决定什么 |
|---|---|---|
| R3 宏观指标评价频率 | 确认月度目标在不重复计算同一观测的前提下，无法满足已批的日频独立样本要求 | 是否另设月度评价方案及相应资格标准。决定前沿用原日频标准，不把月值前填为独立日标签 |
| R4、R8 个人组合风险偏好 | 已核对适用账户和正式组合政策，确认政策确实未规定所需的个人限制 | 只确定缺失的单资产权重上限、最低现金、最大情景损失、回撤预算或禁投范围。已有约束直接复用 |
| R7 未来事件研究 | 研究范围拟从已登记的 2015 年历史类比扩展至未来事件预测 | 是否批准新的情景修订、客观兑现规则及独立结果来源。保留历史修订，不沿用原一次性委托 |

**八份业务定义均已批准。** 12 月 17 日有 **1/8** 的历史登记回执，仅限 R7 历史类比样本政策。当前候选有充分证据达到 `ready_for_registration` 的为 **0/8**。未查在服台账，未执行登记预演，未写生产。每行只列一个优先缺口和一位责任方，解决后仍须核对 §4.2–4.4 的共同条件。

| capability_id 与任务 | 当前状态 | 唯一优先缺口及交付物 | 执行方 |
|---|---|---|---|
| R1 季度经营预测 | 缺真实来源 | 益丰药房同一经营模板下的连续季度门店 KPI 时点清单。已有财报和同期对照，缺同店销售、客单价、订单量等形成前可知的原件 | 财务数据负责人 |
| R2 市场结构解释 | 两项 A 方案已批，缺真实来源 | 缺选择前已获批的两个完整市场周期的分类版本、起止边界及批准原件。无原件保持阻断，不补签，见 §4.3 | Research 登记负责人 |
| R3 宏观因子 | 缺真实来源 | 同一截止时点可回读的宏观来源定义与运行规范正文。V1 只读库没有绑定这对权威原件 | 宏观研究负责人 |
| R4 宏观风险配置 | 缺真实来源 | 月度形成时四资产的 Portfolio 范围、风险和约束版本快照，须能回读当期风险图 | Portfolio 风险负责人 |
| R5 固收相对价值 | 缺真实来源 | 截止前同版的券级估值快照，须能串起双曲线、主档、结算现金流、成本及久期对账。17:15 或 17:30 的收盘曲线不能用于当天 17:00 | 固收数据负责人 |
| R6 经济状态模型 | 缺真实来源 | 可追溯到当时人工 P1/P2/P3 的四状态指派与资格记录，缺失时不得由模型补标签 | Regime 政策负责人 |
| R7 历史情景类比 | 已有登记，缺当前核验 | 同一候选、同一修订的授权和来源核验记录。先查原回执、当前头及撤销情况，不重签旧委托，不重复插入 | Research 登记负责人 |
| R8 组合优化监控 | 缺真实来源 | 月度形成前的完整持仓、现金和约束快照，独立于 R4 冻结。候选外持仓须原样保留并阻断 | Portfolio 持仓负责人 |

**分工。** 已批准的定义、规则、日历、资格标准和委托选用记录直接复用。R2 两项决定见 §4.3，缺历史依据不得补签或追认。来源负责人核实原件与可覆盖样本窗，工程方核对账户授权、版本绑定、摘要和接线。数据缺失、政策暂时无法回读或代码未接通均不列作 Owner 待决事项。业务口径变更须注明版本、有效期和批准引用。

### 4.2 批准件与登记字段

八项均由阿狗涅夫（`agomtradepro-personal-project-owner`）负责。复用[单一 Owner 授权](../deployment/personal-project-single-owner-authorization-2026-08-30-80ea002b.json)、[APPROVE-STRAT-20260915-01](../reviews/release-aa7127ff/reports/evidence-strategy/strat-01-business-owner-review-return-APPROVE-STRAT-20260915-01.json) 的 `capability_decisions`、[F1](../reviews/owner-scope-freeze-2026-10-18/decision-f-strategy-registration.md) 及[第 8 项补充](../reviews/owner-scope-freeze-2026-10-18/approval-log.md)。原回执各项 `production_account_id=null`，未绑定 tenant。R7 的 `user:1` 仅为该次签发的授权人，执行人为 `ai:codex`。八项当前 actor、owner、tenant、account 和对应动作权限均待按适用范围逐项核实，不从项目身份或证据读取权限推导。

下列链接为各项 definition、policy 和 qualification 的批准正文，三者共用该行 Git LF SHA-256。表中五类 ID 的批准版本均为 `1.0.0`。拟议有效期为北京时间 2026-09-01 00:00:00 至 2027-08-31 23:59:59，实际生效不得早于签署、追加登记和政策指定起点，过期须换版。[选用材料](../business/strategy-research/strat-01-selection-2026-12-16.json) 仅给候选范围。八行原回执的 `universe_sha256` 和 `canonical_content_hash_after_dry_run` 均为空。文件摘要不能填入这两栏，R7 后续回执单列。

| capability_id / 正文 | definition ID | policy ID | 批准正文 SHA-256 |
|---|---|---|---|
| [R1](../business/strategy-research/strat-01/r1-forecast-baseline.md) | `strat.r1.forecast-baseline` | `strat.r1.forecast-baseline.policy` | `cc66ace96f61022b5eabdef55728ffdd699ea0986af039ab802a76998b562a74` |
| [R2](../business/strategy-research/strat-01/r2-market-structure.md) | `strat.r2.market-structure` | `strat.r2.explanatory-trial.policy` | `6b4555369e6b0f6a773d2be4f95d6212e0822fc36d570677a87c16f592792ad2` |
| [R3](../business/strategy-research/strat-01/r3-macro-factor.md) | `strat.r3.macro-factor-nowcast` | `strat.r3.nested-temporal-research.policy` | `8fd1597872854aa30f58b9c87669e039d66d7d25b8b5e7f47036a44634d702be` |
| [R4](../business/strategy-research/strat-01/r4-risk-allocation.md) | `strat.r4.macro-risk-allocation` | `strat.r4.three-method-oos.policy` | `8e5221890ddac6d3003dc4f7526190f8b2a700d29cda1e485cfa56cf4c31da74` |
| [R5](../business/strategy-research/strat-01/r5-relative-value.md) | `strat.r5.fixed-income-relative-value` | `strat.r5.paired-oos-relative-value.policy` | `7ce2db41a3645bb7730d2c9d44d24fba823233fa52a0ea25d8fbcf02aff92663` |
| [R6](../business/strategy-research/strat-01/r6-state-model.md) | `strat.r6.advanced-state-model` | `strat.r6.simple-baseline-first.policy` | `26185bafb80190591737d4f8f1b433bf239b934f023d4ef92a8f961e63d028bd` |
| [R7](../business/strategy-research/strat-01/r7-scenario-research.md) | `strat.r7.scenario-probability-research` | `strat.r7.forecast-realization-sample.policy` | `74700ba7e2b1ecd5719242db2ff83b6d87eca397a7df2e9cc9a1f0ae922de623` |
| [R8](../business/strategy-research/strat-01/r8-optimization-monitoring.md) | `strat.r8.governed-multi-asset-optimization` | `strat.r8.four-candidate-oos.policy` | `cd4faf4853ee329dfe694f0145762f7a5694b160f174cac4fc2381a3aafa820b` |

| capability_id | calendar ID | scope ID | qualification ID |
|---|---|---|---|
| R1 | `strat.r1.cn-quarterly-reporting` | `strat.r1.cn-a-share-operating-model-pilot` | `strat.r1.paired-forecast-qualification` |
| R2 | `strat.r2.cn-monthly-market-structure` | `strat.r2.cn-a-share-investor-structure` | `strat.r2.two-cycle-explanatory` |
| R3 | `strat.r3.cn-trading-and-release-calendar` | `strat.r3.cn-macro-target-proxy-universe` | `strat.r3.oos-factor-qualification` |
| R4 | `strat.r4.cn-monthly-formation` | `strat.r4.multi-asset-macro-risk` | `strat.r4.macro-risk-parity-qualification` |
| R5 | `strat.r5.cn-fixed-income-daily` | `strat.r5.cny-cash-bond-relative-value` | `strat.r5.relative-value-qualification` |
| R6 | `strat.r6.cn-macro-monthly` | `strat.r6.four-state-policy-reaction` | `strat.r6.comparative-state-model-qualification` |
| R7 | `strat.r7.cn-monthly-forecast-cohort` | `strat.r7.owner-approved-scenario-revisions` | `strat.r7.calibration-analogy-path-qualification` |
| R8 | `strat.r8.cn-monthly-portfolio-cycle` | `strat.r8.rmb-long-only-multi-asset` | `strat.r8.optimization-monitoring-qualification` |

**来源绑定。** 下表列出待核的 Publication 内容。八项均未从本次材料核到可用于当前候选的日历 Publication ID、版本与摘要。R1–R6、R8 的正式成员修订、来源 hash 和实际 `as_of` 均未绑定。候选日期、规则截止时刻和既往核验时间各自保留，不互相代填。R2、R7 的已知来源值见表后。

| 能力 | 候选范围及所需来源 | 样本起止与 PIT 截止规则（北京时间） |
|---|---|---|
| R1 | 连锁药房直营门店 `603939.SH`，季度报告日历、财务 actual、经营 KPI、行业成员及单位 Publication | 候选 2023Q4–2026Q3，前置 2023Q3。最近一期定期报告可得后首个交易日 16:30，限当时已可得且清单未过期的版本 |
| R2 | 科创 50 `SSE.000688`，`research.market_structure.v1` 同一 P2 下的分类、月历、逐月成员与观测 | 候选 2020-11–2026-10，次月第 5 个交易日 18:00 前须可证发布、可得及取得，晚到另立修订 |
| R3 | 制造业 PMI、CPI 同比、一年期 LPR、社融存量同比、DR007、美元兑人民币中间价及四只代理，需发布日历、单位和 vintage | 起止未定，连续 8 年。交易日 16:30，以官方发布或已批滞后为准，禁止把月值前填为独立日标签 |
| R4 | 人民币只多四只代理，月度形成日历、可投资成员、风险与约束图 | 起止未定，60 个完整月度 OOS。月末最后交易日 16:30 形成，下一交易日执行窗才可生效 |
| R5 | 人民币银行间固定利率附息国债，剩余期限 [3,5) 年，同组修正久期差不超过 0.25 年。共同交易日历与券级 Publication | 起止未定，连续 5 年、至少 1,000 个 PIT 日观测和 24 个配对 OOS 月。共同交易日 17:00 截止，最早 T+1 观察 |
| R6 | 沿用 R3 六目标，复苏、过热、滞胀、通缩四状态，宏观发布批次及人工政策来源 | 起止未定，120 个月按 72/24/24 分训练、验证和封存 OOS。月内最后完成的发布批次次日 18:00，未发布者只取已知旧版或留缺 |
| R7 | 只限 2015 股灾历史类比，Risk Center 修订及月度日历。未来事件的独立结果源未登记 | 选用窗 2024-01-01 00:00 至 2027-01-01 00:00，月末最后工作日 18:00，期限 90 天，再过 30 天仍缺结果则删失。不得补造预测 |
| R8 | 四只代理及人民币现金，独立的 Portfolio 形成日历、实际持仓、约束及对账来源 | 起止未定，36 个连续配对 OOS 月，另需连续 12 个月真实反馈。月末最后交易日 16:30 形成，下一交易日执行窗才可生效 |

四只候选代理为 `510300.SH`、`510500.SH`、`511010.SH`、`518880.SH`。核实后两项的资产分类及主档匹配，R3、R4、R8 各自冻结，缺项不得重新分配或缩小分母。

### 4.3 特殊版本与资格标准

**R2 两项 A 方案已于 2026-12-28 获批。** 复用[第 8 项补充审批](../reviews/owner-scope-freeze-2026-10-18/approval-log.md#第-8-项补充-2026-12-28-r2-两周期与跨境代理)，保留 §4.2 的 1.0.0 批准原件。本轮仅记录决定，不开发、不采集、不预演、不登记，DATA-02 继续优先。

- **周期标准不变。** 2020-11 至 2023-10、2023-11 至 2026-10 两段各 36 个月，仅作探索。选择前须已定义恰好两个完整、互不重叠、各至少 24 个月的市场周期。仅在已有分类版本、标签、边界及事前批准原件可供核验时复核。找不到依据则继续阻断，不补签、不追认、不按结果移动边界。
- **跨境代理口径已批。** [1.1.0 配置](../business/strategy-research/strat-01-r2-registration.json#L28)用人民银行 M−3 月末境外持有境内人民币股票存量替换沪股通代理，仅作全市场宏观背景，不推断科创 50 持仓或资金流。须在研究月次月第 5 个交易日 18:00 前有发布、可用和取得证据，缺月不顺延、不前填。资格标准不变，不追溯生效。配置中的旧起点不能用作实际生效日。
- **尚缺正式证据。** 仍缺可验签、可解码并绑定同版发布的 1.1.0 规范政策正文及真实逐月引用。业务批准不证明历史可知性，未达到 `ready_for_registration`。

- 选组记录的月度成员文件 SHA-256 为 `0634a7bf4bb806e13df5c8ca9429026b9644014c625f667bf4f2fa4350a6a8cd`，目标 `as_of` 为 2027-01-29 18:00，组修订仍空。3,600 个成员月重放不能证明逐月可知性。
- 融资、ETF、外资代理和产业资本回购须同期覆盖，至少两类直接观测。当前登记契约要求 4 × 72 格非空真实引用，12 月 21 日留证为 0/288。每格 90% 成员覆盖另在 STRAT-02 验收。

**R7 已登记部分。** 复用 12 月 17 日签发 `3314d423-ec8f-497a-8447-9788bb126b69`。政策 1.0.0 登记于北京时间 2026-12-17 19:42:50，有效期为 2027-01-01 00:00:00 至 2027-08-31 23:59:59。历史回读截止 2026-12-17 19:45:59，当前 `as_of` 未核。原委托已撤下且到期。该记录不覆盖未来情景、兑现、预测或完整能力资格。

| R7 历史证据 | SHA-256 |
|---|---|
| Risk Center 情景修订 `ca83c442-a4dd-5ee2-aa80-42d8ad141d32` v1 | `cea83e301a9543fde87ad479afe869c696ea6308518802f0347215c4322ab5b4` |
| 选用范围 scope_hash | `5bca32d9b3771c4a6fe27898614a1206352252fe21c51b7062d74e34cc641d2f` |
| 样本政策 definition_hash | `85ebcc22eee3350f02280e8976b3f3cc4196964517e1eb1d0d47ea8bb9674125` |
| 登记回执 content_hash | `1101d3901161ffc68701e93ea06754f47d71f4951205a3b7e676c676a6be57b9` |

**资格规则。** 各行引用 §4.2 对应正文，沿用其批准版本及有效期。表内摘录便于核对，完整阈值与证伪条件按原文执行。STRAT-01 登记规则与入口必需引用，STRAT-02 验收真实 PIT/OOS 样本和结果，不以未跑出的业绩代替登记缺口。

| 来源 | 最低覆盖与样本 | 关键合格阈值 |
|---|---|---|
| R1 §9 | 95%，五指标各 12 对，共 60 格 | 收入、营业利润、归母净利润、经营现金流 MAPE 分别 ≤0.15/0.25/0.25/0.30，毛利率 MAE ≤0.03。相对基准改善 ≥0.03，毛利率 ≥0.005，全部通过 |
| R2 §8 | 每序列每月成员覆盖 90%，每主体 72 期 | 两周期分别满足稳定性 ≥0.70、ΔR² ≥0.02、Holm 调整后 p ≤0.05 |
| R3 §8 | 98%，每目标 ≥2,000 行，≥5 折，OOS ≥504 交易日 | 相对两项基准 MSE 各改善 ≥5%，OOS R² ≥0.02，正改善折占比及方向稳定率均 ≥0.70，成本后改善为正 |
| R4 §8 | 98%，≥12 折，状态覆盖折 ≥75%，四类至少三类，每折 ≥4 资产 | 相对最佳基准净收益差 ≥0，回撤、波动、成本增量分别 ≤0.02/0/0.0025，风险贡献误差 ≤0.0001 |
| R5 §8 | 95%，完整观测 ≥24，每组 ≥5 券 | 年化净超额 ≥0.01，回撤增量 ≤0.02，往返成本 ≤0.005，容量 ≤0.80，无流动性违规和实际信用损失 |
| R6 §7–8 | 98%，≥4 折，各状态已解析 OOS ≥12，政策反应 ≥60 | 转移准确率 ≥0.60，log loss ≤0.90，校准误差 ≤0.10，时长 MAE ≤2 月，标签稳定性 ≥0.80。须同时满足七项比较改善和政策诊断，调整 R² ≥0.25 |
| R7 §7 | 80%，每修订预测 ≥30、解析 ≥24。历史类比 ≥10 个独立 PIT 候选 | 主观/模型 Brier ≤0.24/0.22，校准误差 ≤0.10，模型不得劣于主观和主基准。路径 ≥20 例、连续 6 期。预测与路径研究仍未开放 |
| R8 §9 | 输入、约束与对账均 100%，每期 ≥4 资产、≥3 类 | 四候选同窗，净收益差 ≥0，回撤和波动不增加，最大回撤 ≤0.15，月换手 ≤0.25，成本 ≤0.005，不利滑点 ≤0.002，现金 ≥5%，约束与对账零违规 |

### 4.4 登记预演与合批退出

1. **按 §4.1 的条件恢复复核。** Research 登记负责人须在同一候选下核到真实定义、政策及批准回执、日历和来源 Publication、成员修订与摘要、选择时点、带依据的起止和 PIT 规则、资格来源及有效期。核实当前身份、适用权限、撤销、台账头、重叠与分叉、正式入口和回滚条件。证据齐备才记 `ready_for_registration` 并进入预演。该词表示预演准入，现有离线脚本的 `registration_ready=false` 不能放行。规范正文 hash 由预演生成并对账，不提前编造。
2. **首项只选 R7 历史类比。** 单一修订、范围和政策已有真实回执，所需新增来源最少。具备准入证据后，在隔离事务由正式入口按原身份链核验幂等返回，回读原记录，对账版本、正文 hash、scope、policy、有效期和行数，回滚并验证零净写入。若权限失效、内容漂移或无法安全重放，立即停止，保留原记录。不得复用过期委托或借用测试身份。首项仅证明登记链可用。
3. **其余七项沿用同一流程。** 首项通过后，各负责人可并行补材料。12 月 20 日的九个公开入口仍拒绝写入，分别涉及 R1 试验、R2 政策、R3 运行规范、R4/R5 各自的政策和日历、R6 资格、R8 监控政策。受控入口须单独核实，尤其是 R2。仅在真实输入齐备、受控入口仍因接线失败时，才归为“缺代码接线”，交 Research 工程负责人处理具体缺陷。本轮不派开发任务。
4. **一次受控登记。** 同候选八项预演全部合格后，核对动作授权、审计、备份和回滚，在一个窗口只追加缺失记录。已有相同记录幂等复用，冲突即停，变更走撤销或后继版本。独立连接逐项核对 8/8 的身份、版本、正文 hash、scope、policy、有效期和回执，确认无未批准行，按适用复核规则取得 Owner 签收后才关闭 STRAT-01。
5. **后续边界。** 登记不启用策略、Promotion、决策或交易。仅在 STRAT-01 与 DATA-02 双退出后启动 STRAT-02，积累真实 PIT/OOS、来源链和回执，禁止追填可知时间。STRAT-03 仍延期。

**本次核验索引。** `dev/next-development` 输入 `1b02bb06a9f067f8c4f3490555e6cffab8d6bf11`，批准回执绑定 `fe0fc33bc78390c15244025f176cfd6ed31550e8`。2026-12-27 14:10:15 UTC，`python scripts/preflight_strat_01_approved_inputs.py` 退出 0，批准件 8/8，`current_owner_ledger.checked=false`。本机 `.tmp/strat01-inputs-20261227/approved.json` SHA-256 `8a7f8a69fbd66ff522c479093b5c18d9e90c2adcfa787006ccabf704c4a4aab3`。同目录 `crosscheck.log` SHA-256 `e6261d37769e1ce6eacf1f367a834835cb7274bed96ccb2790cc0340c4ddacd4`，核对选用材料、批准字段和 `.tmp/strat01-release-1217/rc8/receipt-digests.txt` 中 16 份历史原件，登记与重放一致，两次回读匹配。旧回滚为隔离测试，不折算为本次预演。

同一事项的开发核验原件在上述目录。注册表 `2026-12-27.v744` 经 `scripts/check_active_plan_registry.py` 检查零违规（`registry.log` SHA-256 `6a85c11cc2e7c4f0097503a08bd49ae0cb9613687cec5b4a20dbeef191bff6e4`）。pytest 运行 `test_active_plan_registry.py` 和 `test_strat_01_approved_input_preflight.py`，165 项通过（`tests.log` SHA-256 `b1732ad375dbd57a2002c5521a3283a21ca97ea4db34f0699e812c65c3e75bc9`）。

### 4.5 完整能力的长期验收条件

下表保留运行与消费验收边界，不能据此给 STRAT-01 派开发任务。§5–7 仅在相应工作获准启动后适用。

| 能力 | 运行所需来源 | 后续工程范围 | 自动化完成条件 | 完整能力状态 |
|---|---|---|---|---|
| R1 Forecast Baseline | Publication、actual member/vintage、真实 trial owner、Valuation consumer 授权 | Data Center actual receipt materializer、Research trial owner 接线、consumer UAT | 季度 forecast-vs-actual 可按 PIT 重放，人工 Promotion 完成 | `BLOCKED` |
| R2 Market Structure | taxonomy/calendar Publication、两个完整周期、Audit outcome/facts | Publication/calendar adapter、cycle receipt、Audit canonical provider | trial 与 monitoring 可由 server-selected 完整 owner graph 重放 | `BLOCKED` |
| R3 Macro Factor | 宏观 vintage、代理资产、Regime/OOS trial、Promotion | Data Center/Regime 真实 source registration、trial/Promotion owner 接线 | inference/trial/monitoring 全图满足 PIT 与 OOS 门槛 | `BLOCKED` |
| R4 Risk/Allocation | 真实 R3 Promotion、returns/covariance/Regime PIT、成本约束 | Portfolio owner receipt materializer、Research Promotion 接线、consumer review | monitoring healthy 且 manual consumer review 通过 | `BLOCKED` |
| R5 Relative Value | 可靠曲线、信用估值、Bond Master/CashFlow/Calendar Publication、Portfolio outcome | Fixed Income/Data Center/Portfolio 真实 owner 接线 | active lifecycle 与 latest complete monitoring 同时可重放 | `BLOCKED` |
| R6 State Model | 真实 simple-baseline shortfall、PIT/OOS、稳定标签、scope binding 数据 | qualification owner registration、monitoring 数据积累、manual activation review | qualification healthy、scope owner 有效、人工激活授权完成 | `BLOCKED` |
| R7 Scenario Research | Risk Center policy、Forecast history/outcome、calibration、analogy/path raw history | Signal/Research owner receipt 定时物化、Promotion 与 family lifecycle 运营流程 | result 与 post-promotion monitoring 完整，人工 Promotion/Retire/Rollback 可审计 | `BLOCKED` |
| R8 Optimization Monitoring | R3/R4/R5 Promotion、Portfolio/Broker 真实 period feedback、consumer 验收 | Promotion adapter 数据接入、Portfolio/Broker receipt 周期任务 | 11 项指标完整、monitoring healthy、人工 consumer review 通过 | `BLOCKED` |

## 5. 每个开发批次的 Definition of Done

每个 owner/source 纵切只有同时满足以下条件才能标记完成：

- [ ] 真源和业务 owner 已明确，不存在反向依赖或重复权威表。
- [ ] ID-only command、strict codec、append-only ORM、schema-only migration 已完成。
- [ ] exact PIT read、winner/fork、rollback、tamper 和 ORM mutation guards 已覆盖。
- [ ] public mutation inert，recursive public object graph 不含 writer/token/clock/atomic/append 能力。
- [ ] 空库与缺失 owner 测试证明 `BLOCKED` 且零写。
- [ ] 真实数据 happy path 已在非 fixture 环境通过，并保存 evidence ID/hash/cutoff。
- [ ] Ruff、Black、isort、增量 mypy、architecture、governance 和 migration drift 全绿。
- [ ] 对应路线图、completion audit 与本备忘录状态已同步更新。
- [ ] 代码、迁移、测试、文档按主题分批提交，不混入用户其他改动。

## 6. 生产验收证据清单

开发团队每次申请把某项能力从 `BLOCKED` 调整为下一状态时，应附：

1. owner identity/version/content hash。
2. PIT cutoff 与完整 member manifest。
3. observed/available/recorded/valid clocks。
4. receipt、assessment、monitoring、Promotion/authorization 的 ledger IDs。
5. exact replay 输出与原输出的 hash 一致性结果。
6. stale、missing、fork、tamper、rollback 和重试测试结果。
7. consumer/UAT 责任人、日期、结论及回滚点。
8. PostgreSQL 并发与权限验证结果。

仅有“任务执行成功”“表里已有数据”或“页面显示正常”不能作为收口证据。

## 7. 推荐执行顺序

1. 先接 Data Center/Signal/Regime 的真实 owner 与 Publication/PIT receipts。
2. 再接 Portfolio/Fixed Income/Broker/Audit 的事实与对账 receipts。
3. 运行 trial、assessment 与 monitoring，积累足够周期。
4. 执行人工 Promotion/qualification/activation review。
5. 最后开展 consumer UAT、权限验证和生产回滚演练。

## 8. 关联文档

- [策略研究能力路线图备忘录](../business/strategy-research-capability-roadmap-memo-2026-08-04.md)
- [策略研究能力完成度审计](strategy-research-capability-completion-audit-2026-08-05.md)
- [策略研究路线图执行计划](strategy-research-capability-roadmap-execution-2026-08-05.md)
- [R1/R2 readiness 计划](strategy-research-r1-r2-readiness-plan-2026-08-05.md)
- [R5–R8 readiness 与分阶段交付](strategy-research-r5-r8-readiness-and-staged-delivery-2026-08-05.md)

## 9. 状态更新规则

- 每完成一个真实 owner/source 纵切，在本文件对应清单和矩阵中记录日期、commit、测试和 evidence IDs。
- 只有真实数据证据通过后才允许将 `BLOCKED` 改为后续状态。
- 若发现 owner 语义不足，优先修正 source contract，不得现场猜测或由下游 assessment 反充。
- 未完成项必须保留明确 blocker、owner、下一动作和预计验证方式。

## 11. 2026-08-16 本地机制证据 allowlist 防绕过收口

本批只修复 STRAT-01 readiness 的本地防伪边界，不登记任何真实 owner、definition、policy、PIT/OOS、receipt 或生产数据：

- `OwnerMechanismAttestation` 现在在 Application composition 类型边界直接复用 `is_mechanism_attestable_requirement`，拒绝将 live-data、outcome、snapshot 或 reconciliation requirement 包装成静态“机制证据”。此前 JSON manifest loader 已有同一校验，但直接构造类型可绕过 loader；本修复关闭该绕过路径。
- 新增 `test_mechanism_attestation_type_rejects_live_data_requirements`，覆盖 scenario outcome history、Portfolio canonical snapshot 和 execution feedback 三类不可机制化 requirement；STRAT readiness/runtime 回归 `27 passed`。
- 该切片只证明机制 allowlist 的 fail-closed contract；R1–R8 真实 owner/definition/policy/calendar/scope、PIT/OOS 历史、canonical receipts、Promotion 与 consumer/UAT 仍缺，`STRAT-01`/`STRAT-02` 状态不变。

## 10. 2026-08-15 本地 readiness 防伪收口

本批只加强软件侧的 readiness 边界，不构造任何生产 owner、definition、policy 或历史数据：

- `tests/component/research/test_capability_readiness_runtime.py` 新增 R1/R2 运行时断言，确认 R1 的六项生产要求仍全部保持 `UNVERIFIED`，Forecast Baseline 的真实 specification 仍为 `MISSING`，R2 的五项生产要求仍全部保持 `UNVERIFIED`。
- 定向组件回归为 `8 passed`；断言验证的是“机制 manifest 不能升级为 production readiness”，不是能力已经具备。
- `STRAT-01` 继续等待真实 R1–R8 owner/definition/policy/calendar/scope 登记；`STRAT-02` 继续等待 `STRAT-01` 与 `DATA-02`，不因本地测试变绿而提前解锁 PIT/OOS receipts、对账或 Promotion。

## 12. 2026-08-16：机制 attestation 过期状态收口

本批修复了一个本地 fail-closed 缺口：`AttestedMechanismOwnerAdapter.collect()` 直接被调用时，过去只判断 `observed_at`，可能把已过期的机制 attestation 暴露为 `VERIFIED`。现在在 Application 边界先判断 `valid_until <= evaluated_at`，统一返回 `STALE` 和稳定阻断原因 `*.runtime.attestation_expired`。

- `tests/unit/research/test_capability_readiness_registry.py`：`20 passed`；Research focused 回归 `53 passed`。
- 增量 mypy：`0 regressions`；Black/isort 通过。
- 该切片不创建或回填任何 owner、definition、policy、calendar、scope、PIT/OOS、receipt 或生产数据；`STRAT-01`/`STRAT-02` 状态不变，生产 readiness 仍需真实 owner 与数据证据。

## 13. 2026-08-20：STRAT-01 全能力 readiness inventory contract

本批新增只读 `EvaluateAllCapabilityReadinessUseCase`，按 `ResearchCapability` 的 canonical R1–R8 顺序收集完整 `CapabilityReadinessReport`。每个报告仍由原 owner-scoped provider 独立生成，保留完整 requirement evidence 与 blocker，不把一个能力的机制证据合并到另一个能力，也不把静态机制 evidence 推导为 live-data readiness。

- `tests/component/research/test_capability_readiness_runtime.py` 新增全能力盘点回归；Research readiness/runtime 与既有 registry focused 合计 `29 passed`。
- 该 slice 只证明本地自动盘点和 fail-closed 聚合边界，不读取或写入生产数据库，也不创建 owner、definition、policy、calendar、scope、PIT/OOS、canonical receipt、Promotion 或 consumer UAT 记录。
- `STRAT-01` 仍等待真实 R1–R8 owner/definition/policy/calendar/scope 登记；`STRAT-02` 继续等待 `STRAT-01`/`DATA-02`，`STRAT-03` 继续等待真实 receipts、Promotion 和 consumer UAT。

## 14. 2026-08-21：STRAT-01 VPS canonical inventory 只读验收

在当前 VPS web 容器的 PostgreSQL `default` alias 内执行只读 `SELECT COUNT(*)`，不触发任何
业务写入。`research_r1_` 至 `research_r8_` 共 `65` 张 canonical 表、`portfolio_r4_`/
`portfolio_r5_`/`portfolio_r8_` 共 `7` 张表、四张 `equity_forecast_baseline_*` 表均为零行；
R1–R8 所需的 Data Center evaluation-actual、PIT manifest/fact-version、macro-factor
source/calendar/member-rule 与 market-structure evidence/calendar/series 表也均为零行。
原始只读盘点及运行态绑定见
[`evid-02-strat-01-vps-readonly-inventory-2026-08-21.json`](../deployment/evid-02-strat-01-vps-readonly-inventory-2026-08-21.json)，
其 SHA-256 为 `09d628c3070068e621bc3550bd0d20a70669274c29977c3ddfbc5006fafbf0e5`。

结果是明确的生产 blocker，不是缺少查询器：当前没有可供 R1–R8 使用的 canonical
owner/definition/policy/calendar/scope/qualification rows。现有 Data Center facts 不被现场
hash 或下游 readiness 反充为 owner evidence；不执行 synthetic seed、回填或 promotion。
因此 `STRAT-01` 仍为 `awaiting_production`，`STRAT-02`/`STRAT-03` 依赖不变，PIT/OOS、
receipts/lineage/reconciliation、Promotion、consumer UAT 与 rollback 继续 `BLOCKED`。

## 15. 2026-08-21：STRAT-01 current HEAD 只读 inventory 重绑

为消除旧候选绑定，针对当前运行 `a428edaad5cf70e0c47a5649c5f867ae6aeabdd5` /
`20260821060037` 的 PostgreSQL `default` alias 重新执行只读盘点。Research R1–R8 共 `65`
张 canonical 表、Portfolio R4/R5/R8 共 `7` 张表、四张 Equity baseline 表及全部 Data Center
actual/PIT/macro-factor/market-structure 依赖表均为零行。工件
[`evid-02-strat-01-vps-readonly-inventory-2026-08-21-head-a428edaad.json`](../deployment/evid-02-strat-01-vps-readonly-inventory-2026-08-21-head-a428edaad.json)
绑定相同 commit/release/image，SHA-256 为
`e93fdcef3591aece3d9d9412a9e58b288e9514a759e3a2fe048d2d85bf56f95b`。

这仍是明确的生产 blocker：没有 owner/definition/policy/calendar/scope/qualification rows，
不执行 synthetic seed、回填或 promotion，也不把当前 Data Center facts 现场 hash 成 owner evidence。
因此 `STRAT-01` 继续 `awaiting_production`，`STRAT-02/03` 依赖不变；本次只更新候选绑定，不改变
生产状态或任何 execution gate。

## 16. 2026-08-23：STRAT-01 current candidate owner-ledger recheck

在 `4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` 上，以同一
PostgreSQL alias 重新执行只读盘点：Research R1–R8 的 `65` 张 canonical 表与
Portfolio R4/R5/R8 的 `8` 张表仍全部为零行，明确的 owner/operator/policy registry 也仍为零；
`data_center` 有实际事实/publication rows，但不能替代 owner-scoped strategy ledger。结构化
工件为 [`tar01-p0-readonly-ledger-inventory-2026-08-23-4cef9040.json`](../deployment/tar01-p0-readonly-ledger-inventory-2026-08-23-4cef9040.json)。
SHA-256 为 `7f4e859915e7e0a8399ee75558a12e660b34ef04000f29988291f59d47eaaa55`。

本轮没有创建、更新、删除、回填、promotion 或审批，也没有把现场 Data Center facts hash 成
definition/policy/scope/qualification evidence。`STRAT-01` 继续 `awaiting_production`；
`STRAT-02/03`、PIT/OOS、canonical receipts、Promotion、consumer UAT 与 rollback 依赖不变。

## 17. 2026-08-23：STRAT-01 当前运行候选 owner-ledger 只读复核

按照 active registry 的 `auto_collect` 清单，在当前 web/celery 镜像
`agomtradepro-web:20260822134658` 上，通过同一 PostgreSQL `default` alias 执行
SELECT-only 盘点；manifest source commit 为
`4cef9040cccc2127c3f8128c8d858bc7958df2a4`。R1–R8 的 `65` 张 canonical 表全为零行，
Portfolio R4/R5/R8 的 canonical 前缀精确命中 `7` 张表且全为零行，Account
owner-assignment 的 `9` 张表与显式 owner/policy/operator registry 也全为零行。结构化
工件为 [`strat-01-owner-ledger-readonly-recheck-2026-08-23.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-23.json)。
工件 SHA-256 为 `20e1d1c23ad00ab89879c1d2b2a4c93c051b07f9af0286c6df2c4f459c8d5ab6`。

本次仅采集现状，没有创建、更新、删除、回填、promotion 或审批；Data Center 的事实与
publication 不被现场 hash 成 owner evidence。结果仍固定
`STRAT-01=awaiting_production`、`production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`、`human_approval_status=not_collected`；`STRAT-02/03`
及 PIT/OOS、canonical receipts、Promotion、consumer UAT、rollback 与 owner/reviewer 签署
继续等待真实业务输入。

## 18. 2026-08-23：STRAT-01 当前候选 owner-ledger 新鲜只读复核

在仍运行的 `4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` /
image `agomtradepro-web:20260822134658` 上，通过同一 PostgreSQL `default` alias 执行
SELECT-only 盘点。Research R1–R8 前缀命中 `65` 张表、Portfolio R4/R5/R8 前缀命中 `7`
张表、Account authority/assignment 广义匹配 `15` 张表、owner/policy/operator/assignment
广义匹配 `34` 张表，所有表的 row count 均为 `0`。数据库为 `agomtradepro`、schema 为
`public`，观察时间为 `2026-08-23T13:26:42.792053Z`。

结构化工件为
[`strat-01-owner-ledger-readonly-recheck-2026-08-23-1326.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-23-1326.json)，
SHA-256 为 `3ea5b041e6f59a2936d0b28aa89ea262eaf70c4f16769094d4d409a16c159849`。Account 与
owner/policy/operator 数量是为新鲜复核增加的广义 selector，既有 canonical 精确 9/9
口径保持不变。本次仍未创建、更新、删除、回填、promotion 或审批；
`STRAT-01=awaiting_production`、`production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`、`human_approval_status=not_collected`，
`STRAT-02/03` 及 PIT/OOS、canonical receipts、Promotion、consumer UAT、rollback 与
owner/reviewer 签署继续等待真实业务输入。

## 19. 2026-08-24：STRAT-01 owner-ledger auto-collect recorder

为让 `STRAT-01` 的已登记 `auto_collect` 证据可重复校验，新增纯 Application
解析器 `apps/research/application/strat_01_owner_ledger_inventory.py` 与离线 CLI
`scripts/record_strat_01_owner_inventory.py`。解析器严格接受现有
`strat-01-owner-ledger-readonly-recheck.v1/v2` 快照，校验候选 commit/release/image、
同一 `default` alias、`select_only`、固定 inventory/query scope、计数/重复项、未知字段、
secret/token 字段和未来时间；默认 dry-run，`--write` 仅追加本地 content-addressed report，
不连接 PostgreSQL/VPS、不创建或修改生产记录。

现有 v1/v2 快照均解析为 `zero_seed`；即使未来观察到非零行，报告也只会是
`nonzero_unverified`，并固定 `production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`。新增回归 `14 passed`，并通过 Ruff、Black、isort、
增量 mypy 与 debt ceiling；本 slice 不改变 `STRAT-01` 的 `awaiting_production` 状态，也不
把 owner/definition/policy/calendar/scope/qualification rows 推导成 authority 或 readiness。

## 20. 2026-08-24：STRAT-01 当前候选新鲜 owner-ledger 只读采集

按 `STRAT-01` 的 `auto_collect` 清单，在同一运行候选
`4cef9040cccc2127c3f8128c8d858bc7958df2a4` / release `20260822134658` /
image `agomtradepro-web:20260822134658` 上，通过同一 `default` alias 的 Django
PostgreSQL connection 执行 `REPEATABLE READ READ ONLY` 事务。Research R1–R8
前缀命中 `65` 张表、Portfolio R4/R5/R8 命中 `7` 张表、Account authority/assignment+广义匹配 `15` 张表、owner/policy/operator/assignment 广义匹配 `34` 张表，所有表的+row count 均为 `0`；数据库为 `agomtradepro`、schema 为 `public`，观察时间为+`2026-08-23T23:41:27.301458Z`。+
原始快照 [`strat-01-owner-ledger-readonly-recheck-2026-08-24-2341.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-24-2341.json)+的 SHA-256 为 `4a8163e816196cc364ab315b94c269f5a3e4d47f7cc6d67c9d47cbf498ec7ec9`，+经 `record_strat_01_owner_inventory.py --write` 生成 content-addressed report+[`4427a38da21d5da577de577f6bb4072eb3361c735453e887a224bf018a2ebc20.json`](../deployment/strat-01-owner-ledger-inventory/44/4427a38da21d5da577de577f6bb4072eb3361c735453e887a224bf018a2ebc20.json)。+
报告 outcome=`zero_seed`，固定 `production_claim=false`、`production_ready=false`、+`runtime_enablement=not_authorized`；本次没有创建、更新、删除、回填、promotion 或审批，+也没有把 Data Center facts 转换成 owner evidence。`STRAT-01` 继续 `awaiting_production`，+`STRAT-02/03`、PIT/OOS、canonical receipts、Promotion、consumer UAT、rollback 与+owner/reviewer 签署仍等待真实业务输入。

## 21. 2026-08-24：STRAT-01 当前部署候选新鲜 owner-ledger 只读采集

在不重新部署 VPS、不写入生产库的前提下，对当前受控候选
`94abd76e46eeef4a8e21853799c7d69bcd9bbe3b` / release `20260824133504` /
image `sha256:1c560b5fed14964a008c278a88d9f3e3b144444a172ecc239d06cedbd76d6a3e` 执行一次
同一 `default` alias 的 Django PostgreSQL `REPEATABLE READ READ ONLY` 事务。观察时间为
`2026-08-24T07:07:57.465189Z`，Research R1–R8 命中 `65` 张表、Portfolio R4/R5/R8 命中
`7` 张表、Account authority/assignment 广义命中 `16` 张表、owner/policy/operator/assignment
广义命中 `35` 张表；四组全部 `row_count_total=0`、`nonzero_table_count=0`。

原始快照 [`strat-01-owner-ledger-readonly-recheck-2026-08-24-0707.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-24-0707.json)
的 SHA-256 为 `c1f06ea97f7991e0fbb7ce3c481fa7382b153b0ddb8809c4f1965dcd0fb45ec3`，经
`record_strat_01_owner_inventory.py --write` 生成 content-addressed report
[`0bed8c11f20f7b93b1b5cb424270f98419f61e6c948f61f46a9c775a9ed3c0ca.json`](../deployment/strat-01-owner-ledger-inventory/0b/0bed8c11f20f7b93b1b5cb424270f98419f61e6c948f61f46a9c775a9ed3c0ca.json)。

报告 outcome=`zero_seed`，固定 `production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`、`human_approval_status=not_collected`；本次只读采集，
未创建、更新、删除、回填、promotion 或审批，也未把 Data Center facts 转换成 owner evidence。
`STRAT-01` 继续 `awaiting_production`，`STRAT-02/03`、PIT/OOS、canonical receipts、
Promotion、consumer UAT、rollback 与 owner/reviewer 签署仍等待真实业务输入。

## 22. 2026-08-29：STRAT-01 当前生产候选 owner-ledger 只读重绑定

按 `STRAT-01` 已登记的 `auto_collect`，对当前生产候选
`45d7616d3c38a86853104f93dbd3f13bd9a48838` / release `20260826135953` / image
`sha256:c481bb88ac6547165bdebcd34573a6f0d69b042c93ce37136b8ea3b160a1ce66` 执行一次
`default` alias 的 PostgreSQL `REPEATABLE READ READ ONLY` inventory。观察时间为
`2026-08-29T06:06:37.331596Z`；Research R1–R8 命中 `65` 张表、Portfolio R4/R5/R8 命中
`7` 张表、Account authority/assignment 广义命中 `16` 张表、owner/policy/operator/assignment
广义命中 `35` 张表，四组均为 `row_count_total=0`、`nonzero_table_count=0`。

原始快照
[`strat-01-owner-ledger-readonly-recheck-2026-08-29-45d7616d.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-29-45d7616d.json)
SHA-256=`7361711a11d252250c4bf523fbb4741cf41bdd5ab7785df69ef818fb9b7ac9c6`，经现有 recorder
生成 content-addressed report
[`1f9d9730d3e537f32c194fb179e060564852c33efcae8e8b289412a495898d97.json`](../deployment/strat-01-owner-ledger-inventory/1f/1f9d9730d3e537f32c194fb179e060564852c33efcae8e8b289412a495898d97.json)，
outcome=`zero_seed`，并固定 `production_claim=false`、`production_ready=false`、
`runtime_enablement=not_authorized`。

本轮未创建、修改、删除、回填、promotion 或审批，也未把 Data Center facts 转换为 owner
evidence。该证据只将既有 zero-seed 阻断重绑定到当前生产候选；`STRAT-01` 继续
`awaiting_production`，真实 owner/definition/policy/calendar/scope/qualification 输入仍需业务
owner 决定，`STRAT-02/03` 依赖不变。

## 23. 2026-08-29：STRAT-01 部署后 owner-ledger 只读重绑定（09269c14）

在 candidate `09269c14db1024584913081db49919085f34d008` / release `20260829163806` /
image `sha256:08650701deaa8286c5818a9ed1ba15d96f740fcc646d38e56d0a979c413884da`
上执行同一 `default` alias、单个 PostgreSQL `REPEATABLE READ READ ONLY` inventory。观察时间
`2026-08-29T09:20:58.172893Z`；Research R1–R8 为 `65` 表、Portfolio R4/R5/R8 为 `7`
表、Account authority/assignment 广义集合为 `16` 表、owner/policy/operator/assignment 广义
集合为 `35` 表，四组均为 `row_count_total=0`、`nonzero_table_count=0`。

原始快照
[`strat-01-owner-ledger-readonly-recheck-2026-08-29-09269c14.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-29-09269c14.json)
SHA-256=`263f9813715e5577b1423d04f9409f10ad03ced5c1bd6fa9c021345cd68253c7`；canonical recorder
生成
[`65fb8e2f45db6ddcea7bc19e4b96accf41764598644fd8b37d9abcec0e864a79.json`](../deployment/strat-01-owner-ledger-inventory/65/65fb8e2f45db6ddcea7bc19e4b96accf41764598644fd8b37d9abcec0e864a79.json)，
artifact SHA 与文件名一致，outcome=`zero_seed`，并固定 `production_claim=false`、
`production_ready=false`、`runtime_enablement=not_authorized`。

本轮未创建、修改、删除、回填、promotion 或审批。STRAT-01 继续
`awaiting_production`；下一门仍需命名业务 owner 提供并批准真实 definition/policy/calendar/
scope/qualification，不能从零行只读事实推导 readiness。

## 24. 2026-08-30：最终 release STRAT-01 owner-ledger 只读重绑定（36b72d2f）

按 active registry 的 `production auto_collect`，先从运行容器、release symlink 与 OCI label
复核 deployed commit=`36b72d2fc01604afdb15d236a1e91d082fb62a5b`、release=
`20260830071422`、image=
`sha256:09f6491440a4bc16934ac5544c793a0b5b9d22c8ec6f8ab35d61693b0121c94b`。随后在同一
`default` alias 的 PostgreSQL `REPEATABLE READ READ ONLY` 事务中，以四个既定 selector
从 `public` schema 发现目标表并逐表执行安全 identifier quoting 的 `COUNT(*)`。观察时间为
`2026-08-30T02:48:34.840669Z`；Research R1–R8 命中 `65` 张表、Portfolio R4/R5/R8
命中 `7` 张表、Account authority/assignment 广义集合命中 `16` 张表、
owner/policy/operator/assignment 广义集合命中 `35` 张表，四组均为
`row_count_total=0`、`nonzero_table_count=0`。

原始 strict snapshot
[`strat-01-owner-ledger-readonly-recheck-2026-08-30-36b72d2f.json`](../deployment/strat-01-owner-ledger-readonly-recheck-2026-08-30-36b72d2f.json)
SHA-256=`6f8dac572a2c72c410975413833d9c4852462fff9b5a31779499d69536035814`；经现有 recorder
生成 content-addressed report
[`71bd1af35985eea8795f797095de07522b5ad7ece3a4562f70ca44c64f9299d4.json`](../deployment/strat-01-owner-ledger-inventory/71/71bd1af35985eea8795f797095de07522b5ad7ece3a4562f70ca44c64f9299d4.json)，
artifact SHA 与文件名一致，outcome=`zero_seed`，并固定 `production_claim=false`、
`production_ready=false`、`runtime_enablement=not_authorized`。

本轮没有部署、生产写入、owner/definition/policy/calendar/scope/qualification 创建、回填、
Promotion 或审批，也没有把 Data Center facts 转换为 owner evidence。该 checkpoint 只把
zero-seed 阻断绑定到最终 release；`STRAT-01` 继续 `awaiting_production`，`STRAT-02/03`
依赖不变。下一真实门仍是命名业务 owner 提供并批准真实输入；候选或 owner-ledger 状态未
变化前不重复相同 inventory。

## 25. 2026-08-30：STRAT-01 R1–R8 业务 owner 审核入口

最终 release 的 owner-ledger zero-seed 事实已绑定到
[`evid-strat-production-authorization-preflight-2026-08-30-36b72d2f.json`](../deployment/evid-strat-production-authorization-preflight-2026-08-30-36b72d2f.json)，
SHA-256=`8518c165c21395716497a320f23e232d2744e29bea1cec8281f50fd7d19787ae`。审核团队使用
[`strat-01-business-owner-review-return-template-2026-08-30-36b72d2f.json`](../deployment/strat-01-business-owner-review-return-template-2026-08-30-36b72d2f.json)，
SHA-256=`c21b14ed8a60123f3412fde414a4c2aab6ccd695eb651e5daef7722973322c24`，对 R1–R8 每项分别
提交真实 business owner、带 hash 的 definition/policy/calendar/scope、sample window、qualification/
falsification，以及适用的 benchmark/cost/liquidity/label/invalidation/retire/rollback 语义。

稳定入口为
[`docs/reviews/release-36b72d2f/evidence-strategy/README.md`](../reviews/release-36b72d2f/evidence-strategy/README.md)，
动态清单为
[`review-checklist.json`](../reviews/release-36b72d2f/evidence-strategy/review-checklist.json)，final report 输出到
[`reports/evidence-strategy/`](../reviews/release-36b72d2f/reports/evidence-strategy/README.md)。业务定义审核通过后仍须先运行
canonical schema/hash/current-head/overlap dry-run；append-only production registration 必须另取第二阶段
精确授权，执行后的 rows/hashes/current-head 另行验收。PIT/OOS、Promotion、consumer UAT 与 strategy
execution 均不在本次审核范围，不能预签。

本 checkpoint 没有生产写入、registration、backfill、Promotion 或审批。模板仍为
`template_only=true`；`STRAT-01` 继续 `awaiting_production`，`STRAT-02/03` 依赖、全局 deny 与
`execution_focus=null` 均不变。

## 2026-08-30 single-owner 回传处理

唯一真人项目所有者已经满足 owner 身份与治理角色要求，STRAT P1 回传作为真实 `DEFER` 收录；不再要求
另一名自然人签字。但 R1–R8 的 definition、policy、calendar、scope、sample window、qualification、
falsification、cost/liquidity/label/invalidation 等内容仍未由 owner 给出，65/7/16/35 表也仍为零。
这些业务定义不能由自动化猜测，所以 `STRAT-01=awaiting_production`；owner 提供最小真实策略定义后，
直接进入 canonical dry-run 和 append-only registration，不再重复多人审批流程。

## 2026-09-02 successor owner-ledger revalidation

候选 `aa7127ff4d9f71555b0d0486314da5518bd2ac20` / release `20260901232812` 的单一
PostgreSQL `REPEATABLE READ READ ONLY` inventory 再次确认四个既定 selector 全为 zero-seed：Research
R1–R8 `65` 表、Portfolio R4/R5/R8 `7` 表、Account authority/assignment `16` 表，以及显式
owner/policy/operator/assignment `35` 表，全部 `row_count_total=0`、`nonzero_table_count=0`。
canonical report 为
[`1a39e4e8088b50a26e7e5fcbadca7ae753286ea3f3ba55364294f585924682b3.json`](../deployment/strat-01-owner-ledger-inventory/1a/1a39e4e8088b50a26e7e5fcbadca7ae753286ea3f3ba55364294f585924682b3.json)，
outcome=`zero_seed`，production/runtime claim 均为 false。

本轮没有 registration、backfill、Promotion、approval 或 policy/definition 写入。STRAT-01 保持
`awaiting_production`；下一门仍是唯一真人 owner 提供最小真实 definition/policy/calendar/scope/sample
window/qualification/falsification 输入，先跑 canonical dry-run，再对 append-only registration 单独取证。

## 2026-11-28 STRAT-01 登记准备与生产来源复核

北京时间 14:01–14:02，生产 Web、镜像及部署 checkout 对应 `27d25afaf85909aed26272b98c026a9e7fd4a81e`，发布标签 `20261125181753`。宿主与容器挂载的发布清单 SHA-256 均为 `05a91ae94c75562dbf0b1ab24b065bb7d53759a7522e8ed43a1e88f3256258ae`。各 PostgreSQL 事务在 REPEATABLE READ / READ ONLY 下执行并回滚，分别在查询前后核验部署身份。

- **批准与台账。** 开发提交 `3a13c840bb1cace27763ab14ca71e37743d5dc30` 上，八项定义、policy、qualification 引用及 Owner 收据通过签署字节、版本和有效期校验。[F1 决定](../reviews/owner-scope-freeze-2026-10-18/decision-f-strategy-registration.md)适用于八项登记。Research 65 张与 Portfolio 7 张目标表合计 0 行。盘点预演结果为 `nonzero_unverified`，摘要 `d2b9e72f2ae62f1877f5201bc7389dcaea02771aab498715bd54cdee2bfdcc65`。34 张限定来源表均存在，三类授权表的 9、4、9 行中直接匹配八项 scope ID 的各为 0。间接授权关系尚未核实。
- **R2 首项登记。** 资产组修订、投资者资金流定义、市场结构期间日历、序列和证据五张表均无记录。五个通用 universe 配置均不匹配获批 scope ID。使用批准的 `strat.r2.explanatory-trial.policy / 1.0.0` 及此次生产来源观测时点，在本地走公开 Research 登记入口，返回 `R2 trial-policy canonical definition provider is unavailable`，入口执行期间 SQL 调用 0 次。部署提交与开发提交的该组装入口和登记用例文件一致。下一份业务输入为按形成时点冻结的资产组、分类修订、成员及其可知时间、同一 Publication 的引用。Data Center 已有 `ResearchDataFoundationFacade.register_asset_group` 和 `register_investor_flow` 承接版本化来源。Research 仍须接入可按 policy、版本和时点精确读取的权威定义，再按真实身份与当前台账做登记预演。
- **R7 真实引用。** 将风险模块已批准的 2015 股灾、2018 贸易战、2020 疫情三个 revision UUID 和哈希逐项对齐后，三者在 Signal 预测台账和兑现回执中的匹配数均为 0。兑现来源定义、来源成员、来源清单、结果和校准样本定义五张表均为空。可复用三个不可变情景引用，仍缺策略选用记录、客观兑现规则与独立结果来源。
- **验收范围。** 已核查来源中可供正式登记的完整范围为 0/8，生产登记写入 0。STRAT-01 继续等待生产登记。STRAT-02 仍依赖 STRAT-01 与 DATA-02 的完整退出。本地盘点与 R2 登记单测共 25 项通过。原件位于 `.tmp/strat01-preparation-20261128-135855/`，含 `approved-inputs.json`、`runtime-ledger-counts.json`、`current-recorder.json`、`source-facts.json`、`selected-source-references.json`、`r7-signal-links.json`、`r2-facade-02.log` 及 `unit.xml`。


### R2 历史成分登记预演（2026-11-28）

在开发提交 `444ac2e61630d935220f2e73ca93d9ea534bdaec` 上，以沪深300、科创50作为候选资产组。逐份保留来源日期、原文件 SHA-256、排序后的证券代码集 SHA-256。交易所和指数公司公开件仅由本地下载；资产主档仅读取本地 SQLite。原项目的 Data Center 登记用例在独立内存库执行，组修订号 1 仅用于该次预演。上述候选组与 R2 批准范围的正式绑定仍待核验。

| 成分版本 | 来源和时点 | 预演结果 |
| --- | --- | --- |
| 沪深300，2005-07-01 | 上交所 7 月 12 日公布 300 只完整名单。6 月 22 日公告中的 14 只调入、14 只调出与完整名单全部吻合。[完整名单](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20150911_3984900.shtml) · [调整公告](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20150911_3984898.shtml) | 两份本地 Qlib 成分区间在该日各给出 302 只，各与官方名单重合 192 只。官方名单中有 40 个代码在本地主档找不到。保留完整名单，整组止于登记前检查。 |
| 科创50，2020-07-23 首发 | 6 月 19 日的上交所公告附 50 只完整名单。预演仅取首发日收盘，按公告先于形成日确定可知性。[公告与附件](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20200619_5130634.shtml) | 本地主档匹配 50/50，逐项登记和回读通过。按公共可知时间查询，首日收盘可见 50 只。将观察范围限定于首日，不推算之后的成分。 |
| 沪深300，2026-11-27 | 指数公司文件内 300 行均标识 000300 和 20261127。服务器最后修改时间为北京时间 11 月 28 日 17:35，17:45 获取，按获取时点保守处理。滚动下载地址按原件哈希固定。[中证指数成分文件](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/000300cons.xls) | 本地主档匹配 300/300，逐项登记和回读通过。回查 11 月 27 日收盘可见 0 只；本次原件无法证明当时已发布。 |

两组共 350 行逐项比对内容哈希，重复登记返回相同记录，回滚后组与成员记录均为 0。对批准的 `strat.r2.explanatory-trial.policy / 1.0.0` 再走公开 Research 登记入口，仍在 SQL 前返回 `R2 trial-policy canonical definition provider is unavailable`。下一步是绑定选定资产组、主体分类、序列与日历的同一 Publication，并接入可按批准版本和时点读取的 Research 定义。此次未建立 72 个月试验窗或两个市场周期，DATA-02 配额调用及生产写入均为 0。

### R2 科创50同一候选发布与 Research 登记预演（2026-11-28）

以 `SSE.000688` 修订 1 的 2020-07-23 收盘成分为范围，在独立 SQLite 内存库一次登记并逐条回读 110 条发布成员。资产组与 50 条成分、批准口径中的 6 类主体、融资余额指标与序列定义各 1 条、50 条融资余额观测以及 1 份月度日历共用一个发布 ID。Data Center 候选为 `1a35b517-1e3a-43e0-aa63-2e408c54d50d`，版本 `r2-local-rehearsal.v1`，成员哈希 `d53c6fa37ef8c2650a62afde2b1ef1f8f3df078673ab1a19564de245c2615911`。分类和日历分别计算投影哈希，两者绑定同一发布 ID、版本和成员哈希，知悉时间为本次构建时间。

- **样本与时点。** 上交所 2020-07-23 融资融券明细有 1,006 条，首发成分匹配 50/50。`SSE_MARGIN_RZYE` 是融资主体的直接日频人民币余额。本次于 2026-11-28 取得该原件，无法据此证明 2020 年月度截止时已取得这些观测。两份现有 Qlib 日历与交易所休市安排交叉核对，7 月最后交易日为 7 月 31 日，下一月第 5 个交易日截止为 8 月 7 日 18:00（上海时间）。[首发名单公告](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20200619_5130634.shtml) · [融资融券明细](https://www.sse.com.cn/market/othersdata/margin/detail/) · [2020 年休市安排](https://www.sse.com.cn/disclosure/announcement/general/c/c_20191220_4969627.shtml)
- **登记结果。** Research 预演入口可按文件摘要读取规范策略定义、按策略 ID/版本/时点匹配、核对两个发布投影，并在同一事务内复读及尝试登记。实际使用 `APPROVE-STRAT-20260915-01` 与其固定摘要的 R2 业务规则。批准回执的规范内容哈希为空，且缺少带逐序列逐月观测引用和两个预定义市场周期的规范策略正文。实际登记返回 `canonical R2 policy body is unavailable`，策略账本 0 条。本批覆盖 1 类直接观测、1 个交易日；批准范围要求 72 个连续月、至少 4 类主体（含 2 类直接观测）及两个事前定义、各至少 24 个月的完整周期。[R2 批准业务规则](../business/strategy-research/strat-01/r2-market-structure.md)
- **验收原件。** 本机 `.tmp/strat01-star50-release-20261128-193410/result.json` 含成员引用、投影、输入摘要和回滚结果，`run.py` 为本次重放程序。真实输入基础提交为 `97c996d9c`，运行时读取入口文件 SHA-256 为 `cc6f4b5724469a61924879a118327fc5323ed0c32143481a9d2da44f5141286f`。候选保留研究专用限制；回滚后候选、事实和策略账本新增均为 0，生产调用、生产写入、DATA-02 窗口使用均为 0。前两次尝试的限制状态冲突、时区序列化差异分别保留在 `run-01.log`、`run-02.log`，最终同一候选的回读结果见 `run-04.log`。

原件、完整代码表与重放脚本保存在 `.tmp/strat01-r2-members-20261128-174438/`。`dry-run.json` 的 SHA-256 为 `48b56fc5e22a246088fcdad1e9662446fe59d22fbfb9864518c66392f93f3908`，含三份成员清单摘要、原件引用及 40 项主档缺口；`compare.log` 保存 Qlib 交叉核查。
- **代码验证。** 最终改动在带完整迁移的私有 SQLite 环境通过 22 项 R2 登记测试（`r2-final.xml`）。规范策略样例可完成双读、写入并回滚；篡改摘要、拆换投影、混入其他发布、缺少序列或资产不匹配均遭拒绝。此前跳过迁移的运行因缺少权限代际种子导致测试清库失败（`green.log`）。增量 mypy、全量债务上限和模块投影校验均通过。

### R2 科创50月度序列与两周期批准件核对（2026-11-28）

沿用首发 50 只名单，按上交所 25 次季度公告的生效日重建各月成分（其中 1 次明确无变动，共 87 对调入调出），保留每份公告及附件摘要。按月检查分母始终为 50；2026-10 末的名单与中证 2026-11-27 完整名单逐只相符。自 2020-07 至 2026-10 共取 76 个已结束月的最后交易日，用上交所交易日期计算次月第 5 个交易日 18:00 的截止时点。2020-11 至 2026-10 是融资与首批 ETF 可共同比较的 72 个月，尚未获批为试验窗。[首次调样](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20200828_5194557.shtml) · [2026 年三季度调样](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20260828_10830242.shtml) · [中证完整成分文件](https://oss-ch.csindex.com.cn/static/html/csindex/public/uploads/file/autofile/cons/000688cons.xls)

| 主体及直接可观察的口径 | 取得的月度序列 | 登记所缺证据 |
| --- | --- | --- |
| 融资，逐股月末融资余额（人民币元） | 76 个月每月 50/50，合计 3,800 个证券月值。逐月回算全组余额。最后两个月补齐交易所分页后，分别核对全市场 2,001、2,017 条。 | 本次取得的是 2026-11-28 回查值，各期截止前可见的数值版本仍待核实。[上交所明细](https://www.sse.com.cn/market/othersdata/margin/detail/) |
| 公募 ETF，产品月末总份额（份） | 首批四只 588000、588050、588080、588090 自 2020-11 起各 72 个月，共 288 个产品月值。 | 四只产品属于一类主体；计量范围限各自份额，未提供逐股持仓或净申购金额。历史版本的可知时间同样待核实。[交易所份额](https://www.sse.com.cn/market/funddata/volumn/etfvolumn/) · [首批产品身份](https://etf.sse.com.cn/fundtrends/c/10055594/files/c41feab91f544352ac2782c4f24b0bb3.pdf) |
| 外资，沪股通逐股月末持股（股） | 东方财富逐股历史返回 39 个有记录的月末、1,110 个证券月值；其中 11 个月达到 45/50 的覆盖线。 | 缺失证券未补零。港交所第二阶段自 2024-08-19 生效，北向持股改为按季披露；该来源无法支持 72 个连续月度观察。[持股口径](https://www.hkex.com.hk/News/Market-Communications/2024/2404122news?sc_lang=en) · [生效公告](https://www.hkex.com.hk/-/media/HKEX-Market/Services/Circulars-and-Notices/Participant-and-Members-Circulars/SEHK/2024/057_24_SEHK_adjustment-for-NB-data-dissemination_e.pdf) |
| 产业资本，澜起科技回购方案当月回购股数 | 从公司公告取得 29 个月，其中 16 个由当期直接说明、7 个由当月首次回购与月末累计确认、6 个由同一董事会决议下连续两份月末公告差额确认。10 个零值均有公告明确说明。 | 覆盖 1 只成分；这些观测只适用于披露的回购方案。以公告披露日结束时作为保守可知时间，29 个均在相应截止前。[发行人披露样本](https://static.cninfo.com.cn/finalpage/2026-11-03/1225653790.PDF) |

核对批准回执 `APPROVE-STRAT-20260915-01`、固定摘要的 R2 业务定义、仓库业务与治理材料以及本地 R2 台账。批准件只给出两个事前定义、各至少 24 个月的非重叠周期要求。所查来源中未发现含标签、起止日、分类版本和批准证据的实际划分；本地策略登记台账为空，同日既有生产只读盘点也记录 0 条。此次仅完成资料核验，未重跑完整登记预演。待四类主体在同一窗口满足月度覆盖与历史可知性，且找到获批周期划分及其引用后再执行登记。[批准规则 §5–6](../business/strategy-research/strat-01/r2-market-structure.md)

以开发提交 `607887490` 为取证基准。独立回验核对 531 份本次原件的 SHA-256，并将每个沪股通值回连源行。本机原件位于 `.tmp/strat01-star50-monthly-20261128-213856/`，`preflight.json` 的 SHA-256 为 `3d797aabd3b9581849f4d7cab5c512d9fd9d4be9e22a5083098a68cb85720954`。该索引含逐月覆盖、月度数据文件摘要与批准件核查范围。生产写入、生产 provider 调用与 DATA-02 窗口使用均为 0。

### 科创50月末披露版本与回购覆盖复核（2026-11-28）

沿用上一轮逐月名单、交易日历和次月第 5 个交易日 18:00（北京时间）的截止。对 76 个融资月末和 72 个 ETF 月末查询网址逐一查公开网页存档，148 个网址均未返回快照。上交所融资规则规定开市前公布前一交易日的明细，但本轮回查响应只有交易日，无法据此确定某个数值版本首次公开的时间。[上交所融资融券业务指南](https://www.sse.com.cn/lawandrules/guide2025/stock/jyglywznylc/zn/c/c_20230404_10797853.shtml)

| 主体 | 截止前可复核的数值 | 覆盖与证据边界 |
| --- | --- | --- |
| 融资 | 688008 在 2026-07-31 的融资余额为 15,138,534,339 元，次日 08:06 的 iFinD 报道列出同一数值。另有《证券时报》5 个月共 17 条记录，以百元精度与上交所回查值相符。 | 所核材料尚未取得上交所当期逐股余额原始版本。中证金融的担保证券明细和全市场余额汇总均无法验证逐股融资余额。[iFinD 原文](https://news.10jqka.com.cn/20260801/c678600046.shtml) · [证券时报样本](https://www.stcn.com/article/detail/1275165.html) |
| 公募 ETF | 588050、588080 在 2026-07 至 2026-10 各 4 个产品月的总份额与交易所回查相符。逐条核对托管平台记录的截止前运行时间、提交版本、数据交易日及换算单位。 | 8/288 个产品月有精确公开副本。四只基金共查到 700 条公告索引，95 条处于候选披露期；取得其中 55 份正文，按份、万份、亿份复核未找到对应月末总份额，其余 40 条正文待核。另核 2026-11-02 四只基金的申赎清单，可见前一交易日净值、申赎单位等字段，均未列月末总份额。[版本时间样本](https://github.com/H-Jett/etf-radar/actions/runs/30684627688) · [申赎清单归档](https://github.com/y1han/china_etf_pcf/releases/tag/20261102) |
| 产业资本 | 核对交易所目录、发行人公告 PDF 和与目录匹配的公告正文，共取得 576 份可读披露。可核实已披露方案当月回购股数的覆盖由 1 只、29 个成分月增至 49 只、415 个成分月。 | 65 个月有值；最高为 2024-03 的 22/50，达到 45/50 的月份为 0。195 个新增值取同一董事会决议下相邻两个月末累计数的差额，逐项核对两份披露、月份和差值。单个方案只证明其自身回购股数，其余成分保留缺失。[容百科技月度与累计数并列样本](https://static.cninfo.com.cn/finalpage/2024-01-03/1218792102.PDF) |

批准回执及业务规则的 Git 原件摘要与上一轮一致，未找到带具体边界的周期批件。需 Owner 确定连续 72 个月的试验窗、两个周期各自的名称与首末月，以及划分依据、分类版本和事前生效的批准引用。每个周期需完整、互不重叠、至少 24 个月，且在选样前定义。2020-11 至 2026-10 仍是可共同取数的候选窗口。四类主体的同期覆盖和历史版本仍有缺口，完整登记预演未启动。[业务规则 §5–6](../business/strategy-research/strat-01/r2-market-structure.md)

取证基准为 `2d2307026`。本机索引 `.tmp/strat01-star50-cutoff-20261128-221322/review.json` 含逐月覆盖、取值文件及原件摘要、逐笔旁证和批准核对结果，SHA-256 为 `3dc7be62c5fe060d7f1da8ee41d3b8e58a6b6211b89d93719a3765e004833d55`。本轮只用公开披露及本机文件，DATA-02 窗口使用、生产 provider 调用和生产写入均为 0。

### 科创50候选窗的 ETF 公告正文与融资原表（2026-11-28）

Owner 指定 2020-11 至 2026-10 为 72 个月的候选窗。沿用各月实际成分和次月第 5 个交易日 18:00（北京时间）的截止。两周期继续留空，完整登记预演未启动。

**ETF 公告。** 按上交所公告目录的文件地址取回上轮剩余 40/40 份 PDF，共 657 页。按基金代码 588000、588050、588080、588090 分别为 21、1、10、8 份。复核全文的日期、数值、单位及总份额上下文，未发现对应产品上月末总份额。两份同日同名的华夏公告分别披露人事和治理变更；其他材料中的最小申赎单位、合同定义和募集条件均已单列。此前 55 份也取回交易所 PDF，95 条候选公告已全部核对。上轮已有 8/288 个产品月的精确公开副本，本轮公告新增 0 个。[同名公告一](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-10-01/588000_20251001_C6P1.pdf) · [同名公告二](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2025-10-01/588000_20251001_T1O1.pdf)

**融资余额。** 从上交所融资融券明细页下载按钮定位到按交易日发布的 Excel 原表。取齐候选窗 72 份，在每份“明细信息”中按当月 50 只成分核对“本日融资余额(元)”。3,600 个证券月均与交易所查询原始响应逐元一致，另校验每月合计、明细行号和原表摘要。[上交所明细入口](https://www.sse.com.cn/market/othersdata/margin/detail/) · [首月原表](https://www.sse.com.cn/market/dealingdata/overview/margin/a/rzrqjygk20201130.xls) · [末月原表](https://www.sse.com.cn/market/dealingdata/overview/margin/a/rzrqjygk20261030.xls)

| 时段 | 月份 / 成分月 | 截止前版本证据 |
| --- | ---: | --- |
| 2025-06 至 2026-10 | 17 / 850 | 交易所文件服务器返回的最后修改时间均在当月末收盘后、对应截止前。例如 2026-10-30 原表的修改时间为北京时间 11 月 2 日 07:40，截止为 11 月 6 日 18:00。该时间描述所取文件的版本，独立历史抓取及首次发布时间另计。 |
| 2020-11 至 2025-05 | 55 / 2,750 | 55 份原表的服务器修改日均为 2025-06-27，晚于各自截止。逐个查原表网址的 Wayback 存档，未返回当月快照。补查 Common Crawl 的 37 个历史索引，32 个完成、5 个请求失败；已完成部分未返回目标原表。该时段保留可复核余额，截止前版本仍缺。 |

取证基准 `2f758b0c2`。本机索引 `.tmp/strat01-star50-disclosure-20261128-b/review.json` 的 SHA-256 为 `be87c9a5aae97aabddc16ad173d624630b8c7545248198e56f9b8a4718460b9c`。索引关联逐份公告复核、72 份原表和逐月版本时间。生产写入、生产 provider 调用、DATA-02 窗口占用均为 0。

### 科创50融资存档重试与 ETF 管理人历史文件（2026-11-28）

融资原表的 5 个 Common Crawl 失败索引均已重试，全部返回明确的“无收录”响应。连同上轮，37 个索引已查完。检索覆盖上交所原表公共目录，候选窗早期 55 个月（2020-11 至 2025-05）仍缺截止前版本；72 个月原表余额核对及后 17 个月服务器版本时间的结论沿用上节。

| ETF 原始材料 | 核对结果 | 可计入当月截止前的新增份额记录 |
| --- | --- | ---: |
| 四家管理人在上交所披露的季度报告 | 2020 年四季度至 2026 年三季度，每季四只产品，共 96 个产品月。逐份提取期末总份额，按交易所公布的百份精度折算，96 笔均一致。官网另取华夏、工银瑞信、易方达 6 份报告交叉核对。所有季报披露日均比各自月度截止日晚 10 至 14 个自然日。 | 0 |
| 华夏 588000、易方达 588080 的管理人历史申赎清单 | 各月取次月首个交易日的清单，逐份核对代码、当日及上个交易日。两只各 72 份，共 120 份旧版文本、24 份 XML。文件列示申赎单位、单位净值等字段，未列基金总份额。 | 0 |

例如，华夏 2026 年三季度末报告的总份额为 58,238,668,177 份，上交所显示 5,823,866.82 万份；该报告于 10 月 27 日披露，对应截止日是 10 月 14 日。工银官网的净值文件亦无总份额字段；华泰柏瑞官网产品与历史清单详情未能取得，已核其在上交所披露的全部 24 份季报。原有 8/288 个产品月的截止前公开副本保持原证据等级。[华夏季报](https://www.chinaamc.com/front/front/file/preview/1b0ebd651d35d3f839e23deac7384fe2/华夏上证科创板50成份交易型开放式指数证券投资基金2026年第3季度报告.pdf) · [上交所份额口径](https://www.sse.com.cn/market/funddata/volumn/etfvolumn/) · [易方达日期版清单示例](https://cdn.efunds.com.cn/owch/data/pcf_ims/20261102/etfd_588080_20261102.xml)

候选窗沿用 2020-11 至 2026-10。两周期留空，完整登记预演未启动。开发基准 `7678d0a59`；本机索引 `.tmp/strat01-star50-history-20261128/review.json`（SHA-256 `cd06cc6feac0f898d6fbc124e52e086d6625442ab9d30965b9ec1a706d155432`）关联原始响应、逐份文件摘要、份额及披露日。DATA-02 窗口使用、生产 provider 调用与生产写入均为 0。

### 科创50华泰柏瑞 588090 月末总份额（2026-11-28）

588090 在 72 个月中新增可登记的管理人总份额记录为 0。官网直连重试后，从网页档案取回 40 个产品页快照，正文逐一匹配存档摘要。另有 16 个申赎清单目录快照已在检索时排除。按北京时间从月末最后交易日收盘至当月登记截止筛选，8 个快照落在 7 个月的窗口内，页面均未列出总份额。对管理人产品目录补查的 30 个 Common Crawl 索引中，28 个已取得结果，非清单命中均与已核快照重复。另 2 个（CC-MAIN-2020-50、CC-MAIN-2021-10）多次重试后仍未取得结果。管理人的份额变动接口支持合并口径，公开字段给出统计截止日和份额，未列首次披露时间或历史版本。[华泰柏瑞产品页历史快照](https://web.archive.org/web/20260402000521id_/http://www.huatai-pb.com/products/zhishu/588090/index.html) · [管理人 ETF 数据服务说明](https://esa.huatai-pb.com/skillReg/app-cli-front/htbr-etf-skill-guide.html)

2026 年 3 至 10 月另有 19 篇截止前公开报道，逐条核对了基金代码、月末最后交易日、刊发时间及数值精度。各月最细均报至 0.01 亿份，与交易所历史值按同一精度舍入后相符。10 月 30 日的总份额在 11 月 2 日报为 28.56 亿份，早于 11 月 6 日 18:00 的截止时间；交易所后查值为 2,856,072,800 份。8 个月均登记为舍入旁证，四只 ETF 已有的百份精度截止前公开副本仍为 8/288 个产品月。[10 月月末同期报道](https://finance.sina.com.cn/money/fund/aiassistant/etfshzj/2026-11-02/doc-inixicih3046029.shtml) · [上交所 ETF 份额](https://www.sse.com.cn/market/funddata/volumn/etfvolumn/)

本次沿用已核季报及申赎清单结论。融资 2020-11 至 2025-05 的 55 个月保留缺口。候选窗为 2020-11 至 2026-10，两周期留空，完整登记预演未启动。DATA-02 窗口使用、生产 provider 调用及生产写入均为 0。开发基准 `8cef59bbe`，逐月原件索引 `.tmp/strat01-star50-htshares-20261128/review.json`（SHA-256 `74659f74a303f7054a5d79bfad2c09db0f6f2a637e0babe67cc83276bfd7a4c5`）。

### 科创50 ETF 截止前精确份额补证（2026-11-29）

华夏科创50 ETF（588000）在 2026-03-31 的总份额为 **5,178,866.82 万份（51,788,668,200 份）**。GH Archive 记录该版公开数据库于北京时间 4 月 7 日 10:24:26 推送，早于 4 月 8 日 18:00 的登记截止。以事件指向的提交 `a5fa95be6` 定位并校验数据库文件，逐日核对其中该产品 25 个交易日的记录，均与上交所结果按百份精度一致。四只 ETF 的截止前精确公开副本由 8 增至 **9/288 个产品月**；本轮新增的交易所或管理人当期原件为 0。[固定版本数据库](https://github.com/saitoChen/ETF_Database/blob/a5fa95be6cfe750a753780a9ad0dfa875d137d79/etf_data.db) · [公开推送事件小时档](https://data.gharchive.org/2026-04-07-2.json.gz) · [上交所产品页](https://www.sse.com.cn/assortment/fund/list/etfinfo/basic/index.shtml?FUNDID=588000)

华泰柏瑞剩余的 `CC-MAIN-2020-50`、`CC-MAIN-2021-10` 分别返回 1、2 个历史快照，均为 588090 的申赎清单目录。至此该产品目录的 30 个目标索引全部取得结果。另逐份校验了截止窗口内 33 个官网网页快照（上交所 12、华夏 16、易方达 5），没有找到四只目标基金对应月末的精确总份额。对上交所份额接口另取回 4 份带抓取时刻的原始分页响应，其中两份保留了 2026-04-30 清算后数据，每份首屏 25 只基金均未包含这四只。交易所基金网站的四份“历史规模”下载表列示金额（亿元），未用于换算份额。[上交所 ETF 份额](https://www.sse.com.cn/market/funddata/volumn/etfvolumn/) · [交易所基金网站](https://etf.sse.com.cn/fundlist/funddetail/index.shtml)

588090 在 2026-03 至 2026-10 的报道继续只作舍入旁证。候选窗沿用 2020-11 至 2026-10，早期 55 个月融资保留缺口，两周期留空，完整登记预演未启动。DATA-02 窗口使用、生产 provider 调用及生产写入均为 0。开发基准 `4cbe75fe9`，核验索引 `.tmp/strat01-star50-exchange-20261129/review.json`（SHA-256 `830af868645cbefb5f48ea3b4379e65d74066fc3f48fbb8e7639df07abfe8600`）。

### 华夏 588000 同源历史副本核对（2026-11-29）

核对 `saitoChen/ETF_Database` 的 main、stock 两个公开分支，共 10 个不同提交。按文件内容去重后，两处 SQLite 路径合计只有 2 个数据库版本。沿用已核的 3 月版本，只查另一版的日期和代码。4 月 12 日公开推送的版本里，华夏 588000 有 29 个交易日（3 月 2 日至 4 月 10 日），比前版多 4 月 7、8、9、10 日，唯一命中的月末仍是已登记的 3 月 31 日。该来源没有 588050、588080、588090 的份额行。公开 Actions 运行和产物均为 0。[第二版固定文件](https://github.com/saitoChen/ETF_Database/blob/cfc07886ab9824b876a2e982ee10df54e52c1d44/etf_data.db) · [推送时间档](https://data.gharchive.org/2026-04-12-2.json.gz)

本轮新增 0 个产品月，截止前精确公开副本仍为 9/288。既有 9 条按代码和月份排除，未重查份额。候选窗沿用 2020-11 至 2026-10，早期 55 个月融资缺口及两周期留空状态照旧，DATA-02 窗口使用为 0。核验索引 `.tmp/strat01-star50-saito-20261129/review.json`（SHA-256 `6282cd8b5d066a09cc994091a735357d53b1791c30c0a8d2719264254a30567f`）。

### 科创50四只 ETF 的月末精确公开副本（2026-11-29）

从两个其他公开仓库补入 16 个产品月，已有 9 条在取值前按代码和月份排除。5 月取逐证券 SQLite 历史表，6 至 10 月取按交易日保存的上交所原始记录副本。逐份校验推送时刻、固定提交下的文件摘要、交易日期和基金代码，再按万份精确对照上交所当日原始响应。下表时间均为北京时间，份额单位为万份。公开时间取可复核的推送时刻，首次披露时间另计。

| 月末交易日 | 华夏 588000 | 工银 588050 | 易方达 588080 | 华泰柏瑞 588090 | 该版本公开时间 | 登记截止 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| 2026-05-29 | 3,387,866.82 | 456,324.13 | 2,015,862.81 | 192,607.28 | [06-03 18:14:31](https://github.com/Bedivere39/dont-hurt-me-GJD/blob/b92e72e8609aca3f0072c1bfcf4b283486bc3c5a/data/etf_data.db) | 06-05 18:00 |
| 2026-06-30 | 2,983,166.82 | 433,124.13 | 1,876,662.81 | 195,007.28 | [07-07 03:57:27](https://github.com/arkita233/etf-dashboard/blob/bd5d49d3355206b449e8e3c3df45ab8512d3684a/public/data/raw/daily/2026-06-30.json) | 07-07 18:00 |
| 2026-07-31 | 5,143,466.82 | 已核 | 已核 | 295,507.28 | [08-07 07:58:19](https://github.com/arkita233/etf-dashboard/blob/ea5bcc5cf6342fa92eb682af7617d6a2b01e85fb/public/data/raw/daily/2026-07-31.json) | 08-07 18:00 |
| 2026-08-31 | 5,054,066.82 | 已核 | 已核 | 298,807.28 | [09-05 04:21:05](https://github.com/arkita233/etf-dashboard/blob/33d9c29ad701db9a9f26883524403d109a712415/public/data/raw/daily/2026-08-31.json) | 09-07 18:00 |
| 2026-09-30 | 5,823,866.82 | 已核 | 已核 | 324,907.28 | [10-14 06:20:45](https://github.com/arkita233/etf-dashboard/blob/95902498061bcbc2206d8af4547ac3652afca68e/public/data/raw/daily/2026-09-30.json) | 10-14 18:00 |
| 2026-10-30 | 9,006,866.82 | 已核 | 已核 | 285,607.28 | [11-06 07:18:51](https://github.com/arkita233/etf-dashboard/blob/8d4f2a7085bf3734321c2bf9c23326419a54d252/public/data/raw/daily/2026-10-30.json) | 11-06 18:00 |

四只 ETF 在 2026-05 至 2026-10 连续 6 个月齐全。连同华夏 2026-03，覆盖为 25/288，余 263 个产品月缺截止前精确公开副本。华泰柏瑞此前 8 个月的报道继续只作旁证。另查一份 2025 年的公开历史库，其 7 月初版本中两只目标基金的数据只到 6 月 26 日，无法覆盖 6 月末。

候选窗保持 2020-11 至 2026-10，早期 55 个月融资缺口保留，两周期留空。完整登记预演未启动，DATA-02 窗口占用、生产 provider 调用和生产写入均为 0。开发基准 `c3512f8e5`，逐条索引 `.tmp/strat01-star50-public-shares-20261129/review.json`（SHA-256 `f0edfdab005f853e9f9311d10f04c23e90d0c9e8ee6b357f2798ccabaf841523`）。

### 科创50 ETF 的 2026 年 3、4 月及更早月末份额（2026-11-29）

优先补齐 2026 年 3 月余下 3 只和 4 月全部 4 只，再向前补齐 6 个月的四只基金，共新增 31 个产品月。既有 25 条按代码和月份排除。下表份额单位为万份，日期与时间均为北京时间。公开时间取 GitHub 主分支推送记录，链接固定到该次推送的文件。每条均核对文件内交易日、代码、精确份额及上交所同日原表的 TOT_VOL。

| 月末交易日 | 华夏 588000 | 工银 588050 | 易方达 588080 | 华泰柏瑞 588090 | 版本公开时间 | 月度截止 |
| --- | ---: | ---: | ---: | ---: | --- | --- |
| 2026-03-31 | 此前已核 | 644,524.13 | 2,906,862.81 | 317,107.28 | [2026-04-01 17:00:17](https://github.com/jaceson/czsc/blob/9df79733113a41aa1d7f6e4d1118da61cb272f1f/data/etf/sh/2026-03-31.json) | 04-08 18:00 |
| 2026-04-30 | 4,192,766.82 | 594,724.13 | 2,457,162.81 | 281,407.28 | [2026-05-02 19:24:55](https://github.com/jaceson/czsc/blob/71bc3ff9424b004a470a97e1c0dfffd2332341a8/data/etf/sh/2026-04-30.json) | 05-12 18:00 |
| 2026-01-30 | 5,039,366.82 | 655,124.13 | 2,881,962.81 | 311,407.28 | [2026-02-03 16:32:53](https://github.com/jaceson/czsc/blob/6f0cf283581e86e6f571c813de4e2cb6a514482d/data/etf/sh/2026-01-30.json) | 02-06 18:00 |
| 2025-12-31 | 5,371,016.82 | 823,524.13 | 5,151,162.81 | 358,807.28 | [2026-01-07 10:37:34](https://github.com/jaceson/czsc/blob/5c1b71046e0c0264e1603834a4d3c1b33bbb4f0c/data/etf/sh/2025-12-31.json) | 01-09 18:00 |
| 2025-10-31 | 5,027,216.82 | 817,324.13 | 5,054,262.81 | 359,407.28 | [2025-11-02 14:04:39](https://github.com/jaceson/czsc/blob/987039ead09b4833da1ab40ddea718e96d452efe/data/etf/sh/2025-10-31.json) | 11-07 18:00 |
| 2025-09-30 | 4,817,516.82 | 801,724.13 | 4,999,362.81 | 365,107.28 | [2025-10-11 13:47:34](https://github.com/jaceson/czsc/blob/abbff96be5c7730373c2118a08ff4b9a6d2a3d29/data/etf/sh/2025-09-30.json) | 10-15 18:00 |
| 2025-04-30 | 7,266,416.82 | 1,105,524.13 | 5,902,362.81 | 417,907.28 | [2025-05-01 14:00:51](https://github.com/jaceson/czsc/blob/3a281e1224cead74bd151b517d27e518244ff68b/data/etf/sh/2025-04-30.json) | 05-12 18:00 |
| 2025-03-31 | 7,679,066.82 | 1,137,724.13 | 5,527,062.81 | 420,007.28 | [2025-04-01 21:19:58](https://github.com/jaceson/czsc/blob/a8e7f19b375bc49b82b6a915c4a68198f275c1b5/data/etf/sh/2025-03-31.json) | 04-08 18:00 |

本次最早确证到 2025 年 3 月。同一仓库中，2025 年 2 月和 2026 年 2 月的文件均在截止后补入。2025 年 5 月的月末文件仅含 25 行，未覆盖目标基金。6 月缺月末记录，7、8、11 月文件正文的交易日均比文件名早一个交易日。截止前版本的相邻文件也未补出这七个月。检索命中的 2024 年 12 月文件所在仓库于 2025 年 2 月才建立。集思录在 2021 年 7 月截止前的快照中，四只基金行的日期均为 8 月 4 日。

ETF 已覆盖 56/288 个产品月，四只齐全 14/72 个月，2026 年 3 至 10 月连续齐全。余下 232 个产品月缺截止前可核实的精确总份额。候选窗为 2020-11 至 2026-10，早期 55 个月融资仍留缺，两周期留空，完整登记预演未启动。DATA-02 窗口占用、生产 provider 调用及生产写入均为 0。核验索引 `.tmp/strat01-star50-early-shares-20261129/review.json`（SHA-256 `3c907c5aba9a737b401391af6aa1703eb77156473c553538543d4e66a3c94bbb`）。

### 科创50 ETF 换源复核 2026 年 2 月及 2025 年缺口（2026-11-30）

优先核对 2026 年 2 月四只，再查 2025 年 1、2、5、6、7、8、11 月四只，共 32 个产品月。核对这些缺口的上交所原表和值，沿用此前 56 条证据。

- 2026 年 2 月的月末交易日为 2 月 27 日，截止为 3 月 6 日 18:00。3 月 2 日的报道分别给出 490.89、65.21、283.49 和 31.59 亿份，精度为百万份。交易所原表能核实百份精度，换源后仍缺该精确值的截止前公开版本。另查当时已有公开推送的 InfiniteLoop-luna/etf，截止前各分支的版本只见数据源程序，没有份额快照。[华夏报道](https://finance.sina.com.cn/money/fund/aiassistant/etffebh/2026-03-02/doc-inhpqeer4678607.shtml) · [工银报道](https://finance.sina.com.cn/money/fund/aiassistant/etffebh/2026-03-02/doc-inhpqeet1455832.shtml) · [易方达报道](https://finance.sina.com.cn/money/fund/aiassistant/etffebh/2026-03-02/doc-inhpqeet1455830.shtml) · [华泰柏瑞报道](https://m.sohu.com/a/991472647_122014422)
- 2025 年 5 月，yucl80/etf-data-scrape 的 5 月 30 日记录与上交所相符。华夏为 7,733,516.82 万份，易方达为 6,031,362.81 万份。文件内抓取时间为 5 月 31 日，但最早含两条记录的公开推送是 6 月 18 日 16:18:54，晚于 6 月 9 日 18:00 截止。该仓库 7 月初公开版的两只基金均只更新到 6 月 26 日，对应 6 月月末也缺有效记录。时间为北京时间。[华夏固定版本](https://github.com/yucl80/etf-data-scrape/blob/77b37a771c4c0bad7c732d14ab908abe12d546fc/data/588000_data.json) · [易方达固定版本](https://github.com/yucl80/etf-data-scrape/blob/77b37a771c4c0bad7c732d14ab908abe12d546fc/data/588080_data.json) · [推送记录](https://api.github.com/repos/yucl80/etf-data-scrape/activity)
- 其余目标月的精确值检索和公开仓库排查未找到合格副本。Wayback 重试后核对了 9 份网页正文，均缺目标基金的精确总份额行。Common Crawl 的 36 次索引请求有 32 次未完成，原因含 TLS 握手失败和超时。

新增 0 个产品月，覆盖 56/288，缺 232 个，四只齐全 14/72 个月。候选窗 2020-11 至 2026-10，早期融资 55 个月留缺，两周期留空。完整登记预演未启动。DATA-02 窗口占用、生产 provider 调用和生产写入均为 0。核验索引 `.tmp/strat01-star50-missing-shares-20261130/review.json`（SHA-256 `0db24792e5fedabdb65587aed25a2c02d0e3a7fcbda2bdcea28ac258bf07dc99`）。

### 科创50 ETF 的 Common Crawl 索引重试与 QMT 口径（2026-11-30）

上轮未完成的 32 个「索引与 URL」组合全部复核。在线 CDX API 完成 12 个，另 20 个仍遇到连接失败。直接读取官方 CDXJ 压缩索引分片后，32 个均完成，在线成功的 12 个与分片结果一致。连同上轮 4 个已完成组合，原范围 36 个全部有结果。另对四个与截止窗相交的索引补查基金首页、市场数据页、四只基金的两个详情入口和原有页面，共 48 个组合。[官方 CDXJ 索引说明](https://commoncrawl.org/cdxj-index)

全部结果共 7 份不同抓取。唯一落在目标收盘至截止区间内的是上交所基金网站首页，抓于 2026 年 3 月 5 日 18:25:40（北京时间），验证了 WARC 记录的 URL、时间、正文摘要，正文没有四只基金 2 月 27 日的精确总份额。2025 年 2、5、6、8 月的月末收盘至截止之间没有 Common Crawl 批次覆盖。2025 年 1、7、11 月有批次覆盖，目标 URL 未返回区间内的份额记录。[官方批次起止时间](https://index.commoncrawl.org/collinfo.json)

QMT 提供 ETF 历史行情与申赎清单。迅投研专属的 `etfstatistics` 支持回看申购赎回的笔数、数量和金额。合约基础信息的 `TotalVolume` 字段没有历史日期参数。公开文档里尚未查到同时给出 ETF 历史日终精确总份额和原始公开时间的接口。本机项目 Python 环境未装 `xtquant`，本轮依据官方文档核对字段，未做券商数据权限或样本实测。[迅投场内基金字段](https://knowledge.thinktrader.net/docs/dictionary/floorfunds.html) · [XtData 合约基础信息](https://dict.thinktrader.net/nativeApi/xtdata.html)

本轮新增 0 条，ETF 覆盖 56/288。融资 55 个月留缺，候选窗 2020-11 至 2026-10，两周期留空，DATA-02 窗口占用为 0。核验索引 `.tmp/strat01-star50-cc-qmt-20261130/review.json`（SHA-256 `bad1e9d4b8b683ca3bae22717c7603dc4a459770d6a5b198bc1442ffca9f945d`）。

### R2 科创50 ETF 份额敏感性与 Owner 收口（2026-11-30）

Owner 在本次对话批准用现有公开历史值做一次探索性对照，并在记录结果后结束本轮追档和研究。批准范围为此项探索及收口。策略正式登记及资格门依原业务定义执行。

使用上交所 2026-11-28 回查的四只 ETF（588000、588050、588080、588090）在候选窗的 288 个产品月值，并逐份与原始响应核对。样本为 2020-11 至 2026-10，首月有存量、缺上月总份额，两模型共同使用之后 71 个月。响应量是同期科创50收盘收益减沪深300收盘收益。两模型共用沪深300同期收益、日度收益算出的月度已实现波动、日均成交额环比对数变化及自然月份固定效应。加入 ETF 的模型多一个变量，即四只月末份额合计的环比对数变化。模型解释量的正负作为本次方向对照。中证指数原始行情用东方财富日线复核了 1,470 个交易日，剔除两只指数各 7 个与下一交易日重复的非交易日行。[上交所 ETF 份额](https://www.sse.com.cn/market/funddata/volumn/etfvolumn/) · [中证指数](https://www.csindex.com.cn/) · [R2 业务定义](../business/strategy-research/strat-01/r2-market-structure.md)

| 同一组月份的对照 | 去掉 ETF | 纳入 ETF | 变化 |
| --- | ---: | ---: | ---: |
| 71 个月样本内 R² | 0.2520 | 0.5896 | +0.3376 |
| 样本内方向对上实际 | 52/71 | 55/71 | 17 个月翻转，10 个变对、7 个变错 |
| 35 个月逐月重估 RMSE（百分点） | 10.47 | 7.54 | -2.93 |
| 逐月方向对上实际 | 17/35 | 24/35 | 9 个月翻转，8 个变对、1 个变错 |

逐月重估自 2023-12 起，每月只用之前至少 36 个月估计系数，再用当月变量作同期对照。纳入份额后，逐月模型值平均绝对改动 3.33 个百分点。按四只份额变化等权复核，样本内 ΔR² 为 +0.2491，逐月 RMSE 为 8.46 个百分点。剔除份额环比绝对变化最大的 2026-07，样本内 ΔR² 为 +0.3031。加总和等权两种口径下，纳入份额均降低了逐月误差。效果大小见上表及等权结果，结论限于本次探索样本。 控制市场因素后，份额增长与科创50相对收益呈同期负相关，份额对数环比每增加 1 个百分点，拟合相对收益变化 -0.51 个百分点。该关联仅适用于同期解释。

两周期留空。融资 55 个月留缺，未在对照中使用。现取版本仅作研究输入，截止前公开证据仍为 56/288。生产写入、生产 provider 调用、DATA-02 窗口占用均为 0。开发基准 `1f23f66f2`，逐月模型输出和输入摘要在 `.tmp/strat01-star50-exploration-20261130/result.json`（SHA-256 `6abe309a25e8c6744c1cb7f3a13ea311a7ca0dc21b22e8c1695b6df50ea24c23`）。

### STRAT-01 R1、R3–R8 登记输入核对（2026-11-30）

复用既有 Owner 批准回执，对当前开发候选的其他七项重验业务原件、身份附件和 definition/policy/scope/calendar/qualification 版本。候选 `afd521e37`。R2 沿用已收口的探索与档案。生产数字引用 11 月 28 日的既有只读盘点（部署 `27d25afaf`），本轮没有发起生产查询。

| 能力 | 本轮核实与正式预演的首个缺口 |
| --- | --- |
| R1 | 留存同庆楼、全聚德、益丰药房各 13 份原始定期报告，覆盖 12 季候选窗和一个前置季度。同庆楼 2025 Q3 归母净利润 −4,180.10 万元，全聚德 2024 和 2025 Q4 分别为 −3,632.07 和 −1,842.23 万元，均触及连续盈利门。广州酒家 2025 年食品制造占披露的主营收入 70.36%，单一餐饮门店模板覆盖不足；西安饮食 2025 年归母亏损 1.46 亿元。益丰药房可留作门店型候选，九份季度经营公告中没有找到同店销售、客单价或订单量字段，仍需获批行业模板及连续季度 KPI 来源。[同庆楼年报](https://static.cninfo.com.cn/finalpage/2026-04-23/1225157652.PDF) · [全聚德年报](https://static.cninfo.com.cn/finalpage/2026-04-21/1225131927.PDF) · [广州酒家年报](https://static.cninfo.com.cn/finalpage/2026-03-27/1225038504.PDF) · [西安饮食摘要](https://static.cninfo.com.cn/finalpage/2026-04-24/1225163782.PDF) · [益丰药房披露](https://www.cninfo.com.cn/new/fulltextSearch?keyWord=603939) |
| R3 | 外汇局美元中间价原件核实 2017-01-03 至 2025-12-31 共 2,187 个唯一工作日，原单位为 100 美元折人民币。保留统计局 PMI、CPI 和中国货币网 LPR 等来源锚点。汇率文件是 2026-01-06 发布的汇总，正式预演仍缺目标与代理资产的时点版本链、成本及流动性、正式成员和日历。[外汇局历史文件](https://www.safe.gov.cn/safe/2020/1218/17833.html) · [统计局 PMI](https://www.stats.gov.cn/zwfwck/sjfb/202610/t20261031_1965718.html) · [统计局 CPI](https://www.stats.gov.cn/sj/zxfb/202611/t20261109_1965795.html) |
| R4 | 待绑定 Portfolio 的正式范围、风险和限制版本。公共监控政策及日历登记入口缺权威来源接线。活跃 R3 Promotion 属于后续能力运行门槛。 |
| R5 | 核实中债国债和 AAA 中短期票据两条曲线在 2026-11-27 的同日记录。中债在 17:30 发布，中国货币网收盘曲线在 17:15 发布，两者都晚于已批准的 17:00 形成截止。中国货币网有盘中曲线，待核是否能提供可复查的历史时点版本，仍需同一时点的券级主档、结算现金流和成本流动性。[中债历史曲线](https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/historyQuery?endDate=2026-11-27&gjqx=0&locale=cn_ZH&qxId=ycqx&startDate=2026-11-14) · [中债发布时刻](https://yield.chinabond.com.cn/cbweb-pbc-web/pbc/more?locale=cn_zh) · [中国货币网收盘发布规则](https://www.chinamoney.com.cn/chinese/bkcurvclosedy/) · [盘中曲线](https://www.chinamoney.com.cn/chinese/bkcurvrty/) |
| R6 | 可沿用宏观来源清单，待绑定人工 Policy 档位、标签与范围来源。后续运行仍需至少 120 个完整月且具备时点证据的基准历史和三项基准不足的实证。 |
| R7 | 复用风险模块已批准的 2015 股灾、2018 贸易战和 2020 疫情情景修订及哈希。登记仍缺 R7 专属选用、客观兑现规则和独立结果来源。旧盘点的 Forecast 与 Realization Receipt 均为零，后续校准仍缺样本。 |
| R8 | 待绑定正式组合范围、形成截止及权威政策来源。R3/R4/R5 的有效 Promotion、真实券商反馈与对账属于后续运行门槛。 |

隔离轻量入口契约 34 项通过。另有 2 项 R4 写前拦截与测试写入回读在独立 SQLite 跳过迁移的测试库中通过。 该验证只覆盖现有程序契约。七项中本轮形成完整真实登记预演为 0，正式登记写入为 0。DATA-02 窗口使用为 0。原件索引 `.tmp/strat01-seven-preflight-20261130/review.json`（SHA-256 `e05d75d19146d254a042aae55c2eaae9c505574d915ec43237c852d3ee6ebd75`）。

### STRAT-01 批准材料预检（2026-12-13）

从开发仓库运行 `python scripts/preflight_strat_01_approved_inputs.py`。脚本以 `APPROVE-STRAT-20260915-01` 的已知摘要为锚，逐份对照工作树、Git 和校验文件，核对授权附件及 R1–R8 的定义、政策、日历、范围、样本窗口和资格字段。Windows 换行可规范化为 LF，原始字节摘要另列。输入被替换、缺失或身份重复时拒绝。退出码 0 表示完成材料核验，登记条件见输出的逐项缺口和 `registration_ready`。

本次八份均匹配且处于原批准时窗。回执未包含签署文件摘要，未将文件散列当作数字签名。旧回执中的第二阶段 `DEFER` 是历史记录，后续两阶段授权沿用 [Owner F1 决议](../reviews/owner-scope-freeze-2026-10-18/decision-f-strategy-registration.md)。本次未重开 R2 研究。八项仍缺具体成员快照摘要与规范化业务摘要。登记前还须对同一候选核实真实账户及授权范围、台账最新有效版本和重叠情况，完成规范化试跑。历史库存仅作回放，未登记、未启动 STRAT-02。

**验收索引。** `dev/next-development` 基线 `d6d64caee`，三组代码、测试与模块地图合批候选 `95ed19a091e6`（上述文件的 git ls-files -s 输出 SHA-256 前 12 位），333 项回归通过。本机索引 `.tmp/parallel-strat-evid-cal-20261213/acceptance.json`，核验结果见 `logs/approved2.log`。回滚时撤回本事项代码并按保留的变更重新生成受影响投影，无生产或迁移操作。

### STRAT-01 R2 登记预演的时点与成员校验（2026-12-13）

`R2RehearsalRelease.from_candidate` 校验同一次未发布的研究候选。分组沿用 `asset_group:<code>`，成员使用 Data Center 的 `member:<group>|r<revision>|<asset>` 业务键。要求同组、同来源、同一业务修订，成员与观察对象逐项一致。分组和成员的可得、抓取时刻必须齐全，各项已提供的时钟均不得晚于选择截止。按现有 P2 规则把来源与时点纳入候选和两份投影摘要，拒绝不能绑定这些字段的旧摘要。登记预演还要核对政策与候选的选择时刻。

运行 `python scripts/preflight_strat_01_approved_inputs.py`。本次 8 份批准材料一致，R2 的 `group_membership_rehearsal` 为 `blocked_missing_trusted_snapshot`，仍缺正式选组、成员快照与规范化政策正文及摘要。组内一致性不能证明范围已获批准。未查询当前生产授权账本，未登记或启动 STRAT-02。

**验收索引。** 开发基线 `f27d21bda`，在 DATA-02 交接提交 `0b89ea44f` 上整合。三组代码、测试和生成投影的合批候选 `a79d2ce4ecbd`（`git ls-files -s` 输出 SHA-256 前 12 位）。485 项合批回归通过，另有 7 项完整迁移后的 SQLite 组件测试通过，包括写入回滚。原件见 `logs/suiteapproved.log` 与 `suiter-r2.xml`。本机验收索引 `.tmp/parallel2-20261213/acceptance.json`。回滚时撤回本事项提交并重新生成受影响的投影。

### 2026-12-14 STRAT-01 R2 候选成员唯一性与读回

R2 登记预演要求每个成员 ID 与每个底层事实的表名、主键组合各自唯一。成员和观察值即使业务键不同，也不能复用同一条 PIT 记录。验证摘要后按业务键排序重读全部成员，再核对候选主记录。空缺、追加成员、状态变化、已有替代或恢复时间均阻断。两次读取一致只证明本次预演观察到的快照，未授予后续写入权限。正式成员范围、规范政策、真实账户与当前授权仍待绑定。

基线 `3ab6a28ea`，本事项源码与测试的 `git ls-files -s` 输出 SHA-256 前 16 位为 `b670b540e7857f53`。本机 `.tmp/lanes-1214/merge/.tmp/qa/` 的 `before.xml`、`driftbefore.xml`、`driftfinal.xml` 记录六个新增反例及复验。批准材料预检 `preflight.log` 核对八项定义，`registration_ready=false`，业务写入 0。

### 2026-12-14 STRAT-01 当前候选台账复核

生产 release `20261213040612` / `b3b942eee5224840f5e10ae6cafc17448d02b240` 的只读 PostgreSQL 快照中，Research R1–R8 的 65 张表为 0 行，Portfolio R4/R5/R8 的 7 张表为 0 行。较宽的 Account authority/assignment 与 owner/policy/operator selector 分别有 307 行和 56 行；既有严格记录器据此返回 `nonzero_unverified`，并保持 `production_claim=false`、`production_ready=false`、`runtime_enablement=not_authorized`。宽范围行数不构成 R1–R8 正式登记。

在独立的本机 `abcaa83fc250116771e2bb533130be7bbe8d8e67` 上，批准材料预检核对八项定义文件及策略/资格摘要均匹配既有批准包，但 `current_owner_ledger.checked=false`、`registration_ready=false`。八项均缺 scope universe member hash 与 canonical dry-run content hash；R2 还缺可信 PIT 成员快照、选组来源及 selection-as-of。此次无生产登记、Promotion 或业务写入，STRAT-01 继续 `awaiting_production`。

**验收索引。** 原始生产库存 `.tmp/joint-acceptance-20261214/production-ledger-inventory-attempt-02.json`（SHA-256 `38e0d4cf1bd240ccd95d9c095d0c0f92b6ee45dc8adda91ca5235a6ce8103bbb`）；严格 v2 输入 `.tmp/joint-acceptance-20261214/strat01-production-inventory-input-attempt-02.json`（SHA-256 `2cfa9d1d3575ef62ac9d45abfc6629590d7ab3a5dfbb9549d73da3434c62a4cc`）；现有记录器输出 `nonzero_unverified`，报告 SHA-256 `dbd8c24eae4aa49229dd124212cf8584eeb3d648adcc03b98e2651c5319e8776`，位于 `.tmp/joint-acceptance-20261214/recorded/strat-01-owner-ledger-inventory/db/dbd8c24eae4aa49229dd124212cf8584eeb3d648adcc03b98e2651c5319e8776.json`。批准材料预检原件 `.tmp/joint-acceptance-20261214/strat01-approved-inputs-preflight.log`（SHA-256 `f386b9dfc6baf6cd243ebc968fce08b5cda8f9e434de7290a84ec2d365d7b01b`）。

#### 切换后复核

2026-12-14 19:03:02（北京时间）对 `edc21898fa23fbe1047aebaf4113966961b079e4` 重新只读取数。Research R1–R8 的 65 张表和 Portfolio R4/R5/R8 的 7 张表仍均为空，见 `.tmp/audit-fast-1214/new-inventory-110347995756.json`。另在开发版 `c660b197c` 复核 F1，八项定义、策略和资格引用均匹配，尚无可登记的冻结成员摘要和规范试运行摘要。R2 仍缺可信的时点成员与选择依据。未写入登记或启用策略。离线原件 `.tmp/strat-fast-1214/approved-inputs-preflight.json` 的 SHA-256 前 16 位为 `0a66a251843e0799`。

### 2026-12-16 STRAT-01 登记前复核和 R2 预演修复

**生产盘点。** 北京时间 22:17:21，发布 `20261214162136`、源码 `7c8f46bae7cace7337b8d21c99b8df957773fd1e`。前后核对只读发布清单、挂载摘要、运行容器和镜像修订。按该提交复核八项批准件，均匹配。一次只读可重复读事务中，Research 65 张与 Portfolio 7 张目标表均为空。核对 34 张来源表，5 个通用资产池和 3 张授权表未直接命中八项范围 ID。按主体、账户、归属、政策、有效时间和撤销条件关联到 1 条 evidence_read 链，不能据此认定具备登记权限，间接授权仍待核实。严格盘点返回 `nonzero_unverified`。原批准件不变，正式登记 0/8，STRAT-01 保持 `awaiting_production`。

**候选范围。** 根据本次委托确定[八项选用输入](../business/strategy-research/strat-01-selection-2026-12-16.json)。此文件供生成登记草案，未经运行时授权，不作正式台账或生产配置。R1 先核验益丰药房的直营门店和 12 季经营指标。R3/R4/R8 分别核验四只代理的可交易性、成本、风险和正式 Portfolio 约束，未代入个人持仓。R5 从同一久期组的记账式国债开始，仍缺 17:00 前券级事实与结算现金流。R6 沿用人工政策档位，未启动高级模型。

- R2 科创50取 2020-11 至 2023-10、2023-11 至 2026-10 两个固定观察段，目标选择时间为 2027-01-29 18:00（上海）。按每月至少 45/50 个成员，档案中沪股通持股分别覆盖 3、8 个月，发行人回购均为 0 个月。融资原表的匹配不能证明当时可用。两段合并的样本窗曾用于探索，仍需真实市场周期依据、PIT 组修订、同一发布的分类和日历、四类主体逐月观测引用。不能追认历史预注册或移动边界挑选结果。
- R7 选用 2015 年 A 股历史窗口的已批单项修订作类比。按域契约复算范围和未签署政策定义，摘要分别为 `5bca32d9b3771c4a`、`85ebcc22eee3350f`（前 16 位）。本次仅对拟议样本窗做定义核对。该修订预测和兑现回执均为 0，未找到已登记的独立兑现来源。未来 90 日回撤事件需另立修订，禁止改写历史情景或补造预测。仍缺 scenario_governance 对精确范围与政策的授权。

**R2 修复。** 原预演将两份投影的记录时间设成选择时点，与登记须早于选择相冲突。现用未发布候选主记录的创建时间确定两份投影的保守可知时间，保留独立的选择截止。成员的观察和已提供的可得、抓取、源发布时间均不得晚于候选记录时间。新增测试从候选双读走到政策与回执核对。未接通生产写入口。后续须由权威来源提供精确正文和授权，按同候选检查冲突、幂等和回读后再登记。回滚可撤回本次预演修改，不涉及数据迁移。

**核验。** 开发基线 `2d7016525`，整合前进至 `4be0b48dd`，之间仅 DATA-02 验收及注册文件有变。72 项隔离测试通过，含 7 项按模型建表的内存 SQLite 组件测试。未验证完整迁移、线上写入或发布资格。格式、架构增量和两项 mypy 门禁通过。原件在 `.tmp/strat01-f1-20261216-221236/`，见 `runtime3.json`、`approved-release.json`、`saved.log`、`validate2.log`、`tests2.xml`、`gates.log` 和 `SHA256SUMS.txt`。本地只读盘点报告 SHA-256 为 `327369c013978cbb091e89ee51cf8d3f289597c34b7faf5c2ac0155c9cefd1af`。未执行生产写入或启动 STRAT-02。

### 2026-12-16 STRAT-01 授权、R2 金额与 R7 独立来源复核

**登记条件。** 北京时间 22:36:10 对发布 `20261214162136`（`7c8f46bae7cace7337b8d21c99b8df957773fd1e`）核对宿主、容器与镜像身份，在同一只读事务复查。八项批准件匹配。按主体、归属、账户、政策、有效期和撤销条件关联，`evidence_read` 有 1 条有效链，其他权限 0 条。该链的政策授权摘要未直接匹配业务定义引用的 Owner 附件摘要。Account V1–V3 固定为证据读取，延长有效期不能扩大用途。Risk Center 情景治理审计表为空，目标 R7 修订关联提案为 0，未取得精确范围与样本政策授权。未找到 R2 对应分组、序列、观测和月历记录。Research 65 张及 Portfolio 7 张目标表仍为空。按 F1 继续保留 `awaiting_production`。没有生产写入，未启动 STRAT-02。

**R2。** [候选输入](../business/strategy-research/strat-01-selection-2026-12-16.json) 的回购 `flow` 依批准定义 §3 改为新序列 `STAR50_ISSUER_BUYBACK_CNY`，以人民币实际支付金额计，排除交易费用。保持原两段观察窗与每月 50 个成员。逐项复核 415 个有股数的方案记录，322 个可对应金额（直接披露、首购当月、明确未实施或同一决议相邻月末差额），涉及 46 家，含有证据的零值 188 个。余下 93 个留空。单个方案不能代表发行人全部回购。两段的金额记录分别为 110、212 个，单月最高 14、18 家，均未达到 45 家。沪股通逐项回连原行 1,110 个，达到覆盖线的月份仍为 3、8 个。以上仅作历史来源检查，不能证明 PIT、真实组修订或两个完整市场周期。

**R7。** 仅为另立修订的拟议事件核对独立行情来源。中证沪深300价格指数与东方财富未复权收盘在 2020-10-09 至 2026-10-30 的 1,470 个上交所融资交易日期逐日匹配。剔除 7 条非交易日起点重复值。72 个历史月末起点中 69 个有完整 90 日档案，最后 3 个超出档案范围。此检查未生成预测或兑现。仍需正式日历、真实可得时间及独立来源登记。2015 年历史修订和样本政策草案摘要未改。

**验收与恢复。** 开发基线 `ffa082b85`。20 项批准件及台账测试通过，3,600 个成员月逐项复核。原件与校验索引见 `.tmp/strat01-f1-followup-1216/RESULT.md`。正式登记仍需八项真实的规范化正文、范围摘要、权威来源及有效身份。R2、R7 和 Signal 兑现来源的公开登记入口当前均拒绝缺失权威提供方的写入。补齐后按同一线上候选核对当前版本、冲突和幂等回读。历史样本覆盖另作研究资格核查。回滚本次仅需撤回候选输入与本节，无数据迁移。

### 2026-12-16 STRAT-01 逐项登记授权、历史门槛及 R7 写前复核

[Owner 第 8 项补充](../reviews/owner-scope-freeze-2026-10-18/approval-log.md)允许按 F1 单项通过即登记。依据[发布阻塞计划 §3](release-blocker-closure-execution-plan-2026-08-29.md#L598)及注册表，STRAT-01 登记真实主体、定义、政策、范围、日历、样本窗和资格规则及各自的版本与摘要。STRAT-02 在 STRAT-01 与 DATA-02 退出后验收实际 PIT/OOS 样本、来源链、回执和对账。前两次盘点列出的历史覆盖缺口不能单独否决登记。Account 的 `evidence_read` 只说明证据读取权限，不能据此推断策略登记权限，也不应为登记扩大该权限。

| 能力 | STRAT-01 须绑定 | STRAT-02 才核对的实际历史 |
| --- | --- | --- |
| R2 | 客观选组、PIT 成员修订、同一发布的分类与月历、选择前定义的两个周期和阈值。当前 `R2ExpectedSeriesPeriodEntry` 要求每格非空观测引用及由其派生的清单摘要。四序列 × 72 期共 288 格，不能用空槽或预估摘要替代。 | 逐期真实观测、每格至少 90% 覆盖及周期证据。未达 45/50 不能直接当作登记接口的拒绝原因。 |
| R7 | 精确情景修订、政策与范围摘要、独立来源和兑现规则定义、Risk Center 对该范围及政策的有效授权。政策须最迟于激活时刻登记。 | 校准的 3 年历史、每修订 30 个预测、24 个已解析结果、80% 覆盖及类比与路径证据。登记样本政策不读取历史预测或兑现表。 |

北京时间 23:15:30，同一只读事务复核发布 `20261214162136`、源码 `7c8f46bae7cace7337b8d21c99b8df957773fd1e`。Research 65 张及 Portfolio 7 张目标表为空，R2 未找到匹配组、序列和月历，Risk Center 没有 R7 对应治理审计或提案。按该提交核验八份批准件。逐个检查公开构造器，R1 试验、R2 解释政策、R3 运行规范、R4/R5 政策与日历、R6 范围资格、R7 样本政策、R8 监控政策共 10 个相关入口固定拒绝写入。没有发现可独立执行的正式登记通道。未扩大账户权限，未写生产，正式登记 0/8，维持 `awaiting_production`。

开发基线 `1dcfe58cc`。R7 写入器现按最终服务器时点复读政策与授权，核对范围、内容和外部回执，拒绝时钟回退、时区缺失与授权过期。隔离回归 57 项通过，使用内存 SQLite 和模型建表，未验证完整迁移或线上并发。本次修改不接通授权签发或公开写入口。后续需接通真实的 Risk Center 授权查询和受信政策来源，验证同一事务的当前版本、冲突与幂等回读。回滚只涉及写前检查和对应测试。原件与精确选择条件见 `.tmp/strat01-authority-1216/RESULT.md`。

### 2026-12-17 STRAT-01 独立登记检查与 R7 签发链路

**生产检查。** 12 月 16 日 23:44:42（北京时间），只读可重复读事务前后均匹配发布 `20261214162136`、源码 `7c8f46bae7cace7337b8d21c99b8df957773fd1e`。八份批准定义与范围标识匹配。Research 65 张、Portfolio 7 张目标表均为空。宽口径权限记录无法证明本次授权。线上 10 个相关公开登记入口仍固定拒绝，R7 只找到已批准的 2015 年历史情景修订，未找到本政策的有效签发。生产登记 0/8，维持 `awaiting_production`。本次没有变更生产数据、角色或 DATA-02 候选。

**R7 开发交付。** 以 `1d4f1ffa5` 为开发基线，补齐[选用文件](../business/strategy-research/strat-01-selection-2026-12-16.json)中原批准件的政策 ID。对 `choices.R7` 规范化后固定 SHA-256 `394861d36ebf8079e886dd309d2a6694c1ec2e4eedd1b72d12247847523cd0e6`，仅用于核对待审内容。Risk Center 将提案和独立签发追加到情景审计，签名绑定主体、操作人、前序记录和修订。Research 按授权编号取回范围和政策，在同一数据库事务复核签名、当前修订、审批权限、时间和冲突，再写入回执和政策并回读。重复登记返回同一记录。仅限历史类比研究，禁止决策与执行，不启用预测、兑现或 STRAT-02。

经独立发布核验后使用 `python manage.py register_r7_sample_policy --username <本人用户名>`。仅通过受保护的交互终端输入个人口令。操作顺序如下。

1. 活跃提案人以 `--selection <选用文件路径>` 预览，核对修订、范围、参数和指纹后，沿用该参数并加 `--propose --confirm <指纹>`，取得提案 UUID。
2. 另一名在职且具备 `risk_center.add_scenariogovernanceauditmodel` 权限的 staff 以 `--review <提案UUID>` 核对提案人及完整内容。独立同意后以 `--approve <提案UUID> --confirm <指纹>` 签发，取得授权 UUID。
3. 签发人以 `--inspect <授权UUID>` 检查签发记录、范围与政策摘要，再以 `--register <授权UUID> --confirm <指纹>` 登记，保留回读摘要和记录时间。首次登记最迟为北京时间 2027-01-01 00:00。逾期须重新选定未来窗口并复核授权，不得倒填。

**其余项目。** R1 缺可封存的门店驱动数据与试验凭证。R2 缺正式组修订、月历及 288 格预先绑定的观测引用和 PIT 清单，CAL-04 的沪深 300 ETF 与本组不符。R3 缺正式目标、代理时点版本与获批运行规范。R4、R5 分别缺组合约束和券级范围对应的政策及日历。R6 缺人工政策、标签和范围资格。R8 缺形成时点的正式组合范围与监控政策。未将后续绩效、预测数量或兑现比例前移为登记条件。

**验证与回滚。** 隔离 PostgreSQL 使用相关应用迁移，73 项通过，含双请求同一回执、无权限、撤权、篡改和失败回滚。SQLite 72 项通过，仅跳过 PostgreSQL 行锁用例。测试限定应用集，未覆盖完整生产启动和交互登录。原件及失败重试见 `.tmp/strat01-wire-1216/RESULT.md`。开发版尚未发布，未取得真实独立签发。回滚可撤回本次入口与接线，保留已产生的不可变记录，无新增迁移。

### 2026-12-17 R7 发布前复核与独立审批准备

**分支与生产分开核对。** 已将 CAL-04 `9817e5661` 与 R7 `10d2195f7` 一起推送到 `dev/next-development`，核对远端为后者。北京时间 07:58:48，生产发布仍为 `20261214162136`，源码 `7c8f46bae7cace7337b8d21c99b8df957773fd1e`。只读事务前后的容器、镜像、源码和挂载清单匹配。2015 年历史修订版本与摘要匹配，R7 提案、签发、Research 回执和政策均为零。活跃用户总数为 5，满足审批权限筛选的 staff 总数为 1。汇总数不证明身份归属、独立性或签字意愿。没有切换线上候选、变更账号、写入生产或改变 DATA-02 观察。STRAT-01 仍为 `awaiting_production`。

**CI 纠偏。** `10d2195f7` 的模块依赖检查发现 Research 直接引用 Risk Center 超出双向预算。调整为 Risk Center 启动时向 `core.integration.r7_policy` 注册类型化接口，缺少接线时在口令提示前拒绝，原有预算保持不变。安全扫描把测试中的历史情景选择字段识别成密钥。已核实原值为公开情景名称，历史例外精确绑定原提交、文件、规则和第 136 行。当前测试按选用文件中的修订 UUID 检查恰好改动一行。

**验收范围。** 隔离 PostgreSQL 采用相关应用迁移、项目登录锁定后端和进程内缓存，74 项通过。SQLite 73 项通过，跳过 PostgreSQL 行锁用例。另以真实 Risk Center 启动钩子和隔离应用配置验证命令发现与审批服务绑定。未执行生产登录、签发、同候选正式发布或 S6。部署前应核对修复后同一候选门禁、备份和回滚路径，保持 DATA-02 环境不变。若仅有唯一审批员可参与，仍需另一位真实用户提案，不得同人自批。审批人按上一节核验并完成签发及授权查询。回滚仅撤回本次集成修复，未接通时保持登记关闭。原件、失败定位和待审输入见 `.tmp/strat01-deploy-1217/RESULT.md`。

### 2026-12-17 R7 单人项目的服务提案与真人复核

**适用边界。** 依本计划 2026-08-30 单人项目记录、决策 F1、12 月 16 日逐项执行委托，以及 Risk Center 允许服务提案而仅允许真人 staff 审批的职责划分，单人项目可由 Risk Center 生成固定材料的提案，唯一真人 Owner 负责独立复核。此前两名真人的操作说明适用于人工提案。这里的独立性是提案服务与真人签发的角色分离，不能据此声称有第二名自然人复核。未复用 DATA-02 单人特例，未赋予自动化审批权，未变更通用情景治理或人工自批限制。

**适用材料。** 仅适用于上一节固定指纹的 R7 历史类比政策。发布操作人从既有选用文件提取仅含 `choices.R7` 的 JSON，保留所有字段与类型。在通过发布核验的独立管理环境中，以 root 属主、0444 权限只读挂载到 `/run/agomtradepro/r7-selection.json`。文件不能是符号链接。服务的身份由 Risk Center 内部固定，单独使用服务提案签名域，禁止客户端指定账号、角色、范围或修改提案内容。不得从用户上传目录取件。

1. 受控管理任务运行 `python manage.py register_r7_sample_policy --prepare-review --confirm <待审内容指纹>`。仅生成一条标有 `service` 的提案，保留 UUID 和指纹。遇到已有人工提案或冲突即停止。重试原提案不产生新记录。
2. 真人使用本人已认证的 Risk Center 审批账号运行上一节的 `--review`，独立核对提案来源、完整参数与指纹。本人同意后方可执行 `--approve`。服务不能执行这一步。随后由同一签发人执行 `--inspect`、`--register` 并复核回执。无有效账号或不同意时保持待审。
3. 核验时点、当前修订、有效权限、前序签名、挂载和摘要均须匹配。撤下材料会阻断该服务提案的后续签发与登记。已完成的登记依原规则追加撤销或后继版本，不删除历史。回滚代码前保留签发和登记证据，旧代码无法核验服务提案。

**本轮复核。** 开发基线 `835864c56` 已包含 R7 上轮修复 `5de027e05`，两版均有远端架构、安全、一致性和快速测试通过记录。北京时间 09:21:06 生产只读事务仍匹配 `20261214162136 / 7c8f46bae`，情景修订与摘要一致，R7 提案、签发、登记回执与政策均为零。隔离 PostgreSQL 79 项通过，SQLite 78 项通过，跳过行锁用例。核对了单一活跃真人、错误口令、无权限、签名篡改、材料撤下、两种提案冲突和重复登记。未变更生产候选或 DATA-02，尚无真实签发，STRAT-01 维持 `awaiting_production`。开发门禁与后续隔离预检原件见 `.tmp/strat01-solo-1217/RESULT.md`。

### 2026-12-17｜R7 独立管理任务已发布，服务提案待真人签发

- 发布范围见 Owner 审批日志第 8 项 12 月 17 日补充。应用固定为 `e5660e31806a6851cda6085ed473172b762fc390`，[RC 49978380101](https://github.com/guiyinan/agomTradePro/actions/runs/49978380101) 同一提交重试后 27 项通过。其余五组检查通过，[Publication PostgreSQL 49978377644](https://github.com/guiyinan/agomTradePro/actions/runs/49978377644) 的制品摘要、12 份 XML、313 例和快照已核验。主机入口 `scripts/r7_management_task.py` 按 LF 文件摘要 `794083910ae278b0ccb4737f524f5680bdb04cf61ff5d32313e551ba34a57e50` 单独验收，未将其视为该应用提交的一部分。
- 独立管理镜像 `sha256:acf0fbf73152016ca58e2a88c9297750b8db7fb7133831959db16dcf87f31081` 逐项比对 5,651 个归档文件。五表备份在断网 PostgreSQL 中恢复，验证模拟真人的提案复核、签发、授权查验、幂等登记与回滚。主机入口撤下后拒绝执行，恢复后生产只读检查通过。命令容器禁网，只读挂载选用文件，独享认证缓存，通过临时套接字连接指定 PostgreSQL，未调用供应商。Web 仍是 `20261214162136 / 7c8f46bae`，无整站切换、生产迁移或 DATA-02 观察变更。
- 正式服务提案 `3fe18254-aa4f-4c42-91d0-15041630de4b` 重放返回同一编号，回读提案 1，签发、Research 授权回执及政策均为 0。固定指纹 `394861d36ebf8079e886dd309d2a6694c1ec2e4eedd1b72d12247847523cd0e6`，仅适用 2015 年历史类比。STRAT-01 仍为 `awaiting_production`。
- 由有权真人在 VPS 交互终端执行 `sudo /opt/agomtradepro-r7/r7 review <提案编号>`，核对来源、完整内容及指纹，同意后执行同入口的 `approve <提案编号>`。同一签发人以返回的 `authorization_id` 依次执行 `inspect` 和 `register`，核对登记回执。密码只在终端交互输入。应在北京时间 2027 年 1 月 1 日零时前完成。撤下使用 `sudo /opt/agomtradepro-r7/r7 withdraw`，保留备份、授权链与全部账本记录。生产回读及核验证据索引见 `.tmp/strat01-release-1217/RESULT.md`。

### 2026-12-17｜R7 限定提案的 Owner 委托执行

**适用条件。** 以审批日志第 8 项同日“仅 R7 现有提案的 Owner 委托执行”补充为准。保留原有真人操作路径，新增仅限服务提案的委托路径。提案服务仍无审批权限。委托须同时具备 Owner 明确指令、受控只读材料及本人账号的有效认证与 staff 权限。执行人固定为 `ai:codex`。仅该提案在授权窗口内可用，不能据此授予其他提案或策略权限。

**执行和验收。** 独立任务通过 `r7 delegated-register <提案编号>` 读入用户名、已复核指纹及交互口令。主机校验发布回执和委托材料摘要，仅本次命令只读挂载 `/run/agomtradepro/r7-delegation.json`。应用核实原服务签名、提案编号、当前修订、选用指纹、授权人、执行人、时限和操作范围。委托与提案父摘要共同进入独立签名域。Risk Center 审计的 actor 为 AI，approver 为已认证 Owner。Research 回执通过同一授权编号及签发摘要引用该记录。任一步失败则整笔回滚。重复相同请求须返回原记录，冲突拒绝。

**回滚与证据。** 按前节同版本发布约定，检查应用 SHA、主机入口、镜像、独立 PostgreSQL 恢复和回滚，先复核再执行。撤下委托文件只停止后续代理执行，撤下管理任务可用 `withdraw`，均不删除账本。旧代码不能解读新委托签名，撤回时须保留新版核验镜像、历史选用材料及审计回执。关闭 STRAT-01 仍要求八项分别通过，不以此单项替代。

**同轮发布阻塞修复。** 开发基线 `1a7398e07` 的快速检查报告账户到决策的新循环、推荐仓储超出 700 行预算及架构清单漂移。由既有执行关联集成入口统一返回匹配字段，原确认和展示方法移入同层独立模块，保留事务、权限、候选语义和公开仓储入口。再生模块地图及 Data Center 架构清单。未放宽循环白名单或文件上限。合并回归 104 项通过，SQLite 跳过的行锁场景在隔离 PostgreSQL 的 94 项中通过。若需回滚此修复，须同步复核模块依赖和投影，不单独恢复过期清单。

**候选复核。** `43a4efd16` 的 [RC 50015073922](https://github.com/guiyinan/agomTradePro/actions/runs/50015073922) 全量单测发现净值仓储行数、ETF 复核脚本清单断言和成交费用测试替身三处问题，API 与迁移检查另在原时限内未完成，禁止用该候选签发。将净值的来源时间校验原样提取到既有证据模块，精度拒绝保留在仓储，同步已登记入口及成交手续费分项测试数据。隔离回归 135 项通过，另通过新鲜度、格式和类型检查。重新按完整候选校验，沿用原时间预算和通过条件。

### 2026-12-17｜R7 已签发并正式登记

**生产回读。** 北京时间 19:42:49，Risk Center 为服务提案 `3fe18254-aa4f-4c42-91d0-15041630de4b` 签发授权 `3314d423-ec8f-497a-8447-9788bb126b69`。委托 `c28afcff-ca53-4a75-982e-8612a12876da` 的授权人为经认证的 `user:1`，实际执行人为 `ai:codex`，未记录为真人独立操作。19:42:50，Research 在同一事务中登记 `strat.r7.forecast-realization-sample.policy` 版本 `1.0.0`，内容摘要 `1101d3901161ffc68701e93ea06754f47d71f4951205a3b7e676c676a6be57b9`。有效期为北京时间 2027-01-01 00:00:00 至 2027-08-31 23:59:59，仅供研究，禁止决策和执行。

**核验与撤下。** 提案、签发、Research 回执、政策由 1/0/0/0 到 1/1/1/1，核对父签名、委托、当前修订及范围绑定。重放回执逐字节一致，第二次只读核对计数未变。委托材料已移出可执行位置并只读归档，归档后 `inspect` 仍核验通过。后续更改须走正式撤销或后继版本，不能删除历史或复用此次委托。

**发布证据。** 仅 R7 管理任务使用 `88b2e641335eb35596aad892bbb15d3d4e9bd2c3`，同版本六项工作流通过，其中 [RC 50025554316](https://github.com/guiyinan/agomTradePro/actions/runs/50025554316) 27 项通过，[Publication 50025510197](https://github.com/guiyinan/agomTradePro/actions/runs/50025510197) 核验 12 份报告、313 个用例及快照。离线预检首次超时，原预算重跑 135 项通过。核对镜像 5,661 个文件，在断网 PostgreSQL 恢复五表备份并验证事务回滚。主机实测退回原入口、撤下与恢复。Web 版本 `20261214162136 / 7c8f46bae`、镜像与容器标识前后一致，未请求供应商。证据索引见本机 `.tmp/strat01-release-1217/RESULT.md`。

本次仅完成 R7 登记。R1–R6、R8 仍按各自登记条件收口，STRAT-01 保持 `awaiting_production`，未启动 STRAT-02。

### 2026-12-17｜R2 逐月核验和剩余七项登记预演

**生产复查。** 北京时间 20:53 和 21:11 的独立只读事务都匹配 Web 版本 `20261214162136 / 7c8f46bae`。Research 65 张目标表只有 R7 政策和回执各一条，Portfolio 7 张目标表为空。生产和开发版 `e2b2d9fcb` 的批准件均匹配，但剩余七项共 9 个公开登记入口仍缺权威定义提供方，R4/R5 各含政策和日历两个入口。未复用 R7 委托，未调用供应商，未部署或写入生产。STRAT-01 保持 `awaiting_production`。

**R2 范围。** 复核科创50首发工作簿与 25 次公告的 87 次换股，按生效和收盘顺序重放 2020-11 至 2026-10 每月 50 个成员。已发布的上交所日历仅交叉核实末月交易日 10 月 30 日及次月第 5 个交易日 11 月 6 日 18:00 截止，不能覆盖全窗。两个 36 个月观察段仍缺完整周期依据。现有材料中 288 格有 40 格缺候选值，另外 248 格有归档值。两类均缺正式同版发布及逐格 PIT 引用，未将后续 90% 覆盖率用作登记条件。

| 既定序列 | 本次复核 | 尚缺 |
| --- | --- | --- |
| 融资余额 | 3,600 个成员月与交易所明细一致，17 个月的文件修改时间在截止前 | 55 个月缺该时间旁证。文件时间本身不能证明历史版本可用 |
| ETF 份额 | 四只基金 288 个产品月，14 个月的 56 个产品月有精确公开副本佐证 | 58 个月缺此旁证，产品数量不能充当 50 个成分股的覆盖率 |
| 沪股通持股 | 39 个月有 1,110 个证券月值 | 33 个月缺值，其中 2024-08 至 2026-10 连续缺 27 个月。按月口径不能用季报前填 |
| 回购实付金额 | 65 个月有 322 项单一方案金额 | 2021-03 至 2021-09 无金额，单项方案不能代表发行人合计，未披露不作零 |

**上游预演。** 通过 Data Center 现有接口在隔离 SQLite 内存库试写 1 个资产组、6 类主体、4 个资金口径、4 条序列和 1 份月历。重复写入结果一致，5 类版本冲突均拒绝，回滚后计数全零。修订 1 和演练时间仅用于临时库。真实组修订、同版分类与日历、时点成员及观测引用尚未生成。未进入 Research 正式登记。复用现有归档前须重新核对来源时间和授权。

**其他六项。** R1 益丰药房的 12 个研究季加前置季有 9 个季度查到财务行，只有 1 季查到可得时间不晚于抓取时间的行，未见门店指标定义或配对试验。R3 的制造业 PMI、全国 CPI 同比、一年期 LPR、DR007 可对齐目录和单位。社融增量同比不能替代存量同比，通用中间价缺币对、单位规则及事实。R3/R4/R8 的候选资产中 `518880.SH` 未匹配，`511010.SH` 登记类型为 `bond`，需核准分类。R4 与 R8 仍须独立核实组合约束、形成时点和政策。R5 缺券级、曲线、现金流和成本证据及外部久期对账。R6 缺可回读的状态指派与人工政策资格。上述目录结果都不代表正式范围。

专项回归 96 项通过。复核原件、时间口径、可重放草案和证据摘要见本机 `.tmp/strat01-seven-1217/RESULT.md`。

### 2026-12-17｜R2 正式登记命令与交易所原件复核

**生产结论。** 北京时间 22:15:54 在同一只读事务内复核 `20261214162136 / 7c8f46bae`，前后身份相同。Research 与 Portfolio 目标表中仅有 R7 政策和审批各一条。R2 的目标组、序列、观测与月历仍缺失。未写生产、未沿用 R7 委托、未切换站点、未调用供应商或使用 DATA-02 的账号和请求额度。STRAT-01 仍为 `awaiting_production`，1/8，未启用策略或启动 STRAT-02。

**登记入口。** Research 管理命令 `register_r2_trial_policy` 使用独立的服务端定义源，默认在原有只追加台账内执行后回滚。正式调用须同时提供 `--apply --confirm <预演返回的 fingerprint>`。签名、期限、完整月历、成员、发布版本、两项投影、逐格观测与 PIT 证据均须匹配。相同政策只回读首条回执，版本冲突和事务中证据变化阻断。普通运行时仍不暴露写能力。本轮只交付开发入口，生产无 R2 专用发布包、受控授权或合格根发布。

- 按[批准定义](../business/strategy-research/strat-01/r2-market-structure.md)、[选用记录](../business/strategy-research/strat-01-selection-2026-12-16.json)及[核对参数](../business/strategy-research/strat-01-r2-registration.json)验收。核对参数中的 `periods_sha256` 锁定 72 个月份的 `{YYYYMM: {cutoff, members}}` 规范 JSON。cutoff 使用带时区的紧凑日期，成员按代码升序。该散列不证明正式组修订或市场周期成立。
- 受保护的只读目录 `/etc/agomtradepro/research/r2/` 由发布环境固定，任务不可写。`owner.pub` 是独立配置的原始 Ed25519 公钥。`approval.sig` 对 ASCII 字节 `agomtradepro:strat-01:r2:v1`、单个零字节和完整 `approval.json` 依次签名。正文用 UTF-8、键升序、无额外空白、非 ASCII 原文。唯一字段为 `action=register-strat-01-r2.v1`、`owner`、`approval_id`、`definition_sha256`、正整数 `group_revision`、`periods`、`encode_r2_trial_policy` 生成的 `policy` 和带时区的 `expires_at`。预演和写入均不接受调用方指定的路径、时钟或政策正文。未生成正式密钥或代签。
- 待 Data Center 支持受控的 `research.market_structure.v1` 发布，按资产组查询同一 P2 根。快照截至时间须覆盖末次月度截止且不晚于发布，发布不晚于政策登记，台账登记严格早于选择。通用 P2 发布器的事实映射当前只支持每个数据集一种表，无法签出这里需要的多表根。专项测试以合成发布仓验证 Research 消费端，未验证生产发布。不得通过数据库直写、候选根或降级散列绕过。待接通真实发布后，仍需独立发布预检、备份、回滚和生产回读。

**R2 历史证据。** 用[港交所沪股通原表](https://www3.hkexnews.hk/sdw/search/mutualmarket.aspx?t=sh)与原月末名单交叉核对。2025-12、2026-03、06、09 月分别匹配 49、49、47、46 只，合计 191 个成员月。原始非空格由 248 增至 252，正式引用仍为 0/288。按[上交所调整通知](https://www.sse.com.cn/lawandrules/sselawsrules2025/global/hkexsc/c/c_20250613_10781806.shtml)及[互联互通交易日历](https://www.hkex.com.hk/-/media/HKEX-Market/Mutual-Market/Stock-Connect/Reference-Materials/Trading-Hour%2C-Trading-and-Settlement-Calendar/2026-Calendar_pdf_e.pdf)，2026-03、06 两期规定披露日为 4 月 10 日、7 月 8 日，均晚于 4 月 8 日、7 月 7 日截止。另两期规定披露日为 1 月 9 日、10 月 14 日，缺当日 18 点前发布和可得的凭证。未用抓取时间倒推。

| 余缺 | 格数 | 处理 |
| --- | ---: | --- |
| 沪股通 2020-11 至 2021-01 | 3 | [科创板首次纳入](https://www.sse.com.cn/aboutus/mediacenter/conference/c/c_20210122_5308956.shtml)前，无该渠道可观测值 |
| 2021-06、2022-06、2024-03 | 3 | 缺当期原表，不用相邻交易日替代 |
| 2024-09 至 2025-09 的季末 | 5 | 超出港交所查询留存窗口，需同期归档 |
| 2024-08 至 2026-10 的非季末 | 18 | 已停按月公开披露，不平摊或前填季度数 |
| 2021-03 至 09 回购 | 7 | 无可核实的方案金额，不从公告缺席推定为零 |

**其他六项。** R1 益丰药房 13 个季度节点均有报告原件，逐季归母净利润为正。半年报累计扣减当年一季报，四季度直接采用年报分季披露。12 个目标季度可复原期初直营店和净变动，仍缺连续同店销售、客单价、订单量及完整时点、费用和试验凭证。R3 已核对[人民银行存量表](https://www.pbc.gov.cn/diaochatongjisi/attachDir/2025/11/2025111416274070278.pdf)与[外汇局历史中间价](https://www.safe.gov.cn/safe/2020/1218/17833.html)，仍需目录、单位、版本和运行规范。上交所原件确认 [511010](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-03-20/511010_20260320_Y87H.pdf) 和 [518880](https://www.sse.com.cn/disclosure/fund/announcement/c/new/2026-12-15/518880_20261215_LYUB.pdf) 的 ETF 身份，未修改 R3/R4/R8 资产主数据或推断持仓。R4、R5、R6、R8 仍缺各自组合、券级、人工状态及监控范围证据。

原件、测试及失败记录见本机 `.tmp/strat01-r2-gate-1217/RESULT.md`。

### 2026-12-18｜R2 跨境持股代理修订与多表发布验证

STRAT-01 仍为 `awaiting_production`，正式登记 1/8。00:07（北京时间）生产只读复核前后均为 `7c8f46bae`。R7 政策和审批各一条。其余七项无有效登记授权关联，R2 组、序列、日历和观测均未就绪。本轮未切换 DATA-02，未使用供应商预算，未启用策略或启动 STRAT-02。

**口径。** 保留原选组和批准材料。登记配置 `strat-01-r2-registration.json` 升至 1.1.0，替换原跨境持股序列。采用[人民银行境外机构和个人持有境内人民币金融资产表](https://www.pbc.gov.cn/diaochatongjisi/attachDir/2026/11/2026111318222219091.pdf)中的股票存量，仅表示全市场背景，禁止推断科创 50 成分持仓或资金流。固定选取 M−3 月末，预留一季度披露时间。事实键保留原观测月，研究单元映射到 M，仍须在 M 次月第五个上交所交易日 18:00 前有发布、可用和取得证据。缺月不顺延、不前填。原始单位为亿元人民币，正式换算依赖受控规则。新版本仍须单独签发，旧回执不能为新语义背书。

**发布与登记。** Data Center 的 `research.market_structure.v1` 从组修订、参与者、流量定义、月历、序列和 PIT 版本六表构建 P2 引用。使用 `market_structure_references` 后通过正式候选暂存和激活入口，事务内复核六表、来源摘要、原始审计、授权和指针。禁止通用保存直接切换。Research 登记时复读当前事实、核对投影和月份。隔离 SQLite 回归覆盖真实表与发布指针，授权边界使用测试替身。正式操作仍需当期原件、完整周期认定、受控发布与 R2 专属权限、同版隔离预演和部署。不得复用 R7 委托。回滚应保留原始台账并走受控指针恢复，开发代码可按本事项提交整体回退。

**来源与缺口。** 2020-08 至 2026-07 的跨境原值覆盖 72 个月。虹软科技[首购公告](https://static.cninfo.com.cn/finalpage/2021-04-01/1209566810.PDF)至[实施结果](https://static.cninfo.com.cn/finalpage/2021-09-18/1211094602.PDF)的同一方案可按披露精度对 7 个月作差，合计 21,133.74 万元，不含交易费用。仅覆盖这一方案。288 格均有原值或线索，满足完整登记证据要求的仍为 0 格。后取汇编无法证明当期已有该版本。

**其他策略。** R1 补核 12 季合并毛利率及四费率，缺直营同店、客单价和订单量等。R3 根据[央行存量表](https://www.pbc.gov.cn/diaochatongjisi/attachDir/2026/12/2026121418370677439.pdf)等核对 2024-01 至 2026-11 的 35 个月同比，仍缺时点版本和目录绑定。R5 核对 6 只附息国债的财政部文件，尚无同一时点同曲线、修正久期相差不超过 0.25 年的五券组与成本。R4、R8 缺受控组合与监控范围，R6 缺人工状态与规则授权。证据和测试索引见本机 `.tmp/strat01-r2-multi-1217/RESULT.md`。

### 2026-12-18｜R2 历史归档导入与发布回读

**判定。** 保留 STRAT-01 `awaiting_production`，R7 已登记，未启用策略。08:16 北京时间只读核查生产 `7c8f46bae`，有 R7 政策与审批各一条，成员和流量 PIT 两个数据集均空，未找到其他有效登记授权关联。按生产提交复查其余七项的九个公开登记入口均拒绝执行。八份批准定义校验通过，范围与规范回执等绑定仍缺。未动 DATA-02、未取供应商数据、未部署、未开始 STRAT-02。

**时点。** 重新核对 535 份相关原件，覆盖 3,600 个成员月、4,289 条原始观测线索和 288 格。最早留存的取得时间为 2026-11-28 17:47，最晚月度截止为 2026-11-06 18:00。公告日期、HTTP 最后修改时间、历史数值与独立副本都不能单独证明当时取得该版本。现有原件满足当期取得证明的为 0 格。需要当期留存的原文及取得回执。业务选择截止、历史可用和实际入库是不同时间。

**导入合同。** Data Center 固定只读目录 `/etc/agomtradepro/data-center/r2-history` 使用不同职责的 Ed25519 公钥 `capture.pub` 和 `import.pub`，均为 32 字节。按字典键排序、紧凑分隔符、非 ASCII 字符直接编码的 UTF-8 JSON，禁用非有限数。文件名为清单 SHA-256 加 `.json` 及 `.sig`，原件为内容 SHA-256 加 `.raw`。归档事件绑定来源、定位符、原文摘要、发布与真实取得时间，导入签名另行绑定有效期、五类定义的表名、主键与内容摘要，以及每条成员和观测的归档索引、截止与规范载荷。每个签名均使用专属域前缀。字段与拒绝用例见 `market_structure_archive.py` 和 `test_market_structure_snapshot.py`。不得用新建演示密钥补签历史取得记录。生产主机约定位置未发现以上公钥或 Research 签发件。

**操作。** 先在隔离同版环境使用 `python manage.py import_r2_history <清单摘要>`，默认回滚。正式导入还须 `--apply --confirm <同一摘要>`，只追加事实，保留真实入库时间。P2 写入方调用 `history_publication_references(摘要)` 复读原件、全部定义和事实，再经原有审批、审计与激活入口。Research 独立核对冻结范围、逐月截止及批准件。导入授权过期后禁止新写入，已存事实按当时入库时间复核。原有未验签的摘要字符串不再可发布。归档与公钥须持续可读。失败整批回滚，已提交事实不得删除或改时，冲突走新修订和受控发布回滚。

隔离回归 121 项通过，覆盖真实 SQLite 六表、签名篡改、晚到、冲突回滚、幂等及激活复读。授权栅栏用测试替身，未验证生产 PostgreSQL 端到端。正式发布仍需真实回执、同一候选隔离预演、备份校验及回滚保障，不能复用 R7 特例。证据索引见本机 `.tmp/strat01-pit-1218/RESULT.md`。

### 2026-12-18｜R2 第三方历史快照与签发材料配置

**范围。** 13:16、13:21（北京时间）生产只读核验均为 `7c8f46bae`。535 个 R2 原件摘要与生产原始审计及载荷均无精确匹配，成员和观测 PIT 数据集仍为空。R1、R3、R4/R8、R5 的 20、4、2、6 份来源摘要同样无匹配，R6 未查到历史状态指派定义及回执。其他有效登记授权关联为零。STRAT-01 保持 `awaiting_production`，仅 R7 已登记。未部署、切站、调用供应商、写生产业务台账或启动 STRAT-02。

**历史取证。** 从 40 份成分变动相关原件的地址追溯 Internet Archive。21 份回放与 CDX 索引摘要相符，其中 7 份早于相应首次所需月度截止，14 份晚到。另 17 份未命中本次查询，2 份摘要不一致，均不采用。[2022 年 6 月调样](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20220527_5702708.shtml)和[2023 年 3 月调样](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20230224_5716888.shtml)正文逐对匹配 10 组换股。[2024 年 12 月公告](https://www.sse.com.cn/market/sseindex/diclosure/c/c_20241129_10765176.shtml)与[附件](https://www.sse.com.cn/market/sseindex/diclosure/c/10765176/files/0bc6de67d008453bab50fe5fc3180a03.pdf)均显示当次科创 50 样本无变动，附件与留存 PDF 逐字节一致。其余 3 份只确认公告，未核齐对应名单附件。279 份 PDF 未检出嵌入式签名，56 条 ETF 份额旁证对应的 19 个公开 Git 提交均报告未签名。上述快照只能证明部分网页版本的历史存在，不能单独证明全窗成员或签发取得回执。正式观测仍为 0/288。

**密钥配置。** 在主机既定的隔离路径新装两个不同的 Ed25519 公钥，导入公钥 SHA-256 为 `8203cb3ae8119ae1b97e4138b5e8db7c0e66cac3a16a443dcd2638ad6af463fc`，Research Owner 公钥为 `4ffcde2439ac97dd3cb8e20942113294e94cd7e99f814f3ff6c84d8ecf14b425`。两端各两次独立随机挑战通过。导入私钥仅限 VPS root 读取，Research 私钥由本机 Windows 当前用户加密保管，未进入仓库或应用容器。仅验证密钥可用性，未签署导入清单、历史凭据或研究审批。仍需独立保管方的真实回执与已核验的 `capture.pub`，不得用本轮新密钥冒充。若停用，先撤下挂载并按指纹核对，不覆盖旧键或删除历史凭据。原件、逐项差异与复核索引见本机 `.tmp/strat01-custody-1218/RESULT.md`。

### 2026-12-18｜R2 排除收费来源与密钥备份核验

按 Owner 要求停止收费渠道。[上证所信息网络产品说明](https://www.sseinfo.com/services/data/szjr/)将融资融券列入统计数据服务，[公开价目表](https://www.sseinfo.com/services/cpfwjg/)列价 2 万元/年。未申请、订购或付费，不假定该产品提供历史取得证明。

两把签发私钥分别加密备份，恢复密钥与密文分开保存。独立进程从备份在内存中恢复，原公钥随机挑战验签通过，篡改拒绝通过，未替换在线密钥。尚无独立离线恢复密钥副本，不能承诺整机丢失后恢复。备份不授予审批权限。

生产只读复核仍为 `7c8f46bae`，原始摘要匹配和登记资格无新增。R7 保持已登记，其他七项尚未满足登记条件。STRAT-01 保持 `awaiting_production`，未更改 DATA-02。受限交接索引见本机 `.tmp/strat01-recovery-1218/RESULT.md`。

### 2026-12-20｜STRAT-01 七项离线登记准备

隔离候选 `e5e700954` 复核八份批准件。沿用 12 月 17 日的 R7 正式登记记录，未重复登记。其余七项的选用范围标识与定义摘要一致，九个公开登记入口仍拒绝写入。原批准回执指向旧候选，缺本候选真实身份与权限、当前台账头、冻结成员和规范预演摘要。12 月 18 日留存的只读结果仅供历史对照。

R2 政策 `1.1.0` 的 72 个月清单摘要一致，重放 87 组换股及 3,600 个成员月。现存 535 份原件的最早取得时间晚于全窗截止，合格观测 0/288。跨境代理按 M−3 核对原表，现选汇编中 46 个研究月对应的文件包含截止后才结束月份的股票存量，须追溯当期版本。其余月份也缺独立取得回执。R3 外汇局工作簿核出 7,878 条美元中间价记录，历史可得时间仍缺。

逐项缺件、复算和失败记录见隔离树 `ea86` 的 `.tmp/RESULT.md`。仅供协调窗口串行复核，未访问生产、签发或执行规范登记预演，未启动 STRAT-02。

### 2026-12-21｜STRAT-01 免费公开原件追溯

隔离候选 `e5e700954` 对 R2 的 46 个研究月逐格追溯。央行 2026 年一季度、半年两版的 PDF、工作簿和网页交叉一致，覆盖 5 个目标月的 M−3 原值。2026-07 研究月对应的 4 月值所见半年版晚于 8 月 7 日截止。另 2 个月只有上轮较早副本，6 个月只定位旧链接，33 个月未获当期原件。公开档案未找到合约可验的独立取得签名，合格观测仍为 0/288。

补核四只 ETF 的产品类型和上市日，外汇局新增 233 条中间价原值，六只国债提取 30 个合同付息日。均未绑定历史可得时点。隔离树 `ea86` 的 `.tmp/trace/RESULT.md` 记录复核入口、取证失败及缺件。未对外提交申请，未写生产、签发或启动 STRAT-02。

### 2026-12-21｜R2 剩余 39 个月与其他六项的离线复核

隔离候选 `e5e700954` 重试 23 个不同请求。2021、2024 年新取得 18 条摘要相符的 PDF 回放记录，均为其他统计表。按月复查 2025 年六个旧附件仍只命中晚到的一季度 PDF 索引。未新增合格原件或独立取得回执。R2 仍为 0/288，R7 沿用已有登记。

R1 补核 16 季财报和 60 格上年同期对照，单列追溯调整，未形成预测试验。R3 社融存量同比原值扩至 83 个月，四只代理各有 72 个月末份额线索。中债日终曲线约 17:30 发布，不能用作 R5 当日 17:00 形成输入。明细和失败定位见隔离树 `ea86` 的 `.tmp/trace2/RESULT.md`。本轮仅验收准备，未写入生产、补签、付费或启动 STRAT-02。

### 2026-12-21｜R3 登记前置核验

以 `df8db468c` 核对八个核心文件和运行规范的 21 个构造输入。Research 公开入口在连接数据库前因缺少权威规范提供方拒绝登记。尚缺按规范 ID、整数版本和截止时点精确回读的来源，以及冻结成员、版本和范围摘要。跨日复用同一目标事实版本的反例被拒绝，不能将月度观测直接前填为每日独立标签。

隔离树 `ea86` 的 `.tmp/r3-1221/RESULT.md` 及同目录 `SHA256SUMS.txt` 记录 5 项单测、5 个时钟边界和 7 个反例，清单摘要为 `302b746c99ab60fd3ee56c3fd9046e81e8aed686341bcac60d53a297c9a41e41`。仅核验离线契约，未执行正式预演、登记或签发。

### 2026-12-22｜R3 双定义库 V1 与回退保护

在 `d6d257f78` 上整合 V1 只读模型，按版本、截止时点、正文和外部绑定摘要核验。未绑定真实权威正文，登记与签发继续关闭。V2 成员映射、分阶段绑定及月度评价口径另行评审。

首版非空回退可误删正文。修订版在原子迁移内先锁表再查空，PostgreSQL 要求 READ COMMITTED 且能看见全部行。SQLite 与 PostgreSQL 16.15 各 35 项通过，双连接实测并发写入与回退互斥，拒绝后保留正文、触发器和权限。仅用合成数据与隔离角色，未验证生产授权。证据见隔离树 `ea86/.tmp/r3-pg-v2/V1-REVISED.md` 和 `SHA256SUMS.txt`，修订补丁 SHA-256 为 `cf7a8db0495cfbd37e61cc9784bc124f56f861bba1dcec48d2f68e5d0678da95`。

| base_sha | identity | change_kind | rationale | consumer_audit | compatibility_or_rollback |
| --- | --- | --- | --- | --- | --- |
| d6d257f789349fe93b7cfd3ea8455b1bcd893c85 | data_center.MacroFactorSourceOwnerModel | added_concrete | 保存来源定义原文与权威依据，和登记回执分离 | 仅 MacroFactorSourceOwnerReader 同事务精确读取，未接通登记 | 0121 仅空表可逆，有正文时停用读取并保留表 |
| d6d257f789349fe93b7cfd3ea8455b1bcd893c85 | research.R3RunnerSpecOwnerModel | added_concrete | 保存选择前已记录的运行规范及版本 | 仅 R3RunnerSpecOwnerReader 同事务精确读取，未接通登记 | 0032 仅空表可逆，有正文时停用读取并保留表 |
