// Static build only: no servers, Runtime or SITL.
import assert from "node:assert/strict";
import { resolve, sep } from "node:path";
import { chromium } from "playwright";
import { PNG } from "pngjs";

const parent = "http://127.0.0.1:5178";
const twin = "http://127.0.0.1:5179";
const dist = resolve("dist");
const browser = await chromium.launch({ channel: process.env.PLAYWRIGHT_CHANNEL || "msedge", headless: true });
const cases = [
  { viewport: { width: 1366, height: 900 }, target: "target-001", eastM: 15, northM: 30, source: "local_model" },
  { viewport: { width: 390, height: 844 }, target: "demo-area-001", eastM: -16, northM: 33, source: "rules" },
];
try {
  for (const { viewport, target, eastM, northM, source } of cases) {
    const context = await browser.newContext({ viewport, serviceWorkers: "block" });
    const page = await context.newPage();
    const errors = [], forbidden = [], heavyEntries = [];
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
          <iframe id="twin" src="${twin}/?mode=lightweight&planPreview=runtime"></iframe>` });
      }
      if (/\/main-[^/]+\.js$/.test(url.pathname)) heavyEntries.push(url.pathname);
      const asset = resolve(dist, "." + (url.pathname === "/" ? "/index.html" : url.pathname));
      return asset.startsWith(dist + sep) ? route.fulfill({ path: asset }) : route.abort();
    });

    await page.clock.install();
    await page.goto(parent, { waitUntil: "domcontentloaded" });
    const frame = page.frameLocator("#twin");
    await frame.getByText("非 SITL", { exact: false }).waitFor();
    const inner = () => page.frames().find(frame => frame.url().startsWith(twin));
    const state = () => inner().evaluate(() => window.SwarmSimulationBridge?.getState());
    const send = (payload, type = "lightweight-simulation") => page.evaluate(({ payload, type, twin }) => {
      document.querySelector("#twin").contentWindow.postMessage({ type: "uav-swarm/" + type, payload }, twin);
    }, { payload, type, twin });
    await inner().waitForFunction(() => window.SwarmSimulationBridge?.getState().dataMode === "lightweight");
    assert.equal((await state()).lightweight, null);
    for (const selector of ["#goto-actions", "#action-takeoff", "#action-land", "#live-button"]) {
      assert.equal(await frame.locator(selector).count(), 0);
    }
    const payload = {
      version: "1.0", execution_authorized: false, intent_source: source,
      replay_id: target, scene_id: "simple_recon_v0_1", map_version: "simple_recon_v0_1-map-1",
      catalog_id: "simple_recon_v0_1-entities-v1", target_ids: [target],
    };
    const status = frame.locator("#lightweight-status");
    await inner().evaluate(payload => window.postMessage({ type: "uav-swarm/lightweight-simulation", payload }, location.origin), payload);
    await page.clock.runFor(50);
    assert.equal((await state()).lightweight, null, "self message must not start the replay");
    await send(payload);
    await inner().waitForFunction(() => window.SwarmSimulationBridge.getState().lightweight?.position.upM > 0);
    assert.equal((await state()).executionAuthorized, false);
    const button = frame.locator("#lightweight-play");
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

    await inner().waitForFunction(() => window.SwarmSimulationBridge.getState().lightweight?.phase === "visit");
    assert.deepEqual((await state()).lightweight.position, { eastM, northM, upM: 12 });
    const canvas = frame.locator("#cesium-container canvas").first();
    const screenshot = await canvas.screenshot({ path: `test-results/lightweight-${target}.png` });
    const png = PNG.sync.read(screenshot);
    const colors = new Set();
    let markerPixels = 0;
    for (let y = 90; y < png.height - 90; y += 1) {
      for (let x = 65; x < png.width - 65; x += 1) {
        const i = (y * png.width + x) * 4;
        if (i % 16 === 0) colors.add(png.data.readUInt32LE(i));
        const [r, g, b] = png.data.subarray(i, i + 3);
        // Reject the similarly colored East axis in the reference map.
        if (r >= 182 && r <= 195 && g >= 94 && g <= 106 && b >= 24 && b <= 39) markerPixels++;
      }
    }
    assert.ok(colors.size > 8 && markerPixels > 15, "The visible scene and orange replay must render");
    await page.clock.fastForward(24_000);
    await status.getByText("示意回放结束", { exact: true }).waitFor();
    assert.deepEqual((await state()).lightweight.position, { eastM: 0, northM: 0, upM: 0 });
    await send({ ...payload, replay_id: "reference-only", target_ids: ["building-001"] });
    await status.getByText("目标或场景无效 · 未启动", { exact: true }).waitFor();
    assert.equal((await state()).lightweight, null);
    await send(null);
    await status.getByText("等待已绑定目标", { exact: true }).waitFor();
    assert.deepEqual(errors, []);
    assert.deepEqual(forbidden, []);
    assert.deepEqual(heavyEntries, []);
    console.log(`${viewport.width}×${viewport.height} ${target}: catalog pose reached, ${markerPixels} orange pixels, returned to start, reference rejected, zero API requests`);
    await context.close();
  }
} finally {
  await browser.close();
}
