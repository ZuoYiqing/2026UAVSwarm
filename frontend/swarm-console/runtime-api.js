/*
 * Runtime API adapter for 2026UAVSwarm Console.
 *
 * This file is intentionally frontend-only. It defines the HTTP contract that
 * the WSL/Python runtime bridge exposes. LIVE mode never falls back to demo
 * execution data. Network failures are surfaced so pending requests can be
 * recovered through the Runtime idempotency contract.
 *
 * Expected backend shape:
 *   GET  /api/health
 *   POST /api/backend/check
 *   POST /api/actions/takeoff
 *   POST /api/actions/smoke-takeoff (compatibility test only)
 *   POST /api/actions/land
 *   GET  /api/actions/{action_id}
 *   GET  /api/actions/lifecycle?n=20
 *   POST /api/planner/plan-mission
 *   GET  /api/replay?n=20
 *   GET  /api/capabilities
 *
 * The current Python repository already has CLI/runtime functions for these
 * concepts, but a browser cannot invoke CLI commands directly. A small HTTP
 * bridge should translate these requests to the existing runtime code.
 */
(function attachRuntimeApi(global) {
  const DEFAULT_BASE_URL = "http://127.0.0.1:8765/api";
  const QINGLAN_PREVIEW_BASE_URL = "http://127.0.0.1:18767/api";
  const STORAGE_KEY = "swarm-console.runtime-api-base-url";
  const DEFAULT_TIMEOUT_MS = 5000;
  const DEFAULT_PLAN_TIMEOUT_MS = 20_000;
  const PLAN_SLOW_HINT_MS = 5_000;
  const ACTION_TIMEOUT_GRACE_MS = 5000;

  function smokeTakeoffTimeoutMs(body = {}) {
    const commandTimeout = Number(body.command_timeout_ms) || 10000;
    const observeTimeout = Number(body.observe_timeout_ms) || 25000;
    const commandCount = body.auto_land === true ? 4 : 3;
    return Math.max(
      DEFAULT_TIMEOUT_MS,
      commandCount * commandTimeout + observeTimeout + ACTION_TIMEOUT_GRACE_MS
    );
  }

  function takeoffTimeoutMs(body = {}) {
    const commandTimeout = Number(body.command_timeout_ms) || 10000;
    const observeTimeout = Number(body.observe_timeout_ms) || 25000;
    return Math.max(
      DEFAULT_TIMEOUT_MS,
      3 * commandTimeout + observeTimeout + ACTION_TIMEOUT_GRACE_MS
    );
  }

  function landTimeoutMs(body = {}) {
    const commandTimeout = Number(body.command_timeout_ms) || 10000;
    const observeTimeout = Number(body.observe_timeout_ms) || 25000;
    return Math.max(
      DEFAULT_TIMEOUT_MS,
      commandTimeout + observeTimeout + ACTION_TIMEOUT_GRACE_MS
    );
  }

  function getConfiguredBaseUrl() {
    return localStorage.getItem(STORAGE_KEY) || DEFAULT_BASE_URL;
  }

  function setConfiguredBaseUrl(url) {
    const normalized = String(url || "").trim().replace(/\/+$/, "");
    localStorage.setItem(STORAGE_KEY, normalized || DEFAULT_BASE_URL);
    return getConfiguredBaseUrl();
  }

  async function request(path, options = {}) {
    const baseUrl = (options.baseUrl ?? getConfiguredBaseUrl()).replace(/\/+$/, "");
    const url = `${baseUrl}${path}`;
    const controller = new AbortController();
    const timeoutMs = options.timeoutMs || DEFAULT_TIMEOUT_MS;
    const timeoutId = window.setTimeout(() => controller.abort(), timeoutMs);
    const slowId = options.onSlow && options.slowHintMs > 0 && options.slowHintMs < timeoutMs
      ? window.setTimeout(() => options.onSlow(timeoutMs), options.slowHintMs)
      : null;
    const headers = { ...(options.headers || {}) };
    if (options.body !== undefined) {
      headers["Content-Type"] = "application/json";
    }

    let response;
    let text;
    try {
      response = await fetch(url, {
        method: options.method || "GET",
        headers,
        body: options.body === undefined ? undefined : JSON.stringify(options.body),
        signal: controller.signal,
        cache: options.cache,
        redirect: options.redirect,
      });
      // Keep the deadline active until the response body is fully received.
      text = await response.text();
    } catch (cause) {
      const timedOut = cause instanceof DOMException && cause.name === "AbortError";
      const error = new Error(
        timedOut
          ? `Runtime API 请求超时：${url}`
          : `无法连接 Runtime API：${url}`
      );
      error.kind = timedOut ? "timeout" : "network";
      error.url = url;
      error.cause = cause;
      throw error;
    } finally {
      window.clearTimeout(timeoutId);
      if (slowId !== null) window.clearTimeout(slowId);
    }

    let payload = {};
    if (text) {
      try {
        payload = JSON.parse(text);
      } catch (error) {
        payload = { raw: text };
      }
    }

    if (!response.ok) {
      const message = payload?.error || payload?.message || `HTTP ${response.status}`;
      const error = new Error(`${message} (HTTP ${response.status})`);
      error.kind = "http";
      error.status = response.status;
      error.payload = payload;
      error.url = url;
      throw error;
    }
    return payload;
  }

  function planningPreview(path, body, opts = {}, baseUrl) {
    const configured = Number(new URLSearchParams(global.location?.search).get("planTimeoutMs"));
    const defaultTimeoutMs = Number.isInteger(configured) && configured > 0 && configured <= 2_147_483_647
      ? configured
      : DEFAULT_PLAN_TIMEOUT_MS;
    return request(path, {
      method: "POST",
      body,
      baseUrl,
      redirect: baseUrl ? "error" : undefined,
      timeoutMs: opts.timeoutMs ?? defaultTimeoutMs,
      slowHintMs: opts.slowHintMs ?? PLAN_SLOW_HINT_MS,
      onSlow: opts.onSlow,
    });
  }

  // Drafts use the separate Qinglan process. Only the five methods below construct
  // paths and bodies; the local session credential stays in POST JSON.
  async function draftRequest(operation, body, opts) {
    if (!Object.entries(body).every(([key, value]) => key === "turn" || key === "base_revision"
      ? Number.isSafeInteger(value) : typeof value === "string")) {
      throw Object.assign(new Error("草稿请求字段类型无效"), { kind: "draft_request_invalid" });
    }
    const path = `/research/task-drafts/${operation}`;
    if (operation === "preview") return planningPreview(path, body, opts, QINGLAN_PREVIEW_BASE_URL);
    return request(path, {
      method: "POST", body, baseUrl: QINGLAN_PREVIEW_BASE_URL, redirect: "error", cache: "no-store",
    });
  }

  const taskDrafts = {
    open: catalogSha256 => draftRequest("open", { catalog_sha256: catalogSha256 }),
    preview: (sessionId, turn, baseRevision, objective, opts = {}) => draftRequest("preview", {
      session_id: sessionId, turn, base_revision: baseRevision, objective,
    }, opts),
    adopt: (sessionId, baseRevision, proposalId) => draftRequest("adopt", {
      session_id: sessionId, base_revision: baseRevision, proposal_id: proposalId, decision: "adopt_draft",
    }),
    inspect: sessionId => draftRequest("inspect", { session_id: sessionId }),
    close: sessionId => draftRequest("close", { session_id: sessionId }),
  };

  function isLocalSitlRuntime(baseUrl) {
    try {
      const url = new URL(baseUrl);
      return url.protocol === "http:" && ["127.0.0.1", "localhost"].includes(url.hostname)
        && url.pathname.replace(/\/+$/, "") === "/api" && !url.username && !url.password && !url.search && !url.hash;
    } catch (_error) {
      return false;
    }
  }

  async function approveSitlPreview(baseUrl, previewId, operatorId) {
    if (baseUrl !== getConfiguredBaseUrl() || !isLocalSitlRuntime(baseUrl)
      || !/^sitl-preview-[0-9a-f]{32}$/.test(previewId) || typeof operatorId !== "string" || !operatorId.trim()) {
      throw Object.assign(new Error("本机 SITL 预览或人工确认身份无效"), { kind: "sitl_approval_invalid" });
    }
    return request("/plans/execute", {
      baseUrl, method: "POST", redirect: "error",
      body: { preview_id: previewId, operator_id: operatorId.trim(), decision: "approve" },
    });
  }

  global.SwarmRuntimeApi = {
    getConfiguredBaseUrl,
    setConfiguredBaseUrl,
    health: () => request("/health", { timeoutMs: 2500 }),
    checkBackend: (body) => request("/backend/check", { method: "POST", body }),
    smokeTakeoff: (body) => request("/actions/smoke-takeoff", {
      method: "POST",
      body,
      timeoutMs: smokeTakeoffTimeoutMs(body),
    }),
    takeoff: (body) => request("/actions/takeoff", {
      method: "POST",
      body,
      timeoutMs: takeoffTimeoutMs(body),
    }),
    land: (body) => request("/actions/land", {
      method: "POST",
      body,
      timeoutMs: landTimeoutMs(body),
    }),
    planMission: (body, opts) => planningPreview("/planner/plan-mission", body, opts),
    previewQinglanCity: (objective, opts) => planningPreview(
      "/planner/plan-mission", { objective }, opts, QINGLAN_PREVIEW_BASE_URL
    ),
    taskDrafts,
    sitlPlanPreview: (objective, opts) => planningPreview("/plans/preview", { objective }, opts),
    sitlPlanExecution: planId => request(`/plans/execution?plan_id=${encodeURIComponent(planId)}`, { cache: "no-store" }),
    isLocalSitlRuntime,
    approveSitlPreview,
    replayLast: (n = 20) => request(`/replay?n=${encodeURIComponent(n)}`),
    capabilities: () => request("/capabilities"),
    events: (n = 50) => request(`/events?n=${encodeURIComponent(n)}`),
    recentActions: (n = 20) => request(`/actions/recent?n=${encodeURIComponent(n)}`),
    actionLifecycle: (n = 20) => request(`/actions/lifecycle?n=${encodeURIComponent(n)}`),
    actionStatus: (actionId) => request(`/actions/${encodeURIComponent(actionId)}`),
    policyDecisions: (n = 20) => request(`/policy/decisions?n=${encodeURIComponent(n)}`),
    skills: () => request("/skills"),
    vehicles: () => request("/vehicles"),
    telemetryLatest: () => request("/telemetry/latest"),
    snapshot: () => request("/snapshot"),
    vehicleSnapshot: () => request("/vehicle-snapshot"),
    missionProgress: () => request("/mission/progress", { cache: "no-store" }),
    demoState: () => request("/demo/state"),
    demoInject: body => request("/demo/inject", { method: "POST", body }),
    demoClear: body => request("/demo/clear", { method: "POST", body }),
    agentStatus: () => request("/agent/status"),
    simulationStatus: () => request("/simulation/status"),
    smokeTakeoffTimeoutMs,
    takeoffTimeoutMs,
    landTimeoutMs,
  };
})(window);
