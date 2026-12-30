# AgomTradePro 开发快速参考

> **文档版本**: V2.0
> **更新日期**: 2026-07-18
> **目标读者**: 开发人员

---

## 项目信息

| 项目 | AgomTradePro (Agom Strategic Asset Allocation Framework) |
|------|------------------------------------------------------|
| 版本 | 0.8.0 |
| 状态 | 生产就绪 |
| 阶段状态 | 见 `docs/VERSION.md` 与当前阶段计划 |
| 业务模块 | 见 `governance/governance_baseline.json` |
| 测试规模 | 见 `governance/governance_baseline.json` |
| Python版本 | 3.11+ |
| Django版本 | 5.x |

> 业务模块数、MCP 工具数、静态测试函数数及其他动态治理计数只写入
> `governance/governance_baseline.json`。本快速参考不维护数值副本。

---

## 核心命令

### 本地目录卫生

- 一次性代理脚本、下载产物和工具缓存统一放在 `.tmp/<任务名>/`；不要在根目录新增 `.codex-*` 或 `.pytest_tmp*`。
- pytest 默认临时目录为 `.tmp/pytest`，缓存为 `.tmp/pytest-cache`；并行运行须分别指定独立的 `--basetemp=.tmp/<任务名>/pytest`。
- 需要保留的测试、审计和部署产物放在 Git 忽略的 `artifacts/<任务名>/` 或仓库外持久归档；源码仓库只提交精简结论及可定位/校验的证据索引，不强制加入整包日志和源码快照。已迁出的历史原件见[归档索引](../testing/evidence-archive-2026-10-19.md)。清理前保留数据库、源码副本、补丁和证据，确认没有进程占用；`.codex/config.toml`、正式虚拟环境与 Linux wheel 缓存应保留。
- `.gitignore` 管理提交范围，`.dockerignore` 管理构建上下文；两者不会自动删除本地文件。清理归档位于 `artifacts/workspace-hygiene/`，通过同目录 manifest 查询原路径和 SHA-256。
- 忽略规则按生成目录或具体运行文件限定；源码、测试、配置示例、研究 notebook 和精简证据索引应可正常提交。根目录 `agomtradepro/` 是虚拟环境，`sdk/agomtradepro/` 是源码；`.env` 及环境变体忽略，脱敏的 `.env.example`、`.env.*.example`、`*.env.example` 及对应 sample/template 保留。`reports/consistency/baseline.json` 是现有 CI 输入，单独放行，其余生成报告继续忽略。新增规则可用 `git check-ignore -v --no-index <路径>` 核对；已跟踪文件不受忽略规则追溯移除，历史归档迁移应单独核对引用后处理。
- 已跟踪但命中忽略规则的历史文件按[逐文件清单](../testing/tracked-ignored-files-2026-11-08.json)处理：Bandit 基线和具名精简回归记录单独放行，审计正文迁入 docs，原始产物仅退出索引并保留本机文件；原件定位和恢复规则见[归档补充](../testing/evidence-archive-2026-10-19.md#tracked-ignored-20261108)。

### 发布收口 / readiness 验收

```bash
# 只读监控摘要
powershell -ExecutionPolicy Bypass -File scripts/check-personal-readiness-monitor.ps1 -SummaryOnly

# 最终严格验收
powershell -ExecutionPolicy Bypass -File scripts/check-personal-readiness-monitor.ps1 -StrictAcceptance

# 结构化状态 / 证据 / 窗口校验
agomtradepro/Scripts/python manage.py show_personal_readiness_status --json
agomtradepro/Scripts/python manage.py inspect_personal_readiness_evidence --target-date <YYYY-MM-DD> --json
agomtradepro/Scripts/python manage.py validate_personal_readiness_window --json
```

### 发布预检与 S6 策略快照

2026-12-09 起，首批精确十只可以使用独立 `first-financial-batch` 验收类型，命令、必需原件和安全门见
[首批十只验收](financial-publication-capacity-gate.md#bounded-first-ten-release-profile-2026-12-09)。
该类型不要求全市场财务采集及容量回执，也不授予全市场刷新、决策、扩围或 DATA-02 关闭资格。
下文默认完整 S6 的十份报告、五组 CI、策略快照及全部退出门保持。

财务发现采用 `2026-10-16.v2` 最新已可用公告合同：历史坏日期隔离留存，局部网络/数据缺口发布逐资产 `partial`。
`partial_evidence` 仅允许通过独立行情验收的能力，`financial_refresh=false`；不得导入为完整财务刷新凭证。
完整规则及停止线见 [S6 恢复规范](s6-rehearsal-recovery.md#财务发现-v2-与能力隔离)。

日常修改 S6 prepare 路由时，先运行下面的快速反馈，再冻结正式候选。默认只运行精确单测；
`--live` 才访问当前 Django 环境配置的真实 provider，且必须显式指定预计的 S6 目标日：

```bash
# 无 provider 请求：prepare 路由、交易日窗口、Tushare session batch 和治理出口契约
python -m scripts.run_s6_prepare_preflight

# 在可读取 provider 配置与目标日 universe 的 PostgreSQL 环境中执行零写诊断
python -m scripts.run_s6_prepare_preflight --live --target-date <YYYY-MM-DD> \
  --sample-size 10 --timeout 120

# 核对冻结范围内的当日行情，缺口数量受本次预算约束
python -m scripts.run_s6_prepare_preflight --live --target-date <YYYY-MM-DD> \
  --max-quote-gaps <本次缺口上限> --timeout 120
```

live 模式仍先跑上述单测，通过后才启动独立 provider 进程。它复用 prepare 的 provider 选择、
最近 provider-ready session 与目标日 universe，要求目标日精确一致；在 PostgreSQL 只读事务中
最多调用一次估值 session batch 和一次行情 session batch，默认抽样 10 只、上限 50 只。
抽样按完整 universe 排序后均匀选取；缺行、重复、越界或非目标日 15:00 来源时间均阻断，
估值失败时不再请求行情。provider 进程默认 120 秒截止（可设 1–300 秒），诊断入口不重跑失败进程；
provider 内部出口重试仍遵循原配置，并受该进程总时限约束。
底层 session 接口可能仍下载全市场响应；这里减少的是写入、后续阶段和失败等待，不承诺缩小上游响应。
JSON 保留实际来源时间与抽样覆盖率，始终标明 `release_approval=false`、
`must_not_use_for_decision=true`；单测默认独立 SQLite 环境，live 进程使用调用方 Django 配置。
冷启动时，单测最多使用 10 分钟建立并迁移独立 SQLite 测试库。真实请求的时限单独由 `--timeout` 控制。

`--max-quote-gaps` 模式读取目标日全范围报价，有缺口时调用正式 prepare 的同一批量停牌核验。
冻结范围的只读事务结束后，配置的出口按实际派发记录审计，行情事实写入数为零。
目标日、证券代码和全天停牌状态逐只核对。重复记录、复牌、盘中停牌或缺行均保留在
`unverified_codes`；超过缺口上限即停止。上游拒绝时保留可用的整数业务码。

预约完整 S6 前，用 `--max-quote-gaps` 同时核对正式行情样本。该模式在完整目标日范围上按正式
`provider_probe` 的交易所分组和哈希排序抽取最多 50 只，不受普通诊断的 `--sample-size` 影响。
`provider_probe_sample_size` 和 `provider_probe_missing_codes` 分别给出样本数和样本内缺口。
当缺口命中原始样本且全部有目标日全天停牌证明时，按相同规则从当日可用范围补足原样本数量，
`provider_probe_sample`、`provider_probe_replacements` 分别列出最终名单和新增证券。
不足 50 只（小范围不足原数量）或丢失交易所覆盖时返回 `S6_PREFLIGHT_QUOTE_SAMPLE_INCOMPLETE`。
正式探测另行留存停牌原文并复核容量报告，预检不提供发布资格。

诊断不 reserve attempt、不创建隔离库、不生成 receipt，也不重跑已封存的历史全量回填验收。
Publication CI 与 S6 共用必需用例的核对函数。预约窗口前，按候选 `REQUIRED_JUNIT_FILES` 读取官方归档，
并核对以下账户授权与发布用例在各自的 JUnit 中通过。缺少任一必需用例、跳过执行或仅在其他报告中出现均阻断。
S6 检查每项用例的直接所属套件时间，包括单独作为根节点的套件。时间须含时区且在有效窗口内。
其他额外上传的 XML 仍由 Publication CI 逐份检查执行结果。

| 官方 JUnit | 必须核对的内容 |
| --- | --- |
| `authority-lock-postgres.xml` | 并发读取、写入与后继版本互斥 |
| `account-authority-generation-postgres.xml` | 22 张来源表的触发器、权限、事务代次变化与回滚 |
| `account-authority-shadow-postgres.xml` | 账户签发、读取与撤销 |
| `account-authority-final-revalidation-postgres.xml` | 快照后变更、完整授权图复核、事务内写入和失败回滚 |
| `publication-postgres.xml` | 三组数据在授权有效期内共同提交，另验跨库别名、预检后授权变化、审计回执缺失、写入后授权变化和提交前授权过期五种拒绝路径 |
| `backfill-control-plane-postgres.xml` | 回填的首次执行、幂等重试、部分结果和估值来源 |
| `financial-capacity-postgres.xml` | 财务容量任务的崩溃恢复、并发激活、审计回滚和范围导入 |
| `financial-slice-sync-contracts.xml` | 供应商拒绝时不保留原件或审计行，证据拒绝或部分抓取失败时不写事实。三项用例均绑定本报告摘要 |
| `ai-provider-plaintext-removal-postgres.xml` | AI 供应商凭据迁移及失败恢复 |

同一用例必须出现在运行它的指定报告中。发布与财务容量两步共用快照测试模块，只有工作流在两步都实际选取的范围导入和启动用例可以由其中任一份报告证明。额外用例仍可保留，不能抵消必需项缺失。
通过后仍须另核生产组合、混合版本和实际写入边界。不可据此移除旧关系锁。

抽样通过不能证明全市场覆盖率或完整 S6 已通过。正式候选仍需同 SHA 的五组 CI 和 official artifact，
再使用新 checkout、新数据库、新 attempt 从 prepare 完整执行；不得拼接旧 SHA 或复用失败 attempt。
在 Windows 上准备本地候选源快照时，使用较短的绝对 attempt 根目录。导出器会先按普通路径检查
全部 Git 条目；若返回 `S6_CANDIDATE_SOURCE_WINDOWS_PATH_TOO_LONG_USE_SHORT_ROOT`，应换短根目录重新导出，
不能把扩展路径复制成功当作后续工具可读取的证据。

```bash
# 0. 为每次全新 S6 原子预留独立 attempt；同 SHA 重试也必须使用新的 attempt ID
python scripts/plan_release_rehearsal_attempt.py \
  --candidate-sha <40位候选SHA> \
  --attempts-dir /opt/agomtradepro/rehearsals \
  --workspace <exact-clean-checkout> \
  --container-gid <candidate-GID> \
  --reserve

# 1. 从生产（或目标环境）只读导出 provider 策略快照；stdout 即快照文件内容，
#    digest 摘要走 stderr，可直接重定向
python manage.py export_provider_settings_snapshot > provider-settings.json

# 2. 用同一策略快照冻结核心 provider 和全部实际 model-market 路由身份；
#    provider 数量随路由变化，不得只保留 quote/valuation 两条
python manage.py export_rehearsal_provider_identities \
  --quote-provider-id <id> \
  --valuation-provider-id <id> \
  --provider-settings-json provider-settings.json \
  --output provider-identities.json

# 3. 启动全市场任务前的分钟级只读预检（零数据库写入、零 provider 抓取；
#    任一阻断 exit 1 并输出稳定阻断码清单）
python manage.py preflight_full_market_publication
# 用显式快照校验（不读 Config Center），或只跑路由批量能力检查
python manage.py preflight_full_market_publication \
  --provider-settings-json provider-settings.json \
  --checks provider_policy_and_routes

# 3. S6 发布预演必须携带同一快照；缺 production_policy_parity 证据的
#    receipt 会被 validate_release_rehearsal.py 拒绝
python3 -m venv <attempt-root>/runner-venv
<attempt-root>/runner-venv/bin/python -m pip install -r requirements-ops.txt
read -rsp 'S6 financial scope owner password: ' AGOM_SCOPE_PASSWORD; echo
exec 3< <(printf '%s\n' "$AGOM_SCOPE_PASSWORD")
unset AGOM_SCOPE_PASSWORD
PYTHONPATH="$(git rev-parse --show-toplevel)" \
  <attempt-root>/runner-venv/bin/python scripts/run_release_rehearsal.py ... \
  --provider-settings-json provider-settings.json \
  --isolated-migrator-env-file isolated-migrator.env \
  --financial-scope-owner <现有active-superuser> \
  --financial-scope-owner-password-fd 3 \
  --stage-timeout-seconds 21600 \
  --transport-input isolated-migrator.env \
  --transport-input prepare-wrapper.sh --transport-input provider.env \
  3<&3
exec 3<&-
```

启动 wrapper 应按上例把 owner 密码留在未导出的 shell 变量中，通过匿名 pipe 暂存到 fd 3，并在 runner 启动前立即清空变量。
密码不得进入 argv、环境变量、普通文件、日志、checkpoint 或 release evidence，也不要粘贴到聊天中。
该 fd 只在 `isolated_database_migrations` 成功后消费一次，并且必须是已关闭写端的匿名 pipe；runner 对读取设置 30 秒硬截止。
认证失败、输入格式错误或 pipe 未结束时，在任何 provider stage 之前失败关闭，旧 attempt 不得恢复或重跑。

从候选 checkout 启动，按上例仅为本次进程指定候选仓库根目录，确保打包和独立校验子进程可导入同一份 `apps` 和 `shared`。
在首次启动前按冻结全集核对外层等待时间。财务范围发现每只证券独立读取两次，两线程共用一秒一次的准入间隔。
5,583 只即使不重试也需要 11,166 次请求，第一次到最后一次准入至少间隔 11,165 秒，超过默认的 3,600 秒。
上例为网络耗时、重试和证据校验预留 6 小时的阶段等待时间，不增加派发额度，也不改变探测、业务任务或锁等待期限。
该参数绑定检查点，变更时须按[恢复规范](s6-rehearsal-recovery.md#复用条件)重新准备独立尝试。

- 快照必须在每次 S6 启动前从目标环境重新导出。S6 会冻结并校验该导出文件的原始文件摘要与
  canonical payload 摘要，但 parity 段不会再次读取实时 Config Center；导出后若策略发生修改，
  必须废弃本次输入、重新导出并启动新的 S6，不能复用旧快照或声称已检测到实时漂移。
- `--advance-isolated-market-graph` 默认关闭。启用时在 reserve 命令中同时提供
  `--graph-target-date YYYY-MM-DD --graph-max-assets N`，分别取已核定的交易日和本次授权的证券数量上限。
  v4 plan 把两者绑定到同一 attempt。若 fresh prepare 的隔离快照 current graph 已过时，
  或不满足正常 producer 的 activation identity 门时，可在已批准请求预算内于 reserve 显式启用；它会在隔离库
  执行真实全市场 provider refresh，不修写生产 graph。可用 `--graph-max-dispatches N` 在计划中收紧实际 HTTP 发送上限。默认 50 次，最多 50 次，时限 3600 秒。
  隔离图谱刷新把同一份全市场行情响应按每批最多 200 只写入。每批写前复核权限，写入的行情和该批 RawAudit 均关联到同一份原始响应。
  隐藏重试、不可观测 adapter、重定向、超额或 task 吞掉的 transport guard 均阻断，v2 receipt 保留安全计数。
  新 stage 的调用必须计入该次总预算，不能在原两个 stage 上限外静默加额。该选择进入不可变 attempt plan 和
  prepare receipt，不改变日期、新鲜度、15:00、正常 activation UUID 或 provider-probe 门槛；失败 attempt 不续跑。
- 所有经 SSH 或 pipe 传输后执行/解析的脚本与配置都必须逐项用 `--transport-input` 登记；runner 在远端构建前验证
  UTF-8、无 BOM/NUL/CR。迁移阶段只校验 source env 的必要 DB identity，再重建最小 migrator stage env；该私有文件只保留 DB identity、Django `SECRET_KEY` 与历史 migration 可能需要的 `AGOMTRADEPRO_ENCRYPTION_KEY`，provider/API secret 不进入 stage env，任何 secret 都不得进入 argv、report、诊断或 release bundle。
- `isolated_database_migrations` 在任何 provider stage 之前使用候选镜像迁移**精确绑定的 disposable PostgreSQL**。该 stage 的
  Django `DATABASE_URL` 只取 `MIGRATOR_DATABASE_URL`；只校验 source env 的必要 DB identity 后重建最小 migrator stage env，仅允许
  DB identity、`SECRET_KEY` 与 `AGOMTRADEPRO_ENCRYPTION_KEY`。迁移容器不注入 provider env/凭据/路由，迁移命令只访问精确绑定的隔离
  PostgreSQL；生产 entrypoint 另等待精确绑定的隔离 Redis。stage 与其他 S6 stage 复用非 internal network，外连未物理封禁/验证，
  不能宣称网络层零外网。report 只记录候选/image、隔离 database/container identity、迁移命令和
  `pending_before/applied_migrations/pending_after`，不含 URL 或密码；`database_address` 必须是从隔离 Docker network inspect 得到的合法 IP。
  成功后 launcher 必须立即用 runtime URL 执行只读 preflight，确认同一 database/container/image 且无 pending migrations；该步骤不迁移生产库。
- 旧 attempt 若以 `REHEARSAL_WRITE_MIGRATIONS_PENDING` 阻断，不能手工应用候选 migrations 再用 `--resume` 补证据。新候选必须使用
  fresh attempt 和新的 disposable 数据库；迁移阶段若超时或提交结果未知，保留失败 attempt 并重新准备新隔离数据库，不自动重放。
- `financial_scope_authorization` 紧随候选迁移和 runtime DB 只读复核执行。个人系统 owner 以现有 active superuser 交互认证；自动化操作身份固定记录为
  `s6.personal-system-operator`，不伪造第二名人类。授权精确绑定 candidate/image、provider identity、contract/parser、deployment region、
  完整 universe 与 `2N/4N/200` ceiling，只写 disposable PostgreSQL，并在 provider 出网前由 runner 复核。报告明确
  `production_manifest_review_satisfied=false`。若通用恢复机制遇到已完成的授权 checkpoint，也必须先从当前隔离数据库只读重验未撤销、
  未过期且全部绑定不变，失败时不得进入 provider stage；发布证据 validator 还会把授权数据库身份与迁移、财报切片及 scope discovery
  报告交叉核对。该授权不替代生产 financial publication 需要的独立 owner/reviewer 双事件和有效 ceiling。
- 全新 S6 还会执行 `akshare_financial_slice`：它要求隔离 PostgreSQL/Redis 和 provider identities
  快照中的唯一 `akshare_financial_route`。隔离库的旧精度写入器只从未存有原生精确值的证券和报告期组合中选取样本。
  有已绑定的来源凭据时，请求使用原始公告日，v3 的下一交易日开盘时间仅表示可用时间。
  旧记录的 `announced_at` 或 `available_at` 只提供待核实的请求日期。只有这次精确 asset/date 的双原件、
  两个同 provider RawAudit、typed source-time contract 和单次 atomic fact write 才构成新证据。
  该 stage 的逻辑 provider 请求固定为 `N=1, 2N=2`；零写故障反例绑定到候选 CI 的 JUnit SHA，
  不会额外产生真实 provider 请求。
- S6 另要求 `financial_scope_capacity` 全范围证据：它在带 release guard 的 disposable PostgreSQL 中，按 scope-discovery
  pre-egress owner event 对每只活跃证券做两类独立读取，封存来源报告、全量预算、财报 universe 与证据/artifact ledger 摘要；
  它只写隔离 raw capture/audit 与加密 artifact，`fact_writes` 和 `publication_writes` 必须为零。该 hash graph 不是加密签名，
  也不替代生产 `data_owner`、独立 reviewer 或生产 owner ceiling；市场容量报告和 N=1 财报 slice 都不能替代它。该阶段把同一
  宿主 output 目录额外绑定到候选容器 `/tmp` 下的专用 stage 路径，并固定 `TMPDIR=/tmp`；artifact root 必须位于该临时根下；runner 仍从原 stage output 读取、密封并打包
  相同 inode。路径或隔离数据库契约不符会以稳定的 raw-artifact 阻断码失败关闭，不得把普通 stage mount 放宽成通用 artifact root。
- 全市场 S6 校验完整或部分财务范围报告时，使用同一份已核验的来源报告。校验器按隔离库原始授权的候选、批准人、事件、
  数据源绑定、证券全集、预算与有效期，复算批准回执及登记记录的摘要。原始授权报告须在范围采集开始前或同时完成，
  采集结束和正式校验均须早于授权截止时间。该路径的签发上限为 24 小时。恢复演练保留首次授权报告，
  不用复核时钟重置期限。其他格式的手工授权记录不能直接替代 S6 签发记录。摘要只能证明输入一致，
  仍须按原流程回读隔离库中的批准事件并核实撤销状态。单独的财务切片继续使用自身的准入条件。
- 将全新 S6 release bundle 复制到生产受控入口后，可用
  `python manage.py import_financial_scope_capacity_receipt --bundle-dir <release-root> --actor <superuser>`
  只读重验候选、provider/universe、完整 hash/artifact graph 和生产双人 review/owner ceiling，并追加一条 production import ledger；
  需要交互式 superuser 密码、非 DEBUG PostgreSQL，不运行 refresh，也不写 fact/publication。bundle hash graph 依赖既有可信传输/保管边界，
  当前没有加密签名或外部 source-identity proof。
- 导入后，使用 `python manage.py record_financial_scope_manifest_pointer --production-import-id <import-uuid> --expected-revision <revision> --actor <superuser>` 选用该记录封存的范围。首次选用的预期版本为 0。入口复核当前候选、生产范围、两份签批及额度，并在一个事务中核对写后的指针。相同输入重试会读回原版本。正式批次启动时另行校验每只证券的来源时间证据。
- 在候选镜像挂载审核过的批次索引、发行人原文及每只证券的来源计划。运行
  `python manage.py prepare_native_financial_batch_inputs --inputs <absolute-path> --sha256 <index-sha256>` 校验这些原件。
  索引绑定候选完整 SHA、workflow、生产导入编号、全范围摘要、操作人、要求的指标和逐证券字段。每个字段指定数值资格、单位、发行人披露值及其比较精度。经授权启用时加 `--activate --reason <reason>`，将路径和摘要写入同一生产配置版本。
  标准财务容量任务在消费单次导入前核验范围、来源资格和待写键。每只选定证券的 Main 和 Balance 各预留一次，按实际物理请求记账。行情容量和单证券 E1 的计数分别留存。
- 生产原生财务批次提交后，在同一候选镜像中运行
  `python manage.py reconcile_native_financial_batch --candidate-sha <sha> --run-id <writer-uuid> --operator <actor> --required-metric <code> --slice <plan-file> <plan-sha256> <forecast-sha256>`。
  将批准范围内的每个指标各传一次 `--required-metric`，每只证券各传一次 `--slice`。预测摘要取自对应批次写入前落库的 `SyncCheckpoint`，游标名为 `native-financial-prewrite`。
  命令逐字段输出原值、单位、精确值和原始审计标识。原始字段缺口在 `missing_metrics` 中列出，部分写入或缺项以非零状态退出。
  原生写入器逐字段核对本次对应端点的留存响应，并在同一事务的采集事件中记录 Main、Balance 两份 RawAudit 的标识、版本和内容摘要。
  验收投递时还须核对该事件对应的已投递 outbox 和接收回执。
- 治理真源：`governance/release_rehearsal_policy.json` 的 `required_reports`。

- 若旧应用在迁移后无法读写，生产升级须为备用镜像单独取得 S6 回执。在常规 prebuilt 参数之外，
  为 `scripts/deploy-vps.ps1` 提供 `-CompatibleRollbackReceipt` 和该文件的 `-CompatibleRollbackReceiptSha256`。
  两份回执分别绑定不同提交、镜像和 CI，迁移清单须一致。先在隔离 PostgreSQL 验证候选与备用镜像能交叉读写已提交的数据。
  部署时用 `-RehearsalMaxAgeHours`（Python 入口为 `--release-rehearsal-max-age-hours`）指定证据有效期，默认 24 小时，范围为 0.25 至 168 小时。主备分别取部署参数与各自 S6 回执中的较短期限。首批十只的两项上限均不得超过 24 小时。远端镜像核验和可选的人工确认结束后，按同一个 UTC 时点复验主备。脚本在下发部署命令前按本机 UTC 时钟核对各次主备校验所得的最早 `valid_until`。达到截止时刻、截止时间缺失或不含时区、时钟早于末次复验开始时刻均停止。仅构建模式不能通过确认提示转入部署。
  当 `decision_rhythm.0017` 待应用且在服模型缺少 `candidate_recommendation_ids` 时，旧镜像无法插入迁移后的执行关联行。升级预检会拦截未绑定兼容回退的操作。演练时应核对存量行、双向新增和更新、候选列表与确认字段，并验证迁移提交前后选择的恢复镜像。
  首批十只改用 `-ReleaseRehearsalProfile first-financial-batch`、`-RehearsalBatchScopeSha256`，并把首批 manifest 已绑定的兼容性证明及其 SHA-256 传给相同回退参数；不伪造第二份全市场 S6 回执。
  生产迁移使用单事务，提交前回到原应用，提交后启用已验收的备用镜像。两条路径均使用原生产库。
  生产迁移脚本从当前发布的受限 `deploy/.env` 读取字段加密密钥，按环境变量名传给一次性 migrator。
  核验迁移应覆盖使用同一密钥加密的已有配置行。绑定可写回退的升级沿用在服版本的 SDK 登录设置，包括原有空值。

- 仅当前 `4149/8fb`、`releases/20261101013730` 与空目录 manifest 的一次 legacy bootstrap，允许在
  标准候选 v1/S6/image 校验之后显式提供四项 `--observed-rollback-{baseline,compatibility}-{json,sha256}`。
  它们分别绑定实际只读运行态及隔离备份上的 v2 两阶段迁移原件；未知旧 build 字段保持 null，
  不是补造旧 v1 清单。只接受 prebuilt upgrade、保留 catalog、正常备份和自动恢复，不支持清库、SQLite
  导入或 decision/alpha repair。PhaseA 停五个 writer，一次 MigrationExecutor 精确保留独立叶节点
  `ai_provider.0005_drop_plaintext_api_key`，迁移其他叶节点且不发送 pre/post_migrate；唯一 pending 必须为该项。
  核对全部旧 Data Center 列/行、旧镜像完整 ORM 和新版只读 web 后，切换现代 anchor 并退休旧基线。
  PhaseB 第一项执行标准全量 migrate（保留原密钥校验、原子事务和表锁），零 pending 与 canonical schema
  验收后才执行 metadata/static/bootstrap 并启用五服务。schema 未证实时，失败仅恢复带数据库及
  `sqlite_data` 只读约束的现代 web，并保留只读 overlay、停止 workers；不能回旧镜像或恢复旧数据库。
  常规迁移和 S6 不使用该两阶段模式。兼容原件还必须证明明文字段确实移除、密文值未变及当前完整 ORM schema。
  Wrapper 即使收到非零退出码也下载并校验同 attempt 的 observed report；只有 `outcome=deployed` 才能
  继续 E1，`partial` 仍需向前修复。这一路径不授予 Publication 资格，其余部署继续走原标准入口。

- 正式生产数据库口径以 PostgreSQL 为准；本文件中的 `SQLite` 命令仅对应本地开发 / 首次体验路径。

### Django 命令

```bash
# 一键安装本地最小运行环境（推荐给首次 clone 用户）
install.bat

# 安装完整开发环境（pytest / Playwright / mypy 等）
install.bat --dev

# 启动开发服务器
agomtradepro/Scripts/python manage.py runserver

# 启动本地预览服务（后台常驻，适合直接打开页面看）
powershell -ExecutionPolicy Bypass -File scripts/start-local-preview.ps1

# 启动本地预览服务前，先刷新市场温度计链路
powershell -ExecutionPolicy Bypass -File scripts/start-local-preview.ps1 -RefreshMarketThermometer

# 停止本地预览服务
powershell -ExecutionPolicy Bypass -File scripts/stop-local-preview.ps1

# 启动开发菜单
start.bat

# 杀掉所有 Django runserver 进程
powershell -ExecutionPolicy Bypass -File scripts/kill-django.ps1

# 只杀掉指定端口的 Django runserver 进程
powershell -ExecutionPolicy Bypass -File scripts/kill-django.ps1 -Port 8000

# 数据库迁移
agomtradepro/Scripts/python manage.py makemigrations
agomtradepro/Scripts/python manage.py migrate

# 生成本地 .env 并自动补齐安全密钥
agomtradepro/Scripts/python manage.py bootstrap_local_env

# 创建超级用户
agomtradepro/Scripts/python manage.py createsuperuser

# 本地刷新市场温度计输入 + 重算快照
powershell -ExecutionPolicy Bypass -File scripts/refresh-local-market-thermometer.ps1

# 直接同步市场温度计输入（不传 as-of-date 时使用 Celery 同款结算日期解析）
agomtradepro/Scripts/python manage.py sync_market_thermometer_inputs

# 直接计算市场温度计；默认会先同步输入，blocked 结果不会落库
agomtradepro/Scripts/python manage.py calculate_market_thermometer

# 诊断当前可计算状态但不先同步输入；仅用于排查，不作为正式刷新入口
agomtradepro/Scripts/python manage.py calculate_market_thermometer --skip-sync

# 如需保留 blocked 快照用于审计，显式允许 blocked 写入
agomtradepro/Scripts/python manage.py calculate_market_thermometer --allow-blocked-write

# 同步宏观数据
agomtradepro/Scripts/python manage.py sync_macro_data

# 准备基金研究页面数据（fund_info + NAV + performance）
agomtradepro/Scripts/python manage.py prepare_fund_research_data --start-date 2024-01-01 --end-date 2024-12-31

# 初始化配置数据
agomtradepro/Scripts/python manage.py init_asset_codes
agomtradepro/Scripts/python manage.py init_indicators
agomtradepro/Scripts/python manage.py init_thresholds
agomtradepro/Scripts/python manage.py init_weight_config
agomtradepro/Scripts/python manage.py init_prompt_templates
agomtradepro/Scripts/python manage.py init_fee_configs

# Alpha 模块（Qlib 集成）
agomtradepro/Scripts/python manage.py init_qlib_data --check
agomtradepro/Scripts/python manage.py train_qlib_model --name mlp_csi300 --type LGBModel --activate
agomtradepro/Scripts/python manage.py activate_model --model-name mlp_csi300 --version <hash>
agomtradepro/Scripts/python manage.py rollback_model --model-name mlp_csi300
agomtradepro/Scripts/python manage.py list_models
```

- `start.bat` 选项 `2`（SQLite + Redis + Celery）会在独立的 Django 日志窗口中启动服务，菜单窗口会立即返回。
- `start.bat` 选项 `2`（SQLite + Redis + Celery）会在独立的 Django 日志窗口中启动服务，原菜单窗口会自动退出，避免重复启动。
- `scripts/start-local-preview.ps1` 会用 `scripts/local_preview_server.py` 在后台拉起一个轻量本地预览实例，默认地址固定为 `http://127.0.0.1:8000/`，并把 PID 写到 `tmp/local-preview-8000.pid`，日志写到 `logs/local-preview-8000.stdout.log` 和 `logs/local-preview-8000.stderr.log`。
- 若本地库中的默认预览账号仍可用，`scripts/start-local-preview.ps1` 会额外输出 `Preview credentials`，当前开发库默认可用为 `admin / Aa123456`。
- 若当前工作环境外网受限，可用 `scripts/refresh-local-market-thermometer.ps1` 单独刷新温度计链路，或在启动预览时加 `-RefreshMarketThermometer` 先刷新再起服务。未显式传入 `--as-of-date` 时，市场温度计命令使用与 Celery 任务一致的结算日期解析；交易日 16:00 前默认锚定上一可用交易日，避免盘中半截数据污染正式快照。
- `calculate_market_thermometer` 默认会先执行输入同步；`--skip-sync` 仅作为诊断模式使用。若结果为 `blocked`，手工命令默认只输出诊断结果、不写入快照；只有显式传入 `--allow-blocked-write` 才会持久化 blocked 快照用于审计。
- 市场温度计 `new_investor_accounts` 默认先走 AKShare，近月缺口会自动回退到上交所月报账户新开户表并写入 proxy 审计字段。若两个在线源都不可用或需要人工补历史月份，再生成模板并 dry-run：`python manage.py import_investor_accounts --print-template`，`python manage.py import_investor_accounts --file <csv_path> --dry-run --json --fail-on-warning`。若源 CSV 是“万户”口径，显式加 `--value-unit 万户`，系统会换算成 canonical `户` 并保留原始单位审计字段。
- 管理端也可通过 `POST /api/data-center/market-thermometer/import/investor-accounts/` 补数，支持 `csv_text` / 文件上传、`dry_run`、`value_unit`、`fail_on_warning`，与 CLI 走同一 use case。
- Windows 下如通过环境变量覆盖 `DJANGO_LOG_LEVEL`，启动链路会自动清理首尾空格，避免日志配置导致启动失败。
- `install.bat` 默认只安装本地最小运行依赖（由 `pyproject.toml` 生成的 `requirements-prod.txt`），不会再强制拉起 Playwright / pytest 等开发工具；如需完整开发栈，显式使用 `install.bat --dev`。
- `pyproject.toml` 是依赖声明唯一真源；修改依赖后运行 `python scripts/sync_dependency_projections.py` 更新 pip 兼容投影，再用 `pip-compile requirements-prod.txt -o requirements-prod.lock` 刷新生产锁。CI 可用 `python scripts/sync_dependency_projections.py --check` 检查漂移。
- 清理本地测试数据库、TUI 日志、crash dump 与 `tmp/` 缓存：`powershell -ExecutionPolicy Bypass -File scripts/clean-workspace-artifacts.ps1`；先预览可加 `-WhatIf`。
- `scripts/dev.bat` 现在会先执行 `manage.py bootstrap_local_env`，自动创建 `.env` 并补齐 `SECRET_KEY` / `AGOMTRADEPRO_ENCRYPTION_KEY`，避免首次启动出现密钥缺失 warning。
- 开发环境默认强制使用本地内存缓存；即使 `.env` 里保留了 `REDIS_URL`，也不会把登录和页面 API 绑死到 Redis。只有显式设置 `USE_REDIS_CACHE=true` 才会启用开发态 Redis 缓存。
- 使用 `start.bat` 选项 `2` / `scripts/docker-dev.bat --sqlite` 启动 Celery 时，worker 会同时监听 `celery,qlib_infer,qlib_train` 三个队列；否则 `apps.alpha.application.tasks.qlib_predict_scores` 会堆积在 `qlib_infer` 队列，首页 Alpha 无法自动刷新。
- Dashboard 首页 Alpha 默认仍优先走账户池专属 cache；当 `strict_valuation` / `price_covered` 覆盖过窄时，系统会自动扩大到更宽的账户池模式，并优先复用最近的广义 Qlib cache 再按当前账户池成分裁剪，避免空白推荐。
- `python manage.py build_qlib_data --check-only` 的默认新鲜度窗口已收紧到 `5` 天，与首页 Alpha cache 判定保持一致；若请求日尚无本地日线，但最新交易日仍在该窗口内，页面会展示“最新可用交易日”的 Qlib 结果，而不是误报为历史缓存。
- 本地未启动 Redis 时，登录锁定缓存和 DRF 节流会自动降级为“记录 warning 但不阻断页面/API”，因此 `/ai/`、`/ai/me/`、`/ai/quotas/` 等入口不再因 Redis 缺失直接报 500。
- 从 2026-04-03 起，开发环境 `runserver` 会额外落盘到项目本地 `logs/` 目录，文件名格式为 `django-dev-YYYYMMDD-HHMMSS.log`，每次启动生成一个新文件。
- 开发日志默认按单文件 `20MB` 轮转，保留 `5` 个备份；可用环境变量 `DJANGO_DEV_LOG_MAX_MB` 和 `DJANGO_DEV_LOG_BACKUP_COUNT` 覆盖。

### Dashboard 兼容入口

- `/dashboard/`：保留登录保护；认证后重定向到 `/tui/?screen=command-center.overview`。
- `/tui/?screen=command-center.overview`：当前 TUI Workbench 总览入口。

### TUI Workbench

- `/tui/`：DOS/PCTools 风格经典 UI 平替入口，面向用户任务组织，不按 API endpoint 组织。
- 运行时只读取已发布 metadata：优先 `terminal_tui_metadata_registry` 的 `published` 记录，缺省回退到 `config/tui/published/tui_operation_graph.published.json`。
- TUI metadata 是 schema-first 发布物：字段、类型、widget、风险、panel kind 和来源前缀由 `config/tui/schema/tui_metadata.schema.v3.json` 与 `validate_tui_metadata()` 固定；AI/人工不得临时发明结构。
- 字段 metadata 必须来自 Django model、DRF serializer/OpenAPI、DDD 聚合根、SDK 签名或 MCP typed contract；业务描述只能影响文案和分组。
- 运行时 graph 使用 compact 存储；validator 会恢复默认字段。生成证据单独写入 `config/tui/generated/tui_operation_evidence.generated.json`，不再内联到 graph。
- 编译期可以用 API、SDK、MCP、classic 模板作为证据；运行时不得扫描源码、模板、SDK、MCP 或 URL resolver。
- Django 宿主导出 compile-time 证据时，优先使用：
  - `agomtradepro\Scripts\python.exe manage.py export_tui_django_contracts --output tmp\tui_django_contracts.json`
  - `agomtradepro\Scripts\python.exe scripts/generate_openapi.py --format json --output tmp\tui_openapi.json`
- 普通 UI 不展示 endpoint、method、裸 JSON；原始响应只允许放在 Raw Response 调试抽屉。
- 主题系统固定为三套运行时模式：`A` 冷色科研终端、`B` 中性金融专业终端（默认）、`C` 风控控制台；`Alt+T` 循环切换，切换时不得刷新页面或丢失当前 TUI 状态。
- 所有颜色必须走统一 theme token：`background / panelBackground / primaryText / secondaryText / border / highlight / accent / success / warning / error / grid`；不得在组件内新增写死颜色。
- 经典页面平替 screen 应提供 `default_action_key`，避免进入页面后只是空任务选择器。
- 首页/总览用 `dashboard_panels` 组合已审核 action，不在 JavaScript 里硬编码业务行。
- TUI 信息架构唯一真源为 `config/tui/ia/tui_information_architecture.v1.json`；groups/modules、12 个 published 目标屏、4 个 retained runtime 屏、旧 key aliases、8 步 workflow、audience、panel 与 action density 不得在编译器、runtime 或前端重复硬编码。
- action 超量折叠读取 `screen.action_density`；admin panel 只允许同一 admin 屏内的被动 GET 自动加载，写入和 AI action 必须显式触发。
- 发布规模、action 分类、smoke 结果和 deferred 记录只读取 `config/tui/published/tui_operation_graph.published.json` 与当前生成报告，本快速参考不维护数字副本。已验证行为包括必填参数提示、写入确认、admin 可见性、session 保留、公开分享密码挑战和 detail/datagrid 语义选择。

```powershell
# 导出 Django model / domain dataclass compile-time contracts
agomtradepro\Scripts\python.exe manage.py export_tui_django_contracts --output tmp\tui_django_contracts.json

# 导出 OpenAPI compile-time contracts
agomtradepro\Scripts\python.exe scripts/generate_openapi.py --format json --output tmp\tui_openapi.json

# 生成候选图，并将证据快照写到单独 evidence 文件
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\generate_tui_metadata.py --include-safe-api-actions 9999 --include-parameterized-api-actions 9999

# 生成运行时发布图，不携带原始证据数组
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\generate_tui_metadata.py --include-safe-api-actions 9999 --include-parameterized-api-actions 9999 --publish-ready --output config\tui\published\tui_operation_graph.published.json

# 执行发布图并剪枝失败的自动候选；这一步允许发现并写出剪枝结果
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\smoke_tui_actions.py --metadata-path config\tui\published\tui_operation_graph.published.json --json-output tmp_tui_smoke.json --prune-output config\tui\published\tui_operation_graph.published.json

# 将通过 smoke 的高价值工具提升到用户任务 screen
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\promote_tui_business_screens.py config\tui\published\tui_operation_graph.published.json

# 推广后严格验证，必须 error=0
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\smoke_tui_actions.py --metadata-path config\tui\published\tui_operation_graph.published.json --json-output tmp_tui_smoke.json --fail-on-error

# 校验已发布 TUI metadata
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\validate_tui_metadata.py config\tui\published\tui_operation_graph.published.json

# 发布已审核 metadata 到本地 DB registry
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\publish_tui_metadata.py config\tui\published\tui_operation_graph.published.json --approve --generation-source mixed --backend-version "local-dev" --source-evidence-path config\tui\generated\tui_operation_evidence.generated.json --review-note "Reviewed TUI metadata"

# 只读校验 DB 当前生效 payload 与本 release 文件一致；不一致时退出码为 1
agomtradepro\Scripts\python.exe tui-metadata-compiler\scripts\publish_tui_metadata.py config\tui\published\tui_operation_graph.published.json --check --registry-key default

# 重复发布同一份 compacted payload 时会 no-op，不再新增 registry 历史行

# TUI 契约与渲染核心回归
agomtradepro\Scripts\python.exe -m pytest tests\unit\test_tui_workbench.py tests\unit\test_tui_ui_mode.py tests\unit\test_tui_metadata_compiler.py -q -p no:cacheprovider
```

VPS 发布统一调用 `scripts/publish-tui-release.sh <release-version>`。部署顺序固定为数据库迁移、TUI 幂等发布、active registry 哈希校验、冷启动 bootstrap、服务切换和部署后验收；任一步失败即阻止 release 生效。`scripts/deploy_vps_verify.py` 会再次执行只读 registry 校验。自动回滚会从 `previous` release 重新发布旧 JSON，避免代码已经回退而数据库仍覆盖为新 TUI 图。

### 能力路由网关

- `/settings/capability-gateway/`：统一接入页，面向用户和管理员展示 Token 获取、读写级别选择、Route API、Web Chat API、TUI 验证、MCP 工具治理入口，以及可直接复制给 Agent 的启动 Prompt。
- `/api/ai-capability/route/`：外部 Agent 的统一能力入口。请求体至少包含 `message` 与 `entrypoint`，可通过 `context.params` 提供能力参数。
- `/api/ai-capability/web/`：网页聊天入口，复用同一套 Capability Router，并返回建议动作与回答链元数据。
- `/api/ai-capability/capabilities/`：能力目录列表，可按 `source_type`、`route_group`、`category`、`q` 过滤。
- `/settings/mcp-tools/`：管理员 MCP 工具治理页；只有 `enabled_for_routing=True` 的 MCP capability 才会进入 AI 路由候选集。
- `python manage.py govern_ai_capability_catalog --apply`：治理 AI Capability Catalog，清理不在当前 API/MCP 源内的历史自动采集项；安全只读能力自动放行，写入能力保留确认，高风险 MCP 保持待人工复核，unsafe API 标记拒绝。
- MCP 可执行工具以 `sdk/agomtradepro_mcp/tools/*` 中的 `@server.tool()` 代码注册为真源；数据库中的 `ai_capability_catalog` 是同步快照和治理投影，不作为任意可执行代码入口。
- `sync_ai_capability_catalog` 默认会在 API/MCP 同步后执行治理；如需只看原始采集结果，可加 `--skip-governance`。
- TUI 运行时保留 4 个稳定 screen key：普通登录用户可见 `cli.terminal` 与 `capability-router.self-service`；管理员额外可见 `ai-ops.system-providers` 与 `capability-router.mcp-center`。系统服务商、用户配额、MCP Token、Prompt、实盘订单/对账、智能提案等列表通过行操作进入预填充表单或确认流程，提交后刷新来源列表；`ai-ops.user-quotas`、`capability-router.gateway`、`capability-router.admin-access` 等旧 key 由 IA alias 归并到对应治理屏；未知或越权 screen 分别返回结构化 404/403。
- Dashboard collection actionability 是发布硬门禁：同一集合的 datagrid 与带路径主键的 `POST/PUT/PATCH/DELETE` 动作必须通过 `row_actions` 连接。`param_map` 只负责行身份或已有行值，必填 body 字段由打开后的表单收集；聚合接口（例如 MCP self-service、QMT onboarding）需增加显式 actionability 合同测试。

```powershell
# 同步 MCP 工具到 Capability Catalog
agomtradepro\Scripts\python.exe manage.py sync_ai_capability_catalog --source mcp_tool

# 测试统一路由 API（把 <TOKEN> 替换为 /account/mcp/ 生成的 Token）
curl.exe -X POST "http://127.0.0.1:8000/api/ai-capability/route/" `
  -H "Content-Type: application/json" `
  -H "Authorization: Token <TOKEN>" `
  -d "{\"message\":\"现在系统状态如何？\",\"entrypoint\":\"agent\",\"context\":{\"answer_chain_enabled\":true}}"
```

### 后台入口模型

- `/settings/`：设置中心，统一承接配置类入口
- `/admin-console/`：管理控制台，统一承接管理员日常操作、集中风控、Agent 任务与提案、生产就绪和计划任务入口
- `/admin/`：Django Admin，仅保留给底层模型和未产品化功能
- 顶部导航分组：`研究`（宏观环境 / 策略研究 / 智能模块）、`执行`（决策工作台 / 账户与执行）、`平台`（设置 / 数据源 / AI 与自动化 / 运行校验）、`帮助`（文档 / API）、`运维`（管理员与值守）
- `/dashboard/` 是受登录保护的 TUI 兼容入口；登录后转到总览 screen。Classic Dashboard 模板和数据 API 继续保留。

### 宏观数据页交互

- `/macro/data/` 图表默认先聚焦最近 `36` 个周期，底部缩放条可继续拖拽细选区间。
- 页面内置 `近12 / 近24 / 近36 / 近60 / 全部` 快捷区间按钮，适合长序列快速切换。
- `表格详情 / Markdown` 会打开右侧明细抽屉，可在“当前区间 / 全部记录”之间切换，并复制带单位、来源、发布时间与新鲜度字段的 Markdown 表格。

### Celery 命令

```bash
# 启动 Celery Worker（默认队列）
celery -A core worker -l info

# 启动 Celery Beat（定时任务）
celery -A core beat -l info

# Qlib 专用 Worker（Alpha 模块）
celery -A core worker -l info -Q qlib_train --max-tasks-per-child=1
celery -A core worker -l info -Q qlib_infer --max-tasks-per-child=10
```

- Windows 本地开发优先使用虚拟环境解释器启动 Celery，避免 `celery.exe` 包装器静默退出：

```powershell
$env:DJANGO_SETTINGS_MODULE = "core.settings.development"
agomtradepro\Scripts\python.exe -m celery -A core worker --pool=solo --concurrency=1 -Q celery,qlib_infer,qlib_train -l info

# 等价的 Django 管理命令形式，适合 readiness 连续运行验收
agomtradepro\Scripts\python.exe manage.py celery_worker_windows --queues=celery,qlib_infer,qlib_train --hostname=readiness@%h
# 也兼容 Celery 常用短参数：-Q celery,qlib_infer,qlib_train -n readiness@%h

# 只读检查个人投研连续运行监控，不生成 readiness evidence
powershell -ExecutionPolicy Bypass -File scripts/check-personal-readiness-monitor.ps1 -SummaryOnly
# 只模拟 monitor 摘要的“下一操作检查点”rollover；不改系统时间，不生成 evidence
powershell -ExecutionPolicy Bypass -File scripts/check-personal-readiness-monitor.ps1 -SummaryOnly -ReferenceTime "2026-07-03T16:20:00+08:00"

# 假设某个交易日的下午时间点做只读模拟；默认时间点会跟随 target-date，不改系统时间，不生成 evidence，不推进验收计数
agomtradepro/Scripts/python manage.py simulate_personal_readiness_checkpoints --target-date 2026-07-06

# 最终验收必须同时要求本地 Celery beat/worker 运行态
powershell -ExecutionPolicy Bypass -File scripts/check-personal-readiness-monitor.ps1 -StrictAcceptance

# scheduler-clean 连续验收期间，默认等待 Celery beat 生成 daily evidence；
# 手动 run_personal_readiness_daily 只用于诊断/补录，不能推进 scheduler-clean 计数。

# 配置决策级行情刷新；默认包含 15:35 预 readiness 刷新，避免 16:10 证据运行时 quote 过旧
agomtradepro/Scripts/python manage.py setup_decision_quote_refresh
# 如需调整收市后窗口，可显式设置预 readiness 刷新时间
agomtradepro/Scripts/python manage.py setup_decision_quote_refresh --pre-readiness-hour 15 --pre-readiness-minute 35

# 配置个人投研 readiness 日终证据任务；当前默认是交易日 16:10 Asia/Shanghai
agomtradepro/Scripts/python manage.py setup_personal_readiness_daily
# 与上面的预刷新配套，证据任务必须晚于预刷新且不早于 16:00
agomtradepro/Scripts/python manage.py setup_personal_readiness_daily --hour 16 --minute 10

# 配置周报自动顾问任务；当前默认是周五 17:30 Asia/Shanghai，且必须晚于每日 evidence
agomtradepro/Scripts/python manage.py setup_auto_advisor_weekly_report --hour 17 --minute 30
# 未传 user/account scope 时会保留既有范围；如需改回全量活跃账户，显式加 --clear-scope
agomtradepro/Scripts/python manage.py setup_auto_advisor_weekly_report --hour 17 --minute 30 --clear-scope
# 如需限定账户，--account-ids 必须和 --user-id 一起使用
agomtradepro/Scripts/python manage.py setup_auto_advisor_weekly_report --hour 17 --minute 30 --user-id 7 --account-ids 101,102
```

- `/api/ready/` 的 Redis 检查会优先检查 Django Redis cache；开发环境默认 `USE_REDIS_CACHE=false` 时，会改用 `REDIS_URL` / `CELERY_BROKER_URL` 做 Redis `PING`。因此本地 cache 仍可保持 LocMem，但 Redis/Celery readiness 仍能反映真实 broker 状态。
- `/api/ready/` 的 Celery 检查要求至少一个 worker 正在响应；只启动 Redis 容器但不启动 worker 时，Celery 会显示 `No Celery workers responded`。
- 计划任务中心 `/ops/task-monitor/` 可查看 `PeriodicTask` 和 Celery 运行态，并可在“收市后 Readiness 时间”面板直接修改 `decision-quote-pre-readiness-refresh`、`personal-readiness-daily-evidence` 与 `dashboard-auto-advisor-weekly-report` 的执行时间。个人 readiness 默认依赖工作日 `15:35 Asia/Shanghai` 先刷新决策级行情，再由 `16:10` 的证据任务产出日终证据，并在周五 `17:30` 生成周报自动顾问；证据任务不得早于 16:00，因为系统在 16:00 前仍可能把最新已闭市交易日解析为前一交易日。
- 从 2026-04-07 起，Celery 独立日志会落盘到项目本地 `logs/` 目录：
  - Worker: `logs/celery-worker.log`
  - Beat: `logs/celery-beat.log`
- Celery 日志默认按单文件 `20MB` 轮转，保留 `5` 个备份；可用环境变量 `CELERY_LOG_MAX_MB` 和 `CELERY_LOG_BACKUP_COUNT` 覆盖。
- 开发环境的 Celery Beat 现在固定使用 `django_celery_beat.schedulers.DatabaseScheduler`，本地启动链会在 Beat 启动前执行 `manage.py setup_macro_daily_sync --hour 8 --minute 5`，统一对齐 `daily-sync-and-calculate`、`check-data-freshness`、`high-frequency-generate-signal`、`high-frequency-recalculate-regime` 这 4 条关键数据链任务。

### 测试命令

```bash
# 运行全部测试
pytest tests/ -v

# 运行本地全量回归入口（默认包含 preflight + backend + browser + RC 子集）
python scripts/run_full_regression.py

# 运行 fund research 专项冒烟（API + SDK + MCP）
python scripts/run_fund_research_smoke.py --auto-token-user admin

# 只跑测试基础设施和浏览器矩阵
python scripts/run_full_regression.py --stages preflight,browser

# 运行特定模块测试
pytest tests/unit/domain/ -v
pytest tests/integration/ -v -m "not live_required and not optional_runtime and not diagnostic"

# 运行依赖 live server / 实时环境的集成测试
set AGOMTRADEPRO_LIVE_SERVER=1
pytest tests/integration/test_complete_investment_flow.py tests/integration/test_backtesting_flow.py -v -m live_required

# 运行依赖实时行情与本地 8000 服务的测试
set AGOMTRADEPRO_RUN_LIVE_REALTIME_TESTS=1
pytest tests/integration/test_realtime_monitoring_flow.py -v -m live_required

# 当前数据 observation/freshness/failover 契约门禁
python scripts/check_current_data_contracts.py
pytest tests/unit/ci/test_check_current_data_contracts.py -q

# 运行可选重依赖测试（例如 Qlib / worker）
pytest tests/integration/test_qlib_integration.py -v -m optional_runtime

# 运行脚本式诊断测试（默认不进入 CI / nightly）
pytest tests/integration/test_new_modules.py -v -m diagnostic

# 运行综合 UAT 回归（显式管理 Django live server，拒绝整组 skip 假绿）
python tests/uat/run_uat.py

# 单独跑 Playwright smoke / UAT（helper 会起服务、传 --base-url、校验最小执行数）
python scripts/run_live_server_pytest.py --suite-name smoke --port 8010 --base-url http://127.0.0.1:8010 --junitxml reports/quality/local-smoke.xml --min-tests 10 -- tests/playwright/tests/smoke -q --browser chromium
python scripts/run_live_server_pytest.py --suite-name uat --port 8011 --base-url http://127.0.0.1:8011 --junitxml reports/quality/local-uat.xml --min-tests 20 -- tests/playwright/tests/uat -q --browser chromium

# 生成覆盖率报告
pytest tests/ -v --cov=apps --cov-report=html

# 运行特定测试文件
pytest tests/unit/test_regime_services.py -v

# Alpha 运维页 / Dashboard refresh / RSS / Decision repair / Provider 告警回归套件
python scripts/run_alpha_ops_regression.py
```

- `scripts/run_live_server_pytest.py` 会在执行前检查 `/account/login/` 可达，CI/本地严格模式下服务不可达直接失败，不再把整组 Playwright 用例 skip 成假绿。
- `scripts/run_full_regression.py` 默认使用 `core.settings.development_sqlite` 和独立端口 `8010`，避免误打正在开发的 `8000` 服务。

```powershell
# 自动化调试日志 API 端到端回归（含鉴权/增量/导出）
pwsh -File scripts/e2e_debug_log_api.ps1
```

### 代码质量检查

```bash
# 格式化代码
black .
isort .

# Lint 检查
ruff check .

# 类型检查
mypy apps/ --strict
```

### CI 流水线与手动触发

| Workflow | 自动触发 | 说明 |
| --- | --- | --- |
| CI Fast Feedback | push / PR（main、dev/**） | 快速反馈门禁；docs-only 改动经 paths-ignore 跳过 |
| Architecture Layer Guard | push / PR（main、dev/**） | 四层架构边界；docs-only 改动同样跳过 |
| Consistency Check | push / PR（main、dev/**） | 治理/契约一致性，docs 变更也会跑（不加 paths-ignore） |
| Security Scan | push / PR（main、dev/**）+ 每周一 02:00 UTC | 依赖与密钥扫描；定时仅为兜底，随提交扫描不变 |
| Nightly Tests | 每日 02:00 UTC（北京 10:00） | 全量测试与覆盖率。unit、组件、API/迁移、其余套件、静态与浏览器检查、SQLite 契约与 PostgreSQL 各自并行成 job，最终 `nightly` 汇总结果并合并覆盖率执行底线检查 |
| CI Publication Postgres | push / PR 且命中 data_center/account 等路径或 AI 凭据 schema/迁移验收路径 | PostgreSQL 发布链路及凭据退役契约 |
| RC Gate | 推送 v*.*.*-rc* 标签 | 发布候选门禁 |

所有 workflow 均支持 `workflow_dispatch` 手动触发，需要时不必等定时：

```bash
# 命令行（任选其一）
gh workflow run security-scan.yml --ref dev/next-development
gh workflow run nightly-tests.yml --ref dev/next-development

# PostgreSQL 专项。current-data 清单使用作业内的 Redis 对合成法规采集执行共享限流。
# Celery 契约清单使用独立测试库 test_agomtradepro_critical_celery、完整迁移和作业内的 Redis 逻辑库 11。
# PostgreSQL 清理回归和九批当前数据契约分别从本轮完整迁移后的库克隆。模板在初始化运行目录前冻结，禁止连接；每批仍用 --create-db 重建测试库。
gh workflow run nightly-tests.yml --ref dev/next-development -f suite=critical-pg-only

# ci-fast-feedback 可选传 base_ref（完整祖先 SHA）做累计候选验证
gh workflow run ci-fast-feedback.yml --ref dev/next-development -f base_ref=<full-sha>

# 网页：仓库 → Actions → 左侧选 workflow → 右上 "Run workflow" → 选分支
```

Nightly 的公司行动参考收益、账户净值和历史价格用例在 `test_agomtradepro_critical_aud05` 上使用临时受限登录。夹具核对实际库名和回环端口，退出时验证原对象所有者、权限和临时角色的清理结果。现金分红用例分别留存登记日、除息日和最新收盘价。账户净值长流程在各阶段重新采集合成证券资料，仍按每份快照自身的 10 分钟有效期校验。

### 架构治理命令

```bash
# 全量边界校验（不含审计 hard fail）
python scripts/verify_architecture.py --rules-file governance/architecture_rules.json --format text

# 增量 diff 门禁（CI 同款，拦截新增污染）
python scripts/check_architecture_delta.py --rules-file governance/architecture_rules.json --base-ref <base> --head-ref <head> --include-audit --fail-on-audit-violations --format text

# 生成模块账本 / 审计报告
python scripts/verify_architecture.py --rules-file governance/architecture_rules.json --include-audit --write-report reports/architecture/architecture-audit.json --write-ledger reports/architecture/module-ledger.md

# 生成 application provider 脚手架
python scripts/scaffold_application_providers.py --module prompt --provider get_prompt_repository=apps.prompt.infrastructure.repositories:DjangoPromptRepository --provider get_chain_repository=apps.prompt.infrastructure.repositories:DjangoChainRepository
```

### API 改动同步检查

如果本次提交修改了 API 路径、参数、响应字段、状态码或 fallback 语义，合入前额外执行：

```bash
# 重新生成唯一版本化 OpenAPI 产物：docs/testing/api/openapi.yaml
python scripts/generate_openapi.py

# 只读检查生成内容是否漂移（漂移或缺失返回非零）
python scripts/generate_openapi.py --check

# 按需导出临时 JSON，不提交重复产物
python scripts/generate_openapi.py --format json --output tmp/openapi.json

# 验证文档 / MCP / SDK 对齐
pytest -q tests/unit/test_docs_route_alignment.py
pytest sdk/tests/test_mcp/test_tool_execution.py -q

# 如果改了 SDK 契约或 canonical 路径，再执行
pytest sdk/tests/test_sdk/test_extended_module_endpoints.py -q
```

默认使用 `core.settings.openapi` 的 PostgreSQL 元数据，无需业务数据库；本地使用 SQLite
也可复现正式整数字段范围。生成与 `--check` 须保持相同依赖版本。临时导出可通过 `--settings`
显式选择其他 Django 环境；SQLite 范围与格式不同，不应据此覆盖正式 YAML。

统一入口默认开启 `--fail-on-warn`：告警或错误均返回非零，且不覆盖原产物。枚举命名
统一登记在 `SPECTACULAR_SETTINGS["ENUM_NAME_OVERRIDES"]`；自定义 serializer 字段须显式
声明 OpenAPI 类型。回归入口：`pytest -q tests/unit/test_openapi_generation_contract.py tests/unit/test_generate_openapi.py`。

- 必须同步：API 实现、SDK、MCP、OpenAPI、用户提示文案。
- 详细规则见 `docs/development/engineering-guardrails.md` 的“API 改动同步门禁”。

### 自动模拟交易的操作身份

`POST /api/simulated-trading/auto-trading/run/` 必须携带 `Idempotency-Key`
（1–128 字符，不含空白）。同一次操作重试复用原键和原始参数；同键改输入返回 `409`。
首次执行冻结省略的日期和默认账户范围，`account_ids: []` 明确表示空范围。
HTTP `200` 仍按 `outcome` 判断；`stored: null` 表示写入结果不确定，不能换键重做。

SDK 调用 `client.simulated_trading.run_auto_trading(..., idempotency_key=operation_key)`；
MCP `trading.start.simulated_auto_trading` 同样传入该参数，并保留已确认范围。
Celery 正常发布自动生成一次业务键；直接 `.run()` 或绕过任务发布器时必须显式传入
`invocation_key`。完整契约见 [API 参考](../testing/api/API_REFERENCE.md#14-自动模拟交易)。

---

## 核心 API 端点

> **注意**: 接口以运行时 OpenAPI 文档为准（`/api/schema/`、`/api/docs/`）。
>
> **路由格式说明**:
> - 统一格式: `/api/{module}/{endpoint}/` (所有 API 端点)
> - 页面路由: `/{module}/dashboard/` 等需要登录
> - 旧格式 (`/api/{module}/api/` 和 `/{module}/api/`) 仍保持向后兼容
>
> **Schema 生成说明**:
> - `python scripts/generate_openapi.py` 从路由与 serializer 生成 `docs/testing/api/openapi.yaml`，只输出规范化 `/api/*` 端点
> - 枚举组件名已做稳定映射，避免生成带哈希后缀的临时 enum 名

### 机构日历与宽基 ETF 研究

在 TUI 专业模式的“研究与自助 → 投资研究”中选择“机构日历研究”或“宽基 ETF 活动”。
日历用带时区的知识截止点区分暂定和已确认事件。ETF 可用登录会话请求
`GET /api/research/etf-activity/?day=2024-10-08`。研究进程通过 `CAL05_ETF_SNAPSHOT_DIR`
指定已核验的本地历史样本目录，未配置时返回阻断。详见[历史研究读取契约](../testing/api/API_REFERENCE.md#宽基-etf-活动)。

### Regime API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/regime/` | GET | 获取 Regime 列表 (需认证) |
| `/api/regime/{id}/` | GET | 获取指定 Regime 详情 (需认证) |
| `/api/regime/health/` | GET | 健康检查 (需认证) |
| `/api/regime/current/` | GET | 获取当前 Regime (需认证) |
| `/api/regime/calculate/` | POST | 计算 Regime (需认证) |
| `/api/regime/history/` | GET | 获取历史记录 (需认证) |
| `/api/regime/distribution/` | GET | 获取分布统计 (需认证) |
| `/regime/dashboard/` | GET | Regime 仪表盘页面 |

### TUI Workbench API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/tui/catalog/` | GET | 返回已发布模块、screen 与普通用户可见 action 菜单 |
| `/api/tui/screens/<screen_key>/` | GET | 返回单个 PC tools 屏幕布局 spec、默认 action 与可用操作 |
| `/api/tui/actions/<action_key>/run/` | POST | 统一执行 action，返回业务 view model 而不是裸 JSON |
| `/api/tui/registry/` | GET | 兼容旧 registry 入口，内部逐步转向 catalog/screen/action 模型 |
| `/api/tui/modules/<module_key>/snapshot/` | GET | 兼容旧模块快照入口 |

### Policy Workbench API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/policy/workbench/summary/` | GET | 工作台概览 (需认证) |
| `/api/policy/workbench/items/` | GET | 事件列表 (需认证) |
| `/api/policy/workbench/items/{id}/approve/` | POST | 审核通过 (需认证) |
| `/api/policy/workbench/items/{id}/reject/` | POST | 审核拒绝 (需认证) |
| `/api/policy/workbench/items/{id}/rollback/` | POST | 回滚生效 (需认证) |
| `/api/policy/workbench/items/{id}/override/` | POST | 临时豁免 (需认证) |
| `/api/policy/sentiment-gate/state/` | GET | 热点情绪闸门状态 (需认证) |
| `/api/policy/ingestion-config/` | GET/PUT | 摄入配置 (需认证) |
| `/api/policy/sentiment-gate-config/` | GET/PUT | 闸门配置 (需认证) |
| `/policy/workbench/` | GET | 工作台页面 |

### Signal API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/signal/` | GET/POST | 列出/创建信号 (需认证) |
| `/api/signal/active/` | GET | 获取已批准信号；等价于 `/api/signal/?status=approved` (需认证) |
| `/api/signal/{id}/` | GET | 获取信号详情 (需认证) |
| `/api/signal/health/` | GET | 健康检查 (需认证) |
| `/signal/manage/` | GET | 信号管理页面 |

### Account API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/account/profile/` | GET | 获取账户配置 (需认证) |
| `/api/account/health/` | GET | 账户模块健康检查 (需认证) |
| `/api/account/volatility/` | GET | 获取当前活跃组合波动率视图数据 (需认证) |
| `/api/account/sizing-context/` | GET | 获取宏观仓位系数上下文与建议乘数，支持 `portfolio_id` 查询参数 (需认证) |
| `/api/account/macro-sizing-config/` | GET | 获取当前生效的宏观仓位配置 (需认证) |
| `/api/account/macro-sizing-config/` | PATCH / PUT | 创建新的宏观仓位配置版本并切换为 active（需 staff） |

### Sentiment API (舆情分析)

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/sentiment/analyze/` | POST | 分析文本情感 (需认证) |
| `/api/sentiment/batch-analyze/` | POST | 批量分析 (需认证) |
| `/api/sentiment/index/` | GET | 获取情绪指数 (需认证) |
| `/api/sentiment/health/` | GET | 健康检查 (需认证) |
| `/sentiment/dashboard/` | GET | 舆情仪表盘页面 |

### Asset Analysis API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/asset-analysis/screen/{asset_type}/` | POST | 资产池筛选 |
| `/api/asset-analysis/pool-summary/` | GET | 资产池摘要 |
| `/api/asset-analysis/current-weight/` | GET | 当前生效权重 |
| `/api/asset-analysis/score/{asset_code}/` | GET | 资产评分 |

### Simulated Trading API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/account/accounts/` | GET/POST | 获取当前登录用户的统一账户列表 / 创建账户 |
| `/api/account/accounts/{id}/` | GET | 获取当前登录用户名下账户详情 |
| `/api/account/accounts/{id}/positions/` | GET | 获取当前登录用户名下账户持仓列表 |
| `/api/account/accounts/{id}/trades/` | GET | 获取当前登录用户名下账户交易记录 |
| `/api/account/accounts/{id}/performance/` | GET | 获取当前登录用户名下账户绩效 |
| `/api/account/accounts/{id}/inspections/run/` | POST | 运行账户日更巡检并返回只读调仓预览 |
| `/api/simulated-trading/accounts/{id}/inspections/run/` | POST | 日更巡检兼容路由，SDK 现有调用继续使用 |
| `/api/account/accounts/{id}/m1-risk-policy-revisions/` | POST | 当前账户 Owner 发布一个 M1 风险版本 |
| `/api/account/accounts/{id}/m1-risk-policy-revisions/{risk_policy_version}/revoke/` | POST | 当前账户 Owner 追加撤销指定 M1 风险版本 |
| `/api/simulated-trading/manual-trade/` | POST | 手动交易 |
| `/api/simulated-trading/accounts/{id}/portfolio-risk/` | GET | 只读读取当前账户组合风险报告（浏览器会话、账户读取权限） |
| `/api/simulated-trading/accounts/{id}/portfolio-risk/scenarios/` | GET | 读取可选的已审批压力情景（只读） |
| `/api/simulated-trading/accounts/{id}/portfolio-risk/pressure-run/` | POST | 明确确认后运行一次模拟压力核对（Owner、浏览器会话） |
| `/api/simulated-trading/accounts/{id}/holding-disclosures/` | GET | 按精确 `asset_code` 读取有权查看账户的实际持仓财报资料（浏览器会话、只读） |

创建账户的 `initial_capital` 最多 15 位数字（含 2 位小数），与持久化金额字段一致。
`fee_config_id` 尚未接入创建用例，只接受省略或 `null`；非空值返回字段校验错误，
请使用 `commission_rate` 和 `slippage_rate` 明确指定费率。
创建请求必须携带独立的 `Idempotency-Key`（1–192 字符，不含空白）；同一次提交的重试复用原键，
新的创建使用新键。首次创建返回 201，成功重放返回 200，二者均包含 `success`、`account`、
`replayed`。同键不同内容或同用户重复名称返回 409；创建证据配置不可用时返回 503，
不会回退至旧写入路径。请求体不得指定 `user_id`、`actor_id`、权限模式或其他未知字段。
SDK 的 `client.account.create_account(...)` 和 `client.simulated_trading.create_account(...)`
均需显式提供关键字参数 `idempotency_key`，仍返回账户字典。TUI 自动维护本次提交标识，
网络结果不明时使用“重试本次提交”，而不是重新发起创建。MCP 确认后的执行向账户 API
传递原治理请求的幂等键，不另行生成一个键。

M1 风险版本发布和撤销仅允许当前认证的活动模拟账户 Owner 操作，均须提供
`Idempotency-Key`（1–192 字符且不含空白）。相同 Owner、账户、操作、键和请求体在通过当前
Owner 授权后重试会重放原回执；同键改体返回 `409`。发布/撤销请求字段、状态码和版本撤销后
预览行为见[账户 M1 风险版本 API 契约](../testing/api/API_REFERENCE.md)。

`inspections/run/` 请求仍使用 `strategy_id`、`inspection_date`、`auto_create_proposal` 和
`temporary_target_weights`；`auto_create_proposal` 默认 `false`。常规响应的 `reports[0].plan`
是只读调仓预览，不提交订单；只有显式开启既有 proposal 选项才创建调仓提案。缺少、撤销或
无法确认的 M1 风险版本不会被默认值替代，相关 BUY 会保持阻断。

组合风险报告 GET 与已审批压力情景目录 GET 都是只读。只有专用 `/pressure-run/` POST 可运行压力核对；该操作必须由账户 Owner 使用登录会话提交明确确认和稳定的 `Idempotency-Key`；响应固定为 `scope: "simulation_only"`、`must_not_execute: true`，不下单、不改变现金或持仓。当前 MCP 仅使用 API Token；SDK 的 Token 模式也不适用，但已有 `username/password` 会话模式会登录并处理 CSRF，可通过现有通用 `get/post` 调用这些路由，目前没有风险专用 SDK 方法。任何调用仍必须通过服务端会话和 Owner 权限检查。

风险报告中的 `unknown` 表示所需信息无法确认，`expired` 表示来源或规则的有效期不覆盖本次核对时点，`partial` 表示覆盖不完整；它们都不能按零或完整覆盖处理。来源限制或 `must_not_use_for_decision: true` 表示该来源不得用于决策。`allowed` 只描述本次模拟风险检查结果，不代表交易许可。可选的 `sources[].clock_evidence_proof` 说明受策略约束的时钟证明；它不会改写来源原始时钟，供应方未提供的 `available_at` 或 `valid_until` 仍可为 `null`。收盘快照证明中的 `policy_acceptance_deadline` 是单独的策略截止时间；`reported_trading_state: "TRADING"` 只表示报价时点报告状态，`full_session_state: "unknown"` 不能解释成全天或交易所状态。

持仓披露资料接口只读取 Data Center 当前正式发布的最多 20 条财务指标，始终为 `partial` 或 `blocked`，且禁止决策和执行。公告、可用、采集时钟分别保留；缺失证据不会用本次读取时间补齐。来源受阻或空列表不代表没有公告或公司行为。SDK 会话模式可使用通用 `get`，无专用 SDK 方法或 MCP capability；TUI 对应 action 也要求真实登录会话。完整字段及错误契约见 [API 参考 §9.6](../testing/api/API_REFERENCE.md#96-持仓证券财报披露资料核对)。

### Setup Wizard API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/setup/api/password-strength/` | GET | 安装向导密码强度检查（页面当前使用路径） |
| `/api/setup/password-strength/` | GET | 安装向导密码强度检查兼容入口 |

### Realtime Price API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/realtime/prices/` | GET | 查询价格 |
| `/api/realtime/poll/` | POST | 手动触发轮询 |
| `/api/realtime/prices/{code}/` | GET | 查询单个资产价格 |
| `/api/realtime/alerts/` | GET/POST | 查询或创建当前用户的价格告警 |
| `/api/realtime/alerts/{id}/` | GET/PATCH/DELETE | 读取、修改或删除当前用户的告警 |
| `/api/realtime/subscriptions/` | GET/POST | 查询或创建当前用户的持久订阅 |
| `/api/realtime/subscriptions/{code}/` | DELETE | 取消当前用户对资产的订阅 |
| `/api/realtime/health/` | GET | 健康检查 |
| `/ws/realtime/prices/` | WebSocket | Token 认证的价格与单次告警事件流 |

Realtime WebSocket 与事件回放默认关闭。启用和回滚顺序：

1. 安装项目依赖（包含 `channels`、`channels-redis`、`websockets`）并执行 `python manage.py migrate`。
2. 配置可达的 `REDIS_URL`，先以 ASGI 方式启动 `core.asgi:application`，再设置 `REALTIME_WEBSOCKET_ENABLED=true`；Redis 不可达时 readiness 必须失败。
3. 完成已注册 replay target 的 preview 验证后，再设置 `EVENT_REPLAY_ENABLED=true`；commit 仍要求 staff、显式确认和幂等键。
4. 回滚时先关闭 `EVENT_REPLAY_ENABLED`，再关闭 `REALTIME_WEBSOCKET_ENABLED`；REST 价格、告警持久化和轮询不依赖 WebSocket 开关，可继续工作。

### Controlled Event Replay API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/events/replay/preview/` | POST | staff 对已注册 target 做只读预览，返回候选/跳过计数 |
| `/api/events/replay/commit/` | POST | staff 显式确认后执行；要求幂等请求并记录逐项结果 |

- `EVENT_REPLAY_ENABLED=false` 时 preview/commit 均返回 503；应先验证 target 注册、时间范围和预览结果，再启用 commit。
- 相同幂等请求不会重复调用 handler；冲突请求返回 409。结果区分 succeeded、skipped、failed，异常内容经过边界清洗。
- Semantic governance 修正必须先 preview，再 apply/remove；同步后仍由持久 override 生效，并生成不可变 operator audit 记录。

### Equity Technical API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/equity/technical/{code}/` | GET | 返回个股日/周/月 K 线、MA5/20/60、MACD 以及最近金叉死叉信号 |
| `/api/equity/intraday/{code}/` | GET | 返回个股最新交易日的 1 分钟分时价格、均价与成交量 |

- Equity 技术图表接口中的分时 `timestamp` 统一返回带时区的 ISO 8601 时间；备用分时源仅在通过价格一致性校验后才会启用。

### Alpha API (AI 选股)

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/alpha/scores/` | GET | 获取股票评分 |
| `/api/alpha/providers/status/` | GET | Provider 状态 |

可选启用 AI 二次筛选：

```bash
GET /api/alpha/scores/?top_n=10&ai_filter=1
```

`ai_filter=1` 会在 Alpha 排名候选上追加 AI 二筛；默认不启用。AI 调用失败时接口仍返回原始 Alpha Top N，并在 `metadata.ai_filter.status` 标记为 `failed`。

### Data Center API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/data-center/providers/` | GET/POST | 列出或创建统一 Provider 配置 |
| `/api/data-center/providers/{id}/` | GET/PATCH/DELETE | 获取、更新或删除 Provider |
| `/api/data-center/providers/{id}/test/` | POST | 执行 Provider 连通性探针 |
| `/api/data-center/providers/status/` | GET | 获取 Provider 运行状态 |
| `/api/data-center/assets/resolve/` | GET | 解析资产代码到 canonical code |
| `/api/data-center/macro/series/` | GET | 查询宏观时序 |
| `/api/data-center/prices/history/` | GET | 查询历史价格 |
| `/api/data-center/prices/quotes/` | GET | 查询最新行情快照 |
| `/api/data-center/funds/nav/` | GET | 查询基金净值时序 |
| `/api/data-center/financials/` | GET | 查询财务事实表 |
| `/api/data-center/valuations/` | GET | 查询估值事实表 |
| `/api/data-center/sectors/constituents/` | GET | 查询板块成分 |
| `/api/data-center/news/` | GET | 查询新闻事实表 |
| `/api/data-center/capital-flows/` | GET | 查询资金流事实表 |
| `/api/data-center/sync/macro/` | POST | 同步宏观事实到中台 |
| `/api/data-center/sync/prices/` | POST | 同步历史价格到中台 |
| `/api/data-center/sync/quotes/` | POST | 同步最新行情快照到中台 |
| `/api/data-center/sync/funds/nav/` | POST | 同步基金净值到中台 |
| `/api/data-center/sync/financials/` | POST | 同步财务事实到中台 |
| `/api/data-center/sync/valuations/` | POST | 同步估值事实到中台 |
| `/api/data-center/sync/sectors/constituents/` | POST | 同步板块成分到中台 |
| `/api/data-center/sync/news/` | POST | 同步新闻到中台 |
| `/api/data-center/sync/capital-flows/` | POST | 同步资金流到中台 |
| `/api/data-center/financial-availability/governance/apply/` | POST | 已授权 Owner 追加可用性规则或披露策略 |
| `/api/data-center/financial-availability/governance/revoke/` | POST | 已授权 Owner 追加治理记录撤销 |

财务可用性治理路由仅接受真实 Django 登录 Session，并要求服务端 Owner 权限；浏览器 POST
需通过 CSRF。SDK/API key 不会被当作登录会话。响应中的本地 `owner_event` 不是 System Audit，
也不代表来源数值已通过 qualification 或具备 E1 发布/决策资格。

### Fund API

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/fund/` | GET | 返回 fund API 根路径与可发现端点 |
| `/api/fund/screen/` | POST | 基金筛选；支持 `regime/custom_types/custom_styles/min_scale/max_count` |
| `/api/fund/rank/` | GET | 基金排名；支持 `regime/max_count` |
| `/api/fund/style/{fund_code}/` | GET | 基金风格分析；查询参数使用 `report_date` |
| `/api/fund/performance/calculate/` | POST | 计算基金业绩；请求体使用 `fund_code/start_date/end_date` |
| `/api/fund/info/{fund_code}/` | GET | 基金基础信息；返回 `fund` |
| `/api/fund/nav/{fund_code}/` | GET | 基金净值序列；返回 `nav_data` |
| `/api/fund/holding/{fund_code}/` | GET | 基金持仓；查询参数使用 `report_date`，返回 `holdings` |
| `/api/fund/multidim-screen/` | POST | 通用资产分析框架下的基金多维筛选 |

### 路由兼容与快捷入口

- 页面根路径快捷入口：`/account/ -> /account/login/`、`/equity/ -> /equity/screen/`、`/fund/ -> /fund/dashboard/`、`/prompt/ -> /prompt/manage/`
- `GET /api/filter/` 返回可发现的 API 根信息；真正执行滤波仍使用 `POST /api/filter/`
- 宏观数据统一使用 `/api/data-center/macro/series/`，查询参数使用 `indicator_code`
- `/api/pulse/current/` 在无历史快照或最新快照已过期/不可靠时，会尝试按需重算当前 Pulse；若当前 Regime 只能解析为 `Unknown`，则保留已有 Pulse 快照，不用未知 Regime 覆盖接口输出
- Setup Wizard 密码强度检查同时支持 `/setup/api/password-strength/` 与 `/api/setup/password-strength/`
- 基金研究页面依赖本地已准备好的 `fund_info`、`fund_net_value` / `data_center fund nav fact`、`fund_performance`；只存在 `fund_holding` 时，`/api/fund/rank/` 与 `/api/fund/screen/` 仍可能返回空结果
- `prepare_fund_research_data` 会优先以本地最新可用净值日期锚定研究窗口；当允许远端同步时，可补齐 NAV 并回填 performance，避免“今天有页面、但本地日期窗口内无可评分基金”的假空白

### 数据源中台提示

- Tushare 第三方代理地址统一配置在 `ProviderConfigModel.http_url`
- 可以创建多条 `source_type=tushare` 的激活配置，并用唯一 `name` 区分官方 SDK、SDK
  路径中转和统一中继；`priority` 数字越小，首次尝试顺序越靠前
- 默认 `sdk_path` 模式会自动下发到 `pro._DataApi__http_url`，所有 API 都向该单一地址
  POST，并在 JSON 请求体的 `api_name` 字段声明接口名
- 单 URL 中继使用 `extra_config={"tushare_request_mode":"unified_relay"}`；运行时固定向
  `http_url` POST，并发送 `X-API-Key`，不会在 URL 后追加 API 名
- 每条 Tushare 配置独立使用自己的 Token、URL 和请求模式，不会从另一条配置继承连接方式
- 同类线路成功后，registry 会在对应数据能力内优先复用最近成功线路；该线路失败时继续按
  已配置的同类槽位和 Provider 优先级自动尝试后续线路
- 已持久化的 `provider_last_success_at` 会在 registry 重建后恢复“上次好用线路”偏好
- TUI 的“新增 Tushare 连接”可以使用不同唯一名称连续创建多条线路；连接方式和优先级是
  独立字段，不需要编辑 `extra_config`
- MCP 优先使用受治理能力 `config_center.create.data_center_provider`，显式传
  `tushare_request_mode=sdk_path|unified_relay`；该能力会先返回预览并要求确认，再写入连接池
- MCP 更新线路使用 `config_center.update.data_center_provider`，可显式调整
  `tushare_request_mode`、`priority`、`is_active` 或 `clear_service_address`
- API Key 只放 `ProviderConfigModel.api_key`，不得复制到 `extra_config` 或 URL
- 不需要在 `equity / backtest / data_center / fund / sector / factor / hedge` 分别配置
- QMT 行情源统一配置在 `ProviderConfigModel.source_type=qmt`
- `extra_config` 可承载 `client_path`、`data_dir`、`dividend_type` 等本地 XtQuant 参数
- `data_center` registry 会按优先级注册可用 Provider，并在不改变不同数据源优先级槽位的
  前提下对同类 Provider 做最近成功线路粘滞；旧 market-data API 前缀已下线

### Factor API (因子管理)

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/factor/definitions/` | GET | 因子定义列表 (需认证) |
| `/api/factor/configs/` | GET | 因子配置列表 (需认证) |

### Rotation API (板块轮动)

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/rotation/` | GET | API 操作列表 |
| `/api/rotation/assets/` | GET | 资产类别 |
| `/api/rotation/signals/` | GET | 轮动信号 |
| `/api/rotation/signals/latest/` | GET | 每个 active 配置的最新已落库信号；返回 `data_quality`、`is_stale`、`staleness_days`，用于区分正常信号、价格覆盖不足和过期复用 |
| `/api/rotation/account-configs/` | GET | 账户级轮动配置 |

- 轮动价格序列统一要求 oldest -> newest；`data_center` 价格仓储返回 newest-first 时，Application query service 必须反转后再交给轮动 Domain。
- 裸 ETF 代码解析与统一价格服务保持一致：`5xxxxx -> .SH`，`1/2/3/0xxxxx -> .SZ`，`4/8xxxxx -> .BJ`。
- `expected_return` / `expected_volatility` 是轮动 Domain 基于目标权重和历史日收益估算的年化指标；若仍为 `0.0`，调用方必须结合 `data_quality.warnings` 判断是否为价格覆盖不足或指标不可用。
- 投资执行面必须遵守“降级数据不可交易”：`data_quality.status != ok`、`is_fallback=true`、`is_stale=true` 或 `actionable=false` 的结果只能展示/诊断，不能生成买卖/调仓动作。
- 因子综合分的 `percentile_rank` 必须由 Domain 写回到返回实体；不得把未赋值的 `0.0` 当作真实排名返回。
- 策略读取资产池时，正式资产池结果应标记 `data_source=asset_pool`；评分缓存兜底仅允许在显式 `include_degraded=True` 的展示/诊断场景返回，并必须返回 `data_source=score_cache_fallback`、`is_fallback=true`、`actionable=false` 和 `data_quality.status=degraded`。

### Hedge API (对冲策略)

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/hedge/pairs/` | GET | 对冲配对列表 (需认证) |
| `/api/hedge/alerts/` | GET | 对冲告警 (需认证) |

### Dashboard v1 API（兼容接口）

| 端点 | 方法 | 说明 |
|------|------|------|
| `/api/dashboard/` | GET | Dashboard API 根路径（端点清单） |
| `/api/dashboard/v1/summary/` | GET | 仪表盘摘要 |
| `/api/dashboard/v1/regime-quadrant/` | GET | Regime 象限数据 |
| `/api/dashboard/v1/equity-curve/` | GET | 资金曲线数据 |
| `/api/dashboard/v1/signal-status/` | GET | 信号状态数据 |
| `/api/dashboard/v1/*` | GET | dashboard canonical 路径 |

### Operations UI

| 页面 | 说明 |
|------|------|
| `/tui/` | DOS/PCTools 风格经典 UI 平替入口，统一承接用户任务、模块树、DataGrid、详情、状态栏、调试抽屉 |
| `/settings/` | Settings Center（替代高频 Admin 入口） |
| `/admin-console/` | 管理控制台（用户 / Token / 日志 / 文档 / Django Admin 统一入口） |
| `/settings/mcp-tools/` | MCP 工具治理页（设置域下的系统级能力开关与同步入口） |
| `/ai/` | AI Provider 配置页（管理员系统级 Provider、预算与日志治理入口） |
| `/ai/me/` | 我的 AI Provider 页（用户个人 Provider 优先级与兜底额度查看入口） |
| `/ai/quotas/` | 用户系统兜底额度页（管理员批量/单用户额度管理入口） |
| `/prompt/manage/` | Prompt 模板管理页（设置域下的模板 / 链 / 执行测试入口） |
| `/admin/server-logs/` | 服务端日志值守页（管理控制台运维入口） |
| `/admin/docs/manage/` | 文档管理页（管理控制台内容运维入口） |
| `/admin/docs/edit/` | 文档编辑页（管理控制台内容编辑入口） |
| `/policy/rss/sources/` | RSS 源运维页（政策摄入链路配置入口） |
| `/share/manage/` | 账户分享运营页（账户与执行链路中的分享管理入口） |
| `/share/manage/disclaimer/` | 分享页风险提示配置（公开分享链路的系统文案入口） |
| `/policy/events/new/` | 新增政策事件 |
| `/policy/rss/sources/new/` | 新增 RSS 源 |
| `/policy/rss/keywords/new/` | 新增关键词规则 |
| `/data-center/providers/` | 数据中台 Provider 配置页 |
| `/data-center/monitor/` | 数据中台运行状态页 |

---

## Celery 定时任务

| 任务名称 | 调度时间 | 说明 |
|---------|---------|------|
| `daily-sync-and-calculate` | 每天 8:00 | 同步宏观数据并计算 Regime |
| `daily-signal-invalidation` | 每天 2:00 | 检查信号证伪条件 |
| `hourly-stop-loss-check` | 每小时 | 检查止损触发 |
| `daily-volatility-check` | 每天 1:00 | 检查波动率并调整 |
| `sentiment-refresh-current-index` | 工作日 09:15/10:15/11:15、13:15/14:15/15:15、18:15、23:15 | 先刷新全市场新闻，再计算带新鲜度阻断的情绪指数 |
| `simulated-trading-daily` | 工作日 15:30 | 模拟盘自动交易 |
| `simulated-trading-update-prices` | 工作日 16:00 | 更新持仓价格 |
| `simulated-trading-calculate-performance` | 周日 2:00 | 计算绩效 |
| `simulated-trading-cleanup` | 周日 3:00 | 清理不活跃账户 |
| `simulated-trading-summary` | 工作日 17:00 | 发送绩效摘要 |
| `realtime-update-after-close` | 工作日 16:30 | 收盘后批量更新价格 |

### Policy Workbench 定时任务

| 任务名称 | 调度时间 | 说明 |
|---------|---------|------|
| `fetch_rss_sources` | 每 6 小时 | RSS 源抓取 |
| `auto_assign_pending_audits` | 每 15 分钟 | 自动分配审核 |
| `monitor_sla_exceeded` | 每 10 分钟 | SLA 超时监控 |
| `refresh_gate_constraints` | 每 5 分钟 | 刷新闸门约束 |
| `trigger_signal_reevaluation` | 按需 | 政策档位变化时信号重评 |

### Alpha 模块定时任务

| 任务名称 | 调度时间 | 说明 |
|---------|---------|------|
| `evaluate_alerts` | 每分钟 | 评估告警规则 |
| `update_provider_metrics` | 每 5 分钟 | 更新 Provider 指标 |
| `calculate_ic_drift` | 每周 | 计算 IC 漂移 |
| `check_queue_lag` | 每分钟 | 检查队列积压 |
| `generate_daily_report` | 每天 | 生成每日报告 |
| `cleanup_old_metrics` | 每周 | 清理旧数据 |

监控口径：覆盖率分母必须来自缓存随附的 `universe_count` 或账户池 `pool_size`，缺少分母时指标状态为 unavailable，不使用 300 等名称推断值。`check_queue_lag` 统计 worker 的 reserved 任务；Celery inspect 无响应时返回 unavailable 且不把积压写成 0。IC 漂移用当前滚动 IC 对比之前最多 20 个有效历史值。

---

## 模块速查表

### 核心引擎模块 (5个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `macro` | 宏观数据采集 | ✅ 完整 |
| `regime` | Regime 判定 | ✅ 完整 |
| `policy` | 政策事件管理 + 工作台 | ✅ 完整 |
| `signal` | 投资信号管理 | ✅ 完整 |
| `filter` | HP/Kalman 滤波 | ✅ 完整 |

### 资产分析模块 (5个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `asset_analysis` | 通用资产分析框架 | ✅ 完整 |
| `equity` | 个股分析 | ✅ 完整 |
| `fund` | 基金分析 | ✅ 完整 |
| `sector` | 板块分析 | ✅ 完整 |
| `sentiment` | 舆情情感分析 | ✅ 完整 |

### AI 智能模块 (8个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `alpha` | Alpha 选股信号（Qlib 集成） | ✅ 完整 |
| `alpha_trigger` | Alpha 离散触发 | ✅ 完整 |
| `beta_gate` | Beta 闸门 | ✅ 完整 |
| `decision_rhythm` | 决策频率约束 | ✅ 完整 |
| `factor` | 因子管理 | ✅ 完整 |
| `rotation` | 板块轮动 | ✅ 完整 |
| `hedge` | 对冲策略 | ✅ 完整 |
| `ai_capability` | 系统级 AI 能力目录与统一路由 | ✅ 完整 |

### 风控与账户模块 (5个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `account` | 账户与持仓管理 | ✅ 完整 |
| `audit` | 事后审计 | ✅ 完整 |
| `simulated_trading` | 模拟盘自动交易 | ✅ 完整 |
| `realtime` | 实时价格监控 | ✅ 完整 |
| `strategy` | 策略系统 | ✅ 完整 |

### 数据接入模块 (1个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `data_center` | 统一数据中台（Provider、标准化、同步、查询、MCP/SDK 对齐） | ✅ 完整 |

### 战术指标模块 (1个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `pulse` | 战术层脉搏指标聚合与转折预警 | ✅ 完整 |

### 工具模块 (8个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `ai_provider` | AI 服务商管理 | ✅ 完整 |
| `prompt` | AI Prompt 模板 | ✅ 完整 |
| `dashboard` | 仪表盘 | ✅ TUI 入口 / API 兼容 |
| `backtest` | 回测引擎 | ✅ 完整 |
| `events` | 事件系统 | ✅ 完整 |
| `task_monitor` | 定时任务监控 | ✅ 完整 |
| `share` | 分享功能 | ✅ 完整 |
| `setup_wizard` | 系统初始化向导 | ✅ 完整 |

### AI 运行时模块 (2个)

| 模块 | 职责 | 状态 |
|------|------|------|
| `terminal` | 终端 CLI 与 TUI Workbench 所属模块 | ✅ 完整 |
| `agent_runtime` | Terminal AI 后端，支持任务编排和 Facade 模式 | ✅ 完整 |

---

## 配置说明

### 环境变量 (.env)

```bash
# 数据库
DATABASE_URL=sqlite:///db.sqlite3

# Redis
REDIS_URL=redis://localhost:6379/0

# 数据源 API 密钥
TUSHARE_TOKEN=your_token_here
FRED_API_KEY=

# Django
SECRET_KEY=
DEBUG=True
ALLOWED_HOSTS=localhost,127.0.0.1

# 告警
SLACK_WEBHOOK_URL=
ALERT_EMAIL=
```

### 虚拟环境

```bash
# 激活虚拟环境
agomtradepro/Scripts/activate  # Windows
source agomtradepro/bin/activate  # Linux/Mac

# 安装依赖
pip install -r requirements.txt
```

### 生产镜像引导工具

`pyproject.toml` 的 `image-bootstrap` 可选组固定镜像内 pip、setuptools 的安全版本；普通应用和开发依赖不包含该组。两个生产 Dockerfile 从同一 TOML 声明生成构建期输入，离线 wheelhouse 须同时包含生产锁闭包和该组的官方 wheel。默认 Dockerfile 的 `PIP_OFFLINE_ONLY=1` 不允许缺失工具时回退网络。

默认生产镜像安装 QLib 时，主源和备用源都须在同一条安装命令中带上 `-r /tmp/requirements-prod.lock`，防止新增依赖升级已锁定的包。复制 builder 的 Python 安装树前，先卸载运行阶段基础镜像自带的 pip、setuptools 和 packaging，避免同一包残留多份 dist-info。验收时按最终镜像逐项核对唯一版本，并覆盖引导工具、生产锁和 QLib 额外依赖。

---

## 四层架构约束

### Domain 层 (`apps/*/domain/`)
```
✅ 允许：Python 标准库、dataclasses、typing、enum、abc
❌ 禁止：django.*、pandas、numpy、requests、任何外部库
```

### Application 层 (`apps/*/application/`)
```
✅ 允许：Domain 层、Protocol 接口
❌ 禁止：直接导入 ORM Model、直接调用外部 API
```

### Infrastructure 层 (`apps/*/infrastructure/`)
```
✅ 允许：Django ORM、Pandas、外部 API 客户端
```

### Interface 层 (`apps/*/interface/`)
```
✅ 允许：输入验证、输出格式化
❌ 禁止：业务逻辑
```

---

## 数据模型速查

### 核心模型

| 模型 | 表名 | 说明 |
|------|------|------|
| `MacroIndicatorModel` | `macro_macroindicator` | 宏观数据 |
| `RegimeHistoryModel` | `regime_regimehistory` | Regime 历史 |
| `PolicyEventModel` | `policy_policyevent` | 政策事件 |
| `InvestmentSignalModel` | `signal_investmentsignal` | 投资信号 |
| `BacktestResultModel` | `backtest_backtestresult` | 回测结果 |
| `SimulatedAccountModel` | `simulated_trading_simulatedaccount` | 模拟账户 |
| `RealtimePriceModel` | `realtime_realtimeprice` | 实时价格 |

### shared 模型

| 模型 | 表名 | 说明 |
|------|------|------|
| `RiskParameterConfigModel` | `shared_riskparameterconfig` | 风险参数配置 |
| `RegimeEligibilityConfigModel` | `shared_regimeeligibilityconfig` | 准入矩阵配置 |
| `InvestmentRuleModel` | `shared_investmentrule` | 投资规则 |

---

## 常见问题

### Q: 如何添加新的宏观数据指标？

1. 在 `apps/macro/domain/entities.py` 添加指标定义
2. 在 `apps/data_center/infrastructure/macro_sources/fetchers/` 添加 fetcher
3. 在 `apps/data_center/infrastructure/macro_sources/akshare_adapter.py` 注册 fetcher
4. 运行 `python manage.py init_indicators` 初始化配置

### Q: 如何修改 Regime 计算参数？

编辑 `apps/regime/domain/entities.py` 中的 `KalmanFilterParams` 或 `RegimeConfig`

### Q: 如何添加新的 Celery 定时任务？

1. 在 `apps/{module}/application/tasks.py` 定义任务
2. 在 `core/settings/base.py` 的 `CELERY_BEAT_SCHEDULE` 注册任务
3. 重启 Celery Beat

### Q: 如何查看当前系统状态？

- 访问 `/admin/` Django Admin 后台
- 访问 `/api/regime/current/` 获取当前 Regime
- 访问 `/api/realtime/health/` 检查实时数据服务状态

## Single-owner policy publication (local implementation; production acceptance pending)

`POST /api/account/authority/policy/publish/` uses Django Session authentication and CSRF.
Send `Content-Type: application/json` and a non-empty `Idempotency-Key` (maximum 192
characters, no whitespace). The body contains exactly these string fields:

```json
{
  "binding_id": "<existing binding ID>",
  "binding_version": "<existing binding version>",
  "binding_content_hash": "<64-character lowercase SHA-256>"
}
```

The server resolves the account scope from the exact permanent binding and verifies that
its requester matches the current authenticated owner. Active Config Center keys
`account.single_owner_policy.publication_settings` and
`account.single_owner_policy.authorization_source` must contain matching explicit values.
The settings command and declaration import command configure those inputs without publishing
a policy; CLI actor labels do not supply Session authentication.

Success and exact current replay return HTTP 200 with `policy` and `authority_granted: false`.
Missing/invalid selectors or request key return 400; anonymous/CSRF rejection returns 403;
conflicting identities or active scope policies return 409; unavailable or invalid evidence
returns 503. Authentication invalidated during the transaction may return 401 and rolls back
the publication. An expired/revoked same policy identity is not silently renewed.
The resulting policy supplies a source for later owner assignment. EVID-07 now provides the
versioned V5 approval and AuthorityV3/scope implementation in repository code, while real
production publication, approval and acceptance remain EVID-01/02 production work.

## Owner-scoped Evidence reads and operator activation

For `POST /api/research/evidence/operator-specs/`, use a staff session, CSRF and the Research
author permission. For a version matching `v1-[0-9a-f]{64}`, send the eight business fields in
the [governed definition](../plans/evidence-governance-and-decision-hard-gate-remediation-plan-2026-08-12.md)
plus `operator_version`. Omit `contract` and `valid_until`. The server checks the active
`research.evidence.definition_contracts` entry and computes the deadline once. Other versions
still require a future timestamp with timezone. Ordinary submissions return a pending subject.

An Owner who only needs a registration record can explicitly send the JSON boolean
`owner_registration_only: true` for a catalog version with an active
`research.evidence.owner_registrations` entry. This consumes the immutable version.
An `owner-display:` receipt cannot enter review or activation. Omit this field when
an independently approvable submission is required. See the
[deployment procedure](../deployment/VPS_BUNDLE_DEPLOYMENT.md) for withdrawal.

The canonical Research Evidence detail endpoints use Django Session authentication and require
an active staff admin. The server loads its exact Account Authority V3 actor/scope selector from
the active audited runtime configuration, verifies that its user matches the logged-in user, and
holds the Account current-source transaction through the Evidence read. Clients provide only the
artifact identity, expected content hash and PIT `as_of`; they cannot select authority, owner,
tenant, account, actor or a scope hash. Missing, substituted, expired or revoked authority returns
the same non-enumerating 404 as a missing artifact.

`POST /api/research/evidence/operator-spec-activations/` additionally requires CSRF and exactly
these JSON string fields:

```json
{
  "operator_id": "<existing canonical operator ID>",
  "operator_version": "<existing canonical operator version>",
  "approval_id": "<existing Risk Center approval ID>",
  "approval_version": "<existing Risk Center approval version>"
}
```

The Risk Center subject-registration and approval endpoints resolve the trusted Research
definition server-side through the cross-App composition root. Research activation then rereads
that exact approval and definition; caller-supplied definition hashes, approvers, validity clocks
or predecessor hashes are rejected as unknown fields. Success and exact replay return HTTP 201
with the activated definition/approval receipt. Invalid input returns 400, anonymous/CSRF or
non-staff denial returns 403, unavailable/conflicting state returns 409, and integrity failure
returns 503. These routes do not create a canonical business definition or a human approval by
themselves; deployment and genuine candidate-bound EVID-01/02 acceptance remain separate.

## Alpha / Screen Notes

- `/api/dashboard/alpha/stocks/` JSON 同时返回 `data.items` 和 `data.top_candidates`，供首页 HTMX 和 `/equity/screen/` 共用。
- 从首页进入 `/equity/screen/?source=dashboard-alpha` 时，应同时携带 `portfolio_id` 与 `pool_mode`，保证与首页看到的是同一账户池。
- `simulated.daily_portfolio_inspection` 必须显式配置有效的 `account_id` 和 `strategy_id`；历史失效 beat 记录不要重新启用，应直接删除后按新配置重建。

---

## 相关文档

| 文档 | 说明 |
|------|------|
| `governance/governance_baseline.json` | 动态治理数据机器唯一真源 |
| `governance/SYSTEM_BASELINE.md` | 系统基线叙事索引 |
| `SYSTEM_SPECIFICATION.md` | 系统完整说明书 |
| `project_structure.md` | 项目结构详解 |
| `module-dependency-graph.md` | 模块依赖关系图 |
| `AgomTradePro_V3.4.md` | 业务需求文档 |
| `development/tui-workbench.md` | TUI Workbench 经典 UI 平替契约与迁移规则 |
| `development/tui-metadata-promotion-guide.md` | TUI metadata 证据审核、批准与发布指南 |
| `CLAUDE.md` | 项目开发规则 |

### ConfigCenter 配置草稿建档

`python manage.py create_runtime_profile_draft --draft-file <draft.json> --actor <operator> --reason <reason>` 默认只预览；追加 `--execute` 才原子创建 DRAFT profile、typed values 与 revision，不生成 runtime snapshot 或切换 active。相同 key/version/content 幂等，同版本差异拒绝；修改参数创建新版本。输入是通用 profile_key/environment/version/values JSON；金融值来自输入和数据库，不由 CLI 默认。通用类型校验不代表 Risk 完整 schema、来源或执行资格通过；激活前必须完成对应 consumer 验证，并保留其他现行配置。


### DATA-02 单证券 E1 留存原件恢复

`recover_financial_e1_retained` 默认只读预检。输入固定计划及其 SHA-256、操作人、原失败运行 UUID、Main 和 Balance 各自的捕获 UUID 和 RawAudit 内容摘要。预检从加密原件重新解析，以当前权限、来源资格和日历证明核对预测事实，返回 `forecast_sha256`。读取 v1 财务原件时，运行身份、完整版本化审计引用、原始字节和 SHA-256 必须一致。

一次写入使用相同的输入，并传入 `--execute --forecast-sha256 <预检摘要>`。每个原运行最多创建一个恢复运行。恢复运行沿用原件的采集时间，独立记录入库身份和两条审计引用。事务同时提交事实、成功审计和恢复终态。检查外呼数、失败原运行、两条原审计以及恢复运行的写后读回和投递回执。扩大到第二只证券仍须完成 S6。


同一对封存原件取得单次分时审定时，恢复命令同时接收
`--write-review-file`、`--write-review-sha256` 和 `--write-review-material-file`。
原始采集资格按两个响应各自的完成时间核验，当前 Owner 签署的资格按数据库实时时钟复查。
独立材料中的逐项原值、单位和凭据须与预测一致。审核摘要进入恢复运行的配置摘要。
