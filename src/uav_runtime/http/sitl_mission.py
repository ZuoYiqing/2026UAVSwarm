"""Opt-in, loopback SITL preview source and pre-dispatch safety binding."""
from __future__ import annotations

from collections import OrderedDict
from copy import deepcopy
from dataclasses import dataclass, replace
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
from threading import Lock
import time
from typing import Any, Callable
from urllib.error import URLError
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener
from uuid import uuid4

from uav_runtime.agent.executor import StepOutcome, plan_step_identity
from uav_runtime.adapters.mavlink_backend_session import (
    PX4_CUSTOM_MAIN_MODE_AUTO, PX4_CUSTOM_MAIN_MODE_POSCTL,
    PX4_CUSTOM_SUB_MODE_AUTO_LAND, PX4_CUSTOM_SUB_MODE_AUTO_LOITER,
)
from uav_runtime.http.preflight import check_peer_isolation
from uav_runtime.http.schemas import LandRequest
from uav_runtime.http.state_store import (
    SINGLE_TRIAL_CALIBRATION_SCOPE, THREE_SERIAL_CALIBRATION_SCOPE, SitlTrialCalibrationScope,
)
from uav_runtime.http.sitl_proposal import (
    AXES,
    LANDING_ENTRY_3D_FIELD,
    NODE_IDS,
    PREVIEW_ID_PREFIX,
    SINGLE_RETURN_TRIAL_SCENE_ID,
    SitlPlanBlocked,
    approved_routes,
    bind_approved_return_parameters,
    check_approved_schedule,
    compile_proposal,
    finite_number,
    position,
)


JSON_MAX_BYTES = 256 * 1024
REVIEW_TTL_S = 300
MAX_PENDING_PREVIEWS = 64
ALGORITHM_TIMEOUT_S = 10
PARKED_READINESS_WAIT_S = 8.0
PARKED_READINESS_POLL_S = 0.25
STANDBY_MODE_TIMEOUT_S = 3.0
LAND_HANDOFF_WAIT_S = 20.0
LAND_POST_RESTORE_SAMPLE_WAIT_S = 2.0
_LAND_DEFAULTS = LandRequest()
LAND_MINIMUM_CALIBRATION_MS = 3 * _LAND_DEFAULTS.command_timeout_ms + _LAND_DEFAULTS.observe_timeout_ms + 1000
THREE_SERIAL_APPROVAL_SCOPE = "pinned_sitl_three_serial_trial_v1"
THREE_SERIAL_POLICY_ID = "simple_recon_three_serial_v1"
THREE_SERIAL_APPROVAL_SHA256 = "ecd10d93b9ab9eed56a0659305b663db985291f288c352991c1014c523935e36"


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:
        return None


def _object(items: list[tuple[str, Any]]) -> dict:
    result = dict(items)
    if len(result) != len(items):
        raise ValueError("duplicate JSON key")
    return result


def _json_document(data: bytes) -> dict:
    if not 0 < len(data) <= JSON_MAX_BYTES:
        raise ValueError("invalid JSON document size")
    result = json.loads(data, object_pairs_hook=_object)
    json.dumps(result, allow_nan=False)  # also rejects exponent overflow, NaN and Infinity
    if not isinstance(result, dict):
        raise ValueError("expected JSON object")
    return result


def _planner_url(url: str) -> str:
    try:
        parsed = urlsplit(url)
        if (parsed.scheme == "http" and parsed.hostname == "127.0.0.1" and parsed.port
                and parsed.port != 8765 and parsed.path == "/api/algorithm/sitl-preview"
                and not parsed.username and not parsed.password and not parsed.fragment
                and not parsed.query
                and not any(char.isspace() or ord(char) < 32 for char in url)):
            return url
    except ValueError:
        pass
    raise ValueError("SITL planner requires http://127.0.0.1:<port>/api/algorithm/sitl-preview on a separate port")


def validate_isolated_registry(registry: Any) -> None:
    handles = registry.list_vehicles()
    if len(handles) != len(NODE_IDS) or {h.config.node_id for h in handles} != NODE_IDS:
        raise SitlPlanBlocked("three_local_sitl_nodes_required")
    for handle in handles:
        cfg = handle.config
        system = int(cfg.node_id[-2:])
        expected = f"udpin:127.0.0.1:{14539 + system}"
        if (not cfg.enabled or cfg.backend != "px4_sitl" or cfg.backend_mode != "sitl"
                or cfg.system_id != system or cfg.component_id != 1 or cfg.endpoint != expected
                or cfg.telemetry_endpoint != expected):
            raise SitlPlanBlocked("three_local_sitl_nodes_required", node_id=cfg.node_id)


@dataclass(frozen=True)
class ReviewedPlan:
    plan: dict
    snapshot_id: str
    simulation_run_id: str
    safety_sha256: str
    expires_at: float
    full_plan: dict | None = None
    repeat_sortie_enabled: bool = False


class SitlMission:
    def __init__(self, planner_url: str, safety_file: Path, *, registry: Any, store: Any,
                 provider: Callable[[dict], dict] | None = None,
                 clock: Callable[[], float] = time.monotonic,
                 expected_run_id: str | None = None,
                 single_vehicle_trial: str | None = None,
                 sleep: Callable[[float], None] = time.sleep) -> None:
        self.planner_url = _planner_url(planner_url)
        validate_isolated_registry(registry)
        self.safety_file, self.registry, self.store = safety_file, registry, store
        self.provider = provider or self._request_candidate
        self.clock = clock
        self.sleep = sleep
        self.expected_run_id = expected_run_id
        if single_vehicle_trial not in (None, "UAV-01"):
            raise ValueError("only UAV-01 is supported for the isolated SITL trial")
        self.single_vehicle_trial = single_vehicle_trial
        self.execution_lock = Lock()
        self._cache_lock = Lock()
        self._previews: OrderedDict[str, ReviewedPlan] = OrderedDict()
        self._calibration_scope: SitlTrialCalibrationScope | None = None
        if expected_run_id and (single_vehicle_trial == "UAV-01" or self.safety_file.is_file()):
            manifest, _, digest = self._approval()
            if self.repeat_sortie_enabled(manifest):
                if (self.registry.scene_id != SINGLE_RETURN_TRIAL_SCENE_ID or not self.registry.scene
                        or self.registry.scene.get("map_version") != manifest["map_version"]):
                    raise SitlPlanBlocked("simulation_approval_scene_mismatch")
                authorization_scope = (THREE_SERIAL_CALIBRATION_SCOPE if self._is_three_serial(manifest)
                                       else SINGLE_TRIAL_CALIBRATION_SCOPE)
                self._calibration_scope = SitlTrialCalibrationScope(
                    expected_run_id, manifest["scene_id"], manifest["map_version"], manifest["world_sha256"], digest,
                    authorization_scope,
                )
                self.store.configure_trial_calibration(self._calibration_scope)

    def _request_candidate(self, payload: dict) -> dict:
        request = Request(self.planner_url, data=json.dumps(payload, allow_nan=False).encode("utf-8"),
                          headers={"Content-Type": "application/json", "Accept": "application/json"}, method="POST")
        # Disable environment proxies and redirects; the operator configured a local provider.
        opener = build_opener(ProxyHandler({}), _NoRedirect())
        try:
            with opener.open(request, timeout=ALGORITHM_TIMEOUT_S) as response:
                document = response.read(JSON_MAX_BYTES + 1)
        except (URLError, OSError, TimeoutError) as exc:
            raise SitlPlanBlocked("algorithm_provider_unavailable") from exc
        try:
            return _json_document(document)
        except (ValueError, RecursionError) as exc:
            raise SitlPlanBlocked("invalid_algorithm_response") from exc

    def _approval(self) -> tuple[dict, dict, str]:
        try:
            with self.safety_file.open("rb") as stream:
                data = stream.read(JSON_MAX_BYTES + 1)
            manifest = _json_document(data)
        except FileNotFoundError as exc:
            raise SitlPlanBlocked("simulation_approval_unavailable") from exc
        except (OSError, ValueError, RecursionError) as exc:
            raise SitlPlanBlocked("simulation_approval_invalid") from exc
        routes = approved_routes(manifest)
        digest = hashlib.sha256(data).hexdigest()
        if self._is_three_serial(manifest):
            provenance = manifest.get("policy_provenance")
            if (digest != THREE_SERIAL_APPROVAL_SHA256 or not isinstance(provenance, dict)
                    or provenance.get("policy_id") != THREE_SERIAL_POLICY_ID
                    or manifest["scene_id"] != SINGLE_RETURN_TRIAL_SCENE_ID
                    or "single_vehicle_trial_node_id" in manifest["live_conditions"]
                    or LANDING_ENTRY_3D_FIELD in manifest["live_conditions"]):
                raise SitlPlanBlocked("simulation_three_serial_approval_unrecognized", approval_sha256=digest)
            if self.single_vehicle_trial is not None or not self.expected_run_id:
                raise SitlPlanBlocked("sitl_three_serial_trial_context_required")
        if LANDING_ENTRY_3D_FIELD in manifest["live_conditions"] and self.single_vehicle_trial != "UAV-01":
            raise SitlPlanBlocked("sitl_single_vehicle_trial_required", node_id="UAV-01")
        if self.single_vehicle_trial is not None and (
            manifest["live_conditions"].get("single_vehicle_trial_node_id") != self.single_vehicle_trial
            or next(iter(routes)) != self.single_vehicle_trial
        ):
            raise SitlPlanBlocked("sitl_single_vehicle_trial_not_approved", node_id=self.single_vehicle_trial)
        if self._calibration_scope is not None and self._calibration_scope.approval_sha256 != digest:
            raise SitlPlanBlocked("simulation_approval_changed")
        return manifest, routes, digest

    def _live_run(self, manifest: dict) -> str:
        evidence = self.store.fresh_simulation_run_evidence()
        if not evidence:
            raise SitlPlanBlocked("fresh_simulation_health_required")
        if self.expected_run_id is not None and evidence["run_id"] != self.expected_run_id:
            raise SitlPlanBlocked("simulation_run_changed")
        if (self.registry.scene_id != manifest["scene_id"] or self.registry.scene is None
                or self.registry.scene.get("map_version") != manifest["map_version"]
                or any(evidence.get(key) != manifest[key] for key in ("scene_id", "map_version", "world_sha256"))):
            raise SitlPlanBlocked("simulation_approval_scene_mismatch")
        world = evidence.get("world")
        models = evidence.get("models")
        model_rows = {row.get("node_id"): row.get("status") for row in models
                      if isinstance(row, dict) and isinstance(row.get("node_id"), str)} if isinstance(models, list) else {}
        if (evidence.get("clock_advancing") is not True or not isinstance(world, dict)
                or world.get("status") != "ready" or any(model_rows.get(node) != "ready" for node in NODE_IDS)):
            raise SitlPlanBlocked("simulation_not_ready")
        return evidence["run_id"]

    def _fleet(self, run_id: str, manifest: dict, routes: dict, *, airborne_node: str | None = None,
               pending_parked_calibrations: list[str] | None = None,
               dispatch_action_id: str | None = None, standby_node: str | None = None,
               readiness_samples: dict | None = None) -> list[dict]:
        """Cached observations only; verify every parked vehicle, including earlier sorties."""
        nodes, reasons = check_peer_isolation(self.registry)
        if readiness_samples is not None:
            readiness_samples.update({node: self._parked_observation(entry["state_evidence"])
                                      for node, entry in sorted(nodes.items())})
        if airborne_node is not None:
            reasons = [reason for reason in reasons if reason != f"fresh_disarmed_evidence_unavailable:{airborne_node}"]
        if dispatch_action_id is not None and airborne_node is not None:
            handle = self.registry.get_vehicle(airborne_node)
            with handle.state_lock:
                state = handle.runtime_state
                owns_landing = (state.active_action_id == dispatch_action_id and state.active_action == "land"
                                and state.autonomous_action_id is None)
            if not owns_landing:
                raise SitlPlanBlocked("reviewed_landing_action_lease_lost", node_id=airborne_node)
            reasons = [reason for reason in reasons if reason != f"node_busy:{airborne_node}"]
        if reasons:
            examined = {reason.partition(":")[2] for reason in reasons}
            raise SitlPlanBlocked("fleet_not_ready", reason_codes=reasons, peer_observations={
                node: self._parked_observation(nodes[node]["state_evidence"]) for node in sorted(examined & nodes.keys())
            })
        result = []
        for handle in self.registry.list_vehicles():
            node_id = handle.config.node_id
            state = nodes[node_id]["state_evidence"]
            is_airborne = node_id == airborne_node
            if is_airborne:
                if (state.get("fresh") is not True or state.get("armed") is not True
                        or state.get("landed_fresh") is not True or state.get("landed_state") != 2):
                    raise SitlPlanBlocked("current_airborne_evidence_required", node_id=node_id)
            elif state.get("landed_fresh") is not True or state.get("landed_state") != 1:
                raise SitlPlanBlocked("fresh_landed_evidence_required", node_id=node_id,
                                      peer_observations={node_id: self._parked_observation(state)})
            context = self.store.ground_landing_context(node_id)
            ground = None
            if not context:
                if pending_parked_calibrations is None or is_airborne:
                    raise SitlPlanBlocked("ground_reference_unavailable", node_id=node_id)
                calibration, status = self.store.coordinate_calibration(node_id)
                if (not calibration or status not in {"stale", "calibrated"}
                        or self.store.calibration_remaining_ms(calibration) > 0):
                    raise SitlPlanBlocked("ground_reference_unavailable", node_id=node_id)
            else:
                calibration, ground = context
            reported = handle.session.local_position_evidence()
            identity = handle.session.telemetry_health_evidence()
            local = reported.get("local_position") or {}
            sequence = reported.get("position_sequence")
            epoch = reported.get("position_epoch")
            age = reported.get("position_age_ms")
            limits = manifest["live_conditions"]
            if (calibration.get("context", {}).get("run_id") != run_id
                    or calibration.get("scene_id") != manifest["scene_id"]
                    or calibration.get("map_version") != manifest["map_version"]
                    or (context is None and calibration.get("world_sha256") is not None
                        and calibration["world_sha256"] != manifest["world_sha256"])
                    or (ground is not None and (ground.get("world_sha256") != manifest["world_sha256"]
                        or ground.get("world_sha256_scheme") != "sha256-lf-v1"
                        or ground.get("surface_id") != limits["landing_surface_id"]))
                    or reported.get("stale") is not False or not isinstance(reported.get("sample_timestamp"), str)
                    or type(age) not in (int, float) or not 0 <= age <= limits["max_pose_wall_time_gap_s"] * 1000
                    or type(sequence) is not int or type(epoch) is not int
                    or epoch != calibration.get("session_position_epoch")
                    or identity.get("heartbeat_fresh") is not True or identity.get("telemetry_fresh") is not True
                    or identity.get("system_id") != handle.config.system_id
                    or identity.get("component_id") != handle.config.component_id):
                raise SitlPlanBlocked("current_calibrated_position_required", node_id=node_id)
            raw = position({"north_m": local.get("x_m"), "east_m": local.get("y_m"),
                            "down_m": local.get("z_down_m")}, "local_position")
            if context is None:
                # Heartbeat, identity, landed/disarmed, local pose and epoch
                # still have to pass. Never use this expired transform for pad checks.
                assert pending_parked_calibrations is not None
                pending_parked_calibrations.append(node_id)
                continue
            offset = calibration["translation_scene_ned_m"]
            point = {axis: raw[axis] + offset[direction] for axis, direction in zip(AXES, ("north", "east", "down"))}
            start = routes[node_id]["start"]
            if not is_airborne and math.dist(tuple(point.values()), tuple(start.values())) > routes[node_id]["tolerance"]:
                raise SitlPlanBlocked("launch_position_outside_approval", node_id=node_id)
            if node_id == standby_node and _mode(state) == _AUTO_LAND:
                raise SitlPlanBlocked("sortie_standby_mode_required", node_id=node_id, observed_mode="AUTO_LAND")
            result.append({
                "node_id": node_id, "connected": True, "stale": False, "armed": is_airborne, "landed": not is_airborne,
                "spatial": {"frame": "scene_ned", "public_position_usable": True, "position_m": point,
                            "sample_timestamp": reported["sample_timestamp"],
                            "position_sequence": sequence, "position_epoch": epoch,
                            **({"velocity_ned_mps": reported.get("velocity_ned_mps"), "mode": state.get("mode")}
                               if is_airborne else {})},
            })
        return result

    @staticmethod
    def _parked_observation(state: dict) -> dict:
        return {name: state.get(name) for name in ("fresh", "armed", "landed_fresh", "landed_state",
                                                   "heartbeat_sample", "landed_sample", "mode")}

    @staticmethod
    def _is_three_serial(manifest: dict) -> bool:
        return manifest.get("scope") == THREE_SERIAL_APPROVAL_SCOPE

    def repeat_sortie_enabled(self, manifest: dict) -> bool:
        return (self._is_three_serial(manifest)
                or (self.single_vehicle_trial == "UAV-01" and manifest["scene_id"] == SINGLE_RETURN_TRIAL_SCENE_ID
                    and LANDING_ENTRY_3D_FIELD in manifest["live_conditions"]))

    @staticmethod
    def _recoverable_parked_gap(exc: SitlPlanBlocked) -> bool:
        # A missing current observation differs from positive evidence of
        # armed, airborne, identity mismatch, a busy lease or a dead session.
        observed = exc.detail.get("peer_observations") or {}
        if not observed or any(row["armed"] is True or row["landed_state"] not in (None, 1)
                               or (row.get("heartbeat_sample") or {}).get("identity_error")
                               for row in observed.values()):
            return False
        if exc.code == "fresh_landed_evidence_required":
            return all(row["landed_fresh"] is not True for row in observed.values())
        reasons = exc.detail.get("reason_codes") or []
        return (exc.code == "fleet_not_ready" and bool(reasons)
                and all(reason.startswith("fresh_disarmed_evidence_unavailable:") for reason in reasons)
                and all(row["fresh"] is not True for row in observed.values()))

    def _await_parked_fleet(self, *, manifest: dict, routes: dict, digest: str, run_id: str, phase: str,
                            standby_node: str, expires_at: float | None = None) -> tuple[list[dict], dict]:
        """Wait for a single complete current snapshot, never merge earlier passes."""
        started = self.clock()
        budget = started + PARKED_READINESS_WAIT_S
        deadline = min(budget, expires_at) if expires_at is not None else budget
        attempts = []
        while True:
            observed: dict = {}
            try:
                if expires_at is not None and self.clock() >= expires_at:
                    raise SitlPlanBlocked("sitl_preview_expired")
                current, _, current_digest = self._approval()
                if current_digest != digest:
                    raise SitlPlanBlocked("simulation_approval_changed")
                if self.store.active_simulation_run_id() != run_id or self._live_run(current) != run_id:
                    raise SitlPlanBlocked("simulation_run_changed")
                fleet = self._fleet(run_id, manifest, routes, standby_node=standby_node, readiness_samples=observed)
                if self.clock() > deadline:
                    code = "sitl_preview_expired" if expires_at is not None and self.clock() >= expires_at else "fleet_readiness_budget_exhausted"
                    raise SitlPlanBlocked(code)
            except SitlPlanBlocked as exc:
                blocked = exc
            else:
                blocked = None
            now = self.clock()
            elapsed_ms = round((now - started) * 1000)
            attempts.append({"elapsed_ms": elapsed_ms, "failure_reason": blocked.code if blocked else None,
                             "reason_codes": blocked.detail.get("reason_codes", []) if blocked else [],
                             "peer_observations": observed})
            evidence = {"phase": phase, "simulation_run_id": run_id, "waited_ms": elapsed_ms,
                        "budget_ms": max(0, round((deadline - started) * 1000)), "retry_count": len(attempts) - 1,
                        "attempts": attempts}
            if blocked is None:
                return fleet, evidence
            if now >= deadline or not self._recoverable_parked_gap(blocked):
                raise SitlPlanBlocked(blocked.code, **blocked.detail, preflight_wait=evidence)
            self.sleep(min(PARKED_READINESS_POLL_S, deadline - now))

    def preview(self, objective: str) -> dict:
        if self.execution_lock.locked():
            raise SitlPlanBlocked("sitl_mission_busy")
        manifest, routes, digest = self._approval()
        run_id = self._live_run(manifest)
        readiness = None
        repeat_sortie_enabled = self.repeat_sortie_enabled(manifest)
        if repeat_sortie_enabled:
            fleet, readiness = self._await_parked_fleet(manifest=manifest, routes=routes, digest=digest,
                                                      run_id=run_id, phase="preview", standby_node=next(iter(routes)))
        else:
            fleet = self._fleet(run_id, manifest, routes)
        context = {
            "snapshot_id": uuid4().hex, "simulation_run_id": run_id, "safety_evidence_id": manifest["evidence_id"],
            **{key: manifest[key] for key in ("scene_id", "map_version", "coordinate_frame", "world_sha256")},
            "fleet": fleet,
        }
        proposal_bundle = self.provider({"contract_version": "1.0", "objective": objective, "context": deepcopy(context)})
        preview_id = PREVIEW_ID_PREFIX + uuid4().hex
        plan, candidate = compile_proposal(proposal_bundle, current=context, plan_id=preview_id)
        if candidate.get("candidate_id") != manifest["candidate_id"]:
            raise SitlPlanBlocked("candidate_not_approved_by_simulation")
        plan = bind_approved_return_parameters(plan, routes)
        plan.update(candidate_id=manifest["candidate_id"], safety_evidence_id=manifest["evidence_id"],
                    world_sha256=manifest["world_sha256"], approval_revision=manifest["approval_revision"])
        if self._is_three_serial(manifest):
            plan["policy_provenance"] = deepcopy(manifest["policy_provenance"])
        full_plan = None
        if self.single_vehicle_trial is not None:
            full_plan = plan
            plan = {**plan, "single_vehicle_trial_node_id": self.single_vehicle_trial,
                    "mission_type": "sitl_single_vehicle_return_trial",
                    "steps": [step for step in plan["steps"] if step["node_id"] == self.single_vehicle_trial]}
        # The upstream response can take seconds. The same current run and
        # approved evidence must still exist before offering this for review.
        current_manifest, _, current_digest = self._approval()
        if current_digest != digest or self._live_run(current_manifest) != run_id:
            raise SitlPlanBlocked("sitl_preview_context_changed")
        review = ReviewedPlan(deepcopy(plan), context["snapshot_id"], run_id, digest, self.clock() + REVIEW_TTL_S,
                              deepcopy(full_plan), repeat_sortie_enabled)
        with self._cache_lock:
            self._previews[preview_id] = review
            if len(self._previews) > MAX_PENDING_PREVIEWS:
                self._previews.popitem(last=False)
        return {"contract_version": "1.0", "result": "ready", "execution_authorized": False,
                "plan_source": "algorithm", "candidate": candidate, "plan": plan, "preview_id": preview_id,
                "snapshot_id": review.snapshot_id, "simulation_run_id": run_id, "approval_expires_in_s": REVIEW_TTL_S,
                "failure_reason": None, "detail": None, **({"preflight_wait": readiness} if readiness else {})}

    def reviewed_plan(self, preview_id: str) -> ReviewedPlan | None:
        with self._cache_lock:
            return deepcopy(self._previews.get(preview_id))

    def recheck(self, review: ReviewedPlan, *, launch_node: str | None = None) -> dict | None:
        if launch_node is None and self.clock() >= review.expires_at:
            raise SitlPlanBlocked("sitl_preview_expired")
        if self.store.active_simulation_run_id() != review.simulation_run_id:
            raise SitlPlanBlocked("simulation_run_changed")
        manifest, routes, digest = self._approval()
        if digest != review.safety_sha256:
            raise SitlPlanBlocked("simulation_approval_changed")
        if self._live_run(manifest) != review.simulation_run_id:
            raise SitlPlanBlocked("simulation_run_changed")
        check_approved_schedule(review.full_plan or review.plan, routes)
        if not self.repeat_sortie_enabled(manifest):
            self._fleet(review.simulation_run_id, manifest, routes)
            return None
        if launch_node is None:
            # One wait budget per confirmed sortie, at its TAKEOFF guard.
            return None
        _, readiness = self._await_parked_fleet(manifest=manifest, routes=routes, digest=digest,
                                                run_id=review.simulation_run_id, phase="before_takeoff",
                                                standby_node=launch_node,
                                                expires_at=review.expires_at if launch_node == next(iter(routes)) else None)
        return readiness

    def guard_context(self, review: ReviewedPlan) -> tuple[dict, dict]:
        if self.store.active_simulation_run_id() != review.simulation_run_id:
            raise SitlPlanBlocked("simulation_run_changed")
        manifest, routes, digest = self._approval()
        if digest != review.safety_sha256:
            raise SitlPlanBlocked("simulation_approval_changed")
        return manifest, routes


def _timestamp(value: Any) -> float | None:
    if not isinstance(value, str):
        return None
    try:
        stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return stamp.timestamp() if stamp.tzinfo is not None else None
    except (ValueError, OverflowError, OSError):
        return None


def _speed(value: Any) -> dict[str, float] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 3:
        return None
    try:
        vx, vy, vz = (finite_number(v, "velocity_ned_mps") for v in value)
    except SitlPlanBlocked:
        return None
    horizontal = math.hypot(vx, vy)
    return {"horizontal": horizontal, "vertical": abs(vz)} if math.isfinite(horizontal) else None


_AUTO_LAND = (PX4_CUSTOM_MAIN_MODE_AUTO, PX4_CUSTOM_SUB_MODE_AUTO_LAND)
_AUTO_LOITER = (PX4_CUSTOM_MAIN_MODE_AUTO, PX4_CUSTOM_SUB_MODE_AUTO_LOITER)
_POSCTL = (PX4_CUSTOM_MAIN_MODE_POSCTL, 0)


def _mode(state: dict) -> tuple[int | None, int | None]:
    mode = state.get("mode") or {}
    return mode.get("main_mode"), mode.get("sub_mode")


@dataclass(frozen=True)
class ReturnHandoff:
    epoch: int
    restored_cursor: int
    settled_at: float
    calibration: dict
    ground: dict


@dataclass(frozen=True)
class PreparedLanding:
    entry: dict
    calibration: dict
    ground: dict


class SitlFlightGuard:
    """Compare the reviewed trajectory against cached evidence at flight phase boundaries."""

    def __init__(self, mission: SitlMission, review: ReviewedPlan) -> None:
        self.mission, self.review = mission, review
        steps = review.plan["steps"]
        self._return_steps = {step["node_id"]: steps[i - 1]["step_id"]
                              for i, step in enumerate(steps) if step["action_type"] == "land"}
        self._return_contexts: dict[str, tuple[dict, dict]] = {}
        self._returns: dict[str, ReturnHandoff] = {}
        self._land_steps = {step["node_id"]: step["step_id"] for step in steps if step["action_type"] == "land"}
        self._landing_entries: dict[str, PreparedLanding] = {}
        self._launch_readiness: dict[str, dict] = {}
        self._trial = (review.repeat_sortie_enabled or (mission.single_vehicle_trial == "UAV-01"
                       and review.plan["scene_id"] == SINGLE_RETURN_TRIAL_SCENE_ID))
        self._takeoff_calibration: dict[str, dict] = {}

    def _check_trial_calibration(self, node_id: str, *, at_takeoff: bool = False,
                                 context: tuple[dict, dict] | None = None) -> dict:
        context = context if context is not None else self.mission.store.ground_landing_context(node_id)
        if context is None:
            raise SitlPlanBlocked("ground_reference_unavailable", node_id=node_id)
        proof = self.mission.store.managed_calibration_validity(context[0])
        launch = self._takeoff_calibration.get(node_id)
        if (proof is None or proof["simulation_run_id"] != self.review.simulation_run_id
                or (not at_takeoff and (launch is None or proof["segment_id"] != launch["segment_id"]))):
            raise SitlPlanBlocked("sitl_calibration_continuity_broken", node_id=node_id,
                                  takeoff_calibration=launch, current_calibration=proof)
        return proof

    def before(self, step: Any) -> None:
        if step.action_type == "takeoff":
            readiness = self.mission.recheck(self.review, launch_node=step.node_id)
            if readiness is not None:
                self._launch_readiness[step.node_id] = readiness
            if self._trial:
                self._takeoff_calibration[step.node_id] = self._check_trial_calibration(step.node_id, at_takeoff=True)
            return
        if step.action_type == "land":
            self._landing_entries[step.node_id] = self._check_descent_entry(step.node_id)
            return
        manifest, _ = self.mission.guard_context(self.review)
        if self._trial:
            self._check_trial_calibration(step.node_id)
        if step.step_id == self._return_steps.get(step.node_id):
            context = self.mission.store.ground_landing_context(step.node_id)
            if context is None or context[1].get("world_sha256") != manifest["world_sha256"]:
                raise SitlPlanBlocked("ground_reference_unavailable", node_id=step.node_id)
            self._return_contexts[step.node_id] = context

    def _descent_pose(self, node_id: str, sample: dict, manifest: dict, routes: dict, ground: dict) -> dict:
        mode = sample.get("mode") or {}
        if (mode.get("main_mode"), mode.get("sub_mode")) != (
            PX4_CUSTOM_MAIN_MODE_AUTO, PX4_CUSTOM_SUB_MODE_AUTO_LOITER,
        ):
            raise SitlPlanBlocked("landing_entry_not_settled", node_id=node_id, reason="auto_loiter_not_confirmed")
        limits = routes[node_id]["steps"][-2]["params"]
        point, pad = sample["position_m"], routes[node_id]["start"]
        horizontal_error = math.hypot(point["north_m"] - pad["north_m"], point["east_m"] - pad["east_m"])
        return_error = math.dist(tuple(point[axis] for axis in AXES), tuple(limits[axis] for axis in AXES))
        entry_3d_limit = (manifest["live_conditions"].get(LANDING_ENTRY_3D_FIELD, limits["arrival_tolerance_m"])
                          if self._trial else limits["arrival_tolerance_m"])
        if horizontal_error > routes[node_id]["landing_tolerance"] or return_error > entry_3d_limit:
            raise SitlPlanBlocked("landing_entry_position_drift", node_id=node_id,
                                  horizontal_error_m=horizontal_error, return_error_m=return_error,
                                  horizontal_limit_m=routes[node_id]["landing_tolerance"],
                                  return_3d_limit_m=entry_3d_limit)
        speed = _speed(sample.get("velocity_ned_mps"))
        if speed is None or speed["horizontal"] > limits["max_horizontal_mps"] or speed["vertical"] > limits["max_vertical_mps"]:
            raise SitlPlanBlocked("landing_entry_not_settled", node_id=node_id,
                                  reason="return_speed_unavailable_or_outside_approval", speed_mps=speed)
        agl = ground["ground_down_m"] - point["down_m"]
        lower, upper = manifest["live_conditions"]["landing_entry_altitude_agl_m"]
        if not lower <= agl <= upper:
            raise SitlPlanBlocked("landing_entry_outside_approval", node_id=node_id, altitude_agl_m=agl)
        return {"altitude_agl_m": agl, "horizontal_error_m": horizontal_error, "return_error_m": return_error,
                "horizontal_limit_m": routes[node_id]["landing_tolerance"], "return_3d_limit_m": entry_3d_limit,
                "speed_mps": speed}

    def _check_descent_entry(self, node_id: str) -> PreparedLanding:
        if node_id not in self._returns:
            raise SitlPlanBlocked("verified_return_sample_required", node_id=node_id)
        handoff = self._returns[node_id]
        started = self.mission.clock()
        hover_started_at = None
        waited_for_parked = set()
        while True:
            manifest, routes = self.mission.guard_context(self.review)
            run_id = self.review.simulation_run_id
            pending_parked = []
            fleet = self.mission._fleet(run_id, manifest, routes, airborne_node=node_id,
                                       pending_parked_calibrations=pending_parked if self._trial else None)
            waited_for_parked.update(pending_parked)
            sample = next(row["spatial"] for row in fleet if row["node_id"] == node_id)
            if sample["position_epoch"] != handoff.epoch:
                raise SitlPlanBlocked("verified_return_sample_required", node_id=node_id)
            elapsed = self.mission.clock() - started
            sample_time = _timestamp(sample["sample_timestamp"])
            if (sample["position_sequence"] <= handoff.restored_cursor or sample_time is None
                    or sample_time <= handoff.settled_at):
                if elapsed >= LAND_POST_RESTORE_SAMPLE_WAIT_S:
                    raise SitlPlanBlocked("landing_entry_not_settled", node_id=node_id,
                                          reason="fresh_post_restore_sample_required")
                self.mission.sleep(0.10)
                continue
            ground_context = self.mission.store.ground_landing_context(node_id)
            if (ground_context is None or ground_context[1] != handoff.ground
                    or not self.mission.store.calibration_matches_action_reference(handoff.calibration, ground_context[0])):
                raise SitlPlanBlocked("ground_reference_changed_or_stale", node_id=node_id)
            calibration, ground = ground_context
            validity = self._check_trial_calibration(node_id, context=ground_context) if self._trial else None
            pose_proof = self._descent_pose(node_id, sample, manifest, routes, ground)

            # No command is sent during this bounded hold. Each check still
            # requires a fresh, same-epoch post-restore pose and speed.
            hover_started_at = sample_time if hover_started_at is None else hover_started_at
            capture = (calibration.get("evidence") or {}).get("capture_window")
            begin = _timestamp(capture.get("started_at")) if isinstance(capture, dict) else None
            end = _timestamp(capture.get("finished_at")) if isinstance(capture, dict) else None
            published = _timestamp(calibration.get("source_timestamp"))
            remaining = self.mission.store.calibration_remaining_ms(calibration)
            if validity is not None:
                remaining = min(remaining, validity["remaining_ms"])
            version_changed = calibration["calibration_version"] != handoff.calibration["calibration_version"]
            capture_within_hover = (
                begin is not None and end is not None and published is not None
                and hover_started_at <= begin < end <= min(sample_time, published)
            )
            renewed_during_hover = version_changed and capture_within_hover
            if (not pending_parked and elapsed <= LAND_HANDOFF_WAIT_S
                    and remaining >= LAND_MINIMUM_CALIBRATION_MS and (self._trial or renewed_during_hover)):
                entry = {**sample, **pose_proof, "simulation_run_id": run_id,
                         "post_restore_position_cursor": handoff.restored_cursor,
                         **({"parked_peers_awaited": sorted(waited_for_parked),
                             "handoff_wait_ms": round(elapsed * 1000)} if self._trial else {}),
                        "landing_calibration": {"calibration_version": calibration["calibration_version"],
                                                "source_timestamp": calibration["source_timestamp"],
                                                "capture_window": capture, "remaining_ms": remaining,
                                                "required_remaining_ms": LAND_MINIMUM_CALIBRATION_MS,
                                                "renewed_during_hover": renewed_during_hover,
                                                "same_as_handoff": not version_changed,
                                                "version_changed_from_handoff": version_changed,
                                                "capture_within_hover_window": capture_within_hover}}
                return PreparedLanding(entry, calibration, ground)
            if elapsed >= LAND_HANDOFF_WAIT_S:
                if pending_parked:
                    raise SitlPlanBlocked("ground_reference_unavailable", node_id=pending_parked[0],
                                          pending_parked_node_ids=pending_parked, waited_ms=round(elapsed * 1000))
                raise SitlPlanBlocked("landing_calibration_renewal_unavailable", node_id=node_id,
                                      remaining_ms=remaining, required_remaining_ms=LAND_MINIMUM_CALIBRATION_MS)
            self.mission.sleep(0.10)

    def recheck_landing_dispatch(self, node_id: str, request_id: str, trace_id: str, action_id: str) -> tuple[dict, dict]:
        """Use only the prepared context, immediately before the adapter is invoked."""
        prepared = self._landing_entries.get(node_id)
        step_id = self._land_steps.get(node_id)
        if prepared is None or step_id is None:
            raise SitlPlanBlocked("reviewed_landing_evidence_required", node_id=node_id)
        identity = plan_step_identity(self.review.plan["plan_id"], step_id)
        if (request_id, trace_id) != (identity["request_id"], identity["trace_id"]):
            raise SitlPlanBlocked("reviewed_landing_evidence_required", node_id=node_id)
        manifest, routes = self.mission.guard_context(self.review)
        self.mission._live_run(manifest)
        fleet = self.mission._fleet(self.review.simulation_run_id, manifest, routes, airborne_node=node_id,
                                    dispatch_action_id=action_id)
        context = self.mission.store.ground_landing_context(node_id)
        if context is None:
            raise SitlPlanBlocked("ground_reference_unavailable", node_id=node_id)
        calibration, ground = context
        if (ground != prepared.ground
                or any(calibration.get(key) != prepared.calibration.get(key)
                       for key in ("calibration_version", "source_timestamp", "session_position_epoch"))
                or not self.mission.store.calibration_matches_action_reference(prepared.calibration, calibration)):
            raise SitlPlanBlocked("ground_reference_changed_or_stale", node_id=node_id)
        remaining = self.mission.store.calibration_remaining_ms(calibration)
        if self._trial:
            proof = self._check_trial_calibration(node_id, context=context)
            remaining = min(remaining, proof["remaining_ms"])
        if remaining < LAND_MINIMUM_CALIBRATION_MS:
            raise SitlPlanBlocked("landing_calibration_renewal_unavailable", node_id=node_id,
                                  remaining_ms=remaining, required_remaining_ms=LAND_MINIMUM_CALIBRATION_MS)
        sample = next(row["spatial"] for row in fleet if row["node_id"] == node_id)
        if (sample["position_epoch"] != prepared.entry["position_epoch"]
                or sample["position_sequence"] < prepared.entry["position_sequence"]):
            raise SitlPlanBlocked("landing_entry_not_settled", node_id=node_id, reason="reviewed_entry_sample_changed")
        pose = self._descent_pose(node_id, sample, manifest, routes, ground)
        prepared.entry["dispatch_recheck"] = {**pose, "sample_timestamp": sample["sample_timestamp"],
                                             "position_epoch": sample["position_epoch"],
                                             "position_sequence": sample["position_sequence"],
                                             "calibration_version": calibration["calibration_version"],
                                             "remaining_ms": remaining}
        return context

    def after(self, step: Any, outcome: StepOutcome) -> StepOutcome:
        if step.action_type == "takeoff" and step.node_id in self._launch_readiness:
            outcome = replace(outcome, evidence={**outcome.evidence,
                                                "preflight_wait": self._launch_readiness[step.node_id]})
        if self._trial and step.action_type == "land":
            # Keep evidence from the dispatch guard even if the adapter or
            # the closing proof subsequently fails. This is not touchdown evidence.
            outcome = replace(outcome, evidence={
                **outcome.evidence,
                "sitl_landing_entry": self._landing_entries[step.node_id].entry,
                "sitl_calibration_at_takeoff": self._takeoff_calibration.get(step.node_id),
            })
        if not outcome.ok:
            return outcome
        if self._trial and step.action_type != "land":
            try:
                self._check_trial_calibration(step.node_id)
            except SitlPlanBlocked as exc:
                return replace(outcome, ok=False, result="fail", failure_reason=exc.code,
                               evidence={**outcome.evidence, **exc.detail})
        node_id, raw = step.node_id, outcome.raw
        if step.step_id == self._return_steps.get(node_id):
            arrival, calibration = raw.get("completion_evidence"), raw.get("arrival_calibration")
            sample = arrival.get("position_sample") if isinstance(arrival, dict) else None
            identity = plan_step_identity(self.review.plan["plan_id"], step.step_id)
            restored = raw.get("restored")
            captured = self._return_contexts.get(node_id)
            sample_time = _timestamp(sample.get("sample_timestamp")) if isinstance(sample, dict) else None
            speed = _speed(sample.get("velocity_ned_mps")) if isinstance(sample, dict) else None
            try:
                hold_s = finite_number(arrival.get("hold_s"), "return_hold_s") if isinstance(arrival, dict) else 0
            except SitlPlanBlocked:
                hold_s = 0
            if (isinstance(sample, dict) and isinstance(calibration, dict)
                    and captured is not None and sample_time is not None and speed is not None
                    and arrival.get("settled") is True and hold_s >= step.params["hold_s"]
                    and speed["horizontal"] <= step.params["max_horizontal_mps"]
                    and speed["vertical"] <= step.params["max_vertical_mps"]
                    and isinstance(restored, dict) and restored.get("restored") is True
                    and (restored.get("observed_main_mode"), restored.get("observed_sub_mode"))
                    == (PX4_CUSTOM_MAIN_MODE_AUTO, PX4_CUSTOM_SUB_MODE_AUTO_LOITER)
                    and raw.get("node_id") == node_id and raw.get("arrival_observed") is True
                    and raw.get("lifecycle_status") == "succeeded"
                    and all(raw.get(key) == identity[key] for key in ("request_id", "trace_id"))
                    and calibration.get("simulation_run_id") == self.review.simulation_run_id
                    and calibration.get("scene_id") == self.review.plan["scene_id"]
                    and calibration.get("map_version") == self.review.plan["map_version"]
                    and calibration.get("translation_scene_ned_m") == captured[0].get("translation_scene_ned_m")
                    and type(sample.get("position_epoch")) is int
                    and sample["position_epoch"] == calibration.get("session_position_epoch")
                    and sample["position_epoch"] == restored.get("position_epoch")
                    and type(sample.get("sequence")) is int and type(arrival.get("start_sequence")) is int
                    and type(restored.get("position_cursor")) is int and restored["position_cursor"] >= sample["sequence"]
                    and sample["sequence"] > arrival["start_sequence"]):
                self._returns[node_id] = ReturnHandoff(sample["position_epoch"], restored["position_cursor"],
                                                       sample_time, *captured)
        if step.action_type != "land":
            return outcome
        try:
            proof = self._verify_landing(step, raw)
        except SitlPlanBlocked as exc:
            return replace(outcome, ok=False, result="fail" if self._trial else outcome.result,
                           failure_reason=exc.code, evidence={**outcome.evidence, **exc.detail})
        evidence = {**outcome.evidence, "sitl_landing": proof}
        if not self.review.repeat_sortie_enabled:
            return replace(outcome, evidence=evidence)
        standby = self._restore_ground_standby(node_id, proof)
        evidence["post_landing_standby"] = standby
        if not standby["next_sortie_ready"]:
            return replace(outcome, ok=False, result="fail", failure_reason=standby["failure_reason"], evidence=evidence)
        return replace(outcome, evidence=evidence)

    def _restore_ground_standby(self, node_id: str, landing: dict) -> dict:
        """Fixed, internal cleanup of a confirmed disarmed SITL landing; never arm."""
        handle = self.mission.registry.get_vehicle(node_id)
        session = handle.session
        result = {"next_sortie_ready": False, "mode_request_attempted": False,
                  "target_mode": "AUTO_LOITER", "simulation_run_id": self.review.simulation_run_id,
                  "node_id": node_id}

        def current_parked() -> tuple[dict, int]:
            manifest, routes = self.mission.guard_context(self.review)
            self.mission._live_run(manifest)
            if handle.session is not session:
                raise SitlPlanBlocked("post_landing_session_changed", node_id=node_id)
            fleet = self.mission._fleet(self.review.simulation_run_id, manifest, routes)
            pose = next(row["spatial"] for row in fleet if row["node_id"] == node_id)
            if (pose["position_epoch"] != landing["position_epoch"]
                    or pose["position_sequence"] < landing["position_sequence"]):
                raise SitlPlanBlocked("post_landing_position_epoch_changed", node_id=node_id)
            calibration = self._check_trial_calibration(node_id)
            if calibration["segment_id"] != landing["calibration_at_completion"]["segment_id"]:
                raise SitlPlanBlocked("sitl_calibration_continuity_broken", node_id=node_id)
            state = session.autonomous_state()
            hb = state.get("heartbeat_sample") or {}
            sequence = hb.get("sequence")
            expected = {"system_id": handle.config.system_id, "component_id": handle.config.component_id}
            if (state.get("fresh") is not True or state.get("armed") is not False
                    or state.get("landed_fresh") is not True or state.get("landed_state") != 1
                    or type(sequence) is not int or hb.get("source") != expected or hb.get("identity_error")):
                raise SitlPlanBlocked("post_landing_current_disarmed_evidence_required", node_id=node_id)
            return state, sequence

        # Do not wait on another action with an old landing observation.
        try:
            with handle.action_lock:
                with handle.state_lock:
                    if handle.runtime_state.active_action is not None or handle.runtime_state.autonomous_action_id:
                        raise SitlPlanBlocked("post_landing_session_busy", node_id=node_id)
                if not session.command_lock.acquire(blocking=False):
                    raise SitlPlanBlocked("post_landing_session_busy", node_id=node_id)
                try:
                    before, seq_before = current_parked()
                    before_mode = _mode(before)
                    result["heartbeat_before"] = before["heartbeat_sample"]
                    if before_mode in (_AUTO_LOITER, _POSCTL):
                        return {**result, "next_sortie_ready": True, "already_in_standby": True,
                                "observed_mode": "AUTO_LOITER" if before_mode == _AUTO_LOITER else "POSCTL"}
                    if before_mode != _AUTO_LAND:
                        raise SitlPlanBlocked("unexpected_post_landing_mode", node_id=node_id,
                                              observed_main_mode=before_mode[0], observed_sub_mode=before_mode[1])
                    result["mode_request_attempted"] = True
                    mode = session.set_mode(main_mode=_AUTO_LOITER[0], sub_mode=_AUTO_LOITER[1],
                                            timeout_s=STANDBY_MODE_TIMEOUT_S, confirm_timeout_s=STANDBY_MODE_TIMEOUT_S,
                                            parked_land_epoch=landing["position_epoch"])
                    result["mode_confirmation"] = {key: mode.get(key) for key in
                        ("confirmed", "ack", "observed_main_mode", "observed_sub_mode", "mode_command_sent")}
                    if mode.get("mode_command_sent") is False:
                        raise SitlPlanBlocked("post_landing_mode_state_changed", node_id=node_id)
                    after, seq_after = current_parked()
                    result["heartbeat_after"] = after["heartbeat_sample"]
                    if mode.get("confirmed") is not True or seq_after <= seq_before or _mode(after) != _AUTO_LOITER:
                        raise SitlPlanBlocked("post_landing_standby_not_confirmed", node_id=node_id)
                    return {**result, "next_sortie_ready": True, "already_in_standby": False, "observed_mode": "AUTO_LOITER"}
                finally:
                    session.command_lock.release()
        except SitlPlanBlocked as exc:
            return {**result, "failure_reason": exc.code, "detail": exc.detail}
        except (OSError, RuntimeError, TimeoutError) as exc:
            return {**result, "failure_reason": "post_landing_mode_request_failed", "error_class": type(exc).__name__}

    def _verify_landing(self, step: Any, raw: dict) -> dict:
        manifest, routes = self.mission.guard_context(self.review)
        node_id, limits = step.node_id, manifest["live_conditions"]
        entry = self._landing_entries[node_id].entry
        observed = raw.get("completion_evidence")
        if not isinstance(observed, dict):
            raise SitlPlanBlocked("landing_pad_completion_unverified", node_id=node_id)
        ground, reference = observed.get("ground_check"), observed.get("ground_reference")
        identity = plan_step_identity(self.review.plan["plan_id"], step.step_id)
        if (raw.get("node_id") != node_id or raw.get("lifecycle_status") != "succeeded"
                or any(raw.get(key) != identity[key] for key in ("request_id", "trace_id"))
                or observed.get("completion_reached") is not True or observed.get("armed") is not False
                or observed.get("landed_state") != 1 or observed.get("position_fresh") is not True
                or observed.get("position_epoch") != entry["position_epoch"]
                or type(observed.get("position_sequence")) is not int
                or type(observed.get("after_sequence")) is not int
                or observed["position_sequence"] <= max(observed["after_sequence"], entry["position_sequence"])
                or not isinstance(ground, dict) or ground.get("on_scene_ground") is not True
                or not isinstance(reference, dict) or reference.get("world_sha256") != manifest["world_sha256"]
                or reference.get("surface_id") != limits["landing_surface_id"]
                or type(observed.get("ground_stable_samples")) is not int
                or observed["ground_stable_samples"] < limits["landing_min_fresh_ground_pose_samples"]
                or type(observed.get("ground_stable_ms")) is not int
                or observed["ground_stable_ms"] < limits["landing_min_ground_sample_span_s"] * 1000):
            raise SitlPlanBlocked("landing_pad_completion_unverified", node_id=node_id)
        ned = ground.get("scene_position_ned_m")
        if not isinstance(ned, dict):
            raise SitlPlanBlocked("landing_pad_completion_unverified", node_id=node_id)
        proof_position = position({axis: ned.get(direction) for axis, direction in zip(AXES, ("north", "east", "down"))},
                                  "landing.position")
        target = routes[node_id]["start"]
        error = math.dist(tuple(proof_position.values()), tuple(target.values()))
        vertical = abs(proof_position["down_m"] - reference["ground_down_m"])
        if (error > min(routes[node_id]["tolerance"], limits["landing_completion_max_3d_error_m"])
                or vertical > limits["landing_ground_z_tolerance_m"]):
            raise SitlPlanBlocked("landing_pad_completion_unverified", node_id=node_id,
                                  position_error_m=error, vertical_error_m=vertical)
        # Also require every vehicle to be settled before recording the sortie as closed.
        self.mission._fleet(self.review.simulation_run_id, manifest, routes)
        closing = self._check_trial_calibration(node_id) if self._trial else None
        return {"status": "verified", "simulation_run_id": self.review.simulation_run_id,
                "scene_id": manifest["scene_id"], "map_version": manifest["map_version"],
                "node_id": node_id, "position_m": proof_position, "position_error_m": error,
                "vertical_error_m": vertical, "landed": True, "armed": False,
                "position_epoch": observed["position_epoch"], "position_sequence": observed["position_sequence"],
                "sample_timestamp": observed.get("position_sample_timestamp"),
                "ground_stable_samples": observed["ground_stable_samples"],
                "ground_stable_ms": observed["ground_stable_ms"], "entry": entry,
                **({"calibration_at_completion": closing} if closing is not None else {})}
