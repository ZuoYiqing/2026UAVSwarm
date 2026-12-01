"""Build one review-only reference for the pinned simple_recon_v0_1 SITL world.

This module has no vehicle I/O and cannot issue a clearance. The simulation
owner reviews the continuous nominal tracks before Runtime accepts a proposal.
"""
from __future__ import annotations

import argparse
from hashlib import sha256
from itertools import permutations
import json
import math
from pathlib import Path

SCENE_ID = "simple_recon_v0_1"
MAP_VERSION = "simple_recon_v0_1-map-1"
SCENE_SHA256 = "8bf276d8121c9e54e7aeb038b6f571c9cd7a2d58dae583184a2d592c4edb1a08"
WORLD_SHA256 = "3e6530038c11722d580b9a14a119c93bbedf210139a416b2d6e0efbd1bedf583"
OBJECTIVE = "三机分区飞抵，悬停后返回并降落。"
ALTITUDE_M = 10
HOLD_S = 5
GEOMETRY_SCREEN_M = 5
STATION_SCREEN_M = 10
SEPARATION_REFERENCE_M = 7
NODE_IDS = ("UAV-01", "UAV-02", "UAV-03")


def _canonical(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False).encode()


def _lf_hash(path):
    return sha256(Path(path).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _xyz(n, e, d):
    return {"north_m": n, "east_m": e, "down_m": d}


def _segment_distance(p, a, b):
    vx, vy = b[0] - a[0], b[1] - a[1]
    length2 = vx * vx + vy * vy
    t = 0 if not length2 else max(0, min(1, ((p[0] - a[0]) * vx + (p[1] - a[1]) * vy) / length2))
    return math.hypot(p[0] - a[0] - t * vx, p[1] - a[1] - t * vy)


def _segment_box_distance(a, b, box):
    lo, hi = [0.0, 1.0]
    limits = (box[:2], box[2:])
    for axis, (left, right) in enumerate(limits):
        delta = b[axis] - a[axis]
        if not delta:
            if not left <= a[axis] <= right:
                break
        else:
            t0, t1 = sorted(((left - a[axis]) / delta, (right - a[axis]) / delta))
            lo, hi = max(lo, t0), min(hi, t1)
            if lo > hi:
                break
    else:
        return 0.0

    def edge(p):
        return math.hypot(*(max(left - v, 0, v - right) for v, (left, right) in zip(p, limits, strict=True)))

    corners = ((n, e) for n in limits[0] for e in limits[1])
    return min(edge(a), edge(b), *(_segment_distance(c, a, b) for c in corners))


def _clearance(a, b, scene, parked):
    # Horizontal projection is conservative for all of this demo's vertical
    # legs too; no path is allowed to use a zone's height to bypass its footprint.
    cylinders = [(_segment_distance((v["center"]["x_m"], v["center"]["y_m"]), a, b) - v["radius_m"],
                  v["zone_id"]) for v in scene["no_fly_zones"]]
    rectangles = [
        (_segment_box_distance(a, b, (o["position"]["x_m"] - o["size_m"]["x"] / 2,
                                      o["position"]["x_m"] + o["size_m"]["x"] / 2,
                                      o["position"]["y_m"] - o["size_m"]["y"] / 2,
                                      o["position"]["y_m"] + o["size_m"]["y"] / 2)), o["obstacle_id"])
        for o in scene["obstacles"]
    ]
    parked_distances = [(_segment_distance(p, a, b), node) for node, p in parked.items()]
    return min(cylinders), min(rectangles), min(parked_distances)


def build_reference(scene_path, world_path):
    if _lf_hash(scene_path) != SCENE_SHA256:
        raise ValueError("SITL_SCENE_HASH_MISMATCH")
    if _lf_hash(world_path) != WORLD_SHA256:
        raise ValueError("SITL_WORLD_HASH_MISMATCH")
    scene = json.loads(Path(scene_path).read_bytes())
    coverage = scene["coverage_areas"][0]
    n_vals = sorted({v["north_m"] for v in coverage["polygon"]})
    e_vals = sorted({v["east_m"] for v in coverage["polygon"]})
    n0, n1 = n_vals
    e0, e1 = e_vals
    home_n = scene["home"]["x_m"]
    south, north = round((n0 + home_n) / 2), round((home_n + n1) / 2)
    span = e1 - e0
    # Three distinct review sectors; use the center of each applicable band,
    # not a supplied table of "Sim recommended" arrival coordinates.
    stations = {
        "SOUTH-CENTRE": (south, round(e0 + span / 2)),
        "SOUTH-EAST": (south, round(e0 + 5 * span / 6)),
        "NORTH-WEST": (north, round(e0 + span / 6)),
    }
    pads = {v["node_id"]: (v["initial_pose"]["x_m"], v["initial_pose"]["y_m"])
            for v in scene["vehicles"]}
    if tuple(sorted(pads)) != NODE_IDS or any(v["initial_pose"]["z_m"] != 0 for v in scene["vehicles"]):
        raise ValueError("SITL_UNEXPECTED_LAUNCH_SITES")

    def inside(point):
        return n0 <= point[0] <= n1 and e0 <= point[1] <= e1

    def inspect(node, sector):
        start, goal = pads[node], stations[sector]
        parked = {k: v for k, v in pads.items() if k != node}
        whole = _clearance(start, goal, scene, parked)
        at_goal = _clearance(goal, goal, scene, parked)
        if not (inside(start) and inside(goal) and min(whole[0][0], whole[1][0]) >= GEOMETRY_SCREEN_M
                and whole[2][0] >= SEPARATION_REFERENCE_M
                and min(at_goal[0][0], at_goal[1][0]) >= STATION_SCREEN_M):
            return None
        return whole, at_goal, 2 * math.dist(start, goal)

    feasible = []
    for sectors in permutations(stations):
        checks = [inspect(node, sector) for node, sector in zip(NODE_IDS, sectors, strict=True)]
        if all(checks):
            feasible.append((sum(v[2] for v in checks), sectors, checks))
    if not feasible:
        raise ValueError("SITL_NO_THREE_ROUTE_REFERENCE")
    distance, sectors, checks = min(feasible)
    order = sorted(zip(NODE_IDS, sectors, checks, strict=True), key=lambda row: (row[2][2], row[0]))
    assignments, waypoints, nominal_routes = [], [], []
    for index, (node, sector, (whole, at_goal, length)) in enumerate(order, 1):
        task = f"T{index}"
        goal_id, return_id = f"arrival-{sector.lower()}", f"return-{node.lower()}"
        gn, ge = stations[sector]
        pn, pe = pads[node]
        waypoints += [{"waypoint_id": goal_id, "position_m": _xyz(gn, ge, -ALTITUDE_M)},
                      {"waypoint_id": return_id, "position_m": _xyz(pn, pe, -ALTITUDE_M)}]
        assignments.append({
            "task_id": task, "node_id": node, "reason_code": "DETERMINISTIC_SHORTEST_ELIGIBLE_ASSIGNMENT",
            "explanation": f"圆满返回前不启动下一架。分到 {sector}；比较通过静态筛选的三机分工后取最短水平往返总长。",
            "actions": [{"action_type": "TAKEOFF", "altitude_m": ALTITUDE_M},
                        {"action_type": "GOTO", "waypoint_id": goal_id, "waypoint_role": "arrival"},
                        {"action_type": "HOLD", "hold_s": HOLD_S},
                        {"action_type": "GOTO", "waypoint_id": return_id, "waypoint_role": "transit"},
                        {"action_type": "LAND"}],
        })
        nominal_routes.append({
            "task_id": task, "node_id": node, "sector": sector,
            "launch_position_m": _xyz(pn, pe, 0),
            "nominal_polyline": [_xyz(pn, pe, 0), _xyz(pn, pe, -ALTITUDE_M),
                                 _xyz(gn, ge, -ALTITUDE_M), _xyz(pn, pe, -ALTITUDE_M), _xyz(pn, pe, 0)],
            "round_trip_horizontal_m": round(length, 3),
            "min_nfz_edge_m": round(whole[0][0], 6), "limiting_nfz_id": whole[0][1],
            "min_obstacle_edge_m": round(whole[1][0], 6), "limiting_obstacle_id": whole[1][1],
            "min_parked_node_distance_m": round(whole[2][0], 6), "limiting_parked_node": whole[2][1],
            "arrival_nfz_edge_m": round(at_goal[0][0], 6),
            "arrival_obstacle_edge_m": round(at_goal[1][0], 6),
        })
    payload = {
        "kind": "sitl-three-stations-geometry-review-v1", "status": "pending_simulation_review",
        "execution_authorized": False, "runtime_submission_allowed": False,
        "objective": OBJECTIVE, "scene_id": SCENE_ID, "map_version": MAP_VERSION, "coordinate_frame": "scene_ned",
        "world_sha256": WORLD_SHA256, "scene_sha256_lf": SCENE_SHA256,
        "proposal_template": {"schema_version": "0.2", "execution_order": [v["task_id"] for v in assignments],
                              "assignments": assignments},
        "waypoints": waypoints, "nominal_routes": nominal_routes,
        "screen": {
            "nominal_centerline_clearance_m": GEOMETRY_SCREEN_M, "arrival_clearance_m": STATION_SCREEN_M,
            "parked_separation_reference_m": SEPARATION_REFERENCE_M, "tested_assignments": 6,
            "feasible_assignments": len(feasible), "total_round_trip_horizontal_m": round(distance, 3),
            "actual_tracking_error_measured": False, "airframe_occupied_volume_measured": False,
        },
        "limitations": [
            "Only the pinned SITL scene and three unrotated reference tracks are supported.",
            "Uses static horizontal footprint distances along each continuous nominal path; vertical legs share the pad XY.",
            "Preflight depends on same-run calibrated starts, parked and disarmed other nodes, and reviewed landing evidence.",
            "No measured airframe volume/tracking envelope, no claim of actual separation or landing, no execution permission.",
        ],
    }
    return {**payload, "candidate_id": "algo-sitl-three-" + sha256(_canonical(payload)).hexdigest()[:20]}


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("scene", type=Path)
    cli.add_argument("world", type=Path)
    args = cli.parse_args()
    print(json.dumps(build_reference(args.scene, args.world), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
