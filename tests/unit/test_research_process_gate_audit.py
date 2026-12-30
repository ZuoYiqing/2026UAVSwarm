"""Deterministic, socket-free cross-ledger corruption probes for preconfirmation."""
from copy import deepcopy
import json

import pytest

from uav_runtime.research import process_audit as audit
from uav_runtime.research import process_gate as pg
from uav_runtime.research.lab_protocol import Ground, Worker, take_over
from uav_runtime.research.process_actor import Packets, PRIMARY, provision
from uav_runtime.research.process_memory import dump_ground, dump_workers


def journals(*, absent_ready=False):
    run = "f" * 32
    bindings = provision(run, "gate-normal", 100)
    logs = {n: [] for n in bindings}
    gates, workers, ticks = {}, {}, {}
    ground = {k: Ground(k, **v) for k, v in bindings["G"]["tasks"].items()}
    lives = []

    def append(n, at, kind, **details):
        state = dict(gate=gates[n].state, **details)
        if n == "G":
            state.update(memory=dump_ground(ground))
        else:
            state.update(memory=dump_workers(workers[n]), active=ticks[n] is not None, next_step=ticks[n])
        seq = len(logs[n]) + 1
        logs[n].append(dict(seq=seq, pid=ord(n), boot_id=gates[n].boot, at_ms=at, kind=kind,
                            state=deepcopy(state), sha256=f"{seq:064x}"))

    def connect(n, at):
        gate, primary = gates[n], workers[n][PRIMARY[n]]
        out = gate.outgoing(primary, at)
        if out:
            append(n, at, "outbox")
            if absent_ready and n == "B":
                out = None
        batch = Packets("G")
        for w in workers[n].values():
            w.upload(at, batch)
        for row in batch.items:
            ground[row["unit_id"]].ingest(at, n, row)
        blue = ground["blue"]
        was = len(blue.grants)
        blue.consider(at, ground["green"])
        down = gates["G"].route(n, gate.boot, out, ground, at)
        append("G", at, "grant" if len(blue.grants) > was else "receive", peer=n,
               peer_boot=gate.boot, transit=dict(at_ms=at, uplink=out, downlink=down))
        committed = logs["G"][-1]
        reply = Packets(n)
        for ledger in ground.values():
            ledger.feedback(at, reply)
        ignored = pg.slipped(bindings[n], primary, at+1)
        gate.receive(down, gates["G"].boot, at+1)
        for msg in reply.items:
            if msg["kind"] == "grant":
                take_over(at+1, msg, workers[n], blue.key, blue.cards, "bounded_local")
            elif not ignored and msg["unit_id"] in workers[n]:
                workers[n][msg["unit_id"]].acknowledge(at+1, msg)
        if ticks[n] is None:
            ticks[n] = at+400
        append(n, at+1, "contact", peer_boot=gates["G"].boot,
               receipt=dict(kind="gate_receipt", seq=committed["seq"], head=committed["sha256"],
                            sent_ms=at, received_ms=at+1, ack_ignored=ignored, note=down))

    for n in "GABC":
        cfg = bindings[n]
        boot = f"{ord(n):032x}"
        lives.append(dict(node=n, boot_id=boot, pid=ord(n), started_ms=0, exited_ms=8500, returncode=1))
        gates[n] = pg.Gate(cfg, boot)
        if n != "G":
            key = PRIMARY[n]
            w = Worker(n, key, **cfg["tasks"][key], policy=cfg["policy"], budget=cfg["budget"])
            w.record(1, "accepted")
            workers[n], ticks[n] = {key: w}, None
        append(n, 2, "boot")

    for at in range(100, 10400 if absent_ready else 8200, 100):
        for n in PRIMARY:
            if ticks[n] == at:
                for w in workers[n].values():
                    gates[n].step(w, at)
                ticks[n] = at+400
                append(n, at, "decision")
            if at % 400 == 100 or 3200 <= at <= 3900:
                connect(n, at)
    if absent_ready:
        for p in lives:
            p["exited_ms"] = 10500
    trial = dict(schema=pg.SCHEMA, mode="isolated_processes", execution_authorized=False, live=False,
                 run_id=run, case="gate-normal", bindings=bindings, origin_ns=100,
                 processes=lives, outage={}, driver_completed=True)
    return trial, logs


@pytest.fixture(scope="module")
def recorded():
    return journals()


def test_safe_local_completion_does_not_claim_a_transfer(tmp_path, monkeypatch):
    t, rows = journals(absent_ready=True)
    (tmp_path / "trial.json").write_text(json.dumps(t), encoding="utf8")
    monkeypatch.setattr(audit, "read_journal", lambda path, b: rows[b["node"]])
    r = audit.audit_trial(tmp_path)
    assert not r["passed"] and r["faults"] == ["handoff_missing"], r
    assert r["verified"] == 3 and r["units"]["blue"]["final_node"] == "A"
    assert r["precheck"]["outcome"] == "timed_out"
    assert r["precheck"]["hops"][-1]["received_ms"] is None


@pytest.fixture
def replay(tmp_path, monkeypatch, recorded):
    t, rows = deepcopy(recorded)
    (tmp_path / "trial.json").write_text(json.dumps(t), encoding="utf8")
    monkeypatch.setattr(audit, "read_journal", lambda path, b: rows[b["node"]])
    return rows, lambda: audit.audit_trial(tmp_path)


def test_four_hops_are_joined_by_actual_source_commit(replay):
    _, review = replay
    r = review()
    assert r["passed"] and r["verified"] == 3, r
    p = r["precheck"]
    assert [hop["phase"] for hop in p["hops"]] == list(pg.PHASES)
    assert p["release_ms"] == 3700 and p["released_count"] == 7
    assert p["grant_ms"] < p["accepted_ms"] < p["first_work_ms"]
    assert r["units"]["blue"]["final_node"] == "B"


@pytest.mark.parametrize("which", [
    "no_ready", "no_confirm", "wrong_commit", "old_issued", "ack_applied",
    "receipt_credit", "gate_bypass", "premature_grant", "no_offer",
])
def test_missing_or_altered_precheck_history_rejected(replay, which):
    rows, review = replay
    contact = next(q["state"] for q in rows["A"] if q["state"].get("receipt", {}).get("note"))
    if which in ("no_ready", "no_offer"):
        sender = "B" if which == "no_ready" else "A"
        rows[sender] = [q for q in rows[sender] if q["kind"] != "outbox"]
    elif which == "no_confirm":
        contact["receipt"]["note"] = None
    elif which == "wrong_commit":
        contact["receipt"]["head"] = "9" * 64
    elif which == "old_issued":
        contact["receipt"]["note"]["ready_ms"] -= 500
    elif which == "ack_applied":
        contact["receipt"]["ack_ignored"] = False
    elif which == "receipt_credit":
        contact["memory"]["units"]["blue"]["last_contact"] = contact["receipt"]["sent_ms"]
    elif which == "gate_bypass":
        contact["gate"]["closed"] = "consumed"
    elif which == "premature_grant":
        next(q for q in rows["G"] if q["kind"] == "grant")["kind"] = "receive"
    r = review()
    assert not r["passed"] and r["faults"]
