"""Offline verification of raw per-arm evidence, not an independent ground authority."""
from argparse import ArgumentParser
from hashlib import sha256
import json
from pathlib import Path

from experience import digest
from memory_design import ARMS
from memory_eval import policy
from memory_fit import HERE, PLAN_SHA, load_memory, plan, prefix
from memory_report import read_summary, passes
from study_cards import aggregate
from transfer_metrics import trace

FROZEN = "a1c3778d4b810173ab9b97f2cdd6b67ab806935c7361bc2c4091438ee65799b5"


def require(ok, what):
    if not ok:
        raise ValueError(what)


def audit_raw(raw, arm, stats, cfg, tables):
    m = raw["manifest"]
    require(all(m.get(k, {"cut": "A", "load": "quiet"}.get(k)) == v for k, v in cfg.items()),
            "different_scenario")
    require(m["policy"] == {"A": "pause_on_loss", "B": "bounded_local",
                             "Cplus": "episode_local"}.get(arm, arm), "wrong_arm")
    require(trace(raw) == stats["transfer"], "transfer_changed")
    choose = policy(arm, tables)
    if choose is None:
        from decision import decide
        choose = decide
    else:
        require(m["algorithm_sha256"] == choose.algorithm_sha256, "algorithm_mismatch")
    for key, node, size in [("blue", "A", 12), ("green", "B", 6), ("red", "C", 8)]:
        item = raw["units"][key]
        require(item["cards"] == [(cfg["seed"] + 7*i + ord(node)) % 41 for i in range(size)],
                "wrong_deck")
        for d in item["decisions"]:
            require(d["input_sha256"] == digest(d["view"]) and choose(d["view"]) == d["decision"],
                    "cannot_replay_choice")
    require(getattr(choose, "record", None) == stats["intervention"], "intervention_changed")
    scores = [u["score"] for u in raw["units"].values()]
    for key in ("by_deadline", "verified", "offline_work"):
        require(sum(s[key] for s in scores) == stats[key] == raw["summary"][key], "score_changed")
    require(sum(s["verified"] and s["verified_ms"] <= 6000 for s in scores)
            == stats["observed_by_deadline"], "observation_changed")
    require(not any(s["faults"] for s in scores) and not raw["summary"]["conflicts"],
            "bad_trial")


def audit(root):
    design = plan()
    report = read_summary(root/"summary.json")
    require(report["protocol_sha256"] == PLAN_SHA and report["training_sha256"] == FROZEN
            and sha256((HERE/"memory_v2.json").read_bytes().replace(b"\r\n", b"\n")).hexdigest()
            == FROZEN, "unfrozen_fit")
    lock = json.loads((root/"evaluation_lock.json").read_bytes())
    require(lock == dict(report, families={})
            and lock["evaluator_sha256"] == sha256((HERE/"memory_eval.py").read_bytes()
                                                   .replace(b"\r\n", b"\n")).hexdigest(),
            "evaluation_lock_changed")
    tables = load_memory(root, FROZEN)
    count = 0
    for family, group in report["families"].items():
        require(group["totals"] == aggregate(group["rows"]), "changed_totals")
        for i, row in enumerate(group["rows"], 1):
            cfg = design[family][i-1]
            require(row["config"] == cfg and row["index"] == i, "order_changed")
            for arm in ARMS:
                stats = row["arms"][arm]
                data = (root/family/f"{i:02}-{arm}.json").read_bytes()
                require(sha256(data).hexdigest() == stats["sha256"], "evidence_changed")
                raw = json.loads(data)
                audit_raw(raw, arm, stats, cfg, tables)
                if arm == "B":
                    baseline = raw
                hit = stats["intervention"]
                if hit:
                    require(prefix(raw, hit) == prefix(baseline, dict(hit, choice="work")),
                            "different_prefix")
                count += 1
        print(family, "beats_B", passes(group), "trials_checked", count, flush=True)
    return count


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("root", type=Path)
    audit(cli.parse_args().root)
