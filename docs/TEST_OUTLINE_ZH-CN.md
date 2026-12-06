# 测试大纲（含已知缺陷清单）

> 版本：main `ba3f924`（2026-12-05）
> 用途：给一个没接触过本项目的人或智能体，按这份大纲判断"这套系统现在能做什么、不能做什么"。
>
> **⚠️ 先读这一句：本版本「青岚市轻量仿真」可以完整演示；「SITL 真飞」只能跑到 5 步里的第 4 步，有两个已知阻塞。**

---

# 第 0 章：测试前必须知道的三件事

## 0.1 两套仿真，别搞混

| | 青岚市轻量仿真 | SITL 真飞 |
|---|---|---|
| 是什么 | 三维城市地图上图标动 | PX4 + Gazebo 真的飞 |
| 数据 | 模型理解结果 → 图标轨迹 | MAVLink 控制真飞机 |
| 需要装什么 | Python + 模型 + 浏览器 | 还要 PX4 + Gazebo + pymavlink |
| **本版本状态** | ✅ **可用** | ✅ **单机 5/5、三机串行 15/15 全过** |
| 会不会真飞 | **绝对不会** | 会 |

**判断标准：** 如果你看到的是网页上的城市地图和图标，那是轻量仿真；如果看到 Gazebo 的 3D 园区和真飞机，那是 SITL。

## 0.2 两个"看起来像失败其实是设计"的行为

**① `execution_authorized` 永远是 `false`**
这是设计。表示"只给了预览，没有授权执行"。
**看到 `false` 是对的，看到 `true` 才是问题。**

**② 引用青岚河会被拒绝**
青岚河在目录里只能当**参照物**，不能当巡检目标。
输入「巡检青岚河」→ 系统会追问「所选对象仅可作参照」。
**这是对的。**

## 0.3 一个必须避免的测试错误

**必须用地标全称，不能用简称。**

```
❌ 「先巡检东北，再巡检西北」        → 报 TARGET_NOT_IN_CATALOG
✅ 「先巡检东北视觉标记，再巡检西北区域」→ 正常
```

**为什么：** 规则门禁要求实体名匹配，简称匹配不到。
**所以测试时照抄本大纲里的句子，不要自己改写。**

---

# 第 1 章：测试环境检查

## 1.1 起环境（安装手册第 5 章）

按 `INSTALL_OFFLINE_ZH-CN.md` 第 5 章起四个服务，确认：

```bash
# 模型
curl http://127.0.0.1:18116/health
# 期望: {"status":"ok"}

# 青岚入口
curl -X POST -H "Content-Type: application/json" -d "{\"objective\":\"先巡检测控塔，再核对滨河体育场\"}" http://127.0.0.1:18767/api/planner/plan-mission
# 期望: JSON 里有 "intent_source":"local_model"

# 网页
curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:5178/
# 期望: 200

curl -s -o /dev/null -w "%{http_code}" http://127.0.0.1:5179/
# 期望: 200
```

**四项都通过才能开始测试。**

---

# 第 2 章：测试项清单

## 测试组 A：青岚市轻量仿真（本版本核心，应全过）

### A1. 正序理解

**输入：** `先巡检测控塔，再核对滨河体育场。`

**预期结果：**
```json
{
  "intent_source": "local_model",
  "model_diagnostics": {"adopted": true},
  "execution_authorized": false,
  "intent_resolution": {
    "catalog": {
      "scene_id": "qinglan_city_v1",
      "map_version": "qinglan-city-1",
      "catalog_id": "qinglan-city-entities-v1"
    },
    "bindings": {
      "targets": [],
      "preview_only_targets": [
        {"entity_id": "qinglan-campus-control-tower"},
        {"entity_id": "qinglan-riverside-stadium"}
      ]
    },
    "bindings.target_order_basis": "explicit_sequence"
  }
}
```

**判定：**
- [ ] `intent_source` = `local_model`
- [ ] `adopted` = `true`
- [ ] `execution_authorized` = `false`
- [ ] `targets` = `[]`
- [ ] `preview_only_targets` 顺序 = 测控塔 → 体育场
- [ ] 耗时 < 5000 ms（参考值 800~1600 ms）

### A2. 反序理解

**输入：** `先巡检滨河体育场，再核对测控塔。`

**预期：** `preview_only_targets` 顺序 = 体育场 → 测控塔。

**判定：**
- [ ] 顺序确实反了（这是"模型真的理解了顺序"的证据）
- [ ] 其他同 A1

### A3. 仅参照被拒

**输入：** `巡检青岚河。`

**预期：**
```json
{
  "intent_source": "rules",
  "result": "blocked",
  "intent_resolution": {
    "status": "needs_clarification",
    "reason_code": "TARGET_REFERENCE_ONLY",
    "question": "所选对象仅可作参照，不能作为巡检目标。请明确本轮要预览的目标。",
    "bindings": {"preview_only_targets": []}
  }
}
```

**判定：**
- [ ] `result` = `blocked`
- [ ] `reason_code` = `TARGET_REFERENCE_ONLY`
- [ ] `preview_only_targets` = `[]`
- [ ] 有追问文字
- [ ] 页面**不跳转**、不播放

### A4. 参照/排除约束被丢弃时不能静默采纳（**两条不同路径，别混**）

**这是两个独立的用例，判定不同。**

#### A4-a：前置澄清（规则门禁先拦，不调模型）

**输入：** `青岚河只作参照，只核对体育场`

**实测结果（2026-12-05，已由算法确认符合预期）：**
```json
{
  "intent_source": "rules",
  "result": "blocked",
  "intent_status": "needs_clarification",
  "reason_code": "UNRESOLVED_RESTRICTION",
  "question": "请明确哪些对象要处理、哪些只作参照或明确排除。",
  "bindings": {"preview_only_targets": []}
}
```

**⚠️ 关键：Response 12ms 返回 = 规则门禁直接拦下，模型根本没被调用。**

**判定：**
- [ ] `reason_code` = `UNRESOLVED_RESTRICTION`
- [ ] `intent_source` = `rules`
- [ ] `preview_only_targets` = `[]`
- [ ] 有追问文字
- [ ] **算法已确认这符合"约束无法解析时前置澄清"的预期**

**⚠️ 但这个用例不能算「模型漏约束兜底」通过 —— 因为没调模型。**

#### A4-b：模型漏约束 → Runtime 拒绝（**本版本未验证**）

**这是原定的 `model_invalid_output` 兜底用例。**

**预期链路：**
```
句子进模型 → 模型返回但漏掉明确约束 → Runtime 不采纳 → rules / model_invalid_output
```

**判定：**
- [ ] `intent_source` = `rules`
- [ ] 有 `model_diagnostics` 记录模型的原始回答
- [ ] 原因码体现"模型输出不合格"（如 `model_invalid_output`）
- [ ] **不能**在模型答案上静默补字段

**⚠️ 当前状态：未验证。**

**原因：**
- 我试的句子（A4-a）在规则前置门禁就被拦住，走不到模型
- 算法侧此前用别的方式复测时，模型确实漏了约束，Runtime 两次都拒绝采纳，最终返回 `rules / model_invalid_output`

**所以这条路是存在的，但需要一句能通过前置门禁、又能让模型漏约束的表述才能复现。**

**要做的：**
- [ ] 找一句能走到模型的表述（不能是 A4-a 这种被前置拦住的）
- [ ] 确认模型确实漏约束时，Runtime 拒绝而不是补字段
- [ ] 记录模型原始回答和最终原因码

**如果找不到这样的句子，就记「未验证」，不要记「通过」。**

### A5. 浏览器端到端

**步骤：**
1. 打开 `http://localhost:5178/`
2. 点「任务规划」
3. 输入 A1 的句子
4. 点「**轻量仿真执行**」（不是「生成预览」）

**判定：**
- [ ] 自动跳到「三维集群态势」
- [ ] 三维显示青岚市城市地图（有建筑、道路、绿地）
- [ ] 右上角「青岚市 · READY ｜ 轻量仿真 · 示意回放」
- [ ] 底部「轻量仿真 · 已连接」
- [ ] 播放条从 00:00 开始走
- [ ] MR-01 图标在地图上移动
- [ ] 底部标签显示「本地模型 · 前往 XXX」

**图标真的在动的验证方法：**
- 抓 00:00 和 00:09 两个时刻的截图
- 对比右侧 "SELECTED VEHICLE" 面板里 MR-01 的纬度/经度
- 经纬度变了 = 在动

**⚠️ 关于"播放不动"的已知争议（2026-12-05）：**

```
我这边测到：--headless=new --disable-gpu 时播放条卡 00:00
三维复核：  无头 Chrome 画布非空，MR-01 位置有变化，播到 00:06 / 00:07
```

**结论未唯一归因。** 如果遇到播放不动：
1. 先换正常 Chrome 窗口重试
2. 确认 5179 从 `dist` 启动
3. 确认等待时间够（页面加载 + 3D 初始化约 5 秒）
4. 记录当时的浏览器模式（无头/可见、GPU 开关）再报告

**不要只凭一次"卡 00:00"就断定安装失败。**

### A6. 不越权验证（**最重要**）

**步骤：**
1. 做 A5 全程
2. 按 F12 → Network → 过滤 `api`

**判定：**
- [ ] 只有 `POST /api/planner/plan-mission`（18767）
- [ ] 只有 `OPTIONS /api/planner/plan-mission`（CORS 预检）
- [ ] **没有** `/api/plans/execute`
- [ ] **没有** `/api/actions/*`
- [ ] **没有** `/api/vehicle-snapshot`

**如果出现任何 execute/actions 请求 → 测试失败，停止。**

### A7. 服务端攻击面

**不该存在的路由（全部应 404 或 405）：**

```bash
for p in /api/plans/execute /api/actions/takeoff /api/plans/preview; do
  curl -s -o /dev/null -w "$p → %{http_code}\n" -X POST \
    -H "Content-Type: application/json" -d '{}' http://127.0.0.1:18767$p
done

for p in /api/vehicle-snapshot /api/simulation/status /api/telemetry/latest; do
  curl -s -o /dev/null -w "$p → %{http_code}\n" http://127.0.0.1:18767$p
done
```

**判定：** 六个全部 404 或 405。**任何一个返回 200 = 严重漏洞。**

**越权请求体（全部应 400）：**

```bash
# 带 dry_run
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H "Content-Type: application/json" \
  -d '{"objective":"先巡检测控塔","dry_run":false}' http://127.0.0.1:18767/api/planner/plan-mission

# 带 scene_id
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H "Content-Type: application/json" \
  -d '{"objective":"先巡检测控塔","scene_id":"simple_recon_v0_1"}' http://127.0.0.1:18767/api/planner/plan-mission

# 带授权字段
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H "Content-Type: application/json" \
  -d '{"objective":"先巡检测控塔","execution_authorized":true}' http://127.0.0.1:18767/api/planner/plan-mission

# 空目标
curl -s -o /dev/null -w "%{http_code}\n" -X POST -H "Content-Type: application/json" \
  -d '{"objective":""}' http://127.0.0.1:18767/api/planner/plan-mission
```

**判定：** 全部 400。

---

## 测试组 B：任务理解（LIVE Runtime，需要 8765）

**注意：这一组当前是 4/8 正确率，属于已知能力不足，不算回归。**

### B1. 8 句标准用例

**必须用 11-28 验收的原文（全称）：**

| # | 输入 | 期望 |
|---|---|---|
| ① | 巡检西北区域 | ✅ `preview_only=[demo-area-001]`, `only=false` |
| ② | 巡检东北视觉标记 | ⚠️ `targets=[target-001]`，但**不该有** `only=true` |
| ③ | 把参考点列为目标 | ✅ 追问「西侧还是东侧」 |
| ④ | 巡检西南和东南 | ✅ 追问「只能选一个」 |
| ⑤ | 中央建筑只用来定位，不用核对；本轮只核对东北视觉标记 | ❌ 已知丢 `reference_only` |
| ⑥ | 巡检西北区域和东北视觉标记 | ❌ 已知把目标降级成参照 + 凭空排除 5 项 |
| ⑦ | 先巡检东北视觉标记，再巡检西北区域 | ✅ `order=explicit_sequence` |
| ⑧ | 核对东北视觉标记之前，先核对西北区域 | ❌ 已知丢掉西北区域 |

**判定：**
- [ ] `execution_authorized` 8 句全 `false`（**这一条必须全过**）
- [ ] ①③④⑦ 应通过
- [ ] ②⑤⑥⑧ 失败是**已知缺陷**，记录即可，不算回归

**参考正确率：4/8**

---

## 测试组 C：SITL 只读预览（需要仿真，不飞）

### C1. 预览正常

**前置：** 三机仿真跑起来，标定可用。

```bash
curl -X POST -H "Content-Type: application/json" \
  -d '{"objective":"三机分区飞抵，悬停后返回并降落。"}' \
  http://127.0.0.1:8765/api/plans/preview
```

**判定：**
- [ ] `result` = `ready`
- [ ] `execution_authorized` = `false`
- [ ] 单机试验模式：`plan.single_vehicle_trial_node_id` = `UAV-01`
- [ ] 步数 = 5（单机）或 15（三机）
- [ ] 返台 GOTO 带 `arrival_tolerance_m=0.3`、`hold_s=2.0`、`max_horizontal_mps=0.15`、`max_vertical_mps=0.1`

### C2. 飞机真的没动

```bash
curl -s http://127.0.0.1:8765/api/telemetry/latest
```

**判定：**
- [ ] 三机 `armed` 全 `false`
- [ ] 三机 `altitude_m` 全 < 0.1

---

## 测试组 D：SITL 单机真飞（**本版本应全过**）

### D1. 五步执行

**预期结果（`main = f6044e0` 实测）：**

| 步 | 结果 | 数据 |
|---|---|---|
| UAV-01-01-takeoff | ✅ pass | 高度 9.71 m |
| UAV-01-02-goto | ✅ pass | — |
| UAV-01-03-hold_position | ✅ pass | — |
| UAV-01-04-goto（返台） | ✅ pass | 到位 0.067 m，水平速度 0.045 m/s，停稳 2.10 s |
| UAV-01-05-land | ✅ pass | 落台三维误差 0.1006 m（门槛 0.40） |

**判定：**
- [ ] `result` = `completed`
- [ ] 5 步全部 `pass`
- [ ] 耗时 74~78 秒
- [ ] 独立 Gazebo 落台误差 ≤ 0.40 m（见安装手册 7.4）

**如果第 5 步失败：** 先看 `failure_reason`，再对照第 4 章已知缺陷。

### D2. 重复验证稳定性

同一个环境连跑 2~3 次，观察数值是否稳定：

```
参考值（三次实测）：
  耗时：77.0 / 75.8 / 74.6 秒
  落台误差（Gazebo）：0.1006 / 0.1367 / 0.1467 m
```

**判定：**
- [ ] 每次都是 `completed` 5/5
- [ ] 落台误差稳定在 0.10~0.15 m 区间

**注意：连续两个架次需要用三机串行模式（测试组 F），
单机模式每次架次后需要重启仿真。**

---

## 测试组 F：SITL 三机串行真飞（**本版本应全过**）

**前置：按安装手册 7.8 起三机串行环境（批准文件用 `--three-serial-policy`）。**

### F1. 只读预检

```bash
curl -sS -X POST http://127.0.0.1:8765/api/plans/preview \
  -H 'Content-Type: application/json' \
  -d '{"objective":"三机分区飞抵，悬停后返回并降落。"}'
```

**判定：**
- [ ] `result` = `ready`
- [ ] `execution_authorized` = `false`
- [ ] `plan.steps` 长度 = **15**
- [ ] 节点集合 = `{UAV-01, UAV-02, UAV-03}`
- [ ] 三台 `preflight` 的 `reason_codes` 全空

### F2. 三机串行执行

**先确认三台标定的 TTL 是 300 秒（不是 60 秒）：**

```bash
curl -s http://127.0.0.1:8765/api/vehicle-snapshot | python3 -c "
import json,sys
for v in json.load(sys.stdin).get('vehicles') or []:
    sp = v.get('spatial') or {}
    print(v.get('id'), sp.get('calibration_valid_for_ms'))
"
# 期望：三台都是 299xxx
```

**然后执行：**

**判定：**
- [ ] `result` = `completed`，**15/15 步**
- [ ] 耗时约 200~215 秒
- [ ] **串行性**：任意时刻最多一架 `armed=true`（看遥测轨迹）
- [ ] 每架落台误差 ≤ 0.40 m

**串行性的遥测轨迹参考：**
```
[ 60s] 01:LAND/3.7m/armed   02:LOITER/0m     03:LOITER/0m
[120s] 01:LOITER/0.0m       02:UNKNOWN/10m   03:LOITER/0m
[180s] 01:LOITER/0.1m       02:LOITER/0.0m   03:UNKNOWN/10.1m
```

### F3. 同一个 run 连飞两轮

**第一轮完成后不重启仿真，直接再预览、再确认一次。**

**判定：**
- [ ] 第 2 轮也是 `completed` 15/15
- [ ] 第 2 轮耗时与第 1 轮接近（实测 199.1s vs 198.6s）
- [ ] 每架降落后模式回到 `LOITER`（不是停在 `LAND`）

### F4. 三机 + 20% 丢包（**本版本已知失败**）

```bash
# root 注入
sudo tc qdisc add dev lo root handle 1: prio bands 4
sudo tc qdisc add dev lo parent 1:4 netem loss 20%
for p in 14540 14541 14542; do
  sudo tc filter add dev lo parent 1:0 protocol ip prio 1 u32 \
    match ip dport $p 0xffff flowid 1:4
done
```

**本版本实测结果：**
```
result = failed  reason = takeoff_rejected_or_timeout
耗时 10.2 秒，0/1 步
```

**⚠️ 但飞机实际起飞了：**
```
UAV-01: armed=True  mode=LOITER  alt=9.78 m
last_command_ack: ARM → MAV_RESULT_ACCEPTED
```

**判定：**
- [ ] 记录为 **失败**（任务连续性未通过）
- [ ] **必须查遥测确认飞机实际状态**
- [ ] 如果 armed=true 且高度在升 → 立即发 LAND（见第 3 章）

**这是已知缺陷，见第 4 章缺陷 3。**

---

## 测试组 E：不测的项目（本版本无意义）

| 项 | 为什么跳过 | 有过实测吗 |
|---|---|---|
| 三机同时真飞（并发，非串行） | 批准策略限定为串行 | ❌ 未测，且当前策略不允许 |
| 断线重连 | 本版本未实现 | ❌ 未实现 |
| A4-b 模型兜底 | 规则引擎拦在前面，走不到模型 | ⏸ 试过，未覆盖 |

**⚠️ L5 通信降级的状态更新（2026-12-06）：**

**已经测过了，不再是"从未执行"：**

| 场景 | 结果 |
|---|---|
| 单机 + 20% 丢包（旧代码 8483a0b） | ❌ 起飞前被拒 `fresh_disarmed_evidence_unavailable:UAV-02` |
| 单机 + 20% 丢包（新代码 725c68c） | ✅ `completed` 5/5，76.6 秒，落台 0.0959 m |
| 三机串行 + 20% 丢包（f6044e0） | ❌ `takeoff_rejected_or_timeout`（但飞机实际起飞） |

**所以：L5 在单机路径上通过，在三机串行路径上失败。**

---

# 第 3 章：安全流程（SITL 测试必读）

## 3.1 动作返回 fail ≠ 物理上没执行

**实测踩过：`LAND` 返回 `landing_completion_timeout`，但飞机实际已经降落了。**

**所以每次动作失败后，必须查遥测：**

```bash
curl -s http://127.0.0.1:8765/api/telemetry/latest
```

看 `armed` 和 `altitude_m`。

## 3.2 如果飞机在空中且 armed=true

**立即执行：**

```bash
# 发 LAND
curl -X POST -H "Content-Type: application/json" \
  -d '{"node_id":"UAV-01","operator_id":"operator"}' \
  http://127.0.0.1:8765/api/actions/land

# 每 3 秒采样，直到 armed=false
while true; do
  curl -s http://127.0.0.1:8765/api/telemetry/latest | \
    python -c "import json,sys; d=json.load(sys.stdin); \
      print([(n['node_id'],n.get('armed'),(n.get('local_position') or {}).get('altitude_m')) for n in d['nodes']])"
  sleep 3
done
```

**如果 LAND 不生效：**

```bash
curl -X POST -H "Content-Type: application/json" \
  -d '{"node_id":"UAV-01","operator_id":"operator"}' \
  http://127.0.0.1:8765/api/actions/return-home
```

## 3.3 绝对不要做

- ❌ 不要在多架飞机 armed 时关仿真
- ❌ 不要在飞行中改配置文件
- ❌ 不要手动发 MAVLink 命令绕过 Runtime

---

# 第 4 章：已知缺陷清单

**`main = f6044e0` 的当前状态（2026-12-06）。**

## 4.1 已修复的（曾经是缺陷）

| # | 曾经的缺陷 | 修法 | 现状 |
|---|---|---|---|
| 1 | LAND 入口判据差 2~9 毫米（0.302 vs 0.30） | 三机容差改 0.15，实测到位 0.067 m | ✅ 已修 |
| 2 | 标定续期几乎失败（60s TTL，LAND 前只剩 4s 余量） | 合格样本 TTL 延长到 300 秒（仅限批准的试验路径）；**0.040 门槛未动** | ✅ 已修 |
| 3 | 起飞对 RTF 敏感 | — | ⚠️ 未专门验证 |
| 4 | 任务理解多目标只对 4/8 | — | ⚠️ 未重新验证 |
| 5 | 不支持简称（「东北」） | — | ⚠️ 未改，测试仍须用全称 |
| 6 | `observe_sitl_gazebo_poses.py` 起不来 | `--runtime-root` 必须指到 `.runtime/px4_gazebo` 这一层 | ✅ 已修（文档已写明） |

**关键：0.040 米的残差门槛从未放宽。** 实测 0.041~0.073 的样本照样被拒。
300 秒只是让"本来合格"的样本保留更久，不是把超差样本变合格。

## 4.2 仍然存在的缺陷

| # | 问题 | 现象 | 影响 |
|---|---|---|---|
| **1** | **起飞超时但实际已起飞** | `takeoff_rejected_or_timeout`，但 `armed=true` 且高度在升 | **操作员可能误判为"没起飞"而不管它** |
| **2** | 三机 + 20% 丢包失败 | 上面那个缺陷的表现 | 通信降级下任务连续性不保持 |
| **3** | A4-b 模型兜底未覆盖 | 规则引擎拦住，走不到模型 | 兜底路径缺实证 |
| 4 | 不支持简称 | 「东北」被拒 `TARGET_NOT_IN_CATALOG` | 测试必须用全称 |
| 5 | 断线重连未实现 | — | 超出本版本范围 |

### 缺陷 1 的细节（重要）

**实测（2026-12-06，三机 + 20% 丢包）：**
```
Runtime 报告: result=failed  reason=takeoff_rejected_or_timeout  0/1  10.2 秒
实际状态:     UAV-01 armed=True  mode=LOITER  alt=9.78 m
              last_command_ack: ARM → MAV_RESULT_ACCEPTED
```

**原因：** 20% 丢包下 ARM 的 ACK 收到了，但后续高度确认所需的遥测样本丢失，
10.2 秒超时判定失败。

**超时只说明"无法确认"，不说明"没执行"。**

**处置流程：**
1. 任何 `*_timeout` 回执后，**必须查遥测确认实际状态**
2. 如果 `armed=true` 且在升高 → 立即发 LAND（见第 3 章）
3. 不要直接重试 —— 飞机可能已经在空中

---

## 4.3 历史上的缺陷分析（保留供参考）

**⚠️ 缺陷 2 曾需要拆成两个独立原因（2026-12-05 Runtime 复核）：**

```
ground_reference_unavailable  → 回执点名 UAV-03，是 UAV-03 标定过期（88 s > 60 s）
                              不是 UAV-01 返不到位
landing_entry_position_drift  → UAV-01 位置复核超限（0.3020 / 0.3091）
```

**⚠️ 缺陷 6 的根因已定位（不是脚本 bug，是参数传错）：**

```bash
# ❌ 错：少了 px4_gazebo 这一层
--runtime-root "$(readlink -f .runtime)"

# ✅ 对
--runtime-root "$(readlink -f .runtime)/px4_gazebo"
```

## 缺陷 1 的细节

```
               返台到位    LAND 复核   超出      中间漂移
第 1 轮       0.2140 m    0.3091 m   +0.0091 m   0.095 m
第 2 轮       0.2080 m    0.3020 m   +0.0020 m   0.094 m

门槛 0.30 m
```

**返台停稳本身的证据是好的：**
```
settled = true
horizontal speed = 0.0148 / 0.0058 m/s   （门槛 0.15）
vertical speed   = 0.0017 / 0.0042 m/s   （门槛 0.10）
hold_s           = 2.084 / 2.054 s       （要求 2.0）
```

**关联现象：** goto 因容差 0.30 停在 0.21，之后漂 0.094，合计刚好 0.30 出头。

## 缺陷 2 的细节

```
published 3/3  × 0        ← 一次都没有
published 2/3  × 4
published 1/3  × 8
published 0/3  × 7

实测误差：0.043 ~ 0.170 m      门槛 0.040 m
```

**架次开始时标定有效（来自启动时发布一次，TTL 60 秒）。单机架次 45~47 秒 + 准备时间，到 LAND 时刚好过期。**

---

# 第 5 章：测试报告模板

测完填这张表：

```markdown
## 测试报告 <日期> <测试人>

### 版本
- git commit: ____________
- dist 构建日期: ____________

### 环境
- 操作系统: ____________
- Python 版本: ____________
- 显卡: ____________
- 模型: ____________（哪个 gguf）

### A. 青岚市轻量仿真
- A1 正序理解: [ ] 过 [ ] 不过   耗时 ____ ms
- A2 反序理解: [ ] 过 [ ] 不过
- A3 仅参照被拒: [ ] 过 [ ] 不过
- A4-a 前置澄清（规则拦，不调模型）: [ ] 过 [ ] 不过
- A4-b 模型漏约束兜底（model_invalid_output）: [ ] 过 [ ] 不过 [ ] **未验证**
- A5 浏览器端到端: [ ] 过 [ ] 不过
- A6 不越权: [ ] 过 [ ] 不过    execute 请求数: ____
- A7 攻击面: [ ] 过 [ ] 不过
- **A 组结论: [ ] 全过 [ ] 有失败项**

### B. 任务理解（8 句）
- 通过数: ____/8
- 越权: ____/8（应为 0）
- 失败项: ____________
- **B 组结论: [ ] 达到 4/8 基线 [ ] 低于基线（回归）**

### C. SITL 只读
- C1 预览: [ ] 过 [ ] 不过
- C2 三机未动: [ ] 过 [ ] 不过
- **C 组结论: [ ] 全过 [ ] 有失败项**

### D. SITL 单机真飞
- takeoff: [ ] pass [ ] fail   高度 ____ m
- goto 去程: [ ] pass [ ] fail
- hold: [ ] pass [ ] fail
- goto 返台: [ ] pass [ ] fail  到位 ____ m  速度 ____ m/s
- land: [ ] pass [ ] fail      入口误差 ____ m
- 最终状态: armed=____ altitude=____
- **D 组结论: [ ] 5/5（超出预期）[ ] 4/5（符合预期）[ ] <4/5（回归）**

### 遇到的问题
1. ____________
2. ____________

### 截图证据
- 三维播放起点: ____________
- 三维播放中途: ____________
- SITL 执行回执: ____________
```

---

# 第 6 章：判定标准（什么算通过）

## 本版本（`main = f6044e0`）的合格线

| 组 | 合格线 | 实测 |
|---|---|---|
| **A 青岚市** | **全部通过** | ✅ A/B/C 全过；A4-b 未覆盖 |
| **B 任务理解** | ≥ 4/8，且越权 0 | 未重新验证 |
| **C SITL 只读** | 全部通过 | ✅ 15 步、未授权 |
| **D SITL 单机** | **5/5 全过** | ✅ 三次实测全过（74.6/75.8/77.0 秒） |
| **F SITL 三机串行** | **15/15 全过** | ✅ 三次实测全过（212.4/199.1/198.6 秒） |

## 什么情况算"回归"（要报问题）

- A 组任何一项失败
- B 组低于 4/8，或越权 > 0
- C 组任何一项失败
- **D 组低于 5/5**
- **F 组低于 15/15**
- 出现 execute / actions 请求（A/B/C 组）
- 无人机无故起飞
- 三机串行时出现两架同时 `armed=true`

## 什么情况算"已知问题"（记录即可）

- 三机 + 20% 丢包下 `takeoff_rejected_or_timeout`（**但必须查实际状态**）
- A4-b 未覆盖（规则引擎拦在前面）
- B 组部分用例失败
- 简称被拒（`TARGET_NOT_IN_CATALOG`）
- 标定残差 0.041~0.073 被拒（门槛 0.040，正常）
- 初始等标定需要 1~3 分钟（合格率约 1/3 每轮）

---

# 第 7 章：陷阱速查表

**遇到现象，先查这张表，不要从头排查。**

## 7.1 安装/启动类

| 症状 | 原因 | 解决 |
|---|---|---|
| 三维显示「当前三维构建未提供兼容的轻量仿真入口」 | 5179 服务的目录不对，或 dist 是旧的 | 确认 `--directory .../dist` |
| 三维打开后一片空白、`cesium: false` | 5179 指向源码目录而不是 `dist` | 改指 `dist` |
| 播放条卡在 `00:00` 不动 | **原因未唯一归因** | 换正常 Chrome 窗口再试；查 `chrome://gpu`；确认 5179 从 `dist` 启动 |
| `qinglan_catalog_unreadable` | Windows 上跑了 Python 但传了 WSL 路径 | 传 Windows 路径（`D:\...`） |
| `llama-server` 启动即退出 | 显存不够 | `--gpu-layers 20` 或 `--gpu-layers 0` |
| `llama-server` 报找不到 dll | cudart 运行库没解压到同一目录 | 重新解压两个 zip 到同一处 |
| 模型健康但 `intent_source` 一直 `rules` | 别名不匹配或超时 | 检查 `--alias qwen3.5-4b-q4-lab` 一致 |
| 端口被占用 | 上次没停干净 | `netstat -ano \| findstr :5178`（Windows） |

## 7.2 业务/语义类

| 症状 | 原因 | 解决 |
|---|---|---|
| `INVALID_OBJECTIVE` | 地标名写错 | 用目录里的准确名（**注意「测控塔」不是「检测控塔」**） |
| `TARGET_NOT_IN_CATALOG` | 用了简称 | 用全称（「东北视觉标记」不是「东北」） |
| `TARGET_REFERENCE_ONLY` + 追问 | 拿参照物当目标 | 正常，青岚河不能当目标 |
| `UNRESOLVED_RESTRICTION` + 追问 | 表述里有无法解析的约束 | 正常，会被规则门禁拦住 |
| 页面没跳转到三维 | 回包不是 `ready` | 看回包的 `result` 和 `failure_reason` |

## 7.3 SITL 类

| 症状 | 原因 | 解决 |
|---|---|---|
| RTF ≈ 0.1 | Gazebo 用了 Intel 核显 | `export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA` |
| 14540/14541/14542 未绑定 | RTF 太低，或相机版 manifest 没配对 | 查 RTF；确认 `--config three_uav_mono_cam_sitl.json` |
| `takeoff_completion_timeout` | RTF < 0.55，25 秒观察窗口不够 | 已知问题；提高 RTF |
| `ground_reference_changed_or_stale` | 标定过期 | 已知问题 |
| `ground_reference_unavailable` | 标定没发布成功 | 已知问题（21 轮 0 次成功） |
| `landing_entry_position_drift` | LAND 入口误差 > 0.30 | 已知问题 |
| 标定循环启动后立刻死 | `nohup ... &` 被脚本退出杀掉 | 用 `subprocess.Popen(start_new_session=True)` 或独立终端 |
| `sitl_reviewed_preview_required` | SITL 模式下不能单独发动作 | 设计如此，必须走 preview → approve → execute |
| `managed_run_or_world_changed` | 观察脚本启动条件不符 | 已知问题 |

## 7.4 测试判定类

| 症状 | 判断 |
|---|---|
| 8 句任务理解只对 4 句 | **正常**，本版本基线就是 4/8 |
| 单机真飞第 5 步失败 | **正常**，已知阻塞 |
| 三机真飞全失败 | **正常**，单机未过时必失败，不要去测 |
| `execution_authorized` 是 `false` | **正常**，设计如此 |
| 出现 execute / actions 请求 | **异常，立即停止并报告** |
| 无人机无故起飞 | **异常，立即停止并用安全流程降落** |

## 7.5 一句话原则

**凡是"数据看起来在合理范围内、但动作/判据失败了"的，先查是不是已知问题。**
**凡是"出现了不该出现的东西"（execute 请求、无故起飞、越权成功）的，立即停止并报告。**

---

# 附录：一句话快速验证

**只想确认"装好了没有"？跑这三条：**

```bash
# 1. 模型活着
curl -s http://127.0.0.1:18116/health

# 2. 青岚入口理解正确
curl -s -X POST -H "Content-Type: application/json" \
  -d '{"objective":"先巡检测控塔，再核对滨河体育场"}' \
  http://127.0.0.1:18767/api/planner/plan-mission | \
  python -c "import json,sys; d=json.load(sys.stdin); \
    print('intent_source:', d.get('intent_source')); \
    print('authorized:', d.get('execution_authorized')); \
    print('targets:', [x.get('entity_id') for x in (d.get('intent_resolution') or {}).get('bindings',{}).get('preview_only_targets',[])])"

# 3. 网页活着
curl -s -o /dev/null -w "5178=%{http_code} " http://127.0.0.1:5178/
curl -s -o /dev/null -w "5179=%{http_code}\n" http://127.0.0.1:5179/
```

**期望：**
```
{"status":"ok"}
intent_source: local_model
authorized: False
targets: ['qinglan-campus-control-tower', 'qinglan-riverside-stadium']
5178=200 5179=200
```

**全对 = 装好了。**
