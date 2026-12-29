"""Paper sorting only. Freeze inputs and source, run by family, never overwrite."""
import argparse
from collections import Counter
import gzip
from hashlib import sha256
import json
from pathlib import Path

from confirm_agent import Precheck
from confirm_check import verify
from confirm_design import ARMS, FAMILIES, design
from confirm_loop import run_confirm
from memory_eval import policy
from memory_fit import HERE, check, fingerprints
from harness import Harness
from slips import run_case
from study_cards import A, B, aggregate, measure, read, save

PROTOCOL = "7f94fbf1d7cc316c22677e057ba622f1201316bafc9a65b46e4c828e12ee3654"
NEW = ("gate", "traffic", "combined")
FLAGS = ("offered", "asked", "ready", "confirmed", "delivered", "consumed")
SOURCES = ("confirm_design.py", "confirm_loop.py", "confirm_agent.py", "confirm_check.py",
           "confirm_eval.py", "memory_eval.py", "memory_v2.json")


def file_hash(name):
    return sha256((HERE/name).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def locked():
    plan = read(HERE/"confirm_protocol.json")
    mem = read(HERE/"memory_v2.json")
    if (file_hash("confirm_protocol.json") != PROTOCOL or plan != design()
            or mem["sources"] != fingerprints() or file_hash("memory_v2.json") != plan["memory_sha256"]):
        raise ValueError("changed_design_memory_or_sources")
    sources = {f: file_hash(f) for f in SOURCES}
    return dict(protocol_sha256=PROTOCOL, sources=sources, execution_authorized=False)


def encode(obj):
    return (json.dumps(obj, ensure_ascii=False, separators=(",", ":"), sort_keys=True,
                       allow_nan=False) + "\n").encode()


def save_raw(path, report):
    data = encode(report)
    with path.open("xb") as stream:
        stream.write(gzip.compress(data, compresslevel=1, mtime=0))
    return sha256(data).hexdigest()


def run(h, cfg, arm, tables, background):
    settings = dict(cfg, policy=A if arm == "A" else B)
    if arm not in NEW:
        return run_case(h, settings, policy(arm, tables))
    agent = Precheck(arm, tables["memory"], background)
    raw = run_confirm(h, settings, agent)
    raw["precheck"] = agent.proof()
    raw["schema"] = "offline-card-precheck-v3"
    return raw


def stats(h, raw, arm, cfg):
    info = measure(h, raw)
    transfer = check(raw, cfg)
    if arm in NEW:
        audit = verify(raw)
        if raw["precheck"]["mode"] != arm or audit["transfer"] != transfer:
            raise ValueError("wrong_precheck")
        reasons = Counter(e["reason"] for e in raw["precheck"]["events"])
        if reasons["accepted_precheck"] != int(audit["consumed"]):
            raise ValueError("conflicting_precheck")
        info.update(audit, reasons=dict(reasons))
    else:
        info.update(dict.fromkeys(FLAGS, False))
        info.update(transfer=transfer, note_bytes=0, note_count=0, delivered_ms=None, reasons={})
    return info

def evaluate(h, out, family, archive=None):
    sign = locked()
    if sign != read(out/"lock.json"):
        raise ValueError("lock_changed")
    previous = None
    if family.startswith("previous_") and archive:
        data = (archive/"summary.json").read_bytes()
        if sha256(data).hexdigest() != design()["old_summary_sha256"]:
            raise ValueError("unrecognized_v2_evidence")
        previous = json.loads(data)["families"][family.split("_")[1]]["rows"]
    folder = out/family
    folder.mkdir()
    tables, background = read(HERE/"memory_v2.json")["tables"], read(HERE/"policy_v1.json")
    rows = []
    for i, cfg in enumerate(design()["cases"][family], 1):
        arms = {}
        for arm in ARMS:
            raw = run(h, cfg, arm, tables, background)
            result = stats(h, raw, arm, cfg)
            result["sha256"] = save_raw(folder/f"{i:02}-{arm}.json.gz", raw)
            if previous and arm not in NEW and (previous[i-1]["config"] != cfg
                    or previous[i-1]["arms"][arm]["sha256"] != result["sha256"]):
                raise ValueError("v2_baseline_not_reproduced")
            arms[arm] = result
        if any(arms["gate"][k] != arms["traffic"][k] for k in
               ("note_count", "note_bytes", "offered", "asked", "ready", "confirmed", "delivered_ms")):
            raise ValueError("different_probe_traffic")
        rows.append(dict(index=i, config=cfg, arms=arms))
        if not i % 12:
            print(family, i, flush=True)
    if locked() != sign:
        raise ValueError("evaluation_inputs_changed")
    save(folder/"results.json", dict(rows=rows, totals=aggregate(rows),
                                     v2_checked=previous is not None, lock=sign))


def join(out):
    lock = locked()
    if read(out/"lock.json") != lock:
        raise ValueError("unfrozen")
    families = {}
    for name in FAMILIES:
        group = read(out/name/"results.json")
        if (group.pop("lock") != lock or [r["config"] for r in group["rows"]] != design()["cases"][name]
                or group["totals"] != aggregate(group["rows"])):
            raise ValueError("wrong_group")
        families[name] = group
    print("SUMMARY", save(out/"summary.json", dict(lock, families=families)))


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("action", choices=("freeze", *FAMILIES, "join"))
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--runtime", type=Path)
    cli.add_argument("--archive", type=Path, help="Optional prior V2 archive to cross-check")
    args = cli.parse_args()
    if args.action == "freeze":
        args.out.mkdir(parents=True)
        print("LOCK", save(args.out/"lock.json", locked()))
    elif args.action == "join":
        join(args.out)
    else:
        if not args.runtime:
            cli.error("family run requires --runtime")
        evaluate(Harness(args.runtime), args.out, args.action, args.archive)
