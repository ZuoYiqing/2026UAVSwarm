# 青岚市独立模型预览 v1

用于青岚市轻量演示，不是 LIVE Runtime、SITL 或飞行后端。独立进程只复用场景语义识别、本地模型校验和 v1.0 规划预览回包。它不加载车辆 Registry、不建 MAVLink 会话，也不保存执行计划、接收遥测或写入 LIVE 状态。

## 启动与唯一入口

在包含此模块的 checkout 内，由操作者启动；`--catalog-file` 指向三维负责人发布的同一份 `qinglan-city-entities-v1.json`，不要另抄一份坐标或标签。PowerShell 示例：

```powershell
$env:PYTHONPATH = (Resolve-Path 'src').Path
python -B -m uav_runtime.http.qinglan_preview_server --catalog-file '<三维发布的目录文件绝对路径>' --port 18767
```

只绑定 `127.0.0.1`，默认 `18767`，拒绝使用 LIVE 的 `8765`。主控台或独立三维页面只在青岚演示模式使用显式配置的城市端口；失败不能回落到 LIVE URL。浏览器来源限 `localhost` 或 `127.0.0.1` 的 `5178` / `5179`；模型地址和令牌只由本机服务端配置。已安装的本地模型可复用，不需要另启一个模型进程。沿用 `UAV_RUNTIME_LOCAL_MODEL_URL`、`UAV_RUNTIME_LOCAL_MODEL_ALIAS`、`UAV_RUNTIME_LOCAL_MODEL_TOKEN_FILE`、`UAV_RUNTIME_LOCAL_MODEL_TIMEOUT_S`；默认本机 `127.0.0.1:18116/v1`、`qwen3.5-4b-q4-lab`、18 秒。城市进程本身不启动模型。

```http
POST /api/planner/plan-mission
Content-Type: application/json

{"objective":"先核对园区跑道，再核对滨河体育场"}
```

请求只允许 `objective`（非空，最多 1000 字符；请求体最多 4096 字节）。不要发 `dry_run`、`mission_type`、`scene_id`、目录、模型配置或授权字段；服务内部恒为只读预览。其他业务路径（包括 `/api/plans/execute`、`/api/actions/*`、`/api/vehicle-snapshot`）均拒绝。浏览器的 `OPTIONS` 只允许预检此预览 POST。

## 取哪些字段

- 校对 `intent_resolution.catalog` 的 `scene_id="qinglan_city_v1"`、`map_version="qinglan-city-1"`、`catalog_id="qinglan-city-entities-v1"`，且顶层 `execution_authorized === false`。目录不匹配、旧模式回包或澄清时不驱动图标。
- 仅用 `intent_resolution.bindings.preview_only_targets` 的 `entity_id` 及数组顺序，从三维同版目录找地标。`targets` 恒为空；青岚河只能在参照／排除角色，不能标成目的地。`target_order_basis` 说明先后来自原话还是提及顺序。模板 `plan.steps` 不是城市航线，不能用于动画编排或执行。
- 真正采纳模型时，`intent_source="local_model"`、`model_diagnostics.adopted=true`；模型不在线或拒答时原样展示 `intent_source="rules"` 与 `fallback_reason`。目录外、仅参照等规则前置拒绝不调模型、不是降级。合法绑定只证明语义预览，不是飞行或巡检完成。
- 青岚入口不采纳丢掉原话明确参照或排除项的模型回答。`model_diagnostics` 保留原答与 `MODEL_EXPLICIT_ROLE_DROPPED`；如果重试仍不合格，返回 `rules / model_invalid_output`，不在模型答案上静默补字段。模型仍可决定合法的正向目标和顺序；LIVE 预览的采纳行为不变。

换模式后丢弃上一模式 in-flight 请求的回包；不要把青岚预览接进 LIVE 遥测、三维航迹回执、飞行计划或人工执行按钮。

## 验证口径

`tests/unit/test_qinglan_preview_server.py` 在禁止 sockets 的内存 HTTP 夹具里验证目录、模型采纳／规则降级、来源限制、请求形状以及零执行路由。模型替身不算真实推理。正式演示时另用已运行的本地模型验证采纳，并核对三维显示使用该回包的同版地标，而不是动画夹具。
