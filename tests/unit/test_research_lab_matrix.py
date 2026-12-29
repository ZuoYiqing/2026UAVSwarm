"""Paired experiments, synthetic traffic only."""
from collections import Counter
import socket

import pytest

from uav_runtime.research.lab import run_lab
from uav_runtime.research.lab_matrix import scenarios, summarize


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("network access"))


def test_trial_design_is_paired():
    cases = list(scenarios())
    pairs = Counter(tuple(sorted((k, v) for k, v in c.items() if k != "policy")) for c in cases)
    assert len(cases) == 144 and len(pairs) == 72 and set(pairs.values()) == {2}
    assert len({tuple(sorted(c.items())) for c in cases}) == 144


def test_limiting_bandwidth_is_not_losing_packets():
    clean = summarize(run_lab("clean", load="full"))
    limited = summarize(run_lab("limited", load="full"))
    sampled = summarize(run_lab("limited", load="sampled"))
    assert clean["dropped"] == limited["dropped"] == sampled["dropped"] == 0
    assert clean["max_queue_ms"] < sampled["max_queue_ms"] < limited["max_queue_ms"]
    assert limited["queued_at_end"] > sampled["queued_at_end"] == 0
    assert sampled["offered_bytes"] < limited["offered_bytes"]
    assert limited["verified_ms"]["blue"] > clean["verified_ms"]["blue"]
    assert clean["local_ms"] == limited["local_ms"] == sampled["local_ms"]


def test_historical_success_and_current_visibility_are_distinct():
    r = run_lab("limited", load="full")
    assert r["summary"]["verified"] == 3
    assert all(u["ground"]["status"] == "unknown" and u["verified"] for u in r["frames"][-1]["units"])
    for unit in r["units"].values():
        score = unit["score"]
        assert score["verified_ms"] >= score["receipts_complete_ms"] >= score["local_completed_ms"]


def test_cannot_grant_on_a_historical_release_with_no_fresh_confirmation():
    r = run_lab("blackout", cut="all", case_id="handoff")
    assert r["units"]["blue"]["events"][-1]["kind"] == "released"
    assert not r["units"]["blue"]["grants"]
    assert r["summary"]["verified"] == 0
    assert summarize(r)["recovery_ms"] is None


def test_all_peers_recover_from_partition_and_complete_after_handoff():
    report = run_lab(cut="all", case_id="handoff")
    row = summarize(report)
    assert row["verified"] == 3 and row["by_deadline"] == 2
    assert row["owner_changes"] == 1
    assert 4000 < row["grant_ms"][0] < row["local_ms"]["blue"]
    assert 4000 + row["recovery_ms"] > row["grant_ms"][0]
    assert not row["conflicts"] and not row["score_faults"]


@pytest.mark.parametrize("options", [
    dict(profile="live"), dict(policy="force"), dict(load="invalid"), dict(seed=True),
    dict(cut="unknown"), dict(profile="limited", cut="all"), dict(case_id="execute"),
])
def test_unknown_profiles_are_not_coerced(options):
    with pytest.raises(ValueError):
        run_lab(**options)
