# OP-4：人工批准与修复安全边界

## 设计

`opspilot/action_safety.py` 只实现签名、限时、单次使用的本地 dry-run 批准。允许动作是 `restart_service` 和 `rollback_release`；目标仅限四个实验服务。执行环境必须精确为 `test`。`operator` 只能批准重启，`release_manager` 才能批准回滚；`agent`、production、未知服务、签名篡改、过期、重放和审计账本损坏都会拒绝。

运行 approve 会要求输入 `APPROVE <case-id>`。票据签名绑定事故、角色、目标、动作、环境、过期时间、调查 run ID、证据引用摘要和建议摘要。默认 120 秒，允许 30–300 秒。密钥与票据保存在 Git 忽略的 `var/`。签发与 dry-run 必须提供同一调查报告；run、证据或建议变化都会拒绝旧票据。

模拟执行命令必须带 `--dry-run`：

```powershell
python -m opspilot.action_cli approve --case-id lab-release-01 --action rollback_release --target orders --environment test --actor-id local-release-manager --identity-mode local-test --investigation-report reports/investigation.json
python -m opspilot.action_cli dry-run --approval-file var/action-approvals/<approval-id>.json --investigation-report reports/investigation.json --environment test --dry-run --actor-id local-release-manager --identity-mode local-test
```

Dry-run 只在本地模拟并写本地审计；不会对业务系统执行写入。报告固定 `external_system_calls=0`、`external_writes=0`。回滚结果与健康检查都标为模拟；不访问 Docker、MCP、生产 API 或业务系统。

签发与执行都要求 32-byte HMAC key；执行入口独立拒绝短密钥，避免调用方绕过签发器后使用弱密钥验票。

## 攻击测试

回归覆盖过期批准、票据重放、production 环境错配、签名篡改、agent 角色越权、错误角色与 production 票据签发。测试验证拒绝原因留在本地审计，且没有外部调用。live MCP 工具清单只含查询与调查工具；没有签发或执行动作工具。

签名批准链测试建议与批准的动作/目标一致，再核对批准 ID 与 `dry_run_completed` 审计记录。这里没有单独的人工复核状态或业务执行步骤。损坏的审计 JSONL（语法错误、非对象事件或缺少 `event_type`）会 fail closed：执行器拒绝 dry-run，不覆盖或追加损坏账本。上述保护由离线回归验证。

## 离线状态流复核

状态链为：调查报告提供 run ID、证据引用和建议；按 `ACTION_SCOPES` 检查角色；操作者输入精确确认语后签发绑定 case/action/target/role/environment/expiry、run ID、证据摘要、建议摘要的票据；执行器校验签名、时限、环境、权限、nonce 和当前报告摘要；通过后只写 `dry_run_completed` 的本地模拟记录。rollback 输出 `simulated_execution` 与 `rollback_verification.status=simulated_pass`，并固定 `real_environment_verified=false`、外部调用/写入为 0。

## 2026-12-03 合成 rollback 演示

使用 `scripts/run_op4_synthetic_demo.ps1` 运行本地演示。每次运行创建唯一 `.tmp/op4-demo-<uuid>/state/`，调查报告、签名 key、approval ticket 和 audit ledger 全留在该目录。演示在同一进程调用现有 CLI，并临时注入这些路径；不探测、不读写共享 `var/`。默认 case ID 固定为 `op4-demo-retest-01`，每次 run ID 与证据 ID 仍随机。操作者必须原样输入完整 `APPROVE op4-demo-retest-01`；只输入 `APPROVE` 会安全拒绝且不签票。成功后只调用 `dry-run`，并核对 `dry_run_completed`、`simulated_execution`、`simulated_pass`、`real_environment_verified=false`、外部调用/写入为 0。

运行命令：`powershell -ExecutionPolicy Bypass -File scripts/run_op4_synthetic_demo.ps1 -CaseId op4-demo-retest-01`。看到提示后，原样复制输入 `APPROVE op4-demo-retest-01`，不要只输入 `APPROVE`。先运行 `python -m pytest tests/test_op4_synthetic_demo.py tests/test_action_cli.py -q -p no:cacheprovider`。自动测试使用隔离临时票据/账本和已知 synthetic token mock 输入，不等同于操作者实际运行。该演示不连接 Docker、网络、IdP 或业务服务，不是真实身份、审批或回滚证据；代码测试不会代替用户输入确认。

新增负例覆盖票据恰好到期、重放、生产环境声明/执行、production/agent 声明篡改、四种越权 role/action 组合。所有执行拒绝都写 `dry_run_rejected`，外部调用为 0；过期边界按 `expires_at <= now` 拒绝。AST 回归继续确认执行器不依赖网络、子进程、Docker 或业务客户端。

`simulated_pass` 只表示模拟检查通过；没有独立的人类复核状态，也没有真实回滚或复核证据。本地 resolver 只提供固定合成主体，未接身份提供者。本阶段仅做离线测试与文档审计。

审批决策只读取 `ActorResolver` 返回的 `Principal`，CLI 不接收角色或审批人自报字段。主体不一致、主体缺少动作所需角色、resolver 未配置，均 fail-closed。CLI 必须显式选择 `local-test` 和固定测试主体；生产身份 resolver 尚未实现。此本地 resolver 只是合成身份，不等于接入 IdP，也不证明用户身份。批准绑定的调查报告仍由本地调用者提供，run ID 也是报告内声明值；HMAC 不证明报告来源。有效票据仍只触发本地 dry-run。

定向命令 `python -m unittest tests.test_action_safety tests.test_action_cli tests.test_s3 -v`：本轮身份边界回归 29 项通过。覆盖人工确认拒绝/通过、精确到期边界、重复消费、主体错配、自报角色拒绝、缺 resolver、错环境、越权和模拟回滚。无模型调用、Docker 服务或真实修复调用。

## 2026-11-13 trace/manifest 对照与拒绝负例

通用运行 manifest 的顶层 `run_id`/`trace_id` 是本次运行的关联标识。execution `events` 必须与二者一致；`telemetry_evidence` 的 `run_id` 必须属于该运行，但其 `trace_id` 是实际服务 span 的分布式 trace，可与顶层关联 ID 不同。冻结 OP-1 host manifest 的 report/truth SHA-256 重新核对，48 条 span 均关联同一 `run_id`，且 span trace ID 与运行关联 trace ID 分开。新增 validator 负例拒绝 event trace/run 错配与跨 run span；不误拒绝不同的真实 span trace ID。

OP-4 安全负例仍用固定 synthetic report、Principal 与内存 HMAC key。过期/恰好到期、重放、主体错配、环境篡改、证据/建议/run 变化、越权和损坏账本均拒绝，拒绝审计的外部调用数为 0。未使用 Docker、模型或额外预算。当前宿主的 `bad_release` 验收被 Docker Desktop 命名管道拒绝：`open //./pipe/dockerDesktopLinuxEngine: Access is denied.`；健康基线未启动，未发 checkout 或遥测查询。停止命令也因相同权限失败，Compose 状态无法核实；遵照要求不再重试。

## 限制

这是本机演示安全闸，不是企业授权系统。没有接入身份提供者；本地 JSONL 账本用 sidecar OS 文件锁保护同机多进程的检查与消费，不覆盖网络文件系统或多主机协调。模拟验证不能证明真实系统回滚成功。任何真实业务操作仍须另外设计并做独立安全审查。

## 2026-11-13 OP-4 负例复核

重跑 `\.\venv\Scripts\python.exe -m unittest tests.test_action_safety tests.test_action_cli tests.test_s3 -q`：32 项通过。覆盖过期/恰好到期、单次使用与重放拒绝、错误环境、越权角色、签名与调查绑定、dry-run 及模拟回滚检查。执行与拒绝审计均断言外部调用/写入为 0；真实环境回滚未执行。

## OP-1 到 OP-4 状态矩阵（2026-11-14）

| 阶段 | 实现与验证 | 证据与状态 |
| --- | --- | --- |
| OP-1 | `lab/compose.yaml`、`lab/run-scenario.ps1`、`lab/service/app.py`；`tests/test_lab_checkout_e2e.py`、OP-1 矩阵测试 | bad_release 唯一订单已关联 HTTP 502、`inventory-v2` DNS 错误、同 trace 和 orders/v2 部署；失败 span 补 HTTP 状态。现有矩阵 12/12 通过，cleanup empty。执行基线 HEAD `1e52b5d` + implementation diff SHA-256 `7f0b5633188aefee0632150d76b2c4742c38417961d170714026aba9bc529384`；完整报告/manifest 绑定源码。仅本机合成环境证据。 |
| OP-2 | `opspilot/telemetry.py`、`opspilot/live_investigation.py`；OP-2 source status/robustness tests | 冻结合成快照和确定性反例覆盖缺 trace、采样缺失、时钟偏移、矛盾发布、引用归因；不代表生产覆盖。 |
| OP-3 | `opspilot/strategy_eval.py`、`scripts/evaluate_op2_frozen.py`；`tests/test_strategy_eval.py`、`tests/test_op3_frozen_eval.py` | fixed 离线与 r3 真实报告仍为 partial；r3 multi 0/3 原样保留。usage 脱敏根因已修复；合成 multi 路径覆盖专家解析、冲突合并、裁决、评分及错误证据过滤。定向 40 项通过；全套 256 项、69 子测试通过。合成回归不改真实模型结果，也不证明策略提升。 |
| OP-4 | `opspilot/action_safety.py`、`opspilot/action_cli.py`、`opspilot/identity.py`；`tests/test_action_safety.py`、`tests/test_action_cli.py` | 默认只读；精确人工确认、限时签名、一次消费；过期、重放、错环境、越权及调查变更均拒绝；rollback 只模拟，外部写入 0。真实系统未执行。 |

OP-4 复核确认过期/恰好到期、重复消费、错误环境、越权角色、dry-run/模拟回滚和审批后报告变更均有回归。新增 CLI 负例锁定 dry-run 必须显式传 `--dry-run`；未发现需改动作执行逻辑的缺口。


## 2026-11-14 Dry-run 共享清单

成功的本地 dry-run 审计事件现附带经 validator 校验的共享 `op_run_manifest`，绑定调查报告摘要、结果指纹、代码 revision 与 run/event ID；`truth_sha256` 明确为空且 artifact type 为 `action_dry_run`。本地回归覆盖该清单字段。没有读取或改写用户的 action ledger，也没有执行真实动作；外部调用和写入仍为 0。


## 2026-11-14 安全证据矩阵

定向 OP-4 回归 24 项通过。审批过期/恰好到期、重放、错环境、越权、人工确认、dry-run 必填、回滚模拟与账本损坏均有合成测试。证据映射及未覆盖边界见 [审批安全证据矩阵](../../reports/op4-approval-safety-evidence-matrix-2026-11-14.json)。真实 IdP/人工复核、网络文件系统或多主机协调、真实回滚及生产验证仍未覆盖。

新增并发重放回归：8 个同进程调用争用同一有效票据，只允许 1 次模拟完成，另外 7 次写入 `approval_replayed`。6 个独立进程争用同一本地 JSONL 账本，也只允许 1 次模拟完成；退出后新进程重试仍读到消费记录并拒绝。所有路径外部调用与写入均为 0。此证明仅限同机本地文件系统 OS 锁；不证明网络盘/多主机原子性。真实 IdP、独立人工复核和真实回滚仍未覆盖。

## 2026-11-15 OP-4 最终离线复核

复核过期/恰到期、重放（含 6 进程竞争）、错环境、角色越权、精确人工确认、默认只读、dry-run 必填、回滚模拟与复核边界。首跑 32 项通过，跨进程用例因系统临时目录权限失败；改用仓库内临时目录后重跑，33 项及 9 子测试通过。修正安全证据矩阵中过期的“仅进程内锁”缺口：当前提交已有 sidecar OS 锁，跨进程重放测试通过。真实 IdP、独立人工复核、真实回滚和生产验证仍未覆盖。报告已绑定当前 HEAD 与 SHA-256，manifest 见 `reports/op4-verification-2026-11-15.run-manifest.json`。外部调用/写入 0；Docker/模型均未启动。

## 2026-11-15 审批拒绝审计字段补齐

过期、签名拒绝、已撤销和重复消费路径原有 `external_system_calls=0`，但 dry-run rejection 事件未一致写 `external_writes`。统一补为 0；新增断言锁定过期、重放、错环境/篡改/越权审计都无调用、无写入。原有 8 线程与 6 进程消费竞态测试继续验证单次消费。定向 OP-4 测试随 OP-1/OP-2 合并运行；没有真实审批执行或修复。

## 2026-11-30 根命令与确认中断拒绝审计

缺失/未知根命令现在以非零状态拒绝，并写入固定分类事件；事件不保存原始参数或身份内容。已知子命令参数错误保持原有 argparse 行为。审批/撤销确认输入遇 EOF 时写固定拒绝事件，且不创建或撤销票据。合成 CLI 测试覆盖缺失、未知、审批 EOF 与原有审批流程；本地 `tests.test_action_cli` 11 项通过。未接入真实身份系统或外部审批。


## 2026-11-30 已知命令参数拒绝审计

已知根命令的参数缺失、未知选项或非法值现在统一写入 `cli_arguments_rejected` 固定事件，原因码为 `cli_arguments_invalid`。事件只记录白名单命令名，不记录原始参数；拒绝路径的外部调用和写入均为 0。回归覆盖无效 `approve` 参数与缺少 `dry-run` 确认开关，原有拒绝退出状态保持不变。仅使用隔离临时审计文件；无模型、Docker 或外部身份调用。


## 2026-11-30 身份解析拒绝审计

身份 resolver 缺失、主体标识缺失或主体无法验证时，现在写入 `identity_resolution_rejected` 固定事件。事件只含白名单命令、固定原因码和零外部调用/写入计数；不保存主体标识、角色、issuer 或原始参数。合成回归覆盖 resolver 缺失、主体标识缺失和未验证主体；请求仍在签发/执行前 fail closed。未接入真实 IdP。


## 2026-11-30 审批拒绝路径的无执行回归

审阅确认票据过期、错环境与 nonce 重放均已有 fail-closed 校验；未发现需改业务逻辑的缺口。旧重放测试先调用一次有效 dry-run 来制造消费记录，故会执行模拟分支。新增纯单测改用内存合成的已消费记录，并 mock 审计追加；重复票据只允许产生 `dry_run_rejected`，外部调用/写入均为 0，且不落地任何模拟完成事件。过期与错环境测试也明确断言仅拒绝事件。未执行真实或模拟修复，不访问账单/gold，不调用模型。
