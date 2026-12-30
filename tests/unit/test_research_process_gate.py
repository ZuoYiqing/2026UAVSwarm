"""Local decisions and four-hop receipts only. No sockets, live clock or processes."""
from copy import deepcopy

import pytest

from uav_runtime.research.lab_protocol import Ground, Worker, take_over
from uav_runtime.research.process_gate import Gate, configure, slipped, valid
from uav_runtime.research.process_memory import dump_workers, load_workers

A, B, G, NEW = ("a" * 32, "b" * 32, "c" * 32, "d" * 32)
KEYS = ("1" * 64, "2" * 64)


def _binding(node, case="gate-normal"):
    binding = dict(node=node)
    configure(binding, case, dict(zip(("blue", "green"), KEYS)))
    return binding


def _worker(node, total, count, *, budget=2, policy="bounded_local"):
    unit = "blue" if node == "A" else "green"
    w = Worker(node, unit, KEYS[0 if node == "A" else 1], list(range(total)), policy, budget)
    w.record(0, "accepted")
    for i in range(1, count + 1):
        w.last_contact = 400 * i - 100
        w.step(400 * i, ready=True)
    return w


class _Mailbox:
    def __init__(self):
        self.notes = []

    def send(self, now, src, dst, msg):
        self.notes.append(deepcopy(msg))


def _upload(w, ledger, now):
    box = _Mailbox()
    w.upload(now, box)
    for message in box.notes:
        ledger.ingest(now, w.node, message)


class Pair:
    def __init__(self, *, green_count=6, budget=2):
        self.a = Gate(_binding("A"), A)
        self.b = Gate(_binding("B"), B)
        self.g = Gate(_binding("G"), G)
        self.owner = _worker("A", 12, 6, budget=budget)
        self.peer = _worker("B", 6, green_count, budget=6)
        self.a.receive(None, G, 2300)
        self.a.step(self.owner, 2800)
        assert "offer" not in self.a.state
        self.a.step(self.owner, 3200)
        self.offer = self.a.outgoing(self.owner, 3210)
        self.peer.last_contact = 3200
        self.ledgers = {}
        for w in (self.owner, self.peer):
            ledger = self.ledgers[w.unit_id] = Ground(w.unit_id, w.key, w.cards)
            _upload(w, ledger, 3210)
        assert self.g.route("A", A, self.offer, self.ledgers, 3220) is None
        self.ask = self.g.route("B", B, None, self.ledgers, 3250)
        self.b.receive(self.ask, G, 3260)

    def confirm(self):
        self.ready = self.b.outgoing(self.peer, 3300)
        assert self.g.route("B", B, self.ready, self.ledgers, 3310) is None
        self.reply = self.g.route("A", A, None, self.ledgers, 3400)
        assert self.reply and self.reply["phase"] == "confirm"
        self.a.receive(self.reply, G, 3420)


def test_four_hops_do_not_ack_or_grant_and_release_uses_actual_checkpoint():
    # One spare credit permits progress while waiting. The offer is NOT the release.
    p = Pair(budget=3)
    assert p.offer["completed"] == 7 and len(p.owner.values) == 8
    p.confirm()
    assert (p.owner.last_contact, p.owner.ack, p.owner.budget) == (2300, 0, 1)
    blue, green = p.ledgers["blue"], p.ledgers["green"]
    blue.consider(3500, green)
    assert not blue.grants and not blue.proposals
    p.a.step(p.owner, 3600)
    assert p.owner.events[-1]["kind"] == "released"
    assert p.owner.decisions[-1]["view"]["local_ready"] is True
    assert p.a.state["closed"] == "consumed"
    _upload(p.owner, blue, 3610)
    _upload(p.peer, green, 3610)
    blue.consider(3620, green)
    assert len(blue.grants) == 1 and blue.grants[0]["completed"] == 8
    box = _Mailbox()
    blue.feedback(3630, box)
    grant, = [m for m in box.notes if m["kind"] == "grant"]
    slots = {"green": p.peer}
    for now in (3640, 3650):
        take_over(now, grant, slots, blue.key, blue.cards, "bounded_local")
    heir = slots["blue"]
    assert heir.key == p.owner.key and heir.values == p.owner.values
    assert (heir.epoch, heir.budget, len(heir.events)) == (2, 0, 1)


def test_both_source_deadlines_inclusive_transfer_does_not_extend_them():
    p = Pair()
    p.confirm()
    assert valid(p.reply, "confirm", KEYS, 3700)
    assert not valid(p.reply, "confirm", KEYS, 3701)
    assert valid(p.offer, "offer", KEYS, 4800)
    assert not valid(p.offer, "offer", KEYS, 4801)
    reply = dict(p.reply, ready_ms=4500, confirm_ms=4700)
    assert valid(reply, "confirm", KEYS, 4800)
    assert not valid(reply, "confirm", KEYS, 4801)


def test_extra_polling_is_scoped_to_pending_notes():
    p = Pair()
    assert not p.g.pending(3300)
    for gate in (p.a, p.b):
        assert gate.pending(3300) and not gate.pending(4801)
    p.confirm()
    assert not p.a.pending(3421) and not p.b.pending(3421)


def test_release_on_exact_decision_boundary_uses_both_source_times():
    p = Pair()
    for now in (3600, 4000, 4400):
        p.a.step(p.owner, now)
    p.peer.last_contact = 4350
    _upload(p.peer, p.ledgers["green"], 4400)
    ready = p.b.outgoing(p.peer, 4400)
    p.g.route("B", B, ready, p.ledgers, 4410)
    reply = p.g.route("A", A, None, p.ledgers, 4650)
    p.a.receive(reply, G, 4700)
    p.a.step(p.owner, 4800)
    assert p.a.state["release_ms"] == 4800 and p.owner.decision == "release"


def test_old_reply_even_if_individually_valid_cannot_replace_another_offer():
    p = Pair()
    p.confirm()
    fresh = Gate(_binding("A"), A)
    fresh.receive(None, G, 2300)
    worker = _worker("A", 12, 6)
    fresh.step(worker, 2800)
    fresh.step(worker, 3211)
    new_offer = fresh.outgoing(worker, 3220)
    assert new_offer["offer_id"] != p.reply["offer_id"]
    assert valid(p.reply, "confirm", KEYS, 3500)
    fresh.receive(p.reply, G, 3500)
    fresh.step(worker, 3611)
    assert "confirm" not in fresh.state and worker.decision == "wait"


@pytest.mark.parametrize("change", [
    {"blue": "foreign"}, {"green": "foreign"}, {"owner_epoch": True},
    {"phase": "ask"}, {"b_boot": ""}, {"offer_id": "0" * 64},
    {"a_boot": NEW}, {"g_boot": NEW}, {"extra": 0}, {"completed": False},
    {"opened_ms": 100}, {"ask_ms": 3199}, {"ready_ms": 3450}, {"confirm_ms": 3601},
])
def test_reject_foreign_malformed_and_future_confirmations(change):
    p = Pair()
    p.confirm()
    assert not valid(dict(p.reply, **change), "confirm", KEYS, 3600)


@pytest.mark.parametrize("case,budget,policy,choice", [
    ("gate-baseline", 2, "bounded_local", "work"),
    ("gate-normal", 2, "pause_on_loss", "wait"),
    ("gate-normal", 1, "bounded_local", "wait"),
    ("gate-normal", 12, "bounded_local", "work"),
])
def test_no_proposal_outside_eligible_bin(case, budget, policy, choice):
    gate = Gate(_binding("A", case), A)
    w = _worker("A", 12, 6, budget=budget, policy=policy)
    gate.receive(None, G, 2300)
    gate.step(w, 2800)
    gate.step(w, 3200)
    assert w.decision == choice
    assert "offer" not in gate.state and gate.outgoing(w, 3210) is None


def test_slip_is_only_the_local_receipt_interval_not_a_ground_outage():
    w = _worker("A", 12, 6)
    for case in ("gate-baseline", "gate-normal"):
        binding = _binding("A", case)
        assert [slipped(binding, w, n) for n in (2399, 2400, 5799, 5800)] == [False, True, True, False]
    assert not slipped(_binding("A", "gate-dark"), w, 2500)
    assert not slipped(_binding("B"), _worker("B", 6, 6), 2500)


def test_missing_ready_even_with_fresh_green_result_reserves_then_spends_last_credit():
    p = Pair()
    assert p.ledgers["green"].view(3300)["status"] == "reported_terminal"
    assert p.g.route("A", A, None, p.ledgers, 3300) is None
    for now in (3600, 4000, 4400):
        p.a.step(p.owner, now)
        assert (p.owner.decision, p.owner.budget) == ("wait", 1)
    p.a.step(p.owner, 4800)
    assert p.a.state["closed"] == "timed_out"
    assert (p.owner.decision, p.owner.budget) == ("work", 0)


def test_confirm_delivered_but_stale_at_decision_does_not_release():
    p = Pair()
    p.confirm()
    p.a.step(p.owner, 3701)
    assert p.a.state["closed"] == "expired_or_mismatched"
    assert p.owner.decision == "work" and p.owner.budget == 0


@pytest.mark.parametrize("ready", [True, False])
def test_recovered_contact_or_mandatory_release_takes_precedence(ready):
    p = Pair()
    p.confirm()
    if ready:
        p.owner.last_contact = 3500
    p.a.step(p.owner, 3600, ready=ready)
    assert p.a.state["closed"] == ("withdrawn" if ready else "mandatory")
    assert p.owner.decision == ("work" if ready else "release")
    assert p.owner.decisions[-1]["view"]["local_ready"] is ready
    assert "release_ms" not in p.a.state


def test_b_must_finish_green_have_contact_and_receive_ask_for_own_boot():
    busy = Pair(green_count=5)
    assert busy.b.outgoing(busy.peer, 3300) is None
    p = Pair()
    assert p.b.outgoing(p.peer, 3601) is None
    other = Gate(_binding("B"), NEW)
    other.receive(p.ask, G, 3300)
    assert other.outgoing(p.peer, 3310) is None


@pytest.mark.parametrize("reason", ["conflict", "no_seal", "stale", "wrong_epoch"])
def test_ground_rechecks_current_ledgers_even_when_b_was_ready(reason):
    p = Pair()
    ready = p.b.outgoing(p.peer, 3300)
    p.g.route("B", B, ready, p.ledgers, 3310)
    if reason == "conflict":
        p.ledgers["blue"].conflicts.append({"reason": "mismatch"})
    elif reason == "no_seal":
        p.ledgers["green"].current.seal = None
    elif reason == "wrong_epoch":
        p.ledgers["blue"].current.epoch = 2
    # Green seal at 3210 is stale by 3611; B's readiness at 3300 is still valid.
    now = 3611 if reason == "stale" else 3400
    assert p.g.route("A", A, None, p.ledgers, now) is None
    assert p.g.state["closed"] == "withheld"


def test_duplicate_notes_do_not_rearm_or_refresh_and_boot_changes_cancel():
    p = Pair()
    p.confirm()
    before = deepcopy(p.a.state)
    p.a.receive(p.reply, G, 3500)
    assert p.a.state == before
    assert p.a.outgoing(p.owner, 3500) is None and p.b.outgoing(p.peer, 3500) is None
    assert p.g.route("B", B, p.ready, p.ledgers, 3500) is None
    assert p.g.route("A", A, None, p.ledgers, 3501) is None
    p.a.receive(None, NEW, 3502)
    p.a.step(p.owner, 3600)
    assert p.a.state["closed"] == "ground_reboot" and p.owner.decision == "work"


@pytest.mark.parametrize("node,reason", [("A", "owner_reboot"), ("B", "peer_reboot")])
def test_ground_cancels_when_either_endpoint_changes(node, reason):
    p = Pair()
    p.g.route(node, NEW, None, p.ledgers, 3270)
    assert p.g.state["closed"] == reason
    assert p.g.route("B", B, p.b.outgoing(p.peer, 3300), p.ledgers, 3310) is None
    assert p.g.route("A", A, None, p.ledgers, 3400) is None


def test_unconsumed_confirmation_cannot_survive_owner_or_ground_reboot():
    p = Pair()
    p.confirm()
    restarted = Gate(_binding("A"), NEW, p.a.state)
    restarted.receive(p.reply, G, 3500)
    restarted.step(p.owner, 3600)
    assert restarted.state["closed"] == "reboot" and p.owner.decision == "work"
    ground = Gate(_binding("G"), NEW, p.g.state)
    assert not ground.state
    assert ground.route("A", A, p.offer, p.ledgers, 3600) is None
    assert not ground.state


def test_committed_voluntary_release_requires_matching_proof_after_restart():
    p = Pair()
    p.confirm()
    p.a.step(p.owner, 3600)
    saved = dump_workers({"blue": p.owner})
    with pytest.raises(ValueError):
        load_workers(saved)
    for change in (dict(green_key="foreign"), dict(owner_boot=NEW), dict(release_ground=NEW),
                   dict(release_ms=3599), dict(received_ms=3601)):
        with pytest.raises(ValueError):
            load_workers(saved, precheck=dict(p.a.state, **change))
    restored_gate = Gate(_binding("A"), NEW, p.a.state)
    restored_gate.receive(None, NEW, 3900)
    assert restored_gate.state["release_ground"] == G
    restored = load_workers(saved, precheck=restored_gate.state)["blue"]
    restored_gate.step(restored, 4000)
    assert restored.events == p.owner.events and restored.decision == "released"
    assert restored_gate.outgoing(restored, 4010) is None
