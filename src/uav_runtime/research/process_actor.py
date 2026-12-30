"""One isolated, self-clocked color-card Runtime per interpreter. No control API."""
from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import sys
import time
from uuid import uuid4

from .catalog import compact_digest
from . import process_gate as pg
from .lab_protocol import Ground, OWNERS, Worker, take_over
from .process_link import LocalHub, exchange
from .process_memory import dump_ground, dump_workers, load_ground, load_workers
from .process_store import Journal


PROTOCOL = "independent-cards-v1"
STEP_MS = 400
GRANT_CRASH = 74
PRIMARY = {v: k for k, v in OWNERS.items()}


def clock(origin_ns):
    return (time.monotonic_ns() - origin_ns) // 1_000_000


def provision(run_id, case, origin_ns):
    """Provision once. Nodes get local inputs, not a fault timeline or other logs."""
    if case not in ("continue", "handoff", "restart", "pause", *pg.CASES):
        raise ValueError("unknown_process_case")
    stores = {n: uuid4().hex for n in (*PRIMARY, "G")}
    tasks = {}
    for unit, total in zip(OWNERS, (12, 6, 8)):
        tasks[unit] = {
            "key": compact_digest([PROTOCOL, run_id, "sort-cards", 1, unit]),
            "cards": [(17 + 7 * i + ord(OWNERS[unit])) % 41 for i in range(total)],
        }
    bindings = {}
    for node in stores:
        allowed = tuple(tasks) if node == "G" else ("green", "blue") if node == "B" else (PRIMARY[node],)
        base = dict(schema=PROTOCOL, run_id=run_id, origin_ns=origin_ns, node=node, store_id=stores[node],
                    tasks={u: tasks[u] for u in allowed}, live=False, execution_authorized=False)
        if node == "G":
            base.update(peers={n: stores[n] for n in PRIMARY})
        else:
            base.update(ground_store=stores["G"], policy="pause_on_loss" if case == "pause" else "bounded_local",
                        budget=2 if node == "A" and case == "restart" else len(tasks[PRIMARY[node]]["cards"]),
                        release_after=4 if case == "handoff" and node == "A" else None)
        if case in pg.CASES:
            pg.configure(base, case, {k: task["key"] for k, task in tasks.items()})
        bindings[node] = base
    return bindings


class Packets:
    def __init__(self, destination):
        self.destination = destination
        self.items = []

    def send(self, now, src, dst, message):
        if dst == self.destination:
            self.items.append(message)


@dataclass
class Actor:
    binding: dict
    journal: Journal
    boot: str
    directory: Path
    gate: pg.Gate | None = None
    receipt: dict | None = None

    def now(self):
        return clock(self.binding["origin_ns"])

    def checkpoint(self, kind, memory, **context):
        if self.gate:
            context["gate"] = self.gate.state
        return self.journal.append(self.now(), self.boot, kind, dict(memory=memory, **context))

    def packet(self, rows):
        return dict(run_id=self.binding["run_id"], node=self.binding["node"],
                    store_id=self.binding["store_id"], boot_id=self.boot, messages=rows)

    def validate(self, packet, peer, expected_store):
        if (not isinstance(packet, dict) or packet.keys() != {"run_id", "node", "store_id", "boot_id", "messages"}
                or packet["run_id"] != self.binding["run_id"] or packet["node"] != peer
                or packet["store_id"] != expected_store or not isinstance(packet["boot_id"], str)
                or len(packet["boot_id"]) != 32 or not isinstance(packet["messages"], list)
                or not 1 <= len(packet["messages"]) <= 40):
            raise ValueError("process_identity_mismatch")

    def serve(self, token, crash_after_grant):
        if self.binding["schema"] == pg.SCHEMA:
            self.gate = pg.Gate(self.binding, self.boot)
        prior = self.journal.last
        if prior:
            ledgers = load_ground(prior["state"]["memory"])
            if set(ledgers) != set(OWNERS) or any(g.conflicts for g in ledgers.values()):
                raise ValueError("ground_recovery_blocked")
        else:
            ledgers = {u: Ground(u, **task) for u, task in self.binding["tasks"].items()}
        # A historical contact isn't proof of a currently reachable platform.
        fresh_peers = set()
        self.checkpoint("boot", dump_ground(ledgers))

        def ingest(packet):
            peer = packet.get("node")
            if peer not in PRIMARY:
                raise ValueError("process_unknown_peer")
            self.validate(packet, peer, self.binding["peers"][peer])
            now = self.now()
            messages = packet["messages"]
            uplink = None
            if self.gate and messages[-1]["kind"] == "precheck":
                uplink = messages.pop()["note"]
            for msg in messages:
                ledgers[msg["unit_id"]].ingest(now, peer, msg)
            if any(g.conflicts for g in ledgers.values()):
                self.checkpoint("conflict", dump_ground(ledgers))
                raise ValueError("process_stream_conflict")
            blue = ledgers["blue"]
            before = len(blue.grants)
            if any(m["kind"] == "seal" and m["unit_id"] == PRIMARY[peer] for m in packet["messages"]):
                fresh_peers.add(peer)
            if {"A", "B"} <= fresh_peers:
                blue.consider(now, ledgers["green"])
            granted = len(blue.grants) > before
            # Persist the ordered receipt history and grant BEFORE producing a reply.
            extra = {}
            if self.gate:
                downlink = self.gate.route(peer, packet["boot_id"], uplink, ledgers, now)
                extra["transit"] = dict(at_ms=now, uplink=uplink, downlink=downlink)
            record = self.checkpoint("grant" if granted else "receive", dump_ground(ledgers),
                                     peer=peer, peer_boot=packet["boot_id"], **extra)
            if granted and crash_after_grant:
                os._exit(GRANT_CRASH)  # isolated crash probe: not even one byte of this reply
            feedback = Packets(peer)
            sent = self.now()
            for ledger in ledgers.values():
                ledger.feedback(sent, feedback)
            replies = [msg for msg in feedback.items
                       if msg["kind"] != "grant" or {"A", "B"} <= fresh_peers]
            if self.gate:
                replies.append(dict(kind="gate_receipt", seq=record["seq"], note=downlink,
                                    sent_ms=sent, head=record["sha256"]))
            return self.packet(replies)

        with LocalHub(token) as hub:
            # Only endpoint discovery is shared on disk. No task or clock via this path.
            temp = self.directory.parent / (self.boot + ".tmp")
            with temp.open("x", encoding="ascii") as handle:
                json.dump({"run_id": self.binding["run_id"], "port": hub.port, "boot": self.boot}, handle)
            temp.replace(self.directory.parent / "endpoint.json")
            while self.now() < 45000:
                hub.poll(ingest, timeout=0.18)

    def contact(self, slots, token, *, save=None):
        self.receipt = None
        try:
            endpoint = json.loads((self.directory.parent / "endpoint.json").read_bytes())
        except OSError:
            return None
        if endpoint["run_id"] != self.binding["run_id"]:
            raise ValueError("process_endpoint_changed")
        batch = Packets("G")
        now = self.now()
        for worker in slots.values():
            worker.upload(now, batch)
        if self.gate:
            primary = slots[PRIMARY[self.binding["node"]]]
            note = self.gate.outgoing(primary, now)
            if note:
                # Durable one-shot outbox, even when G is gone and no reply exists.
                save("outbox")
                batch.items.append(dict(kind="precheck", note=note))
        reply = exchange(endpoint["port"], token, self.packet(batch.items), timeout=0.12)
        if reply is None:
            return None
        self.validate(reply, "G", self.binding["ground_store"])
        if reply["boot_id"] != endpoint["boot"]:
            raise ValueError("process_endpoint_changed")
        ignored = False
        if self.gate:
            envelope = reply["messages"].pop()
            received = self.now()
            if (envelope["kind"] != "gate_receipt" or envelope["sent_ms"] > received
                    or not reply["messages"] or any(m["sent_ms"] != envelope["sent_ms"]
                                                    for m in reply["messages"])):
                raise ValueError("bad_gate_receipt")
            ignored = pg.slipped(self.binding, primary, received)
            self.receipt = dict(**envelope, received_ms=received, ack_ignored=ignored)
            self.gate.receive(envelope["note"], reply["boot_id"], received)
        for msg in reply["messages"]:
            unit = msg["unit_id"]
            if msg["kind"] == "grant" and self.binding["node"] == "B":
                # Fast loopback can return in the same monotonic millisecond.
                # Wait for a real later tick, never synthesize an acceptance time.
                if msg["sent_ms"] > self.now():
                    raise ValueError("future_grant")
                while self.now() == msg["sent_ms"]:
                    time.sleep(0.001)
                task = self.binding["tasks"]["blue"]
                take_over(self.now(), msg, slots, task["key"], task["cards"], self.binding["policy"])
            elif msg["kind"] == "ack" and unit in slots and not ignored:
                slots[unit].acknowledge(self.now(), msg)
        return reply["boot_id"]

    def work(self, token, fault=None):
        b = self.binding
        node = b["node"]
        primary = PRIMARY[node]
        state = self.journal.last["state"] if self.journal.last else None
        if b["schema"] == pg.SCHEMA:
            self.gate = pg.Gate(b, self.boot, state["gate"] if state else None)
        if state:
            slots = load_workers(state["memory"], precheck=state["gate"] if self.gate else None)
            active = state["active"]
            next_step = state["next_step"]
            if (primary not in slots or any(w.node != node or w.policy != b["policy"]
                    or w.key != b["tasks"][u]["key"] or w.cards != b["tasks"][u]["cards"]
                    for u, w in slots.items())):
                raise ValueError("worker_binding_mismatch")
            debits = sum(d["decision"] == "work" and not d["view"]["connected"]
                         for d in slots[primary].decisions)
            if slots[primary].budget + debits != b["budget"]:
                raise ValueError("worker_budget_changed")
        else:
            worker = Worker(node, primary, **b["tasks"][primary], policy=b["policy"], budget=b["budget"])
            worker.record(self.now(), "accepted")
            slots = {primary: worker}
            active, next_step = False, None

        def save(kind, peer_boot=None):
            extra = {"receipt": self.receipt} if self.gate and kind == "contact" else {}
            self.checkpoint(kind, dump_workers(slots), active=active, next_step=next_step,
                            peer_boot=peer_boot, **extra)

        save("boot")
        next_try = 0
        last_peer = None
        while self.now() < 45000:
            now = self.now()
            if active and now >= next_step:
                for w in slots.values():
                    ready = b["release_after"] is None or len(w.values) < b["release_after"]
                    if self.gate:
                        self.gate.step(w, now, ready)
                    else:
                        w.step(now, ready=ready)
                next_step = now + STEP_MS
                save("decision")  # Commit both the debit and the product before any upload.
                if self.gate and self.gate.pending(now):
                    next_try = 0
                if fault == "after_release" and self.gate.state.get("closed") == "consumed":
                    os._exit(76)
            if self.now() >= next_try:
                start = self.now()
                peer = self.contact(slots, token, save=save)
                if peer is not None:
                    if not active and slots[primary].ack >= 1:
                        active, next_step = True, self.now() + STEP_MS
                    save("contact", peer)
                    if fault == "after_confirm" and "confirm" in self.gate.state:
                        os._exit(75)
                    if fault == "after_accept" and "blue" in slots:
                        os._exit(77)
                elif last_peer is not None:
                    save("no_reply")
                last_peer = peer
                # Keep B baseline and idle polls unchanged. An ask can arrive
                # just before the owner's next beat. Do not spend another full
                # poll waiting to send readiness, or stretch either deadline.
                delay = 160
                if self.gate and self.gate.pending(start):
                    delay = 40 if node == "A" else 20
                next_try = start + delay
            time.sleep(0.012)


def main():
    request = json.load(sys.stdin)  # One provisioning message only, followed by EOF.
    binding = request["binding"]
    if (binding["schema"] not in (PROTOCOL, pg.SCHEMA) or binding["node"] not in (*PRIMARY, "G")
            or binding["live"] is not False or binding["execution_authorized"] is not False):
        raise ValueError("invalid_process_binding")
    directory = Path.cwd()
    with Journal(directory / "journal.db", binding, create=request["create"]) as journal:
        actor = Actor(binding, journal, request["boot"], directory)
        if binding["node"] == "G":
            actor.serve(request["token"], request["crash_after_grant"])
        else:
            actor.work(request["token"], request.get("fault") if binding["schema"] == pg.SCHEMA else None)


if __name__ == "__main__":
    main()
