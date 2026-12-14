# OpsPilot：证据驱动的本地故障调查原型

## Alertmanager webhook

运行 `python -m opspilot.alert_webhook --host 127.0.0.1 --port 8088 --queue var/alerts/incidents.jsonl --max-active-incidents 4096` 启动接收端。它接受 Alertmanager `POST /alerts/webhook` JSON，按显式本地服务拓扑和根因标签合并 60 秒内关联 firing 告警；未知服务按服务名/告警名隔离，不会因共享 group/root 标签误合并。首个 incident 快照写入 JSONL；60 秒窗口内后续关联告警追加更新快照，消费者按 incident ID 合并后仅在静默窗口到期时调查一次；提前运行会返回 deferred 并立即退出，不忙等。`--max-active-incidents` 默认 4096，达到上限时拒绝新 incident 并返回 HTTP 503，保留现有窗口键以免重复触发。spool 写入失败也返回 HTTP 503，提示 Alertmanager 重试。resolved 告警不触发调查。生产绑定非 loopback 地址时必须设置 `OPSPILOT_ALERT_WEBHOOK_TOKEN`，并放在 TLS 入口之后。

JSONL spool 为追加式证据队列，当前没有磁盘字节上限或自动轮转；部署方须监控磁盘并制定归档策略。活动 incident 上限只限制内存中的聚合键，不限制 spool 文件增长。

可用 `python -m opspilot.alert_webhook --consume-once --queue var/alerts/incidents.jsonl --results var/alerts/results.jsonl` 消费一次队列。`--consume-once` 行为保持不变。默认只调用 loopback `LabTelemetry` 与确定性 `investigate_live`，不调用模型。它用告警 `startsAt/endsAt` 生成不超过 24 小时的 UTC 窗；缺失或无效时间、resolver 异常、来源 `error/partial` 时不写完成结果，spool 保留供重试。成功或证据不足结果按 incident ID 幂等记录。

需要自动等待静默窗时，可运行常驻 rules-only worker：

```powershell
python -m opspilot.alert_webhook --serve --queue var/alerts/incidents.jsonl --results var/alerts/results.jsonl --poll-interval-seconds 2 --error-backoff-max-seconds 30
```

Worker 每轮扫描同一 JSONL spool；deferred incident 留在队列，静默窗到期后只调查一次。轮询间隔默认 2 秒，消费错误使用指数退避，最大间隔默认 30 秒；成功轮次重置退避。SIGTERM 或 Ctrl+C 会在当前轮结束后优雅停止。Worker 不删 spool 行，结果账本按 incident ID 幂等去重。它以前台进程运行，需由操作者的进程管理器启动和重启；本项目未提供 Windows Service、systemd 或高可用部署配置。常驻模式固定 rules-only；multi 仍只允许通过单次消费命令显式选择。

离线测试使用 fake telemetry、fake 时钟和 fake consumer；覆盖 deferred 后继续轮询、到期单次调查、错误退避与停止时保留 incident。未验证真实宿主负载、长期运行或存储故障恢复。

历史复验记录：`tests/test_alert_webhook.py -q` 曾为 24 passed；后续受限环境复验曾为 28 passed、1 skipped。当前结果见下方 2026-12-09 记录。合成端到端测试先提交 1 条主故障，再并发提交 5 条衍生告警；HTTP 计数证明只触发 1 次流水线、抑制 5 次重复调度，预算/超时分支继续验证证据型降级。另覆盖容量满或 spool 写入失败时 HTTP 503。只用合成/fake 数据，不代表生产负载或模型评测。

2026-12-07 同一本机宿主复验：`tests/test_agents.py -q` 为 20 passed。覆盖 A2A loopback 与 Multi-Agent fake-provider 的预算、超时、用量缺失降级。本轮受限环境中，Agent 预算/超时定向回归另为 3 passed；未调用真实模型或外部服务。受限环境可能阻止 loopback socket，因此 A2A 结果以本机宿主复验为准。

`--strategy multi` 是单次消费的显式 opt-in；必须同时传 `--allow-model-egress --cost-cap-usd <正数且不超过0.50>`。它仅接受所有遥测来源状态为 `ok`、且 live hypothesis 至少有两条跨来源支持引用的报告。内存 adapter 只传字段白名单与已验证 record ID；缺证据或坏引用回到 rules-only。结果文件只保存裁决、引用和用量摘要，不保存遥测正文。预算预留失败会在 provider 构造前降级；超时或预算降级摘要保留白名单阶段/原因码，不含异常文本。此选项允许真实模型外发，默认 rules 路径零模型调用。

## OP-1/OP-2 合成验收进度

| 集合 | 案数 | Compose 复验 | 当前证据 | 限制 |
|---|---:|---:|---|---|
| 可判定 | 20 | 0/20 case-bound snapshots | rules-only synthetic v2：exact root set 4/20（20%）；root P/R 1.000/0.190476；evidence P/R 0.948718/1.000；弃答 16/20；错根因 0；P95 0.0031 ms | 不是 Agent 准确率、Compose 复验或生产证据 |
| 证据不足 | 6 | 0/6 case-bound snapshots | 正确弃答 6/6；错误断言 0/6；来源故障宿主证据未组成绑定快照矩阵 | 模型策略未运行 |
| 总计 | 26 | 0/26 case-bound snapshots | 冻结目录 SHA-256 见 `reports/op2-case-catalog-rules-contract.json`；12-03 复算见 `reports/op2-synthetic-contract-rules-20261203.json` | 模型模式未运行 |

部分故障来源已有独立 Compose 证据，但没有形成 26 案逐案绑定快照，因此不计入矩阵覆盖。合成 v2 评分由注入配置生成快照后运行真实 rules-only investigator；scorer 才读取 gold。详见 [OP-1 执行就绪审计](reports/op1-case-execution-readiness.json)、[六案 Compose 汇总](reports/op2-insufficient-compose-host-a3c83ec6705e44bbb88b325121148bbf.json) 和 [OP-1 阶段记录](docs/learning/stage-OP1.md)。

指定 slow SQL 复核报告记录基线/故障/恢复 HTTP 均为 200，故障与恢复耗时分别为 1586.8 ms 和 43.7 ms，trace/log 相关、容器清空且卷保留。此报告是 slow SQL 的复核证据，不额外增加案例数，见[宿主报告](reports/op1-slow-sql-recheck-2b82dfd9d35349e7b4c33d76bd0c741a.json)。

2026-12-03 按用户确认的冻结计划完成三案四策略评测：18 次请求尝试、全部 12 个策略/案例结果完成，费用上界 `$0.00685108`。累计账本峰值 `$0.65920461/$3.00`，剩余 `$2.34079539`。金额按 token 费率估算，不是供应商账单。计划 SHA-256 `c52c0fc05d2c9d38bbf19e9c8e0a2d684ae02a14b84f1fca5d2bc544da82278a`；预检通过、推理调用前检查冻结哈希。详见[本轮脱敏报告](reports/op3-three-case-model-aa508aad-f009-4cc4-baed-6b3043050bca.json)。此前 17 次请求的部分运行仍保留为历史记录：[部分运行摘要](reports/op3-three-case-execution-rerun-4f584352-0deb-4c79-9c7a-706f1fa57fc5.json)。

### OP-3 四策略测量状态

初轮复测发现 `multi-agent` 的一个专家请求因 320-token 输出上限截断。已将专家单次输出限额调至 512，仍禁用重试；新哈希计划按同一冻结题集复测。

| 策略 | 完成案数 | 精确根因集命中 | Top-3 根因召回 | 证据 P/R | 模型调用 | 本次费用上界 USD | P95 端到端 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| rules | 3/3 | 1/3 | 0.333 | 0.013/1.000 | 0 | 0 | 0.0132 |
| single | 3/3 | 1/3 | 0.333 | 0.500/0.333 | 3 | 0.00129122 | 1836.5271 |
| multi-agent | 3/3 | 1/3 | 0.333 | 0.500/0.333 | 15 | 0.00629816 | 4697.3882 |
| auto | 3/3 | 1/3 | 0.333 | 0.013/0.333 | 0 新请求 | 0 新费用 | 27.2483 |

复测共 18 次请求，费用上界 `$0.00758938`；累计账本峰值 `$0.67998111/$3.00`，剩余 `$2.32001889`。multi-agent 截断消失，但精确根因命中仍为 1/3，未提升准确率。Auto 复用 Single 与 rules 结果，不是独立付费臂。三案仅描述冻结合成快照；不外推生产准确率。费用是 token 估算，不是供应商账单。详见[脱敏复测汇总](reports/op3-three-case-model-retest-2026-12-03.json)、[上一轮机器报告](reports/op3-three-case-model-aa508aad-f009-4cc4-baed-6b3043050bca.json)、[OP-2 阶段记录](docs/learning/stage-OP2.md)、[OP-3 阶段记录](docs/learning/stage-OP3.md) 与 [OP-4 阶段记录](docs/learning/stage-OP4.md)。

账本另记录同日更早的一次未完成运行 `a3aa6b87-41d0-4c16-bae8-53c2167e179f`：17 次 provider 尝试中有 16 条用量完成记录、1 条失败请求 worst-case 记录；没有找到对应的完成结果报告。该次 run peak 估算 `$0.01318712` 已计入累计账本，但不作为策略成绩；完成的 18 请求复测才是上表依据。

后续离线审计发现 rules 输出曾把整个时间窗的遥测 ID 都算作已引用证据。现仅返回根因支持记录，每根因最多 8 条、总计最多 16 条。冻结快照离线复算中，`normal_slow_sql` 证据精度由旧报告的 `0.013` 修正为 `0.5`，召回 `1.0`，模型调用为 0；另外两案仍因证据不足或冲突而弃答。上方付费表是修复前结果，不被离线复算覆盖。详见[规则证据范围离线报告](reports/op3-rules-evidence-scope-offline-2026-12-03.json)。

2026-12-10 修复 payment 超时反证范围：此前任意低延迟 payment span 都会全局反驳超时；现在仅同一 trace、相差不超过 2 秒且订单 ID 不冲突的成功 span 才算反证。新增回归后，冻结三案 rules-only exact root 从 1/3 到 2/3；`contradictory_payment` 正确识别，`missing_pool_evidence` 仍按证据不足弃答。`tests/test_live_telemetry.py` 与 `tests/test_op3_offline_frozen_strategies.py` 共 30 项、11 子项通过，模型调用 0。此结果是付费四策略评测后的 rules-only 离线复算，不更新上表 single/multi/auto 成绩；详见[机器复核报告](reports/op3-rules-correlation-recheck-2026-12-10.json)及[可复现脚本](scripts/audit_op3_rules_correlation_fix.py)。

修复后按获批计划 `909977e84fae78cdab7b92fd454995fb2ed7cd4ffa263d5073320c3c484deb6a` 重跑三案四策略：3/3 案例完成，18 次请求，无失败、超时或取消；运行峰值估价 `$0.00763258`，项目累计峰值 `$0.69524297/$3.00`，剩余 `$2.30475703`。金额是 token 费率估算，不是供应商账单。

| 策略 | 覆盖 | Exact root / Top-1 | Top-3 recall | Evidence P/R | 模型调用 | 估算费用 USD | P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|
| rules | 3/3 | 2/3 | 0.6667 | 0.500/0.6667 | 0 | 0 | 0.0145 |
| single | 3/3 | 2/3 | 0.6667 | 0.500/0.6667 | 3 | 0.00130682 | 1897.9415 |
| multi-agent | 3/3 | 2/3 | 0.6667 | 0.500/0.6667 | 15 | 0.00632576 | 3406.9847 |
| auto | 3/3 | 2/3 | 0.6667 | 0.500/0.6667 | 0 | 0 | 9.962 |

四策略在这 3 份合成快照上均命中 2/3；本样本没有显示模型策略优于 rules。`auto` 本轮没有触发模型调用。该小样本不能代表生产准确率或策略普遍优劣。详见[聚合评测与 provenance 摘要](reports/op3-three-case-model-public-summary-2026-12-10.json)。原始逐案评测报告保留在本地；汇总文件只含聚合指标与哈希，不含案例、gold、提示、遥测、模型响应或数据库行。原始运行报告漏记获批计划 SHA 和 `live_investigation.py` 哈希；聚合报告补绑计划、预检和运行前源码提交 `2cef503`。后续评测代码已修复哈希清单，纳入根因调查实现。

OP-2 26 案×4 策略离线预算计划见 [完整矩阵计划](reports/op2-full-matrix-budget-plan.json)。当前 26 案没有逐案绑定的冻结遥测快照；既有宿主证据不能替代矩阵输入。完整模型矩阵超过项目 cap，未冻结或执行缩减子集。输入字节上限尚未由付费 runner 强制，因此预算计划只是条件估算。rules 合同夹具分数不属于 Agent 成绩。

2026-12-09 三案四策略评测已完成，使用 3 个冻结合成案例；结果不可外推到生产或更大样本。每种策略均完成 3/3、失败 0。四策略均为 exact-root-set 1/3、top-1 1/3、top-3 recall 0.3333、evidence precision 0.5000、evidence recall 0.3333。

| 策略 | 完成/失败 | Exact root set | Top-1 | Top-3 recall | Evidence P/R | 模型调用 | 估算费用 USD | P95 ms |
|---|---:|---:|---:|---:|---:|---:|---:|---:|
| rules | 3/3，0 | 1/3 | 1/3 | 0.3333 | 0.5000/0.3333 | 0 | 0 | 0.1346 |
| single | 3/3，0 | 1/3 | 1/3 | 0.3333 | 0.5000/0.3333 | 3 | 0.00125162 | 1833.0713 |
| multi | 3/3，0 | 1/3 | 1/3 | 0.3333 | 0.5000/0.3333 | 15 | 0.00637766 | 4620.6838 |
| auto | 3/3，0 | 1/3 | 1/3 | 0.3333 | 0.5000/0.3333 | 0 | 0 | 78.2843 |

本次共 18 次 provider 请求；run actual peak 为 `$0.00762928`，预留为 `$0.37`；项目累计 peak 为 `$0.68761039/$3.00`。这些是本次合成评测记账摘要，不是供应商账单。源报告保留在本机私有目录；README 不复制提示、遥测或逐案内容。26 案模型矩阵仍缺逐案冻结遥测与 Agent 评测。

2026-12-09 本机受限环境复验：`tests/test_alert_webhook.py -q -p no:cacheprovider` 为 37 passed、1 skipped；跳过项需 loopback socket。该套件覆盖主故障加五条并发衍生告警仅启动一次流水线、静默窗合并、活动容量拒绝、spool 新建/更新写入失败重试、常驻停机，以及 fake-provider 预算/超时降级。`tests/test_agents.py` 排除四个 loopback 测试后为 16 passed、4 deselected；合跑时这四项因 `WinError 10013` 连接拒绝失败。另跑 fake-provider 预算/超时/用量失败子集为 6 passed。该结果只说明当前受限环境的 loopback 限制，不代表降级逻辑失败。所有本轮测试均未调用真实模型。

2026-12-10 宿主权限复验：`python -m pytest tests/test_alert_webhook.py tests/test_agents.py -q` 为 58 passed。覆盖 Alertmanager 风暴合并、队列重试和 fake-provider 预算/超时降级；未调用真实模型。

Webhook 使用标准库 `BaseHTTPRequestHandler`，没有 FastAPI/ASGI app 可供 ASGI in-process transport 调用。新增 in-process handler 测试覆盖错误路由、认证失败和无效 JSON/payload；它不模拟 TCP 成功。实际 loopback HTTP 测试单独验证监听器，但在受限环境中因 socket 权限跳过。

离线补充：新合成多根因合同夹具经 `investigate_live` 得到两个高置信假设，每项由多个来源支持；规范化 Jaeger spans 显示 orders 到 PostgreSQL 查询的父子关系，查询耗时 1.5 秒。它是内存合成测试，不是 Collector/Jaeger 宿主采集证据。CLI 测试验证票据签发后进入 `dry_run_completed`，模拟结果通过，外部调用/写入为 0，未验证真实环境。

业务痛点是订单接口超时常由支付、库存或数据库依赖引起；把全部遥测直接交给模型会增加延迟与费用，也容易把相关信号误当根因。项目先按规则读取有界指标，再查询对应日志、trace 和部署；证据不足时弃答，只在规则无法解释强信号时升级模型。OP-1 慢 SQL 宿主复测中，独立 trace 显示数据库查询约 1.5 秒、支付 spans 仅 25–29 微秒；四路都命中该单例根因，但 Multi 比 Single 多 `$0.001335`、慢约 594 ms，未增加命中。详见[慢 SQL 逐路实测](docs/learning/OP1-vertical-slice.md)。这说明选择性升级值得测，不证明总体成本或准确率收益。

Multi-Agent 成本门现要求每次响应包含有效 `prompt_tokens` 和 `completion_tokens`。用量缺失、专家超时或专家异常时，立即停止后续交叉审查/裁决，保留规则证据并降级；报告带失败阶段、调用数和保守预留估算，避免把未知成本记成 `$0`。预算拒绝时实际估算费用为 0，另列未执行的预留额。降级结论置信度标为 `unscored`，不把规则分数伪装成概率。预算预留在 Provider 构造前执行。预算、超时和缺失用量行为由 fake-provider 单测覆盖；Alertmanager 一次性消费者默认 rules-only，multi 需要显式外发开关、全来源 `ok` 与跨来源支持，并受 `$0.50` cap 限制。未将受限环境的 A2A loopback 失败计为 Agent 功能失败或通过。

核心是规则驱动的只读证据采集与故障调查。`rules` 不调用模型。`auto` 在多个根因各有跨源强证据时调用多 Agent；单个强候选仍被规则弃答时调用单 Agent；其余保留规则结果。新合成复测中，这种选择性升级保住多根因召回，调用次数与费用明显低于全量多 Agent。默认仍是 `rules`；`multi-agent` 可显式调用。模式都不连接生产系统，也不执行修复操作。

## 生成数据

S0 数据生成器需要 Python 3.10 或更新版本。MCP SDK 需要 Python 3.11 或更新版本。

运行：

```powershell
python scripts/generate_dataset.py
```

脚本固定随机种子 `20261019`，生成 `data/incidents.jsonl`。文件包含 6 个已标注故障案例（每类 2 个）和 2 个证据不足案例。根因标签保存在独立的 `data/labels.json`，供评测读取；调查工具不应把标签作为输入。

incident JSONL 每个非空行都必须是对象，并包含唯一字符串 `incident_id`；格式错误会报告行号。

重复生成后，数据内容和 SHA-256 文件哈希应完全一致。脚本以退出码 1 报告数据验证失败。

## 数据边界

所有服务、事件和观测数据均为本地合成样本，不含真实用户数据。时间使用 UTC。每条观测都有稳定的记录 ID。案例只表达可观测信号，不假装是真实生产事故。

## 调查案例

```powershell
python -m opspilot investigate pool-01
python -m opspilot investigate unknown-01 --format json
python -m opspilot investigate pool-01 --missing-source logs
python -m opspilot investigate downstream-01 --inject timeout:logs --no-state
python -m opspilot investigate pool-01 --mode multi-agent --token-budget 12000
python -m opspilot investigate pool-01 --mode auto
```

调查器先查指标，再依指标选择 logs、traces、deployments。报告含假设账本、跨信号关联、支持/反证引用、查询参数、原始记录和成本。`--missing-source` 模拟来源缺失；`--inject timeout:logs`、`duplicate:traces` 或 `out_of_order:logs` 模拟故障。异常演练加 `--no-state`，避免复用之前的成功查询。单次行数上限为 1–1000，总查询预算为 1–12。

默认检查点写入 `var/state/<incident_id>.json`，查询与审批审计写入 `var/audit.jsonl`。这些运行文件已加入 Git 忽略规则。

## 本地核心验收

配置依赖后，可用以下命令验证规则调查主流程与完整测试：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-dev.txt
.\.venv\Scripts\python.exe -m opspilot investigate pool-01 --no-state
.\.venv\Scripts\python.exe -m pytest -q
```

规则调查不需要模型密钥；模型模式需要在本地 `.env` 配置服务凭据。当前收敛验收记录见 `docs/learning/OP2-telemetry-robustness.md`。

多 Agent 模式需要 `.env` 设置 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`。专家按来源隔离证据上下文，进行独立推断；交叉质询与裁决由额外模型调用完成。规则模式仍是离线基线。详见 `docs/learning/stage-S5.md`。

首次配置可复制 `.env.example` 为 `.env` 并填写模型服务配置。密钥只放在本地 `.env`，不要提交。

交叉质询通过本机 A2A v0.3 JSON-RPC Agent Card 和 task 生命周期完成。MCP 只负责只读工具访问；A2A 负责 Agent 任务委派。详见 `docs/learning/stage-S6.md`。

## 审批模拟

```powershell
python -m opspilot simulate-action config-01 --approval reject --event-id demo-reject-001
python -m opspilot simulate-action config-01 --approval approve --event-id demo-approve-001
```

两种决定都只记入本地审计。批准结果标为 `simulated_execution`，不会连接或修改外部系统。相同事件 ID 重复提交会返回 `duplicate_ignored`。

## OP-4 限时批准与修复 dry-run

新版本地安全演练仅接受 `test` 环境，且只允许服务重启或版本回滚模拟。批准需人工在 CLI 输入 `APPROVE <case-id>`；签名票据 30–300 秒过期、绑定环境/动作/服务、一次使用。`agent` 角色无批准权限。dry-run 输出本地审计、模拟回滚和模拟验证，不连 Docker、MCP 或业务 API；实际回滚状态永远标记为“未验证”。命令和安全边界见 `docs/learning/stage-OP4.md`。

## MCP 只读服务

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m opspilot.mcp_servers logs
```

用 `traces` 替换 `logs` 可启动追踪服务。两者均通过 stdio 暴露带时间窗与行数上限的只读工具。

`.\scripts\run_investigation.ps1 -IncidentId downstream-01` 可运行本地调查；`.\scripts\run_mcp.ps1 -Source logs` 可启动日志 MCP 服务。

实验台启动后，`.\scripts\run_mcp.ps1 -Source live` 暴露只读实时遥测 MCP。工具要求 UTC 起止时间和最多 1000 条上限；`investigate_live_incident` 返回根因候选、正反证据引用、来源缺失、时间漂移与 trace 覆盖提示。启发式置信度不是校准概率，证据不足时弃答。

`.\lab\evaluate-all.ps1` 逐个重放六种故障，对照规则、单 Agent、全量多 Agent 和自动路由；固定同一遥测快照、模型与零温度，统计根因命中、证据 P/R、成本/成功例、P95 和失败。全程由 `$0.50` 累计峰值账本限额保护；每例结果写入 `reports/lab-strategy-<case>.json`，汇总写 `reports/lab-strategy-summary.json`。执行前需要 Docker Desktop 和 `.env` 模型配置。

## 微服务故障实验台

`lab/compose.yaml` 提供 gateway/orders/inventory/payment、PostgreSQL、Redis、OTLP、Jaeger 与 Prometheus。六种可重放故障与双根因清单见 `lab/scenarios/truth.json`。需先启动 Docker Desktop，再运行 `.\lab\run-scenario.ps1 -Scenario slow_sql`；六场景服务烟测为 `.\lab\smoke.ps1`。端口仅绑定本机。详见 `docs/learning/stage-OP1.md`。

宿主机遥测 HTTP 端点：

| Host 地址 | 服务 | 路径 | 用途 |
| --- | --- | --- | --- |
| `127.0.0.1:18080` | gateway | `/deployments`、`/checkout`、`/metrics` | 发布记录、下单、服务指标 |
| `127.0.0.1:18081` | orders | `/logs`、`/metrics` | 业务日志、服务指标 |
| `127.0.0.1:18082` | inventory | `/logs`、`/metrics` | 服务日志、服务指标 |
| `127.0.0.1:18083` | payment | `/logs`、`/metrics` | 服务日志、服务指标 |
| `127.0.0.1:19090` | Prometheus | `/api/v1/query`、`/api/v1/query_range` | 指标查询 |
| `127.0.0.1:16686` | Jaeger | `/api/traces` | Trace 查询 |

故障实验重点查 orders 日志 `http://127.0.0.1:18081/logs` 和 gateway 发布记录 `http://127.0.0.1:18080/deployments`。`18081/deployments` 不存在，会返回 404。带时间窗的 logs/deployments 查询须共用本次运行的 UTC `start/end`；部署时间戳满足 `start <= timestamp < end` 才会返回。可复制 `docs/learning/op1-dependency-timeout-host-card.md` 的查询步骤。

## 测试

```powershell
.\scripts\setup.ps1
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe scripts/evaluate.py
```

## 目录

- `docs/incident-contract.md`：故障因果模型、观测契约和评测口径。
- `data/incidents.jsonl`：调查输入与合成原始观测。
- `data/labels.json`：根因真值及证据充分性标签。
- `data/benchmark/`：48 个冻结合成事故及分开的 train/validation/test 标签；test 标签不进入 Agent 上下文。
- `data/complex-benchmark/`：独立的 64 例跨服务冲突集；与旧 benchmark 分开冻结，含噪声、缺证与不可判定样本。
- `data/causal-benchmark/`：独立的 100 例因果链与多根因集，含 30 例冻结盲测；训练/验证/测试标签分开保存。数据全为新写合成样本，外部公开集的许可状态见 `docs/learning/stage-S13.md`。
- `data/causal-benchmark-replication/`：新随机种子生成的独立 100 例复测集；用于冻结 auto 路由复测，仍属同模板合成数据。
- `opspilot/memory.py`：仅从 train 案例检索历史提示，实时遥测始终优先。
- `scripts/evaluate_agents.py`、`reports/agent-evaluation.json`、`reports/agent-evaluation.md`：规则、单 Agent、多 Agent 盲测、引用、安全、延迟、token、费用和故障恢复报告。
- `scripts/evaluate_agents.py --benchmark-dir data/complex-benchmark`：独立复杂集规则/单/多 Agent 对照；`scripts/evaluate_complex_routing.py`：仅用 validation 结果回放 auto 路由。
- `reports/complex-agent-evaluation.json`、`reports/complex-validation-evaluation.json`：复杂集逐例模型输出、A2A 交接、调用数、tokens、费用与分策略统计；`reports/complex-routing-validation.json`：validation 路由回放。
- `reports/causal-agent-evaluation.json`、`reports/causal-agent-evaluation.md`：30 例新因果盲测三路实测、Top-K/多根因、证据质量、延迟、失败和费用。
- `reports/causal-routing-validation.json`、`reports/causal-routing-replication.json`：成本感知 auto 路由验证集实测与新 seed 复测。
- `reports/api-cost-ledger.jsonl`：历史报告估算与本轮逐次请求峰值费用记录；不是服务商账单。
- `lab/run-vertical-slice.ps1`、`scripts/evaluate_vertical_slice.py`：本地 slow SQL baseline/注入/恢复控制器及费用预检、四路评分器；`lab/scenarios/vertical-slow-sql.json` 单独保存注入配置与 oracle。
- `reports/vertical-slow-sql-window.json`、`reports/vertical-slow-sql-snapshot.json`、`reports/vertical-slow-sql-evaluation.json`：真实服务时间线、遥测快照及四路对照结果；完整分析见 `docs/learning/OP1-vertical-slice.md`。
- `scripts/train_routing_policy.py`、`scripts/evaluate_routing_policy.py`：从轨迹奖励学习上下文路由策略并做独立评估。
- `reports/reward-training.json`、`reports/reward-evaluation.json`、`reports/reward-evaluation.md`：路由 policy 的训练轨迹和未更新留出评估。
- `scripts/generate_dataset.py`：固定种子的生成器和结构校验。
- `scripts/generate_complex_benchmark.py`：复杂事故集独立生成器，不覆盖旧真值。
- `docs/learning/stage-S0.md`：S0 技术讲解、生成验证结果、亲手实验和面试问题。
- `docs/learning/stage-S1.md`：S1 技术讲解、调查实测、亲手实验和面试问题。
- `docs/learning/stage-S2.md`：S2 跨信号调查、反证和实测记录。
- `docs/learning/stage-S3.md`：S3 可靠性、审批模拟、MCP 联调和实测记录。
- `docs/learning/stage-S4.md`：S4 固定集评测、结果解释和投递材料。
- `docs/learning/stage-S5.md`、`docs/learning/stage-S6.md`、`docs/learning/stage-S7.md`：多 Agent、A2A 生命周期、盲测与历史记忆阶段说明。
- `docs/learning/stage-S8.md`：冻结盲测对比、模型成本与结果边界。
- `docs/learning/stage-S9.md`：trajectory reward 与 contextual-bandit policy 学习边界。
- `docs/learning/stage-S10.md`：复杂冲突集来源、合成边界、冻结哈希与盲测设计。
- `docs/learning/stage-S11.md`：复杂集盲测字段、官方 A2A SDK 互通和安全边界。
- `docs/learning/stage-S12.md`：复杂集结果、成本感知自动路由与简历边界。
- `docs/learning/stage-S13.md`：独立多根因盲测集、许可审计和复现方式。
- `docs/learning/stage-S14.md`：冻结 30 例实测结果、费用边界及 Multi-Agent 路线决策。
- `docs/learning/stage-S15.md`：根据根因证据强度进行选择性升级，并在新 seed 测试集复测。
- `docs/learning/stage-OP1.md`：本地微服务故障实验台、重放方式与验证边界。
- `docs/learning/OP1-vertical-slice.md`：健康基线→慢 SQL 注入→遥测 oracle→服务恢复的可复现实验、四路对照与成本边界。
- `docs/learning/stage-OP2.md`：只读真实遥测适配、因果证据账本和弃答边界。
- `docs/learning/stage-OP3.md`：四路策略对照、模型费用闸和指标口径。
- `docs/learning/stage-OP4.md`：一次性人工批准、环境/权限拒绝和模拟回滚边界。
- `docs/threat-model.md`：本地原型威胁模型与安全不变量。
- `docs/architecture.md`：系统架构图。
- `docs/resume-bullets.md`：带样本量限制的简历 bullet 草稿。
- `reports/evaluation.json`、`reports/evaluation.md`：固定集两轮运行的逐例原始结果和指标摘要。
- `scripts/setup.ps1`、`scripts/run_investigation.ps1`、`scripts/run_mcp.ps1`：Windows 本地安装与运行入口。
- `opspilot/`：只读查询、假设账本与 CLI。
- `tests/`：各阶段闭环、可靠性和 MCP 联调测试。

复杂集互通测试需额外安装官方 A2A SDK：

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements-a2a-interop.txt
.\.venv\Scripts\python.exe -m unittest tests.test_a2a_sdk_interop -v
```
# Synthetic OP-2 case catalog

See [stage-OP2](docs/learning/stage-OP2.md) and the deterministic contract report at `reports/op2-case-catalog-rules-contract.json`. The 26-row input is a planning/contract catalog, not 26 independently replayed service incidents. Its rules metrics use self-generated contract fixtures only. A separate 3-case frozen synthetic four-strategy evaluation completed on 2026-12-09; each strategy completed 3/3 cases, but exact/root-cause Top-1 was only 1/3. This does not establish 26-case model quality or full live Compose coverage.

2026-12-10 A2A 回归：宿主 `tests/test_agents.py` 的 4 个 loopback 用例被 Windows `WinError 10013` 阻断；改在已有 Docker runner 内复跑同一文件，20/20 passed。容器无外网、只读根文件系统、非 root，项目源码只读挂载；模型和外部网络调用均为 0。宿主失败是宿主权限问题，不是 A2A 测试失败。报告：[A2A 容器回归](reports/op3-a2a-container-regression-2026-12-10.json)。该试跑用 NN Python 3.14 site-packages 只读 overlay 到 Python 3.12 容器，禁用 pytest 插件自动加载；不是锁定 Linux 依赖环境，也不是 OpsPilot 全量测试。
2026-12-10 在禁外网、只读 rootfs 容器内合并复跑 	ests/test_agents.py 与 	ests/test_alert_webhook.py：58 passed。覆盖 A2A loopback、Alertmanager storm、单次派发及预算/超时降级；全为本地合成/fake 测试，无模型或外部网络调用。NN Python 3.14 site-packages 只读 overlay 到 Python 3.12 runner，pytest 插件自动加载关闭；该结果不是锁定 Linux 环境、全量套件或生产负载证明。详见[容器回归报告](reports/op3-a2a-alert-container-regression-2026-12-10.json)。

## 自主调查实验入口
运行 `python -m scripts.inquiry_calibration`，无需密钥。见 [演示](docs/demo.md)、[架构审计](docs/architecture-audit.md) 和 [八案脚本校准](reports/upgrade-evaluation/README.md)。实验路径独立于默认告警消费者。外部微服务和真实模型对照待验收。

运行 `python -m opspilot.review_cli --demo --strategy auto` 可复现复合案。三轮 Auto 为 7/8、6/8、7/8，首轮未升级，第三轮支持多候选。均为同集开发校准。官方 Demo 八种配置只完成生成核验，实际部署 0。
