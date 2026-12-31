"""Exercise real local card processes, then challenge the supervisor's evidence."""
from copy import deepcopy
import json
import os
from pathlib import Path
import subprocess
import sys

from uav_runtime.research import peer_audit


def test_peer_restart_during_ground_outage_and_offline_replay(tmp_path):
    root = tmp_path / "trial"
    source = Path(__file__).resolve().parents[2] / "src"
    result = subprocess.run(
        [sys.executable, "-B", "-m", "uav_runtime.research.peer_trial",
         "--case", "restart", "--out", str(root)],
        cwd=tmp_path, env=dict(os.environ, PYTHONPATH=str(source)),
        timeout=85, capture_output=True, text=True, encoding="utf-8", errors="replace",
    )
    if result.returncode:
        errors = {p.name: p.read_text(encoding="utf-8", errors="replace")
                  for p in root.glob("*/*.stderr") if p.stat().st_size}
        raise AssertionError((result.returncode, result.stdout, result.stderr, errors))
    summary = json.loads((root / "summary.json").read_text(encoding="utf-8"))
    assert summary["passed"] is True and summary["execution_authorized"] is False
    assert summary["successor"] == "B"
    assert summary["offline_completed"] == summary["verified"] == 3
    assert peer_audit.review(root) == summary

    path = root / "trial.json"
    raw = path.read_bytes()
    trial = json.loads(raw)
    lives = trial["processes"]
    assert len(lives) == len({p["boot_id"] for p in lives}) == 7
    assert all(p["pid"] > 0 and p["started_ms"] < p["exited_ms"] for p in lives)
    g, g2 = [p for p in lives if p["node"] == "G"]
    start, end = trial["dark_ms"]
    assert start == g["exited_ms"] < g2["started_ms"] == end
    assert end - start >= summary["window_ms"] == 8000
    assert all(count > 0 for count in summary["disconnected_sorts"].values())
    assert g["exit_code"] != 0 and g2["exit_code"] == 0
    for node, code in (("A", 74), ("B", 75)):
        old, new = [p for p in lives if p["node"] == node]
        assert start <= old["exited_ms"] <= new["started_ms"] < end
        assert old["exit_code"] == code and new["exit_code"] == 0

    # Change only the observer account; the independent SQLite records stay intact.
    early = deepcopy(trial)
    next(p for p in early["processes"] if p["boot_id"] == g2["boot_id"])["started_ms"] = start + 1
    early["dark_ms"][1] = start + 1
    no_crash = deepcopy(trial)
    next(p for p in no_crash["processes"] if p["node"] == "A")["exit_code"] = 0
    try:
        for changed in (early, dict(trial, frozen_head="0" * 64), no_crash):
            path.write_text(json.dumps(changed), encoding="utf-8")
            try:
                review = peer_audit.review(root)
            except ValueError:
                continue
            assert review["passed"] is False, review
    finally:
        path.write_bytes(raw)
