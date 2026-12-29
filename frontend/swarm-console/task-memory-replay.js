(function taskMemoryReplay() {
  "use strict";

  // Algorithm Scene.fingerprint uses sorted JSON keys and UTF-8, not the dist file bytes.
  const fingerprint = "74133c7eaafedca6bc50c872da7ba7a9234e07b0f270d3b92213064e9fa79956";
  const labels = {
    "qinglan-campus-runway": "园区跑道",
    "qinglan-campus-control-tower": "测控塔",
    "qinglan-river-interchange": "滨河立交",
    "qinglan-riverside-stadium": "滨河体育场",
    "qinglan-river-reference": "青岚河",
  };
  const text = value => typeof value === "string" && value.trim().length > 0;
  const rawMode = "raw_model_rollout";
  // The report uses one-based positions in this fingerprinted catalog, never file-supplied label order.
  const ids = Object.keys(labels);
  // The producer scores each turn against its annotations. Advancing the script is independent.
  const scores = new Map([
    ["exact", { status: "proposed", short: "一致", label: "预测与标注一致", color: "green" }],
    ["wrong_state", { status: "proposed", short: "状态错误", label: "预测状态有误", color: "red" }],
    ["false_binding", { status: "proposed", short: "误绑定", label: "应澄清却绑定了目标", color: "red" }],
    ["clarified", { status: "clarify", short: "正确澄清", label: "正确请求澄清", color: "green" }],
    ["abstained", { status: "clarify", short: "过度澄清", label: "本可作答却请求澄清", color: "amber" }],
    ["invalid", { status: "invalid", short: "无效", label: "模型输出无效", color: "red" }],
  ]);
  const record = value => value !== null && typeof value === "object" && !Array.isArray(value);
  const exact = (obj, expected) => record(obj) && Object.keys(obj).length === Object.keys(expected).length
    && Object.entries(expected).every(([key, value]) => Array.isArray(value)
      ? Array.isArray(obj[key]) && obj[key].length === value.length && value.every((id, i) => obj[key][i] === id)
      : obj[key] === value);

  function validCandidate(task) {
    if (!record(task) || Object.keys(task).length !== 4 || typeof task.only_listed_targets !== "boolean") return false;
    const { targets, reference_only, excluded_targets } = task;
    return [targets, reference_only, excluded_targets].every(ids => Array.isArray(ids)
      && ids.length === new Set(ids).size && ids.every(id => text(id) && Object.hasOwn(labels, id)))
      && targets.length > 0 && targets.every(id => id !== "qinglan-river-reference"
        && !reference_only.includes(id) && !excluded_targets.includes(id));
  }

  function unpack(value) {
    if (value === null) return null;
    function entities(indices) {
      if (!Array.isArray(indices) || indices.some(i => !Number.isInteger(i) || i < 1 || i > ids.length)) {
        throw new Error("报告中的地标编号无效。");
      }
      return indices.map(i => ids[i - 1]);
    }
    if (!record(value) || Object.keys(value).length !== 4 || typeof value.only !== "boolean") {
      throw new Error("报告中的清单格式无效。");
    }
    return { targets: entities(value.t), reference_only: entities(value.r),
      excluded_targets: entities(value.x), only_listed_targets: value.only };
  }

  const same = (a, b) => a === null || b === null ? a === b : exact(a, b);

  // Rule and model histories often diverge. A matching turn number alone is insufficient.
  function comparableRule(rules, row, expected) {
    const matches = rules.filter(r => r.turn === row.turn);
    if (matches.length !== 1) return null;
    const rule = matches[0];
    if (rule.objective !== row.objective || !same(unpack(rule.before), row.before)
      || !same(unpack(rule.expected), expected) || rule.raw !== null) return null;
    const candidate = unpack(rule.candidate);
    if ((candidate && !validCandidate(candidate)) || !same(unpack(rule.after), candidate ?? row.before)) return null;
    return { candidate };
  }

  async function verifyReport(bytes, replay) {
    if (replay.evaluation_mode !== rawMode) throw new Error("当前文件没有模型报告。");
    if (!globalThis.crypto?.subtle) throw new Error("此页面无法核对 SHA-256，请使用本地文件或 localhost。");
    const hash = new Uint8Array(await globalThis.crypto.subtle.digest("SHA-256", bytes));
    const digest = Array.from(hash, n => n.toString(16).padStart(2, "0")).join("");
    if (digest !== replay.source_report_sha256.toLowerCase()) throw new Error("所选报告的 SHA-256 与回放文件不匹配。");
    let report;
    try { report = JSON.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes)); }
    catch { throw new Error("来源报告不是有效的 UTF-8 JSON 文件。"); }
    if (report?.execution_authorized !== false || report.catalog_sha256 !== fingerprint
      || report.model?.alias !== replay.model_alias || !Array.isArray(report.runs)
      || (replay.prompt_version ?? "original_v1") !== (report.model.prompt_version ?? "original_v1")) {
      throw new Error("报告的授权状态、目录、模型或提示词版本不匹配。");
    }
    const rows = method => {
      const runs = report.runs.filter(run => run?.confirmed_context === true && run.method === method);
      return runs.length === 1 && Array.isArray(runs[0].turns)
        ? runs[0].turns.filter(row => row?.dialogue === replay.dialogue_id) : [];
    };
    const model = rows(rawMode);
    if (model.length !== replay.turns.length) throw new Error("未找到唯一、完整的同一段多轮模型记录。");
    const rules = rows("rules");
    return replay.turns.map((row, index) => {
      const original = model[index];
      const expected = unpack(original.expected);
      if ((expected && !validCandidate(expected)) || original.turn !== row.turn || original.objective !== row.objective
        || original.raw !== row.raw_model_output || original.outcome !== row.outcome
        || original.reason_code !== row.reason_code || original.latency_ms !== row.latency_ms
        || !same(unpack(original.before), row.before) || !same(unpack(original.candidate), row.candidate)
        || !same(unpack(original.after), row.after)) {
        throw new Error("第 " + row.turn + " 轮与来源报告不一致。");
      }
      return { expected, rule: comparableRule(rules, row, expected) };
    });
  }

  // Check the supplied delta against the two recorded snapshots. Never infer edits from the objective.
  function matchesChanges({ changes, before, after }) {
    const difference = (a, b) => a.filter(id => !b.includes(id));
    const retained = (a, b) => a.filter(id => b.includes(id)).join(",");
    return exact(changes, {
      added: difference(after.targets, before.targets),
      removed: difference(before.targets, after.targets),
      order_changed: retained(before.targets, after.targets) !== retained(after.targets, before.targets),
      new_reference_only: difference(after.reference_only, before.reference_only),
      new_excluded: difference(after.excluded_targets, before.excluded_targets),
      exclusion_lifted: difference(before.excluded_targets, after.excluded_targets),
      only_changed: before.only_listed_targets !== after.only_listed_targets,
    });
  }

  function parse(source, catalog) {
    let data;
    try { data = JSON.parse(source); } catch { throw new Error("文件不是有效的 JSON。"); }
    if (data?.schema !== "task-memory-replay-v1" || data.mode !== "offline_replay"
      || !text(data.dialogue_id) || !Array.isArray(data.turns) || !data.turns.length) {
      throw new Error("需要包含对话轮次的 task-memory-replay-v1 离线记录。");
    }
    if (!exact(data.catalog, catalog) || data.catalog_sha256 !== fingerprint || !exact(data.labels, labels)) {
      throw new Error("青岚市场景、地图、目录指纹或地标名称不匹配。");
    }
    if (data.execution_authorized !== false) throw new Error("文件未明确声明 execution_authorized=false。");
    const raw = data.evaluation_mode === rawMode;
    if (raw) {
      if (!text(data.model_alias) || ("prompt_version" in data && !text(data.prompt_version))
        || typeof data.source_report_sha256 !== "string" || !/^[0-9a-f]{64}$/i.test(data.source_report_sha256)) {
        throw new Error("模型、提示词版本或报告指纹字段无效。");
      }
    } else if ("evaluation_mode" in data || "model_alias" in data || "source_report_sha256" in data) {
      throw new Error("评测模式、模型名称或来源报告指纹不符合原答实验格式。");
    }
    let previous = { targets: [], reference_only: [], excluded_targets: [], only_listed_targets: false };
    let revision = 0;
    for (const [index, row] of data.turns.entries()) {
      const prefix = "第 " + (index + 1) + " 轮";
      if (row?.execution_authorized !== false) throw new Error(prefix + "未明确声明 execution_authorized=false。");
      if (row.turn !== index + 1 || row.base_revision !== revision || !exact(row.before, previous)) {
        throw new Error(prefix + "与上一轮的版本或任务内容不连贯。");
      }
      if (raw) {
        if (row.intent_source !== "local_model" || row.model_called !== true || !text(row.raw_model_output)
          || row.fallback_reason !== null || row.question !== null || !Number.isFinite(row.latency_ms)
          || row.latency_ms < 0 || !scores.has(row.outcome) || scores.get(row.outcome).status !== row.status) {
          throw new Error(prefix + "的原答、来源、耗时或评分与模型实验不符。");
        }
      } else if ("outcome" in row || "latency_ms" in row) {
        throw new Error(prefix + "包含未声明评测模式的实验字段。");
      }
      const accepted = row.status === "proposed" && row.context_update === "scripted_accept"
        && row.question === null && validCandidate(row.candidate) && exact(row.after, row.candidate);
      const retained = row.context_update === "unchanged" && row.candidate === null && exact(row.after, previous)
        && ((row.status === "clarify" && (raw || text(row.question))) || (raw && row.status === "invalid"));
      if ((!accepted && !retained) || row.revision !== revision + Number(accepted) || !matchesChanges(row)) {
        throw new Error(prefix + "的建议、追问、改动或结果与上下文不一致。");
      }
      if (!text(row.objective) || !text(row.reason_code) || !["rules", "local_model"].includes(row.intent_source)
        || typeof row.model_called !== "boolean" || (row.raw_model_output !== null && typeof row.raw_model_output !== "string")
        || (row.fallback_reason !== null && !text(row.fallback_reason))
        || (!row.model_called && (row.intent_source === "local_model" || row.raw_model_output !== null))) {
        throw new Error(prefix + "的原话、判定或来源记录不完整或矛盾。");
      }
      previous = row.after;
      revision = row.revision;
    }
    return data;
  }

  function mount(root, catalog, { esc, panel, badge }) {
    // Keep all imported data local to this view, including pending file reads.
    const input = root.querySelector("input");
    const output = root.querySelector("[data-memory-output]");
    let replay;
    let verified;
    let reportStatus;
    let readId = 0;
    let index;
    const names = ids => ids.map(id => labels[id]).join("、") || "无";
    const targets = task => task.targets.map(id => labels[id]).join(" → ") || "尚无目标";
    const isError = row => row.outcome !== "exact" && row.outcome !== "clarified";
    function snapshot(title, version, task) {
      if (!task) return panel(title, '<strong class="amber">应请求澄清</strong>');
      return panel(version === null ? title : title + " · 第 " + version + " 版", `
        <strong class="cyan">${targets(task)}</strong>
        <dl class="plan-preview-fields">
          <dt>只作参照</dt><dd>${names(task.reference_only)}</dd>
          <dt>排除</dt><dd>${names(task.excluded_targets)}</dd>
          <dt>仅限所列目标</dt><dd>${task.only_listed_targets ? "是" : "否"}</dd>
        </dl>`);
    }

    function differences(predicted, expected) {
      if (!predicted || !expected || same(predicted, expected)) return "";
      const fields = [];
      if (targets(predicted) !== targets(expected)) {
        const reordered = predicted.targets.length === expected.targets.length
          && predicted.targets.every(id => expected.targets.includes(id));
        fields.push(reordered ? "目标顺序" : "目标清单");
      }
      if (names(predicted.reference_only) !== names(expected.reference_only)) fields.push("定位参照");
      if (names(predicted.excluded_targets) !== names(expected.excluded_targets)) fields.push("排除项");
      if (predicted.only_listed_targets !== expected.only_listed_targets) fields.push("仅限所列目标");
      return `<p class="memory-diff red">预测与标注的差异 · ${fields.join("、")}</p>`;
    }

    function ruleComparison(rule) {
      if (!rule) return '<div class="memory-rules small">未找到原话和上版上下文均一致的规则记录，跳过对比。</div>';
      const task = rule.candidate;
      return `<div class="memory-rules"><b>同一输入与上下文 · 规则结果</b>　${task
        ? `${targets(task)}　参照 · ${names(task.reference_only)}　排除 · ${names(task.excluded_targets)}　仅限所列目标 · ${task.only_listed_targets ? "是" : "否"}`
        : "请求澄清"}</div>`;
    }

    function reportControls() {
      const counts = new Map();
      for (const { outcome } of replay.turns) counts.set(outcome, (counts.get(outcome) || 0) + 1);
      return `<div class="memory-report planning-actions">
        <label for="memory-report-file">核对原始 report.json（可选）</label>
        <input id="memory-report-file" type="file" accept=".json,application/json">
        ${verified ? badge("与原报告逐轮一致", "green") : badge(reportStatus || "未核验 · 评分来自文件", "amber")}
      </div>
      <div class="memory-scores planning-actions" role="group" aria-label="本段评分，点击跳至相应轮次">
        <span>本段评分</span>
        ${Array.from(counts, ([key, count]) => `<button type="button" class="button" data-outcome="${key}"
          title="跳至下一条 · ${key}">${scores.get(key).short} ${count}</button>`).join("")}
        ${replay.turns.some(isError) ? '<button type="button" class="button" data-error>下个错误</button>' : ""}
      </div>`;
    }

    function show(i, focus) {
      if (!replay?.turns[i]) return;
      index = i;
      const row = replay.turns[i];
      const reference = verified?.[index];
      const c = row.changes;
      const changes = [
        ...[["增加", c.added], ["移除", c.removed], ["新增参照", c.new_reference_only],
          ["新增排除", c.new_excluded], ["解除排除", c.exclusion_lifted]]
          .filter(([, ids]) => ids.length).map(([verb, ids]) => verb + " · " + names(ids)),
        c.order_changed && "调整目标顺序",
        c.only_changed && (row.after.only_listed_targets ? "仅限所列目标" : "取消仅限所列目标"),
      ].filter(Boolean);
      const clarify = row.status === "clarify";
      const raw = replay.evaluation_mode === rawMode;
      const score = raw && scores.get(row.outcome);
      const resultTitle = row.status === "proposed" ? "脚本保留的预测" : "保留上版";
      const source = row.intent_source === "rules" ? "离线规则识别" : "本地模型识别";
      const algorithm = raw ? "本地模型原答 · local_model · 无规则兜底"
        : `${source} · ${row.intent_source} · ${row.model_called ? "记录中已调用模型" : "未调用模型"}`;
      const edits = changes.join("　") || "目标与约束未变";
      const decision = raw
        ? badge((reference ? "" : "文件评分 · ") + score.label + " · " + row.outcome, reference ? score.color : "amber")
        : clarify ? badge("需要追问 · 保留原版", "amber") : badge("脚本采纳 · 仅更新上下文", "cyan");
      const feedback = row.status === "invalid" ? '<p class="red">模型输出无效、保留上版</p>'
        : clarify ? `<p class="amber">${raw ? "模型请求澄清，未生成具体问句" : "追问 · " + esc(row.question)}</p>`
        : `<p class="cyan">${edits}</p>`;
      const reportInput = output.querySelector?.("#memory-report-file");
      output.innerHTML = `
        ${raw ? reportControls() : ""}
        <div class="memory-turns planning-actions" role="group" aria-label="轮次导航">
          <button class="button" type="button" data-step="-1" aria-keyshortcuts="ArrowLeft" ${i ? "" : "disabled"}>上一轮</button>
          ${replay.turns.map(t => `<button type="button" class="button" data-turn="${t.turn}"
            aria-label="第 ${t.turn} 轮${raw ? " · " + scores.get(t.outcome).short : ""}"
            ${t === row ? 'aria-current="step"' : ""}>${t.turn}</button>`).join("")}
          <button class="button primary" type="button" data-step="1" aria-keyshortcuts="ArrowRight" ${i + 1 === replay.turns.length ? "disabled" : ""}>下一轮</button>
          <b>第 ${row.turn} / ${replay.turns.length} 轮</b>
          ${decision}
          ${raw ? `<span>原答实验回放 · ${esc(replay.model_alias)} · ${row.latency_ms} ms</span>` : ""}
        </div>
        ${panel("本轮原话", `<div${row.model_called ? ' class="memory-turn-body"' : ""}><div>
          <strong>${esc(row.objective)}</strong>
          ${feedback}
          ${reference ? differences(row.candidate, reference.expected) : ""}
          ${raw && row.status === "proposed" ? '<p>实验脚本沿用本轮预测，错误也会保留。此操作不代表验收通过。</p>' : ""}
          <code class="small">${esc(row.reason_code)}</code></div>
          ${row.model_called ? `<details class="template-model-answer" open><summary>模型原答</summary><pre class="json">${esc(row.raw_model_output ?? "未记录")}</pre></details>` : ""}
        </div>`)}
        <div class="planning-algorithm memory-comparison${reference ? " has-expected" : ""}">
          ${snapshot(raw ? "上版实验上下文" : "上版任务", row.base_revision, row.before)}
          ${snapshot(raw ? resultTitle : "本轮结果", row.revision, row.after)}
          ${reference ? snapshot("评测标注", null, reference.expected) : ""}
        </div>
        ${reference ? ruleComparison(reference.rule) : ""}
        ${panel("记录来源", `<dl class="plan-preview-fields">
          <dt>算法</dt><dd>${algorithm}${raw && replay.prompt_version ? " · " + esc(replay.prompt_version) : ""}</dd>
          ${raw ? `<dt>报告 SHA-256</dt><dd>${reference ? "已核对" : "文件声明"} · <code>${replay.source_report_sha256}</code></dd>`
            : `<dt>降级原因</dt><dd>${esc(row.fallback_reason ?? "无")}</dd>`}
          <dt>对话</dt><dd>${esc(replay.dialogue_id)} · ${esc(catalog.catalog_id)} · execution_authorized=false</dd>
          </dl>`)}`;
      if (reportInput) output.querySelector("#memory-report-file").replaceWith(reportInput);
      if (focus) (output.querySelector?.(focus + ":not(:disabled)") || output.querySelector?.('[aria-current="step"]'))
        ?.focus({ preventScroll: true });
    }

    function jump(matches, focus) {
      const next = replay.turns.findIndex((row, pos) => pos > index && matches(row));
      show(next < 0 ? replay.turns.findIndex(matches) : next, focus);
    }

    output.addEventListener("click", event => {
      const button = event.target.closest("[data-step], [data-turn], [data-outcome], [data-error]");
      if (!button || button.disabled || !replay) return;
      const { step, turn, outcome } = button.dataset;
      if (step) show(index + Number(step), `[data-step="${step}"]`);
      else if (turn) show(Number(turn) - 1, '[aria-current="step"]');
      else if (outcome) jump(row => row.outcome === outcome, `[data-outcome="${outcome}"]`);
      else jump(isError, "[data-error]");
    });
    root.addEventListener?.("keydown", event => {
      if (!replay || event.altKey || event.ctrlKey || event.metaKey || event.shiftKey
        || !["ArrowLeft", "ArrowRight"].includes(event.key)) return;
      event.preventDefault();
      show(index + (event.key === "ArrowRight" ? 1 : -1), '[aria-current="step"]');
    });
    output.addEventListener("change", async event => {
      if (event.target.id !== "memory-report-file" || !replay) return;
      const file = event.target.files[0];
      if (!file) return;
      const id = ++readId;
      const source = replay;
      verified = null;
      reportStatus = "正在核对来源报告…";
      show(index);
      try {
        if (file.size > 4 * 1024 * 1024) throw new Error("文件超过 4 MiB。");
        const result = await verifyReport(await file.arrayBuffer(), source);
        if (!root.isConnected || id !== readId) return;
        verified = result;
      } catch (error) {
        if (!root.isConnected || id !== readId) return;
        reportStatus = "未核验 · " + error.message;
      }
      show(index, '[aria-current="step"]');
    });
    input.addEventListener("change", async () => {
      const file = input.files[0];
      if (!file) return;
      const id = ++readId;
      replay = null;
      verified = null;
      reportStatus = "";
      output.textContent = "正在校验整份记录…";
      try {
        if (file.size > 512 * 1024) throw new Error("文件超过 512 KiB。");
        const source = await file.text();
        if (!root.isConnected || id !== readId) return;
        replay = parse(source, catalog);
        show(0);
      } catch (error) {
        if (root.isConnected && id === readId) output.textContent = "无法回放 · " + error.message;
      }
    });
  }

  const api = { parse, mount, verifyReport };
  if (typeof module === "object" && module.exports) module.exports = api;
  if (typeof window !== "undefined") window.SwarmTaskMemoryReplay = api;
})();
