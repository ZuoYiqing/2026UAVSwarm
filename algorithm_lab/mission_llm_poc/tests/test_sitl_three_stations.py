import json
from pathlib import Path

import pytest

from uavswarm_llm_lab import sitl_three_stations as m


SCENARIO = Path(__file__).resolve().parents[3] / "scenarios/simple_recon_v0_1"
SCENE = SCENARIO / "scene.json"
WORLD = SCENARIO / "worlds/simple_recon_v0_1.sdf"
REVIEW = Path(__file__).resolve().parents[1] / "examples/sitl_three_stations_v1/geometry-review.json"


def test_reference_is_deterministic_serial_and_non_authorizing():
    result = m.build_reference(SCENE, WORLD)
    assert result == m.build_reference(SCENE, WORLD)
    assert result == json.loads(REVIEW.read_bytes())
    assert result["status"] == "pending_simulation_review"
    assert result["execution_authorized"] is result["runtime_submission_allowed"] is False
    assert "simulation_run_id" not in result and "safety_evidence_id" not in result
    p = result["proposal_template"]
    assert p["schema_version"] == "0.2"
    assert p["execution_order"] == [r["task_id"] for r in result["nominal_routes"]]
    assert {r["node_id"] for r in p["assignments"]} == set(m.NODE_IDS)
    arrivals = set()
    waypoints = {w["waypoint_id"]: w["position_m"] for w in result["waypoints"]}
    for group, route in zip(p["assignments"], result["nominal_routes"], strict=True):
        steps = group["actions"]
        assert [s["action_type"] for s in steps] == ["TAKEOFF", "GOTO", "HOLD", "GOTO", "LAND"]
        assert steps[1]["waypoint_role"] == "arrival" and steps[3]["waypoint_role"] == "transit"
        assert route["nominal_polyline"][0] == route["nominal_polyline"][-1] == route["launch_position_m"]
        assert route["nominal_polyline"][2] == waypoints[steps[1]["waypoint_id"]]
        assert route["nominal_polyline"][3] == waypoints[steps[3]["waypoint_id"]]
        arrivals.add(tuple(waypoints[steps[1]["waypoint_id"]].values()))
        assert min(route["min_nfz_edge_m"], route["min_obstacle_edge_m"]) >= 5
        assert min(route["arrival_nfz_edge_m"], route["arrival_obstacle_edge_m"]) >= 10
        assert route["min_parked_node_distance_m"] >= 7
    assert len(arrivals) == 3
    assert [v["round_trip_horizontal_m"] for v in result["nominal_routes"]] == sorted(
        v["round_trip_horizontal_m"] for v in result["nominal_routes"]
    )


def test_hash_pin_rejects_changed_world(tmp_path):
    changed = tmp_path / "changed.sdf"
    changed.write_bytes(WORLD.read_bytes() + b" ")
    with pytest.raises(ValueError, match="SITL_WORLD_HASH_MISMATCH"):
        m.build_reference(SCENE, changed)


def test_exact_horizontal_clearance_includes_segment_interior():
    assert m._segment_distance((0, 1), (-1, 0), (1, 0)) == 1
    assert m._segment_box_distance((-2, 0), (2, 0), (-1, 1, -1, 1)) == 0
    assert m._segment_box_distance((-2, 2), (2, 2), (-1, 1, -1, 1)) == 1
    assert m._segment_box_distance((2, 2), (2, 2), (-1, 1, -1, 1)) == pytest.approx(2 ** 0.5)
