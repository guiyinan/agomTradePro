# S6 预检、续跑和诊断

本规范对应 `scripts/run_release_rehearsal.py`。检查点机制让同一候选的环境故障或后续阶段失败可恢复，避免重复构建、重复 provider 调用；检查点恢复本身不改变业务验收门槛或部署审批。另行批准的财务发现 v2 语义见下文。`isolated_database_migrations` 是有状态写入阶段：只有报告和检查点证明迁移阶段完整成功、目标 container ID 未变时，后续阶段才可按普通检查点恢复；迁移阶段被启动但结果不明时绝不能 `--resume` 重放。

## 操作方式

离线路由诊断在全新 checkout 中自动建立 pytest 临时目录的父目录。每次运行使用独立的 UUID 子目录，失败原件保留。正式 Publication PostgreSQL 证据包含同库生产装配用例，覆盖权限预检、完整图捕获、短事务围栏以及三个数据集的指针、审计与 outbox 提交。

需要排查 prepare 的目标日或 provider 路由时，先在开发 checkout 运行
`python -m scripts.run_s6_prepare_preflight`。需真实响应时，在目标 PostgreSQL 只读环境加
`--live --target-date <YYYY-MM-DD> --sample-size 10 --timeout 120`；精确单测失败时不会发起 provider
探测，估值抽样失败时不会再请求行情。用法、调用预算与抽样边界见
[快速参考](quick-reference.md#发布预检与-s6-策略快照)。该步骤不创建 attempt、数据库或 receipt，
不会进入 release bundle 的 required reports；不能替代正式全市场门禁或复用失败 attempt。
诊断通过后，冻结候选仍须同 SHA 的完整 CI、official artifact、新 checkout、新数据库及从 prepare
开始的完整 fresh S6。已封存的历史全量回填属于独立验收，不随本诊断重跑。

目标日价格准备分别读取 TuShare 日线和复权因子，按冻结证券筛选并绑定审计。前置验证、prepare 和容量阶段使用同一目标日批量停牌核验。每批真实缺口合并查询一次 `suspend_d`，逐只核对证券、日期和全天状态。缺行、重复、复牌和盘中停牌均保留缺口。报价缺口核验仅取目标日，正式 prepare 遇上游拒绝时在失败审计记录可用的整数业务码。各阶段按实际物理派发计费，含已失败 attempt 的派发。
若目标日日线或复权因子读取失败，隔离库 RawAudit 的 `provider_fetch_kind` 标识失败接口，图谱日志记录该接口、交易日和公开错误码。供应商错误正文不进入日志。

正式行情探测按完整登记范围确定原始样本，使用一次目标日全市场日线响应。仅当样本缺行时，
在原预算内对全体缺口追加一次 `suspend_d` 批量核验。每只必须有唯一的目标日 S 记录且无盘中时段。
在可用范围内重用交易所分组与哈希排序，保留所有未停牌原样本和每个交易所，补足 50 只真实行情。
登记范围不足 50 只时要求原数量，不允许减小样本。样本外停牌不单独触发补样。
`quote_sample_adjustment` 保留原名单、全量停牌名单、补入证券和停牌回执序号。
打包器从 `probe-capture.json` 的 `release.provider-response-artifact-ref.v1` 引用读取 `path` 和 `body_sha256`。
停牌原件随行情回放进入正式包，保持独立，不计入 50 只行情。验收时须在打包后的目录重放并核对原始字节。
原始停牌响应以 `tushare_suspend_d.v1` 独立存放，重放时核对完整日线与停牌原文；
最终校验还须与容量回执的逐只全天停牌原因完全一致。缺少原文、状态不明、来源冲突或样本不足均阻断。
该流程不缩减注册范围、估值分母或行情覆盖率要求，不影响既有无补样报告。

每次全新 S6 先由仓库内规划器分配独立 attempt。省略 `--attempt-id` 时生成 UUID4；输出的 root、evidence、
PostgreSQL/Redis/network/volume/database 和 provider export 临时路径必须作为本次 prepare 与 launcher 的唯一输入，
不得从上一轮脚本做字符串替换：

```text
python scripts/plan_release_rehearsal_attempt.py \
  --candidate-sha <40位候选SHA> \
  --attempts-dir /opt/agomtradepro/rehearsals \
  --workspace <exact-clean-checkout> \
  --container-gid <candidate-GID> \
  --reserve
```

`--reserve` 原子创建 attempt root 和只读 `attempt-plan.json`，随后立即从 exact Git blobs 创建计划内的
`candidate-source` 与只读 receipt；缺少 workspace/GID 时拒绝 reserve。已存在目录、symlink、脏工作区或碰撞均失败关闭，
不删除旧证据。
同一 attempt 续跑必须显式传入原 `--attempt-id --resume`，并要求计划逐字节一致。相同 SHA 的新尝试使用新 attempt ID，
因此资源和 `/tmp` export 路径互不覆盖。

## 候选 exporter 源码准备

每个 fresh prepare 由上述 planner 强制调用 tracked CLI，从 exact candidate commit 的 Git blobs 建立独立源码快照；工作区必须位于该 SHA 且 clean。
快照不含 `.git`、ignored 或 untracked 内容，拒绝 symlink、gitlink 和特殊项。只对新快照调用
`seal_container_input_tree`，按 candidate GID 密封为 POSIX `0550/0440`；绝不递归修改原 clone 的权限。示例：

receipt 不包含源码或秘密，记录 candidate SHA、快照 tree SHA-256、receipt 内容 SHA-256、GID 和密封模式。每次 Docker exporter 启动前，必须使用同一 CLI 的
`--run-export`（或先用 `--verify-only` 做额外只读检查）；`--run-export` 会再次校验 receipt SHA、tree digest、candidate、GID 和 descriptor mode，
并验证只读挂载恰好指向 `/candidate-src`。每条 exporter argv 必须且只能在 Docker image 之前包含与镜像身份一致的非 root
`--user <container-uid>:<candidate-GID>`，同时传入正数 `--container-uid` 和不可变的
`--execution-image sha256:<64 hex>`。该镜像只提供 prepare 阶段的依赖运行时，当前取自已部署生产 Web 容器的精确 image ID；
候选代码身份由只读 source snapshot 与 receipt 绑定，不能把 execution image 记作候选镜像。候选镜像随后由 S6 build 阶段生成，
继续接受独立的 revision/image/receipt 校验。export manifest 必须分别记录 execution image ID、candidate SHA、source tree digest
和每个输出摘要。生产 Dockerfile 当前将 `appuser` 固定为 UID 1000。
候选新增依赖而旧 execution image 尚未安装时，不得临时替换该镜像或向生产容器安装包。
与导出无关的 PDF 解析器只在 Infrastructure 的实际解析入口加载；缺少必需的 `pypdf`
必须抛出 `OfficialDisclosureCaptureError`，不能用空文本、UNKNOWN 或未核验来源事实代替。
这只保证只读准备的启动边界，候选构建镜像仍须安装声明依赖并独立通过后续阶段。
针对 [GHSA-vxwm-8m4v-3m2w](https://github.com/advisories/GHSA-vxwm-8m4v-3m2w)，构建前核对
`pyproject.toml`、生成的运行依赖清单与 Linux 生产锁，依赖扫描须通过。更新解析器后，用候选环境实际读取
中文 PDF，核对深交所公告首页证券代码、上交所基金年报持有人份额和仅有日期时的次日可用规则。
旧镜像和在用取证环境的版本单独核实，不能从开发分支的依赖锁推断已更新。
修改源码后使用新候选 CI 与 fresh attempt；失败 attempt、原候选证据及其预算绑定保留。
导出 stdout/stderr 进入 attempt 私有日志文件，命令只向 wrapper 返回稳定错误码：
`S6_CANDIDATE_EXPORT_PRODUCTION_FAILED`、`S6_CANDIDATE_EXPORT_UNIVERSE_FAILED` 或
`S6_CANDIDATE_EXPORT_CONTRACT_FAILED`。Shell wrapper 应直接消费 CLI 错误码；兼容 wrapper 必须 source
`scripts/shared/s6_candidate_export_failure.sh`，禁止自行拼接 `$mode_FAILED`。

## Fresh prepare wrapper v3

planner `--reserve` 已生成只读 `attempt-plan.json`、候选源码快照和 receipt 后，执行：

```bash
bash scripts/prepare_release_rehearsal_attempt.sh --plan-file <reserved-attempt>/attempt-plan.json
```

wrapper 只接受 planner v3 的规范字节和 plan 内资源/path，不会自行 reserve，也不会删除或回滚 reservation。
当前 checkout 必须是 plan 绑定的 exact clean candidate；`<reserved-attempt>/inputs-private` 预先只放置权限为
`0700` 的目录及 `0600` 的 `runner.env`、`vps-password.txt`。失败会保留 attempt、日志和安全状态，供诊断；需要重试时应 reserve 新 attempt。

生产 Web 容器的 immutable `sha256:<64 hex>` image ID 只作为 exporter 依赖运行时记录；每个 mode 都由快照 helper
通过 `--run-export` 在挂载前复核 source receipt/tree，并传入唯一的非 root `--user UID:GID`。wrapper 先用 Web 容器内的
只读事务查询当前数据库名，再与生产 PostgreSQL 的 `current_database()` 交叉核对；它只对该生产库执行 `pg_dump`，并恢复到
plan 绑定的独立 PostgreSQL 容器和 volume。候选 exporter 在三个 mode 启动前才加入独立 `--internal` prepare network；该网络只连接
隔离 PostgreSQL 的 attempt 派生只读别名，不连接生产网络或 Redis。隔离快照上引导的 `agomtradepro_s6_exporter` 角色没有写权限，
每个 exporter 事务还强制 `default_transaction_read_only=on` 与 `transaction_read_only=on`。

核对生产数据库身份时，Web 内的短进程只通过 Django 默认连接读取 PostgreSQL。它不执行
`django.setup()`，避免再次加载应用注册表，与在服进程争用同一容器的内存。探测先设置只读事务，
再回读 `transaction_read_only`，确认开启才查询 `current_database()`。数据库名仍须通过格式校验，
并与 PostgreSQL 容器内独立查询的结果一致。禁止直接取环境变量中的库名代替回读。

遇到 `S6_PRODUCTION_DATABASE_UNAVAILABLE`，先在本次 prepare 日志查
`S6_DATABASE_PROBE_FAILED` 的 `component` 和 `exit_code`。Web 端失败时，先检查该容器的启动时间、
重启次数、内存事件和同一时刻的主机内核记录。仅凭退出码无法断定内存不足。PostgreSQL 端失败时，
检查该服务的健康和连接状态。保留失败回执，确认在服健康、原进程已退出及实际请求消耗后，
按上文 fresh prepare 规则处理。不得删除失败标记、覆盖原尝试或输出连接串和数据库客户端原始错误。

生产 Web 的 `Config.Env` 只在内存中解析。`provider.env` 只保留后续 S6 provider 阶段的明确白名单：Tushare token/URL/request mode、
部署区域、显式 HTTP(S) proxy 和 `DJANGO_SETTINGS_MODULE`；生产 `SECRET_KEY`、数据库 DSN、Redis 配置及未知 token/API key 不进入该文件。
`prepare-export.env` 包含新生成的 rehearsal Django/encryption key、隔离只读数据库连接字段，以及 Web 已配置的
`DATA_CENTER_DEPLOYMENT_REGION` 和 `AGOMTRADEPRO_DEPLOYMENT_REGION`。导出器和 runner 由此按相同优先级解析财务供应商的部署区域。
三次 exporter 使用 `prepare-export.env`，provider token、生产加密密钥和 Redis 环境仍由各自的运行阶段读取。后续 `isolated-postgres.env` / `isolated-migrator.env` 才组合
隔离 DB/Redis 身份、provider 白名单和需要读取快照加密数据的 production encryption key。三个 exporter 成功后 wrapper 断开隔离 PG
并删除 prepare network；失败会保留 attempt、容器、volume、网络与诊断供调查，不回滚 planner reservation。

`production`、`universe`、`contract` 三个 mode 重新生成/交叉验证 settings、identities、unit contract、动态 universe 摘要及 runner
参数契约。安全 `prepare-status.json` 与 `prepare-receipt.json` 记录 execution image ID、候选 source/output 摘要、prepare network/PG alias
及稳定阶段状态，不写入环境变量或密钥值。

正常 prepare 从生产只读快照取得 current market graph，不额外消耗 provider 请求。仅当隔离快照的 current graph 已过时、导致
鲜活 provider probe 以 `REHEARSAL_RESPONSE_FUTURE_DATE` 阻断时，才可在规划阶段显式添加
`--advance-isolated-market-graph --graph-target-date YYYY-MM-DD --graph-max-assets N`，
将核定的交易日和授权证券数量上限写入只读 v4 attempt plan。默认关闭图谱刷新时沿用 v3 格式。

启用隔离刷新时，先校验还原库，再于同步资产主数据、按目标日核实上市证据后复核本次实际请求的全部证券。
两次检查都使用同一 plan 的交易日和数量上限，并排查晚于目标日的行情快照、未复权日线、估值日期及估值观测时间。
只有证据核实的未来上市证券可从请求范围剔除。上市日期未知、冲突或后续因停牌等原因没有发布成员的证券仍计入请求数。
即使总数不变也要复查替换进来的证券。范围为空或超限时返回 `S6_GRAPH_REFRESH_SCOPE_OUT_OF_BOUNDS`，
存在后续事实时返回对应的 `S6_GRAPH_REFRESH_LATER_*`，范围证据无法读取时返回 `S6_GRAPH_REFRESH_SCOPE_UNAVAILABLE`。
复核失败会在请求行情或估值、写入市场事实和激活发布前停止。隔离库中已同步的主数据可能与还原时不同。
保留失败记录，核对主数据变更和授权范围。需要改变上限时重新规划独立 attempt，禁止修改原计划或缩减实际请求范围。

启用后，wrapper 在 role bootstrap 后、只读 exporters 前，以当前 production execution image、candidate source 只读 mount、
非 root UID/GID 和精确 isolated runtime env，执行候选仓库固定 CLI。它只连接该 attempt 恢复出的 PostgreSQL/Redis 和 S6 network，
通过标准 Task Monitor 任务及规范 `success` outcome 刷新完整 current graph；它会真实访问 provider，因此会产生额外 provider 用量。
生产数据库、目标日期阈值、15:00 收盘校验、响应时效和 provider-probe 预算均不变；plan、数据库、容器、network、image、
Task Monitor attempt、run、activation、三个 current pointers/publications、member/fact hashes、source-time min/max 与 target date
共同进入只读 refresh receipt。receipt 由 `universe` 与 `contract` exporter 在只读事务中针对 live isolated graph 重读校验，
并进入 prepare receipt v3；任一步失败均不会产生成功 prepare receipt。不要对缺 schema 的快照自动迁移或恢复生产状态。

该可选 refresh receipt 是 prepare 内部证据，不是 release bundle required report；它不会改变
`governance/release_rehearsal_policy.json::required_reports`。无 opt-in 的 prepare 不调用 refresh task，也不生成该 receipt。

该流程的信任边界是已经通过 exact-SHA 代码评审和 CI 的候选：source snapshot 内同时包含 exporter 与 snapshot verifier，因此它不能作为
执行任意不受信代码的独立沙箱。若将来允许未评审候选进入 S6，必须把 verifier 固定到候选之外的 operator-owned 工具链。当前单元测试也不能
替代 Linux Docker 的真实 UID/GID、internal network、PostgreSQL privilege 和失败资源保留验证；这些能力仍须由下一次 fresh S6 实证。
六类环境契约覆盖的是已知假设，不证明未知环境类别已经穷尽。

该门禁仅适用于新的 fresh attempt；不得为历史 attempt 追加成功 receipt，或据此改变其状态。

首次运行必须从候选 checkout 内直接执行 `scripts/run_release_rehearsal.py`。复制到仓库外的 launcher 会以
`S6_LAUNCHER_PROVENANCE_INVALID` 失败关闭。对于允许检查点恢复的失败，先修复具体环境问题，再使用**完全相同的参数和输出目录**，追加 `--resume`。
所有经 SSH/pipe 传输后执行或解析的脚本与配置必须分别用 `--transport-input` 登记；该清单及每个文件摘要属于
checkpoint binding，同一 attempt 内缺项或字节漂移会失败关闭。

```text
PYTHONPATH="$(git rev-parse --show-toplevel)" python scripts/run_release_rehearsal.py <原有完整参数> --resume
```

无需人工选择起始阶段。执行器自动验证检查点，复用已完成的前缀，从第一个未完成阶段继续。最终 validator 始终运行；成功后由 launcher 生成原有非授权 handoff receipt，部署入口继续进行原有独立校验。

候选 migrations 在 `isolated_database_migrations` 阶段内由候选镜像执行，且只连接精确绑定的 disposable 数据库、只使用 migrator URL。阶段通过后，launcher 立即执行 runtime URL 下的只读 migration preflight；迁移阶段报告、镜像身份与 container ID 均进入检查点和 release manifest。旧 attempt 因 `REHEARSAL_WRITE_MIGRATIONS_PENDING` 阻断时，不能手工迁移后续跑来补齐新 required report，应保留原记录并为新 schema 建立 fresh attempt。

若 migration command 尚未启动且检查点完整，按既定前缀恢复规则处理；若 command 已启动后超时、进程中断、容器消失、报告缺失/无效或提交状态无法确认，视为 unknown commit，停止该 attempt，不自动重跑迁移。应从新的 disposable database 和 fresh attempt 重新开始。迁移报告若已成功封存，且后续 provider/validator stage 失败，只能在检查点验证 migration report 与相同 database/container identity 均未变化后恢复；恢复会跳过已完成的迁移阶段。

若仅 validator 失败，续跑不重复 producer 阶段。缺失的本机镜像从已经校验的归档重新加载，不重新构建。

若终验报 `REHEARSAL_GITHUB_TOKEN_UNAVAILABLE`，须检查验证器子进程能否独立取得 GitHub 凭据。launcher 默认移除继承的 `GH_TOKEN` 和 `GITHUB_TOKEN`，前序 CI 取证通过也可能在终验时缺少认证。首次启动前可在同一执行用户及配置目录下运行 `env -u GH_TOKEN -u GITHUB_TOKEN gh auth token >/dev/null`，只检查退出码。临时认证配置应放在工作树和证据目录之外，限制访问权限并在复核后清理。恢复认证后按原参数追加 `--resume`，保留检查点及原始报告。

## 复用条件

- 检查点只适用于本工具生成的**同一候选 SHA、同一工作树位置、同一输出目录**。输出目录的绝对路径进入检查点绑定，复制或移动目录后拒绝续跑。工作树必须保持干净。
- 目标日期、全集、provider 身份、单位合同、provider/隔离库 env 内容摘要、数据库/网络、CI run、配额和业务预算必须一致。env 内容只记录摘要，不存储凭据。
- 构建超时与 SSH 密码文件可改变；它们不改变已有业务证据。外层阶段等待与 provider probe 业务预算分别由 `--stage-timeout-seconds` 和 `--provider-probe-timeout-seconds` 控制，两者都会绑定到检查点，不能在续跑中改变。默认外层等待为 3600 秒，provider probe 仍为 1800 秒；任务 deadline、锁等待、请求数及 provider 窗口继续使用各自独立预算。
- 每个成功阶段记录原始完成时间和完整产物树摘要，含原始响应文件。缺失、篡改、符号链接、未来时间或超过 `max-age-hours` 的检查点均拒绝复用。复用不会刷新证据时间。
- 最终报告的身份、内容、CI 和 freshness 继续接受原有完整 validator 校验。检查点本身不是部署凭证。
- 没有检查点的旧版运行不能自动导入；不同 SHA 不能续跑，不能手工补写检查点/receipt 或拼接旧 bundle。

## 阶段与环境

1. 构建前验证执行端 Docker daemon、指定网络、隔离 PostgreSQL/Redis 容器及同一运行遗留的活动容器。
   `--isolated-database-container` 和 `--isolated-redis-container` 必须正在运行并加入指定网络；各自网络
   aliases/DNSNames 必须包含 `--isolated-database-host` 和 `--isolated-redis-host`。隔离 env 必须显式声明并一致绑定
   `POSTGRES_HOST`、`POSTGRES_DB`、`DATABASE_URL`、`MIGRATOR_DATABASE_URL`、`REDIS_HOST`、`REDIS_URL` 和
   `AGOM_RELEASE_REHEARSAL_DATABASE=1`；缺失、重复、旧 namespace 或 URL/独立字段不一致均在远端构建前失败关闭，
   且诊断只返回稳定码，不写出 DSN 或凭据。写入前再次核对数据库容器 ID。检测到活动容器或数据库容器被替换时停止，
   不自动杀掉身份未确认的旧工作。
2. 构建报告和镜像归档独立落检查点；镜像装载失败也不需要重新构建。远端和下载到本机的 build report 文件名均包含
   release tag 与随机 attempt ID；远端返回路径必须与本次调用预分配路径完全一致，清理也只删除该路径，避免同 tag 重试或
   并行构建互相覆盖。
3. 使用候选镜像验证隔离 PostgreSQL 实际连接身份及迁移图，在 provider 请求之前阻断未迁移数据库。数据库查询运行在 PostgreSQL `REPEATABLE READ, READ ONLY` 事务中；任何写入尝试由数据库以 SQLSTATE `25006` 拒绝并映射为 `REHEARSAL_WRITE_PREFLIGHT_READ_ONLY_VIOLATION`。此检查不执行 migrate、不初始化 catalog、不写入业务数据。第一次运行需要先取得候选镜像才能做该精确检查。
4. 真实 provider probe 仍是权威链路验证，沿用真实 payload 和预算；不新增简化 smoke 请求冒充真实请求，也不为预检重复消耗一轮 provider 配额。

`financial_scope_capacity` 的每个逻辑请求最多使用两次物理发送，计入 owner 授权绑定的全局 ceiling。持久化的单一 direct/fixed
路由可在 DNS、连接、响应读取/截断、JSON 解码或 provider HTTP 200 错误 envelope 等瞬时失败后重试同一路由；双候选路由仍按
候选顺序尝试。超出行数上限、身份/范围错误、权限拒绝和第二次失败继续 fail-closed。加密原文与 RawAudit 使用同一 capture ID
做最多两次幂等留存，并对已提交引用做最多两次读回核验；重试不得增加 artifact/RawAudit 基数，也不得写入 financial fact 或
publication。完整覆盖、双份原文、双份审计、请求 ceiling 和最终 validator 门槛保持不变。

目标地址预检中的 `EGRESS_DNS_TIMEOUT`、`EGRESS_DNS_CONCURRENCY_LIMIT` 与 `EGRESS_DNS_ERROR` 也必须把
`retryable` 传回原调用方，在相同的两次 ceiling 内重新解析、校验并固定公开地址。非法 URL、私网地址、未允许的目标和配置错误
继续立即阻断；不能因 DNS 重试跳过 SSRF、TLS 身份、地址固定或共享出网预算。

2026-10-16 失败现场复核：attempt `9a06ad1e68e340138b749b2d7025dd84` 完成前 11/14 阶段后，scope capture
为 `5576/5497/79`，物理尝试 11138，原文/RawAudit 各 11020，fact/publication 写入为零。逐请求顺序与 5510 个已留存
fact capture UUID 交叉核对后，51 个两次 provider 校验失败的资产中，42 个响应含历史 `NOTICE_DATE=null`，9 个券商响应含
`1900-01-01 00:05:43` 占位日期；另有 14 次 fact DNS 预检失败及 1 次 source-time DNS 失败未进入第二次尝试。全部已留存
原文的只读复核可重建 5510 个资产的 capture pair，其中 13 个在 asset-item 校验处阻断：最新公告日为 2026-10-16，按既有
date-only 契约要到北京时间 2026-10-17 00:00 才可用。不能把这 13 个阻断继续解释为留存后即时读回抖动。

这些数据缺陷不是重试可解决的错误。该失败 attempt 按当时 v1 合同封存，不得追加新合同成功证据。
2026-10-16 用户明确批准按局部失败、局部禁用、整体继续运行整改；新候选采用下述 v2 合同，不能复用历史失败原文作为新验收证据。

## 财务发现 v2 与能力隔离

本次整改范围、完成标准与回滚边界见[阶段计划](../plans/financial-scope-resilience-2026-10-16.md)。

`governance/financial_scope_discovery_contract.json` 定义 `2026-10-16.v2`：仍获取两份完整分页原文并验证 count、范围和审计；
缺失、格式异常或早于财报期末的公告日期行保留在原文中，使用原始行摘要显式隔离，不补造日期。两份规范化行集合连同隔离行
必须一致，否则仍阻断。有效候选只取在两份响应较早完成时间之前已达到既定次日零点可用时刻的最新公告。尚不可用的公告不参与
选择，仍保留原文和计数；找不到合格公告的资产发布 `FINANCIAL_SCOPE_DISCOVERY_NO_AVAILABLE_ANNOUNCEMENT`。

报告期末和公告日只接受完整的 `YYYY-MM-DD` 或 `YYYY-MM-DD 00:00:00`。带时区、重复时间或多余字符的值不截取日期。
数值型异常日期按原有 JSON 数值精度计算隔离行摘要，不能与同形字符串混同。无法生成行摘要时整份响应阻断。
两次范围发现读取使用同一 Main 查询，不能替代 Balance 或发行人公告核对。来源间日期冲突须保留各自原值，
不得用更新时间补作公告日。解析器及契约摘要变更后，新采集须使用匹配的授权，历史回执只按原候选核验。

隔离 S6 由两个工作线程按股票领取任务。每股先取财务页，再独立取公告时间页，分别保留响应完成时间、加密原件与 RawAudit。
两路共用一个物理发送预算，首次与重试都须先预留，相邻两次准入至少间隔一秒。这是一项本地节流设置，供应商的持续配额未知。
财务原件采集第一次解析域名最多等待 1 秒。已准入第二次尝试时，若配置的连接超时超过 1 秒，解析可等待至该超时，上限 5 秒。
每次都重新解析并校验目标地址，两次均超时的证券继续记录为真实缺口。单次请求额度只执行第一次尝试。
证据冲突或其他硬错误会关闭发送入口，等待已准入的工作结束并计入原件、审计和请求总数。最终结果按冻结清单的股票顺序汇总。

冻结资产全集不缩小，每个资产均发布 `asset_results`，区分 `eligible` 与 `blocked`，记录稳定原因、隔离行/尚不可用行数量。
这里的 eligible 只证明公告范围可用于后续审核，原始捕获本身始终 `must_not_use_for_decision=true`，不证明财务值新鲜或取得生产写权限。
网络耗尽及无可用公告形成 `partial`；身份、权限、未知异常、重复、双份漂移、原文或审计错误仍阻断整次验收，且停止继续请求。
未配置并验证备用数据源时局部禁用，不用未经核对的来源填洞。原有出网路由候选、重试次数和 owner ceiling 不扩张。

部分结果只生成 `evidence_mode=isolated_partial_financial_capture` 的报告，不能通过 full-scope receipt 验证/导入。
报告必须覆盖全部冻结资产、全部已留存原文及其独立审计，并绑定 exact SHA/image、provider、授权和隔离环境；删资产、删原文或
隐藏错误均失败关闭。S6 runner 可以完成 bundle/validator，最终状态为 `partial_evidence`；不能报告 14 阶段全部业务通过。
builder、validator、handoff 和部署入口共同核验 `capabilities={market_refresh:true,financial_refresh:false}`。
这只允许在全部行情/写入/CI/策略/环境门禁均通过后使用已有行情恢复路径，财务功能保持禁用；不是部署授权，也不是生产刷新凭证。
完整财务结果仍须 full-scope receipt、两个独立认证 owner/reviewer 事件和有效 ceiling 才能进入生产 financial refresh。
两个周期入口继续 disabled；新候选 CI、official artifact 与 fresh S6 完成前不得部署。

证据包资源预算见 release policy 的 `evidence_bundle`，由 builder 与独立 validator 同时执行：单文件仍限 64 MiB，
完整包限 256 MiB。只读盘点封存失败样本的 11020 份原文为 110738068 bytes（约 106 MiB），超过旧的 64 MiB 整包上限；
新预算容纳原文及完整报告，不改变任何覆盖、身份或审计门槛，也不把该样本作为新验收证据。超出新资源预算仍明确阻断。
范围源报告使用紧凑规范 JSON，独立 validator 与生产 import 对该全集报告沿用 64 MiB 单文件限制；其他 JSON 元数据仍限 16 MiB。
生产财务导入器按本机 release policy 分别限制单文件和财务证据累计大小，逐份校验密文。导入要求 manifest 包含全部 10 项报告引用（含 `financial_scope_authorization`）。财务范围回执为 `partial` 时，导入在写入台账前以 `FINANCIAL_SCOPE_IMPORT_CAPABILITY_DISABLED` 结束。

已成功且产物完整的 provider 阶段不会在续跑时重复调用。未成功的 provider 阶段没有可复用的成功证据，显式 `--resume` 会在保留失败产物后重新执行该阶段并再次消耗受控配额；必须先确认原失败根因已修复且剩余配额可用。执行器不会自动循环续跑。

相同输出目录使用 OS 文件锁，进程退出会释放；不要删除锁文件来绕过活动运行。未完成目录会移入 `failed-attempts` 的唯一子目录后重试，历史失败产物不覆盖。已完成运行拒绝再次续跑。

## 四类发布对账中的停牌与缺数

先运行 `python scripts/build_data02_numeric_tolerance_policies.py` 校验矩阵、[D1 审批回执](../reviews/owner-scope-freeze-2026-10-18/approval-log.md)和策略。仅在完成字段核验后的开发变更中使用 `--write` 生成 `governance/data02_numeric_tolerance_policies.json`。运行时不能传入替代策略。矩阵的规范化摘要是政策版本，各数据集内容哈希单列。审批回执与登记文件按 LF 核验，原始行情响应仍按原始字节核验。

以下范围只对同一来源的离线 v2 对账生效。绝对误差和相对误差均为零。以 `governance/data02_numeric_field_matrix.json` 中的路由、原字段、量纲、倍率和列精度为准。将有原件和审计绑定的源十进制文本用 `NumericFieldMapping.normalize` 精确转换成 `canonical_value`，回读已发布成员对应的存储值作为 `observed_value`。记录器检查两侧值、成员、版本、来源和精度，不代替原件重开或对账快照独立取证。

| 数据集 | 首批口径 | 缺口处理 |
| --- | --- | --- |
| 行情、日线 | Tushare daily 收盘快照七项、未复权日线六项。原文手转股，千元转元 | 证券、同一交易日、收盘观测、频率或复权不符即停。不能以 latest 替代观测时刻 |
| 估值 | Tushare daily_basic 六项。市值万元转元，股息率按 dv_ttm 百分数原值 | 不得以另一股息率列、静态市盈率或零替代缺值。两侧同时缺值仍阻断 |
| 财务 | AKShare Main 七项、Balance 三项，按同一证券、报告期和指标逐行核实原生十进制文本 | 逐行验证仍有效的数值授权和精确披露原件。日期或采集时刻无效。历史单批映射不可外推到新批次 |

检查报告中的候选、镜像、原发布矩阵、四项策略标识、比较分母、差异数及每项缺值。范围、原文字段和精度变更必须重新核验，不得删字段、缩池、改分母或临时调大阈值。政策的 active 仅启用离线比较。通过也保持 `production_ready=false`，不得混用各次演练、在服或其他候选的证明。

对账快照使用 v2 时，在有缺口的行情、日线或估值发布中原样提供 `publication.scope_blocks`。用外部留存且已核验的准备回执摘要绑定这次演练。无缺口时省略该字段与三个回执参数。命令只读输入。

```bash
python scripts/record_data02_publication_tolerance_evidence.py \
  --input "$D1_SNAPSHOT" \
  --market-graph-receipt "$GRAPH_RECEIPT" \
  --prepare-receipt "$PREPARE_RECEIPT" \
  --expected-prepare-receipt-sha256 "$TRUSTED_PREPARE_SHA256"
```

逐项核对同一候选、交易日、任务、三类指针、成员和事实摘要。成员与受限证券必须互斥且合并后恰为冻结全集。保留覆盖率原分母、真实成员数量和每只证券的限制原因。受限证券不生成价格。财务仍需完整成员及指标。单次隔离演练无法证明在服指针与演练相同，独立核查版本、镜像、矩阵及证据来源后才能引用。

只有生效的四项同源容差策略、完整原件及范围均符合时才核算每个字段。检查结果中的 `reconciliation_passed` 和 `breach_count`，对账通过也不自动切换发布。

## 运维观察与停止条件

- `run-status.json`：业务阶段、已完成阶段和稳定阻断码。
- `activity-status.json`：根目录的安全活动摘要；`run-status.json.activity_status_path` 指向该文件，运维侧无需进入
  `diagnostics` 即可读取活动命令数、阶段标签、已耗时、超时预算、输出字节数与最近心跳。它不包含 argv、环境变量或原始输出。
- `diagnostics/current-command.json`：兼容入口，保存最近一次命令心跳或终态。
- `diagnostics/active-commands.json` 与 `diagnostics/active-commands/<invocation-id>.json`：同时列出所有仍运行的并行命令；
  一个命令结束只移除自己的 invocation，不会覆盖仍运行命令。长命令每约 5 秒刷新；结束后活动集合归零，并在 diagnostics
  根目录按 command 与 invocation ID 保留独立终态。
- `diagnostics` 中每个完成命令保存独立 JSON：保留数据库、权限、网络、超时、语法等白名单诊断分类、稳定业务码及最多八个 traceback 文件名/行号/函数名；不保存原始 stdout/stderr、异常消息、命令参数、token 或 provider 响应。原始响应只留在原有受控证据目录。
- SSH 远端长命令每约 15 秒向 launcher 输出一次只含已耗时与 stdout/stderr 字节数的安全心跳；Python 日志使用即时
  flush，避免非交互管道缓冲造成“长时间无进度”。心跳代表 launcher 有响应，输出字节增长才表示新增输出；两者都不代表业务成功。
- 超时返回 `S6_STAGE_TIMEOUT`。执行器终止自己启动的本地进程树，并尝试移除该命令唯一命名的候选容器。远端构建由原有构建器管理；launcher 被强杀或 SSH 中断时，重试构建前仍需确认远端任务已退出，不能假定远端自动取消。
- 操作者发送 Ctrl-C 时，执行器取消全部活动阶段的进程组并尝试移除各阶段唯一命名的容器，CLI 返回 130；`run-status.json` 写入 `outcome=interrupted` 和 `S6_RUN_INTERRUPTED`，不生成 handoff receipt。若当前阶段为已启动但未确认完成的迁移阶段，不得 `--resume`；其他阶段按同一候选检查点规则处理。
- 失败即返回，不自动启动下一轮。修复后显式续跑；身份改变、证据过期或最终 validator 拒绝时保持阻断。

## 回归与边界

回归覆盖各阶段故障后续跑、不重复构建/已成功 provider 调用、输入漂移、产物篡改、检查点时效、互斥、遗留容器、失败产物保留、镜像重新加载、超时和诊断不泄密。新增检查点模块纳入 deployment 测试选择。

本次修改只修复工具链。Windows 本地回归不代表远端 Linux、真实 provider、生产 PostgreSQL 或生产部署已经验收；上线仍由发布候选的正常验收流程负责。

依赖审计对 `GHSA-8pqf-f4m5-798g / CVE-2026-106454` 使用精确临时例外。公告只影响 Twisted 的认证 IMAP
`LIST/LSUB` 通配符解析；项目经 Daphne 使用 Twisted 的 HTTP/WebSocket 能力，不提供 `twisted.mail` 或 IMAP listener，且截至
2026-10-16 上游尚未发布包含已合并修复的版本。Security workflow 在执行例外前扫描生产代码；一旦引入 Twisted mail、IMAP4
server/factory 或相关 mailbox 入口便失败关闭。上游发布修复版本后，应升级依赖投影并删除该例外及非暴露扫描。

2026-09-27 本地证据：启动器/validator/bundle/部署入口/CI 选测组合 260 passed、3 skipped；补充阶段前缀与数据库预检实参验证后的启动器回归 57 passed、1 skipped；冻结代码后的启动器与部署入口回归 115 passed、2 skipped。跳过项均为 Windows 无符号链接创建权限。三份生产 Python 文件联合增量 mypy 为 0 回归，全库债务检查为 0 errors；模块地图和全库治理一致性通过。未执行真实 provider 或生产写入。
