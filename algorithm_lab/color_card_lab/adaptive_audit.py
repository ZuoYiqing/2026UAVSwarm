"""Verify complete V4 evidence; replay an input-independent panel of rehearsals."""
from argparse import ArgumentParser
from collections import Counter
from hashlib import sha256
from pathlib import Path

from adaptive_agent import bucket
from adaptive_eval import ARMS, FAMILIES, HERE, Harness, play, read, score, signature, summarize
from adaptive_train import design, policy
from confirm_audit import read_one, require
from confirm_eval import encode
from decision import decide
from experience import digest


def verify_selections(raw, arm):
    records = {row["unit"]: row for row in raw.get("selector", [])}
    for name, entry in raw["units"].items():
        for step in entry["decisions"]:
            v, decision = step["view"], step["decision"]
            require(digest(v) == step["input_sha256"], "view_changed")
            if arm not in ("wait_only", "inquiry", "adaptive"):
                continue
            b = decide(v)
            if b != decision:
                require(v["owner_epoch"] == 1 and not v["connected"] and b == "work",
                        "non_discretionary_step_changed")
                r = records[name]
                require(r["at_ms"] <= step["at_ms"], "early_intervention")
                if decision == "release":
                    require(arm == "adaptive" and r["choice"].startswith("offer"), "bad_release")
                else:
                    require(decision == "wait" and r["choice"] != "work", "unexpected_choice")
            if name in records and step["at_ms"] == records[name]["at_ms"]:
                require(records[name]["key"] == bucket(v), "context_changed")
        if name in records:
            r = records[name]
            require(r["cap"] == (0 if r["choice"] == "work" else int(r["choice"][-1])),
                    "bad_wait_cap")
    if arm == "wait_only":
        require(not raw["precheck"]["sent"], "unexpected_note")


def audit(root, runtime, family, all_runs=False):
    h = Harness(runtime)
    sign = read(root/"evaluation_lock.json")
    table = policy(root, sign["training_sha256"])
    require(signature(root, sign["training_sha256"]) == sign, "different_lock")
    previous, bg = read(HERE/"memory_v2.json")["tables"], read(HERE/"policy_v1.json")
    inputs = design()["families"][family]
    trials = replays = 0
    rows = []
    counts = Counter()
    for block in range(1, 5):
        folder = root/f"{family}-{block}"
        result = read(folder/"results.json")
        require(result["stamp"] == sign, "changed_shard")
        for j, row in enumerate(result["rows"]):
            i = row["index"]
            cfg = inputs[i-1]["config"]
            require(i == len(rows)+1 and row["config"] == cfg
                    and row["block"] == block == inputs[i-1]["block"], "different_input")
            for arm in ARMS:
                s = row["arms"][arm]
                raw = read_one(folder/f"{i:03}-{arm}.json.gz", s["sha256"])
                require(all(raw["manifest"].get(k, {"cut":"A", "load":"quiet"}.get(k)) == v
                            for k, v in cfg.items()), "different_manifest")
                info = score(h, raw, arm, cfg, table)
                require(s == dict(info, sha256=s["sha256"]), "changed_scores")
                verify_selections(raw, arm)
                if arm == "adaptive":
                    counts.update(item["choice"] for item in raw["selector"])
                trials += 1

                # Replay first and last conditions of every block, all arms;
                # plus the adaptive arm for every condition with a real inquiry.
                if (all_runs or j in (0, len(result["rows"])-1)
                        or (arm == "adaptive" and info["offered"])):
                    repeated = play(h, cfg, arm, table, previous, bg)
                    require(sha256(encode(repeated)).hexdigest() == s["sha256"], "changed_replay")
                    replays += 1
            rows.append(row)
        print(family, block, trials, "replayed", replays, flush=True)
    require(len(rows) == len(inputs), "incomplete_dataset")
    findings = read(root/"summary.json")
    require({k: v for k,v in findings.items() if k != "families"} == sign
            and findings["families"][family] == dict(rows=rows, **summarize(rows)), "bad_summary")
    return dict(trials=trials, replays=replays, selections=dict(counts))


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--runtime", type=Path, required=True)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("family", choices=FAMILIES)
    cli.add_argument("--all", action="store_true")
    a = cli.parse_args()
    print(audit(a.out, a.runtime, a.family, a.all))
