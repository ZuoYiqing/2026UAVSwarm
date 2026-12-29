# 青岚市独立模型预览 v1

用于青岚市轻量演示，不是 LIVE Runtime、SITL 或飞行后端。独立进程只复用场景语义识别、本地模型校验和 v1.0 规划预览回包。它不加载车辆 Registry、不建 MAVLink 会话，也不保存执行计划、接收遥测或写入 LIVE 状态。

## 启动与默认入口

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

## 可选的多轮草稿（R1）

在上面的命令末尾加 `--enable-task-drafts`。不启用时以下路径均为 404；不向 LIVE 转发。
只加此开关时仍使用固定规则，`intent_source=rules, model_called=false`。一次会话对应一份任务。
需要多轮本机模型时再加 `--draft-model`，两个开关都必须提供：

```powershell
$env:PYTHONPATH = (Resolve-Path 'src').Path
python -B -m uav_runtime.http.qinglan_preview_server --catalog-file frontend/swarm-console/simulation-3d/src/catalogs/qinglan-city-entities-v1.json --port 18767 --enable-task-drafts --draft-model
```

推理服务由操作者另外启动，复用上文配置。打开主控台的任务规划 → 多轮任务草稿，新建会话。
首句“先巡检测控塔，再核对滨河体育场。”，采纳后输入“请将这两项目标顺序互换”，检查已确认仍为原序，
新候选才是反序。再次明确采纳后，再输入“只核对那个”检查追问不增版。这里只是测试预期，不能预设模型一定答对。

顶层 `draft_model_enabled` 只说明配置，不是调用成功。规则先阻断无法确定的初始范围、硬角色和指代冲突；
可解析的任务以及规则不支持的后续表达（EDIT_UNRESOLVED）可交给模型。请求只有固定目录、上次用户采纳的
有序 t/r/x/only 和本轮原话，不传上一候选、规则答案、历史答卷或评分标签。采用算法 `delta_clarify_v5`
定义的 JSON edits；非法编号、改错对象、错误解除约束等整条拒绝。合法结果或明确的追问均可由模型提出，
不必复现规则的答案。仅支持有限中文表达，合法性校验不是语义正确率保证。

| 逐轮显示 | 判据 |
|---|---|
| 模型决定 | intent_source=local_model，model_called=true，model_adopted=true；可为 proposed 或 clarify，均不是用户采纳 |
| 输入门禁或仅规则模式 | rules，无尝试、无降级原因 |
| 模型忙、未启动或超时 | rules + model_unavailable；忙时未尝试。model_called 表示发起调用尝试，不保证服务收到或完成 |
| 模型输出不合格 | rules + model_invalid_output；保留 model_reason_code，不把规则结果冒充模型 |

另有 model_alias、model_latency_ms、raw_model_output（只取助手正文，截断、敏感内容遮盖）。
追问的 question 为程序问句，不是模型原答。单轮与多轮共享一个本机推理槽；同一会话忙时 409 draft_busy，
客户端稍后 inspect，不自动提交或重复采纳。推理默认预算 18 秒，页面应长于此；迟到的推理线程不能更新会话。

### 独立浏览器联验

已完成的两组实测见[多轮任务草稿联验记录](runtime_multiturn_joint_check_20261229.md)，含版本、逐轮结果和证据摘要。

配套分支：主控台 `codex/frontend-task-memory-replay@31792f3`、算法源
`codex/algorithm-task-memory-preview@8847edf`，Runtime 已包含固定副本，不加载其他工作区的 Python 包。
在主控台工作树用 `python -B -m http.server 5178 --bind 127.0.0.1 --directory frontend/swarm-console`
启动测试页面；另用本节双开关启动 18767。不要使用 LIVE 服务。Chrome 测试从 Runtime 工作树启动：

```powershell
$env:UAVSWARM_PLAYWRIGHT_ROOT = '<已安装 Playwright 的 simulation-3d 目录>'
node scripts/verify_research_drafts_browser.mjs '<新的证据目录>' model_unavailable
# 确认本机 4B 服务资源条件满足，按原配置单独启动并预热后，换一个空闲的输出路径：
node scripts/verify_research_drafts_browser.mjs '<另一个新的证据目录>' local_model
```

脚本不启动模型、页面和 Runtime。测试只新建临时草稿、逐轮点击预览和采纳、核对状态后关闭；
允许本机页面静态 GET 及五条草稿路径，拒绝其他请求，绝不代替用户操作真实任务。
输出逐轮截图和去掉会话/提案 ID 的 summary.json。退出成功才算对应分支通过：
降级组要求前两次尝试均不可用且由规则处理；实推组第二句特意用规则不支持的说法，
前两轮必须都是模型决定且目标顺序正确。共同的第三句要求歧义追问、无尝试、不增加修订。
运行时需另留模型进程和版本证据，不能拿本地代理或伪造模型当作真实推理。

本地 POST JSON、来源约束、请求大小同上。以下相对路径统一以 `/api/research/task-drafts/` 开头，字段严格匹配：

| 操作 | 请求 | 语义 |
|---|---|---|
| open | `{"catalog_sha256":"74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956"}` | 核对发布目录指纹，取得随机 session_id，revision=0。重开产生新会话 |
| preview | `{"session_id":"…","turn":1,"base_revision":0,"objective":"先巡检测控塔，再核对滨河体育场。"}` | 1–512 字，turn 连续；新轮撤销上一候选，追问无 proposal_id、已采纳内容不变 |
| adopt | `{"session_id":"…","base_revision":0,"proposal_id":"…","decision":"adopt_draft"}` | 仅采纳当前会话最后一个有效提案的内存原件，不接收客户端状态；revision +1 |
| inspect | `{"session_id":"…"}` | 超时后读取现状，先比对版本和 turn 再显示 |
| close | `{"session_id":"…"}` | 丢弃会话；不返回历史 |

成功返回 `schema=task-draft-v1, mode=research_draft, execution_authorized=false, plan=null`。
`confirmed` 是当前已采纳内容，`turns[]` 保留原话、来源、时间、before、candidate、proposed_changes、
after、reason_code、question 以及采纳状态。用 `after` 判断**实际**生效的变化，不用 proposed_changes。
`targets` 仅为目录内的有序意向，没有平台、轨迹或动作语义。示例续说“现在体育场优先，测控塔也保留。”
再说“不对，测控塔这次只用来定位，不用核对。”，逐轮采纳后仅有体育场，塔为参照且排除。
接着“剩下那个也看一下。”应为 clarify，revision 仍为 3。

最后一轮相同预览（尚未采纳）或相同采纳可重试，不重复记账；更旧、跳轮、跨会话或目录不一致返回 409。
会话上限 32（满 429），每份最多 64 轮，空闲 1800 秒失效（下次访问清理），关闭、重启或失效后 404。
仅本机进程内存，不跨进程共享、持久化或鉴别人类身份；调用方须在用户明确点选后才发 adopt。
会话 ID 是本机访问凭据，不放 URL。没有执行入口，也不将脚本采纳计入会话。

算法源为 `algorithm_lab/mission_llm_poc/src/uavswarm_llm_lab/`（上游提交 `8847edf`）。
`task_memory_model.py` 的原件 LF SHA-256 是 `b1cb590dafe5cbbac88e12b9a0e527f59a9088907b79dd75c05bbb34761a0768`，
只重定向一处相对导入到随库的任务记忆副本。`task_memory.py` 的原件
LF SHA-256 `1587c775f4615de14d3afd7c10bbee592dfdac18a9d512d055144cdc1ec64d21`。仅重定向一处导入至既有规则副本。
`test_research_drafts.py` 还原导入并校验各摘要和存在时的上游文件；变更须显式复审。目录指纹是全目录
`json.dumps(data, ensure_ascii=False, sort_keys=True, allow_nan=False)` 的 UTF-8 摘要，不是原始文件的字节摘要。

## 单轮预览取哪些字段

- 校对 `intent_resolution.catalog` 的 `scene_id="qinglan_city_v1"`、`map_version="qinglan-city-1"`、`catalog_id="qinglan-city-entities-v1"`，且顶层 `execution_authorized === false`。目录不匹配、旧模式回包或澄清时不驱动图标。
- 仅用 `intent_resolution.bindings.preview_only_targets` 的 `entity_id` 及数组顺序，从三维同版目录找地标。`targets` 恒为空；青岚河只能在参照／排除角色，不能标成目的地。`target_order_basis` 说明先后来自原话还是提及顺序。模板 `plan.steps` 不是城市航线，不能用于动画编排或执行。
- 真正采纳模型时，`intent_source="local_model"`、`model_diagnostics.adopted=true`；模型不在线或拒答时原样展示 `intent_source="rules"` 与 `fallback_reason`。目录外、仅参照等规则前置拒绝不调模型、不是降级。合法绑定只证明语义预览，不是飞行或巡检完成。
- 青岚入口不采纳丢掉原话明确参照或排除项的模型回答。`model_diagnostics` 保留原答与 `MODEL_EXPLICIT_ROLE_DROPPED`；如果重试仍不合格，返回 `rules / model_invalid_output`，不在模型答案上静默补字段。模型仍可决定合法的正向目标和顺序；LIVE 预览的采纳行为不变。

换模式后丢弃上一模式 in-flight 请求的回包；不要把青岚预览接进 LIVE 遥测、三维航迹回执、飞行计划或人工执行按钮。

## 验证口径

`tests/unit/test_qinglan_preview_server.py` 在禁止 sockets 的内存 HTTP 夹具里验证目录、模型采纳／规则降级、来源限制、请求形状以及零执行路由。模型替身不算真实推理。正式演示时另用已运行的本地模型验证采纳，并核对三维显示使用该回包的同版地标，而不是动画夹具。
