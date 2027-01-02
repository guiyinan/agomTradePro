# 当前数据新鲜度契约与 CI 门禁

首批十只在隔离和生产审批、运行中领取请求前，均核对财务发布策略的版本与内容摘要。
原生 v3 仅证明公告日期和下一交易时段的可用时点。若策略要求来源精确发布时间
`published_at`，新采集的审批和执行均阻断。该检查不改历史事实、已完成的 checkpoint 或发布策略，
也不以公告日午夜、抓取时刻、可用时点或批次发布时刻代替来源时间。

隔离财务日期契约按中国市场日期核验发行人原件。独立核验时刻须为 UTC，换算到北京时间后早于正式公告日，或晚于本次核验截止时刻，均隔离复查。公告日之后取得的原件仅能参与其已知时刻及以后的核验。独立回读必须复现核验时刻，保留原有下一交易时段的可用时间和空缺的精确公告时刻。该校验不授予发布或盘中使用资格。

按综合计划 §3 与财报整改 §48、§48.5，个人研究隔离专库的 2026Q3 日频口径仅限冻结池内 14 家的完整 140 项。启用前独立核准研究键、原生输入和规则摘要，入账后将每项 V3 公告日、严格次交易日上海 09:30 连续竞价、双端点、原件和计量证据绑定至同一核销清单。激活与收盘后独立读回须重验批准、成员、完整 v3 目录摘要、日历与时效。原件的精确发布时间仍缺失。不得推及首十只、全市场、盘中、交易或新采集。

同一账簿的 Q3 认领、预测与导入各自从独立事务进入。受信控制器须逐次复核原批准、额度、账簿前缀与账户。取得原件前，`claim_research_financial` 锁定研究工作流，提交零进度运行及全部 14 个双端点占位。认领不授予外联许可。受管保管方核实原占位已提交和实际派发次序后，`forecast_research_financial` 重开 28 件原件及逐件唯一物理审计，验证 7+3 后一次提交 14 个预测游标。`ingest_research_financial` 按原批重验并独立核销 140 项。故障保留已经提交的占位，未决只核对，不得换号、退款或补写。

Q3 预测、入库、候选复验及 PIT 只在独占研究库通过 `research_financial.lock_calendar()` 锁定原目录与日历证据表。原绑定的写者、发布者和独立读者只需该函数的执行权和原表查询权来取日历锁。每个 current/history 读事务对照账簿、原登录和本后端实际持有的两张 SHARE、六张 EXCLUSIVE，保留原作用域锁、时限、单层事务及证据复验。关系级锁会等待其他行锁与写入，不在共享数据库启用。普通发布、发布者自己的指针切换和独立读的两次只读快照均不变。

仅 Q3 专库发布由原 `research_nav.lock_financial_scope()` 核对绑定的发布登录与账簿，同时对原始审计和发布策略两表取得 EXCLUSIVE 锁。两处重验各自核对研究键、原登录和同库当前后端的实锁后，用查询权复核原始审计和活跃策略，不给发布者这两表的写权。其他发布仍取原行锁。

同一专库的 Q3 核验通过 `research_financial.lock_source(text)` 按原位置逐表取锁，不能由调用者指定锁模式。法定来源仍按修订、采集顺序取 SHARE，独立 PIT 登录限此两表。预测、写入和发布的原绑定登录另可对可用性治理记录及其 Owner 事件、计量采集、提供商、出站审计、发布机构和计量条目取 EXCLUSIVE。每次核验账簿与登录、同库同后端实锁及关系身份。保留原事务、范围锁、原件和授权复验，未授运行登录任何源表写权。

2026-12-14 Owner 仅批准首批十只的独立公告日契约 `first-ten-date-v1`。新候选在隔离库核验封存的十对原始响应，另在采集完成后的备份上重演批次发布与独立回读。生产重新认证并审批后，只能沿用第三次运行的批次键，逐项核对两次原始写入的 39 和 40 条事实、V3 公告日及下一交易时段可用时间，保留 21 项缺口。新增请求预算为零，原策略仍适用其他发布，未赋予市场 `current` 资格。

2026-12-09 财务首批 release profile：精确十只的候选、隔离实写、备份恢复、共享读写兼容、
审计/权限/来源时间与数值仍独立验证；专用回执不能证明全市场覆盖、新鲜度、完整指标或决策可用。
独立 batch Publication 保留真实缺项，默认全市场 `current` 与 DATA-02 退出门不变。
防越界回归登记在既有 `data_center.financial_as_of_reads`；详细契约见
[首批验收](financial-publication-capacity-gate.md#bounded-first-ten-release-profile-2026-12-09)。

### 2026-11-24 政策分级观测

政策状态 API、SDK、MCP 和 Agent Runtime 快照使用生效分级事件的日期作为 `observed_at`。查询截止日单独保留；较晚的待审新闻可作为最新事件展示。缺少生效来源时，领域仍可返回默认档位，用户读口保留空观测和决策阻断。覆盖见 `agent_runtime.current_context`。

工作台单独读取和启动数据的 `summary` 共用同一套复核与阻断判断。抓取时间 `last_fetch_at` 只说明抓取进度，即使已有抓取记录也不能解除缺少生效观测的阻断。SDK 的独立摘要保留旧版抓取时间显示兼容性，启动数据不把它写入 `observed_at`。无时区或无法解析的显式观测不可用，未来观测触发人工复核。P2、P3、PX 和上游阻断均不能被客户端清除。历史、状态所附事件及工作台行缺少有效 `event_date` 时，SDK 拒绝该结果，避免按请求日生成历史记录。

### Portfolio 账户基准日结

当前基准审批绑定账户、租户、所有者、估值版本、双人审批和截止时间。读取时重验原始收盘价、券商签收、账户归属和配置。跨过下一估值截止点、修订输入、撤销审批或失去审批权限后，精确读取返回空。合同由 `portfolio.benchmark_daily_approval` 登记。[签发与撤销流程](../api/portfolio-benchmark-approval.md)

## 2026-11-16 原生财务数值目录与 Owner 记录

数值目录把原始公开文档捕获、精确合同版本与正常 Django 身份认证的 Owner apply/revoke
分开记录。原件逐次校验保存字节、provider 身份、成功 egress audit 和独立来源/知识时钟；
未提供真实文档与事件时不返回资格。历史 lookup 保留显式 known_at，不把 fact.fetched_at
当成当前时刻。current fence 必须加入同 alias 的调用方 PostgreSQL READ COMMITTED
事务，锁住合同范围与记录直至外层提交；等待期间出现的较新事件不能被旧 cutoff 过滤掉。
0116 三表 UPDATE/DELETE 防护与先锁表后检查空表的逆迁移保护保留历史；数据库特权
INSERT/TRUNCATE 属可信运维边界。这些端口尚未接入八处生产事实构造，不授予默认
数值目录、Balance、C2 时间或发布资格。

## 2026-11-16 日历目录管理与同步边界

`data_center.exchange_calendar_snapshot` 只通过显式 create-only bootstrap 建立；精确重放不能修复、
覆盖或切换历史。四类目录 Admin 对日历对象保留只读 GET，拒绝保存 POST，避免
`auto_now` 改写已发布目录的时间。通用清单和单行写入在任何 DML 前拒绝日历，
全局 binding/owner disable 同步排除它。普通发布策略激活仍校验完整目录与指纹，
只在推导 target 时排除日历；其 non-target 必须保持精确不变。
这些保护不签发日历 Publication、来源时间或执行资格。

## Tushare 目标交易日日线

正式批量价格准备从同一次 `daily` 响应核对证券、交易日、未复权开高低收、成交股数和成交额。成交额原值为空时保留空值。复权因子沿用独立的 `adj_factor` 响应，缺失证券继续按目标日核验停牌。

采集事务先保存并读回原文，再把行标识和原文 SHA-256 写入相应价格事实，关联本次 RawAudit。既有发布保留当时的成员和来源凭据。

全市场目标日发布对 Tushare 日线逐项验证原文。采集时把去重校验后的请求证券清单按代码排序写入同次 RawAudit 的
`target_price_assets_v1`，供读回时重算原有请求摘要，停牌证券也保留在请求范围内。
候选构建和成员回读都按事实的入库运行查找唯一成功审计，核对请求范围、交易日、响应完成时间、原文引用与完整字节。
每次核查按入库运行解析一次日表，对选中证券精确比较行标识、开高低收、股数和人民币成交额，空成交额保持为空。
验证通过的成员才带 `batch_response_body`。原文缺失、审计歧义、范围或数值不符均阻断目标日价格发布。
切换来源仍须逐成员验证该来源的原始批次。尚无原件验证器的来源不能发布为全市场目标日价格。

旧成员的空范围与事实摘要保持原值。单股精确请求继续按自己的契约回读。批次原件验证不授予单股精确请求资格，
也不能代替正式的四类发布对账、日历和新鲜度检查。

### 个人研究专库的收盘发布

专库的发布键为 `research-<表格操作 UUID>`。报价、日线及估值共用这一个键，但只按各自适用的冻结池核对 24、24、14 个成员。
`stage_research_market` 和 `activate_research_market` 分别重开两份已核销归档，在写事务内复核账本、审批、行值、
版本、原文和审计。股票与基金日线分别来自该次 `daily` 和 `fund_daily`，只在重验通过的事务中认可批次范围。
激活仍须独立发布身份、完整 Account 权限图、三组候选、指针比较交换及同库发布审计。
`open_published_research_market` 在独立只读快照内重读两份归档和三组有效指针，核对原件清单和发布事件后交付研究结果。
普通行情选择及 `current` 发布维持原验源规则。该结果不得用于交易、决策或单独计为合格日。

## Tushare 当日估值原始响应

正式估值批次用同一次 `daily_basic` 响应的原始字节解析目标日、证券和数值。市值按该来源的万元口径换算为元。源字段为空或证券缺失时保留缺口。本地完整接收时刻记录于 `available_at`，交易日收盘时刻记录于 `observed_at`。

同一事务保存原始响应、估值事实和采集审计。事实记录 `valuation_session_payload_id`，每次使用这份响应的审计记录载荷引用、原文字节摘要和大小，支持多个切片独立读回同一次物理采集。既有历史事实按当时保存的凭据复核。

滚动十二个月市盈率和市销率分别取 `pe_ttm` 和 `ps_ttm`。供应商缺少对应列或返回空值时，该指标保留为空。[Tushare 每日指标字段定义](https://tushare.pro/document/2?doc_id=32)

Equity 估值镜像分别保留滚动和静态市盈率。通用展示优先选用滚动值，只有静态值时标为 `static`。质量检查按展示所用口径比较相邻观测，切换口径时不比较两种市盈率的跳变。两列同时存在时保留两列原值，包括零值。动态、混合、未知口径或相互矛盾的静态值均拒绝写入，仓储返回零。静态记录即使写入成功，也不计入个人研究池的滚动市盈率覆盖。旧记录须按来源原件另行核对。

来自规范估值库的回放先核对投影，再在原写入锁内按证券、日期和来源核对最新版本。原始响应摘要、来源记录、入库运行、扩展元数据、各估值列及观测、可用、抓取时间必须完整一致。回放不新增、覆盖或另建版本，缺行或不一致时整批处理数为零。相同记录沿用仓储已处理条数语义，不能计作新增、重新观测、发布或验收日。

Equity 估值写入时，`source_updated_at` 只映射到 `observed_at`，`source_available_at` 单独映射到 `available_at`。可用时间缺失时保持为空。普通历史读取和规范事实回放都须保留这一缺口，不能用观察时间或抓取时间补齐。此规则不追溯赋值，旧记录仍须按原件独立核验。

## AKShare 历史 A 股估值

AKShare 提供百度估值曲线上的日期和数值。适配器先核实请求区间的 A 股行情日历，只对日历列为开市且有来源数值的日期生成收盘估值。连续两个交易日的数值可以相同。整个区间经核实都休市时返回空集。日历证据缺失时，采集在请求估值指标前停止并记录失败。已有事实及采集凭据按写入时的记录保留。

## 2026-11-16 已发布财务数值 schema 边界

财务事实的时点筛选由 `financial_fact_reads.py` 执行，读取数值前的资格检查由 `financial_fact_verification.py` 执行，发布引用由 `financial_fact_publication_evidence.py` 校验。三处通过原有的 `FinancialFactRepository` 入口调用，清单按实际实现位置检查时点条件和数值资格。

按已冻结的主键读取时，历史查询先按同一截止时点检查 V3 的可用时间、抓取时间和原始见证的 UTC `known_at`，再与旧版事实一起排序和限量。禁止先过滤掉时间已满足的 V3 成员再以旧记录补位。选中 V3 仍须显式验证请求与绑定原件和资格的验证器，两者缺一即阻断。普通查询不自动取得验证权限。当前或历史发布查询遇到事实来源证据冲突时保留发布标识，返回空行、`financial_fact_provenance_conflict` 和禁止决策标志。未绑定主键的历史查询沿用原规则。限量结果不能证明报告期指标齐全，个人日频验收仍须按冻结清单逐项核对。

V3 财务事实的 `report_date` 必须等于该行自身原始响应的公告日，同时与下一交易时段见证中的来源日期一致。写入前、当前读取、历史时点核验和发布核验均拒绝缺日、错日或误填报告期末。Main 和 Balance 分别按自己的原件核验。Balance 查询参数中的报告期仍按 `period_end` 选择。日级公告不补造精确发布时间。

个人日频研究用 `scripts.review_personal_financial.verify_financial_readback` 将实际研究快照与独立读取的冻结指标矩阵、完整发布成员、原件资格、发行人金额与单位、原始和当前日历逐项对照。须从独立来源提供已验证的会话、策略、时效、事实摘要、签批及更正审查结果。更正待核、指标缺失、旧版无见证、时间越界或精确数值冲突均阻断。该只读比对不改变通用读取权限，不产生适用资格、发布或验收天数。

个人研究池的三季报通过 `reopen_amendments` 独立重开更正审查。核查方须认证完整请求、清单和正文，返回绑定该份发行人原件的 `FinancialAmendmentReview`。两次清单查询都须在当日收盘至研究截止时点之间完成，含两个端点。收盘前的清单只供排查，不能据此排除当日后续更正。只给布尔值、清单未覆盖核查日或两遍清单不一致均阻断。上交所同一公告编号可含一份正文和多份同日附件，逐文件比对链接和标题。深交所仍按公告编号唯一核对。顾问主办人变更须由核查方独立核实发行人、日期和正文，只能解除匹配该公告与 PDF 摘要的人事变动误报。专项鉴证延期、会计更正及其余疑点继续隔离，预计完成日不作完成证明。

`FinancialAmendmentReview.assurance`（默认空元组）允许接入已核的会计差错更正专项鉴证或明确终结文件，按 `financial_correction_assurance.verify_correction_assurances` 与原审查窗口逐项复核：正式 PDF 必须在两遍完整清单中以主公告精确命中，PDF 字节摘要一致并由 `pypdf` 从原字节提取文本核对适用范围与数字片段；首件同时具备适用范围与数字即停，第二件仅在首件缺适用范围或数字且明确引用其精确标识时使用；延期公告只能作为单份 `related_delay_notice` 被有效终结证明覆盖，不能自行解除门禁，其他更正/延期/三季报标题命中仍阻断。非空 assurance 进入 `_decision_digest` 独立裁决封印，空 assurance 摘要与旧格式逐字节一致。该路径在 `_review_report` 中门禁该发行人全部 10 项指标，但不解除供应商原件、来源资格、发布或日历门禁。详细规则见财报整改计划 §48.6。

Balance 原生缺失币种标签的行可使用 `BalanceCurrencyAttributionPolicy` 治理规则出具 `BalanceCurrencyAttributionReceipt`。原始 `source_currency=None` 与原始行字段保持不变，认定币种 `CNY`、规则 ID/版本/身份摘要、证据摘要、适用冻结池与报告期、目录资格身份和持久 Owner apply 事件一并绑定。规则仅在注入到 `FinancialNumericQualificationAwareBalanceVerifier` 且规则身份在外部独立批准集合 `approved_rule_identities` 内时生效；目录行仍须通过既有 Owner 审批、撤销/时钟、`context_requirements`、`source_applicability` 法定季报摘要与官方文档捕获校验。原始行出现非空 `CURRENCY`、池/期间/合同不符、表头倍率或中报人民币记账本位币政策证据不匹配、折元后逐项非精确相等、证据重复或资格撤销均阻断。Main 接口 CNY 或 `LIABILITY` 等值摘要仅作交叉核验记录，绝不跨接口补写币种标签；规则收据不豁免供应商原件出网审计、会计差错鉴证或发布门禁。

原生财务事实通过 `CURRENT_PUBLICATION` 校验后，发布候选从该行绑定的 Main 或 Balance 原件读取 `raw_payload_scope`。冻结成员读回时按同一原件核对范围、行身份和摘要。旧成员保留当时记录的范围，日级公告保留空的精确发布时间。

财务批次提交后，`reconcile_native_financial_batch` 在独立 PostgreSQL 事务内按运行、证券和报告期回读。每只证券引用外部固定的来源计划及写前预测摘要。`CURRENT_READ` 逐字段重验已批准的数值资格、原始响应、审计、原单位、精确值和可用时点。输出列明要求但缺少的指标，写入部分成功或仍有缺项时返回 `partial` 和非零退出码。

正式财务任务逐只核对原始清单中的证券和公告日，按发行人披露的单位与精度比较选定字段。同一证券的两份原件、写前预测与实际写入绑定同一运行。当前财务发布要求覆盖原始清单和全部要求字段；暂缺字段或仅完成部分证券时，已核实事实与缺项一并保留。发布前使用 `CURRENT_PUBLICATION` 重验原件、事实主键及内容摘要。

已发布财务响应带 `numeric_evidence` 或 `exact_value_text` 时，即使字段值为 null，
也不能以缺失 schema 或显式 `legacy-decimal-v1` 进入旧版浮点解析。原生 v2 继续要求
公开 canonical value 字符串与精确 typed evidence 一致，并拒绝存储专用字段
`exact_value_text`。无原生专用字段的旧版数值字符串及既有 v1/v2 输出保持兼容。
该读端保护登记扩展 `data_center.financial_as_of_reads`，不补造目录资格、源时钟、
当前/PIT 授权或生产启用证据。

2026-11-15 留存价格的实例名称与数据源类型必须分开：manifest、RawAudit、请求scope及原始载荷按原实例名逐字核对，原审计extra.source_type另与canonical selected_source核对。不得把配置展示名称直接要求为适配器类型，也不得为了兼容命名实例放过原身份、类型或摘要不一致。 当前raw NAV证明同样分别核对policy.source类型及原响应/Audit实例名；合法命名实例不得因这两个独立字段不同而被误报为缺失。

2026-11-15 登记日参考持仓对照独立于账户收益：按精确证券/交易日发现最新已激活留存发布后，必须核对该候选全部原文、成员和 Audit/Outbox，不因无效候选回退至旧发布，也不读当前指针替代历史价格。固定登记日数量、税前未再投资，真实到账/交付日期保留；缺少完整证据仅此指标 unknown，金额不填零。供应商观察时间继续 null，原截止点和有限来源期限不续期，所有结果 must_not_use_for_decision=true。 已知到账可晚于最后闭市日：估值仍取精确闭市交易日，原 knowledge_cutoff 按已核对日历发布时区转换的本地记账日用于校验真实到账日期；不得用最近收盘日拒绝已知的后续到账，也不得回填到账日。未来记账日或未来记录时钟仍拒绝，原有限期限保持。

2026-11-15 历史原始收盘只读口按明确发布编号、键、证券及交易日读取已激活留存，不读取当前指针。完整成员摘要、原 RawAudit/响应字节及原发布 Audit/Outbox 分别核对；同一发布流跨批次撤回目标或前项均阻断。读取仅复用调用方唯一可写外层事务及既有固定表锁，不开保存点、不赋予追加能力；全流技术上限与缺失配对失败关闭。输出固定为 currently_known_historical、must_not_use_for_decision=true，供应商观察未知仍为 null，保留原区间结束、响应完成及存储时钟。此读口不证明账户历史收益或当前决策资格。

2026-11-15 税款覆盖在既有账户外层锁事务中回读原评估时，准备器须复用该事务；独立准备才创建自己的事务。禁止多加保存点使原 Audit/Outbox 只读核对落入嵌套层。原审计仍要求最外层事务、完整原件和不可追加能力；真正的嵌套调用继续拒绝。

2026-11-15 ASH-05 直接预览请求在同一事件门阻断时，须在行情捕获和订单准备前传播原始阻断；普通历史读取仍可查看原计划，最终资金占用和确认的锁内事件/权限复核保留。

2026-11-15 ASH-05 计划读取复用同一当前事件复核门：缺少核对器、事件变化或覆盖阻断时，不再发布可预览/可提请复核能力；保留原计划与稳定阻断码，当前家族仍可创建后继。送转更正对每个封存阶段独立重读完整证明，再以原封存锚点的相同查询比较完整选择摘要，不能把绑定不同阶段的证券证明直接当成同一摘要。税款覆盖失败日志只记录阶段、异常类型、稳定码与代码定位，禁止输出异常消息、载荷或确认令牌。

2026-11-14 ASH-05 普通用户工作流补充三项合同：事件列表保留原始公告观察时间，成功读取仍为未资格化资料，余额与财务回执独立读取；准备项只封存服务端事实，确认仍交给锁内授权和财务精确重放门。原始日收盘估值必须匹配明确的不复权口径、币种、证券分类、策略和交易日历，双读及最终时钟不得刷新原会话期限，供应商观察时间未知保持 null。税款现金覆盖区分已接受债务与全部未评估敞口，缺少覆盖不得将零债务当成可用现金；权益完整性另有独立证据。三项登记不代替原生消费者、真实来源或普通用户金样本验收。

税务评估的原键重试仅在完整不可变评估链、每条原始 Audit/Outbox 和窗口证明、连续审计序号及前驱哈希均核对后，使用不能追加记录的只读模式。原窗口证明只保留历史用途，当前 owner、角色、锁内授权、全局审计和最终期限仍重验。旧记录缺少窗口证明时继续走当前资格器；来源变化的新请求也不得绕过该资格器。兼容旧适配器使用独立可选能力端口，不捕获实现内部 TypeError 作为签名回退。

来源修订必须由用户明确选择整批更正，逐行核对原账项冲正与新披露重建的五项经济变化，预览和封存请求须完全一致；预览自身保留不可变原账项以校验逆向金额。普通办理不得自动改成更正；更正后的付款、股份交付和解禁须先完整核验账户 Audit/Outbox 与 Domain 修订链，再只读取匹配当前披露的活动账头。登记持仓证明须对应本次可信截止点，不得重标旧观察时间。已有现代税务账本时仍阻断相关来源更正及退款，不推断税务修订。此合同不替代原生金样本及真实用户验收。

2026-11-07 REF-03 单一 M1 风险策略读链。调仓预览先核对服务端账户来源的精确账户及 owner，来源缺失或身份不匹配时在查询策略修订前阻断，响应不携带修订标识和时间。RiskCenter 资格入口对错账户或错 owner 的候选也隐藏修订，同账户的过期、撤销和来源变更仍返回既有阻断状态。策略条件列保持原件，读取时核对派生规则。现有巡检 API、SDK 路由和 MCP 透传同一服务端资格。

REF-03 公开调用验收补充：真实 SDK 普通预览覆盖当前策略、来源变化和真实时钟到期；真实 MCP `ClientSession` 经公开工具确认后调用同一预览，并在确认前撤销后保留 BUY 阻断。MCP 确认前账户摘要不代表策略资格已通过。测试在隔离 PostgreSQL 和本地 HTTP 中保留不可变修订保护；行情等非目标端口使用明确夹具，不据此声明 ASH-08 同日来源、V8 或生产资格。对应回归登记在既有 `simulated_trading.readonly_rebalance_preview` 合同。

2026-11-02 普通 owner 自动 SELL 与恢复补验：真实 Session/CSRF 请求沿原 invocation/Engine/普通结算 UoW，来源 must-not 标记不变；可卖量、费用或原源快照未知归一化 blocked、零财务效果。原键运行重放不重入，未入账 MATCHED 的 read_at 可推进但原记录/事件时钟不改，新的持久 Match/Cancel 保持拒绝；预留重建按原键回读而非刷新已封存来源。Alpha 的显式回测结算 port 沿同一 Fee V2/日历语义，原生 PG 同输入对照不授予真实来源、盘中 Reserve 或实盘资格。测试补入原 current-reference、local-daily-match、fee-policy 三项合同，不新增合同或资格平台。

账户研究工作台沿用 `decision_rhythm.feature_freshness`。建议单保留研究结论和订单统计，并单独发布决策数据是否可用。交易日历不可用时，健康读取以稳定原因码标记限制，页面说明无法核对数据日期及数据管理员的处理职责。账户没有订单时也保留该限制。技术异常原文保存在服务日志。

2026-11-02 Alpha 来源证据贯通：Simple 评分继续使用既有 Publication/PIT 读口，在 `source_evidence_by_asset` 保留本次实际选中的估值及最新报告期财务行的来源、期间、观测/可用/获取时间、原件标识和知识截止点；信号计划日不改作源时钟，未知字段保持空值，不透出任意原始载荷。ETF 持仓权重仅供研究观察，`asof_date=None`、来源时钟未知、degraded，并明确阻断决策与执行；报告期末不作为观测或可用时点。评分读取仅使用本地持仓，缺失时提示基金数据管理员补齐并核验报告或切换合格评分来源，不隐式远端抓取/回填，也不指向不存在的同步命令。真实推荐保留阻断并在独立合格来源恢复后清除本资产旧阻断；dashboard 仅透传允许的来源字段及安全提示。扩展既有 `decision_rhythm.feature_freshness`、`data_center.financial_as_of_reads`，不增加资格平台、默认授权或生产来源声明。

2026-10-30 普通 owner 的原撮合决定恢复入口只解析已保存的数字编号，服务端核验原事件及摘要，不接受客户端价格、数量或源时钟。既有回执在当前用户与账户锁内精确重放，不读取今天的来源或配置；首次新入账才在相同 cutoff 读取显式日历配置及原公开 reference reader。目标解析事务在原 writer 之前结束，不能外包为嵌套发布事务。未来或损坏的原决定拒绝，日线区间末仍是模拟锚点，恢复时间不改写事件时钟。

2026-10-29 已接受本地模拟成交的身份时点：只有专属 `simulated-local-daily-match.v1` 来源，在当前账户、active actor 和订单锁内找到唯一同库真实 MATCHED，完整重算原记录、资格输入、结果及事件封印并与待入账事件精确一致时，才以真实行 `recorded_at` 复核原封存身份。该时点不得来自调用方或 DTO，不得晚于锁内实际恢复时点；缺失、冲突、损坏或未来记录必须阻断。其他来源维持当前时点验证，新撮合仍在实际写入时校验身份；历史身份资格不替代当前 owner、active account、预留/资金/回执链、释放日历或首仓估值。已存在的精确回执优先返回，不重新申请来源资格；不修改旧 TTL、旧记录或供应商时钟，不生成新的默认执行许可。

2026-10-29 延迟模拟成交使用两份日历证据：事件日历来自订单已封存的完整正式证据，仅以事件知识截止校验已知时间、有效期和结算周期；当前日历在账户锁内经公开 current reader 读取，用于当前开市日与股份释放。当前发布不能追溯证明过去事件，过期的事件证明也不能授权当前释放。新 MATCHED 保存前检查原订单事件日历，缺失或事件时点不可用则不保存新决定。沿已有 V4 binding 和 release proof 分别留存两份证据，实际记录/释放时间保持真实；旧精确回执重放不读取当前来源。显式 composition 不默认启用交易入口；身份恢复的后续边界见下述持久事实校验。

2026-10-29 历史日线模拟资格：显式政策绑定价格发布键、价格/限价的真实配置编号及显示名称；固定来源类型 `tushare` 与配置名称分开核对。币种来自精确证券、目标交易日收到的 `stock_basic` 原件，不补造该快照没有公开的配置编号。QMT 保持 owner binding 下的 normalized assertion 性质，以所有参与批次的服务端记录时间控制已知截止点；未知、停牌、身份冲突与未来证据均阻断。正式日历、价格和限价的原件/发布时点及当前政策复读共同参与资格，日线区间末只是模拟生效锚点，供应商时钟未知仍为空，原 must-not 标记不变。契约登记为 `simulated_trading.local_daily_match_qualification`；已接受决定的原键重放不跟随最新政策或发布重算，模拟资格不等于生产来源验收或实盘许可。

2026-10-29 QMT 日线状态：独立 `daily_status` 批次留存 native `suspendFlag`，缺失/未知不推正常，无 OHLC 不伪造价格。自报请求范围和返回行不证明完整覆盖；agent `collected_at` 与首次服务端 `created_at` 分开，供应商时钟未知。按归属、绑定、证券、日期和知识截止读取，逐批复验规范载荷/摘要/回执并重新核对启用状态；迟到批次不能凭较新写入时间覆盖较新采集，最新 unknown 不回退旧正常，已知冲突维持阻断。结果固定 unverified/unknown freshness 与两个 must-not 标记，不等于原 SDK/HTTP 响应、发布资格或交易许可。既有 quote/bar DTO 和摘要不变。

2026-10-29 日线初仓估值时间：精确价格来源的 `interval_end_at` 明确表示日线区间结束，原 `observed_at` 仅保留同值兼容；`source_observed_at` 未知仍为空，`local_known_at` 只取原始响应完整接收时刻。事实首次写入、发布可见时间和知识截止分别验证，不将本地响应或请求时间改称供应商时间。初仓 reader 只接受显式 `daily_interval_end` 政策，期限从区间结束起算；缺配置、旧政策、来源/日期不符及超出截止点均阻断。供应商可用时间若已知不得晚于本地获知，未知仍为空。新 daily mark 载荷绑定三类时钟及政策证据，严格拒绝缺字段、未知 basis 和混合载荷；旧 mark v1 JSON/哈希及原 receipt 回读保持。该变更不默认接线 writer、不改 fill event v1，也不授予真实成交或券商执行资格。

2026-10-29 涨跌停受限发布：专属 `price-limit:<request-scope-hash>` 指针绑定一个明确 provider ID/name、证券和有效交易日，不跨日跨源查找替代值。`reference_published` / `reference_superseded` 与普通发布状态分离；current、历史 cutoff 和精确编号读取全部保持 `must_not_use_for_decision=True`、`must_not_execute=True`、`freshness=unknown`。源观察/可用/发布时间及币种未知仍为空，不把本地响应完成、首次记录或发布时钟改称源时间，不借用 Calendar TTL 或引入默认 TTL。一次 coverage 只表示本请求的一条事实。

读取须重放原始响应、核对独立 body/封装/事实行/快照摘要及完整成员，并验证首次发布和原回滚事实对应的 Audit/outbox。历史选择先验证事件前驱连续、严格时序和最终 pointer 身份，再解析 cutoff；回滚不改首次发布时间，`visible_from` 返回本次实际指针转移时刻。精确编号回读标为 `exact_identity`，不冒称当时的 current；查询截止不进入内容封印，也不返回未来转移信息。所有管理入口逐次验证真实 Session 与独立 `publish_price_limit` 权限；确认固定原预览期限、actor、原件和 CAS，审计或 outbox 失败全部回滚。配置整体停用、缺失或歧义时，current/history/exact 管理读取均明确阻断；历史旧版本可核验但不能凭停用版本执行新激活，回滚须匹配当前启用配置。此入口不授予普通账户下单资格，独立合同为 `data_center.price_limit_reference_publication`。

2026-10-28 精确价格来源读回：`get_published_price_bar_source` 沿用 `data_center.publication_gated_reads`，先核当前发布、策略、完整成员与事实及 freshness，再按指定证券/交易日的成员 PK 读取 ORM Decimal。只读核对原 manifest、唯一目标 RawAudit、请求范围和现有响应引用，重放保留的原始 HTTP body 与价格、成交量和成交额精确对照；缺失、歧义、内容漂移和知识截止点之后的证据阻断，不回退旧浮点序列。`available_at` 明示 `local_response_body_completion`，表示本地完整接收时刻；供应商发布时间未知仍为空，行情观察与发布时刻分别保留。原始 body、响应封装和事实行摘要分别核对；脱敏后的规范响应可用于原审计用途，但不能冒充此读口要求的原始字节。结果仅提供可核验价格来源，具体用途、成交、结算和自动执行资格仍由调用方相应合同判定，不新增默认授权。

2026-10-28 价格行元数据透传：原公开行情序列在既有键值之外保留 `PriceBar` 实体中保存/映射的 `adjustment` 与 `ingested_run_id`，空批次仍为空串。原 float 数值、时间字段、排序、参数及 Publication/知识截止点门禁不变。复权标记只是现有字段值，不能证明历史采集准确；批次编号不是逐行 Raw/Publication 绑定证明。`fetched_at` 不改作源可用时间，也不补造观测时间、单位或执行资格。该兼容扩展登记在原 `data_center.publication_gated_reads` 合同。

2026-10-28 Alpha 缓存源日期完整性：Qlib 与 Cache 读取同一缓存表，必须在评分数量截断、代码去重和宽池成分裁剪前检查整份缓存的源日期。可信 header 须为纯日期且满足源日期不晚于缓存计划日、缓存计划日不晚于请求日；行日期缺失可沿用 header，显式日期无效或与 header 冲突时整份缓存返回源级阻断，禁止覆盖日期或删行后继续使用该份缓存。合法旧 header 与旧行日期保持；前推计划日不要求原行计划日相等，也不刷新源时间。宽池沿原候选顺序继续尝试完整缓存，registry 继续尝试独立来源；独立合格结果保留原选择与时效规则，全部不可用时保留明确日期阻断。真实推荐消费者不得再经候选评分绕过该限制。该事项扩展既有 `alpha.qlib_prediction_source_freshness`，不改数值评分、范围定义、时效阈值、推理调度或存储。

2026-10-28 决策修复的事实与发布资格：报价、日线同步结果为 success/noop 且 publication_id/version/hash 严格全部为空时，报告保留原同步状态、数量、run/ingested_run、来源引用及观测/抓取时间；以 quote_publication_unavailable、price_publication_unavailable 单独说明发布资格缺失。真实 freshness 与原阻断原因保持，报价顶层及 contract、价格明细均继续禁止决策。修复父审计使用既有汇总：仍有其他失败则 failed，仅剩资格缺口则 partial。残缺或空字符串发布身份、必需审计写入失败继续失败，完整身份仍走原严格审计。此路径不自动发布或激活 current。严格 HTTP 请求仍为 409，非严格请求为 200，二者均保留报告；CLI 先输出完整 JSON，再按 strict 抛出阻断。SDK 的 ConflictError.response 保留 HTTP 报告，MCP 继续沿用既有 SDK 调用及错误处理。

2026-10-28 最新行情读取截止点：源观测时间和抓取时间均不得晚于本次读取截止点，等于截止点仍按已有新鲜度和来源门禁判断。缺失抓取时间或抓取早于观测仍保留原有来源阻断优先级；未来时间不得因年龄被截为零而获得决策资格，也不得被最近完整交易日豁免。响应保留真实观测与抓取时间，决策就绪检查传播阻断，统一价格读取继续尝试既有合格收盘价降级；全部来源不可用时保持无可用价格。该修复复用 `data_center.latest_quote` 合同，不刷新、回填或改写来源证据。

2026-10-28 发布质量审计来源：价格、报价和宏观同步将已发布记录的 `selected_source` 交给质量审计，不能用数据商展示名代替事实来源键。质量记录器仍重新读取发布及成员，并核对来源一致性；展示名含空格或与事实来源不同，不应使合格发布在质量审计阶段回滚。采集和发布审计保留各自原有数据商标识，原件、事务、当前权限、发布时间和用途门禁不变。对应回归登记在既有 `data_center.publication_writer_atomicity`，本修复不等于 M1 实际验收通过。

2026-10-27 M1 日终收盘预览：普通账户巡检可显式选择 `reference_price_basis=published_close`，默认仍为 `market`。模拟交易组装固定选择 `m1-rebalance-reference` 发布键，HTTP 不接受发布键或知识截止点。日终模式只读已发布的最近完整交易日成员，统一使用预览截止点核对发布、观测和获取时间；证券、交易日、来源、覆盖或发布证据缺失时返回明确阻断，不回退市场报价或裸事实。多证券必须来自同一发布身份；价格与来源引用一起进入计划。日终参考不代表可成交报价，不允许自动创建交易提案，账户、数量、费用和风险门禁保持。TUI 显示所选口径、基准日与来源时间，响应口径不匹配时隐藏计划；开发合成来源测试不构成账户 613 真实来源或普通用户验收。

2026-10-27 独立日线发布：受审计的价格同步由可信组装代码显式选择发布键，默认仍为 `current`，请求 DTO 和 HTTP 输入不接收任意发布键。返回证券必须等于请求经既有规则规范化后的代码，日期必须在请求范围内且不得重复；非价格实体、错误证券、越界或重复日期在事实及发布写入前拒绝，并沿用失败采集审计。独立键使用已有发布与事实版本保护，不能缩小或改写全市场 `current` 的成员和已引用事实；生成发布记录不自动激活读取指针，激活仍走既有独立门禁。此能力不自动赋予单证券数据当前用途资格，不取代完整范围、正式日历、新鲜度、原件来源或 M1 用户验收；同证券同日的隔离回归登记在既有 `data_center.publication_writer_atomicity`。

2026-10-27 费用材料编号恢复：重开页面可使用原预览的公开材料 UUID 在既有 head 入口只读定位原请求。仓储在当前 owner、账户和成交范围内校验不可变材料及事件绑定；同时提供原请求编号时两者必须匹配。材料存在但无入账回执仍为 `partial`，策略或令牌过期不改变历史回读资格。读取不更新材料时钟、不生成新请求、不授予执行权；页面显示的恢复编号不代替权限。既有费用绩效 as-of 合同增加精确材料回执与无回执反例。

2026-10-27 移动止损峰值观察：更新必须核对原峰值、源观测时间、有效规则、未关闭持仓及所有者范围，只更新峰值和观察时钟等既定观察字段。陈旧快照或并发状态变化返回不可用并要求重新读取，不继续发布旧峰值的触发结论。源时间不能倒退，写入时间不能替代源时间，价格不得静默舍入到存储精度。该路径仍仅作观察，不构成自动卖出或普通模拟成交资格；登记扩展既有 `account.legacy_automated_exit_price_observation`。

2026-10-27 费用更正确认：真实登录会话预览的确认期限固定为原材料 `stored_at + SESSION_COOKIE_AGE`，同键重读、会话续期和请求时间不能刷新材料时钟。确认在锁内核对当前数据库会话、用户认证摘要、账户权限、材料及原修订，入账后外层事务提交前再次核对令牌与实际会话期限；超期回滚。令牌过期不阻止当前所有者以原请求编号只读查询已完成回执。带编号的 head 只有找到真实回执才返回 `outcome=success`，未找到返回 `partial`，不能解释为未入账；普通 head 读取仍返回已验证版本。

2026-10-27 费用更正版本回读：owner 范围的 head 使用同一已验证完整账本、账户与主体锁以及带时区 `as_of`；未来事件、断链或未知金融事实必须阻断，不能变成版本 0。原请求编号可定位历史回执，策略停用后仍允许当前所有者读取已完成记录。未找到回执和存储不可用都不能证明未入账；写入结果不确定时保留原编号回读，不自动生成新请求。head 的本地读取时间不刷新材料源观测时间，不授予来源或执行资格，登记扩展既有费用绩效 as-of 合同。

2026-10-27 模拟账本仓储职责收敛：成交所有者范围读取和日净值费用更正投影迁至同 App 的专属读取仓储，既有 facade、构造注入及公开签名保留。current 合同同时检查 facade 接线和实际实现位置；费用更正的知识截止点、原净值、覆盖水位及未知指标语义不变，原子成交与日净值写入的锁和快照检查保持。该调整不改变当前数据资格或生产启用状态。

2026-10-27 全市场 Tushare quote 原件：一次 `daily(trade_date=...)` 响应在事务外获取并校验完整冻结范围，随后在短事务内签发真实父采集身份、留存一份安全 RawPayload。每个事实写入批次继续签发独立子身份，RawAudit 与事实同时绑定父采集引用，避免多个批次撞审计幂等键。供应商健康只记录实际采集一次，响应完成时间不替代交易日收盘观测时间。留存失败、身份或范围不一致不得退回无原件路径。候选 staging 在自己的事务内重读原件及关联，拒绝混合、缺失或错绑来源；完整范围、显式排除及原发布资格不变。旧的无 capture 候选仍按原合同处理，不补造历史原件。

2026-10-27 全市场行情响应身份：Tushare 日线返回同一请求证券的重复行时，以 `TUSHARE_DUPLICATE_QUOTE_ROW` 拒绝整次读取；完全相同、数值冲突和首行不能解析的重复都不能通过字典覆盖消失。检测在报价行解析之前进行，完整请求范围与单次全市场请求保持，范围外证券仍按原合同过滤。该检查不改变源观测时间、数值单位或当前用途资格，登记在既有 `data_center.tushare_full_market_empty_response`。

2026-10-27 单证券 Tushare quote 留存：精确请求在网络访问前绑定实际证券、交易日及provider，网络访问保持在数据库事务外；既有短UOW内先签发run，再留存同次响应、写入事实及审计。RawAudit引用安全封装payload_hash，原body摘要与含run的记录摘要不混用；响应与引用漂移或留存失败必须在事实/发布前阻断。响应完成时间仅是本地获得原件的时间，历史日线的观测日、最近已收盘交易日及原Publication政策保持。相同参数并发的capture归属各自返回值，不用共享最近响应缓存。此路径不为旧事实补造原件，不收缩全市场current范围，不因原件存在就取得决策或执行资格；登记扩展既有 `data_center.publication_writer_atomicity`。

2026-10-26 M1 普通用户预览：既有 `simulated_trading.readonly_rebalance_preview` 逐次核对风险版本与实时读取的账户、owner 专属策略和仓位规则来源；缺失、失效、撤销或来源变化时继续阻断 BUY。普通巡检先将账户真实 User 映射到独立 Profile，未经授权的策略不得进入报告；assignment 不构成共享授权。风险敞口合计已持有市值、未成交 BUY 的剩余限价本金及本次建议金额，并以已知费用扣减后的权益作分母；未结算 SELL 不提前释放敞口，未知本金或费用不能补零。版本发布留证时间、账本读取时间仍不替代行情观测时间，发布/撤销仅写风险与审计记录，不写金融账本或授权下单。

2026-10-26 M1 风险版本：`risk_center.m1_rebalance_policy_qualification` 使用显式带时区截止点，逐次核对账户归属、账户/策略/仓位规则来源、有效期和撤销事件。`known_at` 仅表示本地发布留证时间，不能替代供应商观测时间、旧策略风险版本或历史生效时间。缺失风险值保持未知；声明“不适用”不能移除已配置上限。该资格只服务调仓预览的风险判断，来源当前用途资格、普通用户实测和下单授权仍分别校验。

2026-10-26 模拟费用更正：`simulated_trading.fee_correction_effective_performance_as_of` 登记原成交、差额入账和有效绩效的时间边界。原成交费用与滑点不可改，更正仅在实际 `posted_at` 后进入有效历史；日净值须有匹配的更正 revision/prefix watermark 才能发布已知绩效。缺失历史、费用或覆盖证据时返回 null 与稳定原因，不能回退原缓存或零值。当前绩效缓存任务仅接受配置时区的当日，历史查询仍走显式只读 `as_of`。这些本地账本时间不替代行情源观测时间，也不授予交易资格。

2026-10-16 A 股 v2 候选评估登记 `risk_center.a_share_execution_submission_v2`：阶段及盘口与嵌套市场证据共享真实源时间窗，规则/市场均从同一账户和知识截止点读取；缺少 v2 来源不回退至 v1，不用计算时刻刷新旧事实。新的外层 hash 不替换嵌套 v1 hash，也不构成下单授权。候选算法与 Application 的本地通过不能替代 Agent、可信 Provider 和正式发布验收。

独立 Agent v2 校验器在服务端截止点和本地提交时重验源窗口、阶段及价格范围；共享算法由 `scripts/build_qmt_price_submission_projection.py` 生成，Consistency Check 运行 `--check` 拒绝字节漂移。心跳中声明的 schema 能力按每次已接收心跳替换，缺失时清空；它只说明所声明的解析能力，不能证明源新鲜、当前权限或执行就绪。

## 目标

ASH-05 持仓披露资料核对只消费 Data Center 已验证的当前财务发布成员，并保留
证券、报告期、报告日期、来源公告/可用/抓取时间与原件身份。`as_of` 仅表示本次
读取时间，不能填充任何缺失源时间。当前发布不代表全部公告、修订或公司行为历史；
最多 20 条指标也不等于 20 份公告。非空结果仍为局部参考，始终发布
`must_not_use_for_decision=true`、`must_not_execute=true`、freshness/reliability
以及覆盖说明。账户无权、未持有证券、未知来源资格或资料损坏必须阻断；重复读取
不得隐式刷新事实、修改账本、生成订单或派发事件。公司行为生效/到账与修订关系
未由该来源证明时不得推断。

模拟费用更正预览复用 `simulated_trading.fee_correction_effective_performance_as_of`：在账户锁内读取完整已验证历史，再保存并验证原材料。同一请求保留原 revision/前序，过时绑定不得跟随最新 head 重绑；已完成请求仅在原材料与入账事件的来源绑定一致时返回原回执。预览的 `as_of`、`stored_at` 与 `verified_at` 分别表示本地读取、保存和验证时间，不能覆盖 `source_observed_at`，也不代表材料经券商认证或更正已入账。预览失败回滚新增材料，实际更正仍在确认时重验来源、权限和版本。

费用更正恢复读取继续使用同一合同：在默认数据库的账户锁内一致读取材料、精确事件和当前政策。没有事件、确认超时或显示分页都不能证明原请求未入账；损坏材料返回未知并阻止同成交另建材料。仅通过原始身份与内容验证的未决材料，才可因严格更新的账户政策版本标为失效；同值保存不构成失效，历史已入账回执按原证据验证。恢复预览沿用原字节、来源时钟、保存时刻、revision、前序及确认期限；新传输请求键只绑定当前会话的确认令牌，实际入账键由原材料绑定解析，不由客户端覆盖，也不将恢复时间当作新的来源观察时间。

2026-10-25 估值工作流范围：内部完整仓库范围不受外部5000项请求上限影响，质量分子只绑定本次冻结代码；范围外旧事实和尾空格身份不得抬高覆盖率。`scope_sha256`是排序后规范化唯一代码集合摘要，不绑定处理顺序，仅绑定本次响应，不为既有日期快照补造持久化范围/PIT身份；源码中的源日期及原freshness门保持。canonical处理计数含未变更重放，不能据同步outcome、请求时刻或新摘要宣称源已刷新、current Publication可用或可决策。质量阶段的operation成功只证明快照评估完成，证券有效性仍看valid/coverage/gate字段。登记见`equity.valuation_frozen_workflow_scope`，实际生产发布及来源资格另行验收。

2026-09-19 补充：模型原始行情参考必须排除前复权/后复权记录；网关复权标记和成交量单位应传递至 canonical 存储，不能以 none 默认值掩盖调整口径。Alpha 定时入口遇到明确数据阻断应停止投递子推理。旧库错标记录不随代码自动改写。

所有带有 `current`、`latest`、`realtime`、`summary` 语义的数据面，都必须证明“源数据仍在允许的新鲜度窗口内”，不能仅因为数据库查询返回了最新一行就宣称数据当前可用。

机器真源为 `governance/current_data_contracts.json`，自动检查入口为：

```bash
python scripts/check_current_data_contracts.py
pytest tests/unit/ci/test_check_current_data_contracts.py -q
```

该检查已接入 `.github/workflows/consistency-check.yml`。

2026-11-01 Alpha 候选回退：开放状态和有效窗口仅描述候选生命周期，创建/修改时刻不得充当市场观测时间。现有候选没有可核实的市场来源与当前用途资格，回退读取因此发布 `alpha_candidate_source_unqualified`、`observed_at=null`、`freshness_status=unknown` 和明确禁止决策，评分保持中性。该阻断逐证券传至推荐和保存快照；合格主评分仍独立使用，主评分的既有明确阻断继续优先，不能用候选绕过。登记扩展原 `decision_rhythm.feature_freshness`。

## 五条不可破坏的语义

财务显式时点入口 `get_financial_facts_for_decision_at` /
`get_published_financial_facts_for_decision_at` 要求 aware `decision_at`，拒绝未来截止点；
同一瞬时规范化为 UTC，报告期上界取该瞬时的上海日期。原日期入口继续使用上海午夜。
发布入口仍依赖原 Publication gate 与精确成员，不因非空结果或开盘时点扩大资格。
该读取能力不激活 C2，不推导供应商源时间或使用业务常量补造日历开盘时间。

多证券股票池的 published 读取可展示已验证发布中的局部估值缺失：仅接受
`equity.valuation.fact` / `valuation_source_data_unavailable`，按真实 master 解析结果
绑定请求代码、canonical asset、发布身份与范围，保留完整请求分母、逐行限制及原始源时钟。
受限池发布 `outcome=partial` 和 `must_not_use_for_decision=true`；缺失 PE/PB 为 null，
均值必须覆盖完整请求分母才可输出。财务缺失、未知阻断原因、身份或全局完整性异常仍阻断全池。
全池阻断时逐资产受限数量未知则为 null，不能补零。SDK 完整 payload 保留池级证据，
旧裸列表在 published 资料受限或资格未知时明确拒绝并提示改读完整 payload。
本读取合同不改变发布策略、Provider 资格或单标研究财务 partial 的原有边界。

研究聚合 `mcp.equity_research_snapshot` 同时发布 owner 原始 `status` 与规范化
`outcome`：完整读取为 `success`，可选材料缺失为 `partial`，受阻、身份未解析、
未知结果状态或明确禁止决策为 `blocked`。HTTP 200 只证明传输成功；此附加字段
保留分区、可靠性、限制与源时间，不改变真实数据就绪度、研究或执行资格。
对应 HTTP/TUI 消费测试只供给读取端口及名称端口，真实走既有视图和执行器，
不是 Publication、四项就绪度或浏览器主任务验收。

单标的研究在读取各分区前核对已解析的证券身份。主表类型为期货或债券，
但全称或简称含独立的 ETF 标识时，保留原始身份和全局就绪度，返回
`equity_identity_type_conflict`。HTTP、SDK 和 MCP 使用既有受阻结果结构，
`stock_code` 为空，`sections` 为空，`must_not_use_for_decision` 为真。
TUI 保留名称与代码以便核对交易所上市资料，资产类型显示为待核验，隐藏估值跳转。
此检查不改写主表，也不根据名称认定产品类型。
正常跳转由 `tui_research_navigation.py` 校验调用方提供的估值目标与路径参数。

行情、价格、估值和财务分区还须检查每条记录。即使发布层允许部分返回，
记录或其直接质量信息明确禁止使用、存在冲突或已过期时，分区和整体均须阻断，
保留原始数据及原因，研究首屏提示受限原因。带有 `dataset_key` 的已发布记录
须有可辨识的自身来源，不能用发布层的来源填补缺失。原件内嵌审计材料的用途限制
仍由对应的证据契约解释，不递归套用到已核验的事实。合法的部分覆盖继续按
`partial` 展示，不计为 L1 必需字段完整覆盖。此项不授予新的发布、决策或交易资格。

同一研究快照的 `capabilities` 按行情研究、技术评分、财务估值、计划计算和下单
说明用途。`evidence_sections` 仅列本快照检查的材料，不代表算法完整依赖。
行情的 `observation_only` 需要明确的 Publication 允许标志、发布身份和本证券实际行情；
它只允许查看资料，不授予决策或执行资格。明确局部材料缺失不抹掉独立行情说明；
身份、strict readiness、范围或未知完整性错误仍阻断。技术评分及财务估值最高为
`not_evaluated`，不能因一根 bar、非空财务、PE/PB 未知或估值返回 success 而称可用。
账户计划与下单由相应用途检查，本快照保持未评估。新增说明不改原根级限制、源时钟、
覆盖分母或已发布记录，不触发刷新。旧调用方可忽略附加字段，旧手工构造结果不补造资格。

财务公告范围发现 v2 以两份响应共同的知识截止点选择最新已可用公告，不能让尚不可用的最新行遮蔽旧的已可用公告。
缺失/占位日期隔离并保留原文；全集逐资产分类，`partial` 不具有完整财务刷新能力。范围 eligible 不等于财务事实 fresh，
不得绕过 Publication 的 freshness 与独立授权。登记见 `data_center.financial_scope_latest_available`。

Alpha Qlib 推理缓存必须按 `asof_date` 核对请求交易日；旧源日期仅可写为
`degraded`，发布 `must_not_use_for_decision=true` 和 `qlib_source_data_stale`，
并跳过下游推荐刷新。每日行情额度耗尽直接返回阻断且零写入，不改变旧评分时间。

Qlib 系统读取、调度查重和失败回填按系统所有者、模型版本与账户池范围查找。个人上传仅通过有身份的 Cache 查询读取。账户池缺失时，宽池来源限于未绑定账户池的系统评分，先过滤再限量。回填前校验整批源日期，不得用截断或裁剪隐藏冲突。不可用记录不参与复用，旧源回填保留降级标记和原始日期。只读与回填的反例登记在 `alpha.qlib_prediction_source_freshness`。

回填记录如声明任一来源日期，须同时给出标准日期格式的来源计划日和来源观测日。观测日与评分头一致且不晚于来源计划日。来源计划日须早于目标日，只有明确记录从通用池裁剪至账户池时允许同日。冲突返回 `alpha_cache_fallback_date_invalid`，宽池查询可继续尝试其他合格来源。仅标注前推模式、没有两项日期的旧降级行保留展示和对账，不能作为下一次回填来源。调度查重与新回填都跳过已前推的副本。日期一致不能证明原始归属。

冷启动查重和覆盖只匹配系统通用记录。写入前校验整批日期，冲突时保留原记录并报告跳过原因。

个人评分保留期间，Alpha 通过 `PROTECT` 阻止单独或批量硬删除上传用户，避免空归属把个人记录变成系统评分。此约束适用于没有模拟交易账户的导入用户，不影响停用账户。迁移 `alpha.0007` 不改写历史行。既有空归属记录不能据此推断来源，仍须按原件核对。回退到旧版前应暂停涉及个人评分的用户硬删除，以免旧逻辑再次清空归属。

账户池评分在截断前核对完整成分、账户池标识、展示名称、计划日和指标快照中的范围字段。历史核对、读取、调度查重和回填使用同一范围检查。精确查询遇到冲突返回 `alpha_cache_scope_mismatch`，隐藏原始账户池和指标，并禁止用于决策。宽池查询可继续查找独立合格来源。回填保留来源和观测日期，由目标账户池提供范围字段。同日可用评分遇到明确禁止决策、决策禁用字段类型错误或非对象指标快照时，不得跳过刷新。旧记录缺少快照或该字段时沿用原有查重规则。

系统通用上传与账户池写入各自匹配范围，历史对账按同一范围跨页检查重复系统目标。个人唯一键已被其他范围占用时预览与提交均拒绝。写入前拒绝指标快照和目标范围冲突的记录。

历史核对在已授权的只读离线快照上按计划交易日执行 `python manage.py reconcile_alpha_score_cache --trade-date YYYY-MM-DD --limit 100`。每页 1–500 条，按主键递增。保持快照与交易日不变，按 `next_after_id` 传入 `--after-id`，直至 `has_more=false`。逐页汇总 `scanned = personal + system` 并与冻结分母核对。同一行可有多个原因，按行号复核，不累加原因数当作异常行数。

返回值只表示本页的核查结果。`empty` 表示没有记录，`no_findings` 表示本页已查条件没有异常，`review` 表示需要复核。退出码零只说明命令执行完成。历史前推记录的日期不能证明原始模型和上传者，统一标为 `fallback_origin_unverified`。未保留所有者的归档摘要、已删除或覆盖的原行不能从现表还原。需另取保留的原始快照和任务回执，不据此自动修正、清理或授予决策资格。

1. **排序最新不等于当前可用**：`get_latest()` 之后必须执行 freshness/reliability 判断。
2. **源观测时间不可变**：`snapshot_at`、`observed_at`、`bar_date`、`as_of` 必须来自源数据；不得用请求时间或计算时间覆盖。
3. **过期结果不能截断 failover**：provider 返回非空但已过期时，组合数据源必须继续尝试后续来源。
4. **降级必须显式**：历史收盘、代理值和不完整数据必须发布明确的 freshness/source/fallback 状态。
5. **决策输出必须失败关闭**：数据不可靠时发布 `must_not_use_for_decision=true` 和稳定的 `blocked_reason`，不得继续生成确定性建议。

日频 A 股 quote/price/valuation 的自然小时预算到期后，只允许在所有 Publication member 都精确绑定最近已收盘交易日时标记为 `latest_completed_session`；quote 只在盘后、开盘前或休市日沿用最近已收盘交易日，新的交易时段一旦完成便必须重新发布。报价和日线即使只查一只，也须先逐项核实整份发布的沪深北证券代码和同一中国市场日期，报价观测不得早于收盘，日线观测必须为该日收盘时刻。超出日历查询窗口或成员不符时直接保留过期阻断，不发起日历查询。其余候选仍须通过最近已完成交易日校验，缺少日历时保持阻断。有效期内的盘中报价沿用原规则，执行用途不适用豁免。这不会改变源观测时间。全市场 current Publication 必须按冻结 universe 原子发布，单标的或中间批次同步只写 fact，不得缩小既有 current member 集合。

全市场任务的冻结分母同时绑定 universe refresh 报告、规范化代码集合及集合 SHA-256；数量或身份摘要不一致即以 `MARKET_UNIVERSE_SCOPE_INVALID` 失败关闭。Provider 缺行不构成停牌、未上市或退市证据；valuation seed 未完整覆盖冻结分母时发布 `CURRENT_VALUATION_SCOPE_INCOMPLETE`，保留缺失代码并禁止创建缩小范围的 current Publication。

生产预演也必须沿用完整 active universe 分母。`daily_basic` 等估值响应缺行时，即使缺失比例满足当前 Publication policy，也不能把这些证券转成 excluded 或继续测量缩小后的行情范围；容量预演以 `REHEARSAL_CAPACITY_VALUATION_SCOPE_INCOMPLETE` 阻断，并输出完整 active 代码集合、其 SHA-256、缺失代码和 requested/succeeded/failed/stored 统计。只有具备版本化、可校验的交易/上市状态证据合同后，才可将明确状态作为排除依据；provider 缺行和零值模式本身不构成该证据。

全市场刷新任务使用 `latest_closed_cn_market_session` 选择目标日：收盘后选择当日，盘中、开盘前和周末选择上一已收盘工作日。盘中触发不得因为实时决策函数返回 `None` 而跳过上一完整交易日的恢复；Publication 仍须通过完整范围、源观测日和事实证据检查后才能发布。

单股 published price 读取必须把 UTC 观测时间转换为中国市场日期后再限制 `end_date`，不得把中国收盘时刻截断为前一自然日。公开 API 只返回 Publication 的公开证据字段，以下划线开头的成员主键和内部快照状态不得序列化。Alpha 刷新提示应以更新且验证可用的 quote/price/valuation Publication 调和历史失败记录；恢复时间不晚于失败完成时间时仍保留告警。

## DATA-16 版本化证据边界

候选策略具有独立 `policy_version`，不可用同一版本改写决策字段；新的 `p2` 身份绑定
完整策略内容，Publication v2 同时绑定该身份和冻结成员证据。历史 v1 hash 字节与历史
查询语义保留。当前读取必须重新核对 active policy、完整 member 集合、实际事实行
内容、观测及可用时间和查询知识截止点，缺失或漂移发布稳定阻断原因。

`fact_content_hash` 是所有持久化事实字段的规范化行 SHA-256，不证明供应商原始响应。
兼容证据键 `payload_hash` 使用既有持久化哈希或原规范化 payload 回退规则；候选
price/quote/financial 策略保留这个兼容键并额外要求 `fact_content_hash`，不能据此声称
原始 HTTP body 留存已齐全。valuation 候选策略另行明确要求 `raw_payload_hash`、
`raw_payload_scope` 和 `source_record_id`；仅真实响应 bytes 的哈希和明确 body scope
可作为原始响应证据。共享 batch body 哈希不表示每个资产有独立响应体。
响应完成 UTC 只证明本系统此时已获得响应，不能作为供应商最早披露时间，也不得覆盖
vendor `observed_at`。未部署候选策略与代码前，不宣称生产 DATA-02 缺口已修复。

冻结成员的 natural key、source、source record、观测时间、兼容 payload hash、quality 和
revision 必须与实际事实行独立相符；持有正确行 SHA 也不能伪造这些身份字段。当前返回的
Publication 必须绑定请求的 dataset 与 publication key，否则以
`publication_scope_mismatch` 阻断。p2 的 selected source 来自所选事实的实际 vendor 集合，
不能使用逻辑 provider 名称替代 failover 后的来源。

完整 current 查询在同一数据库边界内读取元数据、策略、成员与事实。PostgreSQL 外层采用
repeatable-read/read-only；已有 repeatable-read 或 serializable 复用父快照。可写
read-committed 父事务先锁 dataset contract、相关 asset master/alias 或 indicator catalog，
再按 fact → policy → publication → member 顺序获取 SHARE 表锁，保护更新与缺失行插入。
每次锁等待不超过原调用方更严格的预算或 5 秒；最多 7 个锁，总等待上限 35 秒。超时或
deadlock 回滚嵌套 savepoint 并明确失败，锁持有至父事务结束。只读 read-committed 无法
提供完整快照时失败关闭；这些约束不改变历史查询访问。
snapshot helper 接受可选调用方 `lock_deadline`（monotonic 时间）；传入时，每个锁等待上限为剩余预算与更严格的调用方 `lock_timeout` 中较小者。未传入时保留原有逐锁预算。预算耗尽会回滚嵌套 savepoint、显式失败并恢复原 `lock_timeout`；此 helper 端口本身不规定任何 composition 是否以及如何共享该截止点。

Published equity analysis passes one monotonic 35-second deadline through the snapshots for all three dataset keys; each nested table-lock acquisition consumes the same remaining budget, so the wait allowance is not multiplied per dataset.

## 版本化登记内容

AUD-05 的 `config_center.active_public_snapshot_integrity` 约束当前配置读取：公开值与 secret ref
读取均须匹配 active profile 和有效的 canonical public snapshot hash，篡改/陈旧快照失败关闭，
不能回退为 superseded v13。full profile/revision hash 继续绑定完整已验证配置（含 secret ref
身份），public snapshot hash 仅覆盖公开投影；两者不得混用。配置 corrective activation 经
原子写入端口创建新 successor；该配置完整性门不替代市场数据 freshness 或真实 authority 验收。

2026-09-21 复核补强：secret 引用读取、active 配置验证和 patch 继承必须将完整持久值重算后
与 profile.content_hash 比较，并拒绝重复键或跨 profile 值。事务提交前锁定并再次核对旧值，
不能把已改动、缺失或额外插入的旧值重新封为合法 successor。最终写入端还核对新值完整哈希、
revision 前后哈希和 public projection/snapshot 一致性。多 active profile 或同 profile/version
多 snapshot 读取均失败关闭，不依靠排序选取一条；历史数据不随代码修复而改写。

每个当前数据面必须在 manifest 中登记：

- `id`：稳定、唯一的契约标识；
- `surface`：API、SDK、MCP 或内部服务入口；
- `source_files`：实现该语义的生产文件；
- `required_markers`：必须保留的观测时间、阻断与 failover 代码标记；
- `required_tests`：精确到测试函数的证据，并区分 stale/fresh/fallback/observation 等场景。

仅写测试文件名不算证据；检查器会解析 Python AST，确认函数真实存在。

## AST 时间戳洗白门禁

检查器会扫描 `apps/**/*.py`、`sdk/agomtradepro/**/*.py` 和 `sdk/agomtradepro_mcp/**/*.py`（排除 migrations/tests），当前拒绝三类高风险模式：

- 从 `bar/latest_bar/historical/close/nav/fact` 等历史变量构造 `RealtimePrice`，却使用 `timezone.now()` 或 `datetime.now()` 作为行情时间；
- 已包含 `trade_date/as_of/freshness/is_fallback/observed_at` 等来源元数据的 payload，又把 `timestamp` 设置成请求时刻。
- 当 `observed_at/snapshot_at/market_data_as_of` 缺失时，用 `timezone.now()`、`datetime.now()` 或 `date.today()` 补造源观测时间。

真实现货抓取在收到响应时以 `timezone.now()` 记录“抓取观测时间”是允许的，前提是值并非来自历史 bar 或旧 fact。

## 新数据面接入清单

ASH-08 的 `simulated_trading.trusted_rebalance_journey` 保存捕获时的完整模拟计划证据：原始来源时钟、manifest 与响应体的不同哈希、账户与目标快照、风险结果和费用/规则/日历版本。供应商可用或失效时间未知时继续为 `null`；本地 `admission_until` 仅是原来源资格器给出的接纳截止，不是供应商时钟。报价量纲来自已资格化的对应报价，不从账户币种补造。

历史或排序最新的计划可以供只读复核；当前家族头、尚未到期和可写权限也不授予执行资格。显式普通用户预览/确认仍走原报价、风险、费用、现金、数量与交易日门禁。持锁复核只读取数据库及保留参考原件，比对当前风险配置、账户原生约束、费用、规则、日历及分类/来源映射版本；实际成交后的现金或持仓变化不应被当成策略版本变化。分类仅允许本地读取时钟不同，原件哈希和源时钟保持原值。

合成端口与 Native PostgreSQL 组件通过不能替代真实当日来源及普通用户浏览器验收。无权、未知、到期或版本变化继续阻断；inactive staff 审批、正式 Evidence、自动下单与实盘边界保持原契约。

财务公告日或报告期不能合成精确源可用时间。Tushare/AKShare 的 date-only financial
结果保留日期且 `available_at=None`；历史 calendar backfill 的 Application 和直接
Repository 写入口发布 `FINANCIAL_SOURCE_TIMESTAMP_REQUIRED`，不修改事实行。
只读盘点中任一 missing/unresolved availability 均不可执行，完整抓取计数也不能
使发布主流程绕过该阻断。精确公告时间、原始响应哈希和历史来源修复另行验收。

正式财务策略一旦要求 `published_at`，候选选择、直接生成引用和冻结成员回读都必须核实
精确原生时刻。只读非空时间列不足以证明来源。按行核对提供方、公告日、报告期、指标、
修订与运输审计，重开财报及时间原件。日期级见证和 v3 日期写入不能为严格策略生成该时刻。
经原件复核的 v3 日期行仍可供有独立授权的批次验收，但精确时刻必须为空。
常规发布按原策略拒绝缺少 `published_at` 的候选，专批不能写入全市场 current。
没有精确契约时，保留日期事实和缺口。离线[四类数值对账](s6-rehearsal-recovery.md#四类发布对账中的停牌与缺数)
独立检查字段和精度，不能替代这些原件核验。

财务来源时间匹配契约只有在 owner approval 同时绑定精确 contract digest 集合时才能激活。
pending registry 必须保持 `contracts=[]`、`approval=null`；单独修改 status 或插入合约不能
形成授权。receipt SHA-256 只锚定审批原件内容，不证明签署人身份或当前 authority，生产启用仍须
独立核对真实 owner、receipt 和授权时效。`approved_at` 使用秒精度 canonical UTC-Z；更高精度或
带 offset 的表示必须在登记前规范化，不能让同一审批瞬间产生多个治理编码。

provider-specific matcher 必须以完整 contract identity（provider、contract id、contract version、
contract SHA-256）登记和解析。`parser_version` 只是受 contract digest 约束的实现字段，不能单独作为
matcher 路由键，也不能提供 parser-only fallback；未精确登记的 contract 必须失败关闭。

QMT 整体桥登记为 `data_center.qmt_bridge_observations`：源时间在重试时保持不变，VPS 仅接收授权标的，stale 快照不能截断备用源；批次落库不等同于全 universe current Publication 激活。

ASH-02 的 `data_center.exchange_calendar_reference` 登记精确日历快照的知识时间及能力边界，
不声明 current/fresh。`first_seen_at` 是本机完整收到响应，`recorded_at` 是首次写入事实；
两者均不晚于查询 `known_at`，重试不能刷新。上游发布时间没有明确来源时保留空值。
快照返回 `publication_status=unpublished`、两个不可用于决策/执行标记及
`exchange_calendar_unpublished_reference`；这些派生标记不改变原事实摘要。后续开市日只在
完整明确的自然日覆盖范围内查找，范围不足必须阻断，不能用周末算术、跨交易所日历或
最新一行补出执行证据。正式 Publication 引用及普通模拟消费者的接线另行验收。

候选模拟成交 V2 的身份 reader 必须按明确证券/资产和知识截止点提供原 snapshot/mapping 引用、
来源 exchange 与规则 market/board，以及独立来源时钟和明确半开有效窗。来源禁止标记、未知
observation/availability、未来知识或到期均阻断；本地 response completion 不能替代上游时间，
且已含事实的原响应不得早于该事实的可获得时间。真实 Data Center 参考快照仍为 True/None，
没有默认生产身份或用途资格 adapter。幂等重放和 pending scope 按原已保存证据核验，不能用
今日映射改写历史交易所；该候选合同及合成测试不授予参考数据执行资格。

### 首次 BUY 创建持仓的初始估值

`simulated_trading.first_buy_initial_position_mark` 只约束首次 BUY fill 为一个尚不存在的模拟持仓建立估值时的本地消费者行为。消费者要求独立、类型化的当前 mark proof，并将其精确绑定到五项证券身份；mark 的 `read_at` 是这次估值的知识截止点，真实成交价仍来自 fill 事件。`source_observed_at`、可空的 `source_available_at`、publication 时钟、读取时钟和策略有效期保持各自含义；未知的 `source_available_at` 继续为空，不能用请求、读取、发布或成交时间补造。

默认没有 `InitialPositionMarkReader` 接线；缺少 reader 或缺少可用 mark 时阻断首次建仓。已有持仓的未知估值不由此路径修复。已保存的精确成交回放使用封存回执，不重读 mark 或当前时钟。V2 回执把 mark 证明与成交经济数据分别封存，readback 校验身份和摘要绑定。

独立的 `build_published_initial_position_mark_reader` 显式组合已发布日历、current-reference classification 和逐行精确价格来源。它要求 Config Center 中的 `config_center.market.simulated_initial_position_mark_policy` 已明确激活，前后读取同一时点的配置并保留 profile/snapshot 版本、hash 和生效时间；没有默认策略值，也不自动接入成交仓储。策略绑定初仓估值用途、来源、publication key、资产类型范围和观测起算 TTL，不继承 M1 参考价资格。日历必须覆盖读取当地日期，盘中采用最近已收盘交易日；收盘后当日价格未发布则阻断，不退回前日。

该 builder 的日历读口显式使用 `read_current_exchange_calendar_reference`，使首仓 mark 能在 Fill 已持有账户锁的唯一 default 外层事务内读取。无外层事务时仍由日历组合口自持事务；嵌套事务、错误别名及原件/审计不完整继续拒绝。普通日历管理读口及其事务所有权规则保持原合同。

公开价格来源保留真实 `publication_as_of`，并验证不晚于发布时间；本地响应完成时间仅证明已知性，不能填入供应商 `source_available_at`。本登记不证明真实供应商现场可用、历史 PIT、盘中可成交状态或券商执行资格；持久 producer 及默认业务接线仍须按原 G2C 另行完成。


`data_center.formal_calendar_current_pointer_contract` 登记后续正式日历的纯契约切片。
TTL 从原始响应的 `first_seen_at` 计算，未知的供应商 observation/availability/publication
时间继续为空；新发布时钟不能刷新响应年龄。当前读取只接受精确指针的 `PUBLISHED`
结果，不重建历史指针；pointer 更新时间必须与该次发布时刻一致，且配置、事实及指针
均已在查询截止点被系统知悉。向前发布时钟必须严格晚于旧指针，重放则保留原时间及
原操作者身份。成员行及 publication 行的存储 ID 不在既有证据编码内，数据库分配 ID 后
仍比较其余全部值，而非只比较摘要字符串。本登记仅证明 Domain/Application 合同，
Infrastructure 原子写入、Audit 完整性、路由和模拟消费者须分别验收；返回值继续
`must_not_execute=True`，不构成源观测新鲜性、盘中状态或券商执行许可。

新增任何当前数据读取时，按顺序完成：

1. 在 Domain/DTO 中定义 observation 与 freshness 约束；
2. 在 provider/failover 层区分 missing、stale、fresh；
3. 在 API/SDK/MCP 输出 observation 和决策阻断字段；
4. 写 fresh、stale、fallback、未来时间/naive 时间边界测试；
5. 更新 `governance/current_data_contracts.json`；
6. 运行本门禁、相关回归、mypy 和架构检查。

ASH-05 的 `simulated_trading.corporate_action_price_basis_and_nav` 要求公司行动账户的持仓重估只接受明确 `PriceAdjustment.NONE` 的已发布日线或其他有等价证明的价格。当前实时 `QuoteResponse` 未携带复权基准，不能由“最新价”字样推成未复权；它仍可供一般报价读取，账户估值会优先回退到合格的已发布未复权收盘；若没有该收盘则阻断。历史收盘同日有复权与未复权行时只选明确未复权行；旧裸数值批量入口遇到已有公司行动账本的账户也阻断。账户锁内以现金、持仓市值和该账户未结现金应收计算总值；权益日增加应收，到账日转为现金，不得形成第二笔收益。此登记只证明指定重估链路，其他现金/交易写入口及真实报价来源资格仍须独立验收。

现行当前引用成交结算与本地订单撮合在同账户锁和数据库别名下读取净现金应收，并把它计入成交后总资产。本地撮合的前置账户快照校验使用相同余额与口径，避免守卫和写入不一致。账户摘要与概览通过账户仓储读取应收，和价格刷新后的净值一致；应收无效时明确阻断。对应组件金样本只覆盖这两条成交路径与摘要读侧，费用更正暂对公司行动历史 fail closed，其他历史兼容入口和日终时序仍需独立验收。

## 现有受管数据面

实盘订单的创建、审批、领取和提交确认在持有账户绑定锁时，通过 Data Center 的
`get_execution_quote` 读取该证券的执行发布，按源时钟有效期与账户当前允许的限价偏离复核。
缺少执行发布、报价到期或偏离超限时，该节点不能推进。对应回归登记在
`broker_execution.live_order_quote`。正式执行还须通过订单 Evidence 授权。

受管数据面数量以当前 manifest 为准，覆盖：

- Realtime 市场概况、轮询副作用、板块表现与缓存榜单；
- Data Center 最新报价、统一价格、日线收盘/基金净值 failover 与市场温度计；
- Regime 当前状态、缓存行动建议、Core 决策上下文与 Terminal/SDK/MCP 传播；
- Sentiment 当前状态及 Fund/Asset Analysis 消费者；
- Valuation 当前价格 fallback；
- Account 最新汇率、隐式换算与组合币种配置；
- Hedge 最新快照、Rotation 最新信号；
- Equity 分时备用源校验；
- Decision Rhythm 特征快照与统一推荐；
- Pulse 当前快照。
- TUI 操作者市场上下文对宏观象限、政策截面和 Pulse 时效结论的忠实呈现。
- Active A-share quote/price/valuation/financial 的全 universe current Publication、完成交易日语义、真实 report-date availability 修复和失败关闭的 provider 批次刷新。
- 决策运行门的三项严格预检、候选绑定 compare-and-set 激活、激活后复验与失败自动 re-block；禁止以裸 `active` 状态写入替代该流程。

受管范围应随新的决策数据面增加，只能扩展，不能静默删除。

### ASH-05 逐证券公告 proof 的当前复核

多证券官方抓取先完成全部候选列表及原文，再逐证券末次复核列表，绑定共同的验证与持久化时钟。事实、覆盖证明及每只证券的 Audit/Outbox 使用同一数据库别名和外层事务；任一证券、审计写入或提交前校验失败时整批回滚。单证券沿用一项批次入口。内部 lease 仍最多 60 秒且为半开区间，采集耗时不能延长有效期；提交前再次核对当前授权与时钟，失败不留下部分证券的数据库证明。原文可保留作诊断，不能凭文件存在宣称覆盖完整。此改动不证明当前生产窗口或普通账户入账资格。

调仓计划封存的公告窗口只证明其原始 `recorded_at` 截止点。普通精确读取在较晚时刻仍返回 `UNKNOWN`，不得因读到最新 proof 就宣称当前完整。显式复核先在动作时刻定位同证券、同来源、同窗口的最新持久 proof，再按其 `recorded_at` 精确二读 `COMPLETE`，并读取动作时刻已入库的窗口内事件修订。计划绑定 lease 和当前 proof 的内部 lease 均按版本化政策在动作时刻检查，60 秒为半开上限；到期、缺失、身份不一致、UNKNOWN 或无法核实的更正均阻断。能确认的新事件或修订要求后继计划复核；正常的 proof 记录时钟更新且内容不变不构成事件变化。此内部容忍时效不代表交易所保证公告不变，历史窗口也不证明当前日期覆盖。Config Center 的可选 `simulated_disclosure_coverage_policy` 明确启用时，生产计划生成才成对注入 SZSE 官方 Audit/Outbox 采集与最终 proof pin；未配置时维持 M1。`start_on` 不得晚于账户已核实零起点，实际窗口终点取交易所本地决策日（包括非交易日）。非 proof 刷新回执绑定账户、精确证券集、窗口以及 Config Center profile/snapshot、策略内容和时区政策指纹；最终计划时钟重新读取这些证据，再从 Data Center latest→exact 路径独立取得 proof。复核及锁内预留重新核对现行指纹、窗口、事件修订与 lease，事务写入前还需再验时钟；采集回执不代替数据库证明。策略缺失、证据矛盾或 lease 到期阻断选入公告门的计划；该链仍待真实 PostgreSQL、普通用户路径和 §9 公司行为金样本验收。合同沿用 `simulated_trading.trusted_rebalance_journey`。

### ASH-05 模拟收盘估值与盘中决策

模拟 NAV 和参考收益通过 `get_published_closed_session_price_source` 读取当前指针的未复权日线。
若普通行情仅因资产观测超龄而被 `canonical_publication_stale` 阻断，估值仍须独立验证整个发布的成员均为同一最近收盘时点，
并核对策略、发布身份、原始响应和实际知识截止点。禁止使用 execution、旧指针、其他交易日或缺失日历。
结果只供估值，`must_not_use_for_decision=true`。正式交易日历与配置期限仍在 NAV 双读和使用时复验，
下一个开市日 15:00 起前收盘证明立即失效。09:30 起盘中不再给予决策行情“最近已完成交易日”的超龄豁免，原有时效内的行情规则不变。

深交所 2026-12-17 的 `001211.SZ` 列表标题为“投资者活动关系记录表”，原文为“投资者关系活动记录表”。
只对这两种完整表名核对首页唯一标题、证券代码、证券简称和表内活动类别、参与人员，保留原文标题；
冲突公告或缺字段不能认定为普通记录表。当前窗口验收先完整核验原证券，非空时逐项核对原文与入库事件，
再在有界样本内寻找同一日期范围的真实零公告窗口。任一核验失败或找不到空窗口均失败，原空响应哈希、两遍列表、Audit/Outbox、租期和禁用决策标记不变。

### 评分消费者保留上下文阻断

Decision Rhythm 的技术和基本面评分读取 Equity 已发布上下文时，必须保留上下文已经明确给出的 `must_not_use_for_decision=True`。发布 gate 为 fresh 不代表所选成员查询返回了可用数据；不能忽略 `canonical_publication_members_missing` 再把该证券标为可决策。已有 gate 阻断的原因、源观测时间和新鲜度保持优先；gate 尚未阻断时补入上下文的原阻断原因，缺原因使用稳定的 `canonical_stock_context_blocked`，不编造新时钟。

两个 provider 保持原有数据集选择和 float 返回接口，既有推荐消费者按限制处理当前证券，其他证券独立评估。本修复不改变评分公式或为仅缺少 ROE 的情况新增降级、置信度惩罚或方向规则。

### 账户 Alpha 选池与来源核对

页面、手工刷新和收盘推理未指定股票池时读取运行配置。价格覆盖和严格估值覆盖分别要求对应的正式发布可用。原池为空时显示原因并阻止推理，少量成员保持原范围。已核实的停牌保留历史观测日。通用研究与用户显式选择的市场池仍可单独使用。

覆盖池不接收从宽池裁剪或向后复制的评分，即使缓存头的范围摘要与目标相同。缺少合格数据时不得用旧排名填充，也不得用计算时刻替代行情时间。见 `alpha.qlib_prediction_source_freshness`。

### Alpha 过期回退进入推荐的限制

通用研究榜在首屏分别展示评分观测日和目标交易日。过期、日期未核实及降级的行保留来源与原始依据，主表不展示当期分数、排名或置信度。全市场发布告警与评分异常各自保留发生时间。通用研究不指定个人账户，无论评分是否当期均禁止用于决策。前次失败后若三项正式发布均已更新但观测仍过期，提示实际观测日和发布状态。缺失、矛盾或仍未恢复的证据不能解除原告警。

当前 Qlib 模型只输出排序分数，没有校准置信度。推理结果和 API 使用空值，读取旧系统缓存时同样屏蔽常量。个人上传的有效置信度保留，包括零。置信度缺失时保留可核验的研究排名，禁止以此产生推荐、仓位、买入信号或写入要求置信度的推荐快照。

Alpha registry 在结果年龄超过所选 provider 既有 `max_staleness_days` 时，为该结果发布 `metadata.must_not_use_for_decision=True`、`freshness_status=stale` 和稳定原因 `alpha_source_data_stale`；已有明确禁止的非空原因优先保留。旧评分可继续展示，原选源、阈值和数值保持。后续新鲜来源返回的独立结果不继承旧来源限制；不能仅凭 `degraded` 名称判定数据过期。

Decision Rhythm 只传播 owner 明确的禁止标记，使用匹配证券的 `StockScore.asof_date` 原日期；未知或没有匹配证券时观测时间保持空值，不取其他证券、请求日或结果生成时间。每次读取只清该证券上次合同，本轮已知禁止不落入旧候选回退来解除；缺原因使用 `alpha_result_blocked`。Composite 合并 Alpha 合同，推荐用例在本轮 Alpha 取值之后读取合同，沿既有规则输出 HOLD 和零置信度，并在快照保留评分及原限制。未携带明确标记的旧结果、非过期降级和旧候选路径仍按原兼容约定处理，本事项不授予新的来源资格。

候选后备评分现经 Alpha Trigger 的公开 `get_open_candidates_by_asset` 查询，仅排除原 Domain 判定已过期及 `EXECUTED`/`CANCELLED` 的记录；保持精确证券范围和创建时间降序，最新记录失效时可使用后续仍在窗口内的候选。`WATCH`/`CANDIDATE`/`ACTIONABLE` 沿既有评分兼容，不新增可执行资格。没有候选时沿用原中性分 0.5，方向仍由本次参数计算，不能宣称任意配置均强制 HOLD。此过滤只约束当前评分的生命周期，不改历史研究读取，也不把创建时间或窗口当作行情观测时间，不生成 fresh 标记或解除 primary 已有的明确限制。

### A 股执行约束的源时间与提交重验

登记 `risk_center.a_share_execution_constraints` 覆盖 Risk owner-read 规则评估与独立 Agent
重验。规则、日历、市场和股份分别保留源观测/可用/失效时刻；评估知识截止点不能代替
源时间。缺失配置、未来可用、过期或未知状态均阻断；Agent 同时校验服务端 `as_of` 和
本地实际提交时刻，不因服务端曾返回 `ALLOWED` 而跳过时效检查。

这一内部可交易性合同通过 `DENIED` 和稳定原因码失败关闭，不授予账户权限或正式执行
能力；公开任务界面的当前可用标志、完整价格笼子、实际 source adapter 和生产门禁仍按
[实施计划](../plans/a-share-usability-implementation-plan-2026-10-16.md)独立验收。


### 2026-09-09 Pulse 持久化快照读取

重建 Pulse 快照时，按既有指标频率与 PulseConfig 阈值重新计算数据年龄。保留采集时基于发布日计算的年龄，再加上快照观测日到读取日的经过天数（日频使用工作日）；保留原始 observed_at，历史已过期标记不能重新变为可用。缺失源日期或年龄、未来源日期均阻断。回归：`test_pulse_current_rechecks_persisted_reading_age`。


### 2026-09-09 模型历史行情中台路由

2026-12-28 补充。宽股票池按来源交易日批量准备日线和复权因子，使用同一证券及交易日配对后按冻结范围入库。多证券查询出现无字段的空日线且复权因子非空时保留该次审计，剩余范围改按交易日准备。每个交易日单独核验和审计，截断、重复日线或复权因子缺失等异常禁止整批进入推理。该流程只服务模型历史行情，不发布全市场 current。

自动刷新按前一完成交易日的构建证据核对每只股票的末次真实观测。即使通用池已经推进共享日历，账户池仍从成分中最早的有效观测日重叠采集。停牌记录必须有真实末日，已推进至当日的成分还须有当日证明。若构建证据、证券范围或七类特征末端不完整，使用完整窗口。若增量行情缺失重叠日、复权比例冲突或日历错位，在修改日历和特征前阻断。全天停牌前的历史仅复用本次同一证券和窗口、有原件审计的真实观测，特征截止于末次真实观测日。当期行情读取继续报告停牌。如果补入的成交记录与已证实的停牌日冲突，写入前阻断。显式维护命令仍按原窗口重建。常驻推理进程根据日历文件身份、长度和修改时间重新绑定数据，避免跨进程刷新后沿用旧日历。

Qlib 全窗口刷新（含增量回退）仍会合并本地历史。已有特征按共享交易日历的位置索引，禁止插入或重排旧日期导致其他股票池的特征错位。股票和指数的观测日均须在本次交易日历内，否则以 `MODEL_MARKET_CALENDAR_UNAVAILABLE` 阻断。写入前按原日历检查待合并的七类特征文件，拒绝不完整的 float32 记录、空数据、无效起点和越界区间。复权因子可在无成交日留空，整列缺失时阻断。按日期倒序选取最新的同日复权参考，不依赖返回顺序。文件或比例校验失败时返回 `MODEL_MARKET_LOCAL_FEATURE_INVALID`，保留原日历、特征、成分和完成记录。缺失文件可由覆盖相同日历前缀的完整窗口补建。

Qlib/Equity 的历史行情统一经过中台：旧观测继续尝试后续源，无重叠参考或超过配置容差时阻断；保留原始日期与不复权口径。详见 [本地改造与边界](../plans/model-market-data-center-routing-2026-09-09.md)。证据登记在 `data_center.model_market_history`。

## 2026-09-19 全天停牌与模型数据缺失的区别

S6 只在保留完整目标日行情与逐只全天停牌原文、并经独立容量核对后允许补足探测样本。
补入证券必须有同交易日真实行情。停牌代码仍在登记分母内，不能填充价格、伪造源时间或取得决策资格。
具体抽样及证据见 [S6 预检与诊断](s6-rehearsal-recovery.md#操作方式)。

2026-11-18 缺失报价补证：已审计主源的空/旧缓存结果不能被跳过备用路由的批量能力错误覆盖；跳过仍禁止该路由发出逐证券请求。目标日读取后，仅将 `MODEL_MARKET_UNAVAILABLE` / `MODEL_MARKET_STALE` 的精确缺失集合交给一次既有 120 天窗口的批量准备，再逐证券读取该准备结果。目标日已成功成员的 RawAudit 绑定保留，失败批次、未知停牌或不完整证明继续阻断，不缩小原请求分母、不合成价格，也不改变原来源时钟、截断或跨源一致性门。

模型行情仍先尝试 fresh failover；所有尾部缺失交易日只有在同一提供方的显式全天停牌记录逐日覆盖、且原始行情跨源一致性通过时，才发布 `MODEL_MARKET_SUSPENDED`。日内停牌、复牌记录、空响应、日期或资产不匹配不能豁免 stale。已校验的历史日线可按真实日期落库，不能改成当期或合成价格。后续备用源额度耗尽不推翻已验证停牌，但价格/成交量冲突仍阻断。Qlib 构建将已核验标的单列于 `suspended_codes` 和警告，限制 instrument 终日到真实末日，并仅在整个构建成功后原子写入绑定目标日与完整请求范围的停牌证据。账户推理只允许该证据解释当日缺席成分，未知缺失仍以 MODEL_MARKET_SCOPE_INCOMPLETE 阻断；缓存另存停牌清单、末次观测和请求/可推理数量，不能为停牌股票生成评分。未知滞后和指数 stale 仍整批阻断。

字段依据：[Tushare 每日停复牌](https://tushare.pro/document/2?doc_id=214)。

原始行情参考还必须保留缺失成交量的语义：volume=None 的 close-only 记录不能经 or 0 转成可比较的 OHLCV 参考，必须排除；真实 volume=0 继续参与严格比较。无其他可用参考时仍以 MODEL_MARKET_UNVERIFIED_FAILOVER 阻断。

Qlib 复权缩放必须使用相同观测日的已有 factor 与 incoming adj_factor 配对；重复刷新须保持二进制特征不变。已有 factor 出现非有限值或非正值时，在推进日历前以 MODEL_MARKET_LOCAL_FEATURE_INVALID 阻断；特征超出 float32 范围禁止落盘。已损坏数据需先备份、隔离再重建，不得复用无穷值。

Alpha 候选须消费 stock context 的发布阻断标志，不能仅检查评分缓存。缺失成交量保持 None 并阻断候选可执行性；真实 0 参与低流动性判断，不能回退成其他来源的正成交量。输出保留成交量来源和原观测时间，不能以请求时间代替。信号不足提示列示原 Alpha 分、当前映射值和实际策略门槛，证伪条件使用同一信号强度口径，不再混用固定原始评分 0.55。

2026-09-19 全市场恢复补充：腾讯快照成交量复用已配置并经跨源验证的板块手/股规则，禁止快照与日线量纲不同。模型行情可按代码批量预取，但缓存精确绑定起止日期；每次请求按自然日上界限制潜在返回行数，疑似截断、缺失成员和不支持批量时保留逐股请求。批量缓存不绕过逐股新鲜度、停牌证据或跨源 1% 一致性校验。

宽范围历史按真实交易日历逐日批取全市场 daily/adj_factor，最多 4 个并发请求链，检测 6000 行截断及忽略 trade_date 的响应后回退。股票小范围仍按代码批取。北交所快照与日行情可能有大宗交易口径差异；恢复核验须用真实大宗记录对账，不能放宽 1% 容差。源的原始成交量和日期保留在归档中。

共享 Qlib 目录增加跨进程读写锁：构建独占、推理共享读取，冲突发布 `MODEL_MARKET_REFRESH_BUSY`，不得读取半写入特征。停牌证据仍绑定构建成功后的完整范围和目标交易日。

Alpha 页面独立读取全市场发布任务的业务 outcome。评分推理成功不能清除尚未恢复的行情发布错误；成功发布才清除该路径的旧错误。未知异常仅显示固定提示，不回显凭据或原始异常。

股票全集同步保留源提供的合法交易所后缀；裸代码不在既有前缀规则中时，仅可从资产主数据解析，不能猜测新板块规则或误停用已知在市股票。

单股 published price 查询先校验全 Publication 的现行策略、范围、成员和所有源内容哈希，再仅按该股票选中成员的最旧观测评估时效，并保留 publication.as_of 上界。全市场 gate 仍反映全集最旧日期；单股返回 freshness_scope=asset。其他股票停牌不得让当期有效股票丢失成交量；目标股票过期、缺成员或任意成员被篡改仍阻断。


### 批量股票上下文（2026-09-19）

`get_published_equity_context_payloads` 按数据集创建一致性读取快照。在该快照内，
全量 policy、member、fact hash 证据只验证一次，再按股票选择成员主键读取事实。
价格 freshness 仍按股票计算，整体完整性核验必须覆盖请求范围之外的所有发布成员；
财务和估值保留原有全局 freshness 规则。证明只在本次函数调用内有效，不存入跨请求
缓存，不在下一次读取复用。缺成员、篡改、缺策略和过期数据仍返回明确阻断。

回归：`test_batch_validates_whole_market_once_and_rechecks_next_call`、
`test_batch_prices_preserve_each_assets_source_freshness`。

2026-09-20 合并前维护：观测时效计算统一放在 `publication_query_bounds.publication_freshness_gate`，单股与批量读取共享同一规则；全市场 Publication 的装配移至 `publication_rebuild_composition`，原 composition 工厂入口保持兼容。

### Published equity valuation analysis: current members, clocks and limits (2026-10-19)

`GET /api/equity/valuation/{stock_code}/?mode=published` must resolve valuation, financial and price evidence from the current publication gates and exact selected member facts. The analysis context enters all three dataset snapshots before reading any selected payload; a missing/invalid member, required gate, usable valuation history or snapshot boundary returns a blocked/failed result with decision fields left null. It must not hydrate from an unbound latest row or turn missing values into zero.

Published valuation history is bounded by an integer `valuation_limit` in `[1, 5000]`; the analysis use case requests 5000 rows. This is a query cap, not publication coverage, provider qualification or universe-completeness evidence. `observed_at` remains the source observation (`source_updated_at`) and `fetched_at` remains knowledge time (`updated_at`); neither may be replaced by request or calculation time.

The consumer contract is bound to `test_equity_analysis_context_enters_all_dataset_snapshots_before_read`, `test_equity_analysis_context_propagates_snapshot_timeout`, `test_equity_context_rejects_invalid_valuation_limits_before_read`, `test_equity_published_reads_block_when_a_publication_gate_is_missing`, and `test_published_valuation_api_reads_exact_current_members_and_source_clocks` / `test_published_valuation_api_blocks_when_current_member_is_missing`. The member API fixture persists synthetic rows and exercises the authenticated consumer endpoint; it does not establish formal publication activation authority, provider capacity or production readiness.

## 2026-09-24 全市场自然刷新范围

同日发布完整性整改：报价、日线、估值和财报的原始事实一旦被任一 PublicationMember 引用，后续同自然键刷新必须追加 `revision_number`，不得改写已冻结行及其获取/知识时间。普通原始查询每个自然键只返回最新修订；财报历史查询先限定真实知识截止时间，再选择范围内的最新修订。正式发布仍按原 fact PK/hash 读取，不因新修订自动替换成员。财报写入仍须通过独立来源证据校验，不得借修订绕过。`data_center.0085` 将四种事实的唯一键扩展为自然键加修订号，部署必须同步全部写入器；已有多个修订时禁止直接逆迁移删除历史版本。SQLite 行为回归不能代替 PostgreSQL 锁竞争及真实发布验收。

全市场任务在每次发布前刷新 A 股资产主数据，并通过 Tushare `daily_basic(trade_date=...)` 单次交易日批量响应确定当日可交易范围。估值市值仍由万元转换为元；响应只能缩小到已登记资产，重复、越界或空身份必须阻断。停牌等未出现在当日估值响应中的登记股票不得伪造当日估值，也不得阻断其他可交易股票发布；任务结果必须发布 `excluded_non_trading_count/codes`。报价、估值、历史价格和最终 Publication 使用同一可交易范围。自然刷新允许新增资产，不因一次外部名单缺失自动停用既有资产；退市清理由显式资产主数据维护流程执行。

自然刷新须分别发布 provider 本次观测范围与持久化后的有效 active 范围。provider 少量漏项在既有 1% 一致性容差内时，保留这些 active 证券并输出完整 `retained_missing_codes`、数量、比例、容差及两套范围哈希；正式刷新仍以持久化后的有效范围作为分母，缺失事实继续按数据集规则阻断或形成明确 scope block。漏项比例按刷新前 active 范围计算，provider 新增代码不得稀释该比例；超过容差时在资产写入前以 `A_SHARE_UNIVERSE_RETAINED_SCOPE_EXCESSIVE` 失败关闭。证券代码不得写死，provider 未观测本身也不构成退市证据。

长任务允许审计授权在运行中追加同身份 successor。只有 authority source、actor、user、tenant、owner、认证/职员状态或 role 改变，或起始授权自身无法覆盖下一写边界时才停止；单纯续期产生的新 content hash 不能中断已获授权且仍在有效期内的刷新。

2026-10-02 全市场同步 RawAudit 血缘：quote sync 成功结果携带精确 RawAudit 身份；quote RawAudit 的 `extra.source_type` 保持 provider config 规范来源。成功 valuation batch 在写入前要求所有返回 fact 具有唯一规范实际来源，并将该来源写入 hash-bound `extra.source_type`；配置路由来源单独写入 hash-bound `extra.provider_source_type`。空批次或失败估值审计可将配置来源写入 `source_type`，但非成功审计不能用于 Publication。full-market publication 只有在 valuation seed 与每个 quote batch 都提供绑定同一 sync identity 的 exact 引用时才能继续，并将引用按 dataset 保留在结果中；估值 staging 使用同步结果携带的实际来源，与 fact 和 RawAudit `source_type` 严格匹配。引用缺失、身份不符、来源不一致或重复都失败关闭；如同步事实已经持久化，结果仍报告实际 `stored` 行数和资产口径覆盖率，同时单独报告失败的 operation，不能把引用不完整的数据发布为 current。

日频估值只提供 `trade_date` 时，将该日期对应的中国大陆市场 15:00 收盘时刻作为 `observed_at`，再转换为 UTC 存储。该时间来自提供方交易日字段与交易所会话边界，不能使用抓取时间替代；Tushare 单股、全市场批量路径以及 AKShare 历史估值路径必须使用同一规则。缺少合法交易日仍失败关闭。

Tushare `daily_basic` 成功返回后，以响应完成 UTC 同时记录本系统首次取得该响应的
`available_at` 与 `fetched_at`，并标记 `availability_basis=response_completed_utc`。该时间只表示
本系统已经取得数据，不宣称是供应商最早披露时间，也不能覆盖上述交易会话 `observed_at`。
缺少这一知识时间的估值保持 `available_at_unverified`，不得进入 current Publication。
Tushare `daily_basic` 的直连传输同时对实际 HTTP response bytes 计算 SHA-256，按
`batch_response_body` 绑定到该批每条估值及稳定 source record id；规范化 DataFrame 或事实行哈希
不能替代该响应体证据。SDK-path 在估值接口上使用同协议的 Data Center 传输以保留这些证据，
其他 SDK 接口的既有路由保持不变。

[Tushare `daily_basic` 官方文档](https://tushare.pro/document/2?doc_id=32)给出的更新窗口为交易日 15:00～17:00。正式收盘的 `observed_at` 仍表示北京时间 15:00；全市场 current Publication 的 17:05 是任务触发时点，默认安排在提供方完整截面窗口之后。`setup_full_market_publications` 的 `--hour/--minute` 是固定按 `Asia/Shanghai` 解释的全市场交易日时刻，人工配置也必须不早于北京时间 17:05；该 Cron 固定使用中国市场时区，不随 Django `TIME_ZONE` 或夏令时变化。独立的财务刷新任务仍使用 Django `TIME_ZONE`。不能通过提前触发把 provider 尚未发布的数据解释成收盘事实。提前人工触发时若当日截面仍为空，必须保持旧 Publication 并返回 `CURRENT_VALUATION_SCOPE_UNAVAILABLE`，不能退回前一日并伪装成当期成功。响应完成时点继续记录为独立的 `available_at` / `fetched_at`。

按需检测与上述“生成当日 current Publication”的周期任务使用不同的目标日选择窗口。交易日北京时间 09:15 前，Tencent 尚未进入当日集合竞价观测窗口，精确返回的仍是上一已完成交易日；此时 full-market producer 可以选择上一已就绪交易日，并继续用事实中的源日期、15:00 收盘时点、完整覆盖和原始响应证据逐项验证。09:15 起至 17:05 前必须在 universe/provider/fact/publication I/O 前以 `CURRENT_MARKET_PROVIDER_WINDOW_NOT_READY` 零写阻断，不能把当日盘中快照重标成昨日数据；17:05 起才选择当日。周末和休市日仍可全天选择最近已就绪交易日。该窗口只增加对昨日不可变截面的清晨检测机会，不改变正式 Cron 的 17:05 触发时点。

显式历史市场事实回填与 current producer 分离。历史入口必须指定早于当前中国日期、且 provider calendar 证明为 open session
的 `target_trade_date`，并冻结该日 target-date universe。它可以追加 quote、valuation、price 事实与 raw audit，但不得请求
financial、不得创建或重建 current Publication，也不得因为历史事实写入成功而改变 decision readiness。结果必须发布
`must_not_use_for_decision=true`、`current_publication_changed=false`；真实 provider 缺行保留在原 requested 分母内并按资产
报告 partial。历史 Tushare valuation identity 只能表示该历史路由，不能改写为 Tencent current valuation identity。

Tushare `daily` 的源字段 `vol` 为手、`amount` 为千元。行情快照和历史日线在进入 Domain 前必须分别转换为股和元；完整收盘行情缺少成交量或成交额时不得物化为可发布日线。真实响应候选门禁必须同时重放 `close`、`vol`、`amount` 并与在线标准化事实逐项相等，原始值或规范值缺失、非有限、负数、单位或倍率不符都必须失败关闭。最终发布门禁从绑定的逐资产 observation 和单位合同原件重新计算，不能只信 `units_verified` 布尔值或只用价格一致性替代成交量与成交额量纲验证。

2026-11-17 Tushare 表格封装允许提供方附带可选 `count`，若提供则必须为非负整数并精确等于原始 `items` 全部行数；布尔、浮点、字符串、空值、负数或行数不符均阻断。`has_more=true`、未知封装字段、坏行形、源日期与完整范围规则继续有效，不分页补齐、不缩小分母。该兼容只处理线上表格、原始响应验证及预演重放的同协议元数据，不改变原始字节、事实时钟、单位或来源资格。

2026-11-18 Owner 要求在本层兼容代理异常并继续支持正常 Tushare；接受唯一零值哨兵例外：原始 `count` 必须仍为非负的精确整数，仅当 `count=0`、原始 `items` 非空且响应明确给出 `has_more=false` 时，将该数量元数据视为未提供。客户端记录 `TUSHARE_COUNT_UNSPECIFIED` 与实际返回行数，原件及原始 count 不改写，返回行数不等于完整范围证明。无 count、正确计数的正常 Tushare 行为不变；正数不符、坏类型/负数、零值但缺少明确 false、分页、未知字段、坏行形、日期/单位/唯一性/覆盖率缺口仍阻断。线上解析、精确数值读取、原件验证及重放使用同一政策；独立的全 universe 和 Publication 门继续决定完整性。S6 失败另输出失败请求的 method、host 哈希、path 哈希、状态码和稳定错误码；不公开 URL、query、正文或凭证，也不放宽重定向限制。


S6 HTTP 观察器消费响应后，须为 identity 编码响应恢复由同一已观测 bytes 构成的 raw stream，并保留原始 headers，使后续精确 provider 捕获读取完整原件。不得通过删改 Content-Length、接受压缩响应、跳过截断或重定向检查来消除观察器导致的二次读取失败；财报的 iter_content 路径和普通 JSON 读取须保持原样字节。该流恢复只在有界预演进程生效，不新增 HTTP dispatch 或提供数据完整性资格。

全市场行情快照必须按 `trade_date` 批量读取 Tushare `daily` 截面，并在有限的最近自然日窗口内寻找每只请求资产的最近完整交易日。禁止按股票逐只调用 `daily`，否则全市场任务会把一次发布放大为数千次外部请求并耗尽时限或配额。候选响应回执相应绑定 `full_market_trade_date` 范围；授权错误必须向任务层传播并形成可见阻断，不能被空列表掩盖。

2026-09-28 全市场快照只按任务/目标交易日预取一次：Application 冻结 provider identity、目标日期、规范化响应行 hash、真实可用的响应 body SHA-256/完成时间和完整 universe hash，再由每个事实写入批次读取该对象中的精确子集。该快照不得进入全局或跨任务缓存；下一任务必须重新向 provider 读取。响应 identity、日期、来源时间不完整或 provider 失败时，不得写 quote fact；不得把部分返回解释成停牌或缩小 current Publication 分母。

### 2026-09-26 当前估值容错与 Tencent 证据

隔离发布预演的合成事实使用目标交易日建立确定性的观测、可用和发布时间线，并通过显式、
时区明确的历史知识截止点读取。普通 current 查询仍使用当前时钟；跨周末超过正式新鲜度
窗口时必须返回 `canonical_publication_stale`。预演不得通过延长正式新鲜度或把执行时间写成
源观测时间来获得成功。

当前估值的 `requested` 始终是运行时冻结的完整 active universe。预览与候选发布在目标交易日内，先按本轮 RawAudit 的采集批次与实际来源筛选估值事实，再按证券选取版本。缺口由 `requested - target_session_succeeded` 动态计算，禁止把某次故障的证券代码、数量或排除结果写入生产规则。只有活动政策 `allow_partial=true`、实际覆盖率达到 `minimum_coverage_ratio`、逐证券原因均为 `valuation_source_data_unavailable` 且 Publication scope block 与事实集合可对账时，合格成员才可形成 `partial` 发布。报价仍要求完整；政策缺失、低于门槛、来源日期不符或证据链不完整继续全局阻断。

全市场完成会话发布必须把本次目标交易日显式绑定到 quote 与 valuation 的 Publication candidate 选择。候选 repository 的 `latest` 结果属于其他交易日时，只能作为本次会话缺口处理，不能用旧事实补足本次覆盖；完整 active universe 仍作为 requested 分母。valuation 自然键中的 `val_date` 必须与 `observed_at` 推导的中国市场日期一致，不一致时失败关闭，禁止选择其中任一日期来掩盖脏事实。目标日筛选后的 valuation 缺口只有在既有版本化 partial 政策和覆盖率门槛同时满足时才能生成 scope block；未声明的额外缺口、低于门槛、未知数据集绑定或保留成员日期不一致均失败关闭并保留旧 Publication。其他未参与本次会话刷新的数据集不得被这个日期绑定隐式过滤。

每个当前估值 scope block 必须保留目标交易日、provider/source、publication run id、policy version 与所属 publication id，并与父 Publication 的日期、来源、运行、政策和确定性 id 一致。内容 hash 纳入 block 的证据字段，但不纳入 publication id（它由内容 hash 确定）；重建、持久化不变性校验和查询 gate 必须按同一规则复算。单证券查询只投影该证券的完整阻断证据，不向用户返回其他证券的 aggregate blocks。

正式估值默认通过 AKShare provider 配置调用 Tencent quote-batch 上游。Provider identity 同时绑定配置行和实际 Tencent 上游，响应 artifact 使用 `tencent_quote_batch.v1`，逐 HTTP 批次记录实际返回证券集合并校验所有批次并集。原始响应字段 30 提供 Asia/Shanghai 来源时间，字段 44/45 的流通/总市值原始单位为亿元，进入 Domain 前按 `100000000` 转换为元；`available_at/fetched_at`、原始 body SHA-256、batch scope 和 source record id 必须保留。S6 离线重放必须从留存 bytes 重新解析这些字段并与在线事实逐项相等，不能套用 Tushare `daily_basic` 的万元单位或交易日收盘替代真实 Tencent 来源时间。

### 2026-09-27 正式价格发布与 Qlib 历史窗口隔离

全市场 current `equity.price.bar` 发布只对目标完成交易日执行批量预取和逐证券当前验证；逐证券读取必须复用这次单会话预取缓存。只有目标日缺行或明确不可用的证券才进入 120 日历史读取，以便既有 Data Center 路由验证来源一致性及逐日全日停牌证据。精确目标日停牌证据以外的缺失、过期、跨源冲突、权限或额度错误继续失败关闭。Qlib 特征构建仍可使用其历史窗口；该窗口不应扩大正式 Publication 的全市场 provider 请求。

全市场 current `equity.quote.snapshot` 对停牌采用 requested/eligible 双范围。requested 永远是本次
冻结的完整 active universe；eligible 只能由本次 quote 缺口与目标交易日全天停牌证据的精确交集
推导，不能来自静态名单、数量阈值或旧行情。Publication 保留 requested 全分母，要求
`selected == eligible`，并为每个 `requested - eligible` 成员写入
`quote_full_day_suspension` scope block；政策的 minimum coverage 数值和 `allow_partial` 不变，
策略校验按 eligible coverage 验证为 100%。单证券读取命中 block 时返回该证券的目标日与证据来源，
其余成员继续服务；任何未证实缺口仍全局阻断并保留旧 Publication。

目标交易日相同并不足以证明报价属于已完成交易会话。正式 quote 预取和全量容量预演都必须验证
`snapshot_at >= cn_market_session_close_utc(target_trade_date)`；北京时间 14:55 等同日盘中观测不得计入
收盘覆盖，也不得因任务在 15:00 以后执行而被重新解释为收盘行情。全局 readiness 对已核验停牌缺口
复用同一版本化政策验证：持久化成员、事实内容哈希、Publication 哈希/派生 ID、scope block 或时间证据
不一致时仍全局阻断；证据完整时只对停牌
证券保留局部说明，其他 eligible 证券继续可用。

该 15:00 完成会话门适用于正式全市场 current Publication rebuild。盘中报价的
`PublishQuoteSnapshotBatchUseCase` 是独立盘中候选持久化路径，可在收盘前形成 PUBLISHED 对象；
仅有该对象不证明 `current` 指针已经激活。消费者仍须通过当前指针、活动政策和完整内容校验。
正式盘中激活及其审计/回滚验收尚不能由候选持久化测试代替。

2026-09-29 全市场 point-in-time universe 契约：active universe 同步报告保留当前候选全集的原始 count/hash；正式全市场刷新和 S6 容量预演按同一目标日解析器派生 requested scope，并分别记录候选全集、目标日 requested、明确排除及未知上市日期的 count/hash。只有 `AssetMaster.list_date` 带有 `list_date_evidence_status=verified` 和非空 `list_date_source`，且日期晚于目标日时，才可作为 `not_yet_listed` 排除；等于目标日应纳入。无来源的历史日期、冲突/未知元数据以及普通 provider 缺行均继续留在 requested scope，provider 缺行不能充当未上市证据。Tushare `stock_basic.list_date` 为主证据；明显无效的 `19700101` 由 `new_share.issue_date` 交叉补正，其中 `issue_date` 表示上市日，`ipo_date` 表示申购日。AKShare 未提供日期时必须保留 AssetMaster 已有日期和来源元数据；元数据补充失败不得破坏当前 active membership 同步，但没有可验证排除证据的目标日缺口仍应阻断。

2026-10-05 全市场刷新互斥：人工和 Beat 入口共用同一个
`data_center.refresh_full_market_publications` task-wide fail-fast lease。重复运行在 provider、事实写入和
Publication 之前返回带稳定业务码的零写入 `noop`；cache lease 不可用时 fail closed 为零写入 `blocked`。
正常及异常结束释放匹配 owner 的 lease，进程崩溃由 6,000 秒有界 TTL 自动恢复。现有 5,700 秒 task hard
limit 与 6,300 秒 authority window 保持原值；TTL 必须严格大于 hard limit 且小于 authority window。
该 lease 只协调这一全市场 task 的多个入口，不改变 freshness、coverage、audit、lineage 或 publication 门槛。

### 2026-10-16 精确发布报价读取

`apps.data_center.application.public.get_execution_quote` 通过既有 Publication snapshot 上下文读取
活动 `equity.quote.snapshot/execution` 指针的精确成员及事实，不以证券的最新未发布事实补缺，
不回退到日终研究使用的 `current` 指针。
返回持久化 Decimal、源 `snapshot_at`、`fetched_at`、Publication/成员哈希、政策身份和查询截止点；
已完成会话豁免不能延长此入口的 `snapshot_at + DatasetContract.execution_freshness_seconds`。
缺指针、政策、成员、源证据、哈希不一致、未来或过期数据均失败关闭，原政策阻断原因保留。

执行 TTL 是 DatasetContract 的独立可空配置，没有业务默认值；缺值拒绝读取。
结果携带合同/schema 版本和 `current_active_not_point_in_time`，明确合同读取为当前配置，
不是历史合同或指针回放。配置和读取的组件复核尚在进行，未因此获得发布或执行验收。
空买卖盘表示 UNKNOWN，不能解释为明确无报价；QMT bridge 的自报可用标记不能授予来源可信性。
本入口不证明交易日、停复牌、板块、交易阶段、涨跌幅边界或账户权限，也不激活指针或授权下单。
公开契约和测试边界见 [精确报价读取](../api/a-share-execution-quote-read.md)。

### 2026-10-16 本地账户可卖数量投影

`simulated_trading.application.query_services.get_account_execution_projection` 保留本地账本的
`available_quantity`，不得由总持仓 `quantity` 推定。缺失、负数、非有限值、可卖量超过总量、
或旧 float 输出无法精确往返的数量使整个投影不可用，账户和用户范围继续校验。
该旧投影没有券商源时钟、结算批次完整性或委托预留证明；不得将查询时刻补成源时间，
也不得直接将它升级为 v2 `SellPositionEvidence`。对应机器 surface 只登记这项有限的保真修复。

### 2026-10-16 V3 结算配置的知识截止点

`risk_center.application.execution_settlement_v3.ReadEffectiveExecutionSettlementV3UseCase`
读取同一规则表中的 V3 配置包和原始数据库 `recorded_at`。这个配置目录具有显式系统知识截止点，
不同于执行报价当前活动 Dataset Contract 的 `current_active_not_point_in_time` 语义。
V3 外层身份、交集有效窗和最晚来源可获得时间必须与持久化查询列一致；不能用嵌套 V1 的较宽窗口。
`recorded_at`、所有来源可获得时间及最新来源观测均不得晚于 `as_of`；最早和最新观测分别保留，
不能以较新字段掩盖旧来源。所有来源在包失效前仍不可获得的组合必须在构造或导入时拒绝。

缺记录发布 unavailable，类型、范围、hash 或时间不一致失败关闭；V1/V2 读取遇到 V3 不自动降级。
退役在本系统已知且生效后才影响读取，恢复使用新包版本。该合同只验证来源绑定的规则配置，
不证明市场事实新鲜、交易日历完整或股份已结算，也不解除研究或正式执行门禁。
字段与验收边界见 [V3 结算参数合同](../api/a-share-execution-settlement-v3.md)。

### 2026-10-16 日历响应 TTL 与证券来源时间

日历 `calendar_response_max_age_seconds` 是独立的可空版本化配置，不继承 execution TTL 或研究 freshness；同一 Dataset Contract 版本不能原地补值或改值。纯日历发布窗口从原响应 `first_seen_at` 计算 expiry，新发布时间不能刷新旧响应；首次发布和前向 supersede 使用半开窗，rollback/reinstatement 尚无可读取合同。该窗口本身不证明正式发布或操作权限。详见[日历响应有效期](../api/a-share-calendar-response-age.md)。

证券 `stock_basic` 来源保留精确请求、完整代码、上市/退市日期和 RawAudit occurrence。供应商未提供的 `source_observed_at/source_available_at` 保持 None，不能从响应完成、入库或调用时间补齐。来源候选固定发布禁止决策与执行标记；名录状态不能替代盘中交易状态，也不能作为历史全量 PIT 名录。每次实际响应单独绑定数据库生成的 RawAudit ID，同 body 去重不允许合并调用身份。详见[证券名录来源合同](../api/a-share-instrument-reference-source.md)。

### 2026-10-17 正式日历内部 current 仓储

`data_center.formal_calendar_current_pointer_contract` 扩展到正式仓储：仅接受完整 current pointer，缺 pointer 但存在任意历史发布行时失败关闭。RawPayload dataset 必须与 seal dataset 完全相同；源响应 TTL 不因发布或重放刷新，post-Audit 再验 lease、单调时钟和半开 TTL。向前替换允许旧响应已过期，但必须核验旧 current 的精确 Audit event/outbox，且新来源仍新鲜；普通 current 参考读取不依赖旧发布人的当前授权。

目录 SHARE fence 后先锁 RawPayload、再锁 snapshot 与发布记录；只加入调用方唯一外层事务，不开启嵌套事务。PostgreSQL 要求 READ COMMITTED，SQLite 使用无新增行的写保留。内部原生 PostgreSQL 验证不代表已提供 HTTP/TUI 发布入口、已切换模拟消费者或已取得执行授权；`must_not_execute` 仍为 true。详细边界见 `docs/api/a-share-formal-calendar-publication.md` 和实施计划 19.28。

2026-10-18 仓储职责提取保留原公开 facade；同 App 的 support、writer、reader 承载原有校验、发布与读取方法。上述 current 合同的七项源码标记按实际定义位置迁移登记，并增加 facade 继承绑定检查；原测试要求、源时间、TTL、同一 alias／外层事务及 Audit/outbox 完整性语义不变。

### 2026-10-17 日历操作与精确准备

内部 preview/confirm 通过精确引用重建持久来源、实际事实摘要和活动目录，服务器提供知识截止点；确认不接受客户端时钟或 seal。原确认只可重试同 hash/activation 的当前赢家，原 CAS 范围仍须相符；无密钥 preview checksum 不授予权限。源过期和同版本 TTL 漂移均阻断，重试不刷新源时间。普通 current read 必须绑定 dataset/exchange 和服务器截止点。

精确准备加入唯一外层事务并核验旧 current 的完整 Audit 对，不写入或修补业务记录。HTTP/TUI、实际采集配置与消费者仍需独立验收，详见 [日历操作合同](../api/a-share-calendar-operations.md)。

### 2026-10-17 配置驱动日历采集

使用自定义端点的 `sdk_path` 留存 `trade_cal` 原文时，即使没有匹配的出网规则，也通过统一出网服务派发。日历组合每所最多一次。两市成功取证后，独立连接须查到两条请求号不同、首次尝试成功、与实际配置和时间一致的审计记录。直连无规则时，规则与出口标识均为空。审计缺失时停止验收，保留已有快照，禁止补写或重发。出网记录不提供来源发布时间。

显式日历数据集必须只有一个活动合同版本；同数据集的空 TTL 活动版本仍参与歧义判断，不能先过滤后误认为唯一。选定配置的原始创建/更新时间不得晚于服务器知识截止点。采集持有四张目录表的事务 fence，保存原响应完成与入库时钟；来源未提供的观测/可获得时间继续为空，采集不授予发布、决策或执行权限。

现有适配器只支持 default alias、单个活动 Tushare 配置及显式 validator，中央密钥一致性校验不证明线性化密钥轮换，也没有第二个合格日历供应商。见[采集配置合同](../api/a-share-calendar-capture-configuration.md)。

### 2026-10-17 日历 Session HTTP 参考读取

四步 JSON 接口保留原响应完成/入库时钟，未知的上游观测及可获得时间继续为 null；正式 current 仅为参考，仍发布稳定阻断原因及禁止决策/执行标记。current 使用服务器截止点，拒绝客户端 as_of；已认证用户不因原发布人撤权而失去只读完整性核验。

采集、预览、确认各自从真实 Session+CSRF 请求取得主体并重验当前发布权限。机器回显原目录 TTL、完整 CAS 与预览摘要；同版本漂移、过期或旧 pointer 均阻断，不刷新旧源年龄。真实 HTTP 组件不代表浏览器/TUI、Provider 或生产资格。见[日历 HTTP 合同](../api/a-share-calendar-http.md)。

## Calendar 工作台的配置驱动 current 参考读取

工作台 current 入口只接受一个明确 exchange，按服务器唯一有效配置选出 dataset，再调用既有 exact-current owner；配置阻断不回退其他 dataset，缺 pointer 不回退历史。配置选择与 current 读取分别拥有自己的 default 外层事务，二者不宣称跨读取的同一数据库快照。此查询是配置驱动的只读显示；旧显式 dataset 查询仍可用于原范围。

当前合同不能用新配置 TTL 重算旧 publication 的有效期：公开 first_seen 和 response_expires_at 来自原 seal/window，as_of 是服务器核验截止点，不能冒充上游观测时间。未提供的 source_observed_at/source_available_at 保持 null，source_time_status=not_provided；已发布参考一律 must_not_execute=true、must_not_use_for_decision=true、blocked_reason=exchange_calendar_reference_only。未选出配置与没有 current 分别显式 blocked/not_found。登记 data_center.calendar_workbench_current_reference；本段不授予真实 Provider、交易决策或券商资格。

2026-10-20：内部模拟订单预留沿用 `simulated_trading.current_reference_manual_trade` 的来源资格合同。新预留复用既有身份、Risk V3、FeeV2 与正式日历，并在账户锁下重验；`source_snapshot_at` 仅为本地账本取样时间，不得作为行情观测或可用时钟。同键重放保留原封存证据，不刷新来源；撤单按所有者范围释放本地余量，不读取行情。解码还须将预留数量和限价逐项绑定封存的原始意图，不能以重算后的行内摘要代替该交叉校验。此登记不激活 HTTP、SDK、MCP 或实盘入口。

### 2026-10-23 Legacy automatic stop/take observation prices

Account legacy stop-loss and take-profit checks use `MarketPriceServiceProtocol.get_price_with_metadata`. They accept only a positive finite non-boolean price whose returned asset code exactly matches the requested canonical code, with `freshness=realtime`, `is_fallback=false`, and an aware source `observed_at` no later than the evaluation clock. Historical data, close fallback, missing/naive source clocks, and future observations are unavailable. The Account use cases add no separate age threshold: the default UnifiedPriceService already applies the registered quote freshness contract.

Every check output retains the actual source, source observation time, and freshness and publishes `must_not_use_for_decision=true` and `must_not_execute=true`. Owner notices call it a price observation and show its source time; notification delivery errors remain diagnostics and do not change exit counts. A trailing high-water update uses the source observation time. If the repository reports that update was not accepted, the check is unavailable. The only permitted mutation is the trailing high-water value/time and the ORM's automatic update timestamp; portfolio, position, transactions, and stop-trigger records stay unchanged.

The Celery result publishes normalized business outcomes and nullable denominators. Task Monitor retains the outcome and nullable counts in its business projection, while task metrics record the same normalized outcome label; a transport-level Celery success does not erase a blocked or partial exit result.

### 2026-10-24 统一价格的显式发布资格

统一报价、当前日线收盘及基金净值读取，只接受父发布 `must_not_use_for_decision` 为布尔值 `False`。缺失、null、数字零或空字符串/容器均不能推定为合格；行级标记缺省时继承已合格父发布，若提供则同样必须为布尔值 `False`，不能在重建价格 DTO 时丢弃限制。

公共 latest quote 对未知资格返回 `publication_eligibility_unverified`；已有非空阻断原因优先保留，阻断结果不提供价格或伪造源观测时间；已知新鲜度与资格分别保留，`is_stale` 缺证据时保持 null，不能因为资格未知就声称数据陈旧。不合格报价可继续尝试独立合格且满足原新鲜度要求的收盘回退，逐资产判定不影响其他资产。全部候选不合格时沿用 `PRICE_UNAVAILABLE`。历史读取、执行专用报价和 Provider/发布授权合同保持原范围。

### 2026-10-24 Realtime Top Movers monitor-scope failure

Top Movers 的完整监控分母由持仓、关注池和活跃订阅共同解析。任一来源查询失败时，缓存读取必须停止并返回 `outcome=blocked`、`must_not_use_for_decision=true`、`blocked_reason=monitored_price_scope_unavailable`；`requested`、`qualified`、`unavailable` 保持 null，不能用剩余来源或缓存行缩小分母。HTTP 以 503 表达范围暂不可用；成功解析出的空范围与查询失败保持区分。轮询任务继续走既有失败结果合同。

Top Movers 的 `requested` 表示完整监控资产数，`qualified` 表示范围内有 fresh cached price 的资产数，`unavailable` 表示范围内没有 fresh cached price 的资产数；`rankable/unrankable` 表示这些 fresh prices 中 `change_pct` 为有限、可解析数值与不可排序的数量。缺失、NaN、无限值、溢出数值和布尔值不能按 0 排序，也不能把价格标成 stale；它们只降低 Top Movers 的排名指标资格。返回列表按有限 change percentage 排序，`limit` 只限制结果行数，不缩小任何完整范围计数。未知范围时两组计数都保持 null。

Authenticated SDK 的 `get_top_movers_payload()` 和 governed MCP `realtime.read.top_movers` 保留 `results/count`、fresh-price 分母、排名资格计数、freshness/reliability、`outcome`、阻断原因与决策限制；MCP 保留兼容别名 `movers/total_count`。SDK 与 Application 裸列表方法仅在分母完整、价格全部 fresh、排名指标全部可用且明确允许决策时返回；HTTP 200 的 partial/blocked/未知资格由 `AgomTradeProAPIError.response` 保留原始合同，范围不可解析的 HTTP 503 继续由 `ServerError.response` 保留。它们不得把未知数量转换为零。

### 2026-10-24 Published quote change percentage evidence

`equity.quote.snapshot` Dataset Contract 2.0 adds nullable `change_pct` in canonical `percent` units. Its field may carry typed `source_contracts` configured through the existing Data Center catalog initializer. Each source rule must identify the provider field and origin, source and canonical units, exact integer scaling, reference session, and corporate-action basis. The shipped catalog intentionally contains no eligible source rule until those meanings are verified; an unconfigured or mismatched vendor field stays null. The quote sync path never computes this metric from `current_price` and `prev_close` and never fills a missing value with zero. An explicitly reported numeric zero remains a real value.

An operator may configure a reviewed rule in the optional `source_contracts` array on the `change_pct` field in `governance/dataset_contracts.json`, then load it through `initialize_data_center_catalog`. The initializer validates the typed source contract, and `DatasetContractRepository` rejects any quote DatasetContract semantic change under the same DatasetKey version, including field policy and source rule changes. The Dataset Contract admin remains read-only; no rule is enabled by default.

Qualified evidence retains the raw source value, source-rule content hash, exact Dataset Contract key/versions, source quote identity, and source observation time alongside the canonical Decimal. The quote model stores the nullable value at Decimal(38, 12); values that cannot round-trip exactly or exceed that column remain null. Existing rows are not backfilled or reinterpreted. New quote rows record the active Dataset Contract version even when the metric is absent; existing rows keep their persisted version. Tushare quote response hashes and row IDs flow from the witnessed response through `QuoteSnapshot.extra` into the existing ORM identity columns, so publication references can keep the raw-body hash precedence and exact batch scope after a database round-trip.

Quote fallback payload hashing keeps the exact v1 field set when `change_pct` is null. A non-null metric uses the explicit quote v2 fallback codec, including the value and complete source evidence; the raw vendor-body hash retains its existing precedence. Canonical row hashing likewise uses the frozen legacy quote field set for null metrics and the v2 concrete row, including evidence, for qualified metrics. The p2 publication member binds that row digest. A published row is never edited in place: a changed value or source rule creates a successor revision, while the old row and receipt keep their original bytes.

The p1 publication digest deliberately keeps its original member codec and does not bind `fact_content_hash`, even when a member has a raw provider-body hash. The public quote read therefore preserves the price fields but clears `change_pct` and its source evidence unless the gate's policy identity is p2. This prevents a self-consistent p1 member from presenting a later-added metric as sealed ranking evidence.

Realtime quote caching rechecks the current publication's asset, price, source, observation and fetch times, metric value, Dataset Contract versions, and evidence hash. A quote may remain price-fresh with a null/unrankable metric; a cached non-null metric is accepted only when it exactly matches the current published evidence. Daily bars continue to carry no quote change percentage. This contract adds no provider activation or production qualification; provider unit, session, and adjustment semantics remain unknown until individually reviewed and configured.

The `change_pct` normalizer also limits canonical values to at most 15 significant decimal digits after exact scaling, as a conservative bound for SQLite's numeric precision. Values beyond it remain null instead of being rounded. The ORM acceptance test covers zero, sub-cent precision, and a 12-digit integer part with fractional digits; a 16-significant-digit input is rejected before persistence. The candidate still requires the real database round-trip check before adoption.

### 2026-10-24 Realtime cached-value object qualification

当前缓存读取逐对象核验发布身份、来源、数值和观测时间。同一证券代码的一条记录合格，不能使另一条值、发布身份或来源凭据不同的记录合格；显式 external-provider 记录也不能使同代码的未知来源记录合格。过滤后保留合格输入对象的原顺序。

发布 quote 的非空 `change_pct` 只有在当前重读的同一发布行、Dataset Contract 版本、供应商原始值、不可变源规则证据和观测时点都与缓存一致时才可沿用；缺少或不匹配的证据保持价格可用但指标未知。旧 quote 缓存的非空 change/change_pct 没有这条证明时必须拒绝，包括零值。日线 bar 仍只接受 `change_pct=None`。显式 external-provider 的原有缓存合同保持独立。

### 2026-10-27 Exact daily price response retention

受审计价格同步的 `execute_exact_daily` 仅允许一个已配置且启用的 Tushare provider、一个规范证券代码和一个明确交易日。调用前核验历史价格能力、同次响应捕获能力及原件留存依赖；不允许无原件历史查询回退。返回原件必须成功、完整且仅含该证券该日一行；SDK 表格与原始字节的全部字段语义一致后才规范化价格、成交量和成交额。

原件 RawPayload、同步 identity、价格事实、发布记录和 RawAudit 在同一数据库事务中提交；留存引用的 provider、dataset、body hash/size、响应完成时间、transport 和 run 必须相同。RawAudit 保存原件哈希及引用，事实通过既有 ingested_run_id 关联；不将这条审计关联冒充事实自身 raw_payload_hash 的直接原件绑定。任一参与者失败均回滚。bar_date 保留真实交易日，fetched_at 使用响应完成时间，发布 observed_at 沿用正式市场收盘时刻；本入口不会自动激活发布指针，也不授予历史价格实时或执行资格。

2026-10-28：精确日线同步成功后，`SyncResult.raw_audit_reference` 返回同次事务已经校验并落库的 RawAudit 精确引用；即使调用方关闭同步时发布，也保留 raw_audit_id、content_hash、run_id 和 ingested_run_id，供后续候选绑定。返回引用不补写发布记录或指针，不以最近一条 RawAudit 猜测本次来源。

### 2026-10-27 Published price knowledge cutoff

公开 Application 的已发布价格序列读取可接受显式、带时区的 `knowledge_cutoff`，并将其同时用于既有发布证据资格与 freshness 计算；缺省时保持原服务器时钟和调用形态。该参数只核验当前指针所选发布是否在截止点已知，不解析或回退到历史指针。未来发布、未来成员证据、无效截止点或受阻发布不能触发原始事实回退；通过后仍只读取同一快照内绑定的成员主键，并保留既有行情字段和序列顺序。HTTP 请求没有新增任意截止点或发布键入口。

### 2026-10-28 Publication quality audit replay

质量变化审计的重放仍先按本次观察时点解析当前权限并查询精确事件赢家。已有赢家时，仅使用其原 `recorded_at` 重建候选事件并进行完整内容比较；相等才把原事件交给既有 event/outbox 幂等写入。当前权限、主体或业务内容变化继续拒绝，不刷新旧审计时间，不因查到赢家而直接返回。首次 accepted 状态仍可按原规则不产生变化事件。

### 2026-10-28 M1 exact daily reference activation

M1 内部编排只接受一个 Tushare provider、一个规范 A 股代码和明确交易日。先在选定运行环境核验 Audit 权限，执行关闭同步时发布的精确日线采集，再将返回的同次 RawAudit/run/ingested_run 绑定至候选 manifest。固定 `m1-rebalance-reference` 发布键只接受价格数据集的单成员候选；目标日期、官方收盘时点、源证据、策略和 freshness 检查沿用现有机制。发布键由 Data Center Domain 统一定义，消费者兼容重导出同一常量。

候选封存后重新捕获同环境、同数据库的完整 Account 权限证明，复用组激活的外层事务、行锁和 CAS 切换当前指针，并在同一事务完成 manifest event/outbox 与必需质量审计。质量审计失败会回滚本次激活写入；此前已提交的原件、事实和封存候选仍作为真实尝试保留。旧 `PUBLISHED` 非当前记录不能被收养，完整 `current` 三件套和 `execution` 报价的原有约束保持。

组合入口默认 production；显式 development 必须读取并精确匹配 development 的运行绑定，不能借生产 selector 通过。原生产权限捕获 facade 仍固定 production，两个环境共享同一完整图校验，不新增权限版本。入口不接受客户端任意发布键、不执行订单或改写金融账本；开发组件里的合成 provider 和权限 port 不构成真实来源、账户或生产验收。

2026-11-04 ASH-07 多证券参考价准备增加独立内部 batch 入口：调用方显式给出至少两个不重复的规范证券及同一交易日，逐证券精确采集后，将全部真实 RawAudit/run/ingested-run 绑定为一个候选，只作一次现有组激活 CAS。候选关联 ID 不冒充供应商同步身份；batch 审计按每个原始同步身份记录必需质量证据，与指针及 manifest/outbox 同事务提交。任一采集失败不封存局部批次，审计或 CAS 失败不产生局部 current；已提交原件和事实仍保留。原单证券入口及其严格单成员 writer 不变。此能力不补造源时钟、不改 freshness、环境权限或市场 current 三件套，不执行订单；合成 Native 组件证明不等于真实来源整单验收。

### 2026-10-28 Missing ROE confidence adjustment

统一推荐继续使用最新已发布财务期的 ROE；缺失、无效或非有限值不能挪用旧期补齐，合法零值和负值仍参与原评分。发布门禁通过后，ROE 不可用沿用中性基本面分数，并在 `feature_freshness.fundamental.missing_inputs` 保存原因、期末日和真实财务来源观察时间；未知时间仍为空，不借估值或计算时间补造。原发布硬阻断优先。

`missing_feature_confidence_penalty` 经既有参数初始化及管理入口配置，每个缺失类别扣一次并限制结果在 [0,1]。0.10 只作为初始化种子，运行时无隐式默认值；参数缺失或无效时保留原方向及置信度，明确发布“未应用”状态和说明。坏的新参数键不影响完整资产或其他参数的原解析规则。扣减前后值、实际扣减和类别在快照保存前写入 `confidence_adjustment`，公开推荐的 `confidence`、`reason_codes` 和 `human_rationale` 与其一致。软降级不新增 HOLD 规则，也不授予来源 freshness 或执行资格。

### 2026-10-30 Owner daily matching

普通 owner 的已有订单日线撮合入口只接收明确交易日及确认。原订单同日已有决定时，先验证并恢复原命令，再经既有持久用例精确重放；不读取当前绑定、配置或市场来源来改写原决定。新决定才从本人绑定列表选择唯一已配对且启用的来源定位。绑定列表的 freshness 和 reference-only 状态不构成执行资格，仍须通过既有历史日线策略、日历、价格、涨跌停及 QMT 来源资格，并在提交锁内重读。

组合器绑定配置读取器时不得提前读取当前配置，日历继续按实际查询截止点选择运行配置和正式发布。撮合只保存 MATCHED/NO_MATCH 决定，Apply 仍单独确认并执行当前入账门禁；本地合成资格输入只验证软件契约，不构成真实 provider 或生产账户验收。

### 2026-11-02 本地模拟新单与历史可卖量修复

`simulated_trading.owner_order_submission_market` 只服务普通 owner 的显式模拟预览/确认。新浪原件保留 HTTP 原始字节、哈希、请求/响应完成时点及供应商显示的报价时间；`market_observed_at` 是源报价时间，`market_available_at` 是本地响应接收完成时间，明确标记为 `local_response_completed_at_not_vendor_published_at`，不得当作新浪发布时间。原件获取本身不声明 current 或执行资格。

模拟资格要求显式运行政策、可信状态映射、同一连续交易时段、源 TTL、精确身份/日历/规则及配置价界；确认在账户锁内重新核对原件、政策和当前余额。通过后的资格发布 freshness、reliability、阻断标记/原因及 `decision_scope=local_simulation_only`，只用于本地模拟预留；vendor-reported 状态与 paper-derived 价界不升级为交易所断言，受限 Publication 和其他消费者的原有标记不变。原定位回读只展示持久历史，不重授当前来源资格。

预览和锁内确认都要核对行情类型、原件用途与订单用途。仅盘中模拟兼容旧原件省略用途字段，显式空值、未知用途、用途冲突或夹带收盘证据包一律以 `SIMULATED_ORDER_MARKET_PURPOSE_MISMATCH` 阻断。收盘模拟必须显式声明 `close_snapshot_simulation` 并绑定同一收盘快照。锁内时钟到达原预览截止时刻即失效，不能签发预留凭据或写账。

`simulated_trading.historical_sellable_ledger_repair` 对自建模拟持仓使用可核验零起点、全部 V4 已应用成交/释放及当前 SELL hold 的完整证明。cutoff/proof 与逐行 before 值绑定预览，未知链或映射不修；apply/rollback 在共享账户锁下重验、CAS 并追加专属 journal，真实写入时间独立于证据 cutoff。历史重建与修复不构成实仓快照、当前报价或新的全局数据资格。

账户止损与公开新单共享上述受限模拟来源合同：实际源价参与触发和执行，锁内复核账户自动开关、阈值、成本、数量、hold、TTL 与规则/日历。追加的 V3 local market audit 必须绑定 Risk V2 外层 `market.content_hash`、实际执行价、原始捕获及策略/观测/本地接收时钟；它不能将全局 `must_not_use_for_decision` / `must_not_execute` 改成生产许可。`market_available_at_basis` 明确是本地响应完成时间，不是供应商发布时钟。源码与确定性合同覆盖不代替 opt-in 真实盘中正向来源验收；跳过不得记作通过。

### 2026-11-11 模拟公司行为的当前 Owner 写授权

`account.simulated_corporate_action_owner_write_grant` 约束有限、可撤销且绑定来源和政策的显式同意。真实 Session/CSRF、当前交易角色、物理账户归属、canonical source、显式配置政策、服务器 MAC、当前 grant 头和撤销分别复验；历史记录仅供撤销定位，不能成为当前权限。发现过期来源或相互冲突的映射时保留事实，不以旧版本回退或用户过滤消除冲突。

财务成功会改变物理账户更新时间；丢失响应后的精确重复必须先在同别名事务中核对原账本请求、相同 grant 的完整 Audit 事件及 Outbox，才可豁免首次物理更新时间比较。角色、归属、来源头、政策、有限时钟和撤销仍须全部通过。该例外只支持原回执重放，不允许新的阶段或更改金额；写入与提交前复验失败一起回滚。此权限不刷新市场或公告来源，不代替当前官方覆盖和普通用户端到端验收。

撤销准备独立读取本人不可变授权记录与原始来源元数据，包括已过期来源和授权；它们使用专用历史 DTO，不能通过 current 资格端口。旧签发密钥不再可验证时，当前本人 Session/CSRF 和精确持久 scope 仍可撤销权限；恢复旧密钥也不能移除已追加的撤销。页面保留原授权到期时间，撤销确认信封只使用当前真实会话期限，不能续期来源、政策或服务写权限。

2026-11-12 法定来源精确读回：`data_center.configured_statutory_bundle_evidence` 只按指定来源集及版本读取，校验完整原文字节、未改变的 publisher/catalog 配置、匹配成功的受控出网记录及原始采集年龄；查询结束后再次检查年龄，禁止将读取时钟写成源时钟。`source_observed_at` 保留来源集中最早的真实响应完成时间，`checked_at` 仅表示本次完整核验结束。fresh 只说明采集年龄；`reliability=unqualified`、`must_not_use_for_decision=true` 及 `statutory_legal_qualification_required` 保持明确。法律现行适用、政策启用、税务日期和财务写入均由独立下游合同限定，不从 active 配置或历史来源集授予；不隐式回退 latest 或刷新。

2026-11-12 模拟税务日期配置：`simulated_trading.configured_simulated_tax_date_convention` 只描述Owner已明确允许的模拟假设。购买和出售的开市日偏移、历史适用区间、账户/Owner/交易所、有限激活窗和批准引用全部显式配置；缺失、不唯一、未来或失效时阻断，不选择旧行。`known_at` 保留Config Center实际profile创建时间，激活/快照生成/生效/读取时钟独立保留。原成交时钟按发布日历的时区定位到明确开市日，未知覆盖不使用周末推算。规则与日期语义摘要独立于本次观察摘要；后者绑定实际原成交、配置和日历观察/读取时钟，刷新不会伪造新成交或新税额。结果固定标注模拟且不可作真实托管证明，不授予扣税或入账权限；真实账户仍需独立托管交割证明。

2026-11-12 公司行为更正：`simulated_trading.current_official_corporate_action_revision` 将逻辑事件根与实际当前公告记录分开，要求在明确核验时点已知、完整且无分叉/环的前驱谱系；已知后继会使旧版失去资格。原文必须实际留存，源首次观察与持久化时钟不能改为本次读取时间。当前事件头不证明市场覆盖完整、税务适用或写入授权。已有Owner授权合同同时覆盖更正整批的旧物理时间豁免：必须核对精确namespace、完整冲正/后继集合、原分录及其反向金额、连续Audit链和原Outbox；后续独立到账不混入更正集合，残缺请求不得获得豁免。

2026-11-12 模拟税务历史：`simulated_trading.current_simulated_tax_settlement_history` 从可验证零起点重放完整 V4 成交，并按精确原始事件定位逐行读回核验。取得与转让日期只由显式模拟规则和当前已发布日历映射，原成交、来源观察、记录及配置创建/激活时钟分别保留；连续开市日包括无成交日，不用可卖日或当前持仓倒推。既有独立登记日持仓证明必须与模拟税务口径一致，否则阻断。后续目标前缀以外的新事实不改变较早目标的语义摘要，刷新观察只改变观察摘要。读取结束时重新检查真实服务器时钟未倒退、规则和日历尚在有限有效窗，不能重写原观察时间来通过检查。凭据必须同时绑定实际规则摘要和完整历史身份，公开重算哈希不授予资格。该只读结果不可作为真实托管证明，也不授予法律/主体/证券适用或税务写权限。Account 的当前授权读取可显式要求 V2 `TAX_ASSESS`，默认仍为现金；V1、已撤销或已过期授权均不能据此获得税评估资格，扣缴路径尚独立受限。

2026-11-12 显式模拟税政策及当前评估组合：`simulated_trading.current_explicit_dividend_tax_policy` 要求逐账户/Owner/证券声明人群、交易所、CNY、登记日覆盖规则及有限适用窗，配置不初始化或推断；实际原文完整条款、原始采集年龄、原生修订集合及精确证券快照另行核验。`simulated_trading.current_tax_model_source_and_instrument` 保留原文和参考数据的全局未限定标记，只核对显式模拟模型的一致性，不构成真实纳税人或现行法律证明。`simulated_trading.current_owner_tax_assessment_model` 在同别名 PostgreSQL 事务中独立重建历史、政策及评估语义，再接受真实 Owner 的 V2 TAX_ASSESS 范围和必需 Audit/Outbox；变化、缺失、过期及最后校验时钟倒退均阻断。只读政策/证据不授予扣缴权限。时区政策语义摘要不含读取时刻，读取时点校验和持仓证明观测时刻仍独立保留；不得因重读生成新税负。真实组合的原生与普通用户整体验收仍按主计划§9独立执行。


2026-11-13 当前公司行为官方窗口：simulated_trading.current_official_corporate_action_window 只提供有限前置证据。使用既有显式配置和账户零起点，期限从原始最终列表核验时刻计算；每个成员实际回读原文并核对精确持久记录、证券、修订、原观测及摘要。第二次原文读取后检查时钟，再有限重读策略和来源元数据，最后检查完成时钟；过期、跨日、倒退或中途修订均阻断。freshness/reliability 与窗口状态一致，但 must_not_use_for_decision 始终为 true、原因 window_evidence_only，不授予财务写入、税法适用或来源整体覆盖保证。Application 自持不可变策略证据契约，组合根逐字段投影现有配置，不新增默认策略或时效。配股发行与结果只从各自完整原文读取：认购区间与清算停牌区间分开、发售比例与实际比例分开，实际除权日必须由已确认结果明确声明。普通用户入口、锁内审计绑定及真实当前窗口仍须独立验收。

### 2026-12-16 已发布基金净值的成员与可用时间

写入与选取候选前按基金、净值日、来源核对输入。同键只合并完全相同的行，金额、抓取时间或来源证据冲突须整批拒绝。候选须与请求的自然键、来源、中国市场净值日和三项数值一致，禁止多个键共用主键或同一身份返回不同证据。带证据的输入还须逐行匹配原件标识、摘要、时点与附加字段。旧式无来源凭据查询只能读取库内已有的证据，不得据此生成发布时间。

成员摘要不含缺失请求。复用当前净值发布前须另核对发布键、请求数、候选数、选中数、缺失数及冲突状态。同一摘要下覆盖不一致时保留旧快照并拒绝本次复用。

完整发布沿用原标识。新部分发布在原标识下，按基金代码、净值日、来源组成的完整请求自然键集合去重排序，以版本化 JSON 编码派生发布 ID。仅在请求身份、成员证据及原有策略检查均通过时复用。等量替换缺失项或旧部分发布缺少请求身份证据时，拒绝复用并保留原记录。发布 ID 只能用已知输入核对，不能还原缺失清单或证明全池覆盖。

完整和部分净值写入均在事务内锁定激活策略，复核版本、覆盖和证据要求。发布 ID 或同一发布键与成员摘要已有记录时，不允许覆盖。仅在没有指针行、原记录仍为未封存的 `published`、发布身份和时点可核验、成员及独立覆盖行完全匹配时，写入端可以原样返回旧结果。旧策略重试保留原运行 ID、发布时间和覆盖生成时间，拒绝早于原发布时间的请求。版本化策略仍拒绝改写元数据。空指针行、错配指针、撤销或恢复过的版本均不能走此路径。重试不激活指针，不使用重建的覆盖 ID 证明请求身份。缺指针时 `get_current` 仍返回空。

事实变化形成新摘要时，沿用严格递增的发布时间检查。新发布正常取代原版本并保留历史成员和覆盖，不能靠重放旧事实恢复被取代的版本。

通用发布回退涉及 `fund.nav` 时，首次恢复和精确重放都须核实目标成员能否从库内事实兑现。先读取成员定位事实，按主键顺序分批锁定事实，再锁定目标发布和成员并重读。成员必须未变，数据集、事实表、主键、自然键、来源证据、事实内容摘要及按原策略编码重算的发布摘要均须匹配。事实缺失、原行被修订或冻结证据不符时拒绝，不降级已有发布，不追加回退、审计或发件箱记录。回退不激活读取指针，按时点返回的发布元数据不能单独证明净值可用。

`query_published_fund_nav_series` 先核验整批策略、摘要、可用时点和新鲜度，再用同一快照中的成员限定基金代码、净值日、来源和事实主键。请求范围内缺行、重复行、错误来源和同日单位净值冲突均须阻断。返回条数必须为空或正整数，核验通过后才截取。

版本化发布按成员摘要回传 `available_at`，缺失时阻断，早于中国市场净值日的时间视为冲突。旧摘要未绑定此字段，保留原返回结构。L1 必须另行核对来源原件与截止时间，缺少可用时间证据不能计入覆盖。不得以净值日零点或抓取时间代替实际可用时间。场内 ETF 的交易价格仍按行情和价格发布契约读取。

默认基金净值接口保留版本化成员的来源、可用时间、抓取时间和最多六位小数的净值。可用时间不得晚于抓取时间，抓取时间不得晚于发布时间。标的、精度、时序或证据版本冲突时整组返回 HTTP 409，已阻断的发布即使残留数据也不返回净值行。旧摘要不补造时间，显式日期区间仍使用历史查询格式。

从数据库读出后逐项比对十进制原值与转换结果。无法精确还原时以 `fund_nav_precision_loss` 阻断整组。L1 回读使用 `scripts.review_personal_etf_close.verify_etf_nav_readback`，核对已认证接口与独立验证的原件及发布标识。调用方先核对来源资格，传入同一截止时刻独立读取的交易所正式日历。个人收盘验收重验日历指针、有效期、交易所和当日开市状态。净值日必须等于上海时区的验收日，原件可用时刻不得早于收盘。收盘时刻只作下界，不代填来源时刻。即使接口和留存原件均为同一前日净值，也不能算作当日覆盖。旧版无可用时间、同日重复行、过期、时点晚于截止时间或原值不符均不可计入覆盖。

净值原件的离线解析通过 `scripts.parse_fund_nav_declarations.nav_declaration` 定位数据声明并保留原文区间。允许同行声明，不执行脚本，拒绝重复声明、重复键和非数据表达式。日期标签不代表可用时刻。非财务 JSON 原始响应流发生 urllib3 读取超时或协议错误时，分别记录 `PROVIDER_RESPONSE_STREAM_TIMEOUT` 或 `PROVIDER_RESPONSE_STREAM_ERROR`，按一次失败尝试处理，不换路重发。审计缺失时保留隔离和原始请求意图，不能推定额度未使用。

净值写入只接受原件验证器明确返回布尔值 `True`。带可用时间的历史行须具备合法的源记录标识、原文摘要及时间顺序，缺失或冲突时禁止生成带时点的发布候选。自然键与规范化行摘要不能替代原件。版本化净值读取须在截取条数前逐项核对事实与发布成员的可用时间、抓取时间、源记录标识和原文摘要，任一不符即阻断。旧版无可用时间的观测不补时间。数据库写入后按原精度核对数值、抓取时间与证据，任一项不符须回滚整批。既有证据不得被无时间的同步覆盖，历史行补充可用时间须另走修订流程。当前来源缺少可验证时刻时继续隔离。

日净值实体仍由 `domain.entities.FundNavFact` 构造。`domain.fund_nav` 校验数值、可得时点和原件标识，按中国市场当地日界判断净值日期。`legacy_sdk_bridge.fetch_nav` 在请求前选择 SDK 参数，接口缺失时返回空结果，调用出错后不得换参数试探重发。写入时先按基金、净值日和来源定位记录，再由 `publication_fact_evidence.nav_row_matches` 按原始时点、来源凭证和精确数值核对，任一冲突回滚整批。

### 2026-12-17 全市场财务日期隔离复核

深交所财报须保留两遍核对过的正式清单行。以正整数 `annId` 的十进制文本核对公告编号，另存清单行 `id` 与 `attachPath` 中的 PDF 文件编号。文件编号和清单行编号均不得用作公告编号。全市场隔离验收与个人研究回读都须核对清单中的公告日。全市场隔离候选摘要绑定所选清单行，重读时即使日期相同也要拒绝清单行或附件变化。保留 `publishTime` 原文，仅按公告日使用，不能推断精确发布时间。

跨日历有效窗的批次须保留每个 V3 见证解析时的原始发布和指针。按原始 `known_at` 重算下一开市时段，并通过 V3 历史读取核验当时的正式发布区间、原件和审计。验收时再独立读取各交易所的有效当前发布。续发必须晚于原见证，数据集、策略、有效期规则和下一开市时刻必须一致。候选摘要绑定当前指针和原始见证，旧响应的有效期不延长。

隔离读取器在正式日历和 V3 各自要求的事务前后，用同一数据库连接分别开启只读可重复读快照，重核整批记录、原始审计、批准目录与独立固定的公告清单。两次候选回读仍须使用不同后端。公告编号、原件摘要、获知时间、指针或入库证据出现差异均阻断。此路径只构建隔离候选，不授予生产发布、盘中使用或交易资格。

#### 研究池净值事实的入库批次

[净值仓储](../../apps/data_center/infrastructure/fund_nav_repository.py) 负责写入和保存点管理。[净值证据核验](../../apps/data_center/infrastructure/fund_nav_publication_evidence.py) 在同一仓储实例内核对原始审计、持久化行和候选绑定，沿用写入事务。调用方仍通过 `FundNavRepository` 操作。

首次入库前，原受控采集方用 `NavSourceBatch` 交接冻结批准、全量物理请求、十份主行、逐条发布时间关联、核验时刻和截止时刻。此时不得预填事实编号、事实内容摘要、签发或发布时间。用 `NavIngestionReplay(source, verifier)` 核对原件。它与发布端共用 `validate_nav_sources`，按主请求编号关联补证，按冻结代码顺序输出十个单位净值。需要舍入、缺行、补证关联错误或原件被替换时整批停止。

`NavIngestionVerifier.reopen_ingestion` 须独立认证整批范围、核验时刻和截止时刻，按主请求重开原始审计、实际运行、入库批次以及已登记的载荷摘要。禁止从正文摘要或待验事实反推。

采集方须先核实专库、写入身份、原连接和事务、批准范围及持久占额。在该事务内创建 `FundNavRepository(replay, reopen_audit=replay.reopen_audit)`，调用 `ingest_research_group()` 整批写入并取得十条候选。仓储在同一保存点内完成写入与 `resolve_ingested_group()` 读回。使用该回放对象调用只返回数量的 `bulk_upsert` 时同样执行完整读回。同键旧行质量不合格时，即使调用方捕获异常，其他九行新增也会随保存点回滚。写入和候选查询前后重验原件及冻结范围，每只基金必须恰好出现一次。禁止分批、用相同记录补足数量、换用其他审计回调或在自动提交下分别办理。

`resolve_ingested_group()` 按冻结代码顺序返回十条 `NavExecutionBinding`。主键、内容摘要和净值取自实际候选行，原始运行和入库批次分别从对应审计取回。缺行、质量不合格、原件失效或比对冲突时必须让异常退出外层事务，整批回滚，不退额、不重发。不得从测试输入、行号或响应推造主键。结果只供后续独立执行核验使用，不能授予写入或发布权限。发布前仍须独立复核全部执行、审批、时间和成员。

原受控采集方在独立专库中通过 `FundNavRepository` 写入时，须同时注入逐条验证原件和发布时间的 `source_time_verifier` 以及 `reopen_audit(fact)`。后者从已认证的原始请求、逐条证据与运行登记重开对应的 `RawAuditReference`，不得从待写值、时刻或响应摘要反查猜选。调用方先核准账户、独立目标、事务、额度和成员，确保核对与落库期间使用同一受控连接。专库发布角色仍只有事实读取权。普通同步不注入此回调。

仓储核对同库原始审计、两个运行编号、内容摘要、成功状态、供应商、能力、原文摘要和实际取回时间。仅新事实写入审计的 `ingested_run_id`，不得使用采集 `run_id` 替代。同批不同事实不能共用同一主请求审计。结束前重新核对原引用，候选选取时再次匹配。缺失、变更或已有同键行的批次不符即停止，禁止补写旧行。写入回滚不退还外部额度。原件核准、完整组校验、发布审批与独立读回仍须分别完成。

### 2026-12-25 个人研究池 ETF 净值原件核验

`validate_personal_research_nav_group` 只核对一组已收集的材料。调用方提供经独立批准的交易日、窗口、10 只场内 ETF 及各自来源。冻结的 24 个标的中另有 14 只股票，不进入净值组。验证器须核对同一批准下的日历、完整外呼账、采集与入库执行、事实和各环节时钟。缺少可信验证器时不得生成合格清单。

对留存的 `pingzhongdata` 主响应，`scripts.decode_research_nav_primary.nav_request_v1_bytes` 按原始 `nav-request.v1` 重建本地请求描述。摘要覆盖按键排序的紧凑 UTF-8 JSON，包含代码、目标日、已冻结的身份摘要、方法和 URL。只有这些字节与原意图、回执和物理请求记录一致，才能继续。不要将描述中的本地身份材料发送给供应商。

可信验证器必须从批准范围、有效来源登记和实际传输审计独立取得 `AuthenticatedNavEndpoint`，核实供应商编号、净值资格和该端点的独立许可。此解码器仅适配登记类型为 `akshare` 的来源。申请地址、最终地址和获准地址均须精确匹配对应基金的 HTTPS 端点，且范围、请求和审计摘要一致。不能从东财域名、兼容格式、成员标签或发起意图反推来源授权。缺少外部绑定时只允许检查历史原件。

可信验证器在独立核实来源和请求账后，可在 `decode_primary` 内调用 `decode_primary_nav`。它核对原始时区文本、请求窗口和正文，按上海日期精确匹配唯一当日行，以原始正文字节的左闭右开区间定位该行。UTF-8 BOM 和多字节前缀均计入偏移。此格式缺少源记录标识，返回的 `source_record_id` 保持为空，后续仍须凭可认证的官方补证绑定同一原件、行和标识。单独检查历史材料用 `inspect_primary_nav`，其结果不含审批、时刻或执行身份。

默认每只 ETF 必须在主响应中有当日净值行，且可由独立发布时间证据精确定位。用原文核对来源、记录标识、净值日、精确十进制单位净值和行摘要。补证可共用一次物理响应，每个成员须有单独可核验的证据行。净值须大于零、小于 10 的 12 次方，并能无舍入地保存为六位小数。不得根据响应头、抓取时间或收盘时间推算发布时间，不得用正文或行摘要猜填事实或入库身份。

批准窗口包含起点、不含终点。两类请求的起止都须在同日窗口内。先校验原始时区文本。精确发布时间已知时，须不早于真实净值日的收盘时刻，且不晚于两次响应各自的完成时间。两次抓取完成后才能依次核验、签发和发布，均不得超过独立截止时点。

**2026-12-30 Owner 核准的 L1 日频口径**　仅限冻结的 24 只个人研究池中的 10 只 ETF。批准范围显式绑定沪深各自前一开市日，按同一截止点从两所正式日历独立重开。收盘日与事实净值日分别留存。在收盘日和该基金所属交易所的前一开市日中，只选截至截止点已公开的最新合格行。不得按自然日推算、跳过已公开的新行、用旧行掩盖冲突或补计历史样本。未显式批准该口径时沿用当日和精确时刻的要求。

同一免费公开页的匿名见证走 `scripts.reopen_research_nav.ReopenedNavArchive`。仅受管组合端可传入独立只读回调。重开整轮批准、全量尝试账、逐只已核原件与主取确认封套、异机见证审计和截止点最新披露登记。两端身份、凭据隔离、匿名传输、时差区间、原件摘要和登记来源须由保管端核定，不从待验请求、当前指针或写入结果反推。复核两份响应里最新合格原行的真实字节，允许字节位置不同。只处理已确认没有精确披露时刻的上界证据，已知精确时刻必须按原精确证据路径处理。

`ingestion()` 沿用原始入库审计复开；发布和独立核销用各自的只读保管端重新构造实例，以 `open_group(publication_id)` 向 `verify_nav_originals` 提供对应版本。截止点、独立版本、日历或任一原件无法复开时终止。该入口不提供操作授权、提交见证或额度证明。

逐只核对主响应、独立公开原件、两次真实请求审计、原文字节区间、同一条记录的版本和金额，并独立证明没有更新的合格披露。精确披露时刻已知时保留原时刻。未知时 `available_at` 保持空值，只有单独的公开观察原件可证明 `available_by`，上界须与该独立补证响应完成时刻相同且不晚于截止点。不得把上界、主响应抓取时间、页面更新时间或日期标签填入精确时刻。原件缺失、未覆盖该成员或无法判定最新性均停止。L3 的精确时刻要求保留。

专库逐条保存并复核原始净值日、可用证据及绑定摘要，新增事实按本次收盘日占额。已存在的同键事实按原有完全相同条件复用，不覆盖旧审计。仅在受限专库、实际获批的版本化发布策略和原件全部通过时，L1 读端才可返回带上界的读数。策略仍要求精确时间时继续阻断，普通查询、全市场发布、交易和其他 412 项验收不变。试点日不计入随后五个连续合格交易日。

主请求与补证分账，主请求逐只核对，补证按实际物理批次计数。失败、重试、跳转、重复或无法关联的请求均阻断整组，仍须在外部审计账中保留全部尝试。返回的摘要仅用于完整性复核。此函数不发请求、不持久化额度、不写事实或切换读取指针，也不授予发布、交易或计日资格。撤回本项时停用该核验入口，保留原件和请求账，禁止降级接受缺证数据。

### 2026-12-25 个人研究池收盘回读的时间文本

报价、日线、估值和 ETF 净值的回读在比较时刻之前先验证原始时间文本。日期和时间用 T 分隔，须精确到秒，小数秒最多六位。时区须为 Z 或明确的 ±HH:MM，偏移绝对值至多 14 小时，分钟为 00 至 59。未知偏移 -00:00、越界偏移和超出微秒精度的文本均拒绝，避免解析器将不同输入归一成相同读数。合法偏移按同一瞬时比较。此项不补造来源发布时间，也不改变来源资格或授予验收日。

#### 专库净值候选准备

实际摄取提交后，受管控制器在专库独立准备账号上调用 `stage_research_nav(archive=..., reopen_approval=...)`。每次从独立来源重开有效准备批准，核对专库身份、历史、预设专用键和指针、十只执行绑定、策略全文身份、时限及原件。只允许在既有专库追加不可见候选、覆盖和成员，更新该候选的成员封存时间。拒绝普通键、未批准来源、已存在候选和有权切换指针或签发核销命令的准备账号。

返回的 `NavPublication` 由保管端与实际执行原件独立核实后登记。缺件、撤销、提交不明即停，保留原件供核销，不重发。不以准备结果授权激活、计量或交易。停用时先停准备和签发，独立核清在途后撤回准备权限，保留原指针与历史。

仅准备阶段使用 `preparing=True`。日历与逐只最新披露按实际复验时点重开，保留原批准截止点。到达截止点后准备凭证失效，独立读取须按截止点重新核对最新披露和两所日历，并与当日市场读口逐所比对。缺件、时间超界或版本冲突均阻断。

#### 激活和回退前的独立核验

`validate_nav_execution` 只检查一次拟议的指针变更。验证器须独立核实批准的 24 个标的、固定的 10 只 ETF 及来源、完整组清单、事实和计量记录。核对目标物理库和受限角色，分别排除全市场库与既有只读库。取得本次操作的账户授权租约后，须在同一事务重新核实连接身份，使用可信当前时间复查租约。调用方自行提供的库名、标志或历史时钟均不能证明资格。

激活须匹配预期指针及其版本。首发撤回恢复空指针并保留版本记录，后续回退只能恢复最近一次激活前的精确发布和成员。已有事实按原身份复用，不重复扣额。回退不退还已用额度。每日 72 项与三季报累计 140 项分别核算。请求结束时间不替代发布截止时间。

预检只比较可见的当前状态、上次变更和目标。实际执行还须在写事务内查验完整历史、共享额度及授权，锁定并复核指针，原子完成切换、计量和强制审计，再从独立读取端确认结果。受管身份与权限仍须由独立控制方提供。任一证明缺失时停止执行，不得回落到普通库写入。

### 2026-12-25 个人研究池三季报更正清单与原文核对

独立读端先认证冻结池中的 14 只股票和交易所、日历、收盘窗口、当轮资格、已封存的完整跨轮账本及每次真实出网审计。每家两遍，每轮 28 次，总计最多 168 次，不重试、不追页。清单额度不含任何附件。请求先留意图，超时计费，未决占额并停止。校验器只能核对传入材料，不能证明账本未被删减、签发许可或预占额度。

2026 年 12 月 30 日收盘在认领前停止，Owner 批准的条件顺延生效。冻结池补证、受限写入与沪深日历取证仅延至北京时间 2027 年 1 月 15 日 00:00 前。保留累计消耗、窗口、日历覆盖、租约、审批和逐日绑定要求。仅[主计划 §3.3](../plans/release-blocker-closure-execution-plan-2026-08-29.md#2026-12-30-个人研究池首日收口)明确的一家公司可在两遍完整清单命中后，按独立授权核实最多两份官方终结材料，独立累计最多两次物理请求。不得凭清单校验通过直接派发。

`scripts.review_personal_listing_binding.bind_listing_round` 复用 `verify_listing_round`，逐遍从 2026 年 10 月 1 日核到当日，核对实际请求起止、正文、请求摘要与独立审计。沪市按组检查首页总数，保留同组主公告和全部附件顺序。深市经数据中心原件接口 `decode_szse_listing_rows` 离线核对日期范围、证券和原生标识，拒绝重复清单或文档编号。该入口不采集数据，也不证明整页覆盖。审阅使用原生 `annId`，不得用清单或附件 UUID 顶替。三季报对应的原生条目须与发行人证据相同。沪市纯日期不补钟。深市保留时分秒原文，仅用于发现同日与采集完成时间的矛盾，不能据此认定精确可用时刻。

以独立审阅方已认证的 `reopen` 和逐只封存摘要作为输入。摘要按 `_decision_digest` 覆盖版本、轮次、截止时刻、按遍次排列的两个正文摘要、完整审阅对象及人事公告 PDF 摘要。禁止从待验答案自制可信摘要。将返回的读取函数传给 `FinancialReadbackEvidence.reopen_amendments`，继续沿用 `verify_amendment_review` 与研究池跨成员去重。缺审阅、清单缺行或换序、原件不符、截止后才可知或尚待鉴证时阻断。离线映射和模拟样本不计日，也不授予任何写入权限。

标题规范化后同时包含“会计差错”“专项鉴证”“延期”的公告，即使省略“更正”也须保留财务待核状态。人事变更的核实结论不能解除该阻断。

逐只审阅摘要不覆盖独立运输账。调用方须另行冻结并鉴别整轮原始请求意图、起止时刻、物理审计引用、批准范围和授权。无法独立验证时停止，不得用待核材料自证或重试补齐。

### 个人研究池净值专库的 PostgreSQL 连接核验

在独立进程内，调用方须持有 Account 授权围栏，使用同一条 `default` 连接和由 Django 管理提交的最外层事务。`read_nav_postgres_observation` 在两次读取前后核对连接、后端进程、事务标识和授权代次，并核对数据库标识、角色、事务状态和租约时间。手动关闭自动提交后再进入首层 `atomic` 也会被拒绝。读不到 `pg_control_system()` 或发现漂移时停止，禁止提权或用配置值代替实测。手动事务由调用方负责回滚或关闭。

写入前调用 `validate_nav_postgres_execution`。它将现场观测交给受管验证器的 `read_connection_evidence`，由验证器在同一事务内独立核对实例、连接标识、对象权限、唯一写入方、路由和缓存。证据必须绑定本次观测时刻。`validate_nav_execution` 继续核验冻结池、专库与排除库、租约及原有全部执行条件。返回前复读会话，末次观测不得早于首观测，须在租约到期前且经 `verify_clock` 独立核实。激活时末次观测仍须属于获批的上海日期，请求窗口结束不影响该日的执行资格。回退可跨日。时钟核验后再次检查原连接与账户围栏，核验失败时标记事务回滚。

履行 `verify_head` 的锁定与完整历史验证后，受管验证器须通过 `read_pointer_binding` 独立提供该池获批的发布键、锁定行编号及与本次租约和历史头对应的激活编号。专库探针在同一账户围栏、后端进程和事务内，从 `fund.nav` 实际指针表读取唯一匹配行，核对发布编号、摘要及激活编号。不从请求选键，也不默认使用 `current`。恢复旧发布时，须按独立留存的历史确认激活编号，不能从操作版本推算。

首次激活前和首发撤空后均须有真实空指针行，发布编号为空值，摘要和激活编号为空串。撤空后的操作版本须在独立历史中保留。缺行、证据缺失、身份冲突或事务变化均阻断并标记回滚。探针不建行、不修复指针、不激活发布。

返回的快照不授予写权限。提交前须重新核验授权与时间。缺证时禁止降级到普通库。

#### 专库受限执行与独立回读

`execute_research_nav` 只接受已预留的操作编号和受管依赖。独立进程将专库绑定为 `default`，使用专用本地缓存、唯一写入角色和无普通库路由的运行身份。不得从请求、普通环境变量或当前指针推导审批。控制方须持有完整 Account 授权图的最新证明，在 Django 管理提交的最外层事务内接入 `caller_owned_account_authority_generation_fence` 和 `capture_active_account_authority_physical_provider_identity`。账户代次、物理连接、后端进程、事务号、授权范围及时钟在发放、写入和提交边界均须保持有效。

System Audit 在同一 PostgreSQL 写事务内复核账户时，已有有效代次锁才可复用它保护的六张身份来源表。V3 范围仍按原选择器和数据库时钟重读完整授权图，检查读毕时刻仍在有效期内。锁与事务或连接不符即阻断。没有代次锁的事务保留原共享锁检查。禁止给研究写方追加账户来源表写权限。

[专库结构](../deployment/data02-research-nav-postgres.sql) 只供另行获准的独立研究库一次性建置。禁止作为普通迁移运行或启用冻结的 0122。建置者须在单事务内使用独立的受限对象所有者，预建唯一空指针、冻结的范围记录与经过核验的候选。只允许指定研究池发布键，排除 `current` 和 `execution`。所有者不得允许登录角色继承其权限。撤销公共建表权，检查函数、表、列、默认授权与搜索路径。运行角色只读受保护数据，另准许执行锁定与受控切换函数。独立读角色不得执行切换。两者须获准读取物理实例标识。只允许独立审批服务插入一次性命令，普通运行角色不得签发、改动或删除命令。数据库内的切换函数只按批准原文执行，摘要仅用于核对原文。

**受管方按调用端核对专库对象权限**

核对 [`execute_research_nav`](../../apps/data_center/infrastructure/personal_research_nav_writer.py) 的独立身份材料。目标库和每个排除库均需 `instance_id`、`system_identifier`、`database_oid`、`database_name` 及认证端点。提供完整市场库与原只读库排除清单和不可达证明、运行身份及代次、批准的池与绑定摘要。将 `NavLedgerScope.digest` 对应到 `scope.policy`，逐项匹配 `pointer_id`、`publication_key` 及 `scope.writer`。单独提供读角色及审批服务身份。恢复专库不得同步回退独立保留的预留、批准原件和提交见证。

| 身份 | 有效权限差异 |
| --- | --- |
| 运行写端与独立读端共有 | 本库 `CONNECT`，`public`、`research_nav` 的 `USAGE`，`pg_catalog.pg_control_system()` 的 `EXECUTE`。只读 `research_nav.scope`、`journal`、`audit`、`outbox`，以及 `public` 下的 `data_center_canonical_publication_pointer`、`data_center_canonical_publication`、`data_center_publication_member`、`data_center_dataset_publication_policy`、`data_center_fund_nav_fact`、`data_center_raw_audit`。 |
| 仅运行写端 | 执行 `research_nav.lock_scope()` 与 `research_nav.apply_change(uuid,text)`。Account 围栏另需表级读取 `public.account_authority_generation` 和执行 `public.account_authority_generation_lock()`，禁止执行 `account_authority_generation_bump()`。无需直接读写审批表。 |
| 仅独立读端 | 发布查询还需读取 `public.data_center_dataset_contract`。未决核销须能读取 `research_nav.approval` 的 `operation_id`、`backend_pid`、`digest`、`payload`，并能调用 `pg_xact_status`、`pg_visible_in_snapshot`、`pg_current_snapshot`、`pg_current_xact_id_if_assigned`。独立后端使用可重复读只读快照，不执行锁定或切换。 |
| 独立审批服务 | 独立登录仅需本库 `CONNECT` 和 `research_nav` 的 `USAGE`，对 `research_nav.approval` 仅需上述四列的 `INSERT`。不能使用写端连接、执行切换、覆盖或删除审批。 |

写、读登录均不得有角色成员关系、建库建对象权限、受保护对象所有权或直接写表能力。按 [`require_restricted_nav_role`](../../apps/data_center/infrastructure/personal_research_nav_store.py) 核对全部十二张表，同时核对列级、PUBLIC、默认权限及转授权。保留延迟触发器 `nav_commit_guard`，运行登录不得直接执行 `commit_guard()`。

受管方还须分别证明两类所有者的权限，不能把测试建置账号的权限照搬给运行登录。

- 专库函数所有者须能读取 Account 代次，按 `lock_scope()` 锁定范围、账本、审计、出站、指针及六张发布和证据表，按 `apply_change` 锁定审批、读取成员、更新发布和指针并追加账本、审计和出站。发布表更新限 `state`、`updated_at`、`superseded_at`、`published_at`、`reinstated_at`，指针更新限 `publication_id`、`publication_hash`、`activation_id`、`updated_at`。专库 DDL 未建这些 `public` 对象，也未提供跨所有者权限。须按目标版本核实实际锁权限，缺失时保持停用。
- [Account 代次围栏](../../apps/account/infrastructure/account_authority_generation.py) 在写端同一专库事务内验证。代次表、两个围栏函数及现有 22 张来源表须符合[所有者和权限闭包检查](../../apps/account/infrastructure/account_authority_generation_acl.py)，来源表的 `acct_auth_gen_stmt` 和 `acct_auth_gen_truncate` 均须按契约始终启用。仅复制代次行或提供另一库的证明均不满足条件。围栏检查不要求把来源表写权限交给净值登录。

- `NavManagedAuthority.reserve` 在写事务之外持久保留唯一操作编号，先于放行核实上一笔已独立结清。按已认证的账户主体、租约和数据库身份重开所有原件。每次 `authenticate` 必须独立核对审批、完整历史头、实际来源组、运行身份、路由、排除库、授权代次和可信时间，包括空历史。签发方必须用原始证据独立构造完全相同的命令，锁定的头未变化时才可通过单独连接写入 `approval`。禁止照抄写端传入的摘要充当授权。
- 锁顺序为 Account、共享范围、账本和审计、指针、专库发布与证据表。短时表锁只适用于独立小池。所有写方共用同一范围锁。其他三类和三季报由各自受控写方同事务追加 `SharedBatch`、原始审计与出站记录。每项必须凭历史批准和对应键的实际写入核验。日内报价、日线、估值、净值分别最多 24、24、14、10 项，三季报另按获批期间和单元累计最多 140 项。每次完整重算，撤回不退款，复用同一事实不重复扣费。
- 按原审批核对所有版本的十只 ETF、封存清单、版本化策略、真实事实及原始审计，包括已撤回的历史。只有整组新候选可以激活。撤回仅允许逆转最近一次真实激活，恢复前版原激活编号或撤至空指针，继续保留操作版本。新激活使用新的操作和激活编号。切换、账目、强制审计和出站记录共同提交。
- 每次重放都要核对同一清单摘要对应的完整净值组，包括成员数、主取、补证及物理请求总数。各计数必须为整数，拒绝布尔值。撤回或再激活不能改写原清单的计量。
- 提交后使用独立只读角色和单独后端，在同一只读快照内逐只调用 `query_published_fund_nav_series`，显式传入批准的发布键。撤空时逐只确认缺少发布并拒读。任何结果不明、时效失败、回执缺失或核销失败都不得重发或继续后继命令。保留编号并由独立控制方核查实际指针、完整共享账、审计与出站记录。恢复须重新审批，禁止手工改指针或冲销额度。

本地隔离验证使用合成批准和事实。受管审批、原始来源与历史保留、专库建置、外部计量写方和独立核销服务须另行交付并验收。停用时先停止发放新审批，隔离在途操作，停用签发端插入审批及写端调用两个受控函数的能力。保留只读核销、账目与恢复材料。权限撤回不能代替已提交操作的业务回退。不自动改写普通入口或回切全市场库。

#### 发布成员与每版原始材料

`NavGroupArchive.open_group` 只按发布编号从独立原件库重开该版的批准、主体、原始请求与响应、发布时间补证、原执行和入库批次、时钟及可信解码器。提供方须独立认证审批、来源登记、请求完整性和实际执行。生产代码没有默认签发方，原件不可得时禁止用请求对象、当前批准、派生摘要或本地测试数据代替。

写入、回退、独立读回和未决核销按发布编号找到唯一的原激活，调用 [`personal_research_nav_originals.verify_nav_originals`](../../apps/data_center/application/personal_research_nav_originals.py) 重新运行 `validate_personal_research_nav_group`。先核对原批准、完整组和实际请求计数，再按基金代码逐一比对十只 ETF 的日期、来源、事实编号和内容摘要、原审计编号和摘要、执行及入库批次、载荷摘要。保留的原件顺序不影响对应关系。已撤回、被替代和恢复的版本均使用各自的原件，恢复前版不改变原版的发布时间。

在专库锁或独立只读快照内，逐只核对原文十进制净值、真实记录标识、抓取完成时间和补证的公开发布时间。组证据的发布时刻不得晚于原激活操作，原版实际发布须在独立截止时间内。原请求窗口与发布截止时间分别校验。相同组摘要、已封存清单或真实审计编号单独均不足以通过。若要停用原件库接线，先停止放行并保留全部未决编号、原件和账目，禁止跳过逐成员检查。

提交后确认与未决核销共用专库读端。每次在同一快照内按批准的发布键读取十只 ETF，逐只将返回净值、抓取时间与已核原件比对，按主请求编号关联补证的公开时刻，将返回的发布时间与该版本库内实际发布时间比对。恢复前版时沿用该版的原始发布时间。仅接受 `fund.nav`、`fresh` 且无阻断原因的有效发布。任一成员不符即停止确认，保留原预留并禁止重发。普通基金页面的 `current` 和历史查询均不能替代专库回读。

#### 专库读数交给个人研究池

仅成功激活且外部核销确认后，`execute_research_nav` 返回的 `NavReplay.readback` 才带有这一批十只 ETF 的独立查询结果。读端保留实际返回的净值、来源、净值日、公开时刻和抓取时刻。读完最后一只后在同一快照内读取数据库时钟，须不早于读端起点且不晚于原件截止时刻。读端起点不得早于写端末次观察。纯账本重放、撤空、恢复前版和未决核销均不交付当日读数。读后若出现异常，保留预留并按未决流程处理，禁止重发。

原控制方独立保留并认证整批回执及对应的批准、实际目标、操作编号、交易提交见证和当日最终指针。使用批准的 `NavLedgerScope` 配置 `FrozenResearchScope.nav_book`，由 `reopen_nav(session, cutoff)` 只读返回该日该截止时点独立保存的已确认记录。回读方必须核实同一授权、专库与核销摘要，排除后继、撤回和过期，不得直接回显待比对对象或根据账本重建读数。可以复用已独立核实的不可变原件，不另发采集请求。

十只 ETF 的 `FundEvidence` 各自使用独立核验的 `EtfNavEvidence` 和完整的同批 `readback`。单日及五日比对均检查冻结池、发布键、批次、截止时点与每只基金的实际值。专库模式拒绝普通基金接口响应，普通模式也拒绝专库对象。缺少独立登记、原件或确认时停止。比对不签发授权，不解除决策阻断，不计入合格交易日。

#### 净值未决操作的独立只读核销

`reconcile_research_nav` 按原操作编号从独立保留端重开预留、审批、原始 Account 租约、当时的物理库和排除库清单、完整历史前缀及提交见证。必须使用与写入方不同的只读角色和 PostgreSQL 后端。该角色须获准只读核对对应审批的操作编号、后端进程号、原文和摘要，并能读取原事务的状态和可见性。不得授予签发、切换、修复或直接写表权限。

每次核对都在专库只读快照中执行。先验证原审批和实际事务号，再比对实际指针、逐笔计量、历史发布及原始事实、审计与出站记录，按获批键逐只执行真实净值查询。最终判定前重新打开独立证据并在新的只读快照中复核。并发后继改变历史头时停止核销，不将后继读数拼接到原操作。

| 判定 | 必要证据与处理 |
| --- | --- |
| `committed` | 原事务已提交，独立提交见证、完整新增记录、指针与净值读回均一致。 |
| `rolled_back` | PostgreSQL 明确记录原事务已中止，独立回滚见证和原完整前缀均一致。仅缺账本行或仍有审批不能证明回滚。 |
| `pending` | 缺失独立材料、事务仍在进行、状态过旧不可查、快照尚不可见或读取不可用。保留未决状态。 |
| `conflict` | 原始身份、见证、历史头、计量、指针或实际读回相互矛盾。隔离该操作，交控制方核对原件。 |

全部判定均不写业务数据、不自动重试、不解锁预留、不退款。独立控制方须另行处理核销，后继执行仍需新操作编号和新审批。撤回本入口时继续保留预留、原始批准、实际提交见证和账目，禁止仅凭客户端异常推断失败。

审批端保留原审批整行。独立保管端在各笔写事务结束、下一笔追加前，以专库只读身份调用 `read_research_transaction`，按原预留的写事务号取状态、快照可见性、审批与当时的完整末行，另行封存。观察不签发或确认操作，事后账尾不能代替当时的见证。控制方在每次重开时独立认证来源、有效读取权限、原预留与确认凭证。不得从写库反推授权、已确认状态或原件。

`ConfirmedQuotes`、`ConfirmedTables` 把原确认时刻和原审批与该笔独立观测比对，再交原读口重验含后继的完整历史。`RetainedNavSource` 依据原事务观测和批准原文向 `reconcile_research_nav` 提供见证。已提交激活还须在两份新快照逐一比对独立封存的原 `NavReadback`，只有一致时才随核销结果返回原读数。旧核销结果没有读数时不可充作独立发布读回。

#### 每一条更正清单的独立出网复核

`scripts.review_personal_listing_audit.verify_listing_checkpoint` 是原控制器可接入的单条只读核对入口。它不发请求、不登录数据库、不签发、不预留或释放额度。实际采集保持关闭。普通出网可能在审计写入失败后返回成功，且缺少独立核验所需的发送起点和物理请求编号。缺下列可信材料时须在发起前停止。原生文档入口仅支持 GET，不能代替深市 JSON POST。

1. 控制器在原互斥范围内独立核实当日批准、绑定、收盘窗口、时效、来源、实际直连、租约和剩余整轮额度，提供已校验的 `ListingScope`。其 `sources` 为冻结资产到批准的来源编号和数据集的映射。构造时独立冻结来源和 `request_order`。批准的 28 个请求摘要须按真实计划排序，每家首遍先于第二遍，本轮已占额记录必须逐项匹配该顺序的前缀。历史各轮仍须由独立读端按对应日期、冻结池和原批准顺序重新核对，不能用本轮摘要倒推先前次序。发送前持久化本轮序号、唯一物理 UUID、批准与绑定摘要、请求及意图时间。保留首次尝试和零跳转要求。
2. `reopen_debits` 须按真实顺序从独立认证的完整历史重开全部已占用意图，逐项投影为 `ListingDebit`。既往每项须已凭原件完成核销，不能用状态字符串代替。当前最后一项必须已占额且待核。未决、失败、超时仍占额，禁止删除、补发或以重启清零。前后回读不一致、跨轮交错、同一请求或物理编号重复均停止。程序无法发现上游隐瞒的历史，缺完整性保证时禁止使用。
3. 按物理 UUID 通过 `reopen_intent` 和 `reopen_dispatch` 独立读取原批准意图、真实发送记录和原生 `ProviderResponseCapture`。意图含 `ordinal`、`physical_id`、`approval_sha256` 与 `binding_sha256`。发送记录保留物理编号、批准与绑定摘要、实际方法、目标、载荷、来源、数据集、区域、显式空规则和出口、起止时间及收据字段。逻辑请求摘要 `request_id`、物理 UUID `physical_id` 和审计主键十进制文本 `audit_ref` 分开核对。不得从待验收据复制独立证据，不得从延迟或登记时间推算起止。
4. 通过 Data Center 的公开组合入口 `ListingAuditReader` 回读。批准时固定 `ListingAuditTarget` 的实例标识、集群系统标识、库名、OID、写端 PID 及读角色。独立连接方须在读之前将实际端点身份与游标绑定，验证真实写端 PID、角色最小权限、新鲜只读快照、原表完整可见性和提交顺序。仅允许在写端提交后以独立只读连接、READ COMMITTED 隔离级别发起新查询。更早固定的事务快照可能隐藏后续提交的重复记录。查询开始后出现的并发变化仍须由控制器持锁并核对历史版本。OID 在不同实例间可相同，物理克隆也可共享集群系统标识。不得把调用方自行填写的实例名当作端点认证。
5. 原生查询在 PostgreSQL 的 public 审计表中仅按物理 UUID 检索，最多取两条。要求同一目标主库、不同 PID、会话角色与当前角色均匹配、未启用行级安全的普通表、唯一首试成功。审计时间须位于响应完成和收据封存之间。使用 `pg_catalog.pg_control_system()` 独立核对集群，权限不足、视图、行过滤、可见性不明或查询异常均停，不能通过提权、关闭策略或改查其他对象放行。查询不能发现上游漏记、历史删除或复刻实例，外部信任链缺失时禁止采集。核对无异常后，原控制器还须在锁内持久化并独立确认本次核销才可考虑下一项。最后仍须运行整轮、双遍原文和独立更正审阅门禁。

**14 家双遍清单的受限发送接口**

仅在原控制器持有独占锁、已验证上述全部条件且有受信持久端口时，才可接入 `dispatch_listing_intent`。当前没有接入任务、真实签发方或存储实现，实际采集仍关闭。不得使用内存对象、自签摘要、普通响应或测试游标替代。入口每次只处理一个已扣额的待决序号，不创建意图，不核销成功，不调度下一条。

- 原控制器须独立认证审批、实际候选、来源、时钟、当日绑定、审计连接与整轮剩余额度。先核验完整历史及唯一待决末项。持久端 `claim_once` 须在同一互斥事务内独立重算批准内容，只允许该已扣额且从未发送或认领的 UUID 首次转换。旧未决、重复、状态不明、失败或重启后均不得再次发送。回传持久结果，禁止原样回显入参。拒绝时保留原占额。
- 已认证的持久意图另须记录主体摘要 `actor_sha256` 和授权版本 `authority_revision`。原控制器提供独立认证的 `DispatchGrant` 与可信的 `DispatchAuthority.read_current`。用途固定为 `issuer_listing_dispatch`。必须从权威源重新读取实际主体、批准、绑定、版本、撤销状态和有效期，校验本次物理请求与承诺摘要。每次以独立随机挑战绑定返回值，禁止缓存、回显、用旧租约或本地布尔量替代。未提供权威实现时保持关闭。
- `listing-wire.v2` 按 `_canonical` 编码下列有序数组。依次为版本、用途、授权起止两个 UTC ISO 字符串、完整原意图、批准顺序、前轮数、截止时间 UTC ISO 字符串、来源编号、数据集、区域和请求体 SHA-256。沪市 GET 保留完整查询串且无请求体，摘要位置为空值。深市 POST 的对象键按字典序排列，按 Python 标准 JSON 默认分隔符、ASCII 转义、禁止非有限数、UTF-8 编码。实际准备的字节必须完全相同。第一版承诺不能换绑或沿用。
- 认领前、HTTP 适配器交付前、响应完成且写端确认后、独立回读后各重新核验当前授权。每次以两次受信 UTC 采样夹住独立权威读钟，所有采样均须在批准窗口内且不倒退。有效期和窗口一律不含上界。动作、主体、批准、绑定或版本漂移、撤权、过期、未决或异常均停。即使认领已消耗但回包丢失，也不能因缺少失败回执重试。
- 原出网服务限制无匹配规则的单一直连，保留地址固定、限流、熔断、零重试、零跳转和原文上限。路由前认领，地址解析后在固定地址适配器内核对最终主机、路径、方法和正文，重新读取原意图、占额及持久认领，再读实时授权。起点只证明将请求交给底层 HTTP 适配器前的最后采样，不能证明 TLS 握手后的物理发包时刻。完整读取响应字节后取结束钟。两者都不代表交易所发布时间。
- 业务入口仅限原受信控制器在认证主体、授权读端、候选与持久存储后调用 `dispatch_listing_intent`。进程内注入的 `BoundProviderDispatch`、`DispatchAuthority` 与 `consume` 均依赖可信组合，不能自行建立信任。不得从外部接受回调、直接调用底层 transport 或把审计写端、请求适配器当作业务入口。本变更不提供实发凭据。
- 专项在路由核对后、DNS 与请求准备前固定已认证审计写端、写库别名及已有底层连接。适配器交付前在实时授权读取之后、最终采样之前再次检查。写入前、提交回调完成后和返回前仍须复核。外层事务、自动提交关闭、待回滚、连接缺失或已关闭、别名或连接替换均阻断。每次核对均须为 PostgreSQL、同一条打开且未损坏的 psycopg3 原生连接，Django 与驱动的自动提交均须严格为真，且 `driver.info.transaction_status` 必须为 `TransactionStatus.IDLE`。显式 SQL `BEGIN` 后，即使两端自动提交标志仍为真也不得放行。状态缺失、读取失败、非空闲或仅有整数值时均阻断。驱动显式只读时阻断。默认值 `None` 无法证明可写，受信控制器须独立核实实例、会话默认事务属性和表权限。检查仅读现有状态，不发探针，不重连，不开启跨网络事务。发送前可知的异常不得发出请求，发送后才出现的异常不得重发、退额或封存成功。连接身份不能替代外部部署身份及 R2 的独立数据库核验。
- 专项只走 `EgressAuditRepository.record_confirmed`。在写库独立、最外层事务中插入首次直连审计，收到提交确认后才能返回同一物理 UUID 和行主键。嵌套事务、未启用自动提交、数据库异常、缺确认或身份不符均不得返回捕获结果或进入封存。普通 `record` 仍保留原有尽力记录语义。写端回执不能替代 R2 的异 PID 唯一行回读。
- `seal` 须保存原件与精确时间并返回同一真实审计行主键与实际封存钟。在独立快照上核对同一 UUID、行号、请求摘要、原文、来源、绑定与时序。审计丢失、写入异常、超时、中断、原件不符均停，保留失败证据与占额。即使失败记录自身写入失败，原子认领仍须阻止再次发送。须由受信控制器在完整核验通过后另行推进，保留整轮双遍和独立审阅门禁。

发送前、封存返回后和独立回读完成后均重新核对占额、原意图与有效认领。封存不得结清、移除或替换认领。控制器须以原互斥锁和不可变版本保证跨检查点的连续性，拒绝删除后重建同摘要的记录。任何缺失、替换或未决都保留占额并阻断后续。该入口不自动启动下一条。每条均须重新核验窗口与余量，窗口耗尽（含等于截止时刻）不得认领或发送下一条，不得跨日恢复。

### 2026-12-18 个人研究池独立只读比对

调用 `scripts.review_personal_l1.compare_research_pool` 前，独立鉴别冻结清单与资产类型、报告期及财务字段，核验候选、请求和原件、批准范围、来源资格、入库审计、当前发布成员与指针。所有读取共用一个截止时点。传入未修改的 Equity 研究快照、各交易所正式日历和对应原件。股票核对报价、日线、估值与财报，ETF 核对报价、日线与独立的已发布净值。逐只报价须有不同的物理请求回执，报价与同日未复权收盘价须一致。股票还须逐项核对 `daily_basic` 原件中的同日收盘价，缺失或冲突会阻断整池比对。股票 `daily` 和 `daily_basic` 全表可包含沪深京证券，所有行均须校验代码、日期和唯一性。池内目标和 `fund_daily` 仍限沪深，不能用池外证券补缺或计数。

单日和五日整池比对共用凭据核验。每次报价须绑定独立的原始审计记录。报价、日线、估值和净值的发布标识只能在同日同一数据集内共享。每只股票每天须核对两次完整的发行人公告查询，逐只检查两份请求凭据，禁止在不同发行人、日期或轮次之间复用。核验直接使用更正审查已读取的凭据，不额外请求供应商。同一季度报告可在仍满足资格和时点要求时沿用。

单日比对和五日重放从首日开始就要核对沪深日历的前一开市日是否一致。第二日起还要与上一笔留存的交易日相同。任一市场不符即以 `l1_window_gap` 阻断。

同一交易日内，沪深两市的池内 ETF 必须读到同一批净值。逐只核对原件后，整池还要比对发布编号和发布时刻。UUID 按值比较，带时区的时间按同一瞬间比较。编号不同或发布时刻相差一微秒都会触发 `l1_nav_publication_drift`，该日及包含该日的五日比对均停止。每只 ETF 的源可用时刻和抓取时刻仍须分别取证，可以各不相同。

仅当运行时明确阻断且其余检查均为同一原因的短路投影，或 ETF 明确缺少不适用的股票专属分区时，允许保留根阻断做只读数据比对。适用分区仍须通过原有全部字段检查。缺失、过期、时钟不明、显式冲突、范围或日历漂移均不能计入覆盖。原决策入口继续校验根状态。比对结果始终禁止决策且计日为零，真实运行另验候选、原件、完整覆盖和异常隔离。

### 2026-12-17 个人研究池每日覆盖预检

常规 AKShare 行情同步由东财网关返回主源报价。批量接口失败或返回空集时，网关只尝试既有东财单股路径。统一适配器取得可比主源样本后，才能用腾讯补齐缺口。两组报价须有共同证券、明确来源、有效正价格和同一中国市场日期的源观测时刻。拒绝重复或越界标的，逐项按十进制价格核对全部重叠证券，偏差超过主源的 1% 时告警并拒绝补缺。保留实际来源，后续仍须验证时效和发布资格。该机制不适用于下述限定直连的独立验收。

本次个人池收盘报价限定无规则直连。出网执行器会在请求前重新选路，预检结果不能证明实际出口。逐笔从持久化审计读取 `rule_id` 和 `egress_id`，两列都必须显式为空。缺列不得补空，任一列有值时，即使响应成功也要隔离。此检查只核验系统记录的选路，无法仅凭 HTTP 502 判断故障发生在哪一层。

调用 `scripts.review_personal_daily_coverage.review_coverage` 前，先核验冻结范围、字段清单、生产候选和只读快照的来源及摘要。在本机按带交易所后缀的代码匹配行情、日线、估值、财务和净值。每类都保留全集，缺行显式传空值。股票核对估值与报告期，ETF 核对净值，两类都核对行情和日线。

分别统计原始事实和当前发布成员的最新日期。较新的未发布事实不能推进已发布日期。报价需有时区，按上海交易日核对，并拒绝晚于观测时刻的报价。日期较早的净值只标记待复核，须结合披露和交易日历判断可用时间。输出仅含汇总。预检不修改指针，不授予可用资格或连续天数。正式计日仍按 DATA-02 L1 要求独立验证实际研究读取、原件、时间和异常隔离。

#### 已发布候选的独立预检

首次发布仍核对拟发布提交、开发分支、工件与独立批准。观察期间用单独的干净检出固定已发布提交和源码树，禁用共享 Git 对象。开发分支可继续前进。受信监督方先核实原发布、当日许可与撤销状态，分别固定观察程序、原始清单、构建记录、双角色运行回执、当天在服回执和证据目录摘要。不得由待验目录自签。候选、镜像、受控配置或在服身份改变时按原契约重验。

在隔离目录下，`checkout/` 保存分离 HEAD 的原候选，`observer.py` 使用独立核准的 [观察程序](../../scripts/observe_personal_daily_coverage.py) 原始字节。受信父进程用独立解释器 `-I -B -S -c`，在该目录执行以下引导代码。首个参数为核准的观察程序 SHA-256，随后传入 `--candidate`、`--image`、`--session`、`--coverage` 及表中的四份外部固定摘要。

```python
import hashlib
import sys
from pathlib import Path

code = Path("observer.py").read_bytes()
if hashlib.sha256(code).hexdigest() != sys.argv.pop(1):
    raise SystemExit("checker mismatch")
exec(compile(code, "observer.py", "exec"))
```

| 参数 | `evidence/` 中的原件 |
| --- | --- |
| `--packet` | `candidate.json` 和清单所指的入口原件，入口只核摘要 |
| `--build`、`--runtime` | 依次为私网构建 `observed.json`、双角色核验 `runtime.json`，后者另核 `provider-settings.json` 原字节 |
| `--serving` | `serving-lease.json`，另核同一进程的 `instance-review.json`、`daily-lease-decision.json`、`release-authorization.json` 和 `binding-YYYYMMDD.json` |
| `--evidence` | 冻结版 `tree_digest` 的整目录摘要，含时区文件 `zoneinfo/Asia/Shanghai` 与当日汇总 `metadata.json` |

父进程按既有保管流程核验冻结名单、字段、记录引用和当日汇总，在内存解封 `scope-status.dpapi`。按 `review_coverage` 入参组装不超过 16 MiB 的 UTF-8 JSON，名单用数组，日期和带时区的时刻保留 ISO 原文。以原始输入字节的 SHA-256 作为 `--coverage`，通过匿名管道向标准输入一次送入相同字节并关闭写端。禁止将名单或逐行内容传入命令行、写入日志或另存明文文件。

核验前后确认工作目录和原件未变。校验器从固定检出导入预检逻辑，不能签发许可、重启收盘流程或计日。单日比对和五日重放仍须绑定同一候选与范围并独立核对真实原件。

个人池报价隔离写入用例 `StageCloseQuoteBatch` 只接收已取回的原始响应，不提供外采、重试、发布或生产入口。装配方须从独立证据核验授权、冻结池、来源资格、开市日历、交易日、数据集版本与请求账本，按代码排序提供逐笔回执和实际出网审计。不得用响应的返回范围反推授权范围。写前、事务内及提交前重读授权；单条缺失、错码、重复、选路变化、已有自然键或授权失效均阻断整批。以 UTC 表达原始观测时刻，与请求完成和记账时刻分开。每笔按请求编号关联原件和单条事实，以稳定序号区分同一运行的采集事件。只追加报价，原件、身份、采集审计、系统审计事件与发件箱同事务回滚。写入不更新指针，不代表已发布或可计日。

专库装配方通过 `execute_research_quotes` 把上述暂存与共享账本合并为一次事务。仅在另行批准的研究专库上，先建置净值共享账本和唯一范围，再由独立对象所有者在单一事务应用 [报价专库 SQL](../deployment/data02-research-quote-postgres.sql)。禁止对业务库、既有只读库或全市场任务安装。脚本不创建账号、不授予权限、不登记实际目标。接入前核验数据库与排除清单、恢复隔离、原始批准、路由、缓存、Account 代次、当前租约、完整历史和可用时间，缺一项即停。

- 分开指定报价写入、只读核验、审批签发和净值写入身份。禁止兼任、继承提权或拥有对象。写入身份只读共享账本，按授权调用 `research_quote.lock_scope()` 和 `research_quote.apply_quotes(uuid,text)`。原件、同步身份、报价与审计事件及发件箱只允许必要的读取和追加。行锁需要的更新权限限报价和两张系统审计表的主键列，专库触发器阻止真实更新。独立审批方只向批准表登记复核过的指令，写入方不签发。独立读端无写权，使用另一个后端和只读可重复读快照。
- 核准 14 股和 10 只 ETF 全集。按交易日、证券代码和已批准的证券身份生成稳定的 24 个键。持锁重放全部类别的历史，并独立持久预留。只接受原始直连且可精确存储的价格。审批绑定进程、连接、事务、代次、截止、原始身份、各项证据和账本前序。一次追加全部事实并登记 `SharedBatch`、审计与出站记录。错误导致本地整批回滚，外部预留仍须独立核销。
- 提交后核对独立原件、24 组实际记录、系统审计与发件箱、账本及未变的净值指针。受管控制器另核已提交见证。复用已确认的同键批次时，`reopen_research_quotes` 从受信档案重开原回执和当前完整历史，逐项比对专库，无需再次扣额。冲突、授权失效、提交不确定或新旧状态不符均停领，禁止重发、推定退款或自动恢复。只读复用不解除未决预留。停用先停签发和新认领，核对在途后撤销专项写入和函数权限，保留独立核销及历史。该步骤不采集、不发布、不改变市场指针、不计日。

从原收盘任务交付三份已批准的 Tushare 原文时，使用 `execute_research_tables`。先从独立档案和专库重开同日已核销的 24 份报价，按 `daily`、`fund_daily`、`daily_basic` 顺序分别核对请求、物理编号、单次直连审计、正文、响应时间和独立确认的页容量。逐只比对收盘价，只接受冻结池的 14 只股票和 10 只 ETF。估值按原单位契约换算。[Tushare 每日指标](https://tushare.pro/document/2?doc_id=32)对亏损企业可返回空的滚动市盈率。该项缺失或收盘价不符时整批停止，不推断空值原因，不以静态市盈率补齐。未通过这些检查不得预留。

- 在同一个受管研究专库中，净值和报价结构就绪后由对象所有者以单一事务安装[三表专项 SQL](../deployment/data02-research-tables-postgres.sql)。禁止装入普通业务库。三张来源表对应两张事实表。另行登记三表写入、独立读回及审批签发三个角色，不能与已有的写入角色混用。写端仅能读取共享账本和报价，调用三表专用锁及追加函数，按需向日线、估值、原件、同步身份、审计及发件箱追加。审计和发件箱仅放行行锁所需的主键列更新权限，触发器阻止实际更新。只读核验身份没有写权限，签发身份仅能追加经独立重算的审批。
- 持有 Account 代次锁，核验原连接、事务、库身份、授权和完整历史后，由受管控制器在事务外持久预留 24 项日线及 14 项估值。专库事务内登记三组原文、审计及发件箱，核对异连接审批后一次追加 38 项，与原 24 项报价共计 62 项。提交后以另一只读身份重开事实、两条审计流、审批、账本和净值指针，再确认预留。已确认批次用 `reopen_research_tables` 重新核对，不重复入账。失败或结果不明时停止后续操作，保留原始预留和审批，独立核销前不得重发或释放额度。停用时先停新预留和签发，再核对在途、撤回写入权限，保留只读核销和封存原件。此步骤只暂存事实，不发布、不改市场指针、不计日。
- 受管研究进程通过 `read_confirmed_research_market` 按已确认的三表操作编号读回同日 24 条报价、24 条日线与 14 条股票估值。独立重开两批授权和完整历史，核对同一专库、冻结池与账本末项。在三表只读事务的同一快照中逐只核实事实主键、来源记录、原文摘要和对应审计。股票与 ETF 日线分别使用本批 `daily`、`fund_daily` 原文，不能套用普通市场的复权日线回执。任一不符则整组拒绝，不返回部分结果。每组证据保留 `must_not_use_for_decision=true`，不能替代净值、财务披露、发布审批或合格日。
- 专库使用 `research-quotes.v2`，24 份逐证券报价原件各有独立的入库编号，在同一事务内一次提交或全部回滚。核销时按批准顺序逐一核对原件、报价和审计的对应关系。读回时沿用发布候选的审计解析器，要求报价、日线、估值分别有 24、2、1 组唯一的入库编号与来源组合。专库建表脚本只用于新空库。旧版单编号清单不得改标或补造入库编号，已有数据须保持原样并停止接入。普通报价流程及其发布规则不变。
- 同日财务批次追加后，`read_personal_market` 接收独立核准的 `financial_research`。报价、三表、净值三笔分别保留提交时的批准、事务回执和账尾。净值的原始读数、截止与见证摘要不变。仅允许同库同池的唯一 140 项三季报批次紧随净值激活。两份归档与财务授权必须重开同一完整历史。净值读者核全账和原净值，财务读者独立核对授权、发布指针、逐事实扣账及截止时可知的 14 家财务数据。十只 ETF 不在财务批准范围内，财务段保持缺项。任何错批、未确认或额外尾项均阻断整组，不计日、不供交易。

收盘报价离线核验使用 `scripts.review_personal_quote`。调用方先独立核实冻结标的、已启用来源及字段语义、单次请求与完整出网审计、不可变原件和发布成员绑定。东财 ulist 每次仅一个沪深代码，严格匹配市场、代码和请求参数。仅从原始 f2 与 f124 读取价格和观测秒，必须在同一开市日收盘后或收盘时，且不晚于响应完成。禁止以交易日期、收盘常量、抓取时间或发布集合最早观测代填。独立冻结同步身份摘要，并从持久化记录复核运行、入库、批次、数据集与配置名。使用同步运行号和配置名重算原件留存引用，用入库运行号核对报价事实，并逐项比对成员携带的留存引用。规范化后的来源类型及附加来源类型均须为 akshare，配置名须与冻结配置一致，实际来源须为 eastmoney。按冻结引用分别重读 RawPayload 与 RawAudit。使用 reopen_close_quote_capture 从已核验的原始字节重建响应，复核原请求参数、同步范围、单行成功审计、运行关联和原件摘要。审计记录时间须在出网成功与核验截止点之间。即便另有抓取时的响应，研究回读也必须重新核对持久化原件与采集审计。普通报价缺原件、只有批量审计或缺同次关联时均阻断。复核实际研究快照中的身份、价格、成员时刻、原文摘要、运行、发布时效和同截止点的正式交易所日历。缺行、重行、跨市场、来源冲突、失效和时间倒置均阻断。该工具不外采、不自动切源、不写库、不授予来源或发布资格、不计日。只在已有授权和安全边界内处理受保护的请求参数和原件。

股票估值在实际研究快照读取后调用 `scripts.review_personal_valuation.verify_valuation_readback`。调用方先核实冻结身份、交易日、来源资格、响应摘要和审计，按唯一证券与日期从十进制原件中取行，独立取得发布标识与摘要，并从已核验的来源单位契约取得万元到元的整数换算系数。禁止从待核记录反推该系数。核对收盘观测、响应完成、可用、入库读取所保留的抓取时刻和发布截止时间。按原件逐项核对滚动市盈率、市净率和总市值，检查市值换算及原始单位。仅有分区新鲜状态不能证明字段完整。缺少滚动市盈率时保留空值并阻断本项，不使用静态市盈率或其他日期填补。该检查不发布数据、不授予决策资格或计日。

ETF 收盘取证由调用者先核对请求、审计、交易日历及已冻结的基金身份，再向 `scripts.review_personal_etf_close.review_etf_close` 提供原始响应与独立摘要。只核对 [fund_daily](https://tushare.pro/document/2?doc_id=127) 的日线数值。按[沪市](https://etf.sse.com.cn/fund/quertion/)和[深市](https://www.szse.cn/www/investor/warning/t20210104_584079.html)的交易单位，把手换算为份、千元换算为元，核对成交均价与最高最低价。重复标的、跨日或不完整表格阻断整表，缺行和数值冲突分项隔离。结果不补报价时刻、不生成净值、不授予发布资格或合格日。

个人日线回读使用 `verify_daily_bar_readback` 核对实际研究快照。调用方独立验证冻结范围、来源资格、请求端点、唯一成功审计与原件摘要、入库运行和发布成员的关联。股票使用 `daily`，ETF 使用 `fund_daily`，不得互换。按同一截止时刻复核正式开市日历、主档、按证券计算的新鲜度和发布指针，再逐项比较交易日、未复权开高低收、成交股数或份数及人民币成交额。区分收盘区间终点、响应完成时间、事实记录时间和发布时间。日线结果不证明报价源观测时间、净值或连续验收日。

### 单次日历请求与新快照的编号交接

仅限受信控制器为 `compose_calendar_snapshot_capture` 显式传入一个新的 `calendar_dispatch`。普通调用仍按原契约运行。控制器先独立认证实际在服版本、主机、库、主体、有效批准、未决和计量、可信时钟、请求端点与窗口。每所一份 `CalendarBinding`，交易日、当日绑定、意图摘要、无凭据的请求目标、交易所和起止均由控制器预先冻结。端口不从 HTTP 参数或审计结果构造。仅限保留原文的自定义 SDK 单次直连，禁用缓存、规则、代理、附加过滤与重试。

出网服务沿用原请求 UUID，在交给运输前调用 `CalendarIntentOwner.bind_once`。实现端必须用独立持久存储把当前有效意图原子认领一次，按交易日、交易所、轮次和累计额度去重，在外层事务回滚或进程中断时仍占额。`reopen` 必须重新读取权威存储并复核当前授权、时效、撤销、作用域和同一编号。返回输入对象的替身仅限禁网测试。该编号识别服务交给运输的尝试，不证明 TCP、TLS 或上游收件时刻。

原授权外层事务内只接收新插入，重放和唯一性冲突均阻断。按新主键重读源原文与快照，按原出网编号查询未按成功状态过滤的审计集合，必须唯一，核实响应完成 ≤ 审计写入 ≤ 快照记录。调用方须保证完整可见性。事务提交回调仅向 `await_readback` 交付待核项。该回调的触发不证明独立读端可见。回调丢失、超时、审计或授权异常均保留占额并停止，禁止补发。

独立进程必须重开已封存绑定、原件、逐笔审计及两所完整集合，核对同集群同库、不同后端 PID、无其他尝试、新快照引用与摘要、提交可见、真实时间顺序和市场指针。仅受信控制器完成以上复核后才可向对账器投影两个 Witness。本增量不提供受信持久实现、签发、激活或可运行收盘入口。

日历专用请求在原持久意图认领时冻结 UUID、请求上下文、JSON 字节及可选认证头的内存比对值。凭据和临时比对值不进入回执。只允许已批准的 HTTPS 直连端点、单一固定地址、一次尝试和原有出网限流。域名解析与请求准备完成后，由固定地址适配器在交给 HTTPAdapter 前验证实际地址、Host、路径、方法、编码、长度和原始字节。重新核对同一意图的当前授权及有效期、原写端、同一 UUID 与单调的窗口内时间，拒绝复核期间的请求变化。未经过该交付点的响应不能成为日历回执。此边界仅证明向适配器交付，不证明 TLS 建连或对端收到请求。

专用进程解析意图后，在发布人原事务中用一条只读目录查询核对获批集群标识、库名、库 OID 和驱动 PID，拒绝备库、只读事务和权限不足。占额前独立见证重开同一目标，原事务标记必须仍然有效。普通采集不执行这条查询。受信控制器仍须认证实际端点，数据库身份相同的物理副本不能仅靠目录信息区分。

日历使用默认库已打开的 PostgreSQL 连接和调用方原事务，要求 Django 与驱动均关闭自动提交，保持原内外层事务块、同一连接、可用写端和 INTRANS 状态。出网前的连接与事务复查不新建连接或执行 SQL。独立公告发送使用其原有 IDLE 条件，两个入口互斥。会话身份、实际写权限、全量可见性、时钟可信性和批准有效性仍需受信上游独立证明。写端复查不替代按原编号重读唯一审计。任何未决、失败或回调丢失均保留占额，禁止自动补跑。

日历专项只允许 Django 管理提交的外层事务。组装、执行以及交给适配器前的写端复核均要求 `commit_on_exit is True`。手工关闭自动提交后嵌套 `atomic` 即使已处于 INTRANS 也须拒绝。Django 允许重复使用同一 Atomic 对象，故还须按当前回调队列中同一标记的存在性区分事务。标记回调不执行写入或核销，在所属事务提交或回滚、所属保存点回滚后失效。正常嵌套仍可用。此标记仅用于本进程内判断生命周期，不能代替提交证明或独立回读。

### 日历提交后独立回读

在两所均提交且尚未激活时，受信控制器可调用 `apps.data_center.calendar_readback_composition.verify_calendar_capture`。它必须先独立认证原端点及实例、当日批准范围、两笔持久认领、提交后通知和采集前指针，再提供封存的 `CalendarReadbackSeal`。其中 `cutoff` 是获批开始时刻，`valid_until` 是最早失效时刻。按上海时间同日 18:15 至 23:00 左闭右开校验，所用时钟及原生时间字段均须为带时区的 UTC。调用前至最终核销应持续持有原独占租约。控制器每次重开必须复核主体、授权及撤销、不可倒退的历史头、当日及跨日全部尝试与未决项，任何缺件、过期、回拨或变更均停止。不得从待验表或最终成功数反推通知和审批。

当日完整尝试集合必须按上交所、深交所各一次，失败、未确认及事务回滚的请求也计入。只读端在同一主库使用异于两个写端的独立后端，限定受限角色、UTC、READ COMMITTED 和只读事务。控制器须提供新连接、可信驱动和原生类型，核实连接指向、目录与对象权限、会话环境、完整可见性与超时。日历数据集必须无路由规则。核销仅排除能证明与日历不相交的其他规范数据集键（英文字母、数字、下划线、连字符或点组成的非空键）。任一供应商、地域或域名的日历键、通配键及无法确认范围的键均阻断，停用规则同样检查。两笔实际审计的规则与出口编号仍须为空。单条查询检查数据库身份、五张普通表、上述路由约束、按原编号跨日期查重的审计、当日新增集合、快照、留存原文及全部市场 current 和分所日历指针。重解原文并逐项核对两表与通知。至少三组市场和两所日历头必须非空且与采集前一致。逐一核对指针主键、数据集、发布键、激活编号、发布主键、内容摘要及更新时间。指针主键与发布主键各自不得跨范围复用，原头更新时间不得晚于获批开始时刻。独立读角色不得拥有其他角色成员资格或五表写权限。无权读取控制信息即停，禁止临时提权。

读端只证明该语句快照下的数据匹配。集群编号不能区分克隆，两次读头无法识别中途回退再重建，单条查询也不排除后续提交。控制器必须另外证明持续独占、跨重启持久性及原请求与来源的真实关联。任何异常都保留占额且不补发。通过后仍须独立完成核销。此入口不生成见证、不改指针、不启动实际采集。

独立回读对两所的日历指针分别使用 `CalendarPublicationPointerExpectation` 核对全部七个字段。即使采集前封存值和实际行相同，也须满足日历激活编号等正式格式。普通市场 current 沿用各自的身份规则，允许合法的编号内部空格。指针未变化只说明两次观测相符，不能证明三组市场曾经同批激活或具有发布资格。
