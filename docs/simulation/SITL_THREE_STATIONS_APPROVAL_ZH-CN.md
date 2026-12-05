# 三机分区飞抵的仿真批准 v1

本批准适用于 `simple_recon_v0_1` 的相机版隔离 SITL。计划依次执行 UAV-01、UAV-02、UAV-03 的起飞、飞抵、悬停、返回各自起降位上方、降落。Runtime 必须核对当次 run 的健康、标定和起降证据，上一架落地上锁后才允许下一架起飞。操作员在主控台确认当次预览后才可执行。

## 批准依据

批准由仿真侧根据固定场景、Gazebo 世界、算法候选和复核轨迹签发，绑定这组静态输入。它的 `execution_authorized` 恒为 `false`。`0790a860cc5447f498c9ec90a469c88b` 是复核前的停泊实测 run，记录在批准文件的 `validation.previous_parked_preflight`。每次执行由 Runtime 单独校验当次 run。

- 地图为 `simple_recon_v0_1-map-1`，坐标为公共 `scene_ned`，单位为米，`D=-10` 对应平坦地面上方 10 m。
- 世界哈希为 `sha256-lf-v1:3e6530038c11722d580b9a14a119c93bbedf210139a416b2d6e0efbd1bedf583`。
- 候选 `algo-sitl-three-47c7a87d30868eaf4d25` 来自算法提交 `902df44`，服务版本 `36768e1`，候选 LF SHA-256 为 `b064020ec0304d0849cdb8d28e1d19bd36dcf01c91dff3ad56f27716fad04463`。候选、世界、场景、机型清单和地面基准的完整输入路径与哈希记录在几何复核中。[算法候选](../../algorithm_lab/mission_llm_poc/examples/sitl_three_stations_v1/geometry-review.json) · [仿真几何复核](fixtures/sitl_three_stations_v1/simulation-candidate-review-v1.json)
- 飞抵点的名义机体中心距障碍物表面、禁飞区边界均至少 10 m。包含起降、飞抵和回程的名义折线均至少 5 m。距离是保守的水平投影净距。机体包络半径为 0.55 m，巡航允许的三维偏差上限为 2.0 m，起降水平偏差上限为 0.50 m。按这些条件计算，全程对 NFZ 和碰撞体的机体净距下界分别为 2.648 m 和 6.219 m。

| 节点 | 起降位 (N, E, D) | 飞抵点 (N, E, D) | 飞抵点距建筑 / NFZ (m) | 名义往返水平航段距建筑 / NFZ 最小值 (m) |
| --- | --- | --- | --- | --- |
| UAV-01 | (0, 0, 0) | (-22, 0, -10) | 34.00 / 28.53 | 12.00 / 9.14 |
| UAV-02 | (0, +8, 0) | (-22, +17, -10) | 36.77 / 27.76 | 13.00 / 5.20 |
| UAV-03 | (0, -8, 0) | (+25, -17, -10) | 15.65 / 25.89 | 8.77 / 15.32 |

任务区最近实体障碍 `building-001` 高 10 m，场景碰撞盒为 `N=[12,18]`、`E=[-3,3]`、`D=[-10,0]`。`nfz-001` 以 `(10,10)` 为中心，半径 5 m，限高 0–20 m，为任务硬约束。世界中的禁飞区、演示标记、起降标记仅有视觉形状。城市场景另有 12 个碰撞盒，均已纳入复核，离本地任务区更远。起降接触面为 `ground_plane`。覆盖统计矩形只用作本次局部复核边界。

## 从干净 checkout 校验与导出

在 WSL 仓库根目录执行。验证器使用已提交的批准、几何复核及其固定输入，逐个比对哈希，核对算法顺序和完整路线，重算端点及各阶段线段对 NFZ 与全部已复核碰撞盒的净距。通过后输出批准的确切字节，发布文件设为只读。每次启动使用同一份导出文件，校验失败时停止配置。

```bash
verify=simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py
approval_dir="$(mktemp -d)" &&
  approval_file="$(python3 -B "$verify" --output "$approval_dir/simulation-safety-approval-v1.json")" &&
  python3 -B "$verify" --verify-file "$approval_file"
```

输出的 SHA-256 为 `b5337e724754fc65149334feb5ea21cc23309000a4ce56b9ca960f2038131de4`。Windows checkout 的 CRLF 在读入时规范成 LF，导出后任意字节变化均会使复验失败。校验器只导出本版仿真签发的批准。改世界、候选、路线或阈值需要仿真侧重新复核和签发，运维流程应使用校验过的只读副本。Runtime 还会在审批和飞行守卫中比对预览时保存的批准文件摘要。[批准原件](fixtures/sitl_three_stations_v1/simulation-safety-approval-v1.json)

## 算法与 Runtime 使用同一文件

按三机运行手册启动相机版 Harness 和健康发布器，并启用固定平移续期。以下两个进程均从同一 checkout 启动。把 `approval_file` 的相同绝对路径传给两边，`run_id` 读当前受管理 Harness 状态。

```bash
PYTHONPATH="$PWD/algorithm_lab/mission_llm_poc/src" python3 -B -m uavswarm_llm_lab.sitl_three_stations_http \
  --scene "$PWD/scenarios/simple_recon_v0_1/scene.json" \
  --world "$PWD/scenarios/simple_recon_v0_1/worlds/simple_recon_v0_1.sdf" \
  --safety-file "$approval_file"
```

```bash
run_id="$(python3 -B -c 'from simulation.px4_gazebo.harness import read_state; print(read_state()["run_id"])')"
export UAV_RUNTIME_VEHICLE_CONFIG="$PWD/config/vehicles.sitl.json"
UAV_RUNTIME_DEMO_ENABLED=0 UAV_RUNTIME_LOCAL_MODEL_ENABLED=0 UAV_RUNTIME_TELEMETRY_ENABLED=1 \
  PYTHONPATH="$PWD/src" python3 -B -m uav_runtime.http.server \
  --vehicle-config "$UAV_RUNTIME_VEHICLE_CONFIG" --run-id "$run_id" \
  --sitl-planner-url http://127.0.0.1:18766/api/algorithm/sitl-preview \
  --sitl-safety-file "$approval_file"
```

Runtime 仍需新鲜的同 run 健康证据以及三架落地、上锁和可用的公共坐标。算法使用 Runtime 提交的现场上下文。复现预览时使用「三机分区飞抵，悬停后返回并降落。」，检查 `execution_authorized=false`、三个不同的飞抵航点和 15 个步骤。批准文件用于复现静态审查与当次预览，真实飞行验收以同一 run 的执行回执和独立位姿为准。[三机仿真运行手册](PX4_GAZEBO_3UAV_RUNBOOK_ZH-CN.md) · [Runtime 接口契约](../runtime_sitl_proposal_contract.md)

## v2 返台停稳与 UAV-01 单机试验

v2 沿用同一个算法候选、世界和几何复核。仅 LAND 前的最后一个返台 GOTO 携带位置容差 `0.30 m`、水平速度上限 `0.15 m/s`、垂直速度绝对值上限 `0.10 m/s` 和连续 `2 s` 的试验条件。下降入口水平偏差也收至 `0.30 m`，实际落台仍要求三维误差 ≤ `0.40 m`、落地且上锁。新版批准明确许可首架 UAV-01 的单机试验，UAV-02 和 UAV-03 在同一个管理 run 中保持停泊。批准仍为 `execution_authorized=false`。[v2 批准文件](fixtures/sitl_three_stations_v1/simulation-safety-approval-v2.json)

使用支持返台停稳试验的 Runtime 版本。分别把同一份 v2 导出文件传给算法的 `--safety-file` 和 Runtime 的 `--sitl-safety-file`。单机试验在 Runtime 启动参数增加 `--sitl-single-vehicle-trial UAV-01`，保留原三机配置、三机预检及人工确认。

```bash
verify=simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py
approval_dir="$(mktemp -d)" &&
  approval_file="$(python3 -B "$verify" --revision 2 --output "$approval_dir/simulation-safety-approval-v2.json")" &&
  python3 -B "$verify" --revision 2 --verify-file "$approval_file"
```

启动 Harness 时使用 `UAV_SIM_NO_AUTOCALIB=1`，保留自动健康发布。试验的采样进程从启动到收尾保持同一个固定平移，缩短两轮采样间的等待来覆盖返台悬停。每批按最大残差 `0.040 m` 验证，TTL 保持 `60 s`。`evidence.capture_window` 提供实际采集起止时间，可核对这批采样是否发生在停稳之后。

```bash
python3 -B simulation/px4_gazebo/scripts/calibration_loop.py \
  --preserve-translation --duration 3 --interval 2
```

确认前，从同一 WSL 环境、同一 `UAV_SIM_RUNTIME_ROOT` 和 `GZ_PARTITION` 开独立 Gazebo 观察。`run_id` 使用当前受管理 run。为本次试验准备一个新的 `evidence_dir`，采样持续时间要覆盖人工确认、完整架次和最终停泊。

```bash
python3 -B simulation/px4_gazebo/scripts/observe_sitl_gazebo_poses.py \
  --runtime-root "$UAV_SIM_RUNTIME_ROOT" --run-id "$run_id" \
  --output "$evidence_dir/gazebo-poses.jsonl" --duration 240
```

### 本机人工确认单机试验

单机预览类型为 `sitl_single_vehicle_return_trial`。现有主控台确认按钮针对完整三机任务，单机试验由操作者直接使用同一个 Runtime 人工确认接口。先获取只读预览。

```bash
curl --noproxy '*' -fsS -H 'Content-Type: application/json' \
  --data '{"objective":"三机分区飞抵，悬停后返回并降落。"}' \
  http://127.0.0.1:8765/api/plans/preview -o "$evidence_dir/preview.json"
python3 -m json.tool "$evidence_dir/preview.json"
```

检查 `result=ready`、`execution_authorized=false`、`plan.single_vehicle_trial_node_id=UAV-01`、五条执行步骤均属 UAV-01，且 `simulation_run_id` 与当前观察的 run 一致。操作者同意后，手工写入 `approval.json`，填写这次回包的 `preview_id`、自己的 `operator_id` 和 `"decision":"approve"`，单独提交这一次确认。

```bash
curl --noproxy '*' -fsS -H 'Content-Type: application/json' \
  --data-binary "@$evidence_dir/approval.json" \
  http://127.0.0.1:8765/api/plans/execute -o "$evidence_dir/execution.json"
```

同一试验保存只读预览、人工确认、Runtime 执行回执和 Gazebo 位姿。GOTO 的停稳样本和 LAND 前的新样本均需有位置与速度证据。核对续期的采集窗口、同一个平移、结案时的有效性，并关联 Gazebo 同 run 的接地后样本。位姿文件记录每机到本台的三维误差与机间距。定位证据和实际落点分别判定。单机成功只记 UAV-01 试验 `1/1`，随后用新 run 按正式配置验收三机 L4。
