"""Small synthetic records only; the offline reviewer needs no running services."""
import json
from hashlib import sha256

import pytest

from uav_runtime.research.fleet_replay import review_fleet


def _bytes(doc):
    return json.dumps(doc, ensure_ascii=False).encode()


def _frame(at, owner, source):
    vehicles = [
        {"id": node, "model": "four-wheel-rover", "vehicle_type": "ugv",
         "connected": not (at and node == "car"),
         "pose": {"frame": "ENU", "position_m": {"x": x, "y": 0, "z": 1}}}
        for node, x in (("car", 0), ("spare", 10))
    ]
    return {
        "snapshot": {"version": "1.0", "timestamp_ms": at, "full_state": True,
                     "frame": {"type": "ENU"}, "source": {"id": source, "kind": "demo"},
                     "vehicles": vehicles},
        "assignments": [{"node_id": owner, "task_id": "跑道"}],
    }


@pytest.fixture
def replay():
    return {
        "format": "qinglan-replay-v1", "execution_authorized": False, "scenario_id": "接力",
        "scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1", "seed": 1,
        "geometry_version": "qinglan-geometry-2",
        "runs": [{"run_id": name, "algorithm_version": "v1",
                  "frames": [_frame(0, "car", "qinglan-fleet-lab"),
                             _frame(250, owner, "qinglan-fleet-lab")]}
                 for name, owner in (("A", "car"), ("B", "spare"))],
    }


@pytest.fixture
def evidence(replay):
    identity = ("scene_id", "map_version", "geometry_version", "scenario_id", "seed")
    return {
        "mode": "synthetic_planar_demo", "execution_authorized": False, "model_called": False,
        "config": {**{k: replay[k] for k in identity}, "catalog_id": "qinglan-city-entities-v1"},
        "replay_sha256": sha256(_bytes(replay)).hexdigest(),
        "runs": [
            {"run_id": "B", "metrics": {"success": True}, "decisions": [{
                "time_ms": 250, "reason": "TRANSFER_NOW", "task_id": "跑道",
                "estimate": {"handoff": True, "reason": "TRANSFER_NOW", "history_support": 12},
                "owner": "car", "backup": "spare", "kept": {}, "assigned": {"spare": "跑道"},
            }]},
            {"run_id": "A", "decisions": [{"time_ms": 250, "reason": "KEEP",
                                           "assigned": {}, "kept": {"car": "跑道"}}]},
        ],
    }


def test_standalone_streets_is_a_timeline_not_an_arrival(replay):
    replay["runs"] = [{
        "run_id": "roads", "algorithm_version": "本地路网",
        "frames": [_frame(t, "car", "qinglan-streets") for t in (0, 250)],
        "decisions": [{"time_ms": 250, "input": {"elapsed_ms": 0},
                       "estimate": {"elapsed_ms": 0, "reason": "WAIT_AND_RECHECK", "handoff": False}}],
        "events": [{"time_ms": 250, "message": "模拟到点"}, {"time_ms": 250, "message": "结束"}],
    }]
    report = review_fleet(replay, raw=_bytes(replay))
    replay["runs"][0]["decisions"][0]["estimate"]["handoff"] = True
    with pytest.raises(ValueError, match="street_estimate_mismatch"):
        review_fleet(replay, raw=_bytes(replay))
    assert report["evidence_paired"] is report["producer_authenticated"] is False
    assert report["runs"] == [{
        "run_id": "roads", "algorithm_version": "本地路网", "node_ids": ["car", "spare"],
        "frame_count": 2, "duration_ms": 250, "assignment_count": 2, "decision_count": 1, "event_count": 2,
    }]


def test_pair_by_run_id_not_order_and_never_copy_producer_metrics(replay, evidence):
    evidence["config"].update(
        tick_ms=250, horizon_ms=250, tasks={"跑道": {}},
        nodes={n: {"model": "four-wheel-rover", "vehicle_type": "ugv"} for n in ("car", "spare")},
    )
    report = review_fleet(replay, raw=_bytes(replay), evidence=evidence)
    assert report["replay_sha256"] == evidence["replay_sha256"]
    assert report["evidence_paired"] is True
    assert report["producer_authenticated"] is report["execution_authorized"] is False
    assert [r["run_id"] for r in report["runs"]] == ["A", "B"]
    assert all(r["decision_count"] == 1 and "metrics" not in r for r in report["runs"])


def test_exact_bytes_and_object_must_both_match(replay, evidence):
    raw = _bytes(replay)
    with pytest.raises(ValueError, match="fleet_evidence_hash_mismatch"):
        review_fleet(replay, raw=raw + b" ", evidence=evidence)
    replay["seed"] += 1
    with pytest.raises(ValueError, match="fleet_bytes_mismatch"):
        review_fleet(replay, raw=raw, evidence=evidence)


def test_bound_catalog_requires_both_the_reviewed_digest_and_the_correct_pair(replay, evidence):
    from uav_runtime.research.catalog import QINGLAN_CATALOG_SHA256, QINGLAN_FLEET_DIGEST, compact_digest
    from uav_runtime.research.review import review_bytes

    data = _bytes(replay)
    solo = review_bytes(data)
    assert solo["identity"]["catalog_sha256"] is None
    evidence.update(catalog_digest=QINGLAN_FLEET_DIGEST, scenario_digest=compact_digest(evidence["config"]))
    paired = review_bytes(data, evidence=_bytes(evidence))
    assert paired["identity"]["catalog_sha256"] == QINGLAN_CATALOG_SHA256
    assert paired["review_id"] != solo["review_id"]
    assert paired["input_sha256"]["artifact"] == solo["input_sha256"]["artifact"]
    with pytest.raises(ValueError, match="fleet_catalog_digest_mismatch"):
        review_bytes(data, evidence=_bytes(dict(evidence, catalog_digest=QINGLAN_CATALOG_SHA256)))
    with pytest.raises(ValueError, match="fleet_scenario_digest_mismatch"):
        review_bytes(data, evidence=_bytes(dict(evidence, scenario_digest="0" * 64)))


@pytest.mark.parametrize("change,code", [
    (lambda f: f.update(execution_authorized=0), "fleet_not_offline"),
    (lambda f: f["snapshot"].update(live=True), "fleet_not_offline"),
    (lambda f: f["snapshot"]["source"].update(kind="physical"), "demo_source_mismatch"),
    (lambda f: f["snapshot"].update(full_state=False), "fleet_snapshot_invalid"),
    (lambda f: f["snapshot"].update(timestamp_ms=0), "fleet_frame_time_invalid"),
    (lambda f: f["snapshot"].update(timestamp_ms=True), "fleet_frame_time_invalid"),
    (lambda f: f["snapshot"]["vehicles"][1].update(id="car"), "fleet_vehicle_invalid"),
    (lambda f: f["snapshot"]["vehicles"][1].update(model="crawler"), "fleet_vehicle_invalid"),
    (lambda f: f["snapshot"]["vehicles"][1]["pose"].update(frame="NED"), "fleet_pose_invalid"),
    (lambda f: f["assignments"][0].update(node_id="absent"), "fleet_assignments_invalid"),
    (lambda f: f["assignments"].extend(f["assignments"]), "fleet_assignments_invalid"),
])
def test_bad_frame(replay, change, code):
    change(replay["runs"][0]["frames"][1])
    with pytest.raises(ValueError, match=code):
        review_fleet(replay, raw=_bytes(replay))


def test_initial_observations_must_agree(replay):
    replay["runs"][1]["frames"][0]["snapshot"]["vehicles"].reverse()
    with pytest.raises(ValueError, match="fleet_initial_state_mismatch"):
        review_fleet(replay, raw=_bytes(replay))


def test_embedded_and_paired_decisions_cannot_compete(replay, evidence):
    replay["runs"][0]["decisions"] = [{"time_ms": 1}]
    raw = _bytes(replay)
    evidence["replay_sha256"] = sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="fleet_ambiguous_timeline"):
        review_fleet(replay, raw=raw, evidence=evidence)


@pytest.mark.parametrize("change,code", [
    (lambda e: e.update(model_called=True), "fleet_not_offline"),
    (lambda e: e["config"].update(seed=True), "fleet_evidence_identity_mismatch"),
    (lambda e: e["config"].update(catalog_id="other"), "fleet_evidence_identity_mismatch"),
    (lambda e: e["config"].update(nodes={"old": {}}), "fleet_nodes_mismatch"),
    (lambda e: e["config"].update(tasks={"other": {}}), "fleet_tasks_mismatch"),
    (lambda e: e["config"].update(tick_ms=50), "fleet_tick_mismatch"),
    (lambda e: e["config"].update(horizon_ms=500), "fleet_horizon_mismatch"),
    (lambda e: e["runs"][0].update(run_id="prior"), "fleet_evidence_runs_mismatch"),
    (lambda e: e["runs"][0].update(run_id="A"), "fleet_run_id_invalid"),
    (lambda e: e["runs"][0].update(events=[{"time_ms": 5}]), "fleet_event_time_invalid"),
    (lambda e: e["runs"][0]["decisions"][0].update(time_ms=1), "fleet_decision_time_invalid"),
    (lambda e: e["runs"][0]["decisions"].extend(e["runs"][0]["decisions"]), "fleet_decision_time_invalid"),
    (lambda e: e["runs"][0]["decisions"][0].update(kept={"spare": "跑道"}), "fleet_decision_assignment_mismatch"),
    (lambda e: e["runs"][0]["decisions"][0].update(assigned={"car": "跑道"}), "fleet_decision_assignment_mismatch"),
    (lambda e: e["runs"][0]["decisions"][0]["estimate"].update(handoff=False), "fleet_estimate_mismatch"),
])
def test_bad_pair(replay, evidence, change, code):
    change(evidence)
    with pytest.raises(ValueError, match=code):
        review_fleet(replay, raw=_bytes(replay), evidence=evidence)
