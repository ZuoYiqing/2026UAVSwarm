"""Compile one explicitly scheduled SITL proposal; never plan or execute."""
from __future__ import annotations

from copy import deepcopy
import math
import re
from typing import Any

from uav_runtime.http.schemas import GotoRequest, HoldPositionRequest, RequestValidationError, TakeoffRequest


PREVIEW_PATH = "/api/plans/preview"
PREVIEW_ID_PREFIX = "sitl-preview-"
NODE_IDS = frozenset({"UAV-01", "UAV-02", "UAV-03"})
SINGLE_RETURN_TRIAL_SCENE_ID = "simple_recon_v0_1"
LANDING_ENTRY_3D_FIELD = "landing_entry_max_return_3d_error_m"
AXES = ("north_m", "east_m", "down_m")
IDENTITY = (
    "snapshot_id", "simulation_run_id", "safety_evidence_id", "scene_id",
    "map_version", "coordinate_frame", "world_sha256",
)
MAX_STEPS_PER_VEHICLE = 20
RETURN_SPEED_FIELDS = ("max_horizontal_mps", "max_vertical_mps")
RETURN_SETTLING_FIELDS = ("arrival_tolerance_m", "hold_s", *RETURN_SPEED_FIELDS)
ACTION_FIELDS = {
    "TAKEOFF": {"altitude_m"},
    "GOTO": {"waypoint_id", "waypoint_role"},
    "HOLD": {"hold_s"},
    "LAND": set(),
}
ACTION_TYPE = {"TAKEOFF": "takeoff", "GOTO": "goto", "HOLD": "hold_position", "LAND": "land"}
REQUEST_TYPE = {"takeoff": TakeoffRequest, "goto": GotoRequest, "hold_position": HoldPositionRequest}
NON_FLIGHT_ACTIONS = {"ATTACK", "STRIKE", "DROP", "DEPLOY", "PAYLOAD_RELEASE"}


class SitlPlanBlocked(ValueError):
    def __init__(self, code: str, **detail: Any) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


def require_id(value: Any, field: str) -> str:
    if not isinstance(value, str) or not 1 <= len(value) <= 160 or value.strip() != value or not value:
        raise SitlPlanBlocked("invalid_sitl_identity", field=field)
    return value


def finite_number(value: Any, field: str) -> float:
    try:
        if type(value) in (int, float) and math.isfinite(value):
            return float(value)
    except OverflowError:
        pass
    raise SitlPlanBlocked("invalid_sitl_number", field=field)


def position(value: Any, field: str) -> dict[str, float]:
    if not isinstance(value, dict) or set(value) != set(AXES):
        raise SitlPlanBlocked("invalid_scene_ned_position", field=field)
    return {axis: finite_number(value[axis], f"{field}.{axis}") for axis in AXES}


def _waypoints(raw: Any) -> dict[str, dict]:
    if not isinstance(raw, list) or not 1 <= len(raw) <= len(NODE_IDS) * MAX_STEPS_PER_VEHICLE:
        raise SitlPlanBlocked("invalid_waypoints")
    result: dict[str, dict] = {}
    for row in raw:
        if not isinstance(row, dict):
            raise SitlPlanBlocked("invalid_waypoints")
        point_id = require_id(row.get("waypoint_id"), "waypoint_id")
        if point_id in result:
            raise SitlPlanBlocked("duplicate_waypoint_id", waypoint_id=point_id)
        result[point_id] = position(row.get("position_m"), "waypoint.position_m")
    return result


def _step(action: Any, *, node: str, sequence: int, points: dict, task: str) -> dict:
    if not isinstance(action, dict) or not isinstance(action.get("action_type"), str):
        raise SitlPlanBlocked("invalid_proposal_action", task_id=task)
    kind = action["action_type"]
    if kind in NON_FLIGHT_ACTIONS:
        raise SitlPlanBlocked("action_not_supported", action_type=kind)
    if kind in {"CAMERA_CAPTURE", "OBSERVE"}:
        raise SitlPlanBlocked("action_endpoint_not_implemented", action_type=kind)
    if kind not in ACTION_FIELDS:
        raise SitlPlanBlocked("unsupported_sitl_action", action_type=kind)
    expected = ACTION_FIELDS[kind] | {"action_type"}
    if set(action) != expected:
        raise SitlPlanBlocked("invalid_proposal_action_fields", task_id=task, action_type=kind,
                              missing=sorted(expected - set(action)), unexpected=sorted(set(action) - expected))
    action_type = ACTION_TYPE[kind]
    step = {"step_id": f"{node}-{sequence:02d}-{action_type}", "task_id": task,
            "node_id": node, "action_type": action_type, "params": {}}
    if kind == "GOTO":
        waypoint_id = require_id(action["waypoint_id"], "waypoint_id")
        if waypoint_id not in points:
            raise SitlPlanBlocked("waypoint_not_found", task_id=task, waypoint_id=waypoint_id)
        if action["waypoint_role"] not in ("arrival", "transit"):
            raise SitlPlanBlocked("invalid_waypoint_role", task_id=task, waypoint_id=waypoint_id)
        step.update(params=deepcopy(points[waypoint_id]), waypoint_id=waypoint_id,
                    waypoint_role=action["waypoint_role"])
    elif kind in {"TAKEOFF", "HOLD"}:
        field = next(iter(ACTION_FIELDS[kind]))
        step["params"] = {field: finite_number(action[field], field)}
    parser = REQUEST_TYPE.get(action_type)
    if parser:
        try:
            parsed = parser.from_json({"node_id": node, **step["params"]})
            if kind == "HOLD" and parsed.hold_s >= parsed.timeout_s:
                raise SitlPlanBlocked("hold_duration_exceeds_action_timeout", task_id=task)
        except (RequestValidationError, OverflowError) as exc:
            raise SitlPlanBlocked("invalid_proposal_action_parameters", task_id=task, action_type=kind) from exc
    return step


def compile_proposal(bundle: Any, *, current: dict, plan_id: str) -> tuple[dict, dict]:
    if not isinstance(bundle, dict):
        raise SitlPlanBlocked("invalid_algorithm_response")
    proposal, context = bundle.get("proposal"), bundle.get("context")
    if not isinstance(proposal, dict) or not isinstance(context, dict):
        raise SitlPlanBlocked("invalid_algorithm_response")
    if proposal.get("schema_version") != "0.2":
        raise SitlPlanBlocked("unsupported_proposal_version")
    if proposal.get("execution_authorized") is not False:
        raise SitlPlanBlocked("proposal_must_be_read_only")
    for field in IDENTITY:
        if not current.get(field) or proposal.get(field) != current[field] or context.get(field) != current[field]:
            raise SitlPlanBlocked("proposal_identity_mismatch", field=field)
    if proposal.get("status") != "proposed":
        reason = proposal.get("reason_code")
        raise SitlPlanBlocked("algorithm_rejected_proposal",
                              reason_code=reason if isinstance(reason, str) else None)
    if proposal.get("unassigned_tasks", []) != []:
        raise SitlPlanBlocked("partial_assignment_not_supported")
    mission_id = require_id(proposal.get("mission_id"), "mission_id")
    assignments = proposal.get("assignments")
    if not isinstance(assignments, list) or len(assignments) != len(NODE_IDS):
        raise SitlPlanBlocked("three_unique_assignments_required")
    by_task: dict[str, dict] = {}
    seen_nodes: set[str] = set()
    for row in assignments:
        if not isinstance(row, dict):
            raise SitlPlanBlocked("invalid_proposal_assignment")
        task = require_id(row.get("task_id"), "task_id")
        node = require_id(row.get("node_id"), "node_id")
        if task in by_task or node in seen_nodes or node not in NODE_IDS:
            raise SitlPlanBlocked("three_unique_assignments_required", task_id=task, node_id=node)
        by_task[task] = row
        seen_nodes.add(node)
    order = proposal.get("execution_order")
    if (not isinstance(order, list) or len(order) != len(by_task)
            or any(not isinstance(task, str) for task in order) or set(order) != set(by_task)):
        raise SitlPlanBlocked("explicit_execution_order_required")
    points = _waypoints(context.get("waypoints"))
    steps: list[dict] = []
    arrival_ids, arrival_positions = set(), set()
    for task in order:
        row = by_task[task]
        actions = row.get("actions")
        if not isinstance(actions, list) or not 5 <= len(actions) <= MAX_STEPS_PER_VEHICLE:
            raise SitlPlanBlocked("complete_flight_sequence_required", task_id=task)
        group = [_step(action, node=row["node_id"], sequence=i, points=points, task=task)
                 for i, action in enumerate(actions, 1)]
        types = [step["action_type"] for step in group]
        if (types[0] != "takeoff" or types[-1] != "land" or group[-2].get("waypoint_role") != "transit"
                or any(action not in {"goto", "hold_position"} for action in types[1:-1])
                or types.count("hold_position") != 1):
            raise SitlPlanBlocked("complete_flight_sequence_required", task_id=task)
        arrivals = [(i, step) for i, step in enumerate(group) if step.get("waypoint_role") == "arrival"]
        if len(arrivals) != 1 or types[arrivals[0][0] + 1] != "hold_position":
            raise SitlPlanBlocked("one_arrival_followed_by_hold_required", task_id=task)
        arrival = arrivals[0][1]
        arrival_ids.add(arrival["waypoint_id"])
        arrival_positions.add(tuple(arrival["params"][axis] for axis in AXES))
        steps.extend(group)
    if len(arrival_ids) != len(NODE_IDS) or len(arrival_positions) != len(NODE_IDS):
        raise SitlPlanBlocked("three_distinct_arrival_waypoints_required")
    return {
        "plan_id": plan_id, "intent_id": mission_id, "mission_type": "sitl_three_vehicle_arrival",
        "scene_id": current["scene_id"], "map_version": current["map_version"],
        "coordinate_frame": current["coordinate_frame"], "steps": steps,
    }, deepcopy(proposal)


def approved_routes(manifest: Any) -> dict[str, dict]:
    """Parse an independent Simulation approval, not an assertion from Algorithm."""
    if (not isinstance(manifest, dict) or manifest.get("contract_version") != "1.0"
            or manifest.get("status") != "approved" or manifest.get("coordinate_frame") != "scene_ned"
            or manifest.get("execution_authorized") is not False
            or manifest.get("world_sha256_scheme") != "sha256-lf-v1"
            or not re.fullmatch(r"[a-f0-9]{64}", str(manifest.get("world_sha256", "")))):
        raise SitlPlanBlocked("simulation_approval_invalid")
    if type(manifest.get("approval_revision")) is not int or manifest["approval_revision"] != 2:
        raise SitlPlanBlocked("simulation_approval_revision_required", required_revision=2)
    for field in ("evidence_id", "candidate_id", "scene_id", "map_version"):
        require_id(manifest.get(field), field)
    limits = manifest.get("live_conditions")
    if not isinstance(limits, dict):
        raise SitlPlanBlocked("simulation_approval_invalid", field="live_conditions")
    for field, cap in (
        ("all_parked_3d_tolerance_m", 0.4), ("landing_entry_max_horizontal_error_m", 0.3),
        ("landing_ground_z_tolerance_m", 0.3), ("landing_completion_max_3d_error_m", 0.4),
        ("max_pose_wall_time_gap_s", 1.0),
    ):
        if not 0 < finite_number(limits.get(field), field) <= cap:
            raise SitlPlanBlocked("simulation_approval_invalid", field=field)
    trial_entry_3d = None
    if LANDING_ENTRY_3D_FIELD in limits:
        trial_entry_3d = finite_number(limits[LANDING_ENTRY_3D_FIELD], LANDING_ENTRY_3D_FIELD)
        if (manifest["scene_id"] != SINGLE_RETURN_TRIAL_SCENE_ID
                or limits.get("single_vehicle_trial_node_id") != "UAV-01"
                or not 0 < trial_entry_3d <= min(limits["landing_entry_max_horizontal_error_m"],
                                                  limits["landing_completion_max_3d_error_m"])):
            raise SitlPlanBlocked("simulation_approval_invalid", field=LANDING_ENTRY_3D_FIELD)
    agl = limits.get("landing_entry_altitude_agl_m")
    min_samples = limits.get("landing_min_fresh_ground_pose_samples")
    if (not isinstance(agl, list) or len(agl) != 2
            or not 0 < finite_number(agl[0], "landing_entry_min_agl") < finite_number(agl[1], "landing_entry_max_agl")
            or type(min_samples) is not int or min_samples < 3
            or finite_number(limits.get("landing_min_ground_sample_span_s"), "landing_min_ground_sample_span_s") < 0.5
            or limits.get("landing_surface_id") != "ground_plane"):
        raise SitlPlanBlocked("simulation_approval_invalid", field="live_conditions")
    rows = manifest.get("routes")
    if not isinstance(rows, list) or len(rows) != len(NODE_IDS):
        raise SitlPlanBlocked("simulation_approval_invalid")
    result = {}
    for row in rows:
        if not isinstance(row, dict):
            raise SitlPlanBlocked("simulation_approval_invalid")
        node = require_id(row.get("node_id"), "node_id")
        if node in result or node not in NODE_IDS:
            raise SitlPlanBlocked("simulation_approval_invalid")
        tolerance = finite_number(row.get("launch_tolerance_m"), "launch_tolerance_m")
        landing_tolerance = finite_number(row.get("landing_tolerance_m"), "landing_tolerance_m")
        if (not 0 < tolerance <= limits["all_parked_3d_tolerance_m"]
                or not 0 < landing_tolerance <= limits["landing_entry_max_horizontal_error_m"]):
            raise SitlPlanBlocked("simulation_approval_invalid")
        steps = row.get("steps")
        if not isinstance(steps, list) or not 5 <= len(steps) <= MAX_STEPS_PER_VEHICLE:
            raise SitlPlanBlocked("simulation_approval_invalid")
        normalized = []
        for step in steps:
            if not isinstance(step, dict) or not isinstance(step.get("params"), dict):
                raise SitlPlanBlocked("simulation_approval_invalid")
            approved = {"action_type": step.get("action_type"), "params": {
                name: finite_number(value, name) for name, value in step["params"].items()
            }}
            if step.get("action_type") == "goto":
                approved["waypoint_id"] = require_id(step.get("waypoint_id"), "waypoint_id")
                approved["waypoint_role"] = step.get("waypoint_role")
            normalized.append(approved)
        pad = position(row.get("launch_position_m"), "launch_position_m")
        returning = normalized[-2]
        if (normalized[-1]["action_type"] != "land" or returning["action_type"] != "goto"
                or returning.get("waypoint_role") != "transit"
                or any(returning["params"].get(axis) != pad[axis] for axis in AXES[:2])):
            raise SitlPlanBlocked("return_handoff_not_above_approved_pad", node_id=node)
        params = returning["params"]
        if not set(RETURN_SETTLING_FIELDS) <= params.keys():
            raise SitlPlanBlocked("return_settling_parameters_required", node_id=node,
                                  missing=sorted(set(RETURN_SETTLING_FIELDS) - params.keys()))
        if (set(params) != set(AXES) | set(RETURN_SETTLING_FIELDS)
                or not 0.05 <= params["arrival_tolerance_m"]
                <= min(landing_tolerance, limits["landing_completion_max_3d_error_m"])
                or not 2 <= params["hold_s"] <= 30
                or not 0 < params["max_horizontal_mps"] <= 0.15
                or not 0 < params["max_vertical_mps"] <= 0.10):
            raise SitlPlanBlocked("invalid_return_settling_parameters", node_id=node)
        if (trial_entry_3d is not None and node == "UAV-01"
                and not params["arrival_tolerance_m"] <= trial_entry_3d <= landing_tolerance):
            raise SitlPlanBlocked("invalid_return_settling_parameters", node_id=node)
        if any(set(step["params"]) & set(RETURN_SPEED_FIELDS) for step in normalized[:-2]):
            raise SitlPlanBlocked("return_settling_only_before_land", node_id=node)
        result[node] = {"start": pad,
                        "task_id": require_id(row.get("task_id"), "task_id"),
                        "tolerance": tolerance, "landing_tolerance": landing_tolerance, "steps": normalized}
    return result


def check_approved_schedule(plan: dict, routes: dict[str, dict]) -> None:
    schedule: dict[str, list[dict]] = {}
    for step in plan["steps"]:
        node = step["node_id"]
        if node not in routes or step["task_id"] != routes[node]["task_id"]:
            raise SitlPlanBlocked("plan_not_approved_by_simulation", node_id=node)
        schedule.setdefault(node, []).append({key: step[key] for key in (
            "action_type", "params", "waypoint_id", "waypoint_role") if key in step})
    if list(schedule) != list(routes) or any(steps != routes[node]["steps"] for node, steps in schedule.items()):
        raise SitlPlanBlocked("plan_not_approved_by_simulation")


def bind_approved_return_parameters(plan: dict, routes: dict[str, dict]) -> dict:
    """Require exact plan identity before copying Simulation-owned limits."""
    coordinates_only = deepcopy(routes)
    for row in coordinates_only.values():
        for key in RETURN_SETTLING_FIELDS:
            row["steps"][-2]["params"].pop(key)
    check_approved_schedule(plan, coordinates_only)
    bound = deepcopy(plan)
    for i, step in enumerate(bound["steps"]):
        if step["action_type"] == "land":
            approved = routes[step["node_id"]]["steps"][-2]["params"]
            bound["steps"][i - 1]["params"].update({key: approved[key] for key in RETURN_SETTLING_FIELDS})
    check_approved_schedule(bound, routes)
    return bound
