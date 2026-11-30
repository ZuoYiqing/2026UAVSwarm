import json
from copy import deepcopy
from http.client import HTTPConnection
from pathlib import Path
from threading import Thread

import pytest

from uavswarm_llm_lab import sitl_three_stations as geometry
from uavswarm_llm_lab import sitl_three_stations_http as http


SCENARIO = Path(__file__).resolve().parents[3] / "scenarios/simple_recon_v0_1"
SCENE = SCENARIO / "scene.json"
WORLD = SCENARIO / "worlds/simple_recon_v0_1.sdf"


@pytest.fixture
def data():
    # Only parser/admission unit tests; no active run or safety approval exists.
    ref = geometry.build_reference(SCENE, WORLD)
    scene = json.loads(SCENE.read_bytes())
    approved_fixture = {"contract_version": "1.0", "status": "approved", "evidence_id": "unit-test-only", **http.PINNED}
    context_fixture = {
        **http.PINNED, "snapshot_id": "unit-test-snapshot", "simulation_run_id": "unit-test-run",
        "safety_evidence_id": approved_fixture["evidence_id"],
        "fleet": [{"node_id": s["node_id"], "connected": True, "stale": False, "armed": False, "landed": True,
                   "spatial": {"frame": "scene_ned", "public_position_usable": True,
                               "position_m": deepcopy(s["launch_position_m"]), "sample_timestamp": "fixture-only",
                               "position_sequence": 1, "position_epoch": 0}}
                  for s in ref["nominal_routes"]],
    }
    return {"contract_version": "1.0", "objective": geometry.OBJECTIVE, "context": context_fixture}, ref, scene, approved_fixture


def test_proposed_bundle_preserves_runtime_identity_and_uses_the_reviewed_points(data):
    req, ref, scene, test_approval = data
    bundle = http.propose(req, approved=test_approval, reference=ref, scene=scene)
    p, c = bundle["proposal"], bundle["context"]
    assert p["status"] == "proposed" and p["execution_authorized"] is False
    assert p["assignments"] == ref["proposal_template"]["assignments"]
    assert p["execution_order"] == ref["proposal_template"]["execution_order"]
    assert c["waypoints"] == ref["waypoints"] and "waypoints" not in req["context"]
    assert all(p[k] == c[k] == req["context"][k] for k in http.IDENTITY)
    assert p["candidate_id"] == ref["candidate_id"]
    assert p["mission_id"] != p["candidate_id"]


@pytest.mark.parametrize(("path", "value", "reason"), [
    (("objective",), "其他请求", "SITL_OBJECTIVE_UNSUPPORTED"),
    (("context", "world_sha256"), "other-world", "SITL_SCENE_OR_WORLD_MISMATCH"),
    (("context", "simulation_run_id"), "", "SITL_RUNTIME_CONTEXT_REQUIRED"),
    (("context", "safety_evidence_id"), "other-approval", "SITL_SIMULATION_APPROVAL_REQUIRED"),
    (("context", "waypoints"), [], "SITL_EXTERNAL_WAYPOINTS_REFUSED"),
    (("context", "fleet", 0, "node_id"), "UAV-99", "SITL_THREE_NODES_REQUIRED"),
    (("context", "fleet", 0, "stale"), True, "SITL_NODE_OFFLINE_OR_STALE"),
    (("context", "fleet", 0, "landed"), False, "SITL_NODE_NOT_LANDED_AND_DISARMED"),
    (("context", "fleet", 1, "spatial", "public_position_usable"), False, "SITL_CALIBRATED_POSITION_REQUIRED"),
    (("context", "fleet", 1, "spatial", "position_m", "north_m"), 1, "SITL_OBSERVED_STARTS_FAIL_STATIC_SCREEN"),
])
def test_rejected_context_is_not_replanned(data, path, value, reason):
    req, ref, scene, test_approval = data
    pointer = req
    for k in path[:-1]:
        pointer = pointer[k]
    pointer[path[-1]] = value
    actual = http.propose(req, approved=test_approval, reference=ref, scene=scene)["proposal"]
    assert (actual["status"], actual["reason_code"]) == ("rejected", reason)
    assert actual["execution_authorized"] is False
    assert "assignments" not in actual


def test_loopback_provider_requires_simulation_file_and_refuses_browser(tmp_path, data):
    req, _, _, test_approval = data
    synthetic_file = tmp_path / "unit-test-only.json"
    with http.create_server(0, scene_path=SCENE, world_path=WORLD, safety_file=synthetic_file) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.1}, daemon=True)
        worker.start()

        def post(headers):
            conn = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                conn.request("POST", http.PATH, json.dumps(req), headers={"Content-Type": "application/json", **headers})
                res = conn.getresponse()
                return res.status, json.load(res)
            finally:
                conn.close()

        try:
            status, body = post({})
            assert status == 200
            assert body["proposal"]["reason_code"] == "SITL_SIMULATION_APPROVAL_REQUIRED"
            synthetic_file.write_text(json.dumps(test_approval), encoding="utf-8")
            status, body = post({})
            assert status == 200 and body["proposal"]["status"] == "proposed"
            assert post({"Origin": "http://127.0.0.1:5178"})[0] == 403
        finally:
            server.shutdown()
            worker.join(timeout=2)
