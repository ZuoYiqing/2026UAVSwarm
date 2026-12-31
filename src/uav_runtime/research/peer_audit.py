"""Offline cross-check of the peer card trial, using four separate journals."""
from __future__ import annotations

from pathlib import Path

from . import peer_protocol as p
from .catalog import compact_digest
from .peer_protocol import require
from .process_store import read_journal
from .safe_json import decode_object


def _lifetimes(trial, logs, start, end):
    case = trial["spec"]["case"]
    procs = trial["processes"]
    require(len(set(x["boot_id"] for x in procs)) == len(procs)
            and {x["node"] for x in procs} == set(logs) and 0 <= start < end, "bad_lifetimes")
    for n, rows in logs.items():
        lives = [x for x in procs if x["node"] == n]
        crash = case == "restart" and n in ("A", "B")
        require(len(lives) == (2 if n == "G" or crash else 1)
                and lives[-1]["exit_code"] == 0
                and [x["boot_id"] for x in lives] == [r["boot_id"] for r in rows if r["kind"] == "boot"],
                "unexpected_boots")
        for life in lives:
            group = [r for r in rows if r["boot_id"] == life["boot_id"]]
            require(group[0]["kind"] == "boot" and all(
                r["pid"] == life["pid"] and life["started_ms"] <= r["at_ms"] <= life["exited_ms"]
                for r in group), "process_mismatch")
        require(all(r["boot_id"] in {x["boot_id"] for x in lives} for r in rows), "unknown_boot")
        if n == "G":
            old = [r for r in rows if r["boot_id"] == lives[0]["boot_id"]]
            require(lives[0]["exit_code"] in (-15, 1)
                    and start == lives[0]["exited_ms"] and end == lives[1]["started_ms"]
                    and old[-1]["sha256"] == trial["frozen_head"]
                    and old[-1]["state"]["started"] and not old[-1]["state"]["verified"],
                    "ground_outage_unproven")
        elif crash:
            old = [r for r in rows if r["boot_id"] == lives[0]["boot_id"]]
            require(start <= lives[0]["exited_ms"] <= lives[1]["started_ms"] < end
                    and lives[0]["exit_code"] == (74 if n == "A" else 75)
                    and old[-1]["kind"] == ("release" if n == "A" else "accept"), "fault_not_observed")


def _ground(spec, logs):
    state, receipts = None, {}
    for row in logs["G"]:
        record = row["state"]["record"]
        if row["kind"] == "boot":
            state = p.ground(state)
        else:
            node = record["source"]
            packet = record["packet"]
            require(row["kind"] == "receive" and node == packet["node"]
                    and any(x["boot_id"] == record["sender"] and x["at_ms"] <= row["at_ms"]
                            and x["state"]["work"] == packet["events"] for x in logs[node]),
                    "no_source_for_report")
            status = p.ingest(spec, state, packet)
            require(status == record["status"] and status not in ("conflict", "stale"), "bad_receipt")
            receipts[row["sha256"]] = row
        require(compact_digest(dict(state, record=record)) == compact_digest(row["state"]),
                "collector_replay_mismatch")
    return state, receipts


def _station(spec, n, rows, receipts):
    local = p.local_spec(spec, n)
    events, bids, sent = [], {}, []
    contact = change = promise = None
    ack = active = False
    previous_at = contact_seq = 0
    for row in rows:
        kind, s, at = row["kind"], row["state"], row["at_ms"]
        record = s["record"]
        if kind == "contact":
            receipt = record["receipt"]
            g = receipts[receipt["head"]]
            source = g["state"]["record"]
            require(previous_at <= g["at_ms"] == receipt["at"] <= at and source["source"] == n
                    and contact_seq < g["seq"] == receipt["seq"]
                    and receipt["started"] is (len(g["state"]["fresh"]) == 3)
                    and source["sender"] == row["boot_id"] and source["packet"]["events"] == events
                    and source["status"] == receipt["status"], "unmatched_contact")
            contact = receipt["at"]
            active = active or receipt["started"]
            contact_seq = g["seq"]
        if kind in ("sort", "release", "accept"):
            event = s["work"][-1]
            require(event["kind"] == kind and event["boot"] == row["boot_id"]
                    and previous_at <= event["at"] <= at and contact is not None
                    and active, "event_not_local")
            if kind == "sort":
                require(event["last_contact"] == contact, "invented_credit")
            else:
                change = event["deal"]
                if kind == "accept":
                    p.accept(local, n, change, promise, None, event["at"])
            events.append(event)
        if kind == "bid":
            reply, question = record["reply"], record["offer"]
            promise = p.bid(local, n, row["boot_id"], reply["at"], question,
                            len(events) == p.LENGTH[p.PRIMARY[n]])
            require(promise == reply and previous_at <= reply["at"] <= at, "invalid_promise")
            bids[compact_digest(promise)] = at
        if kind == "send":
            require(n == "A" and change and not ack
                    and record["transfer_id"] == compact_digest(change), "unsealed_send")
            sent.append(row)
        if kind == "ack":
            require(sent and record["reply"]["accepted_id"] == compact_digest(change), "bad_ack")
            ack = True
        require(compact_digest(s["work"]) == compact_digest(events) and s["last_contact"] == contact
                and s["contact_seq"] == contact_seq and s["active"] is active
                and s["promise"] == promise and s["ack"] is ack
                and s["released"] == (change if n == "A" else None)
                and s["accepted"] == (change if n != "A" else None), "local_history_mismatch")
        previous_at = at
    packet = p.report(spec, n, events)
    p.validate_report(spec, packet)
    return packet, bids, sent


def _handoff(spec, logs, bids, sent, start, end):
    def only(n, kind):
        matches = [r for r in logs[n] if r["kind"] == kind]
        require(len(matches) == 1, "expected_one_" + kind)
        return matches[0]

    release = only("A", "release")
    deal = release["state"]["released"]
    dest = deal["successor"]
    accept, ack = only(dest, "accept"), only("A", "ack")
    offer = deal["offer"]
    ask = [r for r in logs["A"] if r["kind"] == "ask" and r["state"]["record"]["offer"] == offer]
    require(len(ask) == 1 and ask[0]["boot_id"] == offer["boot"]
            and start <= offer["at"] <= ask[0]["at_ms"], "missing_solicitation")
    for node, answer in deal["bids"].items():
        require(ask[0]["at_ms"] <= answer["at"] <= bids[node][compact_digest(answer)] <= deal["released_ms"],
                "unbacked_bid")
    require(sent and release["at_ms"] <= sent[0]["at_ms"] <= accept["at_ms"]
            and accept["at_ms"] <= ack["at_ms"] <= end
            and accept["state"]["accepted"] == deal
            and any(s["boot_id"] == accept["state"]["record"]["sender"]
                    and s["at_ms"] <= accept["at_ms"] for s in sent), "unpaired_delivery")
    extra = [r for r in logs[dest] if r["kind"] == "sort"
             and r["state"]["work"][-1]["view"]["owner_epoch"] == 2]
    require(extra and accept["at_ms"] <= extra[0]["at_ms"] <= extra[-1]["at_ms"] <= end
            and all(not r["state"]["work"][-1]["view"]["connected"] for r in extra),
            "successor_work_not_offline")
    duplicates = [r for r in logs[dest] if r["kind"] == "duplicate"]
    receipt = ack["state"]["record"]["reply"]
    require(any(r["sha256"] == receipt["head"] and (r["kind"] == "duplicate") is receipt["duplicate"]
                and sent[-1]["at_ms"] <= r["at_ms"] <= ack["at_ms"]
                and r["state"]["record"]["sender"] == sent[-1]["boot_id"]
                for r in [accept, *duplicates]), "missing_receipt_commit")
    if spec["case"] == "restart":
        require(len(sent) >= 2 and duplicates and ack["state"]["record"]["reply"]["duplicate"]
                and accept["boot_id"] != extra[0]["boot_id"] and release["boot_id"] != sent[0]["boot_id"],
                "restart_not_exercised")
    return dict(successor=dest, checkpoint=len(offer["checkpoint"]), successor_cards=len(extra),
                bids={n: b["available"] for n, b in deal["bids"].items()},
                release_ms=release["at_ms"], accept_ms=accept["at_ms"], ack_ms=ack["at_ms"],
                last_sort_ms=extra[-1]["at_ms"], sends=len(sent), duplicate_deliveries=len(duplicates))


def _review(root):
    trial = decode_object((root / "trial.json").read_bytes(), research_only=True)
    spec = trial["spec"]
    case = spec["case"]
    expected = dict(p.make_spec(case), run_id=spec["run_id"], stores=spec["stores"])
    require(trial["execution_authorized"] is False and compact_digest(spec) == compact_digest(expected)
            and set(spec["stores"]) == set("ABCG") and len(set(spec["stores"].values())) == 4,
            "bad_trial_spec")
    logs = {n: read_journal(root / n / "journal.db", p.binding(spec, n)) for n in "ABCG"}
    start, end = trial["dark_ms"]
    _lifetimes(trial, logs, start, end)
    # Early probes ended on local quiescence; never report those as fixed-window.
    window = trial.get("window_ms")
    if window is not None:
        require(window == 8000 and start + window <= end, "incomplete_window")
    cutoff = start + window if window is not None else end
    state, receipts = _ground(spec, logs)
    local, offline, bids, sends = {}, {}, {}, {}
    for n in p.PRIMARY:
        local[n], bids[n], sends[n] = _station(spec, n, logs[n], receipts)
        # A reply already committed by G can arrive at the same coarse clock
        # tick as wait(). It cannot refresh contact beyond that old commit.
        rows = [r for r in logs[n] if start < r["at_ms"] < cutoff]
        require(all(r["state"]["last_contact"] <= start for r in rows)
                and any(r["kind"] == "sort" and r["state"]["work"][-1]["at"] > start
                        and not r["state"]["work"][-1]["view"]["connected"]
                        for r in rows), "no_independent_work")
        offline[n] = p.report(spec, n, rows[-1]["state"]["work"])
    completed = p.reconcile(spec, offline)
    require(state["aligned"] and state["verified"] == p.reconcile(spec, local)
            and compact_digest(state["reports"]) == compact_digest(local), "unreconciled_sources")
    handoff = dict(successor=None)
    if case in ("baseline", "no-bid"):
        blocked = "wait" if case == "baseline" else "no_capacity"
        require(completed == ["green", "red"] and not sends["A"]
                and not p.validate_report(spec, local["A"])["deal"]
                and any(r["kind"] == blocked and start < r["at_ms"] < cutoff for r in logs["A"]),
                "bad_control")
        if case == "no-bid":
            for row in logs["A"]:
                if row["kind"] == blocked:
                    record = row["state"]["record"]
                    decided = record.get("decision_ms", row["at_ms"])
                    require(start < decided <= row["at_ms"] < cutoff
                            and all(bids[n][compact_digest(b)] <= decided for n, b in record["bids"].items())
                            and p.choose(spec, record["offer"], record["bids"], decided) is None,
                            "false_decline")
    else:
        handoff = _handoff(spec, logs, bids, sends["A"], start + 1, cutoff - 1)
        require(len(completed) == 3 and handoff["successor"] == ("C" if case == "peer-c" else "B"),
                "wrong_or_incomplete_handoff")
    sorted_cards = sum(r["kind"] == "sort" for n in p.PRIMARY for r in logs[n])
    require(sorted_cards == sum(p.LENGTH.values()), "duplicate_or_missing_work")
    aligned_at = next(r["at_ms"] for r in logs["G"] if r["state"]["aligned"])
    return dict(schema=p.SCHEMA, run_id=spec["run_id"], case=case, passed=True,
                live=False, execution_authorized=False, dark_ms=[start, end],
                window_ms=window, offline_completed=len(completed), ground_verified_before_exit=0,
                cumulative_cards_by_cutoff={
                    n: sum(e["kind"] == "sort" for e in offline[n]["events"]) for n in offline},
                disconnected_sorts={n: sum(e["kind"] == "sort" and e["at"] > start
                                            and not e["view"]["connected"]
                                            for e in offline[n]["events"]) for n in offline},
                verified=len(state["verified"]), aligned_ms=aligned_at,
                sorted_cards=sorted_cards, heads={n: rows[-1]["sha256"] for n, rows in logs.items()},
                **handoff)


def review(root: Path):
    try:
        return _review(root)
    except (TypeError, KeyError, IndexError, AttributeError) as exc:
        raise ValueError("invalid_peer_evidence") from exc
