"use strict";

const assert = require("node:assert/strict");
const { createHash, webcrypto } = require("node:crypto");
const test = require("node:test");
const { parse, mount, verifyReport } = require("../task-memory-replay.js");
globalThis.crypto ??= webcrypto;
const scene = require("../simulation-3d/src/catalogs/qinglan-city-entities-v1.json");
const { scene_id, map_version, catalog_id } = scene;
const catalog = { scene_id, map_version, catalog_id };
const [runway, tower] = scene.preview_only_entity_ids;

// Match the producer's json.dumps(..., sort_keys=True, ensure_ascii=False) for this directory.
function sorted(value) {
  if (Array.isArray(value)) return "[" + value.map(sorted).join(", ") + "]";
  if (!value || typeof value !== "object") return JSON.stringify(value);
  return "{" + Object.keys(value).sort().map(key => JSON.stringify(key) + ": " + sorted(value[key])).join(", ") + "}";
}

function sample() {
  const empty = { targets: [], reference_only: [], excluded_targets: [], only_listed_targets: false };
  const task = { ...empty, targets: [runway, tower] };
  const changes = { added: [], removed: [], order_changed: false, new_reference_only: [],
    new_excluded: [], exclusion_lifted: [], only_changed: false };
  const fields = { intent_source: "rules", model_called: false, raw_model_output: null,
    fallback_reason: null, execution_authorized: false };
  const data = {
    schema: "task-memory-replay-v1", mode: "offline_replay", dialogue_id: "unit-test", catalog,
    catalog_sha256: createHash("sha256").update(sorted(scene)).digest("hex"),
    labels: Object.fromEntries(scene.catalog.map(item => [item.entity_id, item.label])),
    execution_authorized: false,
    turns: [
      { ...fields, turn: 1, objective: "跑道和测控塔", base_revision: 0, revision: 1,
        before: empty, candidate: task, after: task, changes: { ...changes, added: task.targets },
        status: "proposed", context_update: "scripted_accept", question: null, reason_code: "INITIAL_SCOPE" },
      { ...fields, turn: 2, objective: "那个", base_revision: 1, revision: 1,
        before: task, candidate: null, after: task, changes, status: "clarify",
        context_update: "unchanged", question: "哪个？", reason_code: "EDIT_UNRESOLVED" },
    ],
  };
  return JSON.parse(JSON.stringify(data));
}

test("offline replay validates the local city catalog and preserves a clarification without advancing", () => {
  const input = sample();
  assert.deepEqual(parse(JSON.stringify(input), catalog), input);
});

function rawSample() {
  const data = sample();
  Object.assign(data, { evaluation_mode: "raw_model_rollout", model_alias: "test", source_report_sha256: "a".repeat(64) });
  data.turns.forEach((turn, index) => Object.assign(turn, {
    intent_source: "local_model", model_called: true, raw_model_output: "test output",
    question: null, outcome: index ? "clarified" : "wrong_state", latency_ms: 12.345,
  }));
  return data;
}

function reportFixture(mutate = () => {}) {
  const data = rawSample();
  const empty = { t: [], r: [], x: [], only: false };
  const prediction = { ...empty, t: [1, 2] };
  const expected = { ...empty, t: [2, 1] };
  const model = data.turns.map((row, i) => ({
    dialogue: data.dialogue_id, turn: row.turn, objective: row.objective, reason_code: row.reason_code,
    before: i ? prediction : empty, candidate: i ? null : prediction, after: prediction,
    expected: i ? null : expected, raw: row.raw_model_output, outcome: row.outcome, latency_ms: row.latency_ms,
  }));
  const rules = model.map((row, i) => ({ ...row, raw: null, before: i ? expected : empty,
    candidate: i ? null : expected, after: expected, outcome: i ? "clarified" : "exact" }));
  const report = {
    model: { alias: data.model_alias }, catalog_sha256: data.catalog_sha256, execution_authorized: false,
    runs: [
      { method: data.evaluation_mode, confirmed_context: true, turns: model },
      { method: "rules", confirmed_context: true, turns: rules },
      { method: data.evaluation_mode, confirmed_context: false, turns: [] },
    ],
  };
  mutate(report);
  const bytes = Buffer.from(JSON.stringify(report));
  data.source_report_sha256 = createHash("sha256").update(bytes).digest("hex");
  return { data, bytes };
}

test("pair report bytes and full trace, exclude a rule result after contexts diverge", async () => {
  const { data, bytes } = reportFixture();
  const paired = await verifyReport(bytes, data);
  assert.deepEqual(paired[0].expected.targets, [tower, runway]);
  assert.deepEqual(paired[0].rule.candidate, paired[0].expected);
  assert.equal(paired[1].rule, null);
  assert.equal(paired[1].expected, null);
  await assert.rejects(verifyReport(Buffer.concat([bytes, Buffer.from("\n")]), data), /SHA-256/);
  const edited = rawSample();
  edited.source_report_sha256 = data.source_report_sha256;
  edited.turns[0].outcome = "exact";
  await assert.rejects(verifyReport(bytes, edited), /第 1 轮/);
});

test("a matching file fingerprint alone cannot validate a different experiment or incomplete trace", async () => {
  for (const change of [
    report => report.execution_authorized = true,
    report => report.model.alias = "other",
    report => report.model.prompt_version = "other",
    report => report.catalog_sha256 = "0".repeat(64),
    report => report.runs[0].confirmed_context = false,
    report => report.runs[0].method = "rules",
    report => report.runs.push(report.runs[0]),
    report => report.runs[0].turns[1].dialogue = "other",
    report => report.runs[0].turns[1].before = { t: [], r: [], x: [], only: false },
    report => report.runs[0].turns[1].turn++,
    report => report.runs[0].turns[1].raw = "edited",
    report => report.runs[0].turns[0].candidate = null,
    report => report.runs[0].turns[0].expected.t = [1, 5],
    report => report.runs[0].turns[0].expected.t = [0],
  ]) {
    const { data, bytes } = reportFixture(change);
    await assert.rejects(verifyReport(bytes, data));
  }
});

function replayHarness() {
  const events = {};
  const input = { addEventListener(type, f) { events.load = f; } };
  const output = { addEventListener(type, f) { events[type] = f; } };
  const root = { ...output, isConnected: true, querySelector: selector => selector === "input" ? input : output };
  mount(root, catalog, { esc: String, panel: (title, content) => title + content, badge: String });
  return {
    output,
    load(data) {
      input.files = [{ size: 123, text: async () => JSON.stringify(data) }];
      return events.load();
    },
    verify(arrayBuffer) {
      return events.change({ target: { id: "memory-report-file", files: [{ size: 123, arrayBuffer }] } });
    },
    click(dataset) { events.click({ target: { closest: () => ({ dataset }) } }); },
    key(key) { events.keydown({ key, preventDefault() {} }); },
  };
}

test("score groups and turn navigation keep verification state until evidence changes", async () => {
  const ui = replayHarness();
  const { data, bytes } = reportFixture();
  await ui.load(data);
  assert.match(ui.output.innerHTML, /未核验/);
  assert.doesNotMatch(ui.output.innerHTML, /has-expected/);
  await ui.verify(() => bytes);
  assert.match(ui.output.innerHTML, /与原报告逐轮一致/);
  assert.match(ui.output.innerHTML, /has-expected/);
  assert.match(ui.output.innerHTML, /预测与标注的差异 · 目标顺序/);
  assert.match(ui.output.innerHTML, /同一输入与上下文 · 规则结果/);
  ui.key("ArrowRight");
  assert.match(ui.output.innerHTML, /应请求澄清/);
  assert.match(ui.output.innerHTML, /跳过对比/);
  ui.key("ArrowLeft");
  assert.match(ui.output.innerHTML, /第 1 \/ 2 轮/);
  ui.click({ outcome: "clarified" });
  assert.match(ui.output.innerHTML, /第 2 \/ 2 轮/);
  ui.click({ error: "" });
  assert.match(ui.output.innerHTML, /第 1 \/ 2 轮/);
  ui.click({ turn: "2" });
  assert.match(ui.output.innerHTML, /第 2 \/ 2 轮/);
  await ui.verify(() => Buffer.from("other"));
  assert.match(ui.output.innerHTML, /未核验/);
  assert.doesNotMatch(ui.output.innerHTML, /has-expected|跳过对比/);
  let finish;
  const delayed = ui.verify(() => new Promise(resolve => { finish = () => resolve(bytes); }));
  await ui.load(sample());
  finish();
  await delayed;
  assert.doesNotMatch(ui.output.innerHTML, /memory-report-file|has-expected|文件评分/);
  assert.match(ui.output.innerHTML, /离线规则识别/);
});

test("raw model scores distinguish scripted predictions, clarification and invalid output", async () => {
  const events = {};
  const input = { addEventListener(type, handler) { events[type] = handler; } };
  const output = { ...input };
  const root = { isConnected: true, querySelector: selector => selector === "input" ? input : output };
  mount(root, catalog, { esc: String, panel: (title, content) => title + content, badge: String });
  for (const [prediction, nonPrediction] of [["exact", "clarified"], ["wrong_state", "abstained"], ["false_binding", "invalid"]]) {
    const data = rawSample();
    data.turns[0].outcome = prediction;
    data.turns[1].outcome = nonPrediction;
    if (nonPrediction === "invalid") data.turns[1].status = "invalid";
    input.files = [{ size: 123, text: async () => JSON.stringify(data) }];
    await events.change();
    assert.match(output.innerHTML, new RegExp(prediction));
    assert.match(output.innerHTML, /脚本保留的预测/);
    assert.match(output.innerHTML, /12\.345 ms/);
    assert.match(output.innerHTML, /test output/);
    events.click({ target: { closest: () => ({ dataset: { step: "1" } }) } });
    assert.match(output.innerHTML, new RegExp(nonPrediction));
    assert.match(output.innerHTML, /保留上版 · 第 1 版/);
    assert.doesNotMatch(output.innerHTML, /离线规则识别|脚本采纳|降级原因/);
    if (nonPrediction === "invalid") {
      assert.match(output.innerHTML, /模型输出无效、保留上版/);
      assert.doesNotMatch(output.innerHTML, /追问|澄清/);
    } else {
      assert.match(output.innerHTML, /模型请求澄清，未生成具体问句/);
    }
  }
});

test("only the declared raw model format can omit a question or report invalid output", () => {
  const rules = sample();
  rules.turns[1].question = null;
  assert.throws(() => parse(JSON.stringify(rules), catalog));
  for (const mutate of [
    data => delete data.evaluation_mode,
    data => data.source_report_sha256 = "unknown",
    data => data.model_alias = "",
    data => data.turns[0].latency_ms = -1,
    data => data.turns[0].model_called = false,
    data => data.turns[0].intent_source = "rules",
    data => data.turns[0].fallback_reason = "model_invalid_output",
    data => data.turns[0].raw_model_output = " ",
    data => data.turns[1].question = "补写的追问",
    data => data.turns[1].outcome = "other",
    data => data.turns[1].outcome = "invalid",
    data => data.turns[1].status = "invalid",
    data => data.turns[1].execution_authorized = true,
    data => data.turns[1].revision++,
    data => data.turns[1].after.targets.reverse(),
  ]) {
    const data = rawSample();
    mutate(data);
    assert.throws(() => parse(JSON.stringify(data), catalog));
  }
});

test("a late read cannot revive the previous dialogue after replacement or exit", async () => {
  const events = {};
  const input = { addEventListener(type, handler) { events[type] = handler; } };
  const output = { ...input, textContent: "" };
  const root = { isConnected: true, querySelector: selector => selector === "input" ? input : output };
  const ui = { esc: String, panel: (_, content) => content, badge: String };
  mount(root, catalog, ui);
  const select = text => {
    input.files = [{ size: 100, text }];
    return events.change();
  };
  let finish;
  const delayed = () => new Promise(resolve => { finish = () => resolve(JSON.stringify(sample())); });
  const first = select(delayed);
  await select(() => "bad JSON");
  finish();
  await first;
  assert.match(output.textContent, /无法回放/);
  assert.equal(output.innerHTML, undefined);
  const last = select(delayed);
  root.isConnected = false;
  finish();
  await last;
  assert.equal(output.innerHTML, undefined);
});

for (const [name, change] of [
  ["wrong scene", data => data.catalog.scene_id = "simple_recon_v0_1"],
  ["wrong map", data => data.catalog.map_version = "other"],
  ["wrong fingerprint", data => data.catalog_sha256 = "0".repeat(64)],
  ["swapped label", data => data.labels[tower] = "青岚河"],
  ["missing file authorization", data => delete data.execution_authorized],
  ["turn authorization", data => data.turns[1].execution_authorized = true],
  ["string flag", data => data.turns[0].execution_authorized = "false"],
  ["missing turn", data => data.turns[1].turn++],
  ["version jump", data => data.turns[1].base_revision++],
  ["before order changed", data => data.turns[1].before.targets.reverse()],
  ["candidate differs", data => data.turns[0].candidate.targets.reverse()],
  ["invented edit", data => data.turns[0].changes.removed.push(tower)],
  ["missing question", data => data.turns[1].question = null],
  ["adoption on clarification", data => data.turns[1].revision++],
  ["unrecorded model call", data => data.turns[0].intent_source = "local_model"],
  ["model text without a call", data => data.turns[0].raw_model_output = "text"],
  ["unknown target", data => data.turns[0].candidate.targets[1] = "target-001"],
]) {
  test("reject the complete memory replay for " + name, () => {
    const input = sample();
    change(input);
    assert.throws(() => parse(JSON.stringify(input), catalog));
  });
}
