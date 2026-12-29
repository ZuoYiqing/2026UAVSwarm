"""Read-only checks for Qinglan demo frames and optional planar decision logs."""
from hashlib import sha256

from .catalog import QINGLAN_FLEET_DIGEST, compact_digest
from .identity import research_identity
from .safe_json import decode_object


_SCENE = {"scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1",
          "geometry_version": "qinglan-geometry-2"}
_CATALOG = "qinglan-city-entities-v1"
# Display models from the 3D viewer, not Runtime vehicle capabilities.
_MODELS = {
    "quad-x": "multirotor", "hexacopter": "multirotor", "cargo-octo": "multirotor",
    "fixed-wing-trainer": "fixed_wing", "tilt-rotor": "vtol",
    "four-wheel-rover": "ugv", "six-wheel": "ugv", "crawler": "ugv",
    "quadruped": "ugv", "humanoid": "ugv", "catamaran": "usv", "launch": "usv",
}


def _check(ok: bool, code: str) -> None:
    if not ok:
        raise ValueError(code)


def _object(value: object) -> dict:
    _check(isinstance(value, dict), "fleet_object_required")
    return value


def _label(value: object) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 120 and bool(value.strip())


def require_synthetic(doc: dict) -> None:
    _check(_object(doc).get("execution_authorized") is False, "fleet_not_offline")
    pending = [doc]
    while pending:
        item = pending.pop()
        if isinstance(item, dict):
            _check(item.get("execution_authorized", False) is False and item.get("live", False) is False
                   and item.get("model_called", False) is False, "fleet_not_offline")
            pending.extend(item.values())
        elif isinstance(item, list):
            pending.extend(item)


def _vehicles(snapshot: dict, models: dict) -> dict:
    vehicles = snapshot.get("vehicles")
    _check(snapshot.get("version") == "1.0" and snapshot.get("full_state") is True
           and _object(snapshot.get("source")).get("kind") == "demo"
           and _object(snapshot.get("frame")).get("type") == "ENU"
           and all(snapshot.get(k, v) == v for k, v in _SCENE.items())
           and isinstance(vehicles, list) and 1 <= len(vehicles) <= 64, "fleet_snapshot_invalid")
    members = {}
    for vehicle in vehicles:
        node, model = _object(vehicle).get("id"), vehicle.get("model")
        _check(_label(node) and node not in members and _label(model) and model in _MODELS
               and _MODELS[model] == vehicle.get("vehicle_type") and "source" not in vehicle
               and models.setdefault(node, model) == model, "fleet_vehicle_invalid")
        telemetry = _object(vehicle.get("telemetry", {}))
        _check(type(vehicle.get("connected")) is bool and type(telemetry.get("stale", False)) is bool,
               "fleet_telemetry_invalid")
        pose = _object(vehicle.get("pose"))
        pos = _object(pose.get("position_m"))
        _check(pose.get("frame") == "ENU" and not pos.keys() & {"x_m", "y_m", "z_m"}
               and all(type(pos.get(k)) in (int, float) and abs(pos[k]) < 30000 for k in "xyz"),
               "fleet_pose_invalid")
        members[node] = vehicle
    return members


def _assignments(rows: list, members: dict) -> dict:
    _check(isinstance(rows, list), "fleet_assignments_invalid")
    result = {}
    for row in rows:
        node, task = _object(row).get("node_id"), row.get("task_id")
        _check(_label(node) and node in members and node not in result and _label(task),
               "fleet_assignments_invalid")
        result[node] = task
    return result


def _index_runs(doc: dict) -> dict:
    runs = doc.get("runs")
    _check(isinstance(runs, list) and 1 <= len(runs) <= 8, "fleet_runs_invalid")
    result = {}
    for run in runs:
        name = _object(run).get("run_id")
        _check(_label(name) and name not in result, "fleet_run_id_invalid")
        result[name] = run
    return result


def _decision(row: dict, actual: dict, members: dict) -> None:
    assigned, kept = _object(row.get("assigned")), _object(row.get("kept"))
    reason = row.get("reason")
    _check(_label(reason) and len(reason) <= 80 and not assigned.keys() & kept.keys()
           and assigned | kept == actual, "fleet_decision_assignment_mismatch")
    if "observations" in row:
        _check(_object(row["observations"]).keys() == members.keys(), "fleet_observation_mismatch")
    if "estimate" in row:
        estimate = _object(row["estimate"])
        transfer = reason == "TRANSFER_NOW"
        owner, backup = row.get("owner"), row.get("backup")
        _check(estimate.get("reason") == reason and estimate.get("handoff") is transfer
               and type(estimate.get("history_support")) is int and estimate["history_support"] >= 0
               and _label(owner) and owner in members and _label(backup) and backup in members
               and owner != backup and _label(row.get("task_id"))
               and actual.get(backup if transfer else owner) == row["task_id"],
               "fleet_estimate_mismatch")


def _timeline(run: dict, frames: dict, *, paired: bool) -> tuple[int, int]:
    decisions = run.get("decisions", None if paired else [])
    events = run.get("events", [])
    _check(isinstance(decisions, list) and isinstance(events, list), "fleet_timeline_invalid")
    previous = -1
    for row in decisions:
        at = _object(row).get("time_ms")
        _check(type(at) is int and at in frames and at > previous, "fleet_decision_time_invalid")
        previous = at
        members, actual = frames[at]
        if paired:
            _decision(row, actual, members)
        else:
            # A street estimate is a policy choice, never proof of a physical handoff.
            inputs = _object(row.get("input"))
            estimate = _object(row.get("estimate"))
            reason = estimate.get("reason")
            _check(reason in ("WAIT_AND_RECHECK", "TRANSFER_NOW")
                   and estimate.get("handoff") is (reason == "TRANSFER_NOW")
                   and type(inputs.get("elapsed_ms")) is int and 0 <= inputs["elapsed_ms"] <= at
                   and estimate.get("elapsed_ms") == inputs["elapsed_ms"], "street_estimate_mismatch")
    previous = -1
    for row in events:
        at = _object(row).get("time_ms")
        _check(type(at) is int and at in frames and at >= previous, "fleet_event_time_invalid")
        previous = at  # Simultaneous events on different nodes are allowed.
        if "node_id" in row:
            _check(_label(row["node_id"]) and row["node_id"] in frames[at][0], "fleet_event_node_invalid")
    return len(decisions), len(events)


def _frames(run: dict, models: dict) -> dict:
    frames = run.get("frames")
    _check(_label(run.get("algorithm_version")) and isinstance(frames, list) and len(frames) >= 2,
           "fleet_run_invalid")
    indexed = {}
    previous = -1
    for frame in frames:
        snapshot = _object(_object(frame).get("snapshot"))
        at = snapshot.get("timestamp_ms")
        _check(type(at) is int and previous < at <= 86400000 and (previous >= 0 or at == 0),
               "fleet_frame_time_invalid")
        _check("event" not in frame or _label(frame["event"]), "fleet_event_invalid")
        members = _vehicles(snapshot, models)
        indexed[at] = members, _assignments(frame.get("assignments"), members)
        previous = at
    return indexed


def _match_config(config: dict, frames: dict) -> None:
    # The viewer's minimal pair omits these fields. Check them when exported by the lab.
    if "horizon_ms" in config:
        horizon = config["horizon_ms"]
        _check(type(horizon) is int and horizon == max(frames), "fleet_horizon_mismatch")
    if "tick_ms" in config:
        tick = config["tick_ms"]
        _check(type(tick) is int and tick > 0 and all(t == i * tick for i, t in enumerate(frames)),
               "fleet_tick_mismatch")
    if "nodes" in config:
        nodes = _object(config["nodes"])
        for members, _ in frames.values():
            _check(members.keys() == nodes.keys()
                   and all(_object(nodes[n]).get(k) == v[k] for n, v in members.items()
                           for k in ("model", "vehicle_type")), "fleet_nodes_mismatch")
    if "tasks" in config:
        tasks = _object(config["tasks"])
        _check(all(t in tasks for _, assigned in frames.values() for t in assigned.values()),
               "fleet_tasks_mismatch")


def review_fleet(replay: dict, *, raw: bytes, evidence: dict | None = None) -> dict:
    """Count records, not accomplishments. Matching bytes do not authenticate a producer."""
    _check(isinstance(raw, bytes) and len(raw) <= 8 * 1024 * 1024, "fleet_bytes_invalid")
    parsed = decode_object(raw)
    _check(parsed == replay, "fleet_bytes_mismatch")
    replay = parsed  # Always validate the actual bytes hashed, even for JSON false vs 0.
    require_synthetic(replay)
    identity = research_identity("qinglan-replay-v1", replay)
    seed = replay.get("seed")
    _check(_label(replay.get("scenario_id")) and type(seed) is int and abs(seed) < 2**53,
           "fleet_scenario_invalid")
    scenario = dict(_SCENE, scenario_id=replay["scenario_id"], seed=seed)
    digest = sha256(raw).hexdigest()
    runs = _index_runs(replay)
    logs = runs
    paired = evidence is not None
    if paired:
        require_synthetic(evidence)
        _check(evidence.get("replay_sha256") == digest, "fleet_evidence_hash_mismatch")
        config = _object(evidence.get("config"))
        if "catalog_digest" in evidence:
            _check(evidence["catalog_digest"] == QINGLAN_FLEET_DIGEST, "fleet_catalog_digest_mismatch")
        if "scenario_digest" in evidence:
            _check(evidence["scenario_digest"] == compact_digest(config), "fleet_scenario_digest_mismatch")
        _check(identity["source"] == "qinglan-fleet-lab"
               and evidence.get("mode") == "synthetic_planar_demo" and evidence.get("model_called") is False
               and config.get("catalog_id") == _CATALOG and type(config.get("seed")) is int
               and all(config.get(k) == v for k, v in scenario.items()), "fleet_evidence_identity_mismatch")
        logs = _index_runs(evidence)
        _check(logs.keys() == runs.keys(), "fleet_evidence_runs_mismatch")

    reports, models, initial = [], {}, None
    for name, run in runs.items():
        frames = _frames(run, models)
        if identity["source"] == "qinglan-fleet-lab":
            _check("decisions" not in run and "events" not in run, "fleet_ambiguous_timeline")
        if paired:
            _match_config(config, frames)
        # Match platform order and observed state, not optional display labels or assignments.
        start = [tuple(v.get(k) for k in ("id", "pose", "attitude_deg", "velocity_mps", "connected", "telemetry"))
                 for v in frames[0][0].values()]
        _check(initial is None or start == initial, "fleet_initial_state_mismatch")
        initial = start
        decisions, events = _timeline(logs[name], frames, paired=paired)
        reports.append({
            "run_id": name, "algorithm_version": run["algorithm_version"],
            "frame_count": len(frames), "duration_ms": max(frames),
            "node_ids": sorted({node for members, _ in frames.values() for node in members}),
            "assignment_count": sum(len(tasks) for _, tasks in frames.values()),
            "decision_count": decisions, "event_count": events,
        })
    return dict(scenario, format=replay["format"], replay_sha256=digest,
                execution_authorized=False, evidence_paired=paired,
                producer_authenticated=False, runs=reports)
