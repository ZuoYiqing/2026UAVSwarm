(function taskDraftContract() {
  "use strict";

  const fingerprint = "74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956";
  const labels = Object.freeze({
    "qinglan-campus-runway": "园区跑道",
    "qinglan-campus-control-tower": "测控塔",
    "qinglan-river-interchange": "滨河立交",
    "qinglan-riverside-stadium": "滨河体育场",
    "qinglan-river-reference": "青岚河",
  });
  const catalog = {
    scene_id: "qinglan_city_v1", map_version: "qinglan-city-1", catalog_id: "qinglan-city-entities-v1",
  };
  const identity = {
    ...catalog, kind: "task-draft-v1", source: "research_draft", clock: "turn_index",
    catalog_sha256: fingerprint, catalog_digest_kind: "sorted_json_sha256",
    frame: null, geometry_version: null, geometry_sha256: null, world_sha256: null,
    live: false, execution_authorized: false,
  };
  const fields = {
    open: ["catalog_sha256"], inspect: ["session_id"], close: ["session_id"],
    preview: ["session_id", "base_revision", "turn", "objective"],
    adopt: ["session_id", "base_revision", "proposal_id", "decision"],
  };
  const envelope = ["schema", "mode", "session_id", "catalog", "catalog_sha256", "identity",
    "execution_authorized", "plan", "status"];
  const turnFields = ["turn", "objective", "proposed_at", "proposal_id", "base_revision", "revision",
    "status", "reason_code", "question", "before", "candidate", "after", "proposed_changes",
    "context_update", "adopted_at", "intent_source", "model_called", "fallback_reason", "execution_authorized"];
  const modelFields = ["model_adopted", "raw_model_output", "model_reason_code", "model_alias", "model_latency_ms"];
  const unavailable = new Set(["MODEL_BUSY", "MODEL_TIMEOUT", "MODEL_UNAVAILABLE",
    "MODEL_THREAD_UNAVAILABLE", "MODEL_INPUT_TOO_LARGE"]);
  const text = value => typeof value === "string" && value.trim().length > 0;
  const token = value => text(value) && /^[A-Za-z0-9_-]+$/.test(value);
  const time = value => text(value) && /^\d{4}-\d\d-\d\dT/.test(value) && Number.isFinite(Date.parse(value));
  const object = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const hasFields = (value, keys) => object(value) && Object.keys(value).length === keys.length
    && keys.every(key => Object.hasOwn(value, key));

  function equal(a, b) {
    if (a === b) return true;
    if (Array.isArray(b)) return Array.isArray(a) && a.length === b.length && b.every((v, i) => equal(a[i], v));
    return object(b) && hasFields(a, Object.keys(b)) && Object.keys(b).every(key => equal(a[key], b[key]));
  }

  function check(ok, message) {
    if (!ok) throw Object.assign(new Error(message), { kind: "draft_contract" });
  }

  function validTask(task) {
    if (!hasFields(task, ["targets", "reference_only", "excluded_targets", "only_listed_targets"])
      || typeof task.only_listed_targets !== "boolean") return false;
    const { targets, reference_only, excluded_targets } = task;
    return [targets, reference_only, excluded_targets].every(ids => Array.isArray(ids)
      && new Set(ids).size === ids.length && ids.every(id => text(id) && Object.hasOwn(labels, id)))
      && targets.length > 0 && targets.every(id => id !== "qinglan-river-reference"
        && !reference_only.includes(id) && !excluded_targets.includes(id));
  }

  // Check the supplied proposal delta only. The confirmed state always comes from Runtime.
  function changes(before, candidate) {
    const difference = (a, b) => a.filter(id => !b.includes(id));
    const old = before.targets;
    const next = candidate.targets;
    return {
      added: difference(next, old), removed: difference(old, next),
      order_changed: !equal(old.filter(id => next.includes(id)), next.filter(id => old.includes(id))),
      new_reference_only: difference(candidate.reference_only, before.reference_only),
      new_excluded: difference(candidate.excluded_targets, before.excluded_targets),
      exclusion_lifted: difference(before.excluded_targets, candidate.excluded_targets),
      only_changed: before.only_listed_targets !== candidate.only_listed_targets,
    };
  }

  function validSource(row, enabled) {
    const rules = row.intent_source === "rules";
    if (enabled === undefined) return rules && row.model_called === false && row.fallback_reason === null;
    if (rules && row.fallback_reason === null) {
      return row.model_called === false && row.model_adopted === false && row.raw_model_output === null
        && row.model_reason_code === null && row.model_alias === null && row.model_latency_ms === null;
    }
    const code = row.model_reason_code;
    if (!enabled || !text(code) || !text(row.model_alias) || !Number.isFinite(row.model_latency_ms)
      || row.model_latency_ms < 0 || typeof row.model_called !== "boolean"
      || (row.raw_model_output !== null && typeof row.raw_model_output !== "string")) return false;
    if (!rules) {
      return row.intent_source === "local_model" && !unavailable.has(code) && row.model_adopted === true && row.model_called
        && text(row.raw_model_output) && row.fallback_reason === null && code === row.reason_code;
    }
    if (row.model_adopted !== false) return false;
    if (unavailable.has(code)) {
      const uncalled = ["MODEL_BUSY", "MODEL_THREAD_UNAVAILABLE", "MODEL_INPUT_TOO_LARGE"].includes(code);
      return row.fallback_reason === "model_unavailable" && row.raw_model_output === null
        && (code === "MODEL_TIMEOUT" || row.model_called === !uncalled);
    }
    return row.model_called && row.fallback_reason === "model_invalid_output";
  }

  function validateHistory(reply) {
    const { turns, draft_model_enabled: enabled } = reply;
    check(Number.isSafeInteger(reply.idle_timeout_s) && reply.idle_timeout_s > 0
      && Array.isArray(turns) && turns.length <= 64, "草稿会话期限或轮次列表无效。");
    let confirmed = { targets: [], reference_only: [], excluded_targets: [], only_listed_targets: false };
    let revision = 0;
    const proposals = new Set();
    const keys = enabled === undefined ? turnFields : [...turnFields, ...modelFields];
    for (const [i, row] of turns.entries()) {
      const prefix = "第 " + (i + 1) + " 轮";
      const superseded = row?.status === "superseded";
      check(hasFields(row, superseded ? [...keys, "superseded_by"] : keys) && row.execution_authorized === false,
        prefix + "的字段或未授权声明不符合草稿契约。");
      check(row.turn === i + 1 && row.base_revision === revision && equal(row.before, confirmed),
        prefix + "与上版草稿不连续。");
      check(text(row.objective) && Array.from(row.objective).length <= 512 && !/[\uD800-\uDFFF]/u.test(row.objective)
        && text(row.reason_code) && time(row.proposed_at) && validSource(row, enabled),
        prefix + "的原话、时间或识别来源不一致。");
      const adopted = row.status === "adopted";
      if (row.status === "clarify") {
        check(row.proposal_id === null && row.candidate === null && row.proposed_changes === null
          && (text(row.question) || (row.intent_source === "local_model" && row.question === null)),
          prefix + "的澄清不能包含提案，规则追问须保留原文。");
      } else {
        check(adopted || (superseded && row.superseded_by === i + 2 && i + 1 < turns.length)
          || (row.status === "proposed" && i + 1 === turns.length), prefix + "的提案状态或替代关系错误。");
        check(token(row.proposal_id) && !proposals.has(row.proposal_id) && row.question === null
          && validTask(row.candidate) && equal(row.proposed_changes, changes(confirmed, row.candidate)),
          prefix + "的提案标识、地标角色或建议改动不一致。");
        proposals.add(row.proposal_id);
      }
      if (adopted) {
        confirmed = row.candidate;
        revision++;
      }
      check(row.revision === revision && equal(row.after, confirmed)
        && (adopted ? row.context_update === "explicit_draft_adoption" && time(row.adopted_at)
          : row.context_update === "unchanged" && row.adopted_at === null), prefix + "的采纳状态与结果不一致。");
    }
    check(reply.status === (turns.length ? turns.at(-1).status : "empty")
      && reply.revision === revision && equal(reply.confirmed, confirmed), "当前草稿与逐轮采纳记录不一致。");
  }

  function validateTransition(reply, request, previous) {
    const { op } = request;
    const old = previous.turns;
    const turns = reply.turns;
    const last = turns.at(-1);
    check(turns.length >= old.length, "草稿历史发生回退。");
    old.forEach((before, i) => {
      const after = turns[i];
      let expected = before;
      // Only a pending proposal may change, and only the disposition fields may change.
      if (before.status === "proposed" && after.status === "adopted" && (op === "adopt" || op === "inspect")) {
        expected = { ...before, status: "adopted", context_update: "explicit_draft_adoption",
          adopted_at: after.adopted_at, revision: before.base_revision + 1, after: before.candidate };
      } else if (before.status === "proposed" && after.status === "superseded") {
        expected = { ...before, status: "superseded", superseded_by: i + 2 };
      }
      check(equal(after, expected), "第 " + (i + 1) + " 轮历史记录被改写。");
    });
    if (op === "preview") {
      check(last && turns.length <= old.length + 1 && last.turn === request.turn
        && request.base_revision === previous.revision && reply.revision === previous.revision
        && last.objective === request.objective && ["proposed", "clarify"].includes(last.status),
        "返回的轮次、原话或版本与预览请求不符。");
    } else if (op === "adopt") {
      check(request.decision === "adopt_draft" && turns.length === old.length && last?.status === "adopted"
        && request.base_revision === last.base_revision && request.proposal_id === last.proposal_id,
        "采纳回执与所选提案或版本不符。");
    }
  }

  function validate(reply, request, previous = null) {
    const op = request?.op;
    check(text(op) && Object.hasOwn(fields, op) && hasFields(request, ["op", ...fields[op]]), "草稿请求字段不符合契约。");
    check(reply?.schema === "task-draft-v1" && reply.mode === "research_draft" && reply.execution_authorized === false
      && reply.plan === null && equal(reply.catalog, catalog) && reply.catalog_sha256 === fingerprint
      && equal(reply.identity, identity), "草稿回包的青岚市目录、来源或未授权声明无效。");
    const keys = [...envelope];
    if (Object.hasOwn(reply, "draft_model_enabled")) {
      check(typeof reply.draft_model_enabled === "boolean", "草稿模型开关无效。");
      keys.push("draft_model_enabled");
    }
    if (op !== "close") keys.push("idle_timeout_s", "revision", "confirmed", "turns");
    check(hasFields(reply, keys) && token(reply.session_id), "草稿会话标识或回包字段无效。");
    if (op === "open") {
      check(request.catalog_sha256 === fingerprint && reply.session_id !== previous?.session_id
        && reply.status === "empty", "未取得符合目录的新草稿会话。");
    } else {
      check(previous?.session_id === reply.session_id && request.session_id === reply.session_id
        && Array.isArray(previous.turns) && previous.turns.every(object)
        && previous.draft_model_enabled === reply.draft_model_enabled, "草稿会话或模型配置不匹配。");
    }
    if (op === "close") {
      check(reply.status === "closed", "Runtime 未确认关闭草稿。");
      return reply;
    }
    validateHistory(reply);
    if (op !== "open") validateTransition(reply, request, previous);
    return reply;
  }

  const api = Object.freeze({ fingerprint, labels, validate });
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.SwarmDraftContract = api;
})();
