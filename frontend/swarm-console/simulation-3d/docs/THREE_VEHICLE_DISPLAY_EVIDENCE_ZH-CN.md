# 三机分区飞抵：三维展示取证

本页只说明三维侧观测。分工和航点由算法提供；Runtime 校验并转换有序步骤；操作员在主控台确认。三维不生成计划、不作飞行安全判断，也不从位置接近或轨迹推断“已到达”。

## 从三维页面取证

在浏览器验收程序中选择三维 iframe，调用 `window.SwarmSimulationBridge.getTelemetryEvidence()` 并与同一画面的截图一并保存：

- `rendered_scene` 是当前三维场景身份。`accepted_snapshot` 是已消费快照的来源、场景、信封时间和前端接收时间；接收时间不代表位置采样时间。
- 每个载具分别报告当前用于渲染的 ENU 位置（米）、状态、历史航迹点数和绘制开关。迟到或陈旧报告的 `reported_spatial.sample_timestamp` 可能不同于冻结在画面上的点；它只说明回包声称的时间，不证明位置序列、到达或真实执行。
- `displayed_fresh` 仅指三维现有快照/场景规则判为新鲜；来源须另看 `accepted_snapshot.source`。夹具和 DEMO 不是真实 SITL。`telemetry_trail_draw_enabled` 也不代表该线段一定在视口内。
- 该入口不创建快照、不请求网络、不提供执行授权，不输出任务完成数或自己合成 `run_id`。如果尚未收到车辆快照，接受记录为 `null`；三个计划标记仍然不是三架载具。

## 联验时配对保存

1. 保存同一任务书、算法候选、Runtime 转出的计划/拒绝与来源标签。计划预览 `execution_authorized` 必须明确为 `false`。
2. 保存人工确认后的 Runtime 回执/进度原件，用 `plan_id`、`run_id`、`scene_id`、`map_version` 关联执行。地图只复用 Runtime 的有序计划点和实测快照，不合成从起点到航点的轨迹。
3. 显示 (3/3) 需要 Runtime 对该运行的三个不同航点各有到达证据。重复回执、失败或旧运行不增分。截图和三维读数不替代到达、悬停和返回/降落回执；不称“巡检完成”。

现有 `planPreview=fixture` 仍限测试桩。真实计划和逐航点到达接线等待 Runtime 与主控台确认同一份回包，不在本提交内。

## 离线复跑

在三维子项目内，安装锁定依赖后运行：

```powershell
node --test tests/inspection-observer.test.js
npm run build
node tests/plan-preview-browser.mjs
```

浏览器探针拦截所有请求、使用本地构建与夹具，不启动 Runtime 或 SITL。通过只证明显示与取证边界，不是三机真实导航成功证据。
