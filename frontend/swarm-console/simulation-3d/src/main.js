import {
  ArcType,
  BoundingSphere,
  Cartesian2,
  Cartesian3,
  Cartographic,
  Cesium3DTileset,
  ClockRange,
  Color,
  DirectionalLight,
  EllipsoidTerrainProvider,
  GridImageryProvider,
  HeadingPitchRange,
  JulianDate,
  LabelStyle,
  Math as CesiumMath,
  Matrix4,
  PolylineDashMaterialProperty,
  ScreenSpaceEventHandler,
  ScreenSpaceEventType,
  Transforms,
  Viewer,
} from "cesium";
import "cesium/Build/Cesium/Widgets/widgets.css";
import "./styles.css";
import { createCampusScene } from "./campus-scene.js";
import { createCityScene } from "./city-scene.js";
import { CITY_VIEWS } from "./city-layout.js";
import {
  createIcons,
  Sun, Sunset, Moon, Store, Waves, Landmark, Scan, Maximize2, Minimize2, Orbit,
  Building2,
  Map,
  Layers,
  Mountain,
  Route,
  Crosshair,
  Home,
  Plus,
  Minus,
  Compass,
  Radio,
  ArrowUp,
  ArrowDown,
  Navigation,
  X,
} from "lucide";
import { DemoVehicleFeed } from "./demo-vehicle-feed.js";
import { applyLightweightPose, LIGHTWEIGHT_CATALOG, LIGHTWEIGHT_VEHICLE_ID, lightweightPose, lightweightRoute } from "./lightweight-route.js";
import { VEHICLE_CONTRACT_VERSION } from "./vehicle-contract.js";
import { VehicleLayer } from "./vehicle-layer.js";
import { createFlightActionClient } from "./flight-action.js";
import { QINGLAN_SCENE, RECON_SCENE } from "./scene-alignment.js";
import { createReferenceScene, REFERENCE_VIEW } from "./reference-scene.js";
import { createParentMessageHandler } from "./parent-bridge.js";
import { PlanPreviewLayer } from "./plan-preview-layer.js";
import { telemetryEvidence } from "./telemetry-evidence.js";
import {
  RuntimeVehicleSnapshotPoller,
  VehicleSnapshotState,
  createRuntimeSnapshotFetcher,
  hasUsableLiveSnapshot,
} from "./vehicle-snapshot-state.js";

const SCENE_ANCHOR = Object.freeze({
  longitude: 116.3913,
  latitude: 39.9075,
  altitude: 0,
});
const DISPLAY_ONLY_SCENE = Object.freeze({});

const sceneDefinitions = Object.freeze({
  city: {
    liveProfile: QINGLAN_SCENE,
    label: "青岚市",
    kind: "city",
    showVehicles: true,
    range: CITY_VIEWS.city.range,
  },
  campus: {
    liveProfile: DISPLAY_ONLY_SCENE,
    label: "任务园区",
    kind: "campus",
    showVehicles: true,
    range: 520,
  },
  recon: {
    label: "后端任务坐标", kind: "reference", showVehicles: true,
    liveProfile: RECON_SCENE, range: REFERENCE_VIEW.rangeM,
  },
  1.1: {
    label: "3D Tiles 1.1",
    kind: "tileset",
    url: "./tiles/1.1/MetadataGranularities/tileset.json",
    anchorToMission: true,
    showVehicles: true,
    range: 200,
  },
  "1.0": {
    label: "3D Tiles 1.0",
    kind: "tileset",
    url: "./tiles/1.0/TilesetWithDiscreteLOD/tileset.json",
    anchorToMission: false,
    showVehicles: false,
    range: 2800,
  },
});

const elements = {
  status: document.querySelector("#scene-status"),
  statusDot: document.querySelector("#status-dot"),
  sourceStatus: document.querySelector("#source-status"),
  error: document.querySelector("#scene-error"),
  playButton: document.querySelector("#play-button"),
  followButton: document.querySelector("#follow-button"),
  progress: document.querySelector("#timeline-progress"),
  missionTime: document.querySelector("#mission-time"),
  sourceKind: document.querySelector("#source-kind"),
  sourceConnection: document.querySelector("#source-connection"),
  sourceUpdated: document.querySelector("#source-updated"),
  vehicleSummary: document.querySelector("#vehicle-summary"),
  vehicleSelect: document.querySelector("#vehicle-select"),
  selectedId: document.querySelector("#selected-vehicle-id"),
  selectedType: document.querySelector("#selected-vehicle-type"),
  selectedMode: document.querySelector("#selected-vehicle-mode"),
  telemetryLat: document.querySelector("#telemetry-lat"),
  telemetryLon: document.querySelector("#telemetry-lon"),
  telemetryAlt: document.querySelector("#telemetry-alt"),
  telemetrySpeed: document.querySelector("#telemetry-speed"),
  telemetryBattery: document.querySelector("#telemetry-battery"),
  telemetrySource: document.querySelector("#telemetry-source"),
  telemetryAgent: document.querySelector("#telemetry-agent"),
  telemetryPanel: document.querySelector(".telemetry-panel"),
  liveButton: document.querySelector("#live-button"),
  demoButton: document.querySelector("#demo-button"),
  takeoffAltitude: document.querySelector("#takeoff-altitude"),
  takeoffButton: document.querySelector("#action-takeoff"),
  landButton: document.querySelector("#action-land"),
  actionResult: document.querySelector("#action-result"),
  gotoArmed: document.querySelector("#goto-armed"),
  gotoConfirm: document.querySelector("#goto-confirm"),
  gotoCancel: document.querySelector("#goto-cancel"),
  gotoTarget: document.querySelector("#goto-target"),
};

const viewer = new Viewer("cesium-container", {
  animation: false,
  baseLayer: false,
  baseLayerPicker: false,
  fullscreenButton: false,
  geocoder: false,
  homeButton: false,
  infoBox: false,
  navigationHelpButton: false,
  sceneModePicker: false,
  selectionIndicator: false,
  terrainProvider: new EllipsoidTerrainProvider(),
  timeline: false,
});

viewer.scene.backgroundColor = Color.fromCssColorString("#c1cbd0");
viewer.scene.globe.baseColor = Color.fromCssColorString("#9cab91");
viewer.imageryLayers.addImageryProvider(
  new GridImageryProvider({
    color: Color.TRANSPARENT,
    glowColor: Color.TRANSPARENT,
    backgroundColor: Color.fromCssColorString("#9cab91"),
  }),
);
viewer.scene.skyBox.show = false;
viewer.scene.globe.showGroundAtmosphere = false;
viewer.scene.skyAtmosphere.show = false;
viewer.scene.fog.enabled = false;
viewer.scene.requestRenderMode = false;
viewer.scene.screenSpaceCameraController.enableCollisionDetection = true;
viewer.scene.screenSpaceCameraController.minimumZoomDistance = 35;
viewer.scene.screenSpaceCameraController.maximumZoomDistance = 16000;

const sceneOrigin = Cartesian3.fromDegrees(
  SCENE_ANCHOR.longitude,
  SCENE_ANCHOR.latitude,
  SCENE_ANCHOR.altitude,
);
const missionFrame = Transforms.eastNorthUpToFixedFrame(sceneOrigin);
let vehicleFrame = missionFrame;
const reconOrigin = Cartesian3.fromDegrees(RECON_SCENE.anchor.longitude, RECON_SCENE.anchor.latitude, RECON_SCENE.anchor.altitude);
const reconFrame = Transforms.eastNorthUpToFixedFrame(reconOrigin);
viewer.scene.light = new DirectionalLight({
  direction: Cartesian3.normalize(
    Matrix4.multiplyByPointAsVector(
      missionFrame,
      new Cartesian3(0.5, 0.35, -1),
      new Cartesian3(),
    ),
    new Cartesian3(),
  ),
  intensity: 1.1,
});
viewer.shadowMap.enabled = false;

function enuToWorld(eastM, northM, upM) {
  return Matrix4.multiplyByPoint(
    missionFrame,
    new Cartesian3(eastM, northM, upM),
    new Cartesian3(),
  );
}

function positionToWorld(position) {
  if (position.frame === "WGS84") {
    return Cartesian3.fromDegrees(
      position.longitudeDeg,
      position.latitudeDeg,
      position.altitudeM,
    );
  }
  return Matrix4.multiplyByPoint(vehicleFrame, new Cartesian3(position.eastM, position.northM, position.upM), new Cartesian3());
}

const campusScene = createCampusScene(viewer, (position) =>
  enuToWorld(position[0], position[1], position[2]),
);
let cityScene;
function showCity(visible) {
  if (!cityScene && visible) {
    cityScene = createCityScene(viewer, missionFrame, p => enuToWorld(...p));
    const { buildings, trees } = cityScene.stats;
    document.querySelector("#city-statistics").textContent =
      `${buildings.toLocaleString()} 栋建筑 · ${trees.toLocaleString()} 株乔木（含远景）`;
  }
  cityScene?.setVisible(visible);
}
const referenceScene = createReferenceScene(viewer, p => Matrix4.multiplyByPoint(reconFrame, new Cartesian3(...p), new Cartesian3()));
const vehicleLayer = new VehicleLayer(viewer, positionToWorld);
const demoFeed = new DemoVehicleFeed();
const embedded = window.parent !== window;
const queryParameters = new URLSearchParams(window.location.search);
const requestedMode = queryParameters.get("mode");
const planPreviewMode = queryParameters.get("planPreview");
const planPreviewEnabled = embedded && ["fixture", "runtime"].includes(planPreviewMode);
const lightweightOnly = requestedMode === "lightweight" && !planPreviewEnabled;
const lightweightStatus = document.querySelector("#lightweight-status");
const flightControls = document.querySelectorAll("[data-flight-control]");
const replayColor = Color.fromCssColorString("#bd641f");
const replaySources = { local_model: "本地模型", rules: "规则识别", explicit: "显式指定" };
const replayIds = new Set();
const replayEntities = [];
let cityReplay = null;
let discoverLive = false;
const planPreviewStatus = document.querySelector("#plan-preview-status");
const planPreviewLayer = planPreviewEnabled ? new PlanPreviewLayer(
  viewer.entities,
  (east, north, up) => Matrix4.multiplyByPoint(reconFrame, new Cartesian3(east, north, up), new Cartesian3()),
  preview => {
    planPreviewStatus.hidden = !preview;
    if (preview && planPreviewMode === "runtime") planPreviewStatus.textContent = "计划预览 · Runtime（未授权）";
  },
  planPreviewMode,
) : null;
if (lightweightOnly) {
  elements.liveButton.disabled = true;
  document.querySelector('#scene-select option[value="recon"]').disabled = true;
}
const runtimeApiBaseUrl =
  queryParameters.get("runtimeApiBaseUrl") ||
  import.meta.env.VITE_RUNTIME_API_BASE_URL ||
  "/api";
const snapshotState = new VehicleSnapshotState({ scene: QINGLAN_SCENE });

const startTime = JulianDate.now();
const stopTime = JulianDate.addSeconds(
  startTime,
  demoFeed.durationSeconds,
  new JulianDate(),
);
viewer.clock.startTime = startTime.clone();
viewer.clock.stopTime = stopTime.clone();
viewer.clock.currentTime = startTime.clone();
viewer.clock.clockRange = ClockRange.LOOP_STOP;
viewer.clock.multiplier = 1;
viewer.clock.shouldAnimate = false;

let activeTileset;
// Each source keeps its own frame: Qinglan's local illustration never fills the recon fleet.
let activeSceneId = "recon";
let activeViewId = "campus";
let sceneLoadGeneration = 0;
let followEnabled = false;
let lastDemoUpdateSeconds = -1;
let latestSnapshot;
let lastRenderedStale = null;

function formatMissionTime(seconds) {
  const safeSeconds = Math.max(0, seconds);
  const minutes = Math.floor(safeSeconds / 60);
  const remainingSeconds = Math.floor(safeSeconds % 60);
  return `${String(minutes).padStart(2, "0")}:${String(remainingSeconds).padStart(2, "0")}`;
}

function sourceClass(kind) {
  return ["demo", "simulation", "physical", "hybrid"].includes(kind)
    ? kind
    : "unknown";
}

function typeLabel(vehicleType) {
  return (
    {
      multirotor: "多旋翼",
      fixed_wing: "固定翼",
      vtol: "垂直起降固定翼",
      ugv: "无人车",
      usv: "无人艇",
      uuv: "水下航行器",
      unknown: "未知平台",
    }[vehicleType] || vehicleType
  );
}

function refreshVehicleControls() {
  const records = vehicleLayer.getRecords();
  const selectedId = vehicleLayer.selectedVehicleId;
  elements.vehicleSelect.replaceChildren();
  for (const record of records) {
    const option = document.createElement("option");
    option.value = record.vehicle.id;
    option.textContent = `${record.vehicle.displayName} · ${typeLabel(record.vehicle.vehicleType)}`;
    option.selected = record.vehicle.id === selectedId;
    elements.vehicleSelect.append(option);
  }
  elements.vehicleSelect.disabled = records.length === 0;

  // 只有当选中载具确实在选择列表中时才回写 .value。
  // 若选中的载具因标定过期暂时不在列表里，直接赋值 "" 或让它落到第一个
  // option，会在下一次快照时把用户的选择顶掉，表现为"选谁都是第一架"。
  if (records.some((record) => record.vehicle.id === selectedId)) {
    elements.vehicleSelect.value = selectedId;
  } else if (!selectedId && records.length > 0) {
    vehicleLayer.setSelected(records[0].vehicle.id);
    elements.vehicleSelect.value = vehicleLayer.selectedVehicleId;
  }

  const typeCount = new Set(records.map((record) => record.vehicle.vehicleType))
    .size;
  const staleCount = records.filter((record) =>
    vehicleLayer.isRecordStale(record),
  ).length;
  elements.vehicleSummary.textContent = staleCount
    ? `${records.length} 个节点 · ${typeCount} 种平台 · ${staleCount} STALE`
    : `${records.length} 个节点 · ${typeCount} 种平台`;
}

function refreshSelectedTelemetry() {
  const record = vehicleLayer.getSelectedRecord();
  if (!record) {
    elements.selectedId.textContent = "NO VEHICLE";
    elements.selectedType.textContent = "--";
    elements.selectedMode.textContent = "OFFLINE";
    for (const element of [
      elements.telemetryLat,
      elements.telemetryLon,
      elements.telemetryAlt,
      elements.telemetrySpeed,
      elements.telemetryBattery,
      elements.telemetrySource,
      elements.telemetryAgent,
      document.querySelector("#telemetry-age"),
      document.querySelector("#telemetry-alignment"),
    ]) {
      element.textContent = "--";
    }
    elements.telemetryPanel.dataset.state = "offline";
    return;
  }

  const { vehicle, worldPosition } = record;
  const stale = vehicleLayer.isRecordStale(record);
  const cartographic = worldPosition ? Cartographic.fromCartesian(worldPosition) : null;
  elements.selectedId.textContent = vehicle.displayName;
  elements.selectedType.textContent = typeLabel(vehicle.vehicleType);
  elements.selectedMode.textContent = stale
    ? `${vehicle.telemetry.mode} · STALE`
    : vehicle.telemetry.mode;
  elements.telemetryPanel.dataset.state = stale ? "stale" : "fresh";
  elements.telemetryLat.textContent = cartographic ? `${CesiumMath.toDegrees(cartographic.latitude).toFixed(6)}°` : "--";
  elements.telemetryLon.textContent = cartographic ? `${CesiumMath.toDegrees(cartographic.longitude).toFixed(6)}°` : "--";
  const height = vehicle.position?.frame === "ENU" ? vehicle.position.upM : vehicle.position?.altitudeM;
  elements.telemetryAlt.textContent = cartographic && Number.isFinite(height) ? `${height.toFixed(1)} m` : "--";
  document.querySelector("#telemetry-alignment").textContent = snapshotState.mode === "demo" ? "本地示意坐标"
    : vehicle.alignment?.reason || (worldPosition ? "公共位置已校验" : "场景未对齐");
  document.querySelector("#telemetry-age").textContent = vehicle.telemetry.ageMs == null ? "--" : `${((vehicle.telemetry.ageMs + Date.now() - record.receivedAtMs) / 1000).toFixed(1)} s`;
  elements.telemetrySpeed.textContent = `${vehicle.velocity.groundSpeedMps.toFixed(1)} m/s`;
  elements.telemetryBattery.textContent =
    vehicle.telemetry.batteryPercent >= 0
      ? `${vehicle.telemetry.batteryPercent.toFixed(0)}%`
      : "--";
  elements.telemetrySource.textContent = vehicle.source.label;
  elements.telemetryAgent.textContent = vehicle.agent.id
    ? `${vehicle.agent.status} · ${vehicle.agent.id}`
    : "未提供";
}

/**
 * 选择载具。
 *
 * 两侧各有自己的选中项：主控制台的节点列表、三维视图的下拉框与点选。
 * 任一侧切换时另一侧原本不会跟随，表现为"右边选了 UAV-02，左边还停在前一台"。
 *
 * 同步规则：把"由谁发起"讲清楚，避免来回弹。
 *   - 用户在本视图内操作（下拉框、点选载具）→ 通知父页面（notifyParent=true）
 *   - 父页面推过来 → 只在本视图应用，不再回推（notifyParent=false）
 *
 * `notifyParent` 是**显式参数**而不是靠全局状态猜：靠状态猜的同步逻辑很容易
 * 因为时序（父页面消息到达时刚好有一次本视图操作在途）形成环路。
 */
function setSelectedVehicle(vehicleId, { notifyParent = true } = {}) {
  vehicleLayer.setSelected(vehicleId);
  // 不要无条件回写 .value —— vehicleId 无效时 setSelected() 会把内部选择置空，
  // 而给 <select> 赋空值会让浏览器自动选中第一个 option，造成选择被静默顶掉。
  if (elements.vehicleSelect.querySelector(`option[value="${CSS.escape(vehicleLayer.selectedVehicleId)}"]`)) {
    elements.vehicleSelect.value = vehicleLayer.selectedVehicleId;
  }
  refreshSelectedTelemetry();
  if (followEnabled) {
    viewer.trackedEntity =
      vehicleLayer.getSelectedRecord()?.worldPosition ? vehicleLayer.getSelectedRecord().entity : undefined;
  }
  if (notifyParent) {
    notifyParentOfSelection(vehicleLayer.selectedVehicleId || null);
  }
}

/** 把本视图的选中项推给父页面（独立打开时是空操作）。 */
function notifyParentOfSelection(nodeId) {
  if (!embedded || snapshotState.mode !== "live") return;
  const parentOrigin = document.referrer ? new URL(document.referrer).origin : "*";
  window.parent.postMessage(
    { type: "uav-swarm/selection-changed", payload: { nodeId: nodeId || null } },
    parentOrigin,
  );
}

function connectionLabel(status) {
  return (
    {
      demo: "本地演示",
      connecting: "正在连接 Runtime",
      waiting: "等待主控制台",
      connected: "数据已连接",
      reconnecting: "连接波动，正在重试",
      stale: "数据已过期，位置已冻结",
      disconnected: "数据源断开",
    }[status.connection] || status.connection
  );
}

function formatLastUpdate(status) {
  if (status.lastAcceptedAtMs === null) {
    return "最后更新：--";
  }
  const time = new Date(status.lastAcceptedAtMs).toLocaleTimeString("zh-CN", {
    hour12: false,
  });
  const ageSeconds = Math.max(0, (status.ageMs || 0) / 1000);
  return `最后更新：${time} · ${ageSeconds.toFixed(1)}s 前`;
}

function updateSourceUi(snapshot) {
  const kind = sourceClass(snapshot.source.kind);
  elements.sourceKind.textContent = snapshot.source.label;
  elements.sourceKind.dataset.kind = kind;
}

function refreshSourceStatus(nowMs = Date.now()) {
  const status = snapshotState.statusAt(nowMs);
  const local = status.mode === "demo";
  vehicleLayer.refreshFreshness();
  const mismatched = vehicleLayer.getRecords().filter(record => record.vehicle.alignment?.aligned === false || (record.vehicle.publicValidUntilMs != null && nowMs > record.vehicle.publicValidUntilMs));
  const alignmentElement = document.querySelector("#scene-alignment");
  alignmentElement.dataset.state = status.mode === "demo" ? "demo" : mismatched.length || !latestSnapshot ? "mismatch" : "aligned";
  alignmentElement.textContent = local ? "本地示意坐标 · 非 SITL" : mismatched.length
    ? `场景未对齐 · ${mismatched[0].vehicle.alignment?.reason || "标定已过期"}`
    : !latestSnapshot ? "场景未对齐 · 等待公共坐标证据" : vehicleLayer.getRecords().length ? "公共坐标已校验 · 物理场景未验收" : "等待载具坐标";
  const sourceLabel =
    latestSnapshot?.source.label ||
    (status.transport === "runtime" ? "RUNTIME API" : "MAIN CONSOLE");

  if (!latestSnapshot && status.mode === "live") {
    elements.sourceKind.textContent = sourceLabel;
    elements.sourceKind.dataset.kind = "unknown";
  }
  elements.sourceConnection.textContent = connectionLabel(status);
  elements.sourceConnection.dataset.state = status.connection;
  elements.sourceUpdated.textContent = formatLastUpdate(status);
  elements.statusDot.dataset.state = status.connection;
  elements.sourceStatus.textContent =
    local
      ? "轻量仿真 · 示意回放"
      : status.stale
        ? "LIVE · STALE"
        : status.connection === "connected"
          ? "LIVE"
        : status.connection.toUpperCase();
  if (status.mode === "live" && mismatched.length) {
    elements.sourceStatus.textContent = "LIVE · 场景未对齐";
    elements.statusDot.dataset.state = "stale";
  }

  elements.liveButton.classList.toggle("active", status.mode === "live");
  elements.demoButton.classList.toggle("active", local);
  for (const control of flightControls) control.hidden = planPreviewEnabled || local;
  elements.playButton.disabled = !local || (lightweightOnly && !cityReplay);
  elements.playButton.textContent =
    status.mode === "live"
      ? "实时"
      : cityReplay?.pose?.phase === "finished"
        ? "重播"
        : viewer.clock.shouldAnimate
        ? "暂停"
        : "播放";
  elements.progress.classList.toggle(
    "live",
    status.mode === "live" && !status.stale,
  );
  elements.progress.classList.toggle("stale", status.stale);

  if (status.mode === "live") {
    elements.progress.style.width =
      status.lastAcceptedAtMs === null ? "0%" : "100%";
    elements.missionTime.value = status.stale
      ? `STALE · ${(status.ageMs / 1000).toFixed(1)}s`
      : status.connection === "connected"
        ? `${new Date(latestSnapshot.timestampMs).toLocaleTimeString("zh-CN", { hour12: false })} / LIVE`
        : "-- / LIVE";
  }

  if (lastRenderedStale !== status.stale) {
    lastRenderedStale = status.stale;
    vehicleLayer.setDataStale(status.stale);
    refreshVehicleControls();
    refreshSelectedTelemetry();
  }
}

function applyAcceptedSnapshot(snapshot) {
  latestSnapshot = snapshot;
  vehicleLayer.applySnapshot(snapshot);
  updateSourceUi(snapshot);
  refreshVehicleControls();
  refreshSelectedTelemetry();
}

function handleRawSnapshot(rawSnapshot, transport) {
  let result;
  try {
    if (transport !== "demo" && snapshotState.mode === "demo") {
      if (!discoverLive || !hasUsableLiveSnapshot(rawSnapshot, RECON_SCENE, Date.now())) {
        return { accepted: false, reason: discoverLive ? "waiting-for-live-pose" : "city-local-source",
          snapshot: snapshotState.lastSnapshot ?? snapshotState.emptySnapshot() };
      }
      enterLiveScene(transport);
    }
    result = snapshotState.ingest(rawSnapshot, { transport });
  } catch (error) {
    snapshotState.markTransportError(error, { transport });
    refreshSourceStatus();
    throw error;
  }

  if ((transport === "parent" || transport === "bridge") && (result.accepted || snapshotState.transport === transport)) {
    runtimePoller.stop();
  }
  if (result.accepted) {
    applyAcceptedSnapshot(result.snapshot);
  }
  refreshSourceStatus();
  return result;
}

function applyExternalSnapshot(rawSnapshot, transport = "bridge") {
  const result = handleRawSnapshot(rawSnapshot, transport);
  return {
    accepted: result.accepted,
    reason: result.reason,
    vehicleCount: result.snapshot.vehicles.length,
    timestampMs: result.snapshot.timestampMs,
  };
}

function clearDisplayedFleet(label) {
  latestSnapshot = undefined;
  vehicleLayer.applySnapshot(snapshotState.emptySnapshot(label));
  refreshVehicleControls();
  refreshSelectedTelemetry();
}

function enterLiveScene(transport) {
  discoverLive = false;
  clearLightweightReplay();
  snapshotState.activateLive(transport);
  viewer.clock.shouldAnimate = false;
  lastDemoUpdateSeconds = -1;
  lastRenderedStale = null;
  if (activeSceneId !== "recon" || sceneLoadGeneration === 0) void loadScene("recon");
  clearDisplayedFleet(embedded ? "MAIN CONSOLE" : "RUNTIME API");
  vehicleLayer.setSelected("");
}

function useLive() {
  if (lightweightOnly) return;
  runtimePoller.stop();
  enterLiveScene(embedded ? "parent" : "runtime");
  if (!embedded) {
    runtimePoller.start();
  }
  refreshSourceStatus();
}

function useDemo({ sceneId = activeSceneId === "campus" ? "campus" : "city", auto = false } = {}) {
  planPreviewLayer?.clear();
  clearLightweightReplay();
  runtimePoller.stop();
  discoverLive = auto;
  snapshotState.activateDemo();
  focusButton.hidden = sceneId !== "city";
  if (activeSceneId !== sceneId || sceneLoadGeneration === 0) void loadScene(sceneId);
  cancelGotoTarget();
  elements.gotoArmed.checked = false;
  viewer.clock.currentTime = startTime.clone();
  viewer.clock.shouldAnimate = !lightweightOnly;
  lastDemoUpdateSeconds = -1;
  lastRenderedStale = null;
  clearDisplayedFleet("LOCAL DEMO");
  vehicleLayer.setSelected("");
  updateDemo(viewer.clock, true);
  if (lightweightOnly) setLightweightStatus("等待已绑定的城市目标");
  if (discoverLive && !embedded) runtimePoller.start();
}

function setLightweightStatus(text) {
  lightweightStatus.hidden = !text;
  if (lightweightStatus.textContent !== text) lightweightStatus.textContent = text;
}

function clearLightweightReplay() {
  cityReplay = null;
  for (const entity of replayEntities.splice(0)) viewer.entities.remove(entity);
  setLightweightStatus("");
}

function receiveLightweightReplay(payload) {
  if (activeSceneId !== "city" || snapshotState.mode !== "demo") return false;
  const next = lightweightRoute(payload);
  if (!next) {
    clearLightweightReplay();
    viewer.clock.shouldAnimate = false;
    vehicleLayer.clearTrails();
    elements.progress.style.width = "0%";
    elements.missionTime.value = "--";
    setLightweightStatus(payload === null ? "等待已绑定的城市目标" : "城市目标或地图版本不匹配 · 未回放");
    refreshSourceStatus();
    return payload === null;
  }
  if (replayIds.has(next.id)) return cityReplay?.route.id === next.id;
  replayIds.add(next.id);
  if (replayIds.size > 64) replayIds.delete(replayIds.values().next().value);

  const background = cityReplay?.background
    ?? demoFeed.snapshotAt(JulianDate.secondsDifference(viewer.clock.currentTime, startTime));
  clearLightweightReplay();
  vehicleLayer.clearTrails();
  cityReplay = { route: next, background, pose: null };
  // Catalog coordinates belong to the synthetic city frame, not the recon frame.
  const projected = ({ eastM, northM, upM }) => enuToWorld(eastM, northM, upM);
  const points = [next.legs[0].start, ...next.legs.map(leg => leg.end)].map(projected);
  replayEntities.push(viewer.entities.add({
    properties: { semantic: "lightweight_illustration" },
    polyline: { positions: points, arcType: ArcType.NONE, width: 3,
      material: new PolylineDashMaterialProperty({ color: replayColor, dashLength: 16 }) },
  }));
  for (const target of next.targets) {
    replayEntities.push(viewer.entities.add({
      properties: { semantic: "lightweight_illustration", entity_id: target.id },
      position: projected({ ...target.position, upM: target.position.upM + 0.5 }),
      point: { color: replayColor, outlineColor: Color.WHITE, outlineWidth: 2, pixelSize: 10, disableDepthTestDistance: Infinity },
    }));
  }
  focusCityView("campus");
  const bounds = BoundingSphere.fromPoints(points);
  const aspect = Math.max(0.45, viewer.scene.canvas.clientWidth / viewer.scene.canvas.clientHeight);
  viewer.camera.lookAt(bounds.center, new HeadingPitchRange(-0.36, -0.8, Math.max(440, bounds.radius * Math.max(2.9, 2.25 / aspect))));
  setSelectedVehicle(LIGHTWEIGHT_VEHICLE_ID, { notifyParent: false });
  viewer.clock.currentTime = startTime.clone();
  viewer.clock.shouldAnimate = true;
  lastDemoUpdateSeconds = -1;
  updateDemo(viewer.clock);
  return true;
}

function updateDemo(clock, force = false) {
  if (!sceneLoadGeneration || snapshotState.mode !== "demo" || (lightweightOnly && !cityReplay && !force)) return;
  const elapsed = JulianDate.secondsDifference(clock.currentTime, startTime);
  if (!force &&
    lastDemoUpdateSeconds >= 0 &&
    Math.abs(elapsed - lastDemoUpdateSeconds) < (cityReplay ? 0.034 : 0.12)
  ) {
    return;
  }
  lastDemoUpdateSeconds = elapsed;
  if (cityReplay) {
    const pose = lightweightPose(cityReplay.route, elapsed * 1000);
    cityReplay.pose = pose;
    handleRawSnapshot(applyLightweightPose(cityReplay.background, pose, Date.now()), "demo");
    const target = cityReplay.route.targets.find(item => item.id === pose.waypointId)?.label;
    const phase = {
      takeoff: "示意起飞", approach: `前往 ${target}`, visit: `经过 ${target}`,
      return: "返回园区", land: "示意降落", finished: "示意回放结束",
    }[pose.phase];
    setLightweightStatus(`${replaySources[cityReplay.route.source]} · ${phase}`);
    elements.progress.style.width = `${pose.progress * 100}%`;
    const seconds = cityReplay.route.durationMs / 1000;
    elements.missionTime.value = `${formatMissionTime(Math.min(seconds, elapsed))} / ${formatMissionTime(seconds)}`;
    if (pose.phase === "finished") {
      clock.shouldAnimate = false;
      refreshSourceStatus();
    }
    return;
  }
  const result = handleRawSnapshot(demoFeed.snapshotAt(elapsed), "demo");
  if (!result.accepted) {
    return;
  }
  const progress = Math.max(0, Math.min(1, elapsed / demoFeed.durationSeconds));
  elements.progress.style.width = `${progress * 100}%`;
  elements.missionTime.value = `${formatMissionTime(elapsed)} / ${formatMissionTime(demoFeed.durationSeconds)}`;
}

const runtimePoller = new RuntimeVehicleSnapshotPoller({
  fetchSnapshot: createRuntimeSnapshotFetcher({
    apiBaseUrl: runtimeApiBaseUrl,
  }),
  onSnapshot: async (rawSnapshot) => {
    handleRawSnapshot(rawSnapshot, "runtime");
  },
  onError: async (error) => {
    snapshotState.markTransportError(error, { transport: "runtime" });
    refreshSourceStatus();
  },
});

async function loadScene(sceneId) {
  const definition = sceneDefinitions[sceneId];
  if (!definition) return;
  planPreviewLayer?.setScene(definition.kind === "reference" ? RECON_SCENE : null);
  vehicleFrame = definition.kind === "reference" ? reconFrame : missionFrame;
  // 活动帧变了，逆矩阵必须跟着重算，否则取点换算仍基于旧场景的原点
  refreshSceneNedMatrix();
  if (snapshotState.setScene(definition.liveProfile || DISPLAY_ONLY_SCENE)) clearDisplayedFleet("等待场景快照");
  document.querySelector("#scene-select").value = sceneId;
  const generation = ++sceneLoadGeneration;
  elements.status.textContent = `正在加载 ${definition.label}`;
  elements.error.hidden = true;
  document.querySelector("#scene-title").textContent = definition.label;
  document.querySelector("#city-statistics").hidden =
    definition.kind !== "city";
  document.querySelector("#map-location").textContent = definition.label;

  if (activeTileset) {
    viewer.scene.primitives.remove(activeTileset);
    activeTileset = undefined;
  }
  setScenic(false);
  focusButton.hidden = definition.kind !== "city" || snapshotState.mode !== "demo";
  campusScene.setVisible(definition.kind === "campus");
  showCity(definition.kind === "city");
  referenceScene.setVisible(definition.kind === "reference");
  document.querySelector("#map-datum").textContent = definition.kind === "reference"
    ? "simple_recon_v0_1 · 局部参考面 · 未地理配准"
    : "青岚市 · 仅展示 · 未导入 Gazebo";
  document.querySelector(".map-caption-coordinate").textContent = definition.kind === "reference" ? "ENU / m / 场景相对高" : "116.3913° E / 39.9075° N";
  document.querySelector("#city-tools").hidden = definition.kind !== "city";
  vehicleLayer.setVisible(definition.showVehicles);

  if (["campus", "city", "reference"].includes(definition.kind)) {
    activeSceneId = sceneId;
    activeViewId = definition.kind === "city" ? "city" : "campus";
    elements.status.textContent = `${definition.label} · READY`;
    await focusScene();
    return;
  }

  try {
    const tileset = await Cesium3DTileset.fromUrl(definition.url, {
      maximumScreenSpaceError: 12,
    });
    if (generation !== sceneLoadGeneration) {
      tileset.destroy();
      return;
    }
    viewer.scene.primitives.add(tileset);
    if (definition.anchorToMission) {
      tileset.modelMatrix = Transforms.eastNorthUpToFixedFrame(sceneOrigin);
    }
    activeTileset = tileset;
    activeSceneId = sceneId;
    elements.status.textContent = `${definition.label} · READY`;
    await focusScene();
  } catch (error) {
    if (generation !== sceneLoadGeneration) return;
    elements.status.textContent = `${definition.label} · ERROR`;
    elements.error.textContent = `场景加载失败：${error.message}`;
    elements.error.hidden = false;
  }
}

async function focusScene() {
  followEnabled = false;
  elements.followButton.classList.remove("active");
  viewer.trackedEntity = undefined;
  const definition = sceneDefinitions[activeSceneId];
  if (definition.kind === "reference") {
    viewer.camera.lookAt(reconOrigin, new HeadingPitchRange(
      CesiumMath.toRadians(REFERENCE_VIEW.headingDeg),
      CesiumMath.toRadians(REFERENCE_VIEW.pitchDeg),
      definition.range,
    ));
    return;
  }

  if (definition.kind === "city") {
    focusCityView(activeViewId);
    return;
  }

  if (definition.kind === "campus" || definition.anchorToMission) {
    viewer.camera.lookAt(
      sceneOrigin,
      new HeadingPitchRange(
        CesiumMath.toRadians(-28),
        CesiumMath.toRadians(-48),
        definition.range,
      ),
    );
    return;
  }

  if (activeTileset) {
    await viewer.zoomTo(
      activeTileset,
      new HeadingPitchRange(
        CesiumMath.toRadians(-28),
        CesiumMath.toRadians(-34),
        definition.range,
      ),
    );
  }
}

function focusCityView(id) {
  const view = CITY_VIEWS[id];
  if (!view || activeSceneId !== "city") return;
  setOrbit(false);
  orbitButton.hidden = !["city","downtown","atlas","skyline"].includes(id);
  activeViewId = id;
  scenicView.value = id;
  followEnabled = false;
  elements.followButton.classList.remove("active");
  viewer.trackedEntity = undefined;
  viewer.camera.lookAt(
    enuToWorld(...view.target),
    new HeadingPitchRange(
      CesiumMath.toRadians(view.heading),
      CesiumMath.toRadians(view.pitch),
      view.range * Math.max(1, Math.min(1.45, viewer.canvas.clientWidth / viewer.canvas.clientHeight / 1.63)),
    ),
  );
  document.querySelectorAll("[data-view]").forEach((button) => {
    button.classList.toggle("active", button.dataset.view === id);
    button.setAttribute("aria-pressed", String(button.dataset.view === id));
  });
  document.querySelector("#map-location").textContent = view.label;
  viewer.scene.requestRender();
}

const shell = document.querySelector(".simulation-shell");
const focusButton = document.querySelector("#focus-map");
const scenicView = document.querySelector("#scenic-view");
const lighting = document.querySelector(".city-light");
const skyPresets = { day: 0, dusk: .5, night: 1 };
for (const [id, view] of Object.entries(CITY_VIEWS)) {
  scenicView.add(new Option(view.label, id));
}
scenicView.addEventListener("change", () => focusCityView(scenicView.value));

const orbitButton = document.querySelector("#city-orbit");
let stopOrbit;
function setOrbit(enabled) {
  stopOrbit?.();
  stopOrbit = undefined;
  const active = enabled && !orbitButton.hidden && shell.classList.contains("scenic");
  orbitButton.setAttribute("aria-pressed", String(active));
  orbitButton.title = active ? "停止环拍" : "环拍";
  if (!active) return;
  let previous = performance.now();
  stopOrbit = viewer.scene.preRender.addEventListener(() => {
    const now = performance.now();
    const dt = Math.min(100, now - previous);
    previous = now;
    viewer.camera.rotateRight(CesiumMath.toRadians(dt * .0035));
  });
}
orbitButton.addEventListener("click", () => setOrbit(!stopOrbit));
for (const event of ["pointerdown", "wheel"])
  viewer.canvas.addEventListener(event, () => setOrbit(false), {passive:true});
function setScenic(value) {
  if (value && (snapshotState.mode !== "demo" || activeSceneId !== "city")) return;
  if (shell.classList.contains("scenic") === value) return;
  setOrbit(false);
  shell.classList.toggle("scenic", value);
  focusButton.setAttribute("aria-pressed", String(value));
  focusButton.title = value ? "退出观景" : "城市观景";
  focusButton.setAttribute("aria-label", focusButton.title);
  if (value) orbitButton.before(lighting);
  else document.querySelector(".map-layers").before(lighting);
}
function setLighting(id) {
  if (!Object.hasOwn(skyPresets,id)) return;
  cityScene.setTwilight(skyPresets[id]);
  for (const button of lighting.querySelectorAll("button"))
    button.setAttribute("aria-pressed", String(button.dataset.sky === id));
}
lighting.querySelectorAll("button").forEach(button =>
  button.addEventListener("click", () => setLighting(button.dataset.sky)));
focusButton.addEventListener("click", () => setScenic(!shell.classList.contains("scenic")));
document.addEventListener("keydown", event => {
  if (event.key === "Escape") setScenic(false);
});

createIcons({
  icons: {
    Sun, Sunset, Moon, Store, Waves, Landmark, Scan, Maximize2, Minimize2, Orbit,
    Building2,
    Map,
    Layers,
    Mountain,
    Route,
    Crosshair,
    Home,
    Plus,
    Minus,
    Compass,
    Radio,
    ArrowUp,
    ArrowDown,
    Navigation,
    X,
  },
});
document
  .querySelectorAll("[data-view]")
  .forEach((button) =>
    button.addEventListener("click", () => focusCityView(button.dataset.view)),
  );
document
  .querySelectorAll("[data-city-layer]")
  .forEach((input) =>
    input.addEventListener("change", () =>
      cityScene.setLayer(input.dataset.cityLayer, input.checked),
    ),
  );
document
  .querySelector("#shadows-toggle")
  .addEventListener("change", (event) => {
    viewer.shadowMap.enabled = event.target.checked;
    viewer.scene.requestRender();
  });
document
  .querySelector("#zoom-in")
  .addEventListener("click", () =>
    viewer.camera.zoomIn(
      Math.max(20, viewer.camera.positionCartographic.height * 0.22),
    ),
  );
document
  .querySelector("#zoom-out")
  .addEventListener("click", () =>
    viewer.camera.zoomOut(
      Math.max(20, viewer.camera.positionCartographic.height * 0.22),
    ),
  );
document.querySelector("#north-button").addEventListener("click", () => {
  followEnabled = false;
  elements.followButton.classList.remove("active");
  viewer.trackedEntity = undefined;
  if (activeSceneId === "city") {
    const view = CITY_VIEWS[activeViewId];
    viewer.camera.lookAt(
      enuToWorld(...view.target),
      new HeadingPitchRange(0, CesiumMath.toRadians(-65), view.range),
    );
  } else {
    viewer.camera.lookAtTransform(Matrix4.IDENTITY);
    viewer.camera.setView({
      orientation: { heading: 0, pitch: CesiumMath.toRadians(-65), roll: 0 },
    });
  }
});
document.querySelectorAll("button[data-panel]").forEach((button) =>
  button.addEventListener("click", () => {
    const shell = document.querySelector(".simulation-shell");
    const key = button.dataset.panel;
    const open = shell.dataset.panel === key;
    shell.dataset.panel = open ? "" : key;
    document
      .querySelectorAll("button[data-panel]")
      .forEach((control) =>
        control.setAttribute(
          "aria-expanded",
          String(!open && control.dataset.panel === key),
        ),
      );
  }),
);

document
  .querySelector("#scene-select")
  .addEventListener("change", (event) => {
    const sceneId = event.target.value;
    if (planPreviewEnabled) {
      void loadScene(sceneId);
    } else if (sceneId === "recon") {
      useLive();
    } else if (sceneId === "city" || sceneId === "campus") {
      useDemo({ sceneId });
    } else {
      discoverLive = false;
      clearLightweightReplay();
      if (snapshotState.mode === "demo") runtimePoller.stop();
      void loadScene(sceneId);
    }
  });

document.querySelector("#home-button").addEventListener("click", () => {
  if (activeSceneId === "city") focusCityView("campus");
  else focusScene();
});

elements.followButton.addEventListener("click", () => {
  followEnabled = !followEnabled;
  elements.followButton.classList.toggle("active", followEnabled);
  viewer.trackedEntity = followEnabled
    ? (vehicleLayer.getSelectedRecord()?.worldPosition ? vehicleLayer.getSelectedRecord().entity : undefined)
    : undefined;
});

elements.liveButton.addEventListener("click", useLive);
elements.demoButton.addEventListener("click", useDemo);

document.querySelector("#route-toggle").addEventListener("change", (event) => {
  vehicleLayer.setRoutesVisible(event.target.checked);
});

document.querySelector("#label-toggle").addEventListener("change", (event) => {
  vehicleLayer.setLabelsVisible(event.target.checked);
});

elements.vehicleSelect.addEventListener("change", (event) => {
  setSelectedVehicle(event.target.value);
});

/* ------------------------------------------------------------------ *
 * 飞行动作控制
 *
 * 按钮 → Runtime 的 /api/actions/* → Policy Gate → MAVLink → PX4。
 * 本页只负责"发起请求 + 呈现结果"，不做任何本地状态推断：
 * 飞机的真实状态以 Runtime 回报的 ACK / 高度观测 / policy_decision 为准。
 * 演示数据（DEMO 模式）下禁止发动作，避免用户误以为在控制真机。
 * ------------------------------------------------------------------ */

const flightActionClient = createFlightActionClient({
  // 用相对路径走 Vite 的 /api 代理：既避免跨域，也与快照轮询保持同一来源。
  apiBaseUrl: "/api",
});

function selectedNodeId() {
  return vehicleLayer.selectedVehicleId || "";
}

function describeActionOutcome(result) {
  if (!result.ok) {
    return `失败 · ${result.error}${result.message && result.message !== result.error ? ` · ${result.message}` : ""}`;
  }
  const s = result.summary || {};
  // goto 的证据结构与起飞/降落不同，单独描述
  if (s.goto) {
    return describeGotoOutcome(s);
  }
  const acks = [
    s.acks?.arm ? `ARM ${s.acks.arm.resultName || s.acks.arm.result}` : null,
    s.acks?.takeoff ? `TAKEOFF ${s.acks.takeoff.resultName || s.acks.takeoff.result}` : null,
    s.acks?.land ? `LAND ${s.acks.land.resultName || s.acks.land.result}` : null,
  ].filter(Boolean);
  const altitude =
    s.maxAltitudeM === null || s.maxAltitudeM === undefined ? null : `最高 ${s.maxAltitudeM} m`;
  const policy = s.policyDecision?.decisionCode ? `policy ${s.policyDecision.decisionCode}` : null;
  return [`成功 · ${s.status || s.result}`, altitude, ...acks, policy]
    .filter(Boolean)
    .join(" · ");
}

/**
 * 描述 goto 的结果。
 *
 * 这里刻意把"到达"与"收敛"分开显示，因为它们是两件独立的事：
 * 飞机可能飞到了目标点，但收尾没切出 OFFBOARD（危险），必须让操作者看见。
 */
function describeGotoOutcome(s) {
  const g = s.goto || {};
  const parts = [];
  parts.push(`成功 · ${g.completionState || s.status || s.result}`);
  if (g.arrivalErrorM !== null && g.arrivalErrorM !== undefined) {
    parts.push(`偏差 ${Number(g.arrivalErrorM).toFixed(2)} m`);
  }
  parts.push(g.modeConfirmed ? "OFFBOARD 已确认" : "OFFBOARD 未确认");
  if (g.streamSetpoints !== null && g.streamSetpoints !== undefined) {
    parts.push(`setpoint ${g.streamSetpoints}`);
  }
  const r = g.restored;
  if (r) {
    if (r.stillInOffboard) {
      // 最危险的结果：飞机还停在 OFFBOARD
      parts.push("⚠️ 仍停在 OFFBOARD");
    } else if (r.restored) {
      parts.push(`已收敛 ${r.observedMainModeName || r.mainMode || ""}`.trim());
    } else {
      parts.push("⚠️ 未收敛到安全模式");
    }
  } else {
    parts.push("⚠️ 无收敛证据");
  }
  if (s.policyDecision?.decisionCode) {
    parts.push(`policy ${s.policyDecision.decisionCode}`);
  }
  return parts.filter(Boolean).join(" · ");
}

function showActionResult(text, state = "busy") {
  elements.actionResult.hidden = false;
  elements.actionResult.textContent = text;
  elements.actionResult.dataset.state = state;
}

function setActionBusy(busy, label = "") {
  elements.takeoffButton.disabled = busy;
  elements.landButton.disabled = busy;
  if (elements.gotoConfirm) elements.gotoConfirm.disabled = busy;
  if (elements.gotoCancel) elements.gotoCancel.disabled = busy;
  elements.vehicleSelect.disabled = busy || vehicleLayer.getRecords().length === 0;
  if (busy) {
    showActionResult(label, "busy");
  }
}

async function runFlightAction(kind) {
  if (planPreviewEnabled) return;
  const nodeId = selectedNodeId();
  if (!nodeId) {
    showActionResult("请先选择一个载具", "error");
    return;
  }
  if (snapshotState.mode === "demo") {
    showActionResult("当前为 DEMO 演示数据，不能下发飞行动作", "error");
    return;
  }

  if (kind === "takeoff") {
    const altitudeM = Number(elements.takeoffAltitude?.value);
    if (!Number.isFinite(altitudeM) || altitudeM <= 0) {
      showActionResult("起飞高度必须是大于 0 的数字", "error");
      return;
    }
    setActionBusy(true, `${nodeId} 起飞中… 目标 ${altitudeM} m（等待 Runtime 回报）`);
    try {
      const result = await flightActionClient.takeoff({ nodeId, altitudeM });
      showActionResult(`${nodeId} 起飞：${describeActionOutcome(result)}`, result.ok ? "ok" : "error");
    } finally {
      setActionBusy(false);
    }
    return;
  }

  setActionBusy(true, `${nodeId} 降落中…（等待 Runtime 回报）`);
  try {
    const result = await flightActionClient.land({ nodeId });
    showActionResult(`${nodeId} 降落：${describeActionOutcome(result)}`, result.ok ? "ok" : "error");
  } finally {
    setActionBusy(false);
  }
}

elements.takeoffButton.addEventListener("click", () => {
  runFlightAction("takeoff");
});

elements.landButton.addEventListener("click", () => {
  runFlightAction("land");
});

elements.playButton.addEventListener("click", () => {
  if (snapshotState.mode !== "demo" || (lightweightOnly && !cityReplay)) {
    return;
  }
  if (cityReplay?.pose?.phase === "finished") {
    vehicleLayer.clearTrails();
    viewer.clock.currentTime = startTime.clone();
    lastDemoUpdateSeconds = -1;
    cityReplay.pose = null;
  }
  viewer.clock.shouldAnimate = !viewer.clock.shouldAnimate;
  elements.playButton.textContent = viewer.clock.shouldAnimate
    ? "暂停"
    : "播放";
  elements.playButton.title = viewer.clock.shouldAnimate
    ? "暂停本地演示"
    : "播放本地演示";
});

document.querySelector("#speed-select").addEventListener("change", (event) => {
  viewer.clock.multiplier = Number(event.target.value);
});

// --- "飞到这里"：点击地面把载具派往该点 ----------------------------------
//
// 坐标换算：场景局部 ENU 框下，ENU 与 scene_ned 是同一组轴的两种命名 ——
// ENU.x=东, ENU.y=北, ENU.z=上；scene_ned 则是 north/east/down。
// 所以 scene_north=ENU.y，scene_east=ENU.x，scene_down=-ENU.z。
//
// **用 vehicleFrame 而不是 missionFrame**：vehicleFrame 是可变的活动帧
// （见其声明处），会随场景切换。硬编码某一个帧在切换场景后就会算错。
let worldToSceneNedMatrix = Matrix4.inverse(vehicleFrame, new Matrix4());

/** 场景切换后必须重新计算逆矩阵，否则换算基于旧帧。 */
function refreshSceneNedMatrix() {
  worldToSceneNedMatrix = Matrix4.inverse(vehicleFrame, new Matrix4());
}

function worldToSceneNed(worldPosition) {
  const local = Matrix4.multiplyByPoint(
    worldToSceneNedMatrix,
    worldPosition,
    new Cartesian3(),
  );
  return { north: local.y, east: local.x, down: -local.z };
}

/**
 * 在点击位置取一个地面点。**按可靠性从高到低依次尝试。**
 *
 * 为什么不能只用 `camera.pickEllipsoid`：它把射线投到 WGS84 椭球上，
 * **完全忽略地形与场景几何**。在有 3D 建筑/瓦片的区域，射线在到达椭球之前
 * 会先穿过楼体，于是返回一个很远、且屏幕上根本不可见的点。
 * 实测症状：点击得到距地心 12341 km、高出地表 5978 km 的"点"，进而算出
 * 几百万米的场景坐标，被参数校验拒绝。
 *
 * 正确顺序：
 *   1. `scene.pickPosition` —— 贴着已渲染几何取值（建筑、网格都能命中），
 *      需要深度纹理支持；拿到的是最符合"我点的就是这个东西"的答案。
 *   2. `camera.getPickRay` + `globe.pick` —— 只在地形/椭球上求交，
 *      比 pickEllipsoid 更尊重地形。
 *   3. `pickEllipsoid` —— 最后的兜底。
 *
 * 返回值带 `via` 字段说明实际用了哪种方式，便于排查。
 */
function pickGroundCartesian(position) {
  const scene = viewer.scene;

  try {
    if (scene.pickPositionSupported) {
      const cartesian = scene.pickPosition(position);
      if (cartesian && Cartesian3.magnitude(cartesian) > 1) {
        return { cartesian, via: "pickPosition" };
      }
    }
  } catch {
    // 某些驱动下 pickPosition 会抛错，继续往下试
  }

  try {
    const ray = viewer.camera.getPickRay(position);
    if (ray) {
      const cartesian = scene.globe.pick(ray, scene);
      if (cartesian) return { cartesian, via: "globe.pick" };
    }
  } catch {
    // 忽略，落到兜底
  }

  const fallback = viewer.camera.pickEllipsoid(position, scene.globe.ellipsoid);
  if (fallback) return { cartesian: fallback, via: "pickEllipsoid" };
  return null;
}

let pendingGotoTargetNed = null;
/** 最近一次在地图上取点的现场记录，便于排查"点到了哪里"。 */
let lastGroundPick = null;

const gotoTargetEntity = viewer.entities.add({
  id: "goto-target-marker",
  show: false,
  position: sceneOrigin,
  point: {
    pixelSize: 12,
    color: Color.fromCssColorString("#ff9f43"),
    outlineColor: Color.WHITE,
    outlineWidth: 2,
    disableDepthTestDistance: Number.POSITIVE_INFINITY,
  },
  label: {
    text: "",
    font: "13px sans-serif",
    fillColor: Color.WHITE,
    outlineColor: Color.fromCssColorString("#1b1f24"),
    outlineWidth: 3,
    style: LabelStyle.FILL_AND_OUTLINE,
    pixelOffset: new Cartesian2(0, -22),
    disableDepthTestDistance: Number.POSITIVE_INFINITY,
  },
});

/** 把标记放到目标点并显示确认条；点第二次则覆盖上一次的目标。 */
function stageGotoTarget(sceneNed) {
  pendingGotoTargetNed = sceneNed;
  const altitudeM = -sceneNed.down;
  // 标记画在地面上（down=0），高度用标签表达，避免标记悬空难对准
  const worldPosition = Matrix4.multiplyByPoint(
    missionFrame,
    new Cartesian3(sceneNed.east, sceneNed.north, 0),
    new Cartesian3(),
  );
  gotoTargetEntity.position = worldPosition;
  gotoTargetEntity.show = true;
  gotoTargetEntity.label.text =
    `目标 N${sceneNed.north.toFixed(1)} E${sceneNed.east.toFixed(1)} H${altitudeM.toFixed(1)}m`;

  const nodeId = selectedNodeId() || "（未选载具）";
  elements.gotoTarget.hidden = false;
  elements.gotoTarget.textContent =
    `${nodeId} → 北 ${sceneNed.north.toFixed(1)} m，东 ${sceneNed.east.toFixed(1)} m，` +
    `高度 ${altitudeM.toFixed(1)} m（与当前高度相同）`;
}

function cancelGotoTarget() {
  pendingGotoTargetNed = null;
  gotoTargetEntity.show = false;
  elements.gotoTarget.hidden = true;
}

async function confirmGotoTarget() {
  if (planPreviewEnabled) return;
  if (!pendingGotoTargetNed) return;
  const nodeId = selectedNodeId();
  if (!nodeId) {
    showActionResult("请先选择一个载具", "error");
    return;
  }
  if (snapshotState.mode === "demo") {
    showActionResult("当前为 DEMO 演示数据，不能下发飞行动作", "error");
    return;
  }

  const target = pendingGotoTargetNed;
  setActionBusy(
    true,
    `${nodeId} 飞往 北${target.north.toFixed(1)} 东${target.east.toFixed(1)} ` +
      `高${(-target.down).toFixed(1)}m…（等待到达，可能需要数十秒）`,
  );
  try {
    const result = await flightActionClient.goto({
      nodeId,
      northM: target.north,
      eastM: target.east,
      downM: target.down,
    });
    showActionResult(`${nodeId} 飞往目标：${describeActionOutcome(result)}`, result.ok ? "ok" : "error");
    if (result.ok) cancelGotoTarget();
  } finally {
    setActionBusy(false);
  }
}

elements.gotoConfirm?.addEventListener("click", () => {
  void confirmGotoTarget();
});
elements.gotoCancel?.addEventListener("click", () => {
  cancelGotoTarget();
  showActionResult("已取消目标点", "ok");
});

/** 点到地面时计算目标：保持当前高度，只做水平位移。 */
function handleGroundClick(position) {
  const picked = pickGroundCartesian(position);
  if (!picked) return { ok: false, reason: "没点到地面，请点在网格或楼顶上" };
  const cartesian = picked.cartesian;
  const sceneNed = worldToSceneNed(cartesian);

  // 记录现场，便于排查"点到了哪里"。通过 window.__uavLastPick 可随时查看。
  lastGroundPick = {
    clickedAt: new Date().toISOString(),
    windowPx: { x: position.x, y: position.y },
    via: picked.via,
    world: { x: cartesian.x, y: cartesian.y, z: cartesian.z },
    worldMagnitudeM: Cartesian3.magnitude(cartesian),
    sceneNed: { ...sceneNed },
  };
  globalThis.__uavLastPick = lastGroundPick;

  // 场景范围检查。
  //
  // 这一层不是"多余的防御"，而是必须的：若拿到的点不在本场景坐标系里
  // （例如误用了另一个场景的锚点），算出来的 north/east 会是几百公里甚至
  // 上千公里量级。直接发出去只会得到 Runtime 的一句参数越界报错，
  // 既难看又无法定位。这里当场拒绝，并把实际坐标显示出来便于排查。
  const LIMIT_M = 5000;
  const outOfRange = ["north", "east", "down"].filter((k) => Math.abs(sceneNed[k]) > LIMIT_M);
  if (outOfRange.length) {
    return {
      ok: false,
      reason:
        `该点不在本场景坐标系内（${outOfRange.join("/")} 超出 ±${LIMIT_M} m）：` +
        `北 ${sceneNed.north.toFixed(0)}、东 ${sceneNed.east.toFixed(0)}、下 ${sceneNed.down.toFixed(0)}；` +
        `拾取方式 ${picked.via}，距地心 ${(lastGroundPick.worldMagnitudeM / 1000).toFixed(0)} km`,
    };
  }

  const record = vehicleLayer
    .getRecords()
    .find((r) => r.vehicle.id === vehicleLayer.selectedVehicleId);
  const current = record?.vehicle?.position;
  if (current && Number.isFinite(current.down)) {
    // 保持当前高度：点到地面时若直接用 down=0，就变成"飞到地面"了
    sceneNed.down = current.down;
  }

  // 高度下限保护。
  //
  // 载具停在地面时 down≈0，若原样采用，目标就变成"飞到 0 米"——
  // 实际操作上等于命令它贴地/撞地。实测出现过这个提示：
  //   "UAV-01 → 北 46.0 m，东 71.1 m，高度 -0.0 m（与当前高度相同）"
  // 因此兜一个最低高度，避免地面点击产生危险目标。
  const MIN_ALTITUDE_M = 2;
  if (-sceneNed.down < MIN_ALTITUDE_M) {
    sceneNed.down = -MIN_ALTITUDE_M;
  }

  stageGotoTarget(sceneNed);
  return { ok: true };
}

const pickHandler = new ScreenSpaceEventHandler(viewer.scene.canvas);
pickHandler.setInputAction((movement) => {
  const picked = viewer.scene.pick(movement.position);
  const vehicleId = vehicleLayer.vehicleIdFromPickedEntity(picked?.id);
  if (vehicleId) {
    setSelectedVehicle(vehicleId);
    return;
  }
  // 没点到载具 —— 若"飞到这里"已武装，则把该点作为目标
  if (!planPreviewEnabled && snapshotState.mode === "live" && elements.gotoArmed?.checked) {
    if (referenceScene.isDemoPickId(picked?.id)) {
      cancelGotoTarget();
      showActionResult("测试标记仅供展示，不可作为前往目标", "error");
      return;
    }
    const outcome = handleGroundClick(movement.position);
    if (outcome.ok) {
      showActionResult("已选目标点，点「确认前往」下发", "busy");
    } else {
      showActionResult(outcome.reason, "error");
    }
  }
}, ScreenSpaceEventType.LEFT_CLICK);

elements.gotoArmed?.addEventListener("change", () => {
  if (!elements.gotoArmed.checked) cancelGotoTarget();
});

viewer.clock.onTick.addEventListener((clock) => {
  updateDemo(clock);
  refreshSelectedTelemetry();
});

const bridge = Object.freeze({
  contractVersion: VEHICLE_CONTRACT_VERSION,
  applyVehicleSnapshot: applyExternalSnapshot,
  useLive,
  useDemo,
  selectVehicle: setSelectedVehicle,
  focusScene,
  getTelemetryEvidence() {
    return telemetryEvidence(snapshotState.scene, latestSnapshot, snapshotState.statusAt(), vehicleLayer);
  },
  getState() {
    planPreviewLayer?.expire();
    return {
      sceneId: activeSceneId,
      dataMode: lightweightOnly ? "lightweight" : snapshotState.mode,
      transport: snapshotState.transport,
      connection: snapshotState.statusAt().connection,
      source: latestSnapshot?.source || null,
      vehicleCount: vehicleLayer.getRecords().length,
      selectedVehicleId: vehicleLayer.selectedVehicleId,
      planPreview: planPreviewLayer?.summary ?? null,
      ...(lightweightOnly ? {
        executionAuthorized: false,
        lightweight: cityReplay && {
          replayId: cityReplay.route.id, intentSource: cityReplay.route.source,
          vehicleId: LIGHTWEIGHT_VEHICLE_ID, targetIds: cityReplay.route.targets.map(target => target.id),
          ...structuredClone(cityReplay.pose),
          paused: !viewer.clock.shouldAnimate && cityReplay.pose?.phase !== "finished",
        },
      } : {}),
      alignment: vehicleLayer.getRecords().map(record => ({ id: record.vehicle.id, aligned: record.vehicle.alignment?.aligned ?? snapshotState.mode === "demo", reason: record.vehicle.alignment?.reason || "", position: record.worldPosition ? record.vehicle.position : null, trailLength: record.trailPositions.length })),
    };
  },
});
window.SwarmSimulationBridge = bridge;

const allowedMessageOrigins = new Set([
  window.location.origin,
  "http://127.0.0.1:5178",
  "http://localhost:5178",
  "http://127.0.0.1:5173",
  "http://localhost:5173",
]);
window.addEventListener("message", createParentMessageHandler({
  parentWindow: window.parent, selfWindow: window, allowedOrigins: allowedMessageOrigins,
  expectedOrigin: document.referrer ? new URL(document.referrer).origin : null,
  onSnapshot: lightweightOnly ? undefined : payload => applyExternalSnapshot(payload, "parent"),
  onMode: lightweightOnly ? undefined : mode => mode === "demo" ? useDemo() : useLive(),
  // 父页面切换选中载具：只在本视图应用，**不回推**（否则两边互相触发成环）
  onSelectVehicle: nodeId => {
    if (snapshotState.mode === "live") setSelectedVehicle(nodeId || "", { notifyParent: false });
  },
  onLightweightSimulation: lightweightOnly ? receiveLightweightReplay : undefined,
  onPlanPreview: planPreviewEnabled ? payload => {
    if (snapshotState.mode !== "live") {
      planPreviewLayer.clear();
      return false;
    }
    return planPreviewLayer.apply(payload);
  } : undefined,
  onError: error => { elements.error.textContent = `载具快照无效：${error.message}`; elements.error.hidden = false; },
}));

if (window.parent !== window) {
  const parentOrigin = document.referrer
    ? new URL(document.referrer).origin
    : "*";
  window.parent.postMessage(
    {
      type: "uav-swarm/simulation-ready",
      payload: {
        contractVersion: VEHICLE_CONTRACT_VERSION,
        integration: "parent-snapshot",
        ...(lightweightOnly ? { mode: "lightweight", catalog: LIGHTWEIGHT_CATALOG } : {}),
      },
    },
    parentOrigin,
  );
}

window.setInterval(() => {
  planPreviewLayer?.expire();
  refreshSourceStatus();
}, 250);
window.addEventListener("beforeunload", () => runtimePoller.stop());

if (planPreviewEnabled || requestedMode === "live") {
  useLive();
} else if (embedded && !requestedMode) {
  // Let the parent answer simulation-ready before building the much heavier city.
  // A fresh parent pose or an explicit scene/source selection wins over this timer.
  discoverLive = true;
  snapshotState.activateDemo();
  window.setTimeout(() => {
    if (discoverLive && !sceneLoadGeneration) useDemo({ auto: true });
  }, 250);
} else {
  useDemo({ auto: !lightweightOnly && requestedMode !== "demo" });
  if (requestedMode === "demo" && !embedded) {
    const id = queryParameters.get("view");
    if (Object.hasOwn(CITY_VIEWS, id)) focusCityView(id);
    setLighting(queryParameters.get("sky"));
    setScenic(queryParameters.get("focus") === "1");
    setOrbit(queryParameters.get("orbit") === "1");
  }
}
