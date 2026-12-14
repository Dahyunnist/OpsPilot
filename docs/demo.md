# 离线演示
仓库根，Python 3.11。脚本仅用标准库。测试环境须预装 requirements-dev.txt。无需 .env。

```powershell
python -m scripts.inquiry_calibration
python -m pytest -q -p no:cacheprovider tests/test_upgrade.py tests/test_autonomous_profile.py tests/test_prom_blind.py tests/test_routing.py
python -m pytest -q -p no:cacheprovider tests/test_upgrade.py -k "dynamic or timeout or restart or disagreement"
```

查看 traces 的 observations 与 confirmed。dynamic 从未知候选补查日志和队列指标，timeout 保留另一专家的已支持候选，restart 模拟租约失效和旧写入拒绝。实验配置 profiles/dispatch-v2.json。脚本不会写报告。

真实模型演示 pending。不得直接替换 Script 后批跑。先批准模型、逐案出站字段和哈希、费率与硬上限。仅限合成服务、拓扑、允许字段、证据 ID 和上轮候选。禁止发送答案、原始日志、凭据。审批后须注入带输入 token 计量、预留和传输超时的 provider，再调用 Session.run(provider, initial=["logs"])。当前仅限制 8 次调用、单次请求输出参数 512、上下文 32000 字节，不是金额门禁。无获批 provider 或价格就停。
