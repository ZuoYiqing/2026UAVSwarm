"""Synthetic channel mechanics; none of these tests configure a real link."""
from hashlib import sha256
import json
import socket

import pytest

from uav_runtime.research.lab_link import LabLink


@pytest.fixture(autouse=True)
def no_sockets(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("no network"))


def _check(link):
    s = link.stats()
    assert s["sent"] + s["duplicates"] == s["delivered"] + s["dropped"] + s["queued"]
    assert sum(len(row["seen_ms"]) for row in link.log) == s["delivered"]
    assert sum(row["drop_reason"] is not None for row in link.log) == s["dropped"]
    assert json.loads(json.dumps(link.log)) == link.log


def test_wire_byte_size_digest_and_snapshot_not_mutable_body():
    link = LabLink("clean", 0)
    msg = {"z": ["青岚", {"private_message": "not for logs"}], "a": False}
    expected = '{"a":false,"z":["青岚",{"private_message":"not for logs"}]}'.encode("utf-8")
    link.send(0, "G", "A", msg)
    msg["z"].clear()
    assert link.stats()["bytes"] == len(expected)
    assert link.log[0]["sha256"] == sha256(expected).hexdigest()
    assert "private_message" not in json.dumps(link.log)
    assert link.receive(0) == []
    assert link.receive(1) == [("G", "A", json.loads(expected))]
    assert link.receive(1) == []
    _check(link)


@pytest.mark.parametrize("profile,first", [("clean", 10), ("limited", 100)])
def test_fixed_size_shared_bandwidth_no_artificial_loss(profile, first):
    link = LabLink(profile, 7)
    packet = {"p": "x" * 6242}  # 6250 UTF-8 bytes = 50000 bits
    link.send(0, "G", "A", packet)
    link.send(0, "B", "G", packet)
    assert link.receive(first - 1) == []
    assert link.receive(first) == [("G", "A", packet)]
    assert link.receive(2 * first - 1) == []
    assert link.receive(2 * first) == [("B", "G", packet)]
    assert link.stats()["delivered_bytes"] == link.stats()["bytes"] == 12500
    _check(link)


def test_small_packets_share_a_tick_without_losing_fifo_order():
    link = LabLink("limited", 9)
    for n in range(6):
        link.send(0, "C", "G", {"n": n})
    assert [msg["n"] for _, _, msg in link.receive(1)] == list(range(6))
    _check(link)


@pytest.mark.parametrize("profile", ["partition", "blackout"])
@pytest.mark.parametrize("src,dst", [("A", "G"), ("G", "A")])
def test_outage_discards_pre_cut_backlog_and_does_not_cut_other_nodes(profile, src, dst):
    link = LabLink(profile, 9)
    link.send(100, src, dst, {"n": 0})
    assert link.receive(200) == [(src, dst, {"n": 0})]
    link.send(900, src, dst, {"n": 1})
    link.send(950, src, dst, {"p": "x" * 6242})
    link.send(1000, src, dst, {"n": 2})
    link.send(1000, "C", "G", {"n": 3})
    assert link.receive(1100) == [("C", "G", {"n": 3})]
    link.send(3999, src, dst, {"n": 4})
    link.send(4000, src, dst, {"n": 5})
    assert link.receive(12000) == ([(src, dst, {"n": 5})] * 2 if profile == "partition" else [])
    assert [row["drop_reason"] for row in link.log[1:4]] == [
        "cut_backlog", "cut_backlog", "disconnected"]
    _check(link)


def test_recovery_reorder_and_duplicate_has_no_implicit_replay():
    link = LabLink("partition", 0)
    link.send(900, "A", "G", {"stale": True})
    link.send(4000, "A", "G", {"n": [1]})
    link.send(4100, "A", "G", {"n": [2]})
    assert link.receive(4200) == [("A", "G", {"n": [2]})]
    _check(link)
    first = link.receive(4400)
    assert first == [("A", "G", {"n": [1]})]
    first[0][2]["n"].clear()
    assert link.receive(4500) == [("A", "G", {"n": [1]})]
    assert link.receive(4600) == []
    assert link.stats()["duplicates"] == link.stats()["dropped"] == 1
    _check(link)


@pytest.mark.parametrize("profile", ["partition", "blackout"])
@pytest.mark.parametrize("cut", ["A", "B", "C", "all"])
def test_selective_and_team_cut_filters_backlog_both_ways_then_recovers_per_direction(profile, cut):
    link = LabLink(profile, 7, cut=cut)
    routes = [(src, dst) for peer in "ABC" for src, dst in (("G", peer), (peer, "G"))]
    severed = [route for route in routes if cut == "all" or cut in route]
    intact = [route for route in routes if route not in severed]

    def burst(now, n):
        for src, dst in routes:
            link.send(now, src, dst, {"n": n})

    def expect(paths, n):
        return [(src, dst, {"n": n}) for src, dst in paths]

    burst(900, 0)  # still in the unread inbox when the outage starts
    burst(1000, 1)
    assert link.receive(1100) == expect(intact, 0) + expect(intact, 1)
    burst(3999, 2)
    burst(4000, 3)
    assert link.receive(4100) == expect(intact, 2) + expect(intact, 3)
    burst(4100, 4)
    if profile == "partition":
        # G→A, G→B and G→C must not share one recovery counter.
        assert link.receive(4200) == expect(routes, 4)
        assert link.receive(4400) == expect(severed, 3)
        assert link.receive(4500) == expect(severed, 3)
        assert link.stats()["duplicates"] == len(severed)
        assert link.stats()["dropped"] == 3 * len(severed)
    else:
        assert link.receive(12000) == expect(intact, 4)
        assert link.stats()["duplicates"] == 0
        assert link.stats()["dropped"] == 5 * len(severed)
    assert link.stats()["queued"] == 0
    assert link.stats()["sent"] == 30
    assert link.stats()["bytes"] == 30 * 7
    _check(link)


@pytest.mark.parametrize("profile,cut", [
    ("clean", "B"), ("limited", "C"), ("lossy", "all"), ("partition", "G"),
    ("blackout", "AB"), ("partition", None), ("blackout", ["A", "B"]),
])
def test_invalid_outage_selection_is_not_silently_ignored(profile, cut):
    with pytest.raises(ValueError, match="invalid_link_cut"):
        LabLink(profile, 0, cut=cut)


def test_stratified_loss_is_seeded_reproducible_and_costs_bandwidth():
    def replay(seed):
        link = LabLink("lossy", seed)
        for i in range(100):
            link.send(0, "B", "G", {"n": i})
        assert len(link.receive(1000)) == 80
        assert link.stats()["dropped"] == 20
        assert link.log[-1]["tx_end_ns"] == link.stats()["bytes"] * 16000
        _check(link)
        return link.log

    assert replay(1) == replay(1)
    assert replay(1) != replay(2)


@pytest.mark.parametrize("profile,seed", [("radio", 0), ("lossy", True), ("clean", -1)])
def test_invalid_profile_or_seed(profile, seed):
    with pytest.raises(ValueError):
        LabLink(profile, seed)


def test_reject_cross_node_routes_clock_rollback_and_non_research_claims():
    link = LabLink("clean", 0)
    link.receive(1000)
    for args in [(0, "G", "A", {}), (False, "G", "A", {}), (1000, "A", "B", {}),
                 (1000, "G", "G", {}), (1000, "A", "G", {"a": float("nan")}),
                 (1000, "A", "G", {"nested": [{"live": True}]}),
                 (1000, "A", "G", {"execution_authorized": True})]:
        with pytest.raises(ValueError):
            link.send(*args)
    assert not link.log
    _check(link)
