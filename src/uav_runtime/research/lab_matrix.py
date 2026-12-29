"""Reproducible offline paired study; stdout summary, optional local rows and raw runs."""
from __future__ import annotations

import argparse
from collections import defaultdict
from hashlib import sha256
import json
from pathlib import Path

from .lab import CASES, POLICIES, PROFILES, run_lab
from .review import review_bytes


def scenarios():
    # Only change one factor in a named contrast. The 90 base cases use seed 17.
    for profile in PROFILES:
        cuts = ("A", "B", "C", "all") if profile in ("partition", "blackout") else ("A",)
        loads = ("quiet", "full", "sampled") if profile in ("clean", "limited") else ("quiet",)
        seeds = range(17, 27) if profile == "lossy" else [17]
        for seed in seeds:
            for cut in cuts:
                for load in loads:
                    for case_id in CASES:
                        for policy in POLICIES:
                            yield dict(profile=profile, policy=policy, case_id=case_id,
                                       seed=seed, cut=cut, load=load)


def summarize(report):
    """All perspectives used here are retrospective. Never feed a metric back."""
    m = report["manifest"]
    tr = report["transport"]
    stats = tr["stats"]
    waits = [p["tx_start_ns"] - p["sent_ms"] * 1_000_000 for p in tr["log"] if "tx_start_ns" in p]
    units = list(report["units"].values())
    scores = [u["score"] for u in units]
    scope = m.get("cut", "A")
    recovery = None
    if m["profile"] == "partition":
        for frame in report["frames"]:
            if frame["at_ms"] < 4000:
                continue
            if all(row["ground"]["status"] in ("known", "reported_terminal")
                   and row["local"]["decision"] not in ("release", "released")
                   and all(row["ground"][k] == row["local"][k] for k in ("node", "owner_epoch", "completed"))
                   for row in frame["units"]):
                recovery = frame["at_ms"] - 4000
                break
    grants = [g for u in units for g in u["grants"]]
    # Keep missing products null; don't turn censored results into zero latency.
    return {
        "run_id": m["run_id"], "profile": m["profile"], "case_id": m["case_id"],
        "policy": m["policy"], "seed": m["seed"], "cut": scope, "load": m.get("load", "quiet"),
        **report["summary"], "recovery_ms": recovery,
        "recovery_censored": m["profile"] == "partition" and recovery is None,
        "observed_by_deadline": sum(s["verified"] and s["verified_ms"] <= m["deadline_ms"] for s in scores),
        "local_ms": {s["unit_id"]: s["local_completed_ms"] for s in scores},
        "verified_ms": {s["unit_id"]: s["verified_ms"] for s in scores},
        "unknown_unit_ms": sum(s["unknown_ms"] for s in scores),
        "grant_ms": [g["at_ms"] for g in grants],
        "sent": stats["sent"], "offered_bytes": stats["bytes"], "dropped": stats["dropped"],
        "queued_at_end": stats["queued"], "max_queue_ms": max(waits, default=0) / 1_000_000,
    }


def study(output=None):
    if output is not None:
        if output.as_posix().startswith("//"):
            raise ValueError("local_output_required")
        output.mkdir()  # New directory only. Never overwrite earlier results.
    rows = []
    groups = defaultdict(list)
    for config in scenarios():
        report = run_lab(**config)
        raw = (json.dumps(report, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n").encode()
        summary = review_bytes(raw)["summary"]
        row = dict(summarize(report), sha256=sha256(raw).hexdigest())
        if summary["verified"] != row["verified"] or summary["owner_changes"] != row["owner_changes"]:
            raise ValueError("lab_recheck_mismatch")
        if output is not None:
            with (output / (row["run_id"] + ".json")).open("xb") as handle:
                handle.write(raw)
        rows.append(row)
        groups[row["profile"], row["policy"]].append(row)
    result = {
        "schema": "distributed-lab-matrix-v1", "execution_authorized": False, "live": False,
        "runs": len(rows), "conflicts": sum(row["conflicts"] for row in rows),
        "score_faults": sum(row["score_faults"] for row in rows),
        "groups": [{
            "profile": k[0], "policy": k[1], "runs": len(v), "units": 3 * len(v),
            **{field: sum(row[field] for row in v) for field in
               ("local_finished", "by_deadline", "observed_by_deadline", "verified", "owner_changes",
                "recovery_censored", "sent", "dropped")},
        } for k, v in groups.items()],
    }
    if output is not None:
        with (output / "matrix.json").open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(dict(result, rows=rows), handle, sort_keys=True, allow_nan=False, indent=2)
            handle.write("\n")
    return result


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--output", type=Path, help="New local directory for all reports and matrix.json")
    result = study(**vars(parser.parse_args(argv)))
    print(json.dumps(result, sort_keys=True))
    return 1 if result["conflicts"] or result["score_faults"] else 0


if __name__ == "__main__":
    raise SystemExit(main())
