# TUI-02 收口、观察与测试部署方案

> 2026-10-26 重构衔接：本轮候选修复与 M1 用户交接按 [数据边界收敛与交付衔接计划](data-boundary-convergence-plan-2026-10-26.md)，先修已知权限/撤销失败，再合批同 SHA 的 RC、独立 Publication PG 与 fresh S6。规划不转移历史候选绿灯，不改变下文最新的具体部署确认边界。



> 历史验收原件已迁出 Git；原路径、逐文件哈希和恢复方式见[归档索引](../testing/evidence-archive-2026-10-19.md)。历史结论与当时失败记录保持不变。



> 本轮执行边界（2026-10-19）：Owner 最新要求是“通过后把具体部署方案给我确认，先不要部署”。因此本轮只做分批提交、隔离回归和同候选 RC/S6；不执行 VPS 部署、生产迁移、release 切换或观察 T0。下文保留的既往测试升级授权及历史候选不是本轮执行许可。具体候选、镜像、迁移/回滚证据和部署步骤齐备后，提交可审阅方案给 Owner 确认。



方案创建：2026-10-18；最新预检见第 19.36 节（2026-12-14）。第 19.35 节的历史结论（2026-10-27）：旧 VPS QA 已清空、可用空间 28.03 GiB；旧 11e 三轮已收齐且失败。6c 的 DATA-02 为 15/15 通过，full-registry 为 77/77 通过后被旧 65 项校验拒绝，本事项同步精确范围；M1 已提交 421e，账户创建响应的 alias 修复仍由 A 股独立处理。当前未冻结新正式 RC、未运行 fresh S6、未部署或启动 T0。下文历史快照只用于原候选，不转移资格。

最近实际运行的不可变候选是 `5b31d61ed68e35af8ea24faf97c8ec7987ec3851`（`tui02-rc-5b31d61ed68e`）。正式 RC `39377217739` 已完成但失败：Critical PostgreSQL teardown 失败，Nightly full-unit 在 35 分钟步骤上限终止；该 SHA 未取得完整 RC 资格。

该 SHA 的五组必需 CI、89 项 CI 用户旅程和独立 Publication PostgreSQL 均有成功证据，但它们只绑定 5b31，不可转移到后续 SHA。Nightly 日志更正为收集 21,626 项、21,624 条唯一终态结果（21,622 passed、2 skipped）；没有最终 pytest summary 或 full-unit JUnit，不能据差额推断未执行数或通过。

db79243dbfa3942704e1532a9607bbcc31e8f514 上六模块 flush-fixture 私有叠加的本地 PostgreSQL 阶段运行 421.647 秒后超时，仅见 7 个进度点、无 JUnit；SQLite 阶段未启动。驱动自身的 fast-stop 返回 1，且记录 `stop_confirmed=false`、`pidfile_absent=false`；随后父进程针对该专属目录执行 immediate stop，返回 0，确认 PID 文件消失，独立进程族审计为空。该结果不证明 55 个展开用例或 flush 资格。六模块 imports-only 候选的 Black、isort、Ruff 和官方 test-tier 检查均返回 0，投影未变化；这仅是静态/投影证据，不是 PostgreSQL 通过。下一 clean candidate 拟分两个独立批次纳入六模块 fixture imports 与 AUD05 opt-in/精确六模块 CI 接线；精确 CI R2 仍待独立静态审查，尚无该接线的 workflow 运行、完整 55-case JUnit 或新的冻结候选。此前本地 PostgreSQL trial snapshot 未包含最终精确 CI 接线。Nightly 诊断 R1 被独立静态审查阻断，35 分钟上限尚未修复。

当前没有新的最终候选 SHA/标签，未创建 S6 账户、未部署、未启动 T0，`production_manifest_review_satisfied=false`。Owner 已授权仅在新候选完整 RC 通过后启动的 fresh S6 disposable PostgreSQL 中创建随机测试 superuser；当前尚未创建，账户不得入 Git，凭据仅经内存→stdin→FD3 传递，且该测试身份不替代生产独立复核。14 天冻结、低频逐项验收与会签、无备份约束保持不变。下一候选仍需同一 SHA 完成完整 RC、五组必需 CI、独立 Publication PostgreSQL 和 fresh S6；不得拼接旧 SHA 或本地局部结果。

最近一次本地 full-registry flush-fixture 尝试以 `db79243dbfa3942704e1532a9607bbcc31e8f514` 为来源；它不是最终候选。下列早期批次及后续组件证据只适用于其实际输入，不拼成最终发布资格：

| 独立批次 | 已验证结果与依据 |
| --- | --- |
| 事务测试恢复 `9b622893c…` | 正式 SQLite 配置同序列 2 pass / 1 error → 3 pass；[说明](../testing/tui-rc-contenttypes-order-2026-10-19.md) |
| 估值模块边界 `4c5361d10…` | 150 项回归、四生产文件增量 mypy、默认全债务、官方投影及 89 项 freshness 通过；[说明](../testing/tui-rc-equity-module-bounds-2026-10-19.md) |
| A 股未接线 Domain `07db8e78e…` | 24 项 Domain、增量/全类型及官方地图通过；不含 model/migration/HTTP/交易激活；[紧凑证据](../testing/a-share-ash03-reservation-domain-2026-10-19.json) |
| 非空资产池适配 `e786271a5…` | 原生产 3 个类型反例失败，候选相关 90 项通过；共享四生产文件增量/全类型及官方投影通过；保留真实 PE/PB/CNY 市值；[说明](../testing/tui-rc-pool-owner-adapter-2026-10-20.md) |
| M5 正向读取 `61e7fcbe4…` | 同一精确共享输入的定向 1 项通过，另建副本后原本地预览集 15 项全通过，无错误/跳过；两项 live-AI 按既有规则排除。源码、暂存语义/ITA 和隔离基线未变、服务关闭；[说明](../testing/tui-rc-m5-published-fixtures-2026-10-20.md) |
| A 股数量精度 `6ac0ef537…` | 原数量规则不变，补强两处 Decimal 算术上下文；该文件 79 项单元、增量/默认全类型、架构及增长检查通过；[紧凑证据](../testing/a-share-ash03-quantity-context-2026-10-20.json) |

C1 supporting 计划索引已在 `b19b00074…` 独立提交：完整 clean Git 基线先真实拒绝未注册计划，仅三文件修正后 registry 为 v287 / 62 paths / 79 units / 0 违规，全治理十五节通过；不依赖未提交的 hierarchy 或 INDEX，不改变单位状态、依赖或焦点。

A1 标签 `tui02-rc-a1a50e8c1a18` 保留原失败：正式 RC `39366575649` 的 PostgreSQL 夹具准入失败，Nightly 全量单元在 35 分钟上限终止。日志的 21,368 passed / 2 skipped 只是已完成进度，没有最终 pytest 摘要或完整 JUnit；不得记作全套通过。既有五组自动 CI、89 项用户旅程和独立 Publication PostgreSQL 的成功仍仅属于 A1。

本轮夹具修正只为两个精确登记 API 节点显式开放经原生身份校验的临时 PostgreSQL；默认 SQLite 与 M5 限制、来源证据、权限及发布成员断言保留。五个测试文件的最终 payload 与已完成格式检查的 R3 一致：原守卫组 22 项通过；同一 ab020 私有 Git 来源的 PostgreSQL API 2 项和 SQLite API 2 项通过。SQLite 同进程另跑末尾风险单测 1 项通过，setup/call/teardown 约 0.04/0.02/1.55 秒，只说明本次定向没有复现挂起。第一次串行脚本的 SQLite 已启动后因剩余窗口不足被主动中止，未产生 JUnit；原件保留为未验证，不是业务断言失败。详见[紧凑证据](../testing/tui-rc-native-consumer-fixtures-2026-10-20.json)。

Nightly full-unit 阶段栈诊断 R1 仍是未采纳的私有候选，已被独立静态审查阻断（review SHA `3c5c872927cc67b16b60b512aa9c7147e46dbb8ebdf1f019819b5f80a08f2b3f`）。该诊断不修复或证明 35 分钟耗时根因；后续诊断如另行准备，仍须保留步骤上限、300 秒单例、完整选集和覆盖率，并单独审查。它不是当前六模块 flush-fixture 采用范围的前置项。官方 test-tier 投影须在干净候选中生成并复核。A 股后续 G2B 私有业务补丁不进入本轮冻结范围；以后 dev 提交不得移动旧标签。最终同候选完整 RC、独立 Publication PostgreSQL 和 fresh S6 仍待实际执行，测试身份不得替代生产独立复核。

剩余顺序：核对完整干净来源后冻结不可变候选；在该 SHA 执行正式回归、完整 RC、独立 Publication PostgreSQL 和全新 S6，再生成包含实际 tag/image、迁移/兼容回滚、停机与验收步骤的具体部署方案供 Owner 确认。M5 本地预览含明确绑定的其他任务 WIP，不代替最终候选验证。普通开发不等待 RC/S6；冻结之后发布验证使用独立干净 tag 来源。

旧 `e9ea1c569…` 的 Fast `39271458679`、Consistency `39271459092` 失败及独立 Publication PostgreSQL `39271458779` 成功仍按原 SHA 保留；后续修复不会追认旧失败为通过。历史修复和失败原件见第 7 节及各专项验收说明。本轮继续遵守“先不要部署”。

## 1. 已批准的决策与边界



Owner 在本聊天批准“一次 14 天生产冻结例外，低频任务逐项验收和独立复核”，当时要求与 A 股协调、认证修复和验收规则分批提交，具体部署方案再确认；最新指令进一步明确本轮先完成验证并交付具体方案，未经本轮确认不部署。通用政策批准不能代替实际任务 UAT 或单项风险接受。



已独立核实 Owner 在“观测开发进程”的补充：“现有的vps部署可以随时更新，因为没有实际投入生产”及“不用备份”。“现有的vps部署可以随时更新”发生于北京时间 2026-10-18 22:43:58，晚于本聊天 22:33:08 的初始确认要求。该次授权把 VPS 按测试/演示环境处理，允许既有独立批次持续 code-only 升级。这是历史授权；本轮以最新“先不要部署”为准，完成同候选验证后仍须提交具体方案供 Owner 确认；本次不创建、下载或校验备份，保留数据卷和密钥。此前备份下载及本地校验没有完成，不记作已验证恢复点。



正式迁移观察仍采用已批准的同候选 14 天冻结，真实 T0 加 1,209,600 秒得到 eligible instant；容器启动、部署时间和 up 样本都不能代替 T0。观察对象被升级时，真实重置或结束本轮，不能跨候选拼接。无需再次批准相同冻结政策；目标资格、候选身份、真实采集和逐任务验收仍须成立。当前不执行测试升级；正式迁移资格、逐项验收和新增业务写入的授权边界分别保留。



退出标准真源仍是 `governance/active_plan_registry.json`、Web→TUI 主计划、迁移矩阵、cutover evidence 和 M5 绑定指南。本文件只记录此次实施与发布方案；测试更新免备份不改变正式 Classic 退出的生产 registry 备份门禁。



## 2. VPS 只读核查与 401 根因



核查时间为北京时间 2026-10-18 22:20—22:26；未修改服务、配置、凭据、数据库或观察绑定，SSH 会话已结束。



| 项目 | 实测结果 |

| --- | --- |

| release | `20261008050500` |

| 完整 commit | `d3fdbd6f1ce8a1b77c4ba4fec923d651f4a2b7df` |

| Web image | `sha256:da482ea1210f0b486852e97b83eb7437577aa957efb872b1f06e8c5c725b1996` |

| Web StartedAt | `2026-10-18T12:35:59.755489779Z` |

| Prometheus runtime start | `2026-10-18T12:36:00.849922041Z` |

| health / ready | HTTP 200 |

| decision-ready | HTTP 503，独立业务限制，不能为 TUI 验收改成成功 |

| 匿名 / 现有客户端的外部监控 query | 均由 Caddy 返回 401 |

| 内部采集 | up=1；5 条 M5 rules healthy；迁移原始计数和 task 聚合均为空向量 |

| 保留与网络 | 3w / 4GiB；9090 未公开 |



Caddy 容器缺失 `PROMETHEUS_QUERY_USER` 和 `PROMETHEUS_QUERY_PASSWORD_HASH`，活动 Basic 账号为禁用后备值 `monitoring_disabled`。现有客户端用户名及密码均不匹配；密码只在 VPS 内存中经 libcrypt bcrypt 比对，未输出密码或哈希。



旧 release 的 `deploy/prometheus-query.env` 不存在，root-only 客户端 `/opt/agomtradepro/prometheus-query-client.secret` 存在且为 0600。Caddyfile SHA-256 为 `efdaffa629c24a0e8f04834177fc5e5c229068e206408ecbf7620800da39457e`。这是跨 release 配置持久化缺口；不能据此认定哪次操作首次丢失配置，也不能通过换 Django token 或取消保护修复。



空向量不等于零，up=1 不证明任务遥测合格。旧候选与旧 eligible 时间不计入新窗口。核查时 VPS 仍是旧代码，不能把本地 TUI 交付当作已上线。



## 3. 并行施工和分批提交



A 股协调会话：`codex://threads/01a14268-4d88-75e2-812a-fdbdd60b1b24`。共享 `dev/next-development`，使用独立提交；不新建开发分支、不覆盖 A 股脏树、用户文件或 intent-to-add 状态。重型本地 QA 与 Git/index 窗口串行移交。最初 P1—P3 仅使用指定 scripts/schema/tests/docs，不写 registry 或共享投影；后续 RC 阶段 A 股明确交还完整源码、必要官方投影和 QA/Git 窗口，执行边界及精确交接记录见 RC 分阶段计划。数据库回归只使用隔离测试库，不使用共享业务库。



| 批次 | 提交 / 状态 | 范围 |

| --- | --- | --- |

| P1 认证 | `1c0acfac3f6a9fe7579391159a19f16e05f9900f` | 7 路径；root-only 持久配置、发布前预检、当前及回滚 release 装配、测试和说明 |

| supporting 登记 | A 股 `1c11f8e8595b94d77d4d484c68801b278a5c8398` | 仅登记本方案，不改变验收资格 |

| ASH-02 | A 股 `c2e0227290e51426debfe0d0bec405c805ca0de9` | A 股有限开发范围收口，独立提交 |

| P2 初始验收 | `98dcea40b7326d76aae37b228a2e3deac9242c34` | 8 路径；14 天低频契约与源一致性 |

| 独立工程仪表盘 | `f82cc04c9c88ad01139aa1f3f15a66fa064a897e` | 期间另一任务提交 CI/docs/JS 脚本，未修改本次 TUI runtime 依赖；本任务保留 |

| P3 退出波次 | `505848aa14a51a843b67bfa793870bc64ea06344` | 48 小时低频闭环、官方 catalog 复用、独立回归与专项说明 |



认证：预检先于停服务、迁移、备份或指针变化；复用现有客户端，不轮换密码。在目标 host 内派生/校验 bcrypt，失败即停止；服务端配置原子保存到 release 外并装配新/旧 release。root、0600、普通单链接、精确字段与可接受密码均强校验；hash 不进入日志、argv、仓库或公开报告。



低频：完整绑定候选、精确 task、全部对应路由、波次和到期时间；保留真实 count/null、原始响应哈希、实际 UAT 记录哈希、责任人明确接受风险及独立 reviewer。统计不足为 `insufficient_sample`，错误比较为 `not_applicable`。每项须有真实 TUI 执行，无有效单项证明或有已观测错误则拒绝；高频统计门槛保留。姓名字段是可审阅人工会签，不能代替实际身份或签名。



初始 14 天 v3 查询固定在真实 eligible instant；最终 readiness 重建并精确比对快照及官方矩阵投影，不能缩减任务。48 小时 v2 波次同样重算原始 telemetry、缺陷、计划周期与部署证据；v1 也要求本波全部任务和周期覆盖，保留周期、缺陷、回滚、lineage 和每波最多 10 路由。多个 Classic 路由可共用 task，catalog 仍须精确等于官方投影。当前最终授权使用真实 UTC，历史回放不能取得当前授权。到期检查覆盖已记录波次，旧波例外若到期需重新独立复核，不能自动延期。



本轮官方 catalog 同步只改 source SHA 和移除矩阵已不收录的 `terminal-config` 映射：当前 117 条 Classic route / 100 个可比较 task。同步前旧 catalog 为 118/101；未修改矩阵或旧 cutover evidence，旧证据仍拒绝。



## 4. 验证、失败记录和剩余风险



- P1 单测 121 passed / 2 skipped；Windows 无 symlink 权限导致新认证和既有构建 marker 反例跳过，未记为通过。限定 isort/Black/Ruff、增量 mypy 通过；固定 archive+7 文件候选全库债务为 0。

- P1 共享树全债务曾报 A 股范围两项 nullable 错误，未改其源或债务基线；另行采用固定候选验证，原失败日志保留。

- P2 最终 88 passed；限定格式、增量 mypy、固定 archive+8 文件全债务、catalog check、inventory 均通过。证据 `.tmp/t2a/manifest.json`、同目录日志及 `.tmp/tui02-acceptance-verified.xml`。首次 archive 导出遇 Windows 长路径失败，保留失败记录。

- P2 首轮 34 passed / 37 failed 暴露旧 catalog SHA 漂移；修复测试的官方投影 fixture，未放宽生产门禁。实际 `--require-allow` 仍 DENY 1/10；没有生成生产批准。

- P3 修改前的 recorder/guard 回归 29 passed；初跑 99 passed / 49 failed，其中共享 runtime 漂移使候选来源校验正确拒绝，其余为旧 fixture 范围/新调用参数及重复 vector 负例。共享树另一次启动因 A 股导入循环失败，未运行用例；A 股已确认并修复，未混入本候选。隔离首轮 38 passed / 110 setup errors 来自未创建 `.tmp` 临时父目录，保留日志，未算作通过。其后 158 passed / 4 failed，修正旧测试中的迁移前 task key，并用只读 `GIT_DIR/GIT_WORK_TREE/GIT_OPTIONAL_LOCKS=0` 给 archive 提供正确历史查询根；未改变生产检查器或共享 index。类型检查首次暴露 namespace 重复、未声明类型的 JSON Schema 边界、冗余 cast 与间接导出，已在原脚本内修正，未加 ignore 或抬基线。用 f82 固定 archive 加精确 11 路径 overlay 最终重验。最终结果：162 passed；四份生产脚本逐文件增量 mypy 均 0 regression / 0 legacy，全候选债务 0；isort/Black/Ruff 与 scoped diff check 通过；catalog check 通过，inventory 为 197 templates / 117 route_pages、数据库连接尝试 0。真实 readiness 仍 DENY 1/10；cleanup guard 仅 PASS“没有超过 M0-D 基线的清理”，不是新波授权。证据见 `.tmp/t3q/manifest-complete.json`、`pytest-complete.xml`、`debt-complete.log`、`incremental-ready-1.log`、`incremental-ready-2.log`、`incremental-checked-guard.log`、`incremental-recorder-corrected.log` 及 `*-complete.log`。

- Luna max 实现协作、另一位 Luna max 独立只读审查与主代理复核共同覆盖候选、时钟、原始计数、验证后重开证据、任务范围与普通门槛；不能替代真实用户 UAT。



A 股已接收监控反馈的 98d 历史候选 CI 问题，负责核对 Architecture 边界、Data Center 生成投影、精简 App 启动与 targeted/noDB 原始日志，并作为独立修复批次处理；本任务不调高预算、不越窗修改对应源码/投影。修复若进入新的发布 SHA，同候选 CI/RC/S6 与制品身份必须重验，不能沿用先前局部结果。



未完成：VPS 认证恢复与真实 Linux/Compose/HTTPS 验证、迁移埋点空序列具体原因、同镜像发布预检、实际任务 UAT/单项批准、真实 retained checkpoint、14 天观察、分波退出与 registry 关闭。Linux bcrypt/Compose 实际解析及 Windows 跳过反例仍待目标环境；3w/4GiB 实际连续保留须验证。原始结果/UAT 的 raw-byte SHA 要保留原字节，不能换行转换后沿用旧 hash。



## 5. 具体测试部署执行方案（验证通过并经 Owner 确认后实施）



最近完成运行的不可变候选为 `b134106ff3b9ce57326cfb692edeb1862917a14a`，标签 `tui02-rc-b134106ff3b9`。累计 Full Fast `40424218429` 与独立 Publication `40424222309` 成功，完整 RC `40424226424` 失败：Critical PostgreSQL 两项测试遗漏持仓比较前值，Nightly 通知集成在收集期导入了旧位置的配置类。完整单元、组件、API/迁移和 SQLite 可靠性步骤成功，后续 app-local、SDK、MCP、E2E、guardrail 与 Playwright smoke 实际跳过，不能称为通过。修复、全部旧结果和原件收齐后，才从正式 DEV 的完整提交固定下一精确候选并重做同 SHA 资格；发布包不能来自共享脏树、私有 overlay 或跨候选拼接。当前没有通过全部资格的新镜像或 S6 receipt。



目标：由 `AGOM_VPS_HOST` 指向已核查测试 VPS；user/port 取环境，不在方案保存密码；target `/opt/agomtradepro`（必须与环境一致），compose project `agomtradepro`。方式：`upgrade`、code-only、明确 `-SkipPreDeployBackup`；保留 PostgreSQL/Redis/媒体/Prometheus 数据卷、加密密钥及旧 release/image。无 wipe、SQLite 导入、数据库恢复、凭据轮换、实盘开关、下单、付费 AI、额外回填或 Alpha/decision-repair。



迁移计数口径：以下 28/29 项仅是 2026-10-19 针对当时源码和只读数据库快照的历史比较，不是 db792 或尚未固定的新候选迁移计划；此处不推算当前待执行数量。最终候选 SHA 固定后，仍须对精确候选和目标数据库只读重算有序迁移计划并验证兼容性。以历史只读核查的 VPS 源码 `d3fdbd6f…` 为比较起点，到当时已提交 `e18c796a7…` 的 Git 新增迁移为 28 份：account0067—0068，data_center0090—0103，risk_center0010—0011，simulated_trading0024—0033。E 没有模型或迁移改动。实际待执行数仍须重新只读读取目标 `django_migrations`，不能以 Git 数量或旧 VPS 版本替代线上事实。新纳入的 account0068 分类历史券商回执为未核实；simulated_trading0031—0033增加估值、现金、成本/费用知识状态，其中现金迁移分类既有账户，历史成本保持 unknown。这些迁移带反向丢失保护，不能假定所有 DDL 可撤销；预检须确认旧镜像在新 schema 与 unknown 状态下的行为兼容，不能仅证明字段可读。



2026-10-19 09:50:27 UTC 已补做只读 SSH 核查：运行中的 Web 仍为上述 `d3fdbd6f…` revision、`20261008050500` image 和相同 image digest，未切换服务。PostgreSQL 的显式 `BEGIN READ ONLY` 查询返回 526 条已应用迁移；与 `3b11ed5703e4a9fce55e66ad0de92e92f02e9a05` Git 树比较，有 29 个迁移名尚未登记，较上述历史比较新增 `simulated_trading0034_automatic_trading_invocation`。这是实际迁移表与源码的集合差，尚不是候选 MigrationExecutor 的有序执行计划或 schema 回滚兼容证明。最终候选冻结后仍须在隔离恢复库生成真实计划并验证旧镜像兼容，不能据此直接部署。



本次只读命令、原始输出与比较报告共 8 项在本机持久归档 `C:/Users/muku/.codex/evidence-archives/agomTradePro/2026-10-19/tui02-vps-readonly-3b11ed5703e4/originals.zip`，SHA-256 `8ab6a83b83fdc8722eddbfa6d36cf1f4c020a0c89b78798c528d0179b1fcc3ba`；同目录 `files.json` SHA-256 `3a9c39eaa67cc6052a0b54492b9e4450d2badb9061e722e0760a968d31c1f6f8`，逐项读回验证一致。归档仅本机可用，未上传；查询没有执行迁移、部署、备份或观察绑定。

2026-10-27 的 pinned SSH 只读事务重新取得完整 526 条迁移 app/name，且确认 `account_profile.mcp_enabled` 为 `boolean NOT NULL`；此前 0013 仅是已应用子集，不能当作迁移上限。对 b134 的四应用迁移文件集合差为 37（account 2、data_center 15、simulated_trading 17、risk_center 3），其中 sim0032 确实未登记；b134 到正式 f7 的迁移文件无差异。这不是 MigrationExecutor 有序计划或旧镜像写入兼容证明，最终候选仍须在 disposable PostgreSQL 实测。原件为 `.tmp/tui-rc4-followup/vps-release-capacity-readonly-20261027-r1/r5/attempt-r2-stdin/result.json`，SHA-256 `b6d96d5afb28389efed5c3cb237f37b8cc62d85cb555c3837fcffafb78f5e85b`。根盘可用 7,759,974,400B，六个已确认归属的旧 QA 目录合计仅 1,377,890,304B，仍不足 policy 的 24 GiB prebuild 门槛；没有执行清理或扩容，空间处理待 Owner 选择。首轮未给 psql 传 stdin 的查询未执行，已保留原件和纠正说明，不算迁移证据。



执行顺序与停止条件：



1. A 股交还 VPS 写窗口后，先只读核对 release/commit/image、数据卷、密钥文件权限、数据库已应用迁移和任务开关。身份与计划不一致先停止并更新范围，不能盲目覆盖。

2. 按既有授权固定最终候选并协调构建/预检窗口，为固定 SHA 发布不可变新 tag `tui02-observation-<最终SHA前12位>`（必须解析成真实标签；已有同名但不同指向则停止，绝不覆盖）；从该 tag 的独立干净源码准备同镜像构建、迁移计划、旧镜像在新增 schema 和知识状态下的兼容性验证及官方 release rehearsal/receipt。不得用其他 SHA 的 CI/S6。当前没有可用的新镜像/receipt，制品验证失败就不切换；不创建备份来替代兼容性证明。

3. 真实源码确认 cold-start 带 `--preserve-protected-schedules-disabled`；但后续 `setup_macro_daily_sync` 会把 daily-sync-and-calculate、check-data-freshness、high-frequency-generate-signal、high-frequency-recalculate-regime 设为 enabled。四项现态和参数必须已启用且语义一致，否则停止并另给最小修复。Celery 与 queued worker 沿用既有授权；wrapper 默认 Celery=true 不能直接覆盖现态。

4. 将真实标签替换占位后，使用仓库发布入口 `scripts/deploy-vps.ps1 -Upgrade -SkipPreDeployBackup -GitBranch <validated-tui02-tag>`，固定源码 SHA、真实 prebuilt tag/image、manifest/receipt、目标日期、universe/provider/settings 摘要和 GitHub run。wrapper 从干净候选 HEAD 获取 `--expected-source-commit`，远端 clone 必须精确匹配；tag 指向与固定 SHA 不同则停止，不能临时改用脏树上传或绕证据。只有已证明新 schema/知识状态兼容的旧 release 才可作为自动代码回滚目标；未经证明不得启动升级。禁用 Alpha/decision-repair 引导。必要的迁移、静态资源、能力目录、TUI registry、bootstrap、周期配置与 superuser reconciliation 均是明确写入，预计短暂停机。

5. 认证 preflight 失败时不进入停服务或迁移。新服务失败时仅按已验证的 schema 兼容性恢复旧镜像/release；不能反向删除保留数据或自动数据库恢复。无法安全回滚时停止服务并报告事实。

6. 发布后核对 health/ready、容器和不可变身份、HTTPS/QLib 身份、数据 freshness、Caddy 账号与认证矩阵、up/rules/保留，以及普通任务与专业入口。匿名/错误凭据 401，正确 query/query_range 200；9090 继续不公开，decision-ready 的独立限制不掩盖。

7. 只读核查迁移原始序列；需要验证埋点的实际安全读取任务列入手工 UAT。不得通过下单、导入或付费调用凑样本。采集缺失保持缺失并定位，不开始虚假 T0。



既有测试环境免备份偏好作为计划输入保留。本轮部署尚未获具体执行确认；同候选 CI/RC/S6、制品身份、测试隔离、代码/schema 兼容回滚及协调窗口满足后，先提交包含真实候选、迁移、回滚、停机和验收步骤的方案给 Owner 确认，收到确认后才能部署。当前缺项是技术前置，未执行或未通过不得报告“部署就绪”。预检失败应停止并修复；若涉及额外任务启用、数据恢复、回填、真实交易或其他新增范围，应列出具体差异并取得相应授权，不扩大既有 code-only 升级边界。



## 6. 正式观察与 TUI-02 完成标准

Owner 已批准本轮生产候选 `c692a1b5d9d8127edff5a14549547c858d6e98c3` 的三天观察例外。仅将该候选的连续保留遥测最低时长从 1,209,600 秒改为 259,200 秒，政策真源为 `config/tui/migration/tui02_observation_exception.v1.json`。其他候选及环境继续执行原门槛。批准不构成部署、任务风险签收或最终验收。

三天可能遗漏周周期和低频任务异常，须保留逐任务 UAT、独立复核、缺陷检查、备份恢复、分波观察和回滚。以部署核验后的首个真实保留原始样本为 T0，精确加 259,200 秒；候选或来源漂移、异常监控重启、样本缺失或阻断缺陷使窗口失效，须取得新的合格样本重新起算。撤销例外或更换候选时恢复 14 天，原三天绑定不得复用。三天 checkpoint 使用 `tui02-production-retained-observation-checkpoint.v2`，同时绑定已提交政策的规范化 SHA-256 和 `earliest_full_observation_at`；三天查询使用 `[3d]` 并保留原始查询回执。其余条件仍须同 SHA 的适用 CI、完整 RC、独立 Publication PostgreSQL、fresh S6、迁移与兼容回滚、普通用户 UAT 和真实监控全部满足。

本次仅修改仓库契约，尚未取得合格部署、真实 T0 或生产验收。操作时先依既有部署确认流程取得实际材料，以候选证据文件和真实 v1 checkpoint 执行 `python scripts/web_to_tui_retained_observation.py --evidence <候选证据> --checkpoint <真实v1文件> --convert-to <新v2文件>`。转换核验并保留原件摘要，目标已存在时拒绝覆盖。再用 `--evidence <候选证据> --checkpoint <新v2文件>` 预检绑定，确认后才加 `--write-evidence`。只有精确到期且其余证据齐备后运行 `scripts/check_web_to_tui_cutover_readiness.py --require-allow`。新工具提交本身不为其他候选授予例外。

起算工具比较已提交的部署预检 JSON 时按 LF 规范化换行并记录规范化摘要，其他内容变化仍拒绝。外部原件的原始字节摘要须单独保留。



测试部署成功不等于正式生产资格。目标资格、同候选身份、认证与真实采集成立后，按已批准冻结例外生成官方 deployment attestation、retained checkpoint 和绑定，开始对应候选的真实观察。开发、隔离 QA、下一版构建继续；观察对象冻结，紧急修复或升级按真实重置处理。



eligible instant 后以 `python scripts/check_web_to_tui_cutover_readiness.py --require-allow` 的真实结果验收九项前置与同候选批准。普通任务用统计，低频逐项 UAT/风险接受/独立复核，未通过的任务继续阻断。ALLOW 后再逐波执行 Classic 退出，每波独立候选、至少 48 小时及计划周期、无阻断缺陷、独立复核和回滚，最终 `check_web_to_tui_cleanup_guard.py --require-allow`。



TUI-02 只有在 registry 全部退出项、应完成波次和观察、正式备份/回滚与 sole-owner 最终签字均成立后关闭；不能以认证恢复、本地测试、单纯等待或普通测试升级替代。当前未删除 Classic，未生成任何实际 UAT 或任务批准，未关闭 TUI-02。



## 7. 历史修复与失败记录（截至 2026-10-19，当前状态见开头）



与 A 股按精确源码路径、私有数据库及独占 Git 窗口交接；A 股原生 PostgreSQL 端口和库不用于本轮测试。每个私有导出保留基线及 overlay hash，不把多个 SHA 的局部结果拼成候选通过。共享投影及 registry 仍归 A 股协调，不手工改写。



G 批次已独立提交并推送 `2cd7f1efd8761c31edbda1d661e5358cebed7de9`：M5 本地 ORM 夹具在 worker 内进入数据库 blocker，并在 `finally` 关闭本线程连接，保留角色、所有权及远端写入限制。原始私有预览为 `ed032a79bb015e1ddf1619f8b33cb77bc416e1d6` 加五个明确 overlay；并非仅含 G 的干净提交。13 个所选浏览器用例为 **7 passed / 6 failed / 0 setup errors / 0 skipped / 2 deselected**，原来的 13 个 setup errors 未复现，不代表 M5 或 RC 全绿。源码及原始字节证据见 [专用说明](../testing/tui-rc-m5-fixture-lifecycle-2026-10-19.md) 和 [manifest](../testing/evidence-archive-2026-10-19.md#原件定位 "原件：artifacts/tui-rc/m5-fixture-lifecycle-2026-10-19/manifest.json")。提交前默认空白检查与未改规则的 gitleaks 均通过，外来五文件及 ITA 状态未改；完成后 Git 窗口已交还 A 股。



剩余六个用例主体失败另批处理：两例成功操作后的业务状态前缀断言过时；个人服务商创建的服务端栈确认隔离环境缺加密配置；直接读、参数读及详情读取还需捕获实际响应与终态。不得把日历 composition 错误未经逐案证明就当作共同根因，也不以增加 timeout、删除失败或 skip 通过。



ReDoc 和信号问题继续独立验收。ReDoc 初始浏览器实测 document/script 均 200，但经典 script 加载新版模块包时报 `Cannot use 'import.meta' outside a module`，正文始终为空；单独 schema 请求 200，Content-Type 为 `application/vnd.oai.openapi`；JSON 解析失败不能据此认定 YAML schema 有误。兼容版本固定补丁须由既有页面测试及实际渲染证明，不能只验证 URL。信号鲜库有 94 个 active catalog、98 条量纲规则，却没有 MacroFact 或 publication；仍须核对实际 DOM 的资产类别和指标各自数量。合成 fixture 仅允许显式 opt-in 的 loopback、playwright settings、同一 SQLite NAME/TEST.NAME/AGOM 路径，走真实规范化、发布及新鲜度查询，不代表生产数据或真实用户验收。



ReDoc 已独立提交 `1385f109ea41cf4ab9263e0e14d6fc2c681969b5`，H 仪表盘不可用提示为 `00f77c06dba64178c86d524fdd0b8c649a3a191a`，I 导航诊断为 `ef167f4a44d1e48641306627c8ec7174be7b7c8c`；均已推送。H 的 14 项单测、H/I 共用的 4 项实际浏览器检查通过，不能重复计作 8 项。原件在本机仓库外持久归档，逐项位置和哈希见对应[ReDoc](../testing/tui-rc-redoc-evidence-2026-10-19.json)、[H](../testing/tui-rc-dashboard-evidence-2026-10-19.json)、[I](../testing/tui-rc-navigation-evidence-2026-10-19.json) 索引；不表示远端已持有归档。



后续业务阻断反馈已提交 `f30b239e580dc3faa16544660442c3265be7b242`，信号本地 RC 测试夹具已提交 `cddd39816c8f7f1517e23cecbcb7b3060b32bc7c`，均已推送，分别见[阻断反馈说明](../testing/tui-rc-blocked-feedback-2026-10-19.md)和[信号夹具说明](../testing/tui-rc-signal-fixture-2026-10-19.md)。新增 M5 账户流程仍在私有验证，未报告通过。A 股已明确将下一批股票池能力留作后续开发，本轮必要修复完成后固定候选；之后 `dev` 的新提交不自动移动本轮候选。



快速反馈选择器已独立提交并推送 `78c7b81872a64e8cfaaca623bf0faa8c91c725b0`。原候选在 Python 3.11/3.13 各有 74 passed / 43 setup errors：需要应用服务器的浏览器用例被交给普通 pytest，登录夹具连接 localhost:8000 失败，未进入测试主体。只修正 ci-only/shared-only 快速分支漏用既有目标过滤器的问题；67 项选择器单测、格式、增量类型和全库债务通过，独立审查完成。完整 RC 的托管服务器、全部 UAT、无跳过和至少 20 项门槛不变。实际源码及失败原件见[专用说明](../testing/tui-rc-ci-selector-2026-10-19.md)和[证据索引](../testing/tui-rc-ci-selector-evidence-2026-10-19.json)，不构成最终候选 RC 通过。



该 SHA 的 Fast Feedback `39226273177`（含 Python 3.11/3.13）、Architecture `39226273166`、Consistency `39226273160` 和 Security `39226273158` 均已真实 success。Alpha 运维概览权限随后独立提交并推送 `3b11ed5703e4a9fce55e66ad0de92e92f02e9a05`：两项 staff-only 读取与可见性测试 2 passed，保留普通用户 403 和角色反例；格式、官方 inventory/catalog、两生产文件增量类型及全库债务、官方 TUI build/check 通过。parent 独立核对 127 个 runtime manifest 输入及其中 125 个未改输入，采用后共享官方 check 和两生产文件规模门禁通过；三项 JS 未纳入本批。原 DTO 断言失败、过期 manifest 和 CRLF 规范化过程均保留，见[权限说明](../testing/tui-rc-alpha-audience-2026-10-19.md)和[证据索引](../testing/tui-rc-alpha-audience-evidence-2026-10-19.json)。不同输入的局部结果不相加为最终 RC 资格。



随后 Alpha SHA 的 Fast Feedback `39230236531` 实际因一条旧 Node 断言失败（175 passed / 1 failed）：失败操作仍等待“读取完成”。修正既有 F6/F9 测试的这一处状态等待已独立提交并推送 `558982f121b489817405221f01f900c96e6d5835`；targeted 2 项及三个正式 Node 目录全部 176 项实际通过，0 failure/error/skip。原超时、F6 不重复请求、F9 展开及第二次提交的断言保留，生产源码未变；私有输入、原 CI 失败、错误的 driver 计数与独立 XML 复核均见[专用说明](../testing/tui-rc-node-f6-status-2026-10-19.md)及[证据索引](../testing/tui-rc-node-f6-status-evidence-2026-10-19.json)。



A 股在单独短窗提交并推送 `cfcc2f374ed520fe532d0271d865765c0bff9541`，仅为 model-history API 夹具及两份 compact 说明；没有纳入股票池运行时代码或投影。该批本地 55/3 项证据来自组合副本，不能当作纯提交的完整验证，最终 RC 的 API 回归仍需实际通过。共享 index 已空且外来文件/ITA 状态保留，窗口已明确交还本任务。



M5 run08 的缺确认失败源于 dashboard 链接参数未填入可见表单；r4 填写真实控件后，run09 已越过确认，但在原 60 秒完成断言处实际得到“操作未完成，请检查结果后重试”，最终 1 failed / 0 skipped。账户数仍为 6，唯一测试名称匹配 0；server 已清理。两个 POST 的传输 200 没有证明业务成功；本次没有捕获确认提交 envelope 或关闭 context 前的失败画面，不能声称直接观测到 503。只读查明该鲜库没有 runtime profile/创建配置 definition；另 canonical 创建事务明确仅支持 PostgreSQL，与正式 RC 浏览器套件的 SQLite 不兼容。该 UI create/delete 前置只存在于未提交私有候选，不是原参数化读取任务的职责。下一修订只提供生命周期受控的本人账户测试夹具，真实 UI 读取及所有权/清理断言保留；不种虚构配置、降级生产事务、改变 RC 后端，或把 ORM 测试行当作 canonical 创建、RawAudit 和 authority 证据。新候选尚待实际 QA 和独立复核。



M5 全模块 run10 已实际完成：14 项执行，10 passed / 4 failed / 0 skipped，另 2 项 live AI 按既定 marker 排除。四项失败分别为直接读取、带参数读取、基金确认操作和详情生命周期；保留原时限、原件和失败，不冻结为通过候选。wrapper/server/pytest 父子进程全部结束且 18770 无监听后，完整重型 QA 窗口已立即交还 A 股；本任务继续做有界的只读根因核查和精确补丁准备，不并行启动重型测试。



最终 clean 候选冻结后才运行完整 RC，并使用该 SHA 的独立 Publication PostgreSQL workflow artifact 及全新 S6 attempt；RC 内的 reusable publication job 不能替代 S6 要求的独立 workflow run ID。Owner 最新授权由代理直接创建测试 superuser，替代此前人工终端输入安排：在该 fresh attempt 的 disposable PostgreSQL 中创建并明确标记为测试身份，账号与凭据不纳入 Git；不为此修改生产账户。认证仍使用 active superuser 和 closed anonymous FD 3，口令不进入聊天、argv、环境、普通文件或日志。该测试身份不构成第二名人类复核，`production_manifest_review_satisfied=false` 保持不变。当前尚未创建该账户，也未执行全新 S6；需先完成实际隔离身份核验和创建/管道方案复核，不能把授权当作执行结果。所有前置通过后补全本轮具体部署方案供 Owner 确认。本轮未部署，未开始 14 天观察，TUI-02 未关闭。



测试身份方案的私有草稿已完成静态复核；首稿的 FD 3 生命周期问题已在第二版修正，首稿保留为失败历史。2026-10-19 11:02 UTC 在目标 Linux 宿主实际运行纯公开 sentinel 管道探针，确认子进程继承/readback、写端关闭后的 EOF、已占用 FD 3 拒绝且保留、可变缓冲清零均通过。该探针没有使用真实口令，也没有调用 Docker、Django、数据库、账户创建或 S6 runner。它只验证传递机制，不替代 fresh attempt 的 plan/receipt、容器/网络/数据库身份和 auth schema 核验；账号仍待 RC 通过及隔离库准备成功后创建，创建时不再要求 Owner 手输口令。



本轮追加实测：ReDoc 固定脚本版本后，新 HTML 资源契约 1 passed；现有 ReDoc 页面 case 经仓库标准 `pytest.ini` 和 live-server wrapper 复验 1 passed / 0 failures / 0 errors / 0 skipped。独立匿名浏览器采集 script/schema 均 200、`.redoc-wrap` 为 1、正文 601,706 字符，未捕获页面脚本错误或失败请求；已目视核对实际渲染截图。此前非标准 `-c pyproject.toml` 的一次 1 failed / 1 downstream browser setup error 原样保留，不能归因于单一配置差异，也不计作通过。修复尚未部署。



信号实际 DOM 已核对：资产类别为 6 个实际选项加 1 空提示，指标只有 1 空提示、0 个实际选项。隔离鲜库的 94 catalog / 0 MacroFact 与 published-only 查询行为吻合，缺的是可用的已发布指标数据，资产类别未丢失。后续 UI 合成数据 fixture 的 synthetic pointer 仅表示预配置测试数据；不验证或替代 macro activation、Account authority fence、RawAudit 批准及生产/UAT资格。



M5 原 provider 失败在同一临时密钥传入独立测试 server/pytest 后，未修改原 case 即 1 passed / 0 failures / 0 errors / 0 skipped。独立三用例读取诊断仍为 3 failed，全部保持原时限与断言；原首个详情的 5 秒等待本轮已越过，后续 Alpha 创建暴露同一旧文案断言。不得把这一局部进展拼成 M5 全绿。新版七路径候选格式、增量 mypy、全库债务及独立官方模块地图 build/check 均通过；共享投影未改写。H/I、其余结果契约及信号 fixture 继续分批验收，正式同候选 RC/S6 尚未开始。


## 8. 2026-10-20 候选 A3 失败与下一批收口范围

候选 `a3cc46bff47204b10385a0d427f9f660284cf8e7` 的固定标签 `tui02-rc-a3cc46bff472` 保持原样。正式 RC `39403771041` 已失败，不能用后续修复重标该结果；允许以其代码为基础产生新的候选。三类实际失败分别为：完整 PostgreSQL 套件内既有测试在事务外执行 `select_for_update()`；Python 3.11/3.13 Fast 的逐步骤数据库名断言过时；Nightly 的生命周期日志引用被业务测试 monkeypatch 的共享 `json.dumps`，引起日志异常和后续级联错误。Nightly 没有正常的最终 pytest 汇总或完整单测 JUnit，本次不能描述为 35 分钟超时。

A3 的独立 Publication PostgreSQL `39403765380`（job `118564606809`）实际通过：100 项、0 failure/error/skip，59 个必需身份及 5 份必需 XML 均存在；正式 RC 的 Required RC User Journeys 为 89 项通过、0 failure/error/skip。这些结果只属于 A3，不构成 RC 整体通过，也不能移作新 SHA 的资格。A3 尚未运行全新 S6；未来 S6 的 `github_run_id` 必须绑定新候选自己的独立 Publication PostgreSQL run，正式 RC run ID 另外记录。

下一批按事项分别提交：为既有锁查询补齐测试事务；修正 CI 逐步骤数据库身份断言；隔离生命周期日志的 JSON 序列化函数。前两项不改变业务事务或放宽断言，日志修复不改变测试选择、超时和覆盖率要求。CI 测试文件与外来七路径 WIP 重叠，Nightly 文件另有外来 PG 预检；只在 A 股明确交接源码及 Git 窗口后采用获准的单路径或两处日志改动，保护其余 WIP 和真实 ITA 状态，不整批暂存。

私有局部复验为 9 项 CI 测试加 1 项原风险业务单测通过；日志污染基线实际复现失败，修复后的聚焦探针通过，五项生命周期探针退出码与预期 `[0, 1, 1, 0, 0]` 一致。一次完整源码后置检查在原 110 秒上限终止，所属进程均结束；没有取得完整后置哈希证明，不能宣称全树后置核验通过。该私有检查不是新增正式发布门禁。完整 55 项 PostgreSQL 回归、新候选完整 RC 和全新 S6 仍待实际执行。

本段原件位于本机 Git 忽略目录 `.tmp/tui-rc4-followup/`：`a3-formal-rc-evidence-r1/terminal-audit.json`（SHA-256 `4738b4db040a2f69f1b1986372ecd6d57005f66f846ccdaf72c64b73daddf765`）、`a3-direct-pg-evidence-r1/qualification.json`（`7b586b19cc4a4926e3929260eb9a8b91bf4ea3741456a0da7121764b77b4ad7f`）、`a3-three-fix-local-qa-r1/handoff-receipt.json`（`e2c037dfc0c99e9e43d586bdbd62ea97ee6ffe60216aec88cc4665c311cf497f`）。这只是本机定位，未声称远端持有原件。

新候选冻结前纳入必要修复及本段说明；冻结后在同一不可变 SHA 上完成必需 CI、完整 RC（含完整单测、55 项 PG 和用户旅程）、独立 Publication PostgreSQL 和全新 S6，不拼接不同 SHA。测试 superuser 仅在成功准备的 fresh S6 隔离 PostgreSQL 内创建；不修改生产账户，口令不进入聊天、文件、日志、argv、环境或 Git，仍经闭合匿名 FD 3 传递。合成身份不代表第二名人类独立复核，`production_manifest_review_satisfied=false` 保持不变。

14 天观察固定同候选；每周开发、隔离 QA 和下一版构建继续，生产观察对象发生升级或紧急变更时按既有规则重置。低频任务仍按逐项验收、风险接受和独立复核处理。保留 Owner 对当前测试阶段不制作备份的选择，不据此改写第 6 节正式 Classic 退出所需的备份、回滚和最终签字要求。通过后先提交包含准确镜像、按执行顺序排列的迁移、认证修复、监控验收与回滚步骤的具体部署方案供 Owner 确认；本轮不部署、不生成 T0、不关闭 TUI-02。


## 9. 2026-10-20 候选 BF3 失败与后续独立修复

候选 `bf3e1d33f1a7c042c0be18cb9904f4e31fd4ed7c` 的标签 `tui02-rc-bf3e1d33f1a7` 保持原样。正式 RC `39423918977` 和累积范围的手动 Fast `39423907395` 均已实际失败；五组 push CI 的增量结果不能替代该完整 RC。BF3 的独立 Publication PostgreSQL `39423913267` 为 100 项通过、0 failure/error/skip，59 个必需身份及 5 份必需 XML 均核验；正式用户旅程为 89 项通过、0 failure/error/skip。这些只属于 BF3，不能移作下一 SHA 的资格。

本轮确认的阻断有三类。Fast 的 Python 3.11/3.13 在手动及正式 RC 中均为相同 5 failed / 5158 passed / 209 skipped：三项撤单失败由迁移测试未恢复最新 schema 引起，两项重置测试在进入主断言前先注入不完整成交回执。A 股已独立提交测试隔离与夹具顺序修复 `7336fed38c1e7a8aeda65f007a2f12ced51be1ad`，不放宽生产交易保护。Critical PostgreSQL 原事务清理组 55 项全部通过，但后续 982 个 current-data 节点在第二批因查询预算断言停止，所产 XML 为 48 passed / 1 failed；不能宣称全清单完成。测试将锁超时配置和共享 advisory lock 的控制 SELECT 计入业务查询。修复已独立提交 `897750c2e62ff6273051f7b2d60a408bf96fc6d7`，精确识别四条控制语句，保留其余直接 SELECT 总数 2、事实表和成员表各一次及 UPDATE 一次，SQLite 期望零控制语句。私有同源单项 SQLite 回归 1 passed，SQL 分类正反例通过；尚不代表 PostgreSQL 全门通过。

BF3 正式 RC 的 NoDB 实际为 120.47 秒，超过未改的 120 秒预算；同 SHA 的另外两次既有检查为 98.23 和 105.37 秒，选择集合与 12889 passed / 24 subtests passed 一致。这些对照不足以确定性能根因，不提高预算或重跑求绿。完整 Nightly 的单测阶段实际达到 35 分钟上限并中止，后续测试阶段未执行；生命周期记录的 21628 个收集项与已配对阶段不替代最终 pytest 汇总、覆盖率及 session-finish。热点静态分析确认完整清单存在重复构建；后续只考虑保留完整断言和独立反例的最小复用，必须先实测收益，不能提前宣称该超时已解决。

先完成必要修复和对应实测，再冻结全新不可变候选；在其同一 SHA 上重新完成必需 CI、完整 RC、独立 Publication PostgreSQL 及 fresh S6。测试 superuser 的自动创建授权保持，仅在该 fresh S6 disposable PostgreSQL 准备成功后执行，不再要求 Owner 输入口令；当前尚未创建。口令不写入 Git、文件、日志、argv、环境或聊天，合成身份不替代独立人类复核。仍先交付准确镜像、按执行顺序的迁移、认证及监控验收、回滚步骤供 Owner 确认；本轮不部署、不开始 T0、不关闭 TUI-02，14 天固定观察候选及低频逐项验收规则不变。

本机原件索引位于 Git 忽略目录 `.tmp/tui-rc4-followup/`：`bf3-fast-failure-evidence-r1/summary.json`（SHA-256 `27f8dd2a59a829b8947f7dac35238e87d0476452454ee66df7385b3035d7dcf8`）、`bf3-critical-pg-evidence-r1/receipt.json`（`0147f1fc19745f66fa9d573a39566dfe97413fd9329e374e36994ced7b8b0733`）、`bf3-nightly-evidence-r1/nightly-timing-analysis-r2.json`（`6b3c35bc9b701d7eae5f78380c51ca0a9684aa1270a66c6a82ca7db2068bb522`）、`bf3-pg-budget-local-qa-r1/receipt.json`（`88dde1d68204afdd1cf22f35c0b7c8d6ad29b7ca22f643e9cc9d8ba75519447a`）。这些是本机定位，不声称远端已持有原件；Nightly R1 的不可靠文本计数保留为历史，不作为依据。

清单复用的本机对照已实际完成：在 BF3 私有源码加独立查询预算 overlay 上，保持全部 9 个既有用例、分支覆盖率追踪和禁数据库 guard，按 A1/B1/B2/A2 顺序分别为 143.824/76.681/72.551/114.635 秒。四轮均为相同 9 个 JUnit 身份，9 passed / 0 failure/error/skip，退出码均为 0 且没有超时；基线均值 129.230 秒，候选均值 74.616 秒，本机减少 54.614 秒（约 42.3%）。修复仅让两个只读消费者复用一次真实仓库构建；独立源码移动与语义变化反例仍执行原三次构建，统一 CLI 门禁未改。对照阶段统一关闭重复报表生成以比较构建成本，正式 Nightly 的完整选择、三种覆盖率报告、覆盖率 ratchet 与 35 分钟门槛均不变。该本机收益不能投射为托管运行器的全量耗时，也不构成新候选 RC/S6 通过。对照后私有测试原像已恢复、CIM 确认所属进程为空；原件 `nightly-inventory-reuse-benchmark-r1/receipt.json` 的 SHA-256 为 `682708c691a40be37bd071a2e34e8b6dd0221ae1dbedb5bd9ca2784fb6506807`，四次日志、JUnit、覆盖率数据和哈希均保留在同一忽略目录。

## 10. 2026-10-20 候选 1be9 的正式 RC 失败与后续验证

候选 1be9cc15c48eed3636b471f6cae12aba6f8b3ce3（标签 tui02-rc-1be9cc15c48e）的正式 RC 39444763672 最终未通过。该 SHA 上的几项单独成功只绑定各自工作流，不能拼成完整 RC：

| 检查 | 运行 / 作业 | 实际结果 |
| --- | --- | --- |
| 手动 Fast | 39444746828 | Python 3.11 与 3.13 均为 5,163 passed、209 skipped、0 failure/error；NoDB pytest 72.70 秒、wrapper 82.34 秒。 |
| 独立 Publication PostgreSQL | 39444753800 / job 118703599577 | 100 cases 通过；59 个必需身份、5 份必需 XML 均核验。只证明该 SHA 的独立 PG 检查。 |
| 必需用户旅程 | job 118703625470 | 89 passed、2 deselected、0 failure/error/skip。 |
| Critical PostgreSQL | job 118703625852 | 五份 XML 合计 203 个 JUnit case：202 passed、1 failure、0 error/skip；其中 current-data.xml 仅运行 69 项（68 passed、1 failure），不是 982 节点全清单完成；失败测试尝试在 PostgreSQL wrapper 下连接 :memory:，psycopg 报数据库不存在。失败发生在 MigrationLoader / MigrationRecorder 检查阶段，早于迁移断言；这是隔离 SQLite migration fixture 与 PG 默认 backend 不匹配，不能记作迁移逻辑通过。 |
| Nightly full-unit | job 118703626059 | full-unit 进程以退出码 139 结束，没有最终 pytest summary 或完整 JUnit。15:32:55Z 的 faulthandler_timeout=30 诊断输出被截断在 File 行附近；根因未证实，不能推断全量测试已完成。 |
| Architecture layer guard | job 118703626294 | 作业取消，记录指向 checkout fetch 超过该 job 的时间上限；不构成检查通过。 |

Nightly 的后续私有诊断候选只把 full-unit 步骤的 faulthandler_timeout=30 改为 0，保留 35 分钟单测步骤上限、300 秒单例 timeout、完整测试选择、PYTHONFAULTHANDLER=1 和三种覆盖率报告。该单变量诊断尚未证明 segfault 根因或修复收益；必须在新冻结 SHA 上重新验收。首次 16:28 本机 harness 启动失败发生在测试断言前，随后修正并完成 16:40 本机定向复核；启动故障不计为测试断言失败，也不算 RC 通过。

2026-10-20 16:40 UTC（本地 10 月 21 日 00:40）的复核只验证私有来源 .tmp/qbf3-pg-r1（既有 bf3 源码加 query-budget overlay）中的 tests/unit/data_center/test_publication_evidence_migration.py 两个原测试，在 core.settings.critical_postgres_test 与 core.settings.development_sqlite 下各运行一次：两轮均为 2 passed、0 failure/error/skip，耗时分别 57.920 秒和 42.577 秒。测试文件前像为 156a38da73b7bb38b332c0c391ed876b7f00c70b08ba0b80a02223bed62f5189，定向 fixture after 为 c1687a94eb8d9b4171bb3cc792651a0e3453cd38933111304654479892def150。收据明确 native_postgresql_evidence=false，所以这不是原生 PostgreSQL 证明，也不是干净 1be9 全树或完整 RC 结果；它只说明该私有上下文中的两项 fixture 复核通过。16:28 启动失败后已修正的运行收据 SHA-256 为 a03ca4764fadc0ec11fcb1a58c0c827a88ebb1d10b994afe9390becf2311f6b5，独立回执复核 SHA-256 为 87bc6ff77ca686375467cb431a1922621b3eca8c9f1dbc230e0c6059955c27da。父代理确认所属进程族为空、源文件恢复到前像；这不扩大测试资格。

当前没有通过完整 RC 的新候选，也没有 fresh S6。后续修复须形成新的不可变 SHA，并在同一 SHA 上重新完成全部必需 CI、完整 RC、独立 Publication PostgreSQL 和 fresh S6；不得重用 1be9 的局部成功。继续遵守不部署、不生成 T0、暂不关闭 TUI-02 和 Owner 对当前测试阶段不制作备份的选择；第 6 节正式 Classic 退出所需备份、回滚和最终签字要求保持不变。达到资格后仍先把镜像、实际迁移顺序、兼容/回滚限制、监控和逐项验收步骤交 Owner 确认，未经确认不部署。
本段原件保存在本机 Git 忽略目录 `.tmp/tui-rc4-followup/`：正式 RC 汇总 `final-candidate-1be9cc15c48e/nightly-final-evidence-r1/rc-observation-summary.json`（SHA-256 `dc8429b2b87854cf5fa04c00b1797eccce0784dedcf079259598f117c5bc1cf2`）；本机两轮复核及独立审查位于 `1be9-legacy-migration-fixture-candidate-r1/qa-output/attempt-20261020T164000Z-bc41f662/`。这是本机原件索引，不声称远端已持有。

## 11. 2026-10-21 候选 9da 失败与下一批验证

不可变候选 9da00e86b3bbfc8de58e708c080888437eb81ba8（tui02-rc-9da00e86b3bb）正式 RC 39462393977 失败。Critical PostgreSQL 回归在 test_retention_member_evidence_failure_rolls_back_raw_delete 的 teardown/数据库 flush 中触发 Clock 权限代次单例行缺失；不是测试主体断言失败。Nightly full-unit 达到原 35 分钟步骤上限：收集 21,628 项，日志可见 21,625 passed、2 skipped，但没有最终 pytest summary 或 full-unit JUnit。生命周期记录的测试阶段进出均配对；最后 teardown 到步骤超时约 134 秒的空档只是诊断线索，不能证明 coverage 是根因，也不能从差额推断剩余项目状态。

同一 SHA 的 Fast、独立 Publication PostgreSQL 和 89 项 journey 有成功证据，但均不能抵消正式 RC 失败或移用于下一 SHA。9da 的两库局部复验（receipt 27206a…）在 PostgreSQL、SQLite 阶段各于 240 秒超时；只见迁移输出，没有 JUnit 或 pytest 结果。进程清理、源码恢复及源数据库前后不存在均有记录；不得据此声称 14 项通过或五次 flush 已验证。

两处测试模块导入既有 authority-generation flush fixture 已独立提交 `a4bf71241`；Nightly 诊断及既有 unit/component JUnit 输出已另行提交 `c2dcaab95`。诊断 payload manifest `3b5310e8…` 已通过独立静态复核；运行时 hook 探针尚未执行，新候选正式 CI 仍待固定 SHA 后验收，不构成通过资格。保留 35/25 分钟步骤预算、300 秒单例限制、完整选择和原有 skip 规则；不修改 trigger、flush helper 或 seed。现有同候选 CI 的对应节点预期 PG 为 13 passed/1 原有 skip、SQLite 为 12 passed/2 原有 skip，尚未观察；若 unit 失败导致 component 未执行，该组件仍属未验证。

新不可变 SHA 必须独立通过全部 CI、完整 RC 和 direct Publication PostgreSQL，之后才可准备 fresh S6。获授权的测试 superuser 只在该次 disposable PostgreSQL 中创建，凭据仅经内存→stdin→FD 3，不能进文件、日志、argv、环境或 Git；测试身份不代表独立人类复核，production_manifest_review_satisfied=false 保持不变。当前未建账户、未部署、未开始 T0，TUI-02 未关闭；本节仅补充 9da 状态，不替代 A1/5b31 历史失败记录；当前测试阶段免备份选择、14 天冻结和低频逐项验收规则不变，第 6 节正式退出所需备份/回滚条件仍保留。仍须先提交具体部署方案供 Owner 确认。


本节原件逐项索引位于本机 Git 忽略目录 `.tmp/tui-rc4-followup/9da-terminal-remediation-plan-appendix-r1/manifest-r2-corrected.json`（SHA-256 `5d3bcd9235c650b0930ffe79958977a936776e396d93b32e3a5ff8e7a9b1a267`）；其中包含各输入、运行结果、原件位置和摘要。本机原件未宣称已上传远端。

## 12. 2026-10-20 候选 E08 的正式 RC 失败与后续状态

候选 `e08dfa8e28c6bafcd615c6596ce9b032b8d677ff`（标签 `tui02-rc-e08dfa8e28c6`）没有取得完整 RC 资格。独立 user-journey 作业 `118848181644` 为 **89 passed / 0 failure / 0 error / 0 skipped**；独立 Publication PostgreSQL 作业 `118848137273` 的 8 份 XML 共 **100 个 testcase occurrences、92 个唯一身份、0 failure/error/skip**，其中政策要求的 59 个身份和 5 份必需 XML 均齐全。这些成功证据只属于 E08，不能抵消正式 RC 的失败。

同一 SHA 的手动 Full Fast 工作流 `39486483409` 为 success。独立复核确认 Python 3.11 和 3.13 两个作业各收集并输出 **5,455 个唯一用例身份：5,243 passed、212 skipped**。这份运行没有 JUnit 或 GitHub artifacts（artifact API 总数为 0），因此计数来自每项 console 输出，不称作 JUnit 结果。手动 NoDB 作业报告 **12,916 passed / 24 subtests passed**、pytest 用时 **73.53 秒**、suite wrapper **83.30 秒**。正式 RC 的 NoDB job `118848338268` 报告相同用例计数，但 wrapper 为 **124.62 秒**，超过既有 **120 秒**预算，故该必需 job 失败。

正式 RC 的 Critical PostgreSQL job `118848182099` 失败。迁移与前置步骤通过后，backfill/retention 阶段报告 100 passed、1 failure、2 teardown errors；日志显示 flush 守卫因默认 PostgreSQL 配置没有显式非空 `TEST.NAME` 而拒绝 teardown。现有私有接线候选只为两个既有步骤指定 `core.settings.critical_postgres_test` 和隔离测试库名 `test_agomtradepro_critical`。该候选的 manifest SHA-256 为 `53727ad17e055468b42813d1ba1f56209ddd426eff075b2bc1fa91029d2c38f8`，静态复核 SHA-256 为 `5a955d7fe38a892f95a45c9ce6feb078b20908a746785c01fa986ea797b8ec7f`；它仍是私有、未采用、未运行的配置草案，不构成验证结果。不得放宽 flush 守卫、trigger、测试选择或时限。

Nightly full-unit step 的配置上限仍为 **35 分钟**。该步骤于 `2026-10-20 20:09:43Z` 开始；截至 `20:25Z` 的快照，约运行 15 分钟，状态仍为 `in_progress`，尚无终态 summary。这个快照早于步骤上限，不能写成步骤已达到 35 分钟，也不能推断通过或失败。E08 已因其他必需正式 RC job 失败而不具备完整资格；Nightly 后续状态仍待实际终态证据。

本地 NoDB 调度 A/B 方案的独立静态审查为 **DEFERRED**：本地 Python/pytest 与 CI 版本不同，且本地缺少 `pytest-subtests`。不占用拟议的 780 秒窗口、不改变 `--dist`，也不根据这项本地方案决定 CI 默认值。

用户不额外制作备份的选择仅适用于本次测试与部署准备阶段，不取消正式 Classic 退出规范中既有的备份要求。当前不部署、不开始 T0、不关闭 TUI-02。后续修复必须形成新不可变候选，并重新完成其全部必需 CI、完整 RC、direct Publication PostgreSQL 和 fresh S6；S6 自动测试 superuser 只用于一次 disposable PostgreSQL rehearsal，随机口令经内存、stdin 和 FD 3 传递，不写入 Git、文件、日志、argv 或环境，也不代替人类独立复核。只有新候选与实际镜像、迁移顺序、兼容/回滚限制、停机和验收方案均可审查后，才交 Owner 最后确认。

本节完整原件和 SHA-256 索引仅在本机 `.tmp/tui-rc4-followup/e08-deployment-appendix-r2/manifest.json`，不声明远端已持有。此次仅有静态配置与源码字节核验，未运行新的 pytest、数据库回归或 S6。

**20:46Z 终态补记**：E08 正式 RC `39486503884` 与 Nightly job `118848182274` 均已 failure。Full Unit Tests 从 `20:09:43Z` 至 `20:44:55Z`，超过原 35 分钟步骤时限，后续测试步骤被跳过。Lifecycle 收集 21,674 项，setup/teardown 各 21,674、call 21,673，已记录的 hook enter/exit 配对；最后一个 teardown 于 `20:43:28Z` 正常结束。之后 coverage debug 有 combine/write 记录，但未观察到外层 `runtestloop_exit`、sessionfinish、terminal summary 或 unconfigure；质量制品没有 Nightly JUnit，不能据此声明完整通过数量或锁定超时根因。终态收据位于本机 `.tmp/tui-rc4-followup/final-candidate-e08dfa8e28c6/nightly-final-evidence-r1/final-observation.json`，SHA-256 `f4181bd920cc45bfe377fb93329344d5ba4c489c602cd8055af21391671ce215`。这次六行 PostgreSQL 配置接线仅修复已定位的隔离库前置缺失，未解决 NoDB 时限与 Nightly 收尾问题；新候选仍须实际通过全部门禁。

## 13. 2026-10-21 固定诊断的结果与资格边界

提交 `dc9227686341cf9b408dc3e524678e27b1e78e94` 是固定诊断输入，不是新的最终 RC 候选或资格标签。Push Fast run `39505159617` 只有 1 个变更文件；Fast 的 `logic_guardrails` 选择 8 个目标路径，Python 3.11 和 3.13 各为 74 passed。这是路径限定的 push 结果，不是累计 Manual Full Fast。

Nightly run `39505426996` 的 Full Unit 步骤于 22:27:48Z 开始，至 23:03:01Z 因原 35 分钟步骤上限终止，实际约 2,113 秒。21,713 项被收集；JSONL 中 setup/call/teardown 阶段的进入事件合计 65,138 次，退出事件合计 65,138 次。最后可见 teardown 为 23:02:50.252Z，末尾栈采样约在其后 10 秒显示主线程位于 pytest-cov 的 coverage summary/report/analysis 路径并执行 `ast.parse`，另一线程处于空闲 executor。未观察到 runtestloop exit、sessionfinish、unconfigure、Full Unit JUnit 或最终 pytest summary。这个采样只表明当时位置，不证明死锁、停滞根因或剩余测试结果。相关 artifact digest 为 `dfcaf1471e6884ab3b5bba986ca89b965d7c5bcc0604157c541e75752cc8dad9`。

该 Nightly 的 Critical Reliability PostgreSQL job `118913031657` 与独立 direct Publication PostgreSQL 是不同检查。按精确目标身份统计为 13 passed、1 个既有 SQLite-only skip；8 份 XML 合计 670 passed、1 skipped、0 failure/error，671 个 testcase occurrence、644 个唯一身份。另有 5 项 suite-level cleanup observations；它们与既有 55-node flush suite 分开记录，不从这些汇总推断 testcase 跨文件对应或因果关系。

Security run `39505159965` 失败：pip-audit 在 Pillow 12.3.0 上报告 8 项发现，报告列出的修复版本为 13.0.0。官方 PyPI 元数据显示，项目允许范围 `streamlit>=1.54.0` 内全部 16 个非撤回稳定版均要求 Pillow `<13`。当前官方依赖约束因此与所列修复版本冲突；不得忽略发现或假定降级 Streamlit 已安全。

第 12 节 E08 的正式 RC 失败及其 Nightly 收尾记录保持原样；本节不会替换或追认历史结果。当前没有完成资格的新冻结候选，没有创建 S6 账户、没有部署、没有开始 T0，也未关闭 TUI-02。后续必须在同一新冻结 SHA 上完成全部必需 CI、累计 Manual Full Fast、独立 direct Publication PostgreSQL、完整正式 RC 和 fresh S6。Nightly 的下一步应保留完整选集、覆盖率报告及验收门禁，量化 coverage 收尾成本、测试执行耗时和 runner 差异后再确定运行预算；本次栈采样不能作为 plugin 修复已证实的依据。
RC 通过后，fresh S6 可按用户本次授权在一次性测试 PostgreSQL 内自动创建随机 active superuser；口令只经内存、Docker stdin 与匿名 FD 3 传递，不写文件、环境变量、命令参数、日志、聊天或 Git。该合成账号的测试结果按测试证据处理，生产用户与 UAT 资格仍按原标准验收。

本机取证索引为 `.tmp/diagnostic-dc9227686341/nightly-final-evidence-r1/terminal-analysis-r2.json`（SHA-256 `2d8d901f56fc61335f03831df214c87d50bbc73aea9292e996c62bbee7a5faf4`），记录原始日志、ZIP 及生命周期文件的路径与校验值。完整副本保留在本机忽略目录，未提交 Git；对应官方运行见 [Nightly 39505426996](https://github.com/guiyinan/agomTradePro/actions/runs/39505426996)。


## 14. 2026-10-21 Research 收口与下一候选边界

固定诊断 `3b23636e2534d6901bd30107473cb9e1c8076718` 的 Nightly `39515132260` 中，Full Unit 已在 45 分钟预算内终态完成（21,711 passed、2 skipped）；Component 因 Research 子目录插件注册而收集失败。另一个 Critical PostgreSQL job 的 full-registry cleanup 步骤退出 139，未产该组 JUnit；用例身份及崩溃原因未证实，不能称为已定位的 teardown 故障。该问题仍须由适用的最终候选验证闭合。

R8 `3df3f7d45021a8bda4bba517dfb03558db68411c` 已修复 Security source guard。Research `23541c4f0474b0807cdf755189f9b895371e19ec` 已推送并独立复核，仅删除嵌套 conftest 的插件注册、在 V2 消费测试显式导入六个 fixture；业务及非 import AST 不变。私有 pytest 9.1.1 下 component 4,651 项、相邻 research/account 801 项收集通过，后者有一条 assert-rewrite warning；隔离 PostgreSQL 16.15 的 V2 目标实际 1 passed、0 failure/error/skip，测试后验空并停库。

235 的 push Fast `39537527106` 已成功，两 Python 版本各 313 passed、6 skipped，NoDB 为 12,916 passed、24 subtests passed；云端 V2 PG 目标实际跳过，不能当作 PG 执行。Architecture、Consistency、Engineering 成功。Security `39537527030` 失败：8 项均为 Pillow 12.3.0，报告修复版本为 13.0.0；gitleaks、Bandit、npm 通过。Streamlit 兼容范围决策和漏洞豁免均未获 Owner 新授权，不忽略发现或强装冲突组合。

A 股 W1 已提交并推送 `7e9ae20cc67bdc40ca29e405c5f2c0bee8775bbd`；后续按本计划文档更新→安全收口→不可变 SHA 冻结推进。W2 等后续开发不追入此候选，也不因此宣称 A 股完整能力通过。9 项外部未提交改动（其中含 CI/S6 脚本）仍归属不明，OBS 已确认非其持有；它们不算候选，也不作为冻结等待条件。正式 RC/S6 只从已提交固定源码构造。

显式 opt-in 的合成 Signal/M5 夹具可作消费者回归，不代表生产 UAT；当前不要求生产回填、真实交易或先完成 14 天观察。低频逐项验收、风险接受、独立复核及生产观察在后续获准部署阶段执行，每周开发和隔离 QA 可继续，观察候选保持冻结。最终同 SHA 用户旅程、完整回归、累计 Manual Full Fast、独立 direct Publication PostgreSQL、正式 RC、fresh S6 以及实际镜像、迁移执行顺序和兼容/恢复证据仍待完成。随机 active superuser 仅在 RC 通过后的 disposable S6 PG 中创建，凭据经内存→stdin→匿名 FD 3，不进入文件、环境、argv、日志、聊天或 Git。未部署、未开始 T0、TUI-02 未关闭；具体部署方案仍交 Owner 确认。

以下原件已复制到本机忽略的 `artifacts/` 并逐项校验，原临时副本保留，不宣称远端持有；各批次证据不转移为新 SHA 资格：

- Research 采用：`artifacts/tui02-research-235-20261021-r1/originals/tui-rc4-followup/research-r2-adoption-585-r1/postcommit-receipt.json`，SHA-256 `b37588c1766fa2423d4ca7f7ed762d6a164cd7d0e9c68d42e788d8b2a8649b02`。
- Research 回归：`artifacts/tui02-research-235-20261021-r1/originals/tui-rc4-followup/research-r2-adoption-585-r1/precommit-receipt.json`，SHA-256 `f450dfdb447347d96faeb053c425cf3991bc3a35217c2b58189c37d03943da97`。
- 235 Fast：`artifacts/tui02-research-235-20261021-r1/originals/tui-rc4-followup/research-r2-ci-235-r1/fast-terminal-summary.json`，SHA-256 `8e90524e8b03c5110da0241a1ab46ccc1789e0a36fcfabf1fd3ca2f6c43952a5`。
- 235 Security：`artifacts/tui02-research-235-20261021-r1/originals/tui-rc4-followup/research-r2-ci-235-r1/security-verified-summary.json`，SHA-256 `62734eb3053fbcab5fbc7c90c75666da545fbbbe6ee2ba527f884e828b3a6015`。
- 3b Nightly：`artifacts/tui02-research-235-20261021-r1/originals/diagnostic-3b23636e2534/nightly-terminal-evidence-r1/terminal-evidence-summary.json`，SHA-256 `d57a2e2f35e6e87d5659b4996273d3d059dbd4723317b82410ff9119bfa421cb`。
- 3b Critical PG：`artifacts/tui02-research-235-20261021-r1/originals/diagnostic-3b23636e2534/critical-pg-evidence-r1/independent-review.json`，SHA-256 `1d614d1e01499ca1ab2e6dd6f285d85bf5fe8d2a5754a6449f6522ee7618fa59`。
- 235 security jobs：`artifacts/tui02-research-235-20261021-r1/originals/tui-rc4-followup/research-r2-ci-235-r1/security-jobs.json`，SHA-256 `0515c171773c68709d4e7b12f93e8280d1e8316b4d3515b439e8d7f5564e1f9e`。

## 15. 2026-10-21 新范围授权与 Streamlit 等价验收

Owner 已明确批准“纳入退出范围，先补齐 TUI 验收”。这解决了第 14 节所记的兼容侧车范围待决问题；不表示接受漏洞豁免，也不批准部署。先补齐宏观四象限及真实源观测日、本人账户聚合资产历史和本人信号统计/最近已批准记录，再独立提交 Streamlit 源码、启动开关及无剩余调用方的依赖退出。保留数据 API、登录保护的 `/dashboard/` 入口和 Classic 兼容模板，本批不清理 Classic。

A 股已独立推送 W2a `54cd6b8d411ec6a8ca58424330e94a7971f4ff3e` 并交回 Source/Git 窗口；新有限候选显式以它为基点。其 Fast `39555434445` attempt 1 的 NoDB 所有断言通过，但 wrapper 超过原 120 秒预算；同 SHA、同选集、同预算的唯一 failed-job 重跑 attempt 2 成功。原失败保留，其余成功 job 沿用 attempt 1，不冒称全部重跑。W2b 继续为 A 股私有工作，不追入本批。

旧 `d7914d83c5afc99b085f321040bf1429db0841a7` 固定诊断 Nightly `39546102861` 已终态：Full Unit JUnit 为 21,727 个 `(classname, name)` 唯一用例、1 failure、0 error、2 skip；唯一失败为 `trade_repository.py` 169 行超过 150 行结构约束。后续 Component 步骤跳过。另一个 Critical PostgreSQL job 的 full-registry 55 项实际全通过、0 failure/error/skip，两项原生竞争场景各执行一次；不以此跨 SHA 宣称旧退出 139 原因已定位。并发保留组为 3 passed、1 个 SQLite-only 用例跳过。

同一 d791 的私有 Windows 完整用户旅程实际为 86 passed、3 setup errors、0 failure/skip（另有 2 deselected），不是全绿：一次缺少 pytest basetemp 的父目录；另两次由私有 harness 预建了日历 fixture 必须独占创建的目录。10,358 个源码文件后验哈希一致，服务端口已关闭。后续在新候选的全新隔离环境修正 harness 准备步骤；不改测试选择、权限、新鲜度、超时或通过规则，不复跑旧候选来伪装新候选资格。

上述 17 份原件的本机归档为 `artifacts/tui02-d791-diagnostic-20261021-r1/index.json`，SHA-256 `b027480a253bd97a6dde69b32105df8dabfb7a7ac5cbfb3f7c9e288968db57e5`；逐项哈希复核为 0 mismatch，原临时副本保留，不宣称远端持有。历史失败不改写，新 parity/退出批次仍须绑定最终同一干净 SHA 的完整回归、累计 Manual Full Fast、独立 Publication PostgreSQL、正式 RC 与全新 S6。测试账户、低频逐项验收、独立复核和观察仍遵守第 14 节；未部署、未启动 T0、TUI-02 未关闭。


## 16. 2026-10-21 可操作曲线与有限提交顺序

TUI 等价批次已推送 `26984881f25fa42ebd8d5b39fa111660b56c8d39`，显式百分比单位批次已推送 `7525c424193acd9a10c43250c84be8c88c6a7065`。269 的 push CI 五项成功，Security artifact 实际确认八项均为 Pillow 12.3.0，不能追认为安全通过；7525 的开发验证为 39 passed、浏览器新构建 3 passed、类型债务 0。原件及限制见[等价验收索引](../testing/tui-streamlit-parity-2026-10-21.md)。

后续真实浏览器检查发现沉浸式首页没有可达的组合区间输入：卡片“打开”只执行默认 ALL，动作栏已隐藏。这是迁移收口阻断，不用后台 API 或 metadata 检查代替用户操作。先独立修复卡片内的历史范围选择、面板更新和打开完整图表时保留已应用范围，再单独提交侧车退出。只让显式配置的 GET/read、无需确认的辅助图表使用安全 primary_selector，保留列表行为及写入/凭据隔离；不增加新页面、模式、接口或状态机。

剩余范围固定为当前操作修复与验收，以及随后 Streamlit 八个源码文件、旧启动开关和无保留调用的直接/传递依赖退出。两项已完成提交加上述两批构成四个有限 TUI 事项；不延伸到其他仪表盘业务、Prompt/Jinja 文案或 Classic 清理。测试专用 URLConf 继续验证保留的 Classic HTML、真实待执行 ORM 队列、告警和排名链接，生产 `/dashboard/` 改为受登录保护的 TUI 精确兼容跳转，既有 Classic 路由、模板和数据 API 继续保留。

A 股回报 W2b 原生 PostgreSQL 三分片 100+98+77 全部 passed，联合选集严格等于原 275；独立封档核对与本批操作修复的 commit/push 完成后，才可正式交出一次有界 Source/Git 窗口。仅接受该批已验收 W2b 三源及累计生成投影/限定文档；W2c 与后续扩展不进入该窗口。接回后显式登记实际返回 SHA 为新有限基点，再完成侧车退出；不得静默追动候选或把私有分片、269、7525 的证据拼接成最终发布资格。

依赖候选只从 pyproject 真源及官方投影脚本生成。Windows 解析曾错误移除 pywin32 marker，原失败候选保留但不采用；Linux Python 3.13 独立解析保留 128 个共同 pin 的版本，平台分支按上游依赖元数据解释，仍须正式安全审计及新环境回归。当前未采用退出锁、未部署或开始 T0，也未创建 S6 账户。所有批次完成后仍在同一干净不可变 SHA 上完成全部必需 CI、累计 Manual Full Fast、独立 Publication PostgreSQL、正式 RC 与 fresh S6，然后将具体镜像、迁移、回滚和逐项验收方案交 Owner 确认。14 天生产冻结、每周隔离开发/QA、低频逐项验收及独立人类复核规则不变。

## 17. 2026-10-22 侧车退出与最终候选前的窗口

可操作曲线修复已独立推送 `bba80735b71c013484b6048ebaf0e240d84f4811`。A 股随后按有限窗口完成 W2b 与等价时钟抽取，返回 `64f5255b86ed298af684d70d7d6eb85d0257f81c`。在 TUI 私有回归与依赖解析期间，双方又显式交接一次 W2c1 有限窗口；A 股仅提交并推送已验收的九路径补丁 `91d81fe8b82e9703d4330e8b460cf1bdba9092fe`，随后归还窗口。父代理独立核验提交、父提交、树、远端及九文件身份，38 个受保护路径、九项外部改动和索引均保持。当前 Source/Git/index 由 TUI 持有，以 91 为本批有限基点；A 股后续工作保持私有，最终候选冻结后不再追入其他开发。

已应用、尚未提交的退休补丁移除八个 Streamlit 文件、旧启动开关及两项直接依赖，保留数据 API、Classic 模板与其他路由；登录后的 `/dashboard/` 精确转入 TUI 总览。依赖文本已从 pyproject 真源通过官方脚本生成，生产锁尚未采用。原 97 项兼容回归的 94 passed、3 failed 记录保留；修复两项待处理队列合成夹具的所属账户关联、一项宏观合成夹具的真实发布指针，并纳入 19 项 Alpha 兼容入口回归后，新私有运行终态为 116 passed、0 failure/error/skip。父代理已逐项核对 JUnit 与收集身份、原失败节点和源码哈希；真实账户隔离、发布校验和业务断言未放宽。这是开发证据，不等同于最终 91 后继候选的同 SHA 资格。

兼容浏览器脚本同时补齐原有类型标注和页面初始化约束，四个修改的生产 Python 文件通过官方增量 mypy，新增及存量错误均为 0；该次全库默认债务检查也已终态通过，0 errors in 0 files，未修改基线。本机回归复核索引为 `.tmp/tui-rc4-followup/retirement-r4-parent-verification-r1.json`，SHA-256 `6997543d199fa0ca9545c82bb3ead15d4a346eca4cd55e829f3fe7ed9e2a2276`；原件仅在本机，不宣称远端已持有。

必要 API 修复独立成批：兼容 provider 状态路由传递其现有 DRF 元数据，并描述真实 `results` 响应；hedge 计算动作声明其已使用的请求 serializer。三个业务函数体未改，真实权限、限流及输入校验保留。全库类型门禁曾发现三个由第三方装饰器类型丢失引起的错误；R6 只在两个模块补本地 Protocol/cast 边界，保留原失败记录，不调整基线。修正后官方增量检查及全库默认债务检查均终态通过，0 errors；Black、isort、Ruff 及 Web→TUI inventory 检查通过。Windows 上五项 API 回归的全新 SQLite 迁移在首项 setup 达到原 300 秒限制，没有进入业务断言或产出 JUnit；不计为通过。现有 Push Fast 的 `logic_guardrails` 选择器保留两个直接修改的 API 测试文件，因此本批修复及投影独立提交，由既有双版本 Linux CI 执行回归；本地同五项 Linux Python 3.11 / 容器本地新库复验并行推进，保持选集、300 秒限制和运行准入夹具。两项运行均未有通过结论，开发提交不构成发布资格。

R6 的三份官方 OpenAPI 投影已重新生成并采用，语义一致且与 R5 输出逐字节相同；全部 1,440 个本地引用、响应及请求约束已核对。R1 到 R2 只有上述两接口所需的五处结构新增；相对历史投影的差异由 529 变为 536 个键值位置，其中含历史投影遗漏的已注册路径，不把这些计数当作新增业务缺陷数，也不据此追认全部历史业务变更。R6 生成索引为 `.tmp/tui-rc4-followup/official-eight-projections-base91-r1/official3schema-r3/reports/official3schema-final-manifest-r3.json`（SHA-256 `4988d714e9cb970ab917ceb4f06a551f959fe1ba0236422b471afa02f6744f04`）；父代理采用收据为 `.tmp/tui-rc4-followup/openapi-schema-r6-shared-adoption-r1/receipt.json`（`f6a338873aee4ba19ee193ccde4415956ac80b61e0f2548fb501150e1f924121`）。这些是开发阶段的本机证据，不构成同 SHA 的 RC/S6 资格。

Python 3.11.14 / Linux 私有离线锁解析已终态通过，候选锁 SHA-256 为 `f8175ef7fdf217306be3b7fae18a6e70bdc4f5cfd33c3463dd858a819ea1a825`，134 个固定版本均有已验证的官方缓存原件；尚未采用为生产锁。指定的 18 项升级全部匹配，Streamlit、Plotly 及不再需要的依赖退出。无新增忽略的原始审计退出 1，只报告 Twisted 26.4.0 的 `GHSA-8pqf-f4m5-798g`；沿用已提交的非暴露检查退出 0，不称为零漏洞。新隔离环境实际离线安装退出 0，134 个版本全部精确匹配，`pip check` 退出 0；原生 JS 探针因脚本错误未完成，原失败记录保留，修正后另验。原始审计与既有策略复核索引为 `.tmp/tui-rc4-followup/linux-lock-preflight-py311-cache-r3/parent-raw-audit-and-existing-policy-verification-r1.json`（SHA-256 `408eae97e311b760b228f697c7ce38b8bd652a0ea8572e8ac7f1ae91191b196b`）；安装原件为本机 `.tmp/tui-rc4-followup/lock-install-nativejs-qa-r2/reports/qa-result.json` (SHA-256 `567e37f6871e9a26ecfbbee8308d9a4b3f9094c14f0ae877d20f0e33d90efc96`)，其整体结果仍为 false。完整 QLib 镜像核验尚未执行。先前 Python 3.13 锁只作诊断，不用于生产构建。QLib 还会在基础锁之外引入依赖，因此基础锁安全检查不能替代最终镜像审计。完成有限修复、必要投影及本地验收后才形成最终不可变 SHA，并在该 SHA 上完成全部必需 CI、累计 Manual Full Fast、独立 Publication PostgreSQL、正式 RC 与 fresh S6。随后给 Owner 准确镜像、真实迁移顺序、认证验收及回滚方案确认。仍不部署、不生成 T0；14 天固定观察、每周隔离开发和低频逐项验收及独立复核规则保持。

## 18. 2026-10-22 API 回归与退出依赖的开发采用

API 与三份 OpenAPI 投影已独立推送 `f49bf850fa888d97e600b9b673fc760f1608803a`。其 Fast `39700649377` 的 Python 3.11、3.13 作业均实际完成，各为 4,344 passed、161 skipped；两份日志逐项确认五个待验 API 节点全部 passed。原件在本机 `.tmp/tui-rc4-followup/cloud-api-jobs-39700649377/`，对应 job `119568853721` 的日志 SHA-256 为 `5dc9a299fe3f1835c153535c1e57a420f06a2153104be88a02a0d3cb6ab85beb`，job `119568853752` 为 `23aebc0c3a00924c1fd2fbed1f270a5047693588fd0838360596732d75f813a8`。本地 Linux 复验在 360 秒总预算内未完成 pytest 初始化，退出 124、无 JUnit 或测试断言结果；不改变预算或把它追认为通过。f49 的 Fast 整体及 Consistency 均因同一生成清单过期而失败，其余 Security、Architecture、Engineering 和 direct Publication PostgreSQL 成功，不能称全部 CI 通过。

生成清单仅因 dashboard summary 文案变更而有一行引用需要更新；官方脚本针对 f49 的私有生成及检查均退出 0，6,070 条引用及其他所有区段不变。父代理独立比较后已提交 `1f278c56bd068eaccbff1d29420ee0b8a9168104`；该修正仍须在后继 SHA 上通过实际 CI。

退出批次将已验证的 134 项锁 `f8175ef7…a1a825` 逐字节采用为开发输入。另一次实际 venv 探针中，两种 MiniRacer 调用均返回 42，AkShare 导入通过；共享 Python 文件匹配 akracer 的 RECORD，实际 x86_64 原生库匹配 py-mini-racer 的 RECORD，不声称二者同名文件同时匹配两份 RECORD。父代理复核索引 `.tmp/tui-rc4-followup/lock-install-nativejs-qa-r2-runtime-probe-r1/reports/parent-runtime-verification-r1.json` 的 SHA-256 为 `738b14092ede04c07c28e7eaae201548a39fbbb0f5d66b9cb4b9212160aa14c2`，原 R2 整体 false 保留。第 17 节的 116 项兼容回归未配置逐项 300 秒限制，只保留为开发证据。

基础镜像实际还继承 pip 24.0、setuptools 79.0.1，额外 136 项完整原始审计报告八项发现：两者共七项可修复问题，以及原有 Twisted 无修复版本问题。原索引 `.tmp/tui-rc4-followup/linux-audit-installed-136-r1/final-audit-receipt-r1.json` 的 SHA-256 为 `4ed43835f22708eeab163db50015dd3bfb18f1d8c3048e5159d06270f6e688c7`，保留原失败结果。

退休批次已独立提交 `948430ac3bd53585f1eabb18afbc89dfbd05fd0f`，随后镜像安全补丁在 pyproject 的 `image-bootstrap` 可选组固定 pip 26.2.2、setuptools 83.0.0，普通应用依赖与 134 项锁不增加两者。两个生产 Dockerfile 从同一声明读取；默认离线模式不回退网络。运行层先卸载基础镜像继承的两项工具，再复制 builder，防止旧 dist-info 残留。私有隔离环境实际离线升级两项后，136 项精确匹配、`pip check`、两种原生 JS 调用与 AkShare 导入通过；完整无忽略审计只剩原 Twisted 发现，两项工具无剩余报告。索引 `.tmp/tui-rc4-followup/linux-audit-bootstrap-upgraded-136-r1/final-bootstrap-audit-receipt-r1.json` 的 SHA-256 为 `6620f61ce2c88bb9d9d31e4460115a162eb5454a4f59befea2858fb176c14e66`，父代理已独立复核原件哈希与实际安装/审计集合。

这不是从零构建完整 QLib 镜像的结果。冻结候选后，须验证真实最终镜像中的唯一工具版本、134 项锁是否保持、默认 QLib 导入、原生调用、完整依赖安全及启动行为，并在同一 SHA 上完成第 17 节全部门禁。累计 Fast/RC 沿用已验证祖先 `ecb59591e3696b89d0f66457a66993c07efe7e84` 作为 `base_ref`，不缩成最后一个提交。仍不部署、不创建 S6 账户、不启动 T0 或关闭 TUI-02。

## 19. 2026-10-22 RC 整改合批与 M1 用户闭环

固定候选 `465d1624a77a4e266540409593bc4ee019bd14ea` 的累计 Full Fast 与正式 RC 实际失败，原标签 `tui02-rc-465d1624a77a` 保留原结果。独立 Publication PostgreSQL 为 109 passed、6 deselected；它不能抵消 RC 失败。后续提交 `47c9b6badceedbc9798a98b184f53bd5829a5ab8` 仅刷新退出 Streamlit 后的架构生成投影，五项 push 工作流通过，尚不构成新的完整发布资格。

本轮按两个完整事项合批处理，先运行针对性回归，再短时占用共享 Git 窗口整合，不为每个小修复重复完整 RC 或制作一套文档、ZIP：

1. **测试隔离与启动注册**：SQLite 备份测试立即恢复同一 DATABASES 映射的原 ENGINE/NAME，避免后续事务清理访问临时备份源库；Equity 通过常规 Admin 自动发现入口转发唯一既有注册。早期费用 Admin URL 失败与后期数据库配置泄漏分别验收，不把此前通过的迁移测试写成失败。整合时从新父提交重建模块投影，保留已有数据库与权限守卫。
2. **TUI 完整任务契约**：按既有两阶段协议在静态编译时延后完整运行时图表 panel，运行时仍做严格验证；用官方构建器重新生成运行时清单。修正已过时的八 panel、Linux 依赖标记与 `/dashboard/` 跳转断言；等待实际页面就绪和信号创建成功结果。Beta 结果名称展示改用现有本地只读解析并支持代码回退；这条已确认的远程补名称路径尚未证明就是本轮卡住的根因。保留原 M5 业务断言、时限及完整选集，增加有上限且去敏的请求诊断；POSIX 自有服务线程采样只是尽力取证，不保证清理前一定产出。

M1 先验收普通用户在一个模拟账户上完成可读调仓计划，不等待完整 A 股平台建设或 TUI 最终观察退役结束。与 A 股后端对齐既有账户巡检入口及持久报告/建议契约；界面必须呈现有内容且可解释的数量、费用、现金和买卖依赖、来源时间与使用限制，未知或越权输入正确阻断。合成 fixture、Admin 访问和单纯 API 成功均不能代替这项普通用户动作；尚未完成实际验收时不得宣称 M1 通过。

独有源码、缓存和证据目录可并行轻量准备；重型数据库、浏览器、全量类型及镜像验证按资源排队，数据库、队列、端口与缓存隔离。共享源码、生成投影和 Git 只在协商窗口内短持；不覆盖 A 股或监控主线的未提交改动。独有副本针对性无数据库回归实际为 103 passed、0 failure/error/skip；Black、isort、Ruff 与官方 npm 构建/清单检查均为 0。三份 JS 生成内容仅有换行差异，清单内容哈希只改变 IA 输入；编译器与严格运行时契约回归通过。后续隔离数据库验证实际为备份 1 passed、原生 PostgreSQL 迁移业务守卫 1 skipped，早期 Admin/费用 7 passed；不得把 SQLite 上的跳过写成迁移业务通过。3 个生产文件增量类型与默认全库类型债务均为 0，官方架构/入口/模块投影及 Web 迁移清单均通过，两个 PID 测试数据库已清理。最初误传架构脚本参数的退出 2 保留，随后仅补跑正确官方静态检查，不重复或改写已有测试结果。本节候选尚未整合共享分支，不代表新 RC 资格；本地 Django 5.2.12 与最终锁定运行环境的差异仍由同候选 CI/S6 复核。

下一不可变候选保留累计基线 `ecb59591e3696b89d0f66457a66993c07efe7e84`，在同一 SHA 上实际通过必需 push CI、累计 Manual Full Fast、独立 Publication PostgreSQL 和完整正式 RC；其真实完整 QLib 镜像另验版本、导入、原生消费者和无过滤安全报告。通过后再运行 disposable PostgreSQL 的 fresh S6，测试口令仅经内存、stdin 与匿名 FD 3。最后提交包含镜像身份、当前 VPS/401 认证状态、迁移顺序、兼容回滚和验收动作的具体部署方案供 Owner 确认，当前不部署。

14 天生产观察候选保持固定，周度开发与隔离验收继续；低频任务逐项验收并由实际独立人员复核。`production_manifest_review_satisfied` 仍为 false，不开始 T0、不关闭 TUI-02。回滚按本轮独立业务提交处理，不能重置共享分支或跨 SHA 拼接成功结果。

本轮完整日志、JUnit 与候选源码仍保留在本机忽略目录，未声明已上传远端。无数据库验证索引 `.tmp/tui-rc4-followup/full-rc-diagnostic-work-r1/light-regression-r1/receipt.json` 的 SHA-256 为 `ecb70f2749ff095959a7570a1d27d67eba08b4fae06596fa10702fb1af27ee44`，JUnit SHA-256 为 `0e3a1bcbd355643ec479285480fd1078c7329bdd35677b4f6ebea1661282e90c`。465 终态索引为 `.tmp/tui-rc4-followup/final-candidate-465d1624a77a/ci-monitor-r1/final-receipt-r1.json`（SHA-256 `f2d59570175a55ebcc981a76caaa00261e3bbd7176f2699fa11232141dc7bac9`）。

两事项合批本机验证结论索引为 `.tmp/tui-rc4-followup/full-rc-diagnostic-work-r1/known-rc-fixes-validation-summary.json`（SHA-256 `72b136d7b33088339e4f35d7137d313e93f6384a76e5bc35227759ff8a464752`），包含每次真实输入、原始失败、修正命令、JUnit、版本与测试库清理状态；本节只在这些开发验证完成后补充文档结论，最终发布仍验证新的精确 SHA。

### 19.1 累计检查的格式兼容修正

候选 `6486369d12db11476e2785e1b79bb7418d98e465` 的五项常规 CI 通过；累计 Manual Full Fast `39745140913` 的增量检查实际失败：CI 使用 Black 26.10.1，本地原检查使用 26.3.1，三个 UAT 测试文件需重新格式化。独立 Publication PostgreSQL `39745309123` 通过，不替代该失败或正式 RC。原候选标签保留，不将后续修正算入原候选。

本次只调整这三个测试文件的换行和括号格式。父代理逐个核对 Git 原件、候选哈希及 AST 等价，保留 BOM 和 LF；使用精确候选配置及 Black 26.10.1 的三文件 CLI 检查实际通过。原累计 229 文件的同版本 Python API 复现恰好三处差异，替换后差异为零；这项结果明确为 API 检查，不宣称运行了 229 文件 CLI。生产代码和断言含义未变，本次无需数据库或生产增量类型检查。

本机原件索引 `.tmp/tui-rc4-followup/final-candidate-6486369d12db/format-fix/manifest.json` 的 SHA-256 为 `e569f614de3e61d726c3b34a3b792e4bdc6078a8cdd0d3ea83555c150a83cf2f`，同目录 `cli-three-receipt.json` 记录实际 CLI 退出 0。首次 BOM 解码失败和 CLI 配置预检拒绝均保留，未覆盖为成功。新提交仍需自己的累计验证；实际 M1、完整 RC、S6 和发布资格尚未因此通过。

### 19.2 服务端契约变化后的运行时清单修正

Calendar 提交 `ea49570f269cbc40bb34b002039ad3f19d2d8b95` 的自动 Fast `39802515256` 实际失败于 `Verify TUI Runtime bundles`：清单登记的 129 个文件中，仅本批修改的 `apps/terminal/interface/api_views.py` 哈希未同步。两项 Python 版本测试任务均通过，但不能抵消清单失败。该 SHA 的其余五组自动工作流成功仅属于原 SHA，不转记后续候选。

本次使用官方 `npm run build:tui` 重新生成，再运行 `npm run check:tui`，均退出 0；清单只改变来源提交、构建 ID 和一个输入哈希，三份 JS bundle 与父提交经 CRLF 规范化后相同。前端完整 184 项测试通过，无失败、跳过或取消。本地 Node 24.18.1、esbuild 0.25.12 与锁一致；新 SHA 的 Linux/Node 22 CI 仍须实际验证。另通过 stdlib `runpy` 执行既有纯清单契约断言，未加载 Django/数据库，不记作 pytest 运行。无生产 Python 改动，不重复数据库或类型回归。

本机精简索引 `.tmp/tui-rc4-followup/final-candidate-ea49570f269c/runtime-manifest-repair-r1.json` 的 SHA-256 为 `a91ce1840669a73e9b1c37ade1476d2c4571e30219322db8281daac7446453bb`，保留原失败日志、Node 测试日志、清单和受保护文件身份；原件未上传，不覆写原失败。

后续新 SHA 重新取得适用的自动 CI、累计 Manual Full Fast、独立 Publication PostgreSQL 和完整正式 RC。Publication 的 push 路径过滤不含本次清单文件，因此在新不可变标签上使用其既有手动入口运行完整契约，不拿旧 SHA 的成功补数。累计基线仍是 `ecb59591e3696b89d0f66457a66993c07efe7e84`。最终 ReDoc 实际渲染、完整 QLib 镜像、fresh S6、真实迁移顺序与兼容回滚仍待验证；测试 superuser 只在 RC 通过后的 disposable S6 中创建。当前不部署、不启动 T0、不关闭 TUI-02。


### 19.3 累计回归发现的巡检异常测试契约修正

固定候选 `24d4385e7b4f0b7bf929de5f4ee22f77853a2eb8` 的五组适用自动 CI 已通过，独立 Publication PostgreSQL `39811901134` 全部成功；其累计 Manual Full Fast `39811852588` 已在增量 Domain 覆盖阶段失败，不能取得发布资格。该阶段模拟交易覆盖率 97.09% 已达到既有 90% 要求，实际为 3185 passed、1 failed：旧测试直接调用巡检 `post()`，却用普通 `RuntimeError` 期待已知应用异常的 500 响应。另一个 Domain 分组为 5673 passed、14 subtests、覆盖率 94.37%。双 Python 运行尚未终态时不预报完整结果，原标签和失败日志保留。

本次只修正既有测试：以已导入的 `DataFetchError` 验证既有错误响应，保留 404/500 状态并补充响应体断言，另明确断言未知 `RuntimeError` 继续抛出。生产异常处理、权限、完整选集及覆盖率要求不变。私有目录中，原测试精确复现同一失败；修正后的整个模块 19 项通过，无失败、错误或跳过，Black、isort、Ruff 均退出 0。首轮驱动因插件导入前未配置 settings 而在收集前失败，原件保留，不算测试通过。此补丁没有生产 Python 改动，不重复生产类型或数据库回归。

本机原件目录 `.tmp/tui-rc4-followup/final-candidate-24d4385e7b4f/` 保留失败日志 `manual-full-fast-job-119940079667.log`（SHA-256 `eee2869b170f8e6a6da721469e887665ccb70fb9d8b962b57dd6f0bb8f519eb8`）、独立复核 `daily-inspection-failure-audit-r1.json`（`c4b8cb5eb1914722d3d8b3627cb5aea2078f6ea4aab5fc976f1678abb7d7a897`）和实际红绿验证 `daily-inspection-failure-patch-r1/qa-r2/receipt.json`（`d8ae3657c23cb99f94b9dbf1a8fc048eacacf5764eda8f553180a0e2377be1c8`）。审查报告内的 patch 摘要有旧换行口径；实际 patch 原件 SHA-256 为 `059d5ae25950f1594eefa23a3f904da5178ae83469aef1b288b842e61ee56550`，候选测试原件摘要已独立核对。

新候选仍从累计基线 `ecb59591e3696b89d0f66457a66993c07efe7e84` 完成同 SHA 的必需 CI、累计 Full Fast、独立 PostgreSQL、完整 RC 与 fresh S6；不沿用 24d 的成功替代新候选证据。A 股 M1 后续私有准备独立提交，不进入本次修复。最终 ReDoc 实际渲染、完整 QLib 镜像、迁移顺序及旧镜像兼容仍待实际验证。当前未创建 S6 测试账户、不部署、不启动 T0、不关闭 TUI-02；14 天同候选观察和低频任务逐项验收及独立复核规则保持。


### 19.4 研究场景日历输入适配与完整开发回归

`24d4385e7b4f0b7bf929de5f4ee22f77853a2eb8` 的累计 Full Fast 两个 Python 版本均因同一组 10 个研究场景失败：夹具仍绑定旧行情工厂，新日历只读装配没有取得明确的合成 session。原始结果保留；`01755a84c47020bc2ec4b7fa6923046e7c9eae08` 的五组自动 CI 通过，只属于该开发提交，不能替代修复后新候选的累计验证。

本批只适配三个测试支持文件和既有日历隔离单测：用原件及 SHA 验证后的合成 provider registry，在真实日历 loader 调用内提供三项明确测试配置；保留实际只读装配、路由校验、Domain 解析、来源时间、权限和未知故障阻断，并恢复缓存接口及退出清理。独立静态复核通过；同 CI 版本 Black 26.10.1、isort、Ruff 均退出 0。独立工作树的完整四文件选集实际 60 passed，无失败、错误或跳过，包含原 10 个研究场景；JUnit 与收集的 60 个唯一身份精确一致，耗时 401.34 秒，未超过 600 秒预算，四文件前后哈希相同，自有进程检查为空。首次驱动路径错误和两次主动中止均保留，不算验收通过。本批无生产源码、权限或业务规则改动；本地开发环境与最终锁定镜像的差异仍由发布验收覆盖。

本机精简索引 `.tmp/tui-rc4-followup/final-candidate-24d4385e7b4f/research-calendar-validation-index-r2.json` 的 SHA-256 为 `a0b1c95ab85f3d2197718c561bf13998d2fd54fb22adc8d95e2c3209c303fe22`，记录独立工作树原件位置、候选四文件、复核、失败记录、实际驱动、JUnit、源码及环境核查；原件未声明上传。完整 RC、ReDoc 实际渲染、完整 QLib 镜像、fresh S6、真实迁移顺序与旧镜像兼容仍待新候选验证，累计基线保持 `ecb59591e3696b89d0f66457a66993c07efe7e84`，不跨 SHA 拼接。当前未创建 S6 测试 superuser、不部署、不启动 T0、不关闭 TUI-02；14 天同候选观察及低频任务逐项验收和独立复核规则保持。

### 19.5 a395 正式 RC 旅程失败与测试修正候选

冻结候选 `a39595e46108a338dfdff132301073fd67a825cc` 的五组常规 CI、Publication PostgreSQL 和 Manual Full Fast Python 3.11/3.13 均通过。这些结果只适用于该 SHA，不能替代正式 RC。正式 RC run `39833661437` 的旅程 job `120016205726` 实际为 87 passed、2 failed、2 deselected，耗时 250.53 秒；完整资格尚未通过。

两项失败均定位到测试契约：信号创建测试在浏览器自动刷新后读取已失效的 response body；术语测试则要求兼容 `/dashboard/` 路由显示 Regime 和 Policy 两类专用词，而该路由已进入通用 TUI 首页。私有测试补丁对精确信号创建 URL 透传原始 POST：用 `route.fetch` 获取真实响应，在交给浏览器前保存响应字节，再以原响应完成 `route.fulfill`；不重发、不伪造响应，并保留 JSON 成功与实际卡片断言。术语断言保留首页契约，将 Regime 和 Policy 分别检查在各自业务屏幕。

此修正仅为两个 UAT 测试文件的私有候选，不改生产行为。最终 patch SHA 前缀为 `2f9a5d`；独立格式审阅 `310c595c`、样式检查 `324e8a`。当前最近的候选 RC 状态收据 `4cc2022b5afd8a1434fa946b92183786de0f2ab91e469d7179786d42b58fe008` 显示 16 个 job 成功、2 个仍活动，旅程失败仍未消除；不把活动 job 当作成功。

本机完整 89 项 QA preflight 在 20.89 秒被 M5 CI 与 GitHub Actions guard 正确阻断，未执行迁移或浏览器步骤。两项自有测试恢复为原有 owned 状态（`ownedalive=[]`）；receipt SHA 前缀 `e7af1864`。该 preflight 不是 89 项通过，也不授予候选资格。

下一步在固定的新不可变 tag 上由真实 GitHub Actions 重跑完整资格；不得伪造 CI 或拼接跨 SHA 结果。旧 `a395` tag 保留。本节不宣称部署、Production、S6、T0 或关闭资格；这些状态保持开放。

### 19.6 组件测试容量诊断候选

冻结候选 `8fa18fbf6159f6a9e03a7b817f9a2623e9c6da3a` 的五个普通 push 工作流共 16 个 job 均终态成功。该候选的 Manual Full Fast `39844399083` 五个必需 job 成功；独立 Publication PostgreSQL `39844528817` 也成功：九次 pytest 调用累计 109 passed、6 deselected；14 个证据文件包含 8 份 JUnit（100 个 testcase，均无失败/错误/跳过），SQLite 与 PostgreSQL 对账均为 291 行、579 个表名、0 项差异。这些结果绑定 8fa，不代表正式 RC 或发布资格。

旧候选 `a39595e46108a338dfdff132301073fd67a825cc` 的正式 RC `39833661437` 为 20 个 job 中 17 成功、3 失败（旅程、Nightly 回归及其 RC 汇总）。Nightly 的 Component Tests 在 25 分钟步骤上限处停止，最后进度约 87%；原步骤日志没有记录单项 assertion failure 或 pytest terminal summary，Component JUnit 未生成，因此不能据此判定具体测试失败。该运行只保留了约 87% 选择的结果，末尾约 13% 尚未验证。

本私有 CI 配置候选仅将该步骤上限由 25 分钟改为 35 分钟、`-q` 改为 `-vv` 并增加 60 秒 faulthandler；`tests/component/` 完整选集、每项 300 秒 thread timeout、20 项 durations、coverage 配置与 append/report、JUnit 路径及 Nightly job 的 180 分钟上限不变。按 25 分钟时约 87% 的进度外推，总时长约 29 分钟，35 分钟包含约 20% 余量；这是一次有界诊断试验，不是耗时预测的验证。若仍超时，不再凭外推继续抬高上限，应先依据新的完整日志定位。完整 RC 与新冻结候选资格仍待真实验证；本节不宣称 S6、T0、部署或关闭。

本机忽略目录证据：普通 push 摘要 `.tmp/tui-rc4-followup/final-candidate-8fa18fbf6159/ordinary-ci-readback-r1/ordinary-ci-readback-receipt-r1.json`（SHA-256 `bc2653ba83d6278e715931801b58de2f552c368c794c53d979afbfee25c03c5c`）；Manual Full Fast 回执 `.tmp/tui-rc4-followup/final-candidate-8fa18fbf6159/manual-final-readback-r1/manual-final-receipt-r1.json`（`b35150648f6a0254d7e77fb18b22f876d0a0f538894c698fcd68e78df36eaa8c`）；Publication PostgreSQL R2 回执 `.tmp/tui-rc4-followup/final-candidate-8fa18fbf6159/publication-pg-readback-r1/readback-receipt-r2.json`（`261c7a098933ffc8c7d83901475f99c56d0996950b18691e06ddb223fbde0821`）。旧 RC 终态回执 `.tmp/tui-rc4-followup/final-candidate-a39595e46108/formal-rc-terminal-readback-r2/readback-receipt.json`（`e24979a98fed6afdba03b407fbba215b33e4383d1be37107089ca466ab6fb08d`）及其中的 Component 日志 `nightly-component-step.log`（`49c3e68c537de2a15c09fe108036d86d5d891ddf239ee777328378c806a09c78`）绑定旧候选，不能转移为新候选资格。

### 19.7 PostgreSQL 原生崩溃定位与诊断退出

`cc4c62c3fdeaeac6f8b9ddaab828221648c0e31c` 的正式 RC `39864993619` 保留失败：组件步骤达到 35 分钟上限，Critical PostgreSQL 发生信号 11 崩溃，RC 汇总失败。旧候选及标签不重跑、不移动；诊断成功不追认为该 RC 通过。

首次诊断 `39911607937` 因缺少 GDB 在测试启动前失败。修复调试器安装后，新诊断 `39921980089` attempt 1 使用工作流 `ac18c87bdecf70184846376a6de2db45976f7c51`、被测源码 cc4，整体仍为 failure。两组的 Python 3.11.17、PostgreSQL 16.15、固定数据库镜像、197 项约束和 GDB 包版本及二进制哈希一致。30 秒定时输出组在 `faulthandler_thread → _Py_DumpTracebackThreads → PyCode_Addr2Line` 路径捕获 SIGSEGV，未生成 JUnit；定时输出关闭组实际 55 passed、0 failure/error/skip，55 次真实权限清理记录和两项原生并发测试完整，GDB、被调试进程及原官方校验器均退出 0，pytest 耗时 373.56 秒。这支持避开本次后台诊断输出的崩溃路径；不据此断言具体内存竞争机制，也不把其他平台的启动崩溃认定为同一原因。

本批最小修复只关闭 Nightly 六文件清理步骤的 `faulthandler_timeout`，保留 `PYTHONFAULTHANDLER=1`、每项 300 秒 thread timeout、10 分钟步骤上限、完整迁移、55 项选集、权限清理、原生并发及原官方校验器。另组移除 Publication 的临时诊断输入、分支与作业，恢复普通发布证据工作流；不增加诊断 dispatch，不升级解释器或业务依赖。采用时只整合本批所属差异，保留 A 股的工作区、索引及未提交补丁。

私有候选的两个选定配置合同节点通过，Actionlint 核心检查及两份测试的 Black、isort、Ruff 检查通过；这不是完整测试模块、数据库回归或修复后正式工作流通过。首轮合同检查的换行空白处理错误及修正后的结果保留为工具返回文本，未冒称原进程 stdout/stderr 字节。

组件 35 分钟超时仍未解决。模块内快速测试密码候选尚未采用，也没有运行对照通过证据。两次获准的本机隔离对照均保留失败：首轮在测试收集前被网络隔离检查阻断；修正测试控制器后，次轮原版 398 项断言通过，但启动或收集阶段的一次 socket.bind 被阻断，进程退出 1，整轮失败，候选未启动。现有记录没有该调用的地址或调用栈，不能归因为业务请求或外部联网。测试进程已闭合、源文件未变、资源已归还；不继续放宽网络隔离或重试。后续快速测试密码候选的采用和 Linux 正常 CI 实测须另行协调，保留真实用户、登录、路由、权限、事务和断言，不抬高预算。

本机原件索引为 `.tmp/tui-rc4-followup/diagnostic-run-ac18c87bdecf/receipt-final.json`（SHA-256 `8c86d58d9b4203607ccc5458e5f05de3357f9b5ec047c1e524dd4e666a5f91a6`），包括两组原件、环境与结果身份；父代理独立核验记录为同目录 `parent-terminal-review-r1.json`（`aa8da3c17d8fbf602d2290529137e0b18c6cbc917796b52be326424d69836b20`）。原件仅在本机忽略目录，不宣称远端已持有。

已知失败修复并实测后，再冻结一个干净、不可变的新候选，完成同 SHA 的适用 CI、累计 Full Fast、独立 Publication、完整 RC、fresh S6、ReDoc 实际渲染、最终 QLib 镜像及迁移与旧镜像兼容核验。具体部署方案随后交 Owner 确认；当前不部署、不创建 S6 账户、不开始 T0、不关闭 TUI-02。14 天同生产候选观察、每周隔离开发与低频逐项验收及独立复核规则保持。

### 19.8 静态读取契约的测试成本与 ReDoc 开发诊断

本批仅在 `tests/component/test_static_read_api_contracts.py` 的函数级自动 fixture 中，将快速测试密码算法置首并保留既有算法作为回退；真实测试用户、登录、路由、权限、事务、flush 与原断言不变。生产认证和密码配置不变。Windows 对照失败及候选未启动的历史保持；后续先在正常 Linux CI 实跑完整模块，记录实际耗时与逐项结果，再以最终同候选完整组件回归验证原 35 分钟上限，不能提前认定性能问题已解决。

开发候选 `5eb672ecc88733e241bc3ae91048d49b08d3967d` 的普通 Publication PostgreSQL `39937999479` 成功：8 份 JUnit、100 项测试、0 failure/error/skip，59 项必需契约全部观察到。本机索引 `.tmp/tui-rc4-followup/development-candidate-5eb672ecc887/ordinary-publication-r1/terminal-receipt.json`（SHA-256 `fb0ceff6b55dc6fe13a49ccc6d90e49b5e87ec6a98de43fe76c0a9d0aa1473fd`）；这是开发证据，不转移为后续候选的发布资格。

同一 5eb 的本机 ReDoc 诊断 R2 实际观察到页面、固定版本脚本及匿名 YAML/JSON schema 均返回 200，标题和接口内容可见；整体仍失败：隔离规则拦截了 urllib3 的本地 IPv6 探测和 ReDoc 品牌图片，且失败截图没有生成。两轮原件保留，累计耗时 77.011 秒，进程和端口均已闭合，源码与私有索引未变；不进行第三次本机启动。父审索引 `.tmp/tui-rc4-followup/redoc-5eb-preparation-r1/owned-runs/redoc-5eb-root-20261023-r2/parent-terminal-review.json`（SHA-256 `b4ecb31e0431a3cd3539cddfc9a0240bf8ca4d29e9dea31158edb3e8e2d4fe30`）仅在本机可用。后续受控浏览器验收须保留失败截图并证明完整通过，不能将局部渲染记录写成验收通过。

最终同候选 CI、完整 RC、fresh S6、最终镜像与迁移及旧镜像兼容仍须实际完成。具体部署方案再交 Owner 确认；当前不部署、不创建 S6 账户、不开始 T0、不关闭 TUI-02。

### 19.9 正式候选失败修复与 ReDoc 实际渲染验收

冻结候选 `d00150a825d43a579bd4453226eec9aaabec6d6b` 的累计 Full Fast `39949136627` 和正式 RC `39949149167` 均失败，独立 Publication PostgreSQL `39949143224` 成功。失败包括无数据库测试超过原 120 秒预算、交易详情名称读取触发外部行情链路、策略仓储文件超过结构上限，以及入口清单仍按旧别名数量断言。策略仓储已由 A 股独立拆分于 `7105f0781aec0b6e245741aa2f954a031746f6fb`；其余三组修复独立提交于 `ba2fe99cd56641dae4d671f1188673ea27018a06`，保留原预算、真实权限及发布边界。d001 不改签、不重跑来追认通过；其组件步骤未执行，原 35 分钟完整组件上限仍待新候选实测。开发提交及历史通过证据不能拼接为新候选资格。

本批仅加强既有 ReDoc 公共页面 UAT 用例，并随该测试更新本节：要求固定 ReDoc 2.5.4 脚本、同源 schema 均实际返回 200，正文、标题与接口路径可见；标题比较取 h1 的直接文本，兼容其另附的版本号。浏览器异常、控制台错误和失败请求继续阻断，不增加网络豁免、模拟响应、超时或工作流。第 19.8 节 Windows 诊断的局部渲染与整体失败保持，不进行第三次本机探针；实际渲染须由新最终候选的既有 Linux Chromium RC 旅程证明，静态复核不算验收通过。

完成有限修复后，固定同一干净不可变候选，实际完成适用 CI、以 `ecb59591e3696b89d0f66457a66993c07efe7e84` 为基线的累计 Full Fast、独立 Publication PostgreSQL、完整 RC、fresh S6、最终 QLib 镜像以及迁移顺序和旧镜像兼容核验。RC 通过后才创建一次性测试 superuser，口令仅在内存生成并经标准输入与匿名 FD 3 传递，不进入 Git、环境变量、参数、文件、日志或聊天。具体部署方案另交 Owner 确认；当前不部署、不开始 T0、不关闭 TUI-02。14 天固定生产候选观察、每周隔离开发/测试，以及低频任务逐项验收与独立复核规则保持。

### 19.10 无数据库快速测试预算整改

`9de01f53d72dffde24a3e33f7eff25b0ccf16abc` 的五项常规 CI、独立 Publication PostgreSQL `39989986213` 和 Linux RC 用户旅程已通过；旅程 JUnit 为 89 项通过、零失败/错误/跳过，其中唯一 ReDoc 用例实际通过。但累计 Full Fast `39989973933` 的无数据库套件虽有 13,172 项测试及 24 项子测试通过，wrapper 耗时 121.39 秒，超过原 120 秒上限，候选仍不合格。完整 RC 其余步骤在本批准备时尚未终态，保留各自身份与原始失败；不以同 SHA 的其他成功覆盖该失败，也不重跑旧候选碰运气。

本批只优化 owner 生命周期测试的准备：惰性构造一次有效密封证据图，每个 `_World` 深拷贝整图。生产服务、Domain 校验和权限规则不变；现有隔离测试加强第三个 World、时钟/payload/hash、内部别名及嵌套对象互不共享的核对。三个外部测试调用模块仍走正常导入，未改标记、测试数量、扫描范围或预算。

四个完整相关模块在本地基线和修改后均为 44 项通过、零失败/错误/跳过，pytest 阶段分别为 52.79 秒与 49.44 秒；此为本机诊断，不是 Linux 全套预算资格。Black、isort、Ruff 通过，原 Source/index/ITA 保全。原件追加至同一事项的本机归档 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`，本批采用时索引 SHA-256 为 `7a2c454fc250c3aabc7cc7eb1b0d7f31b26f7d0a374bfd934e78351d0d98b37c`；旧索引精确字节、失败记录和候选身份均保留，未上传原件。

该独立开发提交先由实际同 SHA 增量 CI 验证原 120 秒门槛。收齐旧 RC 的其余结果并修完已知问题后，再固定下一正式候选，执行同 SHA 累计 Full Fast、独立 Publication、完整 RC 与 fresh S6；历史局部通过不能拼接。生产 613 实际 M1、M2/M3、整单元与 Goal 继续开放，未执行 S6、账户创建、生产配置/账本写入、部署或 T0。


### 19.11 Python 3.13 累计回归超时与 TUI 用户测试准备优化

旧候选 `9de01f53d72dffde24a3e33f7eff25b0ccf16abc` 的累计 Full Fast `39989973933` 和正式 RC `39989996228`，其 Python 3.13 任务均在 `Run targeted pytest suite` 到约 99% 时触及整个 job 的 45 分钟上限，check-run 注记明确确认；它们没有完整 pytest 结论，后续布局和静态检查被跳过。超时发生在 pytest，不能写成 mypy 超时；该候选类型检查通过。两个取消日志分别绑定 job `120539052972` 和 `120539126201`，原失败不改写。旧 RC 的完整单元测试已实际成功，组件及后续步骤仍在继续；这不抵消取消项或此前 NoDB 的预算失败。

本批只优化 `tests/unit/test_tui_workbench.py` 的用户准备：模块内用当前默认算法生成一次有效密码编码，每个测试仍通过真实管理器创建独立普通用户或管理员并运行原开户信号，再只更新该用户的密码字段。没有修改密码算法配置、分享密码 helper、权限或测试选集。既有治理测试加强了真实密码校验、角色、不同主键和普通用户改密后管理员数据仍独立的断言。用户信号仅在首次创建时开户；已核对的账户来源代际触发器表不含 `auth_user`，不以此推定外部运行环境不存在额外扩展。

父代理先在原件上运行完整模块，再采用候选运行同一模块：两次都是同一组 371 个唯一用例，全部通过，无失败、错误或跳过。pytest 用时分别为 368.80 秒、227.15 秒，包含数据库初始化与环境冷热差异，不能将全部差值当作密码函数耗时，也不推定 Linux 45 分钟门禁已通过。旧 Linux 日志中的 355 个节点是另一环境的诊断记录，不与本地 371 项拼接。两轮均使用独立 SQLite 临时库，数据库与自有进程清理完成，Source 和完整索引不变。Black 26.10.1、isort、Ruff 实际通过；本批无生产 Python、Domain 或运行时输入改动，不新增生产类型、覆盖率或投影任务。

原件和对照索引在本机 `.tmp/ash03-py313-budget-root-840-r1/`；JUnit SHA-256 分别为 `0b2f38193eb157d034e66b19627598e26b348c9aab5f9b167bc1af4afdb4a956` 和 `066cc8bdd5d29b76c0af1f7caacf7d3a66e21446ddc24fede9f9440cec930367`。沿用同事项归档 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`，本次索引 SHA-256 为 `f388cc3d3c4ce08713d9aa4b4d4a05c72cbda71a0f6abc3e3414ee43bf5a0f2f`，203 条记录、172 个对象；旧 150 条原样保留，旧索引及取消原件、最初损坏的 patch 与修正报告均保留。原件仅在本机，不宣称已上传。

本批先独立开发提交并运行常规增量 CI。收齐旧 9de 剩余检查、处理全部已知失败后，再冻结下一正式候选，以同一新 SHA 实跑累计 Full Fast、独立 Publication、完整 RC 和 fresh S6；不跨 SHA 拼接、不放宽预算或减少测试。具体部署方案仍在资格齐备后交 Owner 确认。当前不部署、不创建 S6 账户、不启动 T0，不关闭实际 M1、TUI-02 或整单元。


### 19.12 完整组件回归的有界并行修复

旧候选 `9de01f53d72dffde24a3e33f7eff25b0ccf16abc` 的八项检查现已全部终态：六项成功、一项失败、一项取消。累计 Full Fast 的 NoDB 超时和 Python 3.13 job 取消保持；正式 RC `39989996228` 取消，其中 Nightly job `120539001713` 失败。完整单元测试为 22,178 passed、2 skipped、76 subtests；随后组件步骤收集 4,769 项，在原 35 分钟上限停止。原日志可见 4,320 passed、395 skipped，没有完整 pytest 结论；54 项没有完成记录，不能认定为从未开始。旧候选及失败原件保留，不移签、不重跑追认通过。

本批只改变组件测试基础设施及其直接合同：Nightly 完整 `tests/component/` 使用固定两个 worker、`load` 调度、禁止 worker 重启和共享 pytest cache；每项 300 秒 thread timeout、35 分钟步骤上限、完整迁移、覆盖率 append/report 与 JUnit 均保留。SQLite worker 在 pytest-django 原 fixture 完成后，仅将精确校验的本进程 PID/worker 测试路径恢复为已按 PID 隔离的路径；串行及 PostgreSQL 路径不变，两份既有权限清理保护器不改。新增桥接保留每个 worker 的全部 JUnit suite properties，包括同名重复记录，缺失或畸形输出阻断。另将一处收集时随机生成的 uppercase UUID 参数换成固定合法 uppercase UUID，保留原拒绝断言，消除真实并行收集不一致。

本机最终输入的两个完整单元模块为 48 项通过、零失败/错误/跳过；Black 26.10.1、isort、Ruff 通过。第一次并行诊断在测试准备期发生 Windows 原生访问冲突，零用例完成；原生根因未证实，不能等同于此前 Linux PostgreSQL 的信号 11。该失败与私有探针随后读取缺失 workeroutput 的次生错误均保留。只关闭组件步骤的 60 秒定时 traceback dump，仍保留 `PYTHONFAULTHANDLER=1` 及原测试超时和预算，并修正私有探针的崩溃输出读取。

随后在全新私有临时目录运行同三个完整组件模块：实际 pytest 退出 0，28 passed、1 个具有精确原因的 PostgreSQL 专用跳过，零失败/错误；pytest 465.00 秒，含收尾的控制器 485.386 秒，低于本机 600 秒诊断预算。两个 worker 的收集集合与顺序、独立 PID/数据库、全部 JUnit 用例及重复属性、原生并行覆盖率合并均已核对；成功轮数据库和自有进程清理完成。控制器原记录仍为 failed：它错误要求每个 worker 的外层清理记录非空，而既有内层保护器会先移除时钟表再委托外层。父代理根据未改动的两份保护器及原始非空内层记录修正私有校验，另存后验核对结果，没有重跑 pytest 或覆盖失败记录。此结果不证明原生崩溃根因，也不证明 Linux 完整组件已在 35 分钟内完成。

原件按同一事项合批追加至本机 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`，本批采用时索引 SHA-256 为 `8066ddece34afed81f24fae9ed7503c93b75616a417d892a417c74f3ba682a67`；此前 224 条记录及旧索引精确字节保留。归档包含不同输入下的真实失败、纠正报告及最终原件索引，完整 Source 副本和数据库文件不纳入；原件仅在本机可用。本批不修改生产 Python、Domain、依赖、模型或模块结构，不额外生成投影。

先将本事项独立提交并完成该 SHA 的适用常规 CI，再在已知失败修齐后冻结新正式候选，实跑同 SHA 的累计 Full Fast、独立 Publication PostgreSQL、完整 RC 与 fresh S6。生产账户 613 的真实 M1、M2/M3、TUI-02 和整单元仍开放；不以本机局部通过替代生产验收，不跨候选拼接资格。具体部署方案仍待资格齐备后交 Owner 确认，当前没有执行 S6、账户创建、生产配置或账本写入、部署及 T0。

### 19.13 当前市场状态接口测试的来源契约修正

正式候选 `aa06fe000885262ed3c1f8951de7f041aad81d8e` 的累计 Full Fast `40022678351` 和独立 Publication PostgreSQL `40022683832` 均成功；RC `40022689584` 失败，20 个 job 中 18 个成功、2 个失败。完整组件步骤实际为 4,362 passed、407 skipped、2 subtests，耗时 23 分 38 秒，低于原 35 分钟上限。API/迁移步骤同时存在一个接口失败和 35 分钟超时：收集 1,243 项，可见 1,209 passed、1 failed，33 项没有结果；后续 Nightly 步骤跳过，不能写成已验证。上述原件已保留于同一事项归档，不重跑或移动旧候选标签追认通过。

本机原版完整接口模块真实复现相同失败：13 passed、1 failed，pytest 208.99 秒；失败位于市场状态概览的 `available` 断言。旧测试只模拟 dashboard 和历史数据，遗漏当前来源结果；当前接口要求来源观测时间与合同一致、日期不晚于请求时点、fresh 且未受决策限制，并从该来源读取置信度和分布。本批仅补齐正向测试的当前来源契约，故意让 dashboard 的概率与当前来源不同，保留原有分布、动量和历史断言，并补充调用参数及 JSON 类型断言。生产接口、数据新鲜度和决策限制保持现有逻辑。

修正后在新建私有临时库中，完整接口模块与既有来源一致性/受限数据模块合计 17 项全部通过，零失败、错误或跳过；pytest 216.54 秒，含收尾的控制器 237.985 秒，低于本机 600 秒诊断上限。Black 26.10.1、isort、Ruff 通过；Source/index 保全及自有进程、临时库清理已核对。这仅证明本机测试修正，不代表 Linux 完整 API/迁移步骤预算资格。

原件按完整事项追加至本机 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`；本批采用时索引 SHA-256 为 `f825eb2e132b2fcac015595e58ae0e27a5916e64fc6cac76be95e2bc919f775e`。此前 609 条记录及旧索引精确字节保留；本机测试保护误拦 Windows 内部通信的两轮零用例环境失败、随后真实业务失败及修正后验证分别保留。原始采用脚本在写入测试后误比较了包含自有路径的快照而退出；已依据原版运行后的完整快照及原始 index 字节独立核对，仅自有测试改变，未回退或覆盖外来改动。完整日志和脚本不纳入 Git，原件仅在本机可用。

本批独立提交测试与本节说明，不修改生产 Python、模型、依赖、业务模块结构或生成投影。API/迁移测试预算修复另批处理，原完整选择、迁移和超时门槛不放宽。新正式候选仍须同 SHA 的适用 CI、累计 Full Fast、独立 Publication PostgreSQL、完整 RC 和 fresh S6；账户 613 的真实 M1、整单元、TUI-02 和生产资格仍开放。当前没有启动 S6、部署、T0、生产配置或账本写入。

### 19.14 API/迁移并行准备与确定性收集的开发增量

本批针对 aa06 正式 RC 的 API/迁移步骤超时准备固定两个 worker：保留完整 `tests/api/ tests/migrations/`、正常迁移、每项 300 秒超时、步骤 35 分钟上限及覆盖率 append/report，采用 load 调度、禁止 worker 重启、禁用共享 pytest cache，并将 JUnit 放入既有质量归档目录。本批只交付开发增量，尚未证明全量并行通过或 35 分钟问题解决。

组件既有 PID 数据库路径与 JUnit 属性转发收敛为同一测试支持模块，组件保留旧名称及同一函数对象；API/迁移步骤先加载 canonical `django` 插件，再加载支持插件，避免自动加载顺序覆盖同名 fixture。新工作流契约先在旧命令上真实失败。两份既有 SQLite 权限清理保护器不变。另发现账户 API 在收集参数时计算当前时间，独立进程因而生成不同 node ID；仅为未来成交时间负例固定 ID，并在执行时生成时间，三种无效输入及 HTTP 400、无交易记录断言不变。

实际证据：新增工作流契约在旧命令上单项失败；账户模块的两次原始收集各 68 项，仅位置 63 的时间参数 ID 不同。采用后两次收集仍各 68 项且完整列表一致，与原收集只改变该一项；这是独立 collect-only 进程对照，不是实际双 worker 全套回归。最终工作区的两个完整单元模块实际 50 passed、0 failed/error/skipped，控制器耗时 22.157 秒；Source、完整 index、隔离设置和进程清理均核对通过。首次单元执行本身也通过，但私有清理判据错误地重建了 53 项命令，使控制器判失败；原件保留，精确核对自有进程关闭后清理，修正该私有判据后在同一候选重跑通过。

53 项定向试跑失败：pytest 的 300 秒 thread 超时发生在正常 SQLite 建库迁移的外键约束检查，未产出 node ID receipt、JUnit 或 53 项结果；不能把它记为三项 API 断言失败或通过，不继续放宽本机 API 时限。

未完成的运行保留原件：Windows 双 worker 诊断收集 19 项后在完整测试库初始化期间退出，只有同轮 50 项单元契约通过，不能判为并行门通过；退出根因未确定。只读 WSL 启动探针未形成结果，已精确回收自有进程，未安装或重启环境。首次账户收集在 90 秒本机诊断预算耗尽、无 node ID；后续独立进程在 121.531/100.524 秒正常收集，说明首轮预算不足以覆盖该次正常启动，仍不能据此把某个依赖指认为根因。诊断扩时只用于本机收集，CI 原超时门槛不变。

六个 Python 文件的 Black 26.10.1、isort、Ruff 均实际通过；早期别名导入排序及私有候选格式检查失败原样保留。原件按实际候选/输入合批追加至本机同一事项索引 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`，索引 SHA-256 为 `0b55505cfb81e4fa8d1088733f82798968a8c47b9acb3d6d0fd31e0c5331eea9`；此前 688 条记录、541 个对象及旧索引原件精确保留。完整原件仅在本机可用。实际测试使用工作区中保留外来 PostgreSQL 步骤的工作流；仅自有 API/迁移步骤与交付版本逐字节对应，不宣称整份工作流字节相同。

前一提交 `76605405dcea5e2ed039c8531e5c52f3d63a728b` 的五项常规 CI 为四项成功、一项 Security Scan 失败，原因是 Twisted 26.4.0 的五条依赖告警。双版本定向测试与 NoDB 成功，实际跳过步骤仍记为跳过。安全依赖另批验证明确的预发布修复候选，不新增忽略。普通 push 不执行完整 Nightly；修齐已知失败后，仍须由同一候选的现有 Nightly/RC 入口实际覆盖全量 Component 与 API/Migration，正式发布另须满足同候选的全部发布契约，不能拼接不同候选的历史绿灯。

本批无生产 Python、模型或业务模块结构变化，不需要新增模型/模块投影。提交仅含七条自有代码路径及本节，外来工作区和 index 标志另行核对并保留。回滚以完整开发提交为单位，同时恢复组件入口、共享支持模块和工作流；无生产配置、数据库或交易写入。全量并行、完整 RC、fresh S6、部署方案确认、账户 613 真实 M1、整单元退出门及 Goal 均未因此完成。

### 19.15 安全依赖的原生 Linux 验证出口

安全扫描的 Twisted 26.4.0 五项发现保持失败，其中 HTTP 请求走私告警不能按未使用邮件或终端协议统一豁免。此前只读与私有诊断分别暴露 Windows overlay 模块来源不符、共享环境历史依赖冲突、WSL 探针超时和 Docker Linux 引擎未运行；交叉目标 uv 解析不是原生 Linux 锁。完整 134 项生产锁审计还发现 DRF 3.17.2 三项告警，单包 Twisted 审计成功不能代替全锁验证。原始失败保留，不重复该 Windows 环境诊断。独立复核还确认旧 IMAP 非暴露守卫遗漏生产 core 目录；本批将其纳入原扫描，并保留新增命中与缺根反例在修复前均错误放行的真实失败，修复后完整三模块单元验证通过。两条既有忽略不变，不把 HTTP 告警归入非暴露例外。

本批为既有 Security Scan 增加默认关闭、仅手动开启的独立 Ubuntu 24.04 / Python 3.11.14 验证任务，30 分钟总上限；原安全扫描、15 分钟审计上限、既有例外和摘要门保持。试验仅在 runner 临时目录以候选 Twisted TLS 26.10.0rc1（预发布）及 DRF 3.18.3 生成依赖输入，调用官方投影脚本和原生 pip-compile，其余 132 项版本、extras、平台标记及完整包集合必须保持。工具、审计和运行环境分离，不继承共享 site-packages，不读取生产配置或凭据，不修改 checkout 的依赖文件。

随后验证干净安装与 pip check、真实 Daphne/Channels 路由的 HTTP、HTTPS、WS、WSS 合成回显，以及覆盖全部 134 项且无跳过的原始安全审计；任一失败或进程清理未确认均不得视为通过。TLS 使用临时证书并保留验证；私钥不进入上传原件。候选锁、输入身份和实际日志作为准备原件留存，不自动写回仓库。私有纯单元及静态检查只证明验证工具的开发契约，不能代替该 Ubuntu 任务实际运行。

本批不采用新的依赖真源或生产锁，不新增发布资格报告或放宽门禁；准备产物不算正式 RC/S6 证据。原生结果独立复核后，依赖修复须在另一个完整事项中采用官方投影与锁，并通过真实相关回归及最终 QLib 镜像验证。修齐包括 A 股所属失败在内的已知问题后，双方明确有限基点，再冻结同一不可变候选完成全部发布检查和 fresh S6。具体部署方案仍交 Owner 确认；当前不部署、不创建 S6 账户、不开始 T0、不关闭 TUI-02。

采用父提交 `1195409f20374c5ec8b2dccd2ff32e22836ff043` 的同一七路径输入后，仓库路径下三模块实跑为 45 passed / 0 skipped（3.08 秒），Black、isort、默认 Ruff 均返回 0；两份脚本的官方增量 mypy 返回 0（14.682 秒，0 regression / 0 legacy）。默认全生产债务检查按约定上限在 240.501 秒超时，记录为未通过验证；只终止自有 Job 成员并确认全部结束，没有延长预算或重跑覆盖。完整债务门仍须由本批新提交的 CI 实际验证，不沿用父提交成功。前述私有失败与通过原件并入既有本机 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`（982 条记录 / 755 个唯一对象；索引 SHA-256 `89b649c41aceacda794ee3c1f33d7b795bf25cb98d9ec3b73fb986c01738a8c1`，Source QA receipt SHA-256 `141fb3e8025d9426b72443639b686ab0b805656666567e0f660b490ae1d582f7`）。归档仅本机持有；Ubuntu 实跑、依赖采用和正式候选资格均未由本地结果取得。

`04f7927e` 配置校验失败保留：自动 Security Scan `40158635733` 在服务端检查工作流文件时失败，未启动任何 job（check-runs 为空），尚未分发原生任务。新增 job.env 提前引用 runner.temp，违反 [GitHub 上下文可用位置](https://docs.github.com/en/actions/reference/workflows-and-actions/contexts#context-availability) 中的 job 环境限制；普通 YAML 解析不能代替该语义校验。本次窄修复移到执行步骤，用 RUNNER_TEMP 经 GITHUB_ENV 初始化 PREPARED，后续输入及上传路径保持一致。新增上下文反例真实 1 failed / 13 passed，修后完整契约模块 14 passed，Black/isort/Ruff 通过，独立只读复核通过；原件在同一准备目录 runner-context-fix-r1。04f 自身 CI 的完整生产债务步骤已真实成功，增量 application mypy 实际跳过（新增脚本已有本地官方检查），这些结果仅属于 04f，不能拼接为修复后 SHA 通过。本次未改生产 Python、依赖锁、既有安全例外或发布规则；服务端接受及原生实跑仍以新提交实际结果为准。

7d 原生实跑保留失败：run `40159459387` / job `121067767342` / artifact `12584649765` 固定来源 7d7678b5，真实原生锁仅变 Twisted 与 DRF，134 项干净安装、pip check、全锁审计（134/134、0 findings）成功；HTTP、HTTPS、WS 成功，WSS 以 TimeoutError 失败，服务与临时 TLS 材料均完成清理。候选锁 SHA-256 `837be2a9f234553e494f0b9f5334f5f68074f2e955e55bc2c28e69e6cbf59ea9`。首次报告没有保留超时消息和握手子阶段，尚不足以定位 TCP、TLS 或 WebSocket upgrade，不能据此改超时、放宽证书校验或采用依赖。7d 自动 Fast 的双 Python 各 88 passed、NoDB 79.68 秒与生产债务 0 只属于该 SHA，不算后续来源资格。

本次三路径仅增强失败观测：WSS 独立 DEBUG 日志记录连接、发送、接收与关闭边界和相对毫秒；临时流保持私有，最多读取 64 KiB，输出前去敏 challenge/key marker（包括截断边界）。异常消息每项最多 512 字符、主异常加最多三层 cause；日志保存失败、空或纯空白日志均不能通过。空日志反例真实 2 failed 后修正；完整私有单元 21 passed（0.31 秒），Black/isort/Ruff 和独立只读复核通过，官方增量 mypy 0 regression / 0 legacy（85.321 秒）。默认生产债务检查按约定在 240.458 秒超时，仅终止自有 Job 成员并确认全部退出，记录为未验证通过，不延长预算或覆盖失败；新提交仍需自身 CI 门禁。QA 原件 `wss-diagnostic-r1/qa-r3/receipt.json` SHA-256 `612f1d38730edc2f64dc2e74e2c1deb28641666ac680bba005372bec79736162`，完整原件继续并入前述同一业务索引。协议、TLS、既有时间限制和服务清理逻辑均保持；增加日志不代表已找到或修复 WSS 根因，新原生运行仍待实际执行。

最终 QLib 依赖图仍未取得资格：Docker 默认在基础锁之后无约束安装 pyqlib 0.9.7；基础锁 cryptography 50 与已有 ambient MLflow cryptography<47 的冲突证据尚未由 fresh final image 解析消除。必须检查最终包版本差异与 pip check，并验证最终 QLib 镜像，不能以本轮基础锁审计代替。仍未采用依赖、冻结正式候选、创建 S6 账户、部署、开始 T0 或关闭 TUI-02。

### 19.16 安全依赖采用候选与资格边界

本事项采用父提交固定为 `9c1c5e7968695c17b5a9a2ee0c5d463d82ddc85f`。其九项既有输入与 31501ef6 逐字节相同；测试清单的全部已提交输入与 7571b367 相同。退役后的测试清单由 7571b367 的精确已提交测试输入和官方 test_tier_inventory.py 生成：先字节级复现该基点，再仅删除两项临时测试重新生成；fast_files 完全不变。共享工作区未提交的其他测试没有进入生成输入。该生成投影作为本事项第十个路径同步交付。

本事项同时退役仅服务这次旧基线试验的手动输入、CI job、两份临时脚本和其对应测试；这些工具硬绑定旧 26.4.0 / 3.17.2 与 134 项锁，采用修复后不再是有效的当前入口。源码历史和全部失败/成功原件保留于 Git 与同一业务 CAS。原安全扫描、两条已有精确例外、core 在内的 IMAP 非暴露守卫及其测试全部保留；本次没有降低门槛或跳过正式验收。

基于 `31501ef6f3ebce7678f504d91f28e0ca82d33272` 的私有候选采用 DRF `3.18.3` 与 `Twisted[tls]==26.10.0rc1`；`requirements-prod.txt` 由该基点官方 `scripts/sync_dependency_projections.py` 生成，dev/ops 投影保持不变。`requirements-prod.lock` 原样取自 `native-315-r1` 原生工件，SHA-256 `837be2a9f234553e494f0b9f5334f5f68074f2e955e55bc2c28e69e6cbf59ea9`。私有 315 原生准备记录的四协议合成 ASGI 检查及 134 项锁审计 0 findings 仅是准备证据（不验证项目应用、认证或数据库），不等于正式验收。

7d 原生候选的 WSS 超时仍未定位；本候选不据此放宽 timeout、证书校验或协议断言。PyPI 元数据显示 PyQLib 0.9.7 依赖无版本上限的 `mlflow`；MLflow 3.17.2 要求 `cryptography>=43.0.0,<51`，当前锁定的 50 满足该范围，`mlflow-skinny` 3.17.2 自身未声明 cryptography 依赖。因此旧 ambient MLflow `<47` 不能单独证明最新 QLib 依赖图与 cryptography 50 冲突；该判断仍需真实最终镜像验证（[PyQLib 0.9.7 metadata](https://pypi.org/pypi/pyqlib/0.9.7/json)、[MLflow 3.17.2 metadata](https://pypi.org/pypi/mlflow/3.17.2/json)、[mlflow-skinny 3.17.2 metadata](https://pypi.org/pypi/mlflow-skinny/3.17.2/json)）。

本节记录开发依赖采用的范围与输入，不构成发布资格。最终 QLib 镜像的完整解析、安装、`pip check` 与全环境安全审计仍待实际运行；所有 CI、RC 与 fresh S6 必须绑定同一最终 SHA 并真实通过。当前未部署，未取得正式发布资格。

开发验证失败时按完整安全事项回滚开发提交，恢复的旧依赖仍带已知安全发现，不因此取得生产资格。生产回滚仅能使用已证明兼容新 schema 的旧镜像/release；本次依赖事项没有数据库迁移或生产写入。


### 19.17 当前候选终态与有限整改批次

安全依赖采用提交 `261ff1d0b6d4c56a0702b066c1ba95527707960e` 的七项适用常规 CI 全部成功，才冻结不可变标签 `tui02-rc-261ff1d0b6d4`。同标签累计 Full Fast `40168349354`、独立 Publication PostgreSQL `40168351382`、完整 RC `40168353303` 现已全部终态：独立 Publication 成功，另外两项失败。实际 Detect 日志确认累计基点 `ecb59591e3696b89d0f66457a66993c07efe7e84` 与相同的 257 个有序目标，不缩小范围、不移动旧标签或重跑追认旧失败。

Full Fast Python 3.11 的完整 pytest 为 14 failed、14,344 passed、410 skipped、2 subtests passed，耗时 2,266.18 秒。两份 Python 3.13 日志均已到 100% 并有同样的失败/通过/跳过统计，pytest 分别为 2,441.09 秒和 2,427.16 秒；GitHub 明确以整个 job 的 45 分钟上限取消它们，后续检查跳过。测试失败与外层超时分别保留，不能写成 mypy 超时或整项成功。RC Python 3.11 的本次日志读取为空，保留该读取失败；不把另一 job 的计数借给它。

14 个已确认 pytest 失败中，12 个来自共享市场夹具（2 API、4 browser、6 owner），另两个分别是映射 collection GET 的参数分派和 quote repository 的 254 行结构预算。Nightly、CI 用户旅程与 Critical PostgreSQL 的已完成失败也在该夹具的 required-catalog 检查处退出。源码核对发现 fixture 把四类合同均锁为 1.0/1.0，而治理真源中 quote snapshot 已是 2.0/2.0；日志的直接错误是缺少 required catalog，版本原因来自同 SHA 源码与投影对照。

本次仅同步测试夹具逐数据集精确版本：quote 2.0/2.0，price/valuation/financial 保持各自 1.0/1.0，四类必需集合及 policy 版本不变。投影选择和 active-row 回读使用同一精确比较；typed quote 显式携带 v2，缺失 `change_pct` 保留 `None`，不构造行情值或放宽 freshness。既有 catalog 单测补充真实投影、旧 v1 拒绝与 nullable percent 断言。

本机准备期的行尾预检、Black 和插件启动失败以及 full-migration 局部超时均保留；没有把这些失败写成通过。正确插件配置先完成 9 项 collection-only，再以 fresh test DB 运行相同 9 项当前模型回归。首次 NoMigrations 缺少标准 authority-generation singleton，原 flush guard 因而阻断清理，后续失败保留。最终 fresh 轮在测试前调用原 `0065_account_authority_generation.seed_generation_row`，校验 PID/数据库路径、空表、原模型及 `(1,0)` 单行；不关闭或修改 flush guard、不授予 owner 权限、不续用旧失败数据库。

最终这轮真实为 9 passed、0 failed/error/skipped（pytest 31.71 秒、含启动与收尾 55.038 秒），JUnit 与全部 phase 记录已核对，自有进程终态、无遗留测试库、外网请求为零。Black/isort/Ruff 已通过；官方 test-tier check 在独立静态轮 14.877 秒返回 0，生成投影未变化。测试使用本机既有 Django 5.2.12 / DRF 3.16.1 环境，未安装或修改共享依赖；这只证明当前模型下的 fixture/API/owner 局部语义，不代替锁定依赖下的新 SHA CI、FullMigration、PostgreSQL、浏览器或 S6 资格。

剩余整改限定为四个事项，代码、直接测试、必要官方投影与本节说明按事项独立提交：本次 fixture 精确版本；映射 collection POST/detail GET 方法分离并验证不支持方法的 JSON 405；quote ORM 映射职责提取并保持 200 行结构门槛；复用既有双 worker 隔离契约评估累计 Fast 的预算。后两项不得以提高门槛、减少目标、忽略失败或共享数据库实现。双 worker 仍须真实验证收集一致性、独立 PID 数据库和总 job 耗时，不能仅按理论加速报修复。

A 股确认这些必要已知修复优先形成 261 父链，未验收的 R4 新费用功能继续私有准备，不纳入有限 TUI 候选。各事项实际采用后核对完整输入，再固定下一 SHA，实跑同候选累计 Full Fast、独立 Publication、完整 RC；完整 RC 通过后才启动 fresh S6 与已批准的隔离测试 superuser。最终 QLib 镜像的完整环境审计、迁移及旧镜像兼容仍待真实证据。原件继续合批存于本机 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`，不声称远端持有本机原件。

本批不改变生产代码、运行配置、依赖、模型或业务模块结构，不增加生产写入或交易资格。具体部署方案在全部资格齐备后交 Owner 确认；当前未部署、未创建 S6 测试账户、未启动观察 T0，不关闭生产 M1、TUI-02 或整单元。已批准的 14 天生产冻结、低频逐项验收和独立复核保持；每周开发/预发布节奏不占用生产冻结观察对象。

### 19.18 映射 collection/detail 方法分派整改

本事项基于 `ceb1d615ba94227f19afbf79bd655dc342ba5af6`，将同一 APIView 中签名不兼容的 collection POST 与 UUID detail GET 分为两个视图。路径、写入用例、权限、解析器、JSON renderer 和业务响应保持；管理员误用 collection GET/HEAD 或 detail POST 得到 JSON Content-Type 的 405 与精确 Allow，不再因缺失或多余 UUID 参数产生 500。既有 API 模块同时实测 HEAD/OPTIONS、不支持方法不调用 writer，保留普通用户拒绝、重放和版本冲突断言。原 static GET 参数节点在 collection 不再声明 get 后不再收集；直接 API 405 断言与完整 static-read 模块替代精确旧节点的 not-found，不能把未收集写成通过。

OpenAPI 三产物由官方命令、生产锁所定 `drf-spectacular 0.29.0` 的私有导入层生成；精确对照只移除两个不支持操作，其余 paths、所有 components 以及保留 POST/GET 的操作结构不变。开发生成器 0.30 在同一基点另产生五个 RSS blank-URI 描述差异，已实测并单独保留，没有纳入本事项。module map 官方生成与检查通过且字节不变；Data Center 入口清单必须由同一最终私有输入正式生成并检查，不能手改目标类名。

本机干净 Python 3.13.5 / Django 5.2.18 / DRF 3.18.3 的完整 API、static GET、文档对齐为 412 passed；当前模型测试不替代完整迁移或 PostgreSQL。新增私有时钟 bootstrap 曾误用于没有数据库标记的独立 SDK 套件，原 guard 正确阻断 Source DB 身份，未访问游标；该诊断包装器错误与早前 240 秒部分运行保留，完整 MCP 必须按无额外时钟初始化的标准 DB blocker 路径独立重跑。不得从部分运行补齐一个通过结论。

类型检查区分三种问题：旧正式 Python 3.13 CI 在 pytest 后耗尽 45 分钟 job 时限；本机 latest NumPy 2.5.4（Requires-Python >=3.12）的类型语法不符合项目 mypy 3.11 目标；默认全生产检查的本地 240 秒预算未完成。使用生产锁 NumPy 2.4.2 的完整私有 wheel 层后，两文件官方增量 mypy 为 0 regression / 0 legacy（124.43 秒），没有放宽目标、ignore 或债务基线。全量检查的失败与后续同 mode cache 复核各留原件，不能将环境错配写成源码回归或以局部成功代替全量资格；`silent` 与 `skip` 会影响 mypy 缓存有效性这一机制也不单独证明超时根因。

本事项按代码、直接测试、四份实际变化的官方投影和本节说明合批；实际候选路径、哈希、独立完整模块结果、生成检查和全部失败原件纳入同一业务的本机 CAS 索引 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`，不声称远端持有或取得发布资格。A 股新功能仍在有限 TUI 修复之后整合；四组已知必要修复完成后统一推送，再以同一新候选执行完整累计 Fast、独立 PostgreSQL、完整 RC 及其通过后的 fresh S6。当前不部署、不创建 S6 账户、不启动 T0、不关闭 TUI-02。

### 19.19 Quote 仓储职责拆分与源证据回归

本事项将 quote ORM 行与 Domain 实体之间的转换提取为独立 Infrastructure mapper，仓储继续负责原查询、排序、自然键、版本与 Publication 引用；两个文件分别受原 200 个非空行结构门约束，不扩大 repository owner 允许列表。QMT bridge 行情读取同步复用公开 mapper，保留原绑定权限、源时间过滤和过期数据拒绝；完整既有 QMT 集成模块与真实本地 HTTP 往返纳入同批回归。读取保留源 snapshot_at、独立 fetched_at、nullable 数值、精确 Decimal 涨跌幅及其合同证据，不以读取时刻刷新历史事实。批量写入在任何 ORM 行构造前完成全批涨跌幅存储精度检查；非法或非有限存储数值、非 mapping extra 明确拒绝，不静默替换为零或空对象。

直接回归覆盖完整仓储结构、quote 涨跌幅合同、真实数据库的最新观测选择、Publication candidate、引用后不可变版本和发布往返。多资产最新读取先核对原始结果数量与资产集合，再建字典，避免重复行被折叠掩盖；较旧源观测即使较晚抓取也不能取代较新观测。current-data 合同检查和对应单测、两个生产文件的官方增量 mypy 及全生产债务检查均属本事项验收范围；类型目标、债务基线和 freshness 规则不放宽。三条既有当前数据合同只同步 source_files 与 marker 的实现归属，合同规则、阈值和必需测试保持。新 mapper 所需 module map 及其余实际变化的投影只采用官方生成器产物。

本机诊断使用隔离当前模型数据库与原 0065 authority-generation seed，保留原 flush guard；不把它作为完整迁移、PostgreSQL、浏览器或发布资格。每轮真实输入、命令、退出结果、失败原件、清理和独立复核记录合批保存在同一事项的本机索引 artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json，不能跨输入拼接通过，也不宣称远端持有本机原件。有限 TUI 修复收齐后统一推送，再冻结新正式 SHA；同候选完整 CI、累计 Full Fast、独立 Publication、完整 RC 通过后才执行 fresh S6、最终 QLib 镜像及迁移与旧镜像兼容核验。当前不部署、不创建 S6 账户、不开始观察 T0、不关闭 TUI-02；具体部署方案仍交 Owner 确认。

### 19.20 累计 Fast 的有界双 worker 与类型边界验收

旧 261 候选的 Python 3.13 失败发生在 targeted pytest 已有完整统计后耗尽整个 job 的 45 分钟预算，不能写成 mypy 超时。Fast 的完整有序 selector、Python 3.11/3.13 矩阵、完整迁移和原 45 分钟上限保持；本事项仅将 targeted pytest 改为固定两个 worker、load 调度、禁止 worker 重启和共享 pytest cache，并显式加载既有 Django/API worker bridge，不增加过滤条件或 JUnit 配置。

原精确 PID/worker 后缀与源库别名校验保持。重复 fixture 层使用同一 Config 的不可变 token，只接受原 source NAME 或已绑定的 PID test NAME；后者必须同时核对 default connection alias、settings_dict 对象身份和实际 test DB 名，再通过原 strict validator 重验副本。新增私有 Protocol 仅描述 Django 实现存在而 django-stubs 缺失的命名方法；运行时字符串与路径检查、异常阻断、串行和 PostgreSQL 行为不变，不引入 ignore 或调整债务基线。

本机 r2 混跑的 6 passed/2 setup errors、r3 的 52 passed/2 test-fixture failures 及 1 个真实 stub 类型错误均保留。最终同一 r5 包实跑两个完整单元模块 54 passed、相同 8 个双 worker 混合节点全部通过、官方 helper 增量 mypy 为 0 regression/0 legacy；pytest 分别 1.51 秒和 169.47 秒，含准备与关闭的整轮为 393.830 秒，小于 450 秒窗口。已核对两 worker 同序收集、独立 PID 数据库、原 0065 seed/flush guard、重复 fixture 与真实 post-setup transition。自有进程终态、私有源码恢复、Source/index/14 个外来文件保全、无 Source DB，Python 隔离层未记录外网尝试；独立原件复核及失败/成功输入继续保存在同一业务本机 CAS 索引。

本地类型检查还区分 latest NumPy 2.5.4 类型语法与项目 mypy 3.11 目标错配，以及全生产检查的本机 240 秒预算未完成。采用生产锁 NumPy 2.4.2 完整私有导入层后，前批默认全生产检查真实通过且无类型错误，用时 173.915 秒；增量 silent 与全量 skip 缓存分开。宿主两个物理核心的逻辑掩码为 3 和 12，协调测试使用 mask1 与 mask4，避免共享同一物理核心。环境、缓存和资源均有变化，不能将耗时差归为单一根因；本事项没有提高类型目标、时间上限或债务基线。

以上为本机当前模型诊断，不代表 Linux 完整 selector 已在 45 分钟内通过；正式资格仍由全部有限修复之后同一新 SHA 的适用 CI、累计 Full Fast、独立 Publication、完整 RC 和其通过后的 fresh S6 证明。每轮原件、候选身份和哈希追加至 artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json，不跨包拼接、不移动旧标签追认。当前不部署、不创建 S6 账户、不开始 T0、不关闭 TUI-02；最终 QLib 镜像与迁移、旧镜像兼容核验及具体部署方案确认仍须完成。

### 19.21 Fast Feedback 启动与无数据库预算的有界修复

开发提交 ac9fb782484325eb35a66881e09f6de72ea6cfc2 的七个 push 工作流现已全部终态，共 18 个 job：六个工作流成功，CI Fast Feedback 40196945913 失败。Fast 的 test-scope 检测及增量和全生产 mypy 门通过；Python 3.11 与 3.13 两个矩阵 job 均在测试启动时因 ModuleNotFoundError: tests.support 失败。No-database TDD job 的 pytest 报告 13,349 passed 与 24 个 subtests，用时 114.05 秒；包含外层启动和收尾的 wrapper 用时 125.72 秒，超过既有 120 秒预算。该结果既不是完整 Fast 通过，也不是类型检查失败。运行元数据、job 明细、Fast 完整日志和 Publication artifact 保存在本机忽略目录 .tmp/tui-rc4-followup/development-candidate-ac9fb7824843/ordinary-ci-terminal-r1/，并登记在同一事项的本机 CAS 索引中。

本事项计划仅修正 pytest 模块启动方式并为 No-database 测试设置固定四个 xdist worker、--dist=load、--max-worker-restart=0 和 -p no:cacheprovider。原完整目标集合、根测试夹具、inventory 生成与检查、guard 契约及 120 秒 wrapper 门槛保持；不增加 skip、ignore、-k 筛选或跳过迁移。GitHub 官方 runner 规格说明中，公开仓库的标准 ubuntu-latest / ubuntu-24.04 runner 为 4 CPU、16 GB RAM、14 GB SSD；私有仓库规格不同。仓库当前为公开仓库，因此四 worker 与其公布的硬件规格相符，但实际运行时间仍须由新候选 CI 实测，不能据规格推定加速或修复已完成。（GitHub-hosted runners reference: https://docs.github.com/en/actions/reference/runners/github-hosted-runners，2026-10-25 核对。）

本事项将修复与本节说明合批提交；ac9fb… 仍是保留失败的父候选。提交后须在实际新 SHA 上确认双 Python 矩阵的 tests.support 导入恢复、完整测试目标无遗漏、原 inventory/guard 检查仍通过，并实测 No-database wrapper 不超过 120 秒；同一 SHA 的增量与全生产 mypy、其余适用工作流也须通过。若仍失败，保留原始结果并针对实际原因继续诊断，不抬高预算、不缩减测试集合。此次 ordinary CI 结论不构成完整 RC、S6 或发布资格；当前未部署、未创建 S6 账户、未开始观察 T0。

R3 的聚焦 workflow 合同测试为 3 passed（0.24 秒），Ruff、Black --check 和 isort --check-only 也通过；这些本地结果不证明 Linux runner 的实际耗时。

### 19.22 旧候选终态核对与 M1 开发整合（2026-10-27）

旧 `ee63f20200e4fe22a972215f3c602cf5df777e51` 的七条工作流全部终态，六条成功、Fast `40336313060` 失败。两 Python 矩阵是相同的 32 个失败节点，各为 3,016 passed、219 skipped、4 subtests passed；Python 3.11 用时 728.84 秒，3.13 用时 1,066.87 秒。这是实际测试失败，不能称为类型超时，也不能机械相加成 64 种缺陷。质量作业成功；NoDB 虽有 13,556 passed、24 subtests passed，wrapper 138.24 秒仍超过原 120 秒预算。六个失败模块的迁移、真实账户读取、PostgreSQL 准入及旧 CAS 调用分别交 A 股按共同根因整改；现有 500 项通过不覆盖这 32 项。

迁移节点已由独立提交 `ec816ed37d9dc0749beff912ecc908566cfc90c1` 修正测试的四处 `unapply(parent_state)` 调用，未改 0040 生产迁移。原 Source 在同一 120 秒预算内复现 SQLite drop-column 错误，修复后单节点通过，实际执行两轮 0040 往返及证据/水印拒绝逆向断言；总用时分别 54.226、82.721 秒。该验证使用独立 current-model SQLite 的 `--nomigrations` 初始夹具，不称全库 cold、PostgreSQL 或 RC 通过。Native 输入已固定为 `ff91` pack 与本批 14 份 overlay，本地 HEAD 此次前进不改其生产或被测文件；归还窗口时逐项 raw/canonical 核对保持一致。后续开发事项分别正式提交，已知回归及性能事项修齐后批推触发真实 CI，不用 skip-ci 或移动旧标签。

随后 `6304dfb4d8c749941b1c9501fc11b2455e7e2f39` 在两个测试模块修正快照与原子写入契约，75 项通过；名为 `legacy-guard-green.junit.xml` 的旧原件实际是 28 failed、47 passed，真实 GREEN 为 `legacy-guard-isolated-attempt-r1.junit.xml`，不能凭文件名判通过。`e28552612ebe4575f5558c6037cbd1c875b846c4` 将自动交易故障注入到真实持仓 ORM 插入点，观测原子块内已有交易后出错，再验证交易、持仓和账户全回滚，模块 3 项通过。以上均为独立 current-model SQLite 开发回归；旧 32 项中 30 项对应的修复已正式落地，剩余真实账户历史读取和 PG-only 路由仍须各自过门，不借用 TUI 原生结果。

旧 `261ff1d0` 的 Python 3.13 取消发生在 pytest 的 45 分钟 job 上限；双 worker 修复已在开发分支，原失败保留。本机 240 秒全量 mypy 未完成与后来的 173.915 秒通过使用不同输入，不能据此宣称同输入超时已修复。生产锁 NumPy、mypy 目标及 silent/skip 缓存模式必须明确；不抬时间预算、类型目标或债务基线。只作 QA 的 `41234126` / run `40337655385` 已终态失败：Python 3.13 的 775 项和类型门通过，Python 3.11 仅权限夹具失败；该 SHA 的 NoDB 102.16 秒不覆盖 `ee63`，其七个未采用性能路径仍按独立开发事项处理。

本批从正式 `ff91e8749c89e8fac66311816e7508fdffb6c291` 整合账户调仓预览与风险发布/撤销支持动作，保持一个主任务、原会话认证、确认和审计，不扩展 UUID task scope。真实 `run_action` 反例证明：路径参数被剥离后撤销回执无法匹配；另有顶层成功掩盖详情阻断、发布 partial 丢失。修正只将原绑定参数用于撤销投影，并精确保留两个 M1 动作的业务结果，执行 endpoint 和 reason-only 撤销 body 不变。98 项本地定向测试覆盖成功、partial、错账户/版本、缺回执字段、HTTP 403/500 和 owner blocked/failed；独立只读复核确认修正及 14 份 raw/canonical 输入。原 4 项和 1 项失败保留，不算作通过。

权限夹具使用 Django 原 `create_permissions` 重建 Account 标准权限，再严格查询并只授予原 `change_transactionmodel`；新增真实数据库反例删除该权限后检查标准重建、staff 非 superuser 和唯一授权。不改生产权限，不跳过 CSRF、归属或账本断言。原生验证仍须在独立 fresh 数据库中单 worker 先运行受限 available_apps 的费用节点，再运行该反例；原浏览器节点还须后续同候选 CI 验证。

本批开发验证输入固定在本机 `.tmp/tui-rc4-followup/m1-tui-integration-r1/source-inputs-verified-r4.json`（SHA-256 `c62b1ee72dbb7a295decfa2ff69eda136c8cde98b87db7b68d7f3e1b35a7bf9f`）。原件和每轮真实结果由同目录 `verification-index.json` 汇总，并追加到既有 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`；这些忽略目录原件不随 Git 交付。官方 runtime build/check、Node 6 项、409 条静态 source 契约、模块地图、架构和循环依赖、格式检查已通过。test-tier 在 HEAD 测试树加本批三个测试路径上使用官方生成器，排除两个外来 WIP 测试，避免误提交其投影。开发门禁齐备后独立提交，其他事项的完整发布资格不阻止本批落地。

原生 `m1-tui-integration-dev-20261027-r2` 保留总体 failed：cold migration、graph/clone、7 文件增量 mypy、全生产债务均通过，类型两阶段分别 86.321、301.451 秒；精确权限顺序两节点 2 passed、0 failed/error/skipped（111.799 秒）。随后中间 cleanup 的命令名称未触发既有 `M1_DB` 注入，实际未删测试库，严格重 clone 拒绝，TUI 三模块未启动。最终使用正确名称清理测试库与全部本次资源，Source/生产身份不变。只沿同一固定输入和原资源剩余预算补未执行的 TUI 部分，不重跑类型与权限、不将总体失败改为成功。权限这一独立事项已于 `93bdb3c8a02bb208337735bfa1e7a7ffa5ea3a8c` 正式提交，文件 canonical SHA-256 `eed690f34e627abdeb8c8a6ef76fd359ddc2dd3d00ab891e96ee392f104f0546` 与 R2 输入一致；原浏览器节点仍待后续同候选 CI。

补跑 `m1-tui-integration-dev-20261027-r3` 仅运行同 `ff91` pack / verified-r4 的剩余 TUI 部分，3 个完整模块共 469 passed、0 failed/error/skipped（161.491 秒），整轮 711.151 秒，17:27:31Z 完成且全部本次资源清理、生产及 shared Source 身份不变。R2 summary SHA-256 `3a2a068bfb43a6e35f7366081ff01f9dd4d6c08d5eb7cc5484ab036c7317918a`、R3 summary SHA-256 `f58263804c42642b09dfe406cb0ecde3b29377f3bc95af75ad3a185f03b2720e` 分别保留；两次是同一精确开发输入的不同实际阶段，不跨候选拼接或回写 R2 失败。最终 Git 提交只采用本批 7 个生产、2 个测试、3 份官方投影及本节说明；A 股新的 history 生产改动和 CI 测试仍不在此批，其自身类型/PG 资格另验。CI 新测试未正式提交前，不写入本批 test-tier 投影。

此固定输入是开发验证输入，尚非最终发布候选。旧结果及已知失败收齐并修齐后，才冻结新干净 SHA，完成同候选累计 Full Fast、独立 Publication PostgreSQL、完整 RC 及其通过后的 fresh S6。真实来源过期限制 M1 普通用户非空验收，不能用 fixtures 或降低 freshness 替代。当前未部署、未创建 S6 superuser、未启动 T0，不关闭 TUI-02；具体部署方案仍待全部前置通过后交 Owner 确认。每周开发及隔离预发布与固定生产候选的 14 天观察分别安排，低频任务仍逐项验收和独立复核。

### 19.23 已知 NoDB 预算失败的七路径整改（2026-10-27）

此事项针对 `ee63` / Fast `40336313060` 的 138.24 秒 wrapper 失败，门槛仍为 120 秒。正式 `447fe2f2` 尚未运行新的预算验收；旧 QA `41234126` 的 102.16 秒只绑定其旧 SHA/选集。整改仅采用已复核的两份 Account legacy Domain、两份对应测试、Celery AST 契约测试、Fast workflow 及 worker 契约测试七路径，不采用 C1 其它代码、旧治理或分支状态，不新增模型、Vn 或权限能力。

两份 Domain 复用已正式存在的 `validation_graph` helper：成功校验缓存仅在一次 ContextVar 图操作内有效，异常不缓存，外层结束即释放。原 exact-type、封印、归属、角色、时钟、inactive/read-only 和 scope 校验不变；新增根与嵌套节点跨操作篡改反例。Celery 检查仍逐文件读取并 parse 全部 Application 源码，语法错误和动态 hard limit 继续失败；只减少表达式子树重复遍历和同一扫描内 sibling AST 重读，新增遍历 oracle 及下一扫描刷新反例。NoDB 仅由四 worker 调整为两 worker，原完整 inventory、root fixtures、guard、120 秒上限及禁止筛选/跳过的规则保留。

从正式 `447fe2f2e8e5ac692f5a3bdb377166cae2efce53` 在明确窗口逐文件采用七份 C1 blob；其它 WIP 与 A 股新 test-tier 投影均保持，index 未使用。私有最小 patch SHA-256 `4344db10184c3167314813088614e310a0a967123b63ba12d94ceac3bd095c8a`，校正说明 manifest SHA-256 `132dd7c3dfbb58eab0b229c90a197ada8b117b8fbd9ef6715bb00e794dfb4008`，位置在 `.tmp/tui-rc4-followup/authority-graph-batch-delivery-r2/current-head-447fe-r1/`。首轮 focused 漏加载 Django 插件造成 66 passed / 1 AppRegistryNotReady，原件保留；按原显式 Django 入口复跑同五模块为 67 passed（pytest 18.25 秒，含启动 88.884 秒），Black/isort/Ruff 通过。这是聚焦语义验证，不是完整 NoDB 预算通过，也没有物理 SQL 计数证明。

这七路径的开发门禁在 A 股 fee 资源释放后按原隔离预算串行完成；不重复错误硬件上的 VPS 120 秒全 NoDB 来替代官方 runner。按完整事项独立提交，再以实际新正式 SHA 实测完整 NoDB 及其它 CI；不提高基线、门槛或 timeout，不移动旧标签。原始记录合入同一既有索引，保留中间失败，不把临时 packet 当交付或正式发布资格。

Native 输入正式基点固定为 `e85bb17785598a4822886672f7e02c62cf2335d5`，七路径与先前采用值相同；manifest SHA-256 `e06b1e4650eab36159a1e90e7e7c3366f112082b4c222086bb517f7a9ae34b1c`，overlay SHA-256 `2a998b6767812929ef2770b6dc2b374be2129aef9ee87689e8774a51efa25408`，两生产 canonical 集合 SHA-256 `cab86ec457c318a5729d22108624c9e0c1036e2eefa7bbf2f6afb9467f3202f5`。`1b304d60f72198e9c2605145a005a382a63b33c4` 已修真实账户历史读取，`e85bb177` 已将仅 PostgreSQL 的费用历史节点接入真实 Nightly PG 验收；这两事项有自己的开发证据，不借用本批类型结果。

`authority-graph-e85bb-native-r1` 在环境检查处因误按本地 Dockerfile 假定 uid 1000 失败；固定镜像实际以 uid 0 运行。R2 修正该运行器断言后，又因无 Redis 的 development settings 未定义 `CELERY_BROKER_URL` 属性而失败。两轮均未执行 mypy 或 Domain 测试，owned 容器停止、生产身份不变；原始失败保留在 `.tmp/tui-rc4-followup/linux-authority-e85bb-native-r1/` 及其 `attempt-r2/`。R3 仅核对既定内存 broker/result 环境变量、实际 eager 设置及原隔离约束，不改业务源码。所有轮次仍受原 2 CPU/3 GiB、network none、只读 Source、同一输入与 19:45Z 含清理截止约束。固定 Native 镜像运行时为 Python 3.11；Python 3.13 运行时资格仍待新正式 SHA 的 GitHub 矩阵实测。

R3 实际两生产增量 mypy 为 0 regression/0 legacy（17.405 秒），全生产债务为 0 errors/0 files（300.994 秒）；官方 `run_incremental_domain_coverage.py apps.account.domain` 为 4,484 passed、0 failed/error/skipped，覆盖率 93.32%（pytest 917.96 秒，阶段 968.751 秒）。summary SHA-256 `4fc1039c44e57e743e63b27453eed4383efff0f699d5beb55ccd3079ec0fadb8`，原件位于上述目录 `attempt-r3/`。同输入七路径、Source 只读、网络隔离、生产身份不变及 owned 容器停止、测试数据库临时目录清理均已核对。未关闭生产服务、未写生产数据库；保留的 clone/coverage 是开发原件，不是发布制品。Source 的 module-map、architecture/audit、cycle 与格式检查均通过；独立复核四测试官方 classification 与 HEAD inventory 完全相同（3 fast、1 unit），无投影变化。

本次提交范围严格为七路径与现有本计划；外来十文件的字节及 index 状态保全。批推后先收齐该 SHA 全部适用 ordinary CI 终态（本次 push 的84路径未匹配Quote Metric触发规则，实际为6条），再决定发布候选；Fast 的 cancel-in-progress 会取消同分支在跑检查，A 股后续事项可在归还窗口后独立开发提交，下次推送另协调。此时仍不创建 S6 账户、不部署、不开始 T0、不关闭 M1 或 TUI-02。已有 weekly 开发/隔离预发布与固定生产候选 14 天观察的分离规则、低频逐项验收和独立复核不变。

### 19.24 不可变 ABA 候选实跑与回归分工（2026-10-27）

NoDB 七路径已在 `f2cb70d381c2d0aa76b6046f2742dc348ccb5bb0` 正式提交。其普通 CI 揭示的策略风险夹具、大文件和入口投影问题随后分别修正；`dcb4f98519ad3fcbeeff04c157d2a211a60a524b` 的 NoDB wrapper 为 104.30 秒，未提高原 120 秒门槛。类型结果必须区分环境：本机 Python 3.13.5 / mypy 1.14.1 / NumPy 2.3.2 的通过不是生产锁 NumPy 2.4.2 的证明；GitHub Python 3.11.17 / NumPy 2.4.6 的全库零债务也不冒充 Python 3.13。历史 240 秒本机类型未完成与后续不同输入通过保留各自身份；历史 Python 3.13 的 45 分钟取消发生在 pytest，不能归为 mypy 超时。

七条普通 CI 成功后，固定标签 `tui02-rc-aba45f579d3d` 指向 `aba45f579d3dfc3383eac68559328200b6392c08`，tree 为 `e0a495c95eb2ab6cd689e38c16ab7a8be3d5fcdd`。累计基点为 `ecb59591e3696b89d0f66457a66993c07efe7e84`；累计 Full Fast `40404800385`、独立 Publication PostgreSQL `40404806460`、完整 RC `40404812091` 均按该精确标签运行。标签不移动，不取消或重跑来覆盖本轮失败。独立 PG 已成功；完整 RC 继续收齐，尚不具备 S6 前置资格。

累计 Full Fast 已终态失败：Python 3.13 为 3 failed、15,743 passed、415 skipped、4 subtests passed（pytest 1,861.44 秒）；Python 3.11 为 10 failed、15,736 passed、415 skipped、4 subtests passed（1,342.92 秒）。类型质量门和 NoDB 成功，两个矩阵此次均非超时。共同三项是 task-focus 动作全集断言与两项仓储结构/兼容符号检查；额外七项为 Research owner/浏览器期待 success/partial 却收到 blocked，只发生在 Python 3.11。日志不足以确定其业务阻断原因，不将日历告警、版本差异或执行顺序当作已证实根因。

随后收取同 ABA 完整 RC 的两个 Fast job：Python 3.13 反而出现相同十项失败（1,756.89 秒），Python 3.11 只有共同三项（1,690.68 秒）。因此 Research 七项并非 Python 3.11 特有，继续用既有隔离运行时调查 worker 内状态与实际响应，不能按 Python 或依赖版本差异宣称根因。两份 RC job 日志的 SHA-256 分别为 `b91fc42a60bb4c44550e7f3151714d0aae30e5ae90ff34c6aba306c5aa0dec40` 与 `a607d61af519e6035708ae4d4dfa611b47652d609970645c1c7d3ff870befc9c`。

TUI 方修正精确动作全集：六个只读动作加三个已批准的确认写动作，不按前缀豁免未知动作；保留全部只读和 preview 断言，补两项风险发布/撤销支持动作的本人账户路径选择、认证、确认、审计及指定版本撤销契约。Research 七项另作最小隔离复现，保持原 success/partial 预期。A 股负责同一结构失败中所有被首个断言遮蔽的 owner 超限及旧符号对象身份，保持原尺寸预算和金融语义。共享 Source/index/投影短窗口串行，已登记不重叠准备并行。

上述 metadata 完整模块在本机 Python 3.13 QA 环境为 13 passed、2 subtests passed（pytest 2.06 秒；含启动 20.369 秒），Black/isort/Ruff 通过；仅为测试契约修复的开发门禁，无生产 Python 或生成投影变化，不替代新候选完整验收。精确源码哈希、命令、JUnit 和格式原件见上述候选目录 `metadata-repair-r2.json`。

RC Critical PostgreSQL 的 full-registry cleanup 测试已见 57 passed，随后精确 JUnit 校验失败；待按真实 XML 核对新增节点、逐模块分布与 flush 配对后修正契约，不能写成 57 项业务失败或仅提高总数。工作区 CI 文件含外来改动，后续采用限定 hunk 并保全外来内容。完整运行原件及失败留在本机 `.tmp/tui-rc4-followup/release-candidate-aba45f579d3d/`，不随 Git 提交。两份 Full Fast 原始 job 日志 SHA-256 分别为 Python 3.13 `ca98091ac60b3f9226b5eddac742c524cb624d653d5a73ca2a59bb53caba28c7`、Python 3.11 `54f8f4d305fb1ab74c3ccbda2afd574ec00f2ef9bc071af29faab2e3c110d4f6`。

后续 `afb872f2e1ba7931a79cb29d6b19d5725c496664` 的重复行情身份拒绝与 `1b88e5317997cec77fa8710c1168f1a610689104` 的整批原始响应留存均为独立开发事项，不属于 ABA 标签。它们的局部开发门禁和普通 CI 不覆盖 ABA 回归或新候选资格；已知回归修齐、旧 RC 结果收齐及来源主链稳定后，再统一冻结下一候选实跑全部必需门禁。

VPS 只读预检确认 Docker 29.8.2、生产 revision 仍为 `d3fdbd6f1ce8a1b77c4ba4fec923d651f4a2b7df`，根盘仅约 7.16 GiB 可用，低于 S6 构建前 24 GiB 要求。目录计量有超时与部分输出，不据此宣称可回收容量；本轮未删除任何 QA、备份、镜像或生产资源。原件在 `.tmp/tui-rc4-followup/vps-release-capacity-readonly-20261027-r1/`。真实 Provider 的一次 trade_cal 404 只证明该次调用失败，尚不证明 daily 不支持或应该修改 custom-base POST 契约；M1 的真实来源和九项验收仍未完成。

继续遵守先完整 RC 通过、再 fresh S6 和隔离测试 superuser 的顺序；磁盘、最终 QLib 镜像审计、迁移及旧写入镜像兼容性均需实际证据。未部署、未写生产、未开始 T0，不关闭 TUI-02。每周开发提交及隔离预发布照常，正式部署采用另行批准的固定候选开始连续 14 天观察；观察期间生产变更按已批准例外逐项评估，低频任务逐项验收并独立复核。精确候选、镜像、迁移、恢复步骤及验证齐备后，才提交具体部署方案给 Owner 确认。

### 19.25 ABA 终态收齐及精确清理契约整改（2026-10-27）

旧 ABA 三轮已全部终态：累计 Fast `40404800385` 失败、独立 PG `40404806460` 成功、完整 RC `40404812091` 失败。Nightly 完整 unit 在 2,067.18 秒内完成，为 5 failed、22,931 passed、2 skipped、78 subtests passed，未超时；除共同 metadata/仓储三项外，两项失败在 0085 rollback checker，提示分拆后的 QuoteSnapshotModel 定义未纳入扫描。该检查的源码布局、源与镜像 digest 绑定需一并修复，不放宽 rollback 门，也不据此宣称旧生产写入镜像兼容。旧候选原件统一索引位于上述候选目录 `INDEX.json`，SHA-256 `224889e3211c7f18f17ff4da25cc8eaf5c83ea3e9084311956039269bfb8849f`；29 份原件及索引已追加本机既有 CAS 索引（追加后 SHA-256 `946016a84e2c6cc63cc0ed20be893c2abbf64b4509968d2d65367d3a0a258b13`），不称远端归档或发布资格。

Critical PG 的实际 XML SHA-256 为 `5daa59890423445b89a8e179299d2f3e21538fd08d1766d8a73c83742aa57f5b`：57 cases，failure/error/skipped 均零；六个模块为 5/3/18/5/24/2，六组非空 flush property 的记录数分别相同，合计 57。冻结 workflow 仍要求 quote=3、合计 55，故失败发生于后续精确断言。新的 `1b88e531` 已新增两项 quote 与六项 staging 展开用例；当前正式六模块 collect-only 为 65（5/3/18/7/30/2），该收集结果不等于 65 项 PostgreSQL 或 flush 实跑通过。

本事项仅同步现有 cleanup gate 的 quote=7、staging=30、精确总数及 flush 总数=65，保留六组非空、每条整数且非 bool、非负单调及两个原生 race 身份要求，仍拒绝 failure/error/skipped。对应无数据库 gate 回归用显式 synthetic JUnit 验证当前精确范围，并拒绝旧 ABA 范围、错误模块、失败/错误/跳过、缺 flush、倒退、bool 和缺 race；真实金融/清理结果不由该 synthetic 输入替代。私有精确 HEAD 测试视图先 1 failed/9 passed，修复后 10 passed；首次因漏 pytest import 的 collection error 原件保留。正式工作区完整模块 32 passed（1.90 秒）包含外来 WIP，仅作额外兼容检查；仅 HEAD 加本事项的精确视图完整模块为 13 passed（pytest 5.83 秒、含启动 9.187 秒），外来 workflow preflight 和其它测试逻辑不纳入提交。Black/isort/Ruff 通过，官方 test-tier 分类仍为 unit、无数据库依赖，无投影变化。证据集中在 `.tmp/tui-rc4-followup/aba-criticalpg-junit-40404812091-r1/`。

metadata 已正式落地 `213372e482ac7aeb598a7d58c790527e073b1e31`；A 股独立仓储事项 `65c2f4d961ebb2a01660c9a87d35940f96d9a46e` 已推送，保持五个旧 owner 的原尺寸预算、37 个迁移方法 AST 和旧符号对象身份，其开发门禁与四项 SQLite 下跳过的 native PG 行锁边界见 A 股主计划 §19.119。后续 Research 函数恢复、rollback 布局与 NumPy 类型解析依赖兼容分别形成完整小事项；不将它们混入本次 CI 契约提交，也不逐小提交启动完整 RC/S6。已知回归修齐再统一冻结，同候选所有资格仍待实际验证。

### 19.26 Research 读取替身残留的正式源码修复（2026-10-27）

四个 ABA Fast job 的 worker 分配与最小无数据库复现一致：原 blocked-gate 测试临时替换 public 的内部 quote getter；桥接同步将该替身复制进 split 模块。测试撤销后 public 恢复 wrapper，但同步逻辑跳过 wrapper，split 仍保留旧替身，后续真实 Research 的 quote 分区继续阻断。污染节点与 Research 在同一 worker 的两轮失败，分离 worker 的两轮通过；不能归因于 Python 3.11 或 NumPy 版本。

源码仅将同步时被跳过的其它公开 wrapper 还原为其原目标函数，当前调用目标的排除规则、公开签名、正常 freshness/member 校验及真实数据来源保持。直接回归保留原 blocked payload 全字段断言，新增撤销替身后健康空查询返回 None 的断言，相邻参数化反例全部保留。私有路径校验正确后为 1 RED（恢复状态断言失败）到 1 GREEN；早期私有 runner 错载共享模块的输出保留为 identity-invalid，不作为源码结果。独立只读复核未发现阻断。

正式采用父提交 `cd0c016910a5aa6e70321c5293fe5023d20c6d33`，两文件 canonical blob 分别为 public `25c6ee5855699d38cf5d19bf0f6e42d840b4755e`、current-read 测试 `b2b4f751b2a20aa330cec10d4f7808d4a24a7d1d`；CRLF 工作区与 LF packet 的 raw/canonical 差异见 `formal-adoption.json`。完整 current-read 模块 29 passed（2.03 秒）；Black/isort/Ruff 通过。真实 working-tree 架构/audit 门检查一文件一新增行，无违规；最初误传 symbolic HEAD 得到空 diff 的运行不作为本批增量证据。96 项 current 合同、模块地图和复用既有滚动工作区的官方三项投影门均通过，未产生投影变化；test-tier 仍为无数据库 fast。

本批官方类型命令使用隔离 Python 3.13.5 / mypy 1.14.1 / NumPy 2.4.6 / Django 5.2.12，固定原 Python 3.11 目标及零债务基线：public 增量为 0 regression/0 legacy（174.024 秒、240 秒诊断 watchdog），全生产债务为 0 errors/0 files（270.717 秒、600 秒独立 watchdog）。两种模式分别使用私有 cold cache，未修改 CI 或发布预算；该全库结果超过历史 240 秒诊断窗口，不能宣称历史同输入超时已修复。另已实证 NumPy 2.5.4 的 stub 使用目标 3.11 不支持的 type 语句；2.4.2 与约束解析所得 2.4.6 在同一最小探针的 silent/skip 均通过，正式依赖范围修复另按事项整合，不改共享环境或抬类型目标。

随后在正式提交 `6315164c3e9a7f0e96236131d6cb4c062a7b5d6e`，原污染节点后接六个真实 owner 节点的同进程回归为 7 passed（pytest 26.30 秒，runner 41.484 秒）。收集与实际执行顺序逐项相符，真实结果覆盖成功、partial、篡改阻断后恢复成功、身份缺失及过期阻断；三份相关 canonical Source blob 保持。使用自有已迁移模板的复制库、精确 PID 路径、标准 flush 与现有项目 guard，LocMem、内存 broker、eager 和零外部连接边界均核实。receipt SHA-256 `e3b526c080b42489658c5f57bd96c59221d79689c7c90b21954b7f8b9ed5f3a9`，位于 `formal-sequence-cd0c0169-r4/`；这不是新的 cold migration 或完整发布资格。早期 TEST.NAME、冗余身份断言和 `-S` 漏加载 pytest 的 runner 失败保留为基础设施失败，不算业务失败，也不重写旧结果。全部原件集中在 `.tmp/tui-rc4-followup/research-aba-owner-diag-r1/`；浏览器及最终完整资格仍由新精确候选实跑。

每周提交与隔离预发布继续，生产切换仍须另行确认。本次 14 天冻结例外只覆盖 Owner 已批准的本轮，不构成后续生产改动的长期许可；部署获批后按实际固定生产候选开始连续观察，后续生产变更按原规则另行批准并处理 T0，不用每周开发节奏缩短观察。当前不创建 S6 superuser、不部署、不写生产，不关闭 M1 或 TUI-02。

### 19.27 rollback 检查识别已分拆模型（2026-10-27）

本事项针对 ABA Nightly 的两项 0085 checker 失败：真实 QuoteSnapshotModel 已由 models.py 显式重导出，检查器和测试复制夹具却只扫描两个旧文件。保留 inline 与 fact_and_operational_models 两种旧布局；仅在旧位置没有类定义且存在精确、最终未被覆盖的相对导入时，解析既有 quote_snapshot_models.py。缺目标、注释导入、错误别名、后续覆盖、缺 revision_number 或自然键不符继续拒绝。新定义文件同时纳入 release 与不可变 image 的同一 source digest 路径，不执行 previous-release 源码。

私有旧 checker 下两项 RED，修复后完整模块 28 passed；正式两文件采用后的完整模块为 28 passed（4.38 秒），Black/isort/Ruff 通过。Python 3.13.5 / mypy 1.14.1 / NumPy 2.4.6、原 target 3.11 的增量为 0 regression/0 legacy（19.809 秒），全生产债务为 0 errors/0 files（84.127 秒）；明确复用同模式已验证缓存，不作为 cold 性能改善证据。官方三投影门在滚动精确 Source view 通过（219.352 秒），无生成差异；test-tier 仍为无数据库 unit。独立只读复核确认原布局、引用边界、两侧 digest 及旧拒绝规则保留。

正式采用基点为 `6315164c3e9a7f0e96236131d6cb4c062a7b5d6e`，checker 与测试的 canonical blob 分别为 `f6c67befbad2251d14a72ad5200f24c44b03662e`、`83535044e453271493e5faf1c6b6406da1ae38a2`。测试只 mock Docker inspection/digest，不启动 Docker、不执行旧代码、不连接数据库；不代表真实 d3 镜像或新财务 schema 写入兼容资格。原件、两文件输入和运行命令集中在 `.tmp/tui-rc4-followup/0085-rollback-compatibility-candidate-r1/`。本批不改迁移或部署动作，不把保守拒绝改为放行；最终具体镜像、迁移和恢复方案仍须同候选实证后交 Owner 确认。

### 19.28 四项原生 PostgreSQL 锁回归接线（2026-10-27）

仓储职责拆分开发验证中四项 owner 隔离/锁顺序反例仅在 SQLite 下明确跳过，不能据此宣布 PostgreSQL 通过。将现有 history_guard 的两个参数化函数接入既有 CriticalPG 测试步骤，要求 reservation/trade 四个完整 JUnit 身份各唯一、非 skipped/failure/error，并保留原费用更正身份的全部检查。该函数明确要求正常迁移模式，因此只移除此步骤的 no-migrations 参数；保留上游完整迁移及已迁移模板准备、reuse-db、同一隔离数据库、原 180 秒超时和 thread 方法。不伪造 fixture，不新增 job、数据库或报告。

无数据库契约先在旧 workflow 下为 21 failed/6 passed，候选为 27 passed；正式采用后完整模块 27 passed（3.48 秒），覆盖全部五个身份各自缺失、重复、跳过、失败和错误。Black/isort/Ruff、官方模块地图生成及检查通过，地图无差异，test-tier 分类未变化；独立只读复核确认两个 selector、迁移条件和原费用断言。原件及 patch 输入位于 `.tmp/tui-rc4-followup/fee-history-postgres-selector-r1/`，patch SHA-256 `3572212c3828df8f58e41cfb68f60c958362130f331843381e343d8be061a3ef`。

这只是 CI 接线与拒绝规则的开发验证，四项真实 PostgreSQL 结果及调用耗时仍须下一精确候选实跑、逐项核 JUnit；不能把 synthetic JUnit 当业务或锁证明。独立 Publication 的必需测试集合只消费它自己的报告，因此不将 critical.xml 的身份错误加入该集合。外来 workflow preflight 保持未提交，仅采用本事项限定 hunk；依赖修复、最终候选和部署确认仍分别按原门禁执行。

### 19.29 NumPy 类型声明兼容范围与固定候选输入（2026-10-27）

当前 Python 3.13 QA 环境的 NumPy 2.5.4 stub 在固定 Python 3.11 mypy 目标下明确解析失败，silent/skip 均指向 numpy/__init__.pyi 的 type 语句；这是依赖兼容问题，不是该最小探针超时。仅将 pyproject 的 NumPy 范围收敛为原下界加小于 2.5，并用官方同步器生成 requirements-prod；dev/ops 投影无实际变化。保留 Python 3.11 目标、mypy 1.14.1、零债务基线及现有 CI/发布超时，不修改 Anaconda 或共享 QA 环境。

独立本机 venv 的 Python 3.13.5 / Django 5.2.12 / mypy 1.14.1 对照：NumPy 2.4.2 与约束 dry-run 当前解析的 2.4.6，原 silent/skip 最小探针均通过。2.4.2 仅为既往制品版本参照，不是当前仓库精确锁；现有源仍是兼容范围，最终镜像完整依赖图、pip check、审计及 SBOM 待同候选 S6。约束正式采用后官方全生产 mypy 为 0 errors/0 files（13.364 秒，复用已验证同模式缓存），不宣称 cold 性能改善或历史 240 秒同输入超时已修复。依赖投影 check、官方模块地图重生成和三投影门通过，地图及治理投影无差异；三投影轮 152.357 秒。证据位于 `.tmp/tui-rc4-followup/numpy-mypy-environment-probe-r1/` 与 `numpy-mypy-environment-probe-r2/`，保留未限时 skip 尝试的中断记录，仅使用后续独立受限结果。

此前 `cd0c016910a5aa6e70321c5293fe5023d20c6d33` 的五条适用普通 CI 已全部成功，分别只绑定该 SHA；后续正式 Research `6315164c3e9a7f0e96236131d6cb4c062a7b5d6e`、rollback `2f6826ace405c15eb61431d1cf1272eb3924c8ea`、PG 接线 `44800787e7971bbfec7a5f2cf81606e4c8624541` 与本依赖事项合批推送。随后立即固定本轮精确 SHA 为独立验证输入，普通 CI 收齐后 tag 仍指向同一 SHA；G4 可在归还的 DEV Source/index 窗口独立采用和本地提交，推送与在跑分支 CI 协调，不能改固定候选输入。后续 RC/S6 从独立干净候选源码执行，不使用届时共享 HEAD 或外来 WIP。当前磁盘容量、真实 PostgreSQL 四项、最终镜像/迁移/恢复和同候选 RC/S6 仍待实证；不部署、不启动 T0、不关闭 TUI-02。

### 19.30 b134 终态与通知集成测试契约修复（2026-10-27）

不可变 b134 的七条普通 CI 均成功，三轮手动结果也已收齐：累计 Full Fast `40424218429`、独立 Publication `40424222309` 成功，完整 RC `40424226424` 失败。四个 Fast 矩阵 job 各为 15,864 passed、415 skipped、6 subtests passed，Python 3.13 两轮 pytest 在约 23–26 分钟内结束；独立 Publication 官方主 XML 为 52/52（旧多报告聚合计数更正见 §19.31），旅程为 89 passed、零跳过（另有 2 deselected）。CI 类型 job 的解释器为 Python 3.11，不把这些结果冒称为 3.13 类型检查；本机 3.13 的实际 cold/warm、NumPy stub 兼容与历史 240 秒诊断限制仍按 §19.26–19.29 的不同输入分别保留。

Nightly 的全量 unit 为 23,027 passed、2 skipped、80 subtests passed，component 为 4,508 passed、413 skipped、2 subtests passed，API/migration 为 1,259 passed，SQLite 可靠性为 18 passed。随后 integration 在 5.81 秒的收集阶段退出 2：`test_notification_delivery.py` 从 tasks 导入了不再导出的 NotificationConfig；1,200 项已收集、13 项被原 marker 排除，但未进入该集成套的运行。后续 app-local、SDK、MCP、E2E、guardrails、coverage ratchet 与 Playwright smoke 实际跳过。Critical PG 原件为 21 passed、2 failed；两项失败遗漏真实持仓前值，已在 `4a5b59c3219c94dc6621008bb7a5adb7e0b6dcaa` 纠正，但修后四项原生锁回归及 65 项 flush 仍须新候选实际证明，不能借用报价 PostgreSQL 工作流。

本事项仅修通知测试：配置类改从其真实定义模块导入；四处旧 tasks.send_mail mock 改为真实 helper 使用的 `_django_send_mail` 绑定，保留发送 wrapper/fallback 和原断言。Black 所需格式调整之外，归一 AST 证明只改变这一 import 和四个目标字符串，23 个测试均保留；不补生产 re-export、不删测试或增加 skip。b134、4a5 和正式 f7 的相关三份生产文件及原测试 blob 一致。正式采用父为 `f7f3d5c5ee9fbafb9ee567e5c62114065a8a70a1`，最终测试 canonical blob 为 `b1a8123459e62b1d9b6f6d0e4a74165801389286`。

独立干净 f7 副本先正确复现 collect ImportError；仅移 import 后真实模块为 19 passed、4 failed，四项均是旧 mock 属性不存在。最终完整模块为 23 passed、零跳过（pytest 4.44 秒，runner 16.656 秒），使用复制后正常 flush 的私有 PID SQLite 库，563 条迁移保留、用户从 6 清到 0；Source、设置、测试和 guard 的实际导入位置均指向副本，不访问共享数据库或真实 SMTP。完整 integration 原 marker 选择器另 collect-only 成功：1,223 total、1,210 selected、13 deselected，115 个模块、40.802 秒；没有执行这些集成测试或建库。正式 Source 同一测试字节的 Black 26.10.1、isort 6.0.1、Ruff 0.17.2 均通过。本机复用环境的 NumPy 模块为 2.4.6、distribution metadata 却为 2.4.2，已原样记录，不当作干净依赖锁或镜像验证；无生产 Python 改动，不重造类型基线或生成投影。

精简验证索引为 `.tmp/tui-rc4-followup/integration-notification-b134-r2/validation-summary-r1.json`（SHA-256 `d7e63ca143c38f52c7aa6b8c7f34b42618a47544b620c6e8f9ea05a85127461a`）。b134 完整 Nightly 日志 SHA-256 为 `bf30d5f10d4688d14cfd38e49f85b4c008059a477783fa161ec25245564ea168`，官方 quality ZIP 为 `918666867126e41182e1a26673c43421862deef70cbe25a4ae0868f0a89723c3`。单 job CLI 超时、整 run 下载 EOF、被忽略的尾部 Range、首次混入活 Source 的 identity-invalid collect，以及错误收尾检查均保留，不充当业务结果。以上与本批 Research/rollback/PG/NumPy 原件合批追加既有本机 CAS 索引 `artifacts/tui-candidate-regression-repairs-2026-10-24/INDEX.json`：3,249 条记录，SHA-256 `5099d0da518dfe1f83bfbd691760757b47ef3a85957d8ffb09fe84dfdaf78228`；旧索引精确字节及失败原件保留，未上传或强制纳入 Git。

本修复从正式 DEV 落地后，下一候选须明示已包含 G4 policy/上传更正 API、SDK 与费用预览（`598a161d4`、`c9d4972fc`、`2a26239ed`、`f7f3d5c5e`）及两项已提交修复，排除 A 股未提交的 confirmation/TUI WIP；不得给原拟 4a5 私造 overlay 或移动旧 tag。先确认新 SHA 的适用普通 CI，再从独立干净来源完成同 SHA 累计 Full Fast、独立 Publication、完整 RC；通过后且满足容量门槛才能 fresh S6。最终镜像、sim0032 之后旧写入镜像兼容及具体部署确认仍未完成。每周 DEV/隔离预发布与固定生产候选 14 天观察分开，低频事项逐项验收、独立复核；本轮冻结例外不变为后续生产长期许可。当前没有创建 S6 superuser、部署、生产写入或 T0，不关闭 M1、TUI-02 或整单元。


### 19.31 d266 RC 终态与 Nightly 报告隔离定向诊断（2026-10-27）

d266 完整 RC `40443361485` 仍为失败：Nightly 全量 unit 已记录 23,031 passed、2 skipped，但 pytest 最终以 139 退出，完整 JUnit/coverage 报告未生成。10 秒 watchdog 快照位于 coverage parser；该帧不是根因证明，不能据此宣称 native crash 已解决。Critical PG 的 `current-data.xml` 为 50 项、49 passed、1 error；错误发生在 `test_missing_mapping_wrong_scope_and_unknown_config_fail_with_exact_http_statuses` 的测试库 teardown flush。相邻修复候选只把现有 `preserve_account_authority_generation` fixture 接入该测试模块，仍须新候选实跑确认。

独立 Publication 的官方主 XML 是 52/52 passed、0 error/skip；八个报告合计 100 次执行但只有 92 个唯一 testcase 身份（8 次重复），应以主 XML 52 项作为该报告的主计数。两次本机 Critical PG 尝试均超时，不能记为通过。

Nightly 报告隔离 R2 仍是开发诊断候选：pytest 在同一完整 unit 选择器和原 45 分钟 unit 步骤、300 秒单项限制下仅写 coverage 数据，随后由独立 CLI 从唯一 snapshot 生成原 XML/HTML/终端报告；ratchet 与正式选择器不放宽。其本机六模块契约为 63 passed，五项 Bash 分支 smoke 通过；验证索引位于 `.tmp/tui-rc4-followup/d266-nightly-finalization-diagnostic-r1/report-isolation-r2/validation/validation-receipt.json`（SHA-256 `1aa58d105d3a86cd5eedc162d91687022b8f4eab120dd19e9b42aab2c963d8ee`）。这些结果不证明 Linux runner 上 139 已消失，也不是发布资格。后续只用 standalone manual `unit-only` / `critical-pg-only` 作有界 Linux 诊断；之后从新固定候选重新跑完整 RC。当前不声明发布/S6资格，不部署，也不把 139 归因结论写成已证实。


### 19.32 PostgreSQL 测试清理保护与已授权旧 QA 回收（2026-10-27）

固定诊断输入 `5018b7a4009836ee3b56e2a4ecc95d2c4f175400` 的 unit-only `40458486472` 成功：23,077 passed、2 skipped、80 subtests，pytest 1,745.41 秒；coverage 独立报告进程实跑成功。同 SHA CriticalPG `40458490255` 失败，`daily_net_value_correction_watermark::test_new_snapshot_captures_zero_watermark_and_legacy_row_stays_unknown` 在 teardown 报 authority singleton missing。A 股 e5 的独立运行确认同因，不能跨 SHA 拼接资格。current-data 入口选择 1,218 个 nodeid 并分六批；原 CLI 会覆盖同名 JUnit，因此末份 XML 的 42 项仅代表失败批，不是完整 manifest 总量。日志、官方小 ZIP 本地哈希与失败下载原件见 `.tmp/tui-rc4-followup/d266-final-integration-packet-r1/linux-diagnostic-results/ci-terminal-index.json`（SHA-256 `527b42c66ee636c018a66351f46f4424328a200ffbc1a1790ccb7aac5dbd1222`）。

本事项仅把根测试入口已有的 session flush guard 扩展到明确隔离的 default PostgreSQL：通过现有 Native identity 同时核验 TEST.NAME 与实际连接，正常 flush 只排除迁移拥有的时钟表，保留业务清理、触发器、成对 SQL 与单调性检查。未包含时钟表、其它 alias/backend 原样透传；现有 module guard 与 65 项完整 registry 契约保持，不新建或修补时钟行，不增加环境开关。私有两文件完整单测为 57 passed，包含 PG 身份拒绝必须先于 SQL/时钟读取的反例；生产 Python、依赖、迁移与债务基线没有改动。

本机 PG16.15 基线实证：原 guard 下精确 daily 节点 1 passed，却把独立测试库的时钟从 1 行清成 0；后续既有 strict module guard 因缺失单例而报错，不能把首节点通过写成清理正确。R1 实际 723 秒，比 720 秒窗口多 3 秒，未跑 GREEN。R3 自动化候选 daily+65 尝试在约 497.5 秒的剩余工作预算到点停止，仅有 17 个进度点，无 JUnit 或后验时钟结果，仍失败；其 PG 日志有一次 302.612 秒 checkpoint、106,314 个 sync files 的具体 I/O 证据，不能据此断言全部超时根因。后续只读核验已确认原 pytest/controller、PID27140、pidfile 和63817监听皆无；两份自有 clone 数据仍待 cleanup-only 回收。失败原件和 57 项开发单测不替代 Native GREEN、完整 RC 或 S6。原件集中在 `.tmp/tui-rc4-followup/postgres-currentdata-authority-guard-r2/`。

Owner 已明确授权清理旧 VPS QA。分批回收了 49 份旧源码副本、10 个停止的 QA 容器和其专用镜像、2 个停止的 S6 容器（不删卷）、已核对的旧输入/运行目录及可重建 apt/pip 缓存；必要代码、补丁、192 份未跟踪 Python 文件和原始报告先按哈希归档。已完成辅助批的根盘可用空间为 29,133,033,472 B（约 27.13 GiB），达到构建前 24 GiB 门槛；生产 10 个容器、current/previous 与 secrets 文件元数据逐批核对未变，两个未确认归属数据卷及共享镜像保留。剩余旧 run 原件继续独立收尾，不作为新的 RC 前置。原件与执行回执在 `.tmp/tui-rc4-followup/vps-old-qa-cleanup-20261027-r1/`；一次重复整包调用在预检即失败、stdout 为空，保留独立失败记录，不重复删除或追认。

先按本事项开发门禁及时进入 DEV，再用既有 Linux critical-pg-only 完整验证 65 项及 current-data/Celery 入口，修齐后冻结新的正式候选，执行同 SHA 累计 Fast、Publication、完整 RC；通过后才做 fresh S6。每周 DEV/隔离预发布与固定生产候选 14 天观察继续分开，低频逐项验收与独立复核不变。当前未部署、未开始 T0、不关闭 TUI-02；最终镜像、旧写入镜像兼容与具体部署方案仍须实际证据及 Owner 确认。

### 19.33 旧 QA 清理完成与 TUI manifest 投影修复（2026-10-27）

已授权旧 QA 清理完成：VPS 的 QA 工作目录为空，49 个源码副本、17 个输入根、58 个运行根与 6 个空父目录已回收，12 个停止的 QA/S6 容器、专用 QA 镜像及可重建 apt/pip 缓存已清理。末次可用空间 30,097,072,128 B（28.03 GiB）；10 个生产容器与 current/previous/secrets 元数据逐批相同。必要代码补丁、私有树恢复对象和报告先按哈希保留于本机；不删除生产数据卷、共享/未知镜像卷或 rehearsals 审计/回滚资产。精简结论及 37 份操作回执索引：`.tmp/tui-rc4-followup/vps-old-qa-cleanup-20261027-r1/cleanup-complete-r1.json`，SHA-256 `17e9a485e4319b03d1bce5b8d275a5020cb89dca1d366fc8209885a845b9b875`。少数未执行准备清单曾被重算覆盖，旧字节未保留，不冒称已归档；实际删除绑定的是随后独立复核的不可变最终输入。

固定 `11e96120b2573dc11f324f3b27243a81fdfdfa7b` 的诊断 `40478028915` 成功，Critical 33、flush 65、Celery 300 均 0 failure/error/skip。current-data 实际为 1,223 个 nodeid、六批展开 1,789 passed / 42 skipped；末份 XML 165 项仅代表最后一批。42 skips 中 35 可由日志定位到明确 opt-in 的 PG fixture，另 7 项 quiet 日志未命名；保留此覆盖限制，不写成全清单零跳过或跨候选资格。原件见 `postgres-currentdata-authority-guard-r2/linux-diagnostic-11e/evidence-receipt.json`（同一 ignored followup 根，SHA-256 `14c0f25bbb3c6cb7f5d8eda87cfae3c4e88f8ff636cc7264ba16015648eb83ca`）。

正式 tag `tui02-rc-11e96120b257` 保留原身份：Full Fast `40483635803`、独立 Publication `40483640193`、完整 RC `40483646249`。Full Fast 与完整 RC 的累计质量 job 已定位 `TUI manifest content hashes are stale`，其余实际结果继续收齐，当前没有完整 RC 资格。官方生成器早已有 CRLF→LF 规范化；精确 Git blob 对比确认是 G4 `4a238e4d4` 改过的三个 Python 输入未同步 manifest，非换行符结论。本次仅运行官方 build/check 刷新 manifest，保护三份 JS bundle 原始字节；不改运行逻辑、门禁、依赖或生产 Python。下一候选明示包含 DEV 已交付的 M1 `46363f1ba`，不悄悄混入后续未提交工作；只在旧三轮终态与已知修复齐备后冻结。fresh S6 仍在同候选完整门禁之后，具体部署方案另交 Owner 确认，当前不部署、不启动 T0。

既有 DATA-02 必需 PG 用例补进原 Critical PG job：独立 loopback 空库与双 opt-in，保留完整模块选择和原 90 分钟 job 预算，每项 300 秒、步骤 10 分钟；单独 JUnit 核对清单函数身份且拒绝任何 skip/failure/error。私有完整 CI 契约模块 12 passed，Black/isort/Ruff 通过并完成独立静态复核；实际 Native/scale 尚待该候选 CI。旧 11e Publication 金融切片的隐式 TEST.NAME 被严格 guard 拒绝，另按既有 critical settings 配置修复；不放宽隔离。

旧 11e 三轮已全部终态且失败，原始结果索引 `release-candidate-11e96120b257/terminal-evidence/terminal-index.json`（同一 ignored followup 根，SHA-256 `d4c1c1ee820e953fc6a14bddea9e40b9f4feab6ff6e85217530875f8fb9e860b`）。完整 RC 的 PG job 成功；Nightly 是正常 exit 1：23,142 passed、2 skipped、80 subtests，唯一失败为已修复的 manifest 哈希契约，不是 139 复现。精确 9b Git 输入的稀疏 manifest 契约复测 1 passed；共享树中正在施工的 TUI 不能替代该精确输入。

Publication 开发修复单独采用：原金融切片 12 个选择器与 create-db 保留，改用现有 critical PostgreSQL settings 及显式、与源库不同的测试名；另在原 job 内复用专用 loopback 空库补 14 个已登记 Account/Research EVID-06 节点，前后核验无表及其它连接，严格校验 XML 身份并拒绝 skip/failure/error。原主 Publication 选择器、45 分钟预算、S6 validator 与 required_reports 不变，新增 XML 进入同一既有 artifact。完整私有 CI 契约 15 passed，实际 Bash 14 参数捕获及五项 XML 正反例通过；独立静态复核通过，三个 R1 接线阻断保留失败草案且未采用。尚未实跑新 Native/完整 RC/S6，不能提前记为发布资格。

### 19.34 f6 Native 真实失败与 DATA-02 建表夹具修复（2026-10-27）

固定诊断候选 `f6fe093cc2b1cccfc61f25fb39be4252baf8634c` 的 Critical PG `40495066943` 失败：新增 DATA-02 完整模块实际展开 15 项，7 项因 `data_center_sync_checkpoint` 缺表失败，scale 在实际工作前即被阻断。既有 generic batch guard 会读取该模型，模块自建 schema 未包含它。本事项仅补 import 与建表列表中的 `SyncCheckpointModel` 两行，沿用原逆序清理；模型无外键，库名、空库/连接检查、选择器、预算及业务断言均不变。静态 AST、Black/isort/Ruff 与私有 patch 重建通过；Native 实跑仍待修复候选，不以静态检查记作通过。

同 SHA Publication `40495078333` 的新增 14 项为 13 passed / 1 failed，唯一失败是 Research V3 的 `test_authenticated_admin_materializes_owner_scope_and_denies_substitution`。真实首错为账户创建后响应的估值读取走 default，触发默认库拒绝；`NoReverseMatch('index')` 是测试 URLConf 下渲染错误页的次生异常，生产已有真实 index 路由。A 股独立修复可信 using 贯穿 create/replay 响应的估值及已平仓成本两条查询，不新增假路由、不 mock 知识状态、不放宽 default guard；与其 M1/TUI 提交分开。

失败原件保留于同一 ignored followup 根 `development-candidate-f6fe093cc2b1/`：Critical 日志 SHA-256 `2744e8c92997abb83dc10ac4c8773b043ddceb9b5fcfa5f3432d1a21d1328fb5`，Publication 日志 SHA-256 `282f2bad18e7bb01cf902719ec60a3e30dd4c2affa8419977ceb3256be9c2ae2`。本事项通过适用开发检查即提交 DEV；已知失败修齐后重跑所需 Native，再冻结同一 SHA 的完整 RC/S6。旧候选结果不拼接为通过，资金、数据及权限门禁保持，具体部署方案仍另交 Owner 确认。

### 19.35 DATA-02 Native 复验与 full-registry 精确范围同步（2026-10-27）

`6c1068d30abafac4ab8dc74736f69e39a6a4a69d` 已交付 checkpoint 建表夹具修复。固定实际 head 的诊断 `40500022228` 中，DATA-02 为 15/15 passed、无 skip/error/failure，独立 XML 校验及模块 finally 的空库/零其它连接断言通过；没有单独外部 SQL 后验记录。规模输出明确为 cardinality-equivalent synthetic PostgreSQL measurement：5,565 个标的、28 批、27,825 条成功记录、5,565 条恢复记录，不作生产容量资格。Fast `40499578845` 五作业及 Consistency `40499578910` 成功；自动 Publication `40499579051` 仍复现 §19.34 的 alias 首错。

同轮 full-registry pytest 实际 77 passed（489.29 秒），后置 inline 仍要求 65，因此 job 以正常 exit 1 失败；无 pytest 失败、timeout 或 139。后续 current-data、Celery、backfill、retention 未执行，不记为通过。真实 XML 六类为 17/3/18/7/30/2，六组 77 对整数清理观测均单调衔接，两个原生 AUD05 race 身份保留。相对 11e 的 65 项历史原件无删除；新增 12 项均在 price sync，其中 1 项来自 `46363f1ba`、11 项来自 `e4a85a6a2`，已逐 node 与源码核对。

本事项只同步 workflow 的 price=17、总数=77 及对应无数据库契约，显式拒绝旧 65 和旧 ABA 57 范围；原错误模块、skip/failure/error、缺 flush、倒退、bool、缺 race 拒绝保持，六组非空、整数单调和全部选择器/隔离/预算不变。私有完整模块 16 passed，Black/isort/Ruff 通过；新校验对上述真实 6c XML 执行通过，仅是诊断，不替代新 SHA 的 Native/RC。早期三次私有 harness 缺少精确 support blob 导致 15 passed/1 failed，仅有 tool 输出、未保存原始日志，明确保留此证据限制。

终态原件索引为同一 ignored followup 根 `development-candidate-6c1068d30aba/terminal-receipt.json`，SHA-256 `16f2ab81b3205c58170b75978b068b1b360318154caac3e5da2bd515d4e4c68a`；本事项 patch/验证索引为 `criticalpg-scope-fix-6c-r1/manifest.json`，SHA-256 `f55cb721d905d7bab823fc6427cb8473b89653fae69a65c8c72186f203389e94`。M1 已独立提交 `421e79e3a9d057d9f418d7167a08fb6fb81fc8bf`，不构成 613 生产验收。账户 alias 修复仍由 A 股独立交付；已知失败修齐后再冻结新候选并执行同 SHA 完整 RC/fresh S6，当前不部署、不启动 T0。

### 19.36 T0 首样本与部署核验时间边界（2026-12-14）

切换检查按部署核验记录的原时区核对 `released_at` 日期，按绝对时刻验证 `verified_at <= first_retained_sample_at`，继续要求满 1,209,600 秒。同日但早于部署核验的样本会被拒绝。部署记录带 +12:00 偏移且实际早于首样本时，即使首样本的 UTC 日期更早也能正确判断。

基线 `3ab6a28ea`，本事项源码与测试的 `git ls-files -s` 输出 SHA-256 前 16 位为 `3d044d8a224e41e7`。本机 `.tmp/lanes-1214/release/.tmp/qa/tui02-window-boundary/` 的 `red.log`、`focused.log` 记录两个失败反例及五项复验。首次完整运行中断，整合后完整文件 47 项通过，见 `.tmp/lanes-1214/merge/.tmp/qa/tuifull.xml`。

`actual-readiness.log` 对仓库既有材料判定 DENY，候选与来源绑定失配，UAT 0/108、遥测 0/100，缺缺陷快照、回滚、备份恢复与签收。该结果只代表本地材料。尚未部署或启动 T0。满足同一候选的发布证据、部署、真实监控与普通用户验收条件后，以首个合格样本开始 14 天观察。完整窗口、分波演练和签收仍是退出条件。
