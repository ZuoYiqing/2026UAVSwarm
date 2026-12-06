#!/usr/bin/env python3
"""Verify or export Simulation's published three-station SITL approval."""

from __future__ import annotations

import argparse
from copy import deepcopy
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import sys
import tempfile


REPO_ROOT = Path(__file__).resolve().parents[3]
FIXTURES = Path("docs/simulation/fixtures/sitl_three_stations_v1")
APPROVAL_NAME = "simulation-safety-approval-v1.json"
APPROVAL_SHA256 = "b5337e724754fc65149334feb5ea21cc23309000a4ce56b9ca960f2038131de4"
APPROVALS = {
    1: (APPROVAL_NAME, APPROVAL_SHA256),
    2: ("simulation-safety-approval-v2.json", "27aaa547cf487d174af9d71cd2faa3143e1b7f4060b050bb557b9cf54c9ac9eb"),
}
UAV01_ROUND2_APPROVAL = (
    "simulation-safety-approval-uav01-round2.json",
    "1b2def89288e080c451e421f148e3023eb3cee1993d47fabe85a433b40e75f82",
)
THREE_SERIAL_POLICY_SCOPE = "pinned_sitl_three_serial_trial_v1"
THREE_SERIAL_POLICY_ID = "simple_recon_three_serial_v1"
RETURN_STABILITY_V2 = {
    "arrival_tolerance_m": 0.30,
    "hold_s": 2.0,
    "max_horizontal_mps": 0.15,
    "max_vertical_mps": 0.10,
}
CANDIDATE_PATH = Path("algorithm_lab/mission_llm_poc/examples/sitl_three_stations_v1/geometry-review.json")
AXES = ("north_m", "east_m", "down_m")
PHASES = ("climb", "outbound", "return", "descent")
Point = tuple[float, float]
Bounds = tuple[tuple[float, float], tuple[float, float]]


def _pinned_bytes(path: Path, expected: str, *, checkout: bool = True) -> bytes:
    content = path.read_bytes()
    if checkout:
        content = content.replace(b"\r\n", b"\n")
    if sha256(content).hexdigest() != expected:
        raise ValueError(f"pinned_sha256_mismatch:{path}")
    return content


def _footprint_distance(start: Point, end: Point, bounds: Bounds) -> float:
    """Minimum segment-to-rectangle distance, including degenerate rectangles."""
    delta = tuple(last - first for first, last in zip(start, end))
    cuts = {0.0, 1.0}
    for first, change, axis in zip(start, delta, bounds):
        if change:
            cuts.update(t for edge in axis if 0 < (t := (edge - first) / change) < 1)
    intervals = sorted(cuts)

    def distance(t: float) -> float:
        return math.hypot(*(max(lo - (first + t * change), 0.0, first + t * change - hi)
                            for first, change, (lo, hi) in zip(start, delta, bounds)))

    best = min(map(distance, intervals))
    for left, right in zip(intervals, intervals[1:]):
        # Within each open interval, the contributing rectangle edges are fixed.
        middle = (left + right) / 2
        slope_sq = numerator = 0.0
        for first, change, (lo, hi) in zip(start, delta, bounds):
            sample = first + middle * change
            edge = min(max(sample, lo), hi)
            if sample != edge:
                slope_sq += change * change
                numerator += change * (edge - first)
        if slope_sq and left < (lowest := numerator / slope_sq) < right:
            best = min(best, distance(lowest))
    return best


def _three_serial_approval(basis: dict) -> dict:
    """Derive the execution envelope of the reviewed serial three-station policy."""
    approval = deepcopy(basis)
    approval["scope"] = THREE_SERIAL_POLICY_SCOPE
    approval["evidence_id"] = f"{basis['evidence_id']}-three-serial-v1"
    approval["policy_provenance"] = {
        "policy_id": THREE_SERIAL_POLICY_ID, "version": "1.0", "basis_sha256": APPROVALS[2][1],
    }
    limits = approval["live_conditions"]
    limits.pop("single_vehicle_trial_node_id")
    # Do not carry the UAV-01 trial's return-entry bound into the three-vehicle
    # envelope. Runtime treats `landing_entry_max_return_3d_error_m` as a
    # single-vehicle-only field and rejects any approval that has it while not
    # running the UAV-01 trial (sitl_mission.SitlMission._approval ->
    # sitl_single_vehicle_trial_required). The three-vehicle descent entry
    # already falls back to arrival_tolerance_m (0.15 here), which is stricter
    # than 0.30, so dropping the field tightens rather than relaxes the bound.
    limits.pop("landing_entry_max_return_3d_error_m", None)
    limits["execution_policy"] = (
        "Isolated SITL serial three-vehicle trial. Human confirmation of the exact Runtime preview. "
        "Only one aircraft may fly at a time. Require its landing and disarm proof before the next launch."
    )
    for route in approval["routes"]:
        route["steps"][-2]["params"]["arrival_tolerance_m"] = 0.15
    return approval


def _check_routes(
    approval: dict, review: dict, candidate: dict, *, uav01_round2: bool = False, three_serial_policy: bool = False,
) -> None:
    routes = approval["routes"]
    limits = approval["live_conditions"]
    check_stability = approval.get("approval_revision", 1) == 2
    if check_stability and not three_serial_policy and limits.get("single_vehicle_trial_node_id") != routes[0]["node_id"]:
        raise ValueError("approved_single_vehicle_trial_not_first_sortie")
    if uav01_round2 and (limits.get("single_vehicle_trial_node_id") != "UAV-01"
                          or limits.get("landing_entry_max_return_3d_error_m") != 0.30):
        raise ValueError("approved_uav01_round2_entry_outside_review")
    if three_serial_policy and ("single_vehicle_trial_node_id" in limits
                                or "landing_entry_max_return_3d_error_m" in limits):
        raise ValueError("approved_three_serial_entry_outside_review")
    geometry_routes = deepcopy(routes)
    for route in geometry_routes:
        entry_tolerance = route.pop("landing_tolerance_m")
        if check_stability:
            return_params = route["steps"][-2]["params"]
            stability = {field: return_params.pop(field, None) for field in RETURN_STABILITY_V2}
            expected_stability = dict(RETURN_STABILITY_V2)
            if three_serial_policy or (uav01_round2 and route["node_id"] == "UAV-01"):
                expected_stability["arrival_tolerance_m"] = 0.15
            if (stability != expected_stability or entry_tolerance != 0.30
                    or limits["landing_entry_max_horizontal_error_m"] != 0.30
                    or limits["landing_completion_max_3d_error_m"] != 0.40):
                raise ValueError(f"approved_return_stability_outside_review:{route['node_id']}")
    if geometry_routes != review["routes"]:
        raise ValueError("approved_routes_differ_from_simulation_review")
    if [row["task_id"] for row in routes] != candidate["proposal_template"]["execution_order"]:
        raise ValueError("approved_order_differs_from_algorithm_candidate")

    geometry = review["geometry"]
    zone = geometry["nfz"]
    center: Bounds = tuple((zone["center_m"][axis],) * 2 for axis in AXES[:2])
    boxes = [tuple(tuple(item["bounds_m"][axis]) for axis in AXES[:2])
             for item in geometry["box_collision_extents_scene_ned"]]
    for route, geometry_route, sortie, recorded in zip(
        routes, geometry_routes, candidate["nominal_routes"], review["recomputed_route_clearance"], strict=True,
    ):
        node_id = route["node_id"]
        pad = route["launch_position_m"]
        takeoff, arrival, _, returning, _ = geometry_route["steps"]
        pad_above = {**pad, "down_m": pad["down_m"] - takeoff["params"]["altitude_m"]}
        polyline = [pad, pad_above, arrival["params"], returning["params"], pad]
        if (any(other["node_id"] != node_id or other["task_id"] != route["task_id"] for other in (sortie, recorded))
                or polyline != sortie["nominal_polyline"] or returning["params"] != pad_above
                or not 0 < route["landing_tolerance_m"] <= limits["landing_entry_max_horizontal_error_m"]):
            raise ValueError(f"approved_route_outside_review:{node_id}")

        horizontal = [(point["north_m"], point["east_m"]) for point in polyline]
        if not all(geometry["local_review_bounds_m"][axis][0] <= point[axis]
                   <= geometry["local_review_bounds_m"][axis][1] for point in polyline for axis in AXES[:2]):
            raise ValueError(f"route_outside_local_review_bounds:{node_id}")

        def check_segment(start: Point, end: Point, minimum: float, nfz: float, obstacle: float) -> None:
            # Use projected distances as conservative bounds at every altitude.
            measured = (_footprint_distance(start, end, center) - zone["radius_m"],
                        min(_footprint_distance(start, end, box) for box in boxes))
            if min(measured) < minimum or not all(math.isclose(a, b, abs_tol=1e-6)
                                                  for a, b in zip(measured, (nfz, obstacle))):
                raise ValueError(f"route_clearance_outside_review:{node_id}")

        for start, end, phase, evidence in zip(horizontal[:-1], horizontal[1:], PHASES, recorded["phases"], strict=True):
            if evidence["phase"] != phase:
                raise ValueError(f"route_phase_outside_review:{node_id}")
            check_segment(start, end, geometry["nominal_centerline_screen_m"],
                          evidence["nfz_edge_m"], evidence["obstacle_edge_m"])
        check_segment(horizontal[2], horizontal[2], geometry["arrival_centerline_screen_m"],
                      recorded["arrival_nfz_edge_m"], recorded["arrival_obstacle_edge_m"])


def verify(
    repo: Path = REPO_ROOT, *, revision: int = 1, exported_file: Path | None = None, uav01_round2: bool = False,
    three_serial_policy: bool = False,
) -> bytes:
    fixtures = repo / FIXTURES
    if (uav01_round2 or three_serial_policy) and revision != 2:
        raise ValueError("trial_approval_requires_revision_2")
    if uav01_round2 and three_serial_policy:
        raise ValueError("trial_approval_scope_ambiguous")
    file_name, digest = UAV01_ROUND2_APPROVAL if uav01_round2 else APPROVALS[revision]
    if three_serial_policy:
        basis = json.loads(_pinned_bytes(fixtures / file_name, digest))
        approval = _three_serial_approval(basis)
        raw = (json.dumps(approval, indent=2, ensure_ascii=False) + "\n").encode("utf-8")
        if exported_file is not None:
            _pinned_bytes(exported_file, sha256(raw).hexdigest(), checkout=False)
    else:
        raw = _pinned_bytes(exported_file or fixtures / file_name, digest, checkout=exported_file is None)
        approval = json.loads(raw)
    if approval.get("approval_revision", 1) != revision:
        raise ValueError("approved_revision_mismatch")
    validation = approval["validation"]
    review = json.loads(_pinned_bytes(fixtures / validation["geometry_review_path"], validation["geometry_review_sha256"]))
    candidate = None
    for source, pin in review["source_pins"].items():
        content = _pinned_bytes(repo / source, pin["sha256_lf"])
        if Path(source) == CANDIDATE_PATH:
            candidate = json.loads(content)
            if pin["sha256_lf"] != approval["candidate_sha256_lf"]:
                raise ValueError("approved_candidate_digest_mismatch")
    if (candidate is None or any(approval[key] != document[key]
                                 for document in (review, candidate)
                                 for key in ("candidate_id", "scene_id", "map_version", "coordinate_frame", "world_sha256"))
            or validation["geometry_review_evidence_id"] != review["evidence_id"]):
        raise ValueError("approved_geometry_identity_mismatch")
    _check_routes(approval, review, candidate, uav01_round2=uav01_round2, three_serial_policy=three_serial_policy)
    return raw


def _export(path: Path, content: bytes) -> None:
    # Write completely before publishing and never replace a previous approval.
    fd, name = tempfile.mkstemp(dir=path.parent, prefix=".sitl-approval-")
    staged = Path(name)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(content)
        os.link(staged, path)
    finally:
        staged.unlink()
    path.chmod(0o444)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    release = parser.add_mutually_exclusive_group()
    release.add_argument("--revision", type=int, choices=tuple(APPROVALS), default=1)
    release.add_argument("--uav01-round2", action="store_true", help="select the separate UAV-01 trial approval")
    release.add_argument("--three-serial-policy", action="store_true", help="derive the reviewed serial SITL envelope")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--output", type=Path, help="write the exact approved bytes to a new local file")
    mode.add_argument("--verify-file", type=Path, help="check a previously exported file byte for byte")
    args = parser.parse_args(argv)
    try:
        revision = 2 if (args.uav01_round2 or args.three_serial_policy) else args.revision
        content = verify(revision=revision, exported_file=args.verify_file, uav01_round2=args.uav01_round2,
                         three_serial_policy=args.three_serial_policy)
        if args.output is not None:
            _export(args.output, content)
            print(args.output.resolve())
        else:
            print(sha256(content).hexdigest())
    except (OSError, ValueError) as exc:
        print(f"sitl_safety_approval_invalid:{exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
