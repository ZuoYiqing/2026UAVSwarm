"""Offline coverage of the scoped producer and explicit identity revocation."""
import io
import json
from datetime import datetime, timedelta, timezone
from subprocess import TimeoutExpired

import pytest

from simulation.px4_gazebo import runtime_evidence
from simulation.px4_gazebo.scripts import calibration_loop
from simulation.px4_gazebo.scripts import trial_calibration as trial
from simulation.px4_gazebo.scripts.verify_sitl_safety_approval import verify


@pytest.fixture(params=[False, True], ids=["uav01", "three-serial"])
def policy(monkeypatch, tmp_path, request):
    approval = tmp_path / "approval.json"
    three_serial = request.param
    approval.write_bytes(verify(revision=2, uav01_round2=not three_serial, three_serial_policy=three_serial))
    document = json.loads(approval.read_bytes())
    ground = {key: document[key] for key in ("scene_id", "map_version", "world_sha256", "world_sha256_scheme")}
    state_path = tmp_path / "harness_state.json"
    state = {"run_id": "run-a", "manifest_path": str(trial.CAMERA_CONFIG.resolve()),
             "world_sha256": document["world_sha256"], "gazebo_processes": [{"pid": 42}], "px4_dir": str(tmp_path),
             "px4_commit": document["environment"]["px4_commit"],
             "gazebo_version": document["environment"]["gazebo_sim_version"]}
    monkeypatch.setattr(trial.harness, "STATE_PATH", state_path)
    monkeypatch.setattr(trial.harness, "read_state", lambda path: state)
    monkeypatch.setattr(trial, "from_managed_world", lambda *_: ground)
    monkeypatch.setattr(trial, "server_identity", lambda _: {"process_identity_valid": True, "processes": []})
    monkeypatch.setattr(trial, "transport_environment", lambda _: {})
    monkeypatch.setattr(trial, "_pinned_bytes", lambda *_args, **_kwargs: b"")
    for name in trial.TRANSPORT_ENV:
        monkeypatch.delenv(name, raising=False)
    return trial.TrialCalibration(
        approval, trial.CAMERA_CONFIG, state_path, state["run_id"], "http://localhost/api",
        three_serial_policy=three_serial,
    )


def anchor(policy, i, *, age_s=3):
    sampled = datetime.now(timezone.utc) - timedelta(seconds=age_s)
    return {
        "contract_version": "1.0", "status": "calibrated", "valid": True, "origin_continuity": "verified",
        "node_id": f"UAV-0{i}", "scene_id": policy.ground["scene_id"], "map_version": policy.ground["map_version"],
        "source_timestamp": sampled.isoformat(), "calibration_version": f"version-{i}", "valid_for_ms": 60000,
        "context": {"run_id": "run-a", "origin": {"ref_timestamp": 1}, "process_identity": {"pid": i}, "model_id": i},
        "evidence": {"fixed_translation": {"maximum_error_m": 0.039, "world_sha256": policy.ground["world_sha256"]}},
    }


def test_only_verified_fixed_translation_gets_trial_scope(policy):
    raw = anchor(policy, 1)
    assert raw["valid_for_ms"] == 60000
    extended = policy.scoped_evidence(raw)
    assert extended["valid_for_ms"] == 300000
    assert extended["evidence"]["fixed_translation"]["authorization"] == {
        "scope": ("sitl_three_serial_v1" if "single_vehicle_trial_node_id" not in policy.approval["live_conditions"]
                  else "sitl_uav01_round2"),
        "approval_sha256": policy.approval_sha256,
    }
    raw["evidence"]["fixed_translation"]["maximum_error_m"] = 0.041
    with pytest.raises(ValueError, match="fixed_translation_unverified"):
        policy.scoped_evidence(raw)
    raw["context"]["run_id"] = "old"
    with pytest.raises(ValueError, match="run_changed"):
        policy.scoped_evidence(raw)


@pytest.mark.parametrize("kind,scoped,accepted", [
    ("calibration", True, True), ("calibration", False, False), ("simulation", True, False),
])
def test_long_ttl_publisher_accepts_only_scoped_calibration(policy, monkeypatch, kind, scoped, accepted):
    row = anchor(policy, 1)
    if scoped:
        row = policy.scoped_evidence(row)
    row["valid_for_ms"] = 300000
    sent = []

    class Response(io.BytesIO):
        status = 200

    class Opener:
        def open(self, request, timeout):
            sent.append(json.loads(request.data))
            return Response(b"{}")

    monkeypatch.setattr(runtime_evidence.urllib.request, "build_opener", lambda *_: Opener())
    if not accepted:
        with pytest.raises(ValueError, match="invalid_evidence_timestamp_or_ttl"):
            runtime_evidence.publish("http://localhost/api", row, kind=kind)
        assert not sent
        return
    assert runtime_evidence.publish("http://localhost/api", row, kind=kind)["http_status"] == 200
    assert 290000 < sent[0]["valid_for_ms"] < 300000


def test_trial_keeps_120_second_cadence_only_with_acknowledged_coverage(policy):
    required_s = (calibration_loop.TRIAL_INTERVAL_S + 3 + calibration_loop.TRIAL_LAND_RESERVE_S)
    anchors = {f"UAV-0{i}": (policy.scoped_evidence(anchor(policy, i, age_s=30)), True) for i in (1, 2, 3)}
    assert policy.can_wait(anchors, required_s)
    anchors["UAV-03"] = policy.scoped_evidence(anchor(policy, 3, age_s=180)), True
    assert not policy.can_wait(anchors, required_s)
    assert not policy.can_wait({}, required_s)
    assert calibration_loop.DEFAULT_INTERVAL_S == 35
    assert calibration_loop.TRIAL_INTERVAL_S == 120


def test_watch_revokes_only_observed_identity_changes_and_latches_prior_anchor(policy, monkeypatch):
    anchors = {f"UAV-0{i}": (policy.scoped_evidence(anchor(policy, i)), True) for i in (1, 2, 3)}

    def origin(vehicle):
        node = vehicle["node_id"]
        if node == "UAV-03":
            raise TimeoutExpired("px4-listener", 3)
        before = anchors[node][0]["context"]
        return {**before, "origin": {"ref_timestamp": 2}} if node == "UAV-01" else before

    monkeypatch.setattr(trial, "read_origin_context", origin)
    monkeypatch.setattr(trial, "capture_poses", lambda *_: [{"pose": [{"name": "x500_mono_cam_1", "id": 999}]}])
    sent = []

    def send(_base, row, *, kind):
        assert kind == "calibration"
        sent.append(row)
        return {"http_status": 200, "response": {"calibration": {"status": "unavailable"}}}

    monkeypatch.setattr(trial, "publish", send)
    policy.watch(anchors)
    policy.watch(anchors)
    assert {r["node_id"]: r["revocation_reason"] for r in sent} == {
        "UAV-01": "calibration_origin_changed", "UAV-02": "calibration_model_changed",
    }
    assert len(sent) == 2
    for row in sent:
        old = anchors[row["node_id"]][0]
        assert row["calibration_version"] == old["calibration_version"]
        assert row["context"] == old["context"]
        assert row["source_timestamp"] > old["source_timestamp"]
        assert row["valid_for_ms"] == 60000 and row["valid"] is False and row["status"] == "unavailable"
        with pytest.raises(ValueError, match="anchor_revoked"):
            policy.scoped_evidence(old)
    assert policy.pending == {} and "UAV-03" not in policy.revoked


def test_confirmed_process_exit_is_distinct_from_failed_probe(policy, monkeypatch):
    def fail(_vehicle):
        raise ValueError("calibration_process_exited")

    monkeypatch.setattr(trial, "read_origin_context", fail)
    assert trial._px4_identity_change({}, anchor(policy, 1)) == "calibration_process_changed"


def test_px4_checkout_mismatch_reports_field_observed_commit_and_path(policy, monkeypatch):
    actual = dict(trial.harness.read_state(policy.state_path), px4_commit="16757e01", px4_dir="/root/PX4-Autopilot")
    monkeypatch.setattr(trial.harness, "read_state", lambda _path: actual)
    with pytest.raises(ValueError, match=r"px4_commit:expected=.*observed=16757e01,px4_dir=/root/PX4-Autopilot"):
        trial.TrialCalibration(
            policy.approval_file, trial.CAMERA_CONFIG, policy.state_path, policy.run_id, policy.runtime_base,
            three_serial_policy=policy.calibration_scope == "sitl_three_serial_v1",
        )
