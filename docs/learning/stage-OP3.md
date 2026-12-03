# OP-3：模型策略与费用对照

## 2026-11-16 离线输入与 ValueError 路径

离线复核只读取 runner、策略代码、已登记的三份合成快照及既有失败诊断，
没有读取费用账本、replay、checkpoint 或临时目录。fake provider 逐例验证
rules/single/multi/auto 使用同一冻结来源记录；single 与 multi 专家输入的
record ID 按 source 一致，adjudicator 仅接收这些冻结 record ID。payload
拒绝 truth/root causes/gold evidence 等标签。测试共 2 项、6 个子测试通过。

既有失败诊断将 multi 的 ValueError 归为 provider usage 元数据格式问题，
但明确未保存原始值。因此无法确认当时具体字段和值，不把离线样例冒充原始根因。
新增 fake provider 以非 JSON 的 prompt_tokens_details 字符串复现此错误路径；
评测将策略标记 failed、回退 rules，并记录脱敏的 provider_usage 字段码，
不保存原始 usage 内容。三案真实评测状态及失败报告保持不变；无模型请求、
无账本读写。

## 固定实验口径

`scripts/evaluate_lab.py` 先一次读取同一时间窗的真实服务遥测，再把同一 snapshot SHA-256 输入四种策略：规则、单 Agent、全量多 Agent、自动路由。真值文件只在模型调用结束后用于评分，不进入模型输入。多 Agent 对四个来源分别并行分析，再用独立裁决调用汇总；来源专家不会看到其他来源原始记录。

模型固定为 `.env` 的 API ID `deepseek-v4-flash`，温度为 0。DeepSeek 当前官方文档说明旧 ID 继续接受，但请求转到 V4.1 Flash 并按 Flash 费率计价；评估器使用峰时保守费率：缓存命中输入 `$0.006/M`、未缓存输入 `$0.30/M`、输出 `$1.20/M`。[官方价格页](https://api-docs.deepseek.com/quick_start/pricing/)

`RunBudget` 从逐请求账本读取历史峰值，所有运行共用 `$0.50` 累计上限；超额请求在发送前拒绝。OP-3 后峰值 `$0.43784833`；随后 OP-1 单场景垂直切片将峰值提高到 `$0.46394690`，剩余 `$0.03605310`。预算上限不是账户余额。失败请求按预留上限计入峰值账本，成功请求按模型返回 tokens 估算。无模型调用的 rules 路线费用为零。

输出 Top-1、Top-3 根因召回、完整根因集合命中、误报根因数、证据 precision/recall、每例模型调用数、估算成本/成功例、P95 与失败例。每例的成本成功数只对完整根因集合命中计数。证据 gold 由冻结机制对应的实测遥测记录在评分器中选取，评价报告保存引用 ID；机制标签不交给 Agent。

自动路由只在规则没有结论且存在强歧义候选时升级。已被跨源证据充分支持的规则结论直接保留。模型提出的根因还必须引用规则账本中同一根因的两条真实支持记录、来自两个独立来源；否则该声明会被抑制。

## 重放

启动 Docker Desktop 并确认 `.env` 仍配置固定模型后：

```powershell
.\lab\evaluate-all.ps1
```

脚本每次只启动一个故障、重置实验数据库、发送一笔订单、在同一时间窗运行四策略，再转到下一故障。单案例结果及汇总分别写入 `reports/lab-strategy-<case>.json` 和 `reports/lab-strategy-summary.json`。重复运行会继续使用同一 `$0.50` 累计账本，因此可能在后续案例停止模型请求；失败和停止原因保留在报告中。

已有六个冻结故障窗口的对照结果，Multi 六例均失败，不能比较其准确率或声称收益。一个较早的非冻结开发窗口花费 `$0.0045072`，复现了 `finish_reason=length`。最终升级验收在另一个全新本地依赖超时窗口对照 rules、single 与 Multi：10 次尝试的最坏预留 `$0.038859`，实际 7 次请求、账本估算 `$0.01365257`。Multi 专家首次 320-token 截断后，512-token 重试成功。本例根因及证据都命中独立 oracle，但单例不能证明泛化或生产收益。详细轨迹和限制见[最终升级验收](../../reports/final-upgrade-acceptance.md)。冻结集未重跑。

离线路由边界回归重新运行 S15 mock harness 的 30 个冻结 test 案例，覆盖五类机制、每类 6 例。每案保留 `query_count` 与 `query_budget_exhausted`，两者也进入确定性 fingerprint。默认查询预算 8 时，auto 选 rules 18 例、single-agent 6 例、multi-agent 6 例；6 个 insufficient/conflicted 案例均留在 rules 并弃答。模拟器 model_calls 与费用都为 0。将查询预算降至 2 后，Investigator 标出未完成 follow-up；修复后的 auto 对 30/30 案例降级至 rules，均无根因输出。预算参数为 2 的运行清单在内存中通过校验。此测试证明冻结输入下的路由降级与报告契约，不证明 Agent 质量或模型收益。

另外用本地 fake call gate 拒绝 Auto single 路由预算申请：不调用 FakeChatModel，记录 `fallback_route=rules`，输入全空时保持 `insufficient_evidence`。真实 RunBudget/provider 行为仍需单独受控验证；本轮不访问模型 API。

之后另完成 OP-1 slow SQL 实时切片：rules、single、Multi、auto 均命中该例 oracle；Multi 与 single 没有增加根因或证据命中。完整计时、precision/recall 和成本见[垂直切片学习记录](OP1-vertical-slice.md)。这仍是单例证据，不代表泛化。

## 2026-11-13 OP-3 离线评测边界复核

冻结 S15 test 已有 30 例，五个机制族各 6 例：pool 根因、配置根因伴随下游症状、下游超时伴随 pool 压力、独立双故障、证据不足/冲突。每族的独立真值记录根因及 gold evidence ID；输入含 metrics/logs/traces，deployments 按机制变化。四种策略共用相同冻结输入，manifest/data/labels SHA-256 已锁定。生成器复用共同记录构造器和干扰项，所以这是因果机制与遥测来源层面的合成异质性，不是独立真实事件或生成来源多样性的证明。

`labels/test.json` 与 `test.jsonl` 分离。离线 runner 先运行 investigator 和策略预测，再将 label 接入评分；labels 不传给 investigator、route policy 或预测适配器。报告 manifest 明确 `truth_access=post_prediction_scoring_only`，每族的机制及来源覆盖计数也进入 `dataset_audit`。预测仍由确定性 mock policy 生成，不是 Agent/模型输出。

runner 逐例保留 investigate、预测或注入取消/超时/失败的 trajectory；汇总包含取消、超时、失败和 query budget exhausted/最大/总查询数。注入超时使用 `--inject-timeout STRATEGY:INCIDENT_ID`。固定集默认预算 8 时各策略均未耗尽，最大 4 次查询、总计 120 次。mock 固定零模型调用与零费用；本轮禁止模型请求、Docker 和推送。

定向 `python -m unittest tests.test_s15_mock_ablation -v`：8 项通过。该阶段补强证明评测隔离与 runner 报告契约，不构成真实模型质量比较。真实模型对照仍须用户明确授权。

## 2026-11-13 对照 harness 复现

复用 `scripts/evaluate_s15_mock_ablation.py` 作为 OP-3 离线对照 harness：策略标签 `rules`、`single`、`always-multi`、`auto`；30 个冻结案例同输入配对，真值预测后评分，重复运行校验确定性结果 SHA-256。回归命令：`.\.venv\Scripts\python.exe -m unittest tests.test_s15_mock_ablation tests.test_strategy_eval -q`。mock runner 固定 0 模型调用、0 费用；只验证输入/评分隔离和路由控制，不评估模型质量或泛化。本轮未调模型。

## 2026-11-13 OP-3 正式评测预检

新增 `scripts/evaluate_op2_frozen.py`，为 OP-2 三个冻结快照执行真实策略对照。运行前校验注册快照 SHA-256、共用时间窗、固定模型、512 completion cap、DeepSeek 余额/模型只读预检及累计 `$0.60` 账本。报告保留逐案根因命中、证据 precision/recall、费用、p95 与失败。默认拒绝运行；必须显式传 `--execute`。

离线核验：三份快照哈希与注册清单匹配；账本峰值 `$0.47833002`，注册最坏成本 `$0.0230226`，剩余预算 `$0.12166998`。DeepSeek `/user/balance` 返回 `is_available=true`；账户余额不写入仓库。尚无模型推理调用。自动审批拒绝将冻结遥测及派生内容发送给外部模型服务；真实 Agent 结果待明确批准后再跑。OP-3 mock harness 不替代此真实评测。

`tests.test_op3_frozen_eval` 覆盖固定哈希清单和 `--execute` 显式闸门。宿主复跑命令：`.\.venv\Scripts\python.exe scripts\evaluate_op2_frozen.py --execute`。

## 2026-11-14 OP-3 合成快照真实模型部分评测

用户授权只发送 3 份登记 SHA-256 的合成遥测快照及由固定 evaluator 生成的提示；不发送 gold、密钥、私人文献或真实客户数据。首次运行发现通用脱敏器重写了 `record_id`，与原快照 allowlist 不匹配。修复后增加精确快照哈希校验、gold 字段拒绝、来源/记录逐条比对，以及每请求费用预留。

首次 5 次成功请求的响应正文未写入评测报告，但逐条费用账本保留了 token 用量和提示 SHA-256。修复后续跑将成功响应立即写入本地 JSONL checkpoint；下次运行先复用成功响应，把存在记录但正文不可恢复的请求标记为 `PriorPaidResponseUnavailable`，不会再次计费。检查点文件匹配 `reports/*.requests.jsonl` 并被 Git 忽略，不能提交到远端。

本次共 3 个合成案例，评测状态为 **partial**，不是完整策略对照：规则策略 3/3 可评分，single 与 auto 各有 2/3 完成，multi 0/3 完成；失败包含预算余量不足与早期已付但响应不可恢复。成功根因集合统计不适合比较策略优劣。真实模型推理累计峰值估算为 `$0.02099070`，批准子集 cap `$0.02302260`，余量 `$0.00203190`；项目累计峰值 `$0.49932072 / $0.60`。续跑在额外推理前因余量不足而 fail-closed。服务余额和模型清单预检成功；没有超出授权快照范围。

验证命令 `\.venv\Scripts\python.exe -m unittest tests.test_op3_frozen_eval tests.test_benchmark -v`：`21` 项通过。全套 pytest 本轮启动后无输出，未完成退出；不得把它计为通过。报告为 `reports/op3-op2-subset-evaluation-fixed-2026-11-14.json`。响应检查点和未跟踪 `.tmp/` 不提交。该小样本只证明数据边界、费用闸和部分请求可执行，不证明 Multi-Agent 收益或真实事故泛化。

## 2026-11-14 OP-3 partial report and test stall

Authoritative report is `reports/op3-op2-subset-evaluation-fixed-2026-11-14.json`; do not use the earlier unfixed report. Status is `partial`, with 3 synthetic cases only: rules completed 3/3, single 2/3, always-multi 0/3, auto 2/3. This is not a strategy win or generalization result. Current run added `$0`; prior approved subset spend is `$0.02099070`, leaving `$0.00203190` under its `$0.02302260` cap. Failures are `PriorPaidResponseUnavailable` for missing historical response bodies and `BudgetLimitExceeded` for requests whose peak reservation exceeds remaining subset allocation. `model_calls=0` in this fixed report; 22 payload audit entries include rejected/replayed attempts, not successful provider calls. P95 values (rules 0.02 ms, single 22.71 ms, multi null, auto 8.37 ms) measure local replay/orchestration only; they are not provider inference latency. No quality comparison is valid across these partial results.

Full test collection found 219 tests. `pytest -vv -s` stalled first at `tests/test_a2a_sdk_interop.py::OfficialSdkInteropTests::test_official_sdk_client_discovers_and_uses_local_agent`; faulthandler located the stall in Windows Proactor self-pipe initialization at `socket.accept` / `_fallback_socketpair`. Restricted run did not complete. Authorized targeted rerun passed 1 test in 1.70 s, classifying the stall as execution-environment socket permission, not a code regression. Full-suite status remains incomplete, not passed.

User host `bad_release` JSONL confirms nine services started, healthy baseline passed, orders/v2 deployment observed, checkout HTTP 502, logs returned, then cleanup removed 10 containers and one network; `compose ps --all` was empty. Source is user-provided host summary. It lacks exact window, order ID, record contents/counts and detailed failure cause, so this does not establish an Agent root-cause hit. Evidence: `reports/op1-bad-release-host-result-2026-11-13.json`.

2026-11-15 的另一轮宿主复测回传显示 checkout HTTP 502、部署记录和日志均出现 orders v2，stop 后容器状态为空。该轮未提供时间窗、订单 ID、完整记录或 trace/指标，不据此声称根因或 Agent 命中。此前 2026-11-11 的 HTTP 504 与 `inventory-v2` DNS 错误是另一轮失败，保持独立记录。详见[本轮复测记录](op1-bad-release-host-retest-2026-11-15.md)。

## 2026-11-14 OP-3 冻结响应复用与离线重评分

仅检查三份登记快照及其受控请求 checkpoint；三份本地快照 SHA 均匹配 manifest。用户授权引用按文件名对应，但第三个授权哈希文本 `de76add2b1dc15e4da2207632d44c39c39ba813` 与本地 SHA-256 `de76add2b1dc15e4da2207632d44e5cfa4c849abe9a82604a34cfc49423ba813` 不同，因此标记 `authorization_hash_match=false`，不得称三份哈希均获逐字授权。checkpoint 含 6 份历史成功 provider 响应正文（normal_slow_sql 4、missing_pool_evidence 1、contradictory_payment 1），仅用于离线重评分；没有新模型调用。使用 fixed 报告已保存的策略预测、冻结 truth 和快照派生 gold 证据运行 `score_case`，审计结果见 `reports/op3-op2-response-audit-2026-11-14.json`。本轮模型调用 0、新增费用 `$0`；OP-3 仍为 partial，只有 complete 项计为有效评分，失败策略不纳入命中比较。未访问 `.tmp/`。

## 2026-11-14 两份授权快照真实评测审批阻塞

本轮仅核对授权 SHA 匹配的 `normal_slow_sql` 与 `missing_pool_evidence`。最新费用账本峰值 `$0.49932072 / $0.60`，剩余 `$0.10067928`；按两案注册峰值 `$0.01451580` 完整预留后余 `$0.08616348`。DeepSeek 余额和模型清单 GET 均成功，`is_available=true` 且 CNY 余额为正；清单列出 `deepseek-flash`，未精确列出配置 ID `deepseek-v4-flash`。真实评测启动命令被自动审批拒绝，因为审批器认为可信用户消息未明确授权这两份具体快照/提示发往 DeepSeek 并产生费用。命令进程未启动，账本行数未变（536），新模型调用 0、费用 `$0`，也未生成新响应检查点或评测报告。阻塞审计见 `reports/op3-op2-authorized-two-preflight-blocked-2026-11-14.json`。两案真实评测和 oracle 评分未完成；既有 checkpoint 仍只作为历史响应。

## 2026-11-14 授权重试预检

逐字节重算三份快照 SHA-256，均匹配冻结清单：slow SQL `d450db5fc6851dabf7d732cd07ea7e229a872c76e29cfc39a3add2466749c9d8`；missing pool `d244e00980dfb160831df77ae187208c186a4ba0489831d1b4bda81ef68bbbe7`；contradictory payment `de76add2b1dc15e4da2207632d44e5cfa4c849abe9a82604a34cfc49423ba813`。官方余额接口报告可用，模型目录可达且 Flash 可用；账户余额不写入仓库。项目账本峰值 `$0.49932072 / $0.60`，项目余量 `$0.10067928`；但注册子集累计已用 `$0.02099070 / $0.02302260`，只余 `$0.00203190`，低于完整三例最坏预留 `$0.02302260`。本次未发送推理请求，新增调用 0、费用 0。冻结预登记文件不改；正式比较仍以 fixed 报告的 partial 结果为准，不推断策略提升。

## 2026-11-14 冻结输入与失败报告离线预检

新增离线审计核对三份登记快照的 SHA、查询窗/条数、OP-2 共享快照 manifest、既有 fixed partial 评测报告及此前被自动审核拦截的预检失败报告。失败记录仍为 `blocked_before_request_egress`：进程未启动、模型调用 0、费用 0、未生成新评测报告或请求检查点。审计以共享 `op_run_manifest` 绑定冻结数据清单和审计结果；原始 OP-3 报告及其 Agent 预测/评分不改写。没有读取 `.env`、费用账本或请求检查点，也未重试出站请求。审计见 [OP-2/OP-3 冻结输入审计](../../reports/op2-op3-offline-preflight-audit-2026-11-15.json)。定向回归 72 项通过。


## 2026-11-14 三案冻结清单预检

Runner 现要求并读取冻结清单内全部哈希校验案例；成本仍按各案 worst-case 求和。报告仅含哈希/计数/样本键，未读账本、未调用模型。三案预检见 reports/op3-three-case-preflight-2026-11-14.json。第三案外发仍待用户确认完整哈希。



## 2026-11-14 预算停止状态复核

固定报告原样保留。补充审计将 BudgetLimitExceeded 标为 blocked，将所有 PriorPaidResponseUnavailable 样本标为 not_run；不计作 Agent 质量失败。三样本、失败类型、账本汇总及三份冻结 SHA 可复现；子集余量仍为 `$0.0020319`，低于三案预留 `$0.0230226`。见 reports/op3-budget-stop-status-audit-2026-11-14.json。


## 2026-11-14 三案评测预检阻断

三案 SHA 与冻结清单匹配；账本总峰值 `$0.49932072`，总 cap 余 `$0.10067928`，三案预留 `$0.0230226` 在总 cap 内。修复预算 float/Decimal 比较后，供应商只读预检遭 Windows 网络权限错误（URLError）；推理未启动、调用 0、费用 0。未重试网络或改走其他路径。阻断记录见 reports/op3-three-case-preflight-blocked-2026-11-14.json。


## 2026-11-14 三案评测授权范围

Runner 的报告 uthorization_scope 改为 	hree_case_frozen_subset，run summary 与最终报告共用同一常量并由合约测试锁定。当前三案 hashes 匹配；账本峰值 $0.49932072，总 cap 余 $0.10067928，三案预留 $0.0230226 在上限内。待用户获准网络环境执行，当前不调用 API。


## 2026-11-14 三案失败诊断

Run 15dbce7b-36d5-4c78-bfc3-13104c2c0143 保持 partial：rules 3/3、single 2/3、multi 0/3、auto 2/3；失败均保留。整数 token 字符串可解析；损坏 usage 按请求峰值预留记账并标记 `unknown_estimated`，策略原始错误仍保留。第三案 BudgetLimitExceeded 是 per-run reserve 不足时的安全停止；不得写成成功。报告 SHA、冻结数据 manifest SHA、9 条唯一请求账目及 `$0.01434911` run peak 一致；策略费率汇总与保守峰值相差 `$0.00000001`，不改原始报告。审计见 `reports/op3-three-case-run-failure-audit-2026-11-14.json` 和 `reports/op3-three-case-run-consistency-audit-2026-11-14.json`。35 项 OP-3 离线定向测试通过；未重跑模型。

为显式获准的新评测增加 `request_scope=run_id`：同一 scope 的恢复请求仍按请求键拒绝重复计费；独立获准的新 run 可重新请求。启动前优先载入所有 `op3-op2-*.requests.jsonl` 完成响应；待确认/失败项 fail closed。scope 只记在费用账本，不进入供应商提示。

获准的 r3 运行使用同三份 SHA 固定合成快照，余额与 Flash 系列预检通过。复用 13 份先前响应，新增 4 次 provider 请求（3 成功、1 最坏预留失败）；本次峰值 `$0.00752314`，累计 `$0.52119297/$0.60`。rules、single、auto 各 3/3 完成；multi 0/3，三案 ValueError 全部保留。复用 checkpoint 的 token 字段已被脱敏为 `[REDACTED]`，因此不能继续解析 usage；该失败不能解释为模型质量。报告为 `reports/op3-op2-three-case-run-2026-11-14-r3.json`，费用与 manifest 核对见 `reports/op3-three-case-run-consistency-audit-r3-2026-11-14.json`。未在 r3 后再次调用模型。

## 2026-11-14 R3 ValueError 离线根因定位

离线合成复现确认：`redact()` 的通用 `token` 键规则曾把 provider `usage.prompt_tokens`、`completion_tokens`、`total_tokens`、`prompt_tokens_details.cached_tokens` 写成 `[REDACTED]`。恢复的专家响应先进入 `tracked_gate()`，usage 计数解析抛出 ValueError；`_multi()` 捕获专家错误并提前返回，因此协作裁决和 `score_case()` 均未执行。合成回归验证旧格式检查点在此边界失败、裁决器未调用。脱敏器保留 usage 对象内非负整数计数及整数数字字符串，仍脱敏 `api_token` 等凭据字段。旧 checkpoint 的已脱敏值不可恢复；R3 报告及 multi 0/3 原样保留，未调用模型。定向回归：`python -m pytest -q -p no:cacheprovider tests/test_strategy_eval.py tests/test_op3_frozen_eval.py`。

## 2026-11-14 Multi 合成路径回归

新增纯本地 fake model 回归：metrics 专家与 logs 专家给出相冲突的假设；解析器剔除各自伪造的 evidence ID；裁决器接收两个来源的有效发现并选择跨源支持根因；最终 `score_case()` 对固定合成 oracle 得到完整根因命中、evidence precision/recall 均为 1。另保留 checkpoint `[REDACTED]` usage、malformed usage、伪造/不足证据与裁决失败的负例断言。定向 `python -m pytest -q -p no:cacheprovider tests/test_strategy_eval.py tests/test_op3_frozen_eval.py`：40 项通过。完整 `.venv` pytest：256 项、69 子测试通过；需将 pytest 临时目录设在仓库内，并允许本机 HTTP socket 测试。以上均为离线合成或本地集成测试，不是新的真实模型结果；R3 仍为 partial，真实 Multi 仍 0/3，原报告不改写，也未发起模型请求。

## 2026-11-15 OP-3 离线闭环复核

复跑 frozen evaluator 定向测试：40 项通过。纯本地 fake path 覆盖 rules/single/multi/auto 同一输入与评分；Multi 验证专家解析、冲突合并、裁决、gold 证据评分，以及 malformed usage、无效证据和裁决失败负例。Checkpoint 脱敏问题由合成 `[REDACTED]` usage fixture 复现；修复保留 usage 下数值计数，旧历史 checkpoint 不改。报告/manifest：`reports/op3-offline-validation-2026-11-15.json` 与同名 `.run-manifest.json`。R3 真实报告仍 partial、Multi 0/3，不作真实模型质量判断。模型调用 0、费用 0、Docker 未启动。三快照授权哈希存在一项不匹配，注册子集余额也不足完整三案峰值；不做真实回归。未读写 `.tmp/` 或历史 checkpoint。

## 2026-11-15 Multi R3 真实回归门禁

未发送推理请求。最新账本末条累计峰值 `$0.52119297/$0.60`，项目余量 `$0.07880703`；R3 记录的 DeepSeek 余额预检为可用，但本轮未重新请求余额。三份冻结 SHA 与注册值一致；第三案注册 SHA `de76add2b1dc15e4da2207632d44e5cfa4c849abe9a82604a34cfc49423ba813` 与此前记录的用户确认 SHA `de76add2b1dc15e4da2207632d44c39c39ba813` 不一致。当前 runner 固定执行 rules/single/multi/auto，且完整三案峰值预留 `$0.02302260`，无法满足本轮“最多 `$0.02` 新增最坏预留”和 Multi-only 条件。因此真实 Multi 状态为 blocked，0 次请求、`$0` 新增费用；R3 原报告不变。离线回归仍确认 Multi 合成流程完整，但不作为真实回归证据。

随后用户明确更正：第三案授权 SHA 为 `de76add2b1dc15e4da2207632d44e5cfa4c849abe9a82604a34cfc49423ba813`；此前少字符文本已作废。新核验中三案授权 SHA 全部与注册 SHA 一致。runner 已增加 Multi-only、每次请求前强制 `$0.02` 累计 run reserve 上限，并关闭此次路径的截断重试；总账预检为 `$0.52119297 + $0.02 = $0.54119297 < $0.60`。定向离线测试 43 项通过。随后只读 provider 余额/模型预检遭本机网络权限错误 `WinError 10013`；未发起推理，开发回归停止。详见 `reports/op3-multi-r3-runner-preflight-2026-11-15.json`。此前门禁报告保留作历史记录，由此更正条目覆盖其哈希判断。

## 2026-11-15 全离线测试集复核

全套收集到 259 项，但首项本地 A2A SDK 集成测试超过 90 秒无进展，按要求中断；故不标记全套通过。单项 `faulthandler_timeout=10` 栈定位在 Windows asyncio Proactor `socket.py:accept` / `_fallback_socketpair` 初始化阶段。未连外部服务、未调用模型或 Docker。随后仅运行 OP-3 与 strategy 单元测试：43 项通过，0.29 秒。专用仓库临时目录已清理；`.tmp/` 和 replay 目录未触碰。详见 `reports/op3-full-offline-suite-2026-11-15.json`。

追加 A2A 定点诊断：默认 Proactor 与 `WindowsSelectorEventLoopPolicy` 对照都在 `socket._fallback_socketpair → accept` 卡住，10 秒故障栈一致。Selector 未能进入测试主体，故未验证 A2A 往返语义；问题不是 Proactor 独有，不能据此加 Selector fixture。未跳过或把超时当通过。测试环境当前不支持该回环 socketpair 初始化。诊断使用的专用临时目录已删除，记录补入同一报告。

Linux 容器门禁复核：本机有项目服务镜像 `opspilot-lab-orders`，但仓库唯一已跟踪 Dockerfile `lab/service/Dockerfile` 只安装 `lab/service/requirements.txt`；开发测试依赖 `pytest` 与可选 `a2a-sdk==0.3.8` 分别在 `requirements-dev.txt`、`requirements-a2a-interop.txt`，没有镜像构建依赖。故没有可确认包含项目测试依赖的 Linux 镜像；未启动容器、未拉镜像、未安装或联网。Linux A2A 对照未运行，尚不能标记 Windows 跨平台环境阻塞。详见本报告新增容器门禁记录。

本机 `.venv` 只读依赖核验：`a2a-sdk 0.3.8` 共 168 个发行文件，无 `.pyd/.dll/.so`，属于纯 Python；其已安装的默认依赖包含 `httpx 0.28.1`、`protobuf 7.36.2`、`pydantic 2.14.1`、`google-api-core`、`httpx-sse` 等。`protobuf` 含 Windows 专用 `google/_upb/_message.pyd`。pip wheel cache 与 HTTP cache 均为 0 字节、0 文件，没有可复用 Linux wheelhouse。故不能把 Windows venv 直接搬入 Linux；当前项目服务镜像也未装 `pytest` 或 `a2a-sdk`。未尝试安装或联网。用户可在有权限的宿主机运行此前提供的单测命令并保留故障栈。

## 2026-11-15 OP-3 新授权评测门禁

`test_redacted_checkpoint_usage_fails_before_multi_adjudication` 离线测试 1 项通过；三份冻结快照 SHA 全匹配。账本峰值 `$0.52119297`，加获准最坏预留 `$0.02302260` 为 `$0.54421557/$0.60`。DeepSeek 余额 GET 遭本机网络权限错误 `WinError 10013`，余额未知，未到模型列表检查；立即停止，推理 0 次、费用 `$0`。真实评测不运行。A2A Proactor 与 Selector 对照均停在 Windows `socket._fallback_socketpair → accept`，未进入协议断言；未改弱协议检查，也未宣称跨平台阻塞已证实。记录见 `reports/op3-op2-r4-preflight-blocked-2026-11-15.json`。

为补 Linux 实测，新增 `.github/workflows/a2a-sdk-interop.yml`：Ubuntu/Python 3.12 安装项目固定的 pytest 与 A2A SDK 版本，先强制导入 SDK 防止用例被 skip，再运行官方 SDK 的本地合成互通用例及五项本地 A2A 协议单测。设置 loopback 直连，未改协议断言；不调用模型或业务服务。Linux 结果待 CI，当前不得称通过。

Actions run `43673391511` 对提交 `2af48e9` 的结论为 `failure`，jobs API 返回 `total_count: 0`。没有 job 日志，失败原因未确认；不改 workflow、不猜根因。等待用户提供 Actions 页面错误和余额预检。详见[运行记录](op3-actions-run-43673391511.md)及[Actions 页面](https://github.com/Dahyunnist/OpsPilot/actions/runs/43673391511)。

## 2026-11-15 历史人民币账单旁证

用户提供的账单复核摘要显示：OpsPilot 别名有 1,305 次请求，按 token 单价推算 ¥3.79653708；全账户导出 4,402 次、¥10.91277486。别名 `0815` 的 1,471 次请求未归属，不分配给本项目。以上是 2026-10-17 至 2026-11-15 的历史人民币用量，与美元费用账本和 `$0.60` cap 分开，不做汇率换算，也不代表当前余额。账单摘要已记入 `reports/op3-multiagent-run-audit-2026-11-15.json`；原始 CSV 未复制进仓库。

授权记录更正：对话中用户在看到完整 `contradictory_payment` SHA `de76add2b1dc15e4da2207632d44e5cfa4c849abe9a82604a34cfc49423ba813` 后明确回复“确认该文件”。此确认授权该冻结文件；先前短 SHA 已被更正，不作为当前授权值。数据范围未扩展。余额仍未知，因此不推理。

## 2026-11-15 OP-3 审计事件幂等加固

审计 JSONL 写入增加进程内线程锁和跨进程文件锁；调查事件使用稳定 `event_id`，重复报告不会重复追加。相同审批事件和决策返回 `duplicate_ignored`；同 ID 携带不同决策或审计负载时 fail closed，返回冲突且不执行、不外写。新增重复调查、负载冲突、审批冲突和并发重放回归。`tests.test_s3`、`tests.test_action_safety`、`tests.test_action_cli` 共 37 项通过。MCP 标准 SDK 互通测试在 Windows 本机挂起，未跳过或记为通过；A2A localhost 测试受 `WinError 10013` 阻断。Linux 环境复核命令：`python -m unittest tests.test_s3 tests.test_action_safety tests.test_action_cli tests.test_agents tests.test_mcp -v`。本轮未调用模型/API、未读取凭据、未执行外部写入。`.tmp/` 和 `op1-replay-aa155d06fa154b52b634e56e38d22822/` 保留未动。


## 2026-11-30 OP 运行成本未测状态

OP run manifest 支持成本未测/受阻状态：`cost_usd_estimate` 仅在 `cost_status=unmeasured|blocked` 且带小写下划线原因码 `cost_blocker` 时可为 null。数值成本须有限且非负；0 不可伪装为未测；无模型运行仍须明确记录 0。纯合成回归覆盖 builder、缺字段、非法状态、负数及非有限值。未读取账单/gold/CSV，未调用模型。公共 v2 投影也保留 null、状态与原因码，并将成本和 budget spend 标为 blocked；合成互操作测试确认无 0 默认值。


## 2026-11-30 公共 manifest 成本投影回归

合成 OP manifest 的 `cost_usd_estimate=null` 投影至公共 v2 时，normalizer 原先拒绝记录且不带 blocker。现在投影保留 null、`cost_status`、`cost_blocker` 与 null budget spend，并同步标记两个成本字段 blocked、conformance blocked。测试覆盖 unmeasured/blocked、缺原因、零值冒充、非有限值和 no-model null 拒绝。未打开现存报告、账单或 gold；未调用模型。


## 2026-11-30 公共成本投影与 Windows socket 限制复核

公共 v2 跨格式回归 15 项、14 个子场景通过；OP manifest 成本回归 8 项、10 个子场景通过；共享 run manifest 纯静态回归 10 项通过、1 项因读取 gold 的宿主快照验证而未运行；OP builder/no-model 定向回归 2 项、11 个子场景通过。投影保留 null/status/blocker，成本与 budget spend 均标 blocked；source failure 保持 public `status=blocked`，原始失败态留在 `source_status`。不同步写零成本。

A2A 定向测试仍失败：临时 HTTP 服务绑定 `127.0.0.1` 成功，客户端连接收到 `PermissionError / WinError 10013`；独立本机 socket 探针复现同一连接拒绝。MCP `test_live_mcp_exposes_only_read_tools` 20 秒无结果；10 秒 faulthandler 栈停在 Windows asyncio Proactor 初始化 `_fallback_socketpair` 的 `accept`，未进入 MCP 工具枚举。测试未跳过、未标为通过；归因为当前 Windows 运行环境的 loopback/socketpair 限制，需在用户普通主机重跑。测试文件保持原样。

## 2026-12-03 三案四策略新计划待审

用户宿主报告的新鲜余额/模型清单预检通过，冻结快照为 3/3，推理调用为 0。该结果只有状态摘要，没有观测时间或机器可读 SHA 证据，不能绑定到新 run。旧授权计划引用的 provider 证据源文件缺失，因此旧计划不能执行，也未被改写。

生成待审计划 [OP-3 三案四策略计划](../../reports/op3-three-case-pending-plan-a977d04e-0ed0-4d49-9e8b-ef65bbd45d07.json)，run ID `a977d04e-0ed0-4d49-9e8b-ef65bbd45d07`，计划文件 SHA-256 `693a6568fc74aeecbae16ca885c63fddc8cb13d5cc976ec533aeeeadc4828a27`。计划绑定三份已授权快照、四策略、最大请求数、保守 reserve、cap 和旧计划来源；不含账户余额或累计消费。它明确 `executable=false`，不得发送推理请求。执行前须补齐可验证的新鲜预检文件，并由用户确认这份新计划 SHA。未改账本，未重放旧请求。

## 2026-12-03 三案授权、记账关联与矩阵状态

授权 replay plan 中三份快照的 SHA-256 均与当前冻结文件匹配（3/3）；只比较摘要，未输出或发送快照内容。历史 r2/r3 报告均为 `partial`。其账本请求记录可按 run ID、case ID、prompt SHA 与 token budget 全量关联；分别关联 9/9 与 4/4 条请求记录。fixed 报告仍为 `partial`，本报告自身没有新推理调用。

新报告将逐条写入 `evaluation_run_id`；只有计入本次账本的请求才带 `ledger_run_id`、`request_scope` 和 `charged_in_this_run`。预算拦截、重复请求拒绝和 checkpoint 复用明确标为本次未计费，避免把评测状态误当账单记录。回归覆盖计费完成、请求失败、预算拒绝和 checkpoint 复用。

本次运行只尝试免费余额/模型目录预检。Windows socket 权限拒绝连接，未取得供应商余额或模型目录响应；未发推理请求。当前 cap 门禁可覆盖三案预留，但实时余额未验证，因此不重放任何请求。历史 partial 结果及失败状态保留。

26 案四策略完整矩阵仍未完成：当前批准范围仅三份快照，另外 23 案没有可用于本矩阵的授权冻结输入；宿主 Compose 记录不能替代四策略 Agent 结果。规则合同夹具不计作 Agent 成绩。成本金额和账户余额不写入本次公开记录。

## 2026-12-03 三案四策略完成运行

用户确认计划 SHA-256 `c52c0fc05d2c9d38bbf19e9c8e0a2d684ae02a14b84f1fca5d2bc544da82278a` 后，新鲜余额/模型目录预检通过。评测使用同三份哈希固定的合成遥测快照，比较 rules、single、multi-agent、auto；最多 18 次请求，实际尝试 18 次，费用上界 `$0.00685108`。项目累计 cap `$3.00`，运行后账本累计峰值 `$0.65920461`，余 `$2.34079539`。

| 策略 | 完成案 | 精确根因集命中 | Top-3 根因召回 | 模型调用 | 本次费用上界 USD |
|---|---:|---:|---:|---:|---:|
| rules | 3/3 | 1/3 | 0.333 | 0 | 0 |
| single | 3/3 | 1/3 | 0.333 | 3 | 0.00123482 |
| multi-agent | 3/3 | 0/3 | 0 | 15 | 0.00561626 |
| auto | 3/3 | 1/3 | 0.333 | 0 新请求 | 0 新费用 |

Auto 从规则结果或同次运行 Single 检查点取结果，因此不是独立付费臂；18 次请求实际由 Single 与 Multi 产生。四臂均完成全部三案，Multi 无精确根因集命中。样本只描述三份冻结合成快照，不支持生产泛化；token 费率估值不是供应商账单。机器报告：`reports/op3-three-case-model-aa508aad-f009-4cc4-baed-6b3043050bca.json`。

计划 SHA 已由用户确认后，宿主 PowerShell 运行 `scripts/run_op3_three_case_preflight.ps1`。该脚本只执行余额、模型目录、冻结哈希和 cap 预检；模型调用为 0。机器证据写入系统临时目录，包含计划 SHA、观测时间、run ID、快照 SHA 和脱敏门禁状态。

## 2026-12-03 三案四策略执行尝试被提示哈希门阻断

新鲜预检证据、三案快照 SHA、执行计划 SHA、时效和 cap 均通过。执行器随后对照已批准的 payload review；15 个静态提示里，当前生成版本与已审阅版本 0 项精确哈希匹配。静态提示验证拒绝了 Single、Multi 和 Auto 的模型升级路径，拒绝发生在 provider 调用前。运行报告状态为 `partial`：规则路完成 3/3，exact root set 1/3；Single 0/3、Multi 0/3，Auto 仅 1/3 规则路径完成。`provider_request_attempts=0`、`model_calls=0`、本次新增费用为 0。摘要见 `reports/op3-three-case-attempt-20261203.json`；详细输出保存在本地忽略目录，不发布 gold 或私有账本信息。

调查确认当前 system prompt 哈希与已审阅 Single prompt 一致，但三个案例的 user payload 哈希都不一致；新的离线 prompt review 对 15 项静态请求也均未匹配旧 review。不能证明出站内容仍与原批准提示相同，因此不重试、不替换批准内容、不创建新的付费计划。修复提示契约后须重新冻结精确 payload、做新鲜余额/预算预检，并再获该新计划 SHA 确认。运行器仅向本地账本追加一条零请求 run-summary，原有账本行未改写；该账本变更不进入提交。
### 2026-12-03：扩大单次测试预算

用户允许提高 OP-3 预算，累计上限定为 `$1.00`（约 `¥7`）。新计划单次最坏预留 `$0.40`，运行前累计最坏情形 `$0.94424819`，低于上限。新鲜零推理预检通过，用户确认计划 SHA 后启动。17 次 runner 尝试中 15 次模型客户端调用均 `transport_error`，另 2 次因 `DuplicateBudgetRequest` 拦截；无可用模型回答。运行峰值估值 `$0.0785934`，累计峰值 `$0.62284159/$1.00`。不再重试相同传输失败。脱敏结果见 `reports/op3-three-case-execution-2026-12-03-retry.json`；原始报告留在本地私有目录，不入库。
### 2026-12-03：用户要求重跑三案四策略

单请求合成连通性测试成功：48 输入 token、5 输出 token，估值 `$0.0000204`。全量预检通过后运行 17 次模型请求尝试。Single 完成 3/3；Multi 完成 2/3，`contradictory_payment` 因 `truncated_json` 失败。rules 完成 3/3；Auto 完成 3/3，但 1 案走 rules、2 案复用 Single 响应，无新增模型请求。四策略 exact root set 均 1/3。运行估值 `$0.02930554`，累计账本峰值 `$0.65235353/$1.00`。结果只描述三份冻结合成快照。脱敏摘要：`reports/op3-three-case-execution-rerun-4f584352-0deb-4c79-9c7a-706f1fa57fc5.json`。
