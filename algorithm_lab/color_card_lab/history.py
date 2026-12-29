"""Read the pinned v1 offline color-card pairs, without importing or running Runtime.

Hashes bind bytes to the published study; they do not authenticate their author.
These are retrospective reports, never inputs for an individual decision.
"""
from hashlib import sha256
import json
from pathlib import Path

from decision import decide

MATRIX_SHA256 = "4d7fa0819bb570a5cd07047a23d3f2522abccc5ed89b497331e27e9371ddb27b"
_BASELINE_SHA256 = "78ee93e1f9b0f141f384e298e1347d20c2c40ebe67b16b6e102856338d8b85c5"
_POLICIES = ("pause_on_loss", "bounded_local")
_PAIR_FIELDS = ("profile", "case_id", "seed", "cut", "load")
_CARDS = {"blue": 12, "green": 6, "red": 8}


def _read(path: Path, expected: str) -> dict:
    data = path.read_bytes()
    if sha256(data).hexdigest() != expected:
        raise ValueError(f"history_digest_mismatch: {path.name}")
    obj = json.loads(data)
    if obj["execution_authorized"] is not False or obj["live"] is not False:
        raise ValueError(f"not_offline_history: {path.name}")
    return obj


def _check_report(report: dict, row: dict) -> None:
    name = row["run_id"]
    manifest = {
        "experiment_id": "color-card-v1", "task_id": "sort-cards", "revision": 1,
        "clock": "relative_ms", "source": "fictional_logical_work", "model_called": False,
        "deadline_ms": 6000, "end_ms": 12000, "algorithm_sha256": _BASELINE_SHA256,
        **{k: row[k] for k in ("run_id", "profile", "policy", "case_id", "seed")},
    }
    for key, default in (("cut", "A"), ("load", "quiet")):
        if row[key] != default:
            manifest[key] = row[key]
    units = report["units"]
    if (report["schema"] != "distributed-lab-v1" or report["mode"] != "isolated_fake"
            or report["manifest"] != manifest or units.keys() != _CARDS.keys()):
        raise ValueError(f"history_manifest_mismatch: {name}")

    # Check per-turn local decisions independently of score labels or ground truth.
    for unit, record in units.items():
        offline = 0
        for step in record["decisions"]:
            view = step["view"]
            raw = json.dumps(view, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)
            if (sha256(raw.encode()).hexdigest() != step["input_sha256"]
                    or view["policy"] != row["policy"] or view["unit_id"] != unit
                    or view["total"] != _CARDS[unit] or decide(view) != step["decision"]):
                raise ValueError(f"history_decision_mismatch: {name}/{unit}/{step['at_ms']}")
            offline += int(step["decision"] == "work" and not view["connected"])

        # Completion is a local event; a final verification can arrive after the deadline.
        score = record["score"]
        times = [e["at_ms"] for e in record["events"] if e["kind"] == "result"]
        finish, verified = row["local_ms"][unit], row["verified_ms"][unit]
        due = verified is not None and finish is not None and finish <= manifest["deadline_ms"]
        if (len(record["cards"]) != _CARDS[unit] or score["unit_id"] != unit
                or times != ([] if finish is None else [finish]) or score["local_completed_ms"] != finish
                or score["verified_ms"] != verified or score["verified"] != (verified is not None)
                or score["by_deadline"] != due or score["offline_work"] != offline):
            raise ValueError(f"history_score_mismatch: {name}/{unit}")

    scores = [unit["score"] for unit in units.values()]
    summary = {
        "verified": sum(s["verified"] for s in scores),
        "local_finished": sum(s["local_completed_ms"] is not None for s in scores),
        "by_deadline": sum(s["by_deadline"] for s in scores),
        "offline_work": sum(s["offline_work"] for s in scores),
        "score_faults": sum(len(s["faults"]) for s in scores),
        "conflicts": sum(len(u["conflicts"]) for u in units.values()),
        "owner_changes": sum(len(u["grants"]) for u in units.values()),
        "duplicates": sum(u["duplicates"] for u in units.values()),
    }
    known = sum(s["verified"] and s["verified_ms"] <= manifest["deadline_ms"] for s in scores)
    if (summary != report["summary"] or any(row[k] != v for k, v in summary.items())
            or known != row["observed_by_deadline"]):
        raise ValueError(f"history_summary_mismatch: {name}")


def load_pairs(root: Path) -> list[tuple[dict, dict]]:
    """Return intact (pause, bounded) reports in original index order, or fail closed."""
    root = Path(root)
    matrix = _read(root / "matrix.json", MATRIX_SHA256)
    rows = matrix["rows"]
    if matrix["schema"] != "distributed-lab-matrix-v1" or len(rows) != 144 or matrix["runs"] != 144:
        raise ValueError("history_matrix_mismatch")
    pairs, seen = [], set()
    for pause, bounded in zip(rows[::2], rows[1::2], strict=True):
        key = tuple(pause[k] for k in _PAIR_FIELDS)
        if (key in seen or key != tuple(bounded[k] for k in _PAIR_FIELDS)
                or (pause["policy"], bounded["policy"]) != _POLICIES):
            raise ValueError(f"history_pair_mismatch: {key}")
        seen.add(key)
        # Only use filenames from the byte-pinned matrix; no directory discovery.
        a, b = (_read(root / (row["run_id"] + ".json"), row["sha256"]) for row in (pause, bounded))
        _check_report(a, pause)
        _check_report(b, bounded)
        if any(a["units"][u]["cards"] != b["units"][u]["cards"] for u in _CARDS):
            raise ValueError(f"history_workload_mismatch: {key}")
        pairs.append((a, b))
    return pairs
