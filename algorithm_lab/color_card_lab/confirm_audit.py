"""Cross-check all saved card rehearsals, replaying the distinct precheck decisions."""
from argparse import ArgumentParser
import gzip
from hashlib import sha256
import json
from pathlib import Path

from confirm_eval import ARMS, FAMILIES, HERE, NEW, Harness, design, encode, locked, read, run, stats
from confirm_report import checked, passed
from study_cards import aggregate


def require(ok, why):
    if not ok:
        raise ValueError(why)


def read_one(path, sha):
    with gzip.open(path, "rb") as source:
        data = source.read()
    require(sha256(data).hexdigest() == sha, "changed_raw_record")
    return json.loads(data)


def audit(root, runtime, *, replay_all=False):
    h = Harness(runtime)
    doc = checked(root/"summary.json")
    stamp = read(root/"lock.json")
    require(stamp == locked() == {k: v for k, v in doc.items() if k != "families"}, "changed_lock")
    tables = read(HERE/"memory_v2.json")["tables"]
    background = read(HERE/"policy_v1.json")
    count = replays = 0
    for name in FAMILIES:
        group = doc["families"][name]
        held = read(root/name/"results.json")
        require(held == dict(group, lock=stamp), "different_summary")
        require(group["totals"] == aggregate(group["rows"]), "different_totals")
        for index, (row, cfg) in enumerate(zip(group["rows"], design()["cases"][name], strict=True), 1):
            require(row["index"] == index and row["config"] == cfg, "case_mismatch")
            for arm in ARMS:
                counter = row["arms"][arm]
                raw = read_one(root/name/f"{index:02}-{arm}.json.gz", counter["sha256"])
                actual = stats(h, raw, arm, cfg)
                require(counter == dict(actual, sha256=counter["sha256"]), "different_score")
                require(all(raw["manifest"].get(k, {"cut": "A", "load": "quiet"}.get(k)) == v
                            for k, v in cfg.items()), "configuration_not_applied")
                count += 1
                if replay_all or arm in NEW and counter["offered"]:
                    also = run(h, cfg, arm, tables, background)
                    require(sha256(encode(also)).hexdigest() == counter["sha256"], "different_replay")
                    replays += 1
            gate, traffic = (row["arms"][a] for a in ("gate", "traffic"))
            require(all(gate[k] == traffic[k] for k in
                        ("note_count", "note_bytes", "offered", "asked", "ready",
                         "confirmed", "delivered", "delivered_ms")), "traffic_not_matched")
        print(name, "trials", count, "replayed", replays, "beats_B", passed(group), flush=True)
    return count, replays


if __name__ == "__main__":
    p = ArgumentParser(description=__doc__)
    p.add_argument("--out", type=Path, required=True)
    p.add_argument("--runtime", type=Path, required=True)
    p.add_argument("--all", action="store_true", help="also regenerate the four earlier arms and quiet runs")
    args = p.parse_args()
    audit(args.out, args.runtime, replay_all=args.all)
