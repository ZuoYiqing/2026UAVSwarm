"""Independent offline audit of same-host color-card processes; no network or control."""
from __future__ import annotations

from pathlib import Path
import re

from .catalog import compact_digest
from . import process_gate as pg
from .lab_protocol import OWNERS, FRESH_MS
from .lab_score import score_unit
from .process_actor import GRANT_CRASH, PRIMARY, PROTOCOL, STEP_MS
from .process_memory import load_ground, load_workers
from .process_store import read_journal
from .safe_json import decode_object


def _require(ok, reason):
    if not ok:
        raise ValueError(reason)


def _nat(n):
    return type(n) is int and n >= 0


def _id(value):
    return isinstance(value, str) and re.fullmatch("[0-9a-f]{32}", value)


def _same(a, b):
    # Reject bool/int substitutions and mutations of nested historical values.
    return compact_digest(a) == compact_digest(b)


def _bindings(t):
    case, run, origin = t["case"], t["run_id"], t["origin_ns"]
    schema = pg.SCHEMA if case in pg.CASES else PROTOCOL
    _require(t["schema"] == schema and t["mode"] == "isolated_processes"
             and _id(run) and _nat(origin) and t["driver_completed"] is True
             and t["live"] is t["execution_authorized"] is False
             and case in ("continue", "handoff", "pause", "restart", *pg.CASES), "invalid_trial")
    stores = {n: b["store_id"] for n, b in t["bindings"].items()}
    _require(stores.keys() == {*PRIMARY, "G"} and all(map(_id, stores.values()))
             and len(set(stores.values())) == 4, "invalid_store_identity")
    tasks = {u: {"key": compact_digest([PROTOCOL, run, "sort-cards", 1, u]),
                 "cards": [(17 + 7*i + ord(OWNERS[u])) % 41 for i in range(total)]}
             for u, total in (("blue", 12), ("green", 6), ("red", 8))}
    for n, store in stores.items():
        allowed = tasks if n == "G" else ("green", "blue") if n == "B" else (PRIMARY[n],)
        expected = dict(schema=schema, run_id=run, origin_ns=origin, node=n, store_id=store,
                        tasks={u: tasks[u] for u in allowed}, live=False, execution_authorized=False)
        if n == "G":
            expected.update(peers={p: stores[p] for p in PRIMARY})
        else:
            expected.update(ground_store=stores["G"], policy="pause_on_loss" if case == "pause" else "bounded_local",
                            budget=2 if n == "A" and case == "restart" else len(tasks[PRIMARY[n]]["cards"]),
                            release_after=4 if n == "A" and case == "handoff" else None)
        if schema == pg.SCHEMA:
            expected.update(blue_key=tasks["blue"]["key"], green_key=tasks["green"]["key"],
                            precheck=case != "gate-baseline")
            if n == "A":
                expected.update(budget=2, slip_ms=0 if case == "gate-dark" else 3400)
        _require(_same(expected, t["bindings"][n]), "invalid_provisioning")


def _lifetimes(t, logs):
    processes, case, outage = t["processes"], t["case"], t["outage"]
    # Process order and intentional crash points are fixed by the experiment,
    # not inferred from whichever journals happen to be present.
    order, crashes = {
        "continue": ("GABCG", {}),
        "pause": ("GABCG", {}),
        "restart": ("GABCAG", {}),
        "handoff": ("GABCGG", {("G", 1): GRANT_CRASH}),
        "gate-normal": ("GABC", {}),
        "gate-baseline": ("GABC", {}),
        "gate-dark": ("GABCG", {}),
        "gate-cancel": ("GABCA", {("A", 0): 75}),
        "gate-restart": ("GABCAGGB", {("A", 0): 76, ("G", 1): GRANT_CRASH, ("B", 0): 77}),
    }[case]
    _require([p["node"] for p in processes] == list(order), "missing_process")
    _require(len({p["pid"] for p in processes}) == len(order)
             and len({p["boot_id"] for p in processes}) == len(order), "process_identity_reused")
    lives = {n: [p for p in processes if p["node"] == n] for n in logs}
    endings = {}
    for n, boots in lives.items():
        rows = logs[n]
        by_boot = {p["boot_id"]: p for p in boots}
        last = None
        seen = []
        for i, p in enumerate(boots):
            _require(_id(p["boot_id"]) and _nat(p["pid"]) and p["pid"] > 0
                     and _nat(p["started_ms"]) and _nat(p["exited_ms"]) and p["started_ms"] < p["exited_ms"]
                     and (i == 0 or boots[i-1]["exited_ms"] <= p["started_ms"]), "bad_process_lifetime")
            codes = (crashes[n, i],) if (n, i) in crashes else (1, -15)
            _require(type(p["returncode"]) is int and p["returncode"] in codes, "wrong_exit_code")
        for row in rows:
            p = by_boot[row["boot_id"]]
            _require(row["pid"] == p["pid"] and p["started_ms"] <= row["at_ms"] <= p["exited_ms"],
                     "journal_lifetime_mismatch")
            new = last is None or row["boot_id"] != last["boot_id"]
            _require(new == (row["kind"] == "boot"), "unexpected_boot_record")
            if new:
                seen.append(row["boot_id"])
                if last:
                    endings[last["boot_id"]] = last
                    for k in (("memory",) if n == "G" else ("memory", "active", "next_step")):
                        _require(_same(last["state"][k], row["state"][k]), "recovery_changed_checkpoint")
            last = row
        _require(seen == list(by_boot), "boot_history_missing")
    if case.startswith("gate-"):
        _require(all(a["started_ms"] <= b["started_ms"] for a, b in zip(processes, processes[1:])),
                 "process_order_mismatch")
    if len(lives["G"]) == 1:
        _require(outage == {}, "unexpected_outage")
        if case == "gate-cancel":
            _require(endings[lives["A"][0]["boot_id"]]["kind"] == "contact"
                     and lives["A"][1]["started_ms"] <= lives["G"][0]["exited_ms"],
                     "wrong_confirmation_crash")
        return lives
    start, stop = outage["after_exit_ms"], outage["before_start_ms"]
    _require(_nat(start) and _nat(stop) and start < stop and outage["unchanged"] is True,
             "invalid_outage")
    first, second = lives["G"][:2]
    old = endings[first["boot_id"]]
    _require(first["exited_ms"] <= start < stop <= second["started_ms"]
             and all(lives[n][0]["started_ms"] < start < stop < lives[n][-1]["exited_ms"] for n in PRIMARY)
             and _nat(outage["ground_seq"]) and old["seq"] == outage["ground_seq"]
             and old["sha256"] == outage["ground_head"], "outage_anchor_mismatch")
    if case == "restart":
        a1, a2 = lives["A"]
        _require(start < a1["exited_ms"] <= a2["started_ms"] < stop, "restart_outside_outage")
        boot = next(r for r in logs["A"] if r["boot_id"] == a2["boot_id"])
        _require(boot["state"]["memory"]["units"]["blue"]["budget"] == 1, "restart_budget_mismatch")
    elif case == "gate-restart":
        a1, a2 = lives["A"]
        third = lives["G"][2]
        restart = next(r for r in logs["A"] if r["boot_id"] == a2["boot_id"])
        release = endings[a1["boot_id"]]
        grant = endings[second["boot_id"]]
        accept = endings[lives["B"][0]["boot_id"]]
        source = release["state"]["memory"]["units"]["blue"]
        target = accept["state"]["memory"]["units"]["blue"]
        _require(a1["exited_ms"] <= first["exited_ms"] <= start <= a2["started_ms"]
                 and start <= restart["at_ms"] < stop and stop - start >= 900
                 and release["kind"] == "decision" and source["events"][-1]["kind"] == "released"
                 and not any(e["kind"] == "released" for e in old["state"]["memory"]["units"]["blue"]["received"]),
                 "release_restart_mismatch")
        _require(grant["kind"] == "grant" and third["started_ms"] <= accept["at_ms"] <= third["exited_ms"]
                 and accept["kind"] == "contact" and accept["state"]["peer_boot"] == third["boot_id"]
                 and target["epoch"] == 2 and len(target["events"]) == 1
                 and target["events"][0]["kind"] == "accepted" and not target["decisions"]
                 and _same(target["values"], source["values"]), "accept_restart_mismatch")
    return lives


def _ground(t, logs, lives):
    replies, fresh = {}, set()
    published, previous = None, None
    gate = None
    deliveries = set()
    for i, r in enumerate(logs["G"]):
        st, now, boot = r["state"], r["at_ms"], r["boot_id"]
        ledgers = load_ground(st["memory"])
        _require(ledgers.keys() == OWNERS.keys() and r["kind"] in ("boot", "receive", "grant"), "ground_state")
        if r["kind"] == "boot":
            fresh.clear()
            if t["schema"] == pg.SCHEMA:
                gate = pg.Gate(t["bindings"]["G"], boot)
                _require(st["gate"] == {}, "restored_pending_enquiry")
        else:
            peer, source = st["peer"], st["peer_boot"]
            _require(peer in PRIMARY and any(p["boot_id"] == source and p["started_ms"] <= now
                     for p in lives[peer]), "unknown_source_boot")
            fresh.add(peer)
            replies.setdefault((peer, source, boot), []).append((r, ledgers))
            if gate:
                record = st["transit"]
                tick, note = record["at_ms"], record["uplink"]
                _require(_nat(tick) and logs["G"][i-1]["at_ms"] <= tick <= now, "bad_transit_time")
                if note is not None:
                    phase = {"A": "offer", "B": "ready"}[peer]
                    _require(phase not in deliveries and pg.valid(note, phase, gate.keys, tick)
                             and note["g_boot"] == boot and any(
                                 q["kind"] == "outbox" and q["at_ms"] <= tick and q["boot_id"] == source
                                 and _same(q["state"]["gate"][phase], note) for q in logs[peer]),
                             "missing_source_message")
                    deliveries.add(phase)
                expected = gate.route(peer, source, note, ledgers, tick)
                _require(_same(expected, record["downlink"]) and _same(st["gate"], gate.state),
                         "ground_precheck_mismatch")
        for u, g in ledgers.items():
            _require(not g.conflicts and _same(dict(key=g.key, cards=g.cards), t["bindings"]["G"]["tasks"][u]),
                     "ground_conflict_or_wrong_task")
            if not previous:
                _require(not g.received and not g.grants and not g.proposals and g.current.last_contact is None,
                         "dirty_ground_boot")
            else:
                prev = previous[u]
                _require(_same(prev.received, g.received[:len(prev.received)])
                         and _same(prev.grants, g.grants[:len(prev.grants)])
                         and _same(prev.proposals, g.proposals[:len(prev.proposals)])
                         and (prev.terminal_sealed_ms is None or prev.terminal_sealed_ms == g.terminal_sealed_ms),
                         "ground_history_rewritten")
                if g.terminal_sealed_ms is not None and prev.terminal_sealed_ms is None:
                    _require(logs["G"][i-1]["at_ms"] <= g.terminal_sealed_ms <= now and g.current.aligned(),
                             "terminal_seal_time_mismatch")
                for row in g.received[len(prev.received):]:
                    _require(row["node"] == st["peer"] and logs["G"][i-1]["at_ms"] <= row["seen_ms"] <= now,
                             "receipt_wrong_source")
                    submitted = any(record["boot_id"] == st["peer_boot"] and record["at_ms"] <= row["seen_ms"]
                                    and len(record["state"]["memory"]["units"].get(u, {}).get("events", [])) >= row["seq"]
                                    for record in logs[row["node"]])
                    _require(submitted, "receipt_before_local_commit")
        blue = ledgers["blue"]
        new = bool(blue.grants) and published is None
        _require(new == (r["kind"] == "grant"), "grant_not_committed")
        if new:
            grant = blue.grants[0]
            at = grant["at_ms"]
            normal = t["case"] == "gate-normal"
            _require(t["case"] in ("handoff", *pg.TRANSFER)
                     and boot == lives["G"][0 if normal else 1]["boot_id"]
                     and (normal or logs["G"][i+1]["kind"] == "boot") and {"A", "B"} <= fresh
                     and at <= now and (gate is not None or grant["completed"] == 4)
                     and 0 <= at - blue.streams["A-1"].sealed_at <= FRESH_MS
                     and ledgers["green"].view(at)["status"] == "reported_terminal", "unsafe_grant")
            published = dict(sha256=compact_digest(grant), seq=r["seq"], at_ms=now, boot_id=boot)
        previous = ledgers
    if t["case"] != "gate-normal":
        _require((published is not None) == (t["case"] in ("handoff", *pg.TRANSFER)), "handoff_missing")
    return previous, replies, published


def _worker(t, node, rows, replies, lives, published):
    b = t["bindings"][node]
    first = PRIMARY[node]
    previous = last = last_reply = None
    last_seq = 0
    lo, hi = t["outage"].get("after_exit_ms", 0), t["outage"].get("before_start_ms", 0)
    gate = None
    for i, r in enumerate(rows):
        st, kind, now = r["state"], r["kind"], r["at_ms"]
        if kind == "boot" and t["schema"] == pg.SCHEMA:
            gate = pg.Gate(b, r["boot_id"], gate.state if gate else None)
        slots = load_workers(st["memory"], precheck=st["gate"] if gate else None)
        w = slots[first]
        _require(type(st["active"]) is bool and (_nat(st["next_step"]) if st["active"]
                 else st["next_step"] is None), "invalid_schedule")
        _require(w.node == node and w.policy == b["policy"] and all(
            _same(dict(key=x.key, cards=x.cards), b["tasks"][u]) for u, x in slots.items()), "worker_task_mismatch")
        if previous is None:
            _require(not st["active"] and len(slots) == 1 and w.budget == b["budget"] and not w.ack
                     and w.last_contact == 0 and len(w.events) == 1 and not w.decisions
                     and w.events[0]["at_ms"] <= now, "invalid_initial_worker")
        elif kind == "decision":
            at = st["next_step"] - STEP_MS
            _require(last["active"] and st["active"] and last["next_step"] <= at <= now
                     and rows[i-1]["at_ms"] <= at, "decision_time")
            # Local replay only: no fault schedule, peer state, or score is a policy input.
            for x in previous.values():
                if gate:
                    gate.step(x, at)
                else:
                    x.step(at, ready=b["release_after"] is None or len(x.values) < b["release_after"])
            _require(previous == slots, "local_decision_mismatch")
        elif gate and kind == "outbox":
            tick = st["gate"]["sent_ms"]
            _require(_nat(tick) and rows[i-1]["at_ms"] <= tick <= now
                     and gate.outgoing(previous[first], tick) is not None
                     and all(_same(st[k], last[k]) for k in ("memory", "active", "next_step")),
                     "invalid_outbox")
        elif kind == "contact":
            source = st["peer_boot"]
            life = next(p for p in lives["G"] if p["boot_id"] == source)
            sent = st["receipt"]["sent_ms"] if gate else w.last_contact
            _require(_nat(sent) and life["started_ms"] <= sent <= min(now, life["exited_ms"])
                     and not lo < sent < hi, "contact_during_ground_absence")
            # Replies are possible only after a matching, distinct G commit. A queued
            # reply may be recorded after exit; freshness uses its source timestamp.
            options = replies[(node, r["boot_id"], source)]
            valid = [(row, g) for row, g in options if row["seq"] > last_seq
                     and row["at_ms"] <= sent and (row["kind"] != "grant" or t["case"] == "gate-normal")
                     and (not gate or row["seq"] == st["receipt"]["seq"])]
            _require(valid, "missing_ground_commit")
            commit, ledgers = valid[-1]
            last_seq, last_reply = commit["seq"], source
            ignored = False
            if gate:
                receipt = st["receipt"]
                recv = receipt["received_ms"]
                ignored = pg.slipped(b, previous[first], recv)
                note = commit["state"]["transit"]["downlink"]
                _require(_nat(recv) and rows[i-1]["at_ms"] <= sent <= recv <= now and
                         _same(receipt, dict(kind="gate_receipt", seq=last_seq, head=commit["sha256"],
                                             note=note, sent_ms=sent, received_ms=recv, ack_ignored=ignored)),
                         "mismatched_gate_receipt")
                gate.receive(note, source, recv)
            _require(st["active"] == (last["active"] or w.ack >= 1)
                     and (not last["active"] or st["next_step"] == last["next_step"])
                     and (last["active"] or not st["active"] or w.last_contact <= st["next_step"] - STEP_MS <= now),
                     "schedule_changed")
            for u, x in previous.items():
                s = ledgers[u].streams[f"{node}-{x.epoch}"]
                if not ignored:
                    x.last_contact, x.ack = sent, len(s.log)
                _require(x == slots[u], "contact_rewrote_progress")
            for u in slots.keys() - previous.keys():
                x = slots[u]
                _require(node == "B" and u == "blue" and published and x.grant_id == published["sha256"]
                         and source == lives["G"][-1]["boot_id"]
                         and (last_seq >= published["seq"] if t["case"] == "gate-normal" else
                              source != published["boot_id"] and last_seq > published["seq"])
                         and len(x.events) == 1 and not x.decisions
                         and x.last_contact == w.last_contact and published["at_ms"] < x.events[0]["at_ms"] <= now
                         and x.events[0]["at_ms"] > w.last_contact, "uncommitted_grant_acceptance")
        else:
            _require(kind in ("boot", "no_reply") and all(_same(st[k], last[k])
                     for k in ("memory", "active", "next_step")), "unsolicited_state_change")
        if gate:
            _require(_same(gate.state, st["gate"]), "worker_precheck_mismatch")
        previous, last = slots, st
    _require(last_reply == lives["G"][-1]["boot_id"] and all(
        x.ack == len(x.events) for x in previous.values()), "missing_final_ack")
    return previous


def _unit(t, u, workers, ledger):
    lo, hi = t["outage"].get("after_exit_ms", 0), t["outage"].get("before_start_ms", 0)
    origin = OWNERS[u]
    participants = [workers[origin][u]]
    if u == "blue" and "blue" in workers["B"]:
        participants.append(workers["B"]["blue"])
    events = [event for w in participants for event in w.events]
    end = max(p["exited_ms"] for p in t["processes"])
    score = score_unit(u, origin, ledger.cards, events, ledger.grants, ledger.received,
                       deadline_ms=end, end_ms=end)
    score.pop("by_deadline")  # The process trial has no task deadline.
    _require(score["verified"] and not score["faults"] and ledger.current.aligned()
             and ledger.terminal_sealed_ms is not None and score["verified_ms"] <= ledger.terminal_sealed_ms <= end,
             "unverified_result")
    decisions = [d for d in participants[0].decisions if lo < d["at_ms"] < hi]
    offline = [d for d in decisions if not d["view"]["connected"]]
    kinds = [d["decision"] for d in offline]
    case = t["case"]
    if case not in pg.CASES or case == "gate-dark":
        _require(offline, "no_offline_evidence")
    _require(not any(lo < r["seen_ms"] < hi for r in ledger.received), "receipt_during_outage")
    last = participants[0].events[-1]
    if case == "gate-dark" and u == "blue":
        _require(kinds[0] == "work" and kinds.count("work") == 2 and kinds[-1] == "wait"
                 and last["at_ms"] >= hi, "unproven_dark_expiry")
    elif case in pg.CASES and case != "gate-dark":
        expected = "released" if u == "blue" and ledger.grants else "result"
        _require(last["kind"] == expected, "unexpected_gate_result")
    elif case == "pause":
        _require(set(kinds) == {"wait"} and last["at_ms"] >= hi, "pause_did_not_wait")
    elif case == "restart" and u == "blue":
        _require(kinds[:2] == ["work", "work"] and set(kinds[2:]) == {"wait"}
                 and last["at_ms"] >= hi, "restart_budget_not_demonstrated")
    elif case == "handoff" and u == "blue":
        _require(kinds[-1] == "release" and last["kind"] == "released" and last["completed"] == 4
                 and lo < last["at_ms"] < hi and len(participants) == 2, "release_not_demonstrated")
    else:
        _require("work" in kinds and last["kind"] == "result" and lo < last["at_ms"] < hi,
                 "local_completion_not_demonstrated")
    return dict(score, offline_work=kinds.count("work"), offline_wait=kinds.count("wait"),
                outage_decisions=[{"at_ms": d["at_ms"], "decision": d["decision"],
                                   "connected": d["view"]["connected"]} for d in decisions],
                terminal_sealed_ms=ledger.terminal_sealed_ms, grants=ledger.grants,
                duplicates=ledger.duplicates, final_node=participants[-1].node)


def _precheck(t, logs, workers, ledgers):
    """Reconstruct the chain from both sides. A send is not a delivery."""
    case = t["case"]
    a, b = (logs[n][-1]["state"]["gate"] for n in ("A", "B"))
    g = [r["state"]["gate"] for r in logs["G"]]
    routes = {"offer": ("A", "G"), "ask": ("G", "B"),
              "ready": ("B", "G"), "confirm": ("G", "A")}
    send = {"offer": a, "ready": b}
    recv = {"ask": b, "confirm": a}
    hops = []
    for phase, (src, dst) in routes.items():
        relay = next((s for s in g if phase in s), {})
        origin, dest = send.get(phase, relay), recv.get(phase, relay)
        note = origin.get(phase)
        if not note:
            _require(phase not in dest, "orphan_note")
            continue
        sent = origin["sent_ms"] if src != "G" else note[phase + "_ms"]
        seen = dest.get(phase + "_received_ms" if dst == "G" else "received_ms")
        _require((phase not in dest and seen is None) or
                 (_same(note, dest[phase]) and sent <= seen), "unmatched_precheck")
        hops.append(dict(phase=phase, source=src, destination=dst, attempt_ms=sent, received_ms=seen))
    skipped = [r["state"]["receipt"]["received_ms"] for r in logs["A"]
               if r["kind"] == "contact" and r["state"]["receipt"]["ack_ignored"]]
    _require(bool(skipped) == (case != "gate-dark"), "missing_ack_control")
    blue = ledgers["blue"]
    w = workers["A"]["blue"]
    if case == "gate-baseline":
        _require(not hops and w.budget == 0 and not blue.grants, "baseline_changed")
    elif case == "gate-normal" and not blue.grants:
        _require("blue" not in workers["B"] and "release_ms" not in a, "unaccounted_release")
    elif case == "gate-dark":
        _require(len(hops) == 1 and hops[0]["received_ms"] is None
                 and t["outage"]["after_exit_ms"] < hops[0]["attempt_ms"] < t["outage"]["before_start_ms"]
                 and a.get("closed") == "timed_out" and w.budget == 0 and not blue.grants,
                 "offer_not_expired_offline")
    else:
        _require(len(hops) == 4 and all(row["received_ms"] is not None for row in hops)
                 and all(x["received_ms"] <= y["attempt_ms"] for x, y in zip(hops, hops[1:])),
                 "incomplete_precheck")
        if case == "gate-cancel":
            old = t["processes"][1]["boot_id"]
            end = [r for r in logs["A"] if r["boot_id"] == old][-1]["state"]
            _require(a.get("closed") == "reboot" and end["receipt"]["note"] == a["confirm"]
                     and not end["gate"].get("closed") and not blue.grants, "pending_confirm_reused")
        else:
            _require(a.get("closed") == "consumed" and a["received_ms"] <= a["release_ms"]
                     and len(blue.proposals) == len(blue.grants) == 1
                     and blue.grants[0]["completed"] == len(w.values)
                     and blue.grants[0]["at_ms"] >= a["release_ms"]
                     and workers["B"]["blue"].budget == 0, "unproven_transfer")
    successor = workers["B"].get("blue")
    return dict(ack_ignored_ms=skipped, hops=hops,
                outcome=a.get("closed", "baseline" if case == "gate-baseline" else "not_triggered"),
                offer_id=a.get("offer", {}).get("offer_id"), release_ms=a.get("release_ms"),
                released_count=len(w.values) if successor else None,
                proposal_ms=blue.proposals[0]["at_ms"] if blue.proposals else None,
                grant_ms=blue.grants[0]["at_ms"] if blue.grants else None,
                accepted_ms=successor.events[0]["at_ms"] if successor else None,
                first_work_ms=successor.events[1]["at_ms"] if successor else None)


def audit_trial(directory: Path) -> dict:
    """Check committed artifacts, not a previous summary. No origin authentication."""
    report = dict(passed=False, verified=0, faults=[], units={}, live=False, execution_authorized=False)
    try:
        directory = Path(directory)
        _require(not directory.as_posix().startswith("//") and not directory.is_symlink(), "not_local")
        t = decode_object((directory / "trial.json").read_bytes(), research_only=True)
        _bindings(t)
        report.update(run_id=t["run_id"], case=t["case"])
        logs = {n: read_journal(directory / n / "journal.db", b) for n, b in t["bindings"].items()}
        lives = _lifetimes(t, logs)
        ledgers, replies, published = _ground(t, logs, lives)
        workers = {n: _worker(t, n, logs[n], replies, lives, published) for n in PRIMARY}
        if t["schema"] == pg.SCHEMA:
            report["precheck"] = _precheck(t, logs, workers, ledgers)
        report.update(outage=t["outage"], grant_commit=published,
                      heads={n: dict(seq=rs[-1]["seq"], sha256=rs[-1]["sha256"]) for n, rs in logs.items()})
        for unit in OWNERS:
            report["units"][unit] = _unit(t, unit, workers, ledgers[unit])
            report["verified"] += 1
        # A may have safely finished locally after a stale reply. Do not count
        # that as a successful handoff or erase the three verified results.
        if t["case"] == "gate-normal" and published is None:
            report["faults"].append("handoff_missing")
        report["passed"] = report["verified"] == len(OWNERS) and not report["faults"]
    except (OSError, StopIteration, TypeError, KeyError, ValueError, IndexError, AttributeError, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else ""
        report["faults"].append(reason if re.fullmatch("[a-z_0-9]+", reason) else "invalid_trial_evidence")
    return report
