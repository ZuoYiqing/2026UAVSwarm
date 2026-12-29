# 青岚市多轮任务草稿：真实页面联验（2026-12-29）

## 范围与版本

Chrome 页面、独立 Runtime 草稿服务与本地 4B 的多轮采纳链路通过本次三个输入的检查。
该结论只适用于下列分支组合，不表示 main 已集成，也不是通用任务理解正确率、飞行或通信降级验收。

| 组件 | 分支 | 联验版本 |
|---|---|---|
| 主控台 | codex/frontend-task-memory-replay | 31792f35dac053aa49bfe2c7dbb3492f352ee5a5 |
| 算法源 | codex/algorithm-task-memory-preview | 8847edfad021a15d933fd016aa9b958fbcec115f |
| Runtime 与浏览器脚本 | codex/runtime-research | d2d4cb85340704512e5f53ecdb0f253a2f02f6c8 |

Runtime 使用分支内的固定算法副本。目录为 qinglan-city-entities-v1，规范化摘要
`74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956`。
测试入口和复现步骤见[青岚市预览契约](runtime_qinglan_preview_v1.md#独立浏览器联验)。
页面、草稿服务和模型分别只用本机 5178、18767、18116。先测模型不在的情况，再用单份
Qwen3.5-4B-Q4_K_M.gguf、llama-server b10964 CUDA 12.4（上下文 4096、并发 1、关闭思考模式）。
实推启动前可用内存 5244744 KiB、可用显存 5921 MiB；临时进程 PID 31976，健康检查及预热请求成功，
预热回答的模型别名为 qwen3.5-4b-q4-lab。结束后关闭本轮临时服务，三个端口均无监听。

## 同一会话的三轮实推组

| 页面原话 | 本轮裁定 | 实际草稿与采纳结果 |
|---|---|---|
| 先巡检测控塔，再核对滨河体育场。 | local_model，1000 ms，append [2,4] | 先显示候选，点击采纳才成为第 1 版：测控塔 → 滨河体育场 |
| 请将这两项目标顺序互换 | local_model，375 ms，swap [] | 不重述地点。页面并列展示第 1 版和反序建议；点击后第 2 版为滨河体育场 → 测控塔 |
| 只核对那个 | rules，REFERENCE_UNRESOLVED，无模型调用、无降级 | 追问“具体指哪个对象？请说出目录名称或明确序号。”，无提案，核对状态仍为第 2 版 |

前两轮时长是 Runtime 记录的模型调用时间，不是端到端网页延时。原答分别为
`{"edits":[{"op":"append","ids":[2,4]}]}` 和 `{"edits":[{"op":"swap","ids":[]}]}`。
第二句在仅规则路径不能解析。本次页面显示的原答与 HTTP 正文一致；能采纳模型提案不等于自动写入上下文。

## 模型不可用对照组

另开测试会话，启用同一双开关但本机无模型服务。第 1、3 句不变，第 2 句换成规则可解析的“顺序对调”。
前两轮尝试调用，分别耗时 2031、2030 ms，均返回 rules + model_unavailable，无模型原答；
同样显式采纳两次。第三轮是前置追问。两组第 2 句不同，不能作为同句准确率比较，也没有用不可用代替无效输出。

每组都是 open → preview → adopt → preview → adopt → preview → inspect → close，共 8 次实际 POST。
脚本自动操作独立测试草稿，未模拟接口回包；不是人工业务确认。每次均核对 HTTP 200、同一会话、
`execution_authorized=false` 和 `plan=null`。两组均无页面错误、无被拦截的额外写请求。
未启动 LIVE 或 SITL。记忆只在会话内有效，关闭不会保留为跨会话偏好或训练数据。

## 证据复核

本地证据根目录下各组均有 summary.json 和 turn-1.png 至 turn-3.png。截图及 turns 记录取自每轮预览后、
点击采纳前；采纳结果查 operations 修订序列及下一轮 before。脚本断言每次 adopt 回包的 confirmed 等于候选。
摘要不带 session_id 和 proposal_id；不提交本机模型、截图或会话原件。下表为原文件 SHA-256。

| 子目录 | summary.json | turn-2.png |
|---|---|---|
| runtime-multiturn-20261229-live2 | `351ac41eb8ac514769ce87325be9dd6238cdd78261b5f1b0286a0b003521e0fd` | `f184a22d312bca9828f6866ab8ebe1f1888eef2afe774f0b7528dce6bc37169f` |
| runtime-multiturn-20261229-fallback | `13447ab8aa54aa542320a84c55bf4b97d8f7c0af54fc70e52becbdcafbd32331` | `05e2de45b7e066d4c9620d639fdd0888b47f70d0b96c0f5da1a0580862476590` |
