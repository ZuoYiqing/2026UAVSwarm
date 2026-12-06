"""Thread-safe, read-only state projection for the local Runtime HTTP bridge.

The store owns cached observations and planning state; it never opens MAVLink,
sends commands, probes Gazebo, or grants execution authority.  HTTP handlers can
therefore poll it frequently without contending for a UDP receive socket.
"""
from __future__ import annotations

import copy
from dataclasses import dataclass
import hashlib
import json
import math
import threading
import time
from datetime import datetime, timezone
from typing import Any, Callable
from uuid import uuid4

from uav_runtime.adapters.px4_telemetry import Px4TelemetrySnapshot, snapshot_to_dict
from uav_runtime.http.contracts import event_to_envelope, event_to_policy_decision_view
from uav_runtime.runtime.vehicle_registry import VehicleRegistry


ACTION_LIFECYCLE_STATUSES = (
    "requested",
    "policy_rejected",
    "accepted",
    "executing",
    "succeeded",
    "failed",
    "timed_out",
)
ACTIVE_ACTION_STATUSES = {"requested", "accepted", "executing", "running"}
TERMINAL_ACTION_STATUSES = {"policy_rejected", "succeeded", "failed", "timed_out"}
_CALIBRATION_GEOMETRY_FIELDS = (
    "contract_version", "transform_version", "node_id", "scene_id", "map_version", "world_sha256",
    "status", "local_origin_id", "origin_continuity", "axis_alignment", "scene_origin", "altitude_reference",
    "session_position_epoch", "translation_scene_ned_m", "evidence_source", "context",
)
_SIMULATION_CALIBRATION_SOURCES = {
    "gazebo_pose_and_px4_local_position", "gazebo_pose_and_px4_uorb_vehicle_local_position",
}

_MAX_CALIBRATION_TTL_MS = 60000
_TRIAL_CALIBRATION_TTL_MS = 300000
SINGLE_TRIAL_CALIBRATION_SCOPE = "sitl_uav01_round2"
THREE_SERIAL_CALIBRATION_SCOPE = "sitl_three_serial_v1"
_ORIGIN_KEYS = ("ref_timestamp", "ref_lat", "ref_lon", "ref_alt", "xy_reset_counter", "z_reset_counter")


@dataclass(frozen=True)
class SitlTrialCalibrationScope:
    run_id: str
    scene_id: str
    map_version: str
    world_sha256: str
    approval_sha256: str
    authorization_scope: str = SINGLE_TRIAL_CALIBRATION_SCOPE


@dataclass(frozen=True)
class _CalibrationRevocation:
    source_time: float
    origin_ids: frozenset[str]


@dataclass(frozen=True)
class _CalibrationValidity:
    segment_id: int
    started_at: str
    source_time: float
    deadline: float


class ActionLifecycleError(ValueError):
    def __init__(self, code: str, *, status: int = 409, details: dict[str, Any] | None = None) -> None:
        super().__init__(code)
        self.code = code
        self.status = status
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {"error": self.code, "message": self.code, "field": None, "details": self.details}


def utc_now() -> str:
    return datetime.now(tz=timezone.utc).isoformat().replace("+00:00", "Z")


def finite_json(value: Any) -> Any:
    """Deep-copy a value while replacing non-finite floats with JSON null."""
    if isinstance(value, float):
        return value if math.isfinite(value) else None
    if isinstance(value, dict):
        return {str(key): finite_json(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [finite_json(item) for item in value]
    return copy.deepcopy(value)


def without_none(value: Any) -> Any:
    """Remove unavailable optional fields from strict external feed objects."""
    if isinstance(value, dict):
        return {key: without_none(item) for key, item in value.items() if item is not None}
    if isinstance(value, list):
        return [without_none(item) for item in value]
    return value


def _explicit_run_id(value: object) -> str | None:
    return value if isinstance(value, str) and value.strip() else None


def _calibration_run_id(evidence: dict[str, Any]) -> str | None:
    context = evidence.get("context")
    return _explicit_run_id(context.get("run_id")) if isinstance(context, dict) else None


def _same_calibration_geometry(first: dict[str, Any], second: dict[str, Any]) -> bool:
    # No distance tolerance: an updated estimate is not a lifetime renewal.
    return all(first.get(key) == second.get(key) for key in _CALIBRATION_GEOMETRY_FIELDS)


def vehicle_type_name(mav_type: Any) -> str:
    """Map MAV_TYPE values into the stable Cesium vehicle type vocabulary."""
    try:
        value = int(mav_type)
    except (TypeError, ValueError):
        return "unknown"
    if value in {2, 3, 4, 13, 14, 15, 29, 35}:
        return "multirotor"
    if value == 1:
        return "fixed_wing"
    if value in {19, 20, 21, 22}:
        return "vtol"
    if value == 10:
        return "ugv"
    if value == 11:
        return "usv"
    if value == 12:
        return "uuv"
    return "unknown"


class RuntimeStateStore:
    """In-memory source of truth for non-blocking console status reads.

    Cached telemetry is observational only.  Plan storage tracks the deterministic
    Template Planner and lifecycle state, but does not make a plan executable.
    """

    def __init__(
        self,
        *,
        stale_after_ms: int = 2000,
        backend: str = "px4_sitl",
        backend_mode: str = "sitl",
        telemetry_endpoint: str = "udpin:127.0.0.1:14540",
        clock: Callable[[], float] = time.time,
        monotonic: Callable[[], float] = time.monotonic,
        vehicle_registry: VehicleRegistry | None = None,
    ) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        self._monotonic = monotonic
        self._started_monotonic = monotonic()
        self.vehicle_registry = vehicle_registry
        self.stale_after_ms = int(stale_after_ms)
        self.backend = backend
        self.backend_mode = backend_mode
        self.telemetry_endpoint = telemetry_endpoint
        self._telemetry: dict[str, Any] | None = None
        self._telemetry_received_at: float | None = None
        self._telemetry_reason = "telemetry_not_started"
        self._collector_running = False
        self._backend_status: dict[str, Any] = {
            "backend": backend,
            "backend_mode": backend_mode,
            "endpoint": telemetry_endpoint,
            "readiness": "unknown",
            "connect_probe_code": None,
            "connected": False,
            "last_probe_at": None,
        }
        self._backend_status_by_node: dict[str, dict[str, Any]] = {}
        self._latest_plan: dict[str, Any] | None = None
        self._plans: dict[str, dict[str, Any]] = {}
        self._plan_executions: dict[str, dict[str, Any]] = {}
        self._recent_events: list[dict[str, Any]] = []
        self._recent_policy: list[dict[str, Any]] = []
        self._actions: list[dict[str, Any]] = []
        self._action_by_id: dict[str, dict[str, Any]] = {}
        self._idempotency_index: dict[str, tuple[str, str]] = {}
        self._simulation_evidence: dict[str, Any] | None = None
        self._simulation_evidence_received_at: float | None = None
        self._active_simulation_run: str | None = None
        self._simulation_run_sample_time: float | None = None
        self._retired_simulation_runs: set[str] = set()
        self._ground_reference_binding: dict[str, Any] | None = None
        self._coordinate_calibrations: dict[str, dict[str, Any]] = {}
        self._trial_calibration_scope: SitlTrialCalibrationScope | None = None
        self._trial_calibration_sessions: dict[str, tuple[Any, float | None]] = {}
        self._calibration_revocations: dict[str, _CalibrationRevocation] = {}
        self._calibration_validity: dict[str, _CalibrationValidity] = {}
        self._calibration_segment_id = 0
        self._calibration_geometry_generation = 0
        self._landing_sites: dict[str, dict[str, Any]] = {}

    def claim_plan_execution(self, plan_id: str, fingerprint: dict[str, Any], *,
                             metadata: dict[str, Any] | None = None) -> tuple[dict[str, Any], bool]:
        """Process-local duplicate suppression; never authorizes or resumes a flight."""
        encoded = json.dumps(fingerprint, sort_keys=True, ensure_ascii=False, allow_nan=False)
        with self._lock:
            prior = self._plan_executions.get(plan_id)
            if prior is not None:
                if prior["fingerprint"] != encoded:
                    raise ActionLifecycleError("plan_id_conflict", details={"plan_id": plan_id})
                result = prior["result"]
                if result is not None:
                    return copy.deepcopy(result), False
                return {
                    **prior["metadata"],
                    "result": "running", "plan": copy.deepcopy(fingerprint["plan"]),
                    "run_id": prior.get("run_id"), "execution_mode": "real",
                    "step_outcomes": [], "_http_status": 202,
                }, False
            self._plan_executions[plan_id] = {"fingerprint": encoded, "plan": copy.deepcopy(fingerprint["plan"]),
                                             "metadata": copy.deepcopy(metadata or {}),
                                             "result": None}
            return {}, True

    def plan_execution_receipt(self, plan_id: str) -> dict[str, Any] | None:
        """Read the existing execution; polling cannot claim a plan."""
        with self._lock:
            entry = self._plan_executions.get(plan_id)
            if entry is None:
                return None
            if entry["result"] is not None:
                return copy.deepcopy(entry["result"])
            return {**entry["metadata"], "result": "running", "plan": copy.deepcopy(entry["plan"]),
                    "run_id": entry.get("run_id"), "execution_mode": "real", "step_outcomes": []}

    def bind_plan_run(self, plan_id: str, run_id: str) -> None:
        with self._lock:
            self._plan_executions[plan_id]["run_id"] = run_id

    def finish_plan_execution(self, plan_id: str, result: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            entry = self._plan_executions[plan_id]
            receipt = {**result, "run_id": entry.get("run_id")}
            entry["result"] = copy.deepcopy(receipt)
            return receipt

    def mark_collector_started(self, *, endpoint: str) -> None:
        with self._lock:
            self.telemetry_endpoint = endpoint
            self._collector_running = True
            self._telemetry_reason = "telemetry_waiting_for_data"

    def mark_collector_stopped(self, reason: str = "telemetry_collector_stopped") -> None:
        with self._lock:
            self._collector_running = False
            self._telemetry_reason = reason

    def update_telemetry(self, snapshot: Px4TelemetrySnapshot | dict[str, Any], *, received_at: float | None = None) -> None:
        raw = snapshot_to_dict(snapshot) if isinstance(snapshot, Px4TelemetrySnapshot) else snapshot
        with self._lock:
            self._telemetry = finite_json(raw)
            self._telemetry_received_at = self._clock() if received_at is None else float(received_at)
            self.telemetry_endpoint = str(raw.get("endpoint") or self.telemetry_endpoint)
            self._telemetry_reason = "telemetry_available"
            self._collector_running = True
            self._backend_status["connected"] = bool(raw.get("connected"))
            self._backend_status["endpoint"] = self.telemetry_endpoint

    def update_backend_status(self, diagnostic: dict[str, Any], *, node_id: str | None = None) -> None:
        probe = diagnostic.get("connect_probe") if isinstance(diagnostic.get("connect_probe"), dict) else {}
        with self._lock:
            status = finite_json({
                "backend": diagnostic.get("backend", self.backend),
                "backend_mode": diagnostic.get("backend_mode", self.backend_mode),
                "endpoint": diagnostic.get("transport_endpoint", self.telemetry_endpoint),
                "readiness": diagnostic.get("readiness", "unknown"),
                "connect_probe_code": probe.get("code"),
                "connected": probe.get("code") == "backend_connected",
                "last_probe_at": utc_now(),
            })
            self._backend_status = status
            if node_id:
                self._backend_status_by_node[node_id] = {"node_id": node_id, **status}

    def record_plan_result(self, result: dict[str, Any]) -> None:
        plan = result.get("plan")
        if not isinstance(plan, dict):
            return
        view = finite_json({
            **plan,
            "validation_summary": result.get("validation_summary", {}),
            "policy_summary": result.get("policy_summary", {}),
        })
        with self._lock:
            self._latest_plan = view
            self._plans[str(view.get("plan_id"))] = view

    def update_plan(self, plan: Any, *, validation_summary: dict[str, Any] | None = None, policy_summary: dict[str, Any] | None = None) -> None:
        raw = plan.to_dict() if hasattr(plan, "to_dict") else dict(plan)
        plan_id = str(raw.get("plan_id") or "")
        if not plan_id:
            return
        with self._lock:
            previous = self._plans.get(plan_id, {})
            view = finite_json({
                **raw,
                "validation_summary": validation_summary if validation_summary is not None else previous.get("validation_summary", {}),
                "policy_summary": policy_summary if policy_summary is not None else previous.get("policy_summary", {}),
            })
            self._plans[plan_id] = view
            self._latest_plan = view

    def record_event(self, event: dict[str, Any], *, limit: int = 100) -> None:
        with self._lock:
            envelope = event_to_envelope(event, index=len(self._recent_events)).to_dict()
            self._recent_events = (self._recent_events + [finite_json(envelope)])[-limit:]

    def record_policy_decision(self, event: dict[str, Any], *, limit: int = 50) -> None:
        with self._lock:
            view = event_to_policy_decision_view(event, index=len(self._recent_policy)).to_dict()
            self._recent_policy = (self._recent_policy + [finite_json(view)])[-limit:]
        self.record_event(event)

    def record_action_result(self, action: dict[str, Any], *, limit: int = 50) -> None:
        with self._lock:
            view = finite_json(action)
            action_id = view.get("action_id")
            if action_id:
                self._actions = [row for row in self._actions if row.get("action_id") != action_id]
            self._actions = (self._actions + [view])[-limit:]

    def request_action(
        self,
        action_type: str,
        *,
        backend: str,
        backend_mode: str,
        node_id: str | None = None,
        system_id: int | None = None,
        component_id: int | None = None,
        request_id: str | None = None,
        trace_id: str | None = None,
        idempotency_key: str | None = None,
        request_fingerprint: dict[str, Any] | None = None,
        source: str = "ground_station",
    ) -> tuple[dict[str, Any], bool]:
        """Atomically create or replay a server-owned action lifecycle record."""
        request_id = request_id or f"req_{uuid4().hex[:12]}"
        trace_id = trace_id or f"trace_{uuid4().hex[:12]}"
        key = idempotency_key or request_id
        canonical = json.dumps(
            finite_json(request_fingerprint or {}),
            sort_keys=True,
            separators=(",", ":"),
        )
        fingerprint = hashlib.sha256(
            f"{node_id}|{action_type}|{canonical}".encode("utf-8")
        ).hexdigest()
        with self._lock:
            existing = self._idempotency_index.get(key)
            if existing is not None:
                existing_action_id, existing_fingerprint = existing
                if existing_fingerprint != fingerprint:
                    raise ActionLifecycleError(
                        "idempotency_conflict",
                        details={"idempotency_key": key, "action_id": existing_action_id},
                    )
                return copy.deepcopy(self._action_by_id[existing_action_id]), False
            action_id = f"act_{uuid4().hex[:12]}"
            now = utc_now()
            action = finite_json({
                "contract_version": "1.1",
                "action_id": action_id,
                "request_id": request_id,
                "trace_id": trace_id,
                "idempotency_key": key,
                "action_type": action_type,
                "backend": backend,
                "backend_mode": backend_mode,
                "status": "requested",
                "node_id": node_id,
                "system_id": system_id,
                "component_id": component_id,
                "source": source,
                "ack_evidence": [],
                "completion_evidence": None,
                "failure_reason": None,
                "timestamps": {"requested_at": now},
                "started_at": now,
            })
            self._actions = (self._actions + [action])[-100:]
            self._action_by_id[action_id] = action
            self._idempotency_index[key] = (action_id, fingerprint)
            return copy.deepcopy(action), True

    def begin_action(self, action_type: str, *, backend: str, backend_mode: str, node_id: str | None = None) -> str:
        action, _created = self.request_action(
            action_type,
            backend=backend,
            backend_mode=backend_mode,
            node_id=node_id,
        )
        self.transition_action(str(action["action_id"]), "executing")
        return str(action["action_id"])

    def transition_action(self, _action_id: str, _status: str, **updates: Any) -> dict[str, Any]:
        if _status not in ACTION_LIFECYCLE_STATUSES:
            raise ValueError(f"invalid_action_status:{_status}")
        with self._lock:
            action = self._action_by_id.get(_action_id)
            if action is None:
                raise ActionLifecycleError("unknown_action", status=404, details={"action_id": _action_id})
            if action.get("status") in TERMINAL_ACTION_STATUSES:
                return copy.deepcopy(action)
            action.update(finite_json(updates))
            action["status"] = _status
            timestamps = action.setdefault("timestamps", {})
            timestamps[f"{_status}_at"] = utc_now()
            if _status in TERMINAL_ACTION_STATUSES:
                action["finished_at"] = timestamps[f"{_status}_at"]
            return copy.deepcopy(action)

    def finish_action(self, action_id: str, result: dict[str, Any]) -> None:
        explicit = str(result.get("lifecycle_status") or "")
        if explicit in TERMINAL_ACTION_STATUSES:
            status = explicit
        elif result.get("result") == "pass":
            status = "succeeded"
        elif str(result.get("failure_reason") or "").endswith("timeout"):
            status = "timed_out"
        else:
            status = "failed"
        self.transition_action(action_id, status, **result)

    def attach_terminal_evidence(
        self,
        action_id: str,
        *,
        ack_evidence: list[dict[str, Any]] | None = None,
        completion_evidence: dict[str, Any] | None = None,
        completion_state: str | None = None,
    ) -> dict[str, Any]:
        """Attach late adapter evidence without changing an action's terminal result.

        LAND can preempt an in-flight action while that action's adapter call is
        returning.  The preemption result remains authoritative, but ACK and
        cancellation evidence received by the old call must remain queryable.
        """
        with self._lock:
            action = self._action_by_id.get(action_id)
            if action is None:
                raise ActionLifecycleError(
                    "unknown_action",
                    status=404,
                    details={"action_id": action_id},
                )
            if action.get("status") not in TERMINAL_ACTION_STATUSES:
                raise ActionLifecycleError(
                    "action_not_terminal",
                    status=409,
                    details={"action_id": action_id},
                )
            if ack_evidence:
                action["ack_evidence"] = finite_json(ack_evidence)
            if completion_evidence is not None:
                action["completion_evidence"] = finite_json(completion_evidence)
            if completion_state is not None:
                action["completion_state"] = completion_state
            return copy.deepcopy(action)

    def action(self, action_id: str) -> dict[str, Any]:
        with self._lock:
            action = self._action_by_id.get(action_id)
            if action is None:
                raise ActionLifecycleError("unknown_action", status=404, details={"action_id": action_id})
            return copy.deepcopy(action)

    def recent_actions(self, *, limit: int = 20) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._actions[-max(0, int(limit)):])

    def telemetry_latest(self, node_id: str | None = None) -> dict[str, Any]:
        if self.vehicle_registry is not None:
            return self._registry_telemetry_latest(node_id)
        with self._lock:
            raw = copy.deepcopy(self._telemetry)
            received_at = self._telemetry_received_at
            reason = self._telemetry_reason
            endpoint = self.telemetry_endpoint
            collector_running = self._collector_running
        now = self._clock()
        timestamp = utc_now()
        if raw is None or received_at is None:
            return {
                "version": "1.0", "timestamp": timestamp, "status": "unavailable",
                "fresh": False, "age_ms": None, "stale_after_ms": self.stale_after_ms,
                "backend": self.backend, "backend_mode": self.backend_mode,
                "endpoint": endpoint, "nodes": [], "reason": reason,
                "source": "runtime_state_store",
            }
        age_ms = max(0, int(round((now - received_at) * 1000)))
        fresh = age_ms <= self.stale_after_ms and collector_running
        node = self._telemetry_node(raw, node_id=str(raw.get("node_id") or "UAV-01"))
        node["connected"] = bool(node.get("connected")) and fresh
        return finite_json({
            "version": "1.0", "timestamp": timestamp,
            "status": "ok" if fresh and bool(raw.get("connected")) else "unavailable" if not collector_running else "stale" if not fresh else "unavailable",
            "fresh": fresh, "age_ms": age_ms, "stale_after_ms": self.stale_after_ms,
            "backend": raw.get("backend", self.backend),
            "backend_mode": raw.get("backend_mode", self.backend_mode),
            "endpoint": raw.get("endpoint", endpoint), "nodes": [node],
            "reason": None if fresh and bool(raw.get("connected")) else reason if not collector_running else "telemetry_stale" if not fresh else "px4_not_connected",
            "source": "runtime_state_store",
        })

    def _telemetry_node(self, raw: dict[str, Any], *, node_id: str) -> dict[str, Any]:
        local = raw.get("local_position") or {}
        attitude = raw.get("attitude") or {}
        global_position = raw.get("global_position") or {}
        battery = raw.get("battery") or {}
        vx, vy = local.get("vx_m_s"), local.get("vy_m_s")
        ground_speed = math.hypot(vx, vy) if isinstance(vx, (int, float)) and isinstance(vy, (int, float)) else None
        return finite_json({
            "node_id": node_id, "vehicle_type": vehicle_type_name(raw.get("vehicle_type")),
            "connected": bool(raw.get("connected")), "armed": raw.get("armed"),
            "flight_mode": raw.get("flight_mode"), "system_id": raw.get("system_id"),
            "component_id": raw.get("component_id"),
            "local_position": {"frame": "NED", "x_m": local.get("x_m"), "y_m": local.get("y_m"),
                               "z_down_m": local.get("z_down_m"), "altitude_m": local.get("altitude_m")},
            "global_position": {"latitude_deg": global_position.get("lat_deg"), "longitude_deg": global_position.get("lon_deg"),
                                "relative_altitude_m": global_position.get("relative_alt_m"), "heading_deg": global_position.get("heading_deg")},
            "attitude_deg": {"roll": attitude.get("roll_deg"), "pitch": attitude.get("pitch_deg"), "yaw": attitude.get("yaw_deg")},
            "velocity_mps": {"north": vx, "east": vy, "down": local.get("vz_m_s"), "ground_speed": ground_speed},
            "battery": {"percent": battery.get("battery_remaining"), "voltage_v": battery.get("voltage_v"), "current_a": battery.get("current_a")},
            "last_command_ack": raw.get("last_command_ack"), "last_seen": raw.get("timestamp"), "source": "px4_telemetry",
        })

    def _registry_telemetry_latest(self, node_id: str | None) -> dict[str, Any]:
        """Project independent node snapshots; never opens a MAVLink socket."""
        registry = self.vehicle_registry
        assert registry is not None
        handles = [registry.get_vehicle(node_id)] if node_id else registry.list_vehicles()
        nodes: list[dict[str, Any]] = []
        ages: list[int] = []
        for handle in handles:
            registry.refresh_state(handle)
            with handle.state_lock:
                raw = finite_json(snapshot_to_dict(handle.telemetry))
                received = handle.telemetry_received_at is not None
                connected = handle.runtime_state.connected
                stale = handle.runtime_state.stale
                freshness_ms = handle.runtime_state.telemetry_freshness_ms
            if not received:
                continue
            node = self._telemetry_node(raw, node_id=handle.config.node_id)
            node["connected"] = connected and not stale
            node["stale"] = stale
            node["age_ms"] = freshness_ms
            nodes.append(node)
            if freshness_ms is not None:
                ages.append(freshness_ms)
        fresh = bool(nodes) and all(not node.get("stale") for node in nodes)
        status = "ok" if fresh else "stale" if nodes else "unavailable"
        selected = handles[0] if len(handles) == 1 else None
        return finite_json({
            "version": "1.0", "timestamp": utc_now(), "status": status,
            "fresh": fresh, "age_ms": max(ages) if ages else None,
            "stale_after_ms": registry.stale_after_ms,
            "backend": selected.config.backend if selected else "mixed" if handles else None,
            "backend_mode": selected.config.backend_mode if selected else "sitl",
            "endpoint": selected.config.telemetry_endpoint or selected.config.endpoint if selected else None,
            "nodes": nodes,
            "reason": None if fresh else "telemetry_stale" if nodes else "telemetry_not_started",
            "source": "vehicle_registry",
        })

    def agent_status(self) -> dict[str, Any]:
        with self._lock:
            latest = copy.deepcopy(self._latest_plan)
            active = [copy.deepcopy(plan) for plan in self._plans.values() if plan.get("status") in {"draft", "ready", "validated", "awaiting_confirmation", "approved", "executing"}]
            plan_events = [copy.deepcopy(event) for event in self._recent_events if str(event.get("event_type", "")).startswith("agent_plan")]
        return {
            "version": "1.0", "timestamp": utc_now(), "planner_kind": "template_agent_planner",
            "planner_version": "0.1", "llm_enabled": False, "real_execution_enabled": False,
            "supported_execution_modes": ["dry_run", "fake"], "latest_plan": latest,
            "active_plans": active, "recent_plan_events": plan_events, "source": "runtime_state_store",
        }

    def update_simulation_evidence(self, evidence: dict[str, Any]) -> dict[str, Any]:
        """Store independently produced Gazebo health evidence with an explicit TTL."""
        if evidence.get("contract_version") not in (None, "1.0"):
            raise ValueError("unsupported_simulation_evidence_version")
        required = ("scene_id", "map_version", "source_timestamp", "valid_for_ms")
        missing = [field for field in required if evidence.get(field) in (None, "")]
        if missing:
            raise ValueError(f"simulation_evidence_missing:{','.join(missing)}")
        if self.vehicle_registry is not None and str(evidence["scene_id"]) != self.vehicle_registry.scene_id:
            raise ValueError("simulation_evidence_scene_mismatch")
        normalized = finite_json({
            **evidence,
            "contract_version": "1.0",
            "evidence_source": str(evidence.get("evidence_source") or "simulation_integrated_health"),
            "valid_for_ms": max(100, min(int(evidence["valid_for_ms"]), 60000)),
        })
        with self._lock:
            run_id = _explicit_run_id(normalized.get("run_id"))
            if run_id in self._retired_simulation_runs:
                raise ValueError("simulation_evidence_run_retired")
            sampled_at = self._fresh_source_time(normalized)
            # Bind identity only from the verified producer. A fresh health
            # sample can identify a run even when readiness is degraded.
            if (run_id is not None and sampled_at is not None
                    and normalized["evidence_source"] == "simulation_integrated_health"
                    and normalized.get("process_identity_valid") is True
                    and (self._simulation_run_sample_time is None or sampled_at > self._simulation_run_sample_time)):
                if run_id != self._active_simulation_run:
                    if self._active_simulation_run is not None:
                        self._retired_simulation_runs.add(self._active_simulation_run)
                    self._active_simulation_run = run_id
                    self._calibration_revocations.clear()
                    self._trial_calibration_sessions.clear()
                    self._coordinate_calibrations = {
                        node: row for node, row in self._coordinate_calibrations.items()
                        if _calibration_run_id(row) == run_id
                    }
                    self._calibration_validity = {
                        node: window for node, window in self._calibration_validity.items()
                        if node in self._coordinate_calibrations
                    }
                self._simulation_run_sample_time = sampled_at
            self._simulation_evidence = normalized
            self._simulation_evidence_received_at = self._monotonic()
            # The health envelope transports geometry, but does not own its
            # lifetime. Every publication replaces/revokes the binding; stale
            # replay or negative evidence must never resurrect an old world.
            self._ground_reference_binding = (
                self._bind_ground_reference(normalized)
                if self._active_simulation_run is None or run_id == self._active_simulation_run else None
            )
        return copy.deepcopy(normalized)

    @staticmethod
    def _source_time(evidence: dict[str, Any]) -> float | None:
        try:
            source = datetime.fromisoformat(evidence["source_timestamp"].replace("Z", "+00:00"))
            return source.timestamp() if source.tzinfo is not None else None
        except (KeyError, TypeError, ValueError, OverflowError, AttributeError, OSError):
            return None

    def _fresh_source_time(self, evidence: dict[str, Any], *, now: float | None = None) -> float | None:
        sampled_at = self._source_time(evidence)
        ttl = evidence.get("valid_for_ms")
        if sampled_at is None or type(ttl) not in (int, float):
            return None
        age_ms = ((self._clock() if now is None else now) - sampled_at) * 1000
        return sampled_at if -100 <= age_ms <= ttl else None

    def _source_fresh(self, evidence: dict[str, Any]) -> bool:
        return self._fresh_source_time(evidence) is not None

    def active_simulation_run_id(self) -> str | None:
        """Last confirmed harness run, independent of live health freshness."""
        with self._lock:
            return self._active_simulation_run

    def fresh_simulation_run_evidence(self) -> dict[str, Any] | None:
        """Only the current producer sample, not a re-read of an old envelope."""
        with self._lock:
            evidence = self._simulation_evidence
            received = self._simulation_evidence_received_at
            if (not evidence or received is None or not self._active_simulation_run
                    or evidence.get("run_id") != self._active_simulation_run
                    or evidence.get("evidence_source") != "simulation_integrated_health"
                    or evidence.get("process_identity_valid") is not True
                    or self._monotonic() - received > evidence["valid_for_ms"] / 1000
                    or not self._source_fresh(evidence)):
                return None
            return copy.deepcopy(evidence)

    def check_coordinate_calibration_run(self, evidence: dict[str, Any]) -> None:
        """Require the confirmed run once known; legacy unbound startup is unchanged."""
        with self._lock:
            if self._active_simulation_run is None:
                return
            run_id = _calibration_run_id(evidence)
            if run_id is None:
                raise ValueError("coordinate_calibration_run_required")
            if run_id != self._active_simulation_run:
                raise ValueError("coordinate_calibration_run_mismatch")

    def _bind_ground_reference(self, evidence: dict[str, Any]) -> dict[str, Any] | None:
        """Validate a static geometry publication, not ongoing Gazebo health.

        Re-reading an expired health file must not refresh its source age.
        Geometry has no TTL once bound; a new publication can revoke it.
        """
        if not self._source_fresh(evidence):
            return None
        reference = evidence.get("ground_reference")
        world, models = evidence.get("world"), evidence.get("models")
        if (not isinstance(reference, dict) or reference.get("contract_version") != "1.0"
                or reference.get("kind") != "horizontal_plane" or reference.get("frame") != "scene_ned"
                or reference.get("source") != "world_collision_geometry"
                or not isinstance(world, dict) or world.get("status") != "ready"
                or evidence.get("clock_advancing") is not True or not isinstance(models, list)):
            return None
        if (reference.get("scene_id") != evidence.get("scene_id")
                or reference.get("map_version") != evidence.get("map_version")
                or not isinstance(reference.get("world_sha256"), str)
                or len(reference["world_sha256"]) != 64
                or any(c not in "0123456789abcdef" for c in reference["world_sha256"])
                or reference["world_sha256"] != evidence.get("world_sha256")
                or not reference.get("surface_id") or not evidence.get("run_id")):
            return None
        bounds = reference.get("xy_bounds_m")
        if not isinstance(bounds, dict):
            return None
        values = [reference.get("ground_down_m")] + [bounds.get(key) for key in
                  ("north_min_m", "north_max_m", "east_min_m", "east_max_m")]
        if not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) for v in values):
            return None
        if bounds["north_min_m"] >= bounds["north_max_m"] or bounds["east_min_m"] >= bounds["east_max_m"]:
            return None
        return copy.deepcopy({
            "scene_id": evidence["scene_id"], "map_version": evidence["map_version"],
            "world_sha256": evidence["world_sha256"], "run_id": evidence["run_id"],
            "source_timestamp": evidence["source_timestamp"], "reference": reference,
            "validated_node_ids": [model.get("node_id") for model in models
                                   if isinstance(model, dict) and model.get("status") == "ready"],
        })

    def configure_trial_calibration(self, scope: SitlTrialCalibrationScope) -> None:
        """Called only by the locally configured, approved SITL trial at startup."""
        if scope.authorization_scope not in (SINGLE_TRIAL_CALIBRATION_SCOPE, THREE_SERIAL_CALIBRATION_SCOPE):
            raise ValueError("trial_calibration_scope_unsupported")
        with self._lock:
            if self._trial_calibration_scope is not None and self._trial_calibration_scope != scope:
                raise ValueError("trial_calibration_scope_already_configured")
            self._trial_calibration_scope = scope

    def _trial_calibration_limit(self, row: dict[str, Any]) -> int:
        scope = self._trial_calibration_scope
        if (scope is None or self._active_simulation_run != scope.run_id or _calibration_run_id(row) != scope.run_id
                or row.get("scene_id") != scope.scene_id or row.get("map_version") != scope.map_version
                or row.get("node_id") not in ("UAV-01", "UAV-02", "UAV-03")
                or row.get("status") != "calibrated" or row.get("transform_version") != "ned-translation-1"
                or row.get("evidence_source") != "gazebo_pose_and_px4_uorb_vehicle_local_position"
                or type(row.get("session_position_epoch")) is not int):
            return _MAX_CALIBRATION_TTL_MS
        binding = self._ground_reference_binding
        if (binding is None or binding["run_id"] != scope.run_id or binding["world_sha256"] != scope.world_sha256
                or binding["scene_id"] != scope.scene_id or binding["map_version"] != scope.map_version
                or row["node_id"] not in binding["validated_node_ids"]):
            return _MAX_CALIBRATION_TTL_MS
        context = row["context"]
        origin, process = context.get("origin"), context.get("process_identity")
        if (not isinstance(origin, dict) or not isinstance(process, dict) or not process
                or type(context.get("model_id")) is not int
                or any(type(origin.get(key)) not in (int, float) or not math.isfinite(origin[key])
                       for key in _ORIGIN_KEYS) or origin["ref_timestamp"] <= 0):
            return _MAX_CALIBRATION_TTL_MS
        evidence = row.get("evidence")
        fixed = evidence.get("fixed_translation") if isinstance(evidence, dict) else None
        if (not isinstance(fixed, dict) or fixed.get("world_sha256") != scope.world_sha256
                or fixed.get("authorization") != {"scope": scope.authorization_scope,
                                                  "approval_sha256": scope.approval_sha256}):
            return _MAX_CALIBRATION_TTL_MS
        error, limit = fixed.get("maximum_error_m"), fixed.get("maximum_allowed_error_m")
        return (_TRIAL_CALIBRATION_TTL_MS if type(error) in (int, float) and type(limit) in (int, float)
                and 0 <= error <= limit <= 0.040 else _MAX_CALIBRATION_TTL_MS)

    def _notice_trial_calibration_session(self, node: str, session: Any) -> float | None:
        scope = self._trial_calibration_scope
        if scope is None or self._active_simulation_run != scope.run_id:
            return None
        old = self._trial_calibration_sessions.get(node)
        if old is None:
            self._trial_calibration_sessions[node] = (session, None)
            return None
        if old[0] is session:
            return old[1]
        cutoff = self._clock()
        self._trial_calibration_sessions[node] = (session, cutoff)
        self._coordinate_calibrations.pop(node, None)
        self._calibration_validity.pop(node, None)
        return cutoff

    def _apply_calibration_revocation(self, node: str, row: dict[str, Any], previous: dict[str, Any] | None,
                                      source: float | None) -> None:
        if (row["status"] != "unavailable" or row.get("valid") is not False
                or row.get("revocation_reason") not in {"calibration_origin_changed", "calibration_process_changed",
                                                        "calibration_model_changed", "calibration_world_changed"}
                or previous is None or _calibration_run_id(previous) != self._active_simulation_run
                or not self._active_simulation_run or source is None or not isinstance(row.get("local_origin_id"), str)
                or row.get("context") != previous.get("context")
                or row.get("local_origin_id") != previous.get("local_origin_id")
                or row.get("evidence_source") != previous.get("evidence_source")):
            raise ValueError("coordinate_calibration_revocation_mismatch")
        previous_source = self._source_time(previous)
        old = self._calibration_revocations.get(node)
        if ((previous_source is not None and source <= previous_source)
                or (old is not None and source <= old.source_time)):
            raise ValueError("coordinate_calibration_revocation_outdated")
        origin_ids = old.origin_ids if old is not None else frozenset()
        self._calibration_revocations[node] = _CalibrationRevocation(source, origin_ids | {row["local_origin_id"]})

    def update_coordinate_calibration(self, evidence: dict[str, Any]) -> dict[str, Any]:
        """Accept an explicit local-to-scene translation; yaw is never used as an axis transform."""
        node_id = str(evidence.get("node_id") or "")
        translation = evidence.get("translation_scene_ned_m")
        scene_origin = evidence.get("scene_origin")
        if evidence.get("contract_version") not in (None, "1.0"):
            raise ValueError("unsupported_coordinate_calibration_version")
        required = (
            "scene_id",
            "map_version",
            "local_origin_id",
            "calibration_version",
            "scene_origin",
            "altitude_reference",
            "source_timestamp",
            "valid_for_ms",
        )
        missing = [field for field in required if evidence.get(field) in (None, "")]
        if not node_id:
            missing.append("node_id")
        if not isinstance(translation, dict) or not all(
            isinstance(translation.get(axis), (int, float))
            and not isinstance(translation.get(axis), bool)
            and math.isfinite(float(translation[axis]))
            for axis in ("north", "east", "down")
        ):
            missing.append("translation_scene_ned_m")
        if not isinstance(scene_origin, dict) or not scene_origin.get("kind") or not all(
            isinstance(scene_origin.get(axis), (int, float))
            and not isinstance(scene_origin.get(axis), bool)
            and math.isfinite(float(scene_origin[axis]))
            for axis in ("north_m", "east_m", "down_m")
        ):
            if "scene_origin" not in missing:
                missing.append("scene_origin")
        if missing:
            raise ValueError(f"coordinate_calibration_missing:{','.join(missing)}")
        if self.vehicle_registry is not None:
            self.vehicle_registry.get_vehicle(node_id)
            if str(evidence["scene_id"]) != self.vehicle_registry.scene_id:
                raise ValueError("coordinate_calibration_scene_mismatch")
        axis_alignment = str(evidence.get("axis_alignment") or "")
        status = str(evidence.get("status") or "calibrated")
        usable = (
            status == "calibrated"
            and axis_alignment == "ned_aligned"
            and evidence.get("origin_continuity") == "verified"
        )
        normalized = finite_json({
            **evidence,
            "contract_version": "1.0",
            "status": "calibrated" if usable else "unavailable",
            "axis_alignment": axis_alignment,
            "received_monotonic": self._monotonic(),
        })
        session = self.vehicle_registry.get_vehicle(node_id).session if self.vehicle_registry is not None else None
        normalized["session_position_epoch"] = getattr(session, "_position_epoch", None)
        with self._lock:
            self.check_coordinate_calibration_run(normalized)
            session_cutoff = self._notice_trial_calibration_session(node_id, session)
            normalized["valid_for_ms"] = max(100, min(int(evidence["valid_for_ms"]),
                                                       self._trial_calibration_limit(normalized)))
            previous = self._coordinate_calibrations.get(node_id)
            source = self._fresh_source_time(normalized)
            if "revocation_reason" in normalized:
                self._apply_calibration_revocation(node_id, normalized, previous, source)
            elif usable:
                revoked = self._calibration_revocations.get(node_id)
                if ((revoked is not None and (source is None or source <= revoked.source_time
                                             or normalized["local_origin_id"] in revoked.origin_ids))
                        or (session_cutoff is not None and (source is None or source <= session_cutoff))):
                    raise ValueError("coordinate_calibration_revoked")
            generation = previous.get("_geometry_generation") if previous is not None else None
            if generation is None or not _same_calibration_geometry(previous, normalized):
                self._calibration_geometry_generation += 1
                generation = self._calibration_geometry_generation
            normalized["_geometry_generation"] = generation
            if normalized["scene_id"] == "simple_recon_v0_1" and _calibration_run_id(normalized) is not None:
                self._record_calibration_validity(node_id, normalized, previous)
            else:
                self._calibration_validity.pop(node_id, None)
            self._coordinate_calibrations[node_id] = normalized
        public = copy.deepcopy(normalized)
        public.pop("received_monotonic", None)
        public.pop("_geometry_generation", None)
        return public

    def _record_calibration_validity(self, node: str, current: dict[str, Any],
                                     previous: dict[str, Any] | None) -> None:
        """Called under the state lock. An accepted sample cannot backfill a receipt-time gap."""
        wall = self._clock()
        now = self._monotonic()
        source = self._fresh_source_time(current, now=wall)
        life = current["valid_for_ms"] / 1000
        if current["status"] != "calibrated" or source is None:
            self._calibration_validity.pop(node, None)
            return
        deadline = min(current["received_monotonic"] + life, now + life - max(0.0, wall - source))
        if deadline <= now:
            self._calibration_validity.pop(node, None)
            return
        old = self._calibration_validity.get(node)
        if (old is None or previous is None or previous.get("_geometry_generation") != current["_geometry_generation"]
                or now >= old.deadline or self._fresh_source_time(previous, now=wall) is None
                or source < old.source_time):
            self._calibration_segment_id += 1
            old = _CalibrationValidity(self._calibration_segment_id,
                                       datetime.fromtimestamp(wall, tz=timezone.utc).isoformat(), source, deadline)
        elif source == old.source_time:
            deadline = min(old.deadline, deadline)  # Re-reading a sample cannot extend its validity.
        self._calibration_validity[node] = _CalibrationValidity(old.segment_id, old.started_at, source, deadline)

    def managed_calibration_validity(self, calibration: dict[str, Any]) -> dict[str, Any] | None:
        """Current non-public continuity proof for a same-geometry managed SITL ground context."""
        node = calibration["node_id"]
        with self._lock:
            current = self._coordinate_calibrations.get(node)
            window = self._calibration_validity.get(node)
            run_id = self._active_simulation_run
            if (not run_id or current is None or window is None or _calibration_run_id(current) != run_id
                    or calibration.get("_geometry_generation") != current["_geometry_generation"]):
                return None
            wall = self._clock()
            source = self._fresh_source_time(current, now=wall)
            if source is None:
                return None
            remaining = int(1000 * min(window.deadline - self._monotonic(),
                                       current["valid_for_ms"] / 1000 - max(0.0, wall - source)))
            if remaining <= 0:
                return None
            return {"segment_id": window.segment_id, "coverage_started_at": window.started_at,
                    "simulation_run_id": run_id, "calibration_version": current["calibration_version"],
                    "source_timestamp": current["source_timestamp"], "valid_for_ms": current["valid_for_ms"],
                    "checked_at": datetime.fromtimestamp(wall, tz=timezone.utc).isoformat(),
                    "remaining_ms": remaining}

    def calibration_matches_action_reference(self, captured: dict[str, Any], current: dict[str, Any]) -> bool:
        """Renewal can confirm the exact original geometry, never replace it mid-action."""
        if not _same_calibration_geometry(captured, current) or current.get("status") != "calibrated":
            return False
        run_id = _calibration_run_id(captured)
        generation = captured.get("_geometry_generation")
        with self._lock:
            active_run = self._active_simulation_run
            if active_run is not None and (run_id != active_run or not self._source_fresh(current)):
                return False
            stored = self._coordinate_calibrations.get(current["node_id"])
            if (generation is None or generation != current.get("_geometry_generation")
                    or stored is None or generation != stored.get("_geometry_generation")):
                # A→B→A, revocation/republication, and cache replacement do
                # not restore proof that the reference held for this action.
                return False
            if captured["calibration_version"] == current["calibration_version"]:
                return True  # Legacy references still require exact sample identity.
            source = current.get("evidence_source")
            if (active_run is None or not isinstance(source, str) or source not in _SIMULATION_CALIBRATION_SOURCES
                    or current.get("transform_version") != "ned-translation-1"
                    or type(current.get("session_position_epoch")) is not int
                    or not current.get("local_origin_id")):
                return False
            context = current.get("context") or {}
            if (not isinstance(context.get("process_identity"), dict) or not context["process_identity"]
                    or not isinstance(context.get("origin"), dict) or not context["origin"]
                    or type(context.get("model_id")) is not int):
                return False
            renewed_at = self._fresh_source_time(current)
            try:
                issued_at = datetime.fromisoformat(captured["source_timestamp"].replace("Z", "+00:00"))
                return bool(issued_at.tzinfo is not None and renewed_at is not None and renewed_at > issued_at.timestamp())
            except (KeyError, TypeError, ValueError, OverflowError, AttributeError):
                return False

    def _coordinate_calibration(self, node_id: str) -> tuple[dict[str, Any] | None, str]:
        with self._lock:
            if node_id not in self._coordinate_calibrations:
                return None, "unavailable"
            session = self.vehicle_registry.get_vehicle(node_id).session if self.vehicle_registry is not None else None
            self._notice_trial_calibration_session(node_id, session)
            calibration = copy.deepcopy(self._coordinate_calibrations.get(node_id))
            if calibration is None:
                return None, "unavailable"
            if (calibration["valid_for_ms"] > _MAX_CALIBRATION_TTL_MS
                    and self._trial_calibration_limit(calibration) <= _MAX_CALIBRATION_TTL_MS):
                return None, "unavailable"
        received = float(calibration.pop("received_monotonic"))
        age_ms = max(0, int(round((self._monotonic() - received) * 1000)))
        calibration["evidence_age_ms"] = age_ms
        if calibration.get("session_position_epoch") != getattr(session, "_position_epoch", None):
            return calibration, "unavailable"
        changed = getattr(session, "_position_epoch_changed_timestamp", None)
        if changed is not None:
            try:
                source = datetime.fromisoformat(calibration["source_timestamp"].replace("Z", "+00:00"))
                reset = datetime.fromisoformat(changed.replace("Z", "+00:00"))
                if source.tzinfo is None or source <= reset:
                    return calibration, "unavailable"
            except (KeyError, TypeError, ValueError, AttributeError):
                return calibration, "unavailable"
        if age_ms > int(calibration["valid_for_ms"]):
            return calibration, "stale"
        if calibration["valid_for_ms"] > _MAX_CALIBRATION_TTL_MS and not self._source_fresh(calibration):
            return calibration, "stale"
        return calibration, str(calibration.get("status") or "unavailable")

    def coordinate_calibration(self, node_id: str) -> tuple[dict[str, Any] | None, str]:
        """公开只读访问器：返回本节点的坐标标定与状态。

        供 HTTP 层做 scene_ned -> vehicle_local_ned 的反向转换。
        之所以单独开一个方法而不直接读内部字典：即使 StateStore 内部改用别处
        存储或增加缓存，调用方也不需要跟着改。

        ⚠️ 调用方必须检查 status == "calibrated" 再使用标定内容 —— 状态可能是
        "unavailable"（从未发布）或 "stale"（过期），此时 translation 不可信。
        """
        return self._coordinate_calibration(node_id)

    def calibration_remaining_ms(self, calibration: dict[str, Any]) -> int:
        """Conservatively combine source and local receipt validity budgets."""
        sampled_at = self._fresh_source_time(calibration)
        if sampled_at is None:
            return 0
        life = calibration["valid_for_ms"]
        return max(0, int(min(life - calibration["evidence_age_ms"],
                              life - max(0.0, (self._clock() - sampled_at) * 1000))))

    def ground_landing_context(self, node_id: str) -> tuple[dict[str, Any], dict[str, Any]] | None:
        """Read version-bound static geometry with this node's live calibration.

        Health freshness is reported separately by simulation_status(). This
        context asserts coordinate compatibility, never current Gazebo health.
        Neither scene origin nor an arbitrary site candidate defines ground.
        """
        calibration, status = self.coordinate_calibration(node_id)
        if status != "calibrated" or not calibration:
            return None
        with self._lock:
            binding = copy.deepcopy(self._ground_reference_binding)
        if not binding or node_id not in binding["validated_node_ids"]:
            return None
        if not self._source_fresh(calibration):
            return None
        if (binding["scene_id"] != calibration.get("scene_id")
                or binding["map_version"] != calibration.get("map_version")
                or calibration.get("axis_alignment") != "ned_aligned"
                or calibration.get("origin_continuity") != "verified"):
            return None
        context = calibration.get("context") or {}
        if not isinstance(context, dict):
            return None
        if context.get("run_id") != binding["run_id"]:
            return None
        return calibration, binding["reference"]

    def update_landing_site_evidence(self, evidence: dict[str, Any]) -> dict[str, Any]:
        """Store static, version-keyed site geometry independently of dynamic EKF calibration."""
        if evidence.get("contract_version") != "1.0":
            raise ValueError("unsupported_landing_site_version")
        if "valid_for_ms" in evidence:
            raise ValueError("landing_site_ttl_not_supported")
        required = (
            "scene_id", "map_version", "world_sha256", "node_id", "object_id",
            "center_scene_ned_m", "horizontal_tolerance_m", "ground_down_m",
            "vertical_tolerance_m", "collision_surface", "source_timestamp",
            "status", "validation",
        )
        missing = [key for key in required if evidence.get(key) in (None, "")]
        if missing:
            raise ValueError(f"landing_site_missing:{','.join(missing)}")
        node_id = str(evidence["node_id"])
        if self.vehicle_registry is not None:
            self.vehicle_registry.get_vehicle(node_id)
            if evidence["scene_id"] != self.vehicle_registry.scene_id:
                raise ValueError("landing_site_scene_mismatch")
        center = evidence["center_scene_ned_m"]
        if not isinstance(center, dict) or not all(
            isinstance(center.get(axis), (int, float))
            and not isinstance(center[axis], bool)
            and math.isfinite(float(center[axis]))
            for axis in ("north", "east", "down")
        ):
            raise ValueError("landing_site_center_invalid")
        for key in ("horizontal_tolerance_m", "vertical_tolerance_m", "ground_down_m"):
            value = evidence[key]
            if not isinstance(value, (int, float)) or isinstance(value, bool) or not math.isfinite(float(value)):
                raise ValueError(f"landing_site_{key}_invalid")
        if not 0 < float(evidence["horizontal_tolerance_m"]) <= 0.75:
            raise ValueError("landing_site_horizontal_tolerance_invalid")
        if not 0 < float(evidence["vertical_tolerance_m"]) <= 0.3:
            raise ValueError("landing_site_vertical_tolerance_invalid")
        if not isinstance(evidence["collision_surface"], dict) or not evidence["collision_surface"].get("object_id"):
            raise ValueError("landing_site_collision_surface_invalid")
        validation = evidence["validation"]
        if not isinstance(validation, dict):
            raise ValueError("landing_site_validation_invalid")
        # The current HTTP bridge has no authenticated Simulation publisher.
        # A caller-supplied run_id/real_landing flag cannot grant flight authority.
        if evidence["status"] == "validated":
            raise ValueError("trusted_landing_site_producer_unavailable")
        public = finite_json({**evidence, "status": "candidate"})
        with self._lock:
            self._landing_sites[node_id] = public
        return copy.deepcopy(public)

    def landing_site(self, node_id: str) -> tuple[dict[str, Any] | None, str]:
        with self._lock:
            site = copy.deepcopy(self._landing_sites.get(node_id))
        if site is None:
            return None, "unavailable"
        return site, str(site["status"])

    def simulation_status(self) -> dict[str, Any]:
        telemetry = self.telemetry_latest()
        rows = self.vehicle_registry.vehicle_rows() if self.vehicle_registry is not None else telemetry.get("nodes", [])
        enabled = [row for row in rows if row.get("enabled", True)]
        connected = [row for row in enabled if row.get("connected") and not row.get("stale")]
        stale = [row for row in enabled if row.get("stale", True)]
        # PX4 heartbeat is recorded separately. It is never treated as evidence
        # that Gazebo, its clock, world, or models are healthy.
        with self._lock:
            evidence = copy.deepcopy(self._simulation_evidence)
            received_at = self._simulation_evidence_received_at
        if evidence is None or received_at is None:
            status = "unknown"
            age_ms = None
            evidence_rows: list[dict[str, Any]] = []
            reason = "simulation_evidence_unavailable"
            clock_advancing = None
            world = None
            models: list[Any] = []
            scene_id = self.vehicle_registry.scene_id if self.vehicle_registry is not None else None
            map_version = None
            source_timestamp = None
            valid_for_ms = None
            evidence_fresh = False
            evidence_source = None
        else:
            age_ms = max(0, int(round((self._monotonic() - received_at) * 1000)))
            fresh = age_ms <= int(evidence["valid_for_ms"])
            valid_for_ms = int(evidence["valid_for_ms"])
            evidence_fresh = fresh
            evidence_source = evidence.get("evidence_source")
            clock_advancing = evidence.get("clock_advancing")
            world = evidence.get("world")
            models = list(evidence.get("models") or [])
            enabled_node_ids = {str(row.get("node_id")) for row in enabled}
            model_by_node = {
                str(item.get("node_id")): item
                for item in models
                if isinstance(item, dict) and item.get("node_id")
            }
            model_health = bool(enabled_node_ids) and all(
                node_id in model_by_node
                and str(model_by_node[node_id].get("status")) == "ready"
                for node_id in enabled_node_ids
            )
            world_ready = isinstance(world, dict) and str(world.get("status")) == "ready"
            ready = fresh and clock_advancing is True and world_ready and model_health
            status = "ready" if ready else "degraded" if fresh else "unknown"
            reason = None if ready else "simulation_evidence_incomplete" if fresh else "simulation_evidence_stale"
            evidence_rows = [evidence] if fresh else []
            scene_id = evidence.get("scene_id")
            map_version = evidence.get("map_version")
            source_timestamp = evidence.get("source_timestamp")
        return {
            "version": "1.0", "timestamp": utc_now(), "simulator": "gazebo",
            "status": status, "clock_advancing": clock_advancing, "world": world, "models": models,
            "scene_id": scene_id, "map_version": map_version,
            "source_timestamp": source_timestamp, "evidence_age_ms": age_ms,
            "evidence_valid_for_ms": valid_for_ms, "evidence_fresh": evidence_fresh,
            "evidence_source": evidence_source,
            "total_registered_nodes": len(rows), "total_enabled_nodes": len(enabled),
            "connected_nodes": len(connected), "stale_nodes": len(stale),
            "offline_nodes": len(enabled) - len(connected),
            "any_px4_connected": bool(connected),
            "all_enabled_px4_connected": bool(enabled) and len(connected) == len(enabled),
            "px4_sitl_connected": bool(connected), "gazebo_probe_status": status,
            "last_seen": source_timestamp, "evidence": evidence_rows, "reason": reason,
            "source": "runtime_state_store",
        }

    def vehicle_snapshot(self) -> dict[str, Any]:
        telemetry = self.telemetry_latest()
        telemetry_by_node = {node["node_id"]: node for node in telemetry.get("nodes", [])}
        if self.vehicle_registry is not None:
            node_rows = self.vehicle_registry.vehicle_rows()
        else:
            node_rows = [{"node_id": node_id, "connected": node.get("connected", False), "stale": not node.get("connected", False)}
                         for node_id, node in telemetry_by_node.items()]
        vehicles: list[dict[str, Any]] = []
        for row in node_rows:
            node_id = str(row["node_id"])
            node = telemetry_by_node.get(node_id, {})
            session = self.vehicle_registry.get_vehicle(node_id).session if self.vehicle_registry is not None else None
            measure = getattr(session, "link_quality", None)
            link_quality = measure() if callable(measure) and row.get("connected") and not row.get("stale") else 0
            local = node.get("local_position") or {}
            attitude = node.get("attitude_deg") or {}
            velocity = node.get("velocity_mps") or {}
            battery = node.get("battery") or {}
            pose: dict[str, Any] | None = None
            pose_source: str | None = None
            raw_local_pose: dict[str, Any] | None = None
            scene_pose: dict[str, Any] | None = None
            calibration, calibration_status = self._coordinate_calibration(node_id)
            if all(isinstance(local.get(key), (int, float)) for key in ("x_m", "y_m", "z_down_m")):
                raw_local_pose = {
                    "frame": "vehicle_local_ned",
                    "position_m": {"x": local["x_m"], "y": local["y_m"], "z": local["z_down_m"]},
                }
                if all(isinstance(attitude.get(key), (int, float)) for key in ("roll", "pitch", "yaw")):
                    raw_local_pose["attitude_deg"] = attitude
                if calibration_status == "calibrated" and calibration is not None:
                    offset = calibration["translation_scene_ned_m"]
                    scene_pose = {
                        "frame": "scene_ned",
                        "position_m": {
                            "x": float(offset["north"]) + float(local["x_m"]),
                            "y": float(offset["east"]) + float(local["y_m"]),
                            "z": float(offset["down"]) + float(local["z_down_m"]),
                        },
                    }
                    if "attitude_deg" in raw_local_pose:
                        scene_pose["attitude_deg"] = raw_local_pose["attitude_deg"]
                    # Legacy pose remains present, but once calibrated it carries
                    # the public scene coordinate expected by existing consumers.
                    pose = {**scene_pose, "frame": "NED"}
                    pose_source = "runtime_scene_calibration"
                else:
                    # Compatibility only: consumers must consult spatial.public_position_usable
                    # before using this legacy local pose for common-space reasoning.
                    pose = {**raw_local_pose, "frame": "NED"}
                    pose_source = "last_known_telemetry" if row.get("stale") else "px4_telemetry"
            elif self.vehicle_registry is not None:
                initial = self.vehicle_registry.get_vehicle(node_id).config.metadata.get("initial_pose")
                if not isinstance(initial, dict) or not all(isinstance(initial.get(key), (int, float)) for key in ("x_m", "y_m", "z_m")):
                    raise ValueError(f"authoritative_initial_pose_required:{node_id}")
                pose = {
                    "frame": "NED",
                    "position_m": {"x": initial["x_m"], "y": initial["y_m"], "z": initial["z_m"]},
                    "attitude_deg": {"roll": 0.0, "pitch": 0.0, "yaw": float(initial.get("yaw_deg", 0.0))},
                }
                pose_source = "scenario_initial"
                scene_pose = {**pose, "frame": "scene_ned"}
            vehicles.append(without_none(finite_json({
                "id": node_id, "display_name": node_id,
                "vehicle_type": (node.get("vehicle_type") if node.get("vehicle_type") != "unknown" else None)
                                or (self.vehicle_registry.get_vehicle(node_id).config.metadata.get("vehicle_type", "unknown")
                                    if self.vehicle_registry is not None else "unknown"),
                "model": (self.vehicle_registry.get_vehicle(node_id).config.metadata.get("model", "x500")
                          if self.vehicle_registry is not None else "x500"),
                "source": {"id": f"px4-sitl-{row.get('system_id') or node_id}", "kind": "simulation", "label": "PX4 SITL"},
                "connected": bool(row.get("connected")) and not bool(row.get("stale")),
                "link_quality": link_quality,
                "link_quality_measured": link_quality,
                "link_quality_mode": "LIVE",
                "control": {
                    "contract_version": "1.1",
                    "active_action": row.get("active_action"),
                    "active_action_id": row.get("active_action_id"),
                    "autonomous_action": row.get("autonomous_action"),
                    "autonomous_action_id": row.get("autonomous_action_id"),
                    "autonomous_execution_may_continue": row.get("autonomous_action_id") is not None,
                    "autonomous_execution_evidence": row.get("autonomous_execution_evidence"),
                },
                "pose": pose, "pose_source": pose_source,
                "spatial": {
                    "contract_version": "1.0",
                    "scene_id": self.vehicle_registry.scene_id if self.vehicle_registry is not None else None,
                    "map_version": calibration.get("map_version") if calibration else None,
                    "calibration_version": calibration.get("calibration_version") if calibration else None,
                    "calibration_run_id": _calibration_run_id(calibration) if calibration else None,
                    "public_frame": "scene_ned",
                    "local_frame": "vehicle_local_ned",
                    "units": "m",
                    "z_convention": "positive_down",
                    "attitude_convention": "roll_pitch_yaw_deg_ned_frd",
                    "calibration_status": calibration_status,
                    "public_position_usable": calibration_status == "calibrated" and scene_pose is not None and not bool(row.get("stale")),
                    "local_origin_id": calibration.get("local_origin_id") if calibration else None,
                    "scene_origin": calibration.get("scene_origin") if calibration else None,
                    "altitude_reference": calibration.get("altitude_reference") if calibration else None,
                    "origin_continuity": calibration.get("origin_continuity") if calibration else None,
                    "axis_alignment": calibration.get("axis_alignment") if calibration else None,
                    # 本机 local<->scene 的平移量。发布它是为了让上层能做反向转换：
                    #   scene_ned = translation_scene_ned_m + vehicle_local_ned   （见下方 scene_pose 计算）
                    #   vehicle_local_ned = scene_ned - translation_scene_ned_m
                    # goto 必须做这个转换 —— SET_POSITION_TARGET_LOCAL_NED 收的是
                    # 每台飞机自己的 vehicle_local_ned，而操作者/前端给的目标通常是
                    # 共享 scene_ned。少这一步会把目标点按场景坐标直接发给载具，
                    # 飞到一个完全错误的位置。
                    "translation_scene_ned_m": calibration.get("translation_scene_ned_m") if calibration else None,
                    "source_timestamp": node.get("last_seen"),
                    "sample_timestamp": node.get("last_seen"),
                    "calibration_source_timestamp": calibration.get("source_timestamp") if calibration else None,
                    "calibration_age_ms": calibration.get("evidence_age_ms") if calibration else None,
                    "calibration_valid_for_ms": calibration.get("valid_for_ms") if calibration else None,
                    "sample_age_ms": row.get("telemetry_freshness_ms"),
                    "stale": bool(row.get("stale", True)),
                    "scene_pose": scene_pose if calibration_status == "calibrated" else None,
                    "raw_vehicle_local_pose": raw_local_pose,
                },
                "velocity_mps": {"north": velocity.get("north"), "east": velocity.get("east"),
                                 "up": -velocity["down"] if isinstance(velocity.get("down"), (int, float)) else None},
                "telemetry": {"armed": node.get("armed"), "mode": node.get("flight_mode"),
                              "battery_percent": battery.get("percent"), "ground_speed_mps": velocity.get("ground_speed"),
                              "stale": bool(row.get("stale", True)), "age_ms": row.get("telemetry_freshness_ms")},
            })))
        return {
            "version": "1.0", "timestamp": utc_now(), "full_state": True,
            "source": {"id": "runtime-fusion", "kind": "simulation", "label": "PX4 SITL / Runtime"},
            "scene_id": self.vehicle_registry.scene_id if self.vehicle_registry is not None else None,
            "frame": {"type": "NED"},
            "coordinate_contract": {
                "version": "1.0",
                "public_frame": "scene_ned",
                "local_frame": "vehicle_local_ned",
                "units": "m",
                "z_convention": "positive_down",
                "altitude_reference": "scene_origin_z_down",
                "transform_owner": "runtime",
                "calibration_producer": "simulation",
            },
            "vehicles": vehicles,
        }

    def runtime_snapshot(self) -> dict[str, Any]:
        telemetry = self.telemetry_latest()
        nodes = telemetry.get("nodes", [])
        registered_count = len(self.vehicle_registry.list_vehicles()) if self.vehicle_registry is not None else len(nodes)
        agent = self.agent_status()
        simulation = self.simulation_status()
        with self._lock:
            backend = copy.deepcopy(self._backend_status)
            backend_by_node = copy.deepcopy(list(self._backend_status_by_node.values()))
            events = copy.deepcopy(self._recent_events[-20:])
            decisions = copy.deepcopy(self._recent_policy[-20:])
            active_actions = [copy.deepcopy(action) for action in self._actions if action.get("status") in ACTIVE_ACTION_STATUSES]
        return finite_json({
            "version": "1.0", "snapshot_id": f"snap_{uuid4().hex[:12]}", "timestamp": utc_now(),
            "runtime_status": {"service": "uav_runtime_http_bridge", "status": "ok", "mode": "local_dev",
                               "uptime_s": max(0.0, self._monotonic() - self._started_monotonic)},
            "backend_status": backend, "backend_statuses": backend_by_node, "simulation_status": simulation,
            "fleet_summary": {"total_nodes": registered_count, "online_nodes": sum(bool(n.get("connected")) for n in nodes),
                              "armed_nodes": sum(bool(n.get("armed")) for n in nodes), "warning_nodes": None},
            "nodes": nodes,
            "agent_runtime": {key: value for key, value in agent.items() if key not in {"version", "timestamp", "source", "recent_plan_events"}}
                             | {"active_sessions": [], "queue": {"supported": False, "depth": None}},
            "missions": [], "active_actions": active_actions,
            "policy_summary": {"latest_decision": decisions[-1] if decisions else None, "recent_decisions": decisions},
            "recent_events": events, "source": "runtime_state_store",
        })
