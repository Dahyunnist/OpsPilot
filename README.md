# OpsPilot

一次请求超时，可能是下游响应太慢，也可能是数据库连接池耗尽。OpsPilot 把指标、日志、调用链和发布记录放在同一个时间窗口内，列出每种解释的支持证据和反证。证据不足时，它会保留结论。

[系统架构](docs/architecture.md) · [故障数据格式](docs/incident-contract.md) · [安全边界](docs/threat-model.md)

## 本地运行

建议使用 Python 3.12。内置案例使用合成数据，默认规则模式无需模型密钥或 Docker。 以下命令使用 PowerShell。

```powershell
git clone https://github.com/Dahyunnist/OpsPilot.git
cd OpsPilot
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
```

## 从一条告警开始

```powershell
python -m opspilot investigate pool-01 --no-state --no-audit
```

先看 `Conclusion`，再到 `Hypothesis ledger` 找到相应的记录编号。用这些编号回查 `Queries`，就能看到哪些原始观测支持结论，哪些排除了其他可能。

### 日志系统也超时了怎么办？

```powershell
python -m opspilot investigate downstream-01 --inject timeout:logs --no-state --no-audit
```

这个案例里，日志查询超时，但下游调用耗时接近 3 秒，数据库只用了 40 个连接中的 9 个。对照 `Logs-only` 与最终结论，可以看到指标和调用链提供了哪些额外信息。

再试一个证据不足的案例，查看程序如何表达不确定性。

```powershell
python -m opspilot investigate unknown-01 --format json --no-state --no-audit
```

## 接入本地 Alertmanager

```powershell
python -m opspilot.alert_webhook --host 127.0.0.1 --port 8088 --queue var/alerts/incidents.jsonl
```

接收地址为 `POST /alerts/webhook`。这个进程负责接收和合并告警，队列消费与实验环境配置见[运行指南](DEVELOPMENT.md)。队列文件会持续增长，需要定期归档。

调查输出中的高风险操作仅供模拟审批。运行上述案例不会重启服务或修改生产环境。

---

[开发记录与评测说明](DEVELOPMENT.md)

## 复现复合故障调查

运行 `python -m opspilot.review_cli --demo --strategy auto`，查看同一事件中两个故障的证据。该示例离线运行，不执行处置。

[演示指南](docs/demo.md) · [架构审计](docs/architecture-audit.md) · [评测记录](reports/upgrade-evaluation/)

## 查看自主调查轨迹

运行 `python -m opspilot.review_cli --demo --strategy auto`。演示使用脚本回答，不需要密钥。查看 observations、pending、counterevidence、sources 和 budget。外部快照只读规则模式。旧告警入口默认 JSONL 和规则。

[投递前验收与失败记录](reports/resume-readiness/README.md) · [简历证据](docs/resume-evidence.md)
