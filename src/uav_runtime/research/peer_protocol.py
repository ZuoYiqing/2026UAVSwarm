"""Direct handoff of one fictional card batch. No ground-issued reassignment.

A single cooperating writer owns each durable store. A reservation is not
ownership. A release is irrevocable even if its delivery is never acknowledged.
"""
from __future__ import annotations

from uuid import uuid4

from ._vendor_card_decision_v1 import decide
from .catalog import compact_digest
from .lab_protocol import FRESH_MS, OWNERS

SCHEMA = "card-peers-v1"
PRIMARY = {node: unit for unit, node in OWNERS.items()}
# Identical initial assignments; the second offer can actually win.
CAPACITIES = {"peer-b": (12, 10), "peer-c": (10, 12), "restart": (12, 10),
              "no-bid": (1, 0), "baseline": (12, 10)}
LENGTH = {"blue": 12, "green": 6, "red": 8}


class Refused(ValueError):
    """An invalid card transition, distinct from a journal failure."""


def require(ok, reason):
    if not ok:
        raise Refused(reason)


def make_spec(case):
    b, c = CAPACITIES[case]
    return dict(schema=SCHEMA, case=case, run_id=uuid4().hex,
                stores={n: uuid4().hex for n in "ABCG"}, capacities={"B": b, "C": c},
                negotiate=case != "baseline", execution_authorized=False, live=False)


def local_spec(spec, node):
    # No fault calendar, winner, ground state or rivals' capacity in a worker.
    if node == "G":
        return spec
    return dict({k: spec[k] for k in ("schema", "run_id", "stores", "negotiate",
                                      "execution_authorized", "live")},
                capacities={node: spec["capacities"].get(node, 0)})


def binding(spec, node):
    return dict(local_spec(spec, node), node=node, store_id=spec["stores"][node])


def key(spec, unit="blue"):
    return compact_digest([SCHEMA, spec["run_id"], "sort-cards", 1, unit])


def value(unit, index):
    return ((17 + 7 * index + ord(OWNERS[unit])) % 41) % 3


def offer(spec, boot, at, checkpoint):
    require(spec["negotiate"] and 0 < len(checkpoint) < LENGTH["blue"], "invalid_offer")
    return dict(run_id=spec["run_id"], key=key(spec), epoch=1, from_store=spec["stores"]["A"],
                boot=boot, at=at, checkpoint=checkpoint, nonce=uuid4().hex)


def check_offer(spec, question, at):
    prefix = question["checkpoint"]
    require(spec["negotiate"] and question["run_id"] == spec["run_id"]
            and question["key"] == key(spec) and type(question["epoch"]) is int
            and question["epoch"] == 1 and question["from_store"] == spec["stores"]["A"]
            and type(question["at"]) is int and 0 <= question["at"] <= at <= question["at"] + 1600
            and isinstance(prefix, list) and 0 < len(prefix) < LENGTH["blue"]
            and all(type(x) is int and x == value("blue", i) for i, x in enumerate(prefix)),
            "invalid_or_expired_offer")


def bid(spec, node, boot, at, question, finished):
    check_offer(spec, question, at)
    require(node in ("B", "C"), "invalid_bidder")
    return dict(node=node, boot=boot, store=spec["stores"][node], at=at,
                home_key=key(spec, PRIMARY[node]), finished=finished,
                available=spec["capacities"][node] if finished else 0,
                offer_id=compact_digest(question))


def choose(spec, question, bids, now):
    """Solicit both known peers. Silence is not a negative bid or permission."""
    check_offer(spec, question, now)
    require(set(bids) == {"B", "C"}, "incomplete_bids")
    candidates = []
    for node, reply in bids.items():
        require(reply["node"] == node and reply["store"] == spec["stores"][node]
                and reply["home_key"] == key(spec, PRIMARY[node])
                and reply["offer_id"] == compact_digest(question)
                and type(reply["at"]) is int and question["at"] <= reply["at"] <= now
                and now - reply["at"] <= 400 and type(reply["available"]) is int
                and 0 <= reply["available"] <= LENGTH["blue"] and reply["finished"] is True,
                "stale_or_unready_bid")
        if reply["available"] >= LENGTH["blue"] - len(question["checkpoint"]):
            candidates.append((-reply["available"], node))
    return min(candidates)[1] if candidates else None


def release(spec, question, bids, now):
    node = choose(spec, question, bids, now)
    require(node is not None, "no_capacity")
    return dict(offer=question, bids=bids, successor=node, epoch=2, released_ms=now)


def check_release(spec, deal):
    at = deal["released_ms"]
    require(type(at) is int and type(deal["epoch"]) is int and deal["epoch"] == 2
            and choose(spec, deal["offer"], deal["bids"], at) == deal["successor"]
            and deal["successor"] in ("B", "C"), "invalid_release")


def accept(spec, node, deal, promised, existing, now):
    """Redeem a durable bid, not a live lease. Freshness applies at release."""
    check_release(spec, deal)
    require(deal["successor"] == node and deal["released_ms"] <= now
            and compact_digest(deal["bids"][node]) == compact_digest(promised)
            and promised["available"] == spec["capacities"][node], "unpromised_transfer")
    if existing is not None:
        require(compact_digest(existing) == compact_digest(deal), "conflicting_transfer")
        return False
    return True


def report(spec, node, events):
    return dict(node=node, store=spec["stores"][node], run_id=spec["run_id"],
                seal={"count": len(events), "digest": compact_digest(events)}, events=list(events))


def validate_report(spec, packet):
    node, events = packet["node"], packet["events"]
    require(node in PRIMARY and isinstance(events, list)
            and compact_digest(packet) == compact_digest(report(spec, node, events)),
            "source_or_seal_mismatch")
    home, extra, change, last = PRIMARY[node], 0, None, -1
    count = spent = 0
    for event in events:
        at = event["at"]
        require(type(at) is int and at >= 0 and at >= last,
                "time_regression")
        last = at
        require(isinstance(event["boot"], str) and bool(event["boot"]), "missing_process")
        if event["kind"] != "sort":
            require(change is None and spec["negotiate"], "unexpected_change")
            change = event["deal"]
            check_release(spec, change)
            if node == "A":
                require(event["kind"] == "release" and change["released_ms"] == at
                        and event["boot"] == change["offer"]["boot"] and spent == 2
                        and len(change["offer"]["checkpoint"]) == count, "release_mismatch")
            else:
                require(event["kind"] == "accept" and count == LENGTH[home]
                        and node == change["successor"] and at >= change["released_ms"],
                        "accept_mismatch")
            continue
        require(change is None or node != "A", "sealed_source_work")
        if change:
            unit, epoch = "blue", 2
            index = len(change["offer"]["checkpoint"]) + extra
            budget = spec["capacities"][node] - extra
            extra += 1
        else:
            unit, epoch, index = home, 1, count
            budget = (2 if node == "A" else LENGTH[home]) - spent
            count += 1
        contact = event["last_contact"]
        require(type(contact) is int and 0 <= contact <= at, "invalid_contact")
        view = dict(node=node, unit_id=unit, owner_epoch=epoch, completed=index,
                    total=LENGTH[unit], local_ready=True, offline_budget=budget,
                    connected=at - contact <= FRESH_MS, policy="bounded_local")
        require(index < LENGTH[unit] and decide(view) == "work"
                and compact_digest(event["view"]) == compact_digest(view)
                and type(event["value"]) is int and event["value"] == value(unit, index),
                "invalid_work_or_credit")
        if not view["connected"] and not change:
            spent += 1
    return dict(count=count, extra=extra, spent=spent, deal=change)


def reconcile(spec, reports):
    """Recalculate every card, joining both sides irrespective of arrival order."""
    ledgers = {}
    for node, packet in reports.items():
        require(node == packet["node"], "wrong_source")
        ledgers[node] = validate_report(spec, packet)
    verified = [PRIMARY[n] for n in PRIMARY
                if n in ledgers and ledgers[n]["count"] == LENGTH[PRIMARY[n]]]
    claimed = [n for n in ledgers if n != "A" and ledgers[n]["deal"]]
    require(len(claimed) <= 1, "multiple_successors")
    released = ledgers.get("A", {}).get("deal")
    deal = released or (ledgers[claimed[0]]["deal"] if claimed else None)
    if deal:
        for n, answer in deal["bids"].items():
            require(answer["available"] == spec["capacities"][n], "wrong_bid_capacity")
        if "A" in ledgers:
            count = ledgers["A"]["count"]
            require(count <= len(deal["offer"]["checkpoint"]), "owner_overrun")
    if released and claimed:
        receiver = ledgers[claimed[0]]
        require(compact_digest(released) == compact_digest(receiver["deal"]), "forked_handoff")
        if ledgers["A"]["count"] + receiver["extra"] == LENGTH["blue"]:
            verified.append("blue")
    return sorted(verified)


def ground(previous=None):
    """G retains durable reports, but needs fresh source heads after restart."""
    return dict(reports=previous["reports"] if previous else {}, fresh=[],
                conflicts=previous["conflicts"] if previous else [], started=False,
                verified=[], aligned=False)


def ingest(spec, state, packet):
    """A stale prefix cannot overwrite the head or re-attest it after reboot."""
    try:
        node = packet["node"]
        validate_report(spec, packet)
        old = state["reports"].get(node, {}).get("events", [])
        new = packet["events"]
        overlap = min(len(old), len(new))
        require(compact_digest(old[:overlap]) == compact_digest(new[:overlap]), "history_conflict")
        if len(new) < len(old):
            return "stale"
        reports = {**state["reports"], node: packet}
        verified = reconcile(spec, reports)
    except (KeyError, TypeError, ValueError, IndexError) as exc:
        state["conflicts"].append(str(exc))
        state.update(aligned=False, verified=[])
        return "conflict"
    state["reports"] = reports
    if node not in state["fresh"]:
        state["fresh"].append(node)
    state["started"] = all(reports.get(n, {}).get("events") for n in PRIMARY)
    if not state["conflicts"]:
        state["verified"] = verified
        state["aligned"] = len(verified) == 3 and set(state["fresh"]) == set(PRIMARY)
    return "duplicate" if old == new else "updated"
