"""Runtime HTTP Bridge route handlers.

The functions in this module are a local-dev HTTP bridge, not a second runtime.
They map a fixed REST allowlist to existing uav_runtime components and never
accept arbitrary shell commands from the browser.
"""
from __future__ import annotations

from datetime import datetime, timezone
import os
from pathlib import Path
from threading import Lock
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

from uav_runtime.adapters.px4_sitl_backend import Px4SitlBackend
from uav_runtime.adapters.px4_runtime_adapter import Px4RuntimeActionAdapter
from uav_runtime.agent import executor as plan_execution
from uav_runtime.agent.executor import RealActionExecutor
from uav_runtime.agent.lifecycle import PlanApproval, PlanExecutionController, PlanStatus
from uav_runtime.agent.planner import (
    MissionIntent,
    MissionPlan,
    MissionPlanStep,
    PLAN_BLOCKED,
    PLAN_READY,
    PlanResult,
    TemplateAgentPlanner,
)
from uav_runtime.http.schemas import (
    BackendRequest,
    GotoRequest,
    HoldPositionRequest,
    LandRequest,
    PlanExecuteRequest,
    PlanMissionRequest,
    RequestValidationError,
    ReturnHomeRequest,
    SmokeTakeoffRequest,
    TakeoffRequest,
)
from uav_runtime.http.contracts import (
    capability_to_skill_manifest,
    event_to_action_result_view,
    event_to_envelope,
    event_to_policy_decision_view,
)
from uav_runtime.policy.action_registry import capability_manifest
from uav_runtime.protocol.enums import AuthorityScope, CommandSource
from uav_runtime.protocol.schema import ActionRequest
from uav_runtime.runtime.orchestrator import RuntimeOrchestrator
from uav_runtime.runtime.audit_log import AuditLog
from uav_runtime.runtime.replay import replay_last, replay_recent_unique_actions
from uav_runtime.http.state_store import ActionLifecycleError, RuntimeStateStore
from uav_runtime.http.demo import DemoRehearsal, parse_injection
from uav_runtime.http.intent_resolution import resolve_preview_intent
from uav_runtime.http.local_model_preview import LocalPreviewModel, PREVIEW_PATH
from uav_runtime.http.mission_progress import MissionProgress, configured_coverage, unavailable_progress
from uav_runtime.http.planner_preview import PlanPreviewProvenance, serialize_plan_preview
from uav_runtime.http.preflight import check_preflight, check_peer_isolation
from uav_runtime.http.sitl_mission import ReviewedPlan, SitlFlightGuard, SitlMission
from uav_runtime.http.sitl_proposal import (
    PREVIEW_ID_PREFIX, PREVIEW_PATH as SITL_PREVIEW_PATH, RETURN_SPEED_FIELDS, SitlPlanBlocked, finite_number,
)
from uav_runtime.runtime.vehicle_registry import VehicleHandle, VehicleRegistry, VehicleRegistryError

AUDIT_PATH = os.environ.get("UAV_RUNTIME_AUDIT_PATH", "audit/runtime.audit.jsonl")
PLATFORM_GATEWAY = None
RUNTIME_RUN_ID = None
BRIDGE_VERSION = "0.1"
_DEFAULT_VEHICLE_CONFIG = (
    Path(__file__).resolve().parents[3]
    / "simulation"
    / "px4_gazebo"
    / "config"
    / "three_uav_sitl.json"
)
VEHICLE_REGISTRY = VehicleRegistry.from_json(os.environ.get("UAV_RUNTIME_VEHICLE_CONFIG", _DEFAULT_VEHICLE_CONFIG))
RUNTIME_STATE_STORE = RuntimeStateStore(vehicle_registry=VEHICLE_REGISTRY)
DEMO_REHEARSAL: DemoRehearsal | None = None
SITL_MISSION: SitlMission | None = None
_MISSION_PROGRESS: MissionProgress | None = None
_MISSION_PROGRESS_LOCK = Lock()


def mission_progress() -> dict[str, Any]:
    with _MISSION_PROGRESS_LOCK:
        progress = _MISSION_PROGRESS
    if (progress is not None and progress.simulation_run_id is not None
            and progress.simulation_run_id != RUNTIME_STATE_STORE.active_simulation_run_id()):
        return {**unavailable_progress(), "reason": "simulation_run_changed"}
    return progress.snapshot() if progress is not None else unavailable_progress()


def configure_demo() -> DemoRehearsal | None:
    """Enable the rehearsal only at explicit server startup."""
    global DEMO_REHEARSAL
    if os.environ.get("UAV_RUNTIME_DEMO_ENABLED") != "1":
        return None

    def measured(node_id: str) -> int:
        if node_id == "UAV-02" and PLATFORM_GATEWAY is not None:
            view = PLATFORM_GATEWAY.cached_view()
            snapshot = (view.get("projections") or {}).get("vehicle_snapshot") or {}
            row = next((v for v in snapshot.get("vehicles", []) if v.get("id") == node_id), {})
            return _platform_link_quality(row, fresh=view.get("fresh") is True)
        handle = VEHICLE_REGISTRY.get_vehicle(node_id)
        state = VEHICLE_REGISTRY.refresh_state(handle)
        read = getattr(handle.session, "link_quality", None)
        return read() if callable(read) and state.connected and not state.stale else 0

    def append(event: dict[str, Any]) -> None:
        AuditLog(AUDIT_PATH).append(event)
        RUNTIME_STATE_STORE.record_event(event)

    DEMO_REHEARSAL = DemoRehearsal(
        lambda: [row["node_id"] for row in vehicles()["vehicles"] if row.get("enabled") is True],
        measured, append,
    )
    DEMO_REHEARSAL.start()
    return DEMO_REHEARSAL


def _demo_route(method: str, path: str, body: dict[str, Any]) -> tuple[int, Any]:
    demo = DEMO_REHEARSAL
    if method == "GET" and path == "/api/demo/state":
        return 200, demo.state() if demo else {
            "contract_version": "1.0", "enabled": False, "mode": "LIVE", "overrides": [],
            "held_out": [], "assignments": [], "execution_authorized": False, "flight_command_sent": False,
        }
    if method != "POST" or path not in {"/api/demo/inject", "/api/demo/clear"}:
        return 404, {"error": "not_found"}
    if demo is None:
        return 404, {"error": "demo_disabled"}
    node = body.get("node_id")
    if not isinstance(node, str) or node not in demo.nodes():
        return 400, {"error": "invalid_demo_node"}
    try:
        if path == "/api/demo/clear":
            if set(body) != {"node_id"}:
                raise ValueError("unexpected_demo_field")
            changed = demo.clear(node)
        else:
            changed = demo.inject(node, *parse_injection(body))
    except ValueError as exc:
        return 400, {"error": str(exc)}
    return 200, {**demo.state(), "changed": changed}


def _utc_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat()


def _query_bool(values: dict[str, list[str]], key: str, default: bool = False) -> bool:
    raw = values.get(key, [str(default).lower()])[0]
    return str(raw).strip().lower() in {"1", "true", "yes", "on"}


def _query_int(values: dict[str, list[str]], key: str, default: int, *, minimum: int = 0, maximum: int = 200) -> int:
    try:
        parsed = int(values.get(key, [str(default)])[0])
    except ValueError:
        parsed = default
    return max(minimum, min(parsed, maximum))


def health() -> dict[str, Any]:
    return {"status": "ok", "service": "uav_runtime_http_bridge", "version": BRIDGE_VERSION, "mode": "local_dev"}


def preflight(query: str = "") -> dict[str, Any]:
    values = parse_qs(query, keep_blank_values=True)
    node_ids = values.get("node_id", [])
    if set(values) != {"node_id"} or len(node_ids) != 1 or not node_ids[0].strip():
        raise RequestValidationError("invalid_parameter", "node_id", "Exactly one explicit node_id is required; overrides are forbidden")
    if PLATFORM_GATEWAY is not None and node_ids[0] == "UAV-02":
        try:
            code, result = PLATFORM_GATEWAY.read_preflight()
            if (code != 200 or result.get("node_id") != "UAV-02" or result.get("contract_version") != "1.0"
                    or result.get("execution_authorized") is not False or result.get("flight_command_sent") is not False
                    or not isinstance(result.get("nodes"), dict) or set(result["nodes"]) != {"UAV-02"}
                    or result.get("status") not in {"ready", "not_ready"}):
                raise ValueError("invalid_platform_preflight")
            peers, reasons = check_peer_isolation(VEHICLE_REGISTRY)
            result["nodes"] = {**peers, **result.get("nodes", {})}
            result["reason_codes"] = sorted(set(result.get("reason_codes", []) + reasons))
            if result["reason_codes"]:
                result["status"] = "not_ready"
            result["source"] = "runtime_platform_gateway"
            return result
        except Exception:
            return {"contract_version": "1.0", "preflight_id": f"preflight-{uuid4()}",
                    "node_id": "UAV-02", "timestamp": _utc_now(), "nodes": {},
                    "status": "not_ready", "execution_authorized": False, "flight_command_sent": False,
                    "home_evidence": None, "rtl_destination_evidence": None, "ground_context": None,
                    "reason_codes": ["platform_link_unavailable"], "source": "runtime_platform_gateway"}
    return check_preflight(VEHICLE_REGISTRY, RUNTIME_STATE_STORE, node_ids[0])


def check_backend(payload: dict[str, Any]) -> dict[str, Any]:
    """Bridge /api/backend/check to existing PX4 SITL readiness diagnostics."""
    req = BackendRequest.from_json(payload)
    handle, selection = _resolve_vehicle(req)
    # Establish/reuse the Registry-owned persistent transport.  If the external
    # endpoint is unavailable start_vehicle records a per-node offline reason;
    # the backend diagnostic may then use its strictly temporary closed probe.
    VEHICLE_REGISTRY.start_vehicle(handle.config.node_id)
    cfg = handle.config.to_mavlink_config()
    backend = Px4SitlBackend(cfg, handle.session)
    result = backend.readiness_diagnostic()
    result["backend"] = handle.config.backend
    result["backend_mode"] = handle.config.backend_mode
    result["transport_endpoint"] = cfg.transport_endpoint
    result.update({
        "node_id": handle.config.node_id,
        "resolved_node_id": handle.config.node_id,
        "node_selection": selection,
        "system_id": handle.config.system_id,
        "component_id": handle.config.component_id,
    })
    RUNTIME_STATE_STORE.update_backend_status(result, node_id=handle.config.node_id)
    event = {
        "type": "backend_probe_result", "timestamp": _utc_now(),
        "backend": handle.config.backend, "backend_mode": handle.config.backend_mode,
        "endpoint": cfg.transport_endpoint, "node_id": handle.config.node_id,
        "system_id": handle.config.system_id, "component_id": handle.config.component_id,
        "readiness": result.get("readiness"),
        "connect_probe": result.get("connect_probe"),
    }
    AuditLog(AUDIT_PATH).append(event)
    RUNTIME_STATE_STORE.record_event(event)
    return result


def _resolve_vehicle(req: BackendRequest, *, require_online: bool = False) -> tuple[VehicleHandle, str]:
    return VEHICLE_REGISTRY.resolve_vehicle(
        req.node_id,
        requested_endpoint=req.transport_endpoint or None,
        requested_system_id=req.system_id,
        requested_component_id=req.component_id,
        require_online=require_online,
    )


def _policy_checked_sitl_action(
    req: BackendRequest,
    handle: VehicleHandle,
    *,
    action: str,
    action_id: str | None = None,
    skill_group: str = "flight_core",
) -> tuple[str, dict[str, Any], RuntimeOrchestrator, ActionRequest]:
    cfg = handle.config.to_mavlink_config()
    rt = RuntimeOrchestrator(audit_path=AUDIT_PATH, adapter_name="mavlink", mavlink_backend_config=cfg)
    action_req = ActionRequest(
        action=action,
        params={},
        source=(
            CommandSource.GROUND_STATION
            if req.command_source == "ground_station"
            else CommandSource.SELF_LOCAL
        ),
        scope=AuthorityScope.SELF_ONLY,
        mission_id=f"mission-http-{action}",
        action_type=action,
        skill_group=skill_group,
        target_set=["self"],
        risk_hint=1,
        priority_hint=50,
        requires_confirmation_hint=False,
        node_id=handle.config.node_id,
        backend_mode=handle.config.backend_mode,
        connection_state=handle.runtime_state.connection_status,
        request_id=req.request_id or "",
        action_id=action_id or "",
        trace_id=req.trace_id or "",
        idempotency_key=req.idempotency_key,
    )
    request_event = {
        "type": "action_request", "timestamp": _utc_now(), "node_id": handle.config.node_id,
        "mission_id": action_req.mission_id, "action_type": action,
        "action_id": action_id, "request_id": action_req.request_id,
        "trace_id": req.trace_id, "command_source": req.command_source,
        "backend": handle.config.backend, "backend_mode": handle.config.backend_mode,
        "endpoint": handle.config.endpoint, "system_id": handle.config.system_id,
        "component_id": handle.config.component_id,
        "source": "runtime_http_bridge",
    }
    rt.audit.append(request_event)
    RUNTIME_STATE_STORE.record_event(request_event)
    decision_code, policy_event = rt.evaluate_policy_request(action_req)
    RUNTIME_STATE_STORE.record_policy_decision(policy_event)
    return decision_code, policy_event, rt, action_req


def _request_fingerprint(req: BackendRequest, *, action: str, smoke: bool) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "action": action,
        "node_id": req.node_id,
        "system_id": req.system_id,
        "component_id": req.component_id,
        "command_source": req.command_source,
        "smoke": smoke,
    }
    for name in (
        "altitude_m",
        "auto_land",
        "threshold_ratio",
        "altitude_tolerance_m",
        "stable_duration_ms",
        "command_timeout_ms",
        "observe_timeout_ms",
        "timeout_s",
        "min_progress_m",
        "home_tolerance_m",
        "north_m",
        "east_m",
        "down_m",
        "arrival_tolerance_m",
        "tolerance_m",
        "hold_s",
        "duration_s",
    ):
        if hasattr(req, name):
            fields[name] = getattr(req, name)
    return fields


def _idempotent_response(action: dict[str, Any]) -> dict[str, Any]:
    return {
        **action,
        "idempotent_replay": True,
        "_http_status": 202 if action.get("status") in {"requested", "accepted", "executing"} else 200,
    }


def _finalize_action(
    *,
    action_id: str,
    out: dict[str, Any],
    handle: VehicleHandle,
    rt: RuntimeOrchestrator,
    cfg: Any,
    event_type: str,
) -> dict[str, Any]:
    correlated_ack_evidence = []
    for ack in out.get("ack_evidence") or []:
        correlated_ack_evidence.append({
            **ack,
            "timestamp": ack.get("timestamp") or _utc_now(),
            "action": out.get("action"),
            "action_id": action_id,
            "request_id": out.get("request_id"),
            "trace_id": out.get("trace_id"),
            "node_id": handle.config.node_id,
        })
    out["ack_evidence"] = correlated_ack_evidence
    current = RUNTIME_STATE_STORE.action(action_id)
    if current.get("status") in {"policy_rejected", "succeeded", "failed", "timed_out"}:
        current = RUNTIME_STATE_STORE.attach_terminal_evidence(
            action_id,
            ack_evidence=correlated_ack_evidence,
            completion_evidence=out.get("completion_evidence"),
            completion_state=out.get("completion_state"),
        )
        # A concurrent LAND preemption (or any other terminal transition) is
        # authoritative over a late result from the superseded adapter call.
        out = {**out, **current, "lifecycle_status": current["status"]}
        VEHICLE_REGISTRY.release_action(
            handle.config.node_id,
            action_id,
            error=out.get("failure_reason"),
        )
        for audit_type in (event_type, "action_result"):
            event = _action_audit_event(audit_type, out, cfg, handle.config.node_id)
            rt.audit.append(event)
            RUNTIME_STATE_STORE.record_event(event)
        return out
    failure_reason = str(out.get("failure_reason") or "")
    completion_state = str(out.get("completion_state") or "")
    if out.get("result") == "pass":
        lifecycle_status = "succeeded"
    elif completion_state == "timed_out" or "timeout" in failure_reason:
        lifecycle_status = "timed_out"
    else:
        lifecycle_status = "failed"
    out["status"] = lifecycle_status
    out["lifecycle_status"] = lifecycle_status
    if lifecycle_status != "succeeded" and out.get("code") in {None, "", "px4_sitl_action_failed"}:
        out["code"] = failure_reason or "action_failed"
    RUNTIME_STATE_STORE.finish_action(action_id, out)
    if out.get("autonomous_execution_may_continue") is True:
        VEHICLE_REGISTRY.retain_autonomous_action(
            handle.config.node_id, action_id, str(out.get("action") or ""),
            after_sequence=out.get("autonomous_execution_after_sequence"),
        )
    VEHICLE_REGISTRY.release_action(
        handle.config.node_id,
        action_id,
        error=out.get("failure_reason"),
    )
    for audit_type in (event_type, "action_result"):
        event = _action_audit_event(audit_type, out, cfg, handle.config.node_id)
        rt.audit.append(event)
        RUNTIME_STATE_STORE.record_event(event)
    return out


def _execute_flight_action(
    req: BackendRequest,
    *,
    action: str,
    smoke: bool = False,
    settling_speed_limits: dict[str, float] | None = None,
) -> dict[str, Any]:
    handle, selection = _resolve_vehicle(req, require_online=True)
    cfg = handle.config.to_mavlink_config()
    action_record, created = RUNTIME_STATE_STORE.request_action(
        action,
        backend=handle.config.backend,
        backend_mode=handle.config.backend_mode,
        node_id=handle.config.node_id,
        system_id=handle.config.system_id,
        component_id=handle.config.component_id,
        request_id=req.request_id,
        trace_id=req.trace_id,
        idempotency_key=req.idempotency_key,
        request_fingerprint={**_request_fingerprint(req, action=action, smoke=smoke), **(settling_speed_limits or {})},
        source=req.command_source,
    )
    if not created:
        return _idempotent_response(action_record)
    action_id = str(action_record["action_id"])
    req.request_id = str(action_record["request_id"])
    req.trace_id = str(action_record["trace_id"])
    req.idempotency_key = str(action_record["idempotency_key"])
    identity = {
        "action_id": action_id,
        "request_id": req.request_id,
        "trace_id": req.trace_id,
        "idempotency_key": req.idempotency_key,
        "node_id": handle.config.node_id,
        "resolved_node_id": handle.config.node_id,
        "node_selection": selection,
        "backend": handle.config.backend,
        "backend_mode": handle.config.backend_mode,
        "endpoint": handle.config.endpoint,
        "system_id": handle.config.system_id,
        "component_id": handle.config.component_id,
        "command_source": req.command_source,
    }
    try:
        decision_code, policy_event, rt, action_req = _policy_checked_sitl_action(
            req,
            handle,
            action=action,
            action_id=action_id,
        )
    except Exception as exc:
        failure = {
            **identity,
            "action": action,
            "result": "fail",
            "accepted": False,
            "execution_admitted": False,
            "lifecycle_status": "failed",
            "failure_reason": "policy_evaluation_exception",
            "code": "policy_evaluation_exception",
            "error_class": type(exc).__name__,
            "ack_evidence": [],
            "completion_evidence": None,
        }
        RUNTIME_STATE_STORE.finish_action(action_id, failure)
        RUNTIME_STATE_STORE.record_event(
            _action_audit_event("action_result", failure, cfg, handle.config.node_id)
        )
        raise
    if decision_code != "allow":
        out = {
            **identity,
            "action": action,
            "result": "fail",
            "accepted": False,
            "execution_admitted": False,
            "status": "policy_rejected",
            "lifecycle_status": "policy_rejected",
            "failure_reason": f"policy_{decision_code}",
            "code": f"policy_{decision_code}",
            "policy_decision": policy_event,
            "ack_evidence": [],
            "completion_evidence": None,
        }
        RUNTIME_STATE_STORE.transition_action(action_id, "policy_rejected", **out)
        event = _action_audit_event("action_result", out, cfg, handle.config.node_id)
        rt.audit.append(event)
        RUNTIME_STATE_STORE.record_event(event)
        return out

    RUNTIME_STATE_STORE.transition_action(
        action_id,
        "accepted",
        policy_decision=policy_event,
        execution_admitted=True,
    )
    try:
        admission = VEHICLE_REGISTRY.admit_action(handle.config.node_id, action, action_id)
    except VehicleRegistryError as exc:
        out = {
            **identity,
            "action": action,
            "result": "fail",
            "accepted": False,
            "execution_admitted": False,
            "failure_reason": exc.code,
            "code": exc.code,
            "policy_decision": policy_event,
            "details": exc.details,
            "ack_evidence": [],
            "completion_evidence": None,
            "lifecycle_status": "failed",
        }
        RUNTIME_STATE_STORE.finish_action(action_id, out)
        out["status"] = "failed"
        out["_http_status"] = exc.status
        event = _action_audit_event("action_result", out, cfg, handle.config.node_id)
        rt.audit.append(event)
        RUNTIME_STATE_STORE.record_event(event)
        return out
    preempted_action_id = admission.get("preempted_action_id")
    if preempted_action_id:
        try:
            RUNTIME_STATE_STORE.finish_action(
                str(preempted_action_id),
                {
                    "action": admission.get("preempted_action"),
                    "result": "fail",
                    "failure_reason": "action_preempted_by_land",
                    "code": "action_preempted_by_land",
                    "preempted_by_action_id": action_id,
                    "lifecycle_status": "failed",
                },
            )
            preempted = RUNTIME_STATE_STORE.action(str(preempted_action_id))
        except ActionLifecycleError as exc:
            # Registry admission is the safety authority. An orphaned old lease
            # must not prevent a controlled LAND from continuing.
            RUNTIME_STATE_STORE.record_event({
                "type": "action_preemption_orphan",
                "timestamp": _utc_now(),
                "node_id": handle.config.node_id,
                "action_id": preempted_action_id,
                "preempted_by_action_id": action_id,
                "code": exc.code,
            })
        else:
            event = _action_audit_event(
                "action_preempted",
                preempted,
                cfg,
                handle.config.node_id,
            )
            rt.audit.append(event)
            RUNTIME_STATE_STORE.record_event(event)
    cancel_event = admission["cancel_event"]
    RUNTIME_STATE_STORE.transition_action(action_id, "executing")
    landing_context: tuple[dict[str, Any], dict[str, Any]] | None = None
    goto_calibration: dict[str, Any] | None = None
    execution_cursor: int | None = None
    execution_started = False
    try:
        backend = Px4SitlBackend(cfg, handle.session)
        rt.gateway.register(Px4RuntimeActionAdapter(backend))
        started_event = {
            **_adapter_event("adapter_execution_started", handle, action),
            "action_id": action_id,
            "request_id": req.request_id,
            "trace_id": req.trace_id,
        }
        rt.audit.append(started_event)
        RUNTIME_STATE_STORE.record_event(started_event)
        if action == "takeoff" and smoke:
            assert isinstance(req, SmokeTakeoffRequest)
            action_req.params = {
                "altitude_m": req.altitude_m,
                "auto_land": req.auto_land,
                "command_timeout_ms": req.command_timeout_ms,
                "observe_timeout_ms": req.observe_timeout_ms,
                "threshold_ratio": req.threshold_ratio,
                "_cancel_event": cancel_event,
            }
        elif action == "takeoff":
            assert isinstance(req, TakeoffRequest)
            action_req.params = {
                "altitude_m": req.altitude_m,
                "altitude_tolerance_m": req.altitude_tolerance_m,
                "stable_duration_ms": req.stable_duration_ms,
                "command_timeout_ms": req.command_timeout_ms,
                "observe_timeout_ms": req.observe_timeout_ms,
                "completion_mode": "operational_stable_altitude",
                "_cancel_event": cancel_event,
            }
        elif action == "goto":
            assert isinstance(req, GotoRequest)
            # 取本节点的坐标标定：scene_ned -> 本机 vehicle_local_ned 需要它的平移量。
            calibration, calibration_status = RUNTIME_STATE_STORE.coordinate_calibration(
                handle.config.node_id
            )
            goto_calibration = calibration
            translation = (calibration or {}).get("translation_scene_ned_m")
            if calibration_status != "calibrated" or not isinstance(translation, dict):
                # **拒绝执行，而不是"尽力而为"地飞。** 没有可信平移量时把 scene 坐标
                # 当本机坐标发出去，飞机会飞到偏移量之外的错误位置（UAV-02/03 偏 8 米）。
                # 这里走与策略拒绝相同的返回形状，让上层能明确区分：
                # 不是策略拦的，而是坐标换算依据缺失。
                out = {
                    **identity,
                    "action": action,
                    "result": "fail",
                    "accepted": False,
                    "execution_admitted": False,
                    "status": "rejected",
                    "lifecycle_status": "policy_rejected",
                    "failure_reason": "coordinate_calibration_unavailable",
                    "code": "coordinate_calibration_unavailable",
                    "calibration_status": calibration_status,
                    "policy_decision": policy_event,
                    "ack_evidence": [],
                    "completion_evidence": None,
                }
                RUNTIME_STATE_STORE.transition_action(
                    action_id, "policy_rejected", **out
                )
                VEHICLE_REGISTRY.release_action(handle.config.node_id, action_id)
                reject_event = _action_audit_event(
                    "action_result", out, cfg, handle.config.node_id
                )
                rt.audit.append(reject_event)
                RUNTIME_STATE_STORE.record_event(reject_event)
                return out
            action_req.params = {
                # 目标是 scene_ned；换算由后端的 execute_goto_action 完成，
                # 这里把平移量原样带过去，避免两处各算一遍产生分歧。
                "scene_north_m": req.north_m,
                "scene_east_m": req.east_m,
                "scene_down_m": req.down_m,
                "translation_scene_ned_m": translation,
                "altitude_tolerance_m": req.arrival_tolerance_m,
                "hold_s": req.hold_s,
                "command_timeout_ms": req.command_timeout_ms,
                "observe_timeout_ms": req.observe_timeout_ms,
                "_cancel_event": cancel_event,
                **(settling_speed_limits or {}),
            }
        elif action in ("hold_position", "hold"):
            assert isinstance(req, HoldPositionRequest)
            # HOLD 不需要标定：它的语义是"待在现在这里"，没有坐标换算，
            # 也就没有"用未标定的坐标飞错位置"这个风险。
            action_req.params = {
                "tolerance_m": req.tolerance_m,
                "hold_s": req.hold_s,
                "timeout_s": req.timeout_s,
                "_cancel_event": cancel_event,
            }
        elif action == "return_home":
            assert isinstance(req, ReturnHomeRequest)
            action_req.params = {
                "timeout_s": req.timeout_s,
                "min_progress_m": req.min_progress_m,
                "home_tolerance_m": req.home_tolerance_m,
                "stable_duration_s": req.stable_duration_ms / 1000.0,
                "_cancel_event": cancel_event,
            }
        elif action == "land":
            # Ordinary LAND confirms the stated scene ground, not a named pad.
            landing_context = RUNTIME_STATE_STORE.ground_landing_context(handle.config.node_id)
            calibration, reference = landing_context if landing_context is not None else ({}, {})
            action_req.params = {
                "command_timeout_ms": req.command_timeout_ms,
                "observe_timeout_ms": req.observe_timeout_ms,
                "ground_reference": reference,
                "translation_scene_ned_m": calibration.get("translation_scene_ned_m", {}),
                "_cancel_event": cancel_event,
            }
        else:
            action_req.params = {
                "command_timeout_ms": req.command_timeout_ms,
                "observe_timeout_ms": req.observe_timeout_ms,
                "_cancel_event": cancel_event,
            }
        cursor_getter = getattr(handle.session, "observation_cursor", None)
        execution_cursor = cursor_getter() if callable(cursor_getter) else None
        execution_started = True
        gateway_result = rt.gateway.execute("mavlink", action_req)
        out = dict(gateway_result.get("raw_result") or {
            "action": action,
            "result": "fail",
            "failure_reason": gateway_result.get("code") or "adapter_execution_failed",
            "accepted": False,
            "code": gateway_result.get("code") or "adapter_execution_failed",
            "error_class": gateway_result.get("error_class"),
        })
        out.setdefault("accepted", gateway_result.get("accepted", False))
        out.setdefault("code", gateway_result.get("code"))
        if action in {"land", "return_home"} and gateway_result.get("code") == "adapter_execution_exception":
            out["autonomous_execution_may_continue"] = True
            out["autonomous_execution_after_sequence"] = execution_cursor
        out.update(identity)
        out["execution_admitted"] = True
        out["policy_decision"] = policy_event
        if action == "goto" and out.get("result") == "pass" and goto_calibration:
            try:
                current_calibration, status = RUNTIME_STATE_STORE.coordinate_calibration(handle.config.node_id)
            except (ValueError, VehicleRegistryError):
                current_calibration, status = None, "unavailable"
            if (status == "calibrated" and current_calibration
                    and RUNTIME_STATE_STORE.calibration_matches_action_reference(goto_calibration, current_calibration)):
                out["arrival_calibration"] = {key: goto_calibration.get(key) for key in (
                    "scene_id", "map_version", "calibration_version", "session_position_epoch",
                    "translation_scene_ned_m",
                )}
                out["arrival_calibration"]["simulation_run_id"] = (goto_calibration.get("context") or {}).get("run_id")
                out["arrival_calibration"]["confirmed_calibration_version"] = current_calibration["calibration_version"]
        if action == "land" and out.get("result") == "pass":
            current_context = RUNTIME_STATE_STORE.ground_landing_context(handle.config.node_id)
            if (landing_context is None or current_context is None
                    or not RUNTIME_STATE_STORE.calibration_matches_action_reference(landing_context[0], current_context[0])
                    or current_context[1] != landing_context[1]):
                reason = "ground_reference_unavailable" if landing_context is None else "ground_reference_changed_or_stale"
                out.update(result="fail", accepted=False, failure_reason=reason,
                           code=reason, completion_state="unknown")
            else:
                out["landing_calibration_versions"] = {
                    "used": landing_context[0]["calibration_version"],
                    "confirmed": current_context[0]["calibration_version"],
                }
        result_event = {
            **_adapter_event("adapter_execution_result", handle, action, result=out),
            "action_id": action_id,
            "request_id": req.request_id,
            "trace_id": req.trace_id,
        }
        rt.audit.append(result_event)
        RUNTIME_STATE_STORE.record_event(result_event)
    except Exception as exc:
        out = {
            **identity,
            "action": action,
            "result": "fail",
            "accepted": False,
            "execution_admitted": True,
            "status": "failed",
            "lifecycle_status": "failed",
            "failure_reason": "adapter_execution_exception",
            "code": "adapter_execution_exception",
            "error_class": type(exc).__name__,
            "policy_decision": policy_event,
            "ack_evidence": [],
            "completion_evidence": None,
        }
        if execution_started and action in {"land", "return_home"}:
            out["autonomous_execution_may_continue"] = True
            out["autonomous_execution_after_sequence"] = execution_cursor
            VEHICLE_REGISTRY.retain_autonomous_action(handle.config.node_id, action_id, action,
                                                     after_sequence=out["autonomous_execution_after_sequence"])
        RUNTIME_STATE_STORE.finish_action(action_id, out)
        VEHICLE_REGISTRY.release_action(
            handle.config.node_id,
            action_id,
            error="adapter_execution_exception",
        )
        event = _action_audit_event("action_result", out, cfg, handle.config.node_id)
        rt.audit.append(event)
        RUNTIME_STATE_STORE.record_event(event)
        raise
    return _finalize_action(
        action_id=action_id,
        out=out,
        handle=handle,
        rt=rt,
        cfg=cfg,
        event_type="http_smoke_takeoff" if smoke else f"http_{action}",
    )


def smoke_takeoff(payload: dict[str, Any]) -> dict[str, Any]:
    """Compatibility smoke route; its loose threshold is not operational success."""
    return _execute_flight_action(SmokeTakeoffRequest.from_json(payload), action="takeoff", smoke=True)


def takeoff(payload: dict[str, Any]) -> dict[str, Any]:
    """Operator/Agent takeoff using stable target-altitude completion evidence."""
    return _execute_flight_action(TakeoffRequest.from_json(payload), action="takeoff")


def land(payload: dict[str, Any]) -> dict[str, Any]:
    """Controlled LAND requiring fresh landed-state and disarmed evidence."""
    return _execute_flight_action(LandRequest.from_json(payload), action="land")


def goto(payload: dict[str, Any], *, reviewed_sitl_step: bool = False) -> dict[str, Any]:
    """飞到共享 scene_ned 坐标系下的指定点（OFFBOARD 位置控制）。

    坐标换算与标定校验在 _execute_flight_action 内完成：本端点收到的目标是
    scene_ned，必须减掉标定平移量才是 SET_POSITION_TARGET_LOCAL_NED 需要的
    本机 vehicle_local_ned。
    """
    req = GotoRequest.from_json(payload)
    if not any(key in payload for key in RETURN_SPEED_FIELDS):
        return _execute_flight_action(req, action="goto")
    if not reviewed_sitl_step:
        raise RequestValidationError("invalid_parameter", "max_horizontal_mps",
                                     "Settling limits only apply to a reviewed SITL return step")
    try:
        limits = {name: finite_number(payload.get(name), name) for name in RETURN_SPEED_FIELDS}
        if not (0 < limits["max_horizontal_mps"] <= 0.15 and 0 < limits["max_vertical_mps"] <= 0.10
                and req.hold_s >= 2 and req.arrival_tolerance_m <= 0.30):
            raise SitlPlanBlocked("invalid_return_settling_parameters")
    except SitlPlanBlocked as exc:
        raise RequestValidationError("invalid_parameter", "return_settling", exc.code) from exc
    return _execute_flight_action(req, action="goto", settling_speed_limits=limits)


def hold_position(payload: dict[str, Any]) -> dict[str, Any]:
    """保持当前位置悬停（HOLD），并验证它真的没动。

    不需要标定：HOLD 的语义是"待在现在这里"，没有坐标换算。
    判据是**位置稳定**而不是模式切换成功 —— 飞控接受 LOITER 不等于飞机停住了。
    """
    return _execute_flight_action(
        HoldPositionRequest.from_json(payload), action="hold_position"
    )


def return_home(payload: dict[str, Any]) -> dict[str, Any]:
    """Request RTL only with a validated pad and complete at stable pad arrival."""
    return _execute_flight_action(
        ReturnHomeRequest.from_json(payload), action="return_home"
    )


def plan_mission(
    payload: dict[str, Any], *, preview_model: LocalPreviewModel | None = None,
) -> dict[str, Any]:
    """Versioned plan preview; no execution or adapter is called.

    Explicit template keys keep the legacy path. An omitted/blank key or
    "auto" uses the loaded scene catalog. If enabled, a legal model decision
    drives the read-only preview after the rule admission gate.
    """
    req = PlanMissionRequest.from_json(payload)
    resolution = None
    if req.mission_type.strip() in {"", "auto"}:
        resolution = resolve_preview_intent(
            req.objective, scene_id=VEHICLE_REGISTRY.scene_id, scene=VEHICLE_REGISTRY.scene,
        )
    selection = preview_model.select(req.objective, resolution) if preview_model and resolution else None
    model_resolution = selection.resolution if selection else None
    if model_resolution is not None:
        resolution = model_resolution
    mission_type = resolution.mission_type if resolution is not None else req.mission_type
    if resolution is not None and not resolution.supports_template_outline():
        planned = PlanResult(
            result=PLAN_BLOCKED,
            failure_reason=("intent_not_representable_by_template" if resolution.status == "resolved"
                            else "unsupported_mission_type"),
            plan=None,
            validation_summary={"step_count": 0, "blocked_steps": 0},
            policy_summary={"checked_steps": 0, "denied_steps": 0, "require_confirm_steps": 0},
        )
    else:
        intent = MissionIntent(
            intent_id=f"intent-http-{uuid4().hex[:10]}",
            mission_type=mission_type or "",
            source=req.source,
            objective=req.objective,
            constraints=resolution.bindings() if resolution is not None else {},
            requested_profile=req.profile,
            dry_run=True if resolution is not None else req.dry_run,
        )
        planned = TemplateAgentPlanner().plan(intent)
    result = serialize_plan_preview(planned, PlanPreviewProvenance(
        intent_source=("local_model" if model_resolution is not None
                       else resolution.intent_source if resolution is not None else "explicit"),
        plan_source="template" if planned.plan is not None else "none",
        fallback_reason=selection.fallback_reason if selection is not None else None,
    ))
    if resolution is not None:
        semantic = resolution.to_dict()
        result["intent_resolution"] = semantic
        if result["plan"] is not None:
            # Keep bindings with a saved preview, but never pass them off as
            # parameters or constraints enforced by these generic steps.
            result["plan"]["preview_binding"] = {
                "steps_are_outline": True, "catalog": semantic["catalog"], "bindings": semantic["bindings"],
            }
            result["plan"]["explanation"] += " The steps are a template outline, not a target-specific route."
    RUNTIME_STATE_STORE.record_plan_result(result)
    plan = result.get("plan") or {}
    RUNTIME_STATE_STORE.record_event({
        "type": "agent_plan_created", "timestamp": _utc_now(),
        "plan_id": plan.get("plan_id"), "mission_type": mission_type,
        "status": plan.get("status"), "result": result.get("result"),
    })
    # Response-only diagnostic; raw model text does not enter saved plans/events.
    if selection is not None and selection.attempts:
        result["model_diagnostics"] = selection.diagnostics()
    return result


def sitl_plan_preview(payload: dict[str, Any]) -> dict[str, Any]:
    objective = payload.get("objective")
    if set(payload) != {"objective"} or not isinstance(objective, str) or not 1 <= len(objective.strip()) <= 1000:
        raise RequestValidationError("invalid_parameter", "objective", "Only a non-empty objective (max 1000 chars) is accepted")
    try:
        if SITL_MISSION is None:
            raise SitlPlanBlocked("sitl_mission_not_configured")
        return SITL_MISSION.preview(objective.strip())
    except SitlPlanBlocked as exc:
        return {"contract_version": "1.0", "result": "blocked", "execution_authorized": False,
                "plan_source": "none", "candidate": None, "plan": None, "preview_id": None,
                "snapshot_id": None, "simulation_run_id": None, "approval_expires_in_s": None,
                "failure_reason": exc.code, "detail": exc.detail}


def plan_execution_receipt(query: str) -> tuple[int, dict[str, Any]]:
    values = parse_qs(query, keep_blank_values=True)
    ids = values.get("plan_id", [])
    if set(values) != {"plan_id"} or len(ids) != 1 or not 1 <= len(ids[0]) <= 160:
        raise RequestValidationError("invalid_parameter", "plan_id", "Exactly one plan_id is required")
    receipt = RUNTIME_STATE_STORE.plan_execution_receipt(ids[0])
    if receipt is None:
        return 404, {"error": "plan_execution_not_found", "plan_id": ids[0]}
    return 200, receipt


def _sitl_plan_blocked(exc: SitlPlanBlocked, plan: dict | None = None) -> dict[str, Any]:
    return {"result": "blocked", "failure_reason": exc.code, "detail": exc.detail, "plan": plan,
            "execution_mode": "real", "execution_scope": "sitl", "execution_authorized": False,
            "step_outcomes": []}


def _submit_sitl_review(payload: dict[str, Any], sitl: SitlMission) -> dict[str, Any]:
    preview_id = payload.get("preview_id")
    if (set(payload) != {"preview_id", "operator_id", "decision"} or not isinstance(preview_id, str)
            or not preview_id.startswith(PREVIEW_ID_PREFIX) or len(preview_id) > 64):
        return _sitl_plan_blocked(SitlPlanBlocked("sitl_reviewed_preview_required"))
    review = sitl.reviewed_plan(preview_id)
    if review is None:
        return _sitl_plan_blocked(SitlPlanBlocked("sitl_reviewed_preview_unavailable"))
    req = PlanExecuteRequest.from_json({"plan": review.plan, "operator_id": payload["operator_id"],
                                       "decision": payload["decision"]})
    return _execute_plan_request(req, sitl=sitl, review=review)


def plans_execute(payload: dict[str, Any]) -> dict[str, Any]:
    """Submit a Mission Plan IR for real execution.

    The read-only planner does not call this route. It is an execution
    boundary for an approved Plan IR, not an algorithm or preview endpoint.
    Runtime validates the plan, records the supplied operator decision, and
    sequences the steps. A stated operator identity is not authentication.

    It does **not** invent planning strategy and does not weaken any safety
    check: every step is executed by calling the ordinary action endpoint, so
    the Policy Gate still evaluates it with live context immediately before
    MAVLink.  A step whose action has no endpoint is refused rather than
    skipped, because a step that "succeeds" without doing anything produces a
    completed-looking plan in which nothing happened.

    Failure policy is abort-on-first-failure (operator decision, 2026-09-28):
    the first failed step stops the plan, later steps are left unexecuted, and
    the response names the failing step and the ones that never ran.
    """
    if SITL_MISSION is not None:
        return _submit_sitl_review(payload, SITL_MISSION)
    req = PlanExecuteRequest.from_json(payload)
    if req.plan["plan_id"].startswith(PREVIEW_ID_PREFIX):
        return _sitl_plan_blocked(SitlPlanBlocked("sitl_reviewed_preview_required"))
    return _execute_plan_request(req)


def _execute_plan_request(
    req: PlanExecuteRequest, *, sitl: SitlMission | None = None, review: ReviewedPlan | None = None,
) -> dict[str, Any]:
    metadata = ({"contract_version": "1.0", "execution_scope": "sitl", "simulation_run_id": review.simulation_run_id,
                 "snapshot_id": review.snapshot_id, "simulation_approval_sha256": review.safety_sha256} if review else {})
    if review is not None and "single_vehicle_trial_node_id" in review.plan:
        metadata["single_vehicle_trial_node_id"] = review.plan["single_vehicle_trial_node_id"]
    try:
        prior, created = RUNTIME_STATE_STORE.claim_plan_execution(req.plan["plan_id"], {
            "plan": req.plan, "operator_id": req.operator_id, "decision": req.decision,
        }, metadata=metadata)
    except ActionLifecycleError:
        raise
    except (TypeError, ValueError) as exc:
        raise RequestValidationError("invalid_plan_json", "plan", "plan 必须为有限 JSON") from exc
    if not created:
        return {**prior, "idempotent_replay": True}
    locked = False
    try:
        if sitl is not None and review is not None and req.decision == "approve":
            locked = sitl.execution_lock.acquire(blocking=False)
            if not locked:
                raise SitlPlanBlocked("sitl_mission_busy")
            sitl.recheck(review)
        result = (_plans_execute_once(req, sitl=sitl, review=review)
                  if review is not None else _plans_execute_once(req))
    except SitlPlanBlocked as exc:
        result = _sitl_plan_blocked(exc, req.plan)
    except Exception as exc:
        RUNTIME_STATE_STORE.finish_plan_execution(req.plan["plan_id"], {
            **metadata, "result": "failed", "failure_reason": "plan_execution_exception",
            "error_class": type(exc).__name__, "plan": req.plan,
            "execution_mode": "real", "step_outcomes": [],
        })
        raise
    finally:
        if locked and sitl is not None:
            sitl.execution_lock.release()
    return RUNTIME_STATE_STORE.finish_plan_execution(req.plan["plan_id"], {**metadata, **result})


def _post_reviewed_sitl_step(url: str, body: dict, timeout: float) -> tuple[int, Any]:
    # Trusted in-process dispatch; exactly the same action/lifecycle/Policy
    # handlers, without exposing a way to spoof the internal marker via HTTP.
    return dispatch("POST", urlsplit(url).path, body=body, _reviewed_sitl_step=True)


def _plans_execute_once(
    req: PlanExecuteRequest, *, sitl: SitlMission | None = None, review: ReviewedPlan | None = None,
) -> dict[str, Any]:
    payload_plan = req.plan

    # --- 场景身份核对：在任何一步起飞之前 -------------------------------
    #
    # 坐标只在某个场景里有意义。一份为 A 地图生成的计划若在 B 地图上执行，
    # 就会飞到由错误基准推导出的位置；而这类错误不会在动作层报错 ——
    # 飞机会老老实实飞到那个（错误的）坐标，动作还报 pass。
    #
    # 因此这里在**进入执行器之前**核对一次，并在任何 step 下发前拒绝整份计划。
    # 对照基准取 VEHICLE_REGISTRY.scene_id —— 那是 Runtime 实际加载的场景
    # （由 scenes/<id>/scene.json 决定），不是调用方声明的。
    scene_check = _check_plan_scene_identity(payload_plan)
    if scene_check is not None:
        RUNTIME_STATE_STORE.record_event({
            "type": "agent_plan_rejected_scene_identity",
            "timestamp": _utc_now(),
            "plan_id": payload_plan.get("plan_id"),
            "failure_reason": scene_check["failure_reason"],
            "detail": scene_check["detail"],
        })
        return {
            "result": "blocked",
            "failure_reason": scene_check["failure_reason"],
            "detail": scene_check["detail"],
            "plan": payload_plan,
            "execution_mode": "real",
            "step_outcomes": [],
        }

    # Validate every target before any step: a bad later node cannot permit
    # partial takeoff on an earlier node.
    if req.decision == "approve":
        for raw in payload_plan["steps"]:
            reason = _plan_step_rejection(raw)
            if reason is None:
                continue
            result = {
                "result": "blocked", "failure_reason": reason, "plan": payload_plan,
                "execution_mode": "real", "step_outcomes": [],
                "detail": {"step_id": raw["step_id"], "node_id": raw.get("node_id")},
            }
            RUNTIME_STATE_STORE.record_event({
                "type": "agent_plan_rejected_preflight", "plan_id": payload_plan["plan_id"],
                "failure_reason": reason, "detail": result["detail"], "timestamp": _utc_now(),
            })
            return result

    steps = [
        MissionPlanStep(
            step_id=str(raw["step_id"]),
            action_type=str(raw["action_type"]),
            node_id=str(raw.get("node_id", "") or ""),
            params=dict(raw.get("params") or {}),
            status=str(raw.get("status") or PLAN_READY),
        )
        for raw in payload_plan["steps"]
    ]
    plan = MissionPlan(
        plan_id=str(payload_plan["plan_id"]),
        intent_id=str(payload_plan.get("intent_id") or ""),
        mission_type=str(payload_plan.get("mission_type") or ""),
        steps=steps,
        status=PlanStatus.DRAFT,
        explanation=str(payload_plan.get("explanation") or ""),
        created_at=str(payload_plan.get("created_at") or _utc_now()),
    )

    controller = PlanExecutionController(
        # 用与动作链路同一个审计文件。注意这里**不能**用 rt：RuntimeOrchestrator
        # 是按次为单个动作构造的（见 _policy_checked_sitl_action），不是模块级对象。
        audit=AuditLog(AUDIT_PATH),
        action_executor=RealActionExecutor(api_base=_self_api_base(), plan_id=plan.plan_id,
                                           **({"post": _post_reviewed_sitl_step} if review is not None else {})),
    )
    loaded = controller.load_plan(plan)
    approval = PlanApproval.create(
        plan_id=plan.plan_id,
        operator_id=req.operator_id,
        decision=req.decision,  # type: ignore[arg-type]
        reason="http_plan_execute",
    )
    approved = controller.approve_plan(loaded, approval)

    if req.decision != "approve":
        # 显式拒绝也是合法请求：批准被记录，但不执行任何动作。
        RUNTIME_STATE_STORE.record_event({
            "type": "agent_plan_execution_declined", "timestamp": _utc_now(),
            "plan_id": plan.plan_id, "operator_id": req.operator_id,
        })
        return {
            "result": "declined",
            "failure_reason": "operator_rejected",
            "plan": payload_plan if review is not None else approved.to_dict(),
            "execution_mode": "real",
            "step_outcomes": [],
        }

    # Observe existing execution; this projection never submits an action,
    # changes an outcome, or reads another runner's standalone report.
    global _MISSION_PROGRESS
    coverage, coverage_reason, coverage_polygon = configured_coverage(
        getattr(VEHICLE_REGISTRY, "scene", None), payload_plan["map_version"],
    )
    guard = SitlFlightGuard(sitl, review) if sitl is not None and review is not None else None
    progress = MissionProgress(
        controller.action_executor, approved, scene_id=payload_plan["scene_id"],
        map_version=payload_plan["map_version"],
        coverage=coverage, coverage_reason=coverage_reason, coverage_polygon=coverage_polygon,
        simulation_run_id=review.simulation_run_id if review is not None else None,
        arrival_steps=([step for step in payload_plan["steps"] if step.get("waypoint_role") == "arrival"]
                       if review is not None else None),
        before_step=guard.before if guard is not None else None,
        after_step=guard.after if guard is not None else None,
    )
    controller.action_executor = progress
    with _MISSION_PROGRESS_LOCK:
        RUNTIME_STATE_STORE.bind_plan_run(plan.plan_id, progress.run_id)
        _MISSION_PROGRESS = progress
    try:
        result = controller.execute_plan_real(approved, operator_id=req.operator_id)
    except Exception:
        progress.finish("failed")
        raise
    if review is not None:
        # Preserve the immutable preview identity/waypoint metadata next to
        # controller statuses. Run completion still requires all arrivals.
        result["plan"] = {**payload_plan, **{key: value for key, value in result["plan"].items() if key != "steps"},
                          "steps": [{**source, **current}
                                    for source, current in zip(payload_plan["steps"], result["plan"]["steps"])]}
        if RUNTIME_STATE_STORE.active_simulation_run_id() != review.simulation_run_id:
            result.update(result="failed", failure_reason="simulation_run_changed")
        elif result["result"] == "completed":
            observed = progress.snapshot()
            if observed["waypoints_reached"] != observed["waypoints_total"]:
                result.update(result="failed", failure_reason="mission_arrival_evidence_incomplete")
    progress.finish(result.get("result"))
    if review is not None:
        observed = progress.snapshot()
        result.update({key: observed[key] for key in ("waypoint_arrivals", "waypoints_reached", "waypoints_total")})
    RUNTIME_STATE_STORE.record_event({
        "type": "agent_plan_execution_result", "timestamp": _utc_now(),
        "plan_id": plan.plan_id,
        "run_id": progress.run_id,
        "mission_type": plan.mission_type,
        "operator_id": req.operator_id,
        "result": result.get("result"),
        "failure_reason": result.get("failure_reason"),
        "aborted_at_step": result.get("aborted_at_step"),
        "step_count": len(plan.steps),
    })
    RUNTIME_STATE_STORE.record_plan_result(result)
    return result


def _plan_step_rejection(step: dict[str, Any]) -> str | None:
    node = step.get("node_id", "")
    if not node.strip():
        return "step_target_vehicle_missing"
    try:
        handle = VEHICLE_REGISTRY.get_vehicle(node)
    except VehicleRegistryError as exc:
        return exc.code
    if not handle.config.enabled:
        return "vehicle_disabled"
    action = step["action_type"].strip().lower()
    try:
        plan_execution.RealActionExecutor._require_endpoint(action)
    except plan_execution.StepExecutionRefused as exc:
        return exc.code
    if action == "goto":
        _, status = RUNTIME_STATE_STORE.coordinate_calibration(node)
        if status != "calibrated":
            return "coordinate_calibration_unavailable"
        params = step.get("params", {})
        if any(type(params.get(axis)) not in (int, float) for axis in ("north_m", "east_m", "down_m")):
            return "goto_coordinates_required"
        try:
            GotoRequest.from_json({"node_id": node, **params})
        except (RequestValidationError, OverflowError):
            return "invalid_goto_parameters"
    return None


def _check_plan_scene_identity(plan: dict[str, Any]) -> dict[str, Any] | None:
    """核对计划声明的场景身份与 Runtime 的活动场景。

    Returns:
        ``None`` 表示一致、可以执行；否则返回含 ``failure_reason`` 与 ``detail``
        的字典，调用方据此拒绝整份计划。

    为什么必须在这里挡下：坐标只在某个场景里有意义。一份为 A 地图生成的计划
    若在 B 地图上执行，飞机会飞到由错误基准推导出的位置，**而且动作层不会报错** ——
    它会老老实实飞到那个错误坐标并报 pass。这类"看起来成功"的错误正是本项目
    反复想避免的。

    对照基准是 ``VEHICLE_REGISTRY.scene_id``：那是 Runtime 实际加载的场景
    （由 ``scenarios/<id>/scene.json`` 决定），不是调用方声明的。
    """
    active_scene = str(getattr(VEHICLE_REGISTRY, "scene_id", "") or "")
    if not active_scene:
        # Runtime 自己都不知道在用哪张地图 —— 无法核对就不能执行。
        return {
            "failure_reason": "scene_identity_unavailable",
            "detail": {"reason": "runtime_active_scene_id_missing"},
        }

    if str(plan.get("scene_id")) != active_scene:
        return {
            "failure_reason": "scene_id_mismatch",
            "detail": {
                "plan_scene_id": plan.get("scene_id"),
                "active_scene_id": active_scene,
            },
        }

    # map_version 以当前节点的标定为准（它是坐标换算实际依据的那份地图版本）。
    # 没有可用标定不冒充版本不匹配；计划预检和 GOTO 路由另行拒绝。
    node_ids = {str(step.get("node_id") or "") for step in plan.get("steps", [])}
    node_ids.discard("")
    for node_id in sorted(node_ids):
        calibration, status = RUNTIME_STATE_STORE.coordinate_calibration(node_id)
        if status != "calibrated" or not isinstance(calibration, dict):
            continue
        calibrated_map = str(calibration.get("map_version") or "")
        if calibrated_map and str(plan.get("map_version")) != calibrated_map:
            return {
                "failure_reason": "map_version_mismatch",
                "detail": {
                    "plan_map_version": plan.get("map_version"),
                    "active_map_version": calibrated_map,
                    "node_id": node_id,
                },
            }

    return None


def _self_api_base() -> str:
    """Runtime 自己的 HTTP 基地址（执行器用它调用本进程的动作端点）。

    走本机回环，不对外开放。之所以这样绕一圈而不是直接调后端，是为了让每一步
    都经过与外部调用完全相同的路径 —— 包括 Policy Gate、动作租约、审计。
    """
    return f"http://127.0.0.1:{os.environ.get('UAV_RUNTIME_HTTP_PORT', '8765')}/api"


def simulation_runtime_telemetry(query: str = "") -> tuple[int, dict[str, Any]]:
    """Dedicated health evidence, deliberately distinct from UI telemetry/latest."""
    if query:
        return 400, {"error": "invalid_query", "flight_command_sent": False}
    if not isinstance(RUNTIME_RUN_ID, str) or not RUNTIME_RUN_ID.strip():
        return 503, {"error": "runtime_run_id_required", "flight_command_sent": False}
    from uav_runtime.http.telemetry_evidence import local_evidence, remote_evidence
    evidence = local_evidence(VEHICLE_REGISTRY, RUNTIME_RUN_ID)
    if PLATFORM_GATEWAY is not None:
        evidence["vehicles"] = [row for row in evidence["vehicles"] if row["node_id"] != "UAV-02"]
        evidence["vehicles"].append(remote_evidence(PLATFORM_GATEWAY.cached_view(),
                                                  scene_id=VEHICLE_REGISTRY.scene_id, run_id=RUNTIME_RUN_ID))
    evidence["vehicles"].sort(key=lambda row: row["node_id"])
    return 200, evidence


def telemetry_latest(query: str = "") -> dict[str, Any]:
    """Return a cached telemetry snapshot without opening a MAVLink session."""
    node_id = parse_qs(query, keep_blank_values=True).get("node_id", [None])[0] or None
    if PLATFORM_GATEWAY is not None and node_id == "UAV-02":
        from uav_runtime.platform.view import merge_projection
        view = PLATFORM_GATEWAY.cached_view()
        local = {"version": "1.0", "status": "unavailable", "fresh": False, "age_ms": None,
                 "stale_after_ms": 3000, "backend": None, "backend_mode": None, "endpoint": None,
                 "reason": "platform_view_unavailable", "source": "runtime_platform_gateway"}
        local.update((view.get("projections") or {}).get("telemetry") or {})
        local.update({"timestamp": _utc_now(), "nodes": []})
        return merge_projection(local, view, "telemetry")
    local = RUNTIME_STATE_STORE.telemetry_latest(node_id=node_id)
    return _merge_platform_view(local, "telemetry") if node_id is None else local


def vehicles() -> dict[str, Any]:
    """List registered nodes; reading registry state cannot execute commands."""
    return _merge_platform_view({"version": "1.0", "timestamp": _utc_now(), "scene_id": VEHICLE_REGISTRY.scene_id,
            "vehicles": VEHICLE_REGISTRY.vehicle_rows(), "source": "vehicle_registry"}, "vehicles")


def runtime_snapshot() -> dict[str, Any]:
    """Return the non-blocking console snapshot assembled from owned state."""
    snapshot = _merge_platform_view(RUNTIME_STATE_STORE.runtime_snapshot(), "runtime_snapshot")
    if PLATFORM_GATEWAY is not None:
        snapshot["simulation_status"] = simulation_status()
    return snapshot


def vehicle_snapshot() -> dict[str, Any]:
    """Return the Cesium vehicle feed projection from cached telemetry only."""
    snapshot = _merge_platform_view(RUNTIME_STATE_STORE.vehicle_snapshot(), "vehicle_snapshot")
    active_run = RUNTIME_STATE_STORE.active_simulation_run_id() if PLATFORM_GATEWAY is not None else None
    overrides = ({row["node_id"]: row for row in DEMO_REHEARSAL.state()["overrides"]}
                 if DEMO_REHEARSAL is not None else {})
    # merge_projection copies local and remote vehicle rows. Never write an
    # override into the platform cache or into the measured value.
    for vehicle in snapshot["vehicles"]:
        if PLATFORM_GATEWAY is not None and vehicle["id"] == "UAV-02":
            if active_run is not None:
                from uav_runtime.platform.view import require_calibration_run
                require_calibration_run(vehicle, active_run)
            score = _platform_link_quality(vehicle, fresh=snapshot["platform_view"].get("fresh") is True)
            vehicle.update(link_quality=score, link_quality_measured=score, link_quality_mode="LIVE")
        if override := overrides.get(vehicle["id"]):
            vehicle.update(link_quality=override["value"], link_quality_mode="DEMO")
    return snapshot


def _platform_link_quality(vehicle: dict[str, Any], *, fresh: bool) -> int:
    value = vehicle.get("link_quality_measured")
    if (fresh and vehicle.get("connected") is True and (vehicle.get("telemetry") or {}).get("stale") is False
            and vehicle.get("link_quality_mode") == "LIVE" and type(value) is int and 0 <= value <= 100):
        return value
    return 0


def _merge_platform_view(local, key):
    if PLATFORM_GATEWAY is None:
        return local
    from uav_runtime.platform.view import merge_projection
    return merge_projection(local, PLATFORM_GATEWAY.cached_view(), key)


def agent_status() -> dict[str, Any]:
    """Describe the real deterministic Template Planner and stored plans."""
    return RUNTIME_STATE_STORE.agent_status()


def simulation_status() -> dict[str, Any]:
    """Report Gazebo as unknown until independent simulator evidence exists."""
    status = RUNTIME_STATE_STORE.simulation_status()
    if PLATFORM_GATEWAY is not None:
        rows = vehicles()["vehicles"]
        enabled = [row for row in rows if row.get("enabled", True)]
        connected = [row for row in enabled if row.get("connected") and not row.get("stale", True)]
        status.update({"total_registered_nodes": len(rows), "total_enabled_nodes": len(enabled),
                       "connected_nodes": len(connected), "stale_nodes": sum(bool(r.get("stale", True)) for r in enabled),
                       "offline_nodes": len(enabled) - len(connected), "any_px4_connected": bool(connected),
                       "all_enabled_px4_connected": bool(enabled) and len(connected) == len(enabled),
                       "px4_sitl_connected": bool(connected)})
        if status.get("evidence_fresh"):
            model_rows = {str(row.get("node_id")): row for row in status.get("models", []) if isinstance(row, dict)}
            world = status.get("world")
            ready = (status.get("clock_advancing") is True and isinstance(world, dict) and world.get("status") == "ready"
                     and bool(enabled) and all(model_rows.get(row["node_id"], {}).get("status") == "ready" for row in enabled))
            status.update({"status": "ready" if ready else "degraded", "gazebo_probe_status": "ready" if ready else "degraded",
                           "reason": None if ready else "simulation_evidence_incomplete"})
    return status


def publish_simulation_evidence(payload: dict[str, Any]) -> dict[str, Any]:
    """Accept Simulation-owned integrated health evidence; never infer it from PX4."""
    try:
        evidence = RUNTIME_STATE_STORE.update_simulation_evidence(payload)
    except (TypeError, ValueError) as exc:
        raise RequestValidationError(
            "invalid_simulation_evidence",
            "body",
            str(exc),
        ) from exc
    return {"accepted": True, "evidence": evidence, "status": RUNTIME_STATE_STORE.simulation_status()}


def publish_coordinate_calibration(payload: dict[str, Any]) -> dict[str, Any]:
    """Accept Simulation-produced local-origin calibration for Runtime fusion."""
    try:
        calibration = RUNTIME_STATE_STORE.update_coordinate_calibration(payload)
    except VehicleRegistryError:
        raise
    except (TypeError, ValueError) as exc:
        raise RequestValidationError(
            "invalid_coordinate_calibration",
            "body",
            str(exc),
        ) from exc
    return {"accepted": True, "calibration": calibration}


def action_status(action_id: str) -> dict[str, Any]:
    return RUNTIME_STATE_STORE.action(action_id)


def action_lifecycle_recent(query: str = "") -> list[dict[str, Any]]:
    values = parse_qs(query, keep_blank_values=True)
    return RUNTIME_STATE_STORE.recent_actions(limit=_query_int(values, "n", 20))


def capabilities(query: str = "") -> dict[str, Any]:
    """Return capability manifest rows; dangerous actions are hidden by default."""
    values = parse_qs(query, keep_blank_values=True)
    domain = values.get("domain", [None])[0] or None
    adapter = values.get("adapter", [None])[0] or None
    return {
        "capabilities": capability_manifest(
            domain=domain,  # type: ignore[arg-type]
            adapter=adapter,
            fallback_only=_query_bool(values, "fallback_only", False),
            include_dangerous=_query_bool(values, "include_dangerous", False),
        )
    }


def replay(query: str = "") -> list[dict[str, Any]]:
    values = parse_qs(query, keep_blank_values=True)
    return replay_last(AUDIT_PATH, n=_query_int(values, "n", 20))


def events(query: str = "") -> list[dict[str, Any]]:
    """Read-only console event stream derived from audit/replay JSONL.

    This route normalizes old audit rows into EventEnvelope so the frontend can
    render a timeline without knowing every historical event shape.
    """
    values = parse_qs(query, keep_blank_values=True)
    n = _query_int(values, "n", 50)
    raw_events = replay_last(AUDIT_PATH, n=n)
    return [event_to_envelope(event, index=i).to_dict() for i, event in enumerate(raw_events)]


def actions_recent(query: str = "") -> list[dict[str, Any]]:
    """Read-only recent action views derived from audit/replay events."""
    values = parse_qs(query, keep_blank_values=True)
    n = _query_int(values, "n", 20)
    events = replay_recent_unique_actions(AUDIT_PATH, n, is_action_result=_is_action_result_event)
    return [event_to_action_result_view(event, index=i).to_dict() for i, event in enumerate(events)]


def policy_decisions(query: str = "") -> list[dict[str, Any]]:
    """Read-only PolicyDecisionView list derived from policy audit events."""
    values = parse_qs(query, keep_blank_values=True)
    n = _query_int(values, "n", 20)
    raw_events = replay_last(AUDIT_PATH, n=max(n * 5, n))
    policy_events = [event for event in raw_events if str(event.get("type") or event.get("event_type")) == "policy_decision_event"]
    return [event_to_policy_decision_view(event, index=i).to_dict() for i, event in enumerate(policy_events[-n:])]


def skills(query: str = "") -> dict[str, Any]:
    """Return console SkillManifest projections; this is not execution authorization."""
    values = parse_qs(query, keep_blank_values=True)
    domain = values.get("domain", [None])[0] or None
    adapter = values.get("adapter", [None])[0] or None
    rows = capability_manifest(
        domain=domain,  # type: ignore[arg-type]
        adapter=adapter,
        fallback_only=_query_bool(values, "fallback_only", False),
        include_dangerous=_query_bool(values, "include_dangerous", False),
    )
    return {"skills": [capability_to_skill_manifest(row).to_dict() for row in rows]}


def _is_action_result_event(event: dict[str, Any]) -> bool:
    event_type = str(event.get("type") or event.get("event_type") or "")
    if event_type in {"action_result", "adapter_execution_result", "px4_sitl_smoke_takeoff", "http_smoke_takeoff", "http_land"}:
        return True
    return any(key in event for key in ("arm_ack", "takeoff_ack", "land_ack", "altitude_observation"))


def dispatch(
    method: str, path: str, *, body: dict[str, Any] | None = None, query: str = "",
    preview_model: LocalPreviewModel | None = None, _reviewed_sitl_step: bool = False,
) -> tuple[int, Any]:
    """Dispatch a fixed HTTP allowlist; no route maps to arbitrary commands."""
    normalized = path.rstrip("/") or "/"
    payload = body or {}
    if (SITL_MISSION is not None and method == "POST" and normalized.startswith("/api/actions/")
            and normalized != "/api/actions/land" and not _reviewed_sitl_step):
        return 403, {"error": "sitl_reviewed_preview_required", "execution_authorized": False}
    try:
        return _dispatch_known(method, normalized, path=path, payload=payload, query=query,
                               preview_model=preview_model, reviewed_sitl_step=_reviewed_sitl_step)
    except VehicleRegistryError as exc:
        return exc.status, {"version": "1.0", "timestamp": _utc_now(), **exc.to_dict(), "source": "vehicle_registry"}
    except ActionLifecycleError as exc:
        return exc.status, {"version": "1.1", "timestamp": _utc_now(), **exc.to_dict(), "source": "runtime_state_store"}
    except RequestValidationError as exc:
        return 400, {"version": "1.0", "timestamp": _utc_now(), **exc.to_dict(), "source": "runtime_http_bridge",
                     **({"execution_authorized": False} if normalized == SITL_PREVIEW_PATH else {})}


def _dispatch_known(
    method: str, normalized: str, *, path: str, payload: dict[str, Any], query: str,
    preview_model: LocalPreviewModel | None = None,
    reviewed_sitl_step: bool = False,
) -> tuple[int, Any]:
    if method == "GET" and normalized == "/api/mission/progress":
        return 200, mission_progress()
    if method == "GET" and normalized == "/api/plans/execution":
        return plan_execution_receipt(query)
    if method == "POST" and normalized == SITL_PREVIEW_PATH:
        return 200, sitl_plan_preview(payload)
    if normalized.startswith("/api/demo/"):
        return _demo_route(method, normalized, payload)
    if normalized.startswith("/api/platform/"):
        from uav_runtime.platform.contract import PlatformError
        if PLATFORM_GATEWAY is None:
            return 503, {"error": "platform_not_configured"}
        try:
            return PLATFORM_GATEWAY.relay(method, normalized, payload, query)
        except PlatformError as exc:
            return exc.status, {"error": exc.code}
        except Exception:
            return 503, {"error": "platform_link_unavailable", "observation_status": "unknown"}
    if method == "GET" and normalized == "/api/health":
        return 200, health()
    if method == "GET" and normalized == "/api/preflight":
        return 200, preflight(query)
    if method == "POST" and normalized == "/api/backend/check":
        return 200, check_backend(payload)
    if method == "POST" and normalized == "/api/actions/smoke-takeoff":
        result = smoke_takeoff(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/actions/takeoff":
        result = takeoff(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/actions/land":
        result = land(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/actions/goto":
        result = goto(payload, reviewed_sitl_step=True) if reviewed_sitl_step else goto(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/actions/hold-position":
        result = hold_position(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/actions/return-home":
        result = return_home(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/plans/execute":
        result = plans_execute(payload)
        return int(result.pop("_http_status", 200)), result
    if method == "POST" and normalized == "/api/simulation/evidence":
        result = publish_simulation_evidence(payload)
        if PLATFORM_GATEWAY is not None:
            try:
                code, _ = PLATFORM_GATEWAY.publish_diagnostic(normalized, payload)
                result["platform_publication"] = {"http_status": code}
            except Exception:
                result["platform_publication"] = {"error": "platform_link_unavailable"}
        return 200, result
    if method == "POST" and normalized == "/api/coordinates/calibration":
        if PLATFORM_GATEWAY is not None and payload.get("node_id") == "UAV-02":
            try:
                RUNTIME_STATE_STORE.check_coordinate_calibration_run(payload)
            except ValueError as exc:
                raise RequestValidationError("invalid_coordinate_calibration", "body", str(exc)) from exc
            try:
                return PLATFORM_GATEWAY.publish_diagnostic(normalized, payload)
            except Exception:
                return 503, {"error": "platform_link_unavailable"}
        return 200, publish_coordinate_calibration(payload)
    if method == "POST" and normalized == PREVIEW_PATH:
        return 200, plan_mission(payload, preview_model=preview_model)
    if method == "GET" and normalized == "/api/replay":
        return 200, replay(query)
    if method == "GET" and normalized == "/api/capabilities":
        return 200, capabilities(query)
    if method == "GET" and normalized == "/api/events":
        return 200, events(query)
    if method == "GET" and normalized == "/api/actions/recent":
        return 200, actions_recent(query)
    if method == "GET" and normalized == "/api/actions/lifecycle":
        return 200, action_lifecycle_recent(query)
    if method == "GET" and normalized.startswith("/api/actions/"):
        return 200, action_status(normalized.rsplit("/", 1)[-1])
    if method == "GET" and normalized == "/api/policy/decisions":
        return 200, policy_decisions(query)
    if method == "GET" and normalized == "/api/skills":
        return 200, skills(query)
    if method == "GET" and normalized == "/api/telemetry/latest":
        return 200, telemetry_latest(query)
    if method == "GET" and normalized == "/api/simulation/runtime-telemetry":
        return simulation_runtime_telemetry(query)
    if method == "GET" and normalized == "/api/vehicles":
        return 200, vehicles()
    if method == "GET" and normalized == "/api/snapshot":
        return 200, runtime_snapshot()
    if method == "GET" and normalized == "/api/vehicle-snapshot":
        return 200, vehicle_snapshot()
    if method == "GET" and normalized == "/api/agent/status":
        return 200, agent_status()
    if method == "GET" and normalized == "/api/simulation/status":
        return 200, simulation_status()
    return 404, {"error": "not_found", "path": path, "method": method}


def _action_audit_event(event_type: str, out: dict[str, Any], cfg: Any, node_id: str) -> dict[str, Any]:
    return {
        "type": event_type,
        "timestamp": _utc_now(),
        "action_id": out.get("action_id"),
        "request_id": out.get("request_id"),
        "trace_id": out.get("trace_id"),
        "idempotency_key": out.get("idempotency_key"),
        "action": out.get("action"),
        "node_id": node_id,
        "backend": out.get("backend", "px4_sitl"),
        "backend_mode": out.get("backend_mode", cfg.backend_mode),
        "endpoint": out.get("endpoint", cfg.transport_endpoint),
        "system_id": out.get("system_id", cfg.target_system),
        "component_id": out.get("component_id", cfg.target_component),
        "resolved_node_id": out.get("resolved_node_id", node_id),
        "node_selection": out.get("node_selection"),
        "policy_decision": out.get("policy_decision"),
        "ack": {"arm_ack": out.get("arm_ack"), "takeoff_ack": out.get("takeoff_ack"), "land_ack": out.get("land_ack")},
        "altitude_observation": out.get("altitude_observation"),
        "ack_evidence": out.get("ack_evidence"),
        "completion_evidence": out.get("completion_evidence"),
        "completion_state": out.get("completion_state"),
        "completion_timeout_detail": out.get("completion_timeout_detail"),
        "max_altitude_m": out.get("max_altitude_m"),
        "threshold_reached": out.get("threshold_reached"),
        "result": out.get("result"),
        "failure_reason": out.get("failure_reason"),
        "accepted": out.get("accepted"), "status": out.get("status"),
        "code": out.get("code"), "error_class": out.get("error_class"),
    }


def _adapter_event(
    event_type: str,
    handle: VehicleHandle,
    action_type: str,
    *,
    result: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Build node-specific adapter audit without granting execution authority."""
    return {
        "type": event_type,
        "timestamp": _utc_now(),
        "node_id": handle.config.node_id,
        "action_type": action_type,
        "adapter": "mavlink",
        "backend": handle.config.backend,
        "backend_mode": handle.config.backend_mode,
        "endpoint": handle.config.endpoint,
        "system_id": handle.config.system_id,
        "component_id": handle.config.component_id,
        "result": result.get("result") if result else None,
        "failure_reason": result.get("failure_reason") if result else None,
        "accepted": result.get("accepted") if result else None,
        "status": result.get("status") if result else None,
        "code": result.get("code") if result else None,
        "error_class": result.get("error_class") if result else None,
    }
