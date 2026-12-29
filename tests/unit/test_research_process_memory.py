"""Round trips through real JSON, with no services or sockets."""
from copy import deepcopy
import json

import pytest

from uav_runtime.research.lab_protocol import Ground, Worker, take_over
from uav_runtime.research.process_memory import dump_ground, dump_workers, load_ground, load_workers
from uav_runtime.research.process_store import Journal


class Mailbox:
    def __init__(self):
        self.messages = []

    def send(self, now, src, dst, msg):
        self.messages.append((now, src, dst, deepcopy(msg)))


def _pair(unit="blue", node="A", cards=(4, 5, 6)):
    worker = Worker(node, unit, unit + "-key", list(cards), "bounded_local", 1)
    worker.record(0, "accepted")
    return worker, Ground(unit, worker.key, list(cards))


def _send(worker, ground, now=500):
    box = Mailbox()
    worker.upload(now, box)
    for t, src, _, msg in box.messages:
        ground.ingest(t, src, msg)


def _json(row):
    return json.loads(json.dumps(row, sort_keys=True))


def test_worker_preserves_debits_ack_and_independent_copies():
    w, g = _pair()
    w.step(500, ready=True)
    _send(w, g)
    box = Mailbox()
    g.feedback(500, box)
    w.acknowledge(600, box.messages[0][-1])
    saved = dump_workers({"blue": w})
    state = _json(saved)
    restored = load_workers(state)["blue"]
    assert restored == w and restored.budget == 0 and restored.ack == 2
    restored.step(1100, ready=True)
    assert restored.decision == "wait" and len(restored.values) == 1
    restored.events[0]["values"].append(1)
    assert w.events[0]["values"] == [] and state == saved
    assert load_workers(_json(saved))["blue"] == w


def test_exhausted_worker_cannot_spend_again_after_reopen_and_delayed_ack(tmp_path):
    w, g = _pair()
    _send(w, g, 100)
    box = Mailbox()
    g.feedback(100, box)
    old = box.messages[0][-1]
    w.acknowledge(110, old)
    w.step(600, ready=True)
    assert w.budget == 0
    binding = dict(run_id="one", node="A", store_id="a-store")
    path = tmp_path / "journal.db"
    with Journal(path, binding, create=True) as db:
        db.append(600, "first", "decision", dump_workers({"blue": w}))
    with Journal(path, binding, create=False) as db:
        restored = load_workers(db.last["state"])["blue"]
        restored.acknowledge(1200, old)
        restored.step(1201, ready=True)
        assert restored.last_contact == 100 and restored.decision == "wait"
        assert restored.budget == 0 and restored.events == w.events


@pytest.mark.parametrize("tail", ["result", "released"])
def test_missing_tail_blocks_closure_and_transfer_across_recovery(tail):
    w, g = _pair(cards=[4, 5])
    b, green = _pair("green", "B", [7])
    b.step(100, ready=True)
    _send(b, green)
    w.step(100, ready=True)
    w.step(200, ready=tail == "result")
    box = Mailbox()
    w.upload(500, box)
    *prefix, last = [m[-1] for m in box.messages]
    assert last["event"]["kind"] == tail
    for msg in prefix:
        g.ingest(500, "A", msg)
    g = load_ground(_json(dump_ground({"blue": g})))["blue"]
    g.consider(501, green)
    assert not g.current.pending and not g.current.aligned()
    assert not g.grants and g.terminal_sealed_ms is None
    assert g.view(501)["status"] == "reconciling"
    owner = load_workers(_json(dump_workers({"blue": w})))["blue"]
    owner.step(502, ready=True)
    assert owner.events == w.events  # No work after local release, even before G knows.
    for now in (503, 504):
        g.ingest(now, "A", last)
        g.consider(now, green)
    assert g.duplicates == 1 and not g.conflicts
    assert len(g.grants) == int(tail == "released")
    assert g.terminal_sealed_ms == (503 if tail == "result" else None)


@pytest.mark.parametrize("change", [
    {"budget": -1}, {"budget": 1}, {"epoch": True}, {"values": [True]}, {"ack": True},
    {"ack": 3}, {"node": "B"}, {"unit_id": "red"}, {"last_contact": -10}, {"unknown": 1},
])
def test_worker_rejects_illegal_progress_or_holder(change):
    w, _ = _pair()
    w.step(500, ready=True)
    state = dump_workers({"blue": w})
    state["units"]["blue"].update(change)
    with pytest.raises(ValueError):
        load_workers(state)


def test_ground_restores_pending_by_integer_key_and_conflicts_stay_visible():
    w, g = _pair()
    w.step(300, ready=True)
    box = Mailbox()
    w.upload(300, box)
    seal, first, later = [entry[-1] for entry in box.messages]
    for msg in (seal, later, later):
        g.ingest(300, "A", msg)
    state = dump_ground({"blue": g})
    new = load_ground(_json(state))["blue"]
    assert new.current is new.streams["A-1"] and new.current.pending.keys() == {2}
    assert new.duplicates == 1 and new.view(300)["status"] == "reconciling"
    new.ingest(310, "A", first)
    assert new.current.aligned() and new.view(310)["status"] == "known"
    assert dump_ground({"blue": g}) == state and g.current.log == []
    new.ingest(320, "A", dict(later, event=dict(later["event"], values=[2])))
    conflict = load_ground(_json(dump_ground({"blue": new})))["blue"]
    assert conflict.conflicts == new.conflicts and conflict.view(330)["status"] == "conflict"


def _handoff():
    w, blue = _pair()
    b, green = _pair("green", "B", [7])
    w.step(100, ready=True)
    w.step(200, ready=False)
    b.step(200, ready=True)
    _send(w, blue)
    _send(b, green)
    blue.consider(510, green)
    return {"blue": blue, "green": green}, {"green": b}


def test_pending_grant_retried_once_local_acceptance_is_idempotent():
    ledgers, slots = _handoff()
    records = dump_ground(ledgers)
    restored = load_ground(_json(records))
    g = restored["blue"]
    assert dump_ground(restored) == records
    assert g.current is g.streams["B-2"] and not g.current.log
    assert restored["green"].terminal_sealed_ms == 500
    box = Mailbox()
    g.feedback(550, box)
    grant, = [entry[-1] for entry in box.messages if entry[-1]["kind"] == "grant"]
    take_over(600, grant, slots, g.key, g.cards, "bounded_local")
    fresh = load_workers(_json(dump_workers(slots)))
    fresh["blue"].step(700, ready=True)
    saved = dump_workers(fresh)
    fresh = load_workers(_json(saved))
    take_over(750, grant, fresh, g.key, g.cards, "bounded_local")
    assert dump_workers(fresh) == saved
    _send(fresh["blue"], g, 800)
    rebuilt = load_ground(_json(dump_ground(restored)))["blue"]
    assert rebuilt.view(800)["completed"] == 2
    assert len(rebuilt.grants) == 1 and rebuilt.current.node == "B"


@pytest.mark.parametrize("corrupt", [
    lambda g: g.update(current="A-1"),
    lambda g: g["grants"][0].update(release_seq=True),
    lambda g: g["streams"]["A-1"]["log"][0].update(seq=True),
    lambda g: g["streams"]["A-1"]["log"].pop(1),
    lambda g: g["streams"]["B-2"].update(checkpoint=[2]),
    lambda g: g["streams"]["A-1"]["seal"].update(digest="wrong"),
    lambda g: g.update(grants=[]),
    lambda g: g.update(duplicates=True),
    lambda g: g.update(duplicates=1),
    lambda g: g["received"].pop(),
    lambda g: g["received"][0].update(seq=True),
    lambda g: g["received"][-1].update(seen_ms=520),
])
def test_bad_ground_checkpoint_cannot_create_or_revert_handoff(corrupt):
    state = dump_ground(_handoff()[0])
    corrupt(state["units"]["blue"])
    with pytest.raises(ValueError):
        load_ground(state)
