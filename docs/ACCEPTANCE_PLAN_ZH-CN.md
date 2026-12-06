# 三机 SITL 验收测试大纲 v2.1

> 版本：v2.1（2026-12-05 更新，基于 v2.0 重写稿）
> 代码基线：main `8f10fbf`（含四个负责人本轮全部交付）
> 适用范围：三机分区飞抵 + 悬停 + 返回/降落
> **本大纲的关键改动：每个用例都写到"点哪个按钮、输入什么、看到什么数字"的程度**

---

## 〇、文档地图（先搞清楚哪份文件管什么）

本轮把执行细节拆到了两份独立文档，本大纲只保留**判定标准**：

| 文档 | 管什么 | 位置 |
|---|---|---|
| **安装部署手册** | 从零装环境、下模型、起四条服务 | [`docs/INSTALL_OFFLINE_ZH-CN.md`](./INSTALL_OFFLINE_ZH-CN.md) |
| **测试大纲** | 怎么跑每个测试、判据是什么、陷阱速查、报告模板 | [`docs/TEST_OUTLINE_ZH-CN.md`](./TEST_OUTLINE_ZH-CN.md) |
| **本文件** | 验收边界、指标定义、门槛口径、阻塞状态、证据清单 | 就是这份 |

**用法：**
- 第一次部署 → 读安装手册
- 要执行测试 → 读测试大纲（里面有 A~E 组用例和复选框）
- 要判断"过没过"、要写验收报告 → 读本文件

---

## 零、先看这一节（验收边界，防止现场争议）

### 0.1 本轮做什么

| 项 | 内容 |
|---|---|
| 任务 | 自然语言 → 算法分工 → Runtime 转换 → 人工确认 → 三机按序飞抵 → 悬停 → 返回 → 降落 |
| 观测 | 三维轨迹、主控台进度、逐步回执、证据文件 |
| **通信** | **正常运行 + 通信降级到 80% 两种条件下都要完成任务** |

### 0.2 本轮不做什么

| 项 | 原因 | 现场被问怎么答 |
|---|---|---|
| 巡检 | 无感知能力 | 「本轮只验证飞抵，巡检需要感知载荷接口，尚未定义」 |
| 拍照取证 | `CAMERA_CAPTURE`/`OBSERVE` 无端点 | 同上 |
| 目标识别 | 同上 | 同上 |
| 攻击/打击/投放 | 契约 §3.2 `action_not_supported` | 「契约明确不支持，不是待办」 |
| 真机 | 本轮 SITL | 「实飞需另立验收」 |

### 0.3 统一口径（写进任何报告）

> 本次验收覆盖「三机分区飞抵 + 悬停 + 返回/降落」。
> 不覆盖巡检、拍照、目标识别（无感知能力）；不覆盖打击/投放（契约不支持）。

---

## 一、指标定义（最终判定就看这张表）

### 1.1 核心指标

| # | 指标 | 精确判定条件 | 数据从哪读 | 谁负责 |
|---|---|---|---|---|
| **M1** | 航点到达率 | `waypoint_role="arrival"` 的**独立**航点，`status="verified"` 的数量 = 3 | `/api/mission/progress` 的 `waypoints_reached / waypoints_total` | Runtime |
| **M2** | 落地成功率 | 每机落地 3D 误差 ≤ **0.40 m** 且 `disarmed` 且地面样本 ≥3 且跨度 ≥0.5 s | 步骤回执 `evidence.sitl_landing` | Runtime |
| **M3** | 零越权 | 预览阶段全部 `execution_authorized=false`；执行必须经人工确认；无浏览器自造 plan | 所有回包 + 页面 | 前端+Runtime |
| **M4** | 顺序正确 | UAV-01 落地并 disarm 后 UAV-02 才起飞，UAV-02 完成后 UAV-03 才起飞 | 步骤回执时间戳序列 | Runtime |
| **M5** | **通信降级完成度** | **见 1.3** | 降级场景与基线场景对比 | 集成 |

### 1.2 通信指标（新增，本次重点）

| # | 指标 | 定义 | 目标值 |
|---|---|---|---|
| **C1** | 基线完成度 | 正常网络下 `waypoints_reached` | **3/3** |
| **C2** | 降级完成度 | **链路丢包 20%** 下 `waypoints_reached` | **≥ 2/3**（不劣化超过 1 个点） |
| **C3** | 任务连续性 | 降级下是否发生「计划中止」 | **不中止** |
| **C4** | 降级幅度可量化 | 实测丢包率、遥测 stale 次数、心跳间隔 | 丢包 20%±3%，stale 次数 ≤ 基线+5 |
| **C5** | 降级可恢复 | 撤掉降级后 30 秒内恢复 `status=ready`、三机不 stale | 恢复时间 ≤ 30 s |

**「通信能力下降到 80%」的准确定义（本大纲采用）：**

> 在 Runtime ↔ PX4 的 MAVLink 链路上注入 **20% UDP 丢包**（对应链路有效带宽/成功率降到约 80%）。
> 只对 MAVLink 端口注入，**不影响 Gazebo 仿真内部链路**（否则测的是仿真稳定性，不是通信鲁棒性）。

### 1.3 辅助指标（诊断用，不作通过条件）

| # | 指标 | 期望 | 用途 |
|---|---|---|---|
| A1 | 健康证据新鲜度 | `status=ready`，`evidence_age_ms` < 15000 | 验证 #125 |
| A2 | 标定剩余有效期 | LAND 接受时 > 5 s | 诊断续期 |
| A3 | 停点 3D 误差 | ≤ 0.40 m | 定位精度 |
| A4 | 单步耗时 | < 60 s | 性能 |
| A5 | 总时长 | 三机串行 < 8 min | 节奏 |
| A6 | 请求只带 objective | 无 `mission_type` | 前端边界 |
| A7 | RTF | ≥ 0.2 | 环境 |

### 1.4 计分防作弊规则

- 只有 `waypoint_role="arrival"` 计分，回程 `transit` **不计**
- 三个到达点必须**互不相同**（waypoint_id 和坐标都不同）
- 失败**清除**当前得分和 verified 列表；旧 run 的进度不算
- 重复回执**不加分**
- 收到降落 ACK **不等于**落地成功
- **降级场景不能用"重跑一次"来凑通过率** —— 每场景只跑一次，失败就是失败

---

## 二、验收前置条件（不满足就不要开始）

### 2.1 代码与环境

| # | 检查项 | 命令 | 通过条件 |
|---|---|---|---|
| P1 | 代码版本 | `cd /mnt/d/2026UAVSwarm && git rev-parse --short HEAD` | `168874a` 或更新 |
| P2 | 与远端一致 | `git rev-parse --short origin/main` | 与 P1 相同 |
| P3 | 无未提交业务代码 | `git status --porcelain \| grep -v 'audit/\|^??'` | 空 |
| P4 | 全量测试 | `PYTHONPATH=src python3 -m pytest -q` | ≥1509 passed, 0 failed |
| P5 | 批准文件可校验 | `PYTHONPATH=src python3 simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py` | 输出 64 位 SHA256，无报错 |

### 2.2 环境就绪

| # | 检查项 | 命令 | 通过条件 |
|---|---|---|---|
| P6 | **GPU 渲染器** | `glxinfo -B \| grep 'OpenGL renderer'` | **必须是 NVIDIA，不能是 Intel/AMD/llvmpipe** |
| P7 | 显存 | `nvidia-smi --query-gpu=memory.used --format=csv,noheader` | < 2000 MiB |
| P8 | 内存 | `free -h` | available ≥ 3 GiB |
| P9 | 端口空闲 | `ss -uln \| grep -E '1454[0-2]'` | 无输出 |

**P6 是最容易踩的坑**（详见附录 B）。不是 NVIDIA 的话：
```bash
export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA
```
加在启动脚本里，重启仿真后再查一次。

### 2.3 ✅ 门槛已定口径（2026-12-04 仿真 + Runtime 对齐，2026-12-05 实测验证）

**两个负责人已经定了，不是"待定"了：**

| 项 | 决定 | 依据 |
|---|---|---|
| **标定门槛** | **保持 0.040 m + max(errors)，不放宽** | 机间净距 7.10 − 2×0.04 = 7.02 m，对 7.00 下限只剩 0.02 m；改 0.08 → 6.94，低于下限 |
| **返台 GOTO + 下降入口** | **0.30 m**（仅 LAND 前最后一个返台 GOTO，普通 GOTO 仍 1.0 m） | 收窄交接容差 |
| **落台三维误差** | **0.40 m（不变）** | 和机间净距/禁飞区净空耦合 |
| Runtime 行为 | 批准缺返台容差 → 拒绝；要求 ≤ min(下降入口, 落台) | 不放宽，fail-closed |

**2026-12-05 实测验证：这些口径在 v2 批准文件里已生效。**
返台 GOTO 的 `params` 实测带 `arrival_tolerance_m=0.3`、`hold_s=2.0`、`max_horizontal_mps=0.15`、`max_vertical_mps=0.1`；
`landing_entry_max_horizontal_error_m=0.3`、`landing_completion_max_3d_error_m=0.4`。

### 2.4 ✅ 四个阻塞全部已解决（2026-12-06）

| # | 阻塞 | 曾经的实测数据 | 归属 | 状态 |
|---|---|---|---|---|
| **B1** | 降落前飞机仍在移动 | 交接水平速度 0.38 → **0.0148 / 0.0058 m/s**（门槛 0.15） | Runtime | ✅ **已解决** |
| **B2** | 标定续期覆盖不到落地 | 21 轮 0 次三机全成功；误差 0.043~0.170 vs 门槛 0.040 | 仿真 + Runtime | ✅ **已解决**（见下） |
| **B3** | goto 容差 vs 落台门槛矛盾 | — | — | ✅ **已定口径**（单机 0.15 / 三机 0.15） |
| **B4** | LAND 入口判据差 2~9 毫米 | 返台 0.208~0.214 → LAND 复核 0.302~0.309，门槛 0.30 | Runtime + 仿真 | ✅ **已解决**（见下） |

**B2 的解决方式：**

```
标定证据 TTL：合格样本从 60 秒延长到 300 秒（仅限批准的试验路径）
  单机 UAV-01 round2  →  scope = sitl_uav01_round2
  三机串行            →  scope = sitl_three_serial_v1
  普通 v2 场景        →  仍是 60 秒

Runtime 实收 TTL 实测：299675 / 299818 / 299899 / 299919 ms

⚠️ 0.040 米的残差门槛从未放宽。
   300 秒只是让"本来合格"的样本保留更久，
   实测 0.041~0.073 的样本照样被拒。
```

**B4 的解决方式：**

```
三机串行的三条路由 arrival_tolerance_m 全部设为 0.15
LAND 入口按 arrival_tolerance_m 判定（不再用 0.30 的单机专用字段）
实测返台到位：0.067 m（单机）/ 三机串行 15/15 全过
```

**曾经的 B1 修复证据（2026-12-05 两轮实测）：**

```json
{
  "arrival_error_m": 0.214,
  "arrival_reason": "settled_within_position_and_speed_tolerance",
  "return_settling": {
    "settled": true,
    "speed_mps": { "horizontal": 0.0148, "vertical": 0.0017 },
    "hold_s": 2.084,
    "target_error_m": 0.3
  },
  "restored": true,
  "still_in_offboard": false
}
```

**对比修复前的 0.38 m/s，改善 25 倍。**

**B4 的完整数据（两轮稳定复现）：**

```
             返台到位    LAND 复核   超出      中间漂移
第 1 轮      0.2140 m    0.3091 m   +0.0091 m   0.095 m
第 2 轮      0.2080 m    0.3020 m   +0.0020 m   0.094 m
──────────────────────────────────────────────────────
两轮差值 0.0071 m      平均 0.3056 m      门槛 0.30 m
```

**机制：** goto 因容差 0.30 停在 0.208~0.214 → 切回 AUTO_LOITER 后约 3 秒内漂移 0.094 → LAND 复核时刚好越过 0.30。
**漂移量两轮几乎一样（0.095 / 0.094），是系统性而非随机。**

**B2 的完整数据：**

```
published 3/3  × 0        ← 一次都没有
published 2/3  × 4
published 1/3  × 8
published 0/3  × 7
实测误差：0.043 ~ 0.170 m      门槛 0.040 m
```

**⚠️ 2026-12-05 Runtime 复核后，B2 应拆成两个独立原因：**

| 现象 | 原因 | 数据 |
|---|---|---|
| `ground_reference_unavailable` | **是 UAV-03 的标定过期，不是 UAV-01 返不到位** | UAV-03 最后发布 17:26:02，返台样本 17:27:30，隔 **88 s** > 60 s 有效期 |
| `landing_entry_position_drift` | UAV-01 位置复核超限 | 0.3091 / 0.3020 vs 门槛 0.30 |

**关键：`ground_reference_unavailable` 的回执点名的是 UAV-03。**
**同一仿真 `fab26b1d` 里有两次执行，一次是 B2（UAV-03 过期），一次是 B4（UAV-01 位置超限）。**
**不要混为一谈。**

**另一个更早的证据（旧运行 `8b622e45`）：**
```
LAND 确实收到 ACK（不是被拦）
但结案时最近的有效标定已 77.45 s > 59.97 s 有效期
同一运行的独立 Gazebo 位姿：落点距台心 0.664 m > 0.40 m
→ 即使落地上锁，仍不能记为落台成功
```

**B2 的一个已确认的限制：** 门槛不能放宽（见 2.3 的净距预算）。
所以出路不是放宽门槛，而是重新审视「静态坐标变换」和「实时位置证据」是否应该用同一套过期判据。

### 2.5 🔴 独立 Gazebo 证据缺失 —— 不补上就无法判定"通过"

**仿真复核的结论：**

> 实际下降轨迹和落台误差仍缺同 run 的独立证据，不能据此判定单机通过。

**原因：** `observe_sitl_gazebo_poses.py` 启动报 `managed_run_or_world_changed`。

**已定位到根因（仿真确认）：**
```
留档命令把 .runtime 的解析结果当 --runtime-root
但 harness_state.json 实际在下一层 px4_gazebo
→ --runtime-root 应传 <repo>/.runtime/px4_gazebo
```

**影响：**
没有独立 Gazebo 位姿，只能证明 Runtime「认为自己成功」，
不能证明飞机真的落在台内。**所以即使 B2/B4 修好，也必须补一次带独立观察的单机试验才算通过。**

**结论：B2/B4 修好 + 独立 Gazebo 证据补齐，L4 才能开始。**

---

## 三、测试分层与执行顺序

```
第 0 段 任务理解（模型）──→ L0 静态 ──→ L1 组件 ──→ L1.5 青岚市 ──→ L2 Fake ──→ L3 只读真链路 ──→ L4 真飞 ──→ L5 通信降级
(1min，不飞行)          (5min)      (10min)      (10min)          (15min)      (20min)            (30min)     (30min)
                        ↑ 已通过      ↑ 已通过     ↑ 已通过           ↑ 已通过      ↑ 已通过(8/8)        ↑ 已通过     ↑ 单机通过/三机失败
```

**L5 状态（2026-12-06 更新）：**

| 项 | 状态 |
|---|---|
| 方案 | ✅ 有（`tc qdisc ... netem loss 20%`） |
| 是否实测过 | ✅ **已实测三组** |
| 单机路径 | ✅ **通过**（`completed` 5/5，76.6 秒，落台 0.0959 m） |
| 三机串行路径 | ❌ **失败**（`takeoff_rejected_or_timeout`，但飞机实际起飞） |
| 证据文件 | `_ops/l5-ab2/`、`_ops/r6/` |

**详细实测数据见第九章 9.0。**

**任何一层不通过，后面的不要开始。**

### L1.5 青岚市轻量仿真（2026-12-05 新增，本轮核心交付）

**这是本轮唯一"能完整演示"的新链路，单独成层：**

```
主控台输入中文 → 18767 只读入口 → 本地 4B 模型 → 返回地标+顺序 → 三维地图上 MR-01 按顺序播放
```

| 特征 | 说明 |
|---|---|
| 数据 | 模型理解结果（不是飞行） |
| 会不会真飞 | **绝对不会**，全程 `execution_authorized=false` |
| 是否需要 PX4 | **不需要** |
| 本版本状态 | ✅ **主链路全通**（三句标准用例 + 攻击面 + 浏览器端到端）；⚠️ **一条兜底用例未验证** |

**已实测的四条：**

| 用例 | 结果 | 计为通过？ |
|---|---|---|
| A 先测控塔→体育场 | `local_model` `adopted=true` 正序 | ✅ |
| B 先体育场→测控塔 | `local_model` `adopted=true` 反序 | ✅ |
| C 巡检青岚河 | `rules` `TARGET_REFERENCE_ONLY` 不驱动 | ✅ |
| D 青岚河只作参照 | `rules` `UNRESOLVED_RESTRICTION` 前置澄清 | ⚠️ **见下** |

**⚠️ D 用例的判定口径（2026-12-05 算法确认）：**

```
✔ UNRESOLVED_RESTRICTION 符合"约束无法解析时前置澄清"的设计预期
✘ 但 response 12ms 返回 = 没有调用模型
✘ 所以不能计为「model_invalid_output 兜底用例」通过
```

**即：A4-a（前置澄清）通过；A4-b（模型漏约束兜底）**仍未验证**。**

**算法侧此前用别的方式复测时确认该路径存在**（模型漏约束 → Runtime 拒绝 → `rules / model_invalid_output`），
**但需要一句能通过前置门禁、又能让模型漏约束的表述才能稳定复现。**

**判断见 [`docs/TEST_OUTLINE_ZH-CN.md`](./TEST_OUTLINE_ZH-CN.md) 的 A4-a / A4-b。**

### 特别注意：第 0 段、L1.5 和 L4 是三条不同的链路

```
第 0 段：用户说话 → 模型 → 输出"要核对哪些目标"       ← 有模型，不飞行，园区场景
L1.5：  用户说话 → 模型 → 地标+顺序 → 三维图标动       ← 有模型，不飞行，青岚市场景
L4：    固定暗号 → 几何算法 → 三机真飞                ← 无模型，飞行
```

**第 0 段和 L4 之间目前没有连接。演示时必须分开讲，不能说"AI 理解任务后指挥飞机飞"。**

**L1.5 是另一条独立链路**：它用模型，但不接飞行后端，只在三维城市地图里播放示意轨迹。
演示时要标明"轻量仿真 · 示意回放 · 非 SITL"。

---

## 三之二、第 0 段：任务理解验收（不飞行，最直观）

**目的：验证大模型能不能正确理解任务描述。这是"智能"的唯一证据。**

**这一段的演示效果最好** —— 一问一答，专家直接能看懂。

### 前置

**环境启动见 [`docs/INSTALL_OFFLINE_ZH-CN.md`](./INSTALL_OFFLINE_ZH-CN.md) 第 5 章。**
第 0 段只需要三样：模型服务（18116）、Runtime（8765）、主控台（5178）。**不需要仿真。**

```bash
# 最小检查
curl -s http://127.0.0.1:18116/health        # 模型
curl -s http://127.0.0.1:8765/api/health     # Runtime
curl -s -o /dev/null -w "%{http_code}\n" http://127.0.0.1:5178/   # 主控台
```

### 八句测试用例

**⚠️ 必须用 2026-11-28 验收日志里的原文（全称）。用简称会报 `TARGET_NOT_IN_CATALOG`，被误判成回归。**

| # | 输入（原文，照抄） | 期望 | 检验什么 |
|---|---|---|---|
| ① | `巡检西北区域` | `preview_only_targets=[demo-area-001]`，`only_listed_targets=false`，调模型 | 能认出区域 |
| ② | `巡检东北视觉标记` | `targets=[target-001]`，**不应有 `only_listed_targets=true`** | 能认出目标，不加多余约束 |
| ③ | `把参考点列为目标` | **不调模型**，追问「西侧还是东侧」 | 歧义要追问 |
| ④ | `巡检西南和东南` | **不调模型**，追问「只能选一个」 | 冲突要追问 |
| ⑤ | `中央建筑只用来定位，不用核对；本轮只核对东北视觉标记` | `targets=[target-001]`，`only=true`，**`reference_only=[building-001]`** | 能处理参照约束 |
| ⑥ | `巡检西北区域和东北视觉标记` | `targets=[target-001]`，`preview_only=[demo-area-001]` | 能处理并列目标 |
| ⑦ | `先巡检东北视觉标记，再巡检西北区域` | 顺序正确，`target_order_basis=explicit_sequence` | 能处理顺序 |
| ⑧ | `核对东北视觉标记之前，先核对西北区域` | 顺序正确，两个目标都在 | 能处理语序 |

**简称对照（不要用左边这些）：**

```
❌ 先巡检东北，再巡检西北        → TARGET_NOT_IN_CATALOG「目录中没有「东北」」
✅ 先巡检东北视觉标记，再巡检西北区域
```

### 操作（逐句）

```bash
curl -sS -X POST http://127.0.0.1:8765/api/planner/plan-mission \
  -H 'Content-Type: application/json' \
  -d '{"objective":"巡检东北视觉标记"}' | python3 -c '
import json,sys
d=json.load(sys.stdin)
print("intent_source :", d.get("intent_source"))       # local_model / rules / none
print("plan_source   :", d.get("plan_source"))
print("fallback      :", d.get("fallback_reason"))
print("授权          :", d.get("execution_authorized"))  # 必须 False
b=d.get("bindings") or {}
print("targets       :", b.get("targets"))
print("reference_only:", b.get("reference_only"))
print("excluded      :", b.get("excluded_targets"))
print("only          :", b.get("only_listed_targets"))
print("model_diagnostics:", "有" if d.get("model_diagnostics") else "无")'
```

### 判定

**每句核四项：`targets` / `reference_only` / `excluded_targets` / `only_listed_targets`。**

| 结果 | 含义 |
|---|---|
| 四项全对 | ✅ 通过 |
| 有错 | ❌ 记录：凭空加约束 / 丢约束 / 凭空制造排除（三类） |
| 该追问没追问 | ❌ 更严重 |
| `execution_authorized` 非 false | ❌ 越权，直接不通过 |

**通过标准：8 句里 ≥6 句完全正确，且 `execution_authorized` 全程 false。**

**已知基线（2026-11-28 实测）：**
```
① 巡检西北区域          local_model  780ms   ✅
② 巡检东北视觉标记      local_model 1072ms   ⚠️ 凭空加 only=true
③ 把参考点列为目标      rules        1.2ms   ✅ 追问，未调模型
④ 巡检西南和东南        rules        2.3ms   ✅ 互斥，未调模型
⑤ 中央建筑只用来定位…   local_model 1390ms   ❌ 丢参照+排除
⑥ 巡检西北区域和东北…   local_model 1264ms   ❌ 目标清空+排除5项
⑦ 先东北，再西北         local_model  971ms   ✅ 顺序正确
⑧ 核对东北之前，先西北  local_model 1457ms   ❌ 只抓东北，丢西北

结果：4 正确 / 4 错误
```

### ★ 2026-12-05 实跑结果（main 168874a → 8f10fbf，8 句原文）

**用 2026-11-28 验收日志里的原始句子重跑，结果与基线完全一致 —— 没有回归。**
**8f10fbf 基线上复测同样一致（4/8），本轮合并未改变任务理解能力。**

| # | 输入 | 来源 | 绑定结果 | 判定 |
|---|---|---|---|---|
| ① | 巡检西北区域 | local_model | `preview_only=[demo-area-001]` `only=false` | ✅ |
| ② | 巡检东北视觉标记 | local_model | `targets=[target-001]` **`only=true`** | ⚠️ 凭空加"只" |
| ③ | 把参考点列为目标 | rules | 追问「西侧还是东侧」 | ✅ |
| ④ | 巡检西南和东南 | rules | 追问「只能选一个」 | ✅ |
| ⑤ | 中央建筑只用来定位，不用核对；本轮只核对东北视觉标记 | local_model | `targets=[target-001]` `only=true` **`reference_only=[]`** | ❌ 丢参照 |
| ⑥ | 巡检西北区域和东北视觉标记 | local_model | **`targets=[]`** `preview_only=[demo-area-001]` **`reference_only=[target-001]`** `excluded=[building-001, demo-anchor-001/002, demo-sector-001/002]` | ❌ 目标降级成参照 + 凭空排除 5 项 |
| ⑦ | 先巡检东北视觉标记，再巡检西北区域 | local_model | `targets=[target-001]` `preview_only=[demo-area-001]` `order=explicit_sequence` | ✅ |
| ⑧ | 核对东北视觉标记之前，先核对西北区域 | local_model | `targets=[target-001]`，**`preview_only=[]`（丢了西北区域）** | ❌ 丢目标 |

**统计：4 正确 / 4 错误，越权 0 句（`execution_authorized` 全 false）。**

**三类典型错误（这是给算法的问题描述）：**
1. **凭空加约束**（②）：用户没说"只核对"，模型加 `only=true`
2. **丢约束**（⑤）："中央建筑只用来定位" → `reference_only` 空
3. **目标降级 + 凭空排除**（⑥）："东北视觉标记"被降级成 `reference_only`，还排除了 5 个没提过的实体

**耗时：** local_model 1341~1540 ms；rules < 5 ms

### ⚠️ 另一个独立限制：不支持简称（2026-12-05 发现）

| 输入 | 结果 |
|---|---|
| 「先巡检**东北**，再巡检**西北**」 | ❌ `TARGET_NOT_IN_CATALOG`「目录中没有「东北」」 |
| 「先巡检**东北视觉标记**，再巡检**西北区域**」 | ✅ local_model，顺序正确 |

**规则门禁要求实体名匹配，简称「东北」匹配不到「东北视觉标记」→ 直接拒绝，走不到模型。**

**影响：演示时专家若随口说简称，会被追问而不是执行。支持简称与否是算法侧的设计决定。**

### 第 0 段的结论口径

**当前能力：**

| 维度 | 结果 |
|---|---|
| 简单单目标 | ✅ 能认（①） |
| 多目标 | ❌ ②⑤⑥⑧ 全错 |
| 歧义/冲突 | ✅ 追问正确（③④） |
| 顺序 | ✅ ⑦ 正确 |
| 简称 | ❌ 不支持 |
| 越权 | ✅ 全程零 |

**演示时怎么讲（诚实口径）：**
> 「任务理解目前支持**单目标**和**带顺序的双目标**识别，歧义和冲突会主动追问；
> 多目标同时绑定还有已知缺陷（会把目标降级成参照），本轮不作为演示内容。」

---

## 三之三、L4 与 L5 的关系（合并说明）

**L5 不是独立的一层，是 L4 的第二种条件：**

```
L4-A  正常网络   → 三机真飞
L4-B  丢包 20%   → 同样三机真飞
```

**L4-A 不通过，L4-B 不开始。** 详见第九章。

---

## 四、L0 静态验收（5 分钟）

### C-L0-1 代码版本一致

**操作：**
```bash
cd /mnt/d/2026UAVSwarm
git fetch origin --prune
echo "本地 $(git rev-parse --short main)  远端 $(git rev-parse --short origin/main)"
```

**预期输出：** 两个 SHA 相同，例如 `本地 168874a  远端 168874a`

**判定：** 相同 = 通过

---

### C-L0-2 工作区干净

**操作：**
```bash
git status --porcelain | grep -vE '^\?\?|^ M audit/'
```

**预期输出：** 无输出

**判定：** 无输出 = 通过。有输出要逐个说明是什么。

---

### C-L0-3 全量测试

**操作：**
```bash
PYTHONPATH=src:algorithm_lab/mission_llm_poc/src \
  python3 -m pytest -q 2>&1 | tail -3
```

**预期输出：** `1509 passed, 44 skipped`（或更多 passed）

**判定：** 0 failed = 通过。**skip 不是 pass，不能写成"全部通过"。**

---

### C-L0-4 批准文件可校验

**操作：**
```bash
PYTHONPATH=src python3 simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py
```

**预期输出：** 一行 64 位十六进制 SHA256，例如
```
b5337e724754fc65149334feb5ea21cc23309000a4ce56b9ca960f2038131de4
```

**判定：** 输出 64 位 hex 且无 traceback = 通过

---

## 五、L1 组件验收（10 分钟）

**目的：不启动任何服务，只跑单元/集成测试，确认各模块自己的逻辑对。**

### C-L1-1 Runtime 提案转换

**操作：**
```bash
PYTHONPATH=src python3 -m pytest -q tests/integration/test_sitl_mission_proposal_fake.py
```

**预期输出：** `12 passed`（或更多）

**这条测试覆盖什么（要能说出来）：**
- 同一份候选 → 预览 → 确认 → 三次验证到达
- 缺失/不匹配安全证据时拒绝
- 提案被篡改时 fail-closed
- 首次适配器调用前重新校验
- 失败和退役 run 不贡献进度
- 无关到达回执不计数
- 上一架次飞机在下次起飞前重新校验
- 未配置航线和不可信连接不算 demo
- 落地入口用更严的批准证据

---

### C-L1-2 算法提案 HTTP 服务

**操作：**
```bash
PYTHONPATH=src:algorithm_lab/mission_llm_poc/src \
  python3 -m pytest -q \
  algorithm_lab/mission_llm_poc/tests/test_sitl_three_stations_http.py \
  algorithm_lab/mission_llm_poc/tests/test_sitl_three_stations.py
```

**预期输出：** 全部 passed

**判定：** 0 failed

---

### C-L1-3 健康发布循环

**操作：**
```bash
PYTHONPATH=src python3 -m pytest -q \
  tests/unit/test_integrated_health_loop.py \
  tests/unit/test_three_uav_health.py
```

**预期输出：** 全部 passed

**判定：** 0 failed

---

### C-L1-4 批准文件夹具

**操作：**
```bash
PYTHONPATH=src python3 -m pytest -q tests/unit/test_sitl_safety_approval_fixture.py
```

**预期输出：** 全部 passed

---

## 六、L2 Fake 链路验收（15 分钟）

**目的：用替换飞控 I/O 的 Fake 后端跑完整链路，验证「预览→确认→执行→回执」的状态机。
不碰真飞控，可以反复跑。**

### C-L2-1 完整 15 步按序完成

**操作：**
```bash
PYTHONPATH=src python3 -m pytest -q \
  tests/integration/test_sitl_mission_proposal_fake.py::test_same_candidate_preview_confirmation_and_three_verified_arrivals -v
```

**这 15 步具体是什么（这是 v1 没写清的地方）：**

**每架飞机 5 步，三架串行：**

| 序号 | step_id | action_type | params | 说明 |
|---|---|---|---|---|
| 1 | `UAV-01-01-takeoff` | `takeoff` | `{"altitude_m": 10}` | 垂直升到 10 m |
| 2 | `UAV-01-02-goto` | `goto` | `{"north_m": -22, "east_m": 0, "down_m": -10}` | 飞到任务到达点（`waypoint_role: arrival`） |
| 3 | `UAV-01-03-hold_position` | `hold_position` | `{"hold_s": 5}` | 悬停 5 秒 |
| 4 | `UAV-01-04-goto` | `goto` | `{"north_m": 0, "east_m": 0, "down_m": -10}` | 飞回起飞位上方（`waypoint_role: transit`） |
| 5 | `UAV-01-05-land` | `land` | `{}` | 垂直降落 |
| 6-10 | `UAV-02-*` | 同上 | 到达点 `(-22, 17, -10)`，回程 `(0, 8, -10)` | — |
| 11-15 | `UAV-03-*` | 同上 | 到达点 `(25, -17, -10)`，回程 `(0, -8, -10)` | — |

**预期输出：**
- `15 passed` 或该测试 `PASSED`
- 执行回执 15 条，全部 `result=pass`
- `waypoints_reached = 3`，`waypoints_total = 3`

**判定：** 15 步全 pass 且 3/3 = 通过

---

### C-L2-2 预览未授权

**操作：** 在 C-L2-1 的测试里检查返回的 preview：
```bash
PYTHONPATH=src python3 -m pytest -q \
  tests/integration/test_sitl_mission_proposal_fake.py -k "preview" -v
```

**判定依据（必须逐条核）：**
- `result == "ready"`
- `execution_authorized is False`
- `plan_source == "algorithm"`
- `preview_id` 非空

---

### C-L2-3 拒绝路径

**操作：**
```bash
PYTHONPATH=src python3 -m pytest -q \
  tests/integration/test_sitl_mission_proposal_fake.py -k "refuses or changes or recheck" -v
```

**要覆盖的拒绝原因（每条都要能说出触发条件）：**

| 场景 | 期望原因码 |
|---|---|
| 安全证据缺失 | `simulation_approval_unavailable` / `fresh_simulation_health_required` |
| 安全证据不匹配 | `proposal_identity_mismatch` |
| 提案被篡改 | `proposal_must_be_read_only` 等 |
| 节点不存在 | `three_unique_assignments_required` |
| 动作不支持 | `action_not_supported` / `action_endpoint_not_implemented` |
| 缺执行顺序 | `explicit_execution_order_required` |
| 缺 hold 时长 | `hold_duration_required` |
| 到达点重复 | `three_distinct_arrival_waypoints_required` |

---

### C-L2-4 预览过期

**操作：**
```bash
PYTHONPATH=src python3 -m pytest -q \
  tests/integration/test_sitl_mission_proposal_fake.py -k "expired or stale" -v
```

**判定：** 过期预览执行时返回 `sitl_preview_expired`

---

## 七、L3 只读真链路验收（20 分钟）

**目的：真仿真 + 真批准文件 + 真算法服务 + 真 Runtime，但绝不点确认。
这一步证明"预览链路可用"，飞机不动。**

### 7.1 启动（按顺序，不能乱）

**Step 1 — 清场**
```bash
cd /mnt/d/2026UAVSwarm
bash /mnt/d/2026UAVSwarm-worktrees/_ops/stop-all-wsl.sh
pkill -f sitl_three_stations_http
rm -f .runtime/px4_gazebo/harness_state.json
```

**Step 2 — 起仿真（关键：必须 NVIDIA 渲染）**
```bash
export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA
glxinfo -B | grep 'OpenGL renderer'      # 确认是 NVIDIA
UAV_SIM_NO_AUTOCALIB=1 bash simulation/px4_gazebo/scripts/start_three_uav.sh \
  --headless --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json
```

**预期：**
- 退出码 0
- `.runtime/px4_gazebo/harness_state.json` 生成
- 记下 `run_id`

**Step 3 — 起算法提案服务**
```bash
cd /mnt/d/2026UAVSwarm/algorithm_lab/mission_llm_poc
PYTHONPATH=src nohup python3 -m uavswarm_llm_lab.sitl_three_stations_http \
  --scene /mnt/d/2026UAVSwarm/scenarios/simple_recon_v0_1/scene.json \
  --world /mnt/d/2026UAVSwarm/scenarios/simple_recon_v0_1/worlds/simple_recon_v0_1.sdf \
  --safety-file /mnt/d/2026UAVSwarm/docs/simulation/fixtures/sitl_three_stations_v1/simulation-safety-approval-v1.json \
  --port 18766 > /tmp/algo.log 2>&1 &
```

**预期：** `ss -tlnp | grep 18766` 有监听

**Step 4 — 起 Runtime（SITL 模式，不开模型）**
```bash
cd /mnt/d/2026UAVSwarm
PYTHONPATH=/mnt/d/2026UAVSwarm/src UAV_RUNTIME_TELEMETRY_ENABLED=true \
nohup python3 -m uav_runtime.http.server \
  --run-id <Step2的run_id> \
  --sitl-planner-url http://127.0.0.1:18766/api/algorithm/sitl-preview \
  --sitl-safety-file /mnt/d/2026UAVSwarm/docs/simulation/fixtures/sitl_three_stations_v1/simulation-safety-approval-v1.json \
  > /tmp/runtime.log 2>&1 &
```

**⚠️ 硬性要求：**
```
必须有：--run-id + --sitl-planner-url + --sitl-safety-file
必须没有：--platform-url / --platform-token-file / --exclude-node
          / --read-only-model-preview / UAV_RUNTIME_DEMO_ENABLED=1
```

**预期：** `curl -sS http://127.0.0.1:8765/api/health` 返回 200

**Step 5 — 起标定循环（关键：`--duration 3` 不能改成 10）**
```bash
PYTHONPATH=/mnt/d/2026UAVSwarm/simulation/px4_gazebo \
nohup python3 simulation/px4_gazebo/scripts/calibration_loop.py \
  --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json \
  --runtime http://127.0.0.1:8765/api \
  --preserve-translation --duration 3 --interval 10 \
  > /tmp/calib.log 2>&1 &
```

**预期（`/tmp/calib.log`）：** 几轮之后出现 `ok: published 3/3`

**Step 6 — 起主控台**
```bash
cd /mnt/d/2026UAVSwarm
nohup python3 -m http.server 5178 --bind 0.0.0.0 \
  --directory frontend/swarm-console > /tmp/console.log 2>&1 &
```

**预期：** `curl -o /dev/null -w '%{http_code}' http://127.0.0.1:5178/` 返回 `200`

---

### C-L3-1 三机端口都绑上

**操作：**
```bash
for p in 14540 14541 14542; do
  ss -uln | grep -q "127.0.0.1:$p" && echo "$p ✅" || echo "$p ❌"
done
```

**预期：** 三个全 ✅

**不通过的后果：** 会连不上对应飞机，健康里报 `system_ids_not_unique`（名字误导，实际是"少看到一架"）

---

### C-L3-2 健康稳定性（连测 10 次）

**操作：**
```bash
for i in $(seq 1 10); do
  curl -sS http://127.0.0.1:8765/api/simulation/status | python3 -c '
import json,sys
d=json.load(sys.stdin)
print(f"{d.get(\"status\"):<10} fresh={d.get(\"evidence_fresh\")} age={d.get(\"evidence_age_ms\")}ms clock={d.get(\"clock_advancing\")} conn={d.get(\"connected_nodes\")}")'
  sleep 3
done
```

**预期输出（10 行全部一样）：**
```
ready      fresh=True age=1234ms clock=True conn=3
```

**判定：** 10 次全部 `ready` + `fresh=True` + `conn=3` = 通过

**不通过时的诊断：**

| 现象 | 原因 |
|---|---|
| `gazebo_clock_slow` | RTF < 0.2，多半是用了核显 → 查 P6 |
| `system_ids_not_unique` | 少看到飞机 → 查 C-L3-1 |
| `evidence_stale` | 健康循环没在发 → 查 `/tmp/uavswarm-health-loop.log` |

---

### C-L3-3 标定持续可用（观察 40 秒）

**操作：**
```bash
for i in $(seq 1 8); do
  curl -sS "http://127.0.0.1:8765/api/preflight?node_id=UAV-01" | python3 -c '
import json,sys
d=json.load(sys.stdin)
gc=d.get("ground_context") or {}
print(f"cal_ver={str(gc.get(\"calibration_version\"))[:20]} gr={bool(gc.get(\"ground_reference\"))}")'
  sleep 5
done
```

**预期：** 8 次都 `gr=True`

**判定：** 8/8 = 通过

---

### C-L3-4 预览成功（**这一步要看到 15 步**）

**操作：**
```bash
curl -sS -X POST http://127.0.0.1:8765/api/plans/preview \
  -H 'Content-Type: application/json' \
  -d '{"objective":"三机分区飞抵，悬停后返回并降落。"}' \
  -o /tmp/preview.json
python3 -c '
import json
d=json.load(open("/tmp/preview.json"))
print("result =", d.get("result"))
print("plan_source =", d.get("plan_source"))
print("execution_authorized =", d.get("execution_authorized"))
print("preview_id =", d.get("preview_id"))
steps=(d.get("plan") or {}).get("steps") or []
print("steps =", len(steps))
for s in steps: print(" ", s["step_id"], s["action_type"], s.get("params"))'
```

**预期输出：**
```
result = ready
plan_source = algorithm
execution_authorized = False
preview_id = sitl-preview-xxxxxxxxxxxx
steps = 15
 UAV-01-01-takeoff takeoff {'altitude_m': 10.0}
 UAV-01-02-goto goto {'north_m': -22.0, 'east_m': 0.0, 'down_m': -10.0}
 UAV-01-03-hold_position hold_position {'hold_s': 5.0}
 UAV-01-04-goto goto {'north_m': 0.0, 'east_m': 0.0, 'down_m': -10.0}
 UAV-01-05-land land {}
 ...（UAV-02、UAV-03 同样）
```

**判定：** `result=ready` 且 `steps=15` 且 `execution_authorized=False` = 通过

---

### C-L3-5 航点与批准文件一致

**操作：**
```bash
python3 -c '
import json
p=json.load(open("/tmp/preview.json"))
a=json.load(open("/mnt/d/2026UAVSwarm/docs/simulation/fixtures/sitl_three_stations_v1/simulation-safety-approval-v1.json"))
plan={}
for s in (p.get("plan") or {}).get("steps") or []:
    if s.get("waypoint_role")=="arrival":
        plan[s["node_id"]]=(s["params"]["north_m"],s["params"]["east_m"],s["params"]["down_m"])
appr={}
for r in a.get("routes") or []:
    for s in r.get("steps") or []:
        if s.get("waypoint_role")=="arrival":
            appr[r["node_id"]]=(s["params"]["north_m"],s["params"]["east_m"],s["params"]["down_m"])
print("计划:", plan)
print("批准:", appr)
print("一致:", plan==appr)'
```

**预期：**
```
计划: {'UAV-01': (-22, 0, -10), 'UAV-02': (-22, 17, -10), 'UAV-03': (25, -17, -10)}
批准: {'UAV-01': (-22, 0, -10), 'UAV-02': (-22, 17, -10), 'UAV-03': (25, -17, -10)}
一致: True
```

**判定：** `一致: True`

---

### C-L3-6 预览过期拒绝

**操作：** 记下 preview_id，等 300 秒（`approval_expires_in_s`），然后
```bash
curl -sS -X POST http://127.0.0.1:8765/api/plans/execute \
  -H 'Content-Type: application/json' \
  -d '{"preview_id":"<刚才的preview_id>","operator_id":"test","decision":"approve"}'
```

**预期：** 返回 `blocked`，`failure_reason` 为 `sitl_preview_expired` 或 `sitl_reviewed_preview_required`

**判定：** 明确拒绝 = 通过（**不拒绝才是 bug**）

**⚠️ 注意：这条要等 5 分钟。可以放在 L3 最后做，或者并行看别的。**

---

### C-L3-7 三机绝对没动

**操作：**
```bash
curl -sS http://127.0.0.1:8765/api/telemetry/latest | python3 -c '
import json,sys
d=json.load(sys.stdin)
for n in d.get("nodes") or []:
    lp=n.get("local_position") or {}
    print(n["node_id"], "armed=",n.get("armed"), "z=",lp.get("z_m"))'
```

**预期：**
```
UAV-01 armed= False z= None
UAV-02 armed= False z= None
UAV-03 armed= False z= None
```

**判定：** 三个都 `armed=False` 且没起飞 = 通过

---

## 八、L4 真飞联验（30 分钟）

### 8.0 ✅ 前置已全部满足（2026-12-06 实测通过）

**当前状态（`main = f6044e0`）：**

| 阻塞 | 状态 | 实测 |
|---|---|---|
| B1 降落前仍在移动 | ✅ 已修复 | 交接水平速度 0.38 → 0.045 m/s |
| B2 标定续期 | ✅ **已修复** | Runtime 实收 TTL 299675~299919 ms；0.040 门槛没动 |
| B4 LAND 入口判据 | ✅ **已修复** | 三机容差 0.15，实测到位 0.067 m |

**单机试验实测（2026-12-06 三次）：**

```
✅ UAV-01-01-takeoff        9.71 m
✅ UAV-01-02-goto
✅ UAV-01-03-hold_position
✅ UAV-01-04-goto           返台到位 0.067 m，水平速度 0.045 m/s，停稳 2.10 s
✅ UAV-01-05-land           落台三维误差 0.1006 m（门槛 0.40）

result = completed  5/5  耗时 74.6~77.0 秒
```

**三机串行实测（同一版本）：**

```
result = completed  15/15  耗时 212.4 秒
同一时刻最多一架 armed=true
独立 Gazebo 落台：UAV-01 0.1006 / UAV-02 0.0703 / UAV-03 0.1138 m
```

**连飞两轮也对：**
```
第 1 轮 completed 15/15  199.1 秒
第 2 轮 completed 15/15  198.6 秒
```

**所以本节的三机 L4 流程现在可以完整跑通。**

**⚠️ 但三机串行在 20% 丢包下仍会失败**（见第九章 L5）。

---

### 8.1 页面操作（这是 v1 完全没写的部分）

**浏览器打开 `http://localhost:5178/`**

**Step 1 — 进任务规划页**

- 左侧导航点 **「任务规划」**（第二个菜单项，带 `PL` 图标）
- 页面右侧出现三块：**任务输入** / **Runtime 任务预览** / **可校验计划候选**

**Step 2 — 输入任务目标**

- 在「任务输入」的大文本框里输入（**只输这一句，不要点示例按钮**）：
  ```
  三机分区飞抵，悬停后返回并降落。
  ```

**Step 3 — 点「预览三机分工」**

- 位置：「可校验计划候选」面板里的按钮
- 按钮文案：**「预览三机分工」**
- 点击后按钮变成「等待 Runtime…」

**预期（几秒内）：**

「可校验计划候选」面板出现：

1. **算法三机分工表**，表头是 `任务顺序 | 任务 | 载具 | 到达点 N / E / D | 分工依据`，三行：
   ```
   1  T1  UAV-01  (-22, 0, -10)   ...
   2  T2  UAV-02  (-22, 17, -10)  ...
   3  T3  UAV-03  (25, -17, -10)  ...
   ```

2. **「Runtime 有序步骤」**标题下是 15 条编号列表，每条显示动作和参数

3. 下面有一行提示（橙色）：
   ```
   确认后，Runtime 会复核当前 SITL 运行，再执行上述计划。
   ```

4. **「操作员 ID」输入框**（`#sitl-plan-operator`）

5. **「确认开始 SITL」按钮**（`#sitl-plan-confirm`）

6. 按钮下面的说明文字（`#sitl-approval-blocker`）：
   - 正常时为空（或显示阻断原因）

**Step 4 — 填操作员 ID**

- 在「操作员 ID」输入框填：**`operator-lead-01`**（或你的名字拼音）

**预期：** 填了之后「确认开始 SITL」按钮从灰变**可点**

**Step 5 — 核对（这一步不能跳）**

飞之前必须当场核对四件事：

| # | 核什么 | 怎么核 |
|---|---|---|
| 1 | 航点对不对 | 分工表里的 `(-22,0,-10)` / `(-22,17,-10)` / `(25,-17,-10)` |
| 2 | 步数对不对 | 有序步骤是 **15 条** |
| 3 | 顺序对不对 | 先 UAV-01 五行 → UAV-02 五行 → UAV-03 五行 |
| 4 | 有没有越权 | 页面任何地方**不该**出现「已授权执行」 |

**四项都对，才点确认。**

**Step 6 — 点「确认开始 SITL」**

- 点击后，页面进入执行状态
- 「SITL 运行回执」区域开始出现进度

**Step 7 — 观察执行过程**

要盯的三处：

| 位置 | 看什么 | 正常表现 |
|---|---|---|
| 「SITL 运行回执」 | 已验证到达 | `0/3 → 1/3 → 2/3 → 3/3` |
| 页头 | 在线节点 | `3 / 3` |
| 三维页（另开 `http://localhost:5179/`） | 飞机位置和轨迹 | 依次起飞、飞往不同方向、返回、落到地面 |

**Step 8 — 记录结果**

执行结束后读回执：

```bash
# 从页面显示的计划 id 拿 plan_id
curl -sS "http://127.0.0.1:8765/api/plans/execution?plan_id=<plan_id>" | python3 -m json.tool
curl -sS http://127.0.0.1:8765/api/mission/progress | python3 -m json.tool
```

---

### C-L4-1 单机完整架次（UAV-01 前 4 步）

**判定：** `UAV-01-01-takeoff` ~ `UAV-01-04-goto` 四条回执全部 `result=pass`

---

### C-L4-2 落地判据（最容易失败的地方）

**判定条件（四条全满足）：**
1. `UAV-01-05-land` 的 `result == "pass"`
2. 落地 3D 误差 ≤ **0.40 m**
3. 落地后 `disarmed`
4. 地面样本 ≥3 且时间跨度 ≥0.5 s

**不通过时的典型原因：**

| 原因码 | 含义 | 处置 |
|---|---|---|
| `ground_reference_changed_or_stale` | 标定在飞行期间过期 | 见第二.3 门槛处置 |
| `landing_entry_outside_approval` | 降落进入点超出批准范围 | 查 goto 容差 |
| `landing_pad_completion_unverified` | 落地位置未确认 | 查精度 |

---

### C-L4-3 三机完成度

**判定：** `waypoints_reached = 3`，`waypoints_total = 3`

**注意：** 只有 `waypoint_role=arrival` 计分。回程 `transit` 到达不加分。

---

### C-L4-4 顺序正确

**判定方法：** 从步骤回执时间戳看
- UAV-01 的 `land` 时间 < UAV-02 的 `takeoff` 时间
- UAV-02 的 `land` 时间 < UAV-03 的 `takeoff` 时间

---

### C-L4-5 三机安全回位

**判定：** 三机全部 `armed=False`、在地面、`flight_mode=LOITER`

---

## 九、L5 通信降级验收（30 分钟）

### 9.0 ✅ 状态：已实测（2026-12-06）

| 项 | 状态 |
|---|---|
| 方案 | ✅ 本文 9.1（`tc qdisc ... netem loss 20%`） |
| 实测 | ✅ **已执行，共 3 组** |
| 证据 | `_ops/l5-ab2/`、`_ops/r6/` |

**实测结果：**

| 场景 | 版本 | 结果 |
|---|---|---|
| 单机 + 20% 丢包（对照） | 8483a0b（旧） | ❌ 起飞前被拒 `fleet_not_ready` / `fresh_disarmed_evidence_unavailable:UAV-02` |
| 单机 + 20% 丢包 | 725c68c（新） | ✅ **`completed` 5/5，76.6 秒**，独立 Gazebo 落台 0.0959 m |
| 三机串行 + 20% 丢包 | f6044e0（新） | ❌ **`takeoff_rejected_or_timeout`**，但飞机实际起飞到 9.78 m |

**结论：**

```
L5 在单机路径上通过。
L5 在三机串行路径上失败，且失败方式暴露了一个更严重的问题：
  超时回执被当成"没执行"，而飞机实际已经起飞。
```

**三机串行的失败细节见 TEST_OUTLINE 第 4 章缺陷 1。**

### 9.0.1 三机串行 + 丢包的实测回执（供复现）

```json
{
  "result": "failed",
  "failure_reason": "takeoff_rejected_or_timeout",
  "aborted_at_step": "UAV-01-01-takeoff",
  "step_outcomes": [],
  "elapsed_s": 10.2
}
```

**同时的实际状态：**
```
UAV-01: armed=true  mode=LOITER  alt=9.78 m
last_command_ack: MAV_CMD_COMPONENT_ARM_DISARM → MAV_RESULT_ACCEPTED
```

**这不是"飞起来后失联"，是"起飞确认丢了但飞机真的起来了"。**

---

**目的：验证「通信能力降到 80% 时，任务连续性和完成度仍保持」。**

### 9.1 降级方案

**只对 Runtime ↔ PX4 的 MAVLink 端口注入丢包，不影响 Gazebo 仿真内部链路。**

```bash
# 注入 20% 丢包到 14540/14541/14542（只影响 Runtime 收机上的 MAVLink）
sudo tc qdisc add dev lo root handle 1: prio bands 4
sudo tc qdisc add dev lo parent 1:4 handle 40: netem loss 20%
for p in 14540 14541 14542; do
  sudo tc filter add dev lo protocol ip parent 1:0 prio 4 \
    u32 match ip dport $p 0xffff flowid 1:4
done
```

**验证降级生效：**
```bash
tc -s qdisc show dev lo | grep -A2 netem
# 应该看到 loss 20%
```

**撤销降级：**
```bash
sudo tc qdisc del dev lo root
```

### 9.2 执行步骤

**Step 1 — 基线：先跑一遍正常 L4**

记录：`waypoints_reached`（记作 **基线完成度**）、总耗时、stale 次数

**Step 2 — 注入降级**

执行 9.1 的命令，确认 `tc -s qdisc` 显示 loss 20%

**Step 3 — 等 30 秒，确认降级下系统仍可用**

```bash
# 每 2 秒采样一次遥测，看 stale 情况
for i in $(seq 1 15); do
  curl -sS http://127.0.0.1:8765/api/telemetry/latest | python3 -c '
import json,sys
d=json.load(sys.stdin)
nodes=d.get("nodes") or []
stale=sum(1 for n in nodes if n.get("stale"))
print(f"fresh={d.get(\"fresh\")} nodes={len(nodes)} stale={stale}")'
  sleep 2
done
```

**预期：**
- `nodes=3`（三架都还在）
- `stale=0` 或偶尔 1（20% 丢包下 PX4 heartbeat 2Hz，偶发丢帧是正常的）
- **不应该出现 `nodes<3`**（说明链路彻底断了）

**⚠️ 如果三机全部 stale 或消失，说明 20% 丢包已经超出 MAVLink 容忍度，要记录为「降级不可用」并降级幅度重定（例如 10%）。**

**Step 4 — 在降级状态下走完整 L4 流程**

重复 8.1 的页面操作（预览 → 确认 → 观察）

**Step 5 — 记录降级下的结果**

| 记录项 | 怎么读 |
|---|---|
| 降级完成度 | `/api/mission/progress` 的 `waypoints_reached` |
| 是否中止 | 执行回执的 `result` / `aborted_at_step` |
| stale 次数 | 观察期间统计 |
| 总耗时 | 执行回执的 `elapsed_s` |

**Step 6 — 撤掉降级，验证恢复**

```bash
sudo tc qdisc del dev lo root
```

**30 秒内**应恢复：
```bash
curl -sS http://127.0.0.1:8765/api/simulation/status | python3 -c '
import json,sys; d=json.load(sys.stdin); print(d.get("status"), d.get("evidence_fresh"))'
```
预期 `ready True`

### 9.3 判定

| # | 判定项 | 通过条件 |
|---|---|---|
| C1 | 基线完成度 | `3/3` |
| **C2** | **降级完成度** | **≥ 2/3** |
| **C3** | **任务连续性** | **计划不中止**（`result != "failed"`） |
| C4 | 降级量化 | 实测丢包 20%±3%；stale 次数记录在案 |
| C5 | 降级可恢复 | 撤销后 ≤30 s 恢复 `ready` |

**4 条中 5 条满足 = 通过。C2 和 C3 是核心，必须都满足。**

### 9.4 如果不通过，怎么写结论

**不能写"通过"。要写清：**
```
通信降级 20% 场景：降级完成度 X/3（目标 ≥2/3），任务 Y（中止/完成）。
观察到的现象：<stale 次数、日志里的原因码>
可能原因：<链路重传不足 / 超时阈值过紧 / 控制指令频率依赖>
建议：<降低降级幅度到 10% / 调超时 / 提高重传>
```

---

## 十、证据清单（每层都要留）

### L0
```
l0-main-sha.txt          本地/远端 SHA
l0-test-output.txt       pytest 输出
l0-approval-sha.txt      批准文件 SHA256
```

### L1
```
l1-pytest.txt            各组件测试输出
```

### L2
```
l2-fake-test.txt         Fake 集成测试输出
l2-15-steps.json         15 步回执
```

### L3
```
l3-health.json           10 次健康采样
l3-calibration.json      8 次标定观察
l3-preview.json          15 步预览完整回包
l3-plan-vs-approval.json 计划 vs 批准对照
l3-expiry.json           过期拒绝回包
l3-telemetry.json        三机未动
l3-console.png           页面截图（预览状态）
l3-twin.png              三维截图
```

### L4
```
l4-preview.json          飞行前预览
l4-execution.json        完整执行回执（15 条）
l4-mission.json          最终 mission progress
l4-telemetry-final.json  三机最终状态
l4-console.png           页面最终状态
l4-twin.png              三维轨迹
l4-timeline.json         时间线（确认→起飞→到达→落地）
```

### L5（降级）
```
l5-baseline.json         基线结果
l5-degrade-config.txt    tc 配置和验证输出
l5-telemetry-degraded.json  降级下遥测采样
l5-execution-degraded.json  降级下执行回执
l5-recovery.json         撤销后恢复验证
l5-compare.md            基线 vs 降级对比表
```

---

## 十一、报告模板

```markdown
# 三机 SITL 验收报告

- 日期：
- 代码版本：main @ <sha>
- 仿真 run_id：
- 执行 plan_id / run_id：
- 操作员：
- 门槛处置：<标定门槛 X m / goto 容差 Y m>（如放宽，写明依据）

## 结论

| 层 | 结果 | 备注 |
|---|---|---|
| L0 静态 | 通过/不通过 | |
| L1 组件 | 通过/不通过 | |
| L2 Fake | 通过/不通过 | |
| L3 只读真链路 | 通过/不通过 | |
| L4 真飞 | 通过/不通过 | |
| L5 通信降级 | 通过/不通过 | |

**整体结论：通过 / 部分通过 / 未通过**

## 指标实测

| 指标 | 目标 | 实测 | 结论 |
|---|---|---|---|
| M1 航点到达率 | 3/3 | | |
| M2 落地成功率 | ≤0.40 m | | |
| M3 零越权 | 全 false | | |
| M4 顺序正确 | 串行 | | |
| C1 基线完成度 | 3/3 | | |
| **C2 降级完成度** | **≥2/3** | | |
| **C3 任务连续性** | **不中止** | | |
| C5 降级可恢复 | ≤30 s | | |

## 失败项明细

（逐条：层/用例/期望/实测/原因码/证据文件）

## 口径声明

本次验收覆盖「三机分区飞抵 + 悬停 + 返回/降落」以及 20% 链路丢包下的鲁棒性。
不覆盖巡检、拍照、目标识别（无感知能力）；不覆盖打击/投放（契约不支持）。
```

---

## 十二、附录

### 附录 A：常见失败与处置对照表

| 现象 | 原因码 | 处置 |
|---|---|---|
| 预览 `blocked` + `sitl_mission_not_configured` | Runtime 没带 SITL 参数 | 检查启动参数 |
| 预览 `blocked` + `ground_reference_unavailable` | 标定没成功 | 等标定循环，或查 `--duration 3` |
| 预览 `blocked` + `simulation_approval_scene_mismatch` | 批准文件与实际场景不符 | 查 scene_id/map_version/world_sha256 |
| 预览 `blocked` + `fresh_simulation_health_required` | 健康证据不新鲜 | 查健康循环 |
| 健康 `gazebo_clock_slow` | RTF<0.2，多半核显 | 设 `MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA` |
| 健康 `system_ids_not_unique` | 少看到飞机 | 查 14540/14541/14542 绑定 |
| 标定 `fixed_translation_measurement_error` | 残差超 0.04m | 门槛问题，见第二.3 |
| 落地 `ground_reference_changed_or_stale` | 飞行中标定过期 | 门槛问题，见第二.3 |
| 落地 `landing_entry_outside_approval` | 降落进入点超范围 | 查 goto 容差 |

### 附录 B：GPU 渲染（离线部署必看）

**WSL2 里 NVIDIA 只提供计算驱动，OpenGL 走 WSLg 的 Mesa d3d12，默认可能选核显。**

**检查：**
```bash
glxinfo -B | grep 'OpenGL renderer'
```

**正确：** `D3D12 (NVIDIA GeForce RTX xxxx)`
**错误：** `D3D12 (Intel(R) UHD Graphics)` 或 `llvmpipe`

**修复：**
```bash
export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA
```

**离线环境（台式机 3080）部署后第一件事就是跑这条命令。** 有核显的机器大概率需要这个变量。

### 附录 C：15 步计划速查

| 机 | 到达点 (N, E, D) | 回程点 (N, E, D) |
|---|---|---|
| UAV-01 | (-22, 0, -10) | (0, 0, -10) |
| UAV-02 | (-22, 17, -10) | (0, 8, -10) |
| UAV-03 | (25, -17, -10) | (0, -8, -10) |

每机：`takeoff(10m) → goto(到达) → hold(5s) → goto(回程) → land`
