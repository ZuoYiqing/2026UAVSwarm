import json

import pytest

from simulation.px4_gazebo import harness
from simulation.px4_gazebo.scripts import observe_sitl_gazebo_poses as observer


def test_observer_selects_harness_root_and_pins_the_run(monkeypatch, tmp_path):
    monkeypatch.delenv("UAV_SIM_RUNTIME_ROOT", raising=False)
    root = harness.resolve_runtime_root(tmp_path)
    assert root == tmp_path / ".runtime" / "px4_gazebo"
    path = root / harness.STATE_FILENAME
    root.mkdir(parents=True)
    path.write_text(json.dumps({"run_id": "current-run"}), encoding="utf-8")
    assert observer.read_bound_state(path, harness.read_state)["run_id"] == "current-run"
    with pytest.raises(ValueError, match="managed_run_id_mismatch:expected=old-run,observed=current-run"):
        observer.read_bound_state(path, harness.read_state, "old-run")

    with pytest.raises(ValueError, match="harness_state_not_found"):
        observer.read_bound_state(root.parent / harness.STATE_FILENAME, harness.read_state)

    monkeypatch.setenv("UAV_SIM_RUNTIME_ROOT", "custom/root")
    assert harness.resolve_runtime_root(tmp_path) == tmp_path / "custom" / "root"


def test_transport_settings_come_only_from_the_managed_gazebo_processes(tmp_path):
    rows = [{"pid": 123}, {"pid": 124}]
    for row in rows:
        proc = tmp_path / str(row["pid"])
        proc.mkdir()
        (proc / "environ").write_bytes(b"GZ_PARTITION=isolated\0GZ_IP=127.0.0.1\0OTHER=ignored\0")
    assert observer.transport_environment(rows, proc_root=tmp_path) == {
        "GZ_PARTITION": "isolated", "GZ_IP": "127.0.0.1",
    }
    (tmp_path / "124" / "environ").write_bytes(b"GZ_PARTITION=other\0")
    with pytest.raises(ValueError, match="managed_gazebo_transport_environment_ambiguous"):
        observer.transport_environment(rows, proc_root=tmp_path)
