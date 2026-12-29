"""Paired reuse, optional counterfactual release, and sealed evaluation on new conditions."""
import argparse
from collections import Counter
from hashlib import sha256
import json
from pathlib import Path
from statistics import median

from decision import decide
from experience import FrozenPolicy, context, digest, fit
from harness import Harness, RUNTIME_COMMIT
from history import MATRIX_SHA256, load_pairs

A, B = "pause_on_loss", "bounded_local"
N = (0, 24, 48, 72)


def save(path, data):
    raw = (json.dumps(data, sort_keys=True, ensure_ascii=False,
                      allow_nan=False, separators=(",", ":")) + "\n").encode()
    with path.open("xb") as f:
        f.write(raw)
    return sha256(raw).hexdigest()


def read(path):
    return json.loads(path.read_bytes())


def spec():
    cases = ("continue", "budget", "handoff")
    fresh = []
    for seed in range(27, 43):
        for case in cases:
            fresh.append(dict(seed=seed, case_id=case, cut="A", profile="lossy",
                              load="quiet" if seed < 39 else "full"))
    for profile in ("partition", "blackout"):
        for cut in ("A", "B", "C", "all"):
            for case in cases:
                fresh.append(dict(profile=profile, case_id=case, cut=cut, seed=43, load="sampled"))
    assert len(fresh) == len({digest(c) for c in fresh}) == 72
    return dict(matrix_sha256=MATRIX_SHA256, runtime=RUNTIME_COMMIT, test=fresh,
                checkpoints=list(N), execution_authorized=False, cold="wait",
                training_order="SHA256 of pause run ID, ascending",
                learner=fit([]), source={file: sha256(Path(__file__).with_name(file).read_bytes()
                                         .replace(b"\r\n", b"\n")).hexdigest() for file in
                                         ("experience.py", "decision.py", "harness.py", "history.py",
                                          "study_cards.py")})


def config(report):
    m = report["manifest"]
    return dict(profile=m["profile"], case_id=m["case_id"], seed=m["seed"],
                cut=m.get("cut", "A"), load=m.get("load", "quiet"))


def outcomes(report, unit):
    score = report["units"][unit]["score"]
    if report["summary"]["conflicts"] or report["summary"]["score_faults"]:
        raise ValueError("conflicting_experiment")
    return dict(verified=int(score["verified"]), by_deadline=int(score["by_deadline"]),
                known_by_six=int(score["verified"] and score["verified_ms"] <= 6000),
                local_finished=int(score["local_completed_ms"] is not None),
                negative_offline_cost=-score["offline_work"])


def shared_start(a, b, unit):
    """Only a common local prefix followed by simultaneous pause/work qualifies."""
    for left, right in zip(a["units"][unit]["decisions"], b["units"][unit]["decisions"]):
        v = right["view"]
        if left["at_ms"] != right["at_ms"] or dict(left["view"], policy=B) != v:
            return None
        if left["decision"] != right["decision"]:
            if (left["decision"], right["decision"]) == ("wait", "work"):
                return right
            return None
    return None


def release_probe(view):
    """Extra arm on historical blue owner only; actual grant remains with ground."""
    if (view["node"] == "A" and view["unit_id"] == "blue" and view["owner_epoch"] == 1
            and not view["connected"] and view["local_ready"] and view["offline_budget"] > 0):
        return "release"
    return decide(view)


release_probe.policy_name = "release_probe"


def collect(index, a, b, h, folder):
    rows = []
    for unit in sorted(a["units"]):
        step = shared_start(a, b, unit)
        if not step:
            continue
        view = step["view"]
        scores = {"wait": outcomes(a, unit), "work": outcomes(b, unit)}
        row = dict(pair=index, unit=unit, context=context(view), at_ms=step["at_ms"],
                   view=view, outcomes=scores, old_ids=[r["manifest"]["run_id"] for r in (a, b)])
        if row["context"].startswith("blue_A/"):
            probe = h.run(dict(config(b), policy=B), release_probe)
            start = next(d for d in probe["units"][unit]["decisions"] if d["decision"] == "release")
            if start["view"] != view or start["at_ms"] != step["at_ms"]:
                raise ValueError("release_probe_prefix_changed")
            scores["release"] = outcomes(probe, unit)
            row["probe_sha256"] = save(folder / f"probe-{index}.json", probe)
            row["grants"] = len(probe["units"][unit]["grants"])
        rows.append(row)
    return rows

def measure(h, report):
    stats = h.summarize(report)
    if stats["score_faults"] or stats["conflicts"] or report["execution_authorized"] or report["live"]:
        raise ValueError("invalid_scoring_or_scope")
    counts = Counter()
    for record in report["units"].values():
        for d in record["decisions"]:
            v = d["view"]
            if not v["local_ready"]:
                counts["mandatory_release"] += 1
            elif d["decision"] == "release":
                counts["voluntary_release"] += 1
            elif not v["connected"] and v["offline_budget"] > 0:
                counts["available_" + d["decision"]] += 1
            elif not v["connected"]:
                counts["empty_wait"] += 1
    stats["choices"] = counts
    stats["accepted"] = sum(e["kind"] == "accepted" and e["owner_epoch"] > 1
                            for unit in report["units"].values() for e in unit["events"])
    return stats


def aggregate(rows):
    result = {}
    for name in rows[0]["arms"]:
        samples = [r["arms"][name] for r in rows]
        sums = {key: sum(r[key] for r in samples) for key in (
            "local_finished", "verified", "observed_by_deadline", "by_deadline", "offline_work",
            "owner_changes", "accepted", "conflicts", "score_faults")}
        counts = Counter()
        for r in samples:
            counts.update(r["choices"])
        sums.update(units=3*len(samples), choices=dict(counts))
        result[name] = sums
    return result


def pair_comparison(rows, name):
    counts = Counter()
    matched = []
    for row in rows:
        a, c = row["arms"][name], row["arms"]["C72"]
        for field in ("verified", "by_deadline", "offline_work"):
            result = "more" if c[field] > a[field] else "less" if c[field] < a[field] else "equal"
            counts[field + "_" + result] += 1
        for unit, t in c["verified_ms"].items():
            if t is not None and a["verified_ms"][unit] is not None:
                matched.append(t-a["verified_ms"][unit])
    return dict(paired_runs=dict(counts), both_verified=len(matched),
                median_verified_ms_delta=median(matched) if matched else None,
                slower=sum(t > 0 for t in matched), faster=sum(t < 0 for t in matched))


def summarize(rows):
    return dict(totals=aggregate(rows), compared_to={name:pair_comparison(rows, name) for name in "AB"},
                strata={key:aggregate([r for r in rows if r["stratum"] == key])
                        for key in sorted({r["stratum"] for r in rows})})


def stratum(cfg):
    return cfg["profile"] + "-" + cfg["load"]


def train(h, root, folder, frozen):
    pairs = load_pairs(root)
    ordered = sorted(pairs, key=lambda pair: sha256(pair[0]["manifest"]["run_id"].encode()).digest())
    if {digest(config(a)) for a, _ in ordered} & {digest(c) for c in frozen["test"]}:
        raise ValueError("scenario_overlap")
    folder.mkdir()
    observations = []
    tables = {"0":fit([])}
    for i, (a, b) in enumerate(ordered, 1):
        observations.extend(collect(i, a, b, h, folder))
        if i in N:
            tables[str(i)] = fit(observations)
    artifact = dict(tables=tables, learning_rows=observations, frozen_digest=digest(frozen),
                    execution_authorized=False, pair_ids=[a["manifest"]["run_id"] for a,b in ordered])
    print("Training pairs", len(ordered), "matched local contrasts", len(observations),
          "probes", sum("probe_sha256" in r for r in observations), flush=True)
    print("FROZEN_TABLES", save(folder / "training.json", artifact), flush=True)


def evaluate(h, root, out, frozen, training_sha):
    data = (out / "learn/training.json").read_bytes()
    if sha256(data).hexdigest() != training_sha:
        raise ValueError("wrong_training_bytes")
    training = json.loads(data)
    if training["frozen_digest"] != digest(frozen):
        raise ValueError("wrong_plan")
    models = {}
    for n in N:
        table = training["tables"][str(n)]
        if table != json.loads(json.dumps(fit([r for r in training["learning_rows"] if r["pair"] <= n]))):
            raise ValueError("checkpoint_mismatch")
        models[f"C{n}"] = FrozenPolicy(table)
    old = load_pairs(root)
    for group, cases in (("historical", old), ("unseen", frozen["test"])):
        dest = out / group
        dest.mkdir()
        rows = []
        for i, pair in enumerate(cases, 1):
            if group == "historical":
                a, b = pair
                cfg = config(a)
            else:
                cfg = pair
                a, b = (h.run(dict(cfg, policy=p)) for p in (A, B))
            if any(a["units"][unit]["cards"] != b["units"][unit]["cards"] for unit in a["units"]):
                raise ValueError("unpaired_inputs")
            arms = {"A": measure(h, a), "B": measure(h, b)}
            for key, model in models.items():
                if key != "C72" and group == "historical":
                    continue
                report = h.run(dict(cfg, policy=B), model)
                for unit in report["units"]:
                    if report["units"][unit]["cards"] != a["units"][unit]["cards"]:
                        raise ValueError("training_policy_changed_input")
                arms[key] = measure(h, report)
                if key == "C72":
                    arms[key]["sha256"] = save(dest / f"{i:02}-C72.json", report)
            if group == "unseen":
                for label, report in (("A", a), ("B", b)):
                    arms[label]["sha256"] = save(dest / f"{i:02}-{label}.json", report)
            rows.append(dict(index=i, config=cfg, stratum=stratum(cfg), arms=arms))
            if i % 12 == 0:
                print(group, i, flush=True)
        summary = summarize(rows)
        save(dest / "summary.json", dict(**summary, rows=rows, training_sha256=training_sha,
                                        protocol=digest(frozen), execution_authorized=False))
        print(group, summary["totals"], flush=True)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("phase", choices=("freeze", "train", "evaluate"))
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--history", type=Path)
    parser.add_argument("--runtime", type=Path)
    parser.add_argument("--training-sha")
    args = parser.parse_args()
    if args.phase == "freeze":
        args.out.mkdir(parents=True)
        print("PROTOCOL", save(args.out/"protocol.json", spec()))
        return
    if not args.runtime or not args.history:
        parser.error("--runtime and --history required")
    frozen = read(args.out/"protocol.json")
    if frozen != spec():
        raise ValueError("protocol_or_source_changed")
    h = Harness(args.runtime)
    if args.phase == "train":
        train(h, args.history, args.out / "learn", frozen)
    else:
        evaluate(h, args.history, args.out, frozen, args.training_sha)


if __name__ == "__main__":
    main()
