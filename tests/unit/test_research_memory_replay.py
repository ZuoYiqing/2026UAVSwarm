"""Synthetic offline fixtures: no lab checkout, model or Runtime service needed."""
from copy import deepcopy
from hashlib import sha256
import json

import pytest

from uav_runtime.research.catalog import QINGLAN_CATALOG_SHA256
from uav_runtime.research.memory_replay import review_memory
from uav_runtime.research.task_changes import task_changes


_A, _B, _C, _REF = ("qinglan-campus-runway", "qinglan-campus-control-tower",
                    "qinglan-riverside-stadium", "qinglan-river-reference")
_EMPTY = {"targets": [], "reference_only": [], "excluded_targets": [], "only_listed_targets": False}
_PLAN = {"targets": [_B, _A], "reference_only": [_REF], "excluded_targets": [_REF], "only_listed_targets": True}


def _rules():
    first = {
        "turn": 1, "objective": "只看测控塔、跑道，河只定位不核对。", "base_revision": 0, "revision": 1,
        "before": _EMPTY, "candidate": _PLAN, "after": _PLAN,
        "changes": {"added": [_B, _A], "removed": [], "order_changed": False,
                    "new_reference_only": [_REF], "new_excluded": [_REF], "exclusion_lifted": [],
                    "only_changed": True},
        "status": "proposed", "context_update": "scripted_accept", "reason_code": "INITIAL_SCOPE",
        "question": None, "intent_source": "rules", "model_called": False, "raw_model_output": None,
        "fallback_reason": None, "execution_authorized": False,
    }
    second = dict(first, turn=2, objective="还有那个。", base_revision=1, before=_PLAN, candidate=None,
                  status="clarify", context_update="unchanged", question="哪个？", reason_code="EDIT_UNRESOLVED",
                  changes=task_changes(_PLAN, _PLAN))
    return {"schema": "task-memory-replay-v1", "mode": "offline_replay", "dialogue_id": "example",
            "catalog": {"scene_id": "qinglan_city_v1", "map_version": "qinglan-city-1",
                        "catalog_id": "qinglan-city-entities-v1"},
            "catalog_sha256": QINGLAN_CATALOG_SHA256,
            "labels": {_REF: "青岚河", _A: "园区跑道", _B: "测控塔", _C: "滨河体育场",
                       "qinglan-river-interchange": "滨河立交"},
            "execution_authorized": False, "turns": [deepcopy(first), deepcopy(second)]}


def _model():
    replay = _rules()
    replay.update(evaluation_mode="raw_model_rollout", model_alias="local-example", prompt_version="original_v1")
    first, second = replay["turns"]
    for row in (first, second):
        row.update(intent_source="local_model", model_called=True, latency_ms=0.5, question=None)
    first.update(reason_code="MODEL_PROPOSED", outcome="wrong_state",
                 raw_model_output='{"status":"propose","t":[2,1],"r":[5],"x":[5],"only":true}')
    second.update(status="invalid", outcome="invalid", raw_model_output="bad output", reason_code="BAD_OUTPUT")
    empty = {"t": [], "r": [], "x": [], "only": False}
    plan = {"t": [2, 1], "r": [5], "x": [5], "only": True}
    rows = []
    for row in (first, second):
        original = {k: row[k] for k in ("turn", "objective", "outcome", "reason_code", "latency_ms")}
        original.update(dialogue="example", raw=row["raw_model_output"], before=empty if row is first else plan,
                        candidate=plan if row is first else None, after=plan, expected=dict(plan, t=[1, 2]))
        rows.append(original)
    report = {"execution_authorized": False, "catalog_sha256": QINGLAN_CATALOG_SHA256,
              "model": {"alias": "local-example"},
              "runs": [{"method": "raw_model_rollout", "confirmed_context": True, "turns": rows}]}
    raw = json.dumps(report).encode()
    replay["source_report_sha256"] = sha256(raw).hexdigest()
    return replay, raw


def test_changes_order_uses_retained_targets_only():
    after = dict(_PLAN, targets=[_C, _B, _A], excluded_targets=[])
    changes = task_changes(_PLAN, after)
    assert changes["added"] == [_C] and changes["exclusion_lifted"] == [_REF]
    assert changes["order_changed"] is False
    assert task_changes(_PLAN, dict(after, targets=[_A, _B, _C]))["order_changed"] is True


def test_review_is_not_restore_or_confirmation():
    replay = _rules()
    result = review_memory(replay)
    assert replay == _rules()
    assert result["turn_count"] == 2
    assert result["final_revision"] == result["scripted_accept_count"] == 1
    assert result["status_counts"] == {"proposed": 1, "clarify": 1}
    assert result["human_confirmed"] is result["execution_authorized"] is result["report_verified"] is False
    assert not result.keys() & {"turns", "candidate", "after", "draft", "raw_model_output"}
    with pytest.raises(ValueError, match="memory_report_unexpected"):
        review_memory(replay, report_raw=b"{}")


@pytest.mark.parametrize("key,value", [
    ("execution_authorized", 0), ("dialogue_id", " "), ("turns", []), ("schema", "task-memory-replay-v2"),
    ("mode", "live"), ("catalog_sha256", "1" * 64), ("catalog", {}), ("labels", {}), ("session_id", "live"),
])
def test_invalid_identity_or_authorization(key, value):
    with pytest.raises(ValueError, match="^memory_"):
        review_memory(dict(_rules(), **{key: value}))


@pytest.mark.parametrize("index,key,value", [
    (0, "execution_authorized", True), (0, "base_revision", False), (0, "turn", True),
    (0, "revision", True), (0, "context_update", "confirmed"), (0, "model_called", 0),
    (0, "intent_source", "local_model"), (0, "changes", None), (0, "raw_model_output", "{}"),
    (0, "candidate", dict(_PLAN, targets=[_REF])), (0, "candidate", dict(_PLAN, targets=[_B, _B])),
    (0, "candidate", dict(_PLAN, excluded_targets=[_A])), (0, "candidate", dict(_PLAN, targets=[{}])),
    (0, "candidate", dict(_PLAN, only_listed_targets=1)), (1, "turn", 1), (1, "base_revision", 0),
    (1, "before", _EMPTY), (1, "after", _EMPTY), (1, "revision", 2), (1, "candidate", _PLAN),
    (1, "question", None), (1, "status", "invalid"), (1, "execution_authorized", None),
])
def test_disconnected_or_forged_turn(index, key, value):
    replay = _rules()
    replay["turns"][index][key] = value
    with pytest.raises(ValueError, match="^memory_"):
        review_memory(replay)


def test_raw_history_can_keep_wrong_prediction_but_never_advance_on_invalid_output():
    replay, raw = _model()
    assert review_memory(replay)["report_verified"] is False
    result = review_memory(replay, report_raw=raw)
    assert result["report_verified"] is True
    assert result["outcome_counts"] == {"wrong_state": 1, "invalid": 1}
    assert result["final_revision"] == 1
    assert result["human_confirmed"] is result["execution_authorized"] is False
    with pytest.raises(ValueError, match="memory_report_sha256_mismatch"):
        review_memory(replay, report_raw=raw + b" ")
    replay["turns"][1]["revision"] = 2
    with pytest.raises(ValueError, match="memory_transition_invalid"):
        review_memory(replay)


@pytest.mark.parametrize("key,value", [
    ("model_called", False), ("fallback_reason", "fallback"), ("question", "where?"),
    ("latency_ms", float("nan")), ("latency_ms", False), ("outcome", "invalid"),
    ("outcome", []), ("raw_model_output", ""), ("reason_code", "MODEL_CLARIFY"),
])
def test_model_provenance(key, value):
    replay, _ = _model()
    replay["turns"][0][key] = value
    with pytest.raises(ValueError, match="^memory_"):
        review_memory(replay)


@pytest.mark.parametrize("field", [
    "authorization", "row_authorization", "run_authorization", "prompt", "duplicate", "dialogue",
    "answer", "index", "gold",
])
def test_even_matching_hash_requires_exact_raw_run_dialogue_and_answers(field):
    replay, raw = _model()
    report = json.loads(raw)
    run = report["runs"][0]
    original = run["turns"][0]
    if field == "authorization":
        report["execution_authorized"] = True
    elif field == "row_authorization":
        original["execution_authorized"] = True
    elif field == "run_authorization":
        run["execution_authorized"] = True
    elif field == "prompt":
        report["model"]["prompt_version"] = "other"
    elif field == "duplicate":
        report["runs"].append(run)
    elif field == "dialogue":
        original["dialogue"] = "other"
    elif field == "answer":
        original["raw"] = "altered"
    elif field == "index":
        original["candidate"]["t"] = [2, True]
    else:
        original["expected"] = original["candidate"]
    raw = json.dumps(report).encode()
    replay["source_report_sha256"] = sha256(raw).hexdigest()
    with pytest.raises(ValueError, match="^memory_report_"):
        review_memory(replay, report_raw=raw)


def test_delta_flags_are_checked_as_booleans():
    replay = _rules()
    replay["turns"][0]["changes"]["order_changed"] = 0
    with pytest.raises(ValueError, match="memory_changes_mismatch"):
        review_memory(replay)


def test_model_clarification_can_lack_a_question_but_cannot_create_a_revision():
    replay, _ = _model()
    row = replay["turns"][1]
    row.update(status="clarify", outcome="clarified", reason_code="MODEL_CLARIFY",
               raw_model_output='{"status":"clarify","t":[],"r":[],"x":[],"only":false}')
    assert review_memory(replay)["final_revision"] == 1
    row["context_update"] = "scripted_accept"
    with pytest.raises(ValueError, match="memory_retention_invalid"):
        review_memory(replay)
