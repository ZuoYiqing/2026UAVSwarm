"""Counterexamples at the owner/reconciliation boundary; no vehicle or network."""
from copy import deepcopy
from hashlib import sha256
import json
from pathlib import Path

import pytest

from uav_runtime.research import _vendor_card_decision_v1 as algorithm
from uav_runtime.research.lab import POLICY_SHA, _observe, run_lab
from uav_runtime.research.lab_protocol import Ground, Worker, _seal, take_over
from uav_runtime.research.review import review_bytes


def test_reviewed_algorithm_source():
    # Algorithm owns algorithm_lab/color_card_lab/decision.py @ 3a4ea67.
    # This is an unmodified distribution copy, not a dependency on a sibling checkout.
    def digest(path):
        return sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()

    assert digest(Path(algorithm.__file__)) == POLICY_SHA
    upstream = Path(__file__).resolve().parents[2] / "algorithm_lab/color_card_lab/decision.py"
    if upstream.is_file():
        assert digest(upstream) == POLICY_SHA


def _ledger():
    ground = Ground("blue", "K", [10, 20])
    worker = Worker("A", "blue", "K", [10, 20], "bounded_local", 2)
    worker.record(0, "accepted")
    return ground, worker


def _message(sent, **payload):
    return dict(unit_id="blue", key="K", store_id="A-0", stream="A-1",
                sent_ms=sent, kind="seal" if "seal" in payload else "event", **payload)


def _install(ground, worker, t):
    def put(**payload):
        msg = dict(_message(t, **payload), key=worker.key, unit_id=worker.unit_id,
                   stream=worker.node + "-1", store_id=worker.node + "-0")
        ground.ingest(t, worker.node, msg)

    for event in worker.events:
        put(event=event)
    put(seal=_seal(worker.events))


def test_stale_seal_does_not_come_alive_with_resends():
    g, w = _ledger()
    _install(g, w, 0)
    assert g.view(0)["status"] == "known"
    w.step(500, ready=True)
    assert g.view(1000)["status"] == "unknown"
    g.ingest(1010, "A", _message(1000, event=w.events[0]))
    assert g.view(1010)["status"] == "reconciling"
    g.ingest(1020, "A", _message(1000, seal=_seal(w.events)))
    assert g.view(1020)["status"] == "reconciling"
    g.ingest(1030, "A", _message(1000, event=w.events[1]))
    assert g.view(1030)["status"] == "known"


def test_conflicts_revoke_but_do_not_backdate():
    g, w = _ledger()
    w.step(400, ready=True)
    w.step(800, ready=True)
    _install(g, w, 900)
    report = {"frames": [], "units": {}}

    def frame(t):
        report["frames"].append({"at_ms": t, "units": [{"ground": g.view(t)}]})

    frame(900)
    for t, bad in [(1000, dict(seal={"head": len(w.events), "digest": "different"})),
                   (1100, dict(event=dict(w.events[-1], values=[0, 0])))]:
        g.ingest(t, "A", _message(t, **bad))
        frame(t)
        _observe(report, "blue", {"A": {"blue": w}}, g)
        assert not report["units"]["blue"]["score"]["verified"]
        assert report["frames"][0]["units"][0]["verified"]
        assert not report["frames"][-1]["units"][0]["verified"]


def test_ack_never_skips_a_future_event_or_crosses_identity():
    g, w = _ledger()
    w.step(400, ready=True)
    ack = dict(kind="ack", unit_id="blue", key="K", store_id="G-0",
               stream="A-1", sent_ms=100, watermark=2)
    for bad in [{}, {"sent_ms": 500}, {"key": "retired"}, {"store_id": "G-1"},
                {"stream": "B-1"}, {"watermark": True}, {"unit_id": "green"}]:
        with pytest.raises(ValueError):
            w.acknowledge(450, dict(ack, **bad))
    assert w.ack == w.last_contact == 0
    with pytest.raises(ValueError):
        g.ingest(500, "A", dict(_message(400, event=w.events[1]), key="old-revision"))
    assert g.received == []


def _green():
    peer = Ground("green", "other", [22])
    worker = Worker("B", "green", "other", [22], "bounded_local", 1)
    worker.record(0, "accepted")
    worker.step(100, ready=True)
    _install(peer, worker, 100)
    return peer, worker


def test_grant_only_after_contiguous_release_and_seal_and_a_free_peer():
    g, w = _ledger()
    peer, _ = _green()
    w.step(200, ready=True)
    w.step(300, ready=False)
    for event in (w.events[0], w.events[2]):
        g.ingest(310, "A", _message(300, event=event))
    g.consider(310, peer)
    assert not g.grants
    g.ingest(320, "A", _message(300, event=w.events[1]))
    g.consider(320, peer)
    assert not g.grants
    g.ingest(330, "A", _message(300, seal=_seal(w.events)))
    g.consider(330, Ground("green", "other", [22]))
    assert not g.grants
    g.consider(340, peer)
    g.consider(350, peer)
    assert len(g.grants) == 1
    assert g.current.node == "B" and g.current.checkpoint == [1]
    # Identical old reports cannot regain ownership; an extension is isolated.
    g.ingest(355, "A", _message(350, event=w.events[-1]))
    assert not g.conflicts
    g.ingest(360, "A", _message(350, event=dict(w.events[-1], seq=4, kind="progress")))
    assert g.view(360)["status"] == "conflict" and g.current.node == "B"


def test_lost_grant_can_be_retried_but_not_reapplied():
    slots = {"green": _green()[1]}
    grant = dict(from_node="A", to_node="B", owner_epoch=2, completed=1,
                 release_seq=3, at_ms=100, values=[1])
    envelope = dict(key="K", unit_id="blue", store_id="G-0", kind="grant", sent_ms=100, grant=grant)

    def deliver(t, **overrides):
        take_over(t, dict(envelope, **overrides), slots, "K", [10, 20], "bounded_local")

    deliver(5000)
    assert "blue" not in slots
    deliver(5100, sent_ms=5000)
    slots["blue"].step(5200, ready=True)
    deliver(5300, sent_ms=5200)
    assert [e["kind"] for e in slots["blue"].events] == ["accepted", "progress", "result"]
    with pytest.raises(ValueError, match="grant_conflict"):
        deliver(5400, sent_ms=5300, grant=dict(grant, at_ms=200))


def test_whole_team_cut_each_node_locally_completes_without_ground_credit():
    report = run_lab("blackout", cut="all")
    assert report["summary"]["local_finished"] == 3
    assert report["summary"]["verified"] == report["summary"]["owner_changes"] == 0
    for unit in report["units"].values():
        assert unit["score"]["offline_work"] > 0
        assert all(r["seen_ms"] < 1000 for r in unit["received"])


def test_independent_reviewer_rejects_edited_or_cross_run_evidence():
    raw = run_lab(cut="all", case_id="handoff")
    def review(row):
        return review_bytes(json.dumps(row).encode())

    checked = review(raw)
    assert checked["identity"]["cut"] == "all" and checked["identity"]["scene_id"] is None
    assert checked["summary"]["owner_changes"] == 1
    assert not checked["execution_authorized"] and not checked["producer_authenticated"]
    for bad in [
        lambda r: r["summary"].update(verified=True),
        lambda r: r["manifest"].update(run_id="old"),
        lambda r: r["frames"][17]["units"][0].update(verified=True),
        lambda r: r["units"]["blue"]["grants"].clear(),
        lambda r: r["units"]["red"]["events"].pop(),
        lambda r: r["transport"]["log"].pop(),
        lambda r: r.update(execution_authorized=True),
    ]:
        edited = deepcopy(raw)
        bad(edited)
        with pytest.raises(ValueError):
            review(edited)
