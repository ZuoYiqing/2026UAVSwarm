"""One deterministic offline experiment. No live platform, control or model API."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from .catalog import compact_digest
from .lab_link import LabLink
from .lab_protocol import Ground, OWNERS, Worker, take_over
from .lab_score import score_unit

PROFILES = ("clean", "limited", "lossy", "partition", "blackout")
CASES = ("continue", "budget", "handoff")
POLICIES = ("pause_on_loss", "bounded_local")
LOADS = ("quiet", "full", "sampled")
STEP, DEADLINE, END = 100, 6000, 12000
SCHEMA = "distributed-lab-v1"
POLICY_SHA = "78ee93e1f9b0f141f384e298e1347d20c2c40ebe67b16b6e102856338d8b85c5"


def _manifest(profile, policy, case_id, seed):
    if (type(seed) is not int or not 0 <= seed <= 2**31 - 1 or profile not in PROFILES
            or policy not in POLICIES or case_id not in CASES):
        raise ValueError("lab_config_invalid")
    return dict(experiment_id="color-card-v1", task_id="sort-cards", revision=1,
                run_id=f"cards-{profile}-{policy}-{case_id}-{seed}", profile=profile,
                policy=policy, case_id=case_id, seed=seed, clock="relative_ms",
                source="fictional_logical_work", deadline_ms=DEADLINE, end_ms=END,
                algorithm_sha256=POLICY_SHA, model_called=False)


def _snapshot(worker, ground, now):
    return dict(unit_id=worker.unit_id, total=len(worker.cards), ground=ground.view(now),
                local=dict(node=worker.node, owner_epoch=worker.epoch, completed=len(worker.values),
                           decision=worker.decision, connected=worker.connected(now)))


def _observe(report, unit, workers, ledger):
    # Only this offline evaluator joins perspectives. No score ever goes back to a worker.
    records = [worker[unit] for worker in workers.values() if unit in worker]
    events = [event for w in records for event in w.events]
    decisions = [decision for w in records for decision in w.decisions]
    data = dict(key=ledger.key, cards=ledger.cards, events=events, received=ledger.received,
                proposals=ledger.proposals, grants=ledger.grants, decisions=decisions,
                conflicts=ledger.conflicts, duplicates=ledger.duplicates)
    # Evaluate only the evidence available at each cut. A later contradiction can
    # revoke a result, but must never rewrite the earlier observer's timeline.
    index = list(OWNERS).index(unit)
    verified_at = None
    unknown = 0
    previous = None
    for frame in report["frames"]:
        t = frame["at_ms"]
        row = frame["units"][index]
        if row["ground"]["status"] == "unknown" and t < END:
            unknown += STEP
        # Re-evaluate only on evidence changes; the ground seal may still change separately.
        counts = (sum(e["at_ms"] <= t for e in events), sum(g["at_ms"] <= t for g in ledger.grants),
                  sum(r["seen_ms"] <= t for r in ledger.received))
        if counts != previous:
            score = score_unit(unit, OWNERS[unit], ledger.cards, events, ledger.grants, ledger.received,
                               deadline_ms=DEADLINE, end_ms=t)
            previous = counts
        if not score["verified"] or row["ground"]["status"] == "conflict":
            verified_at = None
        elif (verified_at is None and ledger.terminal_sealed_ms is not None
              and t >= ledger.terminal_sealed_ms):
            verified_at = t
        row["verified"] = verified_at is not None
    if ledger.conflicts:
        score["faults"].append("ground_conflict")
    score.update(verified=verified_at is not None, verified_ms=verified_at,
                 by_deadline=verified_at is not None and score["by_deadline"],
                 receipts_complete_ms=score["verified_ms"], unknown_ms=unknown,
                 offline_work=sum(d["decision"] == "work" and not d["view"]["connected"] for d in decisions))
    report["units"][unit] = dict(data, score=score)


def _background(link, now, load):
    # Same 10 Hz, three-source workload. Only this disposable stream can be
    # sampled at source; it never carries event, grant, seal or heartbeat data.
    if load == "quiet" or load == "sampled" and now % 400:
        return
    for node in OWNERS.values():
        sample = dict(kind="auxiliary", sample_ms=now, node=node, payload="")
        size = len(json.dumps(sample, separators=(",", ":")).encode())
        sample["payload"] = "." * (2048 - size)
        link.send(now, node, "G", sample)


def run_lab(profile="partition", policy="bounded_local", case_id="continue", seed=17, *, cut="A", load="quiet"):
    m = _manifest(profile, policy, case_id, seed)
    if load not in LOADS:
        raise ValueError("lab_load_invalid")
    link = LabLink(profile, seed, cut=cut)
    if cut != "A":
        m["cut"] = cut
        m["run_id"] += "-" + cut
    if load != "quiet":
        m["load"] = load
        m["run_id"] += "-" + load
    report = dict(schema=SCHEMA, mode="isolated_fake", live=False, execution_authorized=False,
                  manifest=m, frames=[], units={})
    workers = {node: {} for node in OWNERS.values()}
    ground, workload, keys = {}, {}, {}
    for unit, total in zip(OWNERS, (12, 6, 8)):
        node = OWNERS[unit]
        # Identical inputs across paired policies. Fixed preloaded tasks, not a remote scheduler.
        cards = [(seed + 7 * i + ord(node)) % 41 for i in range(total)]
        key = compact_digest([m["experiment_id"], m["run_id"], m["task_id"], m["revision"], unit])
        keys[unit], workload[unit] = key, cards
        ground[unit] = Ground(unit, key, cards.copy())
        budget = 2 if case_id == "budget" else total
        worker = Worker(node, unit, key, cards.copy(), policy, budget)
        worker.record(0, "accepted")
        workers[node][unit] = worker

    for now in range(0, END + STEP, STEP):
        for src, dst, msg in link.receive(now):
            if msg["kind"] == "auxiliary":
                continue
            unit = msg["unit_id"]
            if dst == "G":
                ground[unit].ingest(now, src, msg)
            elif msg["kind"] == "grant" and dst == "B":
                take_over(now, msg, workers[dst], keys["blue"], workload["blue"].copy(), policy)
            elif msg["kind"] == "ack" and unit in workers[dst]:
                workers[dst][unit].acknowledge(now, msg)

        ground["blue"].consider(now, ground["green"])
        for node, slots in workers.items():
            for worker in slots.values():
                if now and now % 400 == 0:
                    # Fault visible only as a local capability observation at the instant it happens.
                    ready = not (case_id == "handoff" and node == "A" and now >= 2000)
                    worker.step(now, ready=ready)
                if now < END and now % 200 == 0:
                    worker.upload(now, link)
        if now < END and now % 200 == 0:
            for ledger in ground.values():
                ledger.feedback(now, link)
        if now < END:
            _background(link, now, load)
        units = []
        for unit, ledger in ground.items():
            # Display the last local holder until another node actually receives the grant.
            local = workers["B"].get(unit) or workers[OWNERS[unit]][unit]
            units.append(_snapshot(local, ledger, now))
        report["frames"].append(dict(at_ms=now, units=units))

    for unit, ledger in ground.items():
        _observe(report, unit, workers, ledger)
    scores = [u["score"] for u in report["units"].values()]
    report["summary"] = dict(
        verified=sum(s["verified"] for s in scores), by_deadline=sum(s["by_deadline"] for s in scores),
        owner_changes=sum(len(g.grants) for g in ground.values()),
        duplicates=sum(g.duplicates for g in ground.values()),
        conflicts=sum(len(g.conflicts) for g in ground.values()),
        offline_work=sum(s["offline_work"] for s in scores),
        local_finished=sum(s["local_completed_ms"] is not None for s in scores),
        score_faults=sum(len(s["faults"]) for s in scores))
    report["transport"] = dict(stats=link.stats(), log=link.log)
    return report


def review_lab(report):
    """Replay the frozen input generator rather than trusting any supplied score or frame."""
    m = report.get("manifest")
    if not isinstance(m, dict):
        raise ValueError("lab_manifest_invalid")
    replay = run_lab(**{k: m.get(k) for k in ("profile", "policy", "case_id", "seed")},
                     cut=m.get("cut", "A"), load=m.get("load", "quiet"))
    if compact_digest(replay) != compact_digest(report):
        raise ValueError("lab_replay_mismatch")
    return dict(replay["summary"], transport=replay["transport"]["stats"],
                scores={k: v["score"] for k, v in replay["units"].items()},
                execution_authorized=False, live=False)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__, allow_abbrev=False)
    parser.add_argument("--profile", choices=PROFILES, default="partition")
    parser.add_argument("--policy", choices=POLICIES, default="bounded_local")
    parser.add_argument("--case", choices=CASES, default="continue", dest="case_id")
    parser.add_argument("--seed", type=int, default=17)
    parser.add_argument("--cut", choices=("A", "B", "C", "all"), default="A")
    parser.add_argument("--load", choices=LOADS, default="quiet")
    parser.add_argument("--output", type=Path, help="New local file, no overwrite")
    options = vars(parser.parse_args(argv))
    output = options.pop("output")
    try:
        report = run_lab(**options)
    except ValueError as exc:
        parser.error(str(exc))
    if output is not None:
        if output.as_posix().startswith("//"):
            parser.error("local output only")
        with output.open("x", encoding="utf-8", newline="\n") as handle:
            json.dump(report, handle, sort_keys=True, allow_nan=False, separators=(",", ":"))
            handle.write("\n")
    print(json.dumps(review_lab(report), sort_keys=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
