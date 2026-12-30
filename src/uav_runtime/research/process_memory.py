"""JSON checkpoints for the isolated color-card processes, never executable work."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import asdict, fields

from .catalog import compact_digest
from .lab_protocol import Ground, OWNERS, Stream, Worker, _seal, _stream


def _check(ok):
    if not ok:
        raise ValueError("invalid_lab_checkpoint")


def _nat(n):
    return type(n) is int and n >= 0


def _rows(rows, limit=1024):
    _check(type(rows) is list and len(rows) <= limit)
    return rows


def _restore(data, schema, restore):
    try:
        _check(type(data) is dict and data.keys() == {"schema", "units"} and data["schema"] == schema)
        units = data["units"]
        _check(type(units) is dict and units and units.keys() <= OWNERS.keys())
        result = {}
        for unit, row in units.items():
            _check(row["unit_id"] == unit and isinstance(row["key"], str) and 0 < len(row["key"]) <= 128)
            _check(_rows(row["cards"], 32) and all(type(c) is int for c in row["cards"]))
            result[unit] = restore(deepcopy(row))
        return result
    except (KeyError, TypeError, IndexError, AttributeError, RecursionError) as exc:
        raise ValueError("invalid_lab_checkpoint") from exc


def _event(row, stream, cards):
    _check(row.keys() == {"node", "seq", "owner_epoch", "kind", "completed", "values", "at_ms"})
    _check(row["node"] == stream.node and _nat(row["owner_epoch"]) and row["owner_epoch"] == stream.epoch)
    _check(_nat(row["seq"]) and 1 <= row["seq"] <= len(cards) + 2 and _nat(row["at_ms"]))
    _check(_nat(row["completed"]) and row["completed"] == len(_rows(row["values"], len(cards))))
    _check(row["kind"] in ("accepted", "progress", "released", "result"))


def _append(stream, row, cards):
    _event(row, stream, cards)
    _check(row["seq"] == len(stream.log) + 1 and stream.accept(row, cards))


def dump_workers(slots: dict[str, Worker]) -> dict:
    return {"schema": "card-workers-v1", "units": {u: asdict(w) for u, w in slots.items()}}


def _worker(row, precheck=None):
    _check(row.keys() == {f.name for f in fields(Worker)})
    w = Worker(**row)
    _check(w.policy in ("bounded_local", "pause_on_loss") and _nat(w.epoch))
    _check(_nat(w.budget) and w.budget <= len(w.cards) and _nat(w.last_contact))
    _check(_rows(w.events, len(w.cards) + 2) and _nat(w.ack) and w.ack <= len(w.events))
    _check(not w.ack or w.events[w.ack - 1]["at_ms"] <= w.last_contact)
    checkpoint = w.events[0]["values"]
    if w.epoch == 1:
        _check(w.node == OWNERS[w.unit_id] and not checkpoint and w.grant_id is None)
    else:
        _check((w.node, w.unit_id, w.epoch, w.budget) == ("B", "blue", 2, 0))
        _check(isinstance(w.grant_id, str) and len(w.grant_id) == 64 and len(checkpoint) < len(w.cards))
        _check(all(c in "0123456789abcdef" for c in w.grant_id))
    stream = Stream(w.node, w.epoch, checkpoint)
    for event in w.events:
        _append(stream, event, w.cards)
    _check(compact_digest(w.values) == compact_digest(w.events[-1]["values"]))
    # Reconcile debits against the stored decisions without invoking the policy.
    decisions = _rows(w.decisions, 128)
    budget = decisions[0]["view"]["offline_budget"] if decisions else w.budget
    _check(_nat(budget) and budget <= len(w.cards))
    mark, at = 0, w.events[0]["at_ms"]
    for d in decisions:
        v, choice = d["view"], d["decision"]
        _check(d.keys() == {"at_ms", "view", "input_sha256", "decision"})
        _check(v.keys() == {"node", "unit_id", "owner_epoch", "total", "completed", "offline_budget",
                            "connected", "local_ready", "policy"})
        _check(w.events[mark]["kind"] in ("accepted", "progress") and v["completed"] < len(w.cards))
        _check(_nat(d["at_ms"]) and at <= d["at_ms"] and d["input_sha256"] == compact_digest(v))
        at = d["at_ms"]
        _check(v["node"] == w.node and v["unit_id"] == w.unit_id and v["policy"] == w.policy)
        for k, n in (("owner_epoch", w.epoch), ("total", len(w.cards)), ("offline_budget", budget),
                     ("completed", w.events[mark]["completed"])):
            _check(_nat(v[k]) and v[k] == n)
        _check(type(v["connected"]) is bool and type(v["local_ready"]) is bool)
        _check(choice in ("work", "wait", "release"))
        if choice == "release" and v["local_ready"]:
            # Only the new experiment can persist a voluntary release. Never
            # reinterpret old-format capability failures as confirmations.
            from .process_gate import valid, _extends
            _check(precheck and (w.node, w.unit_id, w.epoch, w.policy)
                   == ("A", "blue", 1, "bounded_local") and not v["connected"]
                   and 0 < budget < len(w.cards) - v["completed"] and len(w.cards) - v["completed"] > 3)
            m = precheck["confirm"]
            _check(precheck["closed"] == "consumed" and precheck["release_ms"] == at
                   and valid(m, "confirm", (w.key, precheck["green_key"]), at)
                   and _extends(m, precheck["offer"]) and m["completed"] <= v["completed"]
                   and m["a_boot"] == precheck["owner_boot"] and m["g_boot"] == precheck["release_ground"]
                   and m["confirm_ms"] <= precheck["received_ms"] <= at)
        else:
            _check(v["local_ready"] == (choice != "release"))
        if choice == "wait":
            continue
        mark += 1
        event = w.events[mark]
        _check(event["at_ms"] == at and event["kind"] == ("progress" if choice == "work" else "released"))
        if choice == "work" and not v["connected"]:
            _check(w.policy == "bounded_local" and budget > 0)
            budget -= 1
    end = w.events[-1]["kind"]
    _check(mark + 1 + int(end == "result") == len(w.events) and w.budget == budget)
    if end == "result":
        _check(w.decision == "done" and w.events[-1]["at_ms"] == at)
    elif end == "released":
        _check(w.decision in ("release", "released"))
    else:
        _check(len(w.values) < len(w.cards) and w.decision == (decisions[-1]["decision"] if decisions else "wait"))
    return w


def load_workers(data: dict, *, precheck=None) -> dict[str, Worker]:
    slots = _restore(data, "card-workers-v1", lambda row: _worker(row, precheck))
    _check(len({w.node for w in slots.values()}) == len({w.policy for w in slots.values()}) == 1)
    if "blue" in slots and slots["blue"].epoch == 2:
        _check("green" in slots and slots["green"].events[-1]["kind"] == "result")
    return slots


def dump_ground(ledgers: dict[str, Ground]) -> dict:
    units = {}
    for unit, g in ledgers.items():
        row = deepcopy({k: v for k, v in vars(g).items() if k not in ("current", "streams")})
        row["current"] = _stream(g.current.node, g.current.epoch)
        row["streams"] = {}
        for name, s in g.streams.items():
            saved = asdict(s)
            saved["pending"] = list(saved["pending"].values())  # Keep seq an integer across JSON.
            row["streams"][name] = saved
        units[unit] = row
    return {"schema": "card-ground-v1", "units": units}


def _load_stream(row, node, epoch, checkpoint, cards, conflicts):
    _check(row.keys() == {f.name for f in fields(Stream)})
    _check(row["node"] == node and _nat(row["epoch"]) and row["epoch"] == epoch)
    _check(compact_digest(row["checkpoint"]) == compact_digest(checkpoint))
    s = Stream(node, epoch, checkpoint.copy())
    for event in _rows(row["log"], len(cards) + 2):
        _append(s, event, cards)
    for event in _rows(row["pending"], len(cards) + 2):
        _event(event, s, cards)
        seq = event["seq"]
        _check(seq > len(s.log) + 1 and seq not in s.pending)
        s.pending[seq] = event
    s.last_contact, s.seal, s.sealed_at = row["last_contact"], row["seal"], row["sealed_at"]
    _check(s.last_contact is None or _nat(s.last_contact))
    for event in [*s.log, *s.pending.values()]:
        _check(s.last_contact is not None and event["at_ms"] <= s.last_contact)
    if s.seal is None:
        _check(s.sealed_at is None)
    else:
        _check(_nat(s.sealed_at) and s.sealed_at <= s.last_contact)
        _check(s.seal.keys() == {"head", "digest"} and isinstance(s.seal["digest"], str))
        _check(_nat(s.seal["head"]) and 1 <= s.seal["head"] <= len(cards) + 2)
        if not conflicts and s.seal["head"] <= len(s.log):
            _check(s.seal == _seal(s.log[:s.seal["head"]]))
    return s


def _receipts(g):
    # A checkpoint cannot advance a contiguous prefix merely by moving a cursor.
    # All restored log and pending rows must also have been received by G.
    accepted = {(s.node, r["seq"]): r for s in g.streams.values() for r in [*s.log, *s.pending.values()]}
    first, repeats, last = {}, 0, 0
    for packet in g.received:
        seen = packet["seen_ms"]
        row = {k: v for k, v in packet.items() if k != "seen_ms"}
        stream = g.streams[_stream(row["node"], row["owner_epoch"])]
        _event(row, stream, g.cards)
        _check(_nat(seen) and last <= seen and row["at_ms"] <= seen)
        _check(stream.epoch == 1 or row["at_ms"] > g.grants[0]["at_ms"])
        last = seen
        key = row["node"], row["seq"]
        if row != accepted.get(key):
            _check(g.conflicts)
        elif key in first:
            repeats += 1
        else:
            first[key] = seen
    _check(first.keys() == accepted.keys() and repeats == g.duplicates)
    if g.proposals:
        _check(all(t <= g.proposals[0]["at_ms"] for (node, _), t in first.items() if node == "A"))
    if g.terminal_sealed_ms is not None:
        _check(max(first.values()) <= g.terminal_sealed_ms)


def _ground(row):
    g = Ground(row["unit_id"], row["key"], row["cards"])
    _check(row.keys() == vars(g).keys() and _nat(row["duplicates"]))
    g.duplicates = row["duplicates"]
    g.received, g.conflicts = _rows(row["received"]), _rows(row["conflicts"])
    g.proposals, g.grants = _rows(row["proposals"], 1), _rows(row["grants"], 1)
    streams = row["streams"]
    old = g.current
    name = _stream(old.node, 1)
    old = g.streams[name] = _load_stream(streams[name], old.node, 1, [], g.cards, g.conflicts)
    if g.proposals or g.grants:
        _check(g.unit_id == "blue" and g.proposals and old.aligned() and old.log[-1]["kind"] == "released")
        release, proposal = old.log[-1], g.proposals[0]
        _check(_nat(proposal["at_ms"]) and proposal["at_ms"] >= release["at_ms"])
        _check(compact_digest(proposal) == compact_digest(dict(at_ms=proposal["at_ms"], from_node="A",
               to_node="B", release_seq=release["seq"], reason="sealed_release")))
        if g.grants:
            grant = g.grants[0]
            _check(_nat(grant["at_ms"]) and grant["at_ms"] >= proposal["at_ms"])
            _check(compact_digest(grant) == compact_digest(dict(at_ms=grant["at_ms"], from_node="A", to_node="B",
                   owner_epoch=2, release_seq=release["seq"], completed=release["completed"], values=release["values"])))
            name = _stream("B", 2)
            g.streams[name] = _load_stream(streams[name], "B", 2, release["values"], g.cards, g.conflicts)
    _check(row["current"] == name and streams.keys() == g.streams.keys())
    g.current = g.streams[name]
    g.terminal_sealed_ms = row["terminal_sealed_ms"]
    if g.terminal_sealed_ms is not None:
        _check(_nat(g.terminal_sealed_ms) and g.current.log and g.current.log[-1]["kind"] == "result")
        _check(g.terminal_sealed_ms >= g.current.log[-1]["at_ms"])
    elif not g.conflicts:
        _check(not g.current.aligned() or g.current.log[-1]["kind"] != "result")
    _receipts(g)
    return g


def load_ground(data: dict) -> dict[str, Ground]:
    return _restore(data, "card-ground-v1", _ground)
