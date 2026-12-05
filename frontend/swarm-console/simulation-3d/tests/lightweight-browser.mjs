// Static build only: no servers, Runtime or SITL.
import assert from "node:assert/strict";
import { mkdir, writeFile } from "node:fs/promises";
import { resolve, sep } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { chromium } from "playwright";
import { PNG } from "pngjs";
import { publicSnapshot } from "./fixtures/public-snapshot.js";

const parent = "http://127.0.0.1:5178";
const twin = "http://127.0.0.1:5179";
const dist = resolve(process.env.UAVSWARM_TWIN_DIST || "dist");
const evidenceDir = resolve(process.env.UAVSWARM_BROWSER_EVIDENCE_DIR || "test-results");
const wallClock = process.argv.includes("--wall-clock");
const disableGpu = process.env.PLAYWRIGHT_DISABLE_GPU === "1";
const fleet = ["MR-01", "MR-02", "FW-01", "VTOL-01", "UGV-01"];
const cases = [
  { viewport: { width: 1366, height: 900 }, targets: ["qinglan-campus-control-tower", "qinglan-riverside-stadium"], eastM: 14, northM: 18, source: "local_model" },
  { viewport: { width: 390, height: 844 }, targets: ["qinglan-river-interchange"], eastM: 260, northM: -580, source: "rules" },
];
async function captureCanvas(frame, filename) {
  const canvas = frame.locator("#cesium-container canvas").first();
  const screenshot = await canvas.screenshot({ path: resolve(evidenceDir, filename) });
  const png = PNG.sync.read(screenshot);
  const colors = new Set();
  let markerPixels = 0;
  for (let y = 90; y < png.height - 90; y += 1) {
    for (let x = 65; x < png.width - 65; x += 1) {
      const i = (y * png.width + x) * 4;
      if (i % 16 === 0) colors.add(png.data.readUInt32LE(i));
      const [r, g, b] = png.data.subarray(i, i + 3);
      // Require the orange route tone, not general city colors.
      if (r >= 182 && r <= 195 && g >= 94 && g <= 106 && b >= 24 && b <= 39) markerPixels++;
    }
  }
  return { width: png.width, height: png.height, colors: colors.size, markerPixels };
}

function sampleTiming(frame) {
  return frame.evaluate(() => {
    const { executionAuthorized, lightweight } = window.SwarmSimulationBridge.getState();
    const canvas = document.querySelector("#cesium-container canvas");
    const gl = canvas?.getContext("webgl2") ?? canvas?.getContext("webgl");
    const debug = gl?.getExtension("WEBGL_debug_renderer_info");
    return {
      renderer: gl ? gl.getParameter(debug?.UNMASKED_RENDERER_WEBGL ?? gl.RENDERER) : null,
      visibility: document.visibilityState,
      timeLabel: document.querySelector("#mission-time").value,
      barPercent: parseFloat(document.querySelector("#timeline-progress").style.width),
      executionAuthorized,
      lightweight,
    };
  });
}

await mkdir(evidenceDir, { recursive: true });
const browser = await chromium.launch({
  channel: process.env.PLAYWRIGHT_CHANNEL || "msedge", headless: true,
  args: disableGpu ? ["--disable-gpu"] : [],
});
try {
  for (const { viewport, targets, eastM, northM, source } of (wallClock ? cases.slice(0, 1) : cases)) {
    const target = targets[0];
    const context = await browser.newContext({ viewport, serviceWorkers: "block" });
    const page = await context.newPage();
    const errors = [], forbidden = [];
    page.on("pageerror", error => errors.push(error.message));
    await context.route("**/*", async route => {
      const request = route.request();
      const url = new URL(request.url());
      if (request.method() !== "GET" || url.pathname.startsWith("/api/") || ![parent, twin].includes(url.origin)) {
        forbidden.push(request.method() + " " + url.href);
        return route.abort();
      }
      if (url.origin === parent) {
        return route.fulfill({ contentType: "text/html", body: `
          <style>body{margin:0}iframe{width:100vw;height:100vh;border:0;display:block}</style>
          <iframe id="twin" src="${twin}/?mode=lightweight"></iframe>` });
      }
      const asset = resolve(dist, "." + (url.pathname === "/" ? "/index.html" : url.pathname));
      return asset.startsWith(dist + sep) ? route.fulfill({ path: asset }) : route.abort();
    });

    if (!wallClock) await page.clock.install();
    await page.goto(parent, { waitUntil: "domcontentloaded" });
    const frame = page.frameLocator("#twin");
    await frame.locator("#source-status").getByText("轻量仿真 · 示意回放", { exact: true }).waitFor();
    const inner = () => page.frames().find(frame => frame.url().startsWith(twin));
    const state = () => inner().evaluate(() => window.SwarmSimulationBridge?.getState());
    const send = (payload, type = "lightweight-simulation") => page.evaluate(({ payload, type, twin }) => {
      document.querySelector("#twin").contentWindow.postMessage({ type: "uav-swarm/" + type, payload }, twin);
    }, { payload, type, twin });
    await inner().waitForFunction(() => window.SwarmSimulationBridge?.getState().dataMode === "lightweight");
    const initial = await state();
    assert.equal(initial.lightweight, null);
    assert.equal(initial.sceneId, "city");
    assert.deepEqual(initial.alignment.map(v => v.id), fleet);
    assert.equal(await frame.locator("#scene-title").textContent(), "青岚市");
    for (const selector of ["#goto-actions", "#action-takeoff", "#action-land"]) {
      assert.equal(await frame.locator(selector).isVisible(), false);
    }
    assert.equal(await frame.locator("#live-button").isDisabled(), true);
    const payload = {
      version: "1.0", execution_authorized: false, intent_source: source,
      replay_id: target, scene_id: "qinglan_city_v1", map_version: "qinglan-city-1",
      catalog_id: "qinglan-city-entities-v1", target_ids: targets,
    };
    if (wallClock) {
      await send(payload);
      await inner().waitForFunction(id => window.SwarmSimulationBridge.getState().lightweight?.replayId === id,
        payload.replay_id, { timeout: 12_000 });
      const first = await sampleTiming(inner());
      const startedAt = performance.now();
      await delay(8000);
      const after = await sampleTiming(inner());
      const elapsedWallMs = Math.round(performance.now() - startedAt);
      const canvas = await captureCanvas(frame, "wall-clock-canvas.png");
      const result = { dist, browser: browser.version(), viewport, headless: true, disableGpu,
        elapsedWallMs, first, after, canvas, errors, forbidden };
      await writeFile(resolve(evidenceDir, "wall-clock.json"), JSON.stringify(result, null, 2) + "\n");
      assert.equal(first.executionAuthorized, false);
      assert.equal(after.executionAuthorized, false);
      assert.equal(after.lightweight?.replayId, payload.replay_id);
      assert.equal(after.lightweight.vehicleId, "MR-01");
      assert.match(first.timeLabel, /^\d{2}:\d{2} \/ \d{2}:\d{2}$/);
      assert.match(after.timeLabel, /^\d{2}:\d{2} \/ \d{2}:\d{2}$/);
      assert.ok(after.timeLabel.slice(0, 5) > first.timeLabel.slice(0, 5), "Elapsed label did not advance");
      assert.ok(after.barPercent > first.barPercent, "Playback bar did not advance");
      assert.notDeepEqual(after.lightweight.position, first.lightweight.position, "Vehicle pose did not change");
      assert.ok(canvas.colors > 8 && canvas.markerPixels > 15, "The visible scene and orange replay must render");
      assert.deepEqual(errors, []);
      assert.deepEqual(forbidden, []);
      console.log(`${after.renderer}: ${first.timeLabel} -> ${after.timeLabel} in ${elapsedWallMs} ms, ${canvas.markerPixels} orange pixels, zero API requests`);
      await context.close();
      continue;
    }
    const status = frame.locator("#lightweight-status");
    await inner().evaluate(payload => window.postMessage({ type: "uav-swarm/lightweight-simulation", payload }, location.origin), payload);
    await page.clock.runFor(50);
    assert.equal((await state()).lightweight, null, "self message must not start the replay");
    await send({ ...payload, replay_id: "recon", scene_id: "simple_recon_v0_1",
      map_version: "simple_recon_v0_1-map-1", catalog_id: "simple_recon_v0_1-entities-v1", target_ids: ["target-001"] });
    await frame.getByText("城市目标或地图版本不匹配 · 未回放", { exact: true }).waitFor();
    assert.equal((await state()).lightweight, null, "recon bindings must not enter the city");
    assert.deepEqual((await state()).alignment.map(node => [node.id, node.position]), initial.alignment.map(node => [node.id, node.position]));
    assert.ok((await state()).alignment.every(node => node.trailLength === 0));
    await send(payload);
    await inner().waitForFunction(() => window.SwarmSimulationBridge.getState().lightweight?.position.upM > 0.35);
    assert.equal((await state()).executionAuthorized, false);
    const button = frame.locator("#play-button");
    await button.click();
    const paused = (await state()).lightweight;
    assert.equal(paused.paused, true);
    await send(payload);
    await send({}, "vehicle-snapshot");
    await send({}, "plan-preview");
    await send(null, "use-live");
    await page.clock.fastForward(1000);
    assert.deepEqual((await state()).lightweight, paused, "repeat and live traffic must not affect the replay");
    await button.click();

    await inner().waitForFunction(target => {
      const live = window.SwarmSimulationBridge.getState().lightweight;
      return live?.phase === "visit" && live.waypointId === target;
    }, target);
    const visit = await state();
    assert.deepEqual(visit.lightweight.position, { eastM, northM, upM: 65.35 });
    assert.deepEqual(visit.lightweight.targetIds, targets);
    assert.equal(visit.lightweight.vehicleId, "MR-01");
    assert.equal(visit.lightweight.intentSource, source);
    assert.deepEqual(visit.alignment.map(node => node.id), fleet);
    assert.deepEqual(visit.alignment.slice(1).map(node => node.position), initial.alignment.slice(1).map(node => node.position));
    const { colors, markerPixels } = await captureCanvas(frame, `lightweight-${target}.png`);
    assert.ok(colors > 8 && markerPixels > 15, "The visible scene and orange replay must render");
    if (targets.length > 1) await inner().waitForFunction(target => {
      const live = window.SwarmSimulationBridge.getState().lightweight;
      return live?.phase === "visit" && live.waypointId === target;
    }, targets.at(-1));
    await page.clock.fastForward(30_000);
    await status.getByText("示意回放结束", { exact: false }).waitFor();
    const landed = (await state()).lightweight.position;
    assert.equal(landed.eastM, 0);
    assert.equal(landed.northM, -145);
    assert.ok(Math.abs(landed.upM - 0.35) < 1e-10);
    await send({ ...payload, replay_id: "reference-only", target_ids: ["qinglan-river-reference"] });
    await status.getByText("城市目标或地图版本不匹配 · 未回放", { exact: true }).waitFor();
    assert.equal((await state()).lightweight, null);
    await send(null);
    await status.getByText("等待已绑定的城市目标", { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    assert.deepEqual(forbidden, []);
    console.log(`${viewport.width}×${viewport.height} ${target}: catalog pose reached, ${markerPixels} orange pixels, returned to start, reference rejected, zero API requests`);
    await context.close();
  }
  if (!wallClock) await verifyStandaloneCity();
} finally {
  await browser.close();
}

async function verifyStandaloneCity() {
  const context = await browser.newContext({ serviceWorkers: "block" });
  const page = await context.newPage();
  const requests = [], unexpected = [], errors = [];
  let live = false;
  page.on("pageerror", error => errors.push(error.message));
  await context.route("**/*", async route => {
    const request = route.request();
    const url = new URL(request.url());
    if (request.method() !== "GET" || url.origin !== twin) {
      unexpected.push(request.method() + " " + url.href);
      return route.abort();
    }
    if (url.pathname === "/api/vehicle-snapshot") {
      requests.push(url.pathname);
      return live ? route.fulfill({ json: publicSnapshot({ time: Date.now() }) }) : route.fulfill({ status: 503, body: "" });
    }
    const asset = resolve(dist, "." + (url.pathname === "/" ? "/index.html" : url.pathname));
    return asset.startsWith(dist + sep) ? route.fulfill({ path: asset }) : route.abort();
  });
  await page.goto(twin, { waitUntil: "domcontentloaded" });
  const read = () => page.evaluate(() => window.SwarmSimulationBridge.getState());
  await page.waitForFunction(() => window.SwarmSimulationBridge?.getState().vehicleCount === 5);
  const city = await read();
  assert.equal(city.sceneId, "city");
  assert.deepEqual(city.alignment.map(node => node.id), fleet);
  const roverBefore = city.alignment.find(v => v.id === "UGV-01").position;
  await page.waitForFunction(east => window.SwarmSimulationBridge.getState().alignment.find(v => v.id === "UGV-01")?.position.eastM !== east, roverBefore.eastM);
  live = true;
  await page.waitForFunction(() => {
    const state = window.SwarmSimulationBridge.getState();
    return state.sceneId === "recon" && state.dataMode === "live" && state.alignment.length === 3;
  });
  const real = await read();
  assert.deepEqual(real.alignment.map(node => node.id), ["UAV-01", "UAV-02", "UAV-03"]);
  live = false;
  await page.waitForFunction(() => window.SwarmSimulationBridge.getState().connection === "stale");
  assert.deepEqual((await read()).alignment, real.alignment);
  await page.goto(twin + "/?mode=live");
  await page.waitForFunction(() => window.SwarmSimulationBridge?.getState().sceneId === "recon");
  assert.equal((await read()).vehicleCount, 0);
  assert.ok(requests.length > 0);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  console.log("Default city fleet moves offline; a fresh recon snapshot replaces it; LIVE stalls without synthetic nodes");
  await context.close();
}
