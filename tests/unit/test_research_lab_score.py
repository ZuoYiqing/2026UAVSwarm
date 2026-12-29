"""Offline adversarial checks: a claim is neither an assignment nor a score."""
from copy import deepcopy
import socket

import pytest

from uav_runtime.research.lab_score import score_unit


def event(node, seq, epoch, kind, at, values):
    return {"node": node, "seq": seq, "owner_epoch": epoch, "kind": kind, "at_ms": at,
            "completed": len(values), "values": values}


@pytest.fixture
def case(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("no network"))
    events = [
        event("A", 1, 1, "accepted", 0, []),
        event("A", 2, 1, "progress", 100, [0]),
        event("A", 3, 1, "released", 150, [0]),
        event("B", 1, 2, "accepted", 300, [0]),
        event("B", 2, 2, "progress", 400, [0, 2]),
        event("B", 3, 2, "result", 400, [0, 2]),
    ]
    grant = {"at_ms": 250, "from_node": "A", "to_node": "B", "owner_epoch": 2,
             "release_seq": 3, "completed": 1, "values": [0]}
    return dict(unit_id="blue", initial_owner="A", cards=[6, 8], events=events, grants=[grant],
                received=[dict(deepcopy(e), seen_ms=t) for e, t in zip(events, (50, 250, 170, 310, 580, 410))],
                deadline_ms=400, end_ms=1000)


def test_replay_receipts_not_work_sorted_by_delivery_or_last_retry(case):
    case["received"].insert(0, dict(case["received"][1], seen_ms=970))
    case["received"].append(dict(case["received"][-1], seen_ms=800))
    assert score_unit(**case) == {
        "unit_id": "blue", "local_completed_ms": 400, "verified": True,
        "verified_ms": 580, "by_deadline": True, "faults": [],
    }
    case["deadline_ms"] = 399
    assert not score_unit(**case)["by_deadline"]


@pytest.mark.parametrize("end", [0, 149, 150, 249, 250, 299, 300, 400, 410, 579, 580])
def test_project_at_each_cut_without_future_receipts_or_claims(case, end):
    row = score_unit(**dict(case, end_ms=end))
    assert row["faults"] == []
    assert row["local_completed_ms"] == (400 if end >= 400 else None)
    assert row["verified_ms"] == (580 if end >= 580 else None)
    assert row["verified"] is (end >= 580)
    assert row["by_deadline"] is row["verified"]


def test_future_conflict_is_not_a_past_failure(case):
    case["received"].append(dict(case["received"][1], values=[2], seen_ms=1001))
    assert score_unit(**case)["verified"]
    later = score_unit(**dict(case, end_ms=1001))
    assert later["faults"] == ["receipt_conflict"]
    assert later["local_completed_ms"] == 400 and not later["verified"]


@pytest.mark.parametrize("index", [3, 4, 5])
def test_missing_receipt_is_not_a_false_negative_local_completion(case, index):
    case["received"].pop(index)
    row = score_unit(**case)
    assert not row["faults"] and row["local_completed_ms"] == 400
    assert not row["verified"] and row["verified_ms"] is None


@pytest.mark.parametrize("index", [0, 1, 2])
def test_gap_before_handoff_not_excused_by_later_retransmission(case, index):
    case["received"][index]["seen_ms"] = 251
    assert score_unit(**case)["faults"] == ["grant_before_reconciliation"]
    case["received"].pop(index)
    assert score_unit(**case)["faults"] == ["grant_before_reconciliation"]


@pytest.mark.parametrize(("field", "value"), [
    ("at_ms", 149), ("from_node", "B"), ("to_node", "A"), ("owner_epoch", 3),
    ("values", [1]), ("release_seq", 2), ("owner_epoch", 2.0), ("completed", True),
])
def test_authority_cannot_skip_epoch_or_change_work(case, field, value):
    case["grants"][0][field] = value
    assert score_unit(**case)["faults"] == ["invalid_handoff"]


def test_no_grant_or_grant_without_release(case):
    case["grants"].append(deepcopy(case["grants"][0]))
    assert score_unit(**case)["faults"] == ["grant_without_release"]
    case["grants"].clear()
    assert score_unit(**case)["faults"] == ["owner_conflict"]


@pytest.mark.parametrize(("index", "field", "value", "reason"), [
    (0, "kind", "progress", "invalid_local_transition"),
    (0, "seq", True, "malformed_local_event"),
    (1, "values", [False], "malformed_local_event"),
    (1, "values", [2], "incorrect_product_or_checkpoint"),
    (2, "kind", "result", "invalid_local_transition"),
    (3, "at_ms", 250, "local_time_rollback"),
    (3, "values", [1], "incorrect_product_or_checkpoint"),
    (4, "seq", 3, "local_sequence_gap_or_conflict"),
    (4, "kind", "accepted", "invalid_local_transition"),
    (5, "values", [0, 1], "incorrect_product_or_checkpoint"),
    (5, "kind", "released", "invalid_local_transition"),
    (5, "node", "A", "owner_conflict"),
])
def test_bad_local_log_cannot_be_legitimized_by_matching_receipts(case, index, field, value, reason):
    case["events"][index][field] = case["received"][index][field] = value
    row = score_unit(**case)
    assert not row["verified"] and row["local_completed_ms"] is None and row["faults"] == [reason]


def test_accepting_with_new_epoch_does_not_reset_node_sequence(case):
    events = case["events"][:4] + [
        event("B", 2, 2, "released", 320, [0]),
        event("A", 4, 3, "accepted", 360, [0]),
        event("A", 5, 3, "progress", 400, [0, 2]),
        event("A", 6, 3, "result", 410, [0, 2]),
    ]
    case["events"] = events
    case["received"] = [dict(e, seen_ms=e["at_ms"] + 10) for e in events]
    case["grants"].append(dict(case["grants"][0], at_ms=350, owner_epoch=3, from_node="B",
                               to_node="A", release_seq=2))
    assert score_unit(**case)["verified_ms"] == 420
    events[5]["seq"] = 1
    assert score_unit(**case)["faults"] == ["local_sequence_gap_or_conflict"]


def test_receipt_before_production_or_bool_alias_does_not_count(case):
    case["received"][-1]["seen_ms"] = 399
    assert score_unit(**case)["faults"] == ["receipt_before_production"]
    case["received"][0]["seq"] = True
    assert "malformed_receipt" in score_unit(**case)["faults"]
