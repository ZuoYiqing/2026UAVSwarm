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

Runtime 发 `{"contract_version":"1.0","objective": "...","context":{...}}`。context 含 `snapshot_id / scene_id / map_version / coordinate_frame:"scene_ned" / simulation_run_id / safety_evidence_id / world_sha256` 和 `fleet`（节点、公用坐标、armed 状态与样本序列来自 Runtime）。算法将本次身份变量原样带回 `proposal` 和 `context`，并在 context 加上 `waypoints:[{"waypoint_id":"...","position_m":{"north_m":...,"east_m":...,"down_m":...}}]`。响应外层 `{"proposal": {...}, "context": {...}}`。

`fleet[]`：`node_id`、`connected:true`、`stale:false`、`armed:false`、`landed:true`，以及 `spatial:{frame:"scene_ned",public_position_usable:true,position_m,sample_timestamp,position_sequence,position_epoch}`。这些字段是本次调用的各节点采样，不代表持续有效。

- `proposal.schema_version:"0.2"`，`candidate_id`，`mission_id`，`status:"proposed"`，`execution_authorized:false`，`execution_order:["<task_id>",...]`。`assignments[]` 三个唯一 `task_id` 和唯一 `node_id`。`execution_order` 是按任务整组串行顺序，**上一机收尾后才轮到下一机**；没有顺序不能按数组位置猜。可带语义说明 `reason_code`、`explanation`；无法生成时返回非 `proposed` 的状态和原因（运行时外层 `algorithm_rejected_proposal`，上游原因在 `detail.reason_code`）。
- 每组 `actions[]` 用对象显式表达：`{"action_type":"TAKEOFF","altitude_m":...}`、`{"action_type":"GOTO","waypoint_id":"...","waypoint_role":"arrival" | "transit"}`、`{"action_type":"HOLD","hold_s":...}`、`{"action_type":"LAND"}`。起飞高度是相对起飞基准，不是 NED `down_m`。每个 GOTO 恰好引用一个点，不自动分段。首版每机一处任务到达，紧接 HOLD，可有多段明确的去程或回程 transit，最后是返台 GOTO（transit）和独立 LAND。没有把 RTL ACK 当落地的做法。
- 老的 v0.1 离线候选没有显式全局顺序、动作参数和落地，不能送执行。算法可以根据任务和真实上下文拒绝，无需编造能飞的分工；Runtime 绝不调整分工、路径、时间或跳过不支持的步骤。

## 同一份安全证据：Simulation 到 Runtime

Simulation 发布本机文件，其他人不能替其签发。v1.0 字段：`contract_version:"1.0"`、`status:"approved"`、`execution_authorized:false`、`candidate_id`、`evidence_id`、`scene_id`、`map_version`、`coordinate_frame:"scene_ned"`、`world_sha256` 和 `world_sha256_scheme:"sha256-lf-v1"`。只通过几何复核的 `geometry_pass` 不被接纳。按实际执行顺序的 `routes[]` 每项含 `node_id / task_id / launch_position_m / launch_tolerance_m / landing_tolerance_m / steps[]`；步骤核对 Runtime 动作名、参数及 GOTO 的 `waypoint_id / waypoint_role`。完整批准文件的指纹保留在回执 `simulation_approval_sha256`。其他实验环境、独立巡逻和合成 fixture 的通过不能替代真实 Simulation 证据。

静态批准按 scene/map/world 绑定（不按健康信封 TTL 作废）；实际预览和**每架**起飞前仍要有同一活跃仿真 run 的新鲜 integrated health、标定、地面参考和三机同 run landed/disarmed、泊位 3D 误差 ≤0.40m（含刚完成的飞机）。`live_conditions` 定义上述泊位范围、LAND 入口水平误差（≤0.50m）与 AGL、本台三维及地面高度容差、最少新鲜地面样本/稳定时窗及位置样本年龄。LAND 入口必须有本轮返台 GOTO 的新样本与随后同 epoch 的台上方位置；通用 1m GOTO 到达不等于可以下降。3 个以上新鲜地面样本、稳定 ≥0.5s、落地且 disarm、位置在本机台证实后才允许新架次。Runtime 不替 Simulation 的独立连续轨迹、净空或最小机间距验收。既有 Policy Gate、动作互斥及完成判据不放宽。

标定 `calibration_version` 含采样时间，不是几何身份。动作期间仅接纳同仿真 run、同 PX4/Gazebo 原点与进程上下文、同会话 position epoch、同 scene/map 及**逐轴完全相同** NED 平移的新鲜重证。真实平移变化、换原点/地图/run、旧样本回放、过期及动作中变了又改回均不可替代原动作证据。Runtime 不修改标定 TTL，不将新测量的不同平移强行视作续期。

常见拒绝：`fresh_simulation_health_required`、`simulation_approval_invalid`、`simulation_run_changed`、`plan_not_approved_by_simulation`、`explicit_execution_order_required`、`complete_flight_sequence_required`、`sitl_reviewed_preview_required`、`landing_entry_outside_approval`、`verified_return_sample_required`、`landing_pad_completion_unverified`。不能把失败/超时自动改成批准重试。

待联合验收提供：Simulation 发布的批准文件和持续的 health/标定、算法受控入口、前端真实请求及人工确认、同一运行的逐步回执/到达样本/落地/截图/耗时。

禁网生产者夹具见 `tests/integration/test_sitl_mission_proposal_fake.py`。通过该文件的两个验收用例可在 pytest 的 basetemp 子目录获得 `producer-example.json`（同次候选、15 步、3/3、三条 LAND）和 `failed-and-retired-example.json`（失败和退役运行）。两份文件明确标为 synthetic/Fake，不能作为实飞报告。
