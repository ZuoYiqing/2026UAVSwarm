"""Falsification cases for the private, offline card protocol."""
from copy import deepcopy
import time

import pytest

from uav_runtime.research import peer_protocol as p
from uav_runtime.research.peer_actor import Actor
from uav_runtime.research.process_store import Journal


def sorted_events(node, count, *, inherited=0):
    unit = "blue" if inherited else p.PRIMARY[node]
    budget = 12 if inherited else 2 if node == "A" else p.LENGTH[unit]
    return [
        dict(kind="sort", boot=node, at=(2400 if inherited else 1100) + i,
             last_contact=1, value=p.value(unit, inherited + i),
             view=dict(node=node, unit_id=unit, owner_epoch=2 if inherited else 1,
                       completed=inherited+i, total=p.LENGTH[unit], local_ready=True,
                       offline_budget=budget-i, connected=False, policy="bounded_local"))
        for i in range(count)
    ]


def fixture():
    s = p.make_spec("peer-b")
    prefix = sorted_events("A", 2)
    offer = p.offer(s, "A", 1200, [r["value"] for r in prefix])
    bids = {n: p.bid(s, n, n, 1300, offer, True) for n in "BC"}
    deal = p.release(s, offer, bids, 1400)
    release = dict(kind="release", at=1400, boot="A", deal=deal)
    accept = dict(kind="accept", at=2200, boot="B", deal=deal)
    return s, dict(A=prefix + [release],
                   B=sorted_events("B", 6) + [accept] + sorted_events("B", 10, inherited=2),
                   C=sorted_events("C", 8))


def test_offer_does_not_assign_or_use_silence_as_consent():
    spec, logs = fixture()
    deal = logs["A"][-1]["deal"]
    q, bids = deal["offer"], deal["bids"]
    with pytest.raises(ValueError, match="incomplete"):
        p.choose(spec, q, {"B": bids["B"]}, 1400)
    assert p.choose(spec, q, bids, 1700) == "B"
    with pytest.raises(ValueError, match="stale"):
        p.choose(spec, q, bids, 1701)
    with pytest.raises(ValueError, match="expired"):
        p.choose(spec, q, bids, 2801)
    with pytest.raises(ValueError):
        p.choose(spec, q, {**bids, "C": dict(bids["C"], finished=False)}, 1400)
    assert p.local_spec(spec, "A")["capacities"] == {"A": 0}


def test_sealed_transfer_survives_restart_but_not_retargeting():
    spec, logs = fixture()
    deal = logs["A"][-1]["deal"]
    promise = deal["bids"]["B"]
    assert p.accept(spec, "B", deal, promise, None, 10000)
    assert not p.accept(spec, "B", deal, promise, deal, 12000)
    for n, bid in [("C", promise), ("B", None), ("B", dict(promise, boot="new"))]:
        with pytest.raises(ValueError):
            p.accept(spec, n, deal, bid, None, 1600)
    with pytest.raises(ValueError, match="conflicting"):
        p.accept(spec, "B", deal, promise, dict(deal, released_ms=1500), 1500)
    with pytest.raises(ValueError):
        p.accept(spec, "B", dict(deal, successor="C"), promise, None, 1600)


def test_unordered_reconciliation_requires_both_histories_and_fresh_heads():
    spec, logs = fixture()
    g = p.ground()
    packet = {n: p.report(spec, n, e) for n, e in logs.items()}
    assert p.ingest(spec, g, packet["B"]) == "updated"
    assert g["verified"] == ["green"]
    assert p.ingest(spec, g, p.report(spec, "A", logs["A"][:-1])) == "updated"
    assert "blue" not in g["verified"]  # no seq hole, but release still missing
    assert p.ingest(spec, g, packet["A"]) == "updated"
    assert p.ingest(spec, g, packet["A"]) == "duplicate"
    assert g["verified"] == ["blue", "green"] and not g["aligned"]
    assert p.ingest(spec, g, packet["C"]) == "updated"
    assert g["aligned"] and len(g["verified"]) == 3
    g = p.ground(g)
    assert p.ingest(spec, g, p.report(spec, "B", logs["B"][:-1])) == "stale"
    for n in "CA":
        p.ingest(spec, g, packet[n])
    assert not g["aligned"]
    p.ingest(spec, g, packet["B"])
    assert g["aligned"]


@pytest.mark.parametrize("fault", ["run", "store", "seal", "post_release", "double_sort",
                                   "refill", "false_value", "fork", "same_seq", "wrong_epoch"])
def test_bad_evidence_cannot_be_washed_out_by_retries(fault):
    spec, logs = fixture()
    g = p.ground()
    original = {n: p.report(spec, n, deepcopy(e)) for n, e in logs.items()}
    p.ingest(spec, g, original["A"])
    if fault == "post_release":
        p.ingest(spec, g, p.report(spec, "A", logs["A"] + [logs["B"][-1]]))
    else:
        bad = deepcopy(original["B"])
        if fault == "run":
            bad["run_id"] = "another"
        elif fault == "store":
            bad["store"] = spec["stores"]["C"]
        elif fault == "seal":
            bad["events"].pop()
        else:
            events = bad["events"]
            if fault == "refill":
                events[-1]["view"]["offline_budget"] = 12
            if fault == "false_value":
                events[-1]["value"] = True
            if fault == "double_sort":
                events.append(events[-1])
            if fault == "wrong_epoch":
                events[-1]["view"]["owner_epoch"] = 1
            if fault == "fork":
                events[6]["deal"]["released_ms"] += 1
            if fault == "same_seq":
                p.ingest(spec, g, original["B"])
                events[-1]["at"] += 1
            bad = p.report(spec, "B", events)
        p.ingest(spec, g, bad)
    assert g["conflicts"]
    g = p.ground(g)
    for packet in original.values():
        p.ingest(spec, g, packet)
    assert not g["verified"] and not g["aligned"]


def test_offline_peer_refuses_stale_session_and_unpromised_transfer(tmp_path):
    spec, logs = fixture()
    local = p.local_spec(spec, "B")
    config = dict(spec=local, node="B", boot_id="new", crash_at="", token="", create=True,
                  root=str(tmp_path), origin_ns=time.monotonic_ns() - 3_000_000_000)
    msg = dict(run_id=spec["run_id"], src="A", dst="B", target_boot="new",
               boot="A", body=dict(kind="deliver", deal=logs["A"][-1]["deal"]))
    with Journal(tmp_path / "b.db", p.binding(local, "B"), create=True) as journal:
        actor = Actor(config, journal)
        for bad in (dict(msg, target_boot="old"), dict(msg, run_id="wrong"), msg):
            assert actor.receive(bad)["body"]["refused"] is True
            assert actor.state["accepted"] is None and not actor.state["work"]
        question = p.offer(spec, "A", actor.now(), [p.value("blue", 0)])
        reply = actor.receive(dict(msg, body=dict(kind="ask", offer=question)))
        assert reply["body"]["finished"] is False and reply["body"]["available"] == 0


def test_new_owner_may_be_missing_forever_without_ground_fabricating_success():
    spec, logs = fixture()
    state = p.ground()
    for n in ("A", "C", "B"):
        events = logs[n][:6] if n == "B" else logs[n]
        p.ingest(spec, state, p.report(spec, n, events))
    assert state["verified"] == ["green", "red"]
    assert set(state["fresh"]) == set("ABC") and not state["aligned"]
    p.ingest(spec, state, p.report(spec, "B", logs["B"][:-1]))
    assert "blue" not in state["verified"] and not state["aligned"]
