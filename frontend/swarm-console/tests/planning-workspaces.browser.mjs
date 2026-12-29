import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";

// Run with node tests/planning-workspaces.browser.mjs. No HTTP server, model,
// or 3D build is needed. Only synthetic read-only previews are returned.
const root = fileURLToPath(new URL("../", import.meta.url));
const dependencies = process.env.UAVSWARM_PLAYWRIGHT_ROOT ?? resolve(root, "simulation-3d");
const { chromium } = createRequire(resolve(dependencies, "package.json"))("playwright");
const origin = "http://127.0.0.1:5178";
const runtime = "http://127.0.0.1:8765/api";
const city = "http://127.0.0.1:18767/api/planner/plan-mission";
const intent = runtime + "/planner/plan-mission";
const sitl = runtime + "/plans/preview";
const catalog = { scene_id: "qinglan_city_v1", map_version: "qinglan-city-1", catalog_id: "qinglan-city-entities-v1" };
const base = { contract_version: "1.0", execution_authorized: false, intent_source: "rules", fallback_reason: null };
const reference = "巡检青岚河";
const question = "青岚河只能作为定位参照，请指定核对目标。";
const routeText = "先巡检测控塔，再核对滨河体育场。";
const simpleText = "把参考点列为目标";
const sitlText = "三机分区飞抵，悬停后返回并降落。";
const blocked = { ...base, result: "blocked", plan_source: "none", plan: null };
const replies = new Map([
  [intent, { ...blocked, intent_resolution: { status: "needs_clarification",
    reason_code: "TARGET_AMBIGUOUS", question: "西侧参考点还是东侧参考点？" } }],
  [sitl, { ...blocked, failure_reason: "TEST_SITL_PREVIEW_BLOCKED" }],
  [city, { ...blocked, intent_resolution: { status: "needs_clarification", reason_code: "TARGET_REFERENCE_ONLY",
    question, catalog } }],
]);
const resolved = {
  ...base, result: "ready", plan_source: "template",
  intent_resolution: { status: "resolved", mission_type: "inspection_snapshot", catalog },
  plan: { mission_type: "inspection_snapshot", preview_binding: {
    catalog, steps_are_outline: true, bindings: { targets: [], preview_only_targets: [
      { entity_id: "qinglan-campus-control-tower", label: "测控塔" },
      { entity_id: "qinglan-riverside-stadium", label: "滨河体育场" },
    ] },
  } },
};

const posts = [];
const unexpected = [];
const errors = [];
const headers = { "Access-Control-Allow-Origin": origin };
let twinVisits = 0;
let cityWait;
const browser = await chromium.launch({ headless: true, channel: process.env.UAVSWARM_BROWSER_CHANNEL || "chrome" });
try {
  const context = await browser.newContext({ viewport: { width: 1366, height: 768 }, serviceWorkers: "block" });
  await context.route("**/*", async route => {
    const req = route.request();
    const method = req.method();
    const url = new URL(req.url());
    if (method === "GET" && url.origin === origin && /^\/[\w.-]+\.(js|css|html)$/.test(url.pathname)) {
      return route.fulfill({ path: resolve(root, url.pathname.slice(1)) });
    }
    if (method === "GET" && url.href === runtime + "/health") return route.abort();
    if (method === "GET" && url.origin === "http://127.0.0.1:5179" && url.searchParams.get("mode") === "lightweight") {
      twinVisits++;
      return route.fulfill({ contentType: "text/html", body: "<!doctype html><p>Stub frame</p>" });
    }
    if (replies.has(url.href)) {
      if (method === "OPTIONS") return route.fulfill({ status: 204, headers: {
        ...headers, "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type",
      } });
      if (method === "POST") {
        const body = req.postDataJSON();
        posts.push([url.href, body]);
        if (url.href === city && body.objective === routeText) {
          if (cityWait) await cityWait;
          return route.fulfill({ headers, json: resolved });
        }
        return route.fulfill({ headers, json: replies.get(url.href) });
      }
    }
    unexpected.push(method + " " + url.href);
    return route.abort();
  });
  const page = await context.newPage();
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin + "/index.html");
  page.setDefaultTimeout(5000);
  await page.locator('.nav button[title="任务规划"]').click();
  const mode = id => page.locator(`[data-planning-mode="${id}"]`);
  const input = page.locator("#template-plan-objective");
  const preview = page.locator("#template-plan-preview");
  const citySubmit = page.locator("#lightweight-simulation-submit");
  const sitlSubmit = page.locator("#sitl-plan-preview").getByRole("button", { name: "预览三机分工" });
  const switchTo = async id => {
    await mode(id).click();
    assert.equal(await mode(id).getAttribute("aria-pressed"), "true");
    assert.equal(await page.locator('[data-planning-mode][aria-pressed="true"]').count(), 1);
  };

  assert.equal(await mode("intent").getAttribute("aria-pressed"), "true");
  await input.fill(simpleText);
  await page.locator("#template-plan-submit").click();
  await preview.getByText("TARGET_AMBIGUOUS", { exact: true }).waitFor();

  await switchTo("city");
  assert.notEqual(await input.inputValue(), simpleText);
  assert.equal(await sitlSubmit.isVisible(), false);
  await page.locator("#template-plan-example").click();
  assert.equal(await input.inputValue(), routeText);
  await input.fill(reference);
  await citySubmit.click();
  await preview.getByText(question, { exact: true }).waitFor();
  assert.match(await preview.innerText(), /TARGET_REFERENCE_ONLY/);
  assert.equal(await page.locator("iframe").count(), 0);
  assert.equal(await input.isEditable(), true);

  await switchTo("sitl");
  assert.notEqual(await input.inputValue(), reference);
  assert.equal(await citySubmit.isVisible(), false);
  await input.fill(sitlText);
  await sitlSubmit.click();
  await page.getByText(/TEST_SITL_PREVIEW_BLOCKED/).waitFor();
  assert.equal(await page.locator("#sitl-plan-confirm:enabled").count(), 0);

  await switchTo("city");
  assert.equal(await input.inputValue(), reference);
  assert.doesNotMatch(await preview.innerText(), /TARGET_REFERENCE_ONLY/);
  await input.fill(routeText);
  // Hold a valid response until the user has left the city tab. A stale
  // success must neither overwrite the intent draft nor navigate to the twin.
  let release;
  cityWait = new Promise(resolve => { release = resolve; });
  const pending = page.waitForRequest(request => request.url() === city && request.method() === "POST");
  await citySubmit.click();
  const delayed = await pending;
  try {
    assert.equal(await input.isEditable(), false);
    assert.equal(await citySubmit.isDisabled(), true);
    assert.equal(await input.inputValue(), delayed.postDataJSON().objective);
    await switchTo("intent");
    assert.equal(await input.inputValue(), simpleText);
  } finally {
    release();
    cityWait = null;
  }
  const response = await delayed.response();
  if (response) await response.finished();
  await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
  assert.equal(await mode("intent").getAttribute("aria-pressed"), "true");
  assert.equal(await input.inputValue(), simpleText);
  assert.doesNotMatch(await preview.innerText(), /TARGET_AMBIGUOUS|qinglan_city_v1|TARGET_REFERENCE_ONLY|测控塔/);
  assert.equal(twinVisits, 0);

  // Positive control using the same city response while this tab is active.
  await switchTo("city");
  assert.equal(await input.inputValue(), routeText);
  await citySubmit.click();
  await page.frameLocator("#simulation-frame").getByText("Stub frame").waitFor();
  assert.equal(twinVisits, 1);
  await page.getByRole("button", { name: "返回任务规划", exact: true }).click();
  await switchTo("intent");
  assert.equal(await input.inputValue(), simpleText);
  assert.doesNotMatch(await preview.innerText(), /qinglan_city_v1|测控塔|TARGET_REFERENCE_ONLY/);
  await switchTo("sitl");
  assert.equal(await input.inputValue(), sitlText);
  assert.doesNotMatch(await page.locator("#sitl-plan-preview").innerText(), /TEST_SITL_PREVIEW_BLOCKED/);

  await switchTo("research");
  await page.getByRole("button", { name: "多轮任务记忆回放", exact: true }).click();
  await page.locator("#memory-file").waitFor();
  assert.equal(await input.isVisible(), false);
  await page.getByRole("button", { name: "退出并清空", exact: true }).click();
  await switchTo("research");
  await page.getByRole("link", { name: "断联与恢复对账" }).click();
  await page.locator("#lab-empty").waitFor();
  assert.equal(page.url(), origin + "/distributed-lab.html");
  assert.equal(await page.locator("#lab-timeline").isDisabled(), true);
  assert.deepEqual(posts, [
    [intent, { objective: simpleText }], [city, { objective: reference }],
    [sitl, { objective: sitlText }], [city, { objective: routeText }], [city, { objective: routeText }],
  ]);
  assert.deepEqual(unexpected, []);
  assert.deepEqual(errors, []);
  console.log("Planning workspaces passed: isolated drafts, delayed reply, offline lab link, 5 intercepted previews, 0 execution requests.");
} finally {
  await browser.close();
}
