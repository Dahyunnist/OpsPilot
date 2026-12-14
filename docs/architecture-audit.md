# OpsPilot 架构审计
2026-12-14。主树 interview-demo-20261211 cf064cd 干净，落后本地 origin/master 八次提交。从 8034b92 建 refactor/investigation-v2。开发树 80cb1fd 的 opspilot、scripts、tests 与主线相同，用户修改隔离。未联网刷新。
Windows NN Python，python -m pytest -q -p no:cacheprovider tests/test_autonomous_profile.py，6 通过，0 失败，0 跳过。requirements.txt 固定 mcp 2.2.0，未锁完整传递依赖。

- opspilot CLI、lab 实验台、profiles JSON、scripts 评测、tests、reports 历史证据各自保留。python -m opspilot.autonomous 接 profile/service/start/end 和可选 --snapshot，经 sources.collect 到 attribution.reconcile，supported 或 abstain。默认无模型。
- POST /alerts/webhook 由 alert_webhook 收敛到 JSONL；独立消费者经 live_investigation 调 LabTelemetry。旧 investigator 与 MCP 只读工具保留原实验台语义。显式 multi 需出站许可。A2A 兼容层不作为新进程内调度依赖。
- 正确性高风险：旧规则和模型取交集会漏新故障。成本高风险：旧循环结束无条件查全源，逐专家计次。安全风险：外部观测不可信，限制字段与引用。迁移风险：旧规则仍含实验台命名。体验风险：来源失败与空结果混淆。维护风险：architecture.md 与 routing.py 不符。
- 保留旧实验入口及历史哈希，未证明脚本、配置、依赖无引用，不删除。增加版本化调查入口、共享限额、配对校准、可选本地任务库。原入口不自动迁移，避免更改历史计分。
