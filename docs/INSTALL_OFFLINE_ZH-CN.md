# 安装部署手册（小白版）

> 目标读者：**完全没有接触过这个项目的人，或者一个智能体**。
> 读完并按步骤做，就能在一台新电脑上把系统跑起来。
>
> 版本：main `ba3f924`（2026-12-05）
>
> **重要前提：本手册分两条路线。先走「路线 A」，它最简单，30 分钟内能跑起来。
> 路线 B（真飞仿真）很复杂，而且目前有两个已知阻塞，见第五章。**

---

# 第 0 章：这套系统是什么

四个模块拼起来的一个无人机集群演示系统：

| 模块 | 作用 | 端口 |
|---|---|---|
| 模型服务 | 本地大模型，理解你输入的中文任务 | 18116 |
| Runtime（青岚入口） | 把任务理解成"要去哪几个地标、什么顺序" | 18767 |
| 主控台（网页） | 你在浏览器里操作的界面 | 5178 |
| 三维视图（网页） | 城市地图上无人机/无人车图标在动 | 5179 |

**数据流：** 你在主控台输入一句话 → 送到 18767 → 18767 调模型理解 → 返回地标和顺序 → 主控台把结果交给三维 → 三维地图上的无人机图标按顺序飞过去。

**⛔ 关键：这一整套是「只读预览」，不会真的飞。** 全程 `execution_authorized=false`，不会发任何飞行指令。这是设计如此。

---

# 第 1 章：准备

## 1.1 硬件要求

| 项 | 最低 | 建议 |
|---|---|---|
| 内存 | 8 GB 可用 | 16 GB |
| 显卡 | 能跑 CUDA 的 NVIDIA 卡 | RTX 4050 及以上 |
| 显存 | 4 GB | 6 GB |
| 硬盘 | 6 GB 空闲 | 10 GB |

**为什么需要显卡：** 模型推理用 GPU 才快。用 CPU 也能跑，但一句话要等很久。

## 1.2 软件要求

| 需要 | 版本 | 检查命令 |
|---|---|---|
| 操作系统 | Windows 10/11 或 Linux | — |
| Python | 3.10 以上 | `python --version` |
| Git | 任意 | `git --version` |
| 浏览器 | Chrome 或 Edge（新版） | — |

**不需要：** Node.js、npm、Docker、任何 pip 第三方包。

**青岚市这条链路的 Python 代码只用标准库，不需要 `pip install` 任何东西。**

## 1.3 检查 Python

打开 PowerShell（Windows）或终端（Linux），输入：

```bash
python --version
```

**期望输出：** `Python 3.10.x` 或更高。

**如果报错「找不到 python」：**
- Windows：从 https://www.python.org/downloads/ 下载安装，安装时**必须勾选 "Add Python to PATH"**
- Linux：`sudo apt install python3`

## 1.4 准备一个工作目录

后面的所有操作都在同一个目录里。假设你用的是：

```bash
# Windows
cd D:\

# Linux
cd ~
```

---

# 第 2 章：下载源码

有两条路，**任选一条**。

## 路线 1：从 Git 下载（推荐，需要能上网）

```bash
git clone https://github.com/ZuoYiqing/2026UAVSwarm.git
cd 2026UAVSwarm
git checkout main
```

**期望结果：**

```bash
git log -1 --oneline
```
输出应包含 `ba3f924` 或更新的提交号。

**⚠️ 重要：** 这个仓库里已经包含了三维的构建产物 `frontend/swarm-console/simulation-3d/dist/`（422 个文件，18.7 MB）。**所以 clone 下来不需要装 Node、不需要构建，直接就能用。**

**怎么验证 dist 在：**

```bash
ls frontend/swarm-console/simulation-3d/dist/index.html
```

**期望：** 文件存在（Windows 用 `dir frontend\swarm-console\simulation-3d\dist\index.html`）。

## 路线 2：从 U 盘/移动硬盘拷贝（完全离线）

如果离线电脑不能上网，让有网的人把整个目录拷过来：

1. 在有网的电脑上按路线 1 做一遍
2. 把整个 `2026UAVSwarm` 文件夹拷到 U 盘
3. 拷到离线电脑，放到你想要的位置

**注意：Git 仓库的 `.git` 目录可以不拷（省空间），但代码和 `dist` 必须拷。**

## 2.x 验证源码完整

```bash
cd 2026UAVSwarm

# 必须存在的文件（缺任何一个都会出问题）
ls frontend/swarm-console/app.js
ls frontend/swarm-console/simulation-3d/dist/index.html
ls frontend/swarm-console/simulation-3d/src/catalogs/qinglan-city-entities-v1.json
ls src/uav_runtime/http/qinglan_preview_server.py
```

**四个都存在才算完整。**

---

# 第 3 章：下载模型

## 3.1 需要哪个模型？

**只需要一个：Qwen3.5-4B 的 Q4_K_M 量化版。** 这是主力模型。

另外两个是本项目做对比实验时用的，**演示不需要**：

| 模型 | 是否需要 | 大小 |
|---|---|---|
| **Qwen3.5-4B-Q4_K_M** | ✅ **需要** | 2.55 GB |
| Qwen3.5-0.8B-Q4_K_M | ❌ 不需要（只是对比实验） | 0.50 GB |
| MiniCPM5-1B-Q4_K_M（面壁） | ❌ 不需要（只是对比实验） | 0.64 GB |

**⚠️ 本项目没有对这些模型做任何微调**，用的就是官方发布的量化版。

## 3.2 下载 Qwen3.5-4B

**地址：** https://huggingface.co/unsloth/Qwen3.5-4B-GGUF

**操作：**

1. 打开上面的网址
2. 在文件列表里找到 `Qwen3.5-4B-Q4_K_M.gguf`
3. 点右边的下载按钮

**期望文件大小：** 约 2.55 GB（不同量化版本大小略有差异）

**官方原始权重（如果需要）：** https://huggingface.co/Qwen/Qwen3.5-4B
（许可证 Apache-2.0）

**⚠️ 不要下载 `mmproj` 视觉投影文件** —— 本项目只用文本推理，不需要视觉部分。

## 3.3 放到指定位置

```bash
# 建目录
mkdir -p model
```

**把下载的 `.gguf` 文件放到 `model/` 目录，并且重命名成简单名字：**

```
2026UAVSwarm/model/
    Qwen3.5-4B-Q4_K_M.gguf
```

**⚠️ 路径里不要有中文、空格。** 后面启动命令要写这个路径。

## 3.4 如果下载不了（网络问题）

三个办法，按顺序试：

1. **用镜像站**：把网址里的 `huggingface.co` 换成 `hf-mirror.com`
2. **用 ModelScope**（国内站）：https://modelscope.cn 搜 `Qwen3.5-4B-GGUF`
3. **找有网的人下了拷过来**

---

# 第 4 章：下载推理引擎（llama.cpp）

模型文件不能直接跑，需要一个程序加载它。这个程序叫 `llama-server`。

## 4.1 下载

**地址：** https://github.com/ggml-org/llama.cpp/releases/tag/b10964

**在这个页面的 "Assets" 列表里，下载两个文件（Windows + NVIDIA 显卡）：**

| 文件名（大致） | 大小 |
|---|---|
| `llama-b10964-bin-win-cuda-cu12.4-x64.zip` | 约 1.17 GB |
| `cudart-llama-bin-win-cu12.4-x64.zip` | 运行库 |

**⚠️ 版本必须是 `b10964`。** 本项目实测过这个版本，其他版本没验证过。

**Linux 用户：** 下载对应的 Linux 包，文件名里带 `ubuntu` 或 `linux`。

## 4.2 解压

```bash
# 建目录
mkdir -p engine

# 解压两个 zip 到同一个 engine 目录（覆盖时选「是」）
```

**解压后应该有 55 个左右文件，包括：**

```
2026UAVSwarm/engine/
    llama-server.exe      ← 主程序
    llama-cli.exe
    *.dll                 ← 一堆依赖库
    ...
```

**验证：**

```bash
# Windows
engine\llama-server.exe --version

# Linux
./engine/llama-server --version
```

**期望：** 打印版本信息，不报错。

**如果报「找不到 xxx.dll」：** 说明 `cudart` 那个运行库包没解压对，重新解压到同一个目录。

---

# 第 5 章：启动（路线 A：青岚市轻量仿真）

**这是最简单的路线，只有网页 + 模型，不需要仿真软件。**

启动顺序很重要，**必须按 1→2→3 的顺序**。

## 5.1 第一个终端：启动模型服务

打开一个 PowerShell/终端窗口，`cd` 到 `2026UAVSwarm`，执行：

```bash
# Windows
engine\llama-server.exe -m model\Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b-q4-lab --host 127.0.0.1 --port 18116 --offline --no-webui --ctx-size 4096 --parallel 1 --threads 4 --gpu-layers all --reasoning off

# Linux
./engine/llama-server -m model/Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b-q4-lab --host 127.0.0.1 --port 18116 --offline --no-webui --ctx-size 4096 --parallel 1 --threads 4 --gpu-layers all --reasoning off
```

**参数说明（不用改，知道就行）：**
- `--port 18116`：端口，固定
- `--alias qwen3.5-4b-q4-lab`：模型别名，固定，后面的程序靠这个找模型
- `--ctx-size 4096`：上下文长度
- `--gpu-layers all`：全部放 GPU
- `--offline`：禁止联网

**这个窗口不要关。**

**等它加载完（约 30-90 秒），看到类似 `server is listening on http://127.0.0.1:18116` 就成了。**

**验证（新开一个终端）：**

```bash
curl http://127.0.0.1:18116/health
```

**期望：** 返回 `{"status":"ok"}`

**⚠️ 如果失败：** 看第一个窗口的报错。最常见是显存不够（去掉 `--gpu-layers all`，改成 `--gpu-layers 20` 试试）。

## 5.2 第二个终端：启动青岚市预览入口

```bash
cd 2026UAVSwarm

# Windows（PowerShell）
$env:PYTHONPATH="$PWD\src"
$env:UAV_RUNTIME_LOCAL_MODEL_URL="http://127.0.0.1:18116/v1"
$env:UAV_RUNTIME_LOCAL_MODEL_ALIAS="qwen3.5-4b-q4-lab"
$env:UAV_RUNTIME_LOCAL_MODEL_TIMEOUT_S="18"
python -B -m uav_runtime.http.qinglan_preview_server --catalog-file "$PWD\frontend\swarm-console\simulation-3d\src\catalogs\qinglan-city-entities-v1.json" --port 18767

# Linux
export PYTHONPATH="$PWD/src"
export UAV_RUNTIME_LOCAL_MODEL_URL="http://127.0.0.1:18116/v1"
export UAV_RUNTIME_LOCAL_MODEL_ALIAS="qwen3.5-4b-q4-lab"
export UAV_RUNTIME_LOCAL_MODEL_TIMEOUT_S="18"
python3 -B -m uav_runtime.http.qinglan_preview_server --catalog-file "$PWD/frontend/swarm-console/simulation-3d/src/catalogs/qinglan-city-entities-v1.json" --port 18767
```

**这个窗口也不要关。**

**验证（新开一个终端）：**

```bash
curl -X POST -H "Content-Type: application/json" -d "{\"objective\":\"先巡检测控塔，再核对滨河体育场\"}" http://127.0.0.1:18767/api/planner/plan-mission
```

**期望：** 返回一段 JSON，里面有 `"intent_source":"local_model"` 和 `"scene_id":"qinglan_city_v1"`。

**如果返回 `"intent_source":"rules"`：** 说明模型没连上，检查第 5.1 步的模型服务是否正常。功能还能用，但走的是规则兜底而不是模型。

## 5.3 第三个终端：启动两个网页服务

```bash
cd 2026UAVSwarm

# 主控台（5178）—— 注意 --directory 指向 swarm-console
python -m http.server 5178 --directory frontend/swarm-console

# 新开一个终端，三维（5179）—— 注意 --directory 指向 dist！
python -m http.server 5179 --directory frontend/swarm-console/simulation-3d/dist
```

**⚠️ 5179 的目录必须是 `dist`，不是 `simulation-3d`。** 指向错的话三维打不开。

**两个窗口都不要关。**

## 5.4 打开浏览器

打开 Chrome，访问：

```
http://localhost:5178/
```

**期望：** 看到蓝色标题「2026UAVSwarm Console」和左侧导航栏。

---

# 第 6 章：第一次使用（验证装好了）

## 6.1 走一遍完整流程

1. 左侧点「**任务规划**」
2. 在「任务目标」输入框里填入：
   ```
   先巡检测控塔，再核对滨河体育场。
   ```
3. 点「**轻量仿真执行**」按钮（**不是**「生成预览」，是右边那个）

**期望：**
- 页面自动跳到「三维集群态势」
- 中间显示青岚市城市地图（有建筑、道路、绿地）
- 右上角绿色文字「青岚市 · READY ｜ 轻量仿真 · 示意回放」
- 底部状态行「轻量仿真 · 已连接」
- 播放条开始走 `00:00 / 00:28`
- 地图上有个 **MR-01** 的无人机图标在移动
- 底部出现标签「本地模型 · 前往 滨河体育场」

**如果图标不动：**
- 确认浏览器是正常窗口（不是无头浏览器）
- 确认电脑有显卡加速
- 按 F12 看 Console 有没有红色报错

## 6.2 再试两句

| 输入 | 期望 |
|---|---|
| 先巡检滨河体育场，再核对测控塔。 | 顺序反过来，先体育场后测控塔 |
| 巡检青岚河。 | **不播放**，停在任务规划页，显示「所选对象仅可作参照」 |

## 6.3 验证不会真飞（重要）

按 F12 → 切到 Network 标签 → 过滤 `api`。

**在整轮操作里，你应该只看到：**

```
POST  http://127.0.0.1:18767/api/planner/plan-mission
OPTIONS http://127.0.0.1:18767/api/planner/plan-mission
```

**绝对不应该出现：**
```
/api/plans/execute
/api/actions/takeoff
/api/actions/land
```

**如果出现了，说明装错版本了，停下来。**

---

# 第 7 章：路线 B（真飞仿真）—— 可选

**⚠️ 建议先跳过这一章。** 路线 A 能跑通就已经能演示了。
**本章需要 Linux（通常用 WSL2 + Ubuntu），Windows 原生跑不了 PX4。**

## 7.0 先说结论：现在两条路线都能跑通

**这是 `main = f6044e0` 的实测结果（2026-12-06）：**

### 单机试验（UAV-01）

```
✅ UAV-01-01-takeoff        高度 9.71 m
✅ UAV-01-02-goto
✅ UAV-01-03-hold_position
✅ UAV-01-04-goto           返台到位 0.067 m
✅ UAV-01-05-land           落台三维误差 0.1006 m（门槛 0.40）

result = completed   耗时 74.6~77.0 秒
```

### 三机串行（UAV-01 → UAV-02 → UAV-03）

```
✅ 15/15 步全部通过   耗时 212.4 秒

同一时刻只有一架在空中：
  [ 60s] 01:LAND/3.7m/armed   02:LOITER/0m     03:LOITER/0m
  [120s] 01:LOITER/0.0m       02:UNKNOWN/10m   03:LOITER/0m
  [180s] 01:LOITER/0.1m       02:LOITER/0.0m   03:UNKNOWN/10.1m
```

### 同一个仿真 run 内连飞两轮

```
第 1 轮: completed 15/15  199.1 秒
第 2 轮: completed 15/15  198.6 秒
```

**每架降落后会自动切回 LOITER，所以第二轮可以直接起飞，不用重启仿真。**

### 曾经的两个阻塞已经修好

| 旧的阻塞 | 现在 |
|---|---|
| 降落入口判据差 2~9 毫米（0.302 vs 0.30） | ✅ 三机容差 0.15，实测到位 0.067 m |
| 标定续期几乎失败（0.043~0.170 > 0.040） | ✅ 合格样本 TTL 延长到 300 秒，更容易同时有效；**0.040 门槛没放宽** |

**重要：0.040 米的残差门槛没有放宽。** 只是让"本来合格"的样本保留更久，
超差样本仍然被拒（实测 0.041~0.073 的样本照样被拒绝）。

## 7.1 额外需要装什么

| 项 | 说明 |
|---|---|
| WSL2 + Ubuntu 22.04 | Windows 上跑 PX4 用 |
| PX4-Autopilot @ `171f0f38` | 已编译，通常在 `~/PX4-Autopilot`；**commit 必须匹配**，否则批准校验会失败 |
| Gazebo 8.14.0 | 通常随 PX4 一起装 |
| pymavlink >= 2.4.40 | `pip install pymavlink`（只有真飞需要） |
| NVIDIA 驱动 + WSL GPU 直通 | 否则仿真只有 0.1 倍速，起不来 |

**⚠️ 一定要用普通用户跑，不要用 root。** root 的 `$HOME` 是 `/root`，
harness 会去找 `/root/PX4-Autopilot`，commit 对不上，批准校验直接失败。

## 7.2 启动顺序（严格按 1→7）

**所有命令都在 WSL 里、仓库根目录执行。**

```bash
# 环境变量（每个新终端都要设）
export REPO=/mnt/d/2026UAVSwarm      # 换成你的实际路径
export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA   # 关键！不加 RTF 只有 0.1
cd "$REPO"
```

### 第 1 步：起三机仿真

```bash
UAV_SIM_NO_AUTOCALIB=1 bash simulation/px4_gazebo/scripts/start_three_uav.sh \
  --headless --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json
```

Harness 启动后，先核对三架 PX4 的本地端口。Runtime 在第 5 步接管接收端口 14540–14542。

```bash
for p in 14580 14581 14582; do
  ss -Huln | grep -q ":$p[[:space:]]" && echo "$p OK" || echo "$p 未绑定"
done
```

三个 PX4 端口均出现后继续。若有缺失，检查 Harness 的启动日志和 RTF（见 7.6）。

### 第 2 步：拿 run_id

```bash
RUN=$(python3 -c 'import json;print(json.load(open(".runtime/px4_gazebo/harness_state.json"))["run_id"])')
echo "run_id = $RUN"
```

### 第 3 步：导出单机试验批准文件

**★ 单机试验必须用 `--uav01-round2`，不是 `--revision 2`。**
用 v2 会被 Runtime 拒绝（`sitl_single_vehicle_trial_required`）。

```bash
python3 -B simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py \
  --uav01-round2 --output /tmp/approval-uav01-round2.json

# 校验，必须正好是这个 SHA-256：
sha256sum /tmp/approval-uav01-round2.json
# 期望：1b2def89288e080c451e421f148e3023eb3cee1993d47fabe85a433b40e75f82
```

### 第 4 步：起算法服务（18766）

```bash
cd "$REPO/algorithm_lab/mission_llm_poc"
PYTHONPATH=src python3 -B -m uavswarm_llm_lab.sitl_three_stations_http \
  --scene "$REPO/scenarios/simple_recon_v0_1/scene.json" \
  --world "$REPO/scenarios/simple_recon_v0_1/worlds/simple_recon_v0_1.sdf" \
  --safety-file /tmp/approval-uav01-round2.json --port 18766
cd "$REPO"
```

**验证：** `ss -tlnp | grep 18766` 应有监听。

### 第 5 步：起 Runtime（8765，单机试验模式）

```bash
PYTHONPATH="$REPO/src" UAV_RUNTIME_TELEMETRY_ENABLED=1 \
python3 -B -m uav_runtime.http.server \
  --run-id "$RUN" \
  --sitl-planner-url http://127.0.0.1:18766/api/algorithm/sitl-preview \
  --sitl-safety-file /tmp/approval-uav01-round2.json \
  --sitl-single-vehicle-trial UAV-01
```

**`--sitl-single-vehicle-trial UAV-01` 是单机试验模式。**

**不带这个参数是三机模式** —— 三机路线见 7.8，用的是另一份批准文件。

**验证：** `curl -s http://127.0.0.1:8765/api/health` 应返回 JSON。

**然后等三机 MAVLink 端口绑定（约 10 秒）：**

```bash
for p in 14540 14541 14542; do
  ss -uln | grep -q "127.0.0.1:$p" && echo "✅ $p" || echo "❌ $p"
done
```

### 第 6 步：起标定循环（★ 带单机试验批准）

**★ 必须带 `--uav01-round2-approval`，否则标定只有 60 秒有效期，
够不上落地守卫要求的 56 秒余量，LAND 必然失败。**

```bash
PYTHONPATH="$REPO/simulation/px4_gazebo" \
python3 -B simulation/px4_gazebo/scripts/calibration_loop.py \
  --preserve-translation \
  --uav01-round2-approval /tmp/approval-uav01-round2.json
```

**期望日志：**
```
calibration_loop: ... duration=10.0s interval=120.0s run_id=...
[HH:MM:SS] retry: published 1/3; accepted UAV-01@...
calibration_loop: next capture in 5.0s      ← 失败的节点 5 秒重试
```

**⚠️ 坑：** 不要用 `nohup ... &` 在脚本里起它 —— 脚本退出时会把它杀掉。
要么单独开一个终端跑，要么用 Python 的 `subprocess.Popen(..., start_new_session=True)` 托管。

### 第 7 步：等标定可用

```bash
for node in UAV-01 UAV-02 UAV-03; do
  curl -s "http://127.0.0.1:8765/api/preflight?node_id=$node" | \
    python3 -c "import json,sys; d=json.load(sys.stdin); gc=d.get('ground_context') or {}; \
      print('$node', 'calib_ok' if gc.get('calibration_version') and not d.get('reason_codes') else 'not ready')"
done
```

**三个都 `calib_ok` 才能进下一步。**

**通常要等 1~3 分钟。** 标定的残差门槛是 0.040 米，不是每次都能过；
循环会自动每 5 秒重试，直到三台都成功。

**确认 300 秒 TTL 真的生效了：**

```bash
curl -s http://127.0.0.1:8765/api/vehicle-snapshot | python3 -c "
import json,sys
d=json.load(sys.stdin)
for v in d.get('vehicles') or []:
    sp=v.get('spatial') or {}
    print(v.get('id'), 'valid_for_ms=', sp.get('calibration_valid_for_ms'))
"
# 期望看到 299xxx（约 300 秒），不是 60000
```

## 7.3 跑单机试验

```bash
# 预览
curl -X POST -H "Content-Type: application/json" \
  -d '{"objective":"三机分区飞抵，悬停后返回并降落。"}' \
  http://127.0.0.1:8765/api/plans/preview -o /tmp/preview.json

# 检查
python3 -m json.tool /tmp/preview.json | head -40
```

**期望：**
```
result = "ready"
execution_authorized = False
plan.single_vehicle_trial_node_id = "UAV-01"
steps = 5 条，全部 node_id = "UAV-01"
```

**然后人工确认执行：**

```bash
PREVIEW_ID=$(python3 -c "import json; print(json.load(open('/tmp/preview.json'))['preview_id'])")

curl -X POST -H "Content-Type: application/json" \
  -d "{\"preview_id\":\"$PREVIEW_ID\",\"operator_id\":\"operator\",\"decision\":\"approve\"}" \
  http://127.0.0.1:8765/api/plans/execute -o /tmp/execution.json

python3 -m json.tool /tmp/execution.json | head -60
```

**期望（`main = f6044e0`）：**
```
result = "completed"
failure_reason = null
aborted_at_step = null
step_outcomes 5 条，全部 result = "pass"
耗时约 74~78 秒
```

**这是实测通过的结果。** 如果第 5 步失败，先看 7.4 的 Gazebo 证据，
再对照第 8 章常见问题。

## 7.4 独立 Gazebo 位姿观察（**必须做，否则无法判定"通过"**）

**为什么必须做：**

Runtime 的回执只能证明"Runtime 认为自己成功了"，不能证明"飞机真的落在台内"。
**判定落台成功必须有同一 run 的独立 Gazebo 位姿。**

### 7.4.1 启动观察器

在已按本节前文启动相机版仿真的 WSL 发行版和用户下运行。需要可导入 `gz.msgs10` 和 `gz.transport13` 的 Python、受管理的 PX4 与 Gazebo 进程，以及批准所固定的场景、世界和已安装机型。使用启动仿真的同一份 checkout 和相同的 `UAV_SIM_RUNTIME_ROOT` 设置。

```bash
cd "$REPO"
evidence_dir="$(mktemp -d -t uav01-observe.XXXXXX)"
printf 'Gazebo evidence: %s\n' "$evidence_dir"
python3 -B simulation/px4_gazebo/scripts/observe_sitl_gazebo_poses.py \
  --approval-revision 2 --output "$evidence_dir/gazebo-poses.jsonl" --duration 600
```

观察器使用 Harness 的目录解析规则，默认读 `<repo>/.runtime/px4_gazebo/harness_state.json`。显式传 `--runtime-root` 时，值必须是直接包含该文件的目录。缺文件时会报告 `harness_state_not_found` 和完整路径。它读取并固定状态文件中的 `run_id`，可额外用 `--run-id` 断言期望值。观察器从已核验的 Gazebo 进程读取 `GZ_PARTITION`、`GZ_IP`，无需为观察终端另设。

把上一步打印的证据目录用于第二个终端。文件首行 `capture_start` 提供运行和世界标识。收到 `poses` 后才开始试验。

```bash
head -n 1 "$evidence_dir/gazebo-poses.jsonl"
grep -m 1 '"kind":"poses"' "$evidence_dir/gazebo-poses.jsonl"
```

### 7.4.2 观察器要一直开着

**在跑单机试验之前启动，覆盖整个架次 + 最后停泊。**
`--duration 600` 表示采 600 秒，够一次完整架次。

### 7.4.3 用位姿文件判定落台

```bash
python3 - "$evidence_dir/gazebo-poses.jsonl" <<'PY'
import json
import sys
with open(sys.argv[1], encoding="utf-8") as stream:
    rows = [json.loads(line) for line in stream]
assert rows[0]["kind"] == "capture_start"
assert rows[-1]["kind"] == "capture_end" and rows[-1]["status"] == "recorded"
print("run", rows[0]["run_id"], "world", rows[0]["world_sha256"])
samples = [row for row in rows if row["kind"] == "poses"]
print("样本数", len(samples))
for row in samples[-10:]:
    pose = row["vehicles"]["UAV-01"]
    print(row["receive_unix_ns"], pose["scene_ned_m"], pose["pad_center_error_3d_m"])
PY
```

**判定：**

- 用时间戳核对同一 run 的文件从起飞前覆盖到 LAND 结案后，核对世界和批准摘要与预览一致。
- LAND 之后至少有 3 个连续新鲜样本，跨度至少 0.5 秒。UAV-01 的 Z 相对地面误差 ≤ 0.30 m，到本台中心的三维误差 ≤ 0.40 m。
- 同时核对 Runtime 落地上锁及标定有效到结案，两架停泊机在同一 run 持续满足台位约束。

**如果拿不到这个文件，本层不能判通过 —— 只能记"未完成"。**

---

## 7.5 收尾（必须做）

```bash
# 确认飞机都上锁
curl -s http://127.0.0.1:8765/api/telemetry/latest | python3 -c "
import json,sys
d=json.load(sys.stdin)
for n in d['nodes']:
    lp=n.get('local_position') or {}
    print(n['node_id'], 'armed=', n.get('armed'), 'alt=', lp.get('altitude_m'))
"
```

**如果有 `armed=true` 且高度 > 1 米，按测试大纲第 3 章的安全流程处理。**

```bash
# 停仿真
bash simulation/px4_gazebo/scripts/stop_three_uav.sh
```

## 7.6 WSL 显卡直通（不加这步 RTF 只有 0.1）

```bash
export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA
```

**验证 RTF：**

```bash
python3 - <<'PY'
import sys
sys.path.insert(0, "simulation/px4_gazebo")
sys.path.insert(0, "simulation")
from px4_gazebo import gazebo_evidence as ge
r = ge.probe_clock("simple_recon_v0_1", timeout_s=20.0, duration_s=2.0)
print("RTF =", (r.get("evidence") or {}).get("real_time_factor"))
PY
```

**期望：** RTF > 0.5。**如果只有 0.1，说明没用 NVIDIA 适配器。**

## 7.7 RTF 太低会导致什么

```
RTF < 0.55  →  起飞可能超时（判据要求 25 秒真实时间内爬到 10±0.3 米）
RTF 0.6~0.9 →  正常
```

**表现为 `takeoff_completion_timeout`，飞机只到 9.4 米左右。**

**这是已知问题（观察超时 25000 ms 没考虑 RTF）。**

## 7.8 三机串行路线（UAV-01 → UAV-02 → UAV-03）

**前面 7.2~7.5 是单机试验。这一节是三机串行。**

**三机和单机的区别只有三处，其余步骤完全一样：**

| 环节 | 单机 | 三机串行 |
|---|---|---|
| 批准文件 | `--uav01-round2` | `--three-serial-policy` |
| 标定循环 | `--uav01-round2-approval <文件>` | `--three-serial-approval <文件>` |
| Runtime 启动 | 加 `--sitl-single-vehicle-trial UAV-01` | **不加这个参数** |
| 观察器 | `--uav01-round2` | `--three-serial-policy` |

### 三机串行的启动顺序

```bash
export REPO=/mnt/d/2026UAVSwarm
export MESA_D3D12_DEFAULT_ADAPTER_NAME=NVIDIA
cd "$REPO"

# ── 1. 起三机仿真（和单机一样）
UAV_SIM_NO_AUTOCALIB=1 bash simulation/px4_gazebo/scripts/start_three_uav.sh \
  --headless --config simulation/px4_gazebo/config/three_uav_mono_cam_sitl.json

# ── 2. 导出三机串行批准（注意是 --three-serial-policy）
mkdir -p /tmp/sitl3
python3 -B simulation/px4_gazebo/scripts/verify_sitl_safety_approval.py \
  --three-serial-policy --output /tmp/sitl3/approval-three-serial.json

# 校验一下 SHA，必须正好是下面这个：
sha256sum /tmp/sitl3/approval-three-serial.json
# 期望：ecd10d93b9ab9eed56a0659305b663db985291f288c352991c1014c523935e36

# ── 3. 拿 run_id
RUN=$(python3 -c "import json;print(json.load(open('.runtime/px4_gazebo/harness_state.json'))['run_id'])")
echo "run_id=$RUN"

# ── 4. 起算法服务（用三机批准）
cd "$REPO/algorithm_lab/mission_llm_poc"
PYTHONPATH=src python3 -B -m uavswarm_llm_lab.sitl_three_stations_http \
  --scene "$REPO/scenarios/simple_recon_v0_1/scene.json" \
  --world "$REPO/scenarios/simple_recon_v0_1/worlds/simple_recon_v0_1.sdf" \
  --safety-file /tmp/sitl3/approval-three-serial.json --port 18766
cd "$REPO"

# ── 5. 起 Runtime（★ 注意：不要加 --sitl-single-vehicle-trial）
PYTHONPATH="$REPO/src" UAV_RUNTIME_TELEMETRY_ENABLED=1 \
python3 -B -m uav_runtime.http.server \
  --run-id "$RUN" \
  --sitl-planner-url http://127.0.0.1:18766/api/algorithm/sitl-preview \
  --sitl-safety-file /tmp/sitl3/approval-three-serial.json

# ── 6. 起三机串行标定循环（★ 用 --three-serial-approval）
PYTHONPATH="$REPO/simulation/px4_gazebo" \
python3 -B simulation/px4_gazebo/scripts/calibration_loop.py \
  --preserve-translation --three-serial-approval /tmp/sitl3/approval-three-serial.json

# ── 7. 起观察器（★ 用 --three-serial-policy）
PYTHONPATH="$REPO:$REPO/simulation" \
python3 -B simulation/px4_gazebo/scripts/observe_sitl_gazebo_poses.py \
  --repo "$REPO" --runtime-root "$REPO/.runtime/px4_gazebo" \
  --run-id "$RUN" --three-serial-policy \
  --output /tmp/gazebo-poses3.jsonl --duration 1200
```

### 三机串行跑任务

```bash
# 预览
curl -sS -X POST http://127.0.0.1:8765/api/plans/preview \
  -H 'Content-Type: application/json' \
  -d '{"objective":"三机分区飞抵，悬停后返回并降落。"}' | python3 -m json.tool

# 确认三件事：
#   1. result = "ready"
#   2. plan.steps 长度 = 15
#   3. execution_authorized = false

# 执行（把 <preview_id> 换成上面返回的）
curl -sS -X POST http://127.0.0.1:8765/api/plans/execute \
  -H 'Content-Type: application/json' \
  -d '{"preview_id":"<preview_id>","operator_id":"operator-01","decision":"approve"}'
```

### 三机串行的验收标准

| 项 | 期望 |
|---|---|
| 执行结果 | `result = completed`，15/15 步 |
| 耗时 | 约 200~215 秒 |
| 串行性 | 任意时刻最多一架 armed=True |
| 每架落台误差 | ≤ 0.40 m |
| 接地样本 | ≥ 3 帧，跨度 ≥ 0.5 秒 |
| 标定 TTL | 三台都是 **299xxx ms**（不是 60000） |

**怎么确认三机串行作用域真的生效了：**

```bash
# 1. 批准文件里的 scope
python3 -c "import json;print(json.load(open('/tmp/sitl3/approval-three-serial.json'))['scope'])"
# 期望：pinned_sitl_three_serial_trial_v1

# 2. 批准文件里的 policy_provenance
python3 -c "import json;print(json.load(open('/tmp/sitl3/approval-three-serial.json'))['policy_provenance'])"
# 期望：{'policy_id': 'simple_recon_three_serial_v1', 'version': '1.0', 'basis_sha256': '27aaa547...'}

# 3. Runtime 实际接受的 TTL
curl -s http://127.0.0.1:8765/api/vehicle-snapshot | python3 -c "
import json,sys
for v in json.load(sys.stdin).get('vehicles') or []:
    sp = v.get('spatial') or {}
    print(v.get('id'), sp.get('calibration_valid_for_ms'))
"
# 期望：三台都是 299xxx
```

**如果 TTL 显示 `60000`，说明三机串行作用域没生效。**

**内部作用域名是 `sitl_three_serial_v1`**（单机的叫 `sitl_uav01_round2`）。
Runtime 通过批准文件的 `scope = pinned_sitl_three_serial_trial_v1` 自动识别，
你不需要手工传作用域名。

### 同一个 run 连飞两轮

**第一轮结束后不用重启仿真**，直接再预览一次、再确认一次就行。

```bash
# 第二轮：重复"预览 → 确认 → 执行"
```

**原理：** 每架降落后 Runtime 会请求一次 AUTO_LOITER 并确认心跳，
确认成功才允许下一架起飞；确认失败就保留落台证据但不启动下一架。

### 三机串行的已知限制

| 限制 | 说明 |
|---|---|
| **20% 丢包下会起飞失败** | 实测 `takeoff_rejected_or_timeout`，但飞机**实际起飞了**。这是当前已知问题，超时只说明"无法确认"，不说明"没起飞" |
| 必须串行 | 同一时刻只允许一架在空中，这是批准文件里的执行策略 |
| 标定残差门槛 0.040 m | 未放宽。实测合格率约 1/3 每轮，需要等 |

**⚠️ 如果起飞报 `takeoff_rejected_or_timeout`，先查实际状态再决定下一步：**

```bash
curl -sS http://127.0.0.1:8765/api/telemetry/latest | python3 -m json.tool
# 看 UAV-01 的 armed 和 altitude_m
# 如果 armed=true 且在升高，说明实际已经起飞了 —— 立即发 LAND 而不是重试
curl -sS -X POST http://127.0.0.1:8765/api/actions/land \
  -H 'Content-Type: application/json' \
  -d '{"node_id":"UAV-01","operator_id":"operator-01"}'
```

---

## 7.9 详细文档

- `docs/simulation/PX4_GAZEBO_3UAV_RUNBOOK_ZH-CN.md` —— 三机运行手册
- `docs/simulation/SITL_THREE_STATIONS_APPROVAL_ZH-CN.md` —— 批准文件与单机/三机试验
- `docs/runtime_sitl_proposal_contract.md` —— Runtime 侧契约（含三机串行作用域）
- `docs/TEST_OUTLINE_ZH-CN.md` —— 测试大纲

---

# 第 8 章：常见问题

## Q1：三维页面显示「当前三维构建未提供兼容的轻量仿真入口」

**原因：** 5179 服务的不是 `dist` 目录，或者 dist 是旧的。

**解决：**
```bash
# 确认 5179 从 dist 启动
python -m http.server 5179 --directory frontend/swarm-console/simulation-3d/dist
```

## Q2：三维页面一片空白 / 一直「等待轻量仿真入口」

**按顺序检查：**

1. 5179 能打开吗？浏览器访问 `http://localhost:5179/` 有没有页面
2. 5179 的目录是 `dist` 吗？（见 Q1）
3. 18767 正常吗？`curl http://127.0.0.1:18767/api/planner/plan-mission -X POST -d '{}' -H "Content-Type: application/json"` 应有响应
4. F12 Console 有没有报错

## Q3：输入句子后没有反应 / 显示 `INVALID_OBJECTIVE`

**原因：** 句子里的地标名字和目录对不上。

**青岚市只有这 5 个地标，名字必须对：**

```
园区跑道（别名：测试园区跑道、跑道）
测控塔（别名：测试园区测控塔、园区塔台）
滨河立交（别名：高架立交、青岚河立交）
滨河体育场（别名：体育场、体育场跑道）
青岚河（别名：河道）   ← 这个只能当参照，不能当目标
```

**⚠️ 常见错误：** 写成「检测控塔」（多一个字）就会失败。正确是「**测控塔**」。

## Q4：模型服务起不来 / 显存不够

**症状：** `llama-server` 启动后立刻退出，或者报 CUDA out of memory。

**解决：**
```bash
# 减少放 GPU 的层数
... --gpu-layers 20 ...
# 或者完全用 CPU（很慢，但能跑）
... --gpu-layers 0 --threads 8 ...
```

## Q5：`intent_source` 一直是 `rules`，不是 `local_model`

**原因：** 模型服务没连上，或者超时了。

**检查：**
```bash
curl http://127.0.0.1:18116/health          # 应返回 ok
curl http://127.0.0.1:18116/v1/models       # 应列出 qwen3.5-4b-q4-lab
```

**注意：** 显示 `rules` 不算故障，系统会走规则兜底，只是演示效果差一些。

## Q6：一句话要等很久（超过 18 秒）

**原因：** 模型超时。

**解决：** 加环境变量放宽超时（启动 18767 之前设）：
```bash
export UAV_RUNTIME_LOCAL_MODEL_TIMEOUT_S=30
```

## Q7：播放条不动，卡在 00:00

**原因：** 浏览器没有 GPU 加速（常见于无头浏览器、远程桌面、虚拟机）。

**解决：**
- 用正常的 Chrome 窗口，不要用 `--headless`
- 检查 `chrome://gpu` 是否显示硬件加速已启用

## Q8：端口被占用

```bash
# Windows 查谁占了
netstat -ano | findstr :5178

# Linux
lsof -i :5178
```

杀掉进程或换端口。

---

# 第 9 章：装好了的验收清单

按顺序打勾，全打勾才算装好：

```
[ ] 1. git log -1 显示 ba3f924 或更新
[ ] 2. dist/index.html 存在
[ ] 3. 模型服务 /health 返回 ok
[ ] 4. 18767 能返回 local_model 的 JSON
[ ] 5. 浏览器能打开 http://localhost:5178/
[ ] 6. 点「轻量仿真执行」后自动跳到三维页
[ ] 7. 三维显示青岚市地图（有建筑）
[ ] 8. 状态行「轻量仿真 · 已连接」
[ ] 9. 播放条在走（00:00 → 00:28）
[ ] 10. MR-01 图标在地图上移动
[ ] 11. 三句标准用例都能复现
[ ] 12. Network 里没有 execute / actions 请求
```

**12 项全过 = 安装成功。**

**有任何一项不过，翻第 8 章的常见问题，或者把那一项的具体现象记录下来。**

---

# 附录 A：端口一览

| 端口 | 服务 | 谁启动 |
|---|---|---|
| 18116 | 模型服务 | llama-server |
| 18767 | 青岚市只读预览入口 | qinglan_preview_server |
| 5178 | 主控台网页 | http.server |
| 5179 | 三维网页 | http.server |
| 8765 | Runtime（真飞路线才用） | uav_runtime.http.server |
| 18766 | 算法服务（真飞路线才用） | sitl_three_stations_http |

# 附录 B：目录结构（你要知道的部分）

```
2026UAVSwarm/
├── model/                              ← 你自己建的，放 .gguf
├── engine/                             ← 你自己建的，放 llama-server
├── src/uav_runtime/                    ← Runtime 代码
│   └── http/qinglan_preview_server.py  ← 青岚入口
├── frontend/swarm-console/
│   ├── app.js                          ← 主控台
│   └── simulation-3d/
│       ├── dist/                       ← 三维构建产物（已含在 git 里）
│       └── src/catalogs/
│           └── qinglan-city-entities-v1.json  ← 青岚市地标目录
├── docs/                               ← 文档
├── tests/                              ← 测试
└── scenarios/                          ← 场景数据
```

# 附录 C：一句话总结怎么启动

```
终端1: engine\llama-server.exe -m model\Qwen3.5-4B-Q4_K_M.gguf --alias qwen3.5-4b-q4-lab --host 127.0.0.1 --port 18116 --offline --no-webui --ctx-size 4096 --parallel 1 --threads 4 --gpu-layers all --reasoning off
终端2: $env:PYTHONPATH="$PWD\src"; python -B -m uav_runtime.http.qinglan_preview_server --catalog-file "$PWD\frontend\swarm-console\simulation-3d\src\catalogs\qinglan-city-entities-v1.json" --port 18767
终端3: python -m http.server 5178 --directory frontend/swarm-console
终端4: python -m http.server 5179 --directory frontend/swarm-console/simulation-3d/dist
浏览器: http://localhost:5178/
```

---

# 附录 D：离线打包清单（给搬运的人）

**如果要拷到不能上网的电脑，按这张表准备。**

## D.1 必须带

| # | 资产 | 大小 | 在哪 |
|---|---|---|---|
| 1 | 整个仓库（含 dist，不含 `.git`/`node_modules`） | **约 100 MB** | `git clone` 或直接拷目录 |
| 2 | 模型 `Qwen3.5-4B-Q4_K_M.gguf` | **2,740,937,888 字节 ≈ 2.55 GiB** | 你下载后放的 `model/` |
| 3 | `llama-server` 全套 | **约 1.1 GB** | 你下载后解的 `engine/` |

**如果需要版本历史，`.git` 另有约 132 MB。**

**只有要跑真飞仿真（第 7 章）才额外需要：**

| # | 资产 | 说明 |
|---|---|---|
| 4 | `pymavlink >= 2.4.40` | `pip install pymavlink`，离线需带 wheel |
| 5 | PX4-Autopilot @ `171f0f38` | 已编译，通常 `~/PX4-Autopilot`；**commit 必须匹配**否则批准校验失败 |
| 6 | Gazebo `8.14.0` | 通常随 PX4 一起装 |
| 7 | WSL2 + Ubuntu 22.04 + NVIDIA 驱动 | Windows 上跑 PX4 用 |

**不带 4~7 也能跑路线 A（青岚市轻量仿真），只是不能真飞。**

**⚠️ 关于三维构建产物：**

```
frontend/swarm-console/simulation-3d/dist/     422 个文件，20 MB
```

**这个目录已经在 Git 仓库里了**（2026-12-05 起，提交 `ba3f924` 之后）。
所以 `git clone` 下来的仓库自带它，**不需要另外拷，也不需要装 Node 重新构建**。

**但如果你用的是 2026-12-05 之前的旧代码，`dist` 是被 `.gitignore` 忽略的，clone 下来是空的。**
那时候的症状是：三维页面显示「当前三维构建未提供兼容的轻量仿真入口」。
**解决办法只有两个：装上 Node.js 跑 `npm run build`；或者从有构建的机器上把 `dist` 拷过来。**

**验证有没有带对：**

```bash
ls frontend/swarm-console/simulation-3d/dist/index.html
```

文件在 = 带了；不存在 = 没带。

## D.2 不用带

| 项 | 体积 | 为什么 |
|---|---|---|
| `frontend/swarm-console/node_modules/` | — | 主控台是纯静态，不需要 |
| `frontend/swarm-console/simulation-3d/node_modules/` | **253 MB** | dist 已构建，不需要 |
| `patent_review_*`（3 个目录） | 45 MB | 专利评审材料，不属于产品代码 |
| `audit/runtime.audit.jsonl` | — | 运行日志，运行时自己生成 |
| `_ops/` 之类的工作区临时脚本 | — | 测试用，未跟踪 |
| 其他两个模型（0.8B / MiniCPM5-1B） | — | 只是对比实验用，演示不需要 |
| PX4 / Gazebo | — | 只跑路线 A 不需要 |

## D.3 拷完之后的工作目录长什么样

```
2026UAVSwarm/
├── model/
│   └── Qwen3.5-4B-Q4_K_M.gguf      ← 你放的
├── engine/
│   ├── llama-server.exe             ← 你解压的
│   ├── *.dll
│   └── ...
├── docs/
│   ├── INSTALL_OFFLINE_ZH-CN.md     ← 本文档
│   ├── TEST_OUTLINE_ZH-CN.md        ← 测试大纲
│   └── ACCEPTANCE_PLAN_ZH-CN.md     ← 验收方案
├── src/                             ← Runtime 代码
├── frontend/
│   └── swarm-console/
│       ├── app.js
│       └── simulation-3d/
│           └── dist/                ← Git 里自带的，不用管
└── ...
```

## D.4 搬运后第一件事

```bash
# 1. 确认 dist 在（三维能不能起就看这个）
ls frontend/swarm-console/simulation-3d/dist/index.html

# 2. 确认模型在
ls model/*.gguf

# 3. 确认引擎能跑
./engine/llama-server --version

# 4. 然后回到第 5 章开始启动
```
