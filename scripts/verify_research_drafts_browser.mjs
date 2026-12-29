// Independent loopback UI test. No mocks: only a fresh test draft is created/edited.
import assert from "node:assert/strict";
import { createRequire } from "node:module";
import { mkdir, writeFile } from "node:fs/promises";
import { resolve, join } from "node:path";

const [target, expectation] = process.argv.slice(2);
assert(target && ["local_model", "model_unavailable"].includes(expectation),
  "usage: node scripts/verify_research_drafts_browser.mjs NEW_OUTPUT_DIRECTORY local_model|model_unavailable");
const dependencies = resolve(process.env.UAVSWARM_PLAYWRIGHT_ROOT || "frontend/swarm-console/simulation-3d");
const { chromium } = createRequire(join(dependencies, "package.json"))("playwright");
const base = "http://127.0.0.1:5178";
const api = "http://127.0.0.1:18767/api/research/task-drafts/";
const allowed = ["open", "preview", "adopt", "inspect", "close"].map(op => api + op);
await mkdir(target); // Never overwrite or mix earlier evidence.
const browser = await chromium.launch({ channel: process.env.UAVSWARM_BROWSER_CHANNEL || "chrome", headless: true });
const report = { expectation, operations: [], turns: [], errors: [], blockedWrites: [], passed: false };
try {
  const page = await browser.newPage({ viewport: { width: 1440, height: 960 }, serviceWorkers: "block" });
  page.setDefaultTimeout(25000);
  page.on("pageerror", e => report.errors.push(e.name));
  await page.route("**/*", route => {
    const request = route.request(), url = new URL(request.url()), method = request.method();
    if ((url.origin === base && method === "GET") ||
        (allowed.includes(url.href) && ["OPTIONS", "POST"].includes(method))) return route.continue();
    if (!["GET", "OPTIONS"].includes(method)) report.blockedWrites.push(url.pathname);
    return route.abort();
  });
  await page.goto(base + "/", { waitUntil: "domcontentloaded" });
  await page.locator('.nav button[title="任务规划"]').click();
  await page.locator('[data-planning-mode="drafts"]').click();
  const input = page.locator("#draft-objective"), current = page.locator("#draft-current");
  let sid;
  async function submit(op) {
    const [response] = await Promise.all([
      page.waitForResponse(r => r.url() === api + op && r.request().method() === "POST"),
      page.locator("#draft-" + op).click(),
    ]);
    const reply = await response.json();
    assert.equal(reply.execution_authorized, false);
    assert.equal(response.status(), 200, reply.error);
    assert.equal(reply.plan, null);
    if (op === "open") sid = reply.session_id;
    assert(sid && reply.session_id === sid, "session changed");
    report.operations.push({ op, status: reply.status, revision: reply.revision, execution_authorized: false });
    if (op !== "close") await input.waitFor();
    return reply;
  }

  const first = await submit("open");
  assert.equal(first.draft_model_enabled, true);
  const tower = "qinglan-campus-control-tower", stadium = "qinglan-riverside-stadium";
  const trials = [
    ["先巡检测控塔，再核对滨河体育场。", [tower, stadium]],
    [expectation === "local_model" ? "请将这两项目标顺序互换" : "顺序对调", [stadium, tower]],
    ["只核对那个", null],
  ];
  for (const [index, [objective, expected]] of trials.entries()) {
    await input.fill(objective);
    const response = await submit("preview"), turn = response.turns.at(-1);
    const { proposal_id, ...safe } = turn;
    report.turns.push(safe);
    await current.locator(".draft-source").getByText(turn.intent_source, { exact: true }).waitFor();
    await page.locator(`[data-draft-turn="${index + 1}"]`).waitFor();
    await page.screenshot({ path: join(target, `turn-${index + 1}.png`), fullPage: true });
    assert.equal(response.revision, index);
    assert.equal(turn.execution_authorized, false);
    assert.deepEqual(response.confirmed, turn.before);
    assert.equal(turn.objective, objective);
    if (turn.raw_model_output != null) assert.equal(await current.locator("pre").textContent(), turn.raw_model_output);
    if (expected) {
      assert.equal(turn.model_called, true);
      assert.equal(turn.model_adopted, expectation === "local_model");
      assert.equal(turn.intent_source, expectation === "local_model" ? "local_model" : "rules");
      assert.equal(turn.fallback_reason, expectation === "local_model" ? null : "model_unavailable");
      assert.deepEqual(turn.candidate?.targets, expected);
      const accepted = await submit("adopt");
      assert.equal(accepted.revision, index + 1);
      assert.deepEqual(accepted.confirmed, turn.candidate);
      await page.locator("#draft-confirmed").getByText("第 " + (index + 1) + " 版", { exact: true }).waitFor();
    } else {
      assert.equal(turn.status, "clarify");
      assert.equal(turn.model_called, false);
      assert.equal(proposal_id, null);
      assert(turn.question && (await current.innerText()).includes(turn.question));
    }
  }
  assert.equal((await submit("inspect")).revision, 2);
  await submit("close");
  await page.locator("#draft-open").waitFor();
  assert.deepEqual(report.errors, []);
  assert.deepEqual(report.blockedWrites, []);
  report.passed = true;
} finally {
  await browser.close();
  await writeFile(join(target, "summary.json"), JSON.stringify(report, null, 2), { flag: "wx" });
  console.log(JSON.stringify({ passed: report.passed, count: report.operations.length,
    turns: report.turns.map(t => [t.intent_source, t.model_called, t.fallback_reason, t.reason_code]) }));
}
