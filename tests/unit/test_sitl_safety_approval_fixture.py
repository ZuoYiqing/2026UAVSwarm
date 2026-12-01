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


def test_checkout_line_endings_are_canonicalized_but_export_bytes_are_pinned(tmp_path):
    raw = approval.verify()
    file = tmp_path / approval.APPROVAL_NAME
    file.write_bytes(raw.replace(b"\n", b"\r\n"))
    assert approval._pinned_bytes(file, approval.APPROVAL_SHA256) == raw
    with pytest.raises(ValueError, match="pinned_sha256_mismatch"):
        approval.verify(exported_file=file)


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
