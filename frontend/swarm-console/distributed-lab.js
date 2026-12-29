(() => {
  "use strict";

  const byId = name => document.getElementById("lab-" + name);
  const timeline = byId("timeline");
  const play = byId("play");
  const file = byId("file");
  const colors = { blue: "蓝卡", green: "绿卡", red: "红卡" };
  const profiles = { clean: "畅通", limited: "限速", lossy: "丢包", partition: "短时断联", blackout: "持续断联" };
  const policies = { pause_on_loss: "断联暂停", bounded_local: "有限本地处理" };
  const loads = { quiet: "无辅助流量", full: "全量辅助流量", sampled: "采样辅助流量" };
  const cases = { continue: "继续分拣", handoff: "分拣交接", budget: "本地额度" };
  const decisions = { work: "分拣", wait: "等待", release: "释放", released: "已释放", done: "本地完成" };
  const statuses = {
    known: "已知", unknown: "当前未知", reconciling: "对账中",
    reported_terminal: "收到结束报告", conflict: "记录冲突",
  };
  let report;
  let readId = 0;
  let timer = null;

  function makeCard(unit) {
    const card = byId("card").content.firstElementChild.cloneNode(true);
    card.dataset.unit = unit.unit_id;
    card.querySelector("h3").textContent = colors[unit.unit_id];
    for (const key of ["local", "ground"]) {
      const section = card.querySelector(`[data-${key}]`);
      section.querySelector("progress").setAttribute("aria-label",
        colors[unit.unit_id] + (key === "local" ? "本地进度" : "地面记录进度"));
    }
    return card;
  }

  function showSide(section, state, total, code, label, note) {
    section.querySelector("strong").textContent = state.node;
    section.querySelector(".status").textContent = label;
    section.querySelector("code").textContent = code;
    const progress = section.querySelector("progress");
    progress.max = total;
    progress.value = state.completed;
    section.querySelector("b").textContent = `${state.completed} / ${total}`;
    section.querySelector("small").textContent = `归属第 ${state.owner_epoch} 代 · ${note}`;
  }

  function showCard(card, { local, ground, total, verified }) {
    const node = card.querySelector("[data-local]");
    const ledger = card.querySelector("[data-ground]");
    const score = card.querySelector("[data-verified]");
    node.querySelector(".link").textContent = local.connected ? "已连接" : "断联";
    node.classList.toggle("warn", !local.connected);
    showSide(node, local, total, local.decision, decisions[local.decision],
      ["release", "released"].includes(local.decision) ? "释放方记录" : "本地记录");
    ledger.classList.toggle("warn", ["unknown", "conflict", "reconciling"].includes(ground.status));
    const watermark = `连续序号 ${ground.watermark}`;
    showSide(ledger, ground, total, ground.status, statuses[ground.status],
      ground.status === "unknown" ? watermark + " · 地面留存值" : watermark);
    score.classList.toggle("verified", verified);
    score.querySelector("strong").textContent = verified ? "已核验" : "未核验";
    score.querySelector("small").textContent = verified ? "本色卡证据已齐" : "本帧未获核验";
  }

  function showSummary(summary) {
    const totals = byId("totals");
    totals.replaceChildren();
    byId("summary").hidden = !summary;
    if (!summary) return;
    for (const [label, value] of [
      ["本地完成", summary.local_finished + " / 3"], ["最终核验", summary.verified + " / 3"],
      ["按期完成", summary.by_deadline + " / 3"],
      ["归属变更", summary.owner_changes], ["重复消息", summary.duplicates], ["冲突", summary.conflicts],
    ]) {
      const item = document.createElement("div");
      const title = document.createElement("dt");
      const count = document.createElement("dd");
      title.textContent = label;
      count.textContent = value;
      item.append(title, count);
      totals.append(item);
    }
  }

  // Navigation only. Never infer a grant, a completion or a score from a transition.
  function changed(unit, prior) {
    return unit.local.connected !== prior.local.connected
      || unit.local.node !== prior.local.node || unit.local.owner_epoch !== prior.local.owner_epoch
      || (unit.local.decision === "release" && prior.local.decision !== "release")
      || unit.ground.status !== prior.ground.status || unit.ground.node !== prior.ground.node
      || unit.ground.owner_epoch !== prior.ground.owner_epoch || unit.verified !== prior.verified;
  }

  function nextChange(index) {
    const frames = report.frames;
    for (let i = index + 1; i < frames.length; i++) {
      if (frames[i].units.some((unit, j) => changed(unit, frames[i - 1].units[j]))) return i;
    }
    return -1;
  }

  function show(index) {
    const frame = report.frames[index];
    const last = index === report.frames.length - 1;
    timeline.value = frame.at_ms;
    byId("time").textContent = frame.at_ms + " ms";
    byId("count").textContent = `本帧已核验 ${frame.units.filter(unit => unit.verified).length} / 3`;
    byId("prev").disabled = index === 0;
    byId("next").disabled = last;
    byId("change").disabled = nextChange(index) === -1;
    byId("deadline").disabled = frame.at_ms === report.manifest.deadline_ms;
    frame.units.forEach((unit, i) => showCard(byId("cards").children[i], unit));
    showSummary(last ? report.summary : null);
    if (last) pause();
    else if (timer === null) play.textContent = "播放";
  }

  const indexNow = () => timeline.valueAsNumber / Number(timeline.step);

  function pause() {
    clearInterval(timer);
    timer = null;
    play.textContent = timeline.value === timeline.max ? "重播" : "播放";
  }

  function seek(index) {
    if (!report) return;
    pause();
    show(index);
  }

  play.addEventListener("click", () => {
    if (!report || timer !== null) return pause();
    if (timeline.value === timeline.max) show(0);
    play.textContent = "暂停";
    timer = setInterval(() => show(indexNow() + 1), Number(timeline.step));
  });
  timeline.addEventListener("input", () => seek(indexNow()));
  byId("prev").onclick = () => seek(indexNow() - 1);
  byId("next").onclick = () => seek(indexNow() + 1);
  byId("change").onclick = () => seek(nextChange(indexNow()));
  byId("deadline").onclick = () => seek(report.manifest.deadline_ms / Number(timeline.step));
  byId("end").onclick = () => {
    seek(report.frames.length - 1);
    byId("summary").querySelector("h2").focus({ preventScroll: true });
    byId("summary").scrollIntoView({ block: "nearest" });
  };
  byId("return").onclick = () => {
    timeline.focus({ preventScroll: true });
    timeline.scrollIntoView({ block: "center" });
  };
  document.addEventListener("visibilitychange", () => { if (document.hidden) pause(); });

  function clear() {
    readId++;
    report = null;
    timeline.value = 0;
    pause();
    file.value = "";
    byId("view").hidden = true;
    byId("empty").hidden = false;
    byId("prompt").textContent = "选择一份本地色卡试验记录";
    for (const id of ["clear", "prev", "next", "change", "end", "deadline", "play", "timeline"]) {
      byId(id).disabled = true;
    }
    for (const id of ["cards", "run", "meta", "time", "count", "error"]) byId(id).replaceChildren();
    showSummary(null);
  }

  byId("clear").onclick = clear;
  window.addEventListener("pagehide", clear);
  // Same compact identity tuple as the offline producer. Detect misplaced units,
  // without treating a matching key as authentication of the report.
  async function checkKeys({ manifest: m, units }) {
    if (!window.crypto?.subtle) throw new Error("浏览器无法核对记录身份，请本地打开文件或使用 HTTPS。");
    for (const [id, unit] of Object.entries(units)) {
      const tuple = [m.experiment_id, m.run_id, m.task_id, m.revision, id];
      const bytes = new TextEncoder().encode(JSON.stringify(tuple));
      const hash = new Uint8Array(await crypto.subtle.digest("SHA-256", bytes));
      const key = Array.from(hash, n => n.toString(16).padStart(2, "0")).join("");
      if (key !== unit.key) throw new Error(colors[id] + "的标识与本次试验不匹配。");
    }
  }

  file.addEventListener("change", async () => {
    const selected = file.files[0];
    if (!selected) return;
    clear();
    const id = readId;
    byId("clear").disabled = false;
    byId("prompt").textContent = "正在核对试验记录…";
    try {
      if (selected.size > 8 * 1024 * 1024) throw new Error("文件超过 8 MiB 限制。");
      if (!window.SwarmDistributedLabContract) throw new Error("缺少配套的记录校验脚本。");
      const bytes = await selected.arrayBuffer();
      if (id !== readId) return;
      const parsed = window.SwarmDistributedLabContract.parse(new TextDecoder("utf-8", { fatal: true }).decode(bytes));
      await checkKeys(parsed);
      if (id !== readId) return;
      report = parsed;
      const { run_id, profile, policy, case_id, seed, cut = "A", load = "quiet" } = report.manifest;
      const affected = ["partition", "blackout"].includes(profile)
        ? ` · ${cut === "all" ? "全部节点" : cut} ↔ G` : "";
      byId("run").textContent = run_id;
      byId("meta").textContent = [
        `${profiles[profile]} (${profile})${affected}`, `${policies[policy]} (${policy})`,
        `${cases[case_id]} (${case_id})`, `${loads[load]} (${load})`, `种子 ${seed}`,
      ].join("  ·  ");
      byId("cards").replaceChildren(...report.frames[0].units.map(makeCard));
      byId("view").hidden = false;
      byId("empty").hidden = true;
      byId("end").disabled = timeline.disabled = play.disabled = false;
      show(0);
    } catch (error) {
      if (id !== readId) return;
      clear();
      byId("clear").disabled = false;
      byId("error").textContent = "无法导入。" + (error instanceof TypeError ? "请核对 UTF-8 编码和文件结构。" : error.message);
    }
  });
})();
