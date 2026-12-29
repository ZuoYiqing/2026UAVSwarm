(function taskDrafts() {
  "use strict";

  const busyText = {
    open: "正在新建会话…", preview: "正在生成草稿…", adopt: "正在核对采纳结果…",
    inspect: "正在核对会话状态…", close: "正在关闭会话…",
  };

  function failure(error) {
    if (error.kind === "draft_contract") return error.message + " 未应用本次结果。";
    if (error.kind === "timeout") return "青岚市草稿服务响应超时。";
    if (error.kind === "network") return "无法连接青岚市草稿服务，请检查本机 18767 端口。";
    const code = error.payload?.error;
    const reasons = {
      draft_busy: "本轮仍在处理，稍后请核对状态。",
      stale_draft_revision: "草稿版本已变化。",
      stale_or_foreign_proposal: "这份建议已失效。",
      draft_turn_conflict: "会话轮次已变化。",
      draft_turn_limit: "本会话已达轮次上限，请关闭后新建。",
      draft_session_limit: "服务的会话数量已达上限。",
      draft_catalog_mismatch: "服务使用的青岚市目录与主控台不一致。",
      draft_session_missing_or_expired: "会话不存在或已过期，请新建会话。",
      qinglan_preview_only: "此服务未提供多轮草稿，请检查 --enable-task-drafts。",
    };
    if (typeof code === "string" && /^[a-z0-9_]+$/i.test(code)) {
      return (Object.hasOwn(reasons, code) ? reasons[code] : "草稿服务拒绝了请求。") + " " + code;
    }
    if (error.status === 404) return "找不到草稿入口，请检查 --enable-task-drafts。";
    return error.status ? "草稿服务返回 HTTP " + error.status : "未收到有效的草稿回包。";
  }

  // Credentials and proposed state stay in memory. Only a validated server
  // response can advance the confirmed revision. No automatic write retries.
  function createFlow(api, contract, notify) {
    let session = null;
    let input = "", busy = "", message = "";
    let selected = 0, generation = 0, deadline = 0;
    let uncertain = false, failed = false;
    function view() {
      const expired = session && Date.now() >= deadline;
      const locked = uncertain || Boolean(expired);
      const editable = Boolean(session && !busy && !locked && !selected);
      return {
        session, input, busy, selected, uncertain: locked, failed: failed || Boolean(expired), deadline,
        message: expired && !busy && !failed ? "会话可能已过期，请核对状态。" : message,
        canPreview: editable && Boolean(input.trim()) && [...input].length <= 512 && session.turns.length < 64,
        canAdopt: editable && !input && session.status === "proposed" && Boolean(session.turns.at(-1)?.proposal_id),
      };
    }

    function leave() {
      generation++;
      selected = 0;
      if (session) {
        uncertain = true;
        message = "已暂停会话，继续前请核对最新状态。";
      }
    }

    async function send(op) {
      const { canPreview, canAdopt } = view();
      if (busy || !Object.hasOwn(busyText, op) || (op === "open") === Boolean(session)
        || (op === "preview" && !canPreview) || (op === "adopt" && !canAdopt)) return;
      const token = generation;
      const request = { op };
      if (session) request.session_id = session.session_id;
      const started = Date.now();
      busy = op;
      failed = false;
      message = busyText[op];
      notify();
      try {
        let reply;
        if (op === "open") {
          request.catalog_sha256 = contract.fingerprint;
          reply = await api.open(request.catalog_sha256);
        } else if (op === "preview") {
          request.turn = session.turns.length + 1;
          request.base_revision = session.revision;
          request.objective = input;
          reply = await api.preview(request.session_id, request.turn, request.base_revision, request.objective, {
            onSlow(maxMs) {
              if (generation !== token || busy !== "preview") return;
              message = "生成草稿较慢，继续等待（最多 " + maxMs / 1000 + " 秒）";
              notify();
            },
          });
        } else if (op === "adopt") {
          request.base_revision = session.revision;
          request.proposal_id = session.turns.at(-1).proposal_id;
          request.decision = "adopt_draft";
          reply = await api.adopt(request.session_id, request.base_revision, request.proposal_id);
        } else {
          reply = await api[op](request.session_id);
        }
        if (token !== generation && op !== "open") return;
        const checked = contract.validate(reply, request, session);
        uncertain = false;
        selected = 0;
        if (op === "close") {
          session = null;
          input = "";
          message = "会话已关闭，历史已清空。";
          return;
        }
        const advanced = session && checked.turns.length > session.turns.length;
        if (op === "preview" || (op === "inspect" && advanced && checked.turns.at(-1)?.objective === input)) input = "";
        session = checked;
        deadline = started + checked.idle_timeout_s * 1000;
        // Keep the handle of a late open so the operator can inspect or close it.
        if (token !== generation) {
          leave();
          return;
        }
        message = {
          open: "会话已建立。输入第一句任务，生成待核对的草稿。",
          preview: session.status === "clarify" ? "需要澄清，已采纳的任务保持不变。" : "请核对本轮建议，采纳后才会更新上下文。",
          adopt: "已采纳为第 " + session.revision + " 版。下一句将以此为基础。",
          inspect: "已核对最新状态，未重复提交。",
        }[op];
      } catch (error) {
        if (generation !== token) return;
        failed = true;
        if (error.status === 404 && error.payload?.error === "draft_session_missing_or_expired") {
          session = null;
          input = "";
          selected = 0;
        }
        uncertain = Boolean(session);
        message = error.kind ? failure(error) : "未能核验草稿回包，未应用本次结果。";
        if (uncertain) message += " 请先核对状态，系统不会自动重发。";
      } finally {
        busy = "";
        notify();
      }
    }
    return {
      send, view, leave,
      edit(text) { if (session && !busy && !selected) input = text; },
      select(turn) {
        if (!session || busy || !Number.isInteger(turn) || turn < 0 || turn > session.turns.length) return;
        selected = turn === session.turns.length ? 0 : turn;
        notify();
      },
    };
  }

  function createWorkspace(api, contract, { esc, badge, panel }) {
    let root, timer;
    const flow = createFlow(api, contract, render);
    const names = (ids, sep = "、") => ids.map(id => esc(contract.labels[id])).join(sep) || "无";
    const statuses = { proposed: "待采纳", adopted: "已采纳", superseded: "已被替代", clarify: "待澄清" };
    const button = (id, label, disabled, primary = false) =>
      `<button id="draft-${id}" type="button" class="button${primary ? " primary" : ""}" data-draft-op="${id}"${disabled ? " disabled" : ""}>${label}</button>`;

    function snapshot(title, task) {
      return `<section class="draft-snapshot"><span class="small">${title}</span>
        <strong>${task.targets.length ? names(task.targets, " → ") : "尚无目标"}</strong>
        <dl class="plan-preview-fields"><dt>只作参照</dt><dd>${names(task.reference_only)}</dd>
        <dt>排除</dt><dd>${names(task.excluded_targets)}</dd>
        <dt>仅限所列目标</dt><dd>${task.only_listed_targets ? "是" : "否"}</dd></dl></section>`;
    }

    function diagnostics(row) {
      const model = row.intent_source === "local_model";
      const source = model ? "本地模型识别" : "离线规则识别";
      const call = !row.model_called ? "未调用模型" : row.model_adopted ? "采用模型回答" : "未采用模型回答";
      const tags = [row.model_alias, row.model_latency_ms == null ? null : row.model_latency_ms + " ms"];
      return `<div class="draft-source">${badge(source, model ? "cyan" : "amber")} <code>${esc(row.intent_source)}</code>
        <span>${call}</span><span class="small">${tags.filter(Boolean).map(esc).join(" · ")}</span></div>
        ${row.fallback_reason ? `<p class="amber">降级原因 <code>${esc(row.fallback_reason)}</code></p>` : ""}
        <div class="small">判定 <code>${esc(row.reason_code)}</code>${row.model_reason_code && row.model_reason_code !== row.reason_code
          ? ` · 模型判定 <code>${esc(row.model_reason_code)}</code>` : ""}</div>
        ${row.model_called || row.raw_model_output != null ? `<details class="template-model-answer" open>
          <summary>模型原答</summary><pre class="json">${esc(row.raw_model_output ?? "未收到原答")}</pre></details>` : ""}`;
    }

    function comparison(row) {
      if (!row.candidate) return `<p class="amber">${esc(row.question || "需要澄清，服务未返回具体问句。")}</p>
        ${snapshot("保留第 " + row.revision + " 版", row.after)}`;
      const accepted = row.status === "adopted";
      const c = row.proposed_changes;
      const changes = [
        c.added.length && "新增 " + names(c.added), c.removed.length && "移除 " + names(c.removed),
        c.order_changed && "调整目标顺序", c.new_reference_only.length && "改作参照 " + names(c.new_reference_only),
        c.new_excluded.length && "排除 " + names(c.new_excluded), c.exclusion_lifted.length && "解除排除 " + names(c.exclusion_lifted),
        c.only_changed && (row.candidate.only_listed_targets ? "仅限所列目标" : "取消仅限所列目标"),
      ].filter(Boolean);
      return `<div class="draft-pair">${snapshot("上版 · 第 " + row.base_revision + " 版", row.before)}
        ${snapshot(accepted ? "已采纳 · 第 " + row.revision + " 版" : "建议 · 未采纳", accepted ? row.after : row.candidate)}</div>
        ${changes.length ? `<p>${accepted ? "已生效" : "本轮建议"} · ${changes.join("　")}</p>` : ""}`;
    }

    function current(v, row) {
      if (!row) return panel("本轮建议", '<p class="planning-note">生成后可对照目标顺序、参照和排除项。只有你点击采纳，已确认的任务才会更新。</p>');
      const action = v.selected ? button("latest", "回到最新一轮", v.busy)
        : row.status === "proposed" ? `${button("adopt", "采纳为下一轮上下文", !v.canAdopt, true)}
          <span id="draft-adopt-note" class="small"></span>` : "";
      return panel(`第 ${row.turn} 轮 ${badge(statuses[row.status], row.status === "adopted" ? "green" : "amber")}`,
        `<p class="draft-quote">${esc(row.objective)}</p>${comparison(row)}
        ${action ? `<div class="planning-actions">${action}</div>` : ""}
        ${diagnostics(row)}<p class="small">生成于 ${esc(row.proposed_at)}${row.adopted_at ? " · 采纳于 " + esc(row.adopted_at) : ""}</p>`);
    }

    function updateControls() {
      if (!root?.isConnected) return;
      const v = flow.view();
      const submit = root.querySelector("#draft-preview");
      if (submit) submit.disabled = !v.canPreview;
      const adopt = root.querySelector("#draft-adopt");
      if (adopt) {
        adopt.disabled = !v.canAdopt;
        root.querySelector("#draft-adopt-note").textContent = v.input ? "已输入新内容。如需采纳本轮，请先清空输入框。" : "";
      }
      const feedback = root.querySelector("#draft-feedback");
      feedback.textContent = v.message;
      feedback.className = v.failed ? "amber" : "small";
    }

    function render() {
      if (!root?.isConnected) return;
      clearTimeout(timer);
      const v = flow.view(), s = v.session;
      const history = s?.turns || [];
      const row = v.selected ? history[v.selected - 1] : history.at(-1);
      const mode = !s ? "未建立会话" : s.draft_model_enabled ? "已启用模型 · 来源逐轮显示" : "规则模式";
      const controls = !s ? button("open", "新建会话", v.busy, true)
        : button("inspect", "核对状态", v.busy) + button("close", "关闭会话", v.busy);
      const disabled = v.busy || v.uncertain || v.selected || history.length >= 64;
      const intro = `<div class="draft-session panel"><div><b>青岚市 · 多轮任务草稿</b> ${badge(mode, "cyan")}
          <p class="small">本机 18767 · 只更新任务上下文，不生成飞行计划，不授权执行。刷新页面会断开会话。</p></div>
          <div class="planning-actions">${controls}</div>
          <div id="draft-feedback" role="status"></div></div>`;
      root.innerHTML = intro + (!s ? panel("从一句话开始", `<p>新建会话后，先说清任务，再用下一句话调整顺序或范围。</p>
        <p class="planning-note">例如「先巡检测控塔，再核对滨河体育场。」采纳后续说「顺序对调」。</p>`) :
        `<div class="draft-layout"><div class="grid">
          <div id="draft-confirmed">${panel(v.uncertain ? "上次确认 · 待复核" : "已采纳的任务", snapshot("第 " + s.revision + " 版", s.confirmed))}</div>
          ${panel("本轮输入", `<label class="small" for="draft-objective">任务原话 · 最多 512 字</label>
            <textarea rows="4" id="draft-objective" placeholder="输入任务或补充要求"${disabled ? " disabled" : ""}>${esc(v.input)}</textarea>
            <div class="planning-actions">${button("preview", v.busy === "preview" ? "生成中…" : "生成草稿", !v.canPreview, true)}
            ${button("example", "填入示例", disabled)}</div>
            <p class="small">${history.length >= 64 ? "已达会话轮次上限，请关闭后新建。"
              : "新一轮会替代尚未采纳的建议，已采纳的版本仍然保留。"}</p>`)}
        </div><div id="draft-current">${current(v, row)}</div></div>
        <div id="draft-history">${panel("会话历史 · " + history.length + " 轮", history.length ? `<div class="draft-turns">${history.map(t =>
          `<button type="button" data-draft-turn="${t.turn}" aria-pressed="${row === t}"${v.busy ? " disabled" : ""}>
            <span>第 ${t.turn} 轮 · ${statuses[t.status]} · 第 ${t.revision} 版</span><b>${esc(t.objective)}</b>
            <small>${esc(t.intent_source)}</small></button>`).join("")}</div>` : "还没有对话记录。")}</div>`);
      updateControls();
      if (s && !v.busy && !v.uncertain) {
        // The click handler also checks wall time in case the tab was suspended.
        timer = setTimeout(updateControls, Math.max(0, v.deadline - Date.now()) + 1);
      }
    }

    function mount(container) {
      root = container;
      root.oninput = event => {
        if (event.target.id !== "draft-objective") return;
        flow.edit(event.target.value);
        updateControls();
      };
      root.onclick = event => {
        const button = event.target.closest("button");
        if (!button || button.disabled) return;
        const op = button.dataset.draftOp;
        if (button.dataset.draftTurn) flow.select(Number(button.dataset.draftTurn));
        else if (op === "latest") flow.select(0);
        else if (op === "example") {
          const input = root.querySelector("#draft-objective");
          input.value = flow.view().session.revision ? "顺序对调" : "先巡检测控塔，再核对滨河体育场。";
          flow.edit(input.value);
          updateControls();
          input.focus();
        } else if (op) {
          updateControls();
          flow.send(op);
        }
      };
      render();
    }
    return { mount, leave() { clearTimeout(timer); root = null; flow.leave(); } };
  }

  const exported = { createFlow, createWorkspace };
  if (typeof module === "object" && module.exports) module.exports = exported;
  if (typeof window !== "undefined") window.SwarmTaskDrafts = exported;
})();
