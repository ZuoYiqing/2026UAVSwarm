"""Session invariants with the real Qinglan directory and pinned algorithm."""
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
from pathlib import Path

import pytest

from uav_runtime.research import drafts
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
