# OP-2：只读遥测与因果证据账本

## 交付

`opspilot/telemetry.py` 用 GET 读取本地 Prometheus、Jaeger、业务服务日志和部署记录。端点必须指向 HTTP loopback；请求限制 24 小时时间窗、1–1000 条、3 秒超时和 2 MB 响应。所有 adapter 使用半开 UTC 窗口 `[start,end)`，先筛窗再套全局 limit。适配器归一化记录，生成稳定 source reference；真值清单不参与查询。

`opspilot/live_investigation.py` 建立五类机制的候选账本：连接池耗尽、支付超时、错误发布、慢 SQL、重试放大。支持与反证逐条保留来源引用。Jaeger parent span 构成服务依赖边。通常至少两个独立来源支持、至少两条支持记录且无反证时才标高置信；支付超时还必须有同一请求的 orders→payment parent 链。该分数是规则排序值，不是概率或统计校准结果。

质量检查报告：来源缺失、日志缺 trace ID、采样覆盖率粗估、同 trace 日志/span 时钟偏差、部署记录顺序异常。系统不将缺失观测当作否定证据。当前时间偏差检查只覆盖同 trace 日志与 span；采样覆盖率是粗略比例，需真实实验校验。

通过 `.\scripts\run_mcp.ps1 -Source live` 启动实时 MCP。工具只有 `query_live_metrics`、`query_live_logs`、`query_live_traces`、`query_live_deployments`、`investigate_live_incident`。它们都要求显式 UTC 时间窗和行数上限；端点只接受 loopback。MCP 不提供注入、清除或其他写操作。

## 验证

单元测试用固定 HTTP 响应替身检查 GET、loopback、时间/数量边界、稳定引用、全局行数上限、反证弃答、超时与重试分离、部署乱序和 MCP 工具清单。Python 3.11 Docker 服务烟测及后续新开发窗口已实际读取 Prometheus、日志、Jaeger trace 和部署记录；窗口和费用条件见[最终升级验收](../../reports/final-upgrade-acceptance.md)。这只证明本地合成实验集成，不证明生产遥测覆盖。

trace adapter 要求 Jaeger span 同时带非空 `traceID` 与 `spanID`。缺任一来源身份的 malformed span 会被丢弃；只有这类 span 时调查必须弃答，且不得生成 evidence reference。该边界由合成 HTTP fixture 离线验证，不代表生产 Collector 验收。

调查报告对每类来源都输出 `sources` 详情：状态 `ok`、`empty`、`partial` 或 `error`，请求时间窗、查询参数、记录数、source/record ID 引用、服务级状态与失败类型。HTTP 200 且筛窗后无匹配记录标记 `empty`；部分端点失败即使没有记录也标 `partial`；全部日志/trace 子端点失败标 `error`。整类 logs 503 与单服务 503 都由离线 HTTP fake 覆盖。冲突的 v2 deployment 与其前置 DNS 错误保留支持/反证和两条来源引用，报告弃答，不拼出确定根因。未启动 Docker 或模型；这是 adapter 集成回归，不是 live 遥测验收。

新增 adapter 边界回归：metrics 窗外点不占全局 limit，limit=1 仅返回窗内记录，重复查询 source ID 稳定；缺 `record_id` 的 deployment 由规范化内容生成稳定 `deployments:` 引用。既有 fixture 同时覆盖 logs/metrics/Jaeger/deployments 时间窗、全局 limit、乱序部署、trace ID/span ID 缺失和同 trace 时钟漂移。缺 trace 时必须弃答，不能生成 trace 引用。

支付超时根因另要求请求级因果链：同一 trace 的 orders 超时日志，关联到 payment/charge span，且该 span 的 parent 链经过 orders/orders，日志与 span 起始时间偏差不超过 2 秒。报告将此列为 `causal_trace_link` 并保留两条 source refs。不同 trace 或超出偏差的日志/span 只标 `cross_source_correlation_only`，同时警告并拒绝把 payment timeout 列为 root cause。其余 source 支持仍按各自显式机制规则判断，不把同窗共现自动等同于因果。

定向回归 `tests/test_live_telemetry.py tests/test_op2_telemetry_robustness.py tests/test_op2_source_status.py`：`41 passed, 8 subtests passed`。不启动 Docker/模型。宿主 Docker 验证先运行 `.\lab\smoke.ps1`，再运行 `.\scripts\run_mcp.ps1 -Source live`，并对同一 UTC 窗口调用 `investigate_live_incident`；本轮未跑宿主流程。

MCP 工具清单与标准客户端互操作有离线测试；本次未再启动 MCP 服务对真实 Docker 遥测执行工具调用。生产连接仍不支持。

## 2026-11-16 调查入口时间窗与条数边界

复核发现 adapter 会拒绝无时区时间、超过 24 小时的窗口及 limit 不在
1–1000 的查询；investigate_live 自身却只检查 start/end 顺序。它可在自定义
telemetry 实现下接受无时区时间，并由宿主时区解释；也会把非法 limit 传入查询。
现在调查入口在创建/调用 adapter 前统一调用 LabTelemetry._bounds，复用同一
UTC 时区、24 小时窗口与 limit 契约。回归以禁止任何查询的 fake 验证所有非法输入
均先失败。定向测试：45 passed、19 subtests passed。未启动 Docker、未调用模型或外网。

仍需用户宿主复测 Docker 合成服务、只读 MCP 工具和同窗调查流程；离线 fake 不证明
现场容器与遥测链路可用。


## 2026-11-14 证据快照清单

`capture_lab_snapshot.py` 对成功快照及缺少来源的失败快照均写入共享 `op_run_manifest` 侧车记录，绑定原始快照哈希、来源数量、共同查询窗口和 Git revision；快照不适用真值，模型调用与费用均为 0。现有 OP-2 子集的三份冻结快照已在本地核对哈希、来源结构及查询窗口，逐例与汇总清单见 [快照清单审计](../../reports/op2-snapshot-manifest-audit-2026-11-15.json)。原始采集时间未记录，审计不评价外部授权，也没有调用模型。

## 2026-11-14 冻结证据只读复核

新增 `tests/test_op2_frozen_snapshot_readonly.py`，直接用登记的 `missing_pool_evidence` 与 `contradictory_payment` 快照驱动只读调查；查询必须沿用快照共同时间窗与条数上限，所有 evidence reference 必须能解析回输入记录。两案规则调查均保持弃答；把来源记录清空后，要求无根因、无引用。已有 `test_live_telemetry.py` 与 `test_op2_source_status.py` 覆盖半开窗、筛窗后限条、stable source pointers、来源错误/空结果和矛盾发布引用。离线汇总见 [OP-2/OP-3 冻结输入审计](../../reports/op2-op3-offline-preflight-audit-2026-11-15.json)。不改变模型 Agent 报告或根因标签；这不是 live service 验收。

## 2026-11-15 bad_release 跨信号关联回归

用户宿主输出确认本次 checkout 返回 HTTP `502`，同一报告时间窗内 orders 日志有 `inventory-v2` DNS 失败，deployment 记录为 orders `v2`。这是用户回传的宿主事实；本机未重启或查询容器。此前另一轮 checkout 的 HTTP `504`，以及错误 API 端口/时间窗查询得到的 deployment `0`，都保持为旧记录，不并入本次结论；背景见[宿主取证记录](op-audit-2026-11-11.md)。

`tests/test_live_telemetry.py` 新增固定合成 bad_release 证据：同一 UTC 窗口内先有 orders/v2 deployment，再有绑定唯一 order ID 的 inventory DNS 错误日志；日志与 orders/v2 span 共享 trace ID，orders span 由 gateway checkout span 调用。调查报告分别列出 deployment→同版本错误和日志→同请求 span 两条关联，并把 span 纳入证据引用。该 trace 关联是合成回归证据，不冒充用户宿主输出。

反例覆盖 trace ID、order ID、service、版本不一致，以及 span 恰好位于窗口 end。此时不创建同请求 trace link，报告写入 `unlinked_request_trace` 缺口；deployment/log 时间关联与 trace 关联分开呈现。调查入口会再次执行 UTC 半开窗过滤，避免错误窗口记录参与推断；已有反例继续验证错误早于 deployment 时保留反证并弃答。定向回归 `tests.test_live_telemetry tests.test_op2_source_status tests.test_op2_telemetry_robustness tests.test_op2_frozen_snapshot_readonly tests.test_lab_checkout_e2e tests.test_strategy_eval`：63 项通过；未调用模型或外部 API，未启动 Docker。

## 2026-11-15 宿主矩阵半开时间窗边界修复

审计发现 PowerShell `Test-InEvidenceWindow` 和 Jaeger `Get-WindowSpans` 将 end 边界也纳入窗口，与 Python adapter 的 `[start,end)` 不一致。现在日志/deployment 时刻用 `instant < end`；Jaeger microsecond `startTime` 转为 .NET ticks 比较，避免先降到毫秒导致边界漂移。新增 PowerShell 回归检查 start 前、start、end 前和 end 精确值；只有 `[start,end)` 内信号保留。

同轮离线复核现有 OP-2 adapter：请求限 24h 和 1–1000 条、先筛窗再全局限量、stable source pointer、source missing/partial/error、乱序 deployment、矛盾信号弃答都有既有测试。`tests/test_op1_host_matrix.py tests/test_live_telemetry.py tests/test_op2_telemetry_robustness.py tests/test_op2_source_status.py tests/test_op2_frozen_snapshot_readonly.py tests/test_lab_time_window.py`：59 项和 18 子测试通过；未启动 MCP/服务或模型。

## 2026-11-15 新 bad_release 窗口 MCP 宿主验收

`.\lab\verify-bad-release.ps1 -VerifyMcp` 在全新隔离项目中启动合成 `bad_release`，通过 Python MCP 标准客户端的 stdio transport 完成 initialize 与 tools/list。验证确认只暴露既有五个只读工具，然后对同一 UTC 窗口调用 logs、deployments、traces 与 `investigate_live_incident`。结果绑定唯一 order ID、run ID、orders/v2 deployment、inventory-v2 DNS 错误日志和同订单/同 trace 的 orders span；只读调查结果引用了这三类记录。

完整结构化结果见[新窗口 MCP 宿主验收报告](../../reports/op2-mcp-bad-release-host-a06d8717-5d71-497c-af8b-04dfbea9029f.json)。cleanup 显示容器清空，卷保留。测试只访问本地合成实验台，没有调用模型或生产遥测；这补齐新 Docker 故障窗口上的 MCP 全链路证据，不构成生产连接验收。离线回归 `tests.test_op2_mcp_host_validation tests.test_mcp tests.test_live_telemetry tests.test_op2_telemetry_robustness tests.test_op2_source_status`：49 项通过。


## 2026-11-30 bad_release MCP 宿主复核摘要

指定宿主报告的白名单字段确认：合成 checkout 返回 HTTP 502，MCP 验证通过，五个只读工具均已登记调用，容器清理后为空；数据卷保留。摘要见 [OP-1/OP-2 合成宿主证据](../../reports/op1-op2-synthetic-host-evidence-summary.json)。该结果只代表本机合成环境，不证明生产遥测连接。
# 2026-12-01 合成故障目录 rules 合同评测

OP-2 冻结输入复用 `lab/scenarios/op1-case-catalog.json`：20 个可判定合同、6 个证据不足合同。它们来自 12 个现有机制、8 个高重复风险参数变体及 6 个证据源故障模型；不是 26 个独立已运行服务场景。两个 pool/timeout 旧报告因 Compose project 隔离未被证明，目录状态已回退 pending。

`scripts/evaluate_op2_case_catalog.py` 对同一 SHA-256 冻结目录执行确定性 rules 合同夹具：20/20 根因集合匹配，证据 precision/recall 各 1.0，6/6 证据不足案弃答。该分数由目录合同生成的自测证据驱动，不代表真实遥测诊断能力、真实故障运行或泛化准确率。报告见 `reports/op2-case-catalog-rules-contract.json`。Compose 复验计数来自目录中 verified 标志；未证明隔离的旧运行不计入。

Single、multi、auto 仍待预算和授权核实；未调用模型。成本、token、P95 尚无评测结果。完整 26 案独立注入、真实时间窗、四模式比较与缺失证据变体均未验收。

离线路由审计确认 auto 对已有根因走 rules；一个或多个有支持的独立假设分别升级 single/multi；无支持假设走 rules。新增 route-only 回归，不调用 provider。目录现明确包含双根因、日志截断型证据不足案；现有 OP-4 `tests/test_action_cli.py` 覆盖审批签发后 dry-run、调查报告绑定拒绝与撤销后拒绝，均为本地模拟、无真实修复写入。该证据不代表外部人工审批。

当前目录计入 bad_release 与 slow SQL 两个已有宿主合成证据；其余 24 案 pending。Slow SQL 只引用去敏摘要 `reports/op1-op2-synthetic-host-evidence-summary.json`，不重复运行或重复计数。Pool/timeout 旧运行未证明随机 Compose project，因此仍 pending。任何静态 rules 合同指标与既有宿主报告均不叠加冒充 26 案运行结果。

六个证据不足案现在有互不相同的合成合同：logs error、trace bounded empty、metrics error、deployment bounded empty、logs truncated/limit、orphan trace parent/order link missing。它们仍只是离线合同夹具，未增加或声称存在六个服务端故障注入器；宿主回放均 pending。

新增 `simulate_insufficient_case` 纯 Python harness，逐案投影 logs/metrics/deployments error、trace/logs empty、日志 truncated、孤立 trace。六案最终均不预测根因、引用列表为空、模型调用为 0，报告继续把宿主状态记为 pending。该测试只验证拒绝/弃答合同，不注入服务、不访问网络，也不构成 Compose evidence。

## 2026-12-01 bad_release 宿主复验入目录

独立运行 `lab/verify-bad-release.ps1` 的宿主报告为 `reports/op4-bad-release-host-1839f314-fd40-4828-aaa3-b7b9b1820324.json`。唯一合成 checkout 返回预期 HTTP 502；订单日志绑定 `inventory-v2` DNS 失败，部署证据指向 orders/v2。报告状态通过，专用容器清理完成、卷保留。复验前后用户已有容器保持运行。本结果只覆盖一个合成 bad_release 场景，不代表 26 案矩阵或真实生产诊断。

因此仅将 `op1-base-03` 标为已复验，并在目录审计中引用该报告；其他未由隔离宿主证据支持的案例仍为 pending。Rules 合同结果仍不是模型 Agent 成绩。

## 2026-12-02 26 案×4 策略离线预算冻结计划

新增 `scripts/prepare_op2_full_matrix_budget.py` 与 `reports/op2-full-matrix-budget-plan.json`。计划只读取公开案例目录，不读取 `.env`、账本或快照内容；不调用模型、不上传遥测。目录仍为 20 个可判定合同与 6 个证据不足合同，但 26 案均无绑定到案例的冻结遥测快照。Compose/loopback 宿主结果不是四策略矩阵输入；6 案的证据不足合同夹具也不是实际来源故障快照。现有三案付费子集不扩权、不复用为矩阵覆盖。

矩阵包含 104 个 case×strategy 单元。按最坏路由估算，rules 为 0 次 provider 请求，single 每案最多 1 次，multi/auto 每案最多 5 次（4 个遥测来源加 1 次综合），总计最多 286 次。每请求规划上限为输入 8192 UTF-8 字节（按现有 RunBudget 估算为 10086 tokens）和输出 512 tokens；**当前付费 runner 尚未强制输入字节上限**，所以这不是可执行硬上限。

费率使用 DeepSeek Flash 官方当前峰时输入未命中缓存与输出单价。条件性估算为每请求 `$0.00364020`、全矩阵 `$1.04109720`；高于 `$0.60` 项目 cap 至少 `$0.44109720`，且尚未计历史支出。按同一上限，最多 14 案可落在 cap 内（不含历史支出），但由于 0/26 案有绑定快照，计划没有选案或冻结缩减子集。当前剩余额度为未核验；私有 ledger 未读取。

只读检查确认当前本地配置值匹配文档支持的 legacy `deepseek-v4-flash` 别名；脚本仅用精确、封闭映射把它归一到 `deepseek-flash`，未知模型继续拒绝。DeepSeek 官方文档说明该 legacy ID 仍接受并路由至 V4.1 Flash。此处没有重查 provider `/models`，所以供应商清单/余额预检仍未通过，模型矩阵保持 blocked。该别名修复不授权模型请求，也不改变三案付费范围。

计划与回归：`python scripts/prepare_op2_full_matrix_budget.py`、`python -m pytest tests/test_op2_full_matrix_budget_plan.py -q`。计划只记录请求上限、条件费率估算、快照缺口和阻塞，不包含规则合同分数、真值或账户数据；规则合同指标仍仅代表自生成夹具，不是 Agent 成绩。

## 2026-12-02 六案 Compose 证据与矩阵快照边界

六个证据不足案例现在有实际隔离 Compose 来源注入和只读调查报告：`reports/op2-insufficient-compose-host-a3c83ec6705e44bbb88b325121148bbf.json`。逐案窗口 30 秒，6/6 状态通过；根因数均为 0，调查均弃答。已有 9 个容器、Docker volumes 未变；只清理随机 project 自建容器和网络。失败尝试报告仍保留在本地，未计入通过数。

更新后的 catalog、readiness 与 rules 合同报告 SHA-256 为 `c67a5cfd87e9942ceb6101ab1a3a81826a0f076b62036069328f7d56b15ff174`。此前“Compose 覆盖 26/26”表述不准确：六份来源故障报告没有形成完整的 26 案 case-bound 快照；Compose 快照验收仍为 0/26。Readiness 的 `blocked_or_insufficient` 是案例证据属性分类，不表示这六次 Compose 失败。规则合同报告分数仍来自自生成夹具。

六个 Compose 报告只有来源故障摘要和拒答结果，不是完整、可重放、case-bound 四源遥测快照。预算计划已由 catalog 重算，但矩阵快照仍为 0/26，286 请求条件峰值仍超过 `$0.60` cap；未读 ledger、未调用模型。Single/multi/auto 结果、成本、token 和 P95 均未测。

## 2026-12-02 合成 Compose rules-only 矩阵准备状态

已补离线 rules-only 评估器、快照哈希/manifest 检查、逐案私有 telemetry override，以及 12 类 catalog 注入到现有 Compose runner 的映射。离线测试 **49 passed、5 subtests passed**；PowerShell AST、Compose config 的私有 telemetry 挂载、`git diff --check` 均通过。普通 Codex 进程的 Docker named pipe 曾返回权限拒绝；本轮没有启动容器。

单一 project 复用现已接入 matrix orchestrator：随机 matrix ID 派生一个 `-p` project，逐案传递同一 project，第一案要求 0 卷、后续案要求恰有 2 个项目卷；cleanup 只执行普通 `compose down` 并核对全局 volume 未减少。离线回归覆盖 resume 绑定与 PowerShell 语法。本轮没有启动 Docker，故该保护尚未经过宿主验证；case-bound Compose 快照仍为 0/26。

安全执行设计：矩阵创建一个不可复用的随机 Compose project，启动前按 `com.docker.compose.project` 标签确认该 project 不存在；20 案串行运行，每案结束只对该 project 执行普通 `compose down`，不使用 `-v`，不删除 volume。所有案复用同一套两个 named volumes；DB 每案重置库存和订单表，Redis 使用唯一 order ID。每案保留独立 run ID、seed、私有 telemetry 目录、时间窗与快照 hash。每案前后验证已有容器 ID 相同、project 无残留容器/网络、全局 volume 没有删除、project volume 数量最多两个且标签匹配。3 案 smoke 与剩余 17 案必须复用同一 matrix ID/project。若任何边界校验失败，停止后续案例并保留日志。

预期卷占用从“每案一组”降为“整矩阵共用一组：最多两个 project volumes”；结束后保留这两个卷。精确字节数尚未测，因为应用镜像还未构建。构建缓存和镜像会保留；不拉基础镜像、不清理 Docker 资源。该复用守门完成并通过离线测试前，不提供可执行 20 案命令或宣称宿主矩阵完成。

## 2026-12-02 gold 隔离的场景合成合同管线

新增 `opspilot/synthetic_snapshot.py` 与 `scripts/run_op2_synthetic_contract.py`。管线分四步：`generate` 从每案仅投影 `case_id`、`injection`、`window_seconds`，生成带明确 `scenario_generated_synthetic_contract` 标记的合成来源快照并冻结 SHA-256；每案绑定配置投影 SHA、生成器版本、独立 run ID/seed 和非重叠时间窗；`investigate` 校验哈希后调用真实 rules-only `evaluate_snapshot`，另存原始输出；`score` 在调查之后才加载 gold 并独立评分；`publish` 只输出聚合指标和输入哈希，不带逐案标签。公开报告标记 `synthetic scenario` 和 `not_agent_accuracy=true`。未知注入参数和缺失配置均 fail closed，不从根因或证据标签反推信号。

离线测试验证 gold 字段不可读取、26 案均有独立配置、逐案配置 SHA/生成器版本绑定、固定 ID 可复现、哈希唯一、原始调查输出与评分分离、0 模型调用，以及评分报告显式标 `synthetic scenario`、`not_agent_accuracy=true`、`host_compose_cases=0`。参数化 variant 将运行参数写入对应合成信号；bad_release variant 保留 v3/inventory-v3 配置，不折回 v2 基线。v1 结果：20 案 exact root set 为 2/20；root P/R 为 1.0/0.0952；evidence P/R 为 0.9412/1.0；6/6 不足证据案例弃答。v1 没有按类别记录细分统计。

本轮修复 retry_storm 合成信号：配置的每次重试现在各生成一条 payment trace，与对应错误日志一一配对。生成器升至 `opspilot-synthetic-snapshot-v2`，重新生成并校验 26 案来源绑定后，再运行真实 rules-only investigator；scorer 在 investigator 完成后才读取本地 gold。v2：可判定 20 案中 exact root set 4/20（20%）、弃答 16/20（80%）、错误根因 0/20；root P/R 为 1.0/0.1905，evidence P/R 为 0.9487/1.0。证据不足 6 案正确弃答 6/6（100%），虚假根因 0/6。P95 字段为 0.00 ms，低于报告精度。与 v1 相比 exact root set 增加 2 案；该变化只反映合成合同输入修正，不表示生产能力提升。

本轮定向回归为 **20 passed**。v2 报告仅含逐类聚合、版本、输入哈希和总数；逐题标签及原始 investigator 输出留在本机 `.tmp`，不提交、不外发。运行 0 个模型调用、0 个 Compose 宿主案；这些分数不是 Agent 准确率、宿主复验或盲测结果。

汇总成绩和 bundle SHA 见[场景生成合同 rules 报告](../../reports/op2-synthetic-contract-rules-20261202.json)。原始 26 份快照、逐案标签和 investigator 输出保留在本机 `.tmp`，不纳入提交；公开摘要不包含逐案标签或证据文本。

可复现单案：`python scripts/run_op2_synthetic_contract.py generate --case-id op1-base-03 --run-id 00000000-0000-4000-8000-000000000003 --output-dir .tmp/op2-repro-op1-base-03/snapshots`，随后对同目录执行 `investigate` 和 `score`。全 26 案索引为每案保存三步命令；固定 run ID 可重建相同配置 SHA、生成器版本和快照 SHA。失败案清单和逐题敏感标签仅保存在本机评分文件，不进入公开报告或提交。

当前仍为 0/26 case-bound Compose 快照；本轮不启动 Docker，不改动任何容器、卷或镜像。共享项目的普通 `compose down` 和最多两卷边界已有脚本守门，但本轮没有宿主验证；复用矩阵不可执行验收。需要先单独审阅其实际 `-p` 调用链、每案数据库重置和私有 telemetry 窗口，再由用户宿主环境复跑。模型四模式仍 blocked，不调用模型。

## 2026-12-02 独立评分输入绑定校验

追加审计发现 scorer 只验证冻结快照文件 SHA，却未验证 Agent 输出中的 case/run/window 与冻结索引绑定，也未确认策略集合仅含 rules 和模型调用为 0。另一个字段差异已明确：`evaluate_snapshot.snapshot_sha256` 是四源数据规范化指纹，不等于包含 metadata 的快照文件 SHA。评分器现在分别验证文件 SHA 与规范化指纹，并交叉校验 case ID、run ID、快照路径/hash、窗口、rules-only 策略和零调用。新增 5 个合成篡改回归覆盖错 run、错 case、错指纹、额外策略及非零调用。定向套件 **100 passed、21 subtests passed**；未运行 Docker 或模型。

## 2026-12-02 四策略预算门禁与离线证据摘要

三份此前获批快照的哈希重新核对匹配；没有扩大题目或遥测，也没有向供应商发送快照或提示。付费 runner 在本分支缺少 `.env`；另用本机已配置端点做只读余额/模型目录 GET，但网络返回 `URLError`，余额与模型目录均未刷新。推理调用为 0。忽略的本地私账副本缺失；不把仓库跟踪账本作为付费授权依据，也不公开累计账单值。

26 案×4 模式计划仍为 **blocked**：逐案绑定快照 0/26；规划的 286 请求峰值约 `$1.04109720`，高于 `$0.60` cap 至少 `$0.44109720`，尚未计历史消费。估算依赖付费 runner 尚未强制的输入字节上限，不能当作硬费用上界。single、multi、auto 未运行；仅保留已有 v2 rules-only 合同结果和真实失败数。后续若扩展到其他题目，须先给出精确快照哈希、出站字段和费用上限，并取得明确授权。

新增一个不读取 catalog gold 的内存合成多根因测试。`investigate_live` 对独立指标/日志信号和两个规范化 Jaeger spans 返回两个高置信假设；父子 span 关联到 PostgreSQL 查询，持续约 1.5 秒。测试锁定合成输入 SHA，并验证两项假设各有多个来源。它不是 OTLP Collector 或 Jaeger 宿主采集结果。`test_jaeger_span_mapping_preserves_parent_and_deduplicates_trace_queries` 另验证适配层保留父子关系。

审批轨迹引用现有 `test_confirmed_cli_ticket_reaches_simulated_review_only`：CLI 签发本地测试票据后，执行 `dry_run_completed`，结果为模拟通过，`external_system_calls=0`、`external_writes=0`，`real_environment_verified=false`。票据签发不是审计事件。没有真实身份、人工审批或修复执行。

## 2026-12-02 固定 run ID 合成快照复现

以同一固定 run ID 对冻结 26 案 catalog 独立生成两次，均为 `opspilot-synthetic-snapshot-v2`，源配置 bundle SHA-256 均为 `fe569d21158b1ce47e082a072d532f3f1ff26bdaf297d52a07585334d1b0ab1d`，快照 bundle SHA-256 均为 `46f4d81d75b2d0371ed6ef8d0b41832ead40381f58c8d45b5c3d14589b272406`。生成器只读取 case ID、injection 与时间窗；输出标记 `host_compose_run=false`，gold 字段为空。此结果证明目录配置可重现，不增加 Compose 证据数。

现有 26 案 rules-only 合同报告记录 20 可判定、6 证据不足、6/6 正确弃答；根因集合 precision `1.0`、recall `0.190476`，证据 precision `0.948718`、recall `1.0`。报告声明不是 Agent accuracy，不能泛化到宿主或生产。它没有 token/cost 字段；single/multi/auto 仍未运行。完整 26×4 预算计划仍 blocked：峰值预留 `$1.04109720`，比 `$0.60` cap 高 `$0.44109720`，且未计历史消费；本轮没有模型请求。复现见 `docs/learning/op2-synthetic-catalog-repro.md`。

新增目录边界回归：即使生成器稳定产生 26 个 scenario-generated 合同快照，预算计划仍要求 26 个 case-bound 冻结遥测快照，保持 `eligible=0/26`。合成合同输出不会解锁模型矩阵，也不会改写模型预算状态。

## 2026-12-02 rules-only 26 案复跑与计时精度修复

完整 generate → investigate → score → publish 本地复跑完成，run ID 为 `44444444-4444-4444-8444-444444444444`，输出保留在本机 `.tmp/op2-rules-replay-20261202-44444444`。26 案全部完成，16 案保留失败，模型调用为 0。根因 precision/recall 为 `1.0/0.190476`，证据 precision/recall 为 `0.948718/1.0`，证据不足集 6/6 正确弃答。snapshot bundle SHA-256 为 `870180b1e4221f960eee865fd092a71fd62d24033735ab363f7ab2dd2feece0b`。

回归先发现旧计时把毫秒舍入到两位，26 案的规则推理 P95 都变成 `0.0 ms`。已改用 `perf_counter_ns`，以 6 位毫秒精度记录；本次 `rules_p95_ms=0.0037`，单案规则预测区间为 `0.002–0.0037 ms`。计时范围只含规则预测阶段，不含快照读取、验证和 gold 评分，不能当端到端或 Compose P95。此 rules-only 报告没有 token/cost 字段；model calls 为 0，所以没有模型 token 或供应商费用。single/multi/auto 仍未运行，完整预算计划仍超 cap。

## 2026-12-02 16 个规则失败分类

失败画像复跑与 scorer 结果一致：20 个可判定案中 16 个失败全部是 `insufficient_evidence` 弃答；错误根因数为 0。按注入机制计数：bad release 1、DB pool exhaustion 2、dependency timeout 2、double root 1、inventory depleted 1、inventory latency 2、payment reject 2、Redis unavailable 2、slow SQL 2、stale inventory 1。六个证据不足案仍 6/6 正确弃答。

本地 gold-blind agent 输出结束后，再由 scorer 对齐 17 个预期根因假设：16 个置信度为 medium、1 个为 low；14/17 的独立来源数少于 2，12/17 的支持信号数少于 2，未发现反证。现行规则要求至少两个独立来源和两个支持信号才给高置信结论。失败集中反映合成快照支持信号不足，不是错误根因误报；没有证据支持放宽规则门槛，因此保留弃答。该复跑只覆盖目录生成的 synthetic contract，不能证明宿主 Compose 表现。

组件敏感性诊断见 `docs/learning/op2-rule-gate-ablation.md`：同一 26 案快照逐项关闭来源独立性、支持信号、反证门槛。仅去来源门槛增加 2 FP，未增加 TP；其余两项指标无变化。逐案报告留在本机 `.tmp`，未提交。

## 2026-12-03 rules-only 公开指标复算

从冻结 catalog 配置重新生成 v2 合成快照，运行 rules-only investigator，并由独立 scorer 评分；新脱敏摘要为 `reports/op2-synthetic-contract-rules-20261203.json`。20 个可判定案 exact root set 为 4/20（20%），根因 precision/recall 为 1.000/0.190476，证据 precision/recall 为 0.948718/1.000；16/20 弃答、错根因 0。6 个证据不足案正确弃答 6/6，错误断言 0。规则预测阶段 P95 为 0.0031 ms；不含读取、校验或评分时间。

本报告范围仍是 scenario-generated synthetic contract：26 个输入快照、Compose 宿主证据 0、模型调用 0；不是 Agent 准确率或生产表现。该复算更新公开 README 指标，不替代 26 案 case-bound Compose 矩阵，也不完成 single/multi/auto 对照。
