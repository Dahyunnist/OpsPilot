# OpsPilot 架构审计
2026-12-14。主树 interview-demo-20261211 cf064cd 干净，落后本地 origin/master 八次提交。从 8034b92 建 refactor/investigation-v2。开发树 80cb1fd 的 opspilot、scripts、tests 与主线相同，用户修改隔离。未联网刷新。
Windows NN Python，python -m pytest -q -p no:cacheprovider tests/test_autonomous_profile.py，6 通过，0 失败，0 跳过。requirements.txt 固定 mcp 2.2.0，未锁完整传递依赖。

- opspilot CLI、lab 实验台、profiles JSON、scripts 评测、tests、reports 历史证据各自保留。python -m opspilot.autonomous 接 profile/service/start/end 和可选 --snapshot，经 sources.collect 到 attribution.reconcile，supported 或 abstain。默认无模型。
- POST /alerts/webhook 由 alert_webhook 收敛到 JSONL；独立消费者经 live_investigation 调 LabTelemetry。旧 investigator 与 MCP 只读工具保留原实验台语义。显式 multi 需出站许可。A2A 兼容层不作为新进程内调度依赖。
- 正确性高风险：旧规则和模型取交集会漏新故障。成本高风险：旧循环结束无条件查全源，逐专家计次。安全风险：外部观测不可信，限制字段与引用。迁移风险：旧规则仍含实验台命名。体验风险：来源失败与空结果混淆。维护风险：architecture.md 与 routing.py 不符。
- 保留旧实验入口及历史哈希，未证明脚本、配置、依赖无引用，不删除。增加版本化调查入口、共享限额、配对校准、可选本地任务库。原入口不自动迁移，避免更改历史计分。

## 改造后与 ADR
扩展路径为 evidence.exports / Snapshot、Session.read、Session.run、supervise。复用 sources.collect 与 attribution.attribute，按标准化窗口、数据版本、配置和来源缓存。观测只追加，模型只见当前域。证据摘要只取配置字段，记录哈希绑定原始行，值和标识符仍可能敏感。未知服务拒绝扩大范围。empty、error、possibly_truncated 都不能证明正常。未知候选可记录，缺语义验证器不能确认。确认只代表匹配跨源合同，未校准因果概率。

选择进程内有界循环和类型化交接，避免为两个同进程任务引入 HTTP、额外图状态和重试。只在显式声明独立时并行，其余串行。共享调用和读取配额，取消和超时在调用边界检查，无法强杀阻塞 provider。固定工具参数继承事件窗口、服务和一跳拓扑，模型只能选来源。每轮只提出一个候选，冲突时保留分歧并要求复查，不做多数表决。未覆盖依赖图、自动质询补查、开放根因语义证明或真实模型成本控制。旧 autonomous 保留历史协议，v2 是实验路径，真实接入前须解决复合候选和预算。旧 lab 硬编码未整体迁移。未联网核对 A2A 版本。

JSONL 接收和消费仍单机，全量扫描、文件增长和写后崩溃窗口存在。已有 distributed.Scheduler 供外置部署。local_jobs.LocalJobs 仅在停写的可信副本上试迁移。SQLite ≥3.35，ingest(lines, unix_time) 只收已静默事件，重复键变更拒绝。claim 返回租约和事件，finish 传结果完成或传 None 退避，过期重领，按事件 ID 幂等，至少一次。导入前须排除已有完成记录。回滚时停新消费者，用 completed() 对齐旧结果后恢复原 spool。保留全部历史，未启用自动清理或在线双写。

## 后续收口
复合终止候选上限已从一条提升到四条。review_cli 支持离线五策略和标准导出。GuardedReview 增加进程内整笔预留和精确出站许可，未连接真实供应商。SQLite 试迁移增加一次规则消费和导出。旧入口保持原语义，尚未替换默认 JSONL。源码验证见 tests/test_upgrade.py。
