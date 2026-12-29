"""CLI safety and dispatch; no external datasets or service required."""
import json
from pathlib import Path
import socket

import pytest

from uav_runtime.research import review


def test_trace_is_an_isolated_record_not_a_live_experiment():
    example = Path(__file__).resolve().parents[2] / "docs/fixtures/runtime_distributed_research_v1.json"
    result = review.review_bytes(example.read_bytes())
    assert result["identity"]["run_id"] == "continue-01"
    assert result["identity"]["world_sha256"] is result["identity"]["scene_id"] is None
    assert result["summary"]["count_by_cut"] == [0, 0, 0]
    assert result["summary"]["verified_final"] == 1
    assert result["execution_authorized"] is result["live"] is False
    with pytest.raises(ValueError, match="wrong_companions"):
        review.review_bytes(example.read_bytes(), report=b"{}")


@pytest.mark.parametrize("raw, reason", [
    (b"", "invalid_artifact_size"),
    (b"[]", "json_object_required"),
    (b'{"x":1,"x":2}', "duplicate_json_key"),
    (b'{"x":NaN}', "non_finite_number"),
    (b'{"x":1e999}', "non_finite_number"),
    (b'{"x":"\\udc00"}', "invalid_json_text"),
    (b'{"x":[{"execution_authorized":true}]}', "non_research_claim"),
    (b'{"x":{"live":1}}', "non_research_claim"),
    (b'{"x":' + b'[' * 70 + b']' * 70 + b'}', "json_depth_exceeded"),
    (b'{"schema":"task-draft-v1"}', "unknown_or_mixed_artifact"),
    (b'{"format":"qinglan-replay-v1","schema":"task-memory-replay-v1"}', "unknown_or_mixed_artifact"),
    (b'{"paired_scores":[]}', "wrong_companions"),
])
def test_reject_unsafe_or_misclassified_input(raw, reason):
    with pytest.raises(ValueError, match=reason):
        review.review_bytes(raw)


def test_review_does_not_guess_a_companion_or_accept_wrong_kinds():
    with pytest.raises(ValueError, match="wrong_companions"):
        review.review_bytes(b'{"schema":"task-memory-replay-v1"}', evidence=b"{}")


def test_review_cli_rejects_without_echo_or_network(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(socket, "socket", lambda *a, **k: pytest.fail("no network"))
    path = tmp_path / "private.json"
    assert review.main([str(path)]) == 2
    assert "private" not in capsys.readouterr().out
    path.write_bytes(b'{"sensitive":42}')
    assert review.main([str(path)]) == 2
    result = json.loads(capsys.readouterr().out)
    assert result["result"] == "rejected" and result["execution_authorized"] is False
    assert "sensitive" not in str(result)
    monkeypatch.setattr(review, "MAX_FILE_BYTES", 8)
    assert review.main([str(path)]) == 2
    assert json.loads(capsys.readouterr().out)["reason_code"] == "invalid_artifact_size"
