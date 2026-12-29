# R2 / R3：青岚实验身份与离线复核 v1

入口只读本地生产者文件。不导入 LIVE，不生成计划，不打开飞控或模型连接，不向会话写入旧任务。
与 [R1 多轮草稿](runtime_qinglan_preview_v1.md) 分开：草稿是当下的任务内容，回放是过去的一次实验。
[第二阶段契约](runtime_distributed_research_v1.md) 另行定义归属和观察范围，本工具不宣称完成该研究。

## 用法

在本分支根目录下，先将当前目录或参数中的文件名换为实际原件路径；不用启动任何服务。
主文件和每份配套文件各限 8 MiB，UTF-8 JSON 对象。配套文件要显式提供，不按文件名猜测，不遍历目录。

```powershell
$env:PYTHONPATH = (Resolve-Path src).Path
python -B -m uav_runtime.research.review rules-01/replay.json
python -B -m uav_runtime.research.review model-replays/stress-correction.json --report stress/report.json
python -B -m uav_runtime.research.review street-1440.json
python -B -m uav_runtime.research.review medium/replay.json --evidence medium/evidence.json
python -B -m uav_runtime.research.review holdout.json --protocol protocol.json --experience experience.json
python -B -m uav_runtime.research.review motion-audit.json
python -B -m uav_runtime.research.review docs/fixtures/runtime_distributed_research_v1.json
```

- 退出 0：`research-review-v1 / result=consistent`，在下面写明的范围内结构及配对一致。**不等于原实验通过**。物理报告可同时为 `summary.passed=false`。
- 退出 2：文件内容或配对不符合当前契约，`result=rejected`，查看 `reason_code`。原件保留。不把有效子段补记为整体验收。
- `live=false`，`execution_authorized=false`。输入出现嵌套的相反声明、重复 JSON 键、非有限数、混用格式或配错文件均拒绝。输出不含路径、用户原话、模型原答；要追查具体内容请按指纹找原件。
- `input_sha256` 是各文件**原始字节**摘要；`review_id` 是此键值表按键排序、UTF-8 紧凑 JSON 的 SHA-256。字节相同的副本不增加样本数；同一主文件补配套证据会改变 review_id，不形成新的实验。改变空白会改变文件摘要，不能据此推断为不同实验。汇总仍须按协议、场景题、seed、run 或对话去重，冲突保留。
- `producer_authenticated=false`：能发现不匹配，不证明是谁生成、是否整体重写或题集是否无泄漏。原始材料由各生产者独立保管，不随 Runtime 发布。

## 身份与证据范围

| 输入 | 身份、坐标与时钟 | 复核边界 |
|---|---|---|
| distributed-research-trace-v1 | fictional_logical_work，实验/运行/任务/修订/单元，relative_ms | [第二阶段示例](runtime_distributed_research_v1.md)：按观察者收件时间重建可见前缀、连续水位和缺口，评分与决策分开。不启用历史训练或真实归属切换 |
| distributed-lab-v1 | fictional_logical_work，单次三节点合成试验，relative_ms | [断联与对账实验](runtime_link_lab_v1.md)：按种子、链路和策略重演，核对全部事件、帧、评分和逐包记录。只收单次文件，不收 matrix.json。 |
| task-memory-replay-v1 | offline_replay，语义目录 + dialogue_id，轮次 | 检查逐轮 before/candidate/after、来源、修订、变化及追问。scripted_accept 是脚本采纳，错误也可能被带入下轮，绝非人工确认。原答组配 --report 时再查原件字节、模型与提示版本、逐轮原答/期望/判分；未配对 report_verified=false |
| qinglan-replay-v1，qinglan-streets | demo，几何版本，ENU 米、相对毫秒 | 核对帧、平台、事件、内嵌决策时间及等待/接替标记。不把动画、断线停动或事件当遥测、物理交接或到达 |
| qinglan-replay-v1，qinglan-fleet-lab | demo，几何版本、场景题、seed、run_id，ENU 米、相对毫秒 | 单读只说明帧；配 --evidence 再核对 replay 字节、配置、run、精确时间帧、assigned + kept 和归属。assignment_count 是跨帧观测数，不是完成数。无配套记录不能从帧反推原因 |
| qinglan-history-v1 | synthetic_planar_demo，冻结协议、经验账本、基线摘要，历时毫秒 | 仅适用当前冻结 A/B/C/D 研究。重算检查点与汇总，基线用已知摘要，不重训、不重放。没有城市坐标或运行身份，不绑定场景 |
| motion-audit.json | isolated_sitl，本次独立世界 SHA、二进制 SHA、run_id，NED、仿真微秒，非地理配准 | 仅支持当前起飞超限后收尾的失败型报告。核对窗口、超限、回收、落地、解锁状态和日志缺口；不读取原始 ULog 重算轨迹，不是 Runtime 计划回执。其他试验类型须重新定义契约 |

没有绑定的字段为 null。不能只看 scene_id/map_version：目录摘要、几何版本、几何流摘要、世界摘要、机队清单及二进制摘要分别建账。运动试验世界不是父场景，未声明的几何或目录摘要不得借用；不跨 ENU/NED、墙钟/仿真钟直接计算。

同一目录的两种已实测编码：任务记忆 `74133c7e…` 是默认分隔符的排序 JSON；
机队 `4b896410…` 是紧凑排序 JSON，均 UTF-8、不转义中文。测试从仓库完整目录双算。
仅在配套证据声明并核对后一种时，为机队建立到前一种的对应，保留 `source_compact_catalog_sha256`；
仅有 catalog_id 不够。遇到新目录应保留原件、另审新版本。道路的 source_sha256 是策略源码指纹，不是回放摘要。

## 开发复核记录（非新推理或新飞行）

- 规则 rules-01：6 轮，第 4 轮追问，最终第 5 版。算法组提供的 original_v1、role_scope_v2、library_examples_v3、delta_v4 各 10 份/38 轮，均可和同批 dev/stress 报告对账；不包含其他未提供此格式的版本。delta_v4 仍有 13 次 invalid、2 次 false_binding、1 次 wrong_state，另 21 次 exact、1 次 clarified。不可把 152 轮当独立样本或新模型准确率。
- 单读 street-1440 与 street-390 复核 ID 均以 c853b36e2555 开头，实际同一份：536 帧、17 次决策。机队 run-01、abc-01 两组、abcd-01 四组共七份配对文件通过；只核对记录的一致性。
- abcd-01/holdout：review_id `c62c55c485b01f13d6e601b7222d93f48f3c796bc8d27395d6fa4e76c08f0bd2`。80 个留出题 × 5 组经验，400 对非独立记录。第 64 个经验检查点 A/B/C/D 平均到齐毫秒为 19412.5 / 21356.25 / 19765.625 / 19150。最近秩 P95：先按场景平均各 seed 再排名是 28500 / 24750 / 28250 / 27250，汇集 400 对排名时 D 为 27750。不是带宽试验，不得换算成任务完成率。
- 运动 7f103950ea694966b559c6c0dc5056d5：47.784 s 首次超限 40.348 mm > 40 mm，47.800 s 进入 recovery_land。最终落地上锁，UAV-01 仍缺 99 条位置记录，保留 local_trace_incomplete_or_invalid 与 imu_log_gap，不宣称水平航段完成。

可移植回归：`python -B -m pytest -q -W error tests/unit -k "research or qinglan_preview_server"`。测试使用仓库目录及合成小样本，外部实测归档并非 CI 依赖。
