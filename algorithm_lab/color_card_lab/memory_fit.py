"""Fit paired decisions on development tapes, never the held-out inputs."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import json

from card_memory import CardMemory, fit
from experience import digest
from harness import Harness
from memory_design import protocol
from slips import run_case
from study_cards import B, measure, save
from transfer_metrics import trace

HERE = Path(__file__).parent
PLAN_SHA = "aef2fc60195ea045a54f96680d6f797e62abae2380e716f6acb18935c62e9c9f"
SOURCES = ("memory_design.py", "memory_fit.py", "slips.py", "harness.py", "decision.py",
           "card_memory.py", "transfer_metrics.py", "study_cards.py", "experience.py",
           "policy_v1.json", "episode.py", "history.py")


def fingerprints():
    return {f: sha256((HERE / f).read_bytes().replace(b"\r\n", b"\n")).hexdigest() for f in SOURCES}


def plan():
    data = (HERE / "memory_protocol.json").read_bytes().replace(b"\r\n", b"\n")
    if sha256(data).hexdigest() != PLAN_SHA or json.loads(data) != protocol():
        raise ValueError("design_changed")
    return json.loads(data)


def check(report, cfg):
    for unit, node, size in [("blue", "A", 12), ("green", "B", 6), ("red", "C", 8)]:
        if report["units"][unit]["cards"] != [(cfg["seed"] + 7*i + ord(node)) % 41
                                               for i in range(size)]:
            raise ValueError("different_cards")
    return trace(report)


def prefix(report, hit):
    """Compare all three streams before the intervention; only blue acts first at t."""
    d = report["units"]["blue"]["decisions"][hit["step"]-1]
    t = d["at_ms"]
    if (d["input_sha256"] != hit["input_digest"] or digest(d["view"]) != hit["input_digest"]
            or d["decision"] != hit["choice"]):
        raise ValueError("probe_position_changed")
    units = {}
    for name, unit in report["units"].items():
        units[name] = {field: [e for e in unit[field] if e["at_ms"] < t]
                       for field in ("decisions", "events")}
        units[name].update(received=[e for e in unit["received"] if e["seen_ms"] <= t],
                           grants=[g for g in unit["grants"] if g["at_ms"] <= t])
    tape = [(m["sha256"], m["sent_ms"], [s for s in m["seen_ms"] if s <= t])
            for m in report["transport"]["log"] if m["sent_ms"] < t]
    return digest([t, hit["input_digest"], hit["key"], units, tape])


def outcome(h, report, cfg):
    chain = check(report, cfg)
    stats = measure(h, report)
    return dict(verified=stats["verified"], by_deadline=stats["by_deadline"],
                observed_by_deadline=stats["observed_by_deadline"],
                negative_offline_work=-stats["offline_work"], transfer=chain,
                sha256=digest(report))


def train(h, root):
    p = plan()
    root.mkdir(parents=True)
    sign = fingerprints()
    data = {mode: [] for mode in ("early", "memory")}
    # Both work probes take exactly B's decisions. A raw B replay is the prefix authority.
    for index, cfg in enumerate(p["development"], 1):
        spec = dict(cfg, policy=B)
        base = run_case(h, spec)
        work = outcome(h, base, cfg)
        for mode in data:
            scanner = CardMemory(mode, probe="work")
            for d in base["units"]["blue"]["decisions"]:
                if scanner(d["view"]) != d["decision"]:
                    raise ValueError("different_baseline")
            if scanner.record is None:
                continue
            hit = scanner.record
            before = prefix(base, hit)
            arms = {"work": work}
            for label in ("wait", "release"):
                probe = CardMemory(mode, probe=label)
                candidate = run_case(h, spec, probe)
                if probe.record is None or prefix(candidate, probe.record) != before:
                    raise ValueError("counterfactual_leak")
                arms[label] = outcome(h, candidate, cfg)
            data[mode].append(dict(index=index, key=hit["key"], step=hit["step"],
                                   prefix_sha256=before, arms=arms))
        if index % 36 == 0:
            print("development", index, flush=True)
    tables = {k: fit(v) for k, v in data.items()}
    if sign != fingerprints():
        raise ValueError("changed_during_fit")
    memory = dict(protocol_sha256=PLAN_SHA, sources=sign, tables=tables,
                  execution_authorized=False, evidence_sha256=save(root/"contrasts.json", data))
    print("eligible", {k: len(v) for k, v in data.items()})
    print("FROZEN_MEMORY", save(root/"memory.json", memory))


def load_memory(root, expected):
    data = (root/"memory.json").read_bytes()
    memory = json.loads(data)
    rows = (root/"contrasts.json").read_bytes()
    if (sha256(data).hexdigest() != expected or memory["sources"] != fingerprints()
            or memory["protocol_sha256"] != PLAN_SHA or memory["execution_authorized"] is not False
            or sha256(rows).hexdigest() != memory["evidence_sha256"]
            or memory["tables"] != {k: fit(v) for k, v in json.loads(rows).items()}):
        raise ValueError("memory_mismatch")
    return memory["tables"]


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--runtime", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    args = cli.parse_args()
    train(Harness(args.runtime), args.out)
