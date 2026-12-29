"""Per-process, human-adopted Qinglan drafts. Never create or authorize a plan."""
from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from datetime import datetime, timezone
import secrets
import threading
import time

from uav_runtime.http.local_model_preview import LocalPreviewModel

from ._vendor_task_memory_v1 import Preview, Scene, TaskMemory
from .catalog import QINGLAN_CATALOG_SHA256, catalog_digest
from .identity import research_identity
from .task_changes import task_changes

DRAFT_ROOT = "/api/research/task-drafts/"
_FIELDS = {
    "open": {"catalog_sha256"},
    "inspect": {"session_id"},
    "preview": {"session_id", "base_revision", "turn", "objective"},
    "adopt": {"session_id", "base_revision", "proposal_id", "decision"},
    "close": {"session_id"},
}
DRAFT_PATHS = frozenset(DRAFT_ROOT + name for name in _FIELDS)
SESSION_TTL_S = 1800
MAX_SESSIONS = 32
MAX_TURNS = 64


class DraftError(ValueError):
    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status = status


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class _DraftMemory(TaskMemory):
    """Keep the algorithm's object-identity and revision check for both proposal sources."""

    def suggest(self, objective: str, model: LocalPreviewModel | None) -> tuple[Preview, dict]:
        before = self.confirmed
        rule = self.preview(objective)
        meta = {
            "intent_source": "rules", "model_called": False, "model_adopted": False,
            "raw_model_output": None, "model_alias": None, "model_latency_ms": None,
            "fallback_reason": None, "model_reason_code": None,
        }
        # A hard reference/role conflict is not an invitation to guess. Unknown
        # wording of a follow-up, however, is exactly where a model can help.
        if model is None or (rule.candidate is None and rule.reason_code != "EDIT_UNRESOLVED"):
            return rule, meta
        from . import _vendor_task_memory_model_v1 as editor

        messages = editor.build_messages(self.scene, before, objective)
        reply = model.draft_reply(messages, editor.output_schema())
        meta.update(model_called=reply.called, raw_model_output=reply.display_text,
                    model_alias=reply.alias, model_latency_ms=reply.elapsed_ms, model_reason_code=reply.error)
        if reply.error:
            unavailable = reply.error in {"MODEL_BUSY", "MODEL_TIMEOUT", "MODEL_UNAVAILABLE",
                                          "MODEL_THREAD_UNAVAILABLE", "MODEL_INPUT_TOO_LARGE"}
            meta["fallback_reason"] = "model_unavailable" if unavailable else "model_invalid_output"
            return rule, meta
        try:
            decision = editor.parse_reply(self.scene, before, objective, reply.content)
        except (ValueError, RecursionError):
            meta.update(model_reason_code="MODEL_INVALID_EDIT", fallback_reason="model_invalid_output")
            return rule, meta
        meta["model_reason_code"] = decision.reason_code
        candidate = decision.candidate
        if not ((decision.status == "proposed" and candidate and not self.scene.check(candidate))
                or (decision.status == "clarify" and candidate is None and decision.question)):
            meta["fallback_reason"] = "model_invalid_output"
            return rule, meta
        # The exact server-side object must be the only adoptable proposal.
        self._pending = Preview(objective, self.revision, candidate, decision.reason_code, decision.question)
        meta.update(intent_source="local_model", model_adopted=True)
        return self._pending, meta


@dataclass
class _Session:
    memory: _DraftMemory
    touched: float
    turns: list[dict] = field(default_factory=list)
    pending: Preview | None = None
    lock: threading.Lock = field(default_factory=threading.Lock)

    def propose(self, body: dict, model: LocalPreviewModel | None) -> None:
        objective, turn = body["objective"], body["turn"]
        if (type(turn) is not int or turn < 1 or not isinstance(objective, str)
                or not 1 <= len(objective) <= 512 or not objective.strip()
                or "\0" in objective or any(0xD800 <= ord(c) <= 0xDFFF for c in objective)):
            raise DraftError(400, "invalid_draft_turn")
        if body["base_revision"] != self.memory.revision:
            raise DraftError(409, "stale_draft_revision")
        if turn == len(self.turns) and objective == self.turns[-1]["objective"]:
            return  # Last response lost; never replace the original proposal object.
        if turn != len(self.turns) + 1:
            raise DraftError(409, "draft_turn_conflict")
        if turn > MAX_TURNS:
            raise DraftError(409, "draft_turn_limit")

        before = self.memory.confirmed.as_dict()
        proposal, provenance = self.memory.suggest(objective, model)
        candidate = proposal.candidate.as_dict() if proposal.candidate else None
        if self.pending is not None:
            self.turns[-1].update(status="superseded", superseded_by=turn)
        self.pending = proposal if candidate else None
        self.turns.append({
            "turn": turn, "objective": objective, "proposed_at": _now(),
            "proposal_id": secrets.token_urlsafe(24) if candidate else None,
            "base_revision": proposal.base_revision, "revision": self.memory.revision,
            "status": "proposed" if candidate else "clarify",
            "reason_code": proposal.reason_code, "question": proposal.question,
            "before": before, "candidate": candidate, "after": before,
            "proposed_changes": task_changes(before, candidate) if candidate else None,
            "context_update": "unchanged", "adopted_at": None,
            **provenance,
            "execution_authorized": False,
        })

    def adopt(self, body: dict, scene: Scene) -> None:
        if body["decision"] != "adopt_draft" or not isinstance(body["proposal_id"], str):
            raise DraftError(400, "explicit_draft_adoption_required")
        last = self.turns[-1] if self.turns else None
        if (not last or last["proposal_id"] != body["proposal_id"]
                or last["base_revision"] != body["base_revision"]):
            raise DraftError(409, "stale_or_foreign_proposal")
        if last["status"] == "adopted":
            return  # Only the most recent, identical adoption is idempotent.
        if self.pending is None or self.memory.revision != body["base_revision"]:
            raise DraftError(409, "stale_or_foreign_proposal")
        self.memory.confirm(self.pending, current_scene=scene)
        self.pending = None
        last.update(status="adopted", context_update="explicit_draft_adoption", adopted_at=_now(),
                    revision=self.memory.revision, after=self.memory.confirmed.as_dict())


class TaskDrafts:
    """One immutable semantic directory, one task per session; no replay import."""
    def __init__(self, catalog: dict, *, clock=time.monotonic, model: LocalPreviewModel | None = None):
        if catalog_digest(catalog) != QINGLAN_CATALOG_SHA256:
            raise ValueError("draft_catalog_not_reviewed")
        self.scene = Scene(catalog)
        self._model = model
        self._clock = clock
        self._sessions: dict[str, _Session] = {}
        self._lock = threading.Lock()

    def handle(self, path: str, body: dict) -> dict:
        if path not in DRAFT_PATHS:
            raise DraftError(404, "unknown_draft_operation")
        op = path.removeprefix(DRAFT_ROOT)
        if not isinstance(body, dict) or set(body) != _FIELDS[op]:
            raise DraftError(400, "invalid_draft_fields")
        if "base_revision" in body and (type(body["base_revision"]) is not int or body["base_revision"] < 0):
            raise DraftError(400, "invalid_draft_revision")
        with self._lock:
            now = self._clock()
            for key in list(self._sessions):
                if not self._sessions[key].lock.locked() and now - self._sessions[key].touched >= SESSION_TTL_S:
                    del self._sessions[key]
            sid = body.get("session_id")
            if op == "open":
                if body["catalog_sha256"] != self.scene.fingerprint:
                    raise DraftError(409, "draft_catalog_mismatch")
                if len(self._sessions) >= MAX_SESSIONS:
                    raise DraftError(429, "draft_session_limit")
                sid = secrets.token_urlsafe(24)
                self._sessions[sid] = _Session(_DraftMemory(self.scene), now)
            if not isinstance(sid, str) or sid not in self._sessions:
                raise DraftError(404, "draft_session_missing_or_expired")
            session = self._sessions[sid]
            if not session.lock.acquire(blocking=False):
                raise DraftError(409, "draft_busy")
            if op == "close":
                del self._sessions[sid]
        # Never wait for inference under the registry lock.
        try:
            result = {
                "schema": "task-draft-v1", "mode": "research_draft", "session_id": sid,
                "draft_model_enabled": self._model is not None,
                "catalog": dict(self.scene.identity), "catalog_sha256": self.scene.fingerprint,
                "execution_authorized": False, "plan": None,
            }
            result["identity"] = research_identity("task-draft-v1", result)
            if op == "close":
                return {**result, "status": "closed"}
            if op == "preview":
                session.propose(body, self._model)
            elif op == "adopt":
                session.adopt(body, self.scene)
            session.touched = self._clock()
            return {
                **result, "idle_timeout_s": SESSION_TTL_S, "revision": session.memory.revision,
                "confirmed": session.memory.confirmed.as_dict(),
                "status": session.turns[-1]["status"] if session.turns else "empty",
                "turns": deepcopy(session.turns),
            }
        finally:
            session.lock.release()
