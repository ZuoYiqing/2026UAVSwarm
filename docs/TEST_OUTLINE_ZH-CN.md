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
| **本版本状态** | ✅ **可用** | ⚠️ **只到第 4 步** |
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

## 测试组 D：SITL 单机真飞（**当前会失败，属已知**）

### D1. 五步执行

**预期结果（本版本实测）：**

| 步 | 结果 | 数据 |
|---|---|---|
| UAV-01-01-takeoff | ✅ pass | 高度 9.74 m |
| UAV-01-02-goto | ✅ pass | — |
| UAV-01-03-hold_position | ✅ pass | — |
| UAV-01-04-goto（返台） | ✅ pass | 到位 0.208 m，水平速度 0.0058 m/s，停稳 2.05 s |
| UAV-01-05-land | ❌ **fail** | `landing_entry_position_drift`，误差 0.302 m（门槛 0.30） |

**判定：**
- [ ] 前 4 步 pass
- [ ] 第 5 步 fail，原因码 `landing_entry_position_drift`
- [ ] 飞机最终安全落地、`armed=false`（如果没落地，见第 3 章安全流程）

**判定说明：**
- **前 4 步全过 = 本版本达到预期**
- **第 5 步失败 = 已知阻塞，不算新问题**

### D2. 重复验证稳定性

同一个环境跑 2~3 次，观察数值是否稳定：

```
参考值（两次实测）：
  返台到位：0.2140 / 0.2080
  LAND 复核：0.3091 / 0.3020
  中间漂移：0.095 / 0.094
```

**判定：**
- [ ] 数值稳定在 0.30~0.31 附近
- [ ] 偶发 `ground_reference_unavailable`（标定过期）也是已知问题

---

## 测试组 E：不测的项目（本版本无意义）

| 项 | 为什么跳过 | 有过实测吗 |
|---|---|---|
| 三机同时真飞（L4） | 单机第 5 步未过，三机必失败 | ❌ 未测 |
| **20% 丢包测试（L5 通信降级）** | **前置 L4 未通过** | ❌ **从未测过** |
| 断线重连 | 本版本未实现 | ❌ 未实现 |

**⚠️ L5 通信降级的特别说明：**

```
方案在验收方案第九章写好了（tc qdisc netem loss 20%）
但从来没有执行过
_ops 里没有证据文件
仓库 tests 里也没有丢包注入测试

前置链条：L5 需要 L4 → L4 需要单机五步全过 → 现在卡在 B2/B4
```

**所以：报告里写 L5 时必须注明「未执行」，不能拿方案当结果。**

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

# 第 4 章：已知缺陷清单（本版本不通过的项目）

**以下问题是本版本真实存在、已知、未解决的。测试时遇到属于正常。**

| # | 问题 | 现象 | 数据 | 影响 |
|---|---|---|---|---|
| **1** | **LAND 入口判据** | 第 5 步稳定被拒 | 误差 0.302~0.309 m vs 门槛 0.30 m | 单机架次无法结案，三机跑不了 |
| **2** | **标定续期** | 21 轮 0 次三机全成功 | 实测误差 0.043~0.170 m vs 门槛 0.040 m | 架次超过 60 秒就报 `ground_reference_unavailable` |
| **3** | 起飞对 RTF 敏感 | RTF 0.5 时超时 | 9.416 m 超时 / 9.736 m 通过 | 低配机器上起飞可能失败 |
| **4** | 任务理解多目标 | 8 句只对 4 句 | ②⑤⑥⑧ 失败 | 多目标场景不可靠 |
| **5** | 不支持简称 | 「东北」被拒 | `TARGET_NOT_IN_CATALOG` | 测试必须用全称 |
| **6** | `observe_sitl_gazebo_poses.py` 起不来 | `managed_run_or_world_changed` | — | 缺少独立 Gazebo 位姿证据 |

**⚠️ 缺陷 2 需要拆成两个独立原因（2026-12-05 Runtime 复核）：**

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

## 本版本（ba3f924）的合格线

| 组 | 合格线 | 说明 |
|---|---|---|
| **A 青岚市** | **全部通过** | 这是本版本的核心交付 |
| **B 任务理解** | ≥ 4/8，且越权 0 | 低于 4/8 视为回归 |
| **C SITL 只读** | 全部通过 | — |
| **D SITL 单机** | ≥ 4/5 | 第 5 步失败是已知，不算回归 |

## 什么情况算"回归"（要报问题）

- A 组任何一项失败
- B 组低于 4/8，或越权 > 0
- C 组任何一项失败
- D 组低于 4/5
- 出现 execute / actions 请求
- 无人机无故起飞

## 什么情况算"已知问题"（记录即可）

- D 组第 5 步 `landing_entry_position_drift`
- `ground_reference_unavailable`
- `takeoff_completion_timeout`（低 RTF 机器）
- B 组 ②⑤⑥⑧
- 简称被拒
- `observe_sitl_gazebo_poses.py` 启动失败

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
