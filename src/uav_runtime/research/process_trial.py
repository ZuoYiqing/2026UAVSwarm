"""Supervise only newly-created local color-card actors. No platform or flight server."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from uuid import uuid4

from .lab_protocol import OWNERS
from .process_actor import GRANT_CRASH, PRIMARY, PROTOCOL, clock, provision
from .process_gate import CASES as GATE_CASES, SCHEMA as GATE_SCHEMA
from .process_store import read_latest

CASES = ("continue", "pause", "restart", "handoff", *GATE_CASES)
_FAULTS = {
    ("gate-cancel", "A"): ("after_confirm", 75),
    ("gate-restart", "A"): ("after_release", 76),
    ("gate-restart", "B"): ("after_accept", 77),
}


def _save(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, allow_nan=False, indent=2)
        handle.write("\n")


class Trial:
    """Observers may stop/restart a process but never deliver a step or a result."""

    def __init__(self, directory, case):
        if case not in CASES or directory.as_posix().startswith("//"):
            raise ValueError("invalid_trial")
        self.root = directory.absolute()
        self.root.mkdir()
        self.case = case
        self.secret = secrets.token_hex(32)
        self.origin = time.monotonic_ns()
        self.run_id = uuid4().hex
        self.bindings = provision(self.run_id, case, self.origin)
        self.active = {}
        self.processes = []
        self.outage = {}
        for node in self.bindings:
            (self.root / node).mkdir()

    def now(self):
        return clock(self.origin)

    def start(self, node, *, crash=False):
        if node in self.active:
            raise ValueError("duplicate_process")
        create = not any(p["node"] == node for p in self.processes)
        boot = uuid4().hex
        config = dict(binding=self.bindings[node], create=create, boot=boot,
                      token=self.secret, crash_after_grant=crash)
        if self.case in GATE_CASES:
            fault = _FAULTS.get((self.case, node))
            config["fault"] = fault[0] if create and fault else None
        cwd = self.root / node
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
        started = self.now()
        with (cwd / (boot + ".stderr")).open("xb") as err:
            child = subprocess.Popen(
                [sys.executable, "-B", "-m", "uav_runtime.research.process_actor"],
                cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        life = dict(node=node, boot_id=boot, pid=child.pid, started_ms=started)
        self.processes.append(life)
        self.active[node] = child, life
        # No continuing control pipe, shared state object or tick messages.
        with child.stdin:
            child.stdin.write(json.dumps(config).encode("utf-8"))

    def stop(self, node):
        child, life = self.active[node]
        if child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=3)
        life.update(exited_ms=self.now(), returncode=child.returncode)
        del self.active[node]
        return child.returncode

    def latest(self, node):
        return read_latest(self.root / node / "journal.db", self.bindings[node])

    def wait(self, condition, label, *, expected_exit=None, timeout=12):
        end = time.monotonic() + timeout
        while time.monotonic() < end:
            for node, (child, _) in self.active.items():
                if node != expected_exit and child.poll() is not None:
                    raise RuntimeError(f"actor_exited:{node}:{child.returncode}:{label}")
            if condition():
                return
            time.sleep(0.035)
        raise TimeoutError(label)

    def local(self, node):
        return self.latest(node)["state"]["memory"]["units"][PRIMARY[node]]

    def all_started(self):
        for node in PRIMARY:
            try:
                row = self.latest(node)
            except ValueError as exc:
                if str(exc) == "journal_unreadable":  # Startup before schema commit only.
                    return False
                raise
            if not row or not row["state"]["active"]:
                return False
            w = row["state"]["memory"]["units"][PRIMARY[node]]
            if w["ack"] < 2 or w["events"][-1]["kind"] != "progress":
                return False
        return True

    def complete(self):
        g = self.latest("G")["state"]["memory"]["units"]
        if not all(u["terminal_sealed_ms"] is not None and not u["conflicts"] for u in g.values()):
            return False
        for n in PRIMARY:
            row = self.latest(n)
            if row["state"].get("peer_boot") != self.active["G"][1]["boot_id"]:
                return False
            if not all(w["ack"] == len(w["events"]) for w in row["state"]["memory"]["units"].values()):
                return False
        return True

    def disconnected(self):
        # There is *no* G interpreter for the whole observed interval.
        self.stop("G")
        start = self.now()
        head = self.latest("G")
        self.outage = dict(after_exit_ms=start, ground_seq=head["seq"], ground_head=head["sha256"])
        if self.case == "restart":
            self.wait(lambda: self.local("A")["budget"] == 1, "first_debit")
            self.stop("A")
            if self.local("A")["budget"] != 1:
                raise RuntimeError("missed_restart_window")
            self.start("A")
            self.wait(lambda: self.local("A")["budget"] == 0 and self.local("A")["decision"] == "wait",
                      "recovered_budget")
        if self.case == "gate-restart":
            # The old owner has exited. Require the new process to load the
            # irrevocable release while the original ground head is frozen.
            self.start("A")

            def recovered_release():
                row = self.latest("A")
                if row["boot_id"] != self.active["A"][1]["boot_id"]:
                    return False
                if row["state"]["memory"]["units"]["blue"]["events"][-1]["kind"] != "released":
                    raise RuntimeError("release_not_restored")
                return self.now() - start >= 900 and all(
                    self.local(n)["decision"] == "done" for n in ("B", "C"))

            self.wait(recovered_release, "offline_release_recovered")
        elif self.case == "gate-dark":
            self.wait(lambda: self.local("A")["budget"] == 0
                      and self.local("A")["decision"] == "wait"
                      and all(self.local(n)["decision"] == "done" for n in ("B", "C")),
                      "offline_offer_expired")
        elif self.case == "pause":
            self.wait(lambda: self.now() - start >= 2300 and
                      all(self.local(n)["decision"] == "wait" for n in PRIMARY), "local_pause")
        else:
            expected = dict(A={"restart": "wait", "handoff": "released"}.get(self.case, "done"),
                            B="done", C="done")
            self.wait(lambda: all(self.local(n)["decision"] == end for n, end in expected.items()),
                      "autonomous_interval")
        after = self.latest("G")
        if after["sha256"] != head["sha256"] or after["seq"] != head["seq"]:
            raise RuntimeError("offline_ground_changed")
        self.outage.update(before_start_ms=self.now(), unchanged=True)

    def wait_fault(self, node):
        fault, code = _FAULTS[(self.case, node)]
        self.wait(lambda: self.active[node][0].poll() is not None, fault, expected_exit=node)
        if self.stop(node) != code:
            raise RuntimeError(f"missing_fault_exit:{node}:{fault}")

    def exercise_faults(self):
        if self.case in ("gate-baseline", "gate-normal"):
            return
        if self.case in ("gate-cancel", "gate-restart"):
            # Watch for the planned exit immediately, not after a wait that
            # assumes the first A remains alive throughout the trial.
            self.wait_fault("A")
            if self.case == "gate-cancel":
                self.start("A")
                return
            if self.local("A")["events"][-1]["kind"] != "released":
                raise RuntimeError("missing_release_checkpoint")
        else:
            self.wait(self.all_started, "three_local_journals")
        self.disconnected()
        crash = self.case in ("handoff", "gate-restart")
        self.start("G", crash=crash)
        if crash:
            self.wait(lambda: self.active["G"][0].poll() is not None,
                      "grant_crash", expected_exit="G")
            if self.stop("G") != GRANT_CRASH or self.latest("G")["kind"] != "grant":
                raise RuntimeError("missing_grant_crash")
            self.start("G")
        if self.case == "gate-restart":
            self.wait_fault("B")
            blue = self.latest("B")["state"]["memory"]["units"].get("blue")
            if not blue or blue["events"][-1]["kind"] != "accepted":
                raise RuntimeError("missing_accept_checkpoint")
            self.start("B")

    def run(self):
        completed = False
        try:
            self.start("G")
            self.wait(lambda: (self.root / "endpoint.json").is_file(), "bind_ground")
            for n in PRIMARY:
                self.start(n)
            self.exercise_faults()
            self.wait(self.complete, "all_sealed_and_acknowledged")
            completed = True
        finally:
            for node in list(self.active):
                self.stop(node)
            _save(self.root / "trial.json", dict(
                schema=GATE_SCHEMA if self.case in GATE_CASES else PROTOCOL,
                mode="isolated_processes", execution_authorized=False, live=False,
                run_id=self.run_id, case=self.case, bindings=self.bindings, origin_ns=self.origin,
                processes=self.processes, outage=self.outage, driver_completed=completed,
            ))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    args = parser.add_mutually_exclusive_group(required=True)
    args.add_argument("--output", type=Path, help="New local trial directory")
    args.add_argument("--review", type=Path, help="Only read an existing trial")
    parser.add_argument("--case", choices=CASES)
    opts = parser.parse_args(argv)
    if opts.review and opts.case:
        parser.error("--case is for new trials only")
    from .process_audit import audit_trial
    if opts.output:
        Trial(opts.output, opts.case or "continue").run()
    report = audit_trial(opts.output or opts.review)
    if opts.output:
        _save(opts.output / "summary.json", report)
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
