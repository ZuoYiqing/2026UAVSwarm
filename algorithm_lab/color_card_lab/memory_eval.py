"""Single frozen, matched comparison. No examples or scores flow into the policies."""
from argparse import ArgumentParser
from hashlib import sha256
from pathlib import Path
import json

from card_memory import CardMemory
from episode import EpisodePolicy
from harness import Harness
from memory_design import ARMS
from memory_fit import HERE, PLAN_SHA, check, load_memory, plan, prefix
from slips import run_case
from study_cards import A, B, aggregate, measure, save


def policy(name, tables):
    if name == "Cplus":
        return EpisodePolicy(json.loads((HERE/"policy_v1.json").read_bytes()))
    if name in ("A", "B"):
        return None
    return CardMemory(name, tables["early" if name == "early" else "memory"])


def evaluate(h, out, expected):
    tables = load_memory(out, expected)
    design = plan()
    test_code = sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()
    report = dict(protocol_sha256=PLAN_SHA, training_sha256=expected, evaluator_sha256=test_code,
                  execution_authorized=False, families={})
    save(out/"evaluation_lock.json", report)
    for group in ("native", "extended"):
        folder = out/group
        folder.mkdir()
        rows = []
        for i, cfg in enumerate(design[group], 1):
            arms = {}
            for arm in ARMS:
                choose = policy(arm, tables)
                raw = run_case(h, dict(cfg, policy=A if arm == "A" else B), choose)
                transfer = check(raw, cfg)
                stats = measure(h, raw)
                record = getattr(choose, "record", None)
                if arm == "B":
                    baseline = raw
                if arm in ("early", "memory_no", "memory"):
                    if record:
                        original = dict(record, choice="work")
                        if prefix(baseline, original) != prefix(raw, record):
                            raise ValueError("different_pre_choice_state")
                    if bool(record and record["choice"] == "release") != (transfer["kind"] == "voluntary"):
                        raise ValueError("misclassified_transfer")
                    if arm == "memory_no" and transfer["kind"] == "voluntary":
                        raise ValueError("unexpected_transfer")
                stats.update(transfer=transfer, intervention=record,
                             sha256=save(folder/f"{i:02}-{arm}.json", raw))
                arms[arm] = stats
            r, s = [arms[k]["intervention"] for k in ("memory_no", "memory")]
            if (bool(r) != bool(s) or (r and (r["input_digest"] != s["input_digest"]
                    or s["choice"] != "release" and r != s))):
                raise ValueError("inconsistent_ablation")
            rows.append(dict(index=i, config=cfg, arms=arms))
            if i % 12 == 0:
                print(group, i, flush=True)
        report["families"][group] = dict(rows=rows, totals=aggregate(rows))
    if (tables != load_memory(out, expected) or plan() != design
            or sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest() != test_code):
        raise ValueError("locked_files_changed")
    print("SUMMARY", save(out/"summary.json", report))


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--runtime", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--training-sha", required=True)
    args = cli.parse_args()
    evaluate(Harness(args.runtime), args.out, args.training_sha)
