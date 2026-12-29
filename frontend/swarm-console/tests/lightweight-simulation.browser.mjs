import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

// Replay the producer's archived responses in the actual console and Cesium
// build. All network is intercepted, including the isolated city preview.
const consoleRoot = fileURLToPath(new URL("../", import.meta.url));
const { UAVSWARM_TWIN_DIST, UAVSWARM_LIGHTWEIGHT_CAPTURE_DIR, UAVSWARM_LIGHTWEIGHT_EVIDENCE_DIR } = process.env;
assert.ok(UAVSWARM_TWIN_DIST && UAVSWARM_LIGHTWEIGHT_CAPTURE_DIR && UAVSWARM_LIGHTWEIGHT_EVIDENCE_DIR,
  "Set the twin build, Runtime capture and evidence directories.");
const twinRoot = resolve(UAVSWARM_TWIN_DIST);
const evidenceDir = resolve(UAVSWARM_LIGHTWEIGHT_EVIDENCE_DIR);
const requireDependency = createRequire(resolve(process.env.UAVSWARM_PLAYWRIGHT_ROOT ?? resolve(consoleRoot, "simulation-3d"), "package.json"));
const { chromium } = requireDependency("playwright");
const { PNG } = requireDependency("pngjs");
const consoleOrigin = "http://127.0.0.1:5178";
const twinOrigin = "http://127.0.0.1:5179";
const runtimeOrigin = "http://127.0.0.1:8765";
const cityOrigin = "http://127.0.0.1:18767";
const previewPath = "/api/planner/plan-mission";
const tower = "qinglan-campus-control-tower";
const stadium = "qinglan-riverside-stadium";
const targetPoses = new Map([[tower, { eastM: 14, northM: 18, upM: 65.35 }],
  [stadium, { eastM: 680, northM: -55, upM: 65.35 }]]);
const fleetIds = ["MR-01", "MR-02", "FW-01", "VTOL-01", "UGV-01"];
const captureDir = resolve(UAVSWARM_LIGHTWEIGHT_CAPTURE_DIR);
const reportPath = resolve(captureDir, "report.json");
const report = JSON.parse(await readFile(reportPath, "utf8"));
const selected = [
  { id: "ordered-ab", name: "city-forward", targets: [tower, stadium] },
  { id: "ordered-ba", name: "city-reverse", targets: [stadium, tower] },
  { id: "reference-as-target", name: "city-reference" },
];
const cases = await Promise.all(selected.map(async item => {
  const entry = report.cases.find(value => value.case_id === item.id);
  assert.equal(entry?.http_status, 200, item.id);
  const capturePath = resolve(captureDir, entry.response_file);
  const saved = await readFile(capturePath);
  // The producer's report hashes the HTTP body before adding a file newline.
  const capture = saved.at(-1) === 0x0a ? saved.subarray(0, saved.at(-2) === 0x0d ? -2 : -1) : saved;
  assert.equal(createHash("sha256").update(capture).digest("hex"), entry.response_sha256);
  return { ...item, objective: entry.request.objective, capturePath, capture };
}));
const captures = new Map(cases.map(({ objective, capture }) => [objective, capture]));
const jsonHeaders = { "Access-Control-Allow-Origin": consoleOrigin };
const viewport = { width: 1440, height: 960 };
const browser = await chromium.launch({ headless: true, channel: process.env.UAVSWARM_BROWSER_CHANNEL || undefined });
const results = [];
const requests = [];
const unexpected = [];
const errors = [];
let lightweightActive = false;

async function advanceTo(page, frame, phase, waypointId = null) {
  for (let attempt = 0; attempt < 144; attempt++) {
    const state = await frame.evaluate(() => window.SwarmSimulationBridge.getState());
    if (state.lightweight?.phase === phase && state.lightweight.waypointId === waypointId) return state;
    await page.clock.fastForward(250);
  }
  assert.fail(`The lightweight replay did not reach ${phase} ${waypointId ?? ""}`);
}

async function captureCanvas(canvas, name) {
  const bytes = await canvas.screenshot();
  const png = PNG.sync.read(bytes);
  const colors = new Set();
  let overlayPixels = 0;
  for (let y = 80; y < png.height - 80; y++) {
    for (let x = 65; x < png.width - 65; x++) {
      const i = (y * png.width + x) * 4;
      if (i % 16 === 0) colors.add(png.data.readUInt32LE(i));
      const r = png.data[i], g = png.data[i + 1], b = png.data[i + 2];
      if (r >= 182 && r <= 195 && g >= 94 && g <= 106 && b >= 24 && b <= 39) overlayPixels++;
    }
  }
  assert.ok(colors.size > 8 && overlayPixels > 15, "The Cesium canvas must show a scene and the orange replay overlay");
  await writeFile(resolve(evidenceDir, `${name}-canvas.png`), bytes);
  return { colors: colors.size, overlayPixels };
}

try {
  await mkdir(evidenceDir, { recursive: true });
  const context = await browser.newContext({ viewport, serviceWorkers: "block" });
  await context.route("**/*", async route => {
    const request = route.request();
    const address = new URL(request.url());
    const method = request.method();
    const path = address.pathname;
    if (lightweightActive && [cityOrigin, runtimeOrigin].includes(address.origin) && method !== "OPTIONS") {
      requests.push({ origin: address.origin, method, path, body: request.postDataJSON() });
    }
    if (lightweightActive && address.origin === cityOrigin && path === previewPath && !address.search) {
      if (method === "POST" && request.frame() === page.mainFrame()) {
        const capture = captures.get(request.postDataJSON()?.objective);
        if (capture) return route.fulfill({ body: capture, contentType: "application/json; charset=utf-8", headers: jsonHeaders });
      }
      if (method === "OPTIONS") {
        return route.fulfill({ status: 204, headers: { ...jsonHeaders,
          "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type" } });
      }
    }
    if (!lightweightActive && address.origin === runtimeOrigin && method === "GET") {
      return route.fulfill({ json: path === "/api/health" ? { status: "ok" } : {}, headers: jsonHeaders });
    }
    const root = address.origin === twinOrigin ? twinRoot : address.origin === consoleOrigin ? resolve(consoleRoot) : null;
    if (method === "GET" && root) {
      const asset = resolve(root, "." + (path === "/" ? "/index.html" : path));
      if (asset.startsWith(root + sep)) return route.fulfill({ path: asset });
    }
    unexpected.push(`${method} ${address.href}`);
    return route.abort();
  });
  const page = await context.newPage();
  page.on("pageerror", error => errors.push(error.message));
  const now = Date.now();
  await page.clock.install({ time: new Date(now - 1000) });
  await page.clock.pauseAt(new Date(now));
  await page.goto(consoleOrigin);
  await page.locator(".nav button[title='任务规划']").click();
  await page.locator('[data-planning-mode="city"]').waitFor();
  await page.waitForFunction(() => state.apiStatus === "live" && !state.stateSyncInFlight && !state.auditInFlight,
    null, { polling: 25 });
  await page.evaluate(() => {
    const evidence = document.createElement("aside");
    evidence.textContent = "青岚市验收 · 归档 Runtime 回包回放";
    evidence.style.cssText = "position:fixed;bottom:8px;right:8px;z-index:10000;background:#431f0f;color:#fff;padding:6px 10px;border-radius:4px;pointer-events:none";
    document.body.append(evidence);
  });
  lightweightActive = true;
  await page.locator('[data-planning-mode="city"]').click();

  const twin = page.frameLocator("#simulation-frame");
  for (const { objective, name, targets, capturePath, capture } of cases) {
    await page.locator("#template-plan-objective").fill(objective);
    const response = page.waitForResponse(res => res.url() === cityOrigin + previewPath && res.request().method() === "POST");
    await page.getByRole("button", { name: "生成三维演示" }).click();
    const http = await response;
    const bytes = await http.body();
    assert.equal(http.status(), 200, bytes.toString("utf8"));
    assert.deepEqual(bytes, capture);
    const reply = JSON.parse(bytes.toString("utf8"));
    assert.equal(reply.execution_authorized, false);
    assert.deepEqual(reply.intent_resolution.catalog, {
      scene_id: "qinglan_city_v1", map_version: "qinglan-city-1", catalog_id: "qinglan-city-entities-v1",
    });
    const result = { objective, responsePath: capturePath, responseSha256: createHash("sha256").update(bytes).digest("hex"),
      intentSource: reply.intent_source, fallbackReason: reply.fallback_reason, executionAuthorized: false };
    if (targets) {
      assert.equal(reply.intent_source, "local_model");
      assert.equal(reply.model_diagnostics?.adopted, true);
      const bindings = reply.plan?.preview_binding?.bindings;
      assert.deepEqual(bindings?.targets, []);
      assert.deepEqual(bindings.preview_only_targets.map(entry => entry.entity_id), targets);
      await page.getByRole("heading", { name: "轻量仿真", exact: true }).waitFor();
      await page.getByText("轻量仿真 · 已连接", { exact: true }).waitFor();
      const frame = page.frames().find(item => item.url().startsWith(twinOrigin + "/"));
      const params = new URL(frame.url()).searchParams;
      assert.equal(params.get("mode"), "lightweight");
      assert.equal(params.has("planPreview"), false);
      const reached = await advanceTo(page, frame, "visit", targets[0]);
      assert.equal(reached.executionAuthorized, false);
      assert.equal(reached.sceneId, "city");
      assert.equal(reached.lightweight.intentSource, reply.intent_source);
      assert.deepEqual(reached.lightweight.targetIds, targets);
      assert.equal(reached.lightweight.vehicleId, "MR-01");
      assert.deepEqual(reached.lightweight.position, targetPoses.get(targets[0]));
      assert.deepEqual(reached.alignment.map(node => node.id), fleetIds);
      assert.notEqual(reached.lightweight.replayId, results.at(-1)?.replayId);
      assert.ok((await twin.locator("#lightweight-status").textContent()).startsWith("本地模型 ·"));
      const raster = await captureCanvas(twin.locator("#cesium-container canvas").first(), name);
      await page.screenshot({ path: resolve(evidenceDir, `${name}.png`), fullPage: true });

      const second = await advanceTo(page, frame, "visit", targets[1]);
      assert.deepEqual(second.lightweight.position, targetPoses.get(targets[1]));
      assert.deepEqual(second.alignment.slice(1).map(node => node.position), reached.alignment.slice(1).map(node => node.position));
      await page.clock.fastForward(32_000);
      const finished = await advanceTo(page, frame, "finished");
      const { eastM, northM, upM } = finished.lightweight.position;
      assert.equal(eastM, 0);
      assert.equal(northM, -145);
      assert.ok(Math.abs(upM - 0.35) < 1e-10);
      results.push({ ...result, ...raster, targets, replayId: reached.lightweight.replayId,
        visits: [reached.lightweight.position, second.lightweight.position], finalPosition: finished.lightweight.position });
      await page.getByRole("button", { name: "返回任务规划" }).click();
    } else {
      const { question, reason_code: reasonCode } = reply.intent_resolution;
      assert.equal(reasonCode, "TARGET_REFERENCE_ONLY");
      assert.equal(reply.plan, null);
      assert.equal(reply.intent_source, "rules");
      assert.equal(Object.hasOwn(reply, "model_diagnostics"), false);
      await page.getByText(question, { exact: true }).waitFor();
      await page.getByText(reasonCode, { exact: true }).waitFor();
      await page.getByText("离线规则识别 rules", { exact: true }).waitFor();
      assert.equal(await page.locator("#simulation-frame").count(), 0);
      assert.equal(await page.getByRole("heading", { name: "Runtime 模板大纲" }).count(), 0);
      await page.screenshot({ path: resolve(evidenceDir, `${name}.png`), fullPage: true });
      await page.locator(".nav button[title='三维集群态势']").click();
      await page.getByText("轻量仿真 · 已连接", { exact: true }).waitFor();
      await page.clock.fastForward(6000);
      const noReplay = await twin.locator("#lightweight-status").evaluate(() => window.SwarmSimulationBridge.getState());
      assert.equal(noReplay.lightweight, null);
      assert.equal(noReplay.executionAuthorized, false);
      assert.deepEqual(noReplay.alignment.map(node => node.id), fleetIds);
      assert.equal(await twin.locator("#play-button").isDisabled(), true);
      results.push({ ...result, question, reasonCode, replayStarted: false });
    }
  }
  assert.deepEqual(requests, cases.map(({ objective }) => ({ origin: cityOrigin, method: "POST", path: previewPath, body: { objective } })));
  await page.getByRole("button", { name: "返回任务规划" }).click();
  lightweightActive = false;
  await page.getByRole("button", { name: "退出轻量仿真" }).click();
  await page.locator('[data-planning-mode="sitl"]').click();
  await page.getByRole("button", { name: "预览三机分工" }).waitFor();
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  const summary = { source: "archived_city_response_replay", reportPath, viewport, browserVersion: browser.version(),
    producerVersions: report.versions, catalog: report.catalog, build: twinRoot, results, requests, unexpected, errors };
  await writeFile(resolve(evidenceDir, "summary.json"), JSON.stringify(summary, null, 2) + "\n");
  console.log("Qinglan browser checks passed: opposite landmark orders, reference-only refusal and three isolated preview requests.");
} finally {
  await browser.close();
}
