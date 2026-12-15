# 配对校准
原基线 8034b92，test_autonomous_profile.py 6/6。生成代码 e477ce8，测试与评分 scripts/inquiry_calibration.py。Windows Python 3.11.15，标准库，无镜像。两份 JSON 含配置与逐案 SHA、调用限额、逐次读源轨迹、指标和失败。首次 scripted.json 使用 f540a71 的路由，复测 paired.json 使用缓存修复。复现首次可在单独副本用 f540a71 的 supervisor.py 与 e477ce8 的生成器。冻结测试校验复测除耗时外的逐案轨迹。

8 个开发夹具，同一拓扑，含复合、正常、缺证、噪声和未知时钟偏移。标签只进计分，开发者可见。按严格集合计分，两个空集含正常对照和缺证。每组每题最多 8 次脚本调用、4 次读源。固定组只看日志与指标，动态组可补查。复测完整集合正确数依次为规则 7、固定 4、自主 6、双专家 7、Auto 6。脚本调用合计 0、8、24、32、12。自主比固定多命中两案，同时初始观测不同，不能隔离增益。全部漏掉未知故障。一次样本改变 12.5 个百分点。引用有效不代表语义充分。无人工语义抽检、生产观测、网络、付费调用。实际费用零。双专家输出容量更大，不能据此选赢家。

外部验收 blocked。选 OpenTelemetry Demo 候选，本地未发现可审计的部署材料，未联网获取，许可证、版本、资源、镜像与隔离部署待核。未执行独立注入、真实补查或盲测。先在独立副本验证延迟、超时、错误配置、缓存、复合、缺证、正常和未知故障，冻结后再扩大。

第三轮 compound.json 使用同八个 SHA。复现反例 ambt 时先前的 Script 在首个配对处直接返回，Session 也只允许一条终止假设。改为最多四条，每条独立验证，未知引用整批拒绝。正反顺序均通过。规则、固定、自主、双专家、Auto 依次 7、4、7、7、7。全部仍漏时钟偏移。此前 paired.json 用 evaluate(legacy=True) 校验。未更改标签、信号或阈值。

## 外部系统准备记录（更新）
[官方 2.0.2](https://github.com/open-telemetry/opentelemetry-demo/tree/63649d6d6a59de88fb421b88c3c3a6185b6d21ad) 为 Apache-2.0。otel-staging.json 绑定 Git 标签、两份 Compose 和开关文件的原始 SHA。只读取得公共文件后在内存生成八组开关，摘要各异。未下载镜像。以 LF 原始检出为输入，运行 `python -m scripts.otel_scenarios <官方副本> compound <副本外新文件>`。命令只生成文件，无部署动作。配置不得进入模型上下文。

[部署指南](https://opentelemetry.io/docs/demo/docker-deployment/) 的当前参考需求为磁盘 14 GB、内存 6 GB（最小模式约 3 GB），不代表旧版实测。宿主 C/E 约 49/166 GiB 可用，Docker 总内存约 7.57 GiB，Compose v2.40.3，已有 10 个容器。未发现匹配的本地 Demo 镜像。固定版本最小 Compose 有 21 个 container_name，须另备隔离环境并确认端口、资源余量和镜像摘要。未部署、未采集、未验证注入效果。模拟开关不算独立盲测。

## 最终回归
07ef131，运行 docs/demo.md 四文件命令，45 passed，无失败或跳过。首轮与后两轮结果分开。规则与复合单 Agent 同为 7/8，未证明专家收益。
