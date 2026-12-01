# PX4 / Gazebo 三机仿真运行手册

本轮坐标标定、证据有效期和 Runtime 集成操作以
[集成补充手册](PX4_GAZEBO_RUNTIME_INTEGRATION_ZH-CN.md) 为准。
历史验收记录不能证明当前版本通过。

## 1. 适用范围

本工作线只负责 PX4 SITL、Gazebo 场景、三机身份绑定、仿真健康证明、独立验收巡检和安全停止。

不负责：

- Agent / LLM 任务规划；
- Policy Gate 正式授权；
- Runtime Mission API；
- 前端或 Cesium 展示；
- 强化学习、动态任务分配或复杂编队控制。

确定性巡检脚本是短期 acceptance validator，不是第二套生产控制面。

## 2. 两种运行模式

### Standalone validation mode

```text
Patrol validator
  -> MAVLink
  -> PX4
  -> Gazebo
```

Runtime 必须停止。验证脚本独占 `14540/14541/14542`，用于证明三机底座自身能够真实飞行。

### Integrated mode

```text
Frontend / Agent
  -> Runtime
  -> Policy Gate
  -> Runtime MAVLink session
  -> PX4
  -> Gazebo
```

此模式下 Simulation 不发送 ARM、TAKEOFF、GOTO、RETURN_HOME 或 LAND，只提供生命周期、场景、identity binding、health 和 simulator evidence。

## 3. 权威配置和固定身份

仿真绑定权威来源：

```text
simulation/px4_gazebo/config/three_uav_sitl.json
```

Runtime 共享配置：

```text
config/vehicles.sitl.json
```

Harness 只读共享配置并校验漂移，不会自动覆盖。发现差异时返回 `shared_config_mismatch` 和 expected/actual JSON。

| node_id | PX4 instance | system_id | component_id | Gazebo model | Runtime/PX4 MAVLink endpoint | runtime dir |
| --- | ---: | ---: | ---: | --- | --- | --- |
| UAV-01 | 0 | 1 | 1 | `x500_0` | `udpin:127.0.0.1:14540` | `.runtime/px4_gazebo/UAV-01` |
| UAV-02 | 1 | 2 | 1 | `x500_1` | `udpin:127.0.0.1:14541` | `.runtime/px4_gazebo/UAV-02` |
| UAV-03 | 2 | 3 | 1 | `x500_2` | `udpin:127.0.0.1:14542` | `.runtime/px4_gazebo/UAV-03` |

三个 endpoint 同时承担遥测接收和受控命令发送，不应只称为 telemetry endpoint。

## 4. 坐标系

- Gazebo world：ENU / Z-up；
- 场景、障碍物、禁飞区、巡检航线和机间距离：共享 `scene_ned`；
- PX4 `LOCAL_POSITION_NED` 和 `SET_POSITION_TARGET_LOCAL_NED`：每机独立 `vehicle_local_ned`；
- 两个 NED frame 均为 `z_down`，本实现只支持轴对齐、原点不同；
- 相对起飞高度为起飞前 local z 减当前 local z，不等于公共高程或 AGL；
- Runtime / Cesium：消费 `scene_ned`，并结合唯一 WGS84 origin 转换。

设实测 local 原点平移为 `t_calibrated`，载具 yaw 不参与 NED 坐标变换：

```text
scene_ned = vehicle_local_ned + t_calibrated
vehicle_local_ned = scene_ned - t_calibrated
```

spawn 仅为初始布局，不代替实测 EKF 原点。非零 `frame_rotation_deg` 拒绝；
重启、EKF 原点或 reset counter 变化、Gazebo model ID 变化后必须重新标定。
早期未标定公式只适合几何单元测试，不能作为生产物理证据：

```text
vehicle_local_ned = scene_ned - vehicle_spawn_ned
scene_ned = vehicle_local_ned + vehicle_spawn_ned
```

公共任务航点只有在发送给对应 PX4 前才转换为 `vehicle_local_ned`。PX4 原始位置在做航点误差、障碍物、禁飞区、机间距离和报告计算前，必须先转换回 `scene_ned`。

位置转换：

```text
NED x (north) = ENU y (north)
NED y (east)  = ENU x (east)
NED z (down)  = -ENU z (up)
```

禁止把 Gazebo ENU 坐标原样发送给 PX4。

## 5. 环境准备

在 WSL 中执行：

```bash
cd ~/PX4-Autopilot
git rev-parse HEAD
gz sim --versions
test -x build/px4_sitl_default/bin/px4
python3 -c "import pymavlink"
```

如 PX4 binary 不存在：

```bash
cd ~/PX4-Autopilot
make px4_sitl
```

进入项目：

```bash
cd /mnt/d/2026UAVSwarm
```

可通过环境变量指定外部 PX4 checkout：

```bash
export PX4_AUTOPILOT_DIR=/path/to/PX4-Autopilot
```

## 6. 静态配置验证

```bash
python3 simulation/px4_gazebo/harness.py validate-config
python3 scripts/validate_scene.py scenarios/simple_recon_v0_1/scene.json --pretty
gz sdf -k scenarios/simple_recon_v0_1/worlds/simple_recon_v0_1.sdf
```

配置验证包含：

- node、instance、system_id、model、endpoint、runtime dir 唯一；
- endpoint 固定为 `14540/14541/14542`；
- manifest 与 scene spawn 一致；
- `config/vehicles.sitl.json` 只读一致性检查；
- NED 到 Gazebo ENU 的显式转换。

## 7. 一键启动

Headless：

```bash
bash simulation/px4_gazebo/scripts/start_three_uav.sh --headless
```

GUI：

```bash
bash simulation/px4_gazebo/scripts/start_three_uav.sh --gui
```

### 相机版（`x500_mono_cam`）

上面两条用的是**默认 manifest** `three_uav_sitl.json`，模型是 `x500_0/1/2` ——
**没有成像相机**。需要相机的验收要用另一份 manifest，并显式指定 GPU 适配器：

```bash
MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA \
  bash simulation/px4_gazebo/scripts/start_three_uav.sh --headless \
    --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json
```

**`MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA` 不能省。** 不加它 WSL 会挑到集显，
实时因子从 **0.839 掉到 0.175**（实测，见
[`MONO_CAM_3UAV_ACCEPTANCE_ZH-CN.md`](MONO_CAM_3UAV_ACCEPTANCE_ZH-CN.md)）。
该变量只作用于本次进程，不改系统设置。

| 配置 | 模型 | 相机 |
| --- | --- | --- |
| `three_uav_sitl.json`（默认） | `x500_0/1/2` | ❌ |
| `three_uav_mono_cam_sitl.json` | `x500_mono_cam_0/1/2` | ✅ 1280×960 RGB |

> **⚠️ `--config` 只在启动时生效**，不能热改。已经用默认版起来了就必须先停再起。
> 混淆的后果见第 14 节「`running_manifest_mismatch`」。

### 启动前自检

```bash
python3 simulation/px4_gazebo/harness.py preflight \
  --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json
```

它检查相机配置、状态所在的工作区，以及运行中的 manifest 是否匹配。预检和启停
共用仿真运行目录，默认是仓库下的 `.runtime/px4_gazebo`。设置
`UAV_SIM_RUNTIME_ROOT` 可指定其他目录，相对路径以仓库为基准。启停和采样时
应使用同一目录。如果 Windows 不能访问 WSL 软链接，预检返回
`harness_state_unreadable` 和非零退出码。此时可在 WSL 同一工作区运行预检。
`harness_state.status=missing` 表示未找到状态文件，运行 manifest 状态仍是未知。
其他工作区不可读时单独报告 `worktree_state_scan_incomplete`，并列出未检查的路径。

启动前 Harness 会拒绝：

- 非 Linux / WSL 环境；
- 缺少 PX4 binary、etc、world 或 manifest 对应的 Gazebo `model.sdf`；
- 旧状态文件与当前进程身份不一致；
- 外部 PX4 进程或其他 Gazebo world；
- PX4 本地绑定的 UDP 端口已被占用。Runtime 在 `14540–14542` 的接收 socket 可以保持打开。

启动成功不是完整健康证明，必须继续运行 health。

同一 worktree 的 start/stop 串行执行。对已经完整启动的三机，使用同一配置文件、
PX4 路径和启动模式重复执行 start 会提示当前 `run_id` 并成功返回。脚本核对
配置内容、world 文件、受管进程和三个模型。旧版状态缺少配置摘要时，先用原
worktree 停止后再用新版启动。更换 manifest、GUI 模式或 world 时先停止。

## 8. 持续健康检查

### 8.1 Standalone 模式

调用方：仿真验收人员。Runtime、QGroundControl、MAVProxy 和其他 receiver 必须停止。

```bash
python3 simulation/px4_gazebo/scripts/health_three_uav.py \
  --mode standalone \
  --stability-window 10 \
  --pretty
```

默认至少观察 10 秒连续 heartbeat。命令完成后才可启动 Runtime。

PASS 同时要求：

- 目标 world 存在；
- Gazebo `/world/<world>/clock` 至少两个样本且持续前进；
- `x500_0/x500_1/x500_2` 全部存在；
- 三个 PX4 state entry 均通过 PID/PGID/start-time/executable/cmdline/cwd/run_id 身份校验；
- 三个 endpoint 的 heartbeat 持续新鲜；
- 三个 endpoint 的 `LOCAL_POSITION_NED` 持续新鲜；
- observed system_id 分别为 1、2、3，且全局唯一；
- component_id 均为 1。

### 8.2 Integrated 模式

调用方：Runtime 或系统集成层。Runtime 已独占 `14540/14541/14542` 时，Simulation 不再打开、探测或绑定这些 MAVLink endpoint，只检查 Gazebo world、clock、models 和 Process Identity，并合并 Runtime 提供的节点 telemetry 状态。

Python 调用边界：

```python
collect_health(
    manifest,
    timeout_s=5.0,
    mode="integrated",
    runtime_telemetry=runtime_snapshot,
)
```

`start_three_uav.sh` 会在 harness 启动后分离运行 `health_loop.py`。
它按 `run_id` 绑定活动 manifest，使用运行目录里的 `health_loop.lock` 防止
重复发布。完成一次收集后按 **6 秒起始间隔**开启下一轮，包含上一轮探测的耗时。
Runtime 晚于仿真启动时自动等待，harness 停止或切换 run 时退出。
诊断 PID 位于 `health_loop.pid`，最新完整报告位于运行目录的
`health/latest.json`，日志默认为 `/tmp/uavswarm-health-loop.log`。
独立验证可设置 `UAV_SIM_NO_AUTOHEALTH=1`，日志可用 `UAV_SIM_HEALTH_LOG` 指定。

完整集成验收时，Runtime 使用当前 harness 的 `--run-id` 启动。发布器在探测
结束后从 `/api/simulation/runtime-telemetry` 读取最新节点状态，只向
`/api/simulation/evidence` 发布本轮证据。缺少 Runtime run 标识时，报告仍可提供
仿真局部健康，完整系统状态为未知。Runtime run 不一致时拒绝发布。

Integrated 仿真信封有效期 **15 秒**。以约 4.6 秒的现场探测和 6 秒周期为基准，
为探测抖动和发布留出余量。时间戳来自最后一帧 Gazebo 时钟样本，发布时扣除
已消耗的有效期，节点位置和心跳分别使用自己的新鲜度门槛。Runtime 状态页按
收到后经过的时间判断是否过期。`fresh_simulation_health_required` 还要求当前 run、
受管理进程身份和原始采样时间通过核对。静态场景批准和地面几何按版本绑定。

CLI 可按需读取 Runtime 导出的短期 JSON 快照：

```bash
python3 simulation/px4_gazebo/scripts/health_three_uav.py \
  --mode integrated \
  --runtime-telemetry /path/to/runtime-three-uav-telemetry.json \
  --pretty
```

Runtime telemetry 最小契约：

```json
{
  "contract_version": "1.0",
  "scene_id": "simple_recon_v0_1",
  "run_id": "<current harness run_id>",
  "source_timestamp": "<UTC producer sample timestamp>",
  "valid_for_ms": 5000,
  "vehicles": [
    {
      "node_id": "UAV-01",
      "system_id": 1,
      "component_id": 1,
      "endpoint": "udpin:127.0.0.1:14540",
      "heartbeat_timestamp": "<UTC heartbeat receive timestamp>",
      "position_timestamp": "<UTC LOCAL_POSITION_NED receive timestamp>",
      "heartbeat_fresh": true,
      "telemetry_fresh": true,
      "last_seen": "<UTC timestamp>",
      "reason": "ok"
    }
  ]
}
```

缺少任一节点、身份不符或 Runtime 标记 stale 时，integrated health fail closed。该模式不会调用 direct MAVLink probe。

### 8.3 统一输出

机器可读输出的稳定字段：

```json
{
  "simulator": "gazebo",
  "mode": "standalone",
  "status": "ready",
  "server_running": true,
  "clock_advancing": true,
  "world": "simple_recon_v0_1",
  "models": ["x500_0", "x500_1", "x500_2"],
  "vehicles": [
    {
      "node_id": "UAV-01",
      "system_id": 1,
      "component_id": 1,
      "endpoint": "udpin:127.0.0.1:14540",
      "heartbeat_fresh": true,
      "telemetry_fresh": true,
      "process_identity_valid": true,
      "last_seen": "<UTC timestamp>",
      "reason": "ok",
      "evidence": {}
    }
  ]
}
```

任一节点失败时命令退出码为 1，配置/依赖错误退出码为 2。

最新 health 证据同时写入：

```text
.runtime/px4_gazebo/health/latest.json
```

Runtime 负责人可将 integrated 结果接入 `/api/simulation/status`。Runtime 持有 endpoint 后不得运行 standalone health。

## 9. 旧隔离回归

新巡检完成后仍必须运行旧逐机隔离验证：

```bash
python3 simulation/px4_gazebo/scripts/validate_three_uav.py
```

流程按 UAV-01、UAV-02、UAV-03 逐机执行低高度 ARM/TAKEOFF/LAND，同时证明另外两机保持 disarmed 且接近地面。该命令不替代三机巡检。

## 10. 独立三机巡检

确认 Runtime、QGroundControl、MAVProxy 和其他 receiver 均已停止：

```bash
python3 simulation/px4_gazebo/scripts/patrol_three_uav.py --pretty
```

脚本在 health 前后都检查三个 endpoint。任何一个已被 receiver 占用时拒绝运行并返回：

```text
runtime_session_active:endpoint_in_use
```

固定航线来源：

```text
scenarios/simple_recon_v0_1/missions/three_uav_patrol_v0_1.json
```

| node_id | 通道 | 高度 | scene_ned y | 航点数 |
| --- | --- | ---: | ---: | ---: |
| UAV-01 | west | 8 m | -20 m | 3 |
| UAV-02 | central | 10 m | 0 m | 3 |
| UAV-03 | east | 12 m | 20 m | 3 |

执行顺序：

1. 完整三机 health；
2. UAV-01、02、03 顺序错峰 ARM；
3. UAV-01、02、03 顺序错峰 TAKEOFF；
4. 观察各自 85% 高度阈值；
5. 将 `scene_ned` 航点转换为各机 `vehicle_local_ned`，以 10 Hz 发送 `SET_POSITION_TARGET_LOCAL_NED` 并观察 OFFBOARD；
6. 按 UAV-01、02、03 顺序进入各自走廊，其他飞机持续悬停；
7. 完成走廊进入后，三条分离航线并发执行，每机至少 3 个巡检航点；
8. 每个航点要求 3D 误差不超过 2 m，并连续保持 5 个新遥测样本；
9. 监测全程三机最小空间距离；
10. UAV-01、02、03 顺序 LAND；
11. 每机确认连续低高度样本和 heartbeat disarmed；
12. 输出 ACK、最大高度、航点、最小间距和失败恢复证据。

由于原有起飞坪水平间距为 8 m，全程验收阈值为 7 m；巡检走廊间距为 20 m。配置加载时会静态检查顺序走廊进入阶段的全路径间距，真实飞行时仍由遥测监测最终判定。后续扩大起飞坪后可提高全程阈值。

## 11. 四模块集成运行

演示用的现场验收步骤、区域覆盖函数以及 Gazebo 与 Cesium 的坐标对照见
[2026-11-13 仿真交付记录](DEMO_READINESS_20261113_ZH-CN.md)。

推荐顺序：

```text
1. 启动 PX4/Gazebo Harness
2. 独立运行 standalone health，等待命令退出
3. 启动 Runtime，使 Runtime 独占三个 MAVLink endpoint
4. Runtime 将三机 telemetry 状态传给 integrated health
5. 启动主前端和 Cesium 前端
6. 所有动作经 Runtime -> Policy Gate -> MAVLink session
7. 先停止前端，再停止 Runtime
8. 最后停止 Harness
```

Integrated mode 不运行 `validate_three_uav.py` 或 `patrol_three_uav.py`，否则会争抢 endpoint。

健康 JSON 后续可由 Runtime 负责人接入 `/api/simulation/status`；Simulation 不直接修改 Runtime route。integrated health 只消费 Runtime 已持有会话产生的状态，不建立第二套 receiver。

## 12. 安全停止和残留检查

```bash
bash simulation/px4_gazebo/scripts/stop_three_uav.sh
```

状态文件：

```text
.runtime/px4_gazebo/harness_state.json
```

state v1.2 记录：

- 唯一 `run_id`；
- PID、PGID；
- `/proc/<pid>/stat` start time；
- executable、cmdline、cwd；
- world 名称；
- 本次运行需要释放的 UDP 端口。

停止流程：

1. 重新读取 `/proc` 并验证身份；
2. 身份匹配才发送 SIGTERM；
3. 超时后再次验证身份，仍匹配才发送 SIGKILL；
4. 等待 PX4 PID 和受管组内子进程退出。Gazebo server 若仍存活，只有在已记录
   且再次通过身份校验时才对该 PID 发送信号；
5. 验证目标 Gazebo world 消失；
6. 验证相关 UDP 端口可重新绑定；
7. 全部通过后删除 state 和 PID 文件。

身份不匹配返回 `stale_state` 或 `process_identity_mismatch`，不发送信号。残留未清理返回 `cleanup_incomplete` 并保留 state 供排查。

禁止使用：

```text
pkill -f px4
pkill -f gz
killall
```

## 13. 验收报告

所有真实验证 JSON 写入：

```text
.runtime/px4_gazebo/validation/
```

主要文件：

```text
three_uav_validation_<timestamp>.json
three_uav_patrol_<timestamp>.json
```

目录属于运行产物，不提交 Git。失败报告必须保留失败节点、阶段、原因和 recovery landing 结果。

## 14. 常见故障

### 端口冲突

症状：`endpoint_in_use`、`runtime_session_active` 或 preflight UDP port 错误。

处理：停止 Runtime、QGroundControl、MAVProxy 和旧验证脚本，再确认：

```bash
ss -lunp | grep -E '14540|14541|14542'
```

### UAV-02 单节点离线

依次检查：

```bash
cat .runtime/px4_gazebo/UAV-02/stdout.log
cat .runtime/px4_gazebo/UAV-02/stderr.log
cat .runtime/px4_gazebo/harness_state.json
ss -lunp | grep 14541
```

确认 instance=1、system_id=2、model=`x500_1`、endpoint=`14541`，不要复制 UAV-01 数据冒充 UAV-02。

### Gazebo model 不存在

```bash
gz model --list
gz topic -l | grep simple_recon_v0_1
```

检查 `PX4_GZ_MODEL_NAME`、instance 和对应 PX4 stderr。model 不齐时 health 必须失败。

### `--gui` 模式下 Gazebo 界面卡顿 / 窗口无响应（**WSL 环境实测**）

**症状**：带 `--gui` 启动后界面几乎不动，无人机与地面可见但拖不动视角。
`gz model --list` 仍能在 1 秒内返回，PX4 三台也照常运行。

**判定**：这是**渲染瓶颈，不是仿真故障**。仿真与飞控完全正常，不要因此重启或改配置。

**诊断**（2026-09-28 实测结论）：

```bash
ps -eo pid,pcpu,pmem,comm --sort=-pcpu | head -6
```

实测输出中 `gz sim -g`（GUI 守护进程）单独占到约 **95% 单核 CPU**，
而 `gz sim -s` 约 50%、每个 px4 约 20%。

**根因**：WSL 通过 Mesa 的 D3D12 后端渲染，而它选用的是**集成显卡**：

```bash
glxinfo -B | grep -i renderer        # 实测: D3D12 (Intel(R) UHD Graphics)
nvidia-smi --query-gpu=utilization.gpu --format=csv   # 实测: 0 %（独显完全闲置）
```

即使机器上有独立显卡也用不上：WSL 里只有 `libnvidia-ml`（监控）与
`libnvidia-encode`（编码），**没有用于 OpenGL 的 NVIDIA GL 库**。
主要开销在 OpenGL→D3D12 的**翻译**上，属于 CPU 侧，**换显卡不能解决**。

**处置**：

1. **验证与开发用 `--headless`**（`ops.sh start` 内部即用此模式），不依赖 GUI。
   物理世界里有什么，用 `gz model --list` 与 `gz model -m <name> -p` 核对即可。
2. 世界文件里已关闭 `<grid>` 与 `<shadows>` 以降低负担
   （见 `scenarios/simple_recon_v0_1/worlds/simple_recon_v0_1.sdf` 的注释，
   需要演示效果时改回）。
3. 把 Gazebo 窗口**最小化**即可停止渲染，PX4 不受影响。

### `stop` 之后 Gazebo 窗口仍留在屏幕上（**孤儿窗口，不是残留进程**）

**症状**：`ops.sh stop` 报告"仿真未运行 / 无残留进程 / 端口已释放"，
但屏幕上那个 "Gazebo Sim" 窗口还在，看起来像卡死。

**原因**：WSL 侧进程确实已经退出，但 **Windows 侧仍留有一个由 `msrdc.exe`
持有的窗口**（WSLg 的图形代理）。WSL 侧的检查看不到它，所以 `stop` 会如实
报告"没有残留进程"——两边说的都对，只是描述的不是同一件事。

**确认**（Windows PowerShell）：

```powershell
Get-Process | Where-Object { $_.MainWindowTitle -match 'Gazebo' } |
  Select-Object Id, ProcessName, MainWindowTitle
```

**处置**：

```bash
bash /mnt/d/2026UAVSwarm-worktrees/_ops/ops.sh cleanup
```

只关闭窗口标题匹配 Gazebo 的进程。**不要按进程名 `msrdc` 批量杀** ——
其它 Linux GUI 程序共用它，误杀会连带关掉它们的窗口。

### heartbeat stale

确认 endpoint 没有被其他 receiver 占用，并检查 PX4 MAVLink 输出端口。连续 10 秒证据不足时不要缩短判据伪造 PASS。

### telemetry stale

检查 `LOCAL_POSITION_NED` 是否持续输出、仿真时钟是否推进、PX4 estimator 是否正常。单次旧样本不算 ready。

### stop 返回 identity mismatch

不要手工改 PID 后重试。保存 state 和 `/proc/<pid>` 证据，确认 PID 是否被复用。只有人工确认进程归属后再处理残留。

### stop 返回 cleanup_incomplete

按停止结果中的 `live_group_member_pids`、world 和 PX4 本地端口核对残留。
在对接 Runtime 的重启验收中保留 Runtime 和它的接收端口：

```bash
gz topic -l | grep simple_recon_v0_1
ss -lunp | grep -E ':(1458[0-2]|1857[0-2]|1428[0-2]|1303[0-2])\b'
```

### `running_manifest_mismatch`（起的是默认版却以为在跑相机版）

`preflight` 报：

```
[error] running_manifest_mismatch
  本检查针对的是 …/three_uav_mono_cam_sitl.json，
  但当前实际在跑的是 …/three_uav_sitl.json
```

**含义**：世界里的模型是 `x500_0/1/2`（**无相机**），而调用方以为在跑相机版。

**为什么危险**：那个状态**表面完全正常** —— 端口对、`health` 可能 ready、
**飞机能飞**（TAKEOFF/GOTO/LAND 全正常）。**只有相机动作会失败**，所以它不会自己暴露。

**三个独立信号**（任一个命中即确认）：

```bash
gz model --list | grep x500        # 无相机: x500_0/1/2；相机版: x500_mono_cam_0/1/2
python3 simulation/px4_gazebo/harness.py preflight --config <相机 manifest>
# health 报 gazebo_models_missing
```

**解法**：`--config` 只在启动时生效，**必须先停再起**：

```bash
bash simulation/px4_gazebo/scripts/stop_three_uav.sh
for p in 14540 14541 14542; do ss -lunp | grep -q ":$p " && echo "$p 仍占用" || echo "$p 空闲"; done
MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA \
  bash simulation/px4_gazebo/scripts/start_three_uav.sh --headless \
    --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json
```

> 这条检查最初**只回答"你给我的这份配置有没有相机"**，不回答"现在实际跑的是哪一份"，
> 于是对一次无相机的运行会乐观地报 `camera.present=True`。现在它读 harness state 里的
> `manifest_path` 做显式比对 —— **不靠模型名反推**。

### `state_in_other_worktree`（标定读到过期证据）

`preflight` 报本仓库没有 harness state、而某个 worktree 里有。含义是仿真跑在了
**别的仓库**下（`harness.py` 的 `REPO_ROOT` 是它所在目录的上两级），而 Runtime 只认
`<repo>/.runtime/px4_gazebo/`。

**症状**：前端**能连上飞机**，但标定 `stale`、三维视图不显示载具、`goto` 被拒
（`coordinate_calibration_unavailable`）。

**解法**：从本仓库启动仿真；或让调用方把仓库根指向那个 worktree。

## 15. 测试

普通单元测试不连接本机 PX4：

```bash
python -m pytest \
  tests/unit/test_three_uav_harness.py \
  tests/unit/test_three_uav_health.py \
  tests/unit/test_three_uav_patrol.py \
  tests/unit/test_three_uav_validation_cleanup.py \
  -q
```

真实巡检测试必须显式 opt-in：

```bash
UAV_SIM_RUN_REAL_PATROL=1 \
python -m pytest tests/integration/test_three_uav_patrol_real.py \
  -m requires_px4_multi -q -s
```

未设置变量时应 skip，不得把 skip 写成真实 PASS。

## 三机飞抵联验的固定平移续期

三机飞抵预览所需的固定场景、航点约束、仿真批准、校验导出和双方启动参数见
[三机分区飞抵的仿真批准 v1](SITL_THREE_STATIONS_APPROVAL_ZH-CN.md)。

新 run 启动后确认三个模型在台、均落地上锁。Runtime 需支持同几何身份的
采样续期。启动 harness 时指定 `UAV_SIM_NO_AUTOCALIB=1`，由下面的进程
独占标定发布。初次预览前确认三台均有新鲜的公共坐标。

```bash
python3 simulation/px4_gazebo/scripts/calibration_loop.py \
  --runtime http://127.0.0.1:8765/api --preserve-translation --duration 3 --interval 10
```

每机首次发布前，连续两批采样必须支持同一个平移。首发被 Runtime 接纳后，
本 run 内保留该平移。新测量需要匹配
同一受管理世界、PX4 原点和进程以及 Gazebo 模型。Gazebo 位姿按仿真时间在
相邻两帧间插值，并记录对应两帧。每组配对反推的平移距固定值应在 0.04 m
以内。两机分配的误差预算合计 0.08 m，来自低空机间中心距预审留出的 0.10 m。

成功时更新采样版本和时间，保持原有 60 秒 TTL 及各项飞行判据。单机无法
重证时不更新该机，其他通过的节点仍可发布。到期或身份变化时由 Runtime
拒绝后续步骤。停泊复测和飞行中续期应分别记录。
