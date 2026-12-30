# 离线色卡分拣：局部决策对照 v1

后续实验：[从 72 对记录学习、配对复测与失败分析](EXPERIENCE.md)。基线入口和额度规则未变。

第二轮：[经验记忆与主动交接：两个独立留出家族、六种策略](MEMORY_V2.md)。原生组与 B 持平，扩展回单缺失组超过 B。

第三轮：[先确认再交接：四跳回单、流量对照和事后诊断](CONFIRM_V3.md)。新条件数字达标；丢包组的单项改善没有发生交接。

第四轮：[自适应等待与历史选择：八种策略、分批对照与重复经历检查](ADAPTIVE_V4.md)。先冻结实验，再训练和评测；两类条件分开判定。

标准库，Python 3.10+。仅供合成色卡实验，不是飞行、远程执行、通信或模型模块。

`decision.decide(view: dict) -> str` 不保留状态。调用方须先确认节点持有该色卡且未完成。只传以下九项：

```json
{"node":"A","unit_id":"blue","owner_epoch":1,"completed":1,"total":6,
 "local_ready":true,"offline_budget":2,"connected":false,"policy":"bounded_local"}
```

节点 A/B/C，色卡 blue/green/red；epoch、进度、总数、预算均为非负整数（不含布尔值），进度 < 总数。准备与连接标志仅接受布尔值。额外字段（包括其他节点及未来状态）、缺字段、未知策略或已完成输入均抛 ValueError，调用方不得当成 work。

| 优先顺序 | 条件 | 结果 |
|---|---|---|
| 1 | 本地未就绪，包括断联且预算为零 | release |
| 2 | 已就绪、连接中 | work |
| 3 | 已就绪、断联、pause_on_loss 或预算为零 | wait |
| 4 | 已就绪、断联、bounded_local 且预算为正 | work |

只给本地建议。owner_epoch 是调用方核验的持有版本，不能凭一个本地数字判断版本是否过期。函数不改进度、不扣费、不向其他节点转移持有权。release 是提出释放，不是地面已收到或已确认。地面核验、过期事件、去重、所有权与重连对账由外部实验各自验证。

## 复现

在仓库根目录运行：

```
python -B -m unittest discover -s algorithm_lab/color_card_lab -v
python -B algorithm_lab/color_card_lab/compare.py
```

compare.py 打印每步进入函数的视图、选择和步骤后的计数。固定 A / blue / epoch 1，初始 0/6，离线预算 2；每次 work 计一项，仅离线 work 消耗一份预算。两组外部条件相同，历史决定造成的进度和余额分别维护。本样例没有地面再次授予预算，重连本身不补发。第 7 步不再就绪，两组提出释放，结束本地记录。

| 步 | 连接 | 本地就绪 | pause_on_loss：选择 / 进度 / 余额 | bounded_local：选择 / 进度 / 余额 |
|---|---|---|---|---|
| 1 | 是 | 是 | work / 1 / 2 | work / 1 / 2 |
| 2 | 否 | 是 | wait / 1 / 2 | work / 2 / 1 |
| 3 | 否 | 是 | wait / 1 / 2 | work / 3 / 0 |
| 4 | 否 | 是 | wait / 1 / 2 | wait / 3 / 0 |
| 5 | 是 | 是 | work / 2 / 2 | work / 4 / 0 |
| 6 | 否 | 是 | wait / 2 / 2 | wait / 4 / 0 |
| 7 | 否 | 否 | release / 2 / 2 | release / 4 / 0 |

只证明此脚本的本地计数和分支差异，不能推断地面已接纳进度或分布式对账已通过。
