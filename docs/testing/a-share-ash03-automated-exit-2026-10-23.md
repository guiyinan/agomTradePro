# ASH-03 自动止损止盈旧写账路径隔离（2026-10-23）

本批保留止损、止盈条件观察，将触发与执行确认分开；触发旧自动退出也只返回观察及阻断结果，不再直接新增 SELL 流水、改持仓或记录成交。手工账户兼容行为与 REAL 镜像保持原合同。正向合格自动卖出及 ASH-03 第七组整体验收继续开放。

观察价格须有精确证券身份、正有限非布尔数值、realtime/non-fallback 标记及 aware 源观测时间；未知、未来时钟及历史回退不可用，不另造本地新鲜度阈值。通知保留来源和原时间，明确没有提交自动卖出或确认平仓。Trailing 只允许更新最高值、源时间和 ORM 更新时间；未证明并发 CAS。

未知阶段不自动重试；已有成功观察与另一未知阶段组合为 partial，未知分母及写入数量保持 null，Task Monitor 的 business_success 为 false。盈亏运算移入小型纯 Domain 模块，原 Decimal 算法保持一致，比例为小数比率；没有向超过千行的既有 Domain 服务继续加代码。

| 同一 Python 候选的检查 | 实际结果 |
| --- | --- |
| PostgreSQL / SQLite | 六个完整模块各 83 passed，均 0 failure/error/skip；整批 327.735 / 1200 秒，7,485 项 Python 输入前后相同。 |
| Domain 覆盖 | 复用上述用例模块完整 36 项，9/9 有效行覆盖 100%；零分支，分支比例为不适用。该 36 项不另算新的独立用例集合。 |
| 类型 | 四个生产文件增量检查 0 新错误、0 历史错误；默认全库债务 0 errors / 0 files，未提高基线。 |
| 格式及边界 | 十个 Python 文件 Black/isort/Ruff、完整/增量架构及 audit、App 循环、治理与四个生产文件增长检查通过。 |
| 官方生成 | R9 八项命令全部通过，四份输出由官方工具生成；386.974 / 1200 秒。隔离候选 10,448 文件 / 7,484 Python；额外一项外来测试仅用于 Source 保全，不进入候选。 |
| 还原与采用 | 独立核对 10,403 个原始基线文件全部原样恢复，额外文件及残留锁为零；四份输出已采用，其他工作区改动和 Git 暂存标志保持。 |

测试使用合成行情及隔离数据库，只证明上述开发合同。生产账户 613 尚待主计划 §19.96 的真实九项验收；没有部署、启用生产配置或写生产账本/订单，production acceptance 为 null。开发提交 CI 与同 SHA 完整 RC/S6 另行验证。

旧 writer 的测试先真实写出 SELL Transaction、修改 Position 和 StopLossTrigger，随后完整账本不变断言失败；该 RED 为一个失败、零 error/skip，67.426 秒。最终 GREEN 的账本断言保留。

历史原件同批保留：R4 在 pytest 前因环境探针失败；首个 GREEN 为 81 passed / 2 个测试契约失败；初次类型检查有三个既有 Celery 装饰器 misc 注释缺失。修正后没有放宽业务断言或类型基线。旧 12 路径双库及 R8 通过只归历史候选。暂存检查发现文档尾部空 CRLF，修复只删除这两个字节，Python 输入和已通过的运行资格不变；最初 LF 假设的准备失败也保留。

| 身份与本机原件 | SHA-256 |
| --- | --- |
| 运行候选 candidate-final-domain.json | 64c30e5ae5688965a73393a34d5a55d20e071ad4f1e97fcc1433ce7e3a8d726b |
| 文档空行修正后 candidate-doc-final.json | a0d59f064fbed06c24ba492bf25257aa525a73453fca80d0f33f40211e9bcdca |
| 双库最终审计 | baee14965c06c5dbbe09e8f17fd860c82670ac932eebee0ff1b345da02902261 |
| R9 官方运行 receipt | 56c313f810923f5779810d4d9971a364927d945952ddaa191012e4639db73586 |
| 本机归档 `artifacts/ash03-automated-exit-2026-10-23/INDEX.json` | 8cfb6aa4c644590e9144c58c8546dda06e407851a8cc2fc8d5d2b9789f45bc03 |

原件位置、逐项哈希、实际控制器、输入、JUnit、日志与各历史候选身份见此单一归档索引；仅本机可用，未上传 Git 或远端。代码与生成输出的规范 Git tree 为 `5c438987369738db504c18504748db2b91f49bc0`；最后两个 Markdown 文件只补验收说明与主计划进度。

CI 兼容补记：开发提交 `f62f1c9d137b66d7cb54f983e9383b2924839b1d` 的双版本 Fast 各为 790 passed / 4 failed / 159 skipped；四个失败均为旧测试导入已移除的私有 `_MarketDataAdapter`。其余五项 CI 成功；Fast 原时限 No-DB 为 13,169 passed + 24 subtests，外层 117.33 / 120 秒。原失败保留，不重跑旧候选或拼接成发布资格。

本次仅迁移四个测试到当前默认工厂与 metadata 通道，验证逐证券身份、来源/观测时间、提供者异常，以及配置可用但无元数据时禁止标量回退；原通知测试类与 fixtures 的 AST 不变，生产 Python 未改。完整通知组件 15 项和止损用例 36 项同次通过，共 51 passed、零 failure/error/skip；使用隔离内存 SQLite、邮件关闭及内存邮件后端，HTTP 尝试为零，7,485 个 Python 输入前后一致。

本次审计 SHA-256 `ef76c4dfd7db195b243b1cbdc77965f965a770d0b8b53f2a20b7892c1b510414`，实际运行 40.881 / 300 秒；同一事项归档已追加原 CI 与本次结果，当前 INDEX SHA-256 `5acc889979c337b661b0da0219ea30dc7e1eb48335957d02f99f3cc2d7abdef3`，旧索引 `8cfb6aa4c644590e9144c58c8546dda06e407851a8cc2fc8d5d2b9789f45bc03` 原样留存。没有路径或模块变化，官方测试分类仍为 component，生成投影无需变化；新提交 CI、完整 RC/S6 和生产 613 验收仍须另行完成。

## 2026-10-31 自动成交回读核对

现行自动 BUY/SELL 适配器已经调用普通结算，但返回后只检查了类型。此次在运行键已开始且手工结算调用已返回的边界，复核回执的账户、键、方向、证券、数量和价格，以及成交对象的回执编号、账户、证券、方向、订单日期、执行日期与完成状态；任一不符保持结果不确定，不把其他成交计作本次自动成交，也不自动重入。

六个篡改回读反例在原实现上真实失败，修复后连同自动执行、Engine outcome 与 invocation 的单元回归 **50 passed**。生产文件增量 mypy 为 0 新错误，全库债务为 0；Black、isort、Ruff 通过。原生 PostgreSQL 正向 SELL 成功入账及用户流程仍未验收；本次结果核对不据此关闭 ASH-03 第 7 组。

本机原件位于 `D:/githv/agomTradePro/.tmp/ash03-auto-sell-readback-20261031/`：`red.log` SHA-256 `3ee99bf63dd63bb60fffd8b454e5ba7ccb8369e16dbdf47d11e3ea9cad82ec22`；隔离副本 `green.log` SHA-256 `f96ad17e615754ce1eff7c25cc07675e4c8fc621a9ff1825dba9f570946d4cee`；正式工作树 `main-green.log` SHA-256 `ebcf25d2ee34c6b9d3cfe4a9ee7e68c52acdc2b77b6b0419df4b55857fbea718`；`mypy-regression.log` SHA-256 `1696369e79514135c6c84d87d82a0fc9c6a7026a4b6fda77e8a7e9b50eef135b`；`mypy-debt.log` SHA-256 `def6c561b37227470bcda90c8450d9837ca85dd34af34d05e7d6af2afdf85ab1`。原件仅本机保留，正式提交以其 Git tree 识别候选。


## 2026-11-01 原生 PostgreSQL 正向 SELL 与同键重放

承接开发分支 `08fa2eeab`，本 Goal 只补既有真实自动交易引擎 → 普通结算的正向 SELL 开发证据。Luna max 在原 `test_auto_trading_current_reference_t1.py` 复用现有来源、日历、费用和账户夹具补成功入账及同 invocation 重放；另一 Luna max 只读复核费用、现金、持仓及回执断言，Root 负责独占本地 PostgreSQL 资源和一次合批验证。原正向 BUY 与 SELL 回滚用例一同运行，不扩大成所有模拟交易回归。

数据库使用本轮新建的独立 loopback cluster、独立源库和明确不同的 TEST.NAME，迁移保持启用；不连接既有业务库或其他 QA 库。来源、风险与费用是现有开发夹具，不能据此授予真实供应商、真实账户或实盘执行资格。完整命令、输入、JUnit、数据库身份与结果保留在本机 `.tmp/ash03-auto-sell-readback-20261031/native-pg-20261101/`，本节只保留精简结论。当前是实施范围，实际结果随后补齐。

结果：原模块 **5 passed、零失败/错误/跳过**（76.05 秒），含新增 legacy/strategy 两个正向 SELL、既有一个 BUY 和两个 SELL 写入失败全回滚。两个正向分支均要求整批/账户 `SUCCESS` 且 issues 为空，真实存入 1,000 股 SELL 及不可变结算绑定，从持久成交重建回执并核对账户/证券/原键/数量/价格。合成输入下成交金额 100,000，佣金/过户费/印花税/滑点分别为 30/2/50/100，费用合计 182，净入现金 99,818；账户现金从 100,000 到 199,818，市值清零、总值等于现金，持仓删除、成交计数为一。同 invocation 键返回原已完成结果，成交和余额不再变化；这是 invocation 层的重放，不冒称再次进入结算层取得 `receipt.replayed=true`。

原生数据库 SQL 身份与 TEST.NAME 均为本轮独立测试库，567 项迁移完成。最终测试输入哈希前后一致，Black/isort/Ruff 通过，独立 Luna max 复核的正向 outcome 缺口已在首次运行前补强。生产 Python、模型、迁移、来源和路由完全未改，因此复用 `08fa2eeab` 已有生产门禁，不重跑全库 mypy、统一投影或浏览器。早期准备脚本缺 PYTHONPATH 的失败及成功重试原件保留；本轮 PostgreSQL 已正常停止，自有数据库/cluster 留作本机证据，其他实例未动。

唯一精简索引为 `.tmp/ash03-auto-sell-readback-20261031/native-pg-20261101/verification-index.json`，SHA-256 `f07884f16314510407631401f42091cdaf6922d2e8586e3e1047b36a0e4fe099`；正式提交/推送另记同目录 `delivery.json`。原件仅本机可用。回滚仅撤回本次测试和相关退出说明；本次证明真实 Engine/UoW 的本地正向 SELL 与去重，不证明合成上游风险/行情的生产资格。普通用户端流程、真实来源和账户 613 验收仍开放，ASH-03 第 7 组及整单元不关闭。

## 2026-11-26 隔离 PostgreSQL 自动买入与 T+1

旧夹具直接写入模拟账户表，税款覆盖读取器查到的正式账户映射为 0 条，自动买入返回 `BUY_EXECUTION_OUTCOME_UNKNOWN`。本次验收先通过带 Session 和 CSRF 的公开建账接口创建普通用户的模拟账户，按固定的执行时点重读正式建账绑定，再用实际税款覆盖读取器核对该新账户的覆盖状态为 `COMPLETE`、税款占用金额为 0。

在 2026-10-16 的测试交易日，真实自动执行入口确认一笔 200 股买入。成交记录为待结算，持仓 200 股，当日可卖 0 股，记录的解禁日为 2026-10-19。用例验证解禁日的计算；跨日释放属于另一项验收。行情、风险输入和资金均来自隔离测试场景。

原始失败见 [Nightly PostgreSQL 作业](https://github.com/guiyinan/agomTradePro/actions/runs/45670383021/job/139403758144)。本机复现记录与验收原件保存在 `.tmp/szse-renewal-b/` 下的 `auto-map-count.txt`、`auto-map-check.log` 和 `ash03-public-complete.xml`。

## 自动卖出盈亏和重放核对

在原有原生 PostgreSQL 用例中，旧版引擎和策略两条卖出路径均以 90,000 元持仓成本、100,000 元成交额和 182 元费用入账，已实现盈利为 9,818 元，盈利交易计数为 1。普通用户入口的止损和策略用例使用另一组成本为 125,000 元的持仓，分别亏损 115,070.13 元和 25,182 元，盈利交易计数均为 0。

每条路径都先核对已知成本、已实现盈亏和结算交易日，再用同一调用键重放，从数据库重读成交与账户，核对原成交和盈利笔数保持不变。金额来自隔离测试夹具，仅用于模拟交易回归。
