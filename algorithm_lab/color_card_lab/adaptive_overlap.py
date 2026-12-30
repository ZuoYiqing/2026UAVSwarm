"""Descriptive overlap audit for the V4 held-out cards; not training data."""
from collections import Counter
from argparse import ArgumentParser
from pathlib import Path
from hashlib import sha256
import json

from adaptive_design import FAMILIES
from confirm_audit import read_one
from experience import digest
from study_cards import read, save

PREVIOUS = "74fa03a5909a33763601a00eb5920133990af3682ae531336152072b63010823"


def observed(raw):
    """All original desk decisions until each desk stops; no cards, seed or ground truth."""
    views, cut = {}, []
    for name, data in raw["units"].items():
        desk = [d["view"] for d in data["decisions"] if d["view"]["owner_epoch"] == 1]
        views[name] = digest(desk)
        for i, v in enumerate(desk, 1):
            if not v["connected"] and v["local_ready"] and v["offline_budget"] > 0:
                cut.append(digest(desk[:i]))
                break
    missed = [[r["received_ms"], r["dst"], r["stream"], r["unit_id"], r["sent_ms"]]
              for r in raw["transport"].get("slipped_acks", [])]
    return digest(views), cut, digest(missed) if missed else None

def adjudicate(root, previous):
    archived = (previous/"summary.json").read_bytes()
    if sha256(archived).hexdigest() != PREVIOUS:
        raise ValueError("unexpected_previous_report")
    previous_families = json.loads(archived)["families"]
    new = read(root/"summary.json")["families"]
    result = {}
    for family in FAMILIES:
        histories, before, slips = set(), set(), set()
        for prefix in ("fresh_", "previous_"):
            key = prefix + family
            for row in previous_families[key]["rows"]:
                record = read_one(previous/key/f"{row['index']:02}-B.json.gz", row["arms"]["B"]["sha256"])
                full, starts, omitted = observed(record)
                histories.add(full)
                before.update(starts)
                if omitted is not None:
                    slips.add(omitted)
        here, beginnings, ignored = [], [], []
        for row in new[family]["rows"]:
            folder = root/f"{family}-{row['block']}"
            record = read_one(folder/f"{row['index']:03}-B.json.gz", row["arms"]["B"]["sha256"])
            full, starts, omitted = observed(record)
            here.append(full)
            beginnings.extend(starts)
            if omitted:
                ignored.append(omitted)
        result[family] = {key: dict(n=len(values), unique=len(set(values)),
                                    matched_v3=sum(item in prior for item in values))
                          for key, values, prior in [("team_views", here, histories),
                                                     ("first_chance", beginnings, before),
                                                     ("ack_slips", ignored, slips)]}
    return result


def credit(rows):
    """Compare labels per colour, including spillovers to desks that never asked."""
    colors = {}
    for unit in ("blue","green","red"):
        by = Counter()
        for row in rows:
            a = row["arms"]["adaptive"]
            b = row["arms"]["B"]
            def pair(stats):
                v = stats["verified_ms"][unit]
                return (int(v is not None and stats["local_ms"][unit] <= 6000),
                        int(v is not None))
            for field,x,y in zip(("by_deadline","verified"), pair(a), pair(b)):
                by[field] += x-y
                if x != y:
                    by[field+("_wins" if x > y else "_losses")] += 1
        colors[unit] = dict(by)
    return colors


if __name__ == "__main__":
    cli = ArgumentParser(description=__doc__)
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--previous", type=Path, required=True)
    args = cli.parse_args()
    view = adjudicate(args.out, args.previous)
    for name, group in read(args.out/"summary.json")["families"].items():
        view[name]["per_color"] = credit(group["rows"])
    print(view)
    save(args.out/"overlap.json",dict(previous=PREVIOUS, post_hoc=True, families=view,
                                     summary=sha256((args.out/"summary.json").read_bytes()).hexdigest()))
