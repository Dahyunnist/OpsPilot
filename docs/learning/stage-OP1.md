# OP-1：本地真实服务故障实验台

## 交付

`lab/compose.yaml` 编排 gateway、orders、inventory、payment、PostgreSQL、Redis、OpenTelemetry Collector、Jaeger 和 Prometheus。四个业务服务共用一个轻量 HTTP 服务镜像，通过角色配置组成真实网络调用链；订单写入 PostgreSQL 和 Redis，服务指标由 Prometheus 抓取，跨服务 trace 通过 OTLP 导入 Jaeger，结构化日志由各服务提供有界只读查询。

`lab/scenarios/truth.json` 当前列出十二个故障案例：十一类基础机制，加一个由慢 SQL 与 payment timeout 组成的双根因复合案例。基础机制包括数据库连接占满、支付依赖超时、错误服务配置发布、慢 SQL、重试放大、库存延迟、支付拒绝、陈旧库存、重复投递、Redis 不可用和库存耗尽。真值文件不挂载进容器。服务没有故障注入或清理 HTTP 路由；只有本机 PowerShell 启动脚本可选择故障并重建实验服务。

当前真值清单 SHA-256：`9c08b4abbef988c76a0fdf9d77f81a515d439b06fbc712c0d66a882064cb9694`。

启动一个场景：

```powershell
.\lab\run-scenario.ps1 -Scenario slow_sql
Invoke-RestMethod -Method Post -Uri http://127.0.0.1:18080/checkout -ContentType 'application/json' -Body '{"order_id":"demo-001"}'
```

历史六场景服务烟测（2026-10-23）：

```powershell
.\lab\smoke.ps1
```

停止服务并保留 PostgreSQL/Redis 卷：

```powershell
.\lab\stop.ps1
```

所有映射端口只绑定 `127.0.0.1`。日志、Prometheus、Jaeger 和部署记录限于本机实验数据；不连接生产系统。

## 验证状态

2026-10-23 收尾复核：Docker Engine 可用。Python 3.11 Compose override 下六个服务故障场景烟测通过，日志、部署、指标和 trace 均采集成功；结果见 [Docker 烟测](../../reports/docker-smoke.md)。Python 3.12 镜像不在本机，且此前 Docker Hub 认证请求超时；正式镜像仍未验证。

随后在一个非冻结开发窗口完成 rules、single、Multi 真实模型对照。Multi 一个 specialist 首次截断后，在 512-token 重试中成功；总调用费率估算 `$0.01365257`。这不是六案例重新评测或泛化证据，见[最终升级验收](../../reports/final-upgrade-acceptance.md)。

后续完成 [slow SQL 实时垂直切片](OP1-vertical-slice.md)：采集健康基线，注入 `pg_sleep(1.5)`，用 metrics/trace 交叉定位，再关闭注入并验证恢复。该切片冻结了时间线、oracle、独立问题和四路指标；不扩增合成 JSON。

十二场景宿主矩阵由 `lab/run-host-matrix.ps1` 执行。用户宿主在仓库根目录运行最短命令：

```powershell
.\lab\run-host-matrix.ps1 -OutputFile .tmp\op1-host-matrix-host.json
```

需启动 Docker Desktop Linux Engine；七个映射 TCP 端口 `18080, 18081, 18082, 18083, 14318, 16686, 19090` 必须空闲；Compose 配置中的服务镜像及 Dockerfile `FROM` 基础镜像必须已在本地，缺镜像会拒绝运行且不自动拉取。需预留约 15–25 分钟，主要取决于本地镜像构建和各服务启动；每次启动最多等待 60 秒。结果写入 Git 忽略的 `.tmp/op1-host-matrix-host.json`；预检失败会写结构化错误结果并以非零码退出，场景失败也会保留逐案证据和 cleanup 状态。矩阵先跑 `none` 正常基线，再跑十二个故障；runner 逐场调用 `run-scenario.ps1`，通过 `docker compose up --build` 构建并启动服务。每次启动后检查 gateway/orders/inventory health 与 payment ready，再触发 checkout。每个案例检查 HTTP 状态、orders 版本，并逐项核对 `must_observe` 的日志与 trace 信号。每个故障取证后，runner 用新随机订单 ID 重启 `none` 健康配置，测恢复 checkout 状态、耗时、对应订单日志和 orders/v1 部署；四项缺一则该案例恢复失败，且整轮矩阵失败。矩阵使用唯一 Compose project；结束时停止该 project 的容器和网络，不删除其 PostgreSQL/Redis 数据卷，也不触及其他 project。脚本只调用本地服务与 Docker Compose，不调用付费模型。

针对用户回传的 bad_release 504/无部署记录，`run-scenario.ps1 -Scenario bad_release` 现先用正常 `inventory` DNS 启动实验台并发起唯一 ID checkout，要求 200；失败则在注入前停止。随后清理基线订单、重建 orders 为 v2 并注入唯一错误主机 `inventory-v2`。smoke 的 DNS 日志轮询现在同时匹配场景订单 ID，避免邻近请求的日志误作证据。新增进程内服务端 E2E 回归调用真实 Handler：正常 checkout 成功，bad_release 返回 502/504 类失败，orders `/logs` 回出对应 order ID/错误 hostname，gateway `/deployments` 回出时间窗内 orders/v2 记录。此合成回归不替代 Docker Compose DNS 实测。

当前矩阵进一步逐项评估全部 `must_observe`：数据库池压力/错误与订单日志匹配；支付延迟、SQL 和订单延迟与同一订单 ID 的 trace span 匹配；重试风暴要求 payment 503 和 orders 失败日志各至少 3 条；发布版本查 deployment；缓存、库存、拒付与重复投递查服务日志及订单 ID。每项写入 `signal_results`，附证据来源和记录引用；每条引用包含矩阵 `run_id`、该案 `[start,end)` 时间窗和来源；日志/trace 另核对唯一订单 ID，部署按窗口筛选。缺少窗口内日志、同订单 trace span、或任一必需信号均判失败。Jaeger trace 需带 `opspilot.order_id` tag，避免邻近案例的 trace 冒充当前证据。

宿主验收只需运行一条命令。默认报告写入 Git 忽略的 `.tmp/op1-host-matrix-host.json`，不覆盖历史 `reports/op1-host-matrix.json`：

```powershell
.\lab\run-host-matrix.ps1 -OutputFile .tmp\op1-host-matrix-host.json
```

离线静态与 PowerShell 合约测试不代表宿主矩阵已运行。

2026-11-13 宿主最终矩阵通过，项目 `opspilot-matrix-ed1798ae`：正常对照通过，12/12 故障案例通过；所有案例均观测到日志和 trace，`cleanup.empty=true`、`stop_exit=0`，未删除卷。运行窗口 07:08:20–07:10:46 UTC，约 2 分 26 秒。验证代码提交 `967a4ec`。Docker CLI Client `29.1.3`；实验服务使用 `python:3.12-slim` / Python 3.12。Docker Engine Server 版本未写入宿主报告，当前执行环境也无权读取，故不推测。完整合成实验报告见 [最终宿主矩阵](../../reports/op1-host-matrix.json)。该矩阵只证明此固定本机合成环境和本次窗口，不代表生产系统、模型 Agent 诊断准确性或泛化能力。

失败迭代留档：首次收紧后 0/12；随后补足逐项映射后 4/12；修复 inventory 故障环境注入与 trace 等待后 6/12；延长 `inventory_latency` 的订单依赖超时后 12/12。各次完整报告分别见 `op1-host-matrix-039e015c-failed.json`、`op1-host-matrix-12a19a4f-failed.json`、`op1-host-matrix-52df8c65-failed.json` 和 `op1-host-matrix-e5a90baa-11of12.json`。

对应运行 manifest：`reports/op1-host-matrix-run-manifest.json`。它绑定测试代码 SHA `967a4ecd65dd58a37680cff3cdf707c6174a3cae`、truth SHA-256、矩阵报告 SHA-256、实际起止时间、运行环境、12/12 状态、48 条 trace span 和 25 项 signal 证据。`model_id=none`、模型请求数 0、模型与非模型成本均为 0。Prompt/tool schema 与 Docker Engine Server 版本无证据，明确记为 `unknown`；Python 服务镜像记为 `python:3.12-slim`。旧 `s4-run-manifest.json` 仍是历史 synthetic rules 报告，不代表宿主矩阵。

2026-11-13 宿主矩阵首次运行：正常基线通过；12 个故障案例均未通过完整验收，尽管 HTTP/部署检查通过。报告见 [首次失败矩阵](../../reports/op1-host-matrix-039e015c-failed.json)。主要缺口是 Jaeger 查询未等待异步导出，且案例窗口回看 2 秒会混入前一案例发布记录。已将窗口起点改为注入前即时刻，并增加当前订单 trace 最多 10 秒轮询。此次执行环境无法连接宿主 Docker Desktop，因此修复后的矩阵尚未复跑；不得视为通过。

后续宿主复跑 4/12 案例通过，8/12 失败。报告现保存 `query_scope`、`raw_matches`；此次发现轮询在任一 trace 出现时提前结束，未等齐场景要求的子 span。现在轮询直到所有 `must_observe` 日志/trace 信号出现或 10 秒上限，并在每案保存去敏窗口日志与 span 摘要。修复仍待用户宿主复跑确认。

2026-11-13 宿主复跑 `opspilot-matrix-52df8c65`：6/12 通过。报告显示 `inventory_latency` 只有约 6 ms 的正常 inventory span，`stale_inventory` 与 `inventory_depleted` 只有正常请求日志；三者注入在 inventory 服务，但 Compose 未向 inventory 传 `LAB_FAULT`。另 `bad_release`、`retry_storm`、`redis_unavailable` 的业务信号已齐，但轮询因 trace 专属信号列表为空而提前退出。已给 inventory 注入配置传递故障环境，并要求所有场景至少取得当前订单 trace 后才结束轮询。此次修复未经过宿主复跑；此前 6/12 报告须保留并仍判失败。

宿主复跑 `opspilot-matrix-e5a90baa`：11/12 通过。唯一失败 `inventory_latency` 中，inventory span 为 810 ms，但订单服务仍用 500 ms 下游超时，导致 HTTP 502、orders span 516 ms，达不到 `orders_latency` 的 750 ms 门槛。现仅为 `inventory_latency` 将 inventory 请求超时设为 1.5 秒，保留 800 ms 注入和 750 ms span 门槛；修复待最终宿主矩阵确认。

矩阵在每个故障窗口内用 gateway `127.0.0.1:18080/deployments` 取 orders 发布记录，用 orders `127.0.0.1:18081/logs` 取日志；二者共享同一实际 UTC `start/end` 窗口。`bad_release` 最多轮询日志 10 秒，等待下游 DNS 错误记录落盘。`18081` 是 orders 服务，`/deployments` 只由 gateway 提供，访问 `18081/deployments` 会得到 404。结果保留部署记录及版本是否匹配。正常基线要求 HTTP 200 和 v1 发布记录；`bad_release` 接受 gateway 的 502/504 上游失败状态，并要求 v2 发布记录及 inventory-v2 DNS 故障日志。

用户宿主回传中 gateway HTTP 504、orders `inventory-v2` DNS 失败和 BrokenPipe，与配置故障一致；BrokenPipe 可能是 gateway 超时后下游才结束请求的次生现象。旧 gateway 对 orders 等待上限为 3 秒，可能早于下游 DNS 错误完成。现在上限改为 10 秒；orders 在 inventory 请求失败时也会记录脱敏后的目标 hostname 和错误原因。启动流程先做有界 readiness；目的是让下游失败先返回，避免过早断开连接。该解释基于源码和用户日志，修复效果仍需宿主复跑确认。故意错误的 `inventory-v2` 仍保留为 bad_release 注入。

2026-11-12 执行环境前置检查：七个映射端口均空闲，但本执行环境无法连接 Docker Desktop Linux Engine，镜像状态无法读取；矩阵未启动、未注入故障、未生成 live 证据。用户此前提供的 Docker 版本输出显示其桌面 Engine 可运行；两者是不同执行环境，不能互相代替。

## 用户 bad_release 证据回看

用户回传的 orders 日志包含 `inventory-v2` DNS 失败（日志时间 `2026-11-11T14:06:22Z`），与 bad_release 注入一致。随后部署查询应使用 gateway `127.0.0.1:18080/deployments`；orders `127.0.0.1:18081` 只提供 `/logs`，`18081/deployments` 是错误路径。后来正确端口查询返回空，但它使用的五分钟窗口未覆盖 deployment 记录 `2026-11-11T13:47:23Z`；这不是部署证据缺失的结论。

复现时先记录 UTC `start`，再运行 `run-scenario.ps1 -Scenario bad_release`。该脚本在 readiness 后写 deployment timestamp。触发 checkout，等待 DNS 日志落盘，再记录 UTC `end`；logs 与 deployments 查询复用同一半开区间 `[start,end)`。必须核对 `start <= 13:47:23Z < end`（针对该次记录）及 orders/v2；不要用之后以当前时间计算的短窗判定缺失。手动步骤见 [bad_release 宿主验收卡](op1-bad-release-host-card.md)。离线回归只检查步骤顺序、端口和窗口参数，不启动 Docker。

宿主 `smoke.ps1` 的最终 JSON 除部署总数外，也保留 `deployment_evidence` 的 `record_id/timestamp/service/version` 与 expected/observed version。新增合成 JSONL 回归从写入字段、部署文件、gateway response shape 到 smoke 筛选字段逐段核对；不读取或覆盖用户已有输出。

2026-11-13 用户 Windows 宿主 `bad_release` 验收通过：`python:3.12-slim` 构建成功并启动 9 个服务；健康基线通过；orders v2 发布记录由 `127.0.0.1:18080/deployments` 观测到；唯一 checkout 返回 **HTTP 502**；`127.0.0.1:18081/logs` 返回记录。随后停止成功，删除 10 个容器和 1 个网络，`compose ps --all` 为空。用户摘要未含精确窗口、order ID、记录数量/内容或详细失败原因，均留空，不推断。证据来源、字段与限制见[用户宿主 bad_release 验收](../../reports/op1-bad-release-host-result-2026-11-13.json)。该结果来自用户宿主，与本执行环境此前因 Docker pipe 权限失败的尝试分开记录。

## 2026-11-14 OP-1/OP-2 Compose 与场景核对

`lab/compose.yaml` 声明 9 个服务：gateway、orders、inventory、payment、PostgreSQL、Redis、OTel Collector、Jaeger、Prometheus。`truth.json` 固定 12 类不同 fault/root cause 标签，包含 db_pool_exhaustion、dependency_timeout、slow_sql、retry_storm 和 double_root 双根因。对应场景脚本已存在；`run-op1-case.ps1` 记录 baseline/fault/recovery、清理故障并检查恢复，测试覆盖注入配置、健康结果、truth 隔离和重置契约。三例 OP-3 同模板评测不作为独立泛化证据。

本执行环境 Docker Desktop pipe 不存在；只读 `docker compose ps --all` 返回 `open //./pipe/dockerDesktopLinuxEngine: The system cannot find the file specified.`。本轮未启动 Docker，Compose 运行状态未验收。用户宿主 bad_release cleanup 报告只证明该次移除 10 容器/1 网络且 Compose 列表为空，不外推到当前宿主或其他场景。新增 Compose 服务清单离线契约测试。

## 2026-11-14 用户宿主 bad_release 冒烟

用户回报从 Windows PowerShell 执行 `run-scenario.ps1 -Scenario bad_release`：在本机 Docker Compose 合成环境构建/启动成功，唯一 checkout 返回 HTTP 502；用户确认同一 UTC 半开窗口 `[start,end)` 内，orders `/logs` 从 `127.0.0.1:18081` 返回记录，gateway `/deployments` 从 `127.0.0.1:18080` 返回 orders/v2 部署记录。绝对 UTC 起止时间、order ID 与原始记录未提供，因此不能独立复核记录与订单的精确关联。随后 `stop.ps1` 成功移除 10 个容器和 1 个网络，`compose ps --all` 为空。此证据只覆盖一轮合成 bad_release 宿主冒烟，不是 `run-host-matrix.ps1` 全矩阵，不代表生产行为，也不证明 Agent 根因诊断正确。记录见 `reports/op1-bad-release-host-smoke-2026-11-14.json`；无需重复运行该场景。


## 2026-11-14 共享运行清单覆盖

宿主矩阵 runner 现在为预检失败和完整矩阵结束结果都写同名 `.run-manifest.json` 侧车记录；完整结果包含通过或失败状态、报告/真值/评估器/评分器哈希及 Git revision。离线 PowerShell 合约测试验证了预检失败、矩阵失败和矩阵通过三种路径的报告绑定。现有五份矩阵报告的本地哈希与结果覆盖审计见 [矩阵清单覆盖](../../reports/op1-host-matrix-manifest-coverage-2026-11-14.json)。这些离线检查不启动 Docker，也不能替代用户宿主重新运行全矩阵；最近用户提供的 bad_release 仍只是一例冒烟。

## 2026-11-15 bad_release 订单级复核与矩阵复跑

独立 Compose 项目单案使用唯一 order ID `op1-bad-release-d5034267e5df43008a3150c44433fc6b`。UTC 半开窗口 `[2026-11-14T14:51:29Z, 2026-11-14T14:55:00Z)` 内，gateway 返回 HTTP 502；orders 日志两条均关联此订单，首条记录 `inventory-v2` 的 `URLError` 与 `[Errno -5] No address associated with hostname`，次条为 `RuntimeError`。同 trace ID 的 gateway/orders spans 也绑定该订单；部署记录 `873f0b1b-6124-4b3f-9593-a3224475c789` 为 orders/v2。Compose 只有 inventory 服务，没有 inventory-v2，因此根因为预期注入的错误依赖 hostname；不是时序或查询窗问题。终端表格只展示首条；完整同窗查询返回两条订单日志。订单级证据见[bad_release 关联复核](../../reports/op1-bad-release-correlated-2026-11-14.json)。

单案最初发现失败 span 没有 `http.response.status_code`，gateway span 错误描述记录下游 HTTP 500，而外部响应为 502。已修复 handler：异常离开 span 前写入映射后的 HTTP 状态。定向 E2E 锁定 orders=500、gateway=502 及 v2/v1 服务版本；后续全矩阵 trace 实际观测到这两个状态。

复跑现有宿主矩阵：正常对照通过，12 个既有故障 12/12 通过，包含 bad_release 与其余 11 场；`cleanup.empty=true`，未删除卷。报告和 manifest 分别见[矩阵结果](../../reports/op1-host-matrix-reproduction-2026-11-15.json)与[运行清单](../../reports/op1-host-matrix-reproduction-2026-11-15.run-manifest.json)。矩阵期间 worktree 有未提交修改，manifest 的 `git_sha` 是基线 `1e52b5dec2e741c04b2d5d1924d0fedc92f27831`；执行代码由 `implementation_diff_sha256=7f0b5633188aefee0632150d76b2c4742c38417961d170714026aba9bc529384` 绑定，作用文件是 `lab/service/app.py` 与 `tests/test_lab_checkout_e2e.py`。报告哈希已重算并同步至 manifest。模型调用为 0。

验证：OP-1 定向测试 15 项通过；全套 `.venv` pytest 为 256 项及 69 子测试通过。该矩阵是本机 Docker Compose 合成环境验收，不是生产证据，也不证明 Agent 诊断准确率。

## 2026-11-15 Windows PowerShell 5.1 宿主断言修复

用户回传的宿主报告 `reports/op4-bad-release-host-8a23a2cd-779d-4d65-9027-bb12cc9e673b.json` 保持原样：单次 checkout 确实返回 502，唯一订单的两条日志、inventory-v2 DNS 错误和 orders/v2 deployment 均已采集，容器清理为空；报告仍为 `failed`，只因最终 DNS 断言在 Windows PowerShell 5.1 把单条 `Where-Object` 结果的 `.Count` 误判为空。验证脚本现先用 `@(...)` 固定数组，再判断 `.Count -eq 0`。新增 Windows PowerShell 5.1 单元回归，以单条 DNS 日志复现标量边界，不启动 Docker。用户需在自己的宿主机用新 run ID 再运行完整隔离脚本；旧失败报告不改写、不标为通过。

## 2026-11-15 场景机制、真值隔离与恢复范围审计

静态核对确认 12 个 fault 值分别映射到独立代码分支；其中 `dependency_timeout` 与 `payment_reject` 分别是慢响应超时和即时 HTTP 503，`retry_storm` 是前三次临时拒绝后重试，`stale_inventory` 和 `inventory_depleted` 分别是陈旧副本信号与容量为零。`double_root` 是唯一组合案例，不作为第十二种单一原子机制。

`run-host-matrix.ps1` 可不启动 Agent 逐案注入并评估 must-observe；Compose 只构建 `lab/service`，不挂载 `truth.json`。带 Agent 的 `evaluate-all.ps1` 原先以 `case_id` 作为 checkout `order_id`，像 `lab-release-01` 会随日志进入模型上下文，泄露场景语义。现在每案生成随机 GUID order ID；本地 evaluator 仍以 case ID 选择 truth，并在 `evaluate_snapshot` 后才调用 `score_case`，truth labels 不在遥测来源输入中。新增回归覆盖此隔离边界。

历史矩阵报告没有逐案恢复数据。现有 `run-op1-case.ps1` 对连接池耗尽和依赖超时测 baseline/fault/recovery；slow SQL 垂直切片也测三阶段。新矩阵 runner 在每个故障后重启健康配置，记录随机恢复订单的 HTTP 状态、耗时、订单日志和 orders/v1 部署，并将恢复结果并入该案例及整轮通过条件；需宿主复跑后才能产生现场证据。

矩阵报告只投影必要日志字段；不输出完整 `error_reason`。trace 标签只保留订单 ID 和 HTTP 状态，不保留请求头或 SQL 内容。finally 期间保留随机 `COMPOSE_PROJECT_NAME`，只停止并检查该项目；检查完成后才恢复调用者环境变量。Compose stop 不删 PostgreSQL/Redis 卷。

`tests/test_op1_truth_isolation.py tests/test_action_safety.py tests/test_action_cli.py tests/test_s3.py`：54 项和 11 子测试通过。未启动 Docker、未调用 Agent/模型。


## 2026-11-30 慢 SQL 宿主复核摘要

指定宿主报告的白名单字段确认：故障请求 HTTP 200、耗时 1586.8 ms；恢复请求 HTTP 200、耗时 43.7 ms；遥测关联通过。较早的 trace 关联失败仍保留，不由本次成功覆盖。摘要见 [OP-1/OP-2 合成宿主证据](../../reports/op1-op2-synthetic-host-evidence-summary.json)。该结果只代表本机合成环境。


## 2026-11-30 内容寻址文件跨平台换行

Windows `core.autocrlf=true` 会让按原始字节校验的冻结数据、OP-1 manifest、报告与 normalizer 出现哈希差异。为 OP-1 和两套冻结 benchmark 的哈希输入设置 LF 检出规则；不改既有期望哈希，也不改 truth/gold 文件内容。回归检查 LF 属性，并只对冻结样本与真值做 SHA-256；不解析、显示或改写真值内容。S15 manifest 保留既有锁定值，以 CRLF 规范化方式兼容其历史记录；OP-1 报告按已有 LF/CRLF 哈希匹配，内容变更仍 fail closed。normalizer 源码哈希固定按 LF 计算。


## 2026-11-30 Windows 哈希与离线套件复核

干净稀疏检出启用 `core.autocrlf=true`；ledger/CSV 路径未进入检出树。内容寻址回归、OP-1 public manifest 与 run manifest 定向检查共 45 项、23 个子测试通过。真值与冻结标签只做 SHA-256；未显示或改写内容。

此前安全离线套件排除会读取账单、CSV 或执行 gold 评测的用例，不启动 Docker、不调用外部模型或真实身份。结果为 269 项通过、1 项跳过；当时 PowerShell manifest 子进程有 3 个套件内子场景失败。相同测试文件独立运行通过，三种合成调用直接执行也均返回 0；后续已定位并修复为继承的 Git 环境覆盖问题，见下节。


## 2026-11-30 PowerShell manifest 测试隔离

复合运行 `test_lab_checkout_e2e.py` 后，OP-1 PowerShell manifest 三个子场景失败；manifest 测试文件独立运行则通过。最小复现确认 `lab` 测试未修改进程环境或工作目录。失败进程继承了不完整的 `GIT_CONFIG_*` 覆盖项，PowerShell 调用 Git 时报告 `missing config value GIT_CONFIG_VALUE_0`，随后 Git revision 为空；不是 manifest 数据或测试顺序造成的产品缺陷。

manifest 子进程现在移除继承的 `GIT_CONFIG_*` 环境覆盖，并新增隔离断言。污染环境下，复合命令 `python -m pytest tests/test_lab_checkout_e2e.py tests/test_op1_shared_manifest.py -q -p no:cacheprovider` 通过：6 项及 3 子场景。该修复只影响测试子进程环境，不更改生产脚本或调用者环境。

完整安全离线套件未能验收：清除进程级 Git 配置覆盖后，首先失败的是 `tests/test_agents.py::AgentTests::test_a2a_card_message_task_poll_and_message_idempotency`，最小单测复现为本机 loopback bind/connect 被系统拒绝（`PermissionError: [WinError 10013]`），与本次 manifest 改动无关。套件随后停在 `tests/test_mcp.py::MCPInteroperabilityTests::test_live_mcp_exposes_only_read_tools`；该单测独立运行超过 30 秒仍无测试结果。套件运行超过 60 秒无进展后已停止，只停止本次 pytest。两项环境限制均保留为未解决验收项，不通过修改断言掩盖。

## 2026-11-30 连接池耗尽独立 Compose 复现

既有宿主矩阵已覆盖连接池耗尽；本次补充单机制独立运行入口，不把旧矩阵证据说成新复现。`lab/run-op1-pool-exhaustion-isolated.ps1` 为每次运行生成独立 Compose project，依次测健康基线、连接池耗尽、恢复，并用 `finally` 只停止该 project，不删除卷。运行器只读取无 oracle 的 `injection-db-pool-exhaustion.json`；冻结的遥测快照不含真值，评分器继续独立读取垂直场景 oracle。

公开摘要只含三阶段 HTTP 状态与耗时、遥测来源计数、快照 SHA-256、状态及清理结果；原始订单 ID 不进入摘要。摘要与 truth-free 遥测快照分开保存。新增静态回归覆盖随机 project、失败清理、卷保留及 injection/oracle 隔离；相关 4 项测试通过，两个 PowerShell 脚本解析通过。独立宿主运行被本机 Docker Engine 命名管道权限拒绝（`permission denied while trying to connect to the docker API at npipe:////./pipe/dockerDesktopLinuxEngine`）。预检先于 Compose 启动，故未启动容器；清理命令也无法访问 Engine，报告如实保留 `services_empty=false`，不声称清理已验收。失败摘要留在 Git 忽略的 `.tmp/op1-pool-exhaustion-docker-preflight-2.json`。宿主可用时运行：

```powershell
.\lab\run-op1-pool-exhaustion-isolated.ps1 -OutputFile .tmp\op1-pool-exhaustion-host.json
```
## 2026-12-01 26 案清单离线校验器

新增 `scripts/op1_case_catalog.py`，要求清单恰有 20 个可判定案和 6 个证据不足案。每案必须给唯一 ID、机制、注入服务/操作/fault、预期证据、1–300 秒窗口和回归 ID；证据不足案必须说明缺失原因，可判定案必须列 root cause。机制或注入重复、字段缺失、数量错误均阻断摘要生成。摘要计数 `compose_status=pending` 的案例，避免把静态定义算作运行验收。

生成目录 `lab/scenarios/op1-case-catalog.json` 含 20 判定案和 6 证据不足案；审计摘要为 26/26 唯一机制签名、26/26 唯一注入签名、8 个高重复风险参数变体、12 个基础案映射到现有 fault injector、26 项 Compose 重放待验。12 条基础案逐项映射 `truth.json` 的 fault/must-observe 信号和 `run-scenario.ps1` 的 `ValidateSet`；8 个参数变体没有冒充现有 injector 支持的参数改变；6 条证据不足案是离线合同，不是 Compose 注入器。目录是审阅计划，不是实跑成绩。新增 `scripts/run_op1_catalog_case.py`：默认 dry-run；未映射、未 Compose 验收或无执行适配器时写原子 `blocked` 结果。两个已有故障适配只检查本地基础镜像；业务镜像缺失时 `run-op1-case.ps1` 用 `docker compose build --pull=false` 构建。运行采用随机 Compose project，finally cleanup 不删卷。审计摘要见 `reports/op1-case-catalog-audit.json`。

单案 runner 的已审执行适配覆盖 pool、timeout、retry 三类；其他基础案虽有 truth-to-injector 映射，单案执行仍会 blocked，直到适配通过审查。宿主矩阵脚本可循环 truth 中 12 类基础场景。离线回归验证未知案、未映射案、路径越界、原子输出和无 pull 镜像预检。

为 retry storm 新增垂直 case 与 runner 适配。一次 fault checkout 使用唯一 order ID；冻结快照必须有至少三条同订单 `payment attempt failed` 日志，否则该案失败；随后关闭注入并要求恢复 checkout 成功。finally cleanup 复用只停止当前 Compose project 的包装器，不删卷。新增单测验证请求关联、重试证据门槛、恢复顺序和清理边界。Docker 当前受 npipe ACL 阻塞；本次仅离线测试，catalog 仍保持 pending，未计入宿主通过数。

## 2026-12-01 Compose 项目名隔离修正

Compose 文件 top-level `name: opspilot-lab` 会覆盖 `COMPOSE_PROJECT_NAME`。此前 pool/timeout 运行虽记录随机环境变量，但没有记录容器 `com.docker.compose.project` 标签，不能据此证明用了随机 project。撤销这两案的 catalog `verified` 状态，恢复 `pending`；旧报告和快照保留，不据此声称项目隔离。Runner 现在要求 `OP1_COMPOSE_PROJECT` 符合固定随机名前缀校验，并在每个 Compose 命令显式传 `-p`。cleanup 验证只剩该标签的项目容器，并比较运行前后全部容器 ID；stop 不删除卷。Docker 本轮未运行；需未来宿主重放确认。


## 2026-12-01 本机连接池与依赖超时 Compose 复验

在随机 Compose project 下运行 pool exhaustion 与 dependency timeout。运行前七个映射端口空闲；固定的九个既有用户容器前后名称一致（9/9，无缺失、无新增）。业务镜像从本地 python:3.12-slim 用 docker compose build --pull=false 构建；未拉取镜像。两案 baseline 均 HTTP 200；故障均 HTTP 502；恢复均 HTTP 200。Pool 故障/恢复耗时 117.6/54.8 ms；dependency timeout 为 494.5/43.3 ms。两案快照均同时含预期故障日志和 trace（各 1 项）。finally 清理各自 project 容器与网络，未删卷。原报告和快照保存在 Git 忽略的 .tmp/op1-pool-* 与 .tmp/op1-timeout-* 文件；catalog 仅把对应两项标记 verified，其余 24 项仍 pending。该结果仅为本机合成 Compose 复验。


## 2026-12-01 truth 到目录注入映射与隔离回归

目录 12 个基础案例现在全部显式映射 `run-scenario.ps1`。新增回归逐个比对 catalog fault、truth must-observe 和 PowerShell ValidateSet；8 个参数变体与 6 个证据不足合同没有 executor 映射。宿主矩阵为每轮产生 `opspilot-op1-matrix-*` 项目名，并传给 `OP1_COMPOSE_PROJECT`；`run-scenario.ps1`、`stop.ps1` 校验名字并显式使用 `docker compose -p`，不依赖会被 Compose top-level `name` 覆盖的环境变量。

本轮只做静态/离线验证，未运行 Docker。此前未记录容器 project 标签的矩阵结果不能证明隔离；当前宿主证据仍为 2/26，其他 24 案 pending。单案执行适配仍仅 pool、timeout、retry；catalog 映射仅证明 injector 入口存在，不代表该案已重放或 adapter 已验收。

## 2026-12-02 26 案执行就绪分组

新增 `scripts/classify_op1_case_readiness.py` 与 `reports/op1-case-execution-readiness.json`。分组为 12 个已有 fault 注入、8 个参数化候选、6 个证据不足合同。8 个候选仍只有目录中的 `threshold-*` 标签，没有应用层或 Compose 参数合同；因此不算可执行，也不提升 Compose 状态。6 个证据不足案仅有离线 source-failure 模拟，不伪装成宿主故障。

本轮 Docker 只读预检因本机 Docker Desktop 命名管道权限失败；没有启动 Compose。当前仅 2/26 有宿主证据。真实 `single/multi/auto` 尚未运行：冻结评测入口读取跟踪成本账本，且没有新鲜供应商余额预检证据；未读取账本内容、未调用供应商或模型。安全付费评测还需改用私有 fail-closed 账本并完成独立余额预检。分组结果不是运行成绩。


## 2026-12-02 参数化宿主复验

修复 catalog runner 对 `run-op1-case.ps1` 的 bad_release/参数变体适配；此前 `no_reviewed_isolated_adapter` 结论不再适用于这些已显式映射案例。运行器依赖每案随机 Compose project，并通过 `-p` 固定所有 Compose 操作；本轮未拉取镜像、未删除卷。

八个 case 的宿主复跑均通过基线/故障/恢复状态检查，故障订单均有相关日志和 trace，部署版本符合注入预期。涵盖连接池压力、bad_release、retry storm、inventory latency、dependency timeout、slow SQL 参数变体及 inventory latency/retry storm 参数变体。bad_release/dependency timeout 为 HTTP 502；延迟/重试场景均保持 HTTP 200，并由相应注入信号及耗时/重试证据判定。容器集合运行前后相同。详细脱敏指标见 [参数化宿主摘要](../../reports/op1-parameterized-host-matrix-summary.json)。

目录共 26 案：20 可判定、6 证据不足。现在 9 个 case 有宿主 Compose 证据（含既有 slow SQL 与 bad_release）；17 个仍 pending。参数变体属于已有机制的变体，不增加独立机制数。离线 rules 合同分仍只是合同夹具指标，不能代替单/多 Agent 实测。模型四模式未运行，生产泛化和其余案例的宿主覆盖未证明。完整冻结目录与运行就绪审计需在生成后复核哈希。


## 2026-12-02 剩余基础故障宿主复验

新增 `-Faults` 筛选，避免重跑已有通过场景。矩阵只选未验证的七类基础故障；每轮使用唯一 Compose project，构建参数固定 `--pull=false`，服务启动使用 `--no-build`。七案包括连接池压力、双根因、支付拒绝、陈旧库存、重复投递、Redis 不可用和库存耗尽。

首轮故障证据七案全通过；其中三案的恢复日志未进入首次查询窗口，整轮如实判失败并保留原始报告。加入最多六次、每秒一次的恢复遥测轮询后，只重跑这三案，恢复 HTTP 200、订单日志及 v1 部署证据均通过。脱敏结果与失败沿革见 [筛选宿主矩阵摘要](../../reports/op1-pending-host-matrix-summary.json)。容器集合前后相同；隔离 project 清理完成；未拉镜像、未删卷。

宿主证据现覆盖 16/26 个目录 case；另 10 案保持 pending：4 个参数变体缺运行时合同，6 个证据不足案只有离线来源故障合同。证据不足合同不是 Compose 注入结果。模型四模式仍因账本及新鲜余额预检条件不满足而 blocked。


## 2026-12-02 剩余 10 案的阻塞审计

本轮未新增故障注入器。4 个 pending 变体目前会重复既有机制，或目录参数没有被服务消费：

| 案例 | 当前阻塞 | 需要的合成合同 |
|---|---|---|
| `op1-variant-01` pool | 注入器没有区别于基础案的阈值参数 | 有界连接数/并发参数，并证明信号与基础案的区别 |
| `op1-variant-06` bad release | 固定错误主机与已验证基础案重复 | 明确 allowlist 的主机/版本组合，并关联 DNS 日志和部署记录 |
| `op1-variant-07` Redis | 目前是固定合成异常，目录参数没有运行时合同 | 隔离 Redis 地址/故障模式，验证连接拒绝日志和恢复 |
| `op1-variant-08` payment | 拒绝状态硬编码，参数未被服务读取 | 有界状态 allowlist，关联支付日志、checkout 结果和恢复 |

6 个证据不足案的 Python 合同夹具覆盖 `logs error`、空 trace、`metrics error`、部署窗口空缺、日志截断和孤立 trace。它们没有 Compose 来源故障注入器。宿主验收需要独立的本地来源 shim；每个 shim 必须保留错误/空/截断状态、验证有界时间窗与弃答，并证明隔离清理。当前规则合同夹具只验证分类结果，不算宿主遥测。

## 2026-12-02 参数变体运行合同与真实来源故障

`op1-variant-01/06/07/08` 已接通 `run-op1-case.ps1`：pool hold 时长限定 1–20 秒；bad release 只接受受控的 v2/v3 与对应无效 inventory host，并要求部署记录、订单关联 DNS 错误和 502/504；Redis 变体实际查询未解析的 `redis-unavailable` 主机；payment reject 只接受 429/503，并核对支付日志状态及 checkout 失败。服务、Compose 环境和注入脚本均读取这些参数。随后四案均通过隔离 Compose 复验。

新增 `scripts/op1_source_fault_harness.py`。六个证据不足用例通过真实 loopback HTTP 请求 `LabTelemetry`：logs 503、trace 先空后恢复、Prometheus 错误、deployment 空窗、日志结果截断、无订单关联的孤立 trace 并弃答。结果见 `reports/op1-source-fault-harness.json`。测试断言源状态、实际请求数、恢复/截断/弃答事实；`model_calls=0` 且 `compose_status=pending`。这些是本机 HTTP 来源故障证据，不标成 Compose 复验。首次受限测试因 Windows loopback 权限报 `WinError 10013`；在授权的本机运行上下文重跑后通过。

## 2026-12-02 六个证据不足案 Compose 宿主复验

新增 `lab/source_fault_service.py`、`lab/source-fault-compose.yaml` 与 `scripts/run_op1_insufficient_compose.py`。runner 从目录读取六个合成来源故障，只用本地 `python:3.12-slim` 镜像、显式随机 Compose project 和随机 loopback 端口；镜像预检通过，未 pull。Compose 注入覆盖 logs 503、trace 首轮空/后续恢复、Prometheus error、deployment 空窗、logs limit 截断和缺少 parent/order 关联的 orphan trace。每案用 `[start,end)` 30 秒窗口调用真实只读 `investigate_live`，断言来源状态、0 个根因和 `abstain`。

宿主报告 `reports/op2-insufficient-compose-host-a3c83ec6705e44bbb88b325121148bbf.json` 显示 6/6 通过。六案 model calls 均为 0；logs/metrics 错误、trace 延迟、deployment 空窗、截断与孤立 trace 的证据状态逐案保留。报告只保存 case/fault、状态、计数与清理结果，不保存原始遥测 ID 或日志正文。Catalog 六案现在标记 `compose_status=verified` 并绑定该报告；验收器拒绝无报告引用的 verified insufficient case。

runner 仅执行本随机 project 的 `compose down --remove-orphans`，不传 `--volumes`。报告确认本轮容器和网络清理、Docker volumes 前后相同，已有 9 个容器 ID/名称不变。

两份早期失败报告继续保留为本地诊断：第一次在 `docker ps` 预检命令处失败且未启动 Compose；第二次在 loopback harness 属性调用失败，且首次自动 down 因缺少 Compose 插值变量失败。随后按该次唯一 project 手工 down，只移除其容器/网络，并复核现有 9 个容器和 volumes 未变。中间有一轮六案源信号通过，但 harness 使用了 60 秒而目录要求 30 秒；该报告也保留，不计入最终通过数。最终通过数只来自上述 30 秒窗口报告。

这些 Compose 来源故障报告不是供 rules/single/multi/auto 重放的完整冻结遥测快照。OP-2 26 案矩阵仍为 0/26 case-bound snapshot；不得把六案 Compose 拒答结果计作 Agent 评测。

## 2026-12-02 slow SQL 宿主复核报告

将指定 `reports/op1-slow-sql-recheck-2b82dfd9d35349e7b4c33d76bd0c741a.json` 原样纳入安全分支。报告白名单复核确认：基线、故障和恢复请求均 HTTP 200；故障耗时 1586.8 ms、恢复耗时 43.7 ms；trace/log correlation 与 telemetry evidence complete 均通过；容器清理完成且 `volumes_deleted=false`。内容仅用于该 slow SQL 运行的复核，不增加目录案例或宿主覆盖计数。

报告含合成 Jaeger/日志证据；扫描未发现账户/账本元数据、密钥、用户路径、个人标识或其他现存容器名。新增 `tests/test_op_host_evidence_reports.py` 锁定两份宿主报告的结果、清理和公开字段边界；未纳入 internal、snapshot、账本或其他报告。

4 个参数变体均有实际运行参数合同和 Compose 宿主证据。pool、v3 bad release、Redis unresolved host、payment 429 均通过；目录现为 20/26 Compose verified。支付报告只发布脱敏合同结果：payment HTTP 429 已核对、orders 错误类别记为 `http_error`、checkout 502、恢复 200、清理通过；原始错误对象与订单标识不进入摘要。pool 首次失败报告保留：Compose 项目名含下划线，违反 PowerShell 项目名白名单；修正 slug 规则后重跑通过。Redis 首次失败报告保留：应用日志没有输出目标依赖主机；现在写入合成 `dependency_host` 并要求请求关联 DNS 故障日志，重跑通过。每轮 finally 清理只匹配随机项目的容器和网络，保留卷；九个既有容器前后相同。证据引用位于 catalog `compose_evidence_ref`。六案仍 Compose pending，但 loopback harness 有独立来源故障证据。模型调用未发生。

`execution_blocker`、`required_fixture` 和离线夹具引用已写入目录及就绪审计；10 案维持 pending。没有可安全区分基础案的参数化效果，因此本轮不把目录变体包装成新宿主成绩。
