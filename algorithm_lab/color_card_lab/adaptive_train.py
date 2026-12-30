"""Paired offline desk interventions. No held-out scores in the training process."""
import argparse
import json
from hashlib import sha256
from pathlib import Path

from adaptive_agent import Selector, bucket, options
from adaptive_design import inputs
from adaptive_fit import fit
from confirm_check import verify
from confirm_eval import file_hash, locked
from confirm_loop import run_confirm
from experience import digest
from harness import Harness
from memory_fit import HERE, check
from slips import run_case
from study_cards import B, measure, read, save

PLAN = "f7abc94f565b594ac2dc18d8133e0bda424fe2ad3194222e15a6e48165eb96c0"
FILES = ("adaptive_agent.py", "adaptive_design.py", "adaptive_fit.py", "adaptive_train.py")
PARTS = 8


def design():
    spec = read(HERE/"adaptive_protocol.json")
    if file_hash("adaptive_protocol.json") != PLAN or spec != inputs():
        raise ValueError("changed_design")
    dev = spec["development"]
    fresh = [r["config"] for cases in spec["families"].values() for r in cases]
    if (len(dev) != 540 or len(fresh) != 408 or len({digest(x) for x in dev + fresh}) != 948
            or {c["seed"] for c in dev} & {c["seed"] for c in fresh}):
        raise ValueError("old_or_duplicate_condition")
    return spec


def lock():
    return dict(plan=PLAN, original=locked(), sources={f: file_hash(f) for f in FILES},
                execution_authorized=False)


def common(raw, unit, t):
    """At t, earlier desks may already have acted or uploaded in A/B/C order."""
    desk = {"blue": "A", "green": "B", "red": "C"}[unit]
    prefix = {}
    for color, data in raw["units"].items():
        # Accepted records belong to the receipt phase of each tick.
        prefix[color] = {
            "events": [e for e in data["events"] if e["at_ms"] < t or
                       e["at_ms"] == t and (e["node"] < desk or e["kind"] == "accepted")],
            "decisions": [d for d in data["decisions"] if d["at_ms"] < t or
                          d["at_ms"] == t and d["view"]["node"] < desk],
            "grants": [g for g in data["grants"] if g["at_ms"] <= t],
            "received": [e for e in data["received"] if e["seen_ms"] <= t]}
    steps = [d for d in raw["units"][unit]["decisions"] if d["at_ms"] == t]
    if len(steps) != 1 or digest(steps[0]["view"]) != steps[0]["input_sha256"]:
        raise ValueError("different_input")
    messages = [(m["sha256"], m["sent_ms"], [z for z in m["seen_ms"] if z <= t])
                for m in raw["transport"]["log"]
                if m["sent_ms"] < t or m["sent_ms"] == t and m["src"] < desk]
    return digest([steps[0]["view"], prefix, messages])


def experiment(h, cfg, selected, prior, mode="adaptive", probe=None):
    agent = Selector(selected, prior, mode, probe)
    raw = run_confirm(h, dict(cfg, policy=B), agent)
    raw["schema"] = "offline-adaptive-card-v4"
    raw["precheck"] = agent.gate.proof()
    raw["selector"] = agent.evidence()
    return raw


def outcome(h, raw, unit):
    info = measure(h, raw)
    choice = next(r for r in raw["selector"] if r["unit"] == unit)
    proof = verify(raw)
    return dict(verified=info["verified"], by_deadline=info["by_deadline"],
                observed_by_deadline=info["observed_by_deadline"], waited=choice["waited"],
                note_count=proof["note_count"])


def study(h, cfg, i, prior):
    base = run_case(h, dict(cfg, policy=B))
    check(base, cfg)
    stats = measure(h, base)
    for unit, data in base["units"].items():
        start = next((s for s in data["decisions"] if s["view"]["owner_epoch"] == 1
                      and s["decision"] == "work" and not s["view"]["connected"]), None)
        if not start:
            continue
        key, t = bucket(start["view"]), start["at_ms"]
        arms = {"work": dict(verified=stats["verified"], by_deadline=stats["by_deadline"],
                             observed_by_deadline=stats["observed_by_deadline"],
                             waited=0, note_count=0)}
        before = common(base, unit, t)
        for trial in options(key)[1:]:
            raw = experiment(h, cfg, {}, prior, probe=(unit, trial))
            step = next(r for r in raw["selector"] if r["unit"] == unit)
            if (step["choice"] != trial or step["at_ms"] != t or step["key"] != key
                    or common(raw, unit, t) != before):
                raise ValueError("unpaired_history")
            arms[trial] = outcome(h, raw, unit)
        yield dict(index=i, seed=cfg["seed"], unit=unit, key=key, at_ms=t,
                   prefix_sha256=before, arms=arms)


def develop(runtime, out, part):
    h = Harness(runtime)
    prior = read(HERE/"memory_v2.json")["tables"]["memory"]
    conditions = design()["development"]
    if read(out/"training_lock.json") != lock() or not 0 <= part < PARTS:
        raise ValueError("bad_training_lock")
    selected = list(enumerate(conditions, 1))[part::PARTS]
    rows = []
    for n, (i, cfg) in enumerate(selected, 1):
        rows += list(study(h, cfg, i, prior))
        if n % 25 == 0:
            print("part", part, n, flush=True)
    if read(out/"training_lock.json") != lock():
        raise ValueError("changed_during_fit")
    save(out/f"part-{part}.json", dict(indices=[i for i,_ in selected], rows=rows))
    print("done", part, len(rows), flush=True)


def collect(out):
    conditions = design()["development"]
    data = []
    for p in range(PARTS):
        segment = read(out/f"part-{p}.json")
        if segment["indices"] != list(range(1+p, len(conditions)+1, PARTS)):
            raise ValueError("development_coverage")
        for r in segment["rows"]:
            if (r["index"] not in segment["indices"] or r["seed"] != conditions[r["index"]-1]["seed"]
                    or set(r["arms"]) != set(options(r["key"]))):
                raise ValueError("wrong_trial")
        data += segment["rows"]
    data.sort(key=lambda r:(r["index"],r["unit"]))
    if read(out/"training_lock.json") != lock():
        raise ValueError("changed_training_lock")
    return dict(lock=lock(), evidence=digest(data), table=fit(data), opportunities=len(data))


def policy(out, sha):
    raw = (out/"selection.json").read_bytes()
    model = json.loads(raw)
    if sha256(raw).hexdigest() != sha or model != collect(out):
        raise ValueError("wrong_frozen_experience")
    return {k: dict(choice=r["choice"], support=r["support"]) for k,r in model["table"].items()}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("freeze", "train", "fit"))
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--runtime", type=Path)
    cli.add_argument("--parts", type=int, nargs="+")
    args = cli.parse_args()
    if args.action == "freeze":
        design()
        args.out.mkdir(parents=True)
        print("LOCK", save(args.out/"training_lock.json", lock()))
    elif args.action == "train":
        if not args.parts or not args.runtime:
            cli.error("--parts and --runtime required")
        for part in args.parts:
            develop(args.runtime, args.out, part)
    else:
        result = collect(args.out)
        print("TRAINED", save(args.out/"selection.json", result))
        print(result["opportunities"], {k: (r["choice"], r["support"]) for k,r in result["table"].items()})
