"""Recount one frozen synthetic Qinglan holdout. No policy or simulator is run."""
from statistics import mean

from .catalog import compact_digest
from .fleet_replay import require_synthetic


# qinglan-history-v1: full split (including test order), episode ledger, AB replay bytes.
_PROTOCOL = "f83c06d0fab1d2bdea00a85b6b1fe8e60b115f065c9981e3864d56daeaebc2c1"
_LEDGER = "8f5cb299a49fdfb01dc7f8857dd6ed4dfb48835b763c79e0bfe43679f5424a91"
_BASELINE = "492d7840773f1d87612961b96d619c5a9f697708c74694c6f232c2ce964b9f9c"


def _bind(scores: dict, protocol: dict, experience: dict) -> dict:
    spec = protocol.get("protocol")
    if (not isinstance(spec, dict) or spec.get("execution_authorized") is not False
            or protocol.get("execution_authorized", False) is not False):
        raise ValueError("holdout_not_offline")
    for record in (scores, experience):
        try:
            require_synthetic(record)
        except ValueError as exc:
            raise ValueError("holdout_not_offline") from exc
        if (record.get("protocol_digest") != _PROTOCOL or record.get("ledger_digest") != _LEDGER
                or record.get("baseline_sha256") != _BASELINE):
            raise ValueError("holdout_pair_mismatch")
    if compact_digest(protocol) != _PROTOCOL or compact_digest(experience.get("episodes")) != _LEDGER:
        raise ValueError("holdout_content_mismatch")
    return spec


def _times(row: dict, keys: set) -> bool:
    return (isinstance(row, dict) and row.keys() == keys
            and all(type(v) is int and 0 < v <= 32000 and v % 250 == 0 for v in row.values()))


def _validate_rows(rows: list, spec: dict) -> None:
    seeds = set(map(str, spec["training_seeds"]))
    checkpoints = set(map(str, spec["checkpoints"]))
    if not isinstance(rows, list) or len(rows) != spec["holdout_n"]:
        raise ValueError("holdout_count_invalid")
    for i, row in enumerate(rows):
        if not isinstance(row, dict) or type(row.get("case")) is not int or row["case"] != i:
            raise ValueError("holdout_case_invalid")
        learned = row.get("learned_ms")
        if (not _times(row.get("ms"), set("ABC")) or not isinstance(learned, dict)
                or learned.keys() != seeds or any(not _times(v, checkpoints)
                or v["0"] != row["ms"]["C"] for v in learned.values())):
            raise ValueError("holdout_score_invalid")


def _checkpoint(rows: list, n: int) -> dict:
    per_seed = {sid: mean(r["learned_ms"][sid][str(n)] for r in rows)
                for sid in rows[0]["learned_ms"]}
    diff = [d[str(n)] - r["ms"]["C"] for r in rows for d in r["learned_ms"].values()]
    return {"n": n, "mean_ms": mean(per_seed.values()), "by_seed_ms": per_seed,
            "min_ms": min(per_seed.values()), "max_ms": max(per_seed.values()),
            "win": sum(d < 0 for d in diff), "tie": diff.count(0), "loss": sum(d > 0 for d in diff)}


def _p95(values: list) -> float:
    return sorted(values)[(95 * len(values) - 1) // 100]


def review_holdout(scores: dict, *, protocol: dict, experience: dict) -> dict:
    """Validate pairings and report descriptive times, not authenticated outcomes."""
    if not all(isinstance(doc, dict) for doc in (scores, protocol, experience)):
        raise ValueError("holdout_object_required")
    spec = _bind(scores, protocol, experience)
    rows = scores.get("paired_scores")
    _validate_rows(rows, spec)
    times = {arm: [r["ms"][arm] for r in rows] for arm in "ABC"}
    summary = {
        "seeds": spec["training_seeds"], "holdout_n": len(rows), "prior_n": len(protocol["prior_ms"]),
        "demo_seed": spec["demo_seed"], "demo_n": spec["demo_n"],
        "baseline_mean_ms": {arm: mean(v) for arm, v in times.items()},
        "checkpoints": [_checkpoint(rows, n) for n in spec["checkpoints"]],
    }
    if compact_digest(scores.get("summary")) != compact_digest(summary):
        raise ValueError("holdout_summary_mismatch")

    # D: average repeated histories within each case before ranking the cases.
    n = spec["checkpoints"][-1]
    seed_count = len(spec["training_seeds"])
    repeated = [[d[str(n)] for d in r["learned_ms"].values()] for r in rows]
    pooled = {arm: values * seed_count for arm, values in times.items()}
    pooled["D"] = [v for case in repeated for v in case]
    times["D"] = [mean(case) for case in repeated]
    return {
        "scope": spec["scope"], "producer_authenticated": False, "execution_authorized": False,
        "protocol_digest": _PROTOCOL, "ledger_digest": _LEDGER, "baseline_sha256": _BASELINE,
        "case_count": len(rows), "seed_count": seed_count, "final_checkpoint": n,
        "paired_count": len(pooled["D"]), "pairs_independent": False,
        "aggregation": "per_case_mean_over_seeds", "percentile": "nearest_rank",
        "mean_ms": {arm: mean(v) for arm, v in times.items()},
        "p95_ms": {arm: _p95(v) for arm, v in times.items()},
        "pooled_p95_ms": {arm: _p95(v) for arm, v in pooled.items()},
    }
