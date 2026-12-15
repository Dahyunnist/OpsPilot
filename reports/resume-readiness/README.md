# OpsPilot 投递前验收 · 2026-12-15

基线 8f6daf6，工作树干净，已刷新 origin/master 比对。Windows Python 3.11.15、pytest 9.1.1。历史脚本和付费记录保留原分母。以下均为开发验证。

## P0-A 入口
```powershell
python -m opspilot.review_cli --demo --strategy auto
python -m pytest -q -p no:cacheprovider tests/test_upgrade.py tests/test_autonomous_profile.py tests/test_prom_blind.py tests/test_routing.py tests/test_readiness.py
```
原四文件 46 passed。新增 test_actual_budget 初次 KeyError budget。2b7a5d0 后 48 passed，增加外部证据与冻结计划回归后 50 passed。Auto 先预读四源，脚本先取日志 a、b，再请求 metrics m 与 traces t，最终确认 broker/backlog 和 broker/slow_publish。四次脚本调用，四次实际读源，三次调查分支缓存读取。test_disagreement 验证反证冲突退出。金丝雀测试 test_denied_cached_source 证明已缓存指标仍拒绝无权限专家读取。限定来源和目标一跳，无租户身份保证。

## P0-B 本地独立组件
a8d68fe 的 scripts/redis_readiness.py 在无联网、无端口、临时内存盘的 Redis 7.4.11 中只访问合成键。镜像 SHA、请求、时间窗、客户端耗时、错误计数增量、预测、恢复均见 redis-final.json。logs 指客户端命令回复分类，metrics 为 INFO 错误计数。二者反映同一事件。计时包含 docker exec 开销。评分在预测后匹配预定义集合。正常 GET 不报错，LPUSH 触发 WRONGTYPE，增加 INCR 产生复合错误，最后屏蔽计数应弃答。ERR 为宽泛错误类别，不能独自证明根因。每案换回合法键类型再测。真实命令，主动构造，未做外部盲评。

redis.json、redis-recheck.json 均 2/4。单故障和复合案计数被过滤。第二轮 INFO all 证实计数存在。调整右开窗口结束时间后 4/4，四次恢复成功。三轮均验证专用容器退出，第二轮全机列表变化原因未知，其余两轮一致。未部署 OTel Demo。复现只在准备好同一镜像的独立本地 Docker Desktop 上运行 python -m scripts.redis_readiness，先用新副本为输出留空位，旧文件不覆盖。

## P1 同集五策略
首轮 674a9d5，复测 ad7847a。DeepSeek Flash、temperature 0，同八组 dispatch-v2 合成事件，固定输入哈希见 paid.json 和 retest.json。现场 Redis 内容没有出站。总权限均为日志、指标、链路，每题每臂最多三源、四次模型，每请求输入估算上限 3072、输出 512。共同起点为日志，固定组预取另两源，规则和 Auto 预读全部，单调查者自主选取，双专家按指标与链路分工。未给模型评分标签。开发者知晓答案，未独立盲测。分母含所有失败、弃答。严格集合正确包含正常和正确弃答。

### 首轮
|策略|严格命中 /8|错误行|实际读源|模型步骤|新增请求|峰值估算 USD|
|---|---:|---:|---:|---:|---:|---:|
|规则|7|0|24|0|0|0|
|固定|3|0|24|8|8|0.00164896|
|自主|1|4|17|17|10|0.00163743|
|双专家|1|3|21|29|21|0.00353048|
|Auto|5|2|24|9|0|0|

39 请求，12846 输入、3629 输出。模型自行添加 arguments、在 query 携带额外候选，引发严格校验拒绝。部分回答把日志与链路误判为同源。保留 gate，仅修改提示。

### 定向复测
|策略|严格命中 /8|错误行|实际读源|模型步骤|新增请求|峰值估算 USD|
|---|---:|---:|---:|---:|---:|---:|
|规则|7|0|24|0|0|0|
|固定|6|0|24|8|8|0.00169567|
|自主|6|0|24|24|12|0.00176907|
|双专家|6|0|24|32|23|0.00372851|
|Auto|7|0|24|12|0|0|

43 请求，18761 输入、3656 输出。两轮合计估算 USD 0.01401012，按项目账本峰值费率，非供应商账单。相同消息跨题跨臂复用，成本和延迟仅反映当前执行顺序，不能外推单独运行。所有策略正常例均无误报。缺证例首轮仅规则、固定正确弃答，复测全部正确。未知时钟偏移两轮全部漏检，人工语义评审未做。双专家复测漏复合故障，未证明收益。推荐规则默认，模型先用单调查者。限制为同集定向复测，不作普遍提升结论。

复核使用 tests/test_readiness.py。scripts/readiness_summary.py 从本地独占检查点提取白名单字段，原始响应不发布。分开使用首轮和 --retest，须新输出目录。禁止重跑收费计划。
最终五文件回归含付费工件契约，共 51 passed，0 failed，0 skipped。
