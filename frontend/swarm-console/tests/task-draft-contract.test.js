"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { fingerprint, labels, validate } = require("../task-draft-contract.js");
const scene = require("../simulation-3d/src/catalogs/qinglan-city-entities-v1.json");
const { scene_id, map_version, catalog_id } = scene;
const catalog = { scene_id, map_version, catalog_id };
const tower = "qinglan-campus-control-tower";
const stadium = "qinglan-riverside-stadium";
const blank = { targets: [], reference_only: [], excluded_targets: [], only_listed_targets: false };
const candidate = { ...blank, targets: [tower, stadium] };
const session_id = "test-session";
const envelope = {
  schema: "task-draft-v1", mode: "research_draft", session_id, catalog, catalog_sha256: fingerprint,
  execution_authorized: false, plan: null, identity: { ...catalog, source: "research_draft", kind: "task-draft-v1",
    catalog_sha256: fingerprint, catalog_digest_kind: "sorted_json_sha256", clock: "turn_index",
    frame: null, geometry_version: null, geometry_sha256: null, world_sha256: null,
    live: false, execution_authorized: false },
};
const empty = { ...envelope, idle_timeout_s: 1800, confirmed: blank, revision: 0, status: "empty", turns: [] };
const row = {
  turn: 1, objective: "先巡检测控塔，再核对滨河体育场。", base_revision: 0, revision: 0,
  status: "proposed", reason_code: "INITIAL_SCOPE", question: null, before: blank, candidate, after: blank,
  proposed_at: "2026-01-01T00:00:00+00:00", adopted_at: null, proposal_id: "test-proposal",
  proposed_changes: { added: [tower, stadium], removed: [], order_changed: false, new_reference_only: [],
    new_excluded: [], exclusion_lifted: [], only_changed: false },
  intent_source: "rules", model_called: false, fallback_reason: null, execution_authorized: false,
  context_update: "unchanged",
};
const proposed = { ...empty, status: "proposed", turns: [row] };
const accepted = { ...row, status: "adopted", context_update: "explicit_draft_adoption",
  adopted_at: "2026-01-01T00:00:01+00:00", after: candidate, revision: 1 };
const adopted = { ...empty, confirmed: candidate, revision: 1, status: "adopted", turns: [accepted] };
const question = { ...row, turn: 2, status: "clarify", question: "请明确目标。", reason_code: "EDIT_UNRESOLVED",
  objective: "那个。", proposal_id: null, candidate: null, proposed_changes: null };
const superseded = { ...row, status: "superseded", superseded_by: 2 };
const pendingQuestion = { ...empty, status: "clarify", turns: [superseded, question] };
const open = { op: "open", catalog_sha256: fingerprint };
const preview = { op: "preview", session_id, base_revision: 0, turn: 1, objective: row.objective };
const adopt = { op: "adopt", session_id, base_revision: 0, proposal_id: row.proposal_id, decision: "adopt_draft" };
const inspect = { op: "inspect", session_id };
const close = { op: "close", session_id };
const closed = { ...envelope, status: "closed" };
const copy = value => JSON.parse(JSON.stringify(value));

test("old rules drafts support immutable preview, explicit adoption and idempotent repeats", () => {
  assert.deepEqual(labels, Object.fromEntries(scene.catalog.map(item => [item.entity_id, item.label])));
  assert.equal(validate(empty, open, null), empty);
  assert.equal(validate(proposed, preview, empty), proposed);
  assert.equal(validate(copy(proposed), preview, proposed).revision, 0);
  assert.equal(validate(adopted, adopt, proposed), adopted);
  assert.equal(validate(copy(adopted), adopt, adopted).revision, 1);
  assert.equal(validate(closed, close, adopted), closed);
});

test("read back lost replies, including replacement and adoption followed by more history", () => {
  const next = { ...preview, turn: 2, objective: question.objective };
  assert.equal(validate(pendingQuestion, next, proposed), pendingQuestion);
  assert.equal(validate(pendingQuestion, inspect, empty), pendingQuestion);
  assert.equal(validate(adopted, inspect, proposed), adopted);
  const later = { ...adopted, status: "clarify", turns: [accepted, { ...question,
    before: candidate, after: candidate, revision: 1, base_revision: 1 }] };
  assert.equal(validate(later, inspect, proposed), later);
  assert.throws(() => validate(adopted, inspect, later), /回退/);
  assert.throws(() => validate(later, next, proposed), /改写/);
  assert.throws(() => validate(later, adopt, proposed), /采纳/);
});

test("ordered proposals may reorder retained targets but only adoption changes the confirmed order", () => {
  const reverse = { ...candidate, targets: [stadium, tower] };
  const second = { ...row, turn: 2, base_revision: 1, revision: 1, proposal_id: "other-proposal",
    before: candidate, after: candidate, objective: "顺序对调。", candidate: reverse,
    proposed_changes: { ...row.proposed_changes, added: [], order_changed: true } };
  const result = { ...adopted, turns: [accepted, second], status: "proposed" };
  const request = { ...preview, turn: 2, base_revision: 1, objective: second.objective };
  assert.deepEqual(validate(result, request, adopted).confirmed, candidate);
  const duplicate = copy(result);
  duplicate.turns[1].proposal_id = row.proposal_id;
  assert.throws(() => validate(duplicate, request, adopted));
  const stale = copy(result);
  stale.turns[1].proposed_changes.order_changed = false;
  assert.throws(() => validate(stale, request, adopted));
});

test("reject mismatched requests, authorization, stale sessions and extra plan data", () => {
  for (const args of [
    [empty, { ...open, catalog_sha256: "other" }], [empty, open, empty],
    [{ ...empty, identity: { ...empty.identity, live: true } }, open],
    [{ ...empty, plan: {} }, open], [{ ...empty, execution_authorized: true }, open],
    [{ ...empty, catalog: { ...catalog, map_version: "other" } }, open],
    [{ ...empty, catalog_sha256: "other" }, open], [proposed, open],
    [proposed, { ...preview, session_id: "other" }, empty],
    [proposed, { ...preview, turn: 2 }, empty], [proposed, { ...preview, objective: "另一个输入" }, empty],
    [proposed, { ...preview, base_revision: 2 }, empty], [adopted, preview, empty],
    [adopted, { ...adopt, proposal_id: "other" }, proposed], [adopted, { ...adopt, base_revision: 1 }, proposed],
    [adopted, { ...adopt, decision: "approve" }, proposed], [adopted, { ...adopt, candidate }, proposed],
    [closed, close, null], [{ ...closed, turns: [] }, close, adopted], [empty, close, empty],
  ]) assert.throws(() => validate(...args), /[一-龥]/);
});

test("inspect rejects forged transitions, bad target roles, contradictions and changed history", () => {
  for (const change of [
    reply => reply.confirmed = candidate,
    reply => reply.revision++,
    reply => reply.turns[0].execution_authorized = "false",
    reply => reply.turns[0].candidate.targets = ["qinglan-river-reference"],
    reply => reply.turns[0].candidate.targets = ["unknown"],
    reply => reply.turns[0].candidate.targets = [tower, tower],
    reply => reply.turns[0].candidate.excluded_targets = [tower],
    reply => reply.turns[0].proposed_changes.order_changed = true,
    reply => reply.turns[0].superseded_by++,
    reply => reply.turns[0].context_update = "scripted_accept",
    reply => reply.turns[1].base_revision++,
    reply => reply.turns[1].revision++,
    reply => reply.turns[1].after = candidate,
    reply => reply.turns[1].turn++,
    reply => reply.turns[1].question = null,
    reply => reply.turns[1].proposal_id = row.proposal_id,
    reply => reply.turns[1].candidate = candidate,
  ]) {
    const edited = copy(pendingQuestion);
    change(edited);
    assert.throws(() => validate(edited, inspect, empty));
  }
  for (const changed of [{ objective: "修改历史" }, { proposal_id: "other" }, { reason_code: "other" }]) {
    const edited = { ...adopted, turns: [{ ...accepted, ...changed }] };
    assert.throws(() => validate(edited, inspect, proposed), /改写/);
  }
});

const initial = { ...empty, draft_model_enabled: true };
const noAttempt = { model_adopted: false, model_reason_code: null, model_alias: null,
  raw_model_output: null, model_latency_ms: null };
const model = { intent_source: "local_model", model_adopted: true, model_called: true,
  model_reason_code: "MODEL_PROPOSED", reason_code: "MODEL_PROPOSED",
  model_alias: "test", raw_model_output: "fixture", model_latency_ms: 100 };
const busy = { ...noAttempt, model_reason_code: "MODEL_BUSY", model_alias: "test",
  model_latency_ms: 0, fallback_reason: "model_unavailable" };
const invalid = { ...busy, model_called: true, raw_model_output: "fixture",
  model_reason_code: "MODEL_INVALID_EDIT", fallback_reason: "model_invalid_output" };
function checkSource(metadata, enabled = true) {
  const reply = { ...proposed, draft_model_enabled: enabled, turns: [{ ...row, ...metadata }] };
  return validate(reply, preview, { ...empty, draft_model_enabled: enabled });
}

test("source metadata distinguishes rule gate, model choice and human adoption", () => {
  assert.equal(checkSource(noAttempt, false).status, "proposed");
  assert.equal(checkSource(model).confirmed, blank);
  const q = { ...question, ...model, turn: 1, question: null, reason_code: "MODEL_CLARIFY",
    model_reason_code: "MODEL_CLARIFY" };
  const result = { ...initial, status: "clarify", turns: [q] };
  assert.equal(validate(result, { ...preview, objective: q.objective }, initial), result);
  assert.equal(checkSource(busy).turns[0].model_called, false);
  assert.equal(checkSource(invalid).turns[0].intent_source, "rules");
  assert.equal(checkSource({ ...busy, model_called: true, model_reason_code: "MODEL_TIMEOUT" }).revision, 0);
  assert.throws(() => checkSource(model, false));
  for (const source of [{}, { ...model, model_called: false }, { ...model, model_adopted: false },
    { ...model, model_latency_ms: -1 }, { ...model, fallback_reason: "model_invalid_output" },
    { ...busy, model_called: true }, { ...invalid, model_called: false },
    { ...invalid, fallback_reason: "model_unavailable" }]) assert.throws(() => checkSource(source));
});
