"""Run an isolated color-card peer trial or review its saved evidence."""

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

from .peer_protocol import binding, local_spec, make_spec
from .process_store import read_latest

CASES = ("peer-b", "peer-c", "restart", "no-bid", "baseline")
_FAULTS = {"A": ("release", 74), "B": ("accept", 75)}


def _save(path, data):
    with path.open("x", encoding="utf-8", newline="\n") as handle:
        json.dump(data, handle, ensure_ascii=False, allow_nan=False, indent=2)
        handle.write("\n")


class Trial:
    """The observer controls process lifetimes only, never messages or work."""

    def __init__(self, root: Path, case: str):
        self.root = root.absolute()
        if case not in CASES or self.root.as_posix().startswith("//"):
            raise ValueError("invalid_peer_trial")
        self.spec = make_spec(case)
        self.root.mkdir()
        for node in "GABC":
            (self.root / node).mkdir()
        self.active = {}
        self.processes = []
        self.dark_ms = []
        self.frozen_head = None
        self.origin = time.monotonic_ns()
        self.token = secrets.token_hex(32)

    def now(self):
        return (time.monotonic_ns() - self.origin) // 1_000_000

    def start(self, node):
        if node in self.active:
            raise RuntimeError(f"duplicate_process:{node}")
        create = not any(p["node"] == node for p in self.processes)
        boot = uuid4().hex
        crash_at = ""
        if self.spec["case"] == "restart" and create and node in _FAULTS:
            crash_at = _FAULTS[node][0]
        config = dict(spec=local_spec(self.spec, node), node=node, boot_id=boot,
                      create=create, origin_ns=self.origin, token=self.token,
                      root=str(self.root), crash_at=crash_at)
        cwd = self.root / node
        env = dict(os.environ, PYTHONPATH=str(Path(__file__).resolve().parents[2]))
        with (cwd / (boot + ".stderr")).open("xb") as err:
            started = self.now()
            child = subprocess.Popen(
                [sys.executable, "-B", "-m", "uav_runtime.research.peer_actor"],
                cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=err,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        life = dict(node=node, boot_id=boot, pid=child.pid, started_ms=started)
        self.processes.append(life)
        self.active[node] = child, life
        # Bootstrap only. No ongoing control pipe or shared memory.
        with child.stdin:
            child.stdin.write(json.dumps(config).encode("utf-8"))
        return life

    def reap(self, node, *, stop=False):
        child, life = self.active[node]
        if stop and child.poll() is None:
            child.terminate()
        try:
            child.wait(timeout=4)
        except subprocess.TimeoutExpired:
            child.kill()
            child.wait(timeout=3)
        life.update(exited_ms=self.now(), exit_code=child.returncode)
        del self.active[node]
        return life

    def latest(self, node):
        return read_latest(self.root / node / "journal.db", binding(self.spec, node))

    def wait(self, condition, phase, *, restarting=False):
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            for node, (child, _) in list(self.active.items()):
                code = child.poll()
                if code is None:
                    continue
                if (not restarting or node not in _FAULTS or code != _FAULTS[node][1]
                        or sum(p["node"] == node for p in self.processes) != 1):
                    raise RuntimeError(f"unexpected_exit:{node}:{code}:{phase}")
                self.reap(node)
                self.start(node)
            if condition():
                return
            time.sleep(0.015)
        raise TimeoutError(phase)

    def ground_booted(self):
        try:
            return self.latest("G") is not None
        except ValueError as exc:
            # SQLite may not have created its metadata/header yet on first boot.
            if str(exc) not in ("journal_unreadable", "journal_binding_mismatch"):
                raise
            return False

    def offline_done(self):
        for node in "ABC":
            row = self.latest(node)
            if row["boot_id"] != self.active[node][1]["boot_id"]:
                return False
            state = row["state"]
            if not state["offline_done"] or (node == "A" and state["released"] and not state["ack"]):
                return False
        return True

    def reconciled(self):
        return self.latest("G")["state"]["aligned"] and all(
            self.latest(node)["state"]["online"] for node in "ABC")

    def run(self):
        try:
            self.start("G")
            self.wait(self.ground_booted, "ground_boot")
            for node in "ABC":
                self.start(node)
            self.wait(lambda: self.latest("G")["state"]["started"], "initial_reports")

            # Conservative lower bound: after wait() observed exit, before Popen().
            stopped = self.reap("G", stop=True)
            if stopped["exit_code"] != (1 if os.name == "nt" else -15):
                raise RuntimeError("unexpected_ground_exit")
            self.dark_ms.append(stopped["exited_ms"])
            self.frozen_head = self.latest("G")["sha256"]
            restarting = self.spec["case"] == "restart"
            self.wait(self.offline_done, "offline_work", restarting=restarting)
            if restarting and any(sum(p["node"] == n for p in self.processes) != 2 for n in _FAULTS):
                raise RuntimeError("missing_peer_fault")
            if self.latest("G")["sha256"] != self.frozen_head:
                raise RuntimeError("ground_changed_during_blackout")
            self.dark_ms.append(self.start("G")["started_ms"])
            self.wait(self.reconciled, "reconciliation")
            (self.root / "STOP").touch(exist_ok=False)
            for node in list(self.active):
                if self.reap(node)["exit_code"] != 0:
                    raise RuntimeError(f"shutdown_failed:{node}")
        finally:
            for node in list(self.active):
                self.reap(node, stop=True)
            _save(self.root / "trial.json", dict(
                spec=self.spec, processes=self.processes, dark_ms=self.dark_ms,
                frozen_head=self.frozen_head, execution_authorized=False,
            ))


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--out", type=Path, help="New local trial directory")
    mode.add_argument("--review", type=Path, help="Existing trial; do not start actors")
    parser.add_argument("--case", choices=CASES)
    opts = parser.parse_args(argv)
    if bool(opts.out) != bool(opts.case):
        parser.error("--case is required only with --out")
    from .peer_audit import review
    if opts.out:
        Trial(opts.out, opts.case).run()
    report = review(opts.out or opts.review)
    if opts.out:
        _save(opts.out / "summary.json", report)
    print(json.dumps(report, sort_keys=True, separators=(",", ":"), allow_nan=False))
    return 0 if report["passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
