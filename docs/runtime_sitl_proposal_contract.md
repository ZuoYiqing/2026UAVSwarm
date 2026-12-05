# SITL 三机分区飞抵：Runtime 生产接口 v1.0

这条链只验证「三机分区飞抵 + 悬停 + 返回/降落」。它不表示巡检、拍照或识别成功。默认不启用，不支持真机。没有可信的 Simulation 安全证据、当前运行身份或完整算法决定时，拒绝，不补猜；此处的接口定义不代表真实联合验收已完成。

## 规划页到 Runtime

1. `POST /api/plans/preview`，JSON 仅传 `{"objective":"<任务原话>"}`。不影响原来的 `/api/planner/plan-mission` 模板预览。
2. 响应 `contract_version:"1.0"`、`result:"ready" | "blocked"`、`execution_authorized:false`、`plan_source:"algorithm" | "none"`、`candidate`、`plan`、`preview_id`、`snapshot_id`、`simulation_run_id`、`approval_expires_in_s`、`failure_reason`、`detail`。展示算法分工和 Runtime 有序步骤；拒绝时不生成可提交计划。不把这条算法链标成模型推理。就绪候选只在本 Runtime 进程、当前 run 内保存，默认确认有效期 300 秒；过期、重启、批准变化都不能执行旧候选。
3. 人工看完同一份步骤并明确确认后，发送 `POST /api/plans/execute`，仅传 `{"preview_id":"<Runtime 返回值>","operator_id":"<操作员标识>","decision":"approve"}`。可明确 `reject`。启用 SITL 联验后不能通过同一路径提交浏览器自造的 `plan`；未启用时既有 Plan IR 契约兼容不变。执行为现有全局串行链，失败停止，不自动改道或生成补偿操作。操作员字段不是登录认证；此接口仅供本机隔离 SITL 联验。
4. `GET /api/plans/execution?plan_id=<plan.plan_id>` 只读取回执，浏览器刷新、超时或断线不代表飞机停止，不要重发批准。未提交为 404，已提交为 200，可读到 running 或终态。相同确认的 POST 重复返回原执行（未完成为 202），不同决策/操作员为 409。回执与 `/api/mission/progress` 核对 `mission_id=plan_id`、执行 `run_id`、`simulation_run_id`、`scene_id`、`map_version`；不能用 Gazebo run 代替执行 run。

步骤仍为 Plan IR 的 `step_id / task_id / action_type / node_id / params`；GOTO 附带 `waypoint_id / waypoint_role`。**只有 `waypoint_role:"arrival"` 的三个独立点计入 3/3，回程 `transit` 不计分。** `waypoint_arrivals[]` 每条含当前运行身份、`status:"verified"`、`step_id / waypoint_id / node_id`、实测与目标 `position_m / target_position_m`（`frame:"scene_ned"`）、RX `position_epoch / position_sequence / sample_timestamp`、`action_id / request_id / trace_id`。失败清除当前得分和 verified 列表，原逐步回执仍可查；换仿真 run 后旧进度不可用。飞抵、落地不是一回事：本台稳定落地并 disarm 见同运行 LAND 步骤的 `evidence.sitl_landing`。三维仅展示，只画实际收到的遥测，不把快照信封时间当位置采样时间。

新接口只接受本机控制台的 JSON；三维 Origin 不能提交。启用专用模式时，独立的 TAKEOFF/GOTO/HOLD/RTL 等动作不可绕过确认；既有 LAND 留作操作员受控恢复。计划中止意味着后继步骤（包括尚未发出的 LAND）不再下发；不代表当前飞机已经停下。

## 上游：Runtime 调算法（只有预览调用）

Runtime 启动时通过 `--sitl-planner-url http://127.0.0.1:<algorithm-port>/api/algorithm/sitl-preview` 配置算法负责的本机 HTTP 入口、`--sitl-safety-file <本机 Simulation 批准文件>` 指定仿真审核结果。两项必须成对，并给 `--run-id <本次 Simulation run>`、使用有三机的隔离 SITL 配置和遥测。不能同时启用平台网关、单机排除、演习覆盖或模型仅预览模式。调用仅向配置好的 loopback 入口发 JSON，不从浏览器接收 URL、航点、Plan IR 或批准文件路径。

可选 `--sitl-single-vehicle-trial UAV-01` 只用于第一次单机复验。批准文件必须显式包含 `live_conditions.single_vehicle_trial_node_id:"UAV-01"`，且 UAV-01 必须已经是算法与仿真共同认可的第一架。Runtime 先比对完整三机计划，预览保留三个 `candidate.assignments`，但 `plan.steps` 只含获批的 UAV-01 架次。`plan.mission_type` 为 `sitl_single_vehicle_return_trial`，计划与执行回执携带 `single_vehicle_trial_node_id:"UAV-01"`。仍需三机同 run 的停泊证据、人工确认和逐步 Policy；不向 UAV-02/03 下发计划内动作。通过时计 **1/1**，不是三机 L4 的 **3/3**。此参数既不由网页选择，也不接受其他机号。现有三机页面不确认此单机计划类型；页面未单独适配时，由操作员审阅这五步后，通过同一只接收 `preview_id` 的本机 Runtime 确认接口显式确认。

Runtime 发 `{"contract_version":"1.0","objective": "...","context":{...}}`。context 含 `snapshot_id / scene_id / map_version / coordinate_frame:"scene_ned" / simulation_run_id / safety_evidence_id / world_sha256` 和 `fleet`（节点、公用坐标、armed 状态与样本序列来自 Runtime）。算法将本次身份变量原样带回 `proposal` 和 `context`，并在 context 加上 `waypoints:[{"waypoint_id":"...","position_m":{"north_m":...,"east_m":...,"down_m":...}}]`。响应外层 `{"proposal": {...}, "context": {...}}`。

`fleet[]`：`node_id`、`connected:true`、`stale:false`、`armed:false`、`landed:true`，以及 `spatial:{frame:"scene_ned",public_position_usable:true,position_m,sample_timestamp,position_sequence,position_epoch}`。这些字段是本次调用的各节点采样，不代表持续有效。

- `proposal.schema_version:"0.2"`，`candidate_id`，`mission_id`，`status:"proposed"`，`execution_authorized:false`，`execution_order:["<task_id>",...]`。`assignments[]` 三个唯一 `task_id` 和唯一 `node_id`。`execution_order` 是按任务整组串行顺序，**上一机收尾后才轮到下一机**；没有顺序不能按数组位置猜。可带语义说明 `reason_code`、`explanation`；无法生成时返回非 `proposed` 的状态和原因（运行时外层 `algorithm_rejected_proposal`，上游原因在 `detail.reason_code`）。
- 每组 `actions[]` 用对象显式表达：`{"action_type":"TAKEOFF","altitude_m":...}`、`{"action_type":"GOTO","waypoint_id":"...","waypoint_role":"arrival" | "transit"}`、`{"action_type":"HOLD","hold_s":...}`、`{"action_type":"LAND"}`。起飞高度是相对起飞基准，不是 NED `down_m`。每个 GOTO 恰好引用一个点，不自动分段。首版每机一处任务到达，紧接 HOLD，可有多段明确的去程或回程 transit，最后是返台 GOTO（transit）和独立 LAND。没有把 RTL ACK 当落地的做法。
- 老的 v0.1 离线候选没有显式全局顺序、动作参数和落地，不能送执行。算法可以根据任务和真实上下文拒绝，无需编造能飞的分工；Runtime 绝不调整分工、路径、时间或跳过不支持的步骤。

## 同一份安全证据：Simulation 到 Runtime

Simulation 发布本机文件，其他人不能替其签发。传输仍为 `contract_version:"1.0"`，需要显式 `approval_revision:2`；旧版批准或只通过几何复核的 `geometry_pass` 均不可用。其余字段为 `status:"approved"`、`execution_authorized:false`、`candidate_id / evidence_id / scene_id / map_version`、`coordinate_frame:"scene_ned"`、`world_sha256 / world_sha256_scheme:"sha256-lf-v1"`。按实际执行顺序的 `routes[]` 含 `node_id / task_id / launch_position_m / launch_tolerance_m / landing_tolerance_m / steps[]`；Runtime 先逐步对账动作、坐标、参数和 `waypoint_id / waypoint_role`，再从批准文件向每机 LAND 前最后一个返台 `transit` GOTO 绑定 `arrival_tolerance_m:0.30`、`hold_s:2.0`、`max_horizontal_mps:0.15`、`max_vertical_mps:0.10`，并再次核对完整计划。缺参即拒绝；返台误差上限不得大于 LAND 入口和落台完成门槛。其余 GOTO（含通用接口）不启用这组速度判据。完整批准文件的指纹保留在回执 `simulation_approval_sha256`。

静态批准按 scene/map/world 绑定（不按健康信封 TTL 作废）；实际预览和**每架**起飞前仍要有同一活跃仿真 run 的新鲜 integrated health、标定、地面参考和三机同 run landed/disarmed、泊位 3D 误差 ≤0.40m（含刚完成的飞机）。`live_conditions` 定义上述泊位范围、LAND 入口水平误差（≤0.30m）与 AGL、本台三维及地面高度容差、最少新鲜地面样本/稳定时窗及位置样本年龄。

返台 GOTO 使用同一 `LOCAL_POSITION_NED` 帧里的位置和 `vx / vy / vz`，速度缺失或非有限时不按零处理。连续 2 秒须同时符合位置、水平速度和绝对垂直速度限制；超限或样本间隔超过 0.5 秒重新计时。恢复到 `AUTO_LOITER` 后，计划内 LAND 至多等 2 秒取得严格晚于模式恢复游标的同 run/epoch 位速样本，再核对台上方位置和速度；位置漂移与速度超限分别报告 `landing_entry_position_drift`、`landing_entry_not_settled`。不改操作员独立 LAND 的受控恢复入口。

LAND 下发前还要在恢复悬停后取得新的同几何标定。Runtime 最多等 20 秒（含等待新位速样本），要求 `evidence.capture_window.started_at / finished_at` 为带时区的采集时间，整个窗口落在这次已确认的悬停内，且标定至少剩 56 秒有效期（LAND 默认命令、两路证据流各 10 秒，观测 25 秒，余量 1 秒）。证据不够则拒绝执行该步，不自动补动作。成功回执的 `evidence.sitl_landing.entry` 保留位置、速度、恢复游标以及实际接纳的标定版本、源时间、采集窗口和剩余时长。落台仍需新鲜 landed/disarmed、地面与 ≤0.40m 三维误差，至少 3 个新样本稳定 ≥0.5 秒，然后才允许下一架次。Runtime 不替代 Simulation 的独立实测落点、净空或机间距验收。

标定 `calibration_version` 含采样时间，不是几何身份。动作期间仅接纳同仿真 run、同 PX4/Gazebo 原点与进程上下文、同会话 position epoch、同 scene/map 及**逐轴完全相同** NED 平移的新鲜重证。真实平移变化、换原点/地图/run、旧样本回放、过期及动作中变了又改回均不可替代原动作证据。Runtime 不修改标定 TTL，不将新测量的不同平移强行视作续期。

### simple_recon 单机第二轮

用仿真单独签发的单机批准和启动参数 `--sitl-single-vehicle-trial UAV-01`。新批准仍为 `approval_revision:2`，只将 UAV-01 返台 GOTO 的停稳半径收至 **0.15 m**（连续 2 秒及位速门槛不变），留出模式切换余量；`live_conditions.landing_entry_max_return_3d_error_m:0.30` 单独规定恢复悬停后 LAND 入口三维上限，水平仍不超过 **0.30 m**。旧批准未提供这个字段时沿用旧双用途判据；新的单机批准不能用于三机执行。普通 GOTO 的默认容差和 **0.40 m** 落台三维上限均不变。

如果只有停泊队友的标定过期，单机 LAND 前可在**原有 20 秒窗口内**被动等它续期。期间仍检查同 run、身份、会话 epoch、实时位姿、停泊队友 landed/disarmed 和 UAV-01 的入口状态；不用队友的过期平移验证泊位。发 LAND 之前，必须重新通过三机当前标定及泊位检查，且 UAV-01 的悬停重证仍有 **56 秒**以上有效期。等不到会返回节点及等待时长，不下发该步。

UAV-01 从起飞前至 LAND 结案必须保持同一连续标定区间。Runtime 按来源时间和本地接收时间核对相邻有效期；迟到重发不能覆盖中断，几何或位置 epoch 变化也不能继承旧区间。区间中断报告 `sitl_calibration_continuity_broken`；当前无有效证据时仍拒绝。已过派发门禁的 LAND 无论后续成败都保留 `evidence.sitl_landing_entry` 和 `evidence.sitl_calibration_at_takeoff`，这两项不代表落台。只有成功核验时才有 `evidence.sitl_landing.calibration_at_completion`；它与起飞记录同 `simulation_run_id`、同 `segment_id`，且仍有有效期。

本轮联验须在一个**新**的隔离仿真 run 内留档同一 Plan、五步回执和独立 `gazebo-poses.jsonl`；观察器应在人工确认之前已写入该 run 的首帧并持续覆盖到落地稳定。五步通过、标定连续、独立位姿确认台心三维误差 ≤0.40 m 三项缺一不可。旧 run、回执 ACK 或分别运行取得的材料不能补分。

常见拒绝：`fresh_simulation_health_required`、`simulation_approval_invalid`、`simulation_approval_revision_required`、`simulation_run_changed`、`plan_not_approved_by_simulation`、`return_settling_parameters_required`、`invalid_return_settling_parameters`、`sitl_reviewed_preview_required`、`sitl_single_vehicle_trial_not_approved`、`landing_entry_not_settled`、`landing_entry_position_drift`、`landing_entry_outside_approval`、`landing_calibration_renewal_unavailable`、`verified_return_sample_required`、`landing_pad_completion_unverified`。不能把失败/超时自动改成批准重试。

待联合验收提供：Simulation 发布的批准文件和持续的 health/标定、算法受控入口、前端真实请求及人工确认、同一运行的逐步回执/到达样本/落地/截图/耗时。

禁网生产者夹具见 `tests/integration/test_sitl_mission_proposal_fake.py`。通过该文件的两个验收用例可在 pytest 的 basetemp 子目录获得 `producer-example.json`（同次候选、15 步、3/3、三条 LAND）和 `failed-and-retired-example.json`（失败和退役运行）。两份文件明确标为 synthetic/Fake，不能作为实飞报告。
