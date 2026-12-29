"""Read the isolated Qinglan takeoff-failure report, not a Runtime receipt.

This is a consistency check on the reported evidence. Recomputing residuals
or assessing a successful flight would require the original simulator archive.
"""

import math

from .identity import research_identity

_PHASES = ["arm", "takeoff", "recovery_land", "end"]
_NODES = ("UAV-01", "UAV-02", "UAV-03")
_LIMIT_M = 0.040
_FAULT = "UAV-01:position_error_above_40mm"
_COMMANDS = {"arm": 400, "takeoff": 22, "land": 21}


def _stamp(value: object, window: list[int]) -> bool:
    return type(value) is int and window[0] <= value <= window[1]


def _distance(value: object) -> bool:
    return (type(value) is int and value >= 0
            or type(value) is float and math.isfinite(value) and value >= 0)


def _timeline(audit: dict) -> tuple[list[int], list[dict]]:
    window = audit.get("window_us")
    if (not isinstance(window, list) or len(window) != 2
            or not all(type(t) is int for t in window) or not 0 <= window[0] < window[1]):
        raise ValueError("motion_window_invalid")
    events = audit.get("events")
    if (not isinstance(events, list) or not all(isinstance(event, dict) for event in events)
            or [event.get("phase") for event in events] != _PHASES):
        raise ValueError("motion_recovery_sequence_required")
    times = [event.get("sim_us") for event in events]
    if not all(_stamp(t, window) for t in times) or times != sorted(times):
        raise ValueError("motion_event_time_invalid")
    return window, [{"phase": phase, "sim_us": stamp} for phase, stamp in zip(_PHASES, times)]


def _breach(node: dict, takeoff: int, recovery: int) -> dict:
    first = node.get("first_breach")
    if (not isinstance(first, dict) or first.get("phase") != "takeoff"
            or type(first.get("sample_us")) is not int
            or not takeoff <= first["sample_us"] < recovery):
        raise ValueError("motion_breach_time_invalid")
    errors = first.get("error_m")
    if (not isinstance(errors, list) or len(errors) != 2
            or not all(_distance(v) for v in errors) or max(errors) <= _LIMIT_M):
        raise ValueError("motion_breach_error_invalid")
    # The uORB and MAVLink offsets are independent. Neither averaging nor
    # rounding the values before comparison reproduces this trial's rule.
    return {"node_id": "UAV-01", "phase": first["phase"], "sample_us": first["sample_us"],
            "error_m": list(errors), "max_error_m": max(errors)}


def _node_summary(node: dict, system_id: int, window: list[int], recovery: int) -> dict:
    log = node.get("log")
    if (not isinstance(log, dict) or type(log.get("system_id")) is not int
            or log["system_id"] != system_id or log.get("window_us") != window):
        raise ValueError("motion_log_identity_mismatch")
    reasons, local = log.get("reasons"), log.get("local")
    if (not isinstance(reasons, list) or not all(isinstance(s, str) and s for s in reasons)
            or type(log.get("passed")) is not bool or log["passed"] == bool(reasons)
            or not isinstance(local, dict)):
        raise ValueError("motion_log_invalid")
    missing = local.get("missing_at_logger_us")
    count, matched = local.get("count"), local.get("matched")
    if (not isinstance(missing, list) or not all(_stamp(t, window) for t in missing)
            or missing != sorted(set(missing)) or type(count) is not int or type(matched) is not int
            or not 0 <= matched <= count or count - matched != len(missing)
            or missing and "local_trace_incomplete_or_invalid" not in reasons):
        raise ValueError("motion_log_gap_invalid")
    landed, arming = log.get("landed"), log.get("arming_state")
    if (type(node.get("landed")) is not bool or not isinstance(landed, dict) or not isinstance(arming, dict)
            or type(landed.get("final")) is not int or type(arming.get("final")) is not int
            or not _stamp(landed.get("final_us"), window) or not _stamp(arming.get("final_us"), window)
            or min(landed["final_us"], arming["final_us"]) < recovery
            or type(node.get("passed")) is not bool or not _distance(node.get("max_displacement_m"))
            or not _distance(node.get("landing_error_m"))):
        raise ValueError("motion_node_state_invalid")
    grounded = node["landed"] and landed["final"] == 1
    if node["passed"] and (not grounded or arming["final"] != 1 or not log["passed"]):
        raise ValueError("motion_node_verdict_mismatch")
    return {
        "passed": node["passed"], "landed": grounded,
        "disarmed": arming["final"] == 1, "landing_error_m": node["landing_error_m"],
        "max_displacement_m": node["max_displacement_m"], "log_reasons": list(reasons),
        "missing_local_samples": len(missing),
    }


def review_motion(audit: dict) -> dict:
    """Summarize the current failed-takeoff profile. ACKs never imply landing."""
    research_identity("qinglan-motion", audit)
    if audit.get("passed") is not False or audit.get("limit_m") != _LIMIT_M:
        raise ValueError("motion_failure_profile_required")
    window, events = _timeline(audit)
    takeoff, recovery = events[1]["sim_us"], events[2]["sim_us"]
    nodes = audit.get("nodes")
    if (not isinstance(nodes, dict) or set(nodes) != set(_NODES)
            or not all(isinstance(node, dict) for node in nodes.values())
            or nodes["UAV-01"].get("passed") is not False
            or any(nodes[key].get("first_breach", False) is not None for key in _NODES[1:])):
        raise ValueError("motion_nodes_mismatch")
    first = _breach(nodes["UAV-01"], takeoff, recovery)
    faults, abort = audit.get("faults"), audit.get("command_abort")
    if (not isinstance(faults, dict) or _FAULT not in faults or not isinstance(abort, str)
            or _FAULT not in abort or abort not in faults
            or any(not isinstance(fault, dict) or fault.keys() != {"stage", "sim_us"}
                   or fault["stage"] != "takeoff"
                   or type(fault.get("sim_us")) is not int
                   or not first["sample_us"] <= fault["sim_us"] <= recovery for fault in faults.values())):
        raise ValueError("motion_abort_mismatch")
    receipts = audit.get("receipts")
    if (not isinstance(receipts, dict) or not receipts.keys() <= _COMMANDS.keys()
            or any(not isinstance(receipt, dict) or receipt.get("command") != _COMMANDS[key]
                   for key, receipt in receipts.items())):
        raise ValueError("motion_receipts_invalid")
    accepted = [name for name, receipt in receipts.items()
                if type(receipt.get("result")) is int and receipt["result"] == 0
                and receipt.get("result_name") == "MAV_RESULT_ACCEPTED" and receipt.get("timeout") is False]
    return {
        "run_id": audit["run_id"], "window_us": list(window), "events": events,
        "passed": audit["passed"], "limit_m": _LIMIT_M, "first_breach": first,
        "recovery_land_us": recovery, "faults": {key: dict(fault) for key, fault in faults.items()},
        "command_abort": abort, "accepted_ack_phases": accepted,
        "nodes": {key: _node_summary(nodes[key], i, window, recovery) for i, key in enumerate(_NODES, 1)},
        "execution_authorized": False,
    }
