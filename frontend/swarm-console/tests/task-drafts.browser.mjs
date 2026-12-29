import assert from "node:assert/strict";
import { mkdir } from "node:fs/promises";
import { createRequire } from "node:module";
import { resolve } from "node:path";
import { fileURLToPath } from "node:url";
import { isDeepStrictEqual } from "node:util";

// Synthetic producer-shaped trace only. No service, model, or live execution.
// UAVSWARM_DRAFT_EVIDENCE_DIR optionally collects screenshots labelled as synthetic.
const root = fileURLToPath(new URL("../", import.meta.url));
const dependencies = process.env.UAVSWARM_PLAYWRIGHT_ROOT ?? resolve(root, "simulation-3d");
const { chromium } = createRequire(resolve(dependencies, "package.json"))("playwright");
const origin = "http://127.0.0.1:5178";
const endpoint = "http://127.0.0.1:18767/api/research/task-drafts/";
const catalog = { scene_id: "qinglan_city_v1", map_version: "qinglan-city-1", catalog_id: "qinglan-city-entities-v1" };
const digest = "74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956";
const sid = "synthetic-session-A".padEnd(32, "A");
const nextSid = "synthetic-session-B".padEnd(32, "B");
const base = {
  schema: "task-draft-v1", mode: "research_draft", session_id: sid, draft_model_enabled: true,
  execution_authorized: false, plan: null, catalog, catalog_sha256: digest,
  identity: {
    ...catalog, kind: "task-draft-v1", source: "research_draft", frame: null, clock: "turn_index",
    catalog_sha256: digest, catalog_digest_kind: "sorted_json_sha256", live: false, execution_authorized: false,
    geometry_version: null, geometry_sha256: null, world_sha256: null,
  },
};
const tower = "qinglan-campus-control-tower";
const stadium = "qinglan-riverside-stadium";
const empty = { targets: [], reference_only: [], excluded_targets: [], only_listed_targets: false };
const forward = { ...empty, targets: [tower, stadium] };
const reverse = { ...empty, targets: [stadium, tower] };
const changes = { added: [], removed: [], order_changed: false, new_reference_only: [],
  new_excluded: [], exclusion_lifted: [], only_changed: false };
const unchanged = { execution_authorized: false, context_update: "unchanged", adopted_at: null };
const model = { model_alias: "synthetic-draft-model", model_called: true };
const one = {
  ...unchanged, ...model, turn: 1, objective: "先巡检测控塔，再核对滨河体育场。",
  proposed_at: "2000-01-01T00:00:01+00:00", proposal_id: "a".repeat(32),
  status: "proposed", base_revision: 0, revision: 0, before: empty, candidate: forward, after: empty,
  proposed_changes: { ...changes, added: forward.targets }, question: null, reason_code: "MODEL_PROPOSED",
  intent_source: "local_model", model_adopted: true, model_latency_ms: 110,
  raw_model_output: '{"edits":[{"op":"append","ids":[2,4]}]}', fallback_reason: null,
  model_reason_code: "MODEL_PROPOSED",
};
const two = {
  ...unchanged, ...model, turn: 2, objective: "现在体育场优先，测控塔也保留。",
  proposed_at: "2000-01-01T00:00:03+00:00", proposal_id: "b".repeat(32),
  status: "proposed", base_revision: 1, revision: 1, before: forward, candidate: reverse, after: forward,
  proposed_changes: { ...changes, order_changed: true }, question: null, reason_code: "PRIORITIZE",
  intent_source: "rules", model_adopted: false, model_latency_ms: 220,
  raw_model_output: '{"edits":[{"op":"prioritize","ids":[7]}]}', fallback_reason: "model_invalid_output",
  model_reason_code: "INVALID_INDICES",
};
const three = {
  ...unchanged, turn: 3, objective: "只保留那个。", proposed_at: "2000-01-01T00:00:05+00:00",
  status: "clarify", proposal_id: null, base_revision: 2, revision: 2, before: reverse, after: reverse,
  candidate: null, proposed_changes: null, question: "具体指哪个对象？请说出目录名称或明确序号。",
  reason_code: "REFERENCE_UNRESOLVED", intent_source: "rules", model_called: false, model_adopted: false,
  model_alias: null, model_latency_ms: null, raw_model_output: null, fallback_reason: null, model_reason_code: null,
};
function adopted(row, adopted_at) {
  return { ...row, status: "adopted", context_update: "explicit_draft_adoption",
    revision: row.base_revision + 1, adopted_at, after: row.candidate };
}
const first = adopted(one, "2000-01-01T00:00:02+00:00");
const second = adopted(two, "2000-01-01T00:00:04+00:00");
function trace(...turns) {
  const last = turns.at(-1);
  return { ...base, idle_timeout_s: 1800, revision: last?.revision ?? 0,
    status: last?.status ?? "empty", confirmed: last?.after ?? empty, turns };
}
const session = { session_id: sid };
const preview = ({ turn, objective, base_revision }) => ({ ...session, turn, objective, base_revision });
const adopt = ({ proposal_id, base_revision }) => ({ ...session, proposal_id, base_revision, decision: "adopt_draft" });
const script = [
  ["open", { catalog_sha256: digest }, trace()],
  ["preview", preview(one), trace(one)],
  ["adopt", adopt(one), trace(first)],
  ["preview", preview(two), trace(first, two)],
  ["adopt", adopt(two), trace(first, second)],
  ["preview", preview(three), trace(first, second, three)],
  ["inspect", session, trace(first, second, three)],
  ["close", session, { ...base, status: "closed" }],
  ["open", { catalog_sha256: digest }, { ...trace(), session_id: nextSid }],
];

const browser = await chromium.launch({ channel: process.env.UAVSWARM_BROWSER_CHANNEL || "chrome", headless: true });
try {
  const context = await browser.newContext({ viewport: { width: 1440, height: 900 }, serviceWorkers: "block" });
  const headers = { "Access-Control-Allow-Origin": origin };
  const errors = [];
  let calls = 0;
  let draftsActive = false;
  const privateId = value => value.includes(sid) || value.includes(nextSid);
  await context.route("**/*", async route => {
    const request = route.request();
    const method = request.method();
    const url = new URL(request.url());
    if (privateId(url.href)) errors.push("session credential in URL");
    if (!draftsActive && method === "GET") {
      if (url.origin === origin && /^\/[\w.-]+\.(js|css|html)$/.test(url.pathname)) {
        return route.fulfill({ path: resolve(root, url.pathname.slice(1)) });
      }
      if (url.href === "http://127.0.0.1:8765/api/health") return route.abort();
    }
    const step = script[calls];
    if (draftsActive && step && url.href === endpoint + step[0]) {
      if (method === "OPTIONS") return route.fulfill({ status: 204, headers: {
        ...headers, "Access-Control-Allow-Methods": "POST", "Access-Control-Allow-Headers": "Content-Type",
      } });
      if (method === "POST" && isDeepStrictEqual(request.postDataJSON(), step[1])) {
        calls++;
        return route.fulfill({ headers, json: step[2] });
      }
    }
    errors.push(`Unexpected ${method} request or fields at step ${calls + 1}`);
    return route.abort();
  });
  const page = await context.newPage();
  page.on("pageerror", error => errors.push(error.message));
  await page.goto(origin + "/index.html");
  page.setDefaultTimeout(5000);
  const input = page.locator("#draft-objective");
  const current = page.locator("#draft-current");
  const confirmed = page.locator("#draft-confirmed");
  const feedback = page.locator("#draft-feedback");
  const adoptButton = page.locator("#draft-adopt");
  const canAdopt = async () => await adoptButton.isVisible() && await adoptButton.isEnabled();
  const evidence = process.env.UAVSWARM_DRAFT_EVIDENCE_DIR;
  async function capture(name) {
    if (!evidence) return;
    await mkdir(evidence, { recursive: true });
    await page.screenshot({ path: resolve(evidence, name + ".png"), fullPage: true });
  }
  async function checkPrivacy() {
    const surfaces = await page.evaluate(() => JSON.stringify([
      location.href, document.documentElement.outerHTML, localStorage, sessionStorage, document.cookie,
      Array.from(document.querySelectorAll("input,textarea"), field => field.value),
    ]));
    assert.equal(privateId(surfaces), false, "Session credential exposed in the page, URL or browser storage");
    assert.deepEqual(errors, []);
  }
  async function click(operation) {
    const index = calls;
    assert.equal(script[index]?.[0], operation);
    const [reply] = await Promise.all([
      page.waitForResponse(response => response.url() === endpoint + operation && response.request().method() === "POST"),
      page.locator("#draft-" + operation).click(),
    ]);
    await reply.finished();
    await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
    assert.equal(calls, index + 1);
    await checkPrivacy();
  }
  await page.locator('.nav button[title="任务规划"]').click();
  await page.locator('[data-planning-mode="drafts"]').click();
  draftsActive = true;
  if (evidence) await page.evaluate(() => {
    const note = document.createElement("aside");
    note.textContent = "浏览器回归 · 合成草稿回包 · 未调用模型";
    note.style.cssText = "position:absolute;right:12px;top:8px;background:#502f0d;color:white;padding:8px;z-index:1000;pointer-events:none";
    document.body.append(note);
  });
  await click("open");
  assert.equal(await canAdopt(), false);
  assert.match(await confirmed.innerText(), /第 0 版/);
  await input.fill(one.objective);
  await click("preview");
  assert.equal(await input.inputValue(), "");
  assert.equal(await canAdopt(), true);
  assert.equal(await current.locator("pre").textContent(), one.raw_model_output);
  assert.match(await current.innerText(), /local_model/);
  assert.match(await current.innerText(), /待采纳/);
  assert.match(await current.innerText(), /采用模型回答/);
  assert.doesNotMatch(await confirmed.innerText(), /测控塔|滨河体育场/);
  await capture("01-model-proposed");
  await input.fill("下一句待编辑");
  assert.equal(await canAdopt(), false);
  await input.clear();
  assert.equal(await canAdopt(), true);
  await click("adopt");
  assert.match(await confirmed.innerText(), /测控塔.*滨河体育场/s);
  assert.match(await feedback.innerText(), /已采纳/);
  assert.equal(await canAdopt(), false);

  await input.fill(two.objective);
  await click("preview");
  assert.match(await confirmed.innerText(), /测控塔.*滨河体育场/s);
  assert.match(await current.innerText(), /rules/);
  assert.match(await current.innerText(), /未采用模型回答/);
  assert.equal(await current.locator("pre").textContent(), two.raw_model_output);
  for (const text of [two.fallback_reason, two.model_reason_code]) {
    assert.ok((await current.textContent()).includes(text), "Missing model rejection evidence: " + text);
  }
  assert.equal(await canAdopt(), true);
  await capture("02-fallback-proposed");
  await click("adopt");
  const retained = await confirmed.innerText();
  assert.match(retained, /滨河体育场.*测控塔/s);
  await input.fill(three.objective);
  await click("preview");
  assert.ok((await current.innerText()).includes(three.question));
  assert.match(await current.innerText(), /未调用模型/);
  assert.equal(await confirmed.innerText(), retained);
  assert.equal(await canAdopt(), false);
  assert.doesNotMatch(await current.textContent(), /model_invalid_output|INVALID_INDICES/);

  await click("inspect");
  assert.equal(await page.locator("#draft-history [data-draft-turn]").count(), 3);
  await page.locator('#draft-history [data-draft-turn="1"]').click();
  assert.ok((await current.textContent()).includes(one.raw_model_output));
  assert.equal(await canAdopt(), false);
  assert.equal(await confirmed.innerText(), retained);
  await click("close");
  assert.equal(await page.locator("#draft-history").count(), 0);
  await click("open");
  assert.equal(await canAdopt(), false);
  assert.equal(await page.locator("#draft-history [data-draft-turn]").count(), 0);
  assert.doesNotMatch(await confirmed.innerText(), /测控塔|滨河体育场/);
  assert.ok(!(await current.textContent()).includes(one.raw_model_output));
  assert.equal(calls, script.length);
  await checkPrivacy();
  console.log("Synthetic draft checks passed. 9 intercepted draft operations, 2 manual adoptions, 0 execution requests.");
} finally {
  await browser.close();
}
