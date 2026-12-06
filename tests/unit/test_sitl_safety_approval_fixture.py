from copy import deepcopy
import hashlib
import json

import pytest

from simulation.px4_gazebo.scripts import verify_sitl_safety_approval as approval


def test_fixture_export_is_exact_and_byte_changes_are_rejected(tmp_path):
    output = tmp_path / approval.APPROVAL_NAME
    assert approval.main(["--output", str(output)]) == 0
    exact = output.read_bytes()
    assert hashlib.sha256(exact).hexdigest() == approval.APPROVAL_SHA256
    assert approval.main(["--verify-file", str(output)]) == 0
    assert approval.main(["--output", str(output)]) == 1
    assert output.read_bytes() == exact

    edited = tmp_path / "edited.json"
    edited.write_bytes(exact.replace(b'"down_m": -10', b'"down_m": -11', 1))
    assert approval.main(["--verify-file", str(edited)]) == 1


def test_revision_two_keeps_geometry_and_changes_only_the_return_entry_policy(tmp_path):
    base = json.loads(approval.verify(revision=1))
    name, digest = approval.APPROVALS[2]
    output = tmp_path / name
    assert approval.main(["--revision", "2", "--output", str(output)]) == 0
    raw = approval.verify(revision=2, exported_file=output)
    assert hashlib.sha256(raw).hexdigest() == digest
    with pytest.raises(ValueError, match="pinned_sha256_mismatch"):
        approval.verify(revision=1, exported_file=output)
    revision = json.loads(raw)
    assert revision["candidate_id"] == base["candidate_id"]
    assert revision["world_sha256"] == base["world_sha256"]
    assert revision["live_conditions"]["single_vehicle_trial_node_id"] == "UAV-01"
    for previous, current in zip(base["routes"], revision["routes"], strict=True):
        assert current["steps"][:-2] == previous["steps"][:-2]
        assert current["steps"][-1] == previous["steps"][-1]
        params = current["steps"][-2]["params"]
        assert {k: params[k] for k in approval.AXES} == previous["steps"][-2]["params"]
        assert {k: params[k] for k in approval.RETURN_STABILITY_V2} == {
            "arrival_tolerance_m": 0.30, "hold_s": 2.0, "max_horizontal_mps": 0.15, "max_vertical_mps": 0.10,
        }
        assert current["landing_tolerance_m"] == 0.30
    assert revision["live_conditions"]["landing_completion_max_3d_error_m"] == 0.40


def test_checkout_line_endings_are_canonicalized_but_export_bytes_are_pinned(tmp_path):
    raw = approval.verify()
    file = tmp_path / approval.APPROVAL_NAME
    file.write_bytes(raw.replace(b"\n", b"\r\n"))
    assert approval._pinned_bytes(file, approval.APPROVAL_SHA256) == raw
    with pytest.raises(ValueError, match="pinned_sha256_mismatch"):
        approval.verify(exported_file=file)


def test_uav01_round2_preserves_v2_geometry_and_landing_envelope(tmp_path):
    name, digest = approval.UAV01_ROUND2_APPROVAL
    export = tmp_path / name
    assert approval.main(["--uav01-round2", "--output", str(export)]) == 0
    content = approval.verify(revision=2, exported_file=export, uav01_round2=True)
    assert hashlib.sha256(content).hexdigest() == digest
    assert approval.main(["--revision", "2", "--verify-file", str(export)]) == 1
    base, trial = json.loads(approval.verify(revision=2)), json.loads(content)
    assert trial["evidence_id"] != base["evidence_id"]
    assert trial["execution_authorized"] is False
    assert trial["live_conditions"].pop("landing_entry_max_return_3d_error_m") == 0.30
    trial["live_conditions"]["execution_policy"] = base["live_conditions"]["execution_policy"]
    assert trial["live_conditions"] == base["live_conditions"]
    assert trial["routes"][0]["steps"][-2]["params"]["arrival_tolerance_m"] == 0.15
    trial["routes"][0]["steps"][-2]["params"]["arrival_tolerance_m"] = 0.30
    assert trial["routes"] == base["routes"]
    for key in ("scene_id", "map_version", "world_sha256", "candidate_id", "validation"):
        assert trial[key] == base[key]


def test_three_serial_policy_deterministically_derives_only_its_trial_envelope(tmp_path):
    output = tmp_path / "three-serial.json"
    assert approval.main(["--three-serial-policy", "--output", str(output)]) == 0
    raw = approval.verify(revision=2, three_serial_policy=True, exported_file=output)
    assert hashlib.sha256(raw).hexdigest() == "ecd10d93b9ab9eed56a0659305b663db985291f288c352991c1014c523935e36"
    base, derived = json.loads(approval.verify(revision=2)), json.loads(raw)
    assert derived["scope"] == approval.THREE_SERIAL_POLICY_SCOPE
    assert derived["execution_authorized"] is False
    assert derived["policy_provenance"] == {
        "policy_id": "simple_recon_three_serial_v1", "version": "1.0", "basis_sha256": approval.APPROVALS[2][1],
    }
    limits = derived["live_conditions"]
    assert "single_vehicle_trial_node_id" not in limits
    # The three-vehicle envelope must not carry the UAV-01 trial's return-entry
    # bound: Runtime rejects any approval that has it while not running the
    # UAV-01 trial (sitl_single_vehicle_trial_required). The descent entry falls
    # back to arrival_tolerance_m (0.15), which is stricter than 0.30.
    assert "landing_entry_max_return_3d_error_m" not in limits
    for key in ("launch_position_m", "node_id", "task_id"):
        assert [r[key] for r in derived["routes"]] == [r[key] for r in base["routes"]]
    for route in derived["routes"]:
        assert route["steps"][-2]["params"]["arrival_tolerance_m"] == 0.15
        route["steps"][-2]["params"]["arrival_tolerance_m"] = 0.30
    assert derived["routes"] == base["routes"]
    assert {k: v for k, v in limits.items() if k not in {"execution_policy"}} == {
        k: v for k, v in base["live_conditions"].items() if k not in {"single_vehicle_trial_node_id", "execution_policy"}
    }
    with pytest.raises(ValueError, match="pinned_sha256_mismatch"):
        approval.verify(revision=2, exported_file=output, uav01_round2=True)
    edited = tmp_path / "edited-three-serial.json"
    edited.write_bytes(raw.replace(b'"down_m": -10', b'"down_m": -11', 1))
    with pytest.raises(ValueError, match="pinned_sha256_mismatch"):
        approval.verify(revision=2, three_serial_policy=True, exported_file=edited)


def test_route_not_in_the_algorithm_candidate_and_geometry_review_is_rejected():
    signed = json.loads(approval.verify())
    fixtures = approval.REPO_ROOT / approval.FIXTURES
    review = json.loads((fixtures / signed["validation"]["geometry_review_path"]).read_bytes())
    candidate = json.loads((approval.REPO_ROOT / approval.CANDIDATE_PATH).read_bytes())
    signed["routes"][0]["steps"][1]["params"]["north_m"] = -12
    with pytest.raises(ValueError, match="approved_routes_differ_from_simulation_review"):
        approval._check_routes(signed, review, candidate)

    review["routes"][0]["steps"] = deepcopy(signed["routes"][0]["steps"])
    with pytest.raises(ValueError, match="approved_route_outside_review:UAV-01"):
        approval._check_routes(signed, review, candidate)


def test_segment_distance_considers_the_interior_and_degenerate_bounds():
    bounds = ((-1.0, 1.0), (-1.0, 1.0))
    assert approval._footprint_distance((-4.0, 0.0), (4.0, 0.0), bounds) == 0
    assert approval._footprint_distance((-4.0, 3.0), (4.0, 3.0), bounds) == 2
    center = ((0.0, 0.0), (0.0, 0.0))
    assert approval._footprint_distance((0.0, 2.0), (2.0, 0.0), center) == pytest.approx(2**0.5)
