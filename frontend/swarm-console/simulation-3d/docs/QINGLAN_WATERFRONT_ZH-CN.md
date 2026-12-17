# 青岚市 · 台北印象

## 看哪一片

在现有青岚市上做的虚构滨海街区。建筑、远景与水面均为本地程序生成，不是卫星照片贴图或台北一比一测绘。参考资料不进入安装包：

- [台北市年鉴的盆地卫星图](https://www-ws.gov.taipei/Download.ashx?icon=..pdf&n=44CK6Ie65YyX5biC5bm06ZGRMjAyMeOAi%2BiLseaWh%2BeJiOmbu%2BWtkOabuC5wZGY%3D&u=LzAwMS9VcGxvYWQvNDMwL3JlbGZpbGUvNDE2NTMvOTA1OTQ0Ni8xYzNmZTExMy0wMGI3LTRmYTgtODIxNi00Nzc0MzUwZTNiNTMucGRm#page=49)与[空拍夕照](https://www.vogue.com.tw/lifestyle/article/iride-%E9%A3%9B%E8%B6%8A%E8%87%BA%E7%81%A3)：密集街廓、河道与层叠山线。
- [信义区台北 101](https://www.travel.taipei/zh-tw/attraction/details/217)是云竹塔的造型参照：青绿幕墙、八段外扩塔身和收分尖顶。
- [松山饶河街夜市](https://www.travel.taipei/zh-tw/media/audio-guide/details/135)、[夜市东口街景](https://commons.wikimedia.org/wiki/File:East_Entrance_of_Raohe_Street_Night_Market_20170530_night.jpg)和[河滨步行桥](https://www.travel.taipei/zh-tw/pictorial/article/67603)：河灯夜市、繁体灯牌、摊棚和红拱桥。
- [新北淡水渔人码头](https://newtaipei.travel/zh-tw/Attractions/Detail/109659)：把河口、港池和海湾压缩到城西。现实中的信义区并不临海。岛屿、街名和景物间距均为创作。

## 本地体验

在本子应用目录安装锁定依赖后运行 `npm run dev`，以终端显示的地址为准，退出时按 Ctrl+C。以下为相对于该地址的查询参数：

| 画面 | 地址后缀 |
| --- | --- |
| 云竹塔日落环拍 | `/?mode=demo&focus=1&view=downtown&sky=dusk&orbit=1` |
| 河灯夜市 | `/?mode=demo&focus=1&view=market&sky=night` |
| 河口渔港 | `/?mode=demo&focus=1&view=harbor&sky=dusk` |
| 原城市操作界面 | `/?mode=demo` |

右侧展开图标进入观景，底部选择地点和时段。城市总览、云竹塔、天际线、全域俯瞰支持环拍。触碰地图、滚轮、切换视点会停下环拍，Esc 返回常规面板。观景不隐藏轻量来源状态；环拍只改变相机，不产生飞机数据。日照是美术预设，不是天文时间，阴影为独立选项。水面波纹与夜间反光是着色近似，不模拟水动力。街边人物、港内船舶和道路车辆是静态布景。

独立演示参数只在显式 `mode=demo` 下生效。普通嵌入入口在首次握手给父页短暂响应时间，优先接收新鲜、对齐的公共位姿；没有可用数据时仍显示原有城市演示。已进入 LIVE 的页面不会因断线回到演示。明确 LIVE、SITL 预览、轻量绑定入口沿用原有契约。车辆、目标或场景对齐不以着色器或屏幕效果为依据。

部署要重新构建或使用对应新静态包，不能从目录握手推断加载了本轮 JS。离线机器可在**解压出 index.html 的目录**运行 `python -m http.server 5197 --bind 127.0.0.1`，访问 `http://127.0.0.1:5197/?mode=demo`。不要直接双击 HTML。按[部署验收](OFFLINE_DEPLOYMENT_ZH-CN.md)核对实际加载的 JS 指纹。

## 交给后端仿真负责人的提示词

> 请只在仿真侧做一个隔离的青岚合成园区几何对照试验，不替换 simple_recon_v0_1，不启动飞控、不接真机、不签发批准。先读 frontend/swarm-console/simulation-3d/docs/samples/qinglan-campus-task-area.proposal.json 的 status、范围与坐标定义，以及 src/campus-layout.js，逐对象核对稳定 ID、地面、基底、尺寸、朝向与起降区净空。该 proposal 待确认，不是完整城市。请先列出源数据与当前 Gazebo 世界的差异和缺口；仅对双方确认的对象生成独立静态 SDF 的 visual 与简化 collision，避免碰撞形状封死通道。坐标单位米，本地 ENU 为东、北、上，共同 NED 为北、东、下，前端锚点不是台北地理配准。不要按机头 yaw 旋转坐标或重复叠加 spawn offset。请用静态几何检查、射线或无动力接触测试给出各对象的几何偏差及证据，标注未覆盖对象和适用版本。结果未核准前不得宣称整市可碰撞、可飞或已与 LIVE 对齐。

核心街区沿用 3.6 km × 2.8 km 范围；面板楼数包含外围景观，不是 Gazebo 对象计数。`city-layout.js` 不含全部视觉几何。`waterfront.js` 中的云竹塔、夜市、港池、岛屿、外圈楼群和远山，以及 `city-geometry.js` 的看台、屋面、树木、灯杆等均未因此次改动获得碰撞体。未新增可绑定的任务目标，也没有修改现有目录、Runtime、飞行授权或主控台。
