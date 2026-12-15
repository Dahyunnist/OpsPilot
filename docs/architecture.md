# OpsPilot 本地原型架构

```mermaid
flowchart TD
    CLI[CLI: incident ID] --> ORCH[只读调查 orchestrator]
    ORCH --> MET[Metrics 查询]
    MET --> PLAN[指标驱动的后续查询策略]
    PLAN --> LOG[Logs 查询]
    PLAN --> TRACE[Traces 查询]
    PLAN --> DEP[Deployments 查询]
    LOG --> LEDGER[假设账本]
    TRACE --> LINK[trace ID / version 关联]
    DEP --> LINK
    MET --> LEDGER
    LINK --> LEDGER
    LEDGER --> REPORT[结论 / 无法判定 + 引用]
    REPORT --> AUDIT[查询与报告审计]
    REPORT --> CARD[审批卡片]
    CARD --> APPROVE{人工批准?}
    APPROVE -->|拒绝| DENY[拒绝审计，无动作]
    APPROVE -->|批准| SIM[本地模拟器]
    SIM --> AUDIT
    ORCH --> STATE[本地检查点]
    REPORT --> ROUTER[成本感知路由: auto]
    ROUTER -->|默认 / 无净冲突收益| RULES[规则结论或弃答]
    ROUTER -->|多根因各有跨源强证据| SINGLE[单 Agent 复核]
    ROUTER -->|人工显式升级| MET_AGENT[指标专家 Agent]
    ROUTER -->|人工显式升级| LOG_AGENT[日志专家 Agent]
    ROUTER -->|人工显式升级| TRACE_AGENT[追踪专家 Agent]
    ROUTER -->|人工显式升级| DEP_AGENT[部署专家 Agent]
    MET_AGENT -->|独立模型推断 / 类型化交接| EXAM[A2A 交叉质询 Agent]
    LOG_AGENT --> EXAM
    TRACE_AGENT --> EXAM
    DEP_AGENT --> EXAM
    EXAM --> JUDGE[模型裁决 Agent]
    MCP[MCP: 只读数据与工具访问] --> LOG
    MCP --> TRACE
    MCP --> MET
    MCP --> DEP
```

OP-1 的真实服务演练由本机 Docker Compose 运行：gateway → orders → inventory/payment；PostgreSQL 与 Redis 提供依赖。Prometheus 抓指标，服务以 OTLP 将 trace 发给 Collector 和 Jaeger，结构化日志由只读 HTTP 查询。OP-2 live MCP 只调用 loopback 上的 GET 接口，提供时间窗和数量上限；它不含注入或清理操作。

OP-4 路径止于本机：人工 CLI 确认 → 限时 HMAC 票据 → 测试环境 dry-run → 本地审计。模拟器没有真实服务执行器；模拟 rollback 的健康检查不会访问业务系统。

检查点和审计文件只保存在本机 `var/`。MCP 服务只读本地合成数据；批准动作只进入模拟器。

旧版 routing.select_route 在预算耗尽时保留规则。多个跨源强候选进入 multi-agent，单个跨源强候选且规则弃答时进入 single-agent，其余保持规则。告警默认 rules。

MCP 描述 Agent 如何访问工具与数据；A2A 描述独立 Agent 如何发现能力、委派 task、传递 message 和接收 artifact。OpsPilot 交叉质询边界在 `127.0.0.1` 上使用 A2A v0.3 JSON-RPC，不承载工具访问。当前只实现项目所需方法，不宣称完整 A2A 合规。

## 2026-12-15 入口选择
推荐用 review_cli --demo 看 v2 流程。默认 rules，显式 fixed/single/multi/auto 仅使用脚本替身。--snapshot 或 --exports 配合 --profile 只读规则。review 的 Python 接口另支持受限 GuardedReview，付费评测从 scripts.readiness_trial 独立进入。v2 Auto 在单一强候选时保留规则，调用配额或可用读源不足也保持规则，否则优先单调查者。多专家是显式对照。旧 routing.py 的多候选自动升级只适用于旧路径。告警仍默认 rules-only。SQLite 是停写迁移工具。

budget.reads 是去重后的实际来源读取。observations 是当前分支看到的结果，可能包含缓存命中，也可能不含预读。missing 包括未查、空、异常和可能截断，不能视作健康。
