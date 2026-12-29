"""Synthetic pins isolate the summary arithmetic from the external study files."""
import json
from hashlib import sha256

import pytest

from uav_runtime.research import holdout


def _digest(doc):
    return sha256(json.dumps(doc, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


@pytest.fixture
def records(monkeypatch):
    spec = {
        "execution_authorized": False, "scope": "synthetic_planar_demo", "training_seeds": [11, 29],
        "holdout_n": 20, "checkpoints": [0, 64], "demo_seed": 11, "demo_n": 64,
    }
    protocol = {"protocol": spec, "prior_ms": [500], "test": list(range(20))}
    episodes = {"11": ["样本一"], "29": ["样本二"]}
    monkeypatch.setattr(holdout, "_PROTOCOL", _digest(protocol))
    monkeypatch.setattr(holdout, "_LEDGER", _digest(episodes))
    common = {"execution_authorized": False, "baseline_sha256": holdout._BASELINE,
              "protocol_digest": _digest(protocol), "ledger_digest": _digest(episodes)}
    rows = []
    for i in range(20):
        extra = 2000 if i == 19 else 0
        rows.append({
            "case": i, "ms": {"A": 750, "B": 1250, "C": 1000},
            "learned_ms": {"11": {"0": 1000, "64": 1000 + extra}, "29": {"0": 1000, "64": 2000 + extra}},
        })
    summary = {
        "seeds": [11, 29], "holdout_n": 20, "prior_n": 1, "demo_seed": 11, "demo_n": 64,
        "baseline_mean_ms": {"A": 750, "B": 1250, "C": 1000},
        "checkpoints": [
            {"n": 0, "mean_ms": 1000, "min_ms": 1000, "max_ms": 1000, "win": 0, "tie": 40, "loss": 0,
             "by_seed_ms": {"11": 1000, "29": 1000}},
            {"n": 64, "mean_ms": 1600, "min_ms": 1100, "max_ms": 2100, "win": 0, "tie": 19, "loss": 21,
             "by_seed_ms": {"11": 1100, "29": 2100}},
        ],
    }
    return {"protocol": protocol, "experience": {**common, "episodes": episodes},
            "scores": {**common, "paired_scores": rows, "summary": summary}}


def test_nearest_rank_on_cases_not_independent_seed_replicates(records):
    before = _digest(records)
    result = holdout.review_holdout(**records)
    assert _digest(records) == before
    assert (result["case_count"], result["seed_count"], result["paired_count"]) == (20, 2, 40)
    assert result["execution_authorized"] is result["pairs_independent"] is result["producer_authenticated"] is False
    assert result["mean_ms"] == {"A": 750, "B": 1250, "C": 1000, "D": 1600}
    assert result["p95_ms"] == {"A": 750, "B": 1250, "C": 1000, "D": 1500}
    assert result["pooled_p95_ms"] == {"A": 750, "B": 1250, "C": 1000, "D": 2000}


@pytest.mark.parametrize("change,code", [
    (lambda d: d["scores"].update(execution_authorized=0), "holdout_not_offline"),
    (lambda d: d["protocol"]["protocol"].update(execution_authorized=True), "holdout_not_offline"),
    (lambda d: d["experience"].pop("execution_authorized"), "holdout_not_offline"),
    (lambda d: d["experience"]["episodes"].pop("11"), "holdout_content_mismatch"),
    (lambda d: d["protocol"]["test"].reverse(), "holdout_content_mismatch"),
    (lambda d: d["experience"].update(protocol_digest="old"), "holdout_pair_mismatch"),
    (lambda d: d["scores"].update(ledger_digest="mixed"), "holdout_pair_mismatch"),
    (lambda d: d["scores"].update(baseline_sha256="old"), "holdout_pair_mismatch"),
    (lambda d: d["scores"]["paired_scores"].pop(), "holdout_count_invalid"),
    (lambda d: d["scores"]["paired_scores"][1].update(case=0), "holdout_case_invalid"),
    (lambda d: d["scores"]["paired_scores"][1]["ms"].update(A=None), "holdout_score_invalid"),
    (lambda d: d["scores"]["paired_scores"][0]["learned_ms"].pop("11"), "holdout_score_invalid"),
    (lambda d: d["scores"]["paired_scores"][0]["learned_ms"]["11"].pop("64"), "holdout_score_invalid"),
    (lambda d: d["scores"]["paired_scores"][0]["learned_ms"]["11"].update({"0": 500}), "holdout_score_invalid"),
    (lambda d: d["scores"]["summary"]["checkpoints"][1].update(win=1), "holdout_summary_mismatch"),
])
def test_incomplete_or_mixed_records_rejected(records, change, code):
    change(records)
    with pytest.raises(ValueError, match=code):
        holdout.review_holdout(**records)
