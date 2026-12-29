"use strict";

const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const test = require("node:test");
const vm = require("node:vm");

const adapter = fs.readFileSync(path.join(__dirname, "../runtime-api.js"), "utf8");
const endpoint = "http://127.0.0.1:18767/api/research/task-drafts/";
const session = "session-private-token";
const catalog = "74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956";
const objective = " 先巡检测控塔，再核对滨河体育场。 ";

function response(payload, status = 200) {
  return { ok: status >= 200 && status < 300, status, text: async () => JSON.stringify(payload) };
}

function harness(reply, search = "") {
  const calls = [];
  const timers = new Map();
  const window = {
    location: { search },
    setTimeout(fn, ms) { timers.set(ms, fn); return ms; },
    clearTimeout(ms) { timers.delete(ms); },
  };
  // No browser storage, LIVE adapter or real network is available here.
  vm.runInNewContext(adapter, {
    window, URLSearchParams, AbortController, DOMException, JSON,
    fetch(url, options) {
      calls.push({ url, options });
      return reply(options);
    },
  });
  return { api: window.SwarmRuntimeApi.taskDrafts, calls, timers };
}

test("the five draft operations use fixed POST paths and send only the contract fields", async () => {
  const payload = { schema: "task-draft-v1", mode: "research_draft", execution_authorized: false, plan: null };
  const { api, calls, timers } = harness(() => response(payload));
  const options = { baseUrl: "http://127.0.0.1:8765/api", method: "GET", redirect: "follow",
    body: { execution_authorized: true }, headers: { "X-Session": session } };
  assert.deepEqual(await api.open(catalog), payload);
  await api.preview(session, 1, 0, objective, options);
  await api.adopt(session, 0, "proposal-id", { decision: "approve" });
  await api.inspect(session);
  await api.close(session);
  const expected = [
    ["open", { catalog_sha256: catalog }],
    ["preview", { session_id: session, turn: 1, base_revision: 0, objective }],
    ["adopt", { session_id: session, base_revision: 0, proposal_id: "proposal-id", decision: "adopt_draft" }],
    ["inspect", { session_id: session }],
    ["close", { session_id: session }],
  ];
  assert.equal(calls.length, expected.length);
  for (const [i, { url, options }] of calls.entries()) {
    assert.equal(url, endpoint + expected[i][0]);
    assert.equal(options.method, "POST");
    assert.equal(options.redirect, "error");
    assert.deepEqual({ ...options.headers }, { "Content-Type": "application/json" });
    assert.deepEqual(JSON.parse(options.body), expected[i][1]);
  }
  assert.equal(timers.size, 0);
});

test("draft fields cannot forward nested client state, plan objects or missing identifiers", async () => {
  const { api, calls } = harness(assert.fail);
  const invalid = { kind: "draft_request_invalid" };
  await assert.rejects(api.preview(session, 1, 0, { objective, plan: {} }), invalid);
  await assert.rejects(api.adopt(session, 0, { proposal_id: "any", decision: "approve" }), invalid);
  await assert.rejects(api.inspect(), invalid);
  assert.equal(calls.length, 0);
});

test("preview hints and aborts use the planning deadline without retrying or falling back", async () => {
  for (const [search, max] of [["", 20000], ["?planTimeoutMs=29000", 29000]]) {
    const hints = [];
    const { api, calls, timers } = harness(({ signal }) => new Promise((resolve, reject) => {
      signal.addEventListener("abort", () => reject(new DOMException("timeout", "AbortError")));
    }), search);
    const pending = api.preview(session, 2, 1, objective, { onSlow: ms => hints.push(ms) });
    assert.deepEqual(hints, []);
    timers.get(5000)();
    assert.deepEqual(hints, [max]);
    assert.equal(calls[0].options.signal.aborted, false);
    timers.get(max)();
    await assert.rejects(pending, { kind: "timeout", url: endpoint + "preview" });
    assert.equal(timers.size, 0);
    assert.equal(calls.length, 1);
  }
});

test("a quick preview clears the caller's slow hint and timeout", async () => {
  const { api, timers } = harness(() => response({ status: "clarify" }));
  const pending = api.preview(session, 1, 0, objective, { slowHintMs: 400, timeoutMs: 900, onSlow: assert.fail });
  assert.deepEqual([...timers.keys()], [900, 400]);
  assert.deepEqual(await pending, { status: "clarify" });
  assert.equal(timers.size, 0);
});

test("draft errors retain HTTP details, never resubmit and never put the session in a URL", async () => {
  for (const [status, code] of [[404, "draft_session_missing_or_expired"], [409, "stale_or_foreign_proposal"],
    [429, "draft_session_limit"]]) {
    const payload = { error: code, execution_authorized: false };
    const { api, calls } = harness(() => response(payload, status));
    await assert.rejects(api.adopt(session, 0, "proposal-id"), {
      kind: "http", status, payload, url: endpoint + "adopt",
    });
    assert.equal(calls.length, 1);
  }
  const empty = harness(() => response(null, 500));
  await assert.rejects(empty.api.open(catalog), { kind: "http", status: 500, payload: null });
  const { api, calls } = harness(() => { throw new TypeError("offline"); });
  await assert.rejects(api.inspect(session), { kind: "network", url: endpoint + "inspect" });
  assert.equal(calls.length, 1);
});
