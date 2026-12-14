# 离线演示
仓库根，Python 3.11。脚本仅用标准库。测试环境须预装 requirements-dev.txt。无需 .env。

```powershell
python -m scripts.inquiry_calibration
python -m pytest -q -p no:cacheprovider tests/test_upgrade.py tests/test_autonomous_profile.py tests/test_prom_blind.py tests/test_routing.py
python -m pytest -q -p no:cacheprovider tests/test_upgrade.py -k "dynamic or timeout or restart or disagreement"
```

查看 traces 的 observations 与 confirmed。dynamic 从未知候选补查日志和队列指标，timeout 保留另一专家的已支持候选，restart 模拟租约失效和旧写入拒绝。实验配置 profiles/dispatch-v2.json。脚本不会写报告。

真实模型演示 pending。不得直接替换 Script 后批跑。先批准模型、逐案出站字段和哈希、费率与硬上限。仅限合成服务、拓扑、允许字段、证据 ID 和上轮候选。禁止发送答案、原始日志、凭据。审批后须注入带输入 token 计量、预留和传输超时的 provider，再调用 Session.run(provider, initial=["logs"])。当前仅限制 8 次调用、单次请求输出参数 512、上下文 32000 字节，不是金额门禁。无获批 provider 或价格就停。

## 新入口与复验
```powershell
python -m opspilot.review_cli --demo --strategy auto
python -m opspilot.review_cli --demo --strategy multi
python -m pytest -q -p no:cacheprovider tests/test_upgrade.py -k "approved_budget or sqlite_worker or exports_entry"
```
演示策略 rules（默认）、fixed、single、multi、auto。Auto 演示复合案读三源，四次脚本响应，零外部请求。批量校准给自主组和双专家预置日志，调用数不能和 CLI 的空上下文混用。

有独立导出时可在仓库根执行 `python -m opspilot.review_cli --exports bundle.json --profile profiles/dispatch-v2.json`。bundle 需 service、start、end、prometheus（带 service 标签的 matrix）、jaeger（查询返回 data）、logs 和 deployments（规范化行数组）。示例见 test_exports_entry。只接受规则模式，输入文件上限 2 MB。快照入口 --snapshot 改用 incident 和 records，revision 等于 evidence.digest(records)。

受限接口 review_cli.review 只接受脚本或 GuardedReview。真实请求仍关闭。审批后显式传 allow、模型、每条 digest([model,system,user,token_budget]) 许可、请求数、计量器和以十亿分之一美元为单位的单价与上限。构造前按输入上限和输出上限整笔预留，缺 usage 或异常不退还并停用。实际端点、模板计量、费率、禁重试和传输超时须由可信工厂保证。无跨进程财务保证，不要直接使用底层 Session 绕开接口。

## SQLite 试迁移
只用已停写、排除已完成事件的合成副本。以下命令仅示范，第二条会访问本地实验台，须先单独确认其已就绪。
```powershell
python -m opspilot.local_jobs --db pilot.sqlite3 --import-closed closed.jsonl
python -m opspilot.local_jobs --db pilot.sqlite3 --lab-once
python -m opspilot.local_jobs --db pilot.sqlite3 --export completed-new.jsonl
```
未到静默期的事件须稍后重导。失败退避，进程退出后租约失效可再领。导出只新建，回切前按 incident_id 对齐完成记录，保留原始 spool。
