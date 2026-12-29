(function distributedLabContract() {
  "use strict";

  const STEP = 100, END = 12000, DEADLINE = 6000;
  const ids = ["blue", "green", "red"];
  const owners = { blue: "A", green: "B", red: "C" };
  const statuses = ["known", "unknown", "reconciling", "reported_terminal", "conflict"];
  const nat = x => Number.isSafeInteger(x) && x >= 0;
  const tick = x => nat(x) && x <= END && x % STEP === 0;
  const digest = x => typeof x === "string" && /^[a-f0-9]{64}$/.test(x);
  const text = x => typeof x === "string" && x.trim() !== "";
  const equalList = (a, b) => Array.isArray(a) && a.length === b.length && b.every((v, i) => a[i] === v);
  const matches = (value, fields) => Object.entries(fields).every(([k, v]) => value?.[k] === v);
  function check(ok, message) {
    if (!ok) throw new Error(message);
  }

  function decode(source) {
    check(typeof source === "string", "请选择分布式实验 JSON 文件。");
    let report;
    try { report = JSON.parse(source); }
    catch { throw new Error("实验文件无法解析为 JSON。"); }
    check(matches(report, { schema: "distributed-lab-v1", mode: "isolated_fake", live: false,
      execution_authorized: false }), "仅接受未授权执行、非 LIVE 的 distributed-lab-v1 隔离实验。");

    // Native JSON.parse collapses repeated keys. Count the key tokens (including escaped keys)
    // against the decoded object so a second live/authorization flag can't hide the first.
    let count = 0;
    function visit(value, depth) {
      check(depth <= 64, "实验记录嵌套过深。");
      if (typeof value === "number") check(Number.isFinite(value), "实验记录含有无效数值。");
      if (typeof value === "string") check(!/[\uD800-\uDFFF]/u.test(value), "实验记录含有无效文字。");
      if (!value || typeof value !== "object") return;
      if (Array.isArray(value)) return value.forEach(v => visit(v, depth + 1));
      for (const [key, child] of Object.entries(value)) {
        count++;
        if (key === "live" || key === "execution_authorized") check(child === false, "实验记录含有 LIVE 或执行授权声明。");
        if (key === "run_id") check(child === report.manifest?.run_id, "实验记录混有其他运行的标识。");
        visit(child, depth + 1);
      }
    }
    visit(report, 0);
    for (const [token] of source.matchAll(/"(?:[^"\\]|\\.)*"\s*:?/g)) if (token.endsWith(":")) count--;
    check(count === 0, "实验 JSON 存在重复字段。");
    return report;
  }

  function validateManifest(m) {
    check(matches(m, { experiment_id: "color-card-v1", task_id: "sort-cards", revision: 1,
      clock: "relative_ms", source: "fictional_logical_work", model_called: false, deadline_ms: DEADLINE, end_ms: END })
      && ["clean", "limited", "lossy", "partition", "blackout"].includes(m.profile)
      && ["pause_on_loss", "bounded_local"].includes(m.policy) && ["continue", "budget", "handoff"].includes(m.case_id)
      && nat(m.seed) && m.seed <= 2147483647 && digest(m.algorithm_sha256)
      && (m.cut === undefined || (["partition", "blackout"].includes(m.profile) && ["A", "B", "C", "all"].includes(m.cut)))
      && (m.load === undefined || ["quiet", "full", "sampled"].includes(m.load))
      && m.run_id === ["cards", m.profile, m.policy, m.case_id, m.seed].join("-")
        + (m.cut && m.cut !== "A" ? "-" + m.cut : "") + (m.load && m.load !== "quiet" ? "-" + m.load : ""),
      "实验身份、策略或相对时钟与清单不符。");
  }

  function evidence(id, unit) {
    check(digest(unit?.key) && (unit.unit_id === undefined || unit.unit_id === id)
      && Array.isArray(unit.cards) && unit.cards.length > 0 && unit.cards.every(Number.isSafeInteger)
      && ["events", "received", "proposals", "grants", "decisions", "conflicts"].every(k => Array.isArray(unit[k]))
      && unit.conflicts.every(c => tick(c?.at_ms) && text(c.reason))
      && unit.events.length && unit.grants.length <= 1 && unit.proposals.length <= 1,
      id + " 缺少任务身份、事件或交接记录。");
    const { events, received, grants, proposals, cards } = unit;
    const streams = [[], []], actions = new Map();
    let last;
    for (const row of events) {
      const epoch = row?.owner_epoch;
      check(epoch === 1 || epoch === 2, id + " 本地事件代次无效。");
      const initial = epoch === 1;
      const grant = grants[0];
      const stream = streams[epoch - 1];
      check(tick(row.at_ms) && (initial ? row.node === owners[id] :
        tick(grant?.at_ms) && row.node === grant.to_node && row.at_ms > grant.at_ms)
        && row.at_ms >= (last?.at_ms ?? 0) && row.seq === stream.length + 1
        && ["accepted", "progress", "released", "result"].includes(row.kind)
        && (stream.length ? row.kind !== "accepted" && last === stream.at(-1)
          && !["released", "result"].includes(last.kind) : row.kind === "accepted")
        && row.completed === (last?.completed ?? 0) + Number(row.kind === "progress")
        && row.completed <= cards.length && (row.kind !== "result" || row.completed === cards.length)
        && Array.isArray(row.values) && row.values.length === row.completed && row.values.every(Number.isSafeInteger)
        && (!last || last.values.every((v, i) => row.values[i] === v)),
        id + " 本地事件的节点、代次、序号或进度不连续。");
      stream.push(row);
      if (row.kind === "progress" || row.kind === "released") {
        check(!actions.has(row.at_ms), id + " 同一时刻有多个本地决定。");
        actions.set(row.at_ms, row.kind === "progress" ? "work" : "release");
      }
      last = row;
    }
    // Index each source event by owner generation and sequence. Late copies from
    // the retired owner still belong to the old stream and do not advance the new one.
    const first = new Map();
    for (const copy of received) {
      check(nat(copy?.owner_epoch) && nat(copy.seq), id + " 地面回执缺少代次或序号。");
      const row = streams[copy.owner_epoch - 1]?.[copy.seq - 1];
      check(row && ["node", "owner_epoch", "seq", "at_ms", "kind", "completed"].every(k => row[k] === copy[k])
        && equalList(copy.values, row.values) && tick(copy.seen_ms) && copy.seen_ms > row.at_ms,
        id + " 地面回执与本地事件不一致或没有晚于产生时间。");
      first.set(row, Math.min(first.get(row) ?? Infinity, copy.seen_ms));
    }
    check(unit.duplicates === received.length - first.size, id + " 重复回执计数不一致。");
    const release = streams[0].at(-1);
    for (const link of [...proposals, ...grants]) {
      check(id === "blue" && release?.kind === "released" && link?.from_node === release.node && link.to_node === "B"
        && link.release_seq === release.seq && tick(link.at_ms) && streams[0].every(row => first.get(row) <= link.at_ms),
        id + " 交接记录与原节点的释放证据不符。");
    }
    const grant = grants[0];
    check(!grants.length || (grant.owner_epoch === 2 && proposals[0]?.at_ms <= grant.at_ms
      && grant.completed === release.completed && equalList(grant.values, release.values)), id + " 交接检查点不一致。");
    return { first, streams, grant, actions };
  }

  function validateUnit(report, id, i) {
    const unit = report.units[id];
    const { first, streams, grant, actions } = evidence(id, unit);
    const { score, cards, events } = unit;
    const result = events.at(-1);
    const finish = result.kind === "result" ? result.at_ms : null;
    check(score?.unit_id === id && Array.isArray(score.faults) && score.faults.every(text)
      && score.local_completed_ms === finish, id + " 独立核验记录与本地结果不一致。");
    const complete = finish !== null && score.faults.every(f => f === "ground_conflict") && first.size === events.length
      ? events.reduce((t, row) => Math.max(t, first.get(row)), 0) : null;
    check(score.receipts_complete_ms === complete, id + " 回执收齐时间与去重后的证据不符。");

    let verifiedAt = null, unknownMs = 0, cursor = 0, offline = 0, decisionIndex = 0;
    let decision = "wait";
    for (const { at_ms: t, units } of report.frames) {
      const row = units[i];
      const where = id + " 在 " + t + " ms ";
      check(row?.unit_id === id && row.total === cards.length, where + "的单元顺序或任务总量错误。");
      const { local, ground } = row;
      while (events[cursor + 1]?.at_ms <= t) {
        cursor++;
        if (events[cursor].kind === "accepted") decision = "wait";
      }
      const event = events[cursor];
      check(event.at_ms <= t && matches(local, { node: event.node, owner_epoch: event.owner_epoch, completed: event.completed })
        && typeof local.connected === "boolean", where + "的本地记录不符。");
      const d = unit.decisions[decisionIndex];
      if (actions.has(t)) check(d?.at_ms === t, where + "的本地事件缺少对应决定。");
      if (d?.at_ms === t) {
        decisionIndex++;
        decision = d.decision;
        check(digest(d.input_sha256) && decision === (actions.get(t) ?? "wait")
          && (event.at_ms === t || !["result", "released"].includes(event.kind))
          && matches(d.view, { unit_id: id, total: cards.length, policy: report.manifest.policy,
            node: local.node, owner_epoch: local.owner_epoch, connected: local.connected,
            completed: local.completed - Number(decision === "work") })
          && nat(d.view.offline_budget) && typeof d.view.local_ready === "boolean",
          where + "的决策与本地视图不一致。");
        if (!d.view.connected && decision === "work") offline++;
      }
      if (event.kind === "released" && t > event.at_ms) {
        check(local.decision === decision || local.decision === "released", where + "的释放状态回退。");
        decision = local.decision;
      } else {
        check(local.decision === (event.kind === "result" ? "done" : decision), where + "的本地决定与记录不符。");
      }

      // A grant can already be visible on the ground while the new worker has not received it yet.
      const moved = grant?.at_ms <= t;
      const stream = streams[Number(moved)];
      let mark = 0;
      while (first.get(stream[mark]) <= t) mark++;
      const visible = stream[mark - 1];
      check(matches(ground, { node: moved ? grant.to_node : owners[id], owner_epoch: moved ? grant.owner_epoch : 1,
        watermark: mark, completed: visible?.completed ?? (moved ? grant.completed : 0) })
        && statuses.includes(ground.status)
        && (ground.status === "conflict") === unit.conflicts.some(c => c.at_ms <= t)
        && (ground.status !== "reported_terminal" || visible?.kind === "result")
        && (ground.status !== "known" || ["accepted", "progress"].includes(visible?.kind)),
        where + "的地面视图与当时可见的连续回执不符。");
      if (ground.status === "unknown" && t < END) unknownMs += STEP;
      // The independent terminal seal can arrive despite a stale ground view.
      // Only check the supplied verification timeline; never derive it from link freshness.
      if (ground.status === "conflict") verifiedAt = null;
      if (row.verified === true) {
        check(ground.status !== "conflict" && complete !== null && complete <= t,
          where + "的核验标记缺少当时的完整回执。");
        verifiedAt ??= t;
      } else {
        check(row.verified === false && verifiedAt === null, where + "的核验标记缺失或无依据地回退。");
      }
    }
    check(decisionIndex === unit.decisions.length, id + " 本地决定乱序或缺少有效时间。");
    check(matches(score, { verified_ms: verifiedAt, verified: verifiedAt !== null, unknown_ms: unknownMs,
      by_deadline: verifiedAt !== null && finish <= DEADLINE, offline_work: offline }), id + " 核验时间或独立统计不一致。");
  }

  function parse(source) {
    const report = decode(source);
    validateManifest(report.manifest);
    check(Array.isArray(report.frames) && report.frames.length === END / STEP + 1
      && report.frames.every((f, index) => f?.at_ms === index * STEP && Array.isArray(f.units) && f.units.length === ids.length),
      "实验帧必须从 0 到 12000 ms 每 100 ms 连续记录三个单元。");
    check(report.units && Object.keys(report.units).length === ids.length
      && new Set(ids.map(id => report.units[id]?.key)).size === ids.length, "三个实验单元的身份缺失或重复。");
    ids.forEach((id, i) => validateUnit(report, id, i));
    const sum = value => ids.reduce((n, id) => n + value(report.units[id]), 0);
    check(matches(report.summary, {
      verified: sum(u => u.score.verified), by_deadline: sum(u => u.score.by_deadline),
      local_finished: sum(u => u.score.local_completed_ms !== null), offline_work: sum(u => u.score.offline_work),
      owner_changes: sum(u => u.grants.length), duplicates: sum(u => u.duplicates),
      conflicts: sum(u => u.conflicts.length), score_faults: sum(u => u.score.faults.length),
    }), "实验汇总与逐单元记录不一致。");
    return report;
  }

  const api = Object.freeze({ parse });
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.SwarmDistributedLabContract = api;
})();
