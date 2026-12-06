"""Synthetic calibration evidence; no network or simulator processes."""
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from tests.unit.test_runtime_action_lifecycle import install_registry
from tests.unit.test_runtime_ground_completion import GROUND
from uav_runtime.http.state_store import RuntimeStateStore, SitlTrialCalibrationScope


STAMP = datetime(2026, 12, 6, tzinfo=timezone.utc)
RUN = "managed-fixture-run"
NODE = "UAV-01"
SHA = "b" * 64


@pytest.fixture
def evidence(monkeypatch):
    registry, _ = install_registry(monkeypatch)
    registry.scene_id = GROUND["scene_id"]
    handle = registry.get_vehicle(NODE)
    handle.session._position_epoch = 0
    clock = [0.0]
    store = RuntimeStateStore(vehicle_registry=registry, clock=lambda: STAMP.timestamp() + clock[0],
                              monotonic=lambda: 100.0 + clock[0])
    health = {
        "contract_version": "1.0", "run_id": RUN, "source_timestamp": STAMP.isoformat(),
        "valid_for_ms": 300000, "process_identity_valid": True, "clock_advancing": True,
        "world": {"status": "ready"}, "models": [{"node_id": NODE, "status": "ready"}],
        "ground_reference": {**GROUND, "world_sha256_scheme": "sha256-lf-v1"},
        **{k: GROUND[k] for k in ("scene_id", "map_version", "world_sha256")},
    }
    cal = {
        "node_id": NODE, "scene_id": GROUND["scene_id"], "map_version": GROUND["map_version"],
        "status": "calibrated", "valid": True, "calibration_version": "initial", "local_origin_id": "initial-origin",
        "source_timestamp": STAMP.isoformat(), "valid_for_ms": 300000,
        "origin_continuity": "verified", "axis_alignment": "ned_aligned", "transform_version": "ned-translation-1",
        "scene_origin": {"kind": "gazebo_world_ned", "north_m": 0., "east_m": 0., "down_m": 0.},
        "altitude_reference": "scene_origin_z_down",
        "translation_scene_ned_m": {"north": 0., "east": 0., "down": 0.},
        "evidence_source": "gazebo_pose_and_px4_uorb_vehicle_local_position",
        "context": {"run_id": RUN, "process_identity": {"pid": 4}, "model_id": 3,
                    "origin": {"ref_timestamp": 5, "ref_lat": 1., "ref_lon": 2., "ref_alt": 0.,
                               "xy_reset_counter": 0, "z_reset_counter": 0}},
        "evidence": {"fixed_translation": {"world_sha256": GROUND["world_sha256"],
                                            "maximum_error_m": .03, "maximum_allowed_error_m": .04,
                                            "authorization": {"scope": "sitl_uav01_round2", "approval_sha256": SHA}}},
    }
    scope = SitlTrialCalibrationScope(RUN, GROUND["scene_id"], GROUND["map_version"], GROUND["world_sha256"], SHA)
    return SimpleNamespace(store=store, clock=clock, scope=scope, cal=cal, health=health, handle=handle)


@pytest.mark.parametrize("change,limit", [
    ("none", 300000), ("unconfigured", 60000), ("no_run_yet", 60000), ("approval", 60000),
    ("world", 60000), ("map", 60000), ("residual", 60000), ("origin", 60000), ("source", 60000),
])
def test_extended_calibration_requires_explicit_approved_scope_and_fixed_evidence(evidence, change, limit):
    store, row = evidence.store, evidence.cal
    if change != "unconfigured":
        store.configure_trial_calibration(evidence.scope)
    if change != "no_run_yet":
        assert store.update_simulation_evidence(evidence.health)["valid_for_ms"] == 60000
    fixed = row["evidence"]["fixed_translation"]
    if change == "approval":
        fixed["authorization"]["approval_sha256"] = "c" * 64
    elif change == "world":
        fixed["world_sha256"] = "d" * 64
    elif change == "map":
        row["map_version"] = "other-map"
    elif change == "residual":
        fixed["maximum_error_m"] = .041
    elif change == "origin":
        row["context"]["origin"].pop("xy_reset_counter")
    elif change == "source":
        row["evidence_source"] = "not-the-fixed-translation-producer"
    assert store.update_coordinate_calibration(row)["valid_for_ms"] == limit
    evidence.clock[0] = 65
    assert store.coordinate_calibration(NODE)[1] == ("calibrated" if limit == 300000 else "stale")
    evidence.clock[0] = 301
    assert store.coordinate_calibration(NODE)[1] == "stale"


def stamped(row, seconds, **changes):
    return {**row, **changes, "source_timestamp": (STAMP + timedelta(seconds=seconds)).isoformat()}


@pytest.mark.parametrize("reason,change", [
    ("calibration_origin_changed", "origin"), ("calibration_process_changed", "process_identity"),
    ("calibration_model_changed", "model_id"), ("calibration_world_changed", None),
])
def test_observed_identity_revocation_removes_geometry_and_refuses_late_replay(evidence, reason, change):
    store, row = evidence.store, evidence.cal
    store.configure_trial_calibration(evidence.scope)
    store.update_simulation_evidence(evidence.health)
    store.update_coordinate_calibration(row)
    initial = store.ground_landing_context(NODE)[0]
    initial_segment = store.managed_calibration_validity(initial)["segment_id"]
    evidence.clock[0] = 10
    revoked = stamped(row, 10, status="unavailable", valid=False, origin_continuity="unverified",
                      revocation_reason=reason)
    assert store.update_coordinate_calibration(revoked)["status"] == "unavailable"
    assert store.ground_landing_context(NODE) is None
    assert store.managed_calibration_validity(initial) is None
    with pytest.raises(ValueError, match="coordinate_calibration_revoked"):
        store.update_coordinate_calibration(row)
    with pytest.raises(ValueError, match="coordinate_calibration_revoked"):
        store.update_coordinate_calibration(stamped(row, 10, local_origin_id="unrelated-stale-origin"))
    evidence.clock[0] = 11
    with pytest.raises(ValueError, match="coordinate_calibration_revoked"):
        store.update_coordinate_calibration(stamped(row, 11))
    if change is not None:
        next_row = deepcopy(row)
        if change == "origin":
            next_row["context"]["origin"]["xy_reset_counter"] += 1
        elif change == "process_identity":
            next_row["context"]["process_identity"]["pid"] += 1
        else:
            next_row["context"]["model_id"] += 1
        store.update_coordinate_calibration(stamped(next_row, 11, local_origin_id="new-origin", calibration_version="new"))
        recovered = store.ground_landing_context(NODE)[0]
        assert store.managed_calibration_validity(recovered)["segment_id"] != initial_segment


def test_revocation_from_other_run_cannot_touch_current_calibration(evidence):
    store, row = evidence.store, evidence.cal
    store.configure_trial_calibration(evidence.scope)
    store.update_simulation_evidence(evidence.health)
    store.update_coordinate_calibration(row)
    evidence.clock[0] = 5
    revoked = stamped(row, 5, status="unavailable", valid=False, revocation_reason="calibration_model_changed",
                      context={**row["context"], "run_id": "wrong-run"})
    with pytest.raises(ValueError, match="coordinate_calibration_run_mismatch"):
        store.update_coordinate_calibration(revoked)
    assert store.ground_landing_context(NODE) is not None


def test_session_replacement_with_reused_epoch_cannot_rebind_old_evidence(evidence):
    store, row = evidence.store, evidence.cal
    store.configure_trial_calibration(evidence.scope)
    store.update_simulation_evidence(evidence.health)
    store.update_coordinate_calibration(row)
    evidence.clock[0] = 10
    evidence.handle.session = SimpleNamespace(_position_epoch=0)
    assert store.ground_landing_context(NODE) is None
    with pytest.raises(ValueError, match="coordinate_calibration_revoked"):
        store.update_coordinate_calibration(row)
    evidence.clock[0] = 11
    assert store.update_coordinate_calibration(stamped(row, 11, calibration_version="after-owner-change"))["status"] == "calibrated"
    assert store.ground_landing_context(NODE) is not None
