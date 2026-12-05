import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdir, readFile, writeFile } from "node:fs/promises";
import { createRequire } from "node:module";
import { resolve, sep } from "node:path";
import { fileURLToPath } from "node:url";

// Replay captured Runtime responses in the actual console and Cesium build.
// All requests are intercepted. No services start and the model is not rerun.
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
const previewPath = "/api/planner/plan-mission";
const cases = [
  { objective: "巡检东北视觉标记", capture: 2, target: "target-001", eastM: 15, northM: 30 },
  { objective: "巡检西北区域", capture: 1, target: "demo-area-001", eastM: -16, northM: 33 },
  { objective: "把参考点列为目标", capture: 3 },
];
const captures = new Map(await Promise.all(cases.map(async ({ objective, capture }) => {
  const file = resolve(UAVSWARM_LIGHTWEIGHT_CAPTURE_DIR, `replay-${capture}.response.json`);
  const bytes = await readFile(file);
  const reply = JSON.parse(bytes.toString("utf8"));
  assert.equal(reply.execution_authorized, false);
  return [objective, { file, sha256: createHash("sha256").update(bytes).digest("hex"), reply }];
})));
const jsonHeaders = { "Access-Control-Allow-Origin": consoleOrigin };
const viewport = { width: 1440, height: 960 };
const browser = await chromium.launch({ headless: true, channel: process.env.UAVSWARM_BROWSER_CHANNEL || undefined });
const results = [];
const requests = [];
const unexpected = [];
const errors = [];
let lightweightActive = false;

async function advanceTo(page, frame, phase) {
  for (let attempt = 0; attempt < 100; attempt++) {
    const state = await frame.evaluate(() => window.SwarmSimulationBridge.getState());
    if (state.lightweight?.phase === phase) return state;
    await page.clock.fastForward(250);
  }
  assert.fail(`The lightweight replay did not reach ${phase}`);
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
    if (address.origin === runtimeOrigin) {
      if (lightweightActive) requests.push({ method, path, body: request.postDataJSON() });
      if (lightweightActive && method === "POST" && path === previewPath) {
        const capture = captures.get(request.postDataJSON()?.objective);
        if (capture) return route.fulfill({ json: capture.reply, headers: jsonHeaders });
      }
      if (!lightweightActive && method === "GET") {
        return route.fulfill({ json: path === "/api/health" ? { status: "ok" } : {}, headers: jsonHeaders });
      }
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
  await page.getByRole("button", { name: "预览三机分工" }).waitFor();
  await page.waitForFunction(() => state.apiStatus === "live" && !state.stateSyncInFlight && !state.auditInFlight,
    null, { polling: 25 });
  await page.evaluate(() => {
    const evidence = document.createElement("aside");
    evidence.textContent = "验收截图 · 归档 Runtime 回包回放";
    evidence.style.cssText = "position:fixed;bottom:8px;right:8px;z-index:10000;background:#431f0f;color:#fff;padding:6px 10px;border-radius:4px;pointer-events:none";
    document.body.append(evidence);
  });
  lightweightActive = true;

  const twin = page.frameLocator("#simulation-frame");
  for (const { objective, target, eastM, northM } of cases) {
    await page.locator("#template-plan-objective").fill(objective);
    await page.getByRole("button", { name: "轻量仿真执行" }).click();
    const { file, sha256, reply } = captures.get(objective);
    const result = { objective, responsePath: file, responseSha256: sha256, intentSource: reply.intent_source, executionAuthorized: false };
    if (target) {
      await page.getByRole("heading", { name: "轻量仿真", exact: true }).waitFor();
      await page.getByText("轻量仿真 · 已连接", { exact: true }).waitFor();
      const frame = page.frames().find(item => item.url().startsWith(twinOrigin + "/"));
      const params = new URL(frame.url()).searchParams;
      assert.equal(params.get("mode"), "lightweight");
      assert.equal(params.has("planPreview"), false);
      const reached = await advanceTo(page, frame, "visit");
      assert.equal(reached.executionAuthorized, false);
      assert.equal(reached.lightweight.intentSource, reply.intent_source);
      assert.deepEqual(reached.lightweight.targetIds, [target]);
      assert.equal(reached.lightweight.waypointId, target);
      assert.deepEqual(reached.lightweight.position, { eastM, northM, upM: 12 });
      assert.notEqual(reached.lightweight.replayId, results.at(-1)?.replayId);
      await twin.locator("#lightweight-source").getByText("本地模型 · 未授权飞行").waitFor();
      const raster = await captureCanvas(twin.locator("#cesium-container canvas").first(), target);
      await page.screenshot({ path: resolve(evidenceDir, `${target}.png`), fullPage: true });
      await page.clock.fastForward(25_000);
      const finished = await advanceTo(page, frame, "finished");
      assert.deepEqual(finished.lightweight.position, { eastM: 0, northM: 0, upM: 0 });
      results.push({ ...result, ...raster, target, replayId: reached.lightweight.replayId,
        visitPosition: reached.lightweight.position, finalPosition: finished.lightweight.position });
      await page.getByRole("button", { name: "返回任务规划" }).click();
    } else {
      const { question, reason_code: reasonCode } = reply.intent_resolution;
      await page.getByText(question, { exact: true }).waitFor();
      await page.getByText(reasonCode, { exact: true }).waitFor();
      await page.getByText("离线规则识别 rules", { exact: true }).waitFor();
      assert.equal(await page.locator("#simulation-frame").count(), 0);
      assert.equal(await page.getByRole("heading", { name: "Runtime 模板大纲" }).count(), 0);
      await page.screenshot({ path: resolve(evidenceDir, "clarification.png"), fullPage: true });
      await page.locator(".nav button[title='三维集群态势']").click();
      await page.getByText("轻量仿真 · 已连接", { exact: true }).waitFor();
      await page.clock.fastForward(6000);
      const noReplay = await twin.locator("#lightweight-status").evaluate(() => window.SwarmSimulationBridge.getState());
      assert.equal(noReplay.lightweight, null);
      assert.equal(noReplay.executionAuthorized, false);
      assert.equal(await twin.locator("#lightweight-play").isDisabled(), true);
      results.push({ ...result, question, reasonCode, replayStarted: false });
    }
  }
  assert.deepEqual(requests, cases.map(({ objective }) => ({ method: "POST", path: previewPath, body: { objective } })));
  await page.getByRole("button", { name: "返回任务规划" }).click();
  lightweightActive = false;
  await page.getByRole("button", { name: "退出轻量仿真" }).click();
  await page.getByRole("button", { name: "预览三机分工" }).waitFor();
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  const summary = { source: "archived_runtime_response_replay", viewport, browserVersion: browser.version(),
    build: twinRoot, results, requests, unexpected, errors };
  await writeFile(resolve(evidenceDir, "summary.json"), JSON.stringify(summary, null, 2) + "\n");
  console.log("Three archived replies verified in Chrome: two rendered visits and returns, one clarification with no replay, only three planner preview requests.");
} finally {
  await browser.close();
}
