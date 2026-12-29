"""Functional evidence checks, no processes or sockets. SQLite integrity is tested separately."""
import json
import socket

import pytest

from uav_runtime.research import process_audit as audit
from uav_runtime.research.lab_protocol import Ground, Worker, take_over
from uav_runtime.research.process_actor import Packets, PRIMARY, PROTOCOL, provision
from uav_runtime.research.process_memory import dump_ground, dump_workers


def _sample(case):
    """Small deterministic journals; use real checkpoint/ACK formats and source times."""
    run = "a" * 32
    bindings = provision(run, case, 1000)
    procs, logs, live = [], {node: [] for node in bindings}, {}
    workers, ground = {}, {u: Ground(u, **task) for u, task in bindings["G"]["tasks"].items()}
    schedule = {node: None for node in PRIMARY}

    def start(node, at, end, code=1):
        pid = len(procs) + 1
        p = dict(node=node, boot_id=f"{pid:032x}", pid=pid, started_ms=at, exited_ms=end, returncode=code)
        procs.append(p)
        live[node] = p
        save(node, at, "boot")

    def save(node, now, kind, **context):
        if node == "G":
            state = dict(memory=dump_ground(ground), **context)
        else:
            state = dict(memory=dump_workers(workers[node]), peer_boot=None, active=schedule[node] is not None,
                         next_step=schedule[node])
            state.update(context)
        seq = len(logs[node]) + 1
        logs[node].append(dict(seq=seq, sha256=f"{seq:064x}", at_ms=now, boot_id=live[node]["boot_id"],
                               pid=live[node]["pid"], kind=kind, state=state))

    def contact(n, now, *, crash=False):
        send = Packets("G")
        for worker in workers[n].values():
            worker.upload(now, send)
        for msg in send.items:
            ground[msg["unit_id"]].ingest(now, n, msg)
        if crash:
            ground["blue"].consider(now, ground["green"])
        save("G", now, "grant" if crash else "receive", peer=n, peer_boot=live[n]["boot_id"])
        if crash:
            return
        reply = Packets(n)
        for ledger in ground.values():
            ledger.feedback(now, reply)
        for msg in reply.items:
            if msg["kind"] == "ack" and msg["unit_id"] in workers[n]:
                workers[n][msg["unit_id"]].acknowledge(now + 1, msg)
            elif msg["kind"] == "grant":
                task = bindings["B"]["tasks"]["blue"]
                take_over(now + 1, msg, workers[n], task["key"], task["cards"], "bounded_local")
        schedule[n] = schedule[n] or now + 400
        save(n, now + 1, "contact", peer_boot=live["G"]["boot_id"])

    def step(n, now):
        for w in workers[n].values():
            w.step(now, ready=not (case == "handoff" and n == "A" and len(w.values) >= 4))
        schedule[n] = now + 400
        save(n, now, "decision")

    start("G", 0, 520)
    for node, u in PRIMARY.items():
        w = Worker(node, u, **bindings[node]["tasks"][u], policy="bounded_local", budget=bindings[node]["budget"])
        w.record(10, "accepted")
        workers[node] = {u: w}
        start(node, 10, 8999)
    for node in PRIMARY:
        contact(node, 100)
    for node in PRIMARY:
        step(node, 500)
        contact(node, 510)
    last = logs["G"][-1]
    outage = dict(after_exit_ms=530, before_start_ms=5100, ground_seq=last["seq"],
                  ground_head=last["sha256"], unchanged=True)
    for node in PRIMARY:
        for now in range(900, 5000, 400):
            step(node, now)
    if case == "handoff":
        start("G", 5200, 5240, 74)
        contact("B", 5210)
        contact("A", 5230, crash=True)
    start("G", 5300, 9000)
    for n in PRIMARY:
        contact(n, 5310)
    if case == "handoff":
        for now in range(5400, 8300, 400):
            step("B", now)
            contact("B", now + 5)
    return dict(schema=PROTOCOL, mode="isolated_processes", live=False, execution_authorized=False,
                origin_ns=1000, case=case, run_id=run, bindings=bindings, processes=procs,
                driver_completed=True, outage=outage), logs


@pytest.fixture
def check(tmp_path, monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("network prohibited"))

    def run(t, rows):
        (tmp_path / "trial.json").write_text(json.dumps(t), encoding="utf8")
        monkeypatch.setattr(audit, "read_journal", lambda path, b: rows[b["node"]])
        return audit.audit_trial(tmp_path)
    return run


@pytest.mark.parametrize("case", ["continue", "handoff"])
def test_independent_results_and_committed_handoff(check, case):
    report = check(*_sample(case))
    assert report["passed"] and report["verified"] == 3 and not report["faults"], report["faults"]
    assert report["live"] is report["execution_authorized"] is False
    assert all(u["offline_work"] > 0 for u in report["units"].values())
    blue = report["units"]["blue"]
    if case == "handoff":
        assert blue["final_node"] == "B" and len(blue["grants"]) == 1
        assert report["grant_commit"]["at_ms"] == 5230 < blue["local_completed_ms"]
    else:
        assert blue["local_completed_ms"] < 5100 < blue["verified_ms"]


@pytest.mark.parametrize("corrupt", [
    lambda t, logs: t.update(driver_completed=False),
    lambda t, logs: t.update(execution_authorized=True),
    lambda t, logs: t["bindings"]["A"].update(policy="pause_on_loss"),
    lambda t, logs: t["bindings"]["G"]["peers"].update(B="other"),
    lambda t, logs: t["processes"].pop(),
    lambda t, logs: t["processes"][-2].update(returncode=1),
    lambda t, logs: t["outage"].update(before_start_ms=5299),
    lambda t, logs: t["outage"].update(ground_head="bad"),
    lambda t, logs: logs["A"][0].update(pid=42),
    lambda t, logs: logs["B"][4]["state"].update(next_step=1),
    lambda t, logs: logs["B"][-1]["state"]["memory"]["units"]["blue"].update(ack=0),
    lambda t, logs: logs["C"][1]["state"]["memory"]["units"]["red"].update(last_contact=650),
    lambda t, logs: logs["G"][7]["state"]["memory"]["units"]["blue"].update(duplicates=1),
    lambda t, logs: logs["G"][9].update(kind="receive"),
    lambda t, logs: logs["G"][-1]["state"]["memory"]["units"]["blue"]["received"].pop(),
])
def test_missing_and_altered_evidence_never_pass(check, corrupt):
    t, logs = _sample("handoff")
    corrupt(t, logs)
    result = check(t, logs)
    assert result["faults"] and not result["passed"]
