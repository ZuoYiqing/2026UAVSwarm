"""Isolation, readmission and recovery checks without opening live platform paths."""
from copy import deepcopy
from types import SimpleNamespace

import pytest

from uav_runtime.research import process_actor as pa
from uav_runtime.research.lab_protocol import Worker
from uav_runtime.research.process_memory import dump_workers


@pytest.fixture
def deployment():
    return pa.provision("one", "restart", 1000)


def test_slots_are_private_and_provisioning_is_scoped(deployment):
    assert len({b["store_id"] for b in deployment.values()}) == 4
    assert set(deployment["A"]["tasks"]) == {"blue"}
    assert set(deployment["B"]["tasks"]) == {"green", "blue"}
    assert set(deployment["C"]["tasks"]) == {"red"}
    for b in deployment.values():
        assert b["live"] is b["execution_authorized"] is False
        assert "token" not in b
    other = pa.provision("two", "restart", 1000)
    assert deployment["A"]["tasks"]["blue"]["key"] != other["A"]["tasks"]["blue"]["key"]
    assert deployment["A"]["store_id"] != other["A"]["store_id"]
    with pytest.raises(ValueError):
        pa.provision("x", "live", 1)


@pytest.mark.parametrize("bad", [
    {"node": "C"}, {"store_id": "replaced"}, {"run_id": "expired"},
    {"messages": []}, {"messages": [{}] * 41}, {"boot_id": ""}, {"extra": True},
])
def test_reject_wrong_participant_or_session(deployment, bad):
    a = pa.Actor(deployment["A"], None, "a" * 32, None)
    g = pa.Actor(deployment["G"], None, "b" * 32, None)
    packet = a.packet([{"kind": "event"}])
    g.validate(packet, "A", a.binding["store_id"])
    with pytest.raises(ValueError):
        g.validate(dict(packet, **bad), "A", a.binding["store_id"])


def test_reboot_cannot_refill_allowance(deployment):
    b = deployment["A"]
    w = Worker("A", "blue", **b["tasks"]["blue"], policy=b["policy"], budget=b["budget"])
    w.record(0, "accepted")
    w.step(800, ready=True)
    state = dict(memory=dump_workers({"blue": w}), active=True, next_step=1200)
    changed = deepcopy(b)
    changed["budget"] = 3
    actor = pa.Actor(changed, SimpleNamespace(last={"state": state}), "x" * 32, None)
    with pytest.raises(ValueError, match="budget_changed"):
        actor.work("")


def test_ground_reply_follows_durable_commit(deployment, tmp_path, monkeypatch):
    calls = []
    class StubHub:
        port = 0

        def __enter__(self):
            return self

        def __exit__(self, *args):
            pass

        def poll(self, handler, timeout):
            a = pa.Actor(deployment["A"], None, "a" * 32, None)
            w = Worker("A", "blue", **a.binding["tasks"]["blue"], policy=a.binding["policy"], budget=2)
            w.record(1, "accepted")
            batch = pa.Packets("G")
            w.upload(10, batch)
            handler(a.packet(batch.items))
            pytest.fail("reply without durable commit")

    class FailOnReceive:
        last = None

        def append(self, now, boot, kind, state):
            calls.append(kind)
            if kind == "receive":
                raise OSError("cannot persist")

    monkeypatch.setattr(pa, "LocalHub", lambda token: StubHub())
    actor = pa.Actor(deployment["G"], FailOnReceive(), "g" * 32, tmp_path / "G")
    monkeypatch.setattr(actor, "now", lambda: 20)
    with pytest.raises(OSError, match="cannot persist"):
        actor.serve("", False)
    assert calls == ["boot", "receive"]


def test_grant_returned_within_one_millisecond_is_accepted_once(deployment, monkeypatch, tmp_path):
    b = deployment["B"]
    worker = Worker("B", "green", **b["tasks"]["green"], policy="bounded_local", budget=6)
    worker.record(0, "accepted")
    for t in range(1, 7):
        worker.step(t, ready=True)
    slots = {"green": worker}
    hub = pa.Actor(deployment["G"], None, "d" * 32, None)
    client = pa.Actor(b, None, "a" * 32, tmp_path / "B")
    grant = dict(kind="grant", key=b["tasks"]["blue"]["key"], unit_id="blue",
                 store_id="G-0", sent_ms=10,
                 grant=dict(at_ms=10, from_node="A", to_node="B", owner_epoch=2,
                            release_seq=3, completed=1, values=[b["tasks"]["blue"]["cards"][0] % 3]))
    now = [10]
    monkeypatch.setattr(client, "now", lambda: now[0])
    monkeypatch.setattr(pa.time, "sleep", lambda seconds: now.__setitem__(0, now[0] + 1))
    monkeypatch.setattr(pa, "exchange", lambda *args, **kwargs: hub.packet([grant]))
    endpoint = dict(run_id=b["run_id"], port=0, boot=hub.boot)
    (tmp_path / "endpoint.json").write_text(pa.json.dumps(endpoint), encoding="ascii")
    for _ in range(2):
        assert client.contact(slots, "") == hub.boot
    assert len(slots["blue"].events) == 1
    assert slots["blue"].events[0]["at_ms"] == 11
