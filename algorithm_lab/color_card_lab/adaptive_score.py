"""Pre-declared descriptive checks for one family of fictional card trials.

The unit of pairing is a whole row; removing a seed removes every matching
row in the family, including matches across blocks. No independence assumption,
random resampling, tuning or pooling between families.
"""
from collections import Counter, defaultdict
import json

from study_cards import aggregate


_ARMS = {"A", "B", "Cplus", "memory", "gate", "wait_only", "inquiry", "adaptive"}
_COUNTS = ("local_finished", "verified", "by_deadline", "observed_by_deadline",
           "offline_work", "owner_changes", "accepted", "conflicts", "score_faults")
_UNITS = {"blue", "green", "red"}


def _require(condition, message):
    if not condition:
        raise ValueError("adaptive_score_" + message)


def _count(n):
    return type(n) is int and n >= 0


def _times(stats):
    """When the v3 per-card clocks are supplied, check the two distinct deadlines."""
    local, verified = stats.get("local_ms"), stats.get("verified_ms")
    for stamps in (local, verified):
        _require(isinstance(stamps, dict) and set(stamps) == _UNITS
                 and all(t is None or _count(t) and t <= 12000 for t in stamps.values()), "clock")
    _require(all(t is None or local[k] is not None and local[k] <= t
                 for k, t in verified.items()), "clock_order")
    _require(sum(t is not None for t in local.values()) == stats["local_finished"]
             and sum(t is not None for t in verified.values()) == stats["verified"]
             and sum(t is not None and t <= 6000 for t in verified.values()) == stats["observed_by_deadline"]
             and sum(t is not None and local[k] <= 6000 for k, t in verified.items())
             == stats["by_deadline"], "clock_count")


def _check_arm(stats, cfg):
    _require(isinstance(stats, dict) and all(_count(stats.get(k)) for k in _COUNTS), "count")
    _require(stats["observed_by_deadline"] <= stats["by_deadline"] <= stats["verified"]
             <= stats["local_finished"] <= 3 and stats["accepted"] <= stats["owner_changes"] <= 1,
             "inconsistent_counts")
    choices = stats.get("choices")
    _require(isinstance(choices, dict) and all(type(k) is str and k and _count(v)
                                              for k, v in choices.items()), "choices")
    for key in ("seed", "profile", "case_id", "load", "cut"):
        if key in stats and key in cfg:
            _require(type(stats[key]) is type(cfg[key]) and stats[key] == cfg[key], "unpaired_" + key)
    if "local_ms" in stats or "verified_ms" in stats:
        _times(stats)


def _validate(rows):
    _require(isinstance(rows, list) and rows, "empty")
    blocks = Counter()
    seen = set()
    for i, r in enumerate(rows, start=1):
        _require(isinstance(r, dict) and type(r.get("index")) is int and r["index"] == i, "index")
        block = r.get("block")
        _require(type(block) is int and 1 <= block <= 4, "block")
        blocks[block] += 1
        cfg = r.get("config")
        _require(isinstance(cfg, dict) and _count(cfg.get("seed")), "config")
        try:
            key = json.dumps(cfg, sort_keys=True, allow_nan=False, separators=(",", ":"))
        except (TypeError, ValueError) as error:
            raise ValueError("adaptive_score_config") from error
        _require(key not in seen, "duplicate_config")
        seen.add(key)
        _require(isinstance(r.get("arms"), dict) and set(r["arms"]) == _ARMS, "arms")
        for stats in r["arms"].values():
            _check_arm(stats, cfg)
    _require(len(blocks) == 4 and len(set(blocks.values())) == 1, "unequal_blocks")


def _verdict(counts):
    # Strict on by_deadline, non-inferior on verified. A single surviving
    # cluster cannot certify the leave-one result if there is no data left.
    return dict(n=counts["n"], by_delta=counts["by_deadline"], verified_delta=counts["verified"],
                passed=counts["n"] > 0 and counts["by_deadline"] > 0
                and counts["verified"] >= 0 and counts["faults"] == 0)


def summarize(rows):
    """Compare adaptive with B on four equal blocks and after each whole-seed exclusion.

    Malformed input raises ValueError; a well-formed non-improvement is a normal
    stable=False result. The caller verifies raw report fingerprints and the
    frozen condition schedule; this reader checks the supplied paired summaries.
    """
    _validate(rows)
    by_block, by_seed = defaultdict(Counter), defaultdict(Counter)
    family = Counter()
    paired = {k: dict(wins=0, ties=0, losses=0) for k in ("by_deadline", "verified")}
    for row in rows:
        adaptive, baseline = row["arms"]["adaptive"], row["arms"]["B"]
        diff = dict(n=1, faults=adaptive["conflicts"] + adaptive["score_faults"])
        for key, tally in paired.items():
            delta = adaptive[key] - baseline[key]
            diff[key] = delta
            tally["wins" if delta > 0 else "losses" if delta < 0 else "ties"] += 1
        family.update(diff)
        by_block[row["block"]].update(diff)
        by_seed[row["config"]["seed"]].update(diff)

    blocks = [dict(block=k, **_verdict(by_block[k])) for k in range(1, 5)]
    details = []
    for seed, omitted in sorted(by_seed.items()):
        remaining = family.copy()
        remaining.subtract(omitted)  # Counter subtraction with "-" loses negative differences.
        details.append(dict(seed=seed, removed=omitted["n"], **_verdict(remaining)))
    leave_one = dict(passed=all(x["passed"] for x in details), clusters=len(details),
                     worst_by_delta=min(x["by_delta"] for x in details),
                     worst_verified_delta=min(x["verified_delta"] for x in details), details=details)
    return dict(stable=all(b["passed"] for b in blocks) and leave_one["passed"],
                totals=aggregate(rows), blocks=blocks, paired=paired, leave_one=leave_one)
