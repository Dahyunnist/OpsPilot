# OP-2 规则 gate 敏感性诊断

固定 run ID：`aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa`。生成器：`opspilot-synthetic-snapshot-v2`。源配置 bundle SHA-256：`fe569d21158b1ce47e082a072d532f3f1ff26bdaf297d52a07585334d1b0ab1d`；26 案 snapshot bundle SHA-256：`5fcf843e2a57fad11f5babb0126abc04db73cfd6fc45b6e32cb96a5408cddec6`。逐案 SHA、四变体预测和得分保存在本机 `E:\job\.tmp\op2-rule-gate-ablation-20261203.json`，未纳入提交。

## 结果

每项只关闭一个条件。原 score 下限、payment causal gate 和其余条件保持不变。TP/FP/FN 按根因标签计数；弃答数按 26 案计。

| 设置 | TP | FP | FN | 弃答 | 可判定 exact set |
|---|---:|---:|---:|---:|---:|
| 基线 | 4 | 0 | 17 | 22 | 4/20 |
| 去来源独立性门槛 | 4 | 2 | 17 | 22 | 2/20 |
| 去最小支持信号门槛 | 4 | 0 | 17 | 22 | 4/20 |
| 去反证否决门槛 | 4 | 0 | 17 | 22 | 4/20 |

基线仍有 16/20 个可判定案弃答，错误根因数为 0；6 个证据不足案全部弃答。去来源门槛增加 2 个错误根因，未提升 TP。另两项本轮无指标变化。结果仅说明这批 scenario-generated synthetic 快照上的 gate 敏感性；不调阈值、不选择赢家、不代表 Compose、生产或 Agent 泛化成绩。模型调用为 0。

复现：`python scripts/op2_rule_gate_ablation.py run --run-id aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa --output E:\job\.tmp\op2-rule-gate-ablation-20261203.json`。脚本先在 OS 临时目录生成快照并冻结 26 案预测，之后才读 catalog gold 做评分；输出只允许写入 `E:\job\.tmp`。
