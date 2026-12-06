# 轻量可视化仿真

轻量仿真是原青岚市三维页的数据来源，不是另一套页面。普通打开时先在青岚市播放原有演示车队；如果收到可用的公共坐标快照，自动切至第三项 `simple_recon` 后端任务坐标。显式选第三项、LIVE 或进入 SITL 预览时只使用后端数据，即使暂时离线也不会插入城市演示载具。LIVE 断线仍冻结。

主控台兼容入口 `?mode=lightweight` 使用同一份 HTML、场景和载具层。此时只回放有效的城市模型绑定，等待绑定时显示原车队但不移动。模型路线由现有 `MR-01` 表示，其他演示平台保持原位置。它不产生 Runtime 执行计划、授权、任务到达或实测轨迹。

## 父页调用

主控台只从采用青岚市目录的只读模型预览入口取得回包。沿用现有意图绑定和来源字段：只有明确未授权、成功解析且有合法正向绑定时，才按回包顺序传目标 ID。青岚河仅作定位参照；澄清、拒绝或无有效绑定时不发送可播放数据，已有回放用 `payload: null` 清除。旧 Registry 的 `simple_recon_v0_1` 回包会被拒绝，不能为迁移而替换回包的场景身份。规则来源与模型来源照实显示。

轻量模式的 `uav-swarm/simulation-ready` 包含 `mode: "lightweight"` 与 `catalog`。其中 `catalog` 带有本次构建加载的 `scene_id`、`map_version` 和 `catalog_id`。主控台核对这三个字段后才发送预览绑定。缺失或不匹配时，主控台显示预期与实际版本，并提示核对 5179 静态目录。

就绪且版本匹配后，可信父页发送 `uav-swarm/lightweight-simulation`：

```json
{
  "version": "1.0",
  "execution_authorized": false,
  "replay_id": "unique-per-explicit-submission",
  "intent_source": "local_model",
  "scene_id": "qinglan_city_v1",
  "map_version": "qinglan-city-1",
  "catalog_id": "qinglan-city-entities-v1",
  "target_ids": ["qinglan-campus-control-tower", "qinglan-riverside-stadium"]
}
```

三维只从[城市目录](../src/catalogs/qinglan-city-entities-v1.json)取示意点，不消费父页传来的位置或自由文本。目录用现有 `scene_ned` 米制轴约定，但锚点和地标只属于青岚市。匹配后本地播放从园区跑道升高、按序经过、返回并下降；不进行路径规划、碰撞校验或真实巡检。重复发送同一 replay ID 不重置动画；用户可手动重播。

最小输入只用现有有序绑定，不要求模型输出飞行速度、位置、载具或新字段。使用同版目录已验证的两条顺序与一条拦截话术：

1. 先巡检测控塔，再核对滨河体育场。
2. 先巡检滨河体育场，再核对测控塔。
3. 巡检青岚河。（仅参照，规则要求澄清，不开始回放。）

一条复杂句中明确排除青岚河的约束曾被本地模型遗漏，不能记作理解成功。包含出发、返场措辞的长句也可能被现有门禁拦截。不要绕过门禁或由三维图标补猜任务；回到跑道是示意播放器的收尾，不是模型规划的飞行指令。

显式城市回放不轮询 Runtime、不接收 LIVE 快照、不提供飞行控件。父页可以调用只读模型预览；三维 iframe 本身零 API 请求。普通三维页初次发现 LIVE 可以做只读快照请求，不能把两种口径混在一起。

## 验证

在三维子应用目录执行 `npm test`、`npm run build`、`node tests/lightweight-browser.mjs`。浏览器探针拦截所有请求并核对同一青岚市画布、既有图标、有序城市地标、跨场景拒绝、零执行请求和自动 LIVE 切换；不启动服务，也不代表实际模型推理或 SITL 验收。

## 联验准备

**先验包，再验回放。** 固定同一个发布提交；记录主控台和三维包来源。在主控台打开轻量入口后，用 Chrome 开发者工具的 Network 禁用缓存并重新加载，找出 iframe 从 5179 实际请求的入口 `assets/index-*.js`。名称须与发布包 `dist/index.html` 引用一致，再比较 HTTP 响应与同一发布包的 SHA-256。下列 PowerShell 命令在三维子应用目录运行，`$entry` 用 Network 实际请求的路径替换（不含开头的 `/` 和查询串）：

```powershell
$entry = 'assets/index-<实际文件名>.js'
$expected = (Get-FileHash -LiteralPath (Join-Path 'dist' $entry) -Algorithm SHA256 -ErrorAction Stop).Hash
$served = New-TemporaryFile
try {
    Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:5179/$entry" -OutFile $served.FullName -ErrorAction Stop
    $actual = (Get-FileHash -LiteralPath $served.FullName -Algorithm SHA256).Hash
    if ($actual -ne $expected) { throw "5179 bundle mismatch: expected $expected, got $actual" }
    $actual
} finally {
    Remove-Item -LiteralPath $served.FullName
}
```

入口文件名或指纹不一致时，先检查 5179 的服务目录与缓存，不解释为动画故障。主控台核对 `mode: "lightweight"` 和就绪消息的 `catalog`，三维收到绑定时再核对场景、地图和目录。这些是兼容性检查，不能区分目录相同但 JS 不同的两个包。SHA-256 用于部署验包，不作为页面运行时拒绝条件。

**隔离计时检查。** 用发布包（默认 `dist/`；可用 `UAVSWARM_TWIN_DIST` 指定另一静态包）运行下列命令。不启动本地 HTTP 服务，父页是测试夹具，Playwright 不快进时钟。两组分别留存 `wall-clock.json` 和画布截图；以实际 WebGL 渲染器为准，不能仅从启动标志判断软硬件渲染。

```powershell
$evidence = Join-Path ([IO.Path]::GetTempPath()) ('uavswarm-timing-' + [guid]::NewGuid())
$env:PLAYWRIGHT_CHANNEL = 'chrome'
$env:PLAYWRIGHT_DISABLE_GPU = '0'
$env:UAVSWARM_BROWSER_EVIDENCE_DIR = Join-Path $evidence 'default'
node tests/lightweight-browser.mjs --wall-clock
if ($LASTEXITCODE -ne 0) { throw 'Default rendering check failed' }
$env:PLAYWRIGHT_DISABLE_GPU = '1'
$env:UAVSWARM_BROWSER_EVIDENCE_DIR = Join-Path $evidence 'disable-gpu'
node tests/lightweight-browser.mjs --wall-clock
if ($LASTEXITCODE -ne 0) { throw 'Disable-GPU check failed' }
```

**主控台展示联验。** 在同一版主控台按本页三条话术验证正序、反序、参照拒绝；两条正例应保持青岚市原界面、现有 `MR-01`、回放计时和路线，负例不得移动或重放旧指令。保存构建指纹、回包来源、正反序截图、两次时间与位置样本和请求清单。确认 `execution_authorized=false`、无 `/api/plans/execute` 或 `/api/actions/*`、三维 iframe 无 API 请求。用归档回包测试时明确标注“回放”；独立 SITL 验收不使用这组证据计分。
