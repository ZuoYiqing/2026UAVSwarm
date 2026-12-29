"""Post-hoc timing diagnostic. Does not change the original training or scoring."""
import argparse
from hashlib import sha256
from pathlib import Path

from episode import EpisodePolicy
from experience import digest
from harness import Harness
from history import load_pairs
from study_cards import B, config, measure, read, save, spec, stratum


def compare(h, root, history, training_sha):
    frozen = read(root / "protocol.json")
    training = root / "learn/training.json"
    if frozen != spec() or sha256(training.read_bytes()).hexdigest() != training_sha:
        raise ValueError("mismatched_study")
    saved = read(training)
    if saved["frozen_digest"] != digest(frozen):
        raise ValueError("protocol_changed")
    table = saved["tables"]["72"]
    old = [config(pair[1]) for pair in load_pairs(history)]
    dest = root / "episode"
    dest.mkdir()
    save(dest / "protocol.json", dict(
        source=sha256(Path(__file__).with_name("episode.py").read_bytes().replace(b"\r\n", b"\n")).hexdigest(),
        table=digest(table), historical=old, unseen=frozen["test"], training_sha256=training_sha,
        post_hoc=True, reason="historical case 13: switching at 9/12", execution_authorized=False))
    for group, inputs in (("historical", old), ("unseen", frozen["test"])):
        rows = []
        for index, cfg in enumerate(inputs, 1):
            report = h.run(dict(cfg, policy=B), EpisodePolicy(table))
            x = measure(h, report)
            x["sha256"] = save(dest / f"{group}-{index:02}.json", report)
            rows.append(dict(config=cfg, stratum=stratum(cfg), index=index, arms=dict(episode=x)))
        save(dest / (group+".json"), rows)
        print("episode", group, len(rows), flush=True)


def join(root):
    from study_cards import aggregate, pair_comparison
    dest = root / "episode"
    report = {}
    for name in ("historical", "unseen"):
        original = read(root / name / "summary.json")
        rows = read(dest / (name+".json"))
        changes = []
        for row, previous in zip(rows, original["rows"], strict=True):
            if row["index"] != previous["index"] or row["config"] != previous["config"]:
                raise ValueError("different_case")
            current, base = row["arms"]["episode"], previous["arms"]["C72"]
            for field in ("local_ms","verified_ms","offline_work","owner_changes"):
                if current[field] != base[field]:
                    changes.append(row["index"])
                    break
            row["arms"] = dict(A=previous["arms"]["A"], B=previous["arms"]["B"],
                               original=base, C72=current)
        report[name] = dict(changed_indices=changes,
            counts=aggregate([{"arms":{"episode":r["arms"]["C72"]}} for r in rows])["episode"],
            comparison={k:pair_comparison(rows,k) for k in ("A","B","original")})
        print(name, report[name]["counts"], "changed", changes)
    save(dest / "summary.json", dict(post_hoc=True, execution_authorized=False, **report))


if __name__ == "__main__":
    cli = argparse.ArgumentParser()
    cli.add_argument("--out", type=Path, required=True)
    cli.add_argument("--history", type=Path)
    cli.add_argument("--runtime", type=Path)
    cli.add_argument("--training-sha")
    cli.add_argument("--join", action="store_true")
    args = cli.parse_args()
    if args.join:
        join(args.out)
    else:
        compare(Harness(args.runtime), args.out, args.history, args.training_sha)
