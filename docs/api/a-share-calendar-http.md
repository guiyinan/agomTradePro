# A 股日历 HTTP 操作合同

本文描述四个 JSON API 的请求与响应合同，供客户端实现对齐。视图、序列化器、presenter、服务端 composition 和 Data Center URLconf 已完成本地独立验收，含真实 SessionAuthentication/CSRF HTTP 组件测试；源码、完整门禁与原始失败记录见[阶段检查点](../testing/a-share-usability-calendar-http-2026-10-17.json)。浏览器/TUI、真实供应商与生产验收仍未完成。

## 路由

| 方法 | 本地路径 | 用途 | 权限 |
| --- | --- | --- | --- |
| `POST` | `/api/data-center/exchange-calendars/snapshots/capture/` | 从已配置来源采集并保存一个完整日历快照 | 已认证 Django session，且当前用户有 `data_center.publish_exchange_calendar` |
| `POST` | `/api/data-center/exchange-calendars/publication-preview/` | 对一个精确快照生成不落库的发布预览 | 同上 |
| `POST` | `/api/data-center/exchange-calendars/publications/` | 确认并正式发布预览回显 | 同上 |
| `GET` | `/api/data-center/exchange-calendars/current/?dataset_key=…&exchange=…` | 读取精确范围的 current 日历 | 已认证 Django session；不要求发布权限 |

这些路径已接入 `apps/data_center/interface/api_urls.py`，并由 `tests/unit/data_center/test_calendar_publication_routes.py` 检查 resolver/name/view 对应关系。该本地路由测试不证明真实 SessionAuthentication、CSRF 或生产部署已通过验收。

四个视图只接受 DRF `SessionAuthentication` 和 `IsAuthenticated`，使用 `JSONParser`/`JSONRenderer`。POST 仍受 Django SessionAuthentication 的 CSRF 校验。发布步骤还会从真实 request 的成功认证器、Django 用户及数据库 session 中取身份，并在 `default` alias 上锁内重核 session、用户和精确 permission witness。`staff`、`superuser`、账户角色、租户 owner、body 中的 `user_id` 都不能代替 `data_center.publish_exchange_calendar`。

采集、预览和确认是三个独立 HTTP 请求；每个请求分别由自己的 authority context 拥有唯一外层事务，并非跨步骤共享事务。内部 capture 仓储可以创建嵌套 `atomic()` savepoint，但不得换 alias。服务端只有在该请求的 authority context 正常退出并完成最终权限/事务检查后，才把成功结果交给 view。采集成功返回后快照已独立持久化；之后预览或确认失败不会回滚先前已提交的采集。当前读取由 composition 自己开启一个 `default` 外层事务，HTTP view 仍要求用户已认证，但读取不要求发布权。

请求体和 query 均为封闭 JSON 形状：未知字段、缺字段、重复 query 参数、字符串/数字类型强制转换、非 canonical UUID/hash/date/time 和部分填写的 pointer CAS 都会拒绝。客户端不能选择 actor、数据库 alias、clock、凭据或 seal，也不能自行设置或覆盖 TTL；确认请求必须逐字回传服务端预览中的 `expected_identity.calendar_response_max_age_seconds`。所有成功和错误响应都使用 JSON；POST 只接受 `application/json`。

## 采集 → 预览 → 确认

### 1. 采集一个明确日期范围

#### 工作进程与意图选择

`X-Calendar-Intent` 只适用于采集请求。它的值是已批准意图的 SHA-256 摘要，恰好 64 个小写十六进制字符，不带前缀。该值只供查找，不能新增意图、签发权限、退回额度或代替会话和 CSRF 校验。不要将它放进 JSON 或查询参数。

专项请求必须同时在 JSON 中携带 `"capture_protocol": "calendar-close-v1"`。普通请求必须省略此字段。完成身份与 CSRF 校验后，字段与进程不匹配或值错误会在调用采集服务前返回 `400`。这样，即便网关丢失意图头，误投到普通进程的专项正文也会被拒绝。旧版严格校验器会将该字段视为未知字段。版本字段仅用于区分请求格式，不提供任何授权。严禁代理重写正文或过滤字段。

下表适用于正文与进程匹配的请求。

| 工作进程 | 省略请求头 | 带请求头 |
| --- | --- | --- |
| 普通进程，未配置 `CALENDAR_CAPTURE_CONTROLLER` | 沿用普通采集流程 | 拒绝专项采集 |
| 专用进程，已配置 `CALENDAR_CAPTURE_CONTROLLER` | 拒绝采集 | 仅在标识合法、发布人及原写连接匹配、受信控制器可用并可独立验证认领时继续 |

原控制器必须将专项请求固定送到专用进程的采集路由，沿途保留请求头。工作台的准备操作沿用普通进程，不能认领专项意图。即使配置为空，专用流程也不会转入普通采集。通过会话和请求体验证后，缺少控制器、专用请求头缺失或格式不符均返回 `503`，响应为 `application/json`，含 `error` 和 `code`，后者为 `CALENDAR_DISPATCH_UNVERIFIED`。不要通过更换进程或移除请求头绕过阻断。

专用进程在原外层事务内使用锁定的发布人、写连接 PID 和意图摘要解析 `CalendarCaptureGrant`。原控制器必须在业务回退范围之外以原请求 UUID 原子认领并占额，跨进程重启拒绝重复认领。独立见证须能重开未用意图、占额后继和提交后通知，历史头不得倒退。仅配置请求头或持有业务库审计行无法证明这些条件。

每个专项意图的 `CalendarSlot.writer_target` 必须来自获批的 `CalendarRound.target`。采集前，专用进程在发布人原事务内核对集群系统标识、库名、库 OID、写端 PID 及可写主库状态。缺少读取 `pg_control_system()` 的权限、目标不符或原事务已结束时返回 `503 CALENDAR_DISPATCH_UNVERIFIED`，不认领、不出网。禁止为通过检查临时提权。物理副本可能保留相同标识，原任务仍须独立认证实际端点。

**专项请求的 `201` 仍待核销。** 两所业务提交后，原控制器须保持独占，在激活前单独调用 `settle_calendar_capture`。由同一目标库的独立只读连接核对原编号审计、原文、快照和采集前指针，前后复核授权与完整历史。两所逐笔匹配后才允许原控制器按预期历史头原子核销，并从独立见证重读核销结果。超时、回滚、回执丢失或核销未完成时，保留所有占额和未决记录，停止后续操作，禁止重发。下文预览与确认步骤不能替代核销。

#### 专用控制器的持久化接线

仅专用采集进程使用 `core.settings.calendar_capture`。它继承生产配置，初始控制器为空，未绑定时拒绝采集。普通 Web、工作台和原收盘任务继续使用各自的原配置。将控制器名称或意图摘要放在环境变量中不能启用专项。

受管启动方须在导入项目之前指定专用配置。使用独立限额进程，在最终服务进程完成 `django.setup()` 后办理当轮绑定。不要在常驻 Web 中另起 Django 进程，也不要使用普通 Web 的启动脚本。

**通过已核准的 TLS 网关启动**　受管启动方可在主线程直接调用 [`serve_calendar_gateway`](../../apps/data_center/calendar_close_composition.py)。它在同一进程完成下面三步并运行单个 Daphne 监听器。不得再调用单独的绑定函数。原任务通过已认证通道接收 `await_approval(instance_id)` 提交的公开编号，独立核实后提供当轮 `CalendarRound`。调用方还须提供经核准的 `capture_url`、两套 `CalendarJournal`、可信 `clock`、实时 `reopen_guard` 及只读 `originals`。工作进程没有签发或留存写权限。

此入口仅支持已隔离网络内的明确 IPv4 监听地址、端口和网关地址。启动方须先核实网络命名空间、入口访问控制和网关身份，禁止公开映射端口。监听器保留实际对端，禁用代理头改写。启动时先解析原有采集路由，再申请当轮绑定。监听前分别只读重开两侧租约、完整历史和原件，核对首个未用沪市槽位。这个步骤不占额、不发请求，收到请求后仍执行原有授权和事务检查。启动失败或进程退出后，先停派并由原任务核清状态，禁止自动重启。此函数不提供环境变量激活、运行时凭据、受管审批通道或部署许可。

办理写端身份时，先核实发布人会话与权限关联行、原文和快照行所需的行锁，以及数据集契约、供应商绑定、发布策略和供应商配置四张表的共享锁。只读回查身份与采集写端分离。缺锁权限时停止，不能改用库主、取消锁或临时扩大配置写权限。监听成功本身不证明数据库权限或当天审批有效。

**受管 Linux 进程交接**　[原任务端](../../scripts/calendar_gateway_task.py) 在新建的私有目录内调用 `accept_worker`，通过 Unix 域套接字 `/run/calendar-control/task.sock` 只接受一个连接。任务和工作进程分别使用两个非特权 UID，仅共享专用 GID。目录属于任务端，权限为 0750，套接字为 0660，工作进程只读挂载该目录。双方按内核提供的对端 UID 核验。受管方另核 UID 映射、镜像、进程和挂载来源。不得删除旧套接字来接替尚未核清的进程。

任务端和工作进程按精确路径登记在[运维入口清单](../../governance/data_center_operational_entrypoints.json)。`active_public` 仅标记受支持的运维入口。脚本导入仍单独列为 `candidate-review`。登记不开放公网访问，不赋予采集、审批或发布权限。

[工作进程](../../scripts/run_calendar_gateway.py) 仅以独立命令 `python -m scripts.run_calendar_gateway --task-uid <任务端UID> --timeout <核准秒数>` 启动。独立只读挂载 `/run/calendar-services/pg_service.conf`，由受管方核准 `calendar_store_writer`、`calendar_store_reader`、`calendar_independent_writer`、`calendar_independent_reader` 四个服务的专用登录、主机和信任根。仅允许经核验的 TLS 端点，工作进程使用 `verify-full`。不得把口令、授权、旧实例编号或当轮意图放进启动参数。

原任务在独立控制线程中调用 `serve_task_peer`。任务必须持有并保留自己的交接对象，独立办理真实实例审批、实时重验授权及撤销、核准时钟和受保护原件读取。控制通道只交接当轮输入与只读核验证据。单条控制消息连同换行最多 1 MiB。超时、连接中断、身份失配或原件不可读均停止派发。原任务先核清历史、未决和占额，再按撤回步骤停用。此启动方式不代办批准、不创建留存端，也不授权现场监听或业务请求。

**自行托管 ASGI 应用**　受管方已具备专用监听时，按以下顺序接入同一绑定。

1. 在最终进程创建一个新的 `CalendarWorkerInstance()`，只通过已认证的受管通道向原任务交接其公开的 `instance_id`。原任务独立核对实际进程和部署，将该值作为 `CalendarRound.worker_instance_id` 纳入当轮审批和两库租约摘要。它与授权代次 `generation` 分开，不接受请求头、环境变量、旧租约或历史回执提供的实例身份。实例编号本身不能授予权限。
2. 原任务构造的 `CalendarCloseHandoff` 只持有该编号、原件读端与 `retain_once`，不传 `worker`。它接收原始响应并核销，不能发放采集许可。专用进程把步骤 1 的原实例作为 `worker` 传入同一批准范围下的 `CalendarCloseHandoff`，只持有原件读端，不传 `retain_once`，不能核销。
3. 将专用进程的交接对象传给 [`build_calendar_capture_application`](../../apps/data_center/calendar_close_composition.py)，只把返回的 ASGI 应用交给监听器。该函数内部调用一次 `bind_calendar_capture_worker`，不签发租约、不占额、不发送请求。不得预先绑定、派生子进程、自动重载或直接暴露内部 Django 应用。专用配置下普通 `core.asgi` 和 `core.wsgi` 均拒绝启动。原任务持续负责授权与独占。

写入沪深每次认领和提交通知前，工作进程先在内存中锁定预期后继摘要。首次写入报错、提交结果不明或重建控制器都不撤销该预期。两库一起退回旧位置或改成同长度的另一段历史，仍须拒绝旧许可和新认领。进程重启后新实例不能接手旧租约。停机时由原任务先独立核对授权代次、历史、在途和原始回执，未决即停，禁止以重新批准或更换进程为由重发。此保护只用于否决请求，不能证明两库持久化、恢复域独立或整机连同进程内存一起还原后的历史连续性。

默认只接受直连 HTTPS。若由受管网关终止 TLS，启动时须将独立核准的网关单一 IP 作为 `gateway_ip` 传入。此模式逐次比对 ASGI 实际对端和网关重设的唯一 `X-Forwarded-Proto: https`。禁用服务器从代理头改写对端或协议的选项。只允许该网关访问监听器，保留原始 Host、路径及意图头。启用前须单独核验网关身份、TLS、路由及网络隔离，IP 匹配本身不提供身份认证。

获批域名必须明确列入 `ALLOWED_HOSTS`，Host（含已指定端口）须与原地址一致。只转交精确的采集 POST，要求原始路径和解码路径一致、无挂载前缀和查询参数、`Content-Type: application/json`。地址、路由、传输或关键头部不符返回 JSON `404`，不进入 Django。WebSocket 关闭码为 `1008`。绑定失效返回 JSON `503 CALENDAR_DISPATCH_UNVERIFIED`。转交后沿用原会话、CSRF、发布权限、意图校验及回执流程。普通服务的健康检查不能用来证明专用进程已就绪。

同一进程只绑定一次。普通进程直接配置控制器、父进程预绑定后派生子进程、绑定后移除或替换控制器、更换原件读端或接入留存写端都会阻断专项。更换进程或授权代次时，先停旧进程，保留原件和未决占额，由受管启动方重新核对后向新进程交接。禁止把启动重试当作请求重试。

原收盘任务和专用进程分别组装 [`CalendarCloseHandoff`](../../apps/data_center/calendar_close_composition.py)，仅专用进程把其 `controller` 注入 `CALENDAR_CAPTURE_CONTROLLER`。普通 Web、工作台和定时任务没有默认实例。控制器只接受原任务独立验证的 `CalendarRound`，两所意图按沪、深排序，绑定同一交易日、部署、范围、发布人、授权代次、截止时刻、采集前指针和业务库身份。真实写进程编号在认领时记录。原任务须在独占期间提供可信 UTC 时钟、重新认证原租约的 `reopen_guard` 和受管 HTTPS 采集地址。原执行方失联时不得转移继续权。

原任务须在审批前独立确认专用进程的完整 HTTPS 地址，写入 `CalendarRound.capture_url`。该值随整轮输入进入日志库与见证库的租约摘要，和供应商出网地址分开。两端组装时的地址、实际请求和响应地址、受保护的 `CalendarDelivery.capture_url` 均须逐字相同，包括显式端口。重开沪市原件时地址不符，禁止继续深市认领。缺地址的历史租约和回执保持原样，不能用当前配置或待验响应补填。切换地址须先核清原轮结果及占额，再按新范围审批，禁止重发。

原任务使用 `CalendarCloseHandoff.capture_post(intent_sha256)` 取得下一笔的 `url`、`headers`、`json` 和 `allow_redirects=False`。该方法核对两库历史、当轮授权和原件，不发送、不占额，也不代替原任务的独占、防重发、时钟或审批检查。原任务仍须使用专用受管会话，保留 CSRF、超时和禁重试设置。服务端在认领时再次核对。版本字段随 `CalendarRound` 进入两份租约摘要，随 `CalendarDelivery` 留存并在下一笔前复核。缺版本的旧租约和回执不得补填或用于新协议。

专用进程从写端实际派发记录生成 `X-Calendar-Receipt`，仅在原事务提交且通知已由见证重开后随 `201` 返回。普通进程不返回此头，响应 JSON 正文不变。该值为 64 位小写十六进制摘要，关联当日绑定、意图、物理请求 UUID、请求范围、完整快照引用、供应商正文摘要及三个时间点。它只用于比对，不能证明交付、授权或核销。缺失时保持未决，不能根据待验行补造响应。

原收盘任务收到每所真实响应后，须将未经重新组装的 `requests.Response` 交给 `accept_response(response, open_reader=...)`。固定请求地址、POST 请求体和意图头，拒绝重定向、重复 JSON 键、非预期字段或回执错配。只给原任务注入 `retain_once`，由原任务现有受保护的回执存储按授权代次和意图原子留存一次，禁止覆盖或另建账本。两端的 `originals.reopen` 必须独立认证并返回该键下所有原件，只有确证不存在才能返回空元组，读取失败必须阻断。不得保存会话、Cookie 或请求凭据。

沪市回执核对并重读成功后返回 `None`，仅可继续原深市流程。认领及扣额前均检查未用槽位没有历史回执。若两库同步倒退但留存回执仍在，禁止再认领。深市回执通过后才调用 `open_reader()` 取得同一目标的全新独立只读连接游标，执行 `settle_calendar_close` 并返回见证确认的共同后继摘要。任何异常均停止，保留原件、占额和未决状态，不重复接收、核销或派发。只有原受控发布流程可以决定后续激活。

共同后继已提交时，见证端用原封存值执行只读复核。按原授权代次和意图分别重开沪深两份真实回执，前后都要核实有效租约及两库同一份完整历史。缺少原封存值、任一回执无法唯一核实或两次读账不一致，均保留占额并停止。确认同一后继也不再派发、补写或重复核销。

受管方在业务库以外的日志库和见证库分别核对[外部存储结构](../deployment/calendar-close-journal.sql)。将两份 [`JournalIdentity`](../../apps/data_center/infrastructure/calendar_close_journal.py) 按 `store`、`independent` 的顺序交给 `CalendarCloseHandoff`。每份须独立确认 `system_identifier`、`database`、`database_oid`、`writer`、`reader` 和认证端点。两库及 `CalendarRound.target` 的集群标识须两两不同。业务目标库的独立读端另由原任务提供，不能拿研究池或见证库替代。

| 每库两个独立登录 | 受管方核对的有效权限 |
| --- | --- |
| 写、读共有 | 本库 `CONNECT`、`calendar_control` 的 `USAGE`、`lease` 和 `history` 的表级 `SELECT`、`pg_catalog.pg_control_system()` 的 `EXECUTE`。 |
| 仅写端增加 | `history` 表级 `INSERT` 和 `lease.guard` 列级 `UPDATE`，后者仅供 `FOR UPDATE` 锁行。只给历史表列级插入权或给租约整表更新权均不符合运行检查。 |
| 两端禁止 | 特权身份、角色成员关系、库或表所有权、转授权、签发租约、写 `lease.approval`、修改或清除历史。核对 PUBLIC 和列级授权，不能借用对象所有者。 |

日志库与见证库各自使用专用数据库。新建时由各自管理方撤销该库对 `PUBLIC` 的默认权限，再向指定身份授予 `CONNECT`。运行角色不得创建模式、临时表或专用模式中的对象。两库每次打开读写事务都核对库、模式、控制函数、表及列的转授权能力，拒绝专用数据库、模式、表或列上残留的 `PUBLIC` 授权。控制函数按运行角色实际权限检查，不能将已有执行权视为转授权许可。权限异常时在读取历史和追加之前停止，运行进程不执行授权修正。禁止对共享业务库套用这些建置操作。

`connect_writer`、`connect_reader` 分别返回独立认证、空闲且自动提交的新连接，登录与当前角色一致。两端均须主库、`read committed`、`fsync=on`、`synchronous_commit=on`，读事务只读。受管方须分别提供独立的权限、备份、恢复控制权与防回退依据，证明恢复业务库或研究池不会回滚日志库或见证库，恢复日志库也不会回滚见证库，反之亦然。不同实例编号不足以证明恢复隔离。

两端只接受受管方独立批准并预置的同一条有效租约。其 `approval` 是按 `canonical` 编码的当轮授权、写端和见证身份三元组的 SHA-256。授权包含批准的完整历史头和同一额度池内的累计上限，历史从该额度池首笔开始保留。原任务须另核既有消耗、跨日未决、有效期限与撤销，不能通过清空历史或更换存储恢复额度。没有受管输入时保持停用。

持久事件依次为沪市认领、沪市提交通知、深市认领、深市提交通知、核销意图及双所共同后继。每次追加先锁两侧租约并逐行比对完整历史，独立见证先提交。两库之间没有分布式原子提交，任何单边提交均阻断下一步，严禁自动修复或补发。已写核销意图但未见后继时只查证，不重复调用。撤回时先停止专项派发，由原授权方按同一租约行锁撤销两侧放行，停用两侧写端追加与锁行能力。保留独立只读核对、两侧历史、原始回执及未决占额。

#### 请求与响应

普通请求体仅含交易所和完整日期范围。专项请求在下面三个字段之外还必须包含 `"capture_protocol": "calendar-close-v1"`，并携带意图头。

```json
{
  "exchange": "SSE",
  "coverage_start": "2026-10-01",
  "coverage_end": "2026-10-31"
}
```

日期必须是 `YYYY-MM-DD`，起始日不得晚于结束日。`exchange` 是必填原样字符串；没有默认交易所或默认日期。成功时返回 `201 Created`，`data.publication_status` 为 `unpublished`，其中 `snapshot_reference` 是后续预览需要的完整 source/RawPayload 引用。`data.preview_intent` 已包含可供下一步原样回传的 `{ "snapshot_reference": ... }`。

响应共同声明：

```json
{
  "must_not_execute": true,
  "must_not_use_for_decision": true,
  "blocked_reason": "exchange_calendar_reference_only",
  "freshness": {
    "source_observed_at": null,
    "source_available_at": null,
    "source_time_status": "not_provided"
  }
}
```

`first_seen_at`/`recorded_at` 是本地响应完成与入库知识时间，不是交易所发布时间或源观测时间。上游未提供的 source clock 保持 `null`。采集执行时会调用既有已配置的 Tushare `trade_cal` capture 路径；本文没有新增 Provider RPC、Provider 配置或请求，也没有执行真实供应商调用。执行前的目录、binding、TTL、ProviderConfig 和秘密快照前置条件见[日历采集配置合同](a-share-calendar-capture-configuration.md)。采集只保存未发布快照，不移动 current pointer，也不会新建授权或授予权限。

### 2. 对保存的精确快照生成预览

把采集响应中的 `data.preview_intent` 对象原样作为下一次 POST 的 JSON body。其唯一字段 `snapshot_reference` 必须完整包含：

```json
{
  "snapshot_id": "<capture 返回的 UUID>",
  "exchange": "SSE",
  "coverage_start": "2026-10-01",
  "coverage_end": "2026-10-31",
  "content_hash": "sha256:<64 位小写十六进制>",
  "record_digest": "sha256:<64 位小写十六进制>",
  "raw_payload_id": "<capture 返回的 UUID>",
  "raw_payload_hash": "sha256:<64 位小写十六进制>",
  "raw_record_digest": "sha256:<64 位小写十六进制>"
}
```

这只是字段形状示意；实际请求必须使用上一步返回的值，不能填写占位符。服务端按精确引用重新读取并验证快照、原始 payload、目录、TTL 和 current pointer，不会用 `latest` 替代，也不接受客户端提交 seal。

成功返回 `200 OK`，`data.publication_status` 为 `preview`。服务端返回目录身份 `identity`、响应过期时刻、完整 pointer CAS 预期和 `confirmation_intent`。客户端应把整个 `confirmation_intent` 对象原样保存并回传；不要挑字段、重建 hash、改时间或自行生成 activation ID。

### 3. 原样确认预览

POST body 必须是预览响应中的 `data.confirmation_intent` 本身，字段为：

```json
{
  "snapshot_reference": { "...": "完整精确 source reference" },
  "expected_identity": {
    "dataset_key": "<preview 返回值>",
    "contract_version": "<preview 返回值>",
    "schema_version": "<preview 返回值>",
    "policy_identity": "<preview 返回值>",
    "policy_version": "<preview 返回值>",
    "calendar_response_max_age_seconds": 3600
  },
  "expected_pointer": {
    "dataset_key": "<preview 返回值>",
    "publication_key": "<preview 返回值>",
    "pointer_id": null,
    "publication_id": null,
    "publication_hash": null,
    "activation_id": null,
    "updated_at": null
  },
  "activation_id": "<preview 返回值>",
  "expected_publication_hash": "<preview 返回的 64 位小写十六进制>",
  "preview_hash": "<preview 返回的 64 位小写十六进制>"
}
```

以上代码只示意字段形状；所有占位值都必须使用服务端原响应，`3600` 只表示该字段是 JSON 整数，不是默认或配置值。上例的 absent pointer 只适用于首次发布。若预览返回现有 current，`expected_pointer` 必须完整 echo 其中的 pointer 行 ID、publication ID/hash、activation ID 和 UTC `updated_at`；不能把 present pointer 改为空或只传部分字段。服务器会在确认时重新读取精确来源、目录、TTL、pointer 和权限。任何竞态、目录变化、过期或不一致都会阻断，不会按客户端快照强制写入。

`preview_hash` 是不带密钥的内容校验值，用来检测回显是否变化；它不是签名、权限凭据、预览历史证明或可单独使用的确认 token。新发布响应为 `201 Created`；forward 发布和精确当前赢家重试为 `200 OK`。成功返回 `data.publication_status: "published"`、transition 与有限发布元数据，不返回 seal、原始响应正文或 Audit 对象。

确认只支持首次发布、同范围 forward 和精确当前赢家重试。首次发布要求 pointer 与历史均为空；forward 必须提交完整旧 pointer CAS 并保持其行 ID，发布时间严格向前。精确重试只接受同一当前赢家及原 actor 当前仍有效的发布权限，返回原 publication 身份/时钟而不追加或修复 Audit。已 supersede 的旧版本不能作为历史查询、回滚目标或重新激活目标；本接口没有历史 rollback/reinstate 路径。

## 读取当前日历

GET 仅带两个 query 参数：

```text
?dataset_key=<精确 dataset key>&exchange=SSE
```

`dataset_key` 和 `exchange` 必须是唯一、非空且不带空白填充的字符串。重复参数、额外 `as_of`/`using`/`database_alias`/actor/TTL 参数都会拒绝。knowledge cutoff 来自服务器 UTC clock，不接受客户端历史时点。

存在精确 current 时返回 `200 OK`，包含当前 publication 的有限元信息、服务端 `as_of` 和 `calendar_days`。没有 current 时返回 `404` 和 `CALENDAR_CURRENT_PUBLICATION_NOT_FOUND`。读取只核验 exact current pointer、对应发布记录及正式 Audit 完整性；它不查询 `latest`、其他 scope 或 superseded 历史，也不要求当前读者拥有发布权或仍是原发布者。HTTP 层要求已认证 session；本地 view 与路由接线已存在。

响应仍声明 `must_not_execute=true`、`must_not_use_for_decision=true` 和 `exchange_calendar_reference_only`。它只提供交易所开闭日参考，不证明交易时段/阶段、证券状态、停牌、价格限制、账户可交易权限、T+1 可卖量或券商执行条件。

## 状态码与验收边界

视图/OpenAPI 合同中的成功状态为：采集 `201`，预览 `200`，确认首次发布 `201`、forward/精确重试 `200`，current 读取 `200` 或缺失 `404`。标准 JSON 错误 envelope 使用 `error` 和稳定 `code`。预期错误包括：输入/未知字段 `400`、认证 proof 无法与数据库身份绑定 `401`、未认证或无发布权 `403`、错误方法 `405`、不接受 JSON 响应 `406`、写入媒体类型错误 `415`、typed 业务校验失败 `422`、CAS/目录或时钟冲突 `409`、来源或精确证据不可用 `503`。真实 HTTP 组件已确认匿名 Session 请求返回 `403`；`401` 是身份 proof 无法绑定时的业务异常合同，两者应区别处理。

最新定向 Native 结果为 **81 项：75 项 serializer/presenter/view 等直接单元测试，另有 6 项通过 Django APIClient 执行的真实 SessionAuthentication、CSRF 与 API 组件旅程**。这 6 项验证 capture/preview/confirm/current 的 HTTP 边界，不是浏览器或 TUI 测试；response stream closed 断言只针对响应对象，不代表客户端 session pool 已关闭。独立暂存源码导出另有 485 passed / 27 PostgreSQL-only skipped；这些组合重叠，不能累计为唯一用例。类型、风格、覆盖、架构与生成投影门禁已通过，完整证据见阶段检查点。生产部署验收仍 pending。本文未执行真实 Provider 请求、权限授予、catalog seed、生产发布、部署或实盘验证。

## 工作台的服务端预览交接

新增工作台入口复用上述真实 Session、CSRF 和发布 owner，不要求用户回填底层 snapshot/CAS JSON。四个新路径均以 `/api/data-center/exchange-calendars/workbench/` 为前缀：

| 方法与后缀 | 输入 | 结果 |
| --- | --- | --- |
| GET `scope/` | 不接受 query | 唯一配置概览，或稳定 blocked reason；秘密和 Provider runtime 明确未检查 |
| GET `current/` | 仅一个显式 exchange | 按唯一配置 dataset 读取 exact current，或配置 blocked / current not_found |
| POST `prepare/` | exchange、coverage_start、coverage_end | 采集和预览成功返回 201；安全可见摘要与专用机器交接分开 |
| POST `confirm/` | 仅 confirmation_token | owner 重验原源/权限/窗口/CAS；首次 201，forward 或 exact retry 200 |

prepare 中采集和预览分别由既有 owner 拥有自己的 default 事务，不构成跨步骤原子事务；采集后预览或密钥不可用仍可能保留源快照。响应专用顶层 continuation 包含 action_key=data-center.calendar-workbench-confirm、input.confirmation_token 与 expires_at，不能放入可见表格、调试区、审计结果、URL 或持久浏览器存储。该交接不代表授权或一次性消费，确认仍由当前 Session 与发布权限重验。服务端令牌绑定 actor/session、完整原 intent、first_seen 与原合同 TTL，不因重试续期。密钥更换须清缓存或重启，旧令牌失效后须重新准备。

GET current 不要求发布权限，只接受一个 exchange，拒绝重复值及客户端指定 dataset、actor、alias 或 as_of。配置 selector 与 exact-current owner 分别拥有外层事务，不宣称两次读取是同一跨读快照。新配置 TTL 不重算旧 publication 的 response_expires_at；缺 current 不读取旧 history 冒充 current。上游观测时间未知仍为 null，所有成功日历参考仍不可用于交易或投资决策。原显式 dataset current 路径保持可用。

这些是 HTTP 合同；通用 TUI 交接、专用 screen 接线、实际浏览器完成主任务和真实供应商须各自验收，不能从路由可解析推导已完成。

## 只读日历接线与读取回归（2026-10-22）

日历读取现在通过独立 composition 取得 `TradingCalendarEvidencePort`，复用已配置的 Provider 路由，不再要求先构造历史价格写入审计器。原请求区间、来源、新鲜度和完整性检查保持；历史行情写入仍缺一不可地要求审计凭据。组件测试使用真实 Provider 注册、适配器及服务组装，只替换外部客户端响应与测试配置，核对精确区间和来源，并验证未调用历史行情写入。

配套的治理队列读取在遇到已识别的 `AgomTradeProException` 且状态为 `503` 时，保留原错误字段及状态，同时发布 `success=false`、`must_not_use_for_decision=true` 和 `blocked_reason=governance_queue_unavailable`。其他异常继续传播。空压力情景目录仍按原合同返回明确的 JSON `503`；静态读取测试对该分支使用确定的空目录，并另跑既有正常情景 API/用例测试，没有放宽全部读取端点的错误断言。

本批资格对应候选 manifest `fe8ae8978ba318a7aa341b641347e38d413dd859bd6620a2601515d02e8fbe6c`，隔离源码基底为 `6486369d12db11476e2785e1b79bb7418d98e465`；共享采用的业务父版本为 `5140c80460557a23ab8edd071ba142dfc9d12cfc`。

| 验证范围 | 实际结果 |
| --- | --- |
| Native PostgreSQL 五个完整测试模块 | 433 passed，零失败、错误及跳过；原三个模块的 424 项及另外两个情景模块的 9 项身份完整匹配 |
| 类型检查 | 3 个生产文件增量 mypy 零新错，默认全量债务门禁零错误；没有调整债务基线 |
| 导入、网络与恢复 | 3,110 个已加载模块来源/哈希核对通过，未模拟外部 HTTP 尝试为零，10,403 个基底文件完整恢复，无额外 Python 文件及存活的自有子进程 |
| 官方生成与门禁 | 43 个源码覆盖项用于独立的 15 项生成/契约检查，全部通过；生成七份治理/OpenAPI 产物，仅采用相对已提交父版本实际变化的产物 |
| 其中的接口护栏 | 文档路由模块 8 passed、SDK/MCP 工具执行模块 139 passed，均零失败、错误及跳过，导入与 HTTP 边界通过 |
| 共享采用检查 | 模块地图、模块循环依赖、架构增量三项通过；3 个生产文件零架构违规，最大 757 非空行 |

三份 OpenAPI 均通过正式生成命令在 PostgreSQL 设置下重建，包含治理队列描述、既有只读巡检响应字段，以及数据库对应的整数范围；没有手工裁剪生成结果。本批不改 SDK/MCP 路径或参数，治理队列没有新增 SDK/MCP 包装入口，因此没有扩展 SDK 方法签名。上述 433 项测试与另外两组接口护栏属于不同的执行范围，不能据此宣称整个 43 项源码覆盖组合已通过同一套 433 项测试，更不能转记为最终发布 SHA 的 CI/S6 资格。

R1 的运行超时及 26 passed/2 failed 诊断、R2 的收集超时及后续 28 项诊断通过、R3 的运行超时、压力情景单项失败及修正后通过均保留原件。R3 控制器描述字段及 R4 继承的 `424` 描述字段与实际执行不一致，索引分别列出勘误；最终 R4 的实测收集数与 JUnit 均为 `433`，没有重写旧 manifest。Git 对六个采用文件仅作 CRLF→LF 规范化，暂存内容与验收原件规范化后的字节完全相同，映射哈希已记录。

唯一的本机证据索引为 `artifacts/ash-calendar-read-composition-2026-10-22/INDEX.json`，SHA-256 `7821f1a754b9648c20f983f57dbf030204579bae18624fa3eaf80246f7d71543`；Root 独立回读 390 条来源记录、316 个归档文件，零哈希/大小不一致。该目录在 Git 忽略范围内，仅本机可用。本批没有真实 Provider 请求、生产配置激活、部署、下单或浏览器主任务验收，也不构成账户 613 的生产 M1 验收。
