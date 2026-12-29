"""Black-box acceptance of the offline lab; no platform, model, or network."""
import json
import socket

import pytest

from uav_runtime.research.lab import run_lab


@pytest.fixture(autouse=True)
def no_network(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("offline lab opened a socket"))


def _run(profile="partition", case="continue", policy="bounded_local"):
    return run_lab(profile=profile, policy=policy, case_id=case, seed=17)


def _timeline(report, unit="blue"):
    return {frame["at_ms"]: next(u for u in frame["units"] if u["unit_id"] == unit)
            for frame in report["frames"]}


def test_same_ground_prefix_hides_continuation_pause_and_release():
    continued, paused, released = map(_timeline, [
        _run(), _run(policy="pause_on_loss"), _run(case="handoff"),
    ])
    # A different local decision must not leak through a global phase, even
    # after a node has sealed its journal and can no longer perform work.
    for at in range(1600, 4000, 100):
        seen = continued[at]["ground"]
        assert seen == paused[at]["ground"] == released[at]["ground"]
        assert seen["status"] == "unknown"
        assert (seen["node"], seen["owner_epoch"]) == ("A", 1)
        assert not any(view[at]["verified"] for view in (continued, paused, released))
    assert continued[3900]["local"]["completed"] > continued[1600]["local"]["completed"]
    assert paused[3900]["local"]["completed"] == paused[1600]["local"]["completed"]
    assert released[3900]["local"]["decision"] == "released"


def test_budget_is_spent_on_local_progress_and_cannot_replenish_itself():
    report = _run("blackout", "budget")
    frames = _timeline(report)
    progress = [e for e in report["units"]["blue"]["events"]
                if e["kind"] == "progress" and not frames[e["at_ms"]]["local"]["connected"]]
    assert len(progress) == 2
    assert frames[12000]["local"]["completed"] == progress[-1]["completed"] < frames[12000]["total"]
    assert frames[12000]["local"]["decision"] == "wait"


@pytest.mark.parametrize("case", ["continue", "handoff"])
def test_blackout_neither_reassigns_nor_counts_an_unseen_result(case):
    report = _run("blackout", case)
    blue = report["units"]["blue"]
    assert blue["grants"] == []
    assert not blue["score"]["verified"] and blue["score"]["verified_ms"] is None
    assert report["summary"]["verified"] == 2
    assert report["summary"]["owner_changes"] == 0
    assert blue["events"][-1]["kind"] == ("result" if case == "continue" else "released")
    assert not any(row["seen_ms"] >= 1000 for row in blue["received"])
    assert _timeline(report)[12000]["ground"]["status"] == "unknown"


def test_handoff_needs_all_prior_receipts_and_preserves_the_released_checkpoint():
    report = _run(case="handoff")
    blue = report["units"]["blue"]
    grant, = blue["grants"]
    old = [e for e in blue["events"] if e["node"] == "A"]
    new = [e for e in blue["events"] if e["node"] == "B"]
    release = old[-1]
    assert release["kind"] == "released" and 1000 <= release["at_ms"] < 4000
    assert grant["at_ms"] >= 4000 and grant["release_seq"] == release["seq"]
    received = {r["seq"] for r in blue["received"] if r["node"] == "A" and r["seen_ms"] <= grant["at_ms"]}
    assert received == set(range(1, release["seq"] + 1))
    assert (grant["from_node"], grant["to_node"], grant["owner_epoch"]) == ("A", "B", 2)
    assert new[0]["kind"] == "accepted" and new[0]["at_ms"] > grant["at_ms"]
    assert new[0]["completed"] == grant["completed"] == release["completed"] > 0
    assert new[0]["values"] == grant["values"] == release["values"]
    assert all(e["owner_epoch"] == 2 for e in new)
    assert [e["completed"] for e in blue["events"] if e["kind"] == "progress"] == list(
        range(1, _timeline(report)[0]["total"] + 1))
    assert report["summary"]["owner_changes"] == 1
    assert report["summary"]["verified"] == 3


def test_late_work_can_be_verified_but_not_counted_as_on_time():
    report = _run(policy="pause_on_loss")
    score = report["units"]["blue"]["score"]
    assert 6000 < score["local_completed_ms"] <= score["verified_ms"] <= 12000
    assert score["verified"] and not score["by_deadline"]
    assert report["summary"]["by_deadline"] < report["summary"]["verified"] == 3


@pytest.mark.parametrize("profile", ["clean", "limited", "partition", "blackout", "lossy"])
def test_wire_replay_is_deterministic_and_visible_scores_do_not_backfill(profile):
    report = _run(profile)
    assert json.dumps(report, sort_keys=True, allow_nan=False) == json.dumps(_run(profile), sort_keys=True)
    assert report["execution_authorized"] is report["live"] is False
    assert report["schema"] == "distributed-lab-v1" and report["mode"] == "isolated_fake"
    frames = report["frames"]
    assert [frame["at_ms"] for frame in frames] == list(range(0, 12001, 100))
    assert all([u["unit_id"] for u in frame["units"]] == ["blue", "green", "red"] for frame in frames)
    assert set(report["units"]) == {"blue", "green", "red"}
    for name, unit in report["units"].items():
        assert not unit["score"]["faults"]
        verified_at = unit["score"]["verified_ms"]
        for at, view in _timeline(report, name).items():
            assert view["verified"] is (verified_at is not None and verified_at <= at)
    assert report["summary"]["verified"] == sum(u["verified"] for u in frames[-1]["units"])
    assert report["summary"]["conflicts"] == 0
