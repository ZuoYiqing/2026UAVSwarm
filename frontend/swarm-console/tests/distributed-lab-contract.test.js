"use strict";

const test = require("node:test");
const assert = require("node:assert/strict");
const { parse } = require("../distributed-lab-contract.js");

// Compact contract fixture only. The result arrives before its missing predecessor,
// followed by a duplicate. The ground's terminal report trails both unique receipts.
function fixture(profile = "partition", cut) {
  const manifest = {
    experiment_id: "color-card-v1", task_id: "sort-cards", revision: 1, case_id: "continue",
    model_called: false, algorithm_sha256: "a".repeat(64), clock: "relative_ms", deadline_ms: 6000, end_ms: 12000,
    profile, policy: "bounded_local", seed: 17, source: "fictional_logical_work",
    run_id: "cards-" + profile + "-bounded_local-continue-17" + (cut && cut !== "A" ? "-" + cut : ""),
  };
  if (cut !== undefined) manifest.cut = cut;
  const units = {};
  const frames = Array.from({ length: 121 }, (_, n) => ({ at_ms: n * 100, units: [] }));
  for (const [i, unit_id] of ["blue", "green", "red"].entries()) {
    const base = { node: "ABC"[i], owner_epoch: 1 };
    const events = [
      { ...base, at_ms: 0, kind: "accepted", seq: 1, completed: 0, values: [] },
      { ...base, at_ms: 400, kind: "progress", seq: 2, completed: 1, values: [1] },
      { ...base, at_ms: 400, kind: "result", seq: 3, completed: 1, values: [1] },
    ];
    const received = [[0, 100], [2, 500], [1, 600], [2, 700]].map(([j, seen_ms]) => ({ ...events[j], seen_ms }));
    units[unit_id] = {
      key: String(i).repeat(64), cards: [1], events, received, grants: [], proposals: [], conflicts: [], duplicates: 1,
      decisions: [{ at_ms: 400, input_sha256: "a".repeat(64), decision: "work", view: {
        ...base, unit_id, total: 1, completed: 0, policy: manifest.policy, connected: true, local_ready: true, offline_budget: 1,
      } }],
      score: { unit_id, local_completed_ms: 400, receipts_complete_ms: 600, verified_ms: 700, verified: true,
        by_deadline: true, offline_work: 0, unknown_ms: 100, faults: [] },
    };
    for (const frame of frames) {
      const t = frame.at_ms;
      frame.units.push({
        unit_id, total: 1, verified: t >= 700,
        local: { ...base, connected: true, completed: Number(t >= 400), decision: t < 400 ? "wait" : "done" },
        ground: { ...base, completed: Number(t >= 600), watermark: t === 0 ? 0 : t < 600 ? 1 : 3,
          status: t === 0 ? "unknown" : t < 500 ? "known" : t < 700 ? "reconciling" : "reported_terminal" },
      });
    }
  }
  const summary = { verified: 3, by_deadline: 3, owner_changes: 0, duplicates: 3, conflicts: 0,
    score_faults: 0, offline_work: 0, local_finished: 3 };
  return { schema: "distributed-lab-v1", mode: "isolated_fake", live: false, execution_authorized: false,
    manifest, units, frames, summary };
}

function reject(change, message) {
  const doc = fixture();
  change(doc);
  assert.throws(() => parse(JSON.stringify(doc)), message);
}

test("lab imports all link identities and preserves unknown metadata, out-of-order receipts and duplicates", () => {
  for (const profile of ["clean", "limited", "lossy", "partition", "blackout"]) {
    for (const cut of ["partition", "blackout"].includes(profile) ? [undefined, "A", "B", "C", "all"] : [undefined]) {
      const doc = fixture(profile, cut);
      doc.extension = { note: 'a "quoted": value' };
      assert.deepEqual(parse(JSON.stringify(doc)), doc);
    }
  }
  assert.throws(() => parse(JSON.stringify(fixture("clean", "all"))), /身份/);
  assert.throws(() => parse(JSON.stringify(fixture("partition", "D"))), /身份/);
});

test("lab rejects malformed JSON, repeated flags, LIVE and mixed identities", () => {
  assert.throws(() => parse("INVALID"), /JSON/);
  const source = JSON.stringify(fixture()).replace('"live":false', '"live":true,"l\\u0069ve":false');
  assert.throws(() => parse(source), /重复字段/);
  reject(d => delete d.execution_authorized, /未授权/);
  reject(d => d.live = true, /LIVE/);
  reject(d => d.frames[1].units[2].local.execution_authorized = true, /授权/);
  reject(d => d.units.blue.events[0].live = 0, /LIVE/);
  reject(d => d.manifest.run_id = "cards-blackout-bounded_local-continue-17", /身份/);
  reject(d => d.frames[1].run_id = "other", /其他运行/);
  reject(d => d.units.blue.key = d.units.green.key, /身份/);
});

test("lab requires full frame order, owner identity and consistent event history", () => {
  reject(d => d.frames.pop(), /连续/);
  reject(d => d.frames[4].at_ms = 300, /连续/);
  reject(d => d.frames[2].units.reverse(), /顺序/);
  reject(d => d.frames[4].units[0].local.node = "B", /本地/);
  reject(d => d.frames[4].units[0].local.decision = "wait", /本地/);
  reject(d => d.frames[4].units[1].ground.owner_epoch = 2, /地面/);
  reject(d => d.units.blue.events[1].seq = 3, /序号/);
  reject(d => d.units.blue.decisions.length = 0, /决定/);
  reject(d => d.units.blue.received[1].values = [2], /回执/);
  reject(d => d.units.blue.received[1].seen_ms = 400, /回执/);
  reject(d => d.units.blue.grants.push({ at_ms: 300, from_node: "A", to_node: "B" }), /交接/);
});

test("lab never credits a gap, future terminal report, duplicate or inconsistent score", () => {
  reject(d => d.frames[5].units[0].ground.watermark = 3, /地面/);
  reject(d => d.frames[5].units[0].ground.status = "reported_terminal", /地面/);
  reject(d => d.frames[6].units[0].verified = true, /核验/);
  reject(d => d.frames[7].units[0].verified = false, /核验/);
  reject(d => d.units.green.duplicates++, /重复/);
  reject(d => d.units.blue.score.verified_ms = 400, /核验/);
  reject(d => d.units.blue.score.by_deadline = false, /核验/);
  reject(d => d.summary.verified++, /汇总/);
  reject(d => d.summary.owner_changes++, /汇总/);
});

test("lab preserves local completion during blackout without inferring ground verification", () => {
  const d = fixture("blackout", "all");
  for (const unit of Object.values(d.units)) {
    unit.received.length = 1;
    unit.duplicates = 0;
    Object.assign(unit.score, { verified: false, verified_ms: null, receipts_complete_ms: null,
      by_deadline: false, unknown_ms: 11600 });
  }
  for (const frame of d.frames.slice(5)) for (const row of frame.units) {
    row.verified = false;
    Object.assign(row.ground, { watermark: 1, completed: 0, status: "unknown" });
  }
  Object.assign(d.summary, { verified: 0, by_deadline: 0, duplicates: 0 });
  assert.deepEqual(parse(JSON.stringify(d)), d);
  d.frames.at(-1).units[0].verified = true;
  assert.throws(() => parse(JSON.stringify(d)), /核验/);
});

test("lab accepts independent verification while ground contact is stale under auxiliary load", () => {
  for (const load of ["quiet", "full", "sampled"]) {
    const d = fixture("limited");
    d.manifest.load = load;
    if (load !== "quiet") d.manifest.run_id += "-" + load;
    d.frames[7].units[1].ground.status = "unknown";
    d.units.green.score.unknown_ms += 100;
    assert.deepEqual(parse(JSON.stringify(d)), d);
    d.manifest.load = "unrecognized";
    assert.throws(() => parse(JSON.stringify(d)), /身份/);
  }
});

test("lab retains earlier verified frames when a later ground conflict revokes the final result", () => {
  const d = fixture();
  d.units.green.conflicts.push({ at_ms: 1000, reason: "conflicting_seal" });
  Object.assign(d.units.green.score, { verified_ms: null, verified: false, by_deadline: false, faults: ["ground_conflict"] });
  for (const frame of d.frames.slice(10)) {
    frame.units[1].ground.status = "conflict";
    frame.units[1].verified = false;
  }
  Object.assign(d.summary, { score_faults: 1, conflicts: 1, verified: 2, by_deadline: 2 });
  assert.deepEqual(parse(JSON.stringify(d)), d);
  d.frames[10].units[1].verified = true;
  assert.throws(() => parse(JSON.stringify(d)), /核验/);
});

test("lab permits a delayed handoff and a retired owner's late receipt but rejects a release rollback", () => {
  const d = fixture();
  const blue = d.units.blue;
  const initial = blue.events[0];
  const release = { ...initial, at_ms: 400, seq: 2, kind: "released" };
  const accept = { ...initial, at_ms: 1000, node: "B", owner_epoch: 2 };
  blue.events = [initial, release, accept];
  blue.received = [{ ...initial, seen_ms: 100 }, { ...release, seen_ms: 500 },
    { ...accept, seen_ms: 1100 }, { ...release, seen_ms: 1200 }];
  blue.decisions[0].decision = "release";
  blue.decisions[0].view.local_ready = false;
  const transfer = { from_node: "A", to_node: "B", release_seq: 2 };
  blue.proposals = [{ ...transfer, at_ms: 500, reason: "sealed_release" }];
  blue.grants = [{ ...transfer, at_ms: 900, owner_epoch: 2, completed: 0, values: [] }];
  Object.assign(blue.score, { local_completed_ms: null, verified: false, verified_ms: null, unknown_ms: 300,
    receipts_complete_ms: null, by_deadline: false });
  Object.assign(d.summary, { owner_changes: 1, local_finished: 2, verified: 2, by_deadline: 2 });
  for (const { at_ms: t, units } of d.frames.slice(4)) {
    const row = units[0];
    row.verified = false;
    row.local.completed = 0;
    row.local.decision = t < 800 ? "release" : t < 1000 ? "released" : "wait";
    if (t >= 1000) Object.assign(row.local, { node: "B", owner_epoch: 2 });
    if (t >= 500) Object.assign(row.ground, { completed: 0, watermark: 2, status: "reconciling" });
    if (t >= 900) Object.assign(row.ground, { node: "B", owner_epoch: 2, watermark: t < 1100 ? 0 : 1,
      status: t < 1100 ? "unknown" : "known" });
  }
  const ok = JSON.stringify(d);
  assert.deepEqual(parse(ok), d);
  d.frames[9].units[0].local.decision = "release";
  assert.throws(() => parse(JSON.stringify(d)), /回退/);
  d.frames[9].units[0].local.decision = "released";
  blue.decisions.length = 0;
  assert.throws(() => parse(JSON.stringify(d)), /缺少对应决定/);
});
