"""Read-only review of Qinglan task-memory-replay-v1, never a draft restore."""
from __future__ import annotations

from collections import Counter
from hashlib import sha256
import re

from .catalog import QINGLAN_CATALOG_SHA256
from .safe_json import decode_object
from .task_changes import task_changes


_CATALOG = {"scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1",
            "catalog_id": "qinglan-city-entities-v1"}
# Report indices are one-based in this pinned order, NOT the input labels' key order.
_LABELS = {
    "qinglan-campus-runway": "园区跑道",
    "qinglan-campus-control-tower": "测控塔",
    "qinglan-river-interchange": "滨河立交",
    "qinglan-riverside-stadium": "滨河体育场",
    "qinglan-river-reference": "青岚河",
}
_IDS = tuple(_LABELS)
_RAW = "raw_model_rollout"
_ROOT = {"schema", "mode", "dialogue_id", "catalog", "catalog_sha256", "labels",
         "execution_authorized", "turns"}
_MODEL = {"evaluation_mode", "model_alias", "source_report_sha256"}
_TURN = {"turn", "objective", "base_revision", "revision", "before", "candidate", "after",
         "changes", "status", "context_update", "reason_code", "question", "intent_source",
         "model_called", "raw_model_output", "fallback_reason", "execution_authorized"}
_OUTCOMES = {"proposed": ("exact", "wrong_state", "false_binding"),
             "clarify": ("clarified", "abstained"), "invalid": ("invalid",)}
_MODEL_REASONS = {"MODEL_PROPOSED": "proposed", "MODEL_CLARIFY": "clarify"}
_EMPTY = {"targets": [], "reference_only": [], "excluded_targets": [], "only_listed_targets": False}


def _text(value: object) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _latency(value: object) -> bool:
    return type(value) in (int, float) and 0 <= value < float("inf")


def _candidate(task: object) -> bool:
    if (not isinstance(task, dict) or task.keys() != _EMPTY.keys()
            or type(task["only_listed_targets"]) is not bool):
        return False
    for field in ("targets", "reference_only", "excluded_targets"):
        ids = task[field]
        if (not isinstance(ids, list) or len(ids) > len(_IDS)
                or any(i not in _IDS for i in ids) or len(set(ids)) != len(ids)):
            return False
    # One landmark may be both a reference and explicitly excluded.
    targets = set(task["targets"])
    return (bool(targets) and "qinglan-river-reference" not in targets
            and targets.isdisjoint(task["reference_only"]) and targets.isdisjoint(task["excluded_targets"]))


def _check_source(row: dict, raw: bool) -> None:
    if raw:
        if (row["intent_source"] != "local_model" or row["model_called"] is not True
                or not _text(row["raw_model_output"]) or row["question"] is not None
                or _MODEL_REASONS.get(row["reason_code"], "invalid") != row["status"]
                or not _latency(row["latency_ms"]) or row["outcome"] not in _OUTCOMES[row["status"]]):
            raise ValueError("memory_model_source_invalid")
    elif (row["intent_source"] != "rules" or row["model_called"] is not False
          or row["raw_model_output"] is not None):
        raise ValueError("memory_rules_source_invalid")


def _check_turn(row: dict, number: int, revision: int, previous: dict, raw: bool) -> None:
    if not isinstance(row, dict) or row.get("execution_authorized") is not False:
        raise ValueError("memory_authorization_invalid")
    fields = _TURN | {"outcome", "latency_ms"} if raw else _TURN
    if (row.keys() != fields or not _text(row["objective"]) or not _text(row["reason_code"])
            or row["fallback_reason"] is not None or row["status"] not in ("proposed", "clarify", "invalid")):
        raise ValueError("memory_turn_invalid")
    if (type(row["turn"]) is not int or row["turn"] != number
            or type(row["base_revision"]) is not int or row["base_revision"] != revision
            or row["before"] != previous
            or row["before"]["only_listed_targets"] is not previous["only_listed_targets"]):
        raise ValueError("memory_turn_disconnected")
    _check_source(row, raw)
    proposed = row["status"] == "proposed"
    if proposed:
        if (row["context_update"] != "scripted_accept" or row["question"] is not None
                or not _candidate(row["candidate"])):
            raise ValueError("memory_proposal_invalid")
    elif (row["context_update"] != "unchanged" or row["candidate"] is not None
          or (not raw and (row["status"] != "clarify" or not _text(row["question"])))):
        raise ValueError("memory_retention_invalid")
    expected = row["candidate"] if proposed else previous
    if (type(row["revision"]) is not int or row["revision"] != revision + int(proposed)
            or row["after"] != expected
            or row["after"]["only_listed_targets"] is not expected["only_listed_targets"]):
        raise ValueError("memory_transition_invalid")
    changes = row["changes"]
    if (not isinstance(changes, dict) or changes != task_changes(previous, expected)
            or type(changes["order_changed"]) is not bool
            or type(changes["only_changed"]) is not bool):
        raise ValueError("memory_changes_mismatch")


def _unpack(value: dict | None) -> dict | None:
    if value is None:
        return None
    if (not isinstance(value, dict) or set(value) != {"t", "r", "x", "only"}
            or type(value["only"]) is not bool):
        raise ValueError("memory_report_state_invalid")

    def ids(indices):
        if (not isinstance(indices, list) or len(indices) > len(_IDS)
                or any(type(i) is not int or not 1 <= i <= len(_IDS) for i in indices)):
            raise ValueError("memory_report_index_invalid")
        return [_IDS[i - 1] for i in indices]

    return {"targets": ids(value["t"]), "reference_only": ids(value["r"]),
            "excluded_targets": ids(value["x"]), "only_listed_targets": value["only"]}


def _score(row: dict, expected: dict | None) -> str:
    if row["status"] == "invalid":
        return "invalid"
    if expected is None:
        return "false_binding" if row["candidate"] else "clarified"
    if row["candidate"] is None:
        return "abstained"
    return "exact" if row["candidate"] == expected else "wrong_state"


def _check_report(replay: dict, report_raw: bytes) -> None:
    if replay.get("evaluation_mode") != _RAW:
        raise ValueError("memory_report_unexpected")
    if not isinstance(report_raw, bytes) or sha256(report_raw).hexdigest() != replay["source_report_sha256"].lower():
        raise ValueError("memory_report_sha256_mismatch")
    report = decode_object(report_raw)
    model = report.get("model")
    if (report.get("execution_authorized") is not False or report.get("catalog_sha256") != QINGLAN_CATALOG_SHA256
            or not isinstance(model, dict) or model.get("alias") != replay["model_alias"]
            or model.get("prompt_version", "original_v1") != replay.get("prompt_version", "original_v1")
            or not isinstance(report.get("runs"), list)):
        raise ValueError("memory_report_context_mismatch")
    runs = [r for r in report["runs"] if isinstance(r, dict) and r.get("method") == _RAW
            and r.get("confirmed_context") is True]
    if (len(runs) != 1 or not isinstance(runs[0].get("turns"), list)
            or runs[0].get("execution_authorized", False) is not False):
        raise ValueError("memory_report_run_mismatch")
    originals = [r for r in runs[0]["turns"]
                 if isinstance(r, dict) and r.get("dialogue") == replay["dialogue_id"]]
    if len(originals) != len(replay["turns"]):
        raise ValueError("memory_report_dialogue_mismatch")
    for original, row in zip(originals, replay["turns"]):
        if (original.get("execution_authorized", False) is not False
                or type(original.get("turn")) is not int or not _latency(original.get("latency_ms"))
                or any(original.get(k) != row[k] for k in ("turn", "objective", "reason_code", "outcome", "latency_ms"))
                or original.get("raw") != row["raw_model_output"] or "expected" not in original
                or any(k not in original or _unpack(original[k]) != row[k] for k in ("before", "candidate", "after"))):
            raise ValueError("memory_report_turn_mismatch")
        expected = _unpack(original["expected"])
        if (expected is not None and not _candidate(expected)) or _score(row, expected) != row["outcome"]:
            raise ValueError("memory_report_score_mismatch")


def review_memory(replay: dict, *, report_raw: bytes | None = None) -> dict:
    """Validate an offline dialogue and optionally its exact source report, without re-running it."""
    if (not isinstance(replay, dict) or replay.get("schema") != "task-memory-replay-v1"
            or replay.get("mode") != "offline_replay" or not _text(replay.get("dialogue_id"))
            or not isinstance(replay.get("turns"), list) or not replay["turns"]):
        raise ValueError("memory_replay_invalid")
    if replay.get("execution_authorized") is not False:
        raise ValueError("memory_authorization_invalid")
    if (replay.get("catalog") != _CATALOG or replay.get("labels") != _LABELS
            or replay.get("catalog_sha256") != QINGLAN_CATALOG_SHA256):
        raise ValueError("memory_catalog_mismatch")
    raw = replay.get("evaluation_mode") == _RAW
    if raw:
        digest = replay.get("source_report_sha256")
        if (replay.keys() - {"prompt_version"} != _ROOT | _MODEL or not _text(replay["model_alias"])
                or not _text(replay.get("prompt_version", "original_v1"))
                or not isinstance(digest, str) or not re.fullmatch("[a-fA-F0-9]{64}", digest)):
            raise ValueError("memory_model_metadata_invalid")
    elif replay.keys() != _ROOT:
        raise ValueError("memory_replay_invalid")
    revision, previous = 0, _EMPTY
    turns = replay["turns"]
    for number, row in enumerate(turns, 1):
        _check_turn(row, number, revision, previous, raw)
        revision, previous = row["revision"], row["after"]
    if report_raw is not None:
        _check_report(replay, report_raw)

    return {
        "schema": replay["schema"], "mode": replay["mode"], "dialogue_id": replay["dialogue_id"],
        "catalog": _CATALOG.copy(), "catalog_sha256": QINGLAN_CATALOG_SHA256,
        "evaluation_mode": _RAW if raw else "rules", "model_alias": replay.get("model_alias"),
        "prompt_version": replay.get("prompt_version", "original_v1") if raw else None,
        "source_report_sha256": replay.get("source_report_sha256"), "report_verified": report_raw is not None,
        "turn_count": len(turns), "final_revision": revision, "scripted_accept_count": revision,
        "status_counts": dict(Counter(row["status"] for row in turns)),
        "outcome_counts": dict(Counter(row["outcome"] for row in turns)) if raw else {},
        "human_confirmed": False, "execution_authorized": False,
    }
