"""Frozen, local-only card comparisons. One output shard per family and block."""
from argparse import ArgumentParser
from pathlib import Path

from adaptive_design import ARMS, FAMILIES
from adaptive_score import summarize
from adaptive_train import PLAN, design, experiment, lock, policy
from confirm_eval import file_hash, stats, run, save_raw
from decision import decide
from harness import Harness
from memory_fit import HERE
from study_cards import read, save


def signature(out, sha):
    policy(out, sha)
    sources = {f: file_hash(f) for f in ("adaptive_eval.py", "adaptive_score.py")}
    return dict(execution_authorized=False, protocol_sha256=PLAN, training_sha256=sha,
                training_lock=lock(), evaluation_sources=sources)


def play(h, cfg, name, table, previous, background):
    if name in ("adaptive", "inquiry", "wait_only"):
        return experiment(h, cfg, table, previous["memory"], name)
    return run(h, cfg, name, previous, background)


def score(h, raw, name, cfg, table):
    adaptive = name in ("adaptive", "inquiry", "wait_only")
    role = ("gate" if name == "adaptive" else "traffic") if adaptive else name
    summary = stats(h, raw, role, cfg)
    summary["selector"] = raw.get("selector", [])
    if not adaptive:
        return summary
    if (raw["manifest"]["policy"] != name or (name == "wait_only" and summary["note_count"])
            or (name != "adaptive" and summary["consumed"])):
        raise ValueError("wrong_ablation")
    observed = {r["unit"]: r for r in raw["selector"]}
    if len(observed) != len(raw["selector"]):
        raise ValueError("duplicate_slot")
    for unit, u in raw["units"].items():
        eligible = []
        for d in u["decisions"]:
            v = d["view"]
            if v["owner_epoch"] == 1 and not v["connected"] and decide(v) == "work":
                eligible.append(d)
        if bool(eligible) != (unit in observed):
            raise ValueError("missing_or_extra_choice")
        if eligible:
            entry, first = observed[unit], eligible[0]
            row = table.get(entry["key"], {"choice": "work", "support": 0})
            if (entry["at_ms"] != first["at_ms"] or entry["input_sha256"] != first["input_sha256"]
                    or row["choice"] != entry["choice"] or row["support"] != entry["support"]
                    or sum(d["decision"] == "wait" for d in eligible) != entry["waited"]
                    or entry["waited"] > entry["cap"]):
                raise ValueError("selector_not_reproducible")
    return summary


def evaluate(runtime, out, sha, family, block):
    h = Harness(runtime)
    stamped = signature(out, sha)
    if read(out/"evaluation_lock.json") != stamped or block not in range(1, 5):
        raise ValueError("mismatched_lock")
    learned = policy(out, sha)
    past = read(HERE/"memory_v2.json")["tables"]
    background = read(HERE/"policy_v1.json")
    folder = out/f"{family}-{block}"
    folder.mkdir()
    rows = []
    for i, case in enumerate(design()["families"][family], 1):
        if case["block"] != block:
            continue
        cfg, arms = case["config"], {}
        for name in ARMS:
            raw = play(h, cfg, name, learned, past, background)
            record = score(h, raw, name, cfg, learned)
            record["sha256"] = save_raw(folder/f"{i:03}-{name}.json.gz", raw)
            arms[name] = record
        a, b = arms["adaptive"], arms["inquiry"]
        if any(a[k] != b[k] for k in ("note_count", "note_bytes", "delivered_ms", "ready", "confirmed")):
            raise ValueError("probe_control_mismatch")
        rows.append(dict(index=i, **case, arms=arms))
        if len(rows) % 12 == 0:
            print(family, block, len(rows), flush=True)
    if stamped != signature(out, sha):
        raise ValueError("changed_while_scoring")
    save(folder/"results.json", dict(stamp=stamped, rows=rows))
    print(family, block, "complete", flush=True)

def join(out, sha):
    frozen = signature(out, sha)
    if read(out/"evaluation_lock.json") != frozen:
        raise ValueError("wrong_evaluation_lock")
    families = {}
    for name in FAMILIES:
        all_rows = []
        for b in range(1, 5):
            shard = read(out/f"{name}-{b}/results.json")
            if shard["stamp"] != frozen:
                raise ValueError("mixed_versions")
            all_rows.extend(shard["rows"])
        if [dict(block=r["block"],config=r["config"]) for r in all_rows] != design()["families"][name]:
            raise ValueError("changed_cases")
        families[name] = dict(rows=all_rows, **summarize(all_rows))
    print("SUMMARY", save(out/"summary.json", dict(frozen, families=families)))


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("freeze", "evaluate", "join"))
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--runtime", type=Path)
    cli.add_argument("--block", type=int)
    cli.add_argument("--training-sha", required=True)
    args = cli.parse_args()
    if args.action == "freeze":
        print("EVAL_LOCK", save(args.out/"evaluation_lock.json", signature(args.out, args.training_sha)))
    elif args.action == "evaluate":
        if not args.runtime or not args.block:
            cli.error("--runtime and --block required")
        for family in FAMILIES:
            evaluate(args.runtime, args.out, args.training_sha, family, args.block)
    else:
        join(args.out, args.training_sha)
