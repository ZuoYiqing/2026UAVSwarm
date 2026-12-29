"""Local card workers and a single ground ledger. No devices or real task routes."""
from __future__ import annotations

from dataclasses import dataclass, field

from ._vendor_card_decision_v1 import decide
from .catalog import compact_digest

OWNERS = {"blue": "A", "green": "B", "red": "C"}
FRESH_MS = 400


def _stream(node, epoch):
    return f"{node}-{epoch}"


def _valid_message(envelope, key, now, sender):
    """One provisioned run and store per peer. A reset requires a new experiment."""
    if (envelope.get("key") != key or envelope.get("store_id") != sender + "-0"
            or type(envelope.get("sent_ms")) is not int or not 0 <= envelope["sent_ms"] <= now):
        raise ValueError("lab_identity_or_time_mismatch")


def _seal(events):
    return {"head": len(events), "digest": compact_digest(events)}


@dataclass
class Worker:
    """An isolated task slot. No profile, global clock schedule or peer state."""
    node: str
    unit_id: str
    key: str
    cards: list[int]
    policy: str
    budget: int
    epoch: int = 1
    values: list[int] = field(default_factory=list)
    events: list[dict] = field(default_factory=list)
    decisions: list[dict] = field(default_factory=list)
    last_contact: int = 0
    ack: int = 0
    decision: str = "wait"
    grant_id: str | None = None

    def record(self, now, kind):
        self.events.append(dict(node=self.node, seq=len(self.events) + 1, owner_epoch=self.epoch,
                                at_ms=now, kind=kind, completed=len(self.values), values=self.values.copy()))

    def connected(self, now):
        return now - self.last_contact <= FRESH_MS

    def acknowledge(self, now, message):
        _valid_message(message, self.key, now, "G")
        if (message["unit_id"] != self.unit_id or message["kind"] != "ack"
                or message["stream"] != _stream(self.node, self.epoch)):
            raise ValueError("lab_ack_stream_mismatch")
        mark = message["watermark"]
        if (type(mark) is not int or not 0 <= mark <= len(self.events)
                or mark and self.events[mark - 1]["at_ms"] > message["sent_ms"]):
            raise ValueError("lab_bad_cursor")
        self.last_contact = max(self.last_contact, message["sent_ms"])
        self.ack = max(mark, self.ack)

    def step(self, now, *, ready):
        if self.events[-1]["kind"] in ("released", "result"):
            self.decision = "released" if self.events[-1]["kind"] == "released" else "done"
            return
        view = dict(node=self.node, unit_id=self.unit_id, owner_epoch=self.epoch,
                    completed=len(self.values), total=len(self.cards), local_ready=ready,
                    offline_budget=self.budget, connected=self.connected(now), policy=self.policy)
        choice = decide(view)
        self.decisions.append(dict(at_ms=now, view=view, input_sha256=compact_digest(view), decision=choice))
        self.decision = choice
        if choice == "release":
            self.record(now, "released")  # Irrevocable even if the uplink is lost.
        elif choice == "work":
            if not ready or not view["connected"] and (self.policy != "bounded_local" or self.budget <= 0):
                raise ValueError("lab_policy_out_of_bounds")
            if not view["connected"]:
                self.budget -= 1   # Never refilled by a reconnect or duplicate.
            self.values.append(self.cards[len(self.values)] % 3)
            self.record(now, "progress")
            if len(self.values) == len(self.cards):
                self.record(now, "result")
                self.decision = "done"
        elif choice != "wait":
            raise ValueError("lab_policy_out_of_bounds")

    def upload(self, now, link):
        base = dict(key=self.key, store_id=self.node + "-0", sent_ms=now, unit_id=self.unit_id,
                    stream=_stream(self.node, self.epoch))
        # A separate source seal detects a lost tail even without a sequence hole.
        link.send(now, self.node, "G", dict(base, kind="seal", seal=_seal(self.events)))
        for row in self.events[self.ack:]:
            link.send(now, self.node, "G", dict(base, kind="event", event=row))


@dataclass
class Stream:
    node: str
    epoch: int
    checkpoint: list[int]
    pending: dict = field(default_factory=dict)
    log: list[dict] = field(default_factory=list)
    seal: dict | None = None
    last_contact: int | None = None
    sealed_at: int | None = None

    def aligned(self):
        return bool(self.log and not self.pending and self.seal == _seal(self.log))

    def accept(self, row, cards):
        """Check every transition against its predecessor, not receipt order."""
        prev = self.log[-1] if self.log else None
        size = prev["completed"] if prev else len(self.checkpoint)
        kind = row["kind"]
        if prev is None:
            valid = kind == "accepted" and row["values"] == self.checkpoint
        elif prev["kind"] in ("result", "released") or row["at_ms"] < prev["at_ms"]:
            valid = False
        elif kind == "progress":
            size += 1
            valid = size <= len(cards)
        else:
            valid = kind == "result" and size == len(cards) or kind == "released" and size < len(cards)
        if (not valid or row["completed"] != size or type(row["completed"]) is not int
                or row["values"] != [c % 3 for c in cards[:size]]
                or not all(type(v) is int for v in row["values"])):
            return False
        self.log.append(row)
        return True


class Ground:
    """Authority over one work key. Reads only received messages; no worker references."""
    def __init__(self, unit_id, key, cards):
        self.unit_id, self.key, self.cards = unit_id, key, cards
        self.current = Stream(OWNERS[unit_id], 1, [])
        self.streams = {_stream(self.current.node, 1): self.current}
        self.received = []
        self.conflicts = []
        self.duplicates = 0
        self.grants = []
        self.proposals = []
        self.terminal_sealed_ms = None

    def ingest(self, now, src, message):
        _valid_message(message, self.key, now, src)
        stream = self.streams.get(message["stream"])
        if not stream or src != stream.node or message["unit_id"] != self.unit_id:
            raise ValueError("lab_unknown_sender")
        sent = message["sent_ms"]
        stream.last_contact = max(stream.last_contact or 0, sent)
        error = None
        if message["kind"] == "seal":
            seal = message["seal"]
            if type(seal["head"]) is not int or not 1 <= seal["head"] <= len(self.cards) + 2:
                error = "invalid_head"
            elif not stream.seal or seal["head"] > stream.seal["head"]:
                if stream is not self.current:
                    error = "retired_stream_extended"
                else:
                    stream.seal = seal
            elif seal["head"] == stream.seal["head"] and seal != stream.seal:
                error = "conflicting_seal"
            if not error and seal == stream.seal:
                stream.sealed_at = max(stream.sealed_at or 0, sent)
        elif message["kind"] == "event":
            row = message["event"]
            seq = row["seq"]
            if (type(seq) is not int or not 1 <= seq <= len(self.cards) + 2 or row["node"] != src
                    or type(row["owner_epoch"]) is not int or row["owner_epoch"] != stream.epoch
                    or type(row["at_ms"]) is not int or not 0 <= row["at_ms"] <= sent
                    or stream.epoch > 1 and row["at_ms"] <= self.grants[-1]["at_ms"]):
                raise ValueError("lab_event_identity_mismatch")
            self.received.append(dict(row, seen_ms=now))
            mark = len(stream.log)
            prior = stream.log[seq - 1] if seq <= mark else stream.pending.get(seq)
            if prior is not None:
                if compact_digest(prior) == compact_digest(row):
                    self.duplicates += 1
                else:
                    error = "conflicting_replay"
            elif stream is not self.current:
                error = "retired_stream_extended"
            else:
                stream.pending[seq] = row
                while len(stream.log) + 1 in stream.pending:
                    if not stream.accept(stream.pending.pop(len(stream.log) + 1), self.cards):
                        error = "invalid_transition"
                        break
        else:
            raise ValueError("lab_message_unknown")
        if not error and stream.seal and stream.seal["head"] == len(stream.log):
            if stream.seal != _seal(stream.log):
                error = "seal_mismatch"
        if error:
            self.conflicts.append(dict(at_ms=now, reason=error, message=message))
        elif (not self.conflicts and stream is self.current and self.terminal_sealed_ms is None
              and stream.aligned() and stream.log[-1]["kind"] == "result"):
            # Historical completion has no freshness lease. This timestamp cannot
            # restore live contact or authorize a transfer on a stale release.
            self.terminal_sealed_ms = now

    def view(self, now):
        stream = self.current
        last = stream.log[-1] if stream.log else None
        fresh = stream.last_contact is not None and now - stream.last_contact <= FRESH_MS
        if self.conflicts:
            status = "conflict"
        elif not fresh:
            status = "unknown"
        elif (stream.sealed_at is None or now - stream.sealed_at > FRESH_MS
              or not stream.aligned() or last["kind"] == "released"):
            status = "reconciling"
        elif last["kind"] == "result":
            status = "reported_terminal"
        else:
            status = "known"
        return dict(node=stream.node, owner_epoch=stream.epoch, watermark=len(stream.log),
                    completed=last["completed"] if last else len(stream.checkpoint), status=status)

    def consider(self, now, peer):
        """Only reviewed succession edge: blue A -> B, after green work is closed."""
        stream = self.current
        if (self.unit_id != "blue" or self.conflicts or self.grants
                or not stream.aligned() or stream.log[-1]["kind"] != "released"
                or stream.sealed_at is None or now - stream.sealed_at > FRESH_MS):
            return
        release = stream.log[-1]
        if not self.proposals:
            self.proposals.append(dict(at_ms=now, from_node="A", to_node="B",
                                       release_seq=release["seq"], reason="sealed_release"))
        if peer.unit_id != "green" or peer.view(now)["status"] != "reported_terminal":
            return
        self.grants.append(dict(at_ms=now, from_node="A", to_node="B", owner_epoch=2,
                                release_seq=release["seq"], completed=release["completed"],
                                values=release["values"].copy()))
        self.current = Stream("B", 2, release["values"].copy())
        self.streams["B-2"] = self.current

    def feedback(self, now, link):
        if self.conflicts:
            return
        base = dict(key=self.key, unit_id=self.unit_id, store_id="G-0", sent_ms=now)
        for name, stream in self.streams.items():
            link.send(now, "G", stream.node, dict(base, kind="ack", stream=name, watermark=len(stream.log)))
        if self.grants and not self.current.log:
            link.send(now, "G", "B", dict(base, kind="grant", grant=self.grants[-1]))


def take_over(now, envelope, slots, key, cards, policy):
    """B only accepts one matching ground grant. Old/replayed grants never reset local state."""
    _valid_message(envelope, key, now, "G")
    grant = envelope["grant"]
    n = grant["completed"]
    if (envelope["unit_id"] != "blue" or envelope["kind"] != "grant"
            or grant["from_node"] != "A" or grant["to_node"] != "B"
            or type(grant["owner_epoch"]) is not int or grant["owner_epoch"] != 2
            or type(grant["at_ms"]) is not int or not 0 <= grant["at_ms"] <= envelope["sent_ms"] < now
            or type(n) is not int or not 0 <= n < len(cards)
            or type(grant["release_seq"]) is not int or grant["release_seq"] != n + 2
            or grant["values"] != [c % 3 for c in cards[:n]]
            or not all(type(v) is int for v in grant["values"])
            or slots["green"].events[-1]["kind"] != "result"):
        raise ValueError("lab_invalid_grant")
    grant_id = compact_digest(grant)
    if "blue" in slots:
        if slots["blue"].grant_id != grant_id:
            raise ValueError("lab_grant_conflict")
        return
    if now - envelope["sent_ms"] > FRESH_MS:
        return  # Wait for a fresh retry of the identical grant.
    worker = Worker("B", "blue", key, cards, policy, budget=0, epoch=2,
                    values=grant["values"].copy(), last_contact=envelope["sent_ms"], grant_id=grant_id)
    worker.record(now, "accepted")
    slots["blue"] = worker
