"""Independent offline audit of same-host color-card processes; no network or control."""
from __future__ import annotations

from pathlib import Path
import re

from .catalog import compact_digest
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
    _require(t["schema"] == PROTOCOL and t["mode"] == "isolated_processes"
             and _id(run) and _nat(origin) and t["driver_completed"] is True
             and t["live"] is t["execution_authorized"] is False
             and case in ("continue", "handoff", "pause", "restart"), "invalid_trial")
    stores = {n: b["store_id"] for n, b in t["bindings"].items()}
    _require(stores.keys() == {*PRIMARY, "G"} and all(map(_id, stores.values()))
             and len(set(stores.values())) == 4, "invalid_store_identity")
    tasks = {u: {"key": compact_digest([PROTOCOL, run, "sort-cards", 1, u]),
                 "cards": [(17 + 7*i + ord(OWNERS[u])) % 41 for i in range(total)]}
             for u, total in (("blue", 12), ("green", 6), ("red", 8))}
    for n, store in stores.items():
        allowed = tasks if n == "G" else ("green", "blue") if n == "B" else (PRIMARY[n],)
        expected = dict(schema=PROTOCOL, run_id=run, origin_ns=origin, node=n, store_id=store,
                        tasks={u: tasks[u] for u in allowed}, live=False, execution_authorized=False)
        if n == "G":
            expected.update(peers={p: stores[p] for p in PRIMARY})
        else:
            expected.update(ground_store=stores["G"], policy="pause_on_loss" if case == "pause" else "bounded_local",
                            budget=2 if n == "A" and case == "restart" else len(tasks[PRIMARY[n]]["cards"]),
                            release_after=4 if n == "A" and case == "handoff" else None)
        _require(_same(expected, t["bindings"][n]), "invalid_provisioning")


def _lifetimes(t, logs):
    processes, case, outage = t["processes"], t["case"], t["outage"]
    order = "GABC" + ("A" if case == "restart" else "") + ("GG" if case == "handoff" else "G")
    _require([p["node"] for p in processes] == list(order), "missing_process")
    _require(len({p["pid"] for p in processes}) == len(order)
             and len({p["boot_id"] for p in processes}) == len(order), "process_identity_reused")
    start, stop = outage["after_exit_ms"], outage["before_start_ms"]
    _require(_nat(start) and _nat(stop) and start < stop and outage["unchanged"] is True,
             "invalid_outage")
    lives = {n: [p for p in processes if p["node"] == n] for n in logs}
    for n, boots in lives.items():
        rows = logs[n]
        by_boot = {p["boot_id"]: p for p in boots}
        last = None
        seen = []
        for i, p in enumerate(boots):
            _require(_id(p["boot_id"]) and _nat(p["pid"]) and p["pid"] > 0
                     and _nat(p["started_ms"]) and _nat(p["exited_ms"]) and p["started_ms"] < p["exited_ms"]
                     and (i == 0 or boots[i-1]["exited_ms"] <= p["started_ms"]), "bad_process_lifetime")
            codes = (GRANT_CRASH,) if n == "G" and i == 1 and case == "handoff" else (1, -15)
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
                    for k in (("memory",) if n == "G" else ("memory", "active", "next_step")):
                        _require(_same(last["state"][k], row["state"][k]), "recovery_changed_checkpoint")
            last = row
        _require(seen == list(by_boot), "boot_history_missing")
    first, second = lives["G"][:2]
    old = [r for r in logs["G"] if r["boot_id"] == first["boot_id"]][-1]
    _require(first["exited_ms"] <= start < stop <= second["started_ms"]
             and all(lives[n][0]["started_ms"] < start < stop < lives[n][-1]["exited_ms"] for n in PRIMARY)
             and _nat(outage["ground_seq"]) and old["seq"] == outage["ground_seq"]
             and old["sha256"] == outage["ground_head"], "outage_anchor_mismatch")
    if case == "restart":
        a1, a2 = lives["A"]
        _require(start < a1["exited_ms"] <= a2["started_ms"] < stop, "restart_outside_outage")
        boot = next(r for r in logs["A"] if r["boot_id"] == a2["boot_id"])
        _require(boot["state"]["memory"]["units"]["blue"]["budget"] == 1, "restart_budget_mismatch")
    return lives


def _ground(t, logs, lives):
    replies, fresh = {}, set()
    published, previous = None, None
    for i, r in enumerate(logs["G"]):
        st, now, boot = r["state"], r["at_ms"], r["boot_id"]
        ledgers = load_ground(st["memory"])
        _require(ledgers.keys() == OWNERS.keys() and r["kind"] in ("boot", "receive", "grant"), "ground_state")
        if r["kind"] == "boot":
            fresh.clear()
        else:
            peer, source = st["peer"], st["peer_boot"]
            _require(peer in PRIMARY and any(p["boot_id"] == source and p["started_ms"] <= now
                     for p in lives[peer]), "unknown_source_boot")
            fresh.add(peer)
            replies.setdefault((peer, source, boot), []).append((r, ledgers))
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
            _require(t["case"] == "handoff" and boot == lives["G"][1]["boot_id"]
                     and logs["G"][i+1]["kind"] == "boot" and {"A", "B"} <= fresh
                     and at <= now and grant["completed"] == 4
                     and 0 <= at - blue.streams["A-1"].sealed_at <= FRESH_MS
                     and ledgers["green"].view(at)["status"] == "reported_terminal", "unsafe_grant")
            published = dict(sha256=compact_digest(grant), seq=r["seq"], at_ms=now, boot_id=boot)
        previous = ledgers
    _require((published is not None) == (t["case"] == "handoff"), "handoff_missing")
    return previous, replies, published


def _worker(t, node, rows, replies, lives, published):
    b = t["bindings"][node]
    first = PRIMARY[node]
    previous = last = last_reply = None
    last_seq = 0
    lo, hi = t["outage"]["after_exit_ms"], t["outage"]["before_start_ms"]
    for i, r in enumerate(rows):
        st, kind, now = r["state"], r["kind"], r["at_ms"]
        slots = load_workers(st["memory"])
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
                x.step(at, ready=b["release_after"] is None or len(x.values) < b["release_after"])
            _require(previous == slots, "local_decision_mismatch")
        elif kind == "contact":
            source = st["peer_boot"]
            life = next(p for p in lives["G"] if p["boot_id"] == source)
            _require(life["started_ms"] <= w.last_contact <= min(now, life["exited_ms"])
                     and not lo < w.last_contact < hi, "contact_during_ground_absence")
            # Replies are possible only after a matching, distinct G commit. A queued
            # reply may be recorded after exit; freshness uses its source timestamp.
            options = replies[(node, r["boot_id"], source)]
            valid = [(row, g) for row, g in options if row["seq"] > last_seq
                     and row["at_ms"] <= w.last_contact and row["kind"] != "grant"]
            _require(valid, "missing_ground_commit")
            commit, ledgers = valid[-1]
            last_seq, last_reply = commit["seq"], source
            _require(st["active"] == (last["active"] or w.ack >= 1)
                     and (not last["active"] or st["next_step"] == last["next_step"])
                     and (last["active"] or not st["active"] or w.last_contact <= st["next_step"] - STEP_MS <= now),
                     "schedule_changed")
            for u, x in previous.items():
                s = ledgers[u].streams[f"{node}-{x.epoch}"]
                x.last_contact, x.ack = w.last_contact, len(s.log)
                _require(x == slots[u], "contact_rewrote_progress")
            for u in slots.keys() - previous.keys():
                x = slots[u]
                _require(node == "B" and u == "blue" and published and x.grant_id == published["sha256"]
                         and source == lives["G"][-1]["boot_id"] and source != published["boot_id"]
                         and last_seq > published["seq"] and len(x.events) == 1 and not x.decisions
                         and x.last_contact == w.last_contact and published["at_ms"] < x.events[0]["at_ms"] <= now
                         and x.events[0]["at_ms"] > w.last_contact, "uncommitted_grant_acceptance")
        else:
            _require(kind in ("boot", "no_reply") and all(_same(st[k], last[k])
                     for k in ("memory", "active", "next_step")), "unsolicited_state_change")
        previous, last = slots, st
    _require(last_reply == lives["G"][-1]["boot_id"] and all(
        x.ack == len(x.events) for x in previous.values()), "missing_final_ack")
    return previous


def _unit(t, u, workers, ledger):
    lo, hi = t["outage"]["after_exit_ms"], t["outage"]["before_start_ms"]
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
    _require(offline and not any(lo < r["seen_ms"] < hi for r in ledger.received), "no_offline_evidence")
    case = t["case"]
    last = participants[0].events[-1]
    if case == "pause":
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
        report.update(outage=t["outage"], grant_commit=published,
                      heads={n: dict(seq=rs[-1]["seq"], sha256=rs[-1]["sha256"]) for n, rs in logs.items()})
        for unit in OWNERS:
            report["units"][unit] = _unit(t, unit, workers, ledgers[unit])
            report["verified"] += 1
        report["passed"] = report["verified"] == len(OWNERS)
    except (OSError, StopIteration, TypeError, KeyError, ValueError, IndexError, AttributeError, RecursionError) as exc:
        reason = str(exc) if isinstance(exc, ValueError) else ""
        report["faults"].append(reason if re.fullmatch("[a-z_0-9]+", reason) else "invalid_trial_evidence")
    return report
