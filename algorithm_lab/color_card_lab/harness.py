"""Read-only adapter for the pinned, isolated synthetic color-card experiment.

Only inject a local decision. The ground ledger, transport, workers and evaluator
are the original ones. Do not use this harness for online or platform control.
"""
from __future__ import annotations

from hashlib import sha256
from importlib.util import module_from_spec, spec_from_loader
from pathlib import Path
import re
import sys
from threading import Lock
from uuid import uuid4


RUNTIME_COMMIT = "1397a31b99727e52bb6c97ee2acdc1dc56e859fb"
# Dependency order. The checked bytes are also the bytes executed, never pyc.
PINS = {
    "catalog": "ad6010f3d7770efa0fa89fdec96b5fa8c55c60f8c11d367a3a69862c21200121",
    "safe_json": "af5eaa50030c3afc113611242ddce00e4979fed649584439e1b4a7754ffbf088",
    "_vendor_card_decision_v1": "78ee93e1f9b0f141f384e298e1347d20c2c40ebe67b16b6e102856338d8b85c5",
    "lab_link": "0596483f7358c9dbe0946e02720cdc9b79a0bf3a3973d5448d7a607e1b639832",
    "lab_protocol": "7ea809f2c8a415242683ae9539f9f1a6fe931daed920bd3537aa308bb56c24b4",
    "lab_score": "3843156ecd245da3dfca9b43f9b6e73e6bbb75a35e09c36510ca3ad52a4eff7c",
    "lab": "c668ed554c0ae0de5a01726e7f05323ff8b64e2817a9f5900c7de48f93751547",
    "lab_matrix": "4ef2a58f3e9a9d487f4b21de5f7a64709ac862399eb60fa162c79436f4c9aed8",
}


def _disabled_review(*args, **kwargs):
    # Only lab_matrix.summarize is used. Never import the full cross-lab CLI.
    raise RuntimeError("v1_review_not_available_for_counterfactual")


def _load(runtime_root):
    root = Path(runtime_root) / "src/uav_runtime/research"
    if root.as_posix().startswith("//"):
        raise ValueError("local_runtime_root_required")
    sources = {}
    for name, expected in PINS.items():
        data = (root / (name + ".py")).read_bytes().replace(b"\r\n", b"\n")
        if sha256(data).hexdigest() != expected:
            raise ValueError("runtime_source_mismatch:" + name)
        sources[name] = data

    # Private, empty package path: no Runtime __init__, HTTP, plugin or app imports.
    package = "_color_card_lab_" + uuid4().hex
    modules = {}

    def module(name):
        full = package + "." + name if name else package
        obj = module_from_spec(spec_from_loader(full, loader=None, is_package=not name))
        modules[name] = sys.modules[full] = obj
        return obj

    try:
        module("")
        module("review").review_bytes = _disabled_review
        for name, data in sources.items():
            obj = module(name)
            exec(compile(data, str(root / (name + ".py")), "exec", dont_inherit=True), vars(obj))
        return modules["lab"], modules["lab_protocol"], modules["lab_matrix"]
    finally:
        for obj in modules.values():
            sys.modules.pop(obj.__name__, None)


def _checked(choose, view):
    # All nine fields are scalars; an edited copy can never change a worker log.
    visible = view.copy()
    choice = choose(visible)
    if visible != view or any(type(visible[k]) is not type(v) for k, v in view.items()):
        raise ValueError("mutated_local_view")
    if type(choice) is not str or choice not in ("work", "wait", "release"):
        raise ValueError("unknown_card_choice")
    if not view["local_ready"] and choice != "release":
        raise ValueError("release_required")
    if choice == "release" and view["local_ready"] and (
            view["node"], view["unit_id"], view["owner_epoch"]) != ("A", "blue", 1):
        raise ValueError("no_successor_for_card")
    # Worker.step separately enforces readiness and the unmodified offline budget.
    return choice


class Harness:
    """Single-run-at-a-time; each instance owns a fresh isolated module graph."""

    def __init__(self, runtime_root: Path):
        self._lab, self._protocol, self._matrix = _load(runtime_root)
        self._lock = Lock()

    def summarize(self, report: dict) -> dict:
        return self._matrix.summarize(report)

    def run(self, config: dict, choose=None) -> dict:
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("harness_busy")
        original = self._protocol.decide
        try:
            if choose is None:
                return self._lab.run_lab(**config)
            if config.get("policy") != "bounded_local" or not callable(choose):
                raise ValueError("bounded_card_policy_required")
            alg = getattr(choose, "algorithm_sha256", None)
            if alg is not None and (type(alg) is not str or not re.fullmatch("[0-9a-f]{64}", alg)):
                raise ValueError("invalid_algorithm_sha256")
            name = getattr(choose, "policy_name", "learned_local")
            if (type(name) is not str or not re.fullmatch("[a-z][a-z0-9_-]{0,63}", name)
                    or name in self._lab.POLICIES):
                raise ValueError("invalid_research_policy_name")
            self._protocol.decide = lambda view: _checked(choose, view)
            result = self._lab.run_lab(**config)
        finally:
            self._protocol.decide = original
            self._lock.release()

        # Relabel only AFTER scoring so the run key and message sizes stay paired.
        # The trace hash identifies the observations and choices, not the algorithm.
        trace = self._lab.compact_digest({k: u["decisions"] for k, u in result["units"].items()})
        m = result["manifest"]
        result["schema"] = "color-card-counterfactual-v1"
        m.update(wire_run_id=m["run_id"], wire_policy=m["policy"],
                 run_id=f"{name}-{m['run_id']}-{alg or trace}", policy=name,
                 algorithm_sha256=alg, decision_trace_sha256=trace, runtime_commit=RUNTIME_COMMIT)
        return result
