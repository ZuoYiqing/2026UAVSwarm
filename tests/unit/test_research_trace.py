"""Offline counterexamples for the fictional sort-cards profile."""
import json
from pathlib import Path
import socket

import pytest

from uav_runtime.research.trace import review_trace


_SAMPLE = Path(__file__).parents[2] / "docs/fixtures/runtime_distributed_research_v1.json"


@pytest.fixture
def sample(monkeypatch):
    monkeypatch.setattr(socket, "socket", lambda *a, **kw: pytest.fail("no network"))
    trace = json.loads(_SAMPLE.read_bytes())
    trace["scorer_only"].pop("expected")
    return trace


def test_example_recomputed_from_receipts_and_ledger(sample):
    trace = json.loads(_SAMPLE.read_bytes())
    result = review_trace(trace)
    for key, value in trace["scorer_only"]["expected"].items():
        assert result[key] == value
    assert result["result_events"] == [
        {"event_id": "a3", "result_id": "blue-1", "at_ms": 750, "verified_ms": 1300}]
    assert result["execution_authorized"] is result["live"] is False
    trace["scorer_only"]["expected"]["verified_final"] = 0
    with pytest.raises(ValueError, match="expected_mismatch"):
        review_trace(trace)


def test_d01_no_hidden_future_other_observer_or_scorer_in_projection(sample):
    original = review_trace(sample)["views"][0]
    sample["decision_views"] = sample["decision_views"][:1]
    sample["events"][3]["result_id"] = "later"
    sample["events"][2]["kind"] = "ack"  # Already produced, but not received by G.
    sample["deliveries"].append({"observer": "A", "event_id": "a2", "seen_ms": 600})
    sample["scorer_only"]["verified_results"] = []
    assert review_trace(sample)["views"][0] == original
    sample["decision_views"][0]["visible_ids"].append("a2")
    with pytest.raises(ValueError, match="visibility_mismatch"):
        review_trace(sample)


@pytest.mark.parametrize("semantics", ["local_progress_possible", "pause_on_loss"])
def test_d02_loss_is_unknown_never_stop_or_transfer(sample, semantics):
    sample["manifest"]["disconnect_semantics"] = semantics
    result = review_trace(sample)
    assert result["disconnect_semantics"] == semantics
    assert result["views"][0]["ownership"] == "unknown"
    assert result["stopped_at_loss"] is None and result["owner_changes"] == 0
    sample["decision_views"][0]["ownership"] = "stopped"
    with pytest.raises(ValueError, match="decision_mismatch"):
        review_trace(sample)


def test_d03_out_of_order_duplicates_and_repeated_verification(sample):
    views = sample["decision_views"]
    views.extend([dict(views[-1], cut_ms=1299), dict(views[-1], cut_ms=1300)])
    ledger = sample["scorer_only"]["verified_results"]
    ledger.insert(0, dict(ledger[0], verified_ms=1400))
    result = review_trace(sample)
    assert [v["streams"][0]["watermark"] for v in result["views"]] == [1, 1, 3, 3, 3]
    assert result["views"][1]["streams"][0]["gap"] is True
    assert result["count_by_cut"] == [0, 0, 0, 0, 1]
    assert result["duplicates"] == result["verified_final"] == len(result["result_events"]) == 1


def test_d03_permanent_gap_cannot_be_resolved_by_independent_score(sample):
    sample["deliveries"].pop()
    views = sample["decision_views"]
    views[-1] = dict(views[1], cut_ms=2000)
    result = review_trace(sample)
    assert result["verified_final"] == result["count_by_cut"][-1] == 0
    assert result["final_by_observer"]["G"]["streams"][0]["watermark"] == 1


def test_d03_recovery_with_only_stale_duplicate_does_not_close(sample):
    sample["decision_views"] = sample["decision_views"][:1]
    sample["deliveries"] = sample["deliveries"][:3]
    sample["deliveries"].append({"observer": "G", "event_id": "a1", "seen_ms": 1500})
    final = review_trace(sample)["final_by_observer"]["G"]
    assert final["ownership"] == "reconciling" and final["duplicates"] == 1


def test_d03_ambiguous_reference_and_source_clock_rollback_rejected(sample):
    sample["events"].append(dict(sample["events"][0], store_id="other"))
    with pytest.raises(ValueError, match="event_id_conflict"):
        review_trace(sample)
    sample["events"].pop()
    sample["events"][3]["at_ms"] = 599
    with pytest.raises(ValueError, match="source_order_invalid"):
        review_trace(sample)


def test_d03_production_key_alias_or_conflict_does_not_rewrite_old_view(sample):
    before = review_trace(sample)["views"]
    sample["events"].append(dict(sample["events"][3], id="copy"))
    sample["deliveries"].append({"observer": "G", "event_id": "copy", "seen_ms": 1500})
    result = review_trace(sample)
    assert result["duplicates"] == 2 and result["verified_final"] == 1
    sample["events"][-1]["result_id"] = "contradiction"
    result = review_trace(sample)
    assert result["views"] == before and result["verified_final"] == 0
    assert result["final_by_observer"]["G"]["conflict_ids"] == ["a3", "copy"]


def test_d04_restarted_store_has_its_own_watermark(sample):
    sample["events"].append(dict(sample["events"][0], id="restart", store_id="a-1", at_ms=1400))
    sample["deliveries"].append({"observer": "G", "event_id": "restart", "seen_ms": 1500})
    result = review_trace(sample)
    final = result["final_by_observer"]["G"]
    assert final["ownership"] == "reconciling" and result["verified_final"] == 0
    assert [(v["store_id"], v["watermark"], v["store_changed"]) for v in final["streams"]] == [
        ("a-0", 3, True), ("a-1", 1, True), ("g-0", 2, False)]


def test_d04_verification_binds_exact_claim_not_just_result_id(sample):
    sample["decision_views"][-1]["cut_ms"] = 1400
    assert review_trace(sample)["count_by_cut"][-1] == 1
    sample["events"].append(dict(sample["events"][3], id="hidden", store_id="other"))
    sample["scorer_only"]["verified_results"][0]["event_id"] = "hidden"
    result = review_trace(sample)
    assert result["verified_final"] == result["count_by_cut"][-1] == 0


def test_d04_all_deciding_observers_must_close(sample):
    sample["decision_views"].append(dict(sample["decision_views"][0], observer="H",
                                         visible_ids=[], proposal="wait", cut_ms=1400))
    assert review_trace(sample)["verified_final"] == 0
    sample["deliveries"].extend([dict(d, observer="H") for d in sample["deliveries"]])
    sample["decision_views"][-1] = dict(sample["decision_views"][-2], observer="H", cut_ms=1400)
    result = review_trace(sample)
    assert result["verified_final"] == result["count_by_cut"][-1] == 1


@pytest.mark.parametrize("section", ["events", "deliveries", "decision_views", "scorer_only"])
@pytest.mark.parametrize(("field", "old"), [("run_id", "previous"), ("revision", 2)])
def test_d04_cannot_override_work_key(sample, section, field, old):
    rows = sample[section] if section != "scorer_only" else sample[section]["verified_results"]
    rows[0][field] = sample["manifest"][field]
    assert review_trace(sample)["verified_final"] == 1
    rows[0][field] = old
    with pytest.raises(ValueError, match="identity_mismatch"):
        review_trace(sample)


def test_d05_conflict_and_unsupported_transfer(sample):
    sample["events"].append(dict(sample["events"][0], id="b1", node="B", store_id="b-0"))
    sample["deliveries"].append({"observer": "G", "event_id": "b1", "seen_ms": 1400})
    result = review_trace(sample)
    assert result["final_by_observer"]["G"]["ownership"] == "conflict"
    assert result["verified_final"] == 0
    sample["events"][-1]["kind"] = "release"
    with pytest.raises(ValueError, match="event_unsupported"):
        review_trace(sample)


@pytest.mark.parametrize("kind", ["ack", "local_failure"])
def test_d06_ack_only_or_failure_even_after_cleanup(sample, kind):
    sample["events"][3].pop("result_id")
    sample["events"][3]["kind"] = kind
    sample["decision_views"][-1]["ownership"] = "known" if kind == "ack" else "reported_terminal"
    sample["events"].append(dict(sample["events"][0], id="a4", seq=4, kind="cleanup_success", at_ms=1400))
    sample["deliveries"].append({"observer": "G", "event_id": "a4", "seen_ms": 1400})
    with pytest.raises(ValueError, match="verification_invalid"):
        review_trace(sample)
    sample["scorer_only"]["verified_results"] = []
    result = review_trace(sample)
    assert result["verified_final"] == 0
    assert result["failures"] == ([] if kind == "ack" else ["a3"])


def test_d06_terminal_report_without_independent_result(sample):
    sample["scorer_only"]["verified_results"] = []
    result = review_trace(sample)
    assert result["views"][-1]["ownership"] == "reported_terminal"
    assert result["verified_final"] == 0


@pytest.mark.parametrize(("section", "field", "value"), [
    ("root", "execution_authorized", 0),
    ("manifest", "history_id", "unsupported"),
    ("manifest", "source", "live"),
    ("events", "execution_authorized", True),
    ("events", "owner_epoch", True),
    ("events", "seq", 0),
    ("decision_views", "active_owner_change", True),
    ("decision_views", "scorer_only", {}),
    ("decision_views", "cut_ms", True),
    ("deliveries", "seen_ms", -1),
    ("deliveries", "event_id", "a3"),
    ("verified_results", "verified_ms", 700),
    ("verified_results", "owner_epoch", 2),
    ("verified_results", "result_id", "other"),
])
def test_invalid_fields_and_impossible_times_rejected(sample, section, field, value):
    if section == "root":
        row = sample
    elif section == "manifest":
        row = sample["manifest"]
    elif section == "verified_results":
        row = sample["scorer_only"][section][0]
    else:
        row = sample[section][0]
    row[field] = value
    with pytest.raises(ValueError, match="trace_"):
        review_trace(sample)
