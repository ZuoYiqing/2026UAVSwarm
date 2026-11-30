const { createHash, randomUUID } = require("node:crypto");
const { readFile } = require("node:fs/promises");
const { spawn } = require("node:child_process");
const { join } = require("node:path");
const { createInterface } = require("node:readline");

const sceneId = "simple_recon_v0_1";
const mapVersion = "simple_recon_v0_1-map-1";
const runs = new Map();

function blocked(reasonCode, message, violations) {
  return { result: "blocked", reason_code: reasonCode, message, violations, execution_authorized: false };
}

async function loadCandidate() {
  const directory = process.env.FIXTURE_PLAN_DIR;
  if (!directory) return blocked("CANDIDATE_UNAVAILABLE", "演习服务未配置算法候选目录。");
  const takeoffAltitudeM = Number(process.env.FIXTURE_PLAN_ALTITUDE_M);
  const holdDurationS = Number(process.env.FIXTURE_PLAN_HOLD_S);
  let proposal, context;
  try {
    [proposal, context] = await Promise.all(["proposal.json", "context.json"].map(async (name) =>
      JSON.parse(await readFile(join(directory, name), "utf8"))
    ));
  } catch (error) {
    if (error.code === "ENOENT") return blocked("CANDIDATE_UNAVAILABLE", "候选目录缺少 proposal.json 或 context.json。");
    return blocked("CANDIDATE_READ_FAILED", "演习服务无法读取候选文件，请核对路径、权限和 JSON 格式。");
  }
  if (proposal?.status !== "proposed") {
    return blocked(proposal?.reason_code ?? "CANDIDATE_REJECTED", proposal?.explanation ?? "算法未给出可走查的提案。");
  }
  if (context?.source !== "synthetic_benchmark" || proposal.execution_authorized !== false) {
    return blocked("OFFLINE_FIXTURE_REQUIRED", "演习服务只接收明确未获执行授权的合成场景候选。");
  }
  if (!context.mission_id || !context.snapshot_id || context.mission_id !== proposal.mission_id
    || context.snapshot_id !== proposal.snapshot_id || context.schema_version !== "0.1" || proposal.schema_version !== "0.1") {
    return blocked("CANDIDATE_CONTEXT_MISMATCH", "提案与上下文的任务、快照或契约版本不匹配。");
  }
  if ([proposal, context].some((item) => item.scene_id !== sceneId
    || item.map_version !== mapVersion || item.coordinate_frame !== "scene_ned")) {
    return blocked("SCENE_OR_MAP_MISMATCH", "需要与三维端一致的场景、地图版本和 scene_ned 坐标。");
  }
  const digest = createHash("sha256").update(JSON.stringify([proposal, context, takeoffAltitudeM, holdDurationS])).digest("hex");
  try {
    const { proposalToPlan } = await import("../simulation-3d/tools/proposal-to-plan.mjs");
    const { plan } = proposalToPlan(proposal, context, {
      takeoffAltitudeM, holdDurationS, planId: `dry-run-${digest.slice(0, 20)}`,
    });
    const assignments = proposal.assignments;
    const allowedActions = ["takeoff", "goto", "hold_position", "land"];
    const distinctNodes = new Set(assignments.map(({ node_id }) => node_id));
    const distinctTasks = new Set(assignments.map(({ task_id }) => task_id));
    const distinctWaypoints = new Set(assignments.flatMap(({ waypoint_ids }) => waypoint_ids ?? []));
    if (assignments.length !== 3 || distinctNodes.size !== 3 || distinctTasks.size !== 3 || distinctWaypoints.size !== 3
      || assignments.some(({ task_id, waypoint_ids }) => typeof task_id !== "string" || !task_id.trim() || waypoint_ids?.length !== 1)
      || proposal.unassigned_tasks?.length || plan.steps.some((step) => !allowedActions.includes(step.action_type))
      || assignments.some(({ node_id }) => plan.steps.filter((step) => step.node_id === node_id && step.action_type === "goto").length !== 1)) {
      return blocked("THREE_VEHICLE_FIXTURE_REQUIRED", "演习候选需要三个不同任务、三架载具及每架一个不同航点。");
    }
    return {
      result: "validated", mode: "dry_run", execution_authorized: false, plan,
      snapshot_id: context.snapshot_id, objective: context.objective, explanation: proposal.explanation,
      assignments: assignments.map(({ task_id, node_id }) => ({ task_id, node_id })),
    };
  } catch (error) {
    if (error.name === "ProposalRejected") return blocked(error.code, error.message, error.violations);
    return blocked("CANDIDATE_VALIDATION_FAILED", "离线候选校验未完成，请核对提案和上下文。");
  }
}

function startDryRun(plan, operatorId) {
  const run = {
    result: "running", execution_mode: "dry_run", execution_authorized: false,
    run_id: randomUUID(), plan_id: plan.plan_id, scene_id: plan.scene_id, map_version: plan.map_version,
    step_outcomes: [],
  };
  const outcomes = new Map();
  let terminal = null;
  runs.set(run.run_id, run);
  // Keep recent receipts available to concurrent browser tabs.
  if (runs.size > 16) runs.delete(runs.keys().next().value);

  const child = spawn("python", ["-B", "-u", join(__dirname, "plan-dry-run.py")], {
    stdio: ["pipe", "pipe", "inherit"], windowsHide: true, timeout: 10_000,
  });
  const lines = createInterface({ input: child.stdout });
  lines.on("line", (line) => {
    let event;
    try {
      event = JSON.parse(line);
    } catch {
      return;
    }
    if (event.type === "outcome") {
      outcomes.set(event.step_id, event);
      run.step_outcomes = [...outcomes.values()];
    }
    if (event.type === "result") terminal = event;
  });
  child.on("error", () => { run.result = "failed"; run.reason_code = "DRY_RUN_RUNNER_UNAVAILABLE"; });
  child.on("close", (code) => {
    if (run.result !== "running") return;
    run.result = code === 0 && terminal ? terminal.result : "failed";
    run.reason_code = code === 0 && terminal ? terminal.reason_code : "DRY_RUN_RUNNER_FAILED";
  });
  child.stdin.on("error", () => { child.kill(); });
  child.stdin.end(JSON.stringify({ plan, operator_id: operatorId }));
  return run;
}

async function handlePlanDryRun(request, response, url, readBody, write) {
  if (url.pathname === "/api/test/plan-candidate" && request.method === "GET") {
    return write(response, 200, await loadCandidate());
  }
  if (url.pathname === "/api/test/plan-dry-run" && request.method === "GET") {
    const run = runs.get(url.searchParams.get("run_id"));
    return run ? write(response, 200, run) : write(response, 404, blocked("DRY_RUN_NOT_FOUND", "演习回执已不可用。"));
  }
  if (url.pathname === "/api/test/plan-dry-run" && request.method === "POST") {
    let body;
    try {
      body = await readBody(request);
    } catch {
      return write(response, 400, blocked("INVALID_REQUEST", "请求内容必须是 JSON。"));
    }
    if (body?.mode !== "dry_run" || body.decision !== "approve") {
      return write(response, 400, blocked("DRY_RUN_APPROVAL_REQUIRED", "需要明确确认 dry_run。"));
    }
    if (typeof body.operator_id !== "string" || !body.operator_id.trim()) {
      return write(response, 400, blocked("OPERATOR_ID_REQUIRED", "请填写操作员 ID。"));
    }
    const candidate = await loadCandidate();
    if (candidate.result !== "validated") return write(response, 409, candidate);
    if (candidate.plan.plan_id !== body.plan_id) {
      return write(response, 409, blocked("CANDIDATE_CHANGED", "候选已改变，请重新载入并核对分工。"));
    }
    if ([...runs.values()].some((run) => run.result === "running")) {
      return write(response, 409, blocked("DRY_RUN_BUSY", "已有一轮演习在运行。"));
    }
    return write(response, 202, startDryRun(candidate.plan, body.operator_id.trim()));
  }
  return write(response, 405, blocked("METHOD_NOT_ALLOWED", "演习端点不支持此方法。"));
}

module.exports = { handlePlanDryRun };
