# OP-2 冻结目录合成快照复现

## 边界

快照生成器 `opspilot-synthetic-snapshot-v2` 只投影 `case_id`、`injection`、`window_seconds`。它不读取根因、预期证据或证据不足原因字段。快照标记 `host_compose_run=false`、`gold=null`、`truth_sha256=null`；这些是目录配置生成的 scenario-generated synthetic contract，不是 Compose 宿主遥测、生产数据或模型成绩。

## 可复现核验

固定 run ID `11111111-1111-4111-8111-111111111111`，独立生成两次：

```powershell
python scripts/run_op2_synthetic_contract.py generate --output-dir .tmp/op2-gen-a --run-id 11111111-1111-4111-8111-111111111111
python scripts/run_op2_synthetic_contract.py generate --output-dir .tmp/op2-gen-b --run-id 11111111-1111-4111-8111-111111111111
```

2026-12-02 两次均生成 26 案。生成器版本为 `opspilot-synthetic-snapshot-v2`；配置 bundle SHA-256 为 `fe569d21158b1ce47e082a072d532f3f1ff26bdaf297d52a07585334d1b0ab1d`；快照 bundle SHA-256 两次均为 `46f4d81d75b2d0371ed6ef8d0b41832ead40381f58c8d45b5c3d14589b272406`。模型调用为 0。该哈希只绑定固定 run ID 下生成的合成快照。

可复验：`python -m pytest tests/test_op2_synthetic_catalog_repro.py -q -p no:cacheprovider`。此核验只证明目录到快照的确定性、来源绑定和 gold 分离；不能替代宿主复现或 agent accuracy。rules 合同评测现有报告的 26 案与失败边界仍见 `reports/op2-synthetic-contract-rules-20261202.json`。

该合成合同快照不会自动满足付费矩阵要求的 case-bound 冻结遥测快照。回归还会重建 26×4 计划并断言 eligible 仍是 0/26、所有模型矩阵案例仍不 eligible；不能用规则合同生成物解锁模型调用。
