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

确认前在同一 WSL 发行版、用户和 checkout 启动独立 Gazebo 观察。若启动仿真使用了自定义 `UAV_SIM_RUNTIME_ROOT`，观察终端也使用该设置。观察器按 Harness 规则取状态目录，从 `harness_state.json` 固定当前 run，读取已核验 Gazebo 进程的传输设置。采样应覆盖人工确认、完整架次和最终停泊。

```bash
evidence_dir="$(mktemp -d -t uav01-trial.XXXXXX)"
printf 'Gazebo evidence: %s\n' "$evidence_dir"
python3 -B simulation/px4_gazebo/scripts/observe_sitl_gazebo_poses.py \
  --output "$evidence_dir/gazebo-poses.jsonl" --duration 240
```

核对首行 `capture_start` 的 run、world 和批准 SHA-256，并等待第一条 `kind: "poses"`。结束时要求 `capture_end.status=recorded`。输出文件必须是新文件。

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

## 第二轮 UAV-01 联验

第二轮批准使用同一个算法候选、地图、世界与路径。UAV-01 的最终返台 GOTO 使用 `0.15 m` 停稳半径。水平速度上限 `0.15 m/s`、垂直速度绝对值上限 `0.10 m/s`、连续 `2 s` 保持。恢复到 `AUTO_LOITER` 后，LAND 入口仍单独复核水平与三维误差各 ≤ `0.30 m`，实际落台三维误差仍须 ≤ `0.40 m`。历史两次切换漂移约 `0.095 m`，收紧返台半径是待实飞验证的余量。轨迹、机间净距预算、落地与上锁条件沿用 v2。[第二轮批准](fixtures/sitl_three_stations_v1/simulation-safety-approval-uav01-round2.json)

在联验 checkout 根目录校验和导出。Runtime 须支持 `live_conditions.landing_entry_max_return_3d_error_m`，并以 `--sitl-single-vehicle-trial UAV-01` 启动。算法和 Runtime 使用同一导出文件，观察器选择同一个第二轮批准。v2 原件继续通过 `--revision 2` 导出。

```bash
verify=simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py
evidence_dir="$(mktemp -d -t uav01-round2.XXXXXX)"
approval_file="$(python3 -B "$verify" --uav01-round2 \
  --output "$evidence_dir/simulation-safety-approval-uav01-round2.json")" &&
  python3 -B "$verify" --uav01-round2 --verify-file "$approval_file"
```

输出摘要为 `1b2def89288e080c451e421f148e3023eb3cee1993d47fabe85a433b40e75f82`。沿用上文单机启停和人工确认步骤。替换观察命令的批准选项。

```bash
python3 -B simulation/px4_gazebo/scripts/observe_sitl_gazebo_poses.py \
  --uav01-round2 --output "$evidence_dir/gazebo-poses.jsonl" --duration 240
```

用支持第五轮契约的 Runtime 联验时，启用同一份批准下的固定平移发布器。启动 Harness 时设 `UAV_SIM_NO_AUTOCALIB=1`，确保此 run 只有一个标定发布进程。

```bash
python3 -B simulation/px4_gazebo/scripts/calibration_loop.py \
  --preserve-translation --uav01-round2-approval "$approval_file" --duration 3
```

通用标定采用 `60 s` 有效期、`35 s` 默认等待间隔。只有同时具备经校验的 UAV-01 单机批准、当前相机版 Harness 的同 run、同 scene/map/world、以及每轮最大残差 ≤ `0.040 m` 的固定平移，发布端才给对应节点声明最多 `300 s`。三台使用各自的固定平移，UAV-02/03 在该试验中保持停泊。标记位于 `evidence.fixed_translation.authorization`，包含 `scope: "sitl_uav01_round2"` 和批准文件字节的 `approval_sha256`。Runtime 使用同一批准校验并回传实际接收的有效期。健康证据使用独立的时效上限。

省略 `--interval` 时，三台已获确认且证据余量可覆盖下一次采样及 LAND 的 56 秒预算，才进入默认 `120 s` 等待。首次锚定及余量不足时每 `5 s` 重试。显式 `--interval` 指定采样间隔。短周期身份探测独立于续期，约每 8 秒核查已发布节点的 PX4 原点与进程、Gazebo 模型 ID。观察到实际变化时，向原标定端点发送同 run、保留原锚点身份的 `status: "unavailable"` 事件，并停止本进程向该节点续发该锚点。进程重启或试验重新确认须重建证据。取样超时、配对不足或残差超限只报告失败，其他通过的节点可续期。未观测到的变化不能从 TTL 或身份哈希推出。

停泊验证默认周期时，保留发布日志和同 run 的 `/api/vehicle-snapshot` 轮询。从三台均收到长 TTL 起，覆盖一次完整的 `120 s` 等待和三台新版本的确认。每机取源时间年龄与 Runtime 接收年龄的较大值，记录峰值和实际 TTL 减去该年龄的最小余量。标定连续性要求全段 `calibrated`、原点标识一致且余量 ≥ 56 秒。公共位置连续性另查 `public_position_usable`、遥测年龄及 `/api/simulation/status` 的 `all_enabled_px4_connected`，分别报告两项结论。停泊试验全程核对落地上锁与动作回执空列表。

联验仅接受同一个 run 中的三项证据。

- UAV-01 五步全部通过，返台与 LAND 入口分别符合上述判据。
- UAV-01 的标定从起飞覆盖至 LAND 结案，期间没有 `ground_reference_unavailable`。保存各机已发布样本的源时间、LAND 前剩余预算、返台与悬停窗口的样本版本关系和结案时的标定状态。
- 独立 `gazebo-poses.jsonl` 从起飞前连续覆盖到 LAND 后。至少 3 个接地后样本跨越 0.5 秒，Z 对地误差 ≤ 0.30 m、台心三维误差 ≤ 0.40 m，并与 Runtime 的落地上锁状态对账。另两架保持停泊。仅记录单机 `1/1`。

### 位姿归档

以单次架次作为正式捕获范围。保存原始 JSONL 和摘要，同时绑定仿真及 Runtime 提交、scene/map/world、批准 SHA-256、`simulation_run_id`、实际 plan/执行 ID 和起降时间。核对头尾的运行标识、相同的三机模型 ID、全部方案窗口均有位姿、最大墙钟采样间隔 ≤ 1.0 秒，以及 LAND 结案后满足台位和对地要求的连续样本。正式独立证据需要观察器的 `capture_end.status=recorded`，并与同次 Runtime 的完成回执及标定记录相符。

`invalid_capture` 保留原始判定、失败原因和文件 SHA-256。对其截取的架次窗口另有诊断记录，附原文件引用、run、plan、绝对起止时间、采样数和最大间隔、落台范围、筛选方式及用途。切片可定位断档发生在架次哪一阶段，也可提供带限定条件的独立测量，整份捕获的状态和验收结论由原证据保留。

### 三机新版批准的签发前置条件

当前第二轮批准仅供 UAV-01 单机试验。签发三机新版批准前，由仿真与 Runtime 一起核对以下事项。

1. Runtime 明确支持三机版批准及其生效范围。逐架核对同一世界、路径、台位、最新停稳位置/速度、模式恢复后的 LAND 派发前复核，以及从各自起飞到落台的标定连续性和结案证据。校验需要覆盖身份变化、过期、预算不足、队友不在台或未上锁，以及前一架未完成时的拒绝。
2. 仿真用正式候选和各机实际机型复核起降和全航段。逐机保留返台、下降、独立落台及另外两机停泊的证据，尤其补齐 UAV-02/03。每机最大标定残差 `0.040 m`、落台三维误差 `0.40 m` 与当前 `7.0 m` 最小中心距作为同一份净距复核依据。
3. 三机范围须具备自身的标定续期与下降预算验证。当前单机的长 TTL 标记和按同一版本继续下降的例外仅适用于该单机批准。真正的三机 L4 另按同一运行记录逐架执行、落地上锁、独立位姿及最小机间距。

### 单独预检观察器

在 WSL 已装好 PX4、相机机型和 Gazebo Python 绑定后，可在可用的仿真端口上从 checkout 根目录运行下列命令。它创建自有运行目录，记录停泊位姿并经受管理的停止入口清理。终端输出的第一行位姿记录可用于确认订阅成功。

```bash
(
  set -e
  scripts=simulation/px4_gazebo/scripts
  trial_dir="$(mktemp -d -t uav01-observer.XXXXXX)"
  export UAV_SIM_RUNTIME_ROOT="$trial_dir/px4_gazebo"
  export GZ_PARTITION="uav01-observer-${trial_dir##*/}"
  python3 -B "$scripts/observe_sitl_gazebo_poses.py" --self-test
  UAV_SIM_NO_AUTOHEALTH=1 UAV_SIM_NO_AUTOCALIB=1 \
    bash "$scripts/start_three_uav.sh" --headless \
    --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json
  trap 'bash "$scripts/stop_three_uav.sh"' EXIT
  python3 -B "$scripts/observe_sitl_gazebo_poses.py" \
    --uav01-round2 --output "$trial_dir/gazebo-poses.jsonl" --duration 12
  printf 'Gazebo evidence: %s\n' "$trial_dir"
  grep -m 1 '"kind":"poses"' "$trial_dir/gazebo-poses.jsonl"
)
```
