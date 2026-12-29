"""Session invariants with the real Qinglan directory and pinned algorithm."""
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from hashlib import sha256
import json
from pathlib import Path

import pytest

from uav_runtime.research import drafts
from uav_runtime.http import local_model_preview as lm
from uav_runtime.research.catalog import QINGLAN_CATALOG_SHA256, QINGLAN_FLEET_DIGEST, catalog_digest, compact_digest
from uav_runtime.research.drafts import DRAFT_ROOT, DraftError, TaskDrafts

ROOT = Path(__file__).resolve().parents[2]
CATALOG = json.loads((ROOT / "frontend/swarm-console/simulation-3d/src/catalogs/qinglan-city-entities-v1.json").read_text("utf-8"))
FIRST = "先巡检测控塔，再核对滨河体育场。"
TOWER = "qinglan-campus-control-tower"
STADIUM = "qinglan-riverside-stadium"


def test_reviewed_algorithm_snapshot_has_one_import_redirect_and_no_other_edit():
    runtime = ROOT / "src/uav_runtime"
    source = (runtime / "research/_vendor_task_memory_v1.py").read_text("utf-8")
    redirect = "from uav_runtime.agent._vendor_intent_recognizer_v0 import"
    assert source.count(redirect) == 1
    original = source.replace(redirect, "from .intent_recognizer import")
    assert sha256(original.encode()).hexdigest() == "1587c775f4615de14d3afd7c10bbee592dfdac18a9d512d055144cdc1ec64d21"
    rules = (runtime / "agent/_vendor_intent_recognizer_v0.py").read_text("utf-8")
    assert sha256(rules.encode()).hexdigest() == "a5d34212b36b7c145bf1e13668c19dda8929c14674ff2ba0aaea8fcb8e183abb"
    upstream = ROOT / "algorithm_lab/mission_llm_poc/src/uavswarm_llm_lab/task_memory.py"
    if upstream.is_file():
        assert original == upstream.read_text("utf-8")
    model_source = (runtime / "research/_vendor_task_memory_model_v1.py").read_text("utf-8")
    redirect = "from ._vendor_task_memory_v1 import Scene, Task"
    assert model_source.count(redirect) == 1
    original_model = model_source.replace(redirect, "from .task_memory import Scene, Task")
    assert sha256(original_model.encode()).hexdigest() == "b1cb590dafe5cbbac88e12b9a0e527f59a9088907b79dd75c05bbb34761a0768"
    model_upstream = upstream.with_name("task_memory_model.py")
    if model_upstream.is_file():
        assert model_upstream.read_text("utf-8") == original_model


def test_producers_hash_the_same_catalog_with_different_separators():
    assert catalog_digest(CATALOG) == QINGLAN_CATALOG_SHA256
    assert compact_digest(CATALOG) == QINGLAN_FLEET_DIGEST != QINGLAN_CATALOG_SHA256


def _open(app):
    return app.handle(DRAFT_ROOT + "open", {"catalog_sha256": QINGLAN_CATALOG_SHA256})["session_id"]


def _preview(app, sid, turn=1, base=0, objective=FIRST):
    return app.handle(DRAFT_ROOT + "preview", {
        "session_id": sid, "turn": turn, "objective": objective, "base_revision": base})


def _adopt(app, sid, response):
    turn = response["turns"][-1]
    return app.handle(DRAFT_ROOT + "adopt", {
        "session_id": sid, "proposal_id": turn["proposal_id"], "decision": "adopt_draft",
        "base_revision": turn["base_revision"]})


def test_only_explicit_adoptions_change_context_and_unclear_edits_preserve_it():
    app = TaskDrafts(CATALOG)
    sid = _open(app)
    one = _adopt(app, sid, _preview(app, sid))
    assert one["identity"]["source"] == "research_draft"
    assert one["identity"]["world_sha256"] is None and one["identity"]["live"] is False
    assert one["confirmed"]["targets"] == [TOWER, STADIUM]
    two = _preview(app, sid, 2, 1, "现在体育场优先，测控塔也保留。")
    assert two["confirmed"] == one["confirmed"]
    assert two["turns"][1]["proposed_changes"]["order_changed"] is True
    assert _adopt(app, sid, two)["confirmed"]["targets"] == [STADIUM, TOWER]
    three = _adopt(app, sid, _preview(app, sid, 3, 2, "不对，测控塔这次只用来定位，不用核对。"))
    assert three["confirmed"] == {"targets": [STADIUM], "reference_only": [TOWER],
                                  "excluded_targets": [TOWER], "only_listed_targets": False}
    four = _preview(app, sid, 4, 3, "剩下那个也看一下。")
    assert four["revision"] == 3 and four["confirmed"] == three["confirmed"]
    assert four["status"] == "clarify" and four["turns"][3]["question"]
    assert four["turns"][3]["proposal_id"] is None
    assert [r["revision"] for r in four["turns"]] == [1, 2, 3, 3]
    assert all(r["execution_authorized"] is False for r in four["turns"])
    assert _preview(app, sid, 5, 3, "只保留体育场")["turns"][-1]["candidate"]["only_listed_targets"]


def test_retries_are_idempotent_and_adoption_cannot_cross_tasks_or_overwrite_newer_input():
    app = TaskDrafts(CATALOG)
    a, b = _open(app), _open(app)
    first = _preview(app, a)
    assert first == _preview(app, a)
    _preview(app, b)
    with pytest.raises(DraftError, match="foreign"):
        _adopt(app, b, first)
    with pytest.raises(DraftError, match="turn_conflict"):
        _preview(app, a, objective="请换目标")
    later = _preview(app, a, 2, 0, "剩下那个也看一下。")
    assert later["turns"][0]["status"] == "superseded" and later["status"] == "clarify"
    with pytest.raises(DraftError, match="stale"):
        _adopt(app, a, first)
    last = _preview(app, a, 3, 0)
    last["turns"][-1]["candidate"]["targets"].clear()
    with ThreadPoolExecutor(max_workers=2) as pool:
        left, right = pool.map(lambda _: _adopt(app, a, last), range(2))
    assert left == right and left["revision"] == 1 and left["confirmed"]["targets"] == [TOWER, STADIUM]
    with pytest.raises(DraftError, match="stale"):
        _preview(app, a, 4, 0)
    assert app.handle(DRAFT_ROOT + "inspect", {"session_id": b})["revision"] == 0


def test_wrong_catalog_session_timeout_and_retirement(monkeypatch):
    with pytest.raises(ValueError, match="not_reviewed"):
        TaskDrafts({**CATALOG, "catalog_version": "2.0"})
    now = [100.0]
    app = TaskDrafts(CATALOG, clock=lambda: now[0])
    monkeypatch.setattr(drafts, "MAX_SESSIONS", 1)
    a = _open(app)
    with pytest.raises(DraftError, match="session_limit"):
        _open(app)
    with pytest.raises(DraftError, match="invalid_draft_revision"):
        _preview(app, a, base=False)
    now[0] += drafts.SESSION_TTL_S
    with pytest.raises(DraftError, match="expired"):
        _preview(app, a)
    b = _open(app)
    app.handle(DRAFT_ROOT + "close", {"session_id": b})
    with pytest.raises(DraftError, match="expired"):
        _preview(app, b)


def _edits(op, *ids):
    return json.dumps({"edits": [{"op": op, "ids": ids}]})


def test_model_receives_only_confirmed_context_and_can_resolve_new_phrasing(monkeypatch):
    observed = []
    replies = iter([_edits("append", 2, 4), _edits("swap"), _edits("reference", 2), _edits("clarify")])

    def respond(request, config, timeout):
        assert request["max_tokens"] == 160 and request["stream"] is False
        assert request["response_format"]["json_schema"]["strict"] is True
        assert [m["role"] for m in request["messages"]] == ["system", "user"]
        payload = json.loads(request["messages"][1]["content"])
        assert set(payload) == {"catalog", "previous", "objective"}
        observed.append(payload)
        return next(replies)

    monkeypatch.setattr(lm, "_chat_content", respond)
    app = TaskDrafts(CATALOG, model=lm.LocalPreviewModel())
    sid = _open(app)
    first = _preview(app, sid)
    assert first["draft_model_enabled"] and first["revision"] == 0
    assert first == _preview(app, sid)
    _adopt(app, sid, first)
    wording = "请将这两项目标顺序互换"
    offline = TaskDrafts(CATALOG)
    other = _open(offline)
    _adopt(offline, other, _preview(offline, other))
    assert _preview(offline, other, 2, 1, wording)["status"] == "clarify"
    swap = _preview(app, sid, 2, 1, wording)
    assert swap["turns"][-1]["candidate"]["targets"] == [STADIUM, TOWER]
    ref = _preview(app, sid, 3, 1, "不对，测控塔这次只用来定位，不用核对。")
    with pytest.raises(DraftError, match="stale"):
        _adopt(app, sid, swap)
    _adopt(app, sid, ref)
    result = _preview(app, sid, 4, 2, "剩下那个也看一下。")
    assert [p["previous"]["t"] for p in observed] == [[], [2, 4], [2, 4], [4]]
    assert observed[-1]["previous"] == {"t": [4], "r": [2], "x": [2], "only": False}
    assert result["status"] == "clarify" and result["turns"][-1]["question"]
    assert result["revision"] == 2 and result["plan"] is None
    for turn in result["turns"]:
        assert turn["intent_source"] == "local_model" and turn["model_called"] and turn["model_adopted"]
        assert turn["execution_authorized"] is False and turn["fallback_reason"] is None


@pytest.mark.parametrize("reply", [
    _edits("append", 5), _edits("append", 4, 2), _edits("append", True),
    '{"edits":[],"edits":[]}', '{"action":"takeoff"}', "not json",
])
def test_invalid_model_edit_is_never_labeled_model_or_silently_applied(monkeypatch, reply):
    monkeypatch.setattr(lm, "_chat_content", lambda *_: reply)
    app = TaskDrafts(CATALOG, model=lm.LocalPreviewModel())
    answer = _preview(app, _open(app))
    turn = answer["turns"][0]
    assert turn["intent_source"] == "rules" and turn["model_called"] and not turn["model_adopted"]
    assert turn["raw_model_output"] == reply and turn["fallback_reason"] == "model_invalid_output"
    assert turn["candidate"]["targets"] == [TOWER, STADIUM]
    assert answer["revision"] == 0 and not answer["execution_authorized"]


def test_conflict_precedes_inference_and_rejection_does_not_leak_prompt(monkeypatch):
    def leak(request, *_):
        return request["messages"][0]["content"]

    monkeypatch.setattr(lm, "_chat_content", leak)
    app = TaskDrafts(CATALOG, model=lm.LocalPreviewModel())
    sid = _open(app)
    first = _preview(app, sid)
    assert first["turns"][0]["raw_model_output"] == "[redacted]"
    _adopt(app, sid, first)
    turn = _preview(app, sid, 2, 1, "只核对那个")["turns"][-1]
    assert not turn["model_called"] and turn["status"] == "clarify" and turn["fallback_reason"] is None


def test_inflight_isolation_and_late_response_cannot_commit(monkeypatch):
    entered, finish, exited = Event(), Event(), Event()

    def wait(*_):
        entered.set()
        try:
            finish.wait(4)
            return _edits("append", 2, 4)
        finally:
            exited.set()

    monkeypatch.setattr(lm, "_chat_content", wait)
    app = TaskDrafts(CATALOG, model=lm.LocalPreviewModel(lm.ModelPreviewConfig(timeout_s=0.35)))
    a, b = _open(app), _open(app)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(_preview, app, a)
        try:
            assert entered.wait(2)
            with pytest.raises(DraftError, match="draft_busy"):
                _preview(app, a)
            busy = _preview(app, b)["turns"][0]
            assert not busy["model_called"] and busy["model_reason_code"] == "MODEL_BUSY"
            reply = future.result(timeout=2)
            timed = reply["turns"][0]
            assert timed["model_called"] and timed["model_reason_code"] == "MODEL_TIMEOUT"
            assert timed["intent_source"] == "rules" and timed["fallback_reason"] == "model_unavailable"
        finally:
            finish.set()
    assert exited.wait(2)
    assert app.handle(DRAFT_ROOT + "inspect", {"session_id": a}) == reply
