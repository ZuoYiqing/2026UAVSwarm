import {
  ArcType, Cartesian3, Color, EllipsoidTerrainProvider, HeadingPitchRange, Matrix4,
  PolylineDashMaterialProperty, Transforms, Viewer,
} from "cesium";
import "cesium/Build/Cesium/Widgets/widgets.css";
import { createIcons, Home, Minus, Pause, Play, Plus, RotateCcw } from "lucide";
import "./styles.css";
import { lightweightPose, lightweightRoute } from "./lightweight-route.js";
import { createParentMessageHandler } from "./parent-bridge.js";
import { createReferenceScene } from "./reference-scene.js";
import { RECON_SCENE } from "./scene-alignment.js";
import { VehicleLayer } from "./vehicle-layer.js";

const color = "#bd641f";
const markerColor = Color.fromCssColorString(color);
const sources = { local_model: "本地模型", rules: "规则识别", explicit: "显式指定" };
const viewer = new Viewer("cesium-container", {
  animation: false, baseLayer: false, baseLayerPicker: false, fullscreenButton: false,
  geocoder: false, homeButton: false, infoBox: false, navigationHelpButton: false,
  sceneModePicker: false, selectionIndicator: false, terrainProvider: new EllipsoidTerrainProvider(),
  timeline: false, requestRenderMode: true, maximumRenderTimeChange: Infinity,
});
viewer.scene.backgroundColor = Color.fromCssColorString("#c1cbd0");
viewer.scene.globe.baseColor = Color.fromCssColorString("#9cab91");
viewer.scene.skyBox.show = false;
viewer.scene.skyAtmosphere.show = false;
viewer.scene.globe.showGroundAtmosphere = false;
viewer.scene.fog.enabled = false;
viewer.scene.screenSpaceCameraController.minimumZoomDistance = 25;
viewer.scene.screenSpaceCameraController.maximumZoomDistance = 1200;

const { longitude, latitude, altitude } = RECON_SCENE.anchor;
const localOrigin = Cartesian3.fromDegrees(longitude, latitude, altitude);
const localFrame = Transforms.eastNorthUpToFixedFrame(localOrigin);
const enuToWorld = (eastM, northM, upM) =>
  Matrix4.multiplyByPoint(localFrame, new Cartesian3(eastM, northM, upM), new Cartesian3());
const positionToWorld = ({ eastM, northM, upM }) => enuToWorld(eastM, northM, upM);
createReferenceScene(viewer, position => enuToWorld(...position)).setVisible(true);

const vehicles = new VehicleLayer(viewer, positionToWorld, { trackTrail: false });
const source = document.querySelector("#lightweight-source");
const status = document.querySelector("#lightweight-status");
const progress = document.querySelector("#lightweight-progress");
const play = document.querySelector("#lightweight-play");
const markerId = "LIGHTWEIGHT-01";
const overlay = [];
const handledIds = new Set();
let route = null;
let displayed = null;
let elapsedMs = 0;
let startedAt = null;
let animationFrame = null;

function cameraHome() {
  viewer.camera.lookAt(enuToWorld(0, 12, 2), new HeadingPitchRange(-0.26, -0.96, 165));
  viewer.scene.requestRender();
}

function setPlaybackControl(state) {
  const label = { play: "继续回放", pause: "暂停回放", replay: "重播" }[state];
  play.title = label;
  play.setAttribute("aria-label", label);
  for (const icon of play.querySelectorAll("[data-play-icon]")) icon.toggleAttribute("hidden", icon.dataset.playIcon !== state);
}

function applyPose() {
  const pose = lightweightPose(route, elapsedMs);
  displayed = pose;
  vehicles.upsertVehicle({
    id: markerId, displayName: "示意载具", vehicleType: "multirotor", color, connected: true,
    position: { frame: "ENU", ...pose.position }, attitude: { yawDeg: 0, pitchDeg: 0, rollDeg: 0 },
    telemetry: { stale: false },
  }, Date.now());
  const target = route.targets.find(item => item.id === pose.waypointId);
  const phase = {
    takeoff: "示意起飞", approach: target ? `前往 ${target.label}` : "",
    visit: target ? `经过 ${target.label}` : "", return: "返回示意起点",
    land: "示意降落", finished: "示意回放结束",
  }[pose.phase];
  if (status.textContent !== phase) status.textContent = phase;
  progress.value = pose.progress;
  viewer.scene.requestRender();
}

function tick(now) {
  if (startedAt === null) return;
  elapsedMs = Math.min(route.durationMs, now - startedAt);
  applyPose();
  if (elapsedMs < route.durationMs) animationFrame = requestAnimationFrame(tick);
  else stop("replay");
}

function start() {
  startedAt = performance.now() - elapsedMs;
  setPlaybackControl("pause");
  animationFrame = requestAnimationFrame(tick);
}

function stop(state = "play") {
  if (animationFrame !== null) cancelAnimationFrame(animationFrame);
  animationFrame = null;
  startedAt = null;
  setPlaybackControl(state);
}

function clear(message) {
  stop();
  route = null;
  displayed = null;
  elapsedMs = 0;
  vehicles.removeVehicle(markerId);
  for (const entity of overlay.splice(0)) viewer.entities.remove(entity);
  play.disabled = true;
  source.textContent = "未授权飞行";
  status.textContent = message;
  progress.value = 0;
  viewer.scene.requestRender();
}

function receive(payload) {
  if (payload === null) {
    clear("等待已绑定目标");
    return true;
  }
  const next = lightweightRoute(payload);
  if (!next) {
    clear("目标或场景无效 · 未启动");
    return false;
  }
  if (handledIds.has(next.id)) return route?.id === next.id;
  handledIds.add(next.id);
  if (handledIds.size > 64) handledIds.delete(handledIds.values().next().value);
  clear("");
  route = next;
  overlay.push(viewer.entities.add({
    properties: { semantic: "lightweight_illustration" },
    polyline: {
      positions: [route.legs[0].start, ...route.legs.map(leg => leg.end)].map(positionToWorld),
      arcType: ArcType.NONE, width: 3,
      material: new PolylineDashMaterialProperty({ color: markerColor, dashLength: 16 }),
    },
  }));
  for (const target of route.targets) {
    overlay.push(viewer.entities.add({
      properties: { semantic: "lightweight_illustration", entity_id: target.id },
      position: positionToWorld({ ...target.position, upM: target.position.upM + 0.25 }),
      point: { color: markerColor, outlineColor: Color.WHITE, outlineWidth: 2, pixelSize: 11 },
    }));
  }
  source.textContent = `${sources[route.source]} · 未授权飞行`;
  play.disabled = false;
  cameraHome();
  applyPose();
  start();
  return true;
}

createIcons({ icons: { Home, Minus, Pause, Play, Plus, RotateCcw } });
document.querySelector("#lightweight-home").addEventListener("click", cameraHome);
document.querySelector("#lightweight-zoom-in").addEventListener("click", () => viewer.camera.zoomIn(15));
document.querySelector("#lightweight-zoom-out").addEventListener("click", () => viewer.camera.zoomOut(15));
play.addEventListener("click", () => {
  if (!route) return;
  if (startedAt !== null) {
    stop();
    return;
  }
  if (elapsedMs >= route.durationMs) elapsedMs = 0;
  start();
});
cameraHome();

const expectedOrigin = document.referrer ? new URL(document.referrer).origin : null;
window.addEventListener("message", createParentMessageHandler({
  parentWindow: window.parent, selfWindow: window, expectedOrigin,
  allowedOrigins: new Set([location.origin, "http://127.0.0.1:5178", "http://localhost:5178", "http://127.0.0.1:5173", "http://localhost:5173"]),
  onLightweightSimulation: receive,
  onError: () => clear("目标或场景无效 · 未启动"),
}));
window.SwarmSimulationBridge = Object.freeze({
  getState() {
    return {
      dataMode: "lightweight", executionAuthorized: false,
      lightweight: route && {
        replayId: route.id, intentSource: route.source, targetIds: route.targets.map(target => target.id),
        ...structuredClone(displayed), paused: startedAt === null && displayed?.phase !== "finished",
      },
    };
  },
});
if (window.parent !== window) {
  window.parent.postMessage({
    type: "uav-swarm/simulation-ready",
    payload: { contractVersion: "1.0", integration: "parent-snapshot", mode: "lightweight" },
  }, expectedOrigin ?? "*");
}
