# 通用调查路径

从仓库根运行 `python -m opspilot.autonomous profiles/lab.json orders 2026-01-01T00:00:00Z 2026-01-01T00:01:00Z --snapshot sample.json`。输入是规范化记录数组，字段见 tests/test_autonomous_profile.py。省略快照会查询本机实验服务。示例阈值与字段需按目标系统校准。

Python 接口 investigate 的 reviewers 参数接受独立 complete 客户端。默认空列表，仅运行规则。每位调查者最多四次只读查询和一次终判，互不可见。只保留与规则跨来源一致的假设，未知故障仍可能弃答。调用次数限制不能代替费用门禁，未接入付费入口。

blind.otlp 接收 OTLP JSON Logs 和 Spans。独立环境需导出真实开源服务数据、冻结案例摘要、隔离标注后再运行 predict 和 score。当前仅验证合成接口，不支持以此声明策略增益。

## 分布式部署接口

每进程使用独立 psycopg3 自动提交连接，部署时执行 distributed.DDL。将 Scheduler.enqueue 同时传给 AlertConverger 的 trigger 与 update。Redis 锁协调同链路写入，PostgreSQL 保存窗口、待发任务与终态。调度进程循环调用 publish_one，Kafka 只携带任务 UUID。消费者关闭自动提交，调用 process 成功返回后再提交 offset。调查回调接收同链路 envelope 列表，须只读且幂等。发送失败事务回滚，已发未完成五分钟后重投。崩溃时可能重复计算。当前未替换本地 JSONL 默认路径，未完成三组件联调或故障演练。
