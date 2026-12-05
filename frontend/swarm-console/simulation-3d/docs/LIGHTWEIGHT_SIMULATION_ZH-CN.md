# 轻量可视化仿真

从主控台明确选择轻量仿真时，在独立 iframe 中打开三维的 `?mode=lightweight`。此模式只演示已绑定目标的本地轨迹，不是 Gazebo/PX4 SITL，不产生 Runtime 计划、授权、任务到达或实测轨迹。普通 LIVE、DEMO 和 SITL 预览使用原入口。

## 父页调用

主控台负责调用现有 `/api/planner/plan-mission`。只有明确未授权、成功解析且有合法正向绑定时，才按回包顺序传目标 ID；允许普通目标和演习目标，不允许仅定位参照、排除目标和未绑定目标。遇到追问或拒绝时保留原问题，不发送可播放数据；已有回放发 `payload: null` 清除。规则来源与模型来源照实显示。

三维发出 `uav-swarm/simulation-ready`（`mode: "lightweight"`）后，可信父页发送 `uav-swarm/lightweight-simulation`：

```json
{
  "version": "1.0",
  "execution_authorized": false,
  "replay_id": "unique-per-explicit-submission",
  "intent_source": "local_model",
  "scene_id": "simple_recon_v0_1",
  "map_version": "simple_recon_v0_1-map-1",
  "catalog_id": "simple_recon_v0_1-entities-v1",
  "target_ids": ["target-001"]
}
```

三维从既有实体目录取示意点，不消费父页传来的位置或自由文本。匹配目录、场景和地图版本后，本地播放垂直升高、依序经过、回到起点、下降；不进行路径规划或碰撞校验。一个 iframe 文档内重复发送同一 replay ID 不重置动画；用户可手动重播。无沟通时保持静止。

此模式不加载 Runtime 客户端、不接收 LIVE 快照、不包含飞行控件。地图轨迹只有画面语义。父页的规划请求与轻量 iframe 零 API 请求是两个边界；前者不会调用执行、动作或 MAVLink。

## 验证

在三维子应用目录执行 `npm test`、`npm run build`、`node tests/lightweight-browser.mjs`。浏览器探针拦截所有请求并分别核对桌面东北标记、窄屏西北区域、只作参照的对象拒绝、暂停与重复消息、结束位置和画布；不启动服务，也不代表实际模型推理或 SITL 验收。
