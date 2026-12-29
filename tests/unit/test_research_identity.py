"""Small synthetic extracts; no dependence on local archives or SITL services."""

from copy import deepcopy

import pytest

from uav_runtime.research.catalog import QINGLAN_CATALOG_SHA256
from uav_runtime.research.identity import research_identity
from uav_runtime.research.motion_audit import review_motion

_SCENE = {"scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1"}
_WORLD = "fbced215477c05129db7d5f57053c1c48037bd81b388a3bae2b8c5c9f827f028"


def _demo(source="qinglan-fleet-lab"):
    return {
        **_SCENE, "format": "qinglan-replay-v1", "geometry_version": "qinglan-geometry-2",
        "execution_authorized": False,
        "runs": [{"run_id": "A", "frames": [{"snapshot": {
            "source": {"id": source, "kind": "demo"}, "frame": {"type": "ENU"},
            "timestamp_ms": t,
        }} for t in [0, 125]]}],
    }


def _audit():
    fault = "UAV-01:position_error_above_40mm"
    abort = f"monitor_rejected:['{fault}']"
    nodes = {}
    for i in (1, 2, 3):
        active = i == 1
        nodes[f"UAV-0{i}"] = {
            "landed": True, "passed": not active, "landing_error_m": .1,
            "max_displacement_m": 1 if active else 0,
            "first_breach": ({"phase": "takeoff", "sample_us": 49, "error_m": [.04035, .0396]}
                             if active else None),
            "log": {
                "window_us": [20, 80], "system_id": i, "passed": not active,
                "reasons": ["local_trace_incomplete_or_invalid", "imu_log_gap"] if active else [],
                "local": {"count": 3, "matched": 1 if active else 3,
                          "missing_at_logger_us": [77, 78] if active else []},
                "landed": {"final": 1, "final_us": 75},
                "arming_state": {"final": 1, "final_us": 74},
            },
        }
    return {
        "scene": _SCENE["scene_id"], "map_version": _SCENE["map_version"], "world": _WORLD,
        "run_id": "a" * 32, "binary": "b" * 64, "passed": False, "limit_m": .04,
        "window_us": [20, 80], "nodes": nodes, "command_abort": abort,
        "faults": {key: {"stage": "takeoff", "sim_us": 50} for key in [fault, abort]},
        "events": [{"phase": phase, "sim_us": stamp} for phase, stamp in
                   [("arm", 30), ("takeoff", 35), ("recovery_land", 50), ("end", 70)]],
        "receipts": {"land": {"command": 21, "result": 0,
                              "result_name": "MAV_RESULT_ACCEPTED", "timeout": False}},
    }


def test_successful_cli_review_preserves_the_failure_and_deduplicates_identical_files(tmp_path, capsys):
    import json
    from uav_runtime.research.review import main

    ids = []
    for name in ("audit.json", "copy.json"):
        path = tmp_path / name
        path.write_bytes(json.dumps(_audit()).encode())
        assert main([str(path)]) == 0
        result = json.loads(capsys.readouterr().out)
        assert result["result"] == "consistent" and result["summary"]["passed"] is False
        assert result["execution_authorized"] is False and result["live"] is False
        ids.append(result["review_id"])
    assert ids[0] == ids[1]


def test_same_scene_does_not_bind_catalog_geometry_and_world():
    replay = {"schema": "task-memory-replay-v1", "mode": "offline_replay", "dialogue_id": "d",
              "execution_authorized": False, "catalog_sha256": QINGLAN_CATALOG_SHA256,
              "catalog": {**_SCENE, "catalog_id": "qinglan-city-entities-v1"}}
    memory = research_identity(replay["schema"], replay)
    demo = research_identity("qinglan-replay-v1", _demo("qinglan-streets"))
    motion = research_identity("qinglan-motion", _audit())
    assert (memory["frame"], demo["frame"], motion["frame"]) == (None, "ENU", "NED")
    assert (memory["clock"], demo["clock"], motion["clock"]) == ("turn_index", "relative_ms", "sim_us")
    assert motion["georeferenced"] is False
    assert memory["catalog_sha256"] == QINGLAN_CATALOG_SHA256
    assert demo["geometry_version"] == "qinglan-geometry-2"
    assert motion["world_sha256"] == _WORLD
    assert demo["catalog_sha256"] is motion["catalog_sha256"] is None
    assert memory["geometry_version"] is motion["geometry_version"] is None
    assert motion["geometry_sha256"] is None
    assert memory["world_sha256"] is demo["world_sha256"] is None
    assert all(row["live"] is row["execution_authorized"] is False for row in (memory, demo, motion))
    with pytest.raises(ValueError, match="memory_identity_mismatch"):
        research_identity(replay["schema"], dict(replay, catalog_sha256="f" * 64))


@pytest.mark.parametrize("change", [
    {"source": {"kind": "live", "id": "qinglan-fleet-lab"}},
    {"source": {"kind": "demo", "id": "qinglan-streets"}}, {"frame": {"type": "NED"}},
])
def test_later_frame_cannot_replace_demo_source_or_frame(change):
    replay = _demo()
    replay["runs"][0]["frames"][1]["snapshot"].update(change)
    with pytest.raises(ValueError, match="demo_"):
        research_identity(replay["format"], replay)


def test_failure_is_not_revoked_by_reported_ground_or_ack():
    audit = _audit()
    original = deepcopy(audit)
    result = review_motion(audit)
    assert audit == original
    assert result["first_breach"]["max_error_m"] == .04035 > result["limit_m"]
    assert result["first_breach"]["sample_us"] < result["recovery_land_us"]
    assert result["accepted_ack_phases"] == ["land"]
    assert all(node["landed"] and node["disarmed"] for node in result["nodes"].values())
    assert result["nodes"]["UAV-01"]["missing_local_samples"] == 2
    assert "imu_log_gap" in result["nodes"]["UAV-01"]["log_reasons"]
    assert result["passed"] is result["execution_authorized"] is False
    audit["nodes"]["UAV-01"]["landed"] = False
    assert review_motion(audit)["nodes"]["UAV-01"]["landed"] is False


@pytest.mark.parametrize("change", [
    {"world": "c" * 64}, {"scene": "other"}, {"map_version": "future"}, {"passed": True},
    {"passed": 0}, {"limit_m": .05}, {"window_us": [30, 80]}, {"command_abort": None},
    {"catalog_sha256": QINGLAN_CATALOG_SHA256}, {"execution_authorized": True},
    {"plan_id": "other"}, {"live": True}, {"events": []}, {"nodes": {}},
    {"source_geometry_sha256": "c" * 64}, {"receipts": {"land": {"command": 22}}},
])
def test_motion_rejects_incompatible_or_contradictory_evidence(change):
    with pytest.raises(ValueError, match="^(motion_|research_)"):
        review_motion(dict(_audit(), **change))


@pytest.mark.parametrize("errors", [[.04, .04], [.05], [.05, float("nan")], [True, .05], [-1, .045]])
def test_breach_requires_two_valid_residuals_and_a_strict_breach(errors):
    audit = _audit()
    audit["nodes"]["UAV-01"]["first_breach"]["error_m"] = errors
    with pytest.raises(ValueError, match="motion_breach_error_invalid"):
        review_motion(audit)


def test_rejects_stale_status_and_foreign_log_windows():
    audit = _audit()
    audit["nodes"]["UAV-01"]["log"]["arming_state"]["final_us"] = 42
    with pytest.raises(ValueError, match="motion_node_state_invalid"):
        review_motion(audit)
    audit = _audit()
    audit["nodes"]["UAV-02"]["log"]["window_us"] = [30, 80]
    with pytest.raises(ValueError, match="motion_log_identity_mismatch"):
        review_motion(audit)


def test_rejects_inconsistent_logger_gap_counts_and_pass_flags():
    audit = _audit()
    audit["nodes"]["UAV-01"]["log"]["local"]["matched"] = 3
    with pytest.raises(ValueError, match="motion_log_gap_invalid"):
        review_motion(audit)
    audit = _audit()
    audit["nodes"]["UAV-03"]["landed"] = False
    with pytest.raises(ValueError, match="motion_node_verdict_mismatch"):
        review_motion(audit)
