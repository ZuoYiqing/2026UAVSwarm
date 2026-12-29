"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { createFlow } = require("../task-drafts.js");

const sid = "test-session";
const first = { turn: 1, objective: "核对测控塔。", status: "proposed", proposal_id: "proposal-1", base_revision: 0 };
const adopted = { ...first, status: "adopted" };
const second = { turn: 2, objective: "再加上滨河体育场。", status: "proposed", proposal_id: "proposal-2", base_revision: 1 };

function session(...turns) {
  return {
    schema: "task-draft-v1", mode: "research_draft", session_id: sid, idle_timeout_s: 1800,
    execution_authorized: false, plan: null, status: turns.at(-1)?.status ?? "empty",
    revision: turns.filter(t => t.status === "adopted").length,
    turns: turns.map(t => ({ ...t, execution_authorized: false })),
  };
}

function http(status, error) {
  return Object.assign(new Error(error), { kind: "http", status, payload: { error, execution_authorized: false } });
}

function harness(...responses) {
  const calls = [];
  const api = {};
  for (const op of ["open", "preview", "adopt", "inspect", "close"]) {
    api[op] = async (...args) => {
      calls.push([op, ...args]);
      const result = responses.shift();
      if (result instanceof Error) throw result;
      return result;
    };
  }
  const contract = { fingerprint: "catalog-fingerprint", validate: reply => reply };
  const flow = createFlow(api, contract, () => {});
  return { flow, calls, operations: () => calls.map(call => call[0]) };
}

async function previewFirst(flow) {
  await flow.send("open");
  flow.edit(first.objective);
  await flow.send("preview");
}

test("only an explicit adoption can advance the revision, once even on a double click", async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const { flow, calls, operations } = harness(session(), session(first), pending);
  await previewFirst(flow);
  assert.deepEqual(calls[0], ["open", "catalog-fingerprint"]);
  assert.deepEqual(calls[1].slice(0, 5), ["preview", sid, 1, 0, first.objective]);
  assert.equal(flow.view().session.revision, 0);
  assert.ok(flow.view().canAdopt);
  const adoption = flow.send("adopt");
  assert.equal(flow.view().busy, "adopt");
  assert.ok(!flow.view().canAdopt);
  const duplicate = flow.send("adopt");
  finish(session(adopted));
  await Promise.all([adoption, duplicate]);
  await flow.send("adopt");
  assert.deepEqual(calls[2], ["adopt", sid, 0, first.proposal_id]);
  assert.deepEqual(operations(), ["open", "preview", "adopt"]);
  assert.equal(flow.view().session.revision, 1);
  assert.ok(!flow.view().canAdopt);
});

test("unsent edits and historical turns block adoption of the latest proposal", async () => {
  const { flow, calls, operations } = harness(session(), session(first), session(adopted), session(adopted, second));
  await previewFirst(flow);
  await flow.send("adopt");
  flow.edit(second.objective);
  await flow.send("preview");
  assert.deepEqual(calls[3].slice(0, 5), ["preview", sid, 2, 1, second.objective]);
  assert.ok(flow.view().canAdopt);
  flow.edit("顺序对调。");
  assert.ok(!flow.view().canAdopt);
  await flow.send("adopt");
  flow.edit("");
  flow.select(1);
  assert.equal(flow.view().selected, 1);
  assert.ok(!flow.view().canAdopt);
  await flow.send("adopt");
  flow.select(0);
  assert.ok(flow.view().canAdopt);
  assert.deepEqual(operations(), ["open", "preview", "adopt", "preview"]);
});

test("an adoption timeout locks further writes until inspect resolves the original adoption", async () => {
  const timeout = Object.assign(new Error("timeout"), { kind: "timeout" });
  const { flow, calls, operations } = harness(session(), session(first), timeout, session(adopted));
  await previewFirst(flow);
  await flow.send("adopt");
  assert.ok(flow.view().uncertain);
  assert.ok(!flow.view().canAdopt);
  await flow.send("adopt");
  flow.edit(second.objective);
  assert.ok(!flow.view().canPreview);
  await flow.send("preview");
  await flow.send("open");
  assert.deepEqual(operations(), ["open", "preview", "adopt"]);
  await flow.send("inspect");
  assert.deepEqual(calls[3], ["inspect", sid]);
  assert.ok(!flow.view().uncertain);
  assert.equal(flow.view().session.revision, 1);
  assert.ok(!flow.view().canAdopt);
  flow.edit(second.objective);
  assert.ok(flow.view().canPreview);
});

test("after a lost preview, inspect can reveal a clarification that superseded the old proposal", async () => {
  const timeout = Object.assign(new Error("timeout"), { kind: "timeout" });
  const prior = { ...first, status: "superseded", superseded_by: 2 };
  const followup = { turn: 2, objective: "剩下那个也看一下。", base_revision: 0,
    status: "clarify", proposal_id: null, question: "请明确目标。" };
  const { flow, calls, operations } = harness(session(), session(first), timeout, session(prior, followup));
  await previewFirst(flow);
  flow.edit(followup.objective);
  await flow.send("preview");
  assert.deepEqual(calls[2].slice(0, 5), ["preview", sid, 2, 0, followup.objective]);
  assert.ok(flow.view().uncertain);
  flow.edit("");
  await flow.send("adopt");
  await flow.send("inspect");
  assert.ok(!flow.view().uncertain);
  assert.equal(flow.view().session.status, "clarify");
  assert.equal(flow.view().session.revision, 0);
  assert.ok(!flow.view().canAdopt);
  await flow.send("adopt");
  assert.deepEqual(operations(), ["open", "preview", "preview", "inspect"]);
});

test("draft_busy leaves only inspect and close available until the session is reconciled", async () => {
  const busy = http(409, "draft_busy");
  const { flow, calls, operations } = harness(session(), busy, busy, { ...session(), status: "closed" });
  await previewFirst(flow);
  assert.ok(flow.view().uncertain);
  assert.ok(!flow.view().canPreview);
  await flow.send("preview");
  await flow.send("inspect");
  assert.ok(flow.view().uncertain);
  await flow.send("close");
  assert.deepEqual(operations(), ["open", "preview", "inspect", "close"]);
  assert.deepEqual(calls[3], ["close", sid]);
  assert.equal(flow.view().session, null);
});

test("leaving the workspace invalidates a pending preview and its late reply", async () => {
  let finish;
  const pending = new Promise(resolve => { finish = resolve; });
  const { flow } = harness(session(), pending);
  await flow.send("open");
  flow.edit(first.objective);
  const preview = flow.send("preview");
  assert.equal(flow.view().busy, "preview");
  flow.leave();
  const left = flow.view();
  finish(session(first));
  await preview;
  assert.equal(flow.view().busy, "");
  assert.deepEqual(flow.view().session, left.session);
  assert.notEqual(flow.view().session?.status, "proposed");
  assert.ok(!flow.view().canAdopt);
});

test("an expired session removes its proposal and prevents stale adoption", async () => {
  const { flow, operations } = harness(session(), session(first), http(404, "draft_session_missing_or_expired"));
  await previewFirst(flow);
  await flow.send("inspect");
  assert.equal(flow.view().session, null);
  assert.ok(!flow.view().canAdopt);
  await flow.send("adopt");
  assert.deepEqual(operations(), ["open", "preview", "inspect"]);
});
