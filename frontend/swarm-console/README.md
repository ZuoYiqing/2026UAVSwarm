# 2026UAVSwarm Console Frontend

这是一个独立于 `src/uav_runtime/` 的前端原型，用于展示无人机集群三维数字孪生运行平台。

当前主控制台是零依赖静态 SPA，方便快速预览并避免影响 Python runtime。CesiumJS 三维场景保持在独立的 `simulation-3d/` 子项目中，二者通过稳定的数据契约集成。

## 运行

在仓库根目录执行：

```bash
python -m http.server 5178 --directory frontend/swarm-console
```

打开：

```text
http://localhost:5178/
```

`5178` 是前端静态页面端口。关闭服务时，在运行命令的终端按 `Ctrl+C`。

## 断联与恢复对账

完全离线时，直接在 Chrome 或 Edge 中打开 [distributed-lab.html](./distributed-lab.html)。拷贝到另一台电脑时，将同目录的 `distributed-lab.css`、`distributed-lab.js`、`distributed-lab-contract.js` 一并带上。这个页面单独运行，无需启动服务、模型或三维。

在已打开的主控台中，也可以点「任务规划 → 算法研究与回放 → 断联与恢复对账」。这会在当前标签页进入独立页面。主控台本身有 Runtime 探测，需要从打开浏览器起全程离线时请直接打开独立文件。用 HTTP 部署时请使用 localhost、127.0.0.1 或 HTTPS，以便浏览器校验单元标识。

1. 点「导入试验 JSON」，选择一份 UTF-8 编码的 `distributed-lab-v1` 记录，文件最大 8 MiB。每次只读一次试验，汇总索引 `matrix.json` 和任务记忆记录不适用。只接受 `isolated_fake`、`live=false`、`execution_authorized=false`。换文件、清空或导入失败都会移除上一份记录。
2. 从 0 到 12 秒共有 121 帧。拖动时间轴，或选中后用方向键每次移动 100 毫秒。「下一处变化」跳到连接、节点归属、释放、地面状态或独立核验有变化的帧。
3. 本地一栏保留实际持有者或最后释放者。地面 G 一栏只显示当时记录的节点、进度和连续序号。`unknown` 表示地面无法确定当前状态，不能据此判失败。即使地面已仲裁，新节点也可能还没收到交接消息。
4. 「看截止时刻」显示 6000 毫秒时掌握的信息。「看最终汇总」显示本地完成、最终核验、按期完成等统计。按期完成要求本地在截止前或截止时完成且最终核验通过。回看早期帧时隐藏全程汇总。

页面核对试验身份、连续帧和事件证据，只投影文件中的决定与评分。单元标识用于检查记录是否错放，不能认证发布者或替代生产者的完整重演。结果只适用于合成链路下的逻辑节点分拣实验，不能作为平台任务、真实通信或飞行验收依据。

在本目录运行 `npm run check` 和 `npm test`。浏览器回归使用本机已安装的 Playwright 和 Chrome。把环境变量 `UAVSWARM_LAB_SAMPLE` 指向生产者提供的 `partition-handoff.json`，同目录需有 `blackout-continue.json` 和 `all-blackout.json`，再运行 `node tests/distributed-lab.browser.mjs`。如需保存截图，设置 `UAVSWARM_LAB_EVIDENCE_DIR`。

## 任务态势与演示大屏

在左侧选择「总览驾驶舱」，再点右上角的「实时大屏」或「离线演习」。大屏顶部的「返回主控台」回到总览。

| 入口 | 数据来源 | 用途 |
| --- | --- | --- |
| `http://127.0.0.1:5178/` | Runtime 公共 API | 任务地图、关键指标、主时间轴与审计 |
| `http://127.0.0.1:5178/?mode=stage` | 内置离线脚本 | 三机分区、链路降级与接续、恢复与结果。约 60 秒播完，可暂停、按章节查看及从头播放 |
| `http://127.0.0.1:5178/?mode=stage&source=live` | Runtime 公共 API | 查看任务地图、关键指标、审计事件与三维态势。默认停在所选页，可开启自动轮播 |

离线演习同屏展示脚本里的任务地图、状态和事件，只需启动 5178 主控台。实时大屏的「三维态势」通过 5179 加载 Cesium，使用现有三维开发服务或 `ops/serve_3d_proxy.py`。

换到离线电脑时，将这一版本的 `frontend/swarm-console/` 和已构建的 `simulation-3d/dist/` 一起带过去。三维目录下的 `src/vehicle-contract.js` 也随主控台复制，供 LIVE 快照校验使用。从复制后的项目根目录开启两个终端：

```powershell
# 终端 1：主控台
python -m http.server 5178 --bind 127.0.0.1 --directory frontend/swarm-console

# 终端 2：三维态势（需要时启动）
python -m http.server 5179 --bind 127.0.0.1 --directory frontend/swarm-console/simulation-3d/dist
```

在离线电脑自己的浏览器打开上表地址。现场使用实时大屏时，另行启动 Runtime，并按现场部署方式提供 5179 的三维服务。浏览器窗口变窄时，主控台自动将三维、节点列表和遥测改为上下排列。

首屏的链路质量是 Runtime 上报的遥测接收新鲜度评分。任务地图分别显示已验证的航点完成度（已到达 / 总航点）和面积覆盖率（已覆盖面积 / 总面积）。缺少区域时，有同场景、同地图版本的新鲜共享坐标即可显示载具位置；区域、分工及覆盖率仍待上报。只有区域边界和面积汇总时，空间分布显示「覆盖未知」。目标发现和安全裕度缺少证据时显示等待或未知。

Runtime 提供 S7 的 `coverage.grid` 时，任务地图按 `scene_ned` 米绘制有覆盖记录的网格，并用 `coverage.polygon` 裁剪边缘。粗格内可能只有部分面积覆盖。面积覆盖率使用源网格累计面积。网格缺席时，可单独显示经校验的同图面积汇总。附带的网格无法校验，或上报的覆盖百分比与面积矛盾时，面积和网格同为未知。合法的空覆盖列表显示「已有观测，当前没有覆盖记录」。[仿真契约与示例](https://github.com/ZuoYiqing/2026UAVSwarm/pull/102)

时间轴读取 `/api/events?n=50`、`/api/policy/decisions?n=20`、`/api/actions/lifecycle?n=20` 和 `/api/replay?n=20`。点击记录查看原始 JSON。Policy Gate 可按载具和判定过滤，顶部裁决提示 2 秒后缩成徽章并支持关闭。

Runtime 启动时设置 `UAV_RUNTIME_DEMO_ENABLED=1` 并接入有可选载具的 Runtime 后，总览会显示独立的链路故障演习控件。详细配置和范围见 [Runtime 演示接口](../../docs/runtime_demo_readiness_v1.md)。

Runtime 支持时，主控台会读取 `/api/mission/progress` 和 `/api/demo/state`。显式启用 Runtime 演习后，可从首屏选中载具并发出 DEMO 注入或清除请求。注入分与实测分分别显示，模拟处置与分配记录标为 DEMO。默认 API 地址仍为 `http://127.0.0.1:8765/api`。

## 任务规划与本地回放

在「总览驾驶舱」可直接打开自然语言规划、青岚市演示、三维集群态势或多轮任务回放。「任务规划」按用途分成五个工作区。

| 工作区 | 点击后能看到什么 |
| --- | --- |
| 智能任务规划 | 按当前 Runtime 场景预览任务，查看识别来源、原答、目标、模板大纲或追问 |
| 多轮任务草稿 | 连接独立青岚市服务，逐轮核对建议、明确采纳上下文、查阅历史 |
| 青岚市轻量仿真 | 按城市地标顺序播放本地示意轨迹，期间暂停 Runtime 刷新 |
| 三机任务规划 | 核对算法分工和 Runtime 步骤，单独进行 SITL 人工确认 |
| 算法研究与回放 | 本地试推理、离线证据导入和多轮任务记忆回放 |

切换工作区时各自保留输入文字，清除未提交的计划预览与操作员输入。迟到的预览结果不能跳转到三维或覆盖新输入。已提交的 SITL 仍需核对原计划回执，有执行待核对时不能进入会暂停刷新的回放。

### 青岚市多轮任务草稿

从 `http://127.0.0.1:5178/` 打开「任务规划 → 多轮任务草稿」。此入口使用本机 18767 的独立青岚市服务，要求服务开启 `--enable-task-drafts`。需要模型时由服务端另开 `--draft-model`。规则版服务仍可用，模型是否被采用以每轮回包为准。

1. 点「新建会话」。核对第 0 版为空，输入「先巡检测控塔，再核对滨河体育场。」，点「生成草稿」。
2. 对照上版和建议，查看该轮识别来源、模型原答及降级原因。只有点「采纳为下一轮上下文」且服务确认后，左侧版本才更新。模型回答被采用也需要这一步。
3. 续说「顺序对调」，核对变化再采纳。再输入「只核对那个」，检查服务返回的追问和已采纳版本。新轮会替代未采纳建议，历史轮次仅供查看。
4. 等待超时、服务忙或切换工作区后，点「核对状态」读取当前会话。不会自动重发。结束时点「关闭会话」清空服务端记录和本页历史。直接刷新会丢失本页凭据，服务端按空闲期限清理。

会话只访问 `/api/research/task-drafts/{open,preview,adopt,inspect,close}`。凭据仅驻留在本页内存，通过本机请求体传递。草稿不转入单轮预览、三维演示或飞行执行。导入研究文件请使用下面的离线入口。

运行 `node tests/task-drafts.browser.mjs` 可用合成回包隔离验证分工边界、采纳、降级、追问与关闭。可设置 `UAVSWARM_DRAFT_EVIDENCE_DIR` 保存截图。该测试不调用模型。

### 多轮任务记忆回放

1. 点「总览驾驶舱 → 多轮任务回放」，或从「任务规划 → 算法研究与回放」进入。选择算法导出的青岚市 `task-memory-replay-v1` 文件，最大 512 KiB。导入时同时校验目录、未授权声明、轮次、版本、上下文和改动。
2. 模型原答记录可再选择对应的原始 `report.json`，最大 4 MiB。报告字节的 SHA-256 和本段的逐轮内容核对一致后，才显示评测标注。只有原话、上版上下文和标注相同的规则记录才能并排比较。核对仅说明文件相符，不证明预测正确。
3. 点击轮次、评分种类或「下个错误」，也可在回放区按左右方向键切换。原答实验中脚本可沿用错误预测。澄清或无效输出保留上版，缺少问句时明确标注。
4. 离开回放会清空已导入的数据。回放在浏览器本地完成，文件不会上传，也不会触发推理、计划生成或执行。

使用已安装的 Playwright 和 Chrome 运行 `node tests/planning-workspaces.browser.mjs` 可检查工作区切换、草稿隔离、迟到回包与只读边界。依赖默认从三维子项目解析，也可设置 `UAVSWARM_PLAYWRIGHT_ROOT`。此测试拦截全部请求，使用合成预览，不能用作实飞或模型验收。

## 青岚市轻量仿真

启动 5178 主控台、5179 青岚市三维页面和独立的青岚市只读预览进程。在「任务规划 → 青岚市轻量仿真」输入任务目标，点「生成三维演示」。主控台只向 `http://127.0.0.1:18767/api/planner/plan-mission` 提交原话。三维按青岚市回包的目标和顺序播放示意轨迹，并标注实际识别来源。目录不符或服务不可用时，规划页显示原因。需要澄清时，保留 Runtime 原追问。

三维图标和航迹在浏览器本地生成。预览授权始终为 `false`。「返回任务规划」清除本次回放，「退出轻量仿真」恢复常规主控台视图。

以「先巡检测控塔，再核对滨河体育场。」为例，城市预览返回两处地标后，原有 `MR-01` 在青岚市按顺序播放。普通「预览任务」和「预览三机分工」使用已配置的 LIVE Runtime。

运行 `node tests/lightweight-simulation.browser.mjs` 可用归档回包验证两句反向顺序和「巡检青岚河」的参照拒绝。设置 `UAVSWARM_TWIN_DIST`、`UAVSWARM_LIGHTWEIGHT_CAPTURE_DIR` 和 `UAVSWARM_LIGHTWEIGHT_EVIDENCE_DIR`，分别指定三维构建、包含生产者 `report.json` 与原始回包的目录、证据输出目录。

## SITL 三机分区飞抵

启动本轮隔离 SITL 与 Runtime 后，在「任务规划 → 三机任务规划」输入任务原话，点「预览三机分工」。主控台展示算法给出的分工顺序、Runtime 有序步骤及拒绝原因。点「查看三维集群态势」可看计划航点。计划图层随预览到期清除，载具轨迹读取三维收到的遥测。

仅当本机 Runtime 返回未到期的预览，且当前仿真证据与该计划匹配时，填入操作员 ID 后可点「确认开始 SITL」。确认请求交给 Runtime 复核。提交连接超时后，主控台继续读取原计划回执。页面刷新恢复读取状态。

运行回执、场景、地图、仿真运行和执行运行身份一致时，才展示本次到达计数。每个到达点需要对应一条 Runtime 已验证的证据。落地和解除武装单独展示，回程途经点不计入三处任务到达。

Chrome 拦截回归可用 `UAVSWARM_SITL_PREVIEW_CAPTURE` 指定 Runtime 导出的禁网 Fake 回包。脚本验证三维预览显示、明确点按后的提交体及同次只读回执。设置 `UAVSWARM_SITL_PREVIEW_EVIDENCE_DIR` 可保存截图。该回归的画面和回执是测试证据。

## 设备巡检的离线验收

| 阶段 | 输入与显示 |
| --- | --- |
| Runtime 模板预览 | 把任务原话以 `dry_run: true` 提交到 `/api/planner/plan-mission`。显示固定模板步骤和对应的预检回执。 |
| 可校验计划候选 | 等待算法提供已校验的场景版本、载具和航点。DOM 测试使用内存接口桩按任务原话返回导航候选，供操作员确认。 |
| 人工确认与执行 | 测试桩先展示候选航点，再由操作员填写 ID 并确认。提交体沿用 `{ plan, operator_id, decision: "approve" }`，Runtime 的准入、Policy 和动作生命周期保留在服务端验收中。 |
| Runtime 进度 | LIVE 首页和大屏消费 `GET /api/mission/progress` 的 `runtime_plan_executor` 记录。无任务、读取失败和缺少身份字段分别显示，旧进度停止显示。 |

进度关联使用 `mission_id = plan_id`、`run_id`、`scene_id` 和 `map_version`。Runtime 本地提交 `9398b10` 在执行回执提供与进度相同的 `run_id`。基线 `6a680fe` 的回执缺少该字段，规划页因此显示无法关联。航点百分比依照 Runtime 的已验证到达计数，覆盖率依照同场景同地图的覆盖样本。航点 100% 时仍按 Runtime 单独上报的执行状态展示。

在主控台目录运行 `node --test tests/mission-dashboard.test.js`。用例使用 [target-001 导航测试桩证据](tests/fixtures/equipment-inspection-lifecycle.json)。证据来自 `9398b10` 的 `test_plan_execution_progress_fake.py` 内存调度与假动作传输，使用仿真场景参考 `f6e5a1a`，并为覆盖试验显式配置区域 `three-uav-patrol-coverage-v1` 和 10 m 的夹具采样半径。证据包含完整运行、到达超时、未执行以及落地前航点全部到达的进度返回。普通浏览器入口提供模板预览和只读进度，执行控件仅由测试桩注入。

算法本地提交 `d752354` 已提供可复核的分工与航点候选，设备巡检中的 `OBSERVE` 在转换时明确受阻。导航测试桩的通过只证明导航、进度和失败显示。设备观测能力及其执行映射需由算法与 Runtime 共同确认，真实仿真验收还需同版本场景及当次有效标定。

### 三维只读计划预览

在注入测试桩的主控台里校验候选，再点「查看三维集群态势」。iframe 使用 `planPreview=fixture`，只接收该次校验通过的有序 `goto` 航点。子页以「计划预览 · 测试桩」标注。展示窗口为校验通过后的 60 秒，重载和遥测刷新沿用原截止时间。到期、撤销和候选替换清除计划层。

复跑组合验证时，由 `UAVSWARM_TWIN_DIST` 指定三维接收器的本地构建目录。主控台目录运行 `node tests/plan-preview.browser.mjs`。如果 Playwright 安装在另一份检出的三维目录，可用 `UAVSWARM_PLAYWRIGHT_ROOT` 指向该目录。使用本机已安装的 Edge 时，设 `UAVSWARM_BROWSER_CHANNEL=msedge`。测试使用 [同一导航夹具](tests/fixtures/equipment-inspection-lifecycle.json)，在浏览器内拦截所有请求和模拟 Runtime 的只读返回，无需启动 HTTP 服务。

## 页面

- 总览驾驶舱
- 任务规划
- 三维集群态势
- 单机详情
- Agent Runtime
- Policy Gate
- Skills 能力库
- Adapter / Backend
- 仿真中心
- 观察复核
- 澄清待办
- 硬件资产
- Audit / Replay
- 模型与知识
- 系统设置

Cesium 三维子项目需要单独启动：

```powershell
cd D:\2026UAVSwarm\frontend\swarm-console\simulation-3d
npm run dev
```

三维页面默认运行在 `http://127.0.0.1:5179/`。主控制台会将其作为 iframe 嵌入，并成为
`vehicle-snapshot` 的唯一轮询方和消息发送方。

## LIVE 数据接入

- `runtime-api.js` 是前端到 runtime HTTP 服务的唯一适配层。
- `app.js` 启动后轮询 Runtime snapshot、Registry、Telemetry、Agent、Simulation 和 Cesium vehicle snapshot。
- 载具列表由 `/api/vehicles`、`/api/telemetry/latest` 和 `/api/vehicle-snapshot` 合并，不再使用固定八机数组。
- 选择 UAV 后，Check Backend、正式起飞、Smoke Test 和受控降落请求携带该节点的 `node_id`、endpoint、`system_id` 和 `component_id`。
- 正式动作同时携带稳定的 `request_id`、`trace_id`、`idempotency_key` 和 `command_source=ground_station`；页面刷新后只通过 GET 查询原请求，绝不自动重发 POST。Runtime 重启丢失记录时显示结果未知，保留重复起飞锁；LAND 仍按节点和 Runtime 状态受控开放。
- 动作结果绑定发起时的节点。处理中切换节点只切换视图，不会把原节点结果写到新节点。
- Policy 放行、MAVLink ACK 接受、执行中和遥测确认成功分别显示，ACK 不等于飞行完成。
- Runtime 离线、节点未启用、遥测过期或 identity 缺失时，飞行动作保持禁用。
- `simulation-3d/` 通过严格来源的 `postMessage` 接收主控制台轮询到的完整快照。
- Agent、Policy、Skills、Audit / Replay 页面只展示后端已提供的数据，缺失指标显示为未提供，不生成成功率和延迟等假数据。

## Runtime API 配置

默认 API 地址：

```text
http://127.0.0.1:8765/api
```

`8765` 是 WSL/Python `uav_runtime_http_bridge` 的 HTTP 端口，不是前端页面端口，也不是 MAVLink 端口。`/api` 是该服务的固定路由前缀；各 PX4 SITL MAVLink endpoint 由 Runtime Registry 返回，前端不写死端口。

可在页面 `Adapter / Backend -> Runtime API 与传输端点 -> Runtime API Base URL` 中修改，配置会保存到浏览器 `localStorage`。

顶部状态栏显示：

- `Runtime API 连接中`：页面正在探测 `/api/health`。
- `Runtime API 已连接` 表示浏览器可访问 HTTP bridge。尚未收到遥测时，来源栏显示「已连接 · 等待遥测」。
- `Runtime API OFFLINE`：HTTP bridge 未启动、地址错误或请求超时。
- `LIVE` 表示 Runtime 已连接且遥测新鲜，按快照声明区分 PX4 SITL、一般仿真、物理设备和混合遥测。来源不明确时显示「已收到遥测 · 来源未标明」。演习和测试数据单独标注。
- `STALE` 表示遥测已过期或快照已失效。断开连接时显示「离线 · 未连接 Runtime」，并保留过期快照的 STALE 标识。
- `遥测状态 无数据` 表示当前没有可用遥测。

## 前端期望的后端接口

浏览器不能直接执行 `python -m uav_runtime.console.cli ...`，需要 WSL/Python 侧增加一个轻量 HTTP bridge。前端当前约定以下接口：

```text
GET  /api/health
POST /api/backend/check
POST /api/actions/takeoff
POST /api/actions/smoke-takeoff
POST /api/actions/land
GET  /api/actions/{action_id}
GET  /api/actions/lifecycle?n=20
POST /api/planner/plan-mission
GET  /api/replay?n=20
GET  /api/capabilities
GET  /api/events?n=50
GET  /api/actions/recent?n=20
GET  /api/policy/decisions?n=20
GET  /api/skills
GET  /api/vehicles
GET  /api/telemetry/latest
GET  /api/snapshot
GET  /api/vehicle-snapshot
GET  /api/agent/status
GET  /api/simulation/status
```

正式起飞请求示例：

```json
{
  "backend": "px4_sitl",
  "backend_mode": "sitl",
  "backend_enabled": true,
  "node_id": "UAV-02",
  "system_id": 2,
  "component_id": 1,
  "transport_endpoint": "udpin:127.0.0.1:14541",
  "altitude_m": 3,
  "command_timeout_ms": 10000,
  "observe_timeout_ms": 25000,
  "altitude_tolerance_m": 0.3,
  "stable_duration_ms": 1000,
  "request_id": "req-console-uav02-001",
  "trace_id": "trace-console-uav02-001",
  "idempotency_key": "console-uav02-takeoff-001",
  "command_source": "ground_station"
}
```

关键返回要求：

- `check-backend` 返回 `readiness` 或 `connect_probe.code`。
- 正式动作返回并持久化 Runtime lifecycle 1.1：`requested`、`policy_rejected`、`accepted`、`executing`、`succeeded`、`failed`、`timed_out`。
- `ack_evidence` 只表示命令阶段 ACK；`completion_evidence` 才是起飞稳定高度或降落落地且解除武装的完成依据。
- Smoke Test 保留兼容测试语义，可能按请求自动降落；人工“正式起飞”不会设置 `auto_land`。
- `replay` 返回最近审计事件数组。

## 当前已接入的按钮

- 从「任务规划 → 智能任务规划」点击「预览任务」，将原话作为 `objective` 提交到 `/api/planner/plan-mission`。Runtime 按活动场景目录识别目标，也支持调用方显式传入 `mission_type`。页面展示契约版本、意图识别、计划来源、降级原因和执行授权。成功时展示目标与约束、只读模板大纲及逐步预检，演习目标带有「仅预览，不可执行」标记。澄清和不支持的结果显示 Runtime 追问或原因码。默认等候上限为 20 秒，5 秒仍未收到完整回包时提示继续等待。可在主控台地址加 `?planTimeoutMs=30000` 将上限设为 30 秒。Runtime 提供 `model_diagnostics` 时，任务预览默认展开「模型原答」，展示各次模型回答、采纳状态和未采用原因。「核对顺序」使用 Runtime 回包中的顺序，区分原话明确先后和按提及顺序，并标记仅预览对象。
- 在「任务规划」或「三维集群态势」打开「算法研究与回放」，选择 32 米、22 米或 47 米题以填入原话，再点「本地试推理」，请求本机 Lab 的 `POST http://127.0.0.1:18118/lab/semantic-preview`。目前仅支持导出目录北侧首排东半幅的限定楼栋题。Lab 和模型需另行就绪，主控台从 `http://127.0.0.1:5178` 或 `http://localhost:5178` 打开。
  - 「检查 Lab」只读取 `/lab/semantic-preview/health`。`ready` 表示 Lab 可接收请求，`model_status: not_checked` 显示为「模型状态未检查」。
  - 实时结果显示原话、模型原始回复、算法结论和 Lab 上报耗时。沿用预览 schema 0.1，检查响应和预览的 `execution_authorized=false`，核对 `evidence_json` 的 UTF-8 SHA-256 及原话、模型回复和结论。原始证据可在「来源与限定条件」展开查看。
  - 实时、回放、导入各自标源。实时请求期间禁用重复提交，HTTP 错误、网络故障、25 秒超时或响应不符会清空旧实时结果并显示原因。用户可手动重试。前端只调用上述 Lab 回环地址，同屏复用现有三维 iframe。
- 进入「任务规划 → 算法研究与回放 → 离线算法证据 · 只读预览」，可加载规则样例、选择「模型实测回放（不触发推理）」或导入 `*.preview.json`。「三维集群态势」在三维窗下方的「算法研究与回放」里显示同一份证据，也可从那里切换。回放只读静态文件，试测者只需启动本页，不需要模型、Runtime 或三维服务。
  - 模型回放源于本地 Qwen3.5-0.8B 的三条录制响应：32 米题核对通过，22 米和目录范围内无 47 米匹配的两题被挡下。展开「来源与限定条件」可查看证据文件名、目录版本和 SHA-256；同目录的 `*.raw.json` 保留实际模型输入及原始响应。
  - 「并列澄清」「明确实体后的绑定」是离线规则样例，模型未运行。所有记录均使用 `simple_recon_v0_1 / simple_recon_v0_1-map-1` 的待审核物理导出目录；预览不标注实时地图，不生成航线或动作，也不构成执行授权。
- `Adapter / Backend -> Check Backend`：调用 `/api/backend/check`。
- `飞行控制与 Runtime -> 正式起飞`：调用 `/api/actions/takeoff`。
- `飞行控制与 Runtime -> Smoke Test`：调用 `/api/actions/smoke-takeoff`，与人工起飞明确分开。
- `飞行控制与 Runtime -> 受控降落`：调用 `/api/actions/land`；是否抢占空中动作以 Runtime 返回为准。
- `Audit / Replay -> 刷新事件`：调用 `/api/events?n=30`。

## 前端验证

```powershell
npm run check
npm test
```

`console-model.js` 是可独立测试的数据映射层，负责合并多机快照、判断动作权限和构造带
MAVLink identity 的请求。浏览器页面不直接连接 MAVLink、Gazebo Transport 或 DDS。

Runtime 已实现 `takeoff / goto / land / hold_position / return_home` 五种动作，并注册 `/api/actions/takeoff`（另有独立的 `/api/actions/smoke-takeoff`）、`/api/actions/goto`、`/api/actions/land`、`/api/actions/hold-position`、`/api/actions/return-home` 路由。

真实验证状态按项目负责人提供的记录分层列出（截至 2026-10-09；不含 fixture 测试）：

| 动作 | 真实验证状态 |
| --- | --- |
| `takeoff / land` | 三机巡逻验证通过 |
| `goto` | 已实测 |
| `hold_position`（别名 `hold`） | 已实测：`max_drift_m=0.054 m`，容差 `2.0 m`，`completion_state=stable_within_tolerance` |
| `return_home` | 后端已实现，尚未完成有效真飞验证；本次垂直起飞未离开 home，无法检验“距离缩小 ≥5 m”的判据 |

主控台本轮不新增 `GOTO/HOLD/RETURN_HOME` 按钮：`goto / hold_position` 已有实测记录，前端操作入口尚未接入；`return_home` 等有效真飞验收后再开放。页面仅在非 Smoke TAKEOFF 的 `completion_evidence` 确认稳定高度后显示“起飞时曾确认高度稳定”，不是持续保持证明，也不是当前所选节点已执行 HOLD 的证明；当前飞行状态以实时遥测为准。

本轮动作功能依赖 Runtime PR #76 的 lifecycle 1.1 契约；基线旧服务缺少该接口时禁用正式动作。
主控制台不修改坐标，校验三维子应用既有快照契约后原样转发。Runtime/Simulation 的场景标识即使一致，Cesium 实际加载地图仍需独立确认。

浏览器回归可单独运行 `npm run dev:fixture-runtime`，仅监听 `127.0.0.1:8876`。
将控制台 API 改为 `http://127.0.0.1:8876/api` 可测试状态；该服务完全不连接 PX4，测试完成必须恢复 `http://127.0.0.1:8765/api`。
该静态 SPA 没有构建步骤；`npm run check` 为语法检查。真实四模块验收结果与 fixture 测试必须分开记录。

接口失败时页面会显示明确的 OFFLINE、STALE 或 HTTP 错误状态。静态页面仍可浏览，但 Runtime API、动作生命周期接口或目标 PX4 Backend 未就绪时，正式动作会被禁用。
